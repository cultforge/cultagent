"""Planner valuation (plan §5.3.2): fixed point, cycles, tags, remainders, fallback, rarity,
worth, overrides, denylist."""

from __future__ import annotations

import pytest

from cultagent.automation.planner.denylist import DENYLIST, is_denied
from cultagent.automation.planner.valuation import (
    MU,
    compute_valuation,
    inventory_worth,
    percentile_tier,
    stack_value,
    worth_percentile,
)

SEEDS = {"t:ore": 10.0, "t:log": 4.0, "t:coal": 2.0}


def _val(items=None, recipes=(), **kw):
    return compute_valuation(
        items or {}, list(recipes), seeds=SEEDS, include_builtin_recipes=False, **kw
    )


def test_chain_fixed_point_with_process_cost() -> None:
    recipes = [
        {"id": "r1", "type": "minecraft:smelting", "out": "t:ingot", "count": 1,
         "in": [["t:ore"]]},
        {"id": "r2", "type": "minecraft:crafting_shaped", "out": "t:tool", "count": 1,
         "in": [["t:ingot"]] * 3},
    ]
    v = _val(recipes=recipes)
    ingot = (1 + MU) * (10.0 + 1.0)
    assert v.value("t:ingot") == pytest.approx(ingot, rel=1e-4)
    assert v.value("t:tool") == pytest.approx((1 + MU) * 3 * ingot, rel=1e-4)
    assert v.method("t:tool") == "recipe" and v.method("t:ore") == "seed"


def test_cycles_are_safe_and_min_wins() -> None:
    recipes = [
        {"id": "a", "type": "minecraft:smelting", "out": "t:ingot", "count": 1,
         "in": [["t:ore"]]},
        {"id": "b", "type": "minecraft:crafting_shaped", "out": "t:block", "count": 1,
         "in": [["t:ingot"]] * 9},
        {"id": "c", "type": "minecraft:crafting_shapeless", "out": "t:ingot", "count": 9,
         "in": [["t:block"]]},
    ]
    v = _val(recipes=recipes)
    assert v.passes < 50
    ingot = v.value("t:ingot")
    assert ingot == pytest.approx((1 + MU) * 11.0, rel=1e-4)  # cycle never lowers it
    assert v.value("t:block") == pytest.approx((1 + MU) * 9 * ingot, rel=1e-4)


def test_tag_alternatives_take_cheapest_and_remainders_subtract() -> None:
    items = {
        "t:log": {"tags": ["t:burnable"]},
        "t:coal": {"tags": ["t:burnable"]},
        "t:bucket": {},
    }
    recipes = [
        {"id": "x", "type": "minecraft:crafting_shapeless", "out": "t:torch", "count": 4,
         "in": [["#t:burnable"], ["t:log"]]},
        {"id": "y", "type": "minecraft:crafting_shapeless", "out": "t:bucket", "count": 1,
         "in": [["t:ore"]]},
        {"id": "z", "type": "minecraft:crafting_shapeless", "out": "t:cake", "count": 1,
         "in": [["t:bucket"], ["t:log"]], "rem": ["t:bucket"]},
    ]
    v = _val(items, recipes)
    assert v.value("t:torch") == pytest.approx((1 + MU) * (2.0 + 4.0) / 4, rel=1e-4)
    assert v.value("t:cake") == pytest.approx((1 + MU) * 4.0, rel=1e-3)  # bucket returned


def test_unusable_recipe_and_fallback_by_scarcity() -> None:
    items = {
        "mod:gem": {"rarity": "rare"},
        "mod:dust": {"rarity": "common"},
        "mod:common_dust": {"rarity": "common"},
    }
    recipes = [{"id": "q", "type": "mod:press", "out": "mod:plate", "count": 1,
                "in": [["mod:unknown"]]}]
    rates = {"mod:dust": 0.0001, "mod:common_dust": 10.0, "t:ore": 1.0}
    v = _val(items, recipes, collect_rates=rates)
    assert v.value("mod:plate") == 0.0  # no path: stays unvalued
    assert v.method("mod:gem") == "fallback"
    assert v.value("mod:gem") == pytest.approx(256.0)
    assert v.value("mod:dust") == pytest.approx(4.0 * 20.0)  # clamped scarcity
    assert v.value("mod:common_dust") == pytest.approx(4.0)


def test_rarity_tiers_and_forge_rarity_floor() -> None:
    seeds = {f"t:i{n}": float(n) for n in range(1, 101)}
    v = compute_valuation({"t:i1": {"rarity": "epic"}}, [], seeds=seeds,
                          include_builtin_recipes=False)
    assert v.values["t:i1"].rarity_tier == "epic"  # forge rarity wins over low value
    assert v.values["t:i10"].rarity_tier == "common"
    assert v.values["t:i60"].rarity_tier == "uncommon"
    assert v.values["t:i90"].rarity_tier == "rare"
    assert v.values["t:i97"].rarity_tier == "epic"
    assert v.values["t:i100"].rarity_tier == "legendary"
    assert percentile_tier(0, v.thresholds) == 0
    assert v.rarity_of(1000) == "legendary"


def test_owner_override_wins_and_changes_hash() -> None:
    base = _val()
    over = _val(overrides={"t:ore": 99.0, "t:new": 5.0})
    assert over.value("t:ore") == 99.0 and over.method("t:ore") == "override"
    assert over.value("t:new") == 5.0
    assert base.modset_hash != over.modset_hash


def test_stack_modifiers_and_worth() -> None:
    v = _val()
    plain = stack_value(v, {"item": "t:ore", "count": 2})
    assert plain == 20.0
    enchanted = stack_value(
        v, {"item": "t:ore", "count": 1, "enchantments": {"minecraft:mending": 1}}
    )
    assert enchanted == 10.0 + 512.0
    damaged = stack_value(v, {"item": "t:ore", "count": 1, "damage": 75, "max_damage": 100})
    assert damaged == pytest.approx(2.5)
    snap = {
        "inventory": [{"item": "t:ore", "count": 1}],
        "armor": [{"item": "t:log", "count": 1}],
        "offhand": [],
        "ender_chest": [{"item": "t:coal", "count": 10}],
    }
    assert inventory_worth(v, snap) == pytest.approx(10 + 4 + 20)
    assert inventory_worth(v, None) == 0.0
    assert worth_percentile(15, [10, 20, 30]) == pytest.approx(1 / 3)


def test_vanilla_builtin_valuation_is_sane() -> None:
    v = compute_valuation({}, [])
    assert v.value("minecraft:stone_pickaxe") < v.value("minecraft:iron_pickaxe")
    assert v.value("minecraft:iron_pickaxe") < v.value("minecraft:diamond_pickaxe")
    assert v.value("minecraft:stick") < 1.0
    assert v.tier_of("minecraft:diamond_pickaxe") == 3


def test_denylist() -> None:
    assert "minecraft:command_block" in DENYLIST
    assert is_denied("minecraft:command_block", allow=["minecraft:command_block"])
    assert is_denied("mymod:dragon_spawn_egg")
    assert not is_denied("mymod:dragon_spawn_egg", allow=["mymod:dragon_spawn_egg"])
    assert is_denied("mymod:thing", extra_deny=["mymod:thing"])
    assert not is_denied("minecraft:diamond")
    assert is_denied("")
