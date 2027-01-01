"""Item valuation, rarity tiers and inventory worth (plan §5.3.2). Pure functions.

1. Seeds for vanilla raw materials (:mod:`.base_values`).
2. EMC-style recipe-graph relaxation to a fixed point: for a recipe producing ``c x o``,
   ``cost = sum(min over alternatives v(ingredient)) + process_cost(type) - value(remainders)``,
   ``v(o) <- min(v(o), (1 + mu) * cost / c)``; at most 50 passes (``min`` makes cycles safe).
3. Fallback for items with no seed and no recipe path:
   ``rarity_base[forge rarity] * clamp(sqrt(median collect rate / item collect rate), 1, 20)``.
4. Modifiers for enchantments and durability (:func:`stack_value`).
5. Owner overrides win over everything.
6. Rarity tier = max(Forge rarity tier, value-percentile tier).
7. Inventory worth = sum of stack values over inventory, armor, offhand and ender chest.

The relaxation is written as a generator (:func:`relax_iter`) so the service can run it in
chunks between cooperative yields (§5.3.6).
"""

from __future__ import annotations

import bisect
import hashlib
import json
import math
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass, field
from typing import Any

from cultagent.automation.planner.base_values import (
    BUILTIN_RECIPES,
    DEFAULT_PROCESS_COST,
    ITEM_TIER,
    PARTIAL_RECIPE_TYPES,
    PROCESS_COST,
    SEED_VALUES,
    TAG_SEED_VALUES,
)
from cultagent.automation.planner.denylist import is_denied

MU = 0.05
RULES_VERSION = 2  # raise when seeds or relaxation change, so cached valuations are redone
MAX_PASSES = 50
RARITY_TIERS: tuple[str, ...] = ("common", "uncommon", "rare", "epic", "legendary")
FORGE_RARITY_TIER = {"common": 0, "uncommon": 1, "rare": 2, "epic": 3}
RARITY_BASE = {"common": 4.0, "uncommon": 32.0, "rare": 256.0, "epic": 2048.0}
#: Percentile boundaries for value tiers: <p50 common, p50-p80 uncommon, p80-p95 rare,
#: p95-p99 epic, >=p99 legendary.
PERCENTILES = (0.50, 0.80, 0.95, 0.99)
#: Per-level enchantment weight (value units); unknown enchantments use the default.
ENCHANT_WEIGHT: dict[str, float] = {
    "minecraft:mending": 512.0,
    "minecraft:silk_touch": 256.0,
    "minecraft:fortune": 192.0,
    "minecraft:looting": 160.0,
    "minecraft:efficiency": 64.0,
    "minecraft:unbreaking": 48.0,
    "minecraft:protection": 64.0,
    "minecraft:sharpness": 64.0,
}
DEFAULT_ENCHANT_WEIGHT = 48.0


@dataclass(frozen=True)
class ItemValue:
    value: float
    method: str  # seed | recipe | fallback | override
    rarity_tier: str = "common"


@dataclass
class Valuation:
    """Result of one valuation run (cached per modset hash)."""

    values: dict[str, ItemValue] = field(default_factory=dict)
    thresholds: tuple[float, ...] = (0.0, 0.0, 0.0, 0.0)
    modset_hash: str = ""
    passes: int = 0
    _tiers: dict[str, int] = field(default_factory=dict, repr=False, compare=False)
    #: generator.craft_table results; they live as long as the modset does.
    craft_tables: dict[bool, Any] = field(default_factory=dict, repr=False, compare=False)

    def value(self, item_id: str) -> float:
        iv = self.values.get(item_id)
        return iv.value if iv else 0.0

    def method(self, item_id: str) -> str | None:
        iv = self.values.get(item_id)
        return iv.method if iv else None

    def rarity_index(self, item_id: str) -> int:
        iv = self.values.get(item_id)
        return RARITY_TIERS.index(iv.rarity_tier) if iv else 0

    def rarity_of(self, value: float) -> str:
        return RARITY_TIERS[percentile_tier(value, self.thresholds)]

    def tier_of(self, item_id: str) -> int:
        cached = self._tiers.get(item_id)
        if cached is None:
            cached = self._tiers[item_id] = item_tier(item_id, self.value(item_id))
        return cached


def item_tier(item_id: str, value: float) -> int:
    """Progression tier of an item: explicit for vanilla, else derived from its value."""
    if item_id in ITEM_TIER:
        return ITEM_TIER[item_id]
    path = item_id.split(":", 1)[-1]
    for prefix, tier in (
        ("wooden_", 0), ("stone_", 1), ("iron_", 2), ("golden_", 2), ("diamond_", 3),
        ("netherite_", 4),
    ):
        if path.startswith(prefix):
            return tier
    for bound, tier in ((6, 0), (24, 1), (256, 2), (2048, 3), (8192, 4)):
        if value < bound:
            return tier
    return 5


def modset_hash(catalog_hashes: Mapping[str, Any] | None, overrides: Mapping[str, float]) -> str:
    raw = json.dumps(
        {
            "rules": RULES_VERSION,
            "catalog": dict(catalog_hashes or {}),
            "overrides": dict(sorted(overrides.items())),
        },
        sort_keys=True,
    )
    return hashlib.sha256(raw.encode()).hexdigest()[:32]


def percentile_tier(value: float, thresholds: tuple[float, ...]) -> int:
    """0..4 from the p50/p80/p95/p99 thresholds."""
    return bisect.bisect_right(list(thresholds), value) if value > 0 else 0


def _thresholds(values: Iterable[float]) -> tuple[float, ...]:
    data = sorted(v for v in values if v > 0)
    if not data:
        return (0.0, 0.0, 0.0, 0.0)
    out = []
    for p in PERCENTILES:
        idx = min(len(data) - 1, max(0, math.ceil(p * len(data)) - 1))
        out.append(data[idx])
    return tuple(out)


def expand_slot(slot: Iterable[str], tags: Mapping[str, list[str]]) -> list[str]:
    """Alternatives of a recipe slot; ``#ns:path`` entries expand to the tag's members."""
    out: list[str] = []
    for alt in slot:
        alt = str(alt)
        if alt.startswith("#"):
            out.extend(tags.get(alt[1:], ()))
        else:
            out.append(alt)
    return out


def tag_index(items: Mapping[str, Mapping[str, Any]]) -> dict[str, list[str]]:
    index: dict[str, list[str]] = {}
    for item_id, info in items.items():
        for tag in info.get("tags") or ():
            index.setdefault(str(tag).lstrip("#"), []).append(item_id)
    return index


def relax_iter(
    values: dict[str, float],
    recipes: list[dict[str, Any]],
    tags: Mapping[str, list[str]],
    *,
    locked: set[str],
    chunk: int = 400,
) -> Iterator[int]:
    """Relax ``values`` in place to a fixed point. Yields after every ``chunk`` recipes.

    The final yield value is the number of passes used.
    """
    slots_cache = [
        (
            str(r.get("out") or ""),
            max(1, int(r.get("count") or 1)),
            [expand_slot(s, tags) for s in (r.get("in") or [])],
            PROCESS_COST.get(str(r.get("type") or ""), DEFAULT_PROCESS_COST),
            list(r.get("rem") or []),
        )
        for r in recipes
    ]
    passes = 0
    for passes in range(1, MAX_PASSES + 1):
        changed = False
        for i, (out, count, slots, process, remainders) in enumerate(slots_cache):
            if i and i % chunk == 0:
                yield passes
            if not out or out in locked or not slots:
                continue
            cost = process
            usable = True
            for alternatives in slots:
                best = min((values[a] for a in alternatives if a in values), default=None)
                if best is None:
                    usable = False
                    break
                cost += best
            if not usable:
                continue
            cost -= sum(values.get(str(rem), 0.0) for rem in remainders)
            candidate = max((1.0 + MU) * cost / count, 0.01)
            current = values.get(out)
            if current is None or candidate < current - 1e-9:
                values[out] = candidate
                changed = True
        if not changed:
            break
    yield passes


def compute_valuation(
    catalog_items: Mapping[str, Mapping[str, Any]],
    recipes: list[dict[str, Any]],
    *,
    overrides: Mapping[str, float] | None = None,
    collect_rates: Mapping[str, float] | None = None,
    seeds: Mapping[str, float] | None = None,
    include_builtin_recipes: bool = True,
    catalog_hashes: Mapping[str, Any] | None = None,
) -> Valuation:
    """Synchronous convenience wrapper around :func:`valuation_steps`."""
    gen = valuation_steps(
        catalog_items,
        recipes,
        overrides=overrides,
        collect_rates=collect_rates,
        seeds=seeds,
        include_builtin_recipes=include_builtin_recipes,
        catalog_hashes=catalog_hashes,
    )
    while True:
        try:
            next(gen)
        except StopIteration as stop:
            return stop.value


def valuation_steps(
    catalog_items: Mapping[str, Mapping[str, Any]],
    recipes: list[dict[str, Any]],
    *,
    overrides: Mapping[str, float] | None = None,
    collect_rates: Mapping[str, float] | None = None,
    seeds: Mapping[str, float] | None = None,
    include_builtin_recipes: bool = True,
    catalog_hashes: Mapping[str, Any] | None = None,
) -> Iterator[None]:
    """Generator form: ``yield`` between chunks; ``return`` the :class:`Valuation`."""
    seeds = dict(SEED_VALUES if seeds is None else seeds)
    overrides = {k: float(v) for k, v in (overrides or {}).items() if float(v) >= 0}
    collect_rates = dict(collect_rates or {})
    all_recipes = [r for r in recipes if r.get("type") not in PARTIAL_RECIPE_TYPES]
    if include_builtin_recipes:
        known = {str(r.get("out")) for r in all_recipes}
        all_recipes.extend(r for r in BUILTIN_RECIPES if r["out"] not in known)
    tags = tag_index(catalog_items)
    for tag, value in TAG_SEED_VALUES.items():
        for item_id in tags.get(tag, ()):
            seeds.setdefault(item_id, value)

    values: dict[str, float] = dict(seeds)
    method: dict[str, str] = dict.fromkeys(seeds, "seed")
    locked = set(seeds)
    passes = 0
    for passes in relax_iter(values, all_recipes, tags, locked=locked):
        yield
    for item_id in values:
        method.setdefault(item_id, "recipe")

    # Fallback for catalog items with neither a seed nor a recipe path.
    rates = [r for r in collect_rates.values() if r > 0]
    median_rate = sorted(rates)[len(rates) // 2] if rates else 0.0
    for n, (item_id, info) in enumerate(catalog_items.items()):
        if n and n % 500 == 0:
            yield
        if item_id in values:
            continue
        rarity = str(info.get("rarity") or "common")
        base = RARITY_BASE.get(rarity, RARITY_BASE["common"])
        rate = collect_rates.get(item_id, 0.0)
        scarcity = 1.0
        if rate > 0 and median_rate > 0:
            scarcity = min(20.0, max(1.0, math.sqrt(median_rate / rate)))
        values[item_id] = base * scarcity
        method[item_id] = "fallback"

    for item_id, value in overrides.items():
        values[item_id] = value
        method[item_id] = "override"

    # Fallback values are guesses; counting hundreds of them as 4 made redstone look rare.
    thresholds = _thresholds(
        v for k, v in values.items() if method[k] != "fallback" and not is_denied(k)
    )
    out: dict[str, ItemValue] = {}
    for item_id, value in values.items():
        forge = FORGE_RARITY_TIER.get(
            str((catalog_items.get(item_id) or {}).get("rarity") or "common"), 0
        )
        tier = max(forge, percentile_tier(value, thresholds))
        out[item_id] = ItemValue(round(value, 4), method[item_id], RARITY_TIERS[tier])
    return Valuation(
        values=out,
        thresholds=thresholds,
        modset_hash=modset_hash(catalog_hashes, overrides),
        passes=passes,
    )


def stack_value(valuation: Valuation, stack: Mapping[str, Any]) -> float:
    """Value of one inventory stack incl. enchantments and durability."""
    item_id = str(stack.get("item") or "")
    count = max(0, int(stack.get("count") or 0))
    unit = valuation.value(item_id)
    enchants = stack.get("enchantments") or {}
    if isinstance(enchants, Mapping):
        unit += sum(
            max(0, int(level)) * ENCHANT_WEIGHT.get(str(ench), DEFAULT_ENCHANT_WEIGHT)
            for ench, level in enchants.items()
        )
    damage = stack.get("damage")
    max_damage = stack.get("max_damage")
    if damage is not None and max_damage:
        remaining = max(0.0, 1.0 - float(damage) / float(max_damage))
        unit *= remaining
    return unit * count


SNAPSHOT_CONTAINERS = ("inventory", "armor", "offhand", "ender_chest")


def inventory_worth(valuation: Valuation, snapshot: Mapping[str, Any] | None) -> float:
    if not snapshot:
        return 0.0
    total = 0.0
    for key in SNAPSHOT_CONTAINERS:
        for stack in snapshot.get(key) or ():
            if isinstance(stack, Mapping):
                total += stack_value(valuation, stack)
    return round(total, 4)


def owned_counts(snapshot: Mapping[str, Any] | None) -> dict[str, int]:
    out: dict[str, int] = {}
    for key in SNAPSHOT_CONTAINERS:
        for stack in (snapshot or {}).get(key) or ():
            if isinstance(stack, Mapping):
                item = str(stack.get("item") or "")
                out[item] = out.get(item, 0) + int(stack.get("count") or 0)
    return out


def worth_percentile(worth: float, population: Iterable[float]) -> float:
    data = sorted(population)
    if not data:
        return 0.5
    return bisect.bisect_right(data, worth) / len(data)
