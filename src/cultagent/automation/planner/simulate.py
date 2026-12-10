"""Synthetic players and a closed-loop simulator (plan §6e; used by tests and planner_lab).

Pure Python and deterministic for a given ``random.Random``. Nothing here runs in production
code paths; it exists so guardrails and convergence can be checked without a game server.
"""

from __future__ import annotations

import math
import random
from dataclasses import dataclass, field
from functools import lru_cache
from typing import Any

from cultagent.automation.planner.base_values import (
    BUILTIN_RECIPES,
    DIMENSION_MIN_TIER,
    prior_rate,
)
from cultagent.automation.planner.effort import Comfort, update_comfort
from cultagent.automation.planner.engine import D_FEATURES, Decision, decide
from cultagent.automation.planner.generator import PlayerContext, ServerContext
from cultagent.automation.planner.policy import LinUCB
from cultagent.automation.planner.valuation import Valuation, compute_valuation

TOOLS = ("wooden", "stone", "iron", "diamond", "netherite", "netherite")
OUTCOME_REWARD = {"completed": 1.0, "expired": 0.0, "abandoned": -0.25}


@lru_cache(maxsize=1)
def vanilla_valuation() -> Valuation:
    return compute_valuation({}, [])


def synthetic_server(rng: random.Random, valuation: Valuation | None = None) -> ServerContext:
    valuation = valuation or vanilla_valuation()
    recipe_types: dict[str, set[str]] = {}
    for r in BUILTIN_RECIPES:
        recipe_types.setdefault(r["out"], set()).add(r["type"])
    return ServerContext(
        valuation=valuation,
        difficulty=rng.choice(["peaceful", "easy", "normal", "hard"]),
        hardcore=rng.random() < 0.05,
        server_rates={},
        beta=rng.uniform(0.5, 8.0),
        daily_cap=rng.choice([64.0, 200.0, 1000.0, 5000.0]),
        available=None,
        recipe_types=recipe_types,
        max_stack={},
    )


def random_player(rng: random.Random, server: ServerContext, uuid: str = "") -> PlayerContext:
    tier = rng.randint(0, 5)
    dims = {"minecraft:overworld"}
    for dim, need in DIMENSION_MIN_TIER.items():
        if tier >= need and rng.random() < 0.6:
            dims.add(dim)
    owned = {}
    for item in rng.sample(sorted(server.valuation.values), k=min(12, len(server.valuation.values))):
        if rng.random() < 0.5:
            owned[item] = rng.randint(1, 128)
    owned[f"minecraft:{TOOLS[tier]}_pickaxe"] = 1
    metrics = {}
    for item in ("minecraft:cobblestone", "minecraft:oak_log", "minecraft:coal",
                 "minecraft:raw_iron", "minecraft:diamond"):
        if rng.random() < 0.7:
            metrics[f"item_collected:{item}"] = float(rng.randint(0, 5000))
    families = ["gather:minecraft:cobblestone", "kill:minecraft:zombie", "mine:minecraft:stone",
                "level:xp", "gather:minecraft:oak_log"]
    return PlayerContext(
        uuid=uuid or f"p{rng.getrandbits(32):08x}",
        tier=tier,
        worth=rng.uniform(0, 50000),
        worth_percentile=rng.random(),
        active_minutes=rng.uniform(0, 20000),
        sessions_7d=rng.uniform(0, 20),
        deaths_per_hour=rng.uniform(0, 3),
        xp_level=rng.randint(0, 50),
        dimension=rng.choice(sorted(dims)),
        dims_visited=dims,
        local_difficulty=rng.choice([None, rng.uniform(0, 6.75)]),
        metrics=metrics,
        owned=owned,
        comfort=math.exp(rng.uniform(math.log(3), math.log(600))),
        recent_families=rng.sample(families, k=rng.randint(0, 3)),
        completion_rate=rng.random(),
        issued_today=rng.uniform(0, server.daily_cap * 1.2),
    )


@dataclass
class SimPlayer:
    ctx: PlayerContext
    skill: float  # multiplier on the prior rates
    patience_min: float  # typical effort the player invests per mission window
    comfort: Comfort = field(default_factory=lambda: Comfort(15.0, []))
    outcomes: list[str] = field(default_factory=list)


def make_sim_players(rng: random.Random, n: int, server: ServerContext) -> list[SimPlayer]:
    players = []
    for i in range(n):
        ctx = random_player(rng, server, uuid=f"sim{i:04d}")
        ctx.issued_today = 0.0
        ctx.recent_families = []
        ctx.metrics = {}
        ctx.active_minutes = 0.0
        players.append(
            SimPlayer(
                ctx=ctx,
                skill=math.exp(rng.uniform(math.log(0.3), math.log(3.0))),
                patience_min=rng.uniform(20.0, 240.0),
                comfort=Comfort(15.0, []),
            )
        )
    return players


def _true_effort(decision: Decision, player: SimPlayer) -> float:
    c = decision.candidate
    if c.template == "dimension":
        return c.effort_min * c.rho / player.skill
    rate = prior_rate(c.metric, c.unit_value) * player.skill
    return c.quantity / max(rate, 1e-4) * c.rho


def simulate(
    *,
    seed: int = 7,
    players: int = 40,
    decisions: int = 120,
    use_model: bool = True,
    epsilon: float = 0.1,
    alpha0: float = 1.0,
) -> dict[str, Any]:
    """Closed loop: planner proposes, synthetic players complete with
    ``p = exp(-true_difficulty / patience)``; returns completion rates per phase."""
    rng = random.Random(seed)
    server = synthetic_server(rng)
    server.daily_cap = 1e12  # economy guard is tested separately
    sims = make_sim_players(rng, players, server)
    model = LinUCB(d=D_FEATURES, alpha0=alpha0) if use_model else None
    outcomes: list[list[int]] = [[] for _ in range(decisions)]
    log: list[dict[str, Any]] = []
    for step in range(decisions):
        for sim in sims:
            sim.ctx.comfort = sim.comfort.target
            result = decide(sim.ctx, server, model=model, rng=rng, epsilon=epsilon)
            if not isinstance(result, Decision):
                continue
            effort = _true_effort(result, sim)
            p = math.exp(-effort / sim.patience_min)
            done = rng.random() < p
            outcome = "completed" if done else "expired"
            if model is not None:
                model.update(result.features, OUTCOME_REWARD[outcome])
            sim.comfort = update_comfort(sim.comfort, outcome, result.candidate.difficulty)
            sim.outcomes.append(outcome)
            c = result.candidate
            spent = effort if done else sim.patience_min
            sim.ctx.active_minutes += spent
            if c.template not in ("level", "dimension"):
                got = c.quantity if done else int(c.quantity * spent / max(effort, 1e-6))
                sim.ctx.metrics[c.metric] = sim.ctx.metrics.get(c.metric, 0.0) + got
            sim.ctx.recent_families = (sim.ctx.recent_families + [c.family_key])[-3:]
            outcomes[step].append(1 if done else 0)
            log.append({"step": step, "player": sim.ctx.uuid, "propensity": result.propensity,
                        "done": done})

    def rate(lo: int, hi: int) -> float:
        flat = [x for step in outcomes[lo:hi] for x in step]
        return sum(flat) / len(flat) if flat else float("nan")

    half = decisions // 2
    return {
        "first_quarter": rate(0, max(1, decisions // 4)),
        "second_half": rate(half, decisions),
        "overall": rate(0, decisions),
        "decisions": sum(len(s) for s in outcomes),
        "model_updates": model.n if model else 0,
        "log": log,
    }
