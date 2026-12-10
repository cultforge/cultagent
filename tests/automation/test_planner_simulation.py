"""Closed-loop simulation (plan §7.1): synthetic players with different skill rates; the
completion rate converges into the 55-80 % band within N decisions."""

from __future__ import annotations

import math

import pytest

from cultagent.automation.planner.effort import (
    COMFORT_DOWN_EXPIRED,
    COMFORT_UP,
    Comfort,
    update_comfort,
)
from cultagent.automation.planner.simulate import simulate


def test_completion_rate_converges_into_target_band_linucb() -> None:
    result = simulate(seed=11, players=20, decisions=70, use_model=True)
    assert result["decisions"] > 20 * 60
    assert 0.55 <= result["second_half"] <= 0.80, result["second_half"]
    assert result["model_updates"] == result["decisions"]
    assert all(0 < row["propensity"] <= 1 for row in result["log"])


def test_completion_rate_converges_heuristic_policy() -> None:
    result = simulate(seed=12, players=20, decisions=80, use_model=False)
    assert 0.55 <= result["second_half"] <= 0.80, result["second_half"]


def test_staircase_equilibrium_is_inside_band() -> None:
    down = math.log(1 / COMFORT_DOWN_EXPIRED)
    p = down / (math.log(COMFORT_UP) + down)  # p*ln(up) = (1-p)*ln(1/down)
    assert 0.55 <= p <= 0.80


def test_comfort_controller_steps() -> None:
    c = Comfort(target=20.0, completed=[])
    c = update_comfort(c, "completed", 18.0)
    assert c.target == pytest.approx(22.0) and c.completed == [18.0]
    c = update_comfort(c, "expired", 30.0)
    assert c.target == pytest.approx(22.0 * 0.85) and c.consecutive_expiries == 1
    c = update_comfort(c, "expired", 30.0)
    assert c.target == pytest.approx(22.0 * 0.85**3)  # two in a row backs off harder
    c = update_comfort(c, "abandoned", 10.0)
    assert c.consecutive_expiries == 0
    restored = Comfort.from_json(c.to_json(), cold_start=5.0)
    assert math.isclose(restored.target, c.target, rel_tol=1e-3)
    assert Comfort.from_json(None, cold_start=7.0).target == 7.0
