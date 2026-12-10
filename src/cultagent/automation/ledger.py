"""Per-player metric counters (plan §4.4). All functions run inside a store transaction."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterable


def apply(
    conn: sqlite3.Connection,
    player_uuid: str,
    updates: Iterable[tuple[str, int, str]],
    now: float,
) -> None:
    for metric, value, mode in updates:
        if mode == "max":
            conn.execute(
                "INSERT INTO player_metric(player_uuid, metric, value, updated_at) "
                "VALUES(?,?,?,?) ON CONFLICT(player_uuid, metric) DO UPDATE SET "
                "value=MAX(value, excluded.value), updated_at=excluded.updated_at",
                (player_uuid, metric, int(value), now),
            )
        else:
            conn.execute(
                "INSERT INTO player_metric(player_uuid, metric, value, updated_at) "
                "VALUES(?,?,?,?) ON CONFLICT(player_uuid, metric) DO UPDATE SET "
                "value=value + excluded.value, updated_at=excluded.updated_at",
                (player_uuid, metric, int(value), now),
            )


def value(conn: sqlite3.Connection, player_uuid: str, metric: str) -> int:
    row = conn.execute(
        "SELECT value FROM player_metric WHERE player_uuid=? AND metric=?",
        (player_uuid, metric),
    ).fetchone()
    return int(row[0]) if row else 0


def sum_metrics(conn: sqlite3.Connection, player_uuid: str, metrics: Iterable[str]) -> int:
    names = list(dict.fromkeys(metrics))
    if not names:
        return 0
    total = 0
    # Chunk to stay well below SQLite's variable limit for very large tags.
    for start in range(0, len(names), 500):
        chunk = names[start : start + 500]
        marks = ",".join("?" * len(chunk))
        row = conn.execute(
            f"SELECT COALESCE(SUM(value),0) FROM player_metric "
            f"WHERE player_uuid=? AND metric IN ({marks})",
            (player_uuid, *chunk),
        ).fetchone()
        total += int(row[0])
    return total


def players_with_metrics(conn: sqlite3.Connection, metrics: Iterable[str]) -> dict[str, int]:
    """Sum of ``metrics`` per player (players with a non-zero sum only)."""
    names = list(dict.fromkeys(metrics))
    out: dict[str, int] = {}
    for start in range(0, len(names), 500):
        chunk = names[start : start + 500]
        marks = ",".join("?" * len(chunk))
        for row in conn.execute(
            f"SELECT player_uuid, SUM(value) FROM player_metric "
            f"WHERE metric IN ({marks}) GROUP BY player_uuid",
            chunk,
        ):
            out[row[0]] = out.get(row[0], 0) + int(row[1])
    return {k: v for k, v in out.items() if v}


def player_metrics(conn: sqlite3.Connection, player_uuid: str) -> dict[str, int]:
    return {
        row[0]: int(row[1])
        for row in conn.execute(
            "SELECT metric, value FROM player_metric WHERE player_uuid=? ORDER BY metric",
            (player_uuid,),
        )
    }
