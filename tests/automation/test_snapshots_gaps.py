"""Snapshots, gap reconciliation from vanilla stats, has_items, event retention (Phase 3/4)."""

from __future__ import annotations

import json
from pathlib import Path

from cultagent.automation import ledger
from cultagent.automation.testing import FakeBridge

from .conftest import STEVE, STONE_TOOLS, Clock, add_rule, make_runtime, stone_age

COBBLE = "item_collected:minecraft:cobblestone"


async def _value(runtime, metric: str) -> int:
    return await runtime.store.read(lambda c: ledger.value(c, STEVE, metric))


async def _snapshot(runtime) -> dict | None:
    def _q(conn):
        row = conn.execute(
            "SELECT last_snapshot_json FROM player WHERE player_uuid=?", (STEVE,)
        ).fetchone()
        return json.loads(row[0]) if row and row[0] else None

    return await runtime.store.read(_q)


async def test_snapshot_on_join_is_stored(tmp_path: Path) -> None:
    runtime = await make_runtime(tmp_path)
    fake = FakeBridge("srv_test", "t")
    await fake.attach_inprocess(runtime)
    p = fake.join(STEVE)
    p.inv["minecraft:diamond"] = 3
    await fake.settle()
    snap = await _snapshot(runtime)
    assert snap is not None and {"item": "minecraft:diamond", "count": 3} in snap["inventory"]
    await runtime.stop()


async def test_gap_shortfall_credited_from_vanilla_stats(tmp_path: Path) -> None:
    audits: list[dict] = []

    async def audit(**kw):
        audits.append(kw)

    runtime = await make_runtime(tmp_path)
    runtime.audit = audit
    await add_rule(runtime, stone_age())
    fake = FakeBridge("srv_test", "t")
    await fake.attach_inprocess(runtime)
    fake.join(STEVE)
    await fake.settle()  # join snapshot = sync point
    fake.pickup(STEVE, "minecraft:cobblestone", 10)
    await fake.settle()
    fake.pickup(STEVE, "minecraft:cobblestone", 15)
    assert fake.lose_unsent("queue_full") is not None  # these 15 never reach CultAgent
    await fake.settle()
    assert await _value(runtime, COBBLE) == 10
    out = await fake.drive(runtime.maintenance())  # open gap -> refresh online players now
    await fake.settle()
    assert out["gaps_reconciled"] == 1
    assert await _value(runtime, COBBLE) == 25  # 15 credited from picked_up stats
    assert any(a["operation"] == "automation.gap_reconciled" for a in audits)
    # Progress continues from the reconciled ledger: 5 more reaches the threshold of 30.
    fake.pickup(STEVE, "minecraft:cobblestone", 5)
    await fake.settle()
    assert all(fake.players[STEVE].inv[t] == 1 for t in STONE_TOOLS)
    await runtime.stop()


async def test_no_credit_without_a_gap(tmp_path: Path) -> None:
    """Creative-mode pickups are in vanilla stats but must never be 'corrected' in."""
    runtime = await make_runtime(tmp_path)
    await add_rule(runtime, stone_age())
    fake = FakeBridge("srv_test", "t")
    await fake.attach_inprocess(runtime)
    p = fake.join(STEVE)
    await fake.settle()
    p.gm = "creative"
    fake.pickup(STEVE, "minecraft:cobblestone", 64)
    await fake.settle()
    p.gm = "survival"
    await fake.drive(runtime.refresh_snapshot(STEVE))
    assert await _value(runtime, COBBLE) == 0
    await runtime.stop()


async def test_has_items_condition_uses_snapshot(tmp_path: Path) -> None:
    runtime = await make_runtime(tmp_path)
    doc = stone_age()
    doc["when"]["all"].append({"has_items": {"items": [{"item": "minecraft:crafting_table"}]}})
    await add_rule(runtime, doc)
    fake = FakeBridge("srv_test", "t")
    await fake.attach_inprocess(runtime)
    p = fake.join(STEVE)
    await fake.settle()  # snapshot without a crafting table
    fake.pickup(STEVE, "minecraft:cobblestone", 30)
    await fake.settle()
    assert p.inv["minecraft:stone_axe"] == 0
    p.inv["minecraft:crafting_table"] = 1
    await fake.drive(runtime.refresh_snapshot(STEVE))
    fake.pickup(STEVE, "minecraft:cobblestone", 1)  # next matching event re-evaluates
    await fake.settle()
    assert p.inv["minecraft:stone_axe"] == 1
    await runtime.stop()


async def test_event_retention_prunes_raw_events_only(tmp_path: Path) -> None:
    clock = Clock()
    runtime = await make_runtime(tmp_path, clock=clock)
    await runtime.set_extra_subscriptions(["item_collected"])
    fake = FakeBridge("srv_test", "t")
    await fake.attach_inprocess(runtime)
    fake.join(STEVE)
    fake.pickup(STEVE, "minecraft:cobblestone", 7)
    await fake.settle()
    clock.advance(31 * 86400)
    out = await fake.drive(runtime.maintenance())
    assert out["pruned"] >= 2
    count = await runtime.store.read(lambda c: c.execute("SELECT COUNT(*) FROM event").fetchone()[0])
    assert count == 0
    assert await _value(runtime, COBBLE) == 7  # the ledger is kept
    await runtime.stop()


def test_config_example_automation_section_matches_defaults() -> None:
    from cultagent.automation.config import AutomationSection
    from cultagent.settings import load_config

    example = Path(__file__).resolve().parents[2] / "config.example.yaml"
    config = load_config(example)
    assert config.automation.model_dump() == AutomationSection().model_dump()
