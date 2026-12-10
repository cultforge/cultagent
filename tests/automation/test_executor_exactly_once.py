"""Exactly-once rewards under crashes (plan §7.1 test_executor_exactly_once).

Crash injection at every state boundary of the agent (fault points inside ingest and the
executor) and of the server (FakeBridge.crash(): unsaved player state is lost, the outbox
survives), in randomized schedules. Invariant: across every schedule each execution's reward
lands in the saved player file exactly once.
"""

from __future__ import annotations

import os
import random
import shutil
from pathlib import Path

import pytest

from cultagent.automation.executor import SimulatedCrash
from cultagent.automation.testing import FakeBridge

from .conftest import STEVE, STONE_TOOLS, add_rule, fast_settings, make_runtime, stone_age

FAULT_POINTS = (
    "after_ingest_commit",
    "after_ack",
    "before_claim",
    "after_claim",
    "after_dispatch",
    "before_result_commit",
    "after_result_commit",
    "before_durable_commit",
    "after_durable_commit",
)
SCHEDULES = int(os.environ.get("CULTAGENT_CRASH_SCHEDULES", "1000"))


class Faults:
    def __init__(self, rng: random.Random) -> None:
        self.rng = rng
        self.armed: tuple[str, int] | None = None
        self.hits: dict[str, int] = {}
        self.fired: list[str] = []

    def arm(self) -> None:
        self.armed = (self.rng.choice(FAULT_POINTS), self.rng.randint(1, 3))
        self.hits = {}

    def __call__(self, point: str) -> None:
        if self.armed is None or point != self.armed[0]:
            return
        self.hits[point] = self.hits.get(point, 0) + 1
        if self.hits[point] >= self.armed[1]:
            self.armed = None
            self.fired.append(point)
            raise SimulatedCrash(point)


async def _executions(runtime):
    return await runtime.store.read(
        lambda c: [dict(r) for r in c.execute("SELECT exec_id, state FROM execution")]
    )


async def run_schedule(base: Path, seed: int) -> dict:
    rng = random.Random(seed)
    faults = Faults(rng)
    settings = fast_settings()
    settings.storage.synchronous = "NORMAL"  # simulated crashes never lose OS buffers
    fake = FakeBridge("srv_eo", token="cbt_eo", force_save=rng.random() < 0.3)
    runtime = await make_runtime(base, "srv_eo", faults=faults, settings=settings)
    await add_rule(runtime, stone_age())

    async def agent_crash() -> None:
        nonlocal runtime
        await runtime.stop()
        fake._drop_session()  # socket dropped
        runtime = await make_runtime(base, "srv_eo", faults=faults, settings=settings)

    async def connect() -> None:
        if not fake.connected:
            await fake.attach_inprocess(runtime)

    async def guarded(coro_fn) -> None:
        try:
            await coro_fn()
        except SimulatedCrash:
            await agent_crash()

    await connect()
    fake.join(STEVE)
    remaining = 30
    while remaining > 0:
        n = min(remaining, rng.randint(1, 15))
        fake.pickup(STEVE, "minecraft:cobblestone", n)
        remaining -= n
        if rng.random() < 0.5:
            await guarded(fake.settle)

    for _ in range(rng.randint(3, 12)):
        roll = rng.random()
        if roll < 0.35:
            faults.arm()
            await guarded(fake.settle)
        elif roll < 0.5:
            fake.save(STEVE)
            await guarded(fake.settle)
        elif roll < 0.65:
            # Server crash: unsaved inventory and markers are lost; the agent sees a drop.
            fake.crash()
            await runtime.detach(fake._session, "server_crash") if fake._session else None
            await connect()
            if rng.random() < 0.7:
                fake.join(STEVE)
        elif roll < 0.75:
            if fake.players[STEVE].online:
                fake.leave(STEVE)
            else:
                fake.join(STEVE)
            await guarded(fake.settle)
        elif roll < 0.85:
            faults.arm()
            fake.pickup(STEVE, "minecraft:cobblestone", rng.randint(1, 40))
            await guarded(fake.settle)
        else:
            await guarded(fake.settle)
        await guarded(connect)

    # Heal: no more faults, server and agent up, player online, saved.
    faults.armed = None
    await connect()
    if not fake.players[STEVE].online:
        fake.join(STEVE)
    for _ in range(10):
        await fake.settle()
        fake.save(STEVE)
        await fake.settle()
        rows = await _executions(runtime)
        if rows and all(r["state"] == "COMPLETED" for r in rows):
            break
    rows = await _executions(runtime)
    player = fake.players[STEVE]
    await runtime.stop()
    return {
        "rows": rows,
        "disk": {t: player.disk_inv[t] for t in STONE_TOOLS},
        "live": {t: player.inv[t] for t in STONE_TOOLS},
        "fired": faults.fired,
    }


async def test_exactly_once_across_randomized_crash_schedules(tmp_path: Path) -> None:
    fired_points: set[str] = set()
    for seed in range(SCHEDULES):
        base = tmp_path / f"s{seed}"
        outcome = await run_schedule(base, seed)
        rows = outcome["rows"]
        assert len(rows) == 1, (seed, rows)
        assert rows[0]["state"] == "COMPLETED", (seed, rows, outcome["fired"])
        assert outcome["disk"] == {t: 1 for t in STONE_TOOLS}, (seed, outcome)
        assert outcome["live"] == {t: 1 for t in STONE_TOOLS}, (seed, outcome)
        fired_points.update(outcome["fired"])
        shutil.rmtree(base, ignore_errors=True)
    if SCHEDULES >= 200:
        # Every fault point was actually exercised somewhere in the run.
        assert fired_points == set(FAULT_POINTS), sorted(set(FAULT_POINTS) - fired_points)


async def test_reconnect_redispatches_same_key_after_server_crash(tmp_path: Path) -> None:
    """Reward applied, server crashes before saving: the same key is applied again."""
    runtime = await make_runtime(tmp_path)
    await add_rule(runtime, stone_age())
    fake = FakeBridge("srv_test", token="t")
    await fake.attach_inprocess(runtime)
    fake.join(STEVE)
    fake.pickup(STEVE, "minecraft:cobblestone", 30)
    await fake.settle()
    first_keys = dict(fake.actions_applied)
    assert fake.players[STEVE].inv["minecraft:stone_axe"] == 1
    fake.crash()  # before any save: tools and marker vanish together
    await runtime.detach(fake._session, "crash")
    await fake.attach_inprocess(runtime)
    fake.join(STEVE)
    await fake.settle()
    fake.save(STEVE)
    await fake.settle()
    assert set(fake.actions_applied) == set(first_keys)  # same keys re-applied
    assert fake.players[STEVE].disk_inv["minecraft:stone_axe"] == 1
    assert [r["state"] for r in await _executions(runtime)] == ["COMPLETED"]
    await runtime.stop()


async def test_agent_restart_after_apply_gets_already_applied(tmp_path: Path) -> None:
    runtime = await make_runtime(tmp_path)
    await add_rule(runtime, stone_age())
    fake = FakeBridge("srv_test", token="t")
    await fake.attach_inprocess(runtime)
    fake.join(STEVE)
    fake.pickup(STEVE, "minecraft:cobblestone", 30)
    await fake.settle()
    await runtime.stop()  # agent dies; server keeps running (no save yet)
    fake._drop_session()
    runtime = await make_runtime(tmp_path)
    await fake.attach_inprocess(runtime)
    await fake.settle()
    statuses = [
        f for f in fake.to_agent if f.get("t") == "action_result"
    ]
    assert statuses == []  # all delivered
    assert fake.players[STEVE].inv["minecraft:stone_pickaxe"] == 1
    fake.save(STEVE)
    await fake.settle()
    assert [r["state"] for r in await _executions(runtime)] == ["COMPLETED"]
    await runtime.stop()


async def test_offline_player_deferred_until_join(tmp_path: Path) -> None:
    runtime = await make_runtime(tmp_path)
    await add_rule(runtime, stone_age())
    fake = FakeBridge("srv_test", token="t")
    await fake.attach_inprocess(runtime)
    fake.join(STEVE)
    fake.pickup(STEVE, "minecraft:cobblestone", 30)
    fake.players[STEVE].online = False  # logs out before dispatch
    await fake.settle()
    rows = await runtime.store.read(
        lambda c: [dict(r) for r in c.execute("SELECT state, failure_code FROM execution")]
    )
    assert rows == [{"state": "DEFERRED", "failure_code": "player_offline"}]
    fake.join(STEVE)
    await fake.settle()
    assert fake.players[STEVE].inv["minecraft:stone_sword"] == 1
    await runtime.stop()


@pytest.mark.parametrize("policy", ["defer", "fail"])
async def test_inventory_full_policies(tmp_path: Path, policy: str) -> None:
    runtime = await make_runtime(tmp_path)
    doc = stone_age()
    doc["actions"][0]["give_items"]["on_full"] = policy
    await add_rule(runtime, doc)
    fake = FakeBridge("srv_test", token="t")
    await fake.attach_inprocess(runtime)
    p = fake.join(STEVE)
    p.inv["minecraft:dirt"] = 64 * 34  # 34 of 36 slots used: five tools do not fit
    fake.pickup(STEVE, "minecraft:cobblestone", 30)
    await fake.settle()
    rows = await runtime.store.read(
        lambda c: [dict(r) for r in c.execute("SELECT state, failure_code FROM execution")]
    )
    assert p.inv["minecraft:stone_pickaxe"] == 0  # atomic: nothing partial
    if policy == "fail":
        assert rows == [{"state": "FAILED", "failure_code": "inventory_full"}]
    else:
        assert rows == [{"state": "DEFERRED", "failure_code": "inventory_full"}]
        p.inv["minecraft:dirt"] = 0  # player frees space
        await fake.settle()
        assert all(p.inv[t] == 1 for t in STONE_TOOLS)
    await runtime.stop()


async def test_partial_multi_action_resume(tmp_path: Path) -> None:
    """Crash after action 0 applied: resume continues at action 1 without repeating 0."""
    calls = {"n": 0}

    def faults(point: str) -> None:
        if point == "after_result_commit":
            calls["n"] += 1
            if calls["n"] == 1:
                raise SimulatedCrash(point)

    runtime = await make_runtime(tmp_path, faults=faults)
    await add_rule(runtime, stone_age())
    fake = FakeBridge("srv_test", token="t", force_save=True)
    await fake.attach_inprocess(runtime)
    fake.join(STEVE)
    fake.pickup(STEVE, "minecraft:cobblestone", 30)
    with pytest.raises(SimulatedCrash):
        await fake.settle()
    await runtime.stop()
    fake._drop_session()
    runtime = await make_runtime(tmp_path)
    await fake.attach_inprocess(runtime)
    await fake.settle()
    p = fake.players[STEVE]
    assert all(p.disk_inv[t] == 1 for t in STONE_TOOLS)
    assert len(p.messages) == 1
    assert [r["state"] for r in await _executions(runtime)] == ["COMPLETED"]
    await runtime.stop()


async def test_permanent_failure_and_manual_retry(tmp_path: Path) -> None:
    from cultagent.automation import executor as ex

    runtime = await make_runtime(tmp_path)
    doc = stone_age()
    doc["actions"] = [{"run_command": {"command": "op {player}"}}]
    await add_rule(runtime, doc)
    fake = FakeBridge("srv_test", token="t")
    await fake.attach_inprocess(runtime)
    fake.join(STEVE)
    fake.pickup(STEVE, "minecraft:cobblestone", 30)
    await fake.settle()
    rows = await runtime.store.read(
        lambda c: [dict(r) for r in c.execute("SELECT exec_id, state, failure_code FROM execution")]
    )
    assert rows[0]["state"] == "FAILED" and rows[0]["failure_code"] == "command_denied"
    retried = await runtime.store.write(ex.admin_retry, rows[0]["exec_id"], runtime.clock())
    assert retried["state"] == "PENDING"
    with pytest.raises(KeyError):
        await runtime.store.write(ex.admin_cancel, "nope", runtime.clock())
    await runtime.stop()


async def test_no_dispatch_without_bridge(tmp_path: Path) -> None:
    runtime = await make_runtime(tmp_path)
    await add_rule(runtime, stone_age())
    fake = FakeBridge("srv_test", token="t")
    await fake.attach_inprocess(runtime)
    fake.join(STEVE)
    fake.pickup(STEVE, "minecraft:cobblestone", 30)
    fake.queue_events()
    await fake.flush()
    await fake.detach_inprocess("gone")
    assert await runtime.executor.pump() == 0
    rows = await _executions(runtime)
    assert rows[0]["state"] == "PENDING"  # nothing reported as success
    assert runtime.bridge_state == "waiting_for_bridge"
    await runtime.stop()


async def test_slow_mod_times_out_and_retries(tmp_path: Path) -> None:
    from .conftest import Clock

    clock = Clock()
    runtime = await make_runtime(tmp_path, clock=clock)
    await add_rule(runtime, stone_age())
    fake = FakeBridge("srv_test", token="t")
    await fake.attach_inprocess(runtime)
    fake.join(STEVE)
    fake.pickup(STEVE, "minecraft:cobblestone", 30)
    fake.queue_events()
    await fake.flush()
    await runtime.executor.pump()
    fake.to_agent.clear()  # the result frame is lost
    clock.advance(runtime.settings.executor.action_deadline_s + 1)
    await runtime.executor.check_timeouts()
    row = await runtime.store.read(
        lambda c: dict(c.execute("SELECT state, failure_code FROM execution").fetchone())
    )
    assert row == {"state": "RETRY_WAIT", "failure_code": "timeout"}
    clock.advance(5)
    await fake.settle()
    assert fake.players[STEVE].inv["minecraft:stone_pickaxe"] == 1  # marker: not twice
    await runtime.stop()


def test_fake_bridge_atomic_bundle_slot_math() -> None:
    from collections import Counter

    from cultagent.automation.testing import slots_used

    assert slots_used(Counter({"minecraft:stone_pickaxe": 2, "minecraft:dirt": 65})) == 4
