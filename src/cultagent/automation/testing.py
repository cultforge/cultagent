"""FakeBridge: an in-memory stand-in for the cultbridge mod (plan §7.1).

It models what matters for exactly-once: each player has a *live* state (inventory +
idempotency markers, in server memory) and a *disk* state (``playerdata/<uuid>.dat``).
``save()`` copies live to disk atomically and emits ``durable``; ``crash()`` throws live state
away (reverting to disk), exactly like a JVM dying before the next player save. The outbox of
unacknowledged events survives crashes (it is appended to disk before sending).

Two transports:

* in-process (:meth:`FakeBridge.attach_inprocess`): deterministic; frames to the agent are
  queued and delivered by :meth:`FakeBridge.flush`. Used by the crash-schedule tests.
* WebSocket (:meth:`FakeBridge.connect_ws`): talks to a real :class:`BridgeListener`.
"""

from __future__ import annotations

import asyncio
import json
import math
import time
import uuid
from collections import Counter
from dataclasses import dataclass, field
from typing import Any

from cultagent.automation.bridge import protocol

TOOL_HINTS = ("pickaxe", "_axe", "sword", "shovel", "_hoe", "helmet", "chestplate", "boots")


def max_stack(item: str) -> int:
    return 1 if any(h in item for h in TOOL_HINTS) else 64


def slots_used(inv: Counter[str]) -> int:
    return sum(math.ceil(n / max_stack(item)) for item, n in inv.items() if n > 0)


@dataclass
class FakePlayer:
    uuid: str
    name: str
    online: bool = False
    gm: str = "survival"
    op: int = 0
    slots: int = 36
    inv: Counter[str] = field(default_factory=Counter)
    markers: dict[str, float] = field(default_factory=dict)
    disk_inv: Counter[str] = field(default_factory=Counter)
    disk_markers: dict[str, float] = field(default_factory=dict)
    pending: set[str] = field(default_factory=set)
    xp_level: int = 0
    disk_xp_level: int = 0
    messages: list[str] = field(default_factory=list)
    #: Vanilla ServerStatsCounter (all pickups, incl. ones the ledger ignores).
    stats: dict[str, Counter[str]] = field(
        default_factory=lambda: {c: Counter() for c in ("picked_up", "mined", "crafted", "killed")}
    )


class FakeBridge:
    def __init__(
        self,
        server_id: str,
        token: str,
        *,
        world_id: str | None = None,
        force_save: bool = False,
    ) -> None:
        self.server_id = server_id
        self.token = token
        self.stream_id = str(uuid.uuid4())
        self.boot_id = str(uuid.uuid4())
        self.world_id = world_id or str(uuid.uuid4())
        self.game_time = 1000
        self.disk_game_time = 1000
        self.force_save = force_save
        self.players: dict[str, FakePlayer] = {}
        # persistent (disk) bridge state
        self.next_seq = 0
        self.outbox: list[dict[str, Any]] = []
        self.unsent_durable: set[str] = set()
        # session state
        self.connected = False
        self.rejected: str | None = None
        self.welcome: dict[str, Any] | None = None
        self.subscriptions: set[str] = set(protocol.ALWAYS_SUBSCRIBED)
        self.acked = -1
        self.to_agent: list[dict[str, Any]] = []
        self.received: list[dict[str, Any]] = []
        self.actions_applied: Counter[str] = Counter()
        self._runtime: Any = None
        self._session: Any = None
        self._ws: Any = None
        self._reader: asyncio.Task[None] | None = None
        self.broadcasts: list[str] = []
        self.commands_run: list[str] = []

    # --- world simulation --------------------------------------------------------------

    def player(self, uuid_: str, name: str = "Steve") -> FakePlayer:
        if uuid_ not in self.players:
            self.players[uuid_] = FakePlayer(uuid=uuid_, name=name)
        return self.players[uuid_]

    def _emit(self, ev_type: str, player: FakePlayer | None, data: dict[str, Any]) -> None:
        if ev_type not in self.subscriptions and self.welcome is not None:
            return
        item = {
            "seq": self.next_seq,
            "ts": int(time.time() * 1000),
            "type": ev_type,
            "player": (
                {"uuid": player.uuid, "name": player.name, "gm": player.gm, "op": player.op}
                if player
                else None
            ),
            "dim": "minecraft:overworld",
            "data": data,
        }
        self.next_seq += 1
        self.outbox.append(item)  # "disk" append before send
        self.game_time += 20

    def join(self, uuid_: str, name: str = "Steve") -> FakePlayer:
        p = self.player(uuid_, name)
        p.online = True
        self._emit("player_join", p, {"first_join": False})
        return p

    def leave(self, uuid_: str, session_s: int = 60) -> None:
        p = self.players[uuid_]
        self.save(uuid_)  # vanilla saves player data on logout
        p.online = False
        self._emit("player_leave", p, {"session_s": session_s})

    def pickup(self, uuid_: str, item: str, count: int, source: str = "world") -> None:
        p = self.players[uuid_]
        p.inv[item] += count
        p.stats["picked_up"][item] += count
        self._emit("item_collected", p, {"item": item, "count": count, "source": source})

    def break_block(self, uuid_: str, block: str) -> None:
        self.players[uuid_].stats["mined"][block] += 1
        self._emit("block_broken", self.players[uuid_], {"block": block})

    def event(self, uuid_: str, ev_type: str, data: dict[str, Any]) -> None:
        self._emit(ev_type, self.players[uuid_], data)

    def save(self, uuid_: str) -> None:
        p = self.players[uuid_]
        p.disk_inv = Counter(p.inv)
        p.disk_markers = dict(p.markers)
        p.disk_xp_level = p.xp_level
        if p.pending:
            self.unsent_durable |= p.pending
            p.pending = set()
        self.disk_game_time = self.game_time

    def save_all(self) -> None:
        for uuid_ in list(self.players):
            self.save(uuid_)

    def crash(self) -> None:
        """JVM dies: unsaved player state is lost; the outbox (disk) survives."""
        for p in self.players.values():
            p.inv = Counter(p.disk_inv)
            p.markers = dict(p.disk_markers)
            p.xp_level = p.disk_xp_level
            p.pending = set()
            p.online = False
        self.game_time = self.disk_game_time
        self.boot_id = str(uuid.uuid4())
        self._drop_session()

    def _drop_session(self) -> None:
        self.connected = False
        self.welcome = None
        self.to_agent.clear()

    # --- mod logic: actions and queries --------------------------------------------------

    def _apply_action(self, frame: dict[str, Any]) -> dict[str, Any]:
        key = frame["key"]
        kind = frame["kind"]
        params = frame.get("params") or {}
        result: dict[str, Any] = {"t": "action_result", "key": key}
        if kind == "message" and params.get("to") == "all":
            self.broadcasts.append(params.get("text", ""))
            return {**result, "status": "applied", "durable": True}
        p = self.players.get(frame.get("player") or "")
        if p is None or not p.online:
            return {**result, "status": "deferred", "retryable": True, "code": "player_offline"}
        if key in p.markers:
            return {
                **result,
                "status": "already_applied",
                "durable": key not in p.pending and key in p.disk_markers,
            }
        if kind == "give_items":
            wanted = Counter()
            for stack in params.get("items") or []:
                wanted[stack["item"]] += int(stack["count"])
            if slots_used(p.inv + wanted) > p.slots:
                policy = params.get("on_full", "defer")
                if policy == "defer":
                    return {
                        **result,
                        "status": "deferred",
                        "retryable": True,
                        "code": "inventory_full",
                    }
                if policy == "fail":
                    return {**result, "status": "failed", "code": "inventory_full"}
            p.inv += wanted
        elif kind == "message":
            p.messages.append(params.get("text", ""))
            return {**result, "status": "applied", "durable": True}
        elif kind == "add_xp":
            p.xp_level += int(params.get("levels") or 0)
        elif kind == "set_xp_level":
            p.xp_level = int(params.get("level") or 0)
        elif kind == "remove_items":
            for stack in params.get("items") or []:
                p.inv[stack["item"]] = max(0, p.inv[stack["item"]] - int(stack["count"]))
        elif kind == "run_command":
            root = str(params.get("command", "")).split(" ", 1)[0]
            if root in {"op", "deop", "stop", "ban", "whitelist"}:
                return {**result, "status": "failed", "code": "command_denied"}
            self.commands_run.append(params["command"])
        else:
            return {**result, "status": "failed", "code": "unknown_kind"}
        p.markers[key] = time.time()
        p.pending.add(key)
        self.actions_applied[key] += 1
        if self.force_save:
            self.save(p.uuid)
            return {**result, "status": "applied", "durable": True}
        return {**result, "status": "applied", "durable": False}

    def _answer_query(self, frame: dict[str, Any]) -> dict[str, Any]:
        params = frame.get("params") or {}
        out = {"t": "query_result", "id": frame["id"], "ok": True, "data": {}}
        if frame["kind"] == "marker_check":
            p = self.players.get(params.get("player", ""))
            keys = list(params.get("keys") or [])
            present = [k for k in keys if p and k in p.markers]
            out["data"] = {"present": present, "missing": [k for k in keys if k not in present]}
        elif frame["kind"] == "online_players":
            out["data"] = {
                "players": [
                    {"uuid": p.uuid, "name": p.name, "gm": p.gm, "dim": "minecraft:overworld"}
                    for p in self.players.values()
                    if p.online
                ]
            }
        elif frame["kind"] == "player_snapshot":
            p = self.players.get(params.get("player", ""))
            if p is None:
                return {**out, "ok": False, "error": "unknown_player"}
            out["data"] = {
                "inventory": [{"item": i, "count": n} for i, n in p.inv.items() if n > 0],
                "ender_chest": [],
                "armor": [],
                "offhand": [],
                "xp_level": p.xp_level,
                "gm": p.gm,
                "dim": "minecraft:overworld",
                "stats": {c: dict(v) for c, v in p.stats.items()},
                "advancements": [],
            }
        return out

    def on_agent_frame(self, frame: dict[str, Any]) -> None:
        self.received.append(frame)
        t = frame.get("t")
        if t == "welcome":
            self.welcome = frame
            self.connected = True
            self.subscriptions = set(frame["config"]["subscriptions"]) | set(
                protocol.ALWAYS_SUBSCRIBED
            )
            self._on_ack(int(frame["ack_seq"]))
            self._send_outbox()
            if self.unsent_durable:
                self.to_agent.append({"t": "durable", "keys": sorted(self.unsent_durable)})
                self.unsent_durable = set()
        elif t == "config":
            self.subscriptions = set(frame["config"]["subscriptions"]) | set(
                protocol.ALWAYS_SUBSCRIBED
            )
        elif t == "reject":
            self.rejected = frame.get("reason")
            self._drop_session()
        elif t == "ack":
            self._on_ack(int(frame["seq"]))
        elif t == "action":
            self.to_agent.append(self._apply_action(frame))
        elif t == "query":
            self.to_agent.append(self._answer_query(frame))
        elif t == "ping":
            self.to_agent.append({"t": "pong"})

    def _on_ack(self, seq: int) -> None:
        self.acked = max(self.acked, seq)
        self.outbox = [e for e in self.outbox if e["seq"] > self.acked]

    def _send_outbox(self) -> None:
        pending = [e for e in self.outbox if e["seq"] > self.acked]
        for start in range(0, len(pending), protocol.MAX_EVENTS_PER_FRAME):
            chunk = pending[start : start + protocol.MAX_EVENTS_PER_FRAME]
            self.to_agent.append(
                {"t": "events", "from": chunk[0]["seq"], "to": chunk[-1]["seq"], "items": chunk}
            )

    def hello(self) -> dict[str, Any]:
        return {
            "t": "hello",
            "proto": protocol.PROTO_VERSION,
            "server_id": self.server_id,
            "token": self.token,
            "boot_id": self.boot_id,
            "stream_id": self.stream_id,
            "next_seq": self.next_seq,
            "world_id": self.world_id,
            "game_time": self.game_time,
            "mod_version": "fake-1.0",
            "forge": "47.4.29",
            "mc": "1.20.1",
            "pid": 0,
            "difficulty": "normal",
            "hardcore": False,
            "catalog_hashes": {},
            "caps": list(protocol.ACTION_KINDS),
            "online": sorted(p.uuid for p in self.players.values() if p.online),
        }

    async def drive(self, coro: Any) -> Any:
        """Await ``coro`` while answering its queries (in-process transport)."""
        task = asyncio.ensure_future(coro)
        while not task.done():
            await asyncio.sleep(0.005)
            await self.flush()
        return task.result()

    def lose_unsent(self, reason: str = "queue_full") -> tuple[int, int] | None:
        """Simulate the mod dropping events it could not queue: replace them by a gap."""
        lost = [e for e in self.outbox if e["seq"] > self.acked]
        if not lost:
            return None
        self.outbox = [e for e in self.outbox if e["seq"] <= self.acked]
        span = (lost[0]["seq"], lost[-1]["seq"])
        self.to_agent.append({"t": "gap", "from": span[0], "to": span[1], "reason": reason})
        return span

    def queue_events(self) -> None:
        """Send everything unacked (what the mod's bridge thread does every tick)."""
        if self.connected:
            self._send_outbox()
            if self.unsent_durable:
                self.to_agent.append({"t": "durable", "keys": sorted(self.unsent_durable)})
                self.unsent_durable = set()

    # --- in-process transport ------------------------------------------------------------

    async def attach_inprocess(self, runtime: Any) -> dict[str, Any]:
        self._runtime = runtime
        self._session = _InProcessSession(self)
        hello = protocol.parse_frame(json.dumps(self.hello()))
        reply = await runtime.attach(self._session, hello)
        if reply.get("t") == "reject":
            self.on_agent_frame(reply)
        return reply

    async def detach_inprocess(self, reason: str = "closed") -> None:
        if self._runtime is not None and self._session is not None:
            self._session.closed_flag = True
            await self._runtime.detach(self._session, reason)
        self._drop_session()

    async def flush(self) -> int:
        """Deliver queued frames to the runtime (in-process). Returns frames delivered."""
        delivered = 0
        while self.to_agent and self.connected and self._session is not None:
            frame = self.to_agent.pop(0)
            parsed = protocol.parse_frame(json.dumps(frame))
            await self._runtime.handle_frame(self._session, parsed)
            delivered += 1
        return delivered

    async def settle(self, rounds: int = 50) -> None:
        """Pump executor + deliver frames until quiet."""
        for _ in range(rounds):
            self.queue_events() if not self.to_agent else None
            moved = await self.flush()
            sent = await self._runtime.executor.pump() if self.connected else 0
            moved += await self.flush()
            if not moved and not sent and not self.to_agent:
                # Let background join hooks run far enough to send their queries; their store
                # reads run on a worker thread, so a few bare yields are not enough on slow CI.
                for _ in range(5):
                    await asyncio.sleep(0)
                deadline = time.monotonic() + 2.0
                while not self.to_agent and self._runtime._background and time.monotonic() < deadline:
                    await asyncio.sleep(0.005)
                if not self.to_agent:
                    break

    # --- WebSocket transport -----------------------------------------------------------

    async def connect_ws(self, url: str, *, extra_headers: dict[str, str] | None = None) -> None:
        from websockets.asyncio.client import connect

        self._ws = await connect(url, additional_headers=extra_headers or None)
        await self._ws.send(json.dumps(self.hello()))
        self._reader = asyncio.create_task(self._read_ws())

    async def _read_ws(self) -> None:
        try:
            async for raw in self._ws:
                self.on_agent_frame(json.loads(raw))
                await self.pump_ws()
        except Exception:  # noqa: BLE001, S110 - a dropped socket is the test's subject
            pass
        finally:
            self._drop_session()

    async def pump_ws(self) -> None:
        while self.to_agent and self._ws is not None:
            await self._ws.send(json.dumps(self.to_agent.pop(0)))

    async def send_events_ws(self) -> None:
        self.queue_events()
        await self.pump_ws()

    async def close_ws(self) -> None:
        if self._ws is not None:
            await self._ws.close()
        if self._reader is not None:
            await asyncio.gather(self._reader, return_exceptions=True)
        self._ws = None


class _InProcessSession:
    def __init__(self, fake: FakeBridge) -> None:
        self.fake = fake
        self.session_id = str(uuid.uuid4())
        self.server_id = fake.server_id
        self.boot_id = fake.boot_id
        self.closed_flag = False

    @property
    def closed(self) -> bool:
        return self.closed_flag

    async def send(self, frame: dict[str, Any]) -> None:
        if self.closed_flag:
            raise ConnectionError("closed")
        # Round-trip through JSON like the real wire.
        self.fake.on_agent_frame(json.loads(json.dumps(frame)))

    async def close(self, code: int = 1000, reason: str = "") -> None:
        self.closed_flag = True
        self.fake._drop_session()
