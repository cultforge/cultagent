"""Rule persistence: immutable revisions, baselines, enable/disable (plan §4.5 "Rule edits")."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Mapping
from typing import Any

from cultagent.automation import ledger
from cultagent.automation.rules.compile import CompiledRule, compile_rule, definition_sha256
from cultagent.automation.rules.engine import ProgressRow, read_progress, write_progress
from cultagent.automation.rules.schema import Rule, parse_rule

CANCELLABLE_STATES = ("PENDING", "DEFERRED", "RETRY_WAIT")


def catalog_tags(conn: sqlite3.Connection) -> dict[str, set[str]]:
    tags: dict[str, set[str]] = {}
    for item_id, tags_json in conn.execute("SELECT item_id, tags_json FROM catalog_item"):
        for tag in json.loads(tags_json or "[]"):
            tags.setdefault(str(tag).lstrip("#"), set()).add(item_id)
    return tags


def catalog_items(conn: sqlite3.Connection) -> set[str]:
    return {row[0] for row in conn.execute("SELECT item_id FROM catalog_item")}


def catalog_problems(rule: Rule, items: set[str], tags: Mapping[str, set[str]]) -> list[str]:
    """Item ids / tags the rule references that the server's catalog does not know."""
    if not items:
        return []
    problems = [f"unknown item {i}" for i in sorted(rule.item_ids()) if i not in items]
    problems += [
        f"unknown tag {t}" for t in (rule.trigger.match.tag or []) if t.lstrip("#") not in tags
    ]
    return problems


def snapshot_baselines(
    conn: sqlite3.Connection, compiled: CompiledRule, *, keep_completions: bool
) -> int:
    """Baseline every known player at their current metric sum ("rule_start").

    Completions are never decremented (ordinals, and so execution ids, must not repeat).
    ``keep_completions=True`` (trigger subject changed) keeps a once-rule completed;
    ``False`` (new rule, or re-created after delete) starts the rule fresh.
    """
    sums = ledger.players_with_metrics(conn, compiled.metrics)
    known = {
        row[0]
        for row in conn.execute(
            "SELECT player_uuid FROM rule_progress WHERE rule_id=?", (compiled.rule_id,)
        )
    }
    once = compiled.rule.repeat.mode == "once"
    touched = 0
    for player_uuid in set(sums) | known:
        row = read_progress(conn, compiled.rule_id, player_uuid)
        base_completions = (
            row.baseline_completions if (keep_completions and once) else row.completions
        )
        write_progress(
            conn,
            compiled.rule_id,
            player_uuid,
            ProgressRow(
                baseline_value=sums.get(player_uuid, 0),
                baseline_completions=base_completions,
                completions=row.completions,
                last_completed_at=row.last_completed_at,
                exists=True,
            ),
        )
        touched += 1
    return touched


def upsert_rule(
    conn: sqlite3.Connection,
    definition: Mapping[str, Any],
    *,
    author: str | None,
    now: float,
) -> dict[str, Any]:
    rule = parse_rule(dict(definition))
    canonical = rule.model_dump(mode="json", by_alias=True, exclude_none=True)
    sha = definition_sha256(canonical)
    tags = catalog_tags(conn)
    problems = catalog_problems(rule, catalog_items(conn), tags)
    existing = conn.execute(
        "SELECT current_revision FROM rule WHERE rule_id=?", (rule.id,)
    ).fetchone()
    rebaselined = False
    if existing is None:
        # A deleted rule keeps its revisions (history), so numbering continues.
        revision = int(
            conn.execute(
                "SELECT COALESCE(MAX(revision), 0) + 1 FROM rule_revision WHERE rule_id=?",
                (rule.id,),
            ).fetchone()[0]
        )
        conn.execute(
            "INSERT INTO rule(rule_id, current_revision, enabled, state, state_reason, "
            "created_by, created_at, updated_at) VALUES(?,?,?,?,?,?,?,?)",
            (
                rule.id,
                revision,
                1 if rule.enabled else 0,
                "invalid" if problems else "active",
                "; ".join(problems) or None,
                author,
                now,
                now,
            ),
        )
        created = True
        previous_trigger = None
    else:
        revision = int(existing[0]) + 1
        prev = conn.execute(
            "SELECT definition_json, sha256 FROM rule_revision WHERE rule_id=? AND revision=?",
            (rule.id, existing[0]),
        ).fetchone()
        if prev is not None and prev[1] == sha:
            return {
                "rule_id": rule.id,
                "revision": int(existing[0]),
                "created": False,
                "unchanged": True,
                "rebaselined": False,
                "sha256": sha,
                "warnings": problems,
            }
        previous_trigger = parse_rule(json.loads(prev[0])).trigger_key() if prev else None
        conn.execute(
            "UPDATE rule SET current_revision=?, enabled=?, state=?, state_reason=?, "
            "updated_at=? WHERE rule_id=?",
            (
                revision,
                1 if rule.enabled else 0,
                "invalid" if problems else "active",
                "; ".join(problems) or None,
                now,
                rule.id,
            ),
        )
        created = False
    conn.execute(
        "INSERT INTO rule_revision(rule_id, revision, definition_json, author, created_at, "
        "sha256) VALUES(?,?,?,?,?,?)",
        (rule.id, revision, json.dumps(canonical, sort_keys=True), author, now, sha),
    )
    compiled = compile_rule(rule, revision, tags)
    if rule.progress.baseline == "rule_start":
        if created:
            snapshot_baselines(conn, compiled, keep_completions=False)
        elif previous_trigger != rule.trigger_key():
            # Changing the trigger subject starts a new baseline; completions are kept so
            # nothing already awarded can be awarded again.
            snapshot_baselines(conn, compiled, keep_completions=True)
            rebaselined = True
    return {
        "rule_id": rule.id,
        "revision": revision,
        "created": created,
        "unchanged": False,
        "rebaselined": rebaselined,
        "sha256": sha,
        "state": "invalid" if problems else "active",
        "warnings": problems,
        "uses_commands": rule.uses_commands,
    }


def load_rule(conn: sqlite3.Connection, rule_id: str) -> tuple[Rule, dict[str, Any]] | None:
    row = conn.execute(
        "SELECT r.rule_id, r.current_revision, r.enabled, r.state, r.state_reason, "
        "r.created_by, r.created_at, r.updated_at, v.definition_json, v.sha256 "
        "FROM rule r JOIN rule_revision v ON v.rule_id=r.rule_id AND "
        "v.revision=r.current_revision WHERE r.rule_id=?",
        (rule_id,),
    ).fetchone()
    if row is None:
        return None
    rule = parse_rule(json.loads(row["definition_json"]))
    meta = {
        "rule_id": row["rule_id"],
        "revision": row["current_revision"],
        "enabled": bool(row["enabled"]),
        "state": row["state"],
        "state_reason": row["state_reason"],
        "created_by": row["created_by"],
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
        "sha256": row["sha256"],
    }
    return rule, meta


def list_rules(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    out = []
    for (rule_id,) in conn.execute("SELECT rule_id FROM rule WHERE kind='rule' ORDER BY rule_id"):
        loaded = load_rule(conn, rule_id)
        if loaded is None:
            continue
        rule, meta = loaded
        meta.update(
            {
                "name": rule.name,
                "trigger": rule.trigger.event,
                "repeat": rule.repeat.mode,
                "actions": rule.action_kinds(),
            }
        )
        out.append(meta)
    return out


def active_compiled_rules(conn: sqlite3.Connection) -> list[CompiledRule]:
    tags = catalog_tags(conn)
    out: list[CompiledRule] = []
    for (rule_id,) in conn.execute(
        "SELECT rule_id FROM rule WHERE enabled=1 AND state='active' AND kind='rule'"
    ):
        loaded = load_rule(conn, rule_id)
        if loaded is None:
            continue
        rule, meta = loaded
        out.append(compile_rule(rule, int(meta["revision"]), tags))
    return out


def cancel_pending(conn: sqlite3.Connection, rule_id: str, now: float, reason: str) -> int:
    """Cancel executions of ``rule_id`` that have not applied any action yet."""
    marks = ",".join("?" * len(CANCELLABLE_STATES))
    cur = conn.execute(
        f"UPDATE execution SET state='CANCELLED', failure_code=?, updated_at=? "
        f"WHERE rule_id=? AND state IN ({marks}) AND NOT EXISTS ("
        "SELECT 1 FROM execution_action a WHERE a.exec_id=execution.exec_id "
        "AND a.state IN ('APPLIED','DURABLE'))",
        (reason, now, rule_id, *CANCELLABLE_STATES),
    )
    return cur.rowcount


def set_enabled(conn: sqlite3.Connection, rule_id: str, enabled: bool, now: float) -> dict[str, Any]:
    row = conn.execute("SELECT state FROM rule WHERE rule_id=?", (rule_id,)).fetchone()
    if row is None:
        raise KeyError(f"unknown rule: {rule_id}")
    state = row[0]
    if enabled and state == "paused":
        state = "active"  # re-enabling clears a circuit-breaker pause
    conn.execute(
        "UPDATE rule SET enabled=?, state=?, state_reason=CASE WHEN ?='active' THEN NULL "
        "ELSE state_reason END, updated_at=? WHERE rule_id=?",
        (1 if enabled else 0, state, state, now, rule_id),
    )
    cancelled = 0 if enabled else cancel_pending(conn, rule_id, now, "rule_disabled")
    return {"rule_id": rule_id, "enabled": enabled, "state": state, "cancelled": cancelled}


def delete_rule(conn: sqlite3.Connection, rule_id: str, now: float) -> dict[str, Any]:
    row = conn.execute("SELECT current_revision FROM rule WHERE rule_id=?", (rule_id,)).fetchone()
    if row is None:
        raise KeyError(f"unknown rule: {rule_id}")
    cancelled = cancel_pending(conn, rule_id, now, "rule_deleted")
    # Revisions, progress and executions are kept for history and exactly-once ids.
    conn.execute("DELETE FROM rule WHERE rule_id=?", (rule_id,))
    return {"rule_id": rule_id, "deleted": True, "cancelled": cancelled}


def reset_progress(
    conn: sqlite3.Connection, rule_id: str, player_uuid: str | None, now: float
) -> dict[str, Any]:
    """Restart counting from now. Past completions stay in history; once-rules may fire again
    with a new ordinal (and so a new execution id)."""
    loaded = load_rule(conn, rule_id)
    if loaded is None:
        raise KeyError(f"unknown rule: {rule_id}")
    rule, meta = loaded
    compiled = compile_rule(rule, int(meta["revision"]), catalog_tags(conn))
    players = (
        [player_uuid]
        if player_uuid
        else [r[0] for r in conn.execute(
            "SELECT player_uuid FROM rule_progress WHERE rule_id=?", (rule_id,)
        )]
    )
    for uuid in players:
        row = read_progress(conn, rule_id, uuid)
        row.baseline_value = ledger.sum_metrics(conn, uuid, compiled.metrics)
        row.baseline_completions = row.completions
        write_progress(conn, rule_id, uuid, row)
    return {"rule_id": rule_id, "players_reset": len(players)}


def revalidate_rules(conn: sqlite3.Connection, now: float) -> list[dict[str, Any]]:
    """After a catalog change: mark rules whose items vanished ``invalid`` (and back)."""
    tags = catalog_tags(conn)
    items = catalog_items(conn)
    changes = []
    for (rule_id,) in conn.execute("SELECT rule_id FROM rule WHERE kind='rule'").fetchall():
        loaded = load_rule(conn, rule_id)
        if loaded is None:
            continue
        rule, meta = loaded
        problems = catalog_problems(rule, items, tags)
        if problems and meta["state"] != "invalid":
            conn.execute(
                "UPDATE rule SET state='invalid', state_reason=?, updated_at=? WHERE rule_id=?",
                ("; ".join(problems), now, rule_id),
            )
            changes.append({"rule_id": rule_id, "state": "invalid", "problems": problems})
        elif not problems and meta["state"] == "invalid":
            conn.execute(
                "UPDATE rule SET state='active', state_reason=NULL, updated_at=? WHERE rule_id=?",
                (now, rule_id),
            )
            changes.append({"rule_id": rule_id, "state": "active"})
    return changes
