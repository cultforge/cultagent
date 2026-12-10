"""Per-server automation runtime: session, ingest, executor, status (plan §4.3, §4.8)."""

from __future__ import annotations

import asyncio
import base64
import gzip
import hashlib
import json
import logging
import time
import uuid
from collections.abc import Awaitable, Callable, Sequence
from pathlib import Path
from typing import Any

from cultagent.automation import snapshots
from cultagent.automation.bridge import protocol
from cultagent.automation.bridge.session import BridgeSession
from cultagent.automation.config import AutomationSection, ServerAutomationPrefs
from cultagent.automation.executor import Executor, Transition
from cultagent.automation.ingest import Evaluator, IngestResult, ingest_events, on_hello, record_gap
from cultagent.automation.rules import repo
from cultagent.automation.rules.compile import CompiledRule
from cultagent.automation.store import AutomationStore, kv_get, kv_set

logger = logging.getLogger("cultagent.automation.runtime")

AuditFn = Callable[..., Awaitable[Any]]
FrameHook = Callable[["ServerAutomation", Any], Awaitable[None]]


class ServerAutomation:
    """Everything automation-related for one ``server_id``. Isolation unit (plan §4.7)."""

    def __init__(
        self,
        server_id: str,
        db_path: Path,
        settings: AutomationSection,
        *,
        audit: AuditFn | None = None,
        clock: Callable[[], float] = time.time,
        faults: Callable[[str], None] | None = None,
        rng: Any = None,
    ) -> None:
        self.server_id = server_id
        self.settings = settings
        self.store = AutomationStore(
            db_path, server_id=server_id, synchronous=settings.storage.synchronous
        )
        self.audit = audit
        self.clock = clock
        self.faults = faults
        self.executor = Executor(
            server_id,
            self.store,
            settings.executor,
            on_transition=self._on_transition,
            faults=faults,
            clock=clock,
            rng=rng,
        )
        self.session: BridgeSession | None = None
        self.hello: protocol.Hello | None = None
        self.bridge_state = "waiting_for_bridge"
        self.state_reason: str | None = None
        self.connected_at: float | None = None
        self.last_frame_at: float | None = None
        self.counters = {"events": 0, "duplicates": 0, "frames": 0, "gaps": 0, "rejected": 0}
        self.rollback: dict[str, Any] | None = None
        self._rules: list[CompiledRule] = []
        self._evaluators: list[Evaluator] = []
        self._extra_subscriptions: set[str] = set()
        self._queries: dict[str, asyncio.Future[dict[str, Any]]] = {}
        self._catalog_parts: dict[tuple[str, str], dict[int, str]] = {}
        self._listeners: set[asyncio.Queue[dict[str, Any]]] = set()
        self._stop = asyncio.Event()
        self._task: asyncio.Task[None] | None = None
        self.frame_hooks: list[FrameHook] = []
        self.join_hooks: list[Callable[[str], Awaitable[None]]] = []
        self.command_hooks: list[Callable[[str, str, list[str]], Awaitable[None]]] = []
        self.transition_hooks: list[Callable[[Transition], Awaitable[None]]] = []
        #: Post-commit signals from evaluators (e.g. mission resolved); not logged as alerts.
        self.signal_hooks: list[Callable[[dict[str, Any]], Awaitable[None]]] = []
        self._extra_by_owner: dict[str, set[str]] = {}
        #: Extensions attached by AutomationService (Phases 5-6) and per-server preferences.
        self.missions: Any = None
        self.planner: Any = None
        self.prefs = ServerAutomationPrefs()
        self.join_hooks.append(self._snapshot_on_join)
        self._maintenance_task: asyncio.Task[None] | None = None
        self._background: set[asyncio.Task[Any]] = set()
        self._last_prune = 0.0

    # --- lifecycle ---

    async def start(self, *, run_executor: bool = True) -> None:
        await self.store.open()
        await self.reload_rules()
        if run_executor and self._task is None:
            self._stop.clear()
            self._task = asyncio.create_task(self.executor.run(self._stop))
            self._maintenance_task = asyncio.create_task(self._maintenance_loop())

    async def stop(self) -> None:
        for extension in (self.planner, self.missions):
            if extension is not None:
                try:
                    await extension.stop()
                except Exception:
                    logger.exception("extension stop failed on %s", self.server_id)
        self._stop.set()
        self.executor.wake()
        for task in list(self._background):
            task.cancel()
        if self._background:
            await asyncio.gather(*self._background, return_exceptions=True)
        if self._maintenance_task is not None:
            self._maintenance_task.cancel()
            await asyncio.gather(self._maintenance_task, return_exceptions=True)
            self._maintenance_task = None
        if self._task is not None:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)
            self._task = None
        if self.session is not None:
            await self.session.close(1001, "agent_stopping")
            self.session = None
        self.executor.detach()
        for fut in self._queries.values():
            if not fut.done():
                fut.cancel()
        await self.store.close()

    # --- snapshots, gap reconciliation, retention (Phase 3) ---

    async def refresh_snapshot(self, player_uuid: str) -> dict[str, Any] | None:
        """Query `player_snapshot`, store it, and credit ledger shortfalls after a gap."""
        try:
            data = await self.query("player_snapshot", {"player": player_uuid})
        except (ConnectionError, RuntimeError, TimeoutError) as exc:
            logger.debug("snapshot of %s on %s skipped: %s", player_uuid, self.server_id, exc)
            return None
        result = await self.store.write(
            snapshots.stats_sync,
            player_uuid,
            data,
            self.clock(),
            subscribed=set(self.subscriptions()),
        )
        if result["credited"] and self.audit:
            await self.audit(
                operation="automation.gap_reconciled",
                resource_id=self.server_id,
                result="credited",
                extra={"player_uuid": player_uuid, "credited": result["credited"]},
            )
        return data

    def spawn(self, coro: Awaitable[Any]) -> asyncio.Task[Any]:
        """Background task owned by this runtime (cancelled on stop, errors logged)."""
        task = asyncio.ensure_future(coro)
        self._background.add(task)
        task.add_done_callback(self._background_done)
        return task

    def _background_done(self, task: asyncio.Task[Any]) -> None:
        self._background.discard(task)
        if not task.cancelled() and task.exception() is not None:
            logger.error(
                "background task failed on %s", self.server_id, exc_info=task.exception()
            )

    async def _run_join_hooks(self, player_uuid: str) -> None:
        for hook in list(self.join_hooks):
            try:
                await hook(player_uuid)
            except Exception:  # one hook must not starve the others
                logger.exception("join hook failed on %s", self.server_id)

    async def _snapshot_on_join(self, player_uuid: str) -> None:
        await self.refresh_snapshot(player_uuid)

    async def maintenance(self) -> dict[str, Any]:
        now = self.clock()
        out: dict[str, Any] = {"pruned": 0, "snapshots": 0, "gaps_reconciled": 0}
        if now - self._last_prune >= 3600:
            self._last_prune = now
            cutoff_ms = int((now - self.settings.storage.event_retention_days * 86400) * 1000)
            out["pruned"] = await self.store.write(snapshots.prune_events, cutoff_ms)
        if self.session is None:
            return out
        interval = float(self.settings.planner.snapshot_interval_s)
        open_gaps = self.counters.get("gaps", 0) and await self.store.read(
            lambda c: c.execute("SELECT COUNT(*) FROM gap WHERE reconciled=0").fetchone()[0]
        )
        stale = await self.store.read(
            snapshots.stale_online_players, now + 1 if open_gaps else now - interval
        )
        for player_uuid in stale:
            if await self.refresh_snapshot(player_uuid) is not None:
                out["snapshots"] += 1
        if open_gaps and out["snapshots"] == len(stale):
            out["gaps_reconciled"] = await self.store.write(snapshots.mark_gaps_reconciled, now)
        return out

    async def _maintenance_loop(self) -> None:
        while not self._stop.is_set():
            try:
                await asyncio.sleep(60)
                await self.maintenance()
            except asyncio.CancelledError:
                raise
            except Exception:  # maintenance must never kill the runtime
                logger.exception("automation maintenance failed on %s", self.server_id)

    def _fault(self, point: str) -> None:
        if self.faults is not None:
            self.faults(point)

    # --- rules ---

    async def reload_rules(self) -> None:
        before = self.subscriptions()
        self._rules = await self.store.read(repo.active_compiled_rules)
        await self._push_config_if_changed(before)

    async def _push_config_if_changed(self, before: list[str]) -> None:
        if self.session is None or self.subscriptions() == before:
            return
        try:
            await self.session.send(protocol.config_update(self._welcome_frame(None)))
        except ConnectionError:
            pass  # next hello carries the new config

    @property
    def rules(self) -> list[CompiledRule]:
        return list(self._rules)

    def add_evaluator(self, evaluator: Evaluator) -> None:
        self._evaluators.append(evaluator)

    async def set_extra_subscriptions(
        self, types: Sequence[str], *, owner: str = "default"
    ) -> None:
        """Event types wanted by missions/the planner on top of the rules' own (per owner)."""
        before = self.subscriptions()
        self._extra_by_owner[owner] = set(types)
        self._extra_subscriptions = set().union(*self._extra_by_owner.values())
        await self._push_config_if_changed(before)

    def subscriptions(self) -> list[str]:
        wanted = set(protocol.ALWAYS_SUBSCRIBED)
        wanted.update(r.event_type for r in self._rules)
        wanted.update(self._extra_subscriptions)
        if "item_collected" in wanted:
            wanted.add("item_dropped")  # toss tagging keeps drops out of "collected"
        return sorted(wanted)

    # --- session handling ---

    async def attach(self, session: BridgeSession, hello: protocol.Hello) -> dict[str, Any]:
        """Accept a handshake. Returns the ``welcome`` (or a ``reject``) frame."""
        current = self.session
        if current is not None and not current.closed:
            if current.boot_id == hello.boot_id:
                return protocol.reject("duplicate_session")
            await current.close(1000, "replaced_by_new_boot")
        self.executor.detach()
        result = await self.store.write(on_hello, hello, self.clock())
        self.session = session
        self.hello = hello
        self.bridge_state = "connected"
        self.state_reason = None
        self.connected_at = self.clock()
        if result.rollback is not None:
            self.rollback = result.rollback
            self.state_reason = "world_rollback_detected"
            if self.audit:
                await self.audit(
                    operation="automation.world_rollback",
                    resource_id=self.server_id,
                    result="detected",
                    extra=result.rollback,
                )
        welcome = self._welcome_frame(result, session_id=session.session_id)
        await session.send(welcome)
        await self.executor.attach(session.send)
        self._publish({"type": "bridge", "state": "connected", "boot_id": hello.boot_id})
        return welcome

    def _welcome_frame(self, result: Any, session_id: str = "") -> dict[str, Any]:
        exe = self.settings.executor
        return protocol.welcome(
            session=session_id,
            ack_seq=result.ack_seq if result is not None else -1,
            subscriptions=self.subscriptions(),
            command_allowlist=self.settings.commands.allowlist,
            command_permission_level=self.settings.commands.permission_level,
            force_player_save=exe.force_player_save_on_reward,
            snapshot_interval_s=self.settings.planner.snapshot_interval_s,
            need_items=bool(result.need_items) if result is not None else False,
            need_recipes=bool(result.need_recipes) if result is not None else False,
        )

    async def detach(self, session: BridgeSession, reason: str) -> None:
        if self.session is not session:
            return
        self.session = None
        self.executor.detach()
        self.bridge_state = "waiting_for_bridge"
        self.state_reason = reason
        for fut in self._queries.values():
            if not fut.done():
                fut.set_exception(ConnectionError("bridge disconnected"))
        self._queries.clear()
        self._publish({"type": "bridge", "state": "disconnected", "reason": reason})

    async def handle_frame(self, session: BridgeSession, frame: Any) -> None:
        if session is not self.session:
            return  # stale session (replaced)
        self.counters["frames"] += 1
        self.last_frame_at = self.clock()
        if isinstance(frame, protocol.EventsFrame):
            await self._on_events(session, frame)
        elif isinstance(frame, protocol.ActionResult):
            await self.executor.handle_result(frame)
        elif isinstance(frame, protocol.Durable):
            await self.executor.handle_durable(frame.keys)
        elif isinstance(frame, protocol.Gap):
            await self._on_gap(session, frame)
        elif isinstance(frame, protocol.QueryResult):
            fut = self._queries.pop(frame.id, None)
            if fut is not None and not fut.done():
                if frame.ok:
                    fut.set_result(frame.data)
                else:
                    reason = frame.error or str(frame.data.get("error") or "query_failed")
                    fut.set_exception(RuntimeError(reason[:200]))
        elif isinstance(frame, protocol.CatalogChunk):
            await self._on_catalog_chunk(frame)
        elif isinstance(frame, protocol.Ping):
            await session.send({"t": "pong"})
        elif isinstance(frame, protocol.ServerStopping):
            self.bridge_state = "stopping"
            self._publish({"type": "bridge", "state": "stopping"})
        for hook in list(self.frame_hooks):
            await hook(self, frame)

    async def _on_events(self, session: BridgeSession, frame: protocol.EventsFrame) -> None:
        assert self.hello is not None
        result: IngestResult = await self.store.write(
            ingest_events,
            server_id=self.server_id,
            stream_id=self.hello.stream_id,
            frame=frame,
            rules=self._rules,
            now=self.clock(),
            evaluators=list(self._evaluators),
        )
        self._fault("after_ingest_commit")
        if result.rejected:
            self.counters["rejected"] += 1
            logger.warning(
                "bridge %s: events frame %s..%s not ingested (%s); cursor at %s",
                self.server_id,
                frame.from_,
                frame.to,
                result.rejected,
                result.ack_seq,
            )
        self.counters["events"] += result.accepted
        self.counters["duplicates"] += result.duplicates
        await session.send(protocol.ack(result.ack_seq))
        self._fault("after_ack")
        for alert in result.alerts:
            if alert.get("signal"):
                for signal_hook in list(self.signal_hooks):
                    await signal_hook(alert)
            else:
                await self._alert(alert)
        for player_uuid in result.joined:
            await self.executor.player_joined(player_uuid)
            # Join hooks may query the mod (snapshots, planner). Never await a query while
            # handling a frame: the answer arrives on this same connection.
            self.spawn(self._run_join_hooks(player_uuid))
        for player_uuid, name, args in result.commands:
            for hook in list(self.command_hooks):
                await hook(player_uuid, name, args)
        if result.executions:
            self.executor.wake()
            self._publish({"type": "executions", "created": result.executions})
        if result.accepted:
            self._publish(
                {"type": "events", "count": result.accepted, "ack_seq": result.ack_seq}
            )

    async def _on_gap(self, session: BridgeSession, gap: protocol.Gap) -> None:
        assert self.hello is not None
        ack_seq = await self.store.write(record_gap, self.hello.stream_id, gap, self.clock())
        self.counters["gaps"] += 1
        self.state_reason = f"event_gap:{gap.reason}"
        await session.send(protocol.ack(ack_seq))

    async def _on_catalog_chunk(self, chunk: protocol.CatalogChunk) -> None:
        key = (chunk.kind, chunk.hash)
        parts = self._catalog_parts.setdefault(key, {})
        parts[chunk.i] = chunk.gz_b64
        if len(parts) < chunk.n:
            return
        self._catalog_parts.pop(key, None)
        try:
            blob = gzip.decompress(base64.b64decode("".join(parts[i] for i in range(chunk.n))))
            if hashlib.sha256(blob).hexdigest() != chunk.hash:
                raise ValueError("catalog hash mismatch")
            rows = json.loads(blob)
            if not isinstance(rows, list) or len(rows) > 200_000:
                raise ValueError("catalog payload malformed")
        except Exception as exc:  # noqa: BLE001
            logger.warning("bridge %s: catalog %s rejected: %s", self.server_id, chunk.kind, exc)
            return
        changes = await self.store.write(
            store_catalog, chunk.kind, chunk.hash, rows, self.clock()
        )
        await self.reload_rules()
        if changes and self.audit:
            await self.audit(
                operation="automation.rules.revalidated",
                resource_id=self.server_id,
                result="ok",
                extra={"changes": changes[:20]},
            )

    async def _alert(self, alert: dict[str, Any]) -> None:
        logger.warning("automation alert on %s: %s", self.server_id, alert)
        if alert.get("operation") == "automation.rule.circuit_breaker":
            await self.reload_rules()
        if self.audit:
            await self.audit(
                operation=str(alert.get("operation") or "automation.alert"),
                resource_id=self.server_id,
                result="alert",
                extra={k: v for k, v in alert.items() if k != "operation"},
            )

    async def _on_transition(self, transition: Transition) -> None:
        for item in transition.completed:
            if "run_command" in item.get("kinds", []) and self.audit:
                await self.audit(
                    operation="automation.run_command",
                    actor_id=f"automation:{item['rule_id']}@r{item['revision']}",
                    resource_id=self.server_id,
                    result="completed",
                    extra={
                        "exec_id": item["exec_id"],
                        "player_uuid": item["player_uuid"],
                        "commands": [
                            p.get("command")
                            for k, p in zip(item["kinds"], item["params"])
                            if k == "run_command"
                        ],
                    },
                )
        for hook in list(self.transition_hooks):
            await hook(transition)
        self._publish(
            {
                "type": "execution_update",
                "completed": [c["exec_id"] for c in transition.completed],
                "failed": [f["exec_id"] for f in transition.failed],
                "deferred": [d["exec_id"] for d in transition.deferred],
            }
        )

    # --- queries ---

    async def query(
        self, kind: str, params: dict[str, Any], *, timeout: float = 10.0
    ) -> dict[str, Any]:
        session = self.session
        if session is None or session.closed:
            raise ConnectionError("waiting_for_bridge")
        qid = uuid.uuid4().hex[:16]
        fut: asyncio.Future[dict[str, Any]] = asyncio.get_running_loop().create_future()
        self._queries[qid] = fut
        await session.send(protocol.query(qid, kind, params))
        try:
            return await asyncio.wait_for(fut, timeout=timeout)
        finally:
            self._queries.pop(qid, None)

    # --- panel live feed ---

    def subscribe_feed(self) -> asyncio.Queue[dict[str, Any]]:
        queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=256)
        self._listeners.add(queue)
        return queue

    def unsubscribe_feed(self, queue: asyncio.Queue[dict[str, Any]]) -> None:
        self._listeners.discard(queue)

    def _publish(self, message: dict[str, Any]) -> None:
        message = {"server_id": self.server_id, "ts": self.clock(), **message}
        for queue in list(self._listeners):
            try:
                queue.put_nowait(message)
            except asyncio.QueueFull:
                pass  # slow consumer: drop (panel re-syncs via REST)

    # --- status ---

    async def status(self) -> dict[str, Any]:
        counts = await self.store.read(_status_counts)
        hello = self.hello
        return {
            "server_id": self.server_id,
            "bridge": {
                "state": self.bridge_state,
                "reason": self.state_reason,
                "connected_at": self.connected_at,
                "last_frame_at": self.last_frame_at,
                "mod_version": hello.mod_version if hello else None,
                "boot_id": hello.boot_id if hello else None,
                "world_id": hello.world_id if hello else None,
                "subscriptions": self.subscriptions(),
                "inflight_actions": self.executor.inflight,
            },
            "counters": dict(self.counters),
            "rollback": self.rollback,
            "missions": await self.missions.status() if self.missions is not None else None,
            **counts,
        }


def _status_counts(conn: Any) -> dict[str, Any]:
    executions = {
        row[0]: int(row[1])
        for row in conn.execute("SELECT state, COUNT(*) FROM execution GROUP BY state")
    }
    rules = {
        row[0]: int(row[1])
        for row in conn.execute("SELECT state, COUNT(*) FROM rule WHERE kind='rule' GROUP BY state")
    }
    gaps = conn.execute("SELECT COUNT(*) FROM gap WHERE reconciled=0").fetchone()[0]
    players = conn.execute("SELECT COUNT(*), SUM(online) FROM player").fetchone()
    return {
        "executions": executions,
        "rules": rules,
        "open_gaps": int(gaps),
        "players": {"known": int(players[0] or 0), "online": int(players[1] or 0)},
        "catalog_hashes": kv_get(conn, "catalog_hashes", {}),
    }


def store_catalog(
    conn: Any, kind: str, digest: str, rows: list[dict[str, Any]], now: float
) -> list[dict[str, Any]]:
    hashes = kv_get(conn, "catalog_hashes", {})
    if kind == "items":
        conn.execute("DELETE FROM catalog_item")
        for row in rows:
            item_id = str(row.get("id") or "")
            if not protocol_registry_ok(item_id):
                continue
            conn.execute(
                "INSERT OR REPLACE INTO catalog_item(item_id, rarity, max_stack, tags_json, "
                "modset_hash) VALUES(?,?,?,?,?)",
                (
                    item_id,
                    str(row.get("rarity") or "common")[:16],
                    int(row.get("max_stack") or 64),
                    json.dumps([str(t)[:256] for t in (row.get("tags") or [])][:64]),
                    digest,
                ),
            )
    else:
        conn.execute("DELETE FROM catalog_recipe")
        for row in rows:
            recipe_id = str(row.get("id") or "")
            output = str(row.get("out") or "")
            if not protocol_registry_ok(recipe_id) or not protocol_registry_ok(output):
                continue
            conn.execute(
                "INSERT OR REPLACE INTO catalog_recipe(recipe_id, type, output, count, "
                "inputs_json, modset_hash) VALUES(?,?,?,?,?,?)",
                (
                    recipe_id,
                    str(row.get("type") or "")[:128],
                    output,
                    max(1, int(row.get("count") or 1)),
                    json.dumps(row.get("in") or [])[:20000],
                    digest,
                ),
            )
    hashes[kind] = digest
    kv_set(conn, "catalog_hashes", hashes)
    return repo.revalidate_rules(conn, now) if kind == "items" else []


def protocol_registry_ok(value: str) -> bool:
    import re

    return bool(re.match(protocol.REGISTRY_ID_RE, value)) and len(value) <= 256
