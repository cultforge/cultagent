"""Player snapshots and gap reconciliation from vanilla statistics (plan §4.8, Phase 3).

Snapshots (inventory, stats, advancements) are queried from the mod on join and every
``planner.snapshot_interval_s`` for online players; the last one is stored per player and
feeds ``has_items`` conditions and the planner.

When the mod reports a ``gap`` (events it could not deliver), the ledger may be short. Vanilla
``ServerStatsCounter`` values are authoritative for the same activities, so on the next
snapshot after a gap the shortfall ``Δstats − Δledger`` since the previous sync is credited to
the ledger for event types CultAgent is subscribed to. Credits are never negative, and they are
only applied when a gap was recorded after the previous sync, so normal operation (where the
ledger deliberately excludes creative-mode or dropped-item pickups) is never "corrected".
"""

from __future__ import annotations

import sqlite3
from typing import Any

from cultagent.automation import ledger
from cultagent.automation.events import metric_name
from cultagent.automation.store import dumps, kv_get, kv_set

#: Vanilla stat category -> bridge event type whose ledger metric it mirrors.
STAT_EVENTS = {
    "picked_up": "item_collected",
    "mined": "block_broken",
    "crafted": "item_crafted",
    "killed": "entity_killed",
}
MAX_SNAPSHOT_BYTES = 512 * 1024


def _key(player_uuid: str) -> str:
    return f"stats_sync:{player_uuid}"


def store_snapshot(
    conn: sqlite3.Connection, player_uuid: str, snapshot: dict[str, Any], now: float
) -> None:
    blob = dumps(snapshot)
    if len(blob) > MAX_SNAPSHOT_BYTES:
        blob = dumps({k: v for k, v in snapshot.items() if k != "stats"})
    conn.execute(
        "UPDATE player SET last_snapshot_json=?, snapshot_at=? WHERE player_uuid=?",
        (blob, now, player_uuid),
    )


def _ledger_values(conn: sqlite3.Connection, player_uuid: str) -> dict[str, int]:
    """Every per-subject ledger counter of the stat-mirrored event types."""
    out: dict[str, int] = {}
    for event_type in STAT_EVENTS.values():
        for metric, value in conn.execute(
            "SELECT metric, value FROM player_metric WHERE player_uuid=? AND metric LIKE ?",
            (player_uuid, f"{event_type}:%"),
        ):
            if not metric.endswith(":*"):
                out[metric] = int(value)
    return out


def stats_sync(
    conn: sqlite3.Connection,
    player_uuid: str,
    snapshot: dict[str, Any],
    now: float,
    *,
    subscribed: set[str],
) -> dict[str, Any]:
    """Store the snapshot; credit gap shortfalls; remember the sync point. Returns credits."""
    store_snapshot(conn, player_uuid, snapshot, now)
    stats = snapshot.get("stats") or {}
    if not isinstance(stats, dict):
        return {"credited": {}}
    previous = kv_get(conn, _key(player_uuid))
    credited: dict[str, int] = {}
    if previous is not None:
        gap_since = conn.execute(
            "SELECT COUNT(*) FROM gap WHERE created_at>=?", (float(previous.get("at", 0)),)
        ).fetchone()[0]
        if gap_since:
            prev_stats = previous.get("stats") or {}
            prev_ledger = previous.get("ledger") or {}
            # Only types counted continuously since the previous sync can be compared.
            both = subscribed & set(previous.get("subscribed") or [])
            for category, event_type in STAT_EVENTS.items():
                if event_type not in both:
                    continue
                for subject, raw in (stats.get(category) or {}).items():
                    metric = metric_name(event_type, str(subject))
                    d_stats = int(raw) - int((prev_stats.get(category) or {}).get(subject, 0))
                    d_ledger = ledger.value(conn, player_uuid, metric) - int(
                        prev_ledger.get(metric, 0)
                    )
                    missing = d_stats - d_ledger
                    if missing > 0:
                        ledger.apply(
                            conn,
                            player_uuid,
                            [
                                (metric, missing, "add"),
                                (metric_name(event_type, None), missing, "add"),
                            ],
                            now,
                        )
                        credited[metric] = missing
    kv_set(
        conn,
        _key(player_uuid),
        {
            "at": now,
            "stats": {c: stats.get(c) or {} for c in STAT_EVENTS},
            "ledger": _ledger_values(conn, player_uuid),
            "subscribed": sorted(subscribed),
        },
    )
    return {"credited": credited}


def mark_gaps_reconciled(conn: sqlite3.Connection, now: float) -> int:
    cur = conn.execute("UPDATE gap SET reconciled=1 WHERE reconciled=0 AND created_at<=?", (now,))
    return cur.rowcount


def prune_events(conn: sqlite3.Connection, cutoff_ms: int) -> int:
    """Raw event retention (default 30 days). Ledger, executions and missions are kept."""
    cur = conn.execute("DELETE FROM event WHERE ts<?", (cutoff_ms,))
    return cur.rowcount


def stale_online_players(conn: sqlite3.Connection, older_than: float, limit: int = 20) -> list[str]:
    return [
        r[0]
        for r in conn.execute(
            "SELECT player_uuid FROM player WHERE online=1 AND (snapshot_at IS NULL OR "
            "snapshot_at<?) ORDER BY snapshot_at LIMIT ?",
            (older_than, limit),
        )
    ]
