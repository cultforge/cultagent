"""Curated vanilla seeds and objective tables (plan §5.3.2 step 1, §5.3.4 templates).

Kept as Python constants (not JSON package data) so the Nuitka onefile build needs no extra
data-file patterns. ``tools/planner_lab`` re-fits :data:`PRIOR_RATE` and writes
``defaults.py``-compatible JSON; values here are the shipped defaults.

Units: 1.0 == one cobblestone.
"""

from __future__ import annotations

from typing import Any

#: Seed values for raw materials. Seeds are authoritative (never lowered by recipes).
SEED_VALUES: dict[str, float] = {
    "minecraft:cobblestone": 1,
    "minecraft:cobbled_deepslate": 1,
    "minecraft:dirt": 1,
    "minecraft:sand": 1,
    "minecraft:red_sand": 1,
    "minecraft:gravel": 1,
    "minecraft:netherrack": 0.5,
    "minecraft:end_stone": 2,
    "minecraft:oak_log": 4,
    "minecraft:birch_log": 4,
    "minecraft:spruce_log": 4,
    "minecraft:jungle_log": 4,
    "minecraft:acacia_log": 4,
    "minecraft:dark_oak_log": 4,
    "minecraft:mangrove_log": 4,
    "minecraft:cherry_log": 4,
    "minecraft:coal": 16,
    "minecraft:raw_iron": 32,
    "minecraft:raw_copper": 8,
    "minecraft:raw_gold": 48,
    "minecraft:redstone": 12,
    "minecraft:lapis_lazuli": 24,
    "minecraft:diamond": 1024,
    "minecraft:emerald": 512,
    "minecraft:quartz": 16,
    "minecraft:ancient_debris": 4096,
    "minecraft:obsidian": 64,
    "minecraft:flint": 3,
    "minecraft:andesite": 1,
    "minecraft:diorite": 1,
    "minecraft:granite": 1,
    "minecraft:kelp": 1,
    "minecraft:bamboo": 1,
    "minecraft:clay_ball": 3,
    "minecraft:wheat": 3,
    "minecraft:sugar_cane": 3,
    "minecraft:apple": 6,
    "minecraft:egg": 3,
    "minecraft:feather": 4,
    "minecraft:leather": 8,
    "minecraft:string": 6,
    "minecraft:bone": 6,
    "minecraft:gunpowder": 12,
    "minecraft:rotten_flesh": 2,
    "minecraft:spider_eye": 8,
    "minecraft:slime_ball": 24,
    "minecraft:ender_pearl": 64,
    "minecraft:blaze_rod": 96,
    "minecraft:glowstone_dust": 12,
    "minecraft:nether_wart": 12,
    "minecraft:ghast_tear": 192,
    "minecraft:shulker_shell": 512,
    "minecraft:chorus_fruit": 8,
    "minecraft:amethyst_shard": 16,
    "minecraft:pumpkin": 4,
    "minecraft:melon_slice": 1,
    "minecraft:carrot": 3,
    "minecraft:potato": 3,
    "minecraft:beef": 6,
    "minecraft:porkchop": 6,
    "minecraft:chicken": 4,
    "minecraft:mutton": 5,
    "minecraft:white_wool": 6,
    "minecraft:experience_bottle": 64,
    "minecraft:name_tag": 256,
    "minecraft:saddle": 256,
}

#: Seed per item tag for modded raw materials; without one every item made from them is unpriced.
TAG_SEED_VALUES: dict[str, float] = {
    "forge:raw_materials": 32,
    "c:raw_materials": 32,
    "forge:gems": 128,
    "c:gems": 128,
}

#: Built-in recipes (catalog format) used when the mod has not exported a catalog yet, and
#: merged under the catalog otherwise. ``in`` = slots, each a list of alternatives.
_PLANKS = [
    ("oak", "minecraft:oak_log"),
    ("birch", "minecraft:birch_log"),
    ("spruce", "minecraft:spruce_log"),
]
_ANY_PLANKS = [f"minecraft:{w}_planks" for w, _ in _PLANKS]
_STICK = ["minecraft:stick"]
_COBBLE = ["minecraft:cobblestone", "minecraft:cobbled_deepslate"]


def _tools(material: list[str], prefix: str) -> list[dict[str, Any]]:
    return [
        {"id": f"cultagent:{prefix}_pickaxe", "type": "minecraft:crafting_shaped",
         "out": f"minecraft:{prefix}_pickaxe", "count": 1,
         "in": [material, material, material, _STICK, _STICK]},
        {"id": f"cultagent:{prefix}_axe", "type": "minecraft:crafting_shaped",
         "out": f"minecraft:{prefix}_axe", "count": 1,
         "in": [material, material, material, _STICK, _STICK]},
        {"id": f"cultagent:{prefix}_shovel", "type": "minecraft:crafting_shaped",
         "out": f"minecraft:{prefix}_shovel", "count": 1, "in": [material, _STICK, _STICK]},
        {"id": f"cultagent:{prefix}_sword", "type": "minecraft:crafting_shaped",
         "out": f"minecraft:{prefix}_sword", "count": 1, "in": [material, material, _STICK]},
        {"id": f"cultagent:{prefix}_hoe", "type": "minecraft:crafting_shaped",
         "out": f"minecraft:{prefix}_hoe", "count": 1,
         "in": [material, material, _STICK, _STICK]},
    ]


def _armor(material: list[str], prefix: str) -> list[dict[str, Any]]:
    pieces = {"helmet": 5, "chestplate": 8, "leggings": 7, "boots": 4}
    return [
        {"id": f"cultagent:{prefix}_{piece}", "type": "minecraft:crafting_shaped",
         "out": f"minecraft:{prefix}_{piece}", "count": 1, "in": [material] * n}
        for piece, n in pieces.items()
    ]


def _smelt(src: str, out: str) -> dict[str, Any]:
    return {"id": f"cultagent:smelt_{out.split(':')[1]}", "type": "minecraft:smelting",
            "out": out, "count": 1, "in": [[src]]}


BUILTIN_RECIPES: list[dict[str, Any]] = [
    *[
        {"id": f"cultagent:{w}_planks", "type": "minecraft:crafting_shapeless",
         "out": f"minecraft:{w}_planks", "count": 4, "in": [[log]]}
        for w, log in _PLANKS
    ],
    {"id": "cultagent:stick", "type": "minecraft:crafting_shaped", "out": "minecraft:stick",
     "count": 4, "in": [_ANY_PLANKS, _ANY_PLANKS]},
    {"id": "cultagent:crafting_table", "type": "minecraft:crafting_shaped",
     "out": "minecraft:crafting_table", "count": 1, "in": [_ANY_PLANKS] * 4},
    {"id": "cultagent:chest", "type": "minecraft:crafting_shaped", "out": "minecraft:chest",
     "count": 1, "in": [_ANY_PLANKS] * 8},
    {"id": "cultagent:furnace", "type": "minecraft:crafting_shaped", "out": "minecraft:furnace",
     "count": 1, "in": [_COBBLE] * 8},
    {"id": "cultagent:torch", "type": "minecraft:crafting_shaped", "out": "minecraft:torch",
     "count": 4, "in": [["minecraft:coal", "minecraft:charcoal"], _STICK]},
    {"id": "cultagent:bread", "type": "minecraft:crafting_shaped", "out": "minecraft:bread",
     "count": 1, "in": [["minecraft:wheat"]] * 3},
    {"id": "cultagent:iron_block", "type": "minecraft:crafting_shaped",
     "out": "minecraft:iron_block", "count": 1, "in": [["minecraft:iron_ingot"]] * 9},
    {"id": "cultagent:iron_from_block", "type": "minecraft:crafting_shapeless",
     "out": "minecraft:iron_ingot", "count": 9, "in": [["minecraft:iron_block"]]},
    {"id": "cultagent:bucket", "type": "minecraft:crafting_shaped", "out": "minecraft:bucket",
     "count": 1, "in": [["minecraft:iron_ingot"]] * 3},
    {"id": "cultagent:shield", "type": "minecraft:crafting_shaped", "out": "minecraft:shield",
     "count": 1, "in": [_ANY_PLANKS] * 6 + [["minecraft:iron_ingot"]]},
    {"id": "cultagent:bow", "type": "minecraft:crafting_shaped", "out": "minecraft:bow",
     "count": 1, "in": [_STICK] * 3 + [["minecraft:string"]] * 3},
    {"id": "cultagent:arrow", "type": "minecraft:crafting_shaped", "out": "minecraft:arrow",
     "count": 4, "in": [["minecraft:flint"], _STICK, ["minecraft:feather"]]},
    {"id": "cultagent:golden_apple", "type": "minecraft:crafting_shaped",
     "out": "minecraft:golden_apple", "count": 1,
     "in": [["minecraft:gold_ingot"]] * 8 + [["minecraft:apple"]]},
    {"id": "cultagent:netherite_scrap", "type": "minecraft:smelting",
     "out": "minecraft:netherite_scrap", "count": 1, "in": [["minecraft:ancient_debris"]]},
    {"id": "cultagent:netherite_ingot", "type": "minecraft:crafting_shapeless",
     "out": "minecraft:netherite_ingot", "count": 1,
     "in": [["minecraft:netherite_scrap"]] * 4 + [["minecraft:gold_ingot"]] * 4},
    {"id": "cultagent:cooked_beef", "type": "minecraft:smelting",
     "out": "minecraft:cooked_beef", "count": 1, "in": [["minecraft:beef"]]},
    {"id": "cultagent:stone", "type": "minecraft:smelting", "out": "minecraft:stone",
     "count": 1, "in": [["minecraft:cobblestone"]]},
    {"id": "cultagent:glass", "type": "minecraft:smelting", "out": "minecraft:glass",
     "count": 1, "in": [["minecraft:sand", "minecraft:red_sand"]]},
    {"id": "cultagent:charcoal", "type": "minecraft:smelting", "out": "minecraft:charcoal",
     "count": 1, "in": [[log for _, log in _PLANKS]]},
    {"id": "cultagent:enchanting_table", "type": "minecraft:crafting_shaped",
     "out": "minecraft:enchanting_table", "count": 1,
     "in": [["minecraft:book"]] + [["minecraft:diamond"]] * 2 + [["minecraft:obsidian"]] * 4},
    {"id": "cultagent:paper", "type": "minecraft:crafting_shaped", "out": "minecraft:paper",
     "count": 3, "in": [["minecraft:sugar_cane"]] * 3},
    {"id": "cultagent:book", "type": "minecraft:crafting_shapeless", "out": "minecraft:book",
     "count": 1, "in": [["minecraft:paper"]] * 3 + [["minecraft:leather"]]},
    _smelt("minecraft:raw_iron", "minecraft:iron_ingot"),
    _smelt("minecraft:raw_gold", "minecraft:gold_ingot"),
    _smelt("minecraft:raw_copper", "minecraft:copper_ingot"),
    *_tools(_ANY_PLANKS, "wooden"),
    *_tools(_COBBLE, "stone"),
    *_tools(["minecraft:iron_ingot"], "iron"),
    *_tools(["minecraft:gold_ingot"], "golden"),
    *_tools(["minecraft:diamond"], "diamond"),
    *_armor(["minecraft:leather"], "leather"),
    *_armor(["minecraft:iron_ingot"], "iron"),
    *_armor(["minecraft:diamond"], "diamond"),
]

#: Process cost added per recipe type (fuel, time). Unknown types: 0.5.
PROCESS_COST: dict[str, float] = {
    "minecraft:crafting": 0.0,  # the type name the bridge sends
    "minecraft:smithing": 2.0,
    "minecraft:crafting_shaped": 0.0,
    "minecraft:crafting_shapeless": 0.0,
    "minecraft:smelting": 1.0,
    "minecraft:blasting": 1.0,
    "minecraft:smoking": 0.5,
    "minecraft:campfire_cooking": 0.25,
    "minecraft:stonecutting": 0.0,
    "minecraft:smithing_transform": 2.0,
}
DEFAULT_PROCESS_COST = 0.5

#: Explicit progression tier of vanilla items: the tool tier needed to get them (0 wood, 1 stone, 2 iron, 3 diamond,
#: 4 netherite, 5 end-game). Other items derive a tier from their value.
ITEM_TIER: dict[str, int] = {
    "minecraft:cobblestone": 0,
    "minecraft:dirt": 0,
    "minecraft:sand": 0,
    "minecraft:gravel": 0,
    "minecraft:coal": 0,
    "minecraft:raw_copper": 1,
    "minecraft:raw_iron": 1,
    "minecraft:iron_ingot": 2,
    "minecraft:raw_gold": 2,
    "minecraft:sugar_cane": 0,
    "minecraft:string": 0,
    "minecraft:bone": 0,
    "minecraft:leather": 0,
    "minecraft:gunpowder": 0,
    "minecraft:gold_ingot": 2,
    "minecraft:redstone": 2,
    "minecraft:lapis_lazuli": 2,
    "minecraft:diamond": 2,
    "minecraft:emerald": 2,
    "minecraft:obsidian": 3,
    "minecraft:netherrack": 2,
    "minecraft:quartz": 2,
    "minecraft:glowstone_dust": 2,
    "minecraft:blaze_rod": 2,
    "minecraft:nether_wart": 2,
    "minecraft:ghast_tear": 2,
    "minecraft:ancient_debris": 3,
    "minecraft:netherite_scrap": 4,
    "minecraft:netherite_ingot": 4,
    "minecraft:end_stone": 5,
    "minecraft:chorus_fruit": 5,
    "minecraft:shulker_shell": 5,
}

#: Items only obtainable in a dimension (objective feasibility).
ITEM_DIMENSION: dict[str, str] = {
    "minecraft:netherrack": "minecraft:the_nether",
    "minecraft:quartz": "minecraft:the_nether",
    "minecraft:nether_quartz_ore": "minecraft:the_nether",
    "minecraft:glowstone_dust": "minecraft:the_nether",
    "minecraft:blaze_rod": "minecraft:the_nether",
    "minecraft:nether_wart": "minecraft:the_nether",
    "minecraft:ghast_tear": "minecraft:the_nether",
    "minecraft:ancient_debris": "minecraft:the_nether",
    "minecraft:end_stone": "minecraft:the_end",
    "minecraft:chorus_fruit": "minecraft:the_end",
    "minecraft:shulker_shell": "minecraft:the_end",
}

#: "gather N" objectives (event item_collected).
GATHERABLE: tuple[str, ...] = (
    "minecraft:cobblestone", "minecraft:oak_log", "minecraft:birch_log", "minecraft:spruce_log",
    "minecraft:sand", "minecraft:gravel", "minecraft:coal", "minecraft:raw_iron",
    "minecraft:raw_copper", "minecraft:raw_gold", "minecraft:redstone", "minecraft:lapis_lazuli",
    "minecraft:diamond", "minecraft:flint", "minecraft:clay_ball", "minecraft:wheat",
    "minecraft:sugar_cane", "minecraft:string", "minecraft:bone", "minecraft:gunpowder",
    "minecraft:leather", "minecraft:feather", "minecraft:egg", "minecraft:pumpkin",
    "minecraft:quartz", "minecraft:glowstone_dust",
    "minecraft:nether_wart", "minecraft:ender_pearl", "minecraft:obsidian",
    "minecraft:slime_ball", "minecraft:end_stone", "minecraft:chorus_fruit",
    "minecraft:amethyst_shard",
)

#: Recipes the bridge can only show one step of: taken at face value a Create precision
#: mechanism costs one golden sheet, so items made this way stay unpriced.
PARTIAL_RECIPE_TYPES = frozenset({"create:sequenced_assembly"})

#: Nobody wants these as a reward.
JUNK = frozenset(
    f"minecraft:{i}" for i in ("rotten_flesh", "spider_eye", "chorus_fruit", "netherrack",
                               "end_stone", "dirt", "gravel")
)

#: Found in loot only, so nothing that needs them is a fair objective.
LOOT_ONLY = frozenset({"minecraft:name_tag", "minecraft:saddle", "minecraft:experience_bottle"})

#: Dropped by hostile mobs, which do not spawn on peaceful.
HOSTILE_DROPS = frozenset(
    f"minecraft:{i}" for i in ("string", "bone", "gunpowder", "ender_pearl", "slime_ball",
                               "blaze_rod", "ghast_tear", "rotten_flesh", "spider_eye")
)

#: Vanilla things worth making for their own sake -> the most one mission may ask for.
CRAFT_GOALS: dict[str, int] = {
    "minecraft:torch": 64, "minecraft:arrow": 64, "minecraft:bread": 32,
    "minecraft:cooked_beef": 32, "minecraft:cooked_porkchop": 32, "minecraft:cooked_chicken": 32,
    "minecraft:cooked_mutton": 32, "minecraft:baked_potato": 32, "minecraft:golden_carrot": 16,
    "minecraft:pumpkin_pie": 16,
    "minecraft:golden_apple": 4, "minecraft:iron_ingot": 64, "minecraft:gold_ingot": 32,
    "minecraft:copper_ingot": 64, "minecraft:glass": 64, "minecraft:stone": 64,
    "minecraft:charcoal": 32, "minecraft:book": 16, "minecraft:bookshelf": 15,
    "minecraft:ladder": 32, "minecraft:rail": 64, "minecraft:lantern": 16,
    "minecraft:chest": 4, "minecraft:furnace": 2, "minecraft:crafting_table": 1,
    "minecraft:shield": 1, "minecraft:bucket": 2, "minecraft:bow": 1, "minecraft:anvil": 1,
    "minecraft:hopper": 4, "minecraft:enchanting_table": 1, "minecraft:brewing_stand": 1,
    "minecraft:blast_furnace": 1, "minecraft:smoker": 1, "minecraft:ender_chest": 1,
}

#: "mine N" objectives (event block_broken): block -> item whose value it carries.
MINEABLE: dict[str, str] = {
    "minecraft:stone": "minecraft:cobblestone",
    "minecraft:coal_ore": "minecraft:coal",
    "minecraft:copper_ore": "minecraft:raw_copper",
    "minecraft:iron_ore": "minecraft:raw_iron",
    "minecraft:deepslate_iron_ore": "minecraft:raw_iron",
    "minecraft:gold_ore": "minecraft:raw_gold",
    "minecraft:redstone_ore": "minecraft:redstone",
    "minecraft:lapis_ore": "minecraft:lapis_lazuli",
    "minecraft:diamond_ore": "minecraft:diamond",
    "minecraft:deepslate_diamond_ore": "minecraft:diamond",
    "minecraft:oak_log": "minecraft:oak_log",
    "minecraft:nether_quartz_ore": "minecraft:quartz",
    "minecraft:ancient_debris": "minecraft:ancient_debris",
    "minecraft:obsidian": "minecraft:obsidian",
    "minecraft:end_stone": "minecraft:end_stone",
}

#: "kill N" objectives: mob -> (tier, dimension or None, danger multiplier, value per kill).
MOBS: dict[str, tuple[int, str | None, float, float]] = {
    "minecraft:zombie": (0, None, 1.0, 4),
    "minecraft:skeleton": (0, None, 1.2, 6),
    "minecraft:spider": (0, None, 1.1, 6),
    "minecraft:creeper": (1, None, 1.3, 12),
    "minecraft:drowned": (1, None, 1.2, 6),
    "minecraft:witch": (2, None, 1.5, 24),
    "minecraft:enderman": (2, None, 1.5, 48),
    "minecraft:blaze": (3, "minecraft:the_nether", 1.8, 96),
    "minecraft:wither_skeleton": (3, "minecraft:the_nether", 2.0, 96),
    "minecraft:ghast": (3, "minecraft:the_nether", 1.6, 128),
    "minecraft:shulker": (5, "minecraft:the_end", 1.6, 256),
    "minecraft:cow": (0, None, 0.8, 8),
    "minecraft:sheep": (0, None, 0.8, 8),
    "minecraft:pig": (0, None, 0.8, 6),
    "minecraft:chicken": (0, None, 0.8, 4),
}

#: Global prior rates (units per active minute) for cold starts. Unknown subjects use
#: :func:`prior_rate`. Fitted offline (tools/planner_lab) from exported ledgers.
PRIOR_RATE: dict[str, float] = {
    "item_collected:minecraft:cobblestone": 8.0,
    "item_collected:minecraft:oak_log": 3.0,
    "item_collected:minecraft:sand": 5.0,
    "item_collected:minecraft:coal": 1.5,
    "item_collected:minecraft:raw_iron": 0.8,
    "item_collected:minecraft:diamond": 0.06,
    "block_broken:minecraft:stone": 8.0,
    "block_broken:minecraft:iron_ore": 0.8,
    "block_broken:minecraft:diamond_ore": 0.05,
    "entity_killed:minecraft:zombie": 0.6,
    "entity_killed:minecraft:skeleton": 0.5,
    "item_collected:minecraft:raw_copper": 1.5,
    "item_collected:minecraft:raw_gold": 0.3,
    "item_collected:minecraft:redstone": 1.5,
    "item_collected:minecraft:lapis_lazuli": 0.5,
    "item_collected:minecraft:obsidian": 0.5,
    "item_collected:minecraft:birch_log": 3.0,
    "item_collected:minecraft:spruce_log": 3.0,
    "item_collected:minecraft:flint": 0.8,
    "item_collected:minecraft:clay_ball": 3.0,
    "item_collected:minecraft:wheat": 3.0,
    "item_collected:minecraft:sugar_cane": 2.0,
    "item_collected:minecraft:string": 0.5,
    "item_collected:minecraft:bone": 0.6,
    "item_collected:minecraft:gunpowder": 0.3,
    "item_collected:minecraft:leather": 0.5,
    "item_collected:minecraft:feather": 0.8,
    "item_collected:minecraft:egg": 0.3,
    "item_collected:minecraft:pumpkin": 1.0,
    "item_collected:minecraft:quartz": 1.5,
    "item_collected:minecraft:glowstone_dust": 1.5,
    "item_collected:minecraft:nether_wart": 1.0,
    "item_collected:minecraft:ender_pearl": 0.2,
    "item_collected:minecraft:slime_ball": 0.3,
    "item_collected:minecraft:blaze_rod": 0.3,
    "item_collected:minecraft:ghast_tear": 0.04,
    "item_collected:minecraft:chorus_fruit": 2.0,
    "item_collected:minecraft:amethyst_shard": 1.0,
    "item_collected:minecraft:ancient_debris": 0.03,
    "block_broken:minecraft:coal_ore": 1.5,
    "block_broken:minecraft:copper_ore": 0.5,
    "block_broken:minecraft:deepslate_iron_ore": 0.5,
    "block_broken:minecraft:gold_ore": 0.3,
    "block_broken:minecraft:redstone_ore": 0.35,
    "block_broken:minecraft:lapis_ore": 0.08,
    "block_broken:minecraft:deepslate_diamond_ore": 0.05,
    "block_broken:minecraft:oak_log": 3.0,
    "block_broken:minecraft:nether_quartz_ore": 1.0,
    "block_broken:minecraft:ancient_debris": 0.03,
    "block_broken:minecraft:obsidian": 0.5,
    "block_broken:minecraft:end_stone": 8.0,
    "entity_killed:minecraft:spider": 0.4,
    "entity_killed:minecraft:creeper": 0.3,
    "entity_killed:minecraft:drowned": 0.15,
    "entity_killed:minecraft:witch": 0.04,
    "entity_killed:minecraft:enderman": 0.2,
    "entity_killed:minecraft:blaze": 0.4,
    "entity_killed:minecraft:wither_skeleton": 0.2,
    "entity_killed:minecraft:ghast": 0.1,
    "entity_killed:minecraft:shulker": 0.3,
    "entity_killed:minecraft:cow": 0.5,
    "entity_killed:minecraft:sheep": 0.5,
    "entity_killed:minecraft:pig": 0.5,
    "entity_killed:minecraft:chicken": 0.5,
    "xp_gained": 6.0,
}


def prior_rate(metric: str, value: float) -> float:
    """Fallback prior: rarer (more valuable) things are collected more slowly."""
    if metric in PRIOR_RATE:
        return PRIOR_RATE[metric]
    family = metric.split(":", 1)[0]
    base = {"entity_killed": 4.0, "item_crafted": 6.0, "item_smelted": 6.0}.get(family, 12.0)
    return min(10.0, max(0.01, base / max(value, 0.5) ** 0.6))


#: Built-in effort estimates for progression objectives (minutes).
DIMENSION_EFFORT_MIN: dict[str, float] = {
    "minecraft:the_nether": 25.0,
    "minecraft:the_end": 90.0,
}
DIMENSION_MIN_TIER: dict[str, int] = {"minecraft:the_nether": 2, "minecraft:the_end": 4}
