"""Global item denylist (plan §5.2): never a reward, never an objective.

Operator/creative-only items. Extendable per server through ``automation.economy.override``
(``deny``/``allow`` lists stored in kv); modded items with no derivable value are excluded from
reward pools by the valuation (``method == "fallback"``) unless explicitly allowed.
"""

from __future__ import annotations

from collections.abc import Iterable

DENYLIST: frozenset[str] = frozenset(
    {
        "minecraft:command_block",
        "minecraft:chain_command_block",
        "minecraft:repeating_command_block",
        "minecraft:command_block_minecart",
        "minecraft:structure_block",
        "minecraft:structure_void",
        "minecraft:jigsaw",
        "minecraft:barrier",
        "minecraft:light",
        "minecraft:debug_stick",
        "minecraft:spawner",
        "minecraft:bedrock",
        "minecraft:end_portal_frame",
        "minecraft:knowledge_book",
        "minecraft:petrified_oak_slab",
        "minecraft:player_head",
        "minecraft:reinforced_deepslate",
        "minecraft:budding_amethyst",
        "minecraft:farmland",
        "minecraft:dirt_path",
        "minecraft:frogspawn",
        "minecraft:trial_spawner",
        "minecraft:vault",
    }
)

#: Suffix rules (spawn eggs of any mod, including modded ones).
DENY_SUFFIXES: tuple[str, ...] = ("_spawn_egg",)


def is_denied(
    item_id: str,
    *,
    extra_deny: Iterable[str] = (),
    allow: Iterable[str] = (),
) -> bool:
    """True if ``item_id`` must never be offered as a reward or objective.

    ``allow`` can re-enable an item from ``extra_deny`` or a suffix rule, but never an entry of
    the built-in :data:`DENYLIST` (operator items stay out regardless of configuration).
    """
    item_id = str(item_id or "")
    if not item_id:
        return True
    if item_id in DENYLIST:
        return True
    if allow and item_id in allow:
        return False
    if extra_deny and item_id in extra_deny:
        return True
    path = item_id.split(":", 1)[-1]
    return any(path.endswith(sfx) for sfx in DENY_SUFFIXES)
