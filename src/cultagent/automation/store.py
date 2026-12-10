"""Per-server SQLite store (plan §4.7).

* One database file per server: ``<data_dir>/automation/<server_id>/automation.db``.
* WAL, ``synchronous=FULL``, foreign keys on, ``busy_timeout=5000``.
* A single writer thread per database owns the write connection; every write is one
  ``BEGIN IMMEDIATE … COMMIT`` transaction. The asyncio loop never touches the disk.
* Readers use short-lived connections in a worker thread.
* Migrations: ``PRAGMA user_version`` + ordered migration scripts.
"""

from __future__ import annotations

import asyncio
import json
import logging
import sqlite3
import threading
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, TypeVar

logger = logging.getLogger("cultagent.automation.store")

T = TypeVar("T")

MIGRATIONS: list[str] = [
    # v1 — bridge ingest, ledger, rules, executions (Phases 1–2)
    """
    CREATE TABLE ingest_cursor(
        stream_id TEXT PRIMARY KEY, last_seq INTEGER NOT NULL, boot_id TEXT, world_id TEXT,
        gaps INTEGER NOT NULL DEFAULT 0, updated_at REAL);
    CREATE TABLE world(
        world_id TEXT PRIMARY KEY, max_game_time INTEGER NOT NULL DEFAULT 0, first_seen REAL,
        last_seen REAL, rollback_count INTEGER NOT NULL DEFAULT 0);
    CREATE TABLE event(
        id INTEGER PRIMARY KEY, stream_id TEXT NOT NULL, seq INTEGER NOT NULL, type TEXT NOT NULL,
        player_uuid TEXT, ts INTEGER NOT NULL, payload_json TEXT NOT NULL,
        counted INTEGER NOT NULL DEFAULT 1, UNIQUE(stream_id, seq));
    CREATE INDEX event_ts ON event(ts);
    CREATE INDEX event_type_ts ON event(type, ts);
    CREATE TABLE gap(
        id INTEGER PRIMARY KEY, stream_id TEXT NOT NULL, from_seq INTEGER NOT NULL,
        to_seq INTEGER NOT NULL, reason TEXT, created_at REAL,
        reconciled INTEGER NOT NULL DEFAULT 0);
    CREATE TABLE player(
        player_uuid TEXT PRIMARY KEY, last_name TEXT, first_seen REAL, last_seen REAL,
        online INTEGER NOT NULL DEFAULT 0, gamemode TEXT, op_level INTEGER, dim TEXT,
        last_snapshot_json TEXT, snapshot_at REAL);
    CREATE TABLE player_metric(
        player_uuid TEXT NOT NULL, metric TEXT NOT NULL, value INTEGER NOT NULL DEFAULT 0,
        updated_at REAL, PRIMARY KEY(player_uuid, metric));
    CREATE TABLE rule(
        rule_id TEXT PRIMARY KEY, current_revision INTEGER NOT NULL, enabled INTEGER NOT NULL,
        state TEXT NOT NULL DEFAULT 'active', state_reason TEXT, created_by TEXT,
        created_at REAL, updated_at REAL, kind TEXT NOT NULL DEFAULT 'rule');
    CREATE TABLE rule_revision(
        rule_id TEXT NOT NULL, revision INTEGER NOT NULL, definition_json TEXT NOT NULL,
        author TEXT, created_at REAL, sha256 TEXT NOT NULL, PRIMARY KEY(rule_id, revision));
    CREATE TABLE rule_progress(
        rule_id TEXT NOT NULL, player_uuid TEXT NOT NULL, baseline_json TEXT NOT NULL,
        completions INTEGER NOT NULL DEFAULT 0, last_completed_at REAL,
        PRIMARY KEY(rule_id, player_uuid));
    CREATE TABLE execution(
        exec_id TEXT PRIMARY KEY, rule_id TEXT NOT NULL, revision INTEGER NOT NULL,
        player_uuid TEXT NOT NULL, ordinal INTEGER NOT NULL, trigger_stream TEXT,
        trigger_seq INTEGER, state TEXT NOT NULL, attempts INTEGER NOT NULL DEFAULT 0,
        next_attempt_at REAL, failure_code TEXT, failure_detail TEXT,
        created_at REAL, updated_at REAL, max_attempts INTEGER NOT NULL DEFAULT 10,
        max_delay_s REAL NOT NULL DEFAULT 600, continue_after_failed INTEGER NOT NULL DEFAULT 0,
        source TEXT NOT NULL DEFAULT 'rule',
        UNIQUE(rule_id, player_uuid, ordinal));
    CREATE INDEX execution_state ON execution(state, next_attempt_at);
    CREATE INDEX execution_player ON execution(player_uuid, state);
    CREATE TABLE execution_action(
        action_key TEXT PRIMARY KEY, exec_id TEXT NOT NULL REFERENCES execution(exec_id),
        idx INTEGER NOT NULL, kind TEXT NOT NULL, params_json TEXT NOT NULL,
        state TEXT NOT NULL, result_json TEXT, attempts INTEGER NOT NULL DEFAULT 0,
        durable INTEGER NOT NULL DEFAULT 0, updated_at REAL);
    CREATE INDEX execution_action_exec ON execution_action(exec_id, idx);
    CREATE TABLE catalog_item(
        item_id TEXT PRIMARY KEY, rarity TEXT, max_stack INTEGER, tags_json TEXT,
        modset_hash TEXT);
    CREATE TABLE catalog_recipe(
        recipe_id TEXT PRIMARY KEY, type TEXT, output TEXT, count INTEGER, inputs_json TEXT,
        modset_hash TEXT);
    CREATE TABLE kv(key TEXT PRIMARY KEY, value_json TEXT NOT NULL);
    """,
    # v2 — missions (Phase 5)
    """
    CREATE TABLE mission(
        mission_id TEXT PRIMARY KEY, source TEXT NOT NULL, source_ref TEXT,
        revision INTEGER NOT NULL DEFAULT 1, definition_json TEXT NOT NULL,
        state TEXT NOT NULL, state_reason TEXT, starts_at REAL, ends_at REAL,
        created_at REAL, updated_at REAL);
    CREATE TABLE mission_assignment(
        mission_id TEXT NOT NULL, player_uuid TEXT NOT NULL, state TEXT NOT NULL,
        baseline_json TEXT NOT NULL, offered_at REAL, accepted_at REAL, resolved_at REAL,
        expires_at REAL, decision_id TEXT, last_reported_json TEXT,
        PRIMARY KEY(mission_id, player_uuid));
    CREATE INDEX mission_assignment_player ON mission_assignment(player_uuid, state);
    CREATE TABLE mission_report_outbox(
        batch_id TEXT PRIMARY KEY, batch_seq INTEGER NOT NULL, payload_json TEXT NOT NULL,
        state TEXT NOT NULL, attempts INTEGER NOT NULL DEFAULT 0, created_at REAL,
        last_error TEXT);
    """,
    # v3 — planner (Phase 6)
    """
    CREATE TABLE item_value(
        item_id TEXT PRIMARY KEY, value REAL NOT NULL, rarity_tier TEXT NOT NULL,
        method TEXT NOT NULL, modset_hash TEXT);
    CREATE TABLE item_value_override(
        item_id TEXT PRIMARY KEY, value REAL NOT NULL, author TEXT, created_at REAL);
    CREATE TABLE planner_decision(
        decision_id TEXT PRIMARY KEY, player_uuid TEXT NOT NULL, context_json TEXT NOT NULL,
        candidates_json TEXT NOT NULL, chosen TEXT NOT NULL, propensity REAL NOT NULL,
        created_at REAL, reward REAL, resolved_at REAL);
    CREATE TABLE planner_model(name TEXT PRIMARY KEY, params_json TEXT NOT NULL, updated_at REAL);
    CREATE TABLE reward_issued(
        id INTEGER PRIMARY KEY, player_uuid TEXT NOT NULL, day TEXT NOT NULL,
        value REAL NOT NULL, source TEXT, created_at REAL);
    CREATE INDEX reward_issued_day ON reward_issued(day, player_uuid);
    """,
    # v4 — mission assignment progress, notifications and reward tracking (Phase 5)
    """
    ALTER TABLE mission_assignment ADD COLUMN flags_json TEXT;
    ALTER TABLE mission_assignment ADD COLUMN notified_json TEXT;
    ALTER TABLE mission_assignment ADD COLUMN exec_id TEXT;
    ALTER TABLE mission_assignment ADD COLUMN reward_status TEXT;
    ALTER TABLE mission_assignment ADD COLUMN planner_notified INTEGER NOT NULL DEFAULT 0;
    CREATE INDEX mission_assignment_open ON mission_assignment(state, expires_at);
    """,
]

SCHEMA_VERSION = len(MIGRATIONS)


def _configure(conn: sqlite3.Connection, synchronous: str = "FULL") -> None:
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute(f"PRAGMA synchronous={'NORMAL' if synchronous == 'NORMAL' else 'FULL'}")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA busy_timeout=5000")


def migrate(conn: sqlite3.Connection) -> int:
    """Apply pending migrations; returns the resulting ``user_version``."""
    current = int(conn.execute("PRAGMA user_version").fetchone()[0])
    if current > SCHEMA_VERSION:
        raise RuntimeError(
            f"automation.db schema v{current} is newer than this CultAgent (v{SCHEMA_VERSION})"
        )
    for version in range(current, SCHEMA_VERSION):
        conn.execute("BEGIN IMMEDIATE")
        try:
            for statement in MIGRATIONS[version].split(";"):
                if statement.strip():
                    conn.execute(statement)
            conn.execute(f"PRAGMA user_version={version + 1}")
            conn.execute("COMMIT")
        except Exception:
            conn.execute("ROLLBACK")
            raise
        logger.info("automation.db migrated to v%s", version + 1)
    return SCHEMA_VERSION


def connect(path: Path, synchronous: str = "FULL") -> sqlite3.Connection:
    conn = sqlite3.connect(str(path), isolation_level=None, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    _configure(conn, synchronous)
    return conn


class AutomationStore:
    """Async facade over one per-server SQLite database."""

    def __init__(self, db_path: Path, *, server_id: str, synchronous: str = "FULL") -> None:
        self.db_path = Path(db_path)
        self.server_id = server_id
        self.synchronous = synchronous
        self._executor: ThreadPoolExecutor | None = None
        self._conn: sqlite3.Connection | None = None
        self._writer_ident: int | None = None

    # --- lifecycle ---

    def open_sync(self) -> None:
        if self._executor is not None:
            return
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._executor = ThreadPoolExecutor(
            max_workers=1, thread_name_prefix=f"cfa-db-{self.server_id}"[:40]
        )
        self._executor.submit(self._open_in_thread).result()

    async def open(self) -> None:
        await asyncio.to_thread(self.open_sync)

    def _open_in_thread(self) -> None:
        self._writer_ident = threading.get_ident()
        self._conn = connect(self.db_path, self.synchronous)
        migrate(self._conn)

    def close_sync(self) -> None:
        executor, self._executor = self._executor, None
        if executor is None:
            return

        def _close() -> None:
            if self._conn is not None:
                self._conn.close()
                self._conn = None

        executor.submit(_close).result()
        executor.shutdown(wait=True)

    async def close(self) -> None:
        await asyncio.to_thread(self.close_sync)

    @property
    def is_open(self) -> bool:
        return self._executor is not None

    # --- transactions ---

    def _run_tx(self, fn: Callable[..., T], *args: Any, **kwargs: Any) -> T:
        conn = self._conn
        assert conn is not None, "store not open"
        conn.execute("BEGIN IMMEDIATE")
        try:
            result = fn(conn, *args, **kwargs)
        except BaseException:
            conn.execute("ROLLBACK")
            raise
        conn.execute("COMMIT")
        return result

    async def write(self, fn: Callable[..., T], *args: Any, **kwargs: Any) -> T:
        """Run ``fn(conn, *args)`` as one transaction on the writer thread."""
        if self._executor is None:
            raise RuntimeError("automation store is closed")
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(
            self._executor, lambda: self._run_tx(fn, *args, **kwargs)
        )

    def write_sync(self, fn: Callable[..., T], *args: Any, **kwargs: Any) -> T:
        if self._executor is None:
            raise RuntimeError("automation store is closed")
        if threading.get_ident() == self._writer_ident:
            return self._run_tx(fn, *args, **kwargs)
        return self._executor.submit(lambda: self._run_tx(fn, *args, **kwargs)).result()

    def _read_conn(self) -> sqlite3.Connection:
        conn = sqlite3.connect(
            f"file:{self.db_path.as_posix()}?mode=ro", uri=True, isolation_level=None
        )
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout=5000")
        return conn

    def read_sync(self, fn: Callable[..., T], *args: Any, **kwargs: Any) -> T:
        conn = self._read_conn()
        try:
            return fn(conn, *args, **kwargs)
        finally:
            conn.close()

    async def read(self, fn: Callable[..., T], *args: Any, **kwargs: Any) -> T:
        return await asyncio.to_thread(self.read_sync, fn, *args, **kwargs)


# --- small helpers shared by modules ---------------------------------------------------


def kv_get(conn: sqlite3.Connection, key: str, default: Any = None) -> Any:
    row = conn.execute("SELECT value_json FROM kv WHERE key=?", (key,)).fetchone()
    return json.loads(row[0]) if row else default


def kv_set(conn: sqlite3.Connection, key: str, value: Any) -> None:
    conn.execute(
        "INSERT INTO kv(key, value_json) VALUES(?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value_json=excluded.value_json",
        (key, json.dumps(value, sort_keys=True)),
    )


def dumps(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"))
