"""Rule engine: thresholds, cumulative progress, baselines, once vs repeatable, revisions."""

from __future__ import annotations

import copy
from pathlib import Path

from cultagent.automation.rules import repo

from .conftest import ALEX, STEVE, STONE_TOOLS, Clock, add_rule, make_runtime, stone_age


async def _executions(runtime, rule_id=None):
    def q(conn):
        sql = "SELECT exec_id, rule_id, player_uuid, ordinal, state FROM execution"
        args = []
        if rule_id:
            sql += " WHERE rule_id=?"
            args.append(rule_id)
        return [dict(r) for r in conn.execute(sql + " ORDER BY ordinal", args)]

    return await runtime.store.read(q)


async def test_cobblestone_threshold_rewards_once(runtime, fake) -> None:
    await add_rule(runtime, stone_age())
    await fake.attach_inprocess(runtime)
    fake.join(STEVE)
    fake.pickup(STEVE, "minecraft:cobblestone", 12)
    fake.pickup(STEVE, "minecraft:cobblestone", 12)
    await fake.settle()
    assert await _executions(runtime) == []
    fake.pickup(STEVE, "minecraft:cobblestone", 6)  # 30 reached
    await fake.settle()
    fake.pickup(STEVE, "minecraft:cobblestone", 64)  # far beyond: still once
    await fake.settle()
    rows = await _executions(runtime)
    assert len(rows) == 1 and rows[0]["ordinal"] == 1
    player = fake.players[STEVE]
    assert all(player.inv[t] == 1 for t in STONE_TOOLS)
    assert player.messages == ["Stone Age reached, Steve! Your tools are in your inventory."]
    # Not durable until the player data is saved.
    assert rows[0]["state"] == "APPLIED"
    fake.save(STEVE)
    await fake.settle()
    assert (await _executions(runtime))[0]["state"] == "COMPLETED"


async def test_creative_pickups_do_not_count(runtime, fake) -> None:
    await add_rule(runtime, stone_age())
    await fake.attach_inprocess(runtime)
    p = fake.join(STEVE)
    p.gm = "creative"
    fake.pickup(STEVE, "minecraft:cobblestone", 64)
    await fake.settle()
    p.gm = "survival"
    fake.pickup(STEVE, "minecraft:cobblestone", 29)
    await fake.settle()
    assert await _executions(runtime) == []
    fake.pickup(STEVE, "minecraft:cobblestone", 1)
    await fake.settle()
    assert len(await _executions(runtime)) == 1


async def test_player_drops_and_reward_drops_do_not_count(runtime, fake) -> None:
    await add_rule(runtime, stone_age())
    await fake.attach_inprocess(runtime)
    fake.join(STEVE)
    fake.pickup(STEVE, "minecraft:cobblestone", 40, source="player_drop")
    fake.pickup(STEVE, "minecraft:cobblestone", 40, source="reward")
    await fake.settle()
    assert await _executions(runtime) == []


async def test_rule_start_baseline_ignores_earlier_pickups(tmp_path: Path, fake) -> None:
    runtime = await make_runtime(tmp_path)
    await runtime.set_extra_subscriptions(["item_collected"])  # e.g. the planner listens
    await fake.attach_inprocess(runtime)
    fake.join(STEVE)
    fake.pickup(STEVE, "minecraft:cobblestone", 25)  # before the rule exists
    await fake.settle()
    await add_rule(runtime, stone_age())
    fake.pickup(STEVE, "minecraft:cobblestone", 10)
    await fake.settle()
    assert await _executions(runtime) == []  # only 10 since rule start
    fake.pickup(STEVE, "minecraft:cobblestone", 20)
    await fake.settle()
    assert len(await _executions(runtime)) == 1
    await runtime.stop()


async def test_all_time_baseline_counts_history(tmp_path: Path, fake) -> None:
    runtime = await make_runtime(tmp_path)
    await runtime.set_extra_subscriptions(["item_collected"])
    await fake.attach_inprocess(runtime)
    fake.join(STEVE)
    fake.pickup(STEVE, "minecraft:cobblestone", 29)
    await fake.settle()
    doc = stone_age()
    doc["progress"]["baseline"] = "all_time"
    await add_rule(runtime, doc)
    fake.pickup(STEVE, "minecraft:cobblestone", 1)
    await fake.settle()
    assert len(await _executions(runtime)) == 1
    await runtime.stop()


def _repeatable(**repeat) -> dict:
    doc = copy.deepcopy(stone_age())
    doc["id"] = "cobble_bonus"
    doc["repeat"] = {"mode": "repeatable", **repeat}
    doc["actions"] = [{"add_xp": {"levels": 1}}]
    doc["when"] = {"all": [{"progress": {"gte": 10}}]}
    return doc


async def test_repeatable_carry_over_and_burst(runtime, fake) -> None:
    await add_rule(runtime, _repeatable(max_burst=3))
    await fake.attach_inprocess(runtime)
    fake.join(STEVE)
    fake.pickup(STEVE, "minecraft:cobblestone", 25)  # 2 completions, 5 carried
    await fake.settle()
    assert [r["ordinal"] for r in await _executions(runtime)] == [1, 2]
    fake.pickup(STEVE, "minecraft:cobblestone", 5)  # 30 -> third
    await fake.settle()
    assert len(await _executions(runtime)) == 3
    fake.pickup(STEVE, "minecraft:cobblestone", 100)  # 13 owed, burst caps at 3
    await fake.settle()
    assert len(await _executions(runtime)) == 6
    assert fake.players[STEVE].xp_level == 6


async def test_repeatable_without_carry_over(runtime, fake) -> None:
    await add_rule(runtime, _repeatable(carry_over=False))
    await fake.attach_inprocess(runtime)
    fake.join(STEVE)
    fake.pickup(STEVE, "minecraft:cobblestone", 19)  # 1 completion, 9 discarded
    await fake.settle()
    fake.pickup(STEVE, "minecraft:cobblestone", 9)
    await fake.settle()
    assert len(await _executions(runtime)) == 1
    fake.pickup(STEVE, "minecraft:cobblestone", 1)
    await fake.settle()
    assert len(await _executions(runtime)) == 2


async def test_repeatable_max_per_player_and_cooldown(tmp_path: Path, fake) -> None:
    clock = Clock()
    runtime = await make_runtime(tmp_path, clock=clock)
    await add_rule(runtime, _repeatable(max_per_player=2, cooldown="10m"))
    await fake.attach_inprocess(runtime)
    fake.join(STEVE)
    fake.pickup(STEVE, "minecraft:cobblestone", 50)
    await fake.settle()
    assert len(await _executions(runtime)) == 1  # cooldown limits a burst to one
    fake.pickup(STEVE, "minecraft:cobblestone", 1)
    await fake.settle()
    assert len(await _executions(runtime)) == 1  # still cooling down
    clock.advance(601)
    fake.pickup(STEVE, "minecraft:cobblestone", 1)
    await fake.settle()
    assert len(await _executions(runtime)) == 2
    clock.advance(601)
    fake.pickup(STEVE, "minecraft:cobblestone", 1)
    await fake.settle()
    assert len(await _executions(runtime)) == 2  # max_per_player reached
    await runtime.stop()


async def test_players_progress_independently(runtime, fake) -> None:
    await add_rule(runtime, stone_age())
    await fake.attach_inprocess(runtime)
    fake.join(STEVE)
    fake.join(ALEX, "Alex")
    fake.pickup(STEVE, "minecraft:cobblestone", 20)
    fake.pickup(ALEX, "minecraft:cobblestone", 20)
    await fake.settle()
    assert await _executions(runtime) == []
    fake.pickup(ALEX, "minecraft:cobblestone", 10)
    await fake.settle()
    rows = await _executions(runtime)
    assert [r["player_uuid"] for r in rows] == [ALEX]


async def test_threshold_edit_keeps_progress_and_trigger_change_rebaselines(
    runtime, fake
) -> None:
    result = await add_rule(runtime, stone_age())
    assert result["revision"] == 1
    await fake.attach_inprocess(runtime)
    fake.join(STEVE)
    fake.pickup(STEVE, "minecraft:cobblestone", 20)
    await fake.settle()
    doc = stone_age()
    doc["when"]["all"][0]["progress"]["gte"] = 25
    edited = await add_rule(runtime, doc)
    assert edited["revision"] == 2 and edited["rebaselined"] is False
    fake.pickup(STEVE, "minecraft:cobblestone", 5)  # 25 with the kept progress
    await fake.settle()
    rows = await _executions(runtime)
    assert len(rows) == 1
    revision = await runtime.store.read(
        lambda c: c.execute("SELECT revision FROM execution").fetchone()[0]
    )
    assert revision == 2
    doc["trigger"]["match"] = {"item": "minecraft:cobbled_deepslate"}
    changed = await add_rule(runtime, doc)
    assert changed["rebaselined"] is True
    fake.pickup(STEVE, "minecraft:cobbled_deepslate", 64)
    await fake.settle()
    assert len(await _executions(runtime)) == 1  # once-rule stays completed


async def test_unchanged_upsert_is_noop(runtime) -> None:
    await add_rule(runtime, stone_age())
    again = await add_rule(runtime, stone_age())
    assert again["unchanged"] is True and again["revision"] == 1


async def test_disable_cancels_undispatched(runtime, fake) -> None:
    await add_rule(runtime, stone_age())
    await fake.attach_inprocess(runtime)
    fake.join(STEVE)
    fake.pickup(STEVE, "minecraft:cobblestone", 30)
    fake.queue_events()
    await fake.flush()  # ingested, not dispatched yet
    result = await runtime.store.write(repo.set_enabled, "stone_age", False, runtime.clock())
    assert result["cancelled"] == 1
    await fake.settle()
    assert fake.players[STEVE].inv["minecraft:stone_pickaxe"] == 0


async def test_circuit_breaker_pauses_rule(runtime, fake) -> None:
    doc = _repeatable(max_burst=100)
    doc["limits"] = {"max_executions_per_minute": 5}
    await add_rule(runtime, doc)
    await fake.attach_inprocess(runtime)
    fake.join(STEVE)
    for _ in range(4):
        fake.pickup(STEVE, "minecraft:cobblestone", 10)
    await fake.settle()
    fake.pickup(STEVE, "minecraft:cobblestone", 50)
    await fake.settle()
    state = await runtime.store.read(
        lambda c: c.execute("SELECT state, state_reason FROM rule").fetchone()
    )
    assert tuple(state) == ("paused", "circuit_breaker")
    assert len(await _executions(runtime)) == 4
    assert runtime.rules == []  # paused rule no longer evaluated


async def test_reset_allows_reaward_with_new_ordinal(runtime, fake) -> None:
    await add_rule(runtime, stone_age())
    await fake.attach_inprocess(runtime)
    fake.join(STEVE)
    fake.pickup(STEVE, "minecraft:cobblestone", 30)
    await fake.settle()
    await runtime.store.write(repo.reset_progress, "stone_age", STEVE, runtime.clock())
    fake.pickup(STEVE, "minecraft:cobblestone", 29)
    await fake.settle()
    assert len(await _executions(runtime)) == 1
    fake.pickup(STEVE, "minecraft:cobblestone", 1)
    await fake.settle()
    assert [r["ordinal"] for r in await _executions(runtime)] == [1, 2]
