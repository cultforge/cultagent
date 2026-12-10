"""Missions core (plan §5.1, §5.4, §7.1 test_missions.py)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from cultagent.automation.missions import repo
from cultagent.automation.missions.models import parse_mission
from cultagent.automation.missions.service import MissionService
from cultagent.automation.rules.schema import RuleValidationError
from cultagent.automation.testing import FakeBridge

from .conftest import ALEX, STEVE, Clock, make_runtime


def iron_age(**over: Any) -> dict[str, Any]:
    doc = {
        "mission_id": "local:iron_age",
        "source": "local",
        "title": "Iron Age",
        "description": "Mine 24 iron ore.",
        "assignment": {"mode": "auto"},
        "window": {"duration": "48h"},
        "objectives": [{"event": "block_broken", "match": {"block": "minecraft:iron_ore"}, "count": 24}],
        "rewards": [
            {
                "give_items": {
                    "items": [{"item": "minecraft:iron_pickaxe", "count": 1}],
                    "atomic": True,
                    "on_full": "defer",
                }
            },
            {"add_xp": {"levels": 3}},
        ],
    }
    doc.update(over)
    return doc


async def setup(tmp_path: Path, clock: Clock | None = None, **settings: Any):
    runtime = await make_runtime(tmp_path, clock=clock or Clock())
    for key, value in settings.items():
        setattr(runtime.settings.missions, key, value)
    missions = MissionService(runtime, runtime.settings.missions)
    await missions.start()
    fake = FakeBridge("srv_test", token="t", force_save=True)
    await fake.attach_inprocess(runtime)
    return runtime, missions, fake


async def mission_execs(runtime, source: str = "mission") -> list[dict]:
    return await runtime.store.read(
        lambda c: [
            dict(r)
            for r in c.execute(
                "SELECT exec_id, rule_id, state FROM execution WHERE source=?", (source,)
            )
        ]
    )


async def assignment(runtime, mission_id: str, player: str) -> dict | None:
    def _q(conn):
        row = conn.execute(
            "SELECT * FROM mission_assignment WHERE mission_id=? AND player_uuid=?",
            (mission_id, player),
        ).fetchone()
        return dict(row) if row else None

    return await runtime.store.read(_q)


def mine(fake: FakeBridge, player: str, n: int, block: str = "minecraft:iron_ore") -> None:
    for _ in range(n):
        fake.break_block(player, block)


# --- model ------------------------------------------------------------------------------


def test_mission_validation() -> None:
    parse_mission(iron_age())
    with pytest.raises(RuleValidationError):
        parse_mission(iron_age(mission_id="guild:x"))  # prefix != source
    with pytest.raises(RuleValidationError):
        parse_mission(iron_age(objectives=[{"event": "block_broken", "count": 3}]))  # no match
    with pytest.raises(RuleValidationError):
        parse_mission(iron_age(objectives=[{"event": "player_death", "count": 1}]))
    with pytest.raises(RuleValidationError):
        parse_mission(iron_age(source="guild", mission_id="guild:g1:m1"))  # needs guild_id
    level = parse_mission(iron_age(objectives=[{"event": "level_changed", "level_gte": 10}]))
    assert not level.objectives[0].counted


# --- lifecycle ----------------------------------------------------------------------------


async def test_auto_mission_completes_and_rewards_exactly_once(tmp_path: Path) -> None:
    runtime, missions, fake = await setup(tmp_path)
    await missions.upsert(parse_mission(iron_age()))
    assert "block_broken" in fake.subscriptions  # missions subscribe their objective events
    fake.join(STEVE)
    await fake.settle()
    row = await assignment(runtime, "local:iron_age", STEVE)
    assert row["state"] == "active" and row["expires_at"] is not None
    mine(fake, STEVE, 23)
    await fake.settle()
    assert await mission_execs(runtime) == []
    mine(fake, STEVE, 5)  # 28 >= 24; extra breaks must not matter
    await fake.settle()
    mine(fake, STEVE, 30)
    await fake.settle()
    execs = await mission_execs(runtime)
    assert len(execs) == 1 and execs[0]["state"] == "COMPLETED"
    p = fake.players[STEVE]
    assert p.inv["minecraft:iron_pickaxe"] == 1 and p.xp_level == 3
    assert any("Mission complete: Iron Age" in m for m in p.messages)
    row = await assignment(runtime, "local:iron_age", STEVE)
    assert row["state"] == "completed" and row["reward_status"] == "delivered"
    # Halfway notification sent exactly once.
    assert sum("halfway" in m for m in p.messages) == 1
    await runtime.stop()


async def test_progress_counts_only_after_assignment(tmp_path: Path) -> None:
    runtime, missions, fake = await setup(tmp_path)
    fake.join(STEVE)
    await runtime.set_extra_subscriptions(["block_broken"], owner="test")
    mine(fake, STEVE, 30)  # before the mission exists
    await fake.settle()
    await missions.upsert(parse_mission(iron_age()))  # assigned to online Steve now
    await fake.settle()
    assert await mission_execs(runtime) == []
    mine(fake, STEVE, 24)
    await fake.settle()
    assert len(await mission_execs(runtime)) == 1
    await runtime.stop()


async def test_revision_bump_never_re_awards(tmp_path: Path) -> None:
    runtime, missions, fake = await setup(tmp_path)
    await missions.upsert(parse_mission(iron_age()))
    fake.join(STEVE)
    mine(fake, STEVE, 24)
    await fake.settle()
    out = await missions.upsert(parse_mission(iron_age(title="Iron Age II", description="edited")))
    assert out["revision"] == 2 and out["changed"]
    mine(fake, STEVE, 50)
    await fake.settle()
    assert len(await mission_execs(runtime)) == 1
    assert fake.players[STEVE].inv["minecraft:iron_pickaxe"] == 1
    await runtime.stop()


async def test_objective_change_rebaselines_open_assignments(tmp_path: Path) -> None:
    runtime, missions, fake = await setup(tmp_path)
    await missions.upsert(parse_mission(iron_age()))
    fake.join(STEVE)
    mine(fake, STEVE, 20)
    await fake.settle()
    edited = iron_age(
        objectives=[{"event": "block_broken", "match": {"block": "minecraft:iron_ore"}, "count": 10}]
    )
    await missions.upsert(parse_mission(edited))
    mine(fake, STEVE, 9)
    await fake.settle()
    assert await mission_execs(runtime) == []  # counts restart at the edit
    mine(fake, STEVE, 1)
    await fake.settle()
    assert len(await mission_execs(runtime)) == 1
    await runtime.stop()


async def test_offer_accept_via_command(tmp_path: Path) -> None:
    runtime, missions, fake = await setup(tmp_path)
    await missions.upsert(parse_mission(iron_age(assignment={"mode": "offer"})))
    fake.join(STEVE)
    await fake.settle()
    assert (await assignment(runtime, "local:iron_age", STEVE))["state"] == "offered"
    mine(fake, STEVE, 24)  # offered, not accepted: does not count
    await fake.settle()
    fake.event(STEVE, "player_command", {"args": ["list"]})
    await fake.settle()
    msgs = fake.players[STEVE].messages
    assert any("1. Iron Age 0/24" in m and "accept 1" in m for m in msgs), msgs
    missions._last_command.clear()
    fake.event(STEVE, "player_command", {"args": ["accept", "1"]})
    await fake.settle()
    assert (await assignment(runtime, "local:iron_age", STEVE))["state"] == "active"
    mine(fake, STEVE, 24)
    await fake.settle()
    assert len(await mission_execs(runtime)) == 1
    await runtime.stop()


async def test_abandon_and_bad_command(tmp_path: Path) -> None:
    runtime, missions, fake = await setup(tmp_path)
    await missions.upsert(parse_mission(iron_age()))
    fake.join(STEVE)
    await fake.settle()
    lines = await missions.handle_command(STEVE, ["abandon", "7"])
    assert "No mission #7" in lines[0]
    lines = await missions.handle_command(STEVE, ["frobnicate"])
    assert lines[0].startswith("Usage")
    lines = await missions.handle_command(STEVE, ["abandon", "1"])
    assert lines == ["Abandoned: Iron Age."]
    mine(fake, STEVE, 30)
    await fake.settle()
    assert await mission_execs(runtime) == []
    assert (await assignment(runtime, "local:iron_age", STEVE))["state"] == "abandoned"
    await runtime.stop()


async def test_expiry(tmp_path: Path) -> None:
    clock = Clock()
    runtime, missions, fake = await setup(tmp_path, clock)
    await missions.upsert(parse_mission(iron_age(window={"duration": "1h"})))
    fake.join(STEVE)
    await fake.settle()
    clock.advance(3601)
    out = await missions.tick()
    assert out["expired"] == 1
    mine(fake, STEVE, 30)
    await fake.settle()
    assert await mission_execs(runtime) == []
    assert (await assignment(runtime, "local:iron_age", STEVE))["state"] == "expired"
    await runtime.stop()


async def test_per_player_limit_and_guild_pinning(tmp_path: Path) -> None:
    runtime, missions, fake = await setup(tmp_path)
    for i in range(4):
        await missions.upsert(parse_mission(iron_age(mission_id=f"local:m{i}", title=f"M{i}")))
    fake.join(STEVE)
    await fake.settle()
    assert await missions.open_count(STEVE) == 3
    guild = iron_age(mission_id="guild:g1:gm1", source="guild", guild_id="g1", title="Guild")
    await missions.upsert(parse_mission(guild))
    row = await assignment(runtime, "guild:g1:gm1", STEVE)
    assert row is not None and row["state"] == "active"  # guild missions are pinned
    assert await missions.open_count(STEVE) == 4
    await runtime.stop()


async def test_players_mode_and_withdraw(tmp_path: Path) -> None:
    runtime, missions, fake = await setup(tmp_path)
    doc = iron_age(assignment={"mode": "players", "players": [ALEX]})
    await missions.upsert(parse_mission(doc))
    fake.join(STEVE)
    fake.join(ALEX)
    await fake.settle()
    assert await assignment(runtime, "local:iron_age", STEVE) is None
    assert (await assignment(runtime, "local:iron_age", ALEX))["state"] == "active"
    result = await missions.set_state("local:iron_age", "withdrawn", "test")
    assert result["resolved"][0]["state"] == "withdrawn"
    mine(fake, ALEX, 30)
    await fake.settle()
    assert await mission_execs(runtime) == []
    await runtime.stop()


async def test_planner_offer_limits_and_outcome_callback(tmp_path: Path) -> None:
    runtime, missions, fake = await setup(tmp_path, max_active_per_player=10, max_offers_per_day=2)
    outcomes: list[tuple[str, str]] = []

    class StubPlanner:
        async def on_player_join(self, player_uuid):
            return None

        async def on_assignment_resolved(self, decision_id, outcome):
            outcomes.append((decision_id, outcome))

        async def stop(self):
            return None

    runtime.planner = StubPlanner()
    fake.join(STEVE)
    await fake.settle()
    made = []
    for i in range(3):
        doc = iron_age(
            mission_id=f"planner:{i:032x}", source="planner", window={"duration": "2h"}
        )
        made.append(await missions.offer_planner_mission(STEVE, doc, f"dec{i}"))
    assert made == [True, True, False]  # offers/day cap
    mine(fake, STEVE, 24)
    await fake.settle()
    assert sorted(outcomes) == [("dec0", "completed"), ("dec1", "completed")]
    # After a crash the catch-up pass finds nothing left to report.
    assert (await missions.tick())["planner_caught_up"] == 0
    await runtime.stop()


async def test_flag_objectives(tmp_path: Path) -> None:
    runtime, missions, fake = await setup(tmp_path)
    doc = iron_age(
        mission_id="local:explorer",
        objectives=[
            {"event": "dimension_changed", "to": "minecraft:the_nether"},
            {"event": "level_changed", "level_gte": 5},
        ],
    )
    await missions.upsert(parse_mission(doc))
    fake.join(STEVE)
    await fake.settle()
    fake.event(STEVE, "level_changed", {"level": 4})
    fake.event(STEVE, "dimension_changed", {"from": "minecraft:overworld", "to": "minecraft:the_nether"})
    await fake.settle()
    assert await mission_execs(runtime) == []
    fake.event(STEVE, "level_changed", {"level": 5})
    await fake.settle()
    assert len(await mission_execs(runtime)) == 1
    await runtime.stop()


async def test_inventory_full_defers_with_explanation(tmp_path: Path) -> None:
    runtime, missions, fake = await setup(tmp_path)
    await missions.upsert(parse_mission(iron_age()))
    p = fake.join(STEVE)
    await fake.settle()  # assignment happens on join
    p.inv["minecraft:dirt"] = 64 * 36
    mine(fake, STEVE, 24)
    await fake.settle()
    assert any("inventory full" in m for m in p.messages)
    p.inv["minecraft:dirt"] = 0
    await fake.settle()
    assert p.inv["minecraft:iron_pickaxe"] == 1
    assert sum("inventory full" in m for m in p.messages) == 1
    await runtime.stop()


async def test_guild_reports_are_queued_in_the_same_transaction(tmp_path: Path) -> None:
    runtime, missions, fake = await setup(tmp_path)
    guild = iron_age(mission_id="guild:g1:gm1", source="guild", guild_id="g1")
    await missions.upsert(parse_mission(guild))
    fake.join(STEVE)
    await fake.settle()
    mine(fake, STEVE, 24)
    await fake.settle()
    batches = await runtime.store.write(repo.seal_reports)
    states = [i["state"] for b in batches for i in b["items"] if i["kind"] == "progress"]
    assert states[0] == "active" and "completed" in states
    assert [b["batch_seq"] for b in batches] == sorted(b["batch_seq"] for b in batches)
    delivered = [
        i for b in batches for i in b["items"] if i.get("reward_status") == "delivered"
    ]
    assert delivered  # reward delivery reported upstream
    await runtime.stop()


async def test_events_in_the_join_frame_count(tmp_path: Path) -> None:
    """Assignment happens inside the ingest transaction of the join event itself."""
    runtime, missions, fake = await setup(tmp_path)
    await missions.upsert(parse_mission(iron_age()))
    fake.join(STEVE)
    mine(fake, STEVE, 24)  # same 500 ms aggregation window as the join
    await fake.settle()
    assert len(await mission_execs(runtime)) == 1
    await runtime.stop()
