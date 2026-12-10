"""Rule evaluation: events -> deterministic executions (plan §4.5 semantics, §4.6 ids).

Everything here runs inside the ingest transaction, so the ledger update, the progress row
and the execution insert commit together (or not at all).
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from dataclasses import dataclass, field
from typing import Any

from cultagent.automation import ledger
from cultagent.automation.events import Event
from cultagent.automation.rules.compile import (
    CompiledRule,
    EvalContext,
    action_params,
    evaluate,
)
from cultagent.automation.rules.schema import Rule, parse_duration
from cultagent.automation.store import dumps

#: Action kinds whose effect is protected by a player-file marker and therefore only
#: complete once the mod reports the marker durable.
PLAYER_DURABLE_KINDS = frozenset({"give_items", "remove_items", "add_xp", "set_xp_level"})


def exec_id_for(server_id: str, rule_id: str, player_uuid: str, ordinal: int) -> str:
    """``sha256(server_id | rule_id | player_uuid | ordinal)[:24]`` (plan §4.5)."""
    raw = f"{server_id}|{rule_id}|{player_uuid}|{ordinal}".encode()
    return "ex_" + hashlib.sha256(raw).hexdigest()[:24]


@dataclass
class EngineOutcome:
    executions: list[str] = field(default_factory=list)
    alerts: list[dict[str, Any]] = field(default_factory=list)


@dataclass
class ProgressRow:
    baseline_value: int
    baseline_completions: int
    completions: int
    last_completed_at: float | None
    exists: bool


def read_progress(conn: sqlite3.Connection, rule_id: str, player_uuid: str) -> ProgressRow:
    row = conn.execute(
        "SELECT baseline_json, completions, last_completed_at FROM rule_progress "
        "WHERE rule_id=? AND player_uuid=?",
        (rule_id, player_uuid),
    ).fetchone()
    if row is None:
        return ProgressRow(0, 0, 0, None, False)
    base = json.loads(row[0])
    return ProgressRow(
        int(base.get("value", 0)),
        int(base.get("completions", 0)),
        int(row[1]),
        row[2],
        True,
    )


def write_progress(
    conn: sqlite3.Connection, rule_id: str, player_uuid: str, row: ProgressRow
) -> None:
    conn.execute(
        "INSERT INTO rule_progress(rule_id, player_uuid, baseline_json, completions, "
        "last_completed_at) VALUES(?,?,?,?,?) ON CONFLICT(rule_id, player_uuid) DO UPDATE SET "
        "baseline_json=excluded.baseline_json, completions=excluded.completions, "
        "last_completed_at=excluded.last_completed_at",
        (
            rule_id,
            player_uuid,
            dumps({"value": row.baseline_value, "completions": row.baseline_completions}),
            row.completions,
            row.last_completed_at,
        ),
    )


def create_execution(
    conn: sqlite3.Connection,
    *,
    server_id: str,
    rule_id: str,
    revision: int,
    player_uuid: str,
    ordinal: int,
    actions: list[tuple[str, dict[str, Any]]],
    now: float,
    trigger_stream: str | None = None,
    trigger_seq: int | None = None,
    max_attempts: int = 10,
    max_delay_s: float = 600.0,
    continue_after_failed: bool = False,
    source: str = "rule",
) -> str | None:
    """Insert an execution + its actions. Returns the id, or ``None`` if it already existed."""
    exec_id = exec_id_for(server_id, rule_id, player_uuid, ordinal)
    cur = conn.execute(
        "INSERT OR IGNORE INTO execution(exec_id, rule_id, revision, player_uuid, ordinal, "
        "trigger_stream, trigger_seq, state, attempts, next_attempt_at, created_at, updated_at, "
        "max_attempts, max_delay_s, continue_after_failed, source) "
        "VALUES(?,?,?,?,?,?,?, 'PENDING', 0, ?, ?, ?, ?, ?, ?, ?)",
        (
            exec_id,
            rule_id,
            revision,
            player_uuid,
            ordinal,
            trigger_stream,
            trigger_seq,
            now,
            now,
            now,
            max_attempts,
            max_delay_s,
            1 if continue_after_failed else 0,
            source,
        ),
    )
    if cur.rowcount == 0:
        return None
    for idx, (kind, params) in enumerate(actions):
        conn.execute(
            "INSERT INTO execution_action(action_key, exec_id, idx, kind, params_json, state, "
            "attempts, durable, updated_at) VALUES(?,?,?,?,?, 'PENDING', 0, 0, ?)",
            (f"{exec_id}:{idx}", exec_id, idx, kind, dumps(params), now),
        )
    return exec_id


def _circuit_open(
    conn: sqlite3.Connection, rule_id: str, rule: Rule, due: int, now: float
) -> bool:
    recent = conn.execute(
        "SELECT COUNT(*) FROM execution WHERE rule_id=? AND created_at>=?",
        (rule_id, now - 60.0),
    ).fetchone()[0]
    return int(recent) + due > rule.limits.max_executions_per_minute


def pause_rule(conn: sqlite3.Connection, rule_id: str, reason: str, now: float) -> None:
    conn.execute(
        "UPDATE rule SET state='paused', state_reason=?, updated_at=? WHERE rule_id=?",
        (reason, now, rule_id),
    )


def evaluate_rule(
    conn: sqlite3.Connection,
    *,
    server_id: str,
    compiled: CompiledRule,
    event: Event,
    player_uuid: str,
    player_name: str | None,
    gamemode: str | None,
    op_level: int | None,
    dimension: str | None,
    now: float,
    snapshot: dict[str, Any] | None = None,
) -> EngineOutcome:
    rule = compiled.rule
    outcome = EngineOutcome()
    row = read_progress(conn, compiled.rule_id, player_uuid)
    value = ledger.sum_metrics(conn, player_uuid, compiled.metrics)
    baseline = 0 if rule.progress.baseline == "all_time" else row.baseline_value
    progress = max(0, value - baseline)
    since_baseline = row.completions - row.baseline_completions
    threshold = rule.threshold

    def ctx(progress_value: int) -> EvalContext:
        return EvalContext(
            conn=conn,
            event=event,
            player_uuid=player_uuid,
            progress=progress_value,
            gamemode=gamemode,
            op_level=op_level,
            dimension=dimension,
            last_completed_at=row.last_completed_at,
            now=now,
            snapshot=snapshot,
        )

    due = 0
    if rule.repeat.mode == "once":
        if since_baseline < 1 and evaluate(rule.when, ctx(progress)):
            due = 1
    else:
        owed = progress // threshold - since_baseline
        remaining = progress - since_baseline * threshold
        if owed > 0 and evaluate(rule.when, ctx(remaining)):
            due = min(owed, rule.repeat.max_burst)
            if rule.repeat.max_per_player is not None:
                due = min(due, rule.repeat.max_per_player - row.completions)
            if rule.repeat.cooldown is not None:
                window = parse_duration(rule.repeat.cooldown)
                if row.last_completed_at is not None and now - row.last_completed_at < window:
                    due = 0
                else:
                    due = min(due, 1)
    if due <= 0:
        return outcome

    if _circuit_open(conn, compiled.rule_id, rule, due, now):
        pause_rule(conn, compiled.rule_id, "circuit_breaker", now)
        outcome.alerts.append(
            {
                "operation": "automation.rule.circuit_breaker",
                "rule_id": compiled.rule_id,
                "limit_per_minute": rule.limits.max_executions_per_minute,
            }
        )
        return outcome

    actions = action_params(rule, player_uuid=player_uuid, player_name=player_name, count=progress)
    retry = rule.on_failure.retry
    for k in range(1, due + 1):
        exec_id = create_execution(
            conn,
            server_id=server_id,
            rule_id=compiled.rule_id,
            revision=compiled.revision,
            player_uuid=player_uuid,
            ordinal=row.completions + k,
            actions=actions,
            now=now,
            trigger_stream=event.stream_id,
            trigger_seq=event.seq,
            max_attempts=retry.max_attempts,
            max_delay_s=parse_duration(retry.max_delay),
            continue_after_failed=rule.on_failure.continue_after_failed_action,
            source=compiled.kind,
        )
        if exec_id:
            outcome.executions.append(exec_id)
    row.completions += due
    row.last_completed_at = now
    if rule.repeat.mode == "repeatable" and not rule.repeat.carry_over:
        row.baseline_value = value
        row.baseline_completions = row.completions
    write_progress(conn, compiled.rule_id, player_uuid, row)
    return outcome
