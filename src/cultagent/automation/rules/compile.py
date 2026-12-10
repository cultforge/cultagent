"""Rule compilation: metric sets for progress and condition evaluators (plan §4.5)."""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import time
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from cultagent.automation import ledger
from cultagent.automation.events import Event, metric_name
from cultagent.automation.rules.schema import (
    Condition,
    GiveItemsSpec,
    Match,
    MessageSpec,
    RemoveItemsSpec,
    Rule,
    RunCommandSpec,
    parse_duration,
)

_NAME_RE = re.compile(r"^[A-Za-z0-9_]{1,16}$")
_UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
_DAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")

#: Subject-less event types whose progress is a derived counter (see events.metric_updates).
SPECIAL_PROGRESS_METRICS = {
    "player_leave": "sessions",
    "xp_changed": "xp_gained",
    "level_changed": "xp_level_max",
}


def definition_sha256(definition: Mapping[str, Any]) -> str:
    blob = json.dumps(definition, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(blob).hexdigest()


def expand_subjects(match: Match, tags: Mapping[str, set[str]]) -> set[str] | None:
    """Explicit subjects plus tag members; ``None`` means "any subject"."""
    if match.is_any:
        return None
    subjects = set(match.explicit_subjects())
    for tag in match.tag or []:
        subjects.update(tags.get(tag.lstrip("#"), set()))
    return subjects


@dataclass
class CompiledRule:
    rule_id: str
    revision: int
    rule: Rule
    subjects: set[str] | None
    metrics: list[str]
    kind: str = "rule"  # rule | mission
    unresolved_tags: list[str] = field(default_factory=list)

    @property
    def event_type(self) -> str:
        return self.rule.trigger.event

    def matches(self, event: Event) -> bool:
        if event.type != self.event_type:
            return False
        if self.subjects is None:
            return True
        return event.subject in self.subjects


def compile_rule(
    rule: Rule, revision: int, tags: Mapping[str, set[str]] | None = None, *, kind: str = "rule"
) -> CompiledRule:
    tags = tags or {}
    subjects = expand_subjects(rule.trigger.match, tags)
    occurrences = rule.progress.measure == "occurrences"
    event_type = rule.trigger.event
    if event_type in SPECIAL_PROGRESS_METRICS:
        metrics = [SPECIAL_PROGRESS_METRICS[event_type]]
    elif subjects is None:
        metrics = [metric_name(event_type, None, occurrences=occurrences)]
    else:
        metrics = sorted(metric_name(event_type, s, occurrences=occurrences) for s in subjects)
    unresolved = [t for t in (rule.trigger.match.tag or []) if t.lstrip("#") not in tags]
    return CompiledRule(
        rule_id=rule.id,
        revision=revision,
        rule=rule,
        subjects=subjects,
        metrics=metrics,
        kind=kind,
        unresolved_tags=unresolved,
    )


# --- condition evaluation -------------------------------------------------------------


@dataclass
class EvalContext:
    conn: sqlite3.Connection
    event: Event
    player_uuid: str
    progress: int
    gamemode: str | None
    op_level: int | None
    dimension: str | None
    last_completed_at: float | None
    now: float = field(default_factory=time.time)
    snapshot: dict[str, Any] | None = None


def _in_time_window(cond: Any, now: float) -> bool:
    moment = (
        datetime.fromtimestamp(now, tz=UTC)
        if cond.tz == "utc"
        else datetime.fromtimestamp(now)
    )
    if cond.days and _DAYS[moment.weekday()] not in cond.days:
        return False
    minutes = moment.hour * 60 + moment.minute
    start_h, start_m = (int(x) for x in cond.start.split(":"))
    end_h, end_m = (int(x) for x in cond.end.split(":"))
    start, end = start_h * 60 + start_m, end_h * 60 + end_m
    if start <= end:
        return start <= minutes < end
    return minutes >= start or minutes < end  # window crossing midnight


def _snapshot_counts(snapshot: dict[str, Any] | None) -> dict[str, int]:
    counts: dict[str, int] = {}
    if not snapshot:
        return counts
    for section in ("inventory", "armor", "offhand"):
        for stack in snapshot.get(section) or []:
            if isinstance(stack, dict) and stack.get("item"):
                counts[str(stack["item"])] = counts.get(str(stack["item"]), 0) + int(
                    stack.get("count") or 0
                )
    return counts


def evaluate(cond: Condition | None, ctx: EvalContext) -> bool:
    if cond is None:
        return True
    if cond.all is not None:
        return all(evaluate(c, ctx) for c in cond.all)
    if cond.any is not None:
        return any(evaluate(c, ctx) for c in cond.any)
    if cond.not_ is not None:
        return not evaluate(cond.not_, ctx)
    if cond.progress is not None:
        return cond.progress.test(ctx.progress)
    if cond.player is not None:
        # Unknown game mode is treated as not matching (fail closed).
        if cond.player.gamemode is not None and ctx.gamemode not in cond.player.gamemode:
            return False
        gte = cond.player.permission_level_gte
        return gte is None or (ctx.op_level or 0) >= gte
    if cond.dimension is not None:
        return ctx.dimension in cond.dimension
    if cond.time_window is not None:
        return _in_time_window(cond.time_window, ctx.now)
    if cond.cooldown is not None:
        if ctx.last_completed_at is None:
            return True
        return ctx.now - ctx.last_completed_at >= parse_duration(cond.cooldown)
    if cond.metric is not None:
        return cond.metric.test(ledger.value(ctx.conn, ctx.player_uuid, cond.metric.metric))
    if cond.has_items is not None:
        counts = _snapshot_counts(ctx.snapshot)
        return all(counts.get(s.item, 0) >= s.count for s in cond.has_items.items)
    if cond.event_combo is not None:
        combo = cond.event_combo
        since_ms = int((ctx.now - parse_duration(combo.within)) * 1000)
        rows = ctx.conn.execute(
            "SELECT payload_json FROM event WHERE player_uuid=? AND type=? AND ts>=? "
            "ORDER BY id DESC LIMIT 200",
            (ctx.player_uuid, combo.event, since_ms),
        ).fetchall()
        if combo.match.is_any:
            return bool(rows)
        wanted = combo.match.explicit_subjects()
        for row in rows:
            data = json.loads(row[0]).get("data") or {}
            if any(str(v) in wanted for v in data.values()):
                return True
        return False
    return False


# --- placeholders ------------------------------------------------------------------------


def safe_player_name(name: str | None) -> str:
    return name if name and _NAME_RE.match(name) else "player"


def substitute(text: str, values: Mapping[str, str]) -> str:
    out = text
    for key, value in values.items():
        out = out.replace("{" + key + "}", value)
    return out


def action_params(
    rule: Rule, *, player_uuid: str, player_name: str | None, count: int
) -> list[tuple[str, dict[str, Any]]]:
    """Concrete ``(kind, params)`` for each rule action, placeholders substituted."""
    if not _UUID_RE.match(player_uuid):
        raise ValueError("invalid player uuid")
    text_values = {
        "player": safe_player_name(player_name),
        "player_uuid": player_uuid,
        "rule": rule.id,
        "count": str(int(count)),
    }
    # Commands always receive the UUID, never the (attacker-chosen) display name.
    command_values = {**text_values, "player": player_uuid}
    out: list[tuple[str, dict[str, Any]]] = []
    for action in rule.actions:
        spec = action.spec
        params = spec.model_dump(mode="json", exclude_none=True)
        if isinstance(spec, MessageSpec):
            params["text"] = substitute(spec.text, text_values)
        elif isinstance(spec, RunCommandSpec):
            params["command"] = substitute(spec.command, command_values)
        elif isinstance(spec, (GiveItemsSpec, RemoveItemsSpec)):
            params["items"] = [s.model_dump(mode="json") for s in spec.items]
        out.append((action.kind, params))
    return out
