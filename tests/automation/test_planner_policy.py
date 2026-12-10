"""LinUCB (plan §5.3.4): Sherman-Morrison vs direct inverse, determinism, delayed updates,
propensity logging, persistence."""

from __future__ import annotations

import random

import pytest

from cultagent.automation.planner.policy import LinUCB, choose, identity, sherman_morrison


def _inverse(m: list[list[float]]) -> list[list[float]]:
    """Gauss-Jordan inverse (test oracle)."""
    n = len(m)
    a = [row[:] + identity(n)[i] for i, row in enumerate(m)]
    for col in range(n):
        pivot = max(range(col, n), key=lambda r: abs(a[r][col]))
        a[col], a[pivot] = a[pivot], a[col]
        p = a[col][col]
        a[col] = [x / p for x in a[col]]
        for r in range(n):
            if r != col and a[r][col] != 0:
                f = a[r][col]
                a[r] = [x - f * y for x, y in zip(a[r], a[col], strict=True)]
    return [row[n:] for row in a]


def test_sherman_morrison_matches_direct_inverse() -> None:
    rng = random.Random(1)
    d = 12
    a = identity(d)
    a_inv = identity(d)
    for _ in range(300):
        x = [rng.uniform(-1, 1) for _ in range(d)]
        a = [[a[i][j] + x[i] * x[j] for j in range(d)] for i in range(d)]
        a_inv = sherman_morrison(a_inv, x)
    direct = _inverse(a)
    for i in range(d):
        for j in range(d):
            assert a_inv[i][j] == pytest.approx(direct[i][j], abs=1e-9)


def test_linucb_learns_the_better_arm() -> None:
    rng = random.Random(3)
    model = LinUCB(d=3, alpha0=0.5)
    good, bad = [1.0, 1.0, 0.0], [1.0, 0.0, 1.0]
    for _ in range(200):
        model.update(good, 1.0 if rng.random() < 0.8 else 0.0)
        model.update(bad, 1.0 if rng.random() < 0.2 else 0.0)
    (ucb_good, mean_good, _), (ucb_bad, mean_bad, _) = model.scores([good, bad])
    assert mean_good > 0.7 and mean_bad < 0.3 and ucb_good > ucb_bad
    assert model.alpha == pytest.approx(0.5 / (1 + 400 / 200) ** 0.5)


def test_choice_is_deterministic_with_seed_and_propensities_sum_to_one() -> None:
    model = LinUCB(d=2)
    model.update([1.0, 0.0], 1.0)
    contexts = [[1.0, 0.0], [0.0, 1.0], [0.5, 0.5]]
    picks_a = [choose(model, contexts, random.Random(42 + i), epsilon=0.3) for i in range(50)]
    picks_b = [choose(model, contexts, random.Random(42 + i), epsilon=0.3) for i in range(50)]
    assert [p.index for p in picks_a] == [p.index for p in picks_b]
    top = picks_a[0].ranking[0]
    # Propensity of each arm under the policy sums to 1.
    probs = [0.3 / 3 + (0.7 if i == top else 0.0) for i in range(3)]
    assert sum(probs) == pytest.approx(1.0)
    for p in picks_a:
        assert p.propensity == pytest.approx(probs[p.index])
        assert p.explored or p.index == top
    # Empirical exploration rate is about epsilon.
    rng = random.Random(9)
    explored = sum(choose(model, contexts, rng, epsilon=0.3).explored for _ in range(4000))
    assert 0.26 < explored / 4000 < 0.34


def test_delayed_updates_order_independent_and_persist() -> None:
    contexts = [[1.0, 0.2, 0.0], [0.0, 1.0, 0.3], [0.5, 0.5, 1.0]]
    rewards = [1.0, 0.0, -0.25]
    a = LinUCB(d=3)
    b = LinUCB(d=3)
    for x, r in zip(contexts, rewards, strict=True):
        a.update(x, r)
    for x, r in reversed(list(zip(contexts, rewards, strict=True))):  # resolved out of order
        b.update(x, r)
    for ta, tb in zip(a.theta(), b.theta(), strict=True):
        assert ta == pytest.approx(tb, abs=1e-9)
    restored = LinUCB.from_json(a.to_json(), d=3, alpha0=1.0)
    assert restored.n == 3
    assert restored.theta() == pytest.approx(a.theta(), abs=1e-9)
    # A changed feature layout starts a fresh model instead of crashing.
    assert LinUCB.from_json(a.to_json(), d=4, alpha0=1.0).n == 0
    with pytest.raises(ValueError):
        a.update([1.0], 1.0)


def test_heuristic_policy_without_model() -> None:
    pick = choose(None, [[0.0], [0.0]], random.Random(0), epsilon=0.0,
                  fallback_scores=[-1.0, -0.1])
    assert pick.index == 1 and pick.propensity == 1.0
    with pytest.raises(ValueError):
        choose(None, [], random.Random(0), epsilon=0.1)
