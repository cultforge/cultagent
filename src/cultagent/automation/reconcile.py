"""World-rollback reconciliation (plan §4.8 last rows, ``automation.executions.reconcile``).

A backup restore (or a crash before a save) can erase rewards that CultAgent already
recorded as ``COMPLETED``. The ledger is kept and nothing is re-issued automatically; this
admin action asks the mod which idempotency markers still exist for online players and
re-dispatches exactly the actions whose markers vanished (same keys, so a marker that is
present makes any re-dispatch a no-op).
"""

from __future__ import annotations

import sqlite3
from typing import TYPE_CHECKING, Any

from cultagent.automation.rules.engine import PLAYER_DURABLE_KINDS

if TYPE_CHECKING:
    from cultagent.automation.runtime import ServerAutomation

CHUNK = 200
#: CultBridge prunes markers older than 30 days and keeps at most 512 per player
#: (`Markers.MAX_AGE_MS` / `MAX_ENTRIES`). A missing marker outside that horizon means
#: "pruned", not "erased by a rollback", so reconcile never looks past it (with a margin).
MARKER_HORIZON_S = 29 * 86400
MARKER_MAX_KEYS = 500


def completed_player_keys(
    conn: sqlite3.Connection, player_uuid: str, now: float | None = None
) -> list[str]:
    marks = ",".join("?" * len(PLAYER_DURABLE_KINDS))
    since = (now - MARKER_HORIZON_S) if now is not None else 0.0
    rows = conn.execute(
        "SELECT a.action_key FROM execution_action a JOIN execution e "
        "ON e.exec_id=a.exec_id WHERE e.player_uuid=? AND e.state='COMPLETED' "
        f"AND a.state='DURABLE' AND a.kind IN ({marks}) AND a.updated_at>=? "
        "ORDER BY a.updated_at DESC LIMIT ?",
        (player_uuid, *sorted(PLAYER_DURABLE_KINDS), since, MARKER_MAX_KEYS),
    )
    return sorted(row[0] for row in rows)


def mark_redispatch(conn: sqlite3.Connection, keys: list[str], now: float) -> list[str]:
    exec_ids: set[str] = set()
    for key in keys:
        row = conn.execute(
            "SELECT exec_id FROM execution_action WHERE action_key=?", (key,)
        ).fetchone()
        if row is None:
            continue
        conn.execute(
            "UPDATE execution_action SET state='PENDING', durable=0, updated_at=? "
            "WHERE action_key=?",
            (now, key),
        )
        exec_ids.add(row[0])
    for exec_id in exec_ids:
        conn.execute(
            "UPDATE execution SET state='PENDING', next_attempt_at=?, failure_code="
            "'rollback_reconcile', updated_at=? WHERE exec_id=?",
            (now, now, exec_id),
        )
    return sorted(exec_ids)


async def reconcile_markers(runtime: ServerAutomation) -> dict[str, Any]:
    online = await runtime.query("online_players", {})
    # The mod answers [{uuid,name,gm,dim}]; plain uuid strings are accepted too.
    players = [
        str(p.get("uuid") if isinstance(p, dict) else p) for p in online.get("players") or []
    ]
    checked = 0
    redispatched: list[str] = []
    for player_uuid in players:
        keys = await runtime.store.read(completed_player_keys, player_uuid, runtime.clock())
        for start in range(0, len(keys), CHUNK):
            chunk = keys[start : start + CHUNK]
            answer = await runtime.query("marker_check", {"player": player_uuid, "keys": chunk})
            checked += len(chunk)
            missing = [k for k in answer.get("missing") or [] if k in chunk]
            if missing:
                redispatched += await runtime.store.write(mark_redispatch, missing, runtime.clock())
    if redispatched:
        runtime.executor.wake()
    runtime.rollback = None if runtime.rollback is None else {**runtime.rollback, "reconciled": True}
    return {"players": len(players), "checked": checked, "redispatched": redispatched}
