"""Event ingest: one SQLite transaction per events frame (plan §3.3 step 3, §4.4).

dedupe by ``(stream_id, seq)`` -> event row -> player row -> ledger -> rule/mission
evaluation -> execution inserts -> cursor. The caller acknowledges ``ack_seq`` to the mod only
after this transaction has committed.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import Any

from cultagent.automation import ledger
from cultagent.automation.bridge import protocol
from cultagent.automation.events import Event, counts_toward_progress, metric_updates, normalize
from cultagent.automation.rules.compile import CompiledRule
from cultagent.automation.rules.engine import EngineOutcome, evaluate_rule
from cultagent.automation.store import dumps

#: Extra evaluators (missions): ``fn(conn, event, now) -> EngineOutcome``.
Evaluator = Callable[[sqlite3.Connection, Event, float], EngineOutcome]


@dataclass
class IngestResult:
    ack_seq: int
    accepted: int = 0
    duplicates: int = 0
    rejected: str | None = None
    executions: list[str] = field(default_factory=list)
    alerts: list[dict[str, Any]] = field(default_factory=list)
    joined: list[str] = field(default_factory=list)
    left: list[str] = field(default_factory=list)
    commands: list[tuple[str, str, list[str]]] = field(default_factory=list)
    events: list[Event] = field(default_factory=list)


@dataclass
class HelloResult:
    ack_seq: int
    new_stream: bool
    rollback: dict[str, Any] | None
    need_items: bool
    need_recipes: bool


def cursor_seq(conn: sqlite3.Connection, stream_id: str) -> int | None:
    row = conn.execute(
        "SELECT last_seq FROM ingest_cursor WHERE stream_id=?", (stream_id,)
    ).fetchone()
    return int(row[0]) if row else None


def on_hello(conn: sqlite3.Connection, hello: protocol.Hello, now: float) -> HelloResult:
    current = cursor_seq(conn, hello.stream_id)
    new_stream = current is None
    if new_stream:
        # Unknown stream: accept whatever the mod still holds (replay from its first seq).
        conn.execute(
            "INSERT INTO ingest_cursor(stream_id, last_seq, boot_id, world_id, updated_at) "
            "VALUES(?,?,?,?,?)",
            (hello.stream_id, -1, hello.boot_id, hello.world_id, now),
        )
        current = -1
    else:
        conn.execute(
            "UPDATE ingest_cursor SET boot_id=?, world_id=?, updated_at=? WHERE stream_id=?",
            (hello.boot_id, hello.world_id, now, hello.stream_id),
        )
    rollback = None
    if hello.world_id:
        row = conn.execute(
            "SELECT max_game_time, rollback_count FROM world WHERE world_id=?", (hello.world_id,)
        ).fetchone()
        if row is None:
            conn.execute(
                "INSERT INTO world(world_id, max_game_time, first_seen, last_seen) "
                "VALUES(?,?,?,?)",
                (hello.world_id, hello.game_time, now, now),
            )
        else:
            max_seen = int(row[0])
            if hello.game_time < max_seen:
                rollback = {
                    "world_id": hello.world_id,
                    "max_game_time": max_seen,
                    "game_time": hello.game_time,
                    "rollback_count": int(row[1]) + 1,
                }
                conn.execute(
                    "UPDATE world SET rollback_count=rollback_count+1, last_seen=? "
                    "WHERE world_id=?",
                    (now, hello.world_id),
                )
            else:
                conn.execute(
                    "UPDATE world SET max_game_time=?, last_seen=? WHERE world_id=?",
                    (hello.game_time, now, hello.world_id),
                )
    known = json.loads(
        (conn.execute("SELECT value_json FROM kv WHERE key='catalog_hashes'").fetchone() or ["{}"])[
            0
        ]
    )
    need_items = bool(hello.catalog_hashes.get("items")) and known.get("items") != hello.catalog_hashes.get("items")
    need_recipes = bool(hello.catalog_hashes.get("recipes")) and known.get(
        "recipes"
    ) != hello.catalog_hashes.get("recipes")
    # Online state comes from the mod: everyone it lists in hello.online, nobody else.
    conn.execute("UPDATE player SET online=0")
    for player_uuid in hello.online:
        conn.execute("UPDATE player SET online=1 WHERE player_uuid=?", (player_uuid,))
        conn.execute(
            "UPDATE execution SET state='PENDING', next_attempt_at=?, updated_at=? "
            "WHERE player_uuid=? AND state='DEFERRED'",
            (now, now, player_uuid),
        )
    return HelloResult(current, new_stream, rollback, need_items, need_recipes)


def record_gap(
    conn: sqlite3.Connection, stream_id: str, gap: protocol.Gap, now: float
) -> int:
    current = cursor_seq(conn, stream_id)
    if current is None:
        current = -1
    conn.execute(
        "INSERT INTO gap(stream_id, from_seq, to_seq, reason, created_at) VALUES(?,?,?,?,?)",
        (stream_id, gap.from_, gap.to, gap.reason, now),
    )
    if gap.from_ <= current + 1 and gap.to > current:
        conn.execute(
            "UPDATE ingest_cursor SET last_seq=?, gaps=gaps+1, updated_at=? WHERE stream_id=?",
            (gap.to, now, stream_id),
        )
        return gap.to
    conn.execute(
        "UPDATE ingest_cursor SET gaps=gaps+1, updated_at=? WHERE stream_id=?", (now, stream_id)
    )
    return current


def _upsert_player(conn: sqlite3.Connection, ev: Event, now: float) -> None:
    if ev.player_uuid is None:
        return
    online = None
    if ev.type == "player_join":
        online = 1
    elif ev.type == "player_leave":
        online = 0
    conn.execute(
        "INSERT INTO player(player_uuid, last_name, first_seen, last_seen, online, gamemode, "
        "op_level, dim) VALUES(?,?,?,?,?,?,?,?) ON CONFLICT(player_uuid) DO UPDATE SET "
        "last_name=excluded.last_name, last_seen=excluded.last_seen, "
        "online=COALESCE(?, player.online), gamemode=COALESCE(excluded.gamemode, player.gamemode),"
        " op_level=COALESCE(excluded.op_level, player.op_level), "
        "dim=COALESCE(excluded.dim, player.dim)",
        (
            ev.player_uuid,
            ev.player_name,
            now,
            now,
            online if online is not None else 1,
            ev.gamemode,
            ev.op_level,
            ev.dim,
            online,
        ),
    )


def player_snapshot(conn: sqlite3.Connection, player_uuid: str) -> dict[str, Any] | None:
    row = conn.execute(
        "SELECT last_snapshot_json FROM player WHERE player_uuid=?", (player_uuid,)
    ).fetchone()
    return json.loads(row[0]) if row and row[0] else None


def ingest_events(
    conn: sqlite3.Connection,
    *,
    server_id: str,
    stream_id: str,
    frame: protocol.EventsFrame,
    rules: Sequence[CompiledRule],
    now: float,
    evaluators: Sequence[Evaluator] = (),
) -> IngestResult:
    current = cursor_seq(conn, stream_id)
    if current is None:
        return IngestResult(ack_seq=-1, rejected="unknown_stream")
    if frame.from_ > current + 1:
        if current == -1:
            # First frame of a stream we never saw: earlier seqs were acknowledged to a
            # previous database. Record the hole instead of looping forever.
            conn.execute(
                "INSERT INTO gap(stream_id, from_seq, to_seq, reason, created_at) "
                "VALUES(?,?,?,?,?)",
                (stream_id, 0, frame.from_ - 1, "before_first_ingest", now),
            )
            current = frame.from_ - 1
        else:
            return IngestResult(ack_seq=current, rejected="out_of_order")
    result = IngestResult(ack_seq=current)
    by_type: dict[str, list[CompiledRule]] = {}
    for compiled in rules:
        by_type.setdefault(compiled.event_type, []).append(compiled)
    for item in frame.items:
        if item.seq <= current:
            result.duplicates += 1
            continue
        ev = normalize(server_id, stream_id, item)
        counted = counts_toward_progress(ev)
        conn.execute(
            "INSERT OR IGNORE INTO event(stream_id, seq, type, player_uuid, ts, payload_json, "
            "counted) VALUES(?,?,?,?,?,?,?)",
            (
                stream_id,
                item.seq,
                item.type,
                ev.player_uuid,
                item.ts,
                dumps(item.model_dump(mode="json", by_alias=True)),
                1 if counted else 0,
            ),
        )
        _upsert_player(conn, ev, now)
        if ev.player_uuid is not None:
            updates = metric_updates(ev)
            if updates:
                ledger.apply(conn, ev.player_uuid, updates, now)
            if counted:
                snapshot = None
                for compiled in by_type.get(ev.type, ()):
                    if not compiled.matches(ev):
                        continue
                    if snapshot is None:
                        snapshot = player_snapshot(conn, ev.player_uuid) or {}
                    outcome = evaluate_rule(
                        conn,
                        server_id=server_id,
                        compiled=compiled,
                        event=ev,
                        player_uuid=ev.player_uuid,
                        player_name=ev.player_name,
                        gamemode=ev.gamemode,
                        op_level=ev.op_level,
                        dimension=ev.dim,
                        now=now,
                        snapshot=snapshot,
                    )
                    result.executions.extend(outcome.executions)
                    result.alerts.extend(outcome.alerts)
                for evaluator in evaluators:
                    outcome = evaluator(conn, ev, now)
                    result.executions.extend(outcome.executions)
                    result.alerts.extend(outcome.alerts)
            if ev.type == "player_join":
                result.joined.append(ev.player_uuid)
                # Same transaction as the join: deferred rewards become dispatchable even if
                # the agent dies right after this commit.
                conn.execute(
                    "UPDATE execution SET state='PENDING', next_attempt_at=?, updated_at=? "
                    "WHERE player_uuid=? AND state='DEFERRED'",
                    (now, now, ev.player_uuid),
                )
            elif ev.type == "player_leave":
                result.left.append(ev.player_uuid)
            elif ev.type == "player_command":
                result.commands.append(
                    (ev.player_uuid, ev.player_name or "", list(ev.data.get("args") or []))
                )
        result.events.append(ev)
        result.accepted += 1
        current = item.seq
    conn.execute(
        "UPDATE ingest_cursor SET last_seq=?, updated_at=? WHERE stream_id=?",
        (current, now, stream_id),
    )
    result.ack_seq = current
    return result
