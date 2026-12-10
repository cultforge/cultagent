"""Mission documents (plan §5.1).

A mission is a player-facing goal with a lifecycle. It does not get its own engine: an
assignment is a ledger baseline + objective predicates, and the reward is an ordinary
execution with the same exactly-once guarantees as rule rewards.
"""

from __future__ import annotations

from typing import Annotated, Any, Literal

from pydantic import Field, ValidationError, field_validator, model_validator

from cultagent.automation.rules.schema import (
    SUBJECT_KEYS_FOR_EVENT,
    ActionSpec,
    Duration,
    Match,
    RegistryId,
    RuleValidationError,
    Strict,
    parse_duration,
)

MISSION_ID_RE = r"^(guild|planner|local):[A-Za-z0-9_.:-]{1,160}$"

#: Objective events whose progress is a count from the ledger (baseline at assignment).
COUNT_OBJECTIVE_EVENTS = frozenset(
    {"item_collected", "block_broken", "entity_killed", "item_crafted", "item_smelted"}
)
#: Objective events satisfied by a single matching event after assignment.
FLAG_OBJECTIVE_EVENTS = frozenset({"level_changed", "dimension_changed", "advancement_earned"})
OBJECTIVE_EVENTS = COUNT_OBJECTIVE_EVENTS | FLAG_OBJECTIVE_EVENTS

#: Reward kinds accepted from cloud-sourced (guild) missions without extra opt-in.
GUILD_REWARD_KINDS = frozenset({"give_items", "add_xp", "message"})

MISSION_STATES = ("pending_approval", "active", "withdrawn", "expired", "unavailable")
ASSIGNMENT_STATES = ("offered", "active", "completed", "expired", "abandoned", "withdrawn")
OPEN_ASSIGNMENT_STATES = ("offered", "active")


class Objective(Strict):
    event: Literal[tuple(sorted(OBJECTIVE_EVENTS))]  # type: ignore[valid-type]
    match: Match = Field(default_factory=Match)
    count: Annotated[int, Field(ge=1, le=10_000_000)] = 1
    #: level_changed: reach at least this level.
    level_gte: Annotated[int, Field(ge=1, le=10_000)] | None = None
    #: dimension_changed: enter this dimension.
    to: RegistryId | None = None

    @model_validator(mode="after")
    def _shape(self) -> Objective:
        allowed = SUBJECT_KEYS_FOR_EVENT.get(self.event, set())
        used = {k for k in Match.model_fields if getattr(self.match, k)}
        if used - allowed:
            raise ValueError(f"match keys {sorted(used - allowed)} not valid for {self.event}")
        if self.event == "level_changed" and self.level_gte is None:
            raise ValueError("level_changed objectives need level_gte")
        if self.event == "dimension_changed" and self.to is None:
            raise ValueError("dimension_changed objectives need `to`")
        if self.event == "advancement_earned" and not self.match.advancement:
            raise ValueError("advancement_earned objectives need match.advancement")
        if self.event in COUNT_OBJECTIVE_EVENTS and self.match.is_any:
            raise ValueError(f"{self.event} objectives need a match (item/block/entity/tag)")
        return self

    @property
    def counted(self) -> bool:
        return self.event in COUNT_OBJECTIVE_EVENTS


class Assignment(Strict):
    mode: Literal["auto", "offer", "opt_in", "players"] = "auto"
    players: Annotated[list[str], Field(max_length=1000)] = Field(default_factory=list)

    @model_validator(mode="after")
    def _players(self) -> Assignment:
        if self.mode == "players" and not self.players:
            raise ValueError("assignment mode `players` needs a players list")
        return self


class Window(Strict):
    ends_at: Annotated[float, Field(ge=0)] | str | None = None
    duration: Duration | None = None

    @field_validator("ends_at", mode="before")
    @classmethod
    def _iso(cls, value: Any) -> Any:
        if isinstance(value, str):
            from datetime import datetime

            return datetime.fromisoformat(value).timestamp()  # 3.11+: accepts a trailing Z
        return value

    def expires_at(self, assigned_at: float) -> float | None:
        candidates = []
        if self.ends_at is not None:
            candidates.append(float(self.ends_at))
        if self.duration is not None:
            candidates.append(assigned_at + parse_duration(self.duration))
        return min(candidates) if candidates else None


class Mission(Strict):
    mission_id: Annotated[str, Field(pattern=MISSION_ID_RE)]
    source: Literal["guild", "planner", "local"]
    title: Annotated[str, Field(min_length=1, max_length=96)]
    description: Annotated[str, Field(max_length=512)] = ""
    assignment: Assignment = Field(default_factory=Assignment)
    window: Window = Field(default_factory=Window)
    objectives: Annotated[list[Objective], Field(min_length=1, max_length=8)]
    rewards: Annotated[list[ActionSpec], Field(max_length=8)] = Field(default_factory=list)
    repeat: Literal["once"] = "once"
    meta: dict[str, Any] = Field(default_factory=dict)
    #: Guild scope (guild missions only).
    guild_id: Annotated[str, Field(max_length=128)] | None = None
    guild_server_ids: Annotated[list[str], Field(max_length=256)] = Field(default_factory=list)
    revision: Annotated[int, Field(ge=1)] = 1

    @model_validator(mode="after")
    def _consistent(self) -> Mission:
        prefix = self.mission_id.split(":", 1)[0]
        if prefix != self.source:
            raise ValueError(f"mission_id prefix {prefix!r} must match source {self.source!r}")
        if self.source == "guild" and not self.guild_id:
            raise ValueError("guild missions need guild_id")
        return self

    def reward_kinds(self) -> list[str]:
        return [a.kind for a in self.rewards]

    def reward_items(self) -> dict[str, int]:
        out: dict[str, int] = {}
        for action in self.rewards:
            if action.give_items is not None:
                for stack in action.give_items.items:
                    out[stack.item] = out.get(stack.item, 0) + stack.count
        return out

    def objective_items(self) -> set[str]:
        ids: set[str] = set()
        for obj in self.objectives:
            ids.update(obj.match.item or [])
            ids.update(obj.match.block or [])
        return ids


def parse_mission(document: dict[str, Any] | str) -> Mission:
    if isinstance(document, str):
        import yaml

        document = yaml.safe_load(document)
    if not isinstance(document, dict):
        raise RuleValidationError([{"loc": "", "msg": "mission must be a mapping"}])
    try:
        return Mission.model_validate(document)
    except ValidationError as exc:
        raise RuleValidationError(
            [
                {"loc": ".".join(str(p) for p in err["loc"]), "msg": err["msg"]}
                for err in exc.errors()
            ]
        ) from None
