"""Planner resource budget (plan §5.3.6): 100 players x 200 candidates within the CPU budget,
token bucket deferral, cooperative yields, and no numpy/sklearn at runtime."""

from __future__ import annotations

import random
import subprocess
import sys
import time

from cultagent.automation.planner.budget import CpuBudget
from cultagent.automation.planner.engine import D_FEATURES, Decision, decide
from cultagent.automation.planner.generator import MAX_CANDIDATES, generate
from cultagent.automation.planner.policy import LinUCB
from cultagent.automation.planner.simulate import random_player, synthetic_server
from cultagent.automation.planner.valuation import compute_valuation


def _big_player(rng, server):
    player = random_player(rng, server)
    player.tier = 4
    player.dims_visited = {"minecraft:overworld", "minecraft:the_nether", "minecraft:the_end"}
    player.recent_families = []
    player.issued_today = 0.0
    player.comfort = 60.0
    player.metrics = {}  # cold start: prior rates, so quantities stay below the stack cap
    player.active_minutes = 600.0
    player.deaths_per_hour = 0.5
    return player


def test_100_players_x_200_candidates_within_cpu_budget() -> None:
    rng = random.Random(21)
    # Enough modded ores that every player fills the candidate list.
    ores = [f"mod:raw_ore{i}" for i in range(100)]
    tagged = {ore: {"tags": ["forge:raw_materials"]} for ore in ores}
    server = synthetic_server(rng, compute_valuation(tagged, []))
    server.extra_gatherable = ores
    server.daily_cap = 1e9
    server.difficulty = "normal"
    server.hardcore = False
    model = LinUCB(d=D_FEATURES)
    for _ in range(50):  # a model with some history, like production
        model.update([rng.uniform(-1, 1) for _ in range(D_FEATURES)], rng.choice([0.0, 1.0]))
    players = [_big_player(rng, server) for _ in range(100)]
    sizes = [len(generate(p, server)) for p in players]
    assert max(sizes) == MAX_CANDIDATES and sum(sizes) / len(sizes) > 150, sizes[:10]
    start = time.process_time()
    decided = 0
    for player in players:
        if isinstance(decide(player, server, model=model, rng=rng), Decision):
            decided += 1
    spent = time.process_time() - start
    budget = CpuBudget(2.0)  # 2 % of one core over 60 s = 1.2 CPU-seconds
    assert decided >= 95
    # A full round for 100 players fits in one minute's budget (and 20 ms per player).
    assert spent <= budget.capacity, spent
    assert spent / 100 <= 0.02 * 2, spent  # generous margin for slow CI machines


async def test_token_bucket_defers_and_yields() -> None:
    cpu = [0.0]
    wall = [0.0]
    sleeps: list[float] = []

    async def fake_sleep(seconds: float) -> None:
        sleeps.append(seconds)
        wall[0] += seconds

    budget = CpuBudget(2.0, window_s=60.0, cpu_clock=lambda: cpu[0],
                       wall_clock=lambda: wall[0], sleep=fake_sleep)
    assert budget.capacity == 1.2
    budget.begin()
    cpu[0] += 0.5
    wall[0] += 0.5
    await budget.checkpoint()  # 0.5 s CPU in 0.5 s wall: within budget, yields
    assert budget.deferrals == 0 and sleeps == [0]
    cpu[0] += 1.0  # now over the bucket
    await budget.checkpoint()
    assert budget.deferrals == 1
    assert sleeps[-1] > 1.0  # waits for refill at 0.02 CPU-s per wall second
    assert budget.tokens >= 0
    status = budget.status()
    assert status["deferrals"] == 1 and status["spent_total_s"] == 1.5


async def test_checkpoint_excludes_time_spent_awaiting() -> None:
    cpu = [0.0]
    wall = [0.0]

    async def busy_sleep(seconds: float) -> None:
        cpu[0] += 5.0  # other coroutines burn CPU while we are suspended
        wall[0] += max(seconds, 0.001)

    budget = CpuBudget(2.0, cpu_clock=lambda: cpu[0], wall_clock=lambda: wall[0],
                       sleep=busy_sleep, yield_every_s=0.0)
    budget.begin()
    cpu[0] += 0.01
    await budget.checkpoint()
    await budget.checkpoint()
    assert budget.spent_total == 0.01  # the 5 s of foreign CPU were not charged


def test_runtime_planner_never_imports_numpy_or_sklearn() -> None:
    code = (
        "import sys\n"
        "import cultagent.automation.planner.service, cultagent.automation.planner.api\n"
        "import cultagent.automation.planner.simulate\n"
        "bad = [m for m in ('numpy', 'scipy', 'sklearn', 'pandas') if m in sys.modules]\n"
        "assert not bad, bad\n"
    )
    proc = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True,
                          timeout=60, check=False)
    assert proc.returncode == 0, proc.stderr
