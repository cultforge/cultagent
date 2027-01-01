"""Planner guardrails, property style (plan §7.1): over 10,000 random synthetic players the
planner never exceeds the rarity cap, the reward budget, the daily cap or the difficulty band,
and never offers denylisted or unobtainable objectives or rewards."""

from __future__ import annotations

import os
import random

from cultagent.automation.planner.denylist import is_denied
from cultagent.automation.planner.engine import D_FEATURES, Decision, NoDecision, decide
from cultagent.automation.planner.generator import (
    BAND_HIGH,
    BAND_LOW,
    objective_feasible,
)
from cultagent.automation.planner.policy import LinUCB
from cultagent.automation.planner.rewards import (
    B_MAX,
    FILL_HIGH,
    PLANNER_MAX_RARITY,
    rarity_cap,
)
from cultagent.automation.planner.simulate import random_player, synthetic_server
from cultagent.automation.planner.valuation import RARITY_TIERS

PLAYERS = int(os.environ.get("CULTAGENT_PLANNER_PLAYERS", "10000"))


def _violations(decision: Decision, player, server) -> list[str]:
    out = []
    c = decision.candidate
    comfort = player.comfort
    if not (BAND_LOW * comfort - 1e-9 <= c.difficulty <= BAND_HIGH * comfort + 1e-9):
        out.append("difficulty_band")
    cap = rarity_cap(player.tier, c.difficulty / comfort)
    if decision.bundle.rarity_index > cap or decision.bundle.rarity_index > PLANNER_MAX_RARITY:
        out.append("rarity_cap")
    if decision.bundle.value > FILL_HIGH * decision.budget + 1e-6:
        out.append("budget")
    if decision.budget > B_MAX[player.tier] + 1e-9:
        out.append("budget_max")
    if decision.bundle.value > server.daily_cap - player.issued_today + 1e-6:
        out.append("daily_cap")
    for item, count in decision.bundle.items:
        if is_denied(item, extra_deny=server.extra_deny):
            out.append("denied_reward")
        if count < 1:
            out.append("empty_stack")
        tier = RARITY_TIERS.index(server.valuation.values[item].rarity_tier)
        if tier > cap:
            out.append("item_rarity")
        if server.valuation.method(item) == "fallback":
            out.append("fallback_reward")
    if is_denied(c.subject, extra_deny=server.extra_deny):
        out.append("denied_objective")
    if not objective_feasible(c.template, c.subject, player, server):
        out.append("unobtainable")
    if c.template in ("gather", "mine", "craft", "smelt") and c.obj_tier > player.tier + 1:
        out.append("objective_tier")
    # "Enter the Nether" is the one mission about a place the player has not been.
    if c.template != "dimension" and c.dimension not in {None, *player.dims_visited}:
        out.append("dimension")
    if c.family_key in player.recent_families[-3:]:
        out.append("repeat_family")
    doc = decision.mission_doc()
    if not doc["rewards"] or not doc["objectives"]:
        out.append("empty_mission")
    return out


def _run(n: int, seed: int, model_factory) -> tuple[int, int, dict[str, int]]:
    rng = random.Random(seed)
    decisions = 0
    reasons: dict[str, int] = {}
    violations: list[tuple[int, list[str]]] = []
    server = synthetic_server(rng)
    for i in range(n):
        if i % 500 == 0:
            server = synthetic_server(rng)
            server.extra_deny = ["minecraft:diamond"] if rng.random() < 0.5 else []
        player = random_player(rng, server)
        result = decide(player, server, model=model_factory(rng), rng=rng, epsilon=0.1)
        if isinstance(result, NoDecision):
            reasons[result.reason] = reasons.get(result.reason, 0) + 1
            if result.reason == "daily_cap_reached":
                assert server.daily_cap - player.issued_today < 4.0 + 1e-9
            continue
        decisions += 1
        bad = _violations(result, player, server)
        if bad:
            violations.append((i, bad))
    assert violations == [], violations[:5]
    return decisions, len(violations), reasons


def test_guardrails_heuristic_policy_10k_players() -> None:
    decisions, violations, reasons = _run(PLAYERS, 1234, lambda rng: None)
    assert violations == 0
    assert decisions > PLAYERS * 0.5, reasons  # most players do get a mission


def _random_model(rng: random.Random) -> LinUCB:
    model = LinUCB(d=D_FEATURES, alpha0=rng.uniform(0.1, 3.0))
    # A random (possibly adversarial) learned state must not be able to break guardrails.
    model.b = [rng.uniform(-50, 50) for _ in range(D_FEATURES)]
    model.n = rng.randint(0, 5000)
    return model


def test_guardrails_with_arbitrary_learned_models() -> None:
    n = max(PLAYERS // 20, 200)
    decisions, violations, _ = _run(n, 99, _random_model)
    assert violations == 0 and decisions > 0


def test_denylisted_and_extra_denied_never_appear() -> None:
    rng = random.Random(5)
    server = synthetic_server(rng)
    server.extra_deny = ["minecraft:cobblestone", "minecraft:iron_ingot"]
    server.daily_cap = 1e9
    for _ in range(300):
        player = random_player(rng, server)
        player.issued_today = 0.0
        result = decide(player, server, model=None, rng=rng)
        if isinstance(result, Decision):
            assert result.candidate.subject not in server.extra_deny
            assert all(item not in server.extra_deny for item, _ in result.bundle.items)


def test_no_mission_when_daily_cap_spent() -> None:
    rng = random.Random(6)
    server = synthetic_server(rng)
    player = random_player(rng, server)
    player.issued_today = server.daily_cap
    result = decide(player, server, model=None, rng=rng)
    assert isinstance(result, NoDecision) and result.reason == "daily_cap_reached"
