"""Mission persistence and evaluation (runs on the store's writer thread).

Every function takes an open connection inside the caller's transaction, so an assignment's
state change, its reward execution and its upstream report item commit together.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
import uuid
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from cultagent.automation import ledger
from cultagent.automation.events import Event, metric_name
from cultagent.automation.rules.compile import expand_subjects, safe_player_name, substitute
from cultagent.automation.rules.engine import EngineOutcome, create_execution, exec_id_for
from cultagent.automation.rules.schema import GiveItemsSpec, MessageSpec, RemoveItemsSpec
from cultagent.automation.store import dumps, kv_get, kv_set

from .models import OPEN_ASSIGNMENT_STATES, Mission, Objective

# --- compilation ------------------------------------------------------------------------


@dataclass
class CompiledObjective:
    idx: int
    objective: Objective
    subjects: set[str] | None
    metrics: list[str]

    def matches(self, event: Event) -> bool:
        obj = self.objective
        if event.type != obj.event:
            return False
        if obj.event == "level_changed":
            return int(event.data.get("level") or 0) >= int(obj.level_gte or 0)
        if obj.event == "dimension_changed":
            return str(event.data.get("to") or "") == obj.to
        if self.subjects is None:
            return True
        return event.subject in self.subjects


@dataclass
class CompiledMission:
    mission: Mission
    revision: int
    state: str
    objectives: list[CompiledObjective] = field(default_factory=list)

    @property
    def mission_id(self) -> str:
        return self.mission.mission_id

    @property
    def event_types(self) -> set[str]:
        return {o.objective.event for o in self.objectives}


def compile_mission(
    mission: Mission, revision: int, state: str, tags: Mapping[str, set[str]] | None = None
) -> CompiledMission:
    tags = tags or {}
    objectives = []
    for idx, obj in enumerate(mission.objectives):
        subjects = expand_subjects(obj.match, tags) if obj.counted or obj.match.advancement else None
        metrics = (
            sorted(metric_name(obj.event, s) for s in subjects)
            if obj.counted and subjects is not None
            else []
        )
        objectives.append(CompiledObjective(idx, obj, subjects, metrics))
    return CompiledMission(mission, revision, state, objectives)


def _sha(value: Any) -> str:
    return hashlib.sha256(dumps(value).encode("utf-8")).hexdigest()


# --- missions -----------------------------------------------------------------------------


def upsert_mission(
    conn: sqlite3.Connection,
    mission: Mission,
    *,
    state: str,
    now: float,
    reason: str | None = None,
    tags: Mapping[str, set[str]] | None = None,
) -> dict[str, Any]:
    """Insert or update. A changed definition bumps the local revision; completed assignments
    are never touched (their execution id excludes the revision, so no re-award)."""
    definition = mission.model_dump(mode="json")
    row = conn.execute(
        "SELECT revision, definition_json, state FROM mission WHERE mission_id=?",
        (mission.mission_id,),
    ).fetchone()
    ends_at = mission.window.ends_at
    if row is None:
        conn.execute(
            "INSERT INTO mission(mission_id, source, source_ref, revision, definition_json, state, "
            "state_reason, starts_at, ends_at, created_at, updated_at) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            (
                mission.mission_id,
                mission.source,
                str(mission.revision),
                1,
                dumps(definition),
                state,
                reason,
                now,
                ends_at,
                now,
                now,
            ),
        )
        return {"mission_id": mission.mission_id, "revision": 1, "created": True, "state": state}
    old = json.loads(row["definition_json"])
    changed = _sha(old) != _sha(definition)
    revision = int(row["revision"]) + (1 if changed else 0)
    conn.execute(
        "UPDATE mission SET revision=?, definition_json=?, state=?, state_reason=?, ends_at=?, "
        "source_ref=?, updated_at=? WHERE mission_id=?",
        (
            revision,
            dumps(definition),
            state,
            reason,
            ends_at,
            str(mission.revision),
            now,
            mission.mission_id,
        ),
    )
    if changed and _sha(old.get("objectives")) != _sha(definition.get("objectives")):
        # New objectives start counting now for players who have not finished yet.
        compiled = compile_mission(mission, revision, state, tags)
        for arow in conn.execute(
            "SELECT player_uuid FROM mission_assignment WHERE mission_id=? AND state IN "
            "('offered','active')",
            (mission.mission_id,),
        ).fetchall():
            conn.execute(
                "UPDATE mission_assignment SET baseline_json=?, flags_json=NULL, notified_json=NULL "
                "WHERE mission_id=? AND player_uuid=?",
                (
                    dumps(_baseline(conn, compiled, arow[0])),
                    mission.mission_id,
                    arow[0],
                ),
            )
    return {
        "mission_id": mission.mission_id,
        "revision": revision,
        "created": False,
        "changed": changed,
        "state": state,
        "previous_state": row["state"],
    }


def load_mission(conn: sqlite3.Connection, mission_id: str) -> tuple[Mission, dict] | None:
    row = conn.execute("SELECT * FROM mission WHERE mission_id=?", (mission_id,)).fetchone()
    if row is None:
        return None
    mission = Mission.model_validate(json.loads(row["definition_json"]))
    return mission, dict(row)


def list_missions(conn: sqlite3.Connection, state: str | None = None) -> list[dict[str, Any]]:
    sql = (
        "SELECT m.mission_id, m.source, m.revision, m.state, m.state_reason, m.ends_at, "
        "m.definition_json, "
        "(SELECT COUNT(*) FROM mission_assignment a WHERE a.mission_id=m.mission_id "
        " AND a.state IN ('offered','active')) AS open_assignments, "
        "(SELECT COUNT(*) FROM mission_assignment a WHERE a.mission_id=m.mission_id "
        " AND a.state='completed') AS completed "
        "FROM mission m"
    )
    params: tuple[Any, ...] = ()
    if state:
        sql += " WHERE m.state=?"
        params = (state,)
    out = []
    for row in conn.execute(sql + " ORDER BY m.created_at", params):
        d = dict(row)
        definition = json.loads(d.pop("definition_json"))
        d["title"] = definition.get("title")
        d["meta"] = definition.get("meta") or {}
        out.append(d)
    return out


def compiled_missions(
    conn: sqlite3.Connection, tags: Mapping[str, set[str]] | None = None
) -> list[CompiledMission]:
    out = []
    for row in conn.execute(
        "SELECT revision, definition_json, state FROM mission WHERE state='active'"
    ):
        mission = Mission.model_validate(json.loads(row[1]))
        out.append(compile_mission(mission, int(row[0]), row[2], tags))
    return out


def set_mission_state(
    conn: sqlite3.Connection, mission_id: str, state: str, now: float, reason: str | None = None
) -> dict[str, Any]:
    row = conn.execute("SELECT state FROM mission WHERE mission_id=?", (mission_id,)).fetchone()
    if row is None:
        raise KeyError(f"unknown mission: {mission_id}")
    conn.execute(
        "UPDATE mission SET state=?, state_reason=?, updated_at=? WHERE mission_id=?",
        (state, reason, now, mission_id),
    )
    resolved: list[dict[str, Any]] = []
    if state != "active":
        resolved = close_open_assignments(
            conn, mission_id, "expired" if state == "expired" else "withdrawn", now
        )
    return {"mission_id": mission_id, "state": state, "previous": row[0], "resolved": resolved}


def close_open_assignments(
    conn: sqlite3.Connection, mission_id: str, target: str, now: float
) -> list[dict[str, Any]]:
    """A mission that stops being active closes its open assignments (never completed ones)."""
    return [
        resolve_assignment(conn, mission_id, arow[0], target, now, decision_id=arow[1])
        for arow in conn.execute(
            "SELECT player_uuid, decision_id FROM mission_assignment WHERE mission_id=? AND "
            "state IN ('offered','active')",
            (mission_id,),
        ).fetchall()
    ]


# --- assignments ----------------------------------------------------------------------------


def _baseline(conn: sqlite3.Connection, compiled: CompiledMission, player_uuid: str) -> list:
    return [
        ledger.sum_metrics(conn, player_uuid, o.metrics) if o.objective.counted else None
        for o in compiled.objectives
    ]


def open_count(conn: sqlite3.Connection, player_uuid: str, *, source: str | None = None) -> int:
    sql = (
        "SELECT COUNT(*) FROM mission_assignment a JOIN mission m USING(mission_id) "
        "WHERE a.player_uuid=? AND a.state IN ('offered','active')"
    )
    params: tuple[Any, ...] = (player_uuid,)
    if source:
        sql += " AND m.source=?"
        params += (source,)
    return int(conn.execute(sql, params).fetchone()[0])


def offers_since(conn: sqlite3.Connection, player_uuid: str, since: float) -> int:
    return int(
        conn.execute(
            "SELECT COUNT(*) FROM mission_assignment a JOIN mission m USING(mission_id) "
            "WHERE a.player_uuid=? AND a.offered_at>=? AND m.source!='guild'",
            (player_uuid, since),
        ).fetchone()[0]
    )


def assign(
    conn: sqlite3.Connection,
    compiled: CompiledMission,
    player_uuid: str,
    *,
    now: float,
    state: str = "active",
    decision_id: str | None = None,
) -> bool:
    """Create an assignment (once per mission and player). Returns False if one existed."""
    expires = compiled.mission.window.expires_at(now)
    cur = conn.execute(
        "INSERT OR IGNORE INTO mission_assignment(mission_id, player_uuid, state, baseline_json, "
        "offered_at, accepted_at, expires_at, decision_id, flags_json, notified_json) "
        "VALUES(?,?,?,?,?,?,?,?,NULL,NULL)",
        (
            compiled.mission_id,
            player_uuid,
            state,
            dumps(_baseline(conn, compiled, player_uuid)),
            now,
            now if state == "active" else None,
            expires,
            decision_id,
        ),
    )
    if cur.rowcount:
        _report(conn, compiled.mission, player_uuid, state, now, progress=None)
    return bool(cur.rowcount)


def accept(conn: sqlite3.Connection, compiled: CompiledMission, player_uuid: str, now: float) -> bool:
    cur = conn.execute(
        "UPDATE mission_assignment SET state='active', accepted_at=?, baseline_json=? "
        "WHERE mission_id=? AND player_uuid=? AND state='offered'",
        (now, dumps(_baseline(conn, compiled, player_uuid)), compiled.mission_id, player_uuid),
    )
    if cur.rowcount:
        _report(conn, compiled.mission, player_uuid, "active", now, progress=None)
    return bool(cur.rowcount)


def resolve_assignment(
    conn: sqlite3.Connection,
    mission_id: str,
    player_uuid: str,
    state: str,
    now: float,
    *,
    decision_id: str | None = None,
) -> dict[str, Any]:
    conn.execute(
        "UPDATE mission_assignment SET state=?, resolved_at=? WHERE mission_id=? AND "
        "player_uuid=? AND state IN ('offered','active')",
        (state, now, mission_id, player_uuid),
    )
    loaded = load_mission(conn, mission_id)
    if loaded is not None:
        _report(conn, loaded[0], player_uuid, state, now, progress=None)
    return {
        "mission_id": mission_id,
        "player_uuid": player_uuid,
        "state": state,
        "decision_id": decision_id,
    }


def player_assignments(
    conn: sqlite3.Connection, player_uuid: str, states: tuple[str, ...] = OPEN_ASSIGNMENT_STATES
) -> list[dict[str, Any]]:
    marks = ",".join("?" * len(states))
    rows = conn.execute(
        "SELECT a.*, m.definition_json, m.revision, m.source FROM mission_assignment a "
        f"JOIN mission m USING(mission_id) WHERE a.player_uuid=? AND a.state IN ({marks}) "
        "ORDER BY a.offered_at, a.mission_id",
        (player_uuid, *states),
    ).fetchall()
    out = []
    for row in rows:
        d = dict(row)
        mission = Mission.model_validate(json.loads(d.pop("definition_json")))
        compiled = compile_mission(mission, int(d["revision"]), "active")
        d["title"] = mission.title
        d["description"] = mission.description
        d["progress"] = progress(conn, compiled, d)
        if d["state"] == "offered":  # counting starts when the player accepts
            d["progress"] = [{**p, "current": 0} for p in d["progress"]]
        d["meta"] = mission.meta
        out.append(d)
    return out


def progress(
    conn: sqlite3.Connection, compiled: CompiledMission, row: Mapping[str, Any]
) -> list[dict[str, Any]]:
    baseline = json.loads(row.get("baseline_json") or "[]")
    flags = json.loads(row.get("flags_json") or "{}")
    out = []
    for o in compiled.objectives:
        target = o.objective.count if o.objective.counted else 1
        if o.objective.counted:
            base = baseline[o.idx] if o.idx < len(baseline) and baseline[o.idx] is not None else 0
            current = max(0, ledger.sum_metrics(conn, row["player_uuid"], o.metrics) - int(base))
        else:
            current = 1 if flags.get(str(o.idx)) else 0
        out.append({"event": o.objective.event, "current": min(current, target), "target": target})
    return out


def _fraction(items: list[dict[str, Any]]) -> float:
    total = sum(i["target"] for i in items) or 1
    return sum(min(i["current"], i["target"]) for i in items) / total


def expire_due(conn: sqlite3.Connection, now: float) -> list[dict[str, Any]]:
    out = []
    for row in conn.execute(
        "SELECT mission_id, player_uuid, decision_id FROM mission_assignment WHERE "
        "state IN ('offered','active') AND expires_at IS NOT NULL AND expires_at<=?",
        (now,),
    ).fetchall():
        out.append(resolve_assignment(conn, row[0], row[1], "expired", now, decision_id=row[2]))
    for row in conn.execute(
        "SELECT mission_id FROM mission WHERE state IN ('active','pending_approval') AND "
        "ends_at IS NOT NULL AND ends_at<=?",
        (now,),
    ).fetchall():
        out.extend(set_mission_state(conn, row[0], "expired", now, "window_ended")["resolved"])
    return out


def unnotified_resolutions(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    """Resolved planner assignments whose outcome the planner has not been told about."""
    return [
        dict(r)
        for r in conn.execute(
            "SELECT mission_id, player_uuid, state, decision_id FROM mission_assignment WHERE "
            "decision_id IS NOT NULL AND planner_notified=0 AND state IN "
            "('completed','expired','abandoned','withdrawn')"
        )
    ]


def mark_planner_notified(conn: sqlite3.Connection, mission_id: str, player_uuid: str) -> None:
    conn.execute(
        "UPDATE mission_assignment SET planner_notified=1 WHERE mission_id=? AND player_uuid=?",
        (mission_id, player_uuid),
    )


# --- rewards and notifications --------------------------------------------------------------


def reward_actions(
    mission: Mission, player_uuid: str, player_name: str | None
) -> list[tuple[str, dict[str, Any]]]:
    values = {"player": safe_player_name(player_name), "player_uuid": player_uuid}
    out: list[tuple[str, dict[str, Any]]] = []
    for action in mission.rewards:
        spec = action.spec
        params = spec.model_dump(mode="json", exclude_none=True)
        if isinstance(spec, MessageSpec):
            params["text"] = substitute(spec.text, values)
        elif isinstance(spec, (GiveItemsSpec, RemoveItemsSpec)):
            params["items"] = [s.model_dump(mode="json") for s in spec.items]
        elif action.kind == "run_command":
            params["command"] = substitute(params["command"], {**values, "player": player_uuid})
        out.append((action.kind, params))
    suffix = " Reward delivered." if mission.rewards else ""
    out.append(
        ("message", {"to": "player", "text": f"Mission complete: {mission.title[:96]}.{suffix}"})
    )
    return out


def notify(
    conn: sqlite3.Connection,
    *,
    server_id: str,
    key: str,
    player_uuid: str,
    text: str,
    now: float,
) -> str | None:
    """Exactly-once player message (deterministic id per key)."""
    return create_execution(
        conn,
        server_id=server_id,
        rule_id=f"notify:{key}"[:200],
        revision=1,
        player_uuid=player_uuid,
        ordinal=1,
        actions=[("message", {"to": "player", "text": text[:256]})],
        now=now,
        max_attempts=5,
        source="notify",
    )


def reply(
    conn: sqlite3.Connection, *, server_id: str, player_uuid: str, lines: list[str], now: float
) -> str | None:
    """Answer a /missions command (one execution, one message per line)."""
    key = uuid.uuid4().hex
    return create_execution(
        conn,
        server_id=server_id,
        rule_id=f"reply:{key}",
        revision=1,
        player_uuid=player_uuid,
        ordinal=1,
        actions=[("message", {"to": "player", "text": line[:256]}) for line in lines[:12]],
        now=now,
        max_attempts=3,
        source="reply",
    )


def complete(
    conn: sqlite3.Connection,
    *,
    server_id: str,
    compiled: CompiledMission,
    row: Mapping[str, Any],
    player_name: str | None,
    now: float,
    items: list[dict[str, Any]],
) -> tuple[str | None, dict[str, Any]]:
    player_uuid = row["player_uuid"]
    exec_id = exec_id_for(server_id, compiled.mission_id, player_uuid, 1)
    created = create_execution(
        conn,
        server_id=server_id,
        rule_id=compiled.mission_id,
        revision=compiled.revision,
        player_uuid=player_uuid,
        ordinal=1,
        actions=reward_actions(compiled.mission, player_uuid, player_name),
        now=now,
        source="mission",
    )
    conn.execute(
        "UPDATE mission_assignment SET state='completed', resolved_at=?, exec_id=?, "
        "reward_status=? WHERE mission_id=? AND player_uuid=?",
        (now, exec_id, "pending", compiled.mission_id, player_uuid),
    )
    _report(conn, compiled.mission, player_uuid, "completed", now, progress=items)
    signal = {
        "signal": "mission_resolved",
        "mission_id": compiled.mission_id,
        "player_uuid": player_uuid,
        "state": "completed",
        "decision_id": row.get("decision_id"),
    }
    return created, signal


def evaluate_event(
    conn: sqlite3.Connection,
    *,
    server_id: str,
    by_type: Mapping[str, list[CompiledMission]],
    event: Event,
    now: float,
) -> EngineOutcome:
    outcome = EngineOutcome()
    candidates = by_type.get(event.type)
    if not candidates or event.player_uuid is None:
        return outcome
    rows = {
        r["mission_id"]: dict(r)
        for r in conn.execute(
            "SELECT * FROM mission_assignment WHERE player_uuid=? AND state='active'",
            (event.player_uuid,),
        )
    }
    if not rows:
        return outcome
    for compiled in candidates:
        row = rows.get(compiled.mission_id)
        if row is None:
            continue
        touched = [o for o in compiled.objectives if o.matches(event)]
        if not touched:
            continue
        flags = json.loads(row.get("flags_json") or "{}")
        for o in touched:
            if not o.objective.counted:
                flags[str(o.idx)] = True
        row["flags_json"] = dumps(flags)
        items = progress(conn, compiled, row)
        notified = set(json.loads(row.get("notified_json") or "[]"))
        if all(i["current"] >= i["target"] for i in items):
            created, signal = complete(
                conn,
                server_id=server_id,
                compiled=compiled,
                row=row,
                player_name=event.player_name,
                now=now,
                items=items,
            )
            if created:
                outcome.executions.append(created)
            outcome.alerts.append(signal)
        elif _fraction(items) >= 0.5 and "50" not in notified:
            notified.add("50")
            summary = ", ".join(f"{i['current']}/{i['target']}" for i in items)
            created = notify(
                conn,
                server_id=server_id,
                key=f"{compiled.mission_id}:50",
                player_uuid=event.player_uuid,
                text=f"Mission {compiled.mission.title[:80]}: halfway there ({summary}).",
                now=now,
            )
            if created:
                outcome.executions.append(created)
        conn.execute(
            "UPDATE mission_assignment SET flags_json=?, notified_json=? WHERE mission_id=? AND "
            "player_uuid=?",
            (row["flags_json"], dumps(sorted(notified)), compiled.mission_id, event.player_uuid),
        )
    return outcome


def mark_reward(conn: sqlite3.Connection, exec_id: str, status: str, now: float) -> None:
    row = conn.execute(
        "SELECT mission_id, player_uuid FROM mission_assignment WHERE exec_id=?", (exec_id,)
    ).fetchone()
    if row is None:
        return
    conn.execute(
        "UPDATE mission_assignment SET reward_status=? WHERE exec_id=?", (status, exec_id)
    )
    loaded = load_mission(conn, row[0])
    if loaded is not None:
        _report(conn, loaded[0], row[1], "completed", now, progress=None, reward_status=status)


# --- upstream report outbox (guild missions) -----------------------------------------------


def _report(
    conn: sqlite3.Connection,
    mission: Mission,
    player_uuid: str,
    state: str,
    now: float,
    *,
    progress: list[dict[str, Any]] | None,
    reward_status: str | None = None,
) -> None:
    if mission.source != "guild":
        return
    name = conn.execute(
        "SELECT last_name FROM player WHERE player_uuid=?", (player_uuid,)
    ).fetchone()
    item: dict[str, Any] = {
        "kind": "progress",
        "mission_id": mission.mission_id,
        "revision": mission.revision,
        "player_uuid": player_uuid,
        "player_name": name[0] if name else None,
        "state": state,
        "at": now,
    }
    if progress is not None:
        item["progress"] = {
            "current": sum(min(i["current"], i["target"]) for i in progress),
            "target": sum(i["target"] for i in progress),
        }
    if state == "completed":
        item["completed_at"] = now
        item["reward_status"] = reward_status or "pending"
    enqueue_report(conn, item, now)


def report_status(
    conn: sqlite3.Connection,
    mission: Mission,
    status: str,
    now: float,
    *,
    reason: str | None = None,
    annotations: dict[str, Any] | None = None,
) -> None:
    if mission.source != "guild":
        return
    enqueue_report(
        conn,
        {
            "kind": "status",
            "mission_id": mission.mission_id,
            "revision": mission.revision,
            "status": status,
            "reason": reason,
            "annotations": annotations or {},
            "at": now,
        },
        now,
    )


def enqueue_report(conn: sqlite3.Connection, item: dict[str, Any], now: float) -> None:
    row = conn.execute(
        "SELECT batch_id, payload_json FROM mission_report_outbox WHERE state='open' "
        "ORDER BY created_at LIMIT 1"
    ).fetchone()
    if row is not None:
        items = json.loads(row[1])
        if len(items) < 200:
            items.append(item)
            conn.execute(
                "UPDATE mission_report_outbox SET payload_json=? WHERE batch_id=?",
                (dumps(items), row[0]),
            )
            return
        conn.execute("UPDATE mission_report_outbox SET state='sealed' WHERE batch_id=?", (row[0],))
    conn.execute(
        "INSERT INTO mission_report_outbox(batch_id, batch_seq, payload_json, state, attempts, "
        "created_at) VALUES(?, 0, ?, 'open', 0, ?)",
        (str(uuid.uuid4()), dumps([item]), now),
    )


def seal_reports(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    """Seal the open batch (assigning its seq) and return every sealed batch, oldest first."""
    for row in conn.execute(
        "SELECT batch_id FROM mission_report_outbox WHERE state='open'"
    ).fetchall():
        seq = int(kv_get(conn, "mission_report_seq", 0)) + 1
        kv_set(conn, "mission_report_seq", seq)
        conn.execute(
            "UPDATE mission_report_outbox SET state='sealed', batch_seq=? WHERE batch_id=?",
            (seq, row[0]),
        )
    return [
        {"batch_id": r[0], "batch_seq": r[1], "items": json.loads(r[2]), "attempts": r[3]}
        for r in conn.execute(
            "SELECT batch_id, batch_seq, payload_json, attempts FROM mission_report_outbox "
            "WHERE state='sealed' ORDER BY batch_seq"
        )
    ]


def report_sent(conn: sqlite3.Connection, batch_id: str) -> None:
    conn.execute("DELETE FROM mission_report_outbox WHERE batch_id=?", (batch_id,))


def report_failed(conn: sqlite3.Connection, batch_id: str, error: str) -> None:
    conn.execute(
        "UPDATE mission_report_outbox SET attempts=attempts+1, last_error=? WHERE batch_id=?",
        (error[:500], batch_id),
    )


def report_backlog(conn: sqlite3.Connection) -> dict[str, int]:
    return {
        r[0]: int(r[1])
        for r in conn.execute("SELECT state, COUNT(*) FROM mission_report_outbox GROUP BY state")
    }
