"""SQLite store: migrations, pragmas, transactions, writer thread."""

from __future__ import annotations

import sqlite3
import threading
from pathlib import Path

import pytest

from cultagent.automation.store import SCHEMA_VERSION, AutomationStore, connect, migrate


async def test_migrations_idempotent_and_pragmas(tmp_path: Path) -> None:
    store = AutomationStore(tmp_path / "a" / "automation.db", server_id="srv")
    await store.open()

    def pragmas(conn):
        return (
            conn.execute("PRAGMA user_version").fetchone()[0],
            conn.execute("PRAGMA journal_mode").fetchone()[0],
            conn.execute("PRAGMA synchronous").fetchone()[0],
            conn.execute("PRAGMA foreign_keys").fetchone()[0],
        )

    version, journal, sync, fks = await store.write(pragmas)
    assert version == SCHEMA_VERSION
    assert journal == "wal" and sync == 2 and fks == 1  # 2 = FULL
    await store.close()
    again = AutomationStore(tmp_path / "a" / "automation.db", server_id="srv")
    await again.open()
    assert (await again.read(lambda c: c.execute("PRAGMA user_version").fetchone()[0])) == (
        SCHEMA_VERSION
    )
    await again.close()


def test_newer_schema_refused(tmp_path: Path) -> None:
    conn = connect(tmp_path / "x.db")
    conn.execute(f"PRAGMA user_version={SCHEMA_VERSION + 5}")
    with pytest.raises(RuntimeError):
        migrate(conn)
    conn.close()


async def test_failed_transaction_rolls_back(tmp_path: Path) -> None:
    store = AutomationStore(tmp_path / "automation.db", server_id="srv")
    await store.open()

    def boom(conn):
        conn.execute("INSERT INTO kv(key, value_json) VALUES('a', '1')")
        raise ValueError("abort")

    with pytest.raises(ValueError):
        await store.write(boom)
    assert await store.read(lambda c: c.execute("SELECT COUNT(*) FROM kv").fetchone()[0]) == 0
    await store.close()


async def test_writes_happen_off_the_event_loop_thread(tmp_path: Path) -> None:
    store = AutomationStore(tmp_path / "automation.db", server_id="srv")
    await store.open()
    loop_thread = threading.get_ident()
    writer_thread = await store.write(lambda c: threading.get_ident())
    assert writer_thread != loop_thread
    await store.close()
    with pytest.raises(RuntimeError):
        await store.write(lambda c: None)


def test_readers_cannot_write(tmp_path: Path) -> None:
    store = AutomationStore(tmp_path / "automation.db", server_id="srv")
    store.open_sync()
    with pytest.raises(sqlite3.OperationalError):
        store.read_sync(lambda c: c.execute("INSERT INTO kv VALUES('x','1')"))
    store.close_sync()
