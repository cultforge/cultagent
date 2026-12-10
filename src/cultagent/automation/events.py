"""Normalised event model and event -> ledger metric mapping (plan §4.4)."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from cultagent.automation.bridge.protocol import EventItem

#: Event type -> data field naming the subject (registry id) of the event.
SUBJECT_FIELD: dict[str, str] = {
    "item_collected": "item",
    "item_dropped": "item",
    "item_crafted": "item",
    "item_smelted": "item",
    "item_consumed": "item",
    "block_broken": "block",
    "block_placed": "block",
    "entity_killed": "entity",
    "advancement_earned": "advancement",
    "dimension_changed": "to",
    "region_entered": "region",
}

#: Event types whose ``data.count`` is a quantity (count != occurrences).
QUANTITY_TYPES = frozenset(
    {"item_collected", "item_dropped", "item_crafted", "item_smelted", "item_consumed"}
)

#: Subject-less event types and the counter they increment.
SIMPLE_COUNTERS: dict[str, str] = {
    "player_join": "joins",
    "player_death": "deaths",
    "player_respawn": "respawns",
    "player_command": "commands",
}

#: Game modes whose gathering never counts toward progress (anti-farm, plan §4.5).
NON_COUNTING_GAMEMODES = frozenset({"creative", "spectator"})


@dataclass(frozen=True)
class Event:
    server_id: str
    stream_id: str
    seq: int
    type: str
    ts: int
    player_uuid: str | None
    player_name: str | None
    gamemode: str | None
    op_level: int | None
    dim: str | None
    data: dict[str, Any] = field(default_factory=dict)

    @property
    def subject(self) -> str | None:
        key = SUBJECT_FIELD.get(self.type)
        if key is None:
            return None
        value = self.data.get(key)
        return str(value) if value is not None else None

    @property
    def quantity(self) -> int:
        if self.type in QUANTITY_TYPES:
            return int(self.data.get("count") or 1)
        return 1


def normalize(server_id: str, stream_id: str, item: EventItem) -> Event:
    player = item.player
    return Event(
        server_id=server_id,
        stream_id=stream_id,
        seq=item.seq,
        type=item.type,
        ts=item.ts,
        player_uuid=player.uuid if player else None,
        player_name=player.name if player else None,
        gamemode=player.gm if player else None,
        op_level=player.op if player else None,
        dim=item.dim,
        data=dict(item.data),
    )


def metric_name(event_type: str, subject: str | None = None, *, occurrences: bool = False) -> str:
    """Canonical ledger metric for an event type and subject.

    ``item_collected:minecraft:cobblestone`` (quantity), ``item_collected#n:…`` (occurrences),
    ``item_collected:*`` (all subjects), ``deaths``, ``playtime_s``…
    """
    if event_type in SIMPLE_COUNTERS:
        return SIMPLE_COUNTERS[event_type]
    base = f"{event_type}#n" if occurrences and event_type in QUANTITY_TYPES else event_type
    return f"{base}:{subject if subject is not None else '*'}"


def counts_toward_progress(event: Event) -> bool:
    """False for gathering that must not count (creative/spectator, player/reward drops)."""
    if event.gamemode in NON_COUNTING_GAMEMODES and event.type in SUBJECT_FIELD:
        return False
    return not (event.type == "item_collected" and event.data.get("source", "world") != "world")


def metric_updates(event: Event) -> list[tuple[str, int, str]]:
    """Ledger updates for an event: ``(metric, value, mode)`` with mode ``add`` or ``max``."""
    if event.player_uuid is None:
        return []
    if event.type == "player_leave":
        session = int(event.data.get("session_s") or 0)
        return [("playtime_s", session, "add"), ("sessions", 1, "add")] if session else [
            ("sessions", 1, "add")
        ]
    if event.type == "xp_changed":
        amount = int(event.data.get("amount") or 0)
        return [("xp_gained", amount, "add")] if amount > 0 else []
    if event.type == "level_changed":
        return [("xp_level_max", int(event.data.get("level") or 0), "max")]
    if event.type in SIMPLE_COUNTERS:
        return [(SIMPLE_COUNTERS[event.type], 1, "add")]
    subject = event.subject
    if subject is None:
        return []
    if not counts_toward_progress(event):
        return []
    qty = event.quantity
    updates = [
        (metric_name(event.type, subject), qty, "add"),
        (metric_name(event.type, None), qty, "add"),
    ]
    if event.type in QUANTITY_TYPES:
        updates.append((metric_name(event.type, subject, occurrences=True), 1, "add"))
        updates.append((metric_name(event.type, None, occurrences=True), 1, "add"))
    return updates
