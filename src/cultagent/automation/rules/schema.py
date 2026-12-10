"""Rule schema v1 (plan §4.5). Declarative, Pydantic-validated; no eval, no templating.

YAML/JSON documents are validated with :func:`parse_rule`. :func:`json_schema` exports the
JSON Schema for the future panel rule editor.
"""

from __future__ import annotations

import re
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

from cultagent.automation.bridge.protocol import EVENT_TYPES, REGISTRY_ID_RE

SCHEMA_ID = "cultagent.automation/v1"
RULE_ID_RE = r"^[a-z0-9_-]{1,64}$"
TAG_RE = r"^#[a-z0-9_.-]+:[a-z0-9_./-]+$"
METRIC_RE = r"^[a-z_]+(#n)?(:[a-z0-9_.*/:-]+)?$"
MAX_CONDITION_DEPTH = 4
MAX_CONDITION_NODES = 32
ALLOWED_PLACEHOLDERS = frozenset({"player", "player_uuid", "rule", "count"})
_PLACEHOLDER_RE = re.compile(r"\{([^{}]*)\}")
_DURATION_RE = re.compile(r"^(\d{1,7})(s|m|h|d)$")
_DURATION_UNITS = {"s": 1, "m": 60, "h": 3600, "d": 86400}

RegistryId = Annotated[str, Field(pattern=REGISTRY_ID_RE, max_length=256)]
TagId = Annotated[str, Field(pattern=TAG_RE, max_length=256)]
GameMode = Literal["survival", "creative", "adventure", "spectator"]
EventType = Literal[EVENT_TYPES]  # type: ignore[valid-type]


def parse_duration(value: str | float) -> float:
    if isinstance(value, (int, float)):
        if value < 0:
            raise ValueError("duration must be >= 0")
        return float(value)
    match = _DURATION_RE.match(str(value).strip())
    if not match:
        raise ValueError(f"invalid duration {value!r} (use e.g. 30s, 10m, 48h, 2d)")
    return float(int(match.group(1)) * _DURATION_UNITS[match.group(2)])


Duration = Annotated[str, Field(pattern=r"^\d{1,7}(s|m|h|d)$")]


def check_placeholders(text: str) -> str:
    stripped = _PLACEHOLDER_RE.sub(lambda m: "" if m.group(1) in ALLOWED_PLACEHOLDERS else "\0", text)
    if "\0" in stripped or "{" in stripped or "}" in stripped:
        bad = [m.group(1) for m in _PLACEHOLDER_RE.finditer(text) if m.group(1) not in ALLOWED_PLACEHOLDERS]
        raise ValueError(
            f"unsupported placeholder(s) {bad or ['{ or }']}; allowed: "
            + ", ".join("{" + p + "}" for p in sorted(ALLOWED_PLACEHOLDERS))
        )
    return text


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)


def _as_list(value: Any) -> Any:
    if value is None or isinstance(value, list):
        return value
    return [value]


class Match(Strict):
    """Subject filter. Lists mean "any of". ``tag`` expands through the server item catalog."""

    item: list[RegistryId] | None = None
    block: list[RegistryId] | None = None
    entity: list[RegistryId] | None = None
    advancement: list[RegistryId] | None = None
    dimension: list[RegistryId] | None = None
    region: list[Annotated[str, Field(max_length=64)]] | None = None
    tag: list[TagId] | None = None

    _norm = field_validator(
        "item", "block", "entity", "advancement", "dimension", "region", "tag", mode="before"
    )(_as_list)

    def explicit_subjects(self) -> set[str]:
        out: set[str] = set()
        for name in ("item", "block", "entity", "advancement", "dimension", "region"):
            out.update(getattr(self, name) or [])
        return out

    @property
    def is_any(self) -> bool:
        return not self.explicit_subjects() and not self.tag


SUBJECT_KEYS_FOR_EVENT: dict[str, set[str]] = {
    "item_collected": {"item", "tag"},
    "item_dropped": {"item", "tag"},
    "item_crafted": {"item", "tag"},
    "item_smelted": {"item", "tag"},
    "item_consumed": {"item", "tag"},
    "block_broken": {"block", "tag"},
    "block_placed": {"block", "tag"},
    "entity_killed": {"entity"},
    "advancement_earned": {"advancement"},
    "dimension_changed": {"dimension"},
    "region_entered": {"region"},
}


class Trigger(Strict):
    event: EventType
    match: Match = Field(default_factory=Match)

    @model_validator(mode="after")
    def _match_fits_event(self) -> Trigger:
        allowed = SUBJECT_KEYS_FOR_EVENT.get(self.event, set())
        used = {k for k in Match.model_fields if getattr(self.match, k)}
        extra = used - allowed
        if extra:
            raise ValueError(f"match keys {sorted(extra)} not valid for event {self.event}")
        return self


class ProgressSpec(Strict):
    measure: Literal["count", "occurrences"] = "count"
    baseline: Literal["rule_start", "all_time"] = "rule_start"


class Comparison(Strict):
    gte: int | None = None
    lte: int | None = None
    eq: int | None = None

    @model_validator(mode="after")
    def _one(self) -> Comparison:
        if self.gte is None and self.lte is None and self.eq is None:
            raise ValueError("comparison needs gte, lte or eq")
        return self

    def test(self, value: int) -> bool:
        if self.gte is not None and value < self.gte:
            return False
        if self.lte is not None and value > self.lte:
            return False
        return self.eq is None or value == self.eq


class PlayerCond(Strict):
    gamemode: list[GameMode] | None = None
    permission_level_gte: Annotated[int, Field(ge=0, le=4)] | None = None

    _norm = field_validator("gamemode", mode="before")(_as_list)


class TimeWindow(Strict):
    days: list[Literal["mon", "tue", "wed", "thu", "fri", "sat", "sun"]] | None = None
    start: Annotated[str, Field(pattern=r"^([01]\d|2[0-3]):[0-5]\d$")] = "00:00"
    end: Annotated[str, Field(pattern=r"^([01]\d|2[0-3]):[0-5]\d$|^24:00$")] = "24:00"
    tz: Literal["local", "utc"] = "local"


class MetricCond(Comparison):
    metric: Annotated[str, Field(pattern=METRIC_RE, max_length=300)]


class ItemStackSpec(Strict):
    item: RegistryId
    count: Annotated[int, Field(ge=1, le=6400)] = 1


class HasItems(Strict):
    items: Annotated[list[ItemStackSpec], Field(min_length=1, max_length=16)]


class EventCombo(Strict):
    event: EventType
    match: Match = Field(default_factory=Match)
    within: Duration = "5m"


LEAF_KEYS = (
    "progress",
    "player",
    "dimension",
    "time_window",
    "cooldown",
    "metric",
    "has_items",
    "event_combo",
)


class Condition(Strict):
    all: list[Condition] | None = None
    any: list[Condition] | None = None
    not_: Condition | None = Field(default=None, alias="not")
    progress: Comparison | None = None
    player: PlayerCond | None = None
    dimension: list[RegistryId] | None = None
    time_window: TimeWindow | None = None
    cooldown: Duration | None = None
    metric: MetricCond | None = None
    has_items: HasItems | None = None
    event_combo: EventCombo | None = None

    _norm = field_validator("dimension", mode="before")(_as_list)

    @model_validator(mode="after")
    def _exactly_one(self) -> Condition:
        present = [
            name
            for name in ("all", "any", "not_", *LEAF_KEYS)
            if getattr(self, name) is not None
        ]
        if len(present) != 1:
            raise ValueError(
                f"each condition node needs exactly one key (got {present or 'none'})"
            )
        return self

    def children(self) -> list[Condition]:
        if self.all is not None:
            return list(self.all)
        if self.any is not None:
            return list(self.any)
        if self.not_ is not None:
            return [self.not_]
        return []

    def walk(self) -> list[Condition]:
        out = [self]
        for child in self.children():
            out.extend(child.walk())
        return out

    def depth(self) -> int:
        kids = self.children()
        return 1 + (max(child.depth() for child in kids) if kids else 0)


Condition.model_rebuild()


class GiveItemsSpec(Strict):
    items: Annotated[list[ItemStackSpec], Field(min_length=1, max_length=16)]
    atomic: bool = True
    on_full: Literal["defer", "drop", "fail"] = "defer"


class RemoveItemsSpec(Strict):
    items: Annotated[list[ItemStackSpec], Field(min_length=1, max_length=16)]
    exact: bool = False


class MessageSpec(Strict):
    to: Literal["player", "all"] = "player"
    text: Annotated[str, Field(min_length=1, max_length=256)]

    _ph = field_validator("text")(check_placeholders)


class AddXpSpec(Strict):
    levels: Annotated[int, Field(ge=1, le=1000)] | None = None
    points: Annotated[int, Field(ge=1, le=1_000_000)] | None = None

    @model_validator(mode="after")
    def _one(self) -> AddXpSpec:
        if (self.levels is None) == (self.points is None):
            raise ValueError("add_xp needs exactly one of levels or points")
        return self


class SetXpLevelSpec(Strict):
    level: Annotated[int, Field(ge=0, le=10000)]


class TeleportSpec(Strict):
    dim: RegistryId = "minecraft:overworld"
    x: Annotated[float, Field(ge=-30_000_000, le=30_000_000)]
    y: Annotated[float, Field(ge=-2048, le=2048)]
    z: Annotated[float, Field(ge=-30_000_000, le=30_000_000)]


class RunCommandSpec(Strict):
    command: Annotated[str, Field(min_length=1, max_length=256)]

    @field_validator("command")
    @classmethod
    def _clean(cls, value: str) -> str:
        value = value.removeprefix("/")
        if any(ch in value for ch in "\r\n\0"):
            raise ValueError("command must be a single line")
        return check_placeholders(value)

    @property
    def root(self) -> str:
        return self.command.split(" ", 1)[0].lower()


ACTION_MODELS: dict[str, type[Strict]] = {
    "give_items": GiveItemsSpec,
    "remove_items": RemoveItemsSpec,
    "message": MessageSpec,
    "add_xp": AddXpSpec,
    "set_xp_level": SetXpLevelSpec,
    "teleport": TeleportSpec,
    "run_command": RunCommandSpec,
}


class ActionSpec(Strict):
    give_items: GiveItemsSpec | None = None
    remove_items: RemoveItemsSpec | None = None
    message: MessageSpec | None = None
    add_xp: AddXpSpec | None = None
    set_xp_level: SetXpLevelSpec | None = None
    teleport: TeleportSpec | None = None
    run_command: RunCommandSpec | None = None

    @model_validator(mode="after")
    def _exactly_one(self) -> ActionSpec:
        present = [k for k in ACTION_MODELS if getattr(self, k) is not None]
        if len(present) != 1:
            raise ValueError(f"each action needs exactly one kind (got {present or 'none'})")
        return self

    @property
    def kind(self) -> str:
        return next(k for k in ACTION_MODELS if getattr(self, k) is not None)

    @property
    def spec(self) -> Strict:
        return getattr(self, self.kind)


class RepeatSpec(Strict):
    mode: Literal["once", "repeatable"] = "once"
    cooldown: Duration | None = None
    max_per_player: Annotated[int, Field(ge=1, le=100_000)] | None = None
    carry_over: bool = True
    max_burst: Annotated[int, Field(ge=1, le=100)] = 3


class RetrySpec(Strict):
    max_attempts: Annotated[int, Field(ge=1, le=100)] = 10
    backoff: Literal["exponential", "fixed"] = "exponential"
    max_delay: Duration = "10m"


class OnFailure(Strict):
    retry: RetrySpec = Field(default_factory=RetrySpec)
    continue_after_failed_action: bool = False


class Limits(Strict):
    max_executions_per_minute: Annotated[int, Field(ge=1, le=10_000)] = 120


class Rule(Strict):
    schema_: Literal["cultagent.automation/v1"] = Field(alias="schema")
    id: Annotated[str, Field(pattern=RULE_ID_RE)]
    name: Annotated[str, Field(max_length=128)] = ""
    description: Annotated[str, Field(max_length=1024)] = ""
    enabled: bool = True
    trigger: Trigger
    progress: ProgressSpec = Field(default_factory=ProgressSpec)
    when: Condition | None = None
    repeat: RepeatSpec = Field(default_factory=RepeatSpec)
    actions: Annotated[list[ActionSpec], Field(min_length=1, max_length=16)]
    on_failure: OnFailure = Field(default_factory=OnFailure)
    limits: Limits = Field(default_factory=Limits)

    @field_validator("repeat", mode="before")
    @classmethod
    def _repeat_shorthand(cls, value: Any) -> Any:
        if isinstance(value, str):
            return {"mode": value}
        return value

    @model_validator(mode="after")
    def _limits(self) -> Rule:
        if self.when is not None:
            if self.when.depth() > MAX_CONDITION_DEPTH:
                raise ValueError(f"condition tree deeper than {MAX_CONDITION_DEPTH}")
            if len(self.when.walk()) > MAX_CONDITION_NODES:
                raise ValueError(f"condition tree has more than {MAX_CONDITION_NODES} nodes")
        if self.repeat.mode == "repeatable" and top_level_threshold(self.when) is None:
            raise ValueError("repeatable rules need a top-level `progress: {gte: N}` condition")
        return self

    # --- helpers ---

    @property
    def threshold(self) -> int:
        return max(1, top_level_threshold(self.when) or 1)

    def action_kinds(self) -> list[str]:
        return [a.kind for a in self.actions]

    @property
    def uses_commands(self) -> bool:
        return "run_command" in self.action_kinds()

    def item_ids(self) -> set[str]:
        """Every item id the rule references (trigger match, conditions and rewards)."""
        ids: set[str] = set(self.trigger.match.item or [])
        for action in self.actions:
            spec = action.spec
            if isinstance(spec, (GiveItemsSpec, RemoveItemsSpec)):
                ids.update(s.item for s in spec.items)
        if self.when is not None:
            for node in self.when.walk():
                if node.has_items is not None:
                    ids.update(s.item for s in node.has_items.items)
        return ids

    def trigger_key(self) -> dict[str, Any]:
        return self.trigger.model_dump(mode="json", exclude_none=True)


def top_level_threshold(when: Condition | None) -> int | None:
    if when is None:
        return None
    nodes = [when] if when.all is None else [when, *when.all]
    for node in nodes:
        if node.progress is not None and node.progress.gte is not None:
            return int(node.progress.gte)
    return None


class RuleValidationError(ValueError):
    def __init__(self, errors: list[dict[str, Any]]) -> None:
        super().__init__("; ".join(f"{e['loc']}: {e['msg']}" for e in errors))
        self.errors = errors


def parse_rule(document: dict[str, Any] | str) -> Rule:
    """Validate a rule document (dict, or YAML/JSON text)."""
    if isinstance(document, str):
        import yaml

        document = yaml.safe_load(document)
    if not isinstance(document, dict):
        raise RuleValidationError([{"loc": "", "msg": "rule must be a mapping"}])
    try:
        return Rule.model_validate(document)
    except ValidationError as exc:
        raise RuleValidationError(
            [
                {"loc": ".".join(str(p) for p in err["loc"]), "msg": err["msg"]}
                for err in exc.errors()
            ]
        ) from None


def json_schema() -> dict[str, Any]:
    schema = Rule.model_json_schema(by_alias=True)
    schema["$id"] = SCHEMA_ID
    return schema
