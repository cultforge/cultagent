"""Difficulty and effort model (plan §5.3.3). Pure functions.

* Empirical-Bayes rate: ``rate = (C + K * server_rate) / (T + K)`` with ``K = 30`` active
  minutes of pseudo-observations (``server_rate`` falls back to the global prior).
* Expected effort ``E = N / rate`` minutes; risk multiplier ``rho``; difficulty ``D = E * rho``.
* Comfort target ``D*``: a staircase controller (x1.1 per completion, x0.85 per expiry,
  x0.8 per abandon) anchored on the geometric mean of recent completed difficulties; see
  ``docs/automation/planner.md`` for why this replaces the plan's pure geometric mean.
* Progression tier 0..5 from tools/armour, key advancements and dimensions visited.
"""

from __future__ import annotations

import math
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from functools import lru_cache
from typing import Any

K_PSEUDO_MINUTES = 30.0
WORLD_DIFFICULTY_RHO = {"peaceful": 0.8, "easy": 1.0, "normal": 1.15, "hard": 1.35}
DIFFICULTY_INDEX = {"peaceful": 0, "easy": 1, "normal": 2, "hard": 3}
DIMENSION_RHO = {"minecraft:the_nether": 1.4, "minecraft:the_end": 1.6}
HARDCORE_RHO = 1.5

#: Staircase steps for the comfort target. Equilibrium completion probability p solves
#: p*ln(UP) = (1-p)*ln(1/DOWN): ln1.1 / (ln1.1 + ln(1/0.85)) ~ 0.63 (inside 55-80%).
COMFORT_UP = 1.10
COMFORT_DOWN_EXPIRED = 0.85
COMFORT_DOWN_ABANDONED = 0.80
ANCHOR_FACTOR = 2.5
COMFORT_MIN = 3.0
COMFORT_MAX = 24 * 60.0
DEFAULT_SESSION_MIN = 30.0


def eb_rate(count: float, active_minutes: float, server_rate: float) -> float:
    """Empirical-Bayes rate per active minute (never zero)."""
    server_rate = max(server_rate, 1e-4)
    rate = (max(count, 0.0) + K_PSEUDO_MINUTES * server_rate) / (
        max(active_minutes, 0.0) + K_PSEUDO_MINUTES
    )
    return max(rate, 1e-4)


def expected_effort(quantity: float, rate: float) -> float:
    return float(quantity) / max(rate, 1e-4)


def risk_multiplier(
    *,
    difficulty: str = "normal",
    hardcore: bool = False,
    local_difficulty: float | None = None,
    dimension: str | None = None,
    mob_danger: float = 1.0,
    deaths_per_hour: float = 0.0,
) -> float:
    rho = WORLD_DIFFICULTY_RHO.get(difficulty, 1.15)
    if hardcore:
        rho *= HARDCORE_RHO
    if local_difficulty is not None:
        # Effective local difficulty 0..6.75 -> 1.0..1.3
        rho *= 1.0 + 0.3 * min(max(local_difficulty, 0.0), 6.75) / 6.75
    rho *= DIMENSION_RHO.get(dimension or "", 1.0)
    rho *= max(mob_danger, 0.5)
    # A player who dies often finds risky objectives harder: +10 % per death/hour, max +50 %.
    rho *= 1.0 + min(max(deaths_per_hour, 0.0) * 0.1, 0.5)
    return rho


@dataclass
class Comfort:
    """Per-player comfort target state (persisted in kv ``planner_comfort``)."""

    target: float
    completed: list[float]
    consecutive_expiries: int = 0

    def to_json(self) -> dict[str, Any]:
        return {
            "target": round(self.target, 4),
            "completed": [round(x, 4) for x in self.completed[-5:]],
            "expiries": self.consecutive_expiries,
        }

    @classmethod
    def from_json(cls, raw: Mapping[str, Any] | None, cold_start: float) -> Comfort:
        if not raw:
            return cls(target=cold_start, completed=[])
        return cls(
            target=float(raw.get("target") or cold_start),
            completed=[float(x) for x in raw.get("completed") or []],
            consecutive_expiries=int(raw.get("expiries") or 0),
        )


def cold_start_comfort(playtime_s: float, sessions: int) -> float:
    """0.5 x average session length (minutes)."""
    avg = (playtime_s / 60.0 / sessions) if sessions > 0 and playtime_s > 0 else DEFAULT_SESSION_MIN
    return clamp(0.5 * avg, COMFORT_MIN, COMFORT_MAX)


def update_comfort(state: Comfort, outcome: str, difficulty: float) -> Comfort:
    """Apply one resolved mission (completed | expired | abandoned)."""
    target = state.target
    completed = list(state.completed)
    expiries = state.consecutive_expiries
    if outcome == "completed":
        completed = (completed + [difficulty])[-5:]
        expiries = 0
        target *= COMFORT_UP
        # Anchor: never more than 2.5x the geometric mean of what was actually achieved.
        gm = geometric_mean(completed)
        target = min(target, gm * ANCHOR_FACTOR) if gm > 0 else target
    elif outcome == "expired":
        expiries += 1
        target *= COMFORT_DOWN_EXPIRED
        if expiries >= 2:
            target *= COMFORT_DOWN_EXPIRED  # two in a row: back off harder
    elif outcome == "abandoned":
        expiries = 0
        target *= COMFORT_DOWN_ABANDONED
    return Comfort(clamp(target, COMFORT_MIN, COMFORT_MAX), completed, expiries)


def geometric_mean(values: Iterable[float]) -> float:
    vals = [v for v in values if v > 0]
    if not vals:
        return 0.0
    return math.exp(sum(math.log(v) for v in vals) / len(vals))


def clamp(x: float, lo: float, hi: float) -> float:
    return max(lo, min(x, hi))


# --- progression tier -------------------------------------------------------------------

_MATERIAL_TIER = (
    ("netherite_", 4),
    ("diamond_", 3),
    ("iron_", 2),
    ("stone_", 1),
    ("wooden_", 0),
    ("leather_", 0),
    ("chainmail_", 2),
    ("golden_", 1),
)
_GEAR_SUFFIXES = (
    "_pickaxe", "_axe", "_sword", "_shovel", "_hoe", "_helmet", "_chestplate", "_leggings",
    "_boots",
)
ADVANCEMENT_TIER = {
    "minecraft:story/upgrade_tools": 1,
    "minecraft:story/smelt_iron": 2,
    "minecraft:story/mine_diamond": 3,
    "minecraft:nether/obtain_ancient_debris": 4,
    "minecraft:end/kill_dragon": 5,
}
DIMENSION_TIER = {"minecraft:the_nether": 2, "minecraft:the_end": 4}


@lru_cache(maxsize=65536)
def gear_tier(item_id: str) -> int | None:
    path = item_id.split(":", 1)[-1]
    if not path.endswith(_GEAR_SUFFIXES):
        return None
    for prefix, tier in _MATERIAL_TIER:
        if path.startswith(prefix):
            return tier
    return None


def progression_tier(
    snapshot: Mapping[str, Any] | None,
    *,
    advancements: Iterable[str] = (),
    dimensions_visited: Iterable[str] = (),
) -> int:
    tier = 0
    snap = snapshot or {}
    for key in ("inventory", "armor", "offhand", "ender_chest"):
        for stack in snap.get(key) or ():
            if isinstance(stack, Mapping):
                t = gear_tier(str(stack.get("item") or ""))
                if t is not None:
                    tier = max(tier, t)
    for adv in list(advancements) + list(snap.get("advancements") or []):
        tier = max(tier, ADVANCEMENT_TIER.get(str(adv), 0))
    dims = set(dimensions_visited)
    if snap.get("dim"):
        dims.add(str(snap["dim"]))
    for dim in dims:
        tier = max(tier, DIMENSION_TIER.get(dim, 0))
    return min(tier, 5)
