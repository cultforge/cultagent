"""Bridge protocol v1 frame models (plan §4.2, docs/automation/protocol.md).

Every inbound frame is validated with ``extra="forbid"`` models and bounded field sizes.
Events can only describe gameplay facts: nothing in a frame can select an action, a command
or a code path on the CultAgent side.
"""

from __future__ import annotations

import json
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

PROTO_VERSION = 1
MAX_EVENTS_PER_FRAME = 500
MAX_COUNT = 100_000

REGISTRY_ID_RE = r"^[a-z0-9_.-]+:[a-z0-9_./-]+$"
UUID_RE = r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$"

RegistryId = Annotated[str, Field(pattern=REGISTRY_ID_RE, max_length=256)]
CanonUUID = Annotated[str, Field(pattern=UUID_RE)]
ShortStr = Annotated[str, Field(max_length=256)]
Count = Annotated[int, Field(ge=1, le=MAX_COUNT)]
Seq = Annotated[int, Field(ge=0, le=2**62)]

GameMode = Literal["survival", "creative", "adventure", "spectator"]

EVENT_TYPES = (
    "player_join",
    "player_leave",
    "item_collected",
    "item_dropped",
    "block_broken",
    "block_placed",
    "player_death",
    "player_respawn",
    "dimension_changed",
    "xp_changed",
    "level_changed",
    "item_crafted",
    "item_smelted",
    "item_consumed",
    "entity_killed",
    "advancement_earned",
    "player_command",
    "region_entered",
)
ALWAYS_SUBSCRIBED = ("player_join", "player_leave", "player_command")

ACTION_KINDS = (
    "give_items",
    "remove_items",
    "message",
    "add_xp",
    "set_xp_level",
    "teleport",
    "run_command",
)


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)


# --- event payloads -------------------------------------------------------------------


class EmptyData(Strict):
    pass


class JoinData(Strict):
    first_join: bool = False


class LeaveData(Strict):
    session_s: Annotated[int, Field(ge=0, le=10**8)] = 0


class ItemCollectedData(Strict):
    item: RegistryId
    count: Count
    source: Literal["world", "player_drop", "reward"] = "world"


class ItemCountData(Strict):
    item: RegistryId
    count: Count = 1


class BlockData(Strict):
    block: RegistryId


class DeathData(Strict):
    cause: ShortStr = ""
    killer: RegistryId | None = None


class DimensionData(Strict):
    from_: RegistryId = Field(alias="from")
    to: RegistryId


class XpData(Strict):
    amount: Annotated[int, Field(ge=-(10**7), le=10**7)]


class LevelData(Strict):
    level: Annotated[int, Field(ge=0, le=10**6)]


class EntityData(Strict):
    entity: RegistryId


class AdvancementData(Strict):
    advancement: RegistryId


class CommandData(Strict):
    args: Annotated[list[Annotated[str, Field(max_length=64)]], Field(max_length=8)] = []


class RegionData(Strict):
    region: Annotated[str, Field(max_length=64)]


EVENT_DATA_MODELS: dict[str, type[Strict]] = {
    "player_join": JoinData,
    "player_leave": LeaveData,
    "item_collected": ItemCollectedData,
    "item_dropped": ItemCountData,
    "block_broken": BlockData,
    "block_placed": BlockData,
    "player_death": DeathData,
    "player_respawn": EmptyData,
    "dimension_changed": DimensionData,
    "xp_changed": XpData,
    "level_changed": LevelData,
    "item_crafted": ItemCountData,
    "item_smelted": ItemCountData,
    "item_consumed": ItemCountData,
    "entity_killed": EntityData,
    "advancement_earned": AdvancementData,
    "player_command": CommandData,
    "region_entered": RegionData,
}
assert set(EVENT_DATA_MODELS) == set(EVENT_TYPES)


class PlayerRef(Strict):
    uuid: CanonUUID
    name: Annotated[str, Field(min_length=1, max_length=32)]
    gm: GameMode | None = None
    op: Annotated[int, Field(ge=0, le=4)] | None = None


class EventItem(Strict):
    seq: Seq
    ts: Annotated[int, Field(ge=0)]
    type: Literal[EVENT_TYPES]  # type: ignore[valid-type]
    player: PlayerRef | None = None
    dim: RegistryId | None = None
    data: dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _validate_data(self) -> EventItem:
        model = EVENT_DATA_MODELS[self.type]
        # Re-validate and normalise the payload with the per-type model.
        self.data = model.model_validate(self.data).model_dump(by_alias=True)
        if self.type not in {"region_entered"} and self.player is None:
            raise ValueError(f"{self.type} requires player")
        return self

    def typed(self) -> Strict:
        return EVENT_DATA_MODELS[self.type].model_validate(self.data)


# --- mod -> agent frames --------------------------------------------------------------


class Hello(Strict):
    t: Literal["hello"]
    proto: int
    server_id: Annotated[str, Field(min_length=1, max_length=128)]
    token: Annotated[str, Field(min_length=1, max_length=256)]
    boot_id: CanonUUID
    stream_id: CanonUUID
    next_seq: Seq
    world_id: CanonUUID | None = None
    game_time: Annotated[int, Field(ge=0)] = 0
    mod_version: ShortStr = ""
    forge: ShortStr = ""
    mc: ShortStr = ""
    pid: Annotated[int, Field(ge=0)] = 0
    difficulty: Literal["peaceful", "easy", "normal", "hard"] = "normal"
    hardcore: bool = False
    catalog_hashes: dict[Literal["items", "recipes"], Annotated[str, Field(max_length=128)]] = {}
    caps: Annotated[list[Annotated[str, Field(max_length=64)]], Field(max_length=64)] = []
    #: Players online at handshake (re-sync after an agent restart; joins are not replayed).
    online: Annotated[list[CanonUUID], Field(max_length=1000)] = []


class EventsFrame(Strict):
    t: Literal["events"]
    from_: Seq = Field(alias="from")
    to: Seq
    items: Annotated[list[EventItem], Field(min_length=1, max_length=MAX_EVENTS_PER_FRAME)]

    @model_validator(mode="after")
    def _contiguous(self) -> EventsFrame:
        if self.to != self.from_ + len(self.items) - 1:
            raise ValueError("from/to do not match item count")
        for offset, item in enumerate(self.items):
            if item.seq != self.from_ + offset:
                raise ValueError("event seqs must be contiguous")
        return self


class ActionResult(Strict):
    t: Literal["action_result"]
    key: Annotated[str, Field(min_length=1, max_length=128)]
    status: Literal["applied", "already_applied", "deferred", "failed"]
    retryable: bool = False
    code: Annotated[str, Field(max_length=64)] | None = None
    durable: bool = False
    detail: dict[str, Any] = Field(default_factory=dict)


class Durable(Strict):
    t: Literal["durable"]
    keys: Annotated[list[Annotated[str, Field(max_length=128)]], Field(max_length=512)]


class Gap(Strict):
    t: Literal["gap"]
    from_: Seq = Field(alias="from")
    to: Seq
    reason: Annotated[str, Field(max_length=64)] = "unknown"


class CatalogChunk(Strict):
    t: Literal["catalog_chunk"]
    kind: Literal["items", "recipes"]
    hash: Annotated[str, Field(max_length=128)]
    i: Annotated[int, Field(ge=0, le=4096)]
    n: Annotated[int, Field(ge=1, le=4096)]
    gz_b64: Annotated[str, Field(max_length=200_000)]


class QueryResult(Strict):
    t: Literal["query_result"]
    id: Annotated[str, Field(max_length=64)]
    ok: bool = True
    data: dict[str, Any] = Field(default_factory=dict)
    error: Annotated[str, Field(max_length=256)] | None = None


class Ping(Strict):
    t: Literal["ping"]


class Pong(Strict):
    t: Literal["pong"]


class ServerStopping(Strict):
    t: Literal["server_stopping"]


INBOUND_MODELS: dict[str, type[Strict]] = {
    "hello": Hello,
    "events": EventsFrame,
    "action_result": ActionResult,
    "durable": Durable,
    "gap": Gap,
    "catalog_chunk": CatalogChunk,
    "query_result": QueryResult,
    "ping": Ping,
    "pong": Pong,
    "server_stopping": ServerStopping,
}


class FrameError(ValueError):
    """Inbound frame rejected; ``reason`` is safe to log (never contains frame content)."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def parse_frame(raw: str | bytes) -> Strict:
    if isinstance(raw, bytes):
        raise FrameError("binary_frame")
    try:
        obj = json.loads(raw)
    except ValueError as exc:
        raise FrameError("malformed_json") from exc
    if not isinstance(obj, dict):
        raise FrameError("not_an_object")
    kind = obj.get("t")
    model = INBOUND_MODELS.get(kind) if isinstance(kind, str) else None
    if model is None:
        raise FrameError("unknown_frame_type")
    try:
        return model.model_validate(obj)
    except ValidationError as exc:
        # Field locations only — values (which could include a token) are never logged.
        locs = sorted({".".join(str(p) for p in err["loc"]) for err in exc.errors()})[:5]
        raise FrameError(f"invalid_{kind}:{','.join(locs)}") from None


# --- agent -> mod frames (plain dict builders) ----------------------------------------


def welcome(
    *,
    session: str,
    ack_seq: int,
    subscriptions: list[str],
    command_allowlist: list[str],
    command_permission_level: int,
    force_player_save: bool,
    snapshot_interval_s: int,
    need_items: bool,
    need_recipes: bool,
    aggregate_ms: int = 500,
) -> dict[str, Any]:
    return {
        "t": "welcome",
        "session": session,
        "ack_seq": ack_seq,
        "config": {
            "subscriptions": sorted(set(subscriptions)),
            "aggregate_ms": aggregate_ms,
            "snapshot_interval_s": snapshot_interval_s,
            "command_allowlist": list(command_allowlist),
            "command_permission_level": min(int(command_permission_level), 2),
            "force_player_save": bool(force_player_save),
        },
        "need": {"items": need_items, "recipes": need_recipes},
    }


def config_update(welcome_frame: dict[str, Any]) -> dict[str, Any]:
    """Live config change (e.g. a rule added a subscription). Same shape as welcome.config."""
    return {"t": "config", "config": dict(welcome_frame["config"])}


def reject(reason: str) -> dict[str, Any]:
    return {"t": "reject", "reason": reason}


def ack(seq: int) -> dict[str, Any]:
    return {"t": "ack", "seq": seq}


def action(
    key: str, kind: str, player: str | None, params: dict[str, Any], deadline_ms: int
) -> dict[str, Any]:
    return {
        "t": "action",
        "key": key,
        "kind": kind,
        "player": player,
        "params": params,
        "deadline_ms": deadline_ms,
    }


def query(qid: str, kind: str, params: dict[str, Any]) -> dict[str, Any]:
    return {"t": "query", "id": qid, "kind": kind, "params": params}
