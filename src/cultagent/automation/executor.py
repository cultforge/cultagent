"""Execution engine: state machine, retries, deferral, durability (plan §4.6).

```
PENDING ─dispatch─► DISPATCHED ─applied─► APPLIED ─durable─► COMPLETED
   ▲                   │  └─failed(retryable)─► RETRY_WAIT ─backoff─┘
   │   timeout/disconnect                      FAILED (permanent / attempts exhausted)
   └── DEFERRED (player offline / inventory full) ◄─┘           CANCELLED (rule disabled/admin)
```

* Actions of one execution run sequentially; ``action_key = exec_id:index``.
* Every transition is one transaction on the store's writer thread.
* After a reconnect every dispatched-or-applied-but-not-durable action is re-dispatched with
  the **same key**: the mod's player-file marker turns it into ``already_applied`` or applies it
  again if a crash erased both the marker and the items (they are saved atomically together).
* With no bridge session nothing is dispatched and nothing is reported as success.
"""

from __future__ import annotations

import asyncio
import json
import logging
import random
import sqlite3
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

from cultagent.automation.bridge import protocol
from cultagent.automation.config import ExecutorSettings
from cultagent.automation.rules.engine import PLAYER_DURABLE_KINDS
from cultagent.automation.store import AutomationStore, dumps

logger = logging.getLogger("cultagent.automation.executor")

DONE_ACTION_STATES = ("APPLIED", "DURABLE", "SKIPPED")
DISPATCHABLE_EXEC_STATES = ("PENDING", "RETRY_WAIT", "DEFERRED")
TERMINAL_EXEC_STATES = ("COMPLETED", "FAILED", "CANCELLED")

SendFn = Callable[[dict[str, Any]], Awaitable[None]]
FaultFn = Callable[[str], None]


class SimulatedCrash(RuntimeError):
    """Raised by test fault hooks to abort the agent mid-operation."""


@dataclass
class Claimed:
    action_key: str
    exec_id: str
    kind: str
    player_uuid: str
    params: dict[str, Any]


@dataclass
class Transition:
    """What a store transaction changed (for audit/notifications)."""

    completed: list[dict[str, Any]] = field(default_factory=list)
    failed: list[dict[str, Any]] = field(default_factory=list)
    deferred: list[dict[str, Any]] = field(default_factory=list)


def backoff_delay(attempts: int, base: float, max_delay: float, rng: random.Random) -> float:
    raw = min(max_delay, base * (2 ** max(0, attempts - 1)))
    return raw * (0.5 + rng.random() / 2)


# --- transactions (run on the writer thread) ---------------------------------------------


def _next_action(conn: sqlite3.Connection, exec_id: str) -> sqlite3.Row | None:
    marks = ",".join("?" * len(DONE_ACTION_STATES))
    return conn.execute(
        f"SELECT * FROM execution_action WHERE exec_id=? AND state NOT IN ({marks}) "
        "ORDER BY idx LIMIT 1",
        (exec_id, *DONE_ACTION_STATES),
    ).fetchone()


def _finish_or_advance(conn: sqlite3.Connection, exec_id: str, now: float, out: Transition) -> str:
    """Set the execution state from its actions; returns the new state."""
    rows = conn.execute(
        "SELECT kind, state FROM execution_action WHERE exec_id=? ORDER BY idx", (exec_id,)
    ).fetchall()
    states = [r["state"] for r in rows]
    if any(s not in DONE_ACTION_STATES for s in states):
        state = "PENDING"
        conn.execute(
            "UPDATE execution SET state='PENDING', next_attempt_at=?, updated_at=? "
            "WHERE exec_id=?",
            (now, now, exec_id),
        )
        return state
    if all(s in ("DURABLE", "SKIPPED") for s in states):
        conn.execute(
            "UPDATE execution SET state='COMPLETED', failure_code=NULL, next_attempt_at=NULL, "
            "updated_at=? WHERE exec_id=?",
            (now, exec_id),
        )
        row = conn.execute("SELECT * FROM execution WHERE exec_id=?", (exec_id,)).fetchone()
        out.completed.append(
            {
                "exec_id": exec_id,
                "rule_id": row["rule_id"],
                "revision": row["revision"],
                "player_uuid": row["player_uuid"],
                "ordinal": row["ordinal"],
                "source": row["source"],
                "kinds": [r["kind"] for r in rows],
                "params": [
                    json.loads(p[0])
                    for p in conn.execute(
                        "SELECT params_json FROM execution_action WHERE exec_id=? ORDER BY idx",
                        (exec_id,),
                    )
                ],
            }
        )
        return "COMPLETED"
    conn.execute(
        "UPDATE execution SET state='APPLIED', next_attempt_at=NULL, updated_at=? "
        "WHERE exec_id=?",
        (now, exec_id),
    )
    return "APPLIED"


def claim_dispatchable(
    conn: sqlite3.Connection, now: float, capacity: int, inflight: frozenset[str]
) -> list[Claimed]:
    if capacity <= 0:
        return []
    marks = ",".join("?" * len(DISPATCHABLE_EXEC_STATES))
    rows = conn.execute(
        f"SELECT exec_id, player_uuid FROM execution WHERE state IN ({marks}) "
        "AND next_attempt_at IS NOT NULL AND next_attempt_at<=? "
        "ORDER BY next_attempt_at, created_at LIMIT ?",
        (*DISPATCHABLE_EXEC_STATES, now, capacity * 2),
    ).fetchall()
    claimed: list[Claimed] = []
    for row in rows:
        if len(claimed) >= capacity:
            break
        action = _next_action(conn, row["exec_id"])
        if action is None:
            _finish_or_advance(conn, row["exec_id"], now, Transition())
            continue
        if action["action_key"] in inflight:
            continue
        conn.execute(
            "UPDATE execution_action SET state='DISPATCHED', attempts=attempts+1, updated_at=? "
            "WHERE action_key=?",
            (now, action["action_key"]),
        )
        conn.execute(
            "UPDATE execution SET state='DISPATCHED', updated_at=? WHERE exec_id=?",
            (now, row["exec_id"]),
        )
        claimed.append(
            Claimed(
                action_key=action["action_key"],
                exec_id=row["exec_id"],
                kind=action["kind"],
                player_uuid=row["player_uuid"],
                params=json.loads(action["params_json"]),
            )
        )
    return claimed


def apply_result(
    conn: sqlite3.Connection,
    result: protocol.ActionResult,
    now: float,
    *,
    retry_base_s: float,
    deferred_retry_s: float,
    rng: random.Random,
) -> Transition:
    out = Transition()
    action = conn.execute(
        "SELECT * FROM execution_action WHERE action_key=?", (result.key,)
    ).fetchone()
    if action is None:
        logger.debug("result for unknown action key ignored")
        return out
    exec_row = conn.execute(
        "SELECT * FROM execution WHERE exec_id=?", (action["exec_id"],)
    ).fetchone()
    if exec_row is None or exec_row["state"] in TERMINAL_EXEC_STATES and action["state"] in (
        "DURABLE",
        "SKIPPED",
    ):
        return out
    exec_id = exec_row["exec_id"]
    result_json = dumps(
        {"status": result.status, "code": result.code, "detail": result.detail}
    )
    if result.status in ("applied", "already_applied"):
        durable_now = result.durable or action["kind"] not in PLAYER_DURABLE_KINDS
        new_state = "DURABLE" if durable_now or action["durable"] else "APPLIED"
        conn.execute(
            "UPDATE execution_action SET state=?, durable=?, result_json=?, updated_at=? "
            "WHERE action_key=?",
            (new_state, 1 if new_state == "DURABLE" else 0, result_json, now, result.key),
        )
        if exec_row["state"] not in TERMINAL_EXEC_STATES:
            _finish_or_advance(conn, exec_id, now, out)
        return out
    if result.status == "deferred":
        retry_at = None if result.code == "player_offline" else now + deferred_retry_s
        conn.execute(
            "UPDATE execution_action SET state='PENDING', result_json=?, updated_at=? "
            "WHERE action_key=?",
            (result_json, now, result.key),
        )
        conn.execute(
            "UPDATE execution SET state='DEFERRED', failure_code=?, next_attempt_at=?, "
            "updated_at=? WHERE exec_id=?",
            (result.code or "deferred", retry_at, now, exec_id),
        )
        out.deferred.append(
            {"exec_id": exec_id, "player_uuid": exec_row["player_uuid"], "code": result.code}
        )
        return out
    # failed
    attempts = int(exec_row["attempts"]) + 1
    detail = dumps(result.detail)[:1000]
    if result.retryable and attempts < int(exec_row["max_attempts"]):
        delay = backoff_delay(attempts, retry_base_s, float(exec_row["max_delay_s"]), rng)
        conn.execute(
            "UPDATE execution_action SET state='PENDING', result_json=?, updated_at=? "
            "WHERE action_key=?",
            (result_json, now, result.key),
        )
        conn.execute(
            "UPDATE execution SET state='RETRY_WAIT', attempts=?, next_attempt_at=?, "
            "failure_code=?, failure_detail=?, updated_at=? WHERE exec_id=?",
            (attempts, now + delay, result.code, detail, now, exec_id),
        )
        return out
    if exec_row["continue_after_failed"]:
        conn.execute(
            "UPDATE execution_action SET state='SKIPPED', result_json=?, updated_at=? "
            "WHERE action_key=?",
            (result_json, now, result.key),
        )
        conn.execute(
            "UPDATE execution SET failure_code=?, failure_detail=? WHERE exec_id=?",
            (result.code, detail, exec_id),
        )
        _finish_or_advance(conn, exec_id, now, out)
        return out
    conn.execute(
        "UPDATE execution_action SET state='FAILED', result_json=?, updated_at=? "
        "WHERE action_key=?",
        (result_json, now, result.key),
    )
    conn.execute(
        "UPDATE execution SET state='FAILED', attempts=?, failure_code=?, failure_detail=?, "
        "next_attempt_at=NULL, updated_at=? WHERE exec_id=?",
        (attempts, result.code or "failed", detail, now, exec_id),
    )
    out.failed.append(
        {"exec_id": exec_id, "rule_id": exec_row["rule_id"], "code": result.code}
    )
    return out


def apply_durable(conn: sqlite3.Connection, keys: list[str], now: float) -> Transition:
    out = Transition()
    touched: set[str] = set()
    for key in keys:
        row = conn.execute(
            "SELECT exec_id, state FROM execution_action WHERE action_key=?", (key,)
        ).fetchone()
        if row is None:
            continue
        # Durable implies applied (the result frame may have been lost in a disconnect).
        if row["state"] in ("APPLIED", "DISPATCHED", "PENDING", "DURABLE"):
            conn.execute(
                "UPDATE execution_action SET state='DURABLE', durable=1, updated_at=? "
                "WHERE action_key=?",
                (now, key),
            )
            touched.add(row["exec_id"])
    for exec_id in sorted(touched):
        state = conn.execute(
            "SELECT state FROM execution WHERE exec_id=?", (exec_id,)
        ).fetchone()
        if state is not None and state[0] not in TERMINAL_EXEC_STATES:
            # Only re-derive when no action is mid-flight (avoid double dispatch).
            inflight = conn.execute(
                "SELECT 1 FROM execution_action WHERE exec_id=? AND state='DISPATCHED'",
                (exec_id,),
            ).fetchone()
            if inflight is None:
                _finish_or_advance(conn, exec_id, now, out)
    return out


def reset_for_reconnect(conn: sqlite3.Connection, now: float) -> int:
    """New session: re-dispatch everything in flight or applied-but-not-durable."""
    cur = conn.execute(
        "UPDATE execution_action SET state='PENDING', updated_at=? "
        "WHERE state IN ('DISPATCHED','APPLIED')",
        (now,),
    )
    conn.execute(
        "UPDATE execution SET state='PENDING', next_attempt_at=?, updated_at=? "
        "WHERE state IN ('DISPATCHED','APPLIED')",
        (now, now),
    )
    return cur.rowcount


def mark_timeout(
    conn: sqlite3.Connection, key: str, now: float, *, retry_base_s: float, rng: random.Random
) -> Transition:
    out = Transition()
    row = conn.execute(
        "SELECT a.exec_id, a.state, e.attempts, e.max_attempts, e.max_delay_s "
        "FROM execution_action a JOIN execution e ON e.exec_id=a.exec_id WHERE a.action_key=?",
        (key,),
    ).fetchone()
    if row is None or row["state"] != "DISPATCHED":
        return out
    attempts = int(row["attempts"]) + 1
    conn.execute(
        "UPDATE execution_action SET state='PENDING', updated_at=? WHERE action_key=?",
        (now, key),
    )
    if attempts >= int(row["max_attempts"]):
        conn.execute(
            "UPDATE execution SET state='FAILED', attempts=?, failure_code='timeout', "
            "next_attempt_at=NULL, updated_at=? WHERE exec_id=?",
            (attempts, now, row["exec_id"]),
        )
        out.failed.append({"exec_id": row["exec_id"], "code": "timeout"})
        return out
    delay = backoff_delay(attempts, retry_base_s, float(row["max_delay_s"]), rng)
    conn.execute(
        "UPDATE execution SET state='RETRY_WAIT', attempts=?, failure_code='timeout', "
        "next_attempt_at=?, updated_at=? WHERE exec_id=?",
        (attempts, now + delay, now, row["exec_id"]),
    )
    return out


def undefer_player(conn: sqlite3.Connection, player_uuid: str, now: float) -> int:
    cur = conn.execute(
        "UPDATE execution SET state='PENDING', next_attempt_at=?, updated_at=? "
        "WHERE player_uuid=? AND state='DEFERRED'",
        (now, now, player_uuid),
    )
    return cur.rowcount


def admin_retry(conn: sqlite3.Connection, exec_id: str, now: float) -> dict[str, Any]:
    row = conn.execute("SELECT state FROM execution WHERE exec_id=?", (exec_id,)).fetchone()
    if row is None:
        raise KeyError(f"unknown execution: {exec_id}")
    if row[0] not in ("FAILED", "CANCELLED", "DEFERRED", "RETRY_WAIT"):
        raise ValueError(f"execution is {row[0]}; only FAILED/CANCELLED/DEFERRED can be retried")
    conn.execute(
        "UPDATE execution_action SET state='PENDING', updated_at=? "
        "WHERE exec_id=? AND state IN ('FAILED','PENDING','DISPATCHED')",
        (now, exec_id),
    )
    conn.execute(
        "UPDATE execution SET state='PENDING', attempts=0, next_attempt_at=?, "
        "failure_code=NULL, failure_detail=NULL, updated_at=? WHERE exec_id=?",
        (now, now, exec_id),
    )
    return {"exec_id": exec_id, "previous_state": row[0], "state": "PENDING"}


def admin_cancel(conn: sqlite3.Connection, exec_id: str, now: float) -> dict[str, Any]:
    row = conn.execute("SELECT state FROM execution WHERE exec_id=?", (exec_id,)).fetchone()
    if row is None:
        raise KeyError(f"unknown execution: {exec_id}")
    applied = conn.execute(
        "SELECT 1 FROM execution_action WHERE exec_id=? AND state IN "
        "('APPLIED','DURABLE','DISPATCHED')",
        (exec_id,),
    ).fetchone()
    if row[0] in TERMINAL_EXEC_STATES or applied is not None:
        raise ValueError(f"execution is {row[0]} or has dispatched/applied actions; cannot cancel")
    conn.execute(
        "UPDATE execution SET state='CANCELLED', failure_code='admin_cancel', "
        "next_attempt_at=NULL, updated_at=? WHERE exec_id=?",
        (now, exec_id),
    )
    return {"exec_id": exec_id, "previous_state": row[0], "state": "CANCELLED"}


# --- async driver ----------------------------------------------------------------------


class Executor:
    """Per-server executor. ``attach``/``detach`` follow the bridge session."""

    def __init__(
        self,
        server_id: str,
        store: AutomationStore,
        settings: ExecutorSettings,
        *,
        on_transition: Callable[[Transition], Awaitable[None]] | None = None,
        faults: FaultFn | None = None,
        clock: Callable[[], float] = time.time,
        rng: random.Random | None = None,
    ) -> None:
        self.server_id = server_id
        self.store = store
        self.settings = settings
        self.on_transition = on_transition
        self.faults = faults
        self.clock = clock
        self.rng = rng or random.Random()
        self._send: SendFn | None = None
        self._inflight: dict[str, float] = {}
        self._wake = asyncio.Event()
        self._lock = asyncio.Lock()

    def _fault(self, point: str) -> None:
        if self.faults is not None:
            self.faults(point)

    @property
    def connected(self) -> bool:
        return self._send is not None

    @property
    def inflight(self) -> int:
        return len(self._inflight)

    def wake(self) -> None:
        self._wake.set()

    async def attach(self, send: SendFn) -> int:
        self._inflight.clear()
        reset = await self.store.write(reset_for_reconnect, self.clock())
        self._send = send
        self.wake()
        return reset

    def detach(self) -> None:
        self._send = None
        self._inflight.clear()

    async def _emit(self, transition: Transition) -> None:
        if self.on_transition and (
            transition.completed or transition.failed or transition.deferred
        ):
            await self.on_transition(transition)

    async def pump(self) -> int:
        """Dispatch as many ready actions as capacity allows. Returns the number sent."""
        async with self._lock:
            send = self._send
            if send is None:
                return 0
            capacity = self.settings.max_inflight_per_server - len(self._inflight)
            self._fault("before_claim")
            claimed = await self.store.write(
                claim_dispatchable, self.clock(), capacity, frozenset(self._inflight)
            )
            self._fault("after_claim")
            deadline_ms = int(self.settings.action_deadline_s * 1000)
            sent = 0
            for item in claimed:
                if self._send is not send:
                    break  # session replaced mid-pump; reset_for_reconnect re-queues
                self._inflight[item.action_key] = self.clock() + self.settings.action_deadline_s
                params = dict(item.params)
                await send(
                    protocol.action(
                        item.action_key, item.kind, item.player_uuid, params, deadline_ms
                    )
                )
                sent += 1
                self._fault("after_dispatch")
            return sent

    async def handle_result(self, result: protocol.ActionResult) -> None:
        self._inflight.pop(result.key, None)
        self._fault("before_result_commit")
        transition = await self.store.write(
            apply_result,
            result,
            self.clock(),
            retry_base_s=self.settings.retry_base_s,
            deferred_retry_s=self.settings.deferred_retry_s,
            rng=self.rng,
        )
        self._fault("after_result_commit")
        await self._emit(transition)
        self.wake()

    async def handle_durable(self, keys: list[str]) -> None:
        self._fault("before_durable_commit")
        transition = await self.store.write(apply_durable, list(keys), self.clock())
        self._fault("after_durable_commit")
        await self._emit(transition)
        self.wake()

    async def player_joined(self, player_uuid: str) -> None:
        count = await self.store.write(undefer_player, player_uuid, self.clock())
        if count:
            self.wake()

    async def check_timeouts(self) -> None:
        now = self.clock()
        expired = [k for k, deadline in self._inflight.items() if deadline <= now]
        for key in expired:
            self._inflight.pop(key, None)
            transition = await self.store.write(
                mark_timeout, key, now, retry_base_s=self.settings.retry_base_s, rng=self.rng
            )
            await self._emit(transition)

    async def run(self, stop: asyncio.Event) -> None:
        while not stop.is_set():
            try:
                await self.check_timeouts()
                await self.pump()
            except SimulatedCrash:
                raise
            except Exception:
                logger.exception("executor loop error for %s", self.server_id)
            self._wake.clear()
            try:
                await asyncio.wait_for(self._wake.wait(), timeout=1.0)
            except TimeoutError:
                pass
