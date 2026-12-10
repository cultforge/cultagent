"""PlannerService against a real ServerAutomation + FakeBridge: offers, delayed model updates,
idempotent resolution, economy commands, kill switch, failure isolation."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from cultagent.automation.config import PlannerSettings, ServerAutomationPrefs
from cultagent.automation.planner import api as planner_api
from cultagent.automation.planner.service import PlannerService
from cultagent.automation.rules.schema import parse_duration
from cultagent.automation.testing import FakeBridge
from cultagent.commands import CommandContext

from .conftest import STEVE, make_runtime


class Harness:
    def __init__(self, runtime, settings: PlannerSettings | None = None) -> None:
        self.runtime = runtime
        self.settings = settings or PlannerSettings()
        self.offers: list[tuple[str, dict, str]] = []
        self.accept = True
        self.active = 0

        async def offer(player, doc, decision_id):
            self.offers.append((player, doc, decision_id))
            return self.accept

        async def active_count(player):
            return self.active

        import random

        self.planner = PlannerService(
            runtime, self.settings, offer=offer, active_count=active_count,
            clock=runtime.clock, rng=random.Random(4),
        )
        runtime.planner = self.planner


async def _setup(tmp_path: Path):
    runtime = await make_runtime(tmp_path)
    fake = FakeBridge("srv_test", token="t")
    await fake.attach_inprocess(runtime)
    p = fake.join(STEVE)
    p.inv["minecraft:stone_pickaxe"] = 1
    p.inv["minecraft:cobblestone"] = 64
    fake.queue_events()
    await fake.flush()
    return runtime, fake


async def _run(h: Harness, fake: FakeBridge, coro):
    """Drive the in-process bridge while the planner awaits a query answer."""
    import asyncio

    task = asyncio.ensure_future(coro)
    while not task.done():
        await asyncio.sleep(0.005)
        await fake.flush()
    return task.result()


async def test_offer_mission_doc_and_delayed_update(tmp_path: Path) -> None:
    runtime, fake = await _setup(tmp_path)
    h = Harness(runtime)
    out = await _run(h, fake, h.planner.run_once(STEVE))
    assert out["ran"] and out["results"][0]["result"] == "offered", out
    player, doc, decision_id = h.offers[0]
    assert player == STEVE and doc["source"] == "planner"
    assert doc["mission_id"].startswith("planner:") and len(doc["mission_id"]) == 8 + 32
    assert doc["meta"]["decision_id"] == decision_id
    assert doc["assignment"] == {"mode": "auto"} and doc["repeat"] == "once"
    assert 24 * 3600 <= parse_duration(doc["window"]["duration"]) <= 72 * 3600
    assert doc["objectives"][0]["event"] in {
        "item_collected", "block_broken", "entity_killed", "item_crafted", "item_smelted",
        "level_changed", "dimension_changed",
    }
    reward_kinds = {next(iter(r)) for r in doc["rewards"]}
    assert reward_kinds <= {"give_items", "add_xp"}
    assert doc["meta"]["explain"]["policy"] == "linucb"
    json.dumps(doc)  # serialisable

    # Delayed update: completing resolves once; replays after a crash are ignored.
    await h.planner.on_assignment_resolved(decision_id, "completed")
    await h.planner.on_assignment_resolved(decision_id, "completed")
    rows = await runtime.store.read(lambda c: [
        dict(r) for r in c.execute("SELECT reward, resolved_at FROM planner_decision")
    ])
    assert rows[0]["reward"] == 1.0
    issued = await runtime.store.read(
        lambda c: c.execute("SELECT COUNT(*), SUM(value) FROM reward_issued").fetchone()
    )
    assert issued[0] == 1 and issued[1] == pytest.approx(doc["meta"]["reward_value"], abs=0.01)
    model = await runtime.store.read(
        lambda c: json.loads(c.execute("SELECT params_json FROM planner_model").fetchone()[0])
    )
    assert model["n"] == 1
    await h.planner.on_assignment_resolved("pd_unknown", "expired")  # no crash
    assert h.planner.counters["resolved"] == 1
    await h.planner.stop()
    await runtime.stop()


async def test_rejected_offer_and_slots_full(tmp_path: Path) -> None:
    runtime, fake = await _setup(tmp_path)
    h = Harness(runtime)
    h.accept = False
    out = await _run(h, fake, h.planner.run_once(STEVE))
    assert out["results"][0]["result"] == "offer_rejected"
    count = await runtime.store.read(
        lambda c: c.execute("SELECT COUNT(*) FROM planner_decision").fetchone()[0]
    )
    assert count == 0  # rejected offers leave no decision behind
    h.active = 3
    out = await _run(h, fake, h.planner.run_once(STEVE))
    assert out["results"][0]["result"] == "slots_full"
    await runtime.stop()


async def test_offers_per_day_limit(tmp_path: Path) -> None:
    runtime, fake = await _setup(tmp_path)
    h = Harness(runtime)
    results = []
    for _ in range(8):
        out = await _run(h, fake, h.planner.run_once(STEVE))
        results.append(out["results"][0]["result"])
    assert results.count("offered") <= 6
    assert "offers_per_day_reached" in results or "daily_cap_reached" in results
    await runtime.stop()


async def test_kill_switch_agent_and_server(tmp_path: Path) -> None:
    runtime, _fake = await _setup(tmp_path)
    h = Harness(runtime, PlannerSettings(enabled=False))
    out = await h.planner.run_once(STEVE)
    assert out == {"ran": False, "reason": "automation.planner.enabled=false"}
    assert h.planner.status()["enabled"] is False
    h.settings.enabled = True
    runtime.prefs = ServerAutomationPrefs(enabled=True, planner=False)
    assert h.planner.enabled is False
    assert (await h.planner.run_once())["reason"] == "server prefs planner=false"
    await h.planner.on_player_join(STEVE)  # silently ignored
    assert h.offers == []
    runtime.prefs = ServerAutomationPrefs(enabled=True, planner=True)
    assert h.planner.enabled is True
    await runtime.stop()


async def test_failures_never_raise_into_callers(tmp_path: Path) -> None:
    runtime, fake = await _setup(tmp_path)
    h = Harness(runtime)

    async def broken(_player):
        raise RuntimeError("missions db exploded")

    h.planner.active_count = broken
    out = await _run(h, fake, h.planner.run_once(STEVE))
    assert out["ran"] is False and "exploded" in out["reason"]
    assert h.planner.status()["last_error"] and h.planner.counters["errors"] == 1
    await runtime.stop()


async def test_value_items_and_rarity(tmp_path: Path) -> None:
    runtime, _fake = await _setup(tmp_path)
    h = Harness(runtime)
    values = await h.planner.value_items(["minecraft:diamond", "minecraft:cobblestone", "x:y"])
    assert values["minecraft:diamond"] == 1024 and values["minecraft:cobblestone"] == 1
    assert values["x:y"] == 0.0
    details = await h.planner.value_details(["minecraft:iron_pickaxe"])
    assert details["minecraft:iron_pickaxe"]["method"] == "recipe"
    assert h.planner.rarity_of(5000) in ("epic", "legendary")
    # Cached in SQLite: a fresh service reuses it without recomputing.
    h2 = Harness(runtime)
    await h2.planner.ensure_valuation()
    assert h2.planner.status()["valuation"]["items"] == h.planner.status()["valuation"]["items"]
    await runtime.stop()


def _ctx(runtime, name: str, settings: PlannerSettings, **params) -> CommandContext:
    audits = []

    async def record(**kw):
        audits.append(kw)

    async def require_runtime(_sid):
        return runtime

    app = SimpleNamespace(
        automation=SimpleNamespace(require_runtime=require_runtime,
                                   settings=SimpleNamespace(planner=settings)),
        audit=SimpleNamespace(record=record, entries=audits),
        servers=SimpleNamespace(resolve_local_id=lambda s: s),
        bindings=SimpleNamespace(local_server_id_for=lambda s: None),
    )
    return CommandContext(name=name, params={"server_id": runtime.server_id, **params},
                          actor_id="u_owner", app=app)


async def test_planner_and_economy_commands(tmp_path: Path) -> None:
    runtime, _fake = await _setup(tmp_path)
    h = Harness(runtime)
    ctx = _ctx(runtime, "automation.planner.configure", h.settings, epsilon=0.2,
               cpu_budget_pct=1.5)
    out = await planner_api.planner_configure(ctx)
    assert h.settings.epsilon == 0.2 and h.settings.cpu_budget_pct == 1.5
    assert out["changed"] == ["cpu_budget_pct", "epsilon"]
    assert ctx.app.audit.entries[0]["operation"] == "automation.planner.configure"
    with pytest.raises(ValueError):
        await planner_api.planner_configure(
            _ctx(runtime, "automation.planner.configure", h.settings, epsilon=3)
        )

    ctx = _ctx(runtime, "automation.economy.override", h.settings,
               item="minecraft:diamond", value=2000, deny=["minecraft:emerald"])
    await planner_api.economy_override(ctx)
    entry = ctx.app.audit.entries[0]
    assert entry["extra"]["item"] == "minecraft:diamond" and entry["extra"]["value"] == 2000.0
    read = await planner_api.economy_read(
        _ctx(runtime, "automation.economy.read", h.settings, q="minecraft:", limit=5000)
    )
    by_id = {i["item"]: i for i in read["items"]}
    assert by_id["minecraft:diamond"]["value"] == 2000.0
    assert by_id["minecraft:diamond"]["method"] == "override"
    assert by_id["minecraft:emerald"]["denied"] is True
    assert read["lists"]["deny"] == ["minecraft:emerald"]
    with pytest.raises(ValueError):
        await planner_api.economy_override(
            _ctx(runtime, "automation.economy.override", h.settings, item="minecraft:x")
        )
    with pytest.raises(ValueError):
        await planner_api.economy_override(
            _ctx(runtime, "automation.economy.override", h.settings, item="a:b", value=-1)
        )

    status = await planner_api.planner_status(
        _ctx(runtime, "automation.planner.status", h.settings)
    )
    assert status["enabled"] is True and "budget" in status

    runtime.planner = None
    with pytest.raises(RuntimeError, match="planner disabled"):
        await planner_api.planner_run(_ctx(runtime, "automation.planner.run", h.settings))
    await runtime.stop()
