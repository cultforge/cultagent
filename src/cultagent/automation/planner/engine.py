"""One planner decision for one player (plan §5.3.4-5.3.5), with its explanation.

``decide`` is synchronous and pure given its inputs (contexts, model, rng); the service wraps
it with the CPU budget. The guardrails (difficulty band, rarity cap, budget, daily cap,
denylist, feasibility) are enforced here and never relaxed by the policy: the policy only
ranks candidates that already passed them.
"""

from __future__ import annotations

import math
import random
import uuid
from dataclasses import dataclass, field
from typing import Any

from cultagent.automation.planner.effort import DIFFICULTY_INDEX
from cultagent.automation.planner.generator import (
    FAMILIES,
    Candidate,
    PlayerContext,
    ServerContext,
    describe,
    generate,
    related_items,
    reward_stacks,
    useful_to,
)
from cultagent.automation.planner.policy import LinUCB, choose
from cultagent.automation.planner.rewards import (
    B_MIN,
    Bundle,
    RankedPool,
    rank_pool,
    rarity_cap,
    reward_budget,
    select_bundle,
)

FEATURES: tuple[str, ...] = (
    "bias",
    "tier",
    "tier_gap",
    "log_worth",
    "worth_percentile",
    "log_playtime_h",
    "sessions_7d",
    "deaths_per_hour",
    "xp_level",
    "world_difficulty",
    "local_difficulty",
    "in_nether",
    "in_end",
    *(f"family_{f}" for f in FAMILIES),
    "log_difficulty",
    "log_difficulty_ratio",
    "log_reward_value",
    "reward_rarity",
    "window_h",
    "completion_rate",
)
D_FEATURES = len(FEATURES)


@dataclass
class Decision:
    decision_id: str
    player_uuid: str
    candidate: Candidate
    bundle: Bundle
    budget: float
    rarity_cap: int
    window_h: int
    features: list[float]
    propensity: float
    explored: bool
    explain: dict[str, Any] = field(default_factory=dict)

    def mission_doc(self) -> dict[str, Any]:
        c = self.candidate
        title, description = describe(c)
        return {
            "mission_id": f"planner:{uuid.UUID(self.decision_id[3:]).hex}"
            if self.decision_id.startswith("pd_")
            else f"planner:{uuid.uuid4().hex}",
            "source": "planner",
            "title": title,
            "description": description,
            "assignment": {"mode": "auto"},
            "window": {"duration": f"{self.window_h}h"},
            "objectives": [dict(c.objective)],
            "rewards": self.bundle.rewards(),
            "repeat": "once",
            "meta": {
                "difficulty_index": round(c.difficulty, 2),
                "est_minutes": round(c.effort_min, 1),
                "reward_value": round(self.bundle.value, 2),
                "reward_rarity": self.bundle.rarity,
                "explain": self.explain,
                "decision_id": self.decision_id,
            },
        }


@dataclass
class NoDecision:
    reason: str
    detail: dict[str, Any] = field(default_factory=dict)


def window_hours(difficulty: float) -> int:
    return int(min(72, max(24, 24 + difficulty / 60.0 * 12)))


_FAMILY_ONE_HOT = {f: tuple(1.0 if f == g else 0.0 for g in FAMILIES) for f in FAMILIES}


def player_features(player: PlayerContext, server: ServerContext) -> tuple[float, ...]:
    """Candidate-independent part of the context (computed once per decision)."""
    return (
        math.log1p(max(player.worth, 0.0)) / 10.0,
        player.worth_percentile,
        math.log1p(player.active_minutes / 60.0) / 5.0,
        min(player.sessions_7d, 30.0) / 10.0,
        min(player.deaths_per_hour, 10.0) / 5.0,
        min(player.xp_level, 60) / 30.0,
        DIFFICULTY_INDEX.get(server.difficulty, 2) / 3.0 + (0.5 if server.hardcore else 0.0),
        (player.local_difficulty or 0.0) / 6.75,
    )


def features(
    player: PlayerContext,
    server: ServerContext,
    c: Candidate,
    reward_value: float,
    reward_rarity: int,
    window_h: int,
    static: tuple[float, ...] | None = None,
) -> list[float]:
    """The ``FEATURES`` vector for one (player, candidate) pair."""
    return [
        1.0,
        player.tier / 5.0,
        (c.obj_tier - player.tier) / 2.0,
        *(static if static is not None else player_features(player, server)),
        1.0 if c.dimension == "minecraft:the_nether" else 0.0,
        1.0 if c.dimension == "minecraft:the_end" else 0.0,
        *_FAMILY_ONE_HOT[c.family],
        math.log1p(c.difficulty) / 5.0,
        math.log(c.difficulty / max(player.comfort, 1e-3)),
        math.log1p(max(reward_value, 0.0)) / 10.0,
        reward_rarity / 4.0,
        window_h / 72.0,
        player.completion_rate,
    ]


def decide(
    player: PlayerContext,
    server: ServerContext,
    *,
    model: LinUCB | None,
    rng: random.Random,
    epsilon: float = 0.1,
    decision_id: str | None = None,
) -> Decision | NoDecision:
    remaining = server.daily_cap - player.issued_today
    if remaining < B_MIN:
        return NoDecision("daily_cap_reached", {"cap": server.daily_cap,
                                                "issued_today": player.issued_today})
    candidates = generate(player, server)
    if not candidates:
        return NoDecision("no_feasible_candidates", {"comfort": player.comfort})

    # Score with the provisional budget and rarity cap (the plan's pipeline selects the reward
    # bundle after the policy has chosen); bundles are built only for the chosen candidate.
    static = player_features(player, server)
    comfort = max(player.comfort, 1e-3)
    scored: list[tuple[Candidate, float, int, int, list[float] | None]] = []
    for c in candidates:
        cap = rarity_cap(player.tier, c.difficulty / comfort)
        budget = reward_budget(server.beta, c.effort_min, c.rho, player.tier)
        wh = window_hours(c.difficulty)
        phi = (
            features(player, server, c, min(budget, remaining), cap, wh, static)
            if model is not None
            else None  # heuristic policy: only the chosen candidate's context is needed
        )
        scored.append((c, budget, cap, wh, phi))

    # Heuristic policy (model=None): prefer difficulty close to the comfort target.
    heuristic = [-abs(math.log(s[0].difficulty / max(player.comfort, 1e-3))) for s in scored]
    contexts = [s[4] or [] for s in scored]
    picked = choose(model, contexts, rng, epsilon=epsilon, fallback_scores=heuristic)
    ranked_pools: dict[int, RankedPool] = {}
    order = [picked.index] + [i for i in picked.ranking if i != picked.index]
    chosen: tuple[Candidate, Bundle, float, int, int, list[float] | None] | None = None
    for i in order:
        c, budget, cap, wh, phi = scored[i]
        if cap not in ranked_pools:
            pool = [i for i in server.pool_for(player.tier, cap) if useful_to(i, player, server)]
            ranked_pools[cap] = rank_pool(
                server.valuation, pool, owned=player.owned, max_stack=reward_stacks(server),
                player_tier=player.tier, seed=f"{player.uuid}:{c.family_key}",
            )
        bundle = select_bundle(ranked_pools[cap].without(related_items(c, server)), budget,
                               remaining_daily=remaining)
        if not bundle.empty:
            chosen = (c, bundle, budget, cap, wh, phi)
            break
    if chosen is None:
        return NoDecision("no_affordable_reward", {"remaining_daily": remaining})
    c, bundle, budget, cap, wh, phi = chosen
    if phi is None:
        phi = features(player, server, c, min(budget, remaining), cap, wh, static)
    did = decision_id or f"pd_{uuid.UUID(int=rng.getrandbits(128), version=4)}"
    top = [
        {
            "objective": scored[i][0].family_key,
            "count": scored[i][0].quantity,
            "difficulty": round(scored[i][0].difficulty, 2),
            "score": round(picked.scores[i][0], 4),
        }
        for i in picked.ranking[:5]
    ]
    explain = {
        "policy": "linucb" if model is not None else "heuristic",
        "explored": picked.explored,
        "propensity": round(picked.propensity, 6),
        "comfort_target": round(player.comfort, 2),
        "tier": player.tier,
        "inventory_worth": round(player.worth, 2),
        "worth_percentile": round(player.worth_percentile, 3),
        "rate_per_min": round(c.rate, 4),
        "risk": round(c.rho, 3),
        "budget": round(budget, 2),
        "rarity_cap": cap,
        "daily_remaining": round(remaining, 2),
        "candidates": len(scored),
        "reward_fallback": c is not scored[picked.index][0],
        "top": top,
    }
    return Decision(
        decision_id=did,
        player_uuid=player.uuid,
        candidate=c,
        bundle=bundle,
        budget=budget,
        rarity_cap=cap,
        window_h=wh,
        features=phi,
        propensity=picked.propensity,
        explored=picked.explored,
        explain=explain,
    )
