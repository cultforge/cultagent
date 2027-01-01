"""Planner missions make sense: rules checked on realistic players over a modded 1.20.1 catalog."""

from __future__ import annotations

import random

import pytest

from cultagent.automation.planner.base_values import (
    BUILTIN_RECIPES,
    HOSTILE_DROPS,
    ITEM_DIMENSION,
    MINEABLE,
    MOBS,
    SEED_VALUES,
)
from cultagent.automation.planner.effort import gear_tier, progression_tier
from cultagent.automation.planner.engine import Decision, decide
from cultagent.automation.planner.generator import (
    PlayerContext,
    ServerContext,
    craft_table,
    generate,
)
from cultagent.automation.planner.valuation import compute_valuation, owned_counts

MC, CR = "minecraft:", "create:"
WOODS = ("oak", "birch", "spruce")
PLANKS = [f"{MC}{w}_planks" for w in WOODS]
ALLOY, SHAFT, CASING = CR + "andesite_alloy", CR + "shaft", CR + "andesite_casing"


def _r(out: str, count: int, *slots, type_: str = "minecraft:crafting") -> dict:
    return {"type": type_, "out": out, "count": count,
            "in": [s if isinstance(s, list) else [s] for s in slots]}


RECIPES = [
    # The bridge sends recipe *types*: one "minecraft:crafting" for shaped and shapeless.
    *({**r, "type": "minecraft:crafting"} if "crafting_" in r["type"] else r
      for r in BUILTIN_RECIPES),
    *(_r(f"{MC}{w}_button", 1, f"{MC}{w}_planks") for w in WOODS),
    *(_r(f"{MC}{w}_door", 3, *[f"{MC}{w}_planks"] * 6) for w in WOODS),
    *(_r(f"{MC}{w}_boat", 1, *[f"{MC}{w}_planks"] * 5) for w in WOODS),
    _r(MC + "crimson_button", 1, MC + "crimson_planks"),
    _r(MC + "ladder", 3, *[MC + "stick"] * 7),
    _r(MC + "coal_block", 1, *[MC + "coal"] * 9),
    _r(MC + "coal", 9, MC + "coal_block"),
    _r(MC + "popped_chorus_fruit", 1, MC + "chorus_fruit", type_="minecraft:smelting"),
    _r(MC + "purpur_block", 4, *[MC + "popped_chorus_fruit"] * 4),
    _r(MC + "iron_nugget", 9, MC + "iron_ingot"),
    _r(MC + "iron_nugget", 1, [MC + "iron_sword", MC + "iron_pickaxe"], type_="minecraft:smelting"),
    _r(MC + "iron_ingot", 4, MC + "raw_iron", type_="thermal:smelter"),
    _r(CR + "zinc_ingot", 1, CR + "raw_zinc", type_="minecraft:smelting"),
    _r(CR + "brass_ingot", 2, MC + "copper_ingot", CR + "zinc_ingot", type_="create:mixing"),
    _r(CR + "golden_sheet", 1, MC + "gold_ingot", type_="create:pressing"),
    _r(CR + "precision_mechanism", 1, CR + "golden_sheet", type_="create:sequenced_assembly"),
    _r(ALLOY, 1, MC + "andesite", MC + "andesite", *[MC + "iron_nugget"] * 2),
    _r(SHAFT, 8, ALLOY, ALLOY),
    _r(CASING, 1, MC + "oak_log", ALLOY, type_="create:item_application"),
    _r(CR + "cogwheel", 1, SHAFT, PLANKS),
    _r(CR + "mechanical_press", 1, SHAFT, CASING, MC + "iron_block"),
    _r(CR + "andesite_funnel", 2, ALLOY, MC + "kelp"),
    _r(CR + "depot", 1, ALLOY, CASING),
    _r(CR + "brass_hand", 1, ALLOY, *[CR + "brass_ingot"] * 4),
    _r(CR + "mechanical_arm", 1, CR + "precision_mechanism", ALLOY, CR + "brass_ingot"),
]
UNSTACKABLE = ("_boat", "bucket", "shield", "bow", "saddle")


def _server(difficulty: str = "normal", beta: float = 6.0) -> ServerContext:
    ids = {str(r["out"]) for r in RECIPES} | set(SEED_VALUES) | set(MINEABLE) | {CR + "raw_zinc"}
    ids |= {CR + "creative_motor", MC + "crimson_planks"}
    items = {
        i: {"rarity": "epic" if "creative" in i else "common",
            "max_stack": 1 if gear_tier(i) is not None or i.endswith(UNSTACKABLE) else 64,
            "tags": ["#forge:raw_materials"] if i == CR + "raw_zinc" else []}
        for i in ids
    }
    return ServerContext(
        valuation=compute_valuation(items, RECIPES), difficulty=difficulty, beta=beta,
        daily_cap=5000.0, available=set(items), recipes=RECIPES,
        max_stack={k: v["max_stack"] for k, v in items.items()},
        extra_gatherable=[CR + "raw_zinc"],
    )


OVERWORLD, NETHER, END = MC + "overworld", MC + "the_nether", MC + "the_end"
PLAYERS = {
    "new": ({"wooden_pickaxe": 1, "oak_log": 12}, 20, 15, {OVERWORLD}, {}),
    "iron": (
        {"iron_pickaxe": 1, "iron_sword": 1, "iron_chestplate": 1, "bucket": 1, "shield": 1,
         "cobblestone": 320, "iron_ingot": 24, "coal": 64, "torch": 64, "furnace": 2,
         "oak_boat": 1, "crafting_table": 1},
        600, 20, {OVERWORLD},
        {"block_broken:minecraft:stone": 2500, "item_collected:minecraft:raw_iron": 200},
    ),
    "late": (
        {"netherite_pickaxe": 1, "netherite_sword": 1, "netherite_helmet": 1, "diamond_axe": 1,
         "diamond": 64, "golden_apple": 8, "enchanting_table": 1, "bow": 1, "cobblestone": 900},
        6000, 60, {OVERWORLD, NETHER, END},
        {"block_broken:minecraft:stone": 30000, "item_collected:minecraft:diamond": 250,
         "entity_killed:minecraft:enderman": 400},
    ),
}


def _player(name: str) -> PlayerContext:
    inv, minutes, comfort, dims, metrics = PLAYERS[name]
    snap = {"inventory": [{"item": MC + i, "count": n} for i, n in inv.items()]}
    return PlayerContext(
        uuid=name, tier=progression_tier(snap, dimensions_visited=dims), owned=owned_counts(snap),
        active_minutes=minutes, comfort=comfort, dims_visited=set(dims), xp_level=10,
        metrics={k: float(v) for k, v in metrics.items()},
    )


def _all_candidates(name: str, server: ServerContext):
    """Every mission the player could ever get: sweep the comfort target."""
    player = _player(name)
    for comfort in (3, 8, 20, 60, 200):
        player.comfort = comfort
        yield from generate(player, server)


@pytest.mark.parametrize("name", PLAYERS)
def test_every_player_gets_varied_missions(name: str) -> None:
    found = generate(_player(name), _server())
    assert len({c.subject for c in found}) >= 10
    assert len({c.family for c in found}) >= 3


@pytest.mark.parametrize("name", PLAYERS)
def test_objectives_are_within_reach_and_not_owned(name: str) -> None:
    server, player = _server(), _player(name)
    needs = craft_table(server).needs
    for c in _all_candidates(name, server):
        if c.template in ("level", "dimension"):
            continue
        assert c.obj_tier <= player.tier, c
        if c.template == "kill":
            assert MOBS[c.subject][1] in {None, *player.dims_visited}, c
            assert player.tier <= 1 or MOBS[c.subject][2] >= 1, f"farm animal: {c}"
            continue
        item = MINEABLE[c.subject] if c.template == "mine" else c.subject
        assert needs[item].tier <= player.tier and needs[item].dims <= player.dims_visited, c
        assert player.owned.get(item, 0) < min(c.quantity, server.max_stack[item]), c


@pytest.mark.parametrize("name", PLAYERS)
def test_crafts_are_useful_countable_and_sized(name: str) -> None:
    server = _server()
    by_hand = craft_table(server).by_hand
    for c in _all_candidates(name, server):
        assert c.template == "level" or c.quantity <= 128, c
        if c.template not in ("craft", "smelt"):
            continue
        assert not c.subject.endswith(("_button", "_door", "purpur_block", "_planks")), c
        assert c.subject not in (MC + "coal", MC + "coal_block", MC + "iron_block"), c
        # Made in a machine: the bridge never reports it, so the mission could not progress.
        assert c.subject not in (CR + "brass_ingot", CASING, CR + "golden_sheet"), c
        if server.max_stack[c.subject] == 1 or c.subject.endswith("mechanical_press"):
            assert c.quantity <= 2, c
        assert c.quantity % by_hand[c.subject][2] == 0, c


def test_modded_parts_and_machines_are_offered() -> None:
    server = _server()
    goals = craft_table(server).goals
    assert goals[ALLOY] == 64 and goals[CR + "mechanical_press"] == 1
    assert sum(g.endswith("_boat") for g in goals) == 1, "one boat, not one per wood"
    # The cheaper machine route must not hide the furnace route the bridge counts.
    assert craft_table(server).made_by[MC + "iron_ingot"] == "smelt"
    # Only one step of a sequenced assembly is known: no price, no mission, no reward.
    assert CR + "mechanical_arm" not in goals and CR + "creative_motor" not in goals
    assert server.valuation.method(CR + "precision_mechanism") == "fallback"
    assert CR + "raw_zinc" in {c.subject for c in _all_candidates("iron", server)}
    assert CR + "raw_zinc" not in {c.subject for c in _all_candidates("new", server)}


def test_gear_missions_are_upgrades() -> None:
    crafted = {c.subject for c in _all_candidates("iron", _server()) if c.template == "craft"}
    gear = {i for i in crafted if gear_tier(i) is not None}
    assert MC + "diamond_pickaxe" in gear
    assert not gear & {MC + "iron_pickaxe", MC + "stone_axe", MC + "golden_pickaxe"}


def test_peaceful_has_no_hostile_objectives() -> None:
    for name in PLAYERS:
        for c in _all_candidates(name, _server("peaceful")):
            assert c.subject not in HOSTILE_DROPS, c
            assert c.template != "kill" or MOBS[c.subject][2] < 1, c


@pytest.mark.parametrize("name", PLAYERS)
def test_rewards_fit_the_player_and_the_effort(name: str) -> None:
    server, player, rng = _server(), _player(name), random.Random(5)
    table, seen = craft_table(server), set()
    for _ in range(60):
        d = decide(player, server, model=None, rng=rng, epsilon=1.0)
        assert isinstance(d, Decision)
        target = d.candidate.subject
        if d.candidate.template == "mine":
            target = MINEABLE[target]
        assert d.bundle.value <= 1.1 * d.budget + 1e-6
        for item, count in d.bundle.items:
            seen.add(item)
            assert item != target and item not in table.parts.get(target, ()), d.bundle
            assert target not in table.parts.get(item, ()), d.bundle
            assert count <= table.goals.get(item, 64), d.bundle
            tier = gear_tier(item)
            if tier is not None:
                assert tier >= min(player.tier, 3) and not player.owned.get(item), d.bundle
            assert ITEM_DIMENSION.get(item) != END or player.tier >= 4, d.bundle
    assert len(seen) >= 5, "not the same reward every time"
