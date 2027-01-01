"""Candidate generation: templates x catalog -> feasible objectives (plan §5.3.4).

Templates: gather N item | mine N block | kill N mob | craft N item | smelt N item |
reach XP level | visit dimension. Feasibility filter: obtainable in reachable dimensions,
the player's tools are good enough to get it, not already owned, not the same item as in the
last missions, exists in this modset, not denylisted. Crafts must also be hand-made or smelted (the
bridge sees nothing else), trace back to raw materials the player can reach, and be good for
something (:func:`craft_table`). Each feasible subject yields up to three
quantities around the player's comfort target; candidates outside ``[0.5 D*, 2 D*]`` are
dropped and at most :data:`MAX_CANDIDATES` are kept (closest to ``D*`` first).
"""

from __future__ import annotations

import math
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

from cultagent.automation.planner.base_values import (
    CRAFT_GOALS,
    DIMENSION_EFFORT_MIN,
    DIMENSION_MIN_TIER,
    GATHERABLE,
    HOSTILE_DROPS,
    ITEM_DIMENSION,
    ITEM_TIER,
    JUNK,
    LOOT_ONLY,
    MINEABLE,
    MOBS,
    PARTIAL_RECIPE_TYPES,
    SEED_VALUES,
    prior_rate,
)
from cultagent.automation.planner.denylist import is_denied
from cultagent.automation.planner.effort import (
    DIMENSION_RHO,
    K_PSEUDO_MINUTES,
    eb_rate,
    gear_tier,
    risk_multiplier,
)
from cultagent.automation.planner.valuation import Valuation

MAX_CANDIDATES = 200
BAND_LOW = 0.5
BAND_HIGH = 2.0
QUANTITY_FACTORS = (0.6, 1.0, 1.6)
MAX_QUANTITY = 128  # two stacks: more is a chore, not a mission
MAX_SCARCE = 64  # the same for anything worth more than a log
MAX_KILLS = 32
MIN_CONSUMERS = 4  # an item this many different things are made from counts as a part
TIER_SPAN = 2  # objectives more than this far below the player are beneath them
CRAFT_MIN = 0.05  # minutes at the crafting table or furnace per recipe
FAMILY_MEMORY = 6  # a day of offers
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
    recipes: list[dict[str, Any]] = field(default_factory=list)  # catalog format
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
            table = craft_table(self)
            keep = set(self.allowlist) | set(self.allow_fallback) | LOOT_ONLY
            good = {
                i for i in {*table.raw, *table.goals} - JUNK
                if table.needs[i].tier >= tier - TIER_SPAN
            }
            self._pools[key] = [i for i in self._pools[key] if i in keep or i in good]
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


@dataclass(frozen=True)
class Need:
    """What one unit of an item takes: tool tier, dimensions, minutes at prior rates."""

    tier: int
    dims: frozenset[str]
    minutes: float

    @property
    def order(self) -> tuple[int, int, float]:
        return (self.tier, len(self.dims), self.minutes)


@dataclass(frozen=True)
class CraftTable:
    raw: dict[str, Need]  # raw materials the planner knows how to get
    needs: dict[str, Need]  # raw materials and everything that can be made from them
    goals: dict[str, int]  # made items worth asking for -> the most one mission may ask for
    by_hand: dict[str, tuple[Need, str, int]]  # item -> what, how and how many per craft
    made_by: dict[str, str]  # goal -> "craft" | "smelt"
    parts: dict[str, set[str]]  # item -> its direct ingredients


def _made_by(recipe_type: str) -> str | None:
    """The bridge reports crafting grids and furnaces; machines and stonecutters are silent."""
    ns, _, path = recipe_type.partition(":")
    if ns != "minecraft":
        return None
    if path.startswith("crafting"):
        return "craft"
    return "smelt" if path in ("smelting", "blasting", "smoking") else None


def _kind(item_id: str) -> tuple[str, str]:
    ns, _, path = item_id.partition(":")
    return ns, path.rsplit("_", 1)[-1]


def _raw_needs(server: ServerContext) -> dict[str, Need]:
    val = server.valuation
    raw = (set(SEED_VALUES) | set(server.extra_gatherable)) - LOOT_ONLY
    if server.difficulty == "peaceful":
        raw -= HOSTILE_DROPS
    out = {}
    for item in raw:
        if server.available is not None and item not in server.available:
            continue
        tier = val.tier_of(item)
        if item in server.extra_gatherable and item not in ITEM_TIER:
            tier = max(tier, 2)  # modded ores: the needed tool is unknown, assume iron
        dim = ITEM_DIMENSION.get(item)
        rate = prior_rate(f"item_collected:{item}", val.value(item))
        out[item] = Need(tier, frozenset([dim] if dim else ()), 1.0 / rate)
    return out


def craft_table(server: ServerContext) -> CraftTable:
    """What can be made, what it takes and whether it is good for anything.

    An item is worth making when it is equipment or a tool, a :data:`CRAFT_GOALS` staple, a part
    of at least :data:`MIN_CONSUMERS` kinds of things, or a machine (three or more different
    ingredients). Everything else is decoration.
    """
    peaceful = server.difficulty == "peaceful"
    cached = server.valuation.craft_tables.get(peaceful)
    if cached is not None:
        return cached
    raw = _raw_needs(server)
    # Slots as (alternatives, how many): a 9-slot block recipe costs one lookup.
    recipes: list[tuple[str, int, dict[tuple[str, ...], int], str | None]] = []
    for r in server.recipes:
        if r.get("type") in PARTIAL_RECIPE_TYPES:
            continue
        out, slots = str(r.get("out") or ""), {}
        for slot in r.get("in") or []:
            key = tuple(str(a) for a in slot)
            slots[key] = slots.get(key, 0) + 1
        if not slots or not out or out in raw:
            continue
        if server.available is not None and out not in server.available:
            continue
        recipes.append((out, max(1, int(r.get("count") or 1)), slots,
                        _made_by(str(r.get("type") or ""))))

    needs = dict(raw)

    def cost(count: int, slots: dict[tuple[str, ...], int]) -> Need | None:
        picked = [
            (min((needs[a] for a in alts if a in needs), key=lambda x: x.order, default=None),
             times)
            for alts, times in slots.items()
        ]
        if any(need is None for need, _ in picked):
            return None
        return Need(
            max(need.tier for need, _ in picked),
            frozenset().union(*(need.dims for need, _ in picked)),
            (sum(need.minutes * times for need, times in picked) + CRAFT_MIN) / count,
        )

    best: dict[str, int] = {}  # output -> index of its cheapest recipe
    changed = True
    while changed:
        changed = False
        for n, (out, count, slots, _how) in enumerate(recipes):
            new = cost(count, slots)
            if new is None:
                continue
            old = needs.get(out)
            if old is None or (new.tier, len(new.dims), new.minutes + 1e-9) < old.order:
                needs[out] = new
                best[out] = n
                changed = True

    consumers: dict[str, set[tuple[str, str]]] = {}
    alone: dict[str, set[str]] = {}  # output -> what it is made from with nothing else
    for out, _count, slots, _how in recipes:
        if len(slots) == 1:
            alone.setdefault(out, set()).update(next(iter(slots)))
    # Cheapest countable route: a machine may be cheaper, but missions cannot count it.
    by_hand: dict[str, tuple[Need, str, int]] = {}
    for out, count, slots, how in recipes:
        # Packing (ingot <-> block) makes nothing new.
        packing = len(slots) == 1 and any(out in alone.get(a, ()) for a in next(iter(slots)))
        need = cost(count, slots) if how and not packing else None
        if how and need and (out not in by_hand or need.order < by_hand[out][0].order):
            by_hand[out] = (need, how, count)
        if len(slots) > 1:
            for alts in slots:
                for a in alts:
                    if _kind(a) != _kind(out):
                        consumers.setdefault(a, set()).add(_kind(out))

    goals: dict[str, int] = {}
    made_by: dict[str, str] = {}
    variants: dict[tuple[Any, ...], str] = {}
    for out in sorted(best, key=lambda i: (needs[i].minutes, i)):
        _out, count, slots, _how = recipes[best[out]]
        how = by_hand[out][1] if out in by_hand else None
        if out in raw or is_denied(out):
            continue
        tool = server.max_stack.get(out) == 1
        if gear_tier(out) is not None:
            most = 0 if _material(out) == "golden" else 1
        elif out in CRAFT_GOALS:
            most = CRAFT_GOALS[out]
        elif tool or (count == 1 and len(slots) >= 3):
            # One of each: a birch boat or a blue bed is the same thing as an oak or a red one.
            shape = (*_kind(out), tool, 0 if tool else sum(slots.values()))
            most = 1 if variants.setdefault(shape, out) == out else 0
        elif len(consumers.get(out, ())) >= MIN_CONSUMERS and (len(slots) > 1 or how == "smelt"):
            most = 64
        else:
            most = 0
        if most:
            goals[out] = most
            if how:
                made_by[out] = how
    table = CraftTable(
        raw, needs, goals,
        by_hand,
        made_by,
        {out: {a for alts in recipes[n][2] for a in alts} for out, n in best.items()},
    )
    server.valuation.craft_tables[peaceful] = table
    return table


def _material(item_id: str) -> str:
    return item_id.split(":", 1)[-1].split("_", 1)[0]


def useful_to(item_id: str, player: PlayerContext, server: ServerContext) -> bool:
    """False for gear no better than what the player has and for a second single-use tool."""
    tier = gear_tier(item_id)
    if tier is None:
        return not (craft_table(server).goals.get(item_id) == 1 and player.owned.get(item_id))
    if _material(item_id) == "golden" or tier < min(player.tier, 3):
        return False
    slot = item_id.rsplit("_", 1)[-1]
    return all(
        (gear_tier(o) or 0) < tier
        for o, n in player.owned.items() if n > 0 and o.rsplit("_", 1)[-1] == slot
    )


def reward_stacks(server: ServerContext) -> dict[str, int]:
    """Most of each item one reward may hold: no ten buckets, no two brewing stands."""
    goals = craft_table(server).goals
    return server.max_stack | {
        i: min(n, server.max_stack.get(i) or 64) for i, n in goals.items()
    }


def related_items(c: Candidate, server: ServerContext) -> set[str]:
    """The objective's item, its ingredients and what is made straight from it: no reward."""
    item = MINEABLE[c.subject] if c.template == "mine" else c.subject
    parts = craft_table(server).parts
    return {item} | parts.get(item, set()) | {out for out, used in parts.items() if item in used}


def objective_feasible(
    template: str, subject: str, player: PlayerContext, server: ServerContext
) -> bool:
    """The feasibility predicate (also used by the guardrail tests)."""
    if template == "level":
        return True
    if template == "dimension":
        return subject not in player.dims_visited and player.tier >= DIMENSION_MIN_TIER.get(
            subject, 5
        )
    return any(
        info.template == template and info.subject == subject and _suits(info, player, server)
        for info in subject_table(server)
    )


def _suits(info: SubjectInfo, player: PlayerContext, server: ServerContext) -> bool:
    # Only dimensions the player has been to: getting there is a mission of its own.
    if info.tier > player.tier or not info.dims <= player.dims_visited:
        return False
    if info.template == "kill":
        # Farm animals feed a beginner; nobody in iron needs to be told to hunt chickens.
        return player.tier <= 1 if info.danger < 1 else info.tier >= player.tier - TIER_SPAN
    if info.template == "craft" and server.max_stack.get(info.subject) == 1:
        return useful_to(info.subject, player, server)  # a missing tool is never beneath anyone
    return info.tier >= player.tier - TIER_SPAN and useful_to(info.subject, player, server)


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
    item: str  # what the player ends up with ("" for kills)
    metric: str
    unit_value: float
    tier: int
    dims: frozenset[str]
    danger: float
    server_rate: float
    most: int = MAX_QUANTITY
    batch: int = 1

    @property
    def dimension(self) -> str | None:
        if not self.dims:
            return None
        return max(self.dims, key=lambda d: DIMENSION_RHO.get(d, 1.0))


def subject_table(server: ServerContext) -> list[SubjectInfo]:
    """Server-level feasibility (denylist, modset, recipes, value) computed once per context."""
    if server._subject_cache is not None:
        return server._subject_cache
    val = server.valuation
    crafts = craft_table(server)
    table: list[SubjectInfo] = []

    def add(template: str, subject: str, item: str, need: Need, unit_value: float,
            danger: float = 1.0, minutes: float = 0.0, most: int = MAX_QUANTITY,
            batch: int = 1) -> None:
        if is_denied(subject, extra_deny=server.extra_deny) or is_denied(
            item or subject, extra_deny=server.extra_deny
        ):
            return
        if item and server.available is not None and subject not in server.available:
            return
        if unit_value <= 0:
            return
        metric = f"{_EVENTS[template][0]}:{subject}"
        rate = server.server_rates.get(metric, 0.0)
        if minutes:  # rarely made is not slow to make: the materials set the pace
            rate = max(rate, 1.0 / minutes)
        table.append(SubjectInfo(
            template, subject, item, metric, unit_value, need.tier, need.dims, danger,
            rate or prior_rate(metric, unit_value),
            most, batch,
        ))

    for item in [*GATHERABLE, *sorted(set(server.extra_gatherable) - set(GATHERABLE))]:
        if item in crafts.raw:
            stack = server.max_stack.get(item) or 64
            add("gather", item, item, crafts.raw[item], val.value(item),
                most=min(stack, MAX_SCARCE) if stack < 64 or val.value(item) > 4 else MAX_QUANTITY)
    for block, item in MINEABLE.items():
        if item in crafts.raw:
            add("mine", block, item, crafts.raw[item], val.value(item),
                most=MAX_SCARCE if val.value(item) > 4 else MAX_QUANTITY)
    for mob, (tier, dim, danger, value) in MOBS.items():
        if danger >= 1 and server.difficulty == "peaceful":
            continue
        add("kill", mob, "", Need(tier, frozenset([dim] if dim else ()), 0.0), value, danger,
            most=MAX_KILLS)
    for out, how in crafts.made_by.items():
        need, _how, batch = crafts.by_hand[out]
        add(how, out, out, need, val.value(out), minutes=need.minutes, most=crafts.goals[out],
            batch=batch)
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
    recent_items = {
        MINEABLE.get(subject, subject) if template == "mine" else subject
        for template, _, subject in (key.partition(":") for key in recent)
    }
    out: list[Candidate] = []
    for info in subject_table(server):
        if (info.item or info.subject) in recent_items or not _suits(info, player, server):
            continue
        held = player.owned.get(info.item, 0)
        if held and held >= (server.max_stack.get(info.item) or 64):
            continue  # a full stack is plenty
        dimension = info.dimension
        rho = base_rho * DIMENSION_RHO.get(dimension or "", 1.0) * max(info.danger, 0.5)
        rate = max(
            eb_rate(metrics.get(info.metric, 0.0), minutes, info.server_rate),
            skill * info.server_rate,
        )
        event, match_key = _EVENTS[info.template]
        ideal = target * rate / rho
        seen: set[int] = set()
        for factor in QUANTITY_FACTORS:
            qty = nice_quantity(ideal * factor)
            qty = min(qty, info.most)
            if info.batch > 1:  # whole crafts only
                crafts = min(math.ceil(qty / info.batch), max(info.most // info.batch, 1))
                qty = crafts * info.batch
            if qty in seen or qty <= held:
                continue
            seen.add(qty)
            effort = qty / rate
            d = effort * rho
            if not low <= d <= high:
                continue
            out.append(Candidate(
                info.template, info.subject,
                {"event": event, "match": {match_key: info.subject}, "count": qty},
                info.metric, qty, rate, effort, rho, d, f"{info.template}:{info.subject}",
                unit_value=info.unit_value, obj_tier=info.tier, dimension=dimension,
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
