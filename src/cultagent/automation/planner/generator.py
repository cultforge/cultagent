"""Candidate generation: templates x catalog -> feasible objectives (plan §5.3.4).

Templates: gather N item | mine N block | kill N mob | craft N item | smelt N item |
reach XP level | visit dimension. Feasibility filter: obtainable in reachable dimensions,
objective tier <= player tier + 1, not already satisfied, not the same family as the last 3
missions, exists in this modset, not denylisted. Each feasible subject yields up to three
quantities around the player's comfort target; candidates outside ``[0.5 D*, 2 D*]`` are
dropped and at most :data:`MAX_CANDIDATES` are kept (closest to ``D*`` first).
"""

from __future__ import annotations

import math
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

from cultagent.automation.planner.base_values import (
    DIMENSION_EFFORT_MIN,
    DIMENSION_MIN_TIER,
    GATHERABLE,
    ITEM_DIMENSION,
    MINEABLE,
    MOBS,
    prior_rate,
)
from cultagent.automation.planner.denylist import is_denied
from cultagent.automation.planner.effort import (
    DIMENSION_RHO,
    K_PSEUDO_MINUTES,
    eb_rate,
    risk_multiplier,
)
from cultagent.automation.planner.valuation import Valuation

MAX_CANDIDATES = 200
BAND_LOW = 0.5
BAND_HIGH = 2.0
QUANTITY_FACTORS = (0.6, 1.0, 1.6)
MAX_QUANTITY = 576  # nine stacks
FAMILY_MEMORY = 3
FAMILIES = ("gather", "mine", "kill", "process", "progress")
TEMPLATE_FAMILY = {
    "gather": "gather",
    "mine": "mine",
    "kill": "kill",
    "craft": "process",
    "smelt": "process",
    "level": "progress",
    "dimension": "progress",
}


@dataclass
class PlayerContext:
    uuid: str
    name: str = ""
    tier: int = 0
    worth: float = 0.0
    worth_percentile: float = 0.5
    active_minutes: float = 0.0
    sessions_7d: float = 0.0
    deaths_per_hour: float = 0.0
    xp_level: int = 0
    dimension: str = "minecraft:overworld"
    dims_visited: set[str] = field(default_factory=set)
    local_difficulty: float | None = None
    metrics: dict[str, float] = field(default_factory=dict)
    owned: dict[str, int] = field(default_factory=dict)
    comfort: float = 15.0
    recent_families: list[str] = field(default_factory=list)
    completion_rate: float = 0.5
    issued_today: float = 0.0
    offers_today: int = 0


@dataclass
class ServerContext:
    valuation: Valuation
    difficulty: str = "normal"
    hardcore: bool = False
    server_rates: dict[str, float] = field(default_factory=dict)
    beta: float = 2.0
    daily_cap: float = 64.0
    available: set[str] | None = None  # catalog item ids; None = no catalog yet (vanilla)
    recipe_types: dict[str, set[str]] = field(default_factory=dict)  # output -> {type,...}
    max_stack: dict[str, int] = field(default_factory=dict)
    allowlist: list[str] = field(default_factory=list)
    extra_deny: list[str] = field(default_factory=list)
    allow_fallback: list[str] = field(default_factory=list)
    extra_gatherable: list[str] = field(default_factory=list)
    _pools: dict[tuple[int, int], list[str]] = field(default_factory=dict, repr=False)
    _subject_cache: list[Any] | None = field(default=None, repr=False)

    def pool_for(self, tier: int, cap: int) -> list[str]:
        """Reward pool for a player tier and rarity cap (cached; contexts are short-lived)."""
        key = (tier, cap)
        if key not in self._pools:
            from cultagent.automation.planner.rewards import reward_pool

            self._pools[key] = reward_pool(
                self.valuation,
                player_tier=tier,
                cap_index=cap,
                allowlist=self.allowlist,
                extra_deny=self.extra_deny,
                allow_fallback=self.allow_fallback,
                available=self.available,
            )
        return self._pools[key]


@dataclass
class Candidate:
    template: str
    subject: str
    objective: dict[str, Any]
    metric: str
    quantity: int
    rate: float
    effort_min: float
    rho: float
    difficulty: float
    family_key: str
    unit_value: float = 0.0
    obj_tier: int = 0
    dimension: str | None = None

    @property
    def family(self) -> str:
        return TEMPLATE_FAMILY[self.template]


def nice_quantity(x: float) -> int:
    """Round to numbers players like (1..10 exact, then 2/4/8/16-ish multiples)."""
    if x <= 10:
        return max(1, round(x))
    step = 4 if x <= 64 else 8 if x <= 256 else 32
    return min(MAX_QUANTITY, max(step, int(round(x / step) * step)))


def dimension_reachable(dim: str | None, player: PlayerContext) -> bool:
    if not dim or dim == "minecraft:overworld":
        return True
    if dim in player.dims_visited:
        return True
    return player.tier >= DIMENSION_MIN_TIER.get(dim, 5)


def objective_feasible(
    template: str, subject: str, player: PlayerContext, server: ServerContext
) -> bool:
    """The feasibility predicate (also used by the guardrail tests)."""
    val = server.valuation
    if template in ("gather", "mine", "craft", "smelt"):
        item = MINEABLE.get(subject, subject) if template == "mine" else subject
        if is_denied(subject, extra_deny=server.extra_deny) or is_denied(
            item, extra_deny=server.extra_deny
        ):
            return False
        if server.available is not None and subject not in server.available:
            return False
        if val.value(item) <= 0:
            return False
        if val.tier_of(item) > player.tier + 1:
            return False
        if not dimension_reachable(ITEM_DIMENSION.get(item) or ITEM_DIMENSION.get(subject), player):
            return False
        if template == "craft":
            return any("smelting" not in t for t in server.recipe_types.get(subject, ()))
        if template == "smelt":
            return any("smelting" in t or "blasting" in t
                       for t in server.recipe_types.get(subject, ()))
        return True
    if template == "kill":
        info = MOBS.get(subject)
        if info is None or is_denied(subject, extra_deny=server.extra_deny):
            return False
        tier, dim, _danger, _value = info
        return tier <= player.tier + 1 and dimension_reachable(dim, player)
    if template == "dimension":
        return subject not in player.dims_visited and player.tier >= DIMENSION_MIN_TIER.get(
            subject, 5
        )
    return template == "level"


def _subjects(player: PlayerContext, server: ServerContext) -> Iterable[tuple[str, str]]:
    # Vanilla raw materials plus modded ones found through catalog tags (raw materials, gems).
    gather = list(GATHERABLE) + sorted(set(server.extra_gatherable) - set(GATHERABLE))
    for item in gather:
        yield "gather", item
    for block in MINEABLE:
        yield "mine", block
    for mob in MOBS:
        yield "kill", mob
    for output, types in sorted(server.recipe_types.items()):
        if any("smelting" not in t for t in types):
            yield "craft", output
        if any("smelting" in t or "blasting" in t for t in types):
            yield "smelt", output
    yield "level", "xp"
    for dim in DIMENSION_MIN_TIER:
        yield "dimension", dim


def _xp_points_for_level(level: int) -> float:
    if level <= 16:
        return level * level + 6 * level
    if level <= 31:
        return 2.5 * level * level - 40.5 * level + 360
    return 4.5 * level * level - 162.5 * level + 2220


SKILL_FAMILIES = ("item_collected", "block_broken", "entity_killed", "item_crafted", "item_smelted")
SKILL_MIN, SKILL_MAX = 0.25, 4.0


def _unit_value(family: str, subject: str, server: ServerContext) -> float:
    if family == "entity_killed":
        return MOBS[subject][3] if subject in MOBS else 8.0
    if family == "block_broken":
        return server.valuation.value(MINEABLE.get(subject, subject))
    return server.valuation.value(subject)


def player_skill(player: PlayerContext, server: ServerContext) -> float:
    """Player speed relative to the server/prior rates, empirical Bayes over all activities.

    ``(sum_m C_m / rate_m + K) / (T + K)``: minutes of server-average work done per active
    minute. The per-metric EB rate alone (plan formula) collapses toward 0 for activities a
    player rarely does, which made rarely-practised objectives look far harder than they are;
    the effective rate is therefore ``max(EB rate, skill * server rate)``.
    """
    work = 0.0
    for metric, count in player.metrics.items():
        family, _, subject = metric.partition(":")
        if family not in SKILL_FAMILIES or subject in ("", "*") or count <= 0:
            continue
        rate = server.server_rates.get(metric) or prior_rate(
            metric, _unit_value(family, subject, server)
        )
        work += count / max(rate, 1e-4)
    skill = (work + K_PSEUDO_MINUTES) / (max(player.active_minutes, 0.0) + K_PSEUDO_MINUTES)
    return min(max(skill, SKILL_MIN), SKILL_MAX)


def _rate(
    metric: str, value: float, player: PlayerContext, server: ServerContext, skill: float
) -> float:
    server_rate = server.server_rates.get(metric) or prior_rate(metric, value)
    eb = eb_rate(player.metrics.get(metric, 0.0), player.active_minutes, server_rate)
    return max(eb, skill * server_rate)


_EVENTS = {
    "gather": ("item_collected", "item"),
    "mine": ("block_broken", "block"),
    "craft": ("item_crafted", "item"),
    "smelt": ("item_smelted", "item"),
    "kill": ("entity_killed", "entity"),
}


@dataclass(frozen=True)
class SubjectInfo:
    """Player-independent facts about one objective subject (cached per server context)."""

    template: str
    subject: str
    family_key: str
    event: str
    match_key: str
    metric: str
    unit_value: float
    tier: int
    dimension: str | None
    danger: float
    server_rate: float


def subject_table(server: ServerContext) -> list[SubjectInfo]:
    """Server-level feasibility (denylist, modset, recipes, value) computed once per context."""
    if server._subject_cache is not None:
        return server._subject_cache
    val = server.valuation
    table: list[SubjectInfo] = []
    probe = PlayerContext(uuid="", tier=5, dims_visited=set(DIMENSION_MIN_TIER))
    for template, subject in _subjects(probe, server):
        if template in ("level", "dimension"):
            continue
        if not objective_feasible(template, subject, probe, server):
            continue
        event, match_key = _EVENTS[template]
        metric = f"{event}:{subject}"
        if template == "kill":
            tier, dim, danger, unit_value = MOBS[subject]
        else:
            item = MINEABLE.get(subject, subject) if template == "mine" else subject
            unit_value = val.value(item)
            tier = val.tier_of(item)
            dim = ITEM_DIMENSION.get(item) or ITEM_DIMENSION.get(subject)
            danger = 1.0
        server_rate = server.server_rates.get(metric) or prior_rate(metric, unit_value)
        table.append(SubjectInfo(template, subject, f"{template}:{subject}", event, match_key,
                                 metric, unit_value, tier, dim, danger, server_rate))
    server._subject_cache = table
    return table


def generate(player: PlayerContext, server: ServerContext) -> list[Candidate]:
    target = max(player.comfort, 1e-3)
    low, high = BAND_LOW * target, BAND_HIGH * target
    recent = set(player.recent_families[-FAMILY_MEMORY:])
    skill = player_skill(player, server)
    base_rho = risk_multiplier(
        difficulty=server.difficulty,
        hardcore=server.hardcore,
        local_difficulty=player.local_difficulty,
        deaths_per_hour=player.deaths_per_hour,
    )
    metrics = player.metrics
    minutes = player.active_minutes
    max_tier = player.tier + 1
    out: list[Candidate] = []
    for info in subject_table(server):
        if info.tier > max_tier or info.family_key in recent:
            continue
        if not dimension_reachable(info.dimension, player):
            continue
        rho = base_rho * DIMENSION_RHO.get(info.dimension or "", 1.0) * max(info.danger, 0.5)
        rate = max(
            eb_rate(metrics.get(info.metric, 0.0), minutes, info.server_rate),
            skill * info.server_rate,
        )
        ideal = target * rate / rho
        seen: set[int] = set()
        for factor in QUANTITY_FACTORS:
            qty = nice_quantity(ideal * factor)
            if qty in seen:
                continue
            seen.add(qty)
            effort = qty / rate
            d = effort * rho
            if not low <= d <= high:
                continue
            out.append(Candidate(
                info.template, info.subject,
                {"event": info.event, "match": {info.match_key: info.subject}, "count": qty},
                info.metric, qty, rate, effort, rho, d, info.family_key,
                unit_value=info.unit_value, obj_tier=info.tier, dimension=info.dimension,
            ))
    out.extend(_progress_candidates(player, server, base_rho, skill, recent))
    out = [c for c in out if low <= c.difficulty <= high]
    out.sort(key=lambda c: (abs(math.log(c.difficulty / target)), c.family_key, c.quantity))
    return out[:MAX_CANDIDATES]


def _progress_candidates(
    player: PlayerContext,
    server: ServerContext,
    base_rho: float,
    skill: float,
    recent: set[str],
) -> list[Candidate]:
    out: list[Candidate] = []
    for dim in DIMENSION_MIN_TIER:
        key = f"dimension:{dim}"
        if key in recent or not objective_feasible("dimension", dim, player, server):
            continue
        rho = base_rho * DIMENSION_RHO.get(dim, 1.0)
        effort = DIMENSION_EFFORT_MIN.get(dim, 60.0)
        out.append(Candidate("dimension", dim, {"event": "dimension_changed", "to": dim},
                             "dimension", 1, 1.0 / effort, effort, rho, effort * rho, key,
                             obj_tier=DIMENSION_MIN_TIER.get(dim, 5), dimension=dim))
    if "level:xp" not in recent:
        rate = _rate("xp_gained", 1.0, player, server, skill)  # points per minute
        current = _xp_points_for_level(player.xp_level)
        for extra in (1, 2, 3, 5, 8, 12):
            level = player.xp_level + extra
            effort = (_xp_points_for_level(level) - current) / rate
            out.append(Candidate("level", "xp", {"event": "level_changed", "level_gte": level},
                                 "xp_gained", level, rate, effort, base_rho, effort * base_rho,
                                 "level:xp", unit_value=0.0, obj_tier=0))
    return out


def label(subject: str) -> str:
    return subject.split(":", 1)[-1].replace("_", " ").title()


def describe(c: Candidate) -> tuple[str, str]:
    """Title and description for a candidate."""
    name = label(c.subject)
    if c.template == "gather":
        return f"Gather {c.quantity} {name}", f"Pick up {c.quantity} {name}."
    if c.template == "mine":
        return f"Mine {c.quantity} {name}", f"Break {c.quantity} {name} blocks."
    if c.template == "kill":
        return f"Hunt {c.quantity} {name}", f"Defeat {c.quantity} {name}."
    if c.template == "craft":
        return f"Craft {c.quantity} {name}", f"Craft {c.quantity} {name}."
    if c.template == "smelt":
        return f"Smelt {c.quantity} {name}", f"Smelt {c.quantity} {name}."
    if c.template == "level":
        return f"Reach level {c.quantity}", f"Reach experience level {c.quantity}."
    return f"Enter {name}", f"Travel to {name}."


def summarize(candidates: Iterable[Candidate]) -> Mapping[str, int]:
    counts: dict[str, int] = {}
    for c in candidates:
        counts[c.template] = counts.get(c.template, 0) + 1
    return counts
