"""Reward selection, rarity caps and economy guard (plan §5.3.5). Pure functions.

* Budget ``B = beta * E * rho * tier_scale[tier]`` clamped to ``[B_MIN, B_MAX[tier]]``;
  ``beta`` = median value collected per active minute on this server, scaled down by the
  inflation monitor.
* Rarity cap ``= min(tier_cap[tier], difficulty_cap(D / D*))``; ``legendary`` is never
  available to planner missions (owner-authored / approved guild missions only).
* Need-aware utility ``u(i) = v(i) / (1 + owned_i / max_stack_i)``, x1.5 for the next-tier
  tool/armour piece the player lacks.
* Bundle: greedy fill to ``[0.8 B, 1.1 B]``, at most 4 distinct items; XP fallback.
* Daily cap per player = 15 % of the median inventory worth of active players (floor);
  a bundle never exceeds what is left of it today.
"""

from __future__ import annotations

import math
import random
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

from cultagent.automation.planner.denylist import is_denied
from cultagent.automation.planner.effort import gear_tier
from cultagent.automation.planner.valuation import RARITY_TIERS, Valuation

TIER_SCALE = (1.0, 1.2, 1.5, 2.0, 2.5, 3.0)
B_MIN = 4.0
B_MAX = (64.0, 256.0, 1024.0, 4096.0, 8192.0, 16384.0)
#: Max rarity index per progression tier: stone tier caps at uncommon, epic needs tier >= 4.
TIER_RARITY_CAP = (1, 1, 2, 2, 3, 3)
PLANNER_MAX_RARITY = 3  # epic; legendary never comes from the planner
MAX_DISTINCT_ITEMS = 4
FILL_LOW = 0.8
FILL_HIGH = 1.1
DAILY_CAP_FRACTION = 0.15
DAILY_CAP_FLOOR = 64.0
INFLATION_TARGET = 0.05  # reward value issued per day / total tracked worth
DEFAULT_BETA = 2.0
XP_LEVEL_VALUE = 8.0
MAX_XP_LEVELS = 10
NEXT_TIER_BONUS = 1.5


def difficulty_rarity_cap(ratio: float) -> int:
    """Harder missions (relative to the player's comfort) unlock rarer rewards."""
    if ratio < 0.75:
        return 1
    if ratio < 1.4:
        return 2
    return 3


def rarity_cap(tier: int, ratio: float) -> int:
    tier = min(max(tier, 0), 5)
    return min(TIER_RARITY_CAP[tier], difficulty_rarity_cap(ratio), PLANNER_MAX_RARITY)


def reward_budget(beta: float, effort_min: float, rho: float, tier: int) -> float:
    tier = min(max(tier, 0), 5)
    raw = max(beta, 0.0) * max(effort_min, 0.0) * max(rho, 0.0) * TIER_SCALE[tier]
    return min(max(raw, B_MIN), B_MAX[tier])


def daily_cap(active_worths: Iterable[float]) -> float:
    data = sorted(w for w in active_worths if w >= 0)
    median = data[len(data) // 2] if data else 0.0
    return max(DAILY_CAP_FRACTION * median, DAILY_CAP_FLOOR)


def inflation_scale(issued_per_day: float, total_worth: float) -> float:
    """Multiplier for beta: 1.0 at or below target inflation, proportionally lower above."""
    if total_worth <= 0 or issued_per_day <= 0:
        return 1.0
    inflation = issued_per_day / total_worth
    if inflation <= INFLATION_TARGET:
        return 1.0
    return max(INFLATION_TARGET / inflation, 0.1)


@dataclass
class Bundle:
    items: list[tuple[str, int]] = field(default_factory=list)
    xp_levels: int = 0
    value: float = 0.0
    rarity_index: int = 0

    @property
    def empty(self) -> bool:
        return not self.items and self.xp_levels == 0

    def rewards(self) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        if self.items:
            out.append(
                {
                    "give_items": {
                        "items": [{"item": i, "count": n} for i, n in self.items],
                        "atomic": True,
                        "on_full": "defer",
                    }
                }
            )
        if self.xp_levels:
            out.append({"add_xp": {"levels": self.xp_levels}})
        return out

    @property
    def rarity(self) -> str:
        return RARITY_TIERS[self.rarity_index]


def reward_pool(
    valuation: Valuation,
    *,
    player_tier: int,
    cap_index: int,
    allowlist: Iterable[str] = (),
    extra_deny: Iterable[str] = (),
    allow_fallback: Iterable[str] = (),
    available: set[str] | None = None,
) -> list[str]:
    """Items eligible as rewards for this player (sorted for determinism)."""
    allow = set(allowlist)
    fallback_ok = set(allow_fallback)
    out = []
    for item_id, iv in valuation.values.items():
        if is_denied(item_id, extra_deny=extra_deny, allow=allow):
            continue
        if available is not None and item_id not in available and item_id not in allow:
            continue
        if iv.value <= 0:
            continue
        if iv.method == "fallback" and item_id not in fallback_ok and item_id not in allow:
            continue
        if RARITY_TIERS.index(iv.rarity_tier) > cap_index:
            continue
        if item_id not in allow and valuation.tier_of(item_id) > player_tier + 1:
            continue
        out.append(item_id)
    return sorted(out)


def _next_tier_piece(item_id: str, player_tier: int) -> bool:
    t = gear_tier(item_id)
    return t is not None and t == player_tier + 1


def rank_pool(
    valuation: Valuation,
    pool: Iterable[str],
    *,
    owned: Mapping[str, int],
    max_stack: Mapping[str, int],
    player_tier: int,
    seed: str = "",
) -> RankedPool:
    """Pool sorted by need-aware utility (computed once per player and rarity cap).

    ``seed`` varies the order a little, so missions do not all pay out the same item."""
    vary = random.Random(seed)
    taste = {i: vary.uniform(0.25, 1.0) for i in sorted(pool)} if seed else {}

    def utility(item_id: str) -> float:
        v = valuation.value(item_id)
        stack = max(int(max_stack.get(item_id) or 64), 1)
        u = v / (1.0 + owned.get(item_id, 0) / stack) * taste.get(item_id, 1.0)
        if owned.get(item_id, 0) == 0 and _next_tier_piece(item_id, player_tier):
            u *= NEXT_TIER_BONUS
        return u

    ordered = sorted(pool, key=lambda i: (-utility(i), i))
    entries = [
        (i, valuation.value(i), max(int(max_stack.get(i) or 64), 1), valuation.rarity_index(i))
        for i in ordered
    ]
    entries = [e for e in entries if e[1] > 0]
    return RankedPool(entries, min((e[1] for e in entries), default=math.inf))


@dataclass(frozen=True)
class RankedPool:
    entries: list[tuple[str, float, int, int]]  # item, value, max stack, rarity index
    min_value: float

    def without(self, items: set[str]) -> RankedPool:
        return RankedPool([e for e in self.entries if e[0] not in items], self.min_value)


def select_bundle(
    ranked: RankedPool,
    budget: float,
    *,
    remaining_daily: float,
) -> Bundle:
    """Greedy fill of a :func:`rank_pool` list to ``[0.8 B, min(1.1 B, remaining_daily)]``.

    Never exceeds the upper bound; returns an empty bundle when not even one XP level fits.
    """
    high = min(FILL_HIGH * budget, remaining_daily)
    low = min(FILL_LOW * budget, high)
    if high <= 0:
        return Bundle()
    bundle = Bundle()
    for item_id, v, stack, rarity in ranked.entries:
        room = high - bundle.value
        if room < ranked.min_value or len(bundle.items) >= MAX_DISTINCT_ITEMS:
            break
        if bundle.value >= low:
            break
        if v > room:
            continue
        # Fill toward the middle of the band, never above the top.
        want = (min(budget, high) - bundle.value) / v
        count = min(stack, max(0, math.floor(min(want, (high - bundle.value) / v))))
        if count < 1:
            continue
        bundle.items.append((item_id, count))
        bundle.value += v * count
        bundle.rarity_index = max(bundle.rarity_index, rarity)
    if bundle.value < low:
        levels = min(MAX_XP_LEVELS, math.floor((high - bundle.value) / XP_LEVEL_VALUE))
        target_levels = math.ceil((low - bundle.value) / XP_LEVEL_VALUE)
        levels = min(levels, max(target_levels, 1))
        if levels >= 1:
            bundle.xp_levels = levels
            bundle.value += levels * XP_LEVEL_VALUE
    bundle.value = round(bundle.value, 4)
    return bundle
