"""Per-server mission runtime: evaluation hook, assignment policy, /missions, maintenance.

Missions reuse the rule machinery: progress comes from the ledger, rewards are executions
with deterministic ids (``hash(server | mission_id | player | 1)``), so a crash, a replayed
event frame or a guild editing the mission can never pay twice.
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import TYPE_CHECKING, Any

from cultagent.automation.config import MissionSettings
from cultagent.automation.executor import Transition
from cultagent.automation.rules.repo import catalog_tags

from . import repo
from .models import Mission, parse_mission

if TYPE_CHECKING:
    from cultagent.automation.runtime import ServerAutomation

logger = logging.getLogger("cultagent.automation.missions")

DAY_S = 86400.0
#: Mission sources ordered by priority when slots are scarce (guild missions are pinned).
SOURCE_PRIORITY = {"guild": 0, "local": 1, "planner": 2}


class MissionService:
    def __init__(
        self,
        runtime: ServerAutomation,
        settings: MissionSettings,
        *,
        clock: Any = None,
    ) -> None:
        self.runtime = runtime
        self.settings = settings
        self.clock = clock or runtime.clock
        self._by_type: dict[str, list[repo.CompiledMission]] = {}
        self._compiled: dict[str, repo.CompiledMission] = {}
        self._task: asyncio.Task[None] | None = None
        self._last_command: dict[str, float] = {}
        self.counters = {"completed": 0, "expired": 0, "abandoned": 0, "offers": 0}
        runtime.add_evaluator(self._evaluate)
        runtime.join_hooks.append(self.on_player_join)
        runtime.command_hooks.append(self.on_command)
        runtime.transition_hooks.append(self.on_transition)
        runtime.signal_hooks.append(self.on_signal)
        runtime.missions = self

    # --- lifecycle ---

    async def start(self) -> None:
        await self.reload()
        if self._task is None:
            self._task = asyncio.create_task(self._loop(), name=f"missions-{self.runtime.server_id}")

    async def stop(self) -> None:
        task, self._task = self._task, None
        if task is not None:
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass

    async def _loop(self) -> None:
        while True:
            await asyncio.sleep(self.settings.tick_s)
            try:
                await self.tick()
            except asyncio.CancelledError:
                raise
            except Exception:  # never let maintenance kill the runtime
                logger.exception("mission maintenance failed on %s", self.runtime.server_id)

    async def reload(self) -> None:
        def _load(conn):
            return repo.compiled_missions(conn, catalog_tags(conn))

        compiled = await self.runtime.store.read(_load)
        by_type: dict[str, list[repo.CompiledMission]] = {}
        for cm in compiled:
            for event_type in cm.event_types:
                by_type.setdefault(event_type, []).append(cm)
        self._by_type = by_type
        self._compiled = {cm.mission_id: cm for cm in compiled}
        await self.runtime.set_extra_subscriptions(sorted(by_type), owner="missions")

    # --- evaluation (writer thread, inside the ingest transaction) ---

    def _evaluate(self, conn, event, now):
        outcome = repo.evaluate_event(
            conn,
            server_id=self.runtime.server_id,
            by_type=self._by_type,
            event=event,
            now=now,
        )
        if event.type == "player_join" and event.player_uuid:
            outcome.executions.extend(
                e for e in self._assign_tx(conn, event.player_uuid, now) if e.startswith("ex_")
            )
        return outcome

    # --- mission management ---

    async def upsert(
        self,
        mission: Mission,
        *,
        state: str = "active",
        reason: str | None = None,
        assign_online: bool = True,
    ) -> dict[str, Any]:
        now = self.clock()

        def _tx(conn):
            out = repo.upsert_mission(
                conn, mission, state=state, now=now, reason=reason, tags=catalog_tags(conn)
            )
            if out.get("previous_state") == "active" and state != "active":
                out["resolved"] = repo.close_open_assignments(
                    conn, mission.mission_id, "withdrawn", now
                )
            return out

        result = await self.runtime.store.write(_tx)
        await self.reload()
        if state == "active" and assign_online:
            await self.assign_online(mission.mission_id)
        await self._notify_planner(result.get("resolved") or [])
        return result

    async def set_state(self, mission_id: str, state: str, reason: str | None = None) -> dict:
        now = self.clock()
        result = await self.runtime.store.write(
            repo.set_mission_state, mission_id, state, now, reason
        )
        await self.reload()
        if state == "active":
            await self.assign_online(mission_id)
        await self._notify_planner(result["resolved"])
        return result

    async def withdraw_player(self, mission_id: str, player_uuid: str) -> dict[str, Any]:
        now = self.clock()

        def _tx(conn):
            row = conn.execute(
                "SELECT decision_id FROM mission_assignment WHERE mission_id=? AND player_uuid=? "
                "AND state IN ('offered','active')",
                (mission_id, player_uuid),
            ).fetchone()
            if row is None:
                raise KeyError(f"no open assignment of {mission_id} for {player_uuid}")
            return repo.resolve_assignment(
                conn, mission_id, player_uuid, "withdrawn", now, decision_id=row[0]
            )

        resolved = await self.runtime.store.write(_tx)
        await self._notify_planner([resolved])
        return resolved

    async def offer_planner_mission(
        self, player_uuid: str, document: dict[str, Any], decision_id: str
    ) -> bool:
        """``PlannerService`` offer callback: store the generated mission and assign it."""
        mission = parse_mission(document)
        if mission.source != "planner":
            raise ValueError("planner offers must have source=planner")
        if await self.open_count(player_uuid) >= self.settings.max_active_per_player:
            return False
        if await self.offers_today(player_uuid) >= self.settings.max_offers_per_day:
            return False
        now = self.clock()

        def _tx(conn):
            repo.upsert_mission(conn, mission, state="active", now=now, tags=catalog_tags(conn))
            loaded = repo.load_mission(conn, mission.mission_id)
            assert loaded is not None
            compiled = repo.compile_mission(
                loaded[0], int(loaded[1]["revision"]), "active", catalog_tags(conn)
            )
            created = repo.assign(
                conn, compiled, player_uuid, now=now, state="active", decision_id=decision_id
            )
            if created:
                repo.notify(
                    conn,
                    server_id=self.runtime.server_id,
                    key=f"{mission.mission_id}:offer",
                    player_uuid=player_uuid,
                    text=f"New mission: {mission.title[:80]} - /missions for details.",
                    now=now,
                )
            return created

        created = await self.runtime.store.write(_tx)
        await self.reload()
        if created:
            self.counters["offers"] += 1
            self.runtime.executor.wake()
        return bool(created)

    async def open_count(self, player_uuid: str) -> int:
        return await self.runtime.store.read(repo.open_count, player_uuid)

    async def offers_today(self, player_uuid: str) -> int:
        return await self.runtime.store.read(
            repo.offers_since, player_uuid, self.clock() - DAY_S
        )

    async def assign(
        self, mission_id: str, player_uuid: str, *, state: str = "active"
    ) -> bool:
        compiled = self._compiled.get(mission_id)
        if compiled is None:
            raise KeyError(f"mission {mission_id} is not active")
        now = self.clock()
        created = await self.runtime.store.write(
            lambda conn: repo.assign(conn, compiled, player_uuid, now=now, state=state)
        )
        return bool(created)

    async def assign_online(self, mission_id: str) -> int:
        def _online(conn):
            return [r[0] for r in conn.execute("SELECT player_uuid FROM player WHERE online=1")]

        count = 0
        for player_uuid in await self.runtime.store.read(_online):
            count += await self._auto_assign(player_uuid, only=mission_id)
        if count:
            self.runtime.executor.wake()
        return count

    async def _auto_assign(self, player_uuid: str, *, only: str | None = None) -> int:
        now = self.clock()
        created = await self.runtime.store.write(
            lambda conn: self._assign_tx(conn, player_uuid, now, only=only)
        )
        return len(created)

    def _assign_tx(
        self, conn, player_uuid: str, now: float, *, only: str | None = None
    ) -> list[str]:
        """Assign auto/offer/opt-in/listed missions to a player, guild first, within limits.

        Runs inside a store transaction: on ``player_join`` it is called from the ingest
        evaluator, so events later in the same frame already count. Returns the ids of the
        notification executions it created.
        """
        candidates = sorted(
            (
                cm
                for cm in self._compiled.values()
                if cm.mission.source != "planner" and (only is None or cm.mission_id == only)
            ),
            key=lambda cm: (SOURCE_PRIORITY.get(cm.mission.source, 9), cm.mission_id),
        )
        if not candidates:
            return []
        limit = self.settings.max_active_per_player
        offers_limit = self.settings.max_offers_per_day
        created: list[str] = []
        for cm in candidates:
            mode = cm.mission.assignment.mode
            if mode == "players" and player_uuid not in cm.mission.assignment.players:
                continue
            exists = conn.execute(
                "SELECT 1 FROM mission_assignment WHERE mission_id=? AND player_uuid=?",
                (cm.mission_id, player_uuid),
            ).fetchone()
            if exists:
                continue
            open_n = repo.open_count(conn, player_uuid)
            # Guild missions are pinned: they may use every slot; others need a free one.
            if open_n >= limit:
                if cm.mission.source != "guild":
                    continue
                if repo.open_count(conn, player_uuid, source="guild") >= limit:
                    continue
            state = "active" if mode in ("auto", "players") else "offered"
            if state == "offered" and repo.offers_since(conn, player_uuid, now - DAY_S) >= (
                offers_limit
            ):
                continue
            if repo.assign(conn, cm, player_uuid, now=now, state=state):
                verb = "New mission" if state == "active" else "Mission offer"
                exec_id = repo.notify(
                    conn,
                    server_id=self.runtime.server_id,
                    key=f"{cm.mission_id}:assigned",
                    player_uuid=player_uuid,
                    text=f"{verb}: {cm.mission.title[:80]} - /missions for details.",
                    now=now,
                )
                created.append(exec_id or cm.mission_id)
        return created

    # --- hooks ---

    async def on_player_join(self, player_uuid: str) -> None:
        try:
            created = await self._auto_assign(player_uuid)
            if created:
                self.runtime.executor.wake()
        except Exception:
            logger.exception("mission assignment failed for %s", player_uuid)
        planner = getattr(self.runtime, "planner", None)
        if planner is not None:
            try:
                await planner.on_player_join(player_uuid)
            except Exception:
                logger.exception("planner join hook failed")

    async def on_signal(self, signal: dict[str, Any]) -> None:
        if signal.get("signal") != "mission_resolved":
            return
        self.counters[signal["state"]] = self.counters.get(signal["state"], 0) + 1
        await self._notify_planner([signal])

    async def on_transition(self, transition: Transition) -> None:
        mission_execs = [i for i in transition.completed if i.get("source") == "mission"]
        failed = [i for i in transition.failed if str(i.get("rule_id", "")).startswith(
            ("guild:", "planner:", "local:")
        )]
        deferred = list(transition.deferred)
        if not (mission_execs or failed or deferred):
            return
        now = self.clock()

        def _tx(conn):
            for item in mission_execs:
                repo.mark_reward(conn, item["exec_id"], "delivered", now)
            for item in failed:
                repo.mark_reward(conn, item["exec_id"], f"failed:{item.get('code')}", now)
            for item in deferred:
                if item.get("code") != "inventory_full":
                    continue
                row = conn.execute(
                    "SELECT source FROM execution WHERE exec_id=?", (item["exec_id"],)
                ).fetchone()
                if row is None or row[0] not in ("mission", "rule"):
                    continue
                repo.notify(
                    conn,
                    server_id=self.runtime.server_id,
                    key=f"deferred:{item['exec_id']}",
                    player_uuid=item["player_uuid"],
                    text="Reward waiting: inventory full - free a slot, delivery retries "
                    "automatically.",
                    now=now,
                )

        await self.runtime.store.write(_tx)
        self.runtime.executor.wake()

    async def _notify_planner(self, resolved: list[dict[str, Any]]) -> None:
        planner = getattr(self.runtime, "planner", None)
        for item in resolved:
            decision_id = item.get("decision_id")
            if not decision_id:
                continue
            if planner is not None:
                outcome = {"withdrawn": "abandoned"}.get(item["state"], item["state"])
                try:
                    await planner.on_assignment_resolved(decision_id, outcome)
                except Exception:
                    logger.exception("planner outcome update failed")
                    continue
            await self.runtime.store.write(
                repo.mark_planner_notified, item["mission_id"], item["player_uuid"]
            )

    async def tick(self) -> dict[str, Any]:
        """Expire assignments/missions; catch up planner outcomes lost to a crash."""
        now = self.clock()
        expired = await self.runtime.store.write(repo.expire_due, now)
        if expired:
            self.counters["expired"] += len(expired)
            await self.reload()
        pending = await self.runtime.store.read(repo.unnotified_resolutions)
        await self._notify_planner(pending)
        return {"expired": len(expired), "planner_caught_up": len(pending)}

    # --- /missions ---

    async def on_command(self, player_uuid: str, player_name: str, args: list[str]) -> None:
        now = time.monotonic()
        if now - self._last_command.get(player_uuid, -10.0) < 1.0:
            return  # 1/s per player (the mod rate-limits too)
        self._last_command[player_uuid] = now
        try:
            lines = await self.handle_command(player_uuid, args)
        except Exception:
            logger.exception("/missions failed for %s", player_uuid)
            lines = ["Missions are unavailable right now."]
        if lines:
            stamp = self.clock()
            await self.runtime.store.write(
                lambda conn: repo.reply(
                    conn,
                    server_id=self.runtime.server_id,
                    player_uuid=player_uuid,
                    lines=lines,
                    now=stamp,
                )
            )
            self.runtime.executor.wake()

    async def handle_command(self, player_uuid: str, args: list[str]) -> list[str]:
        verb = (args[0].lower() if args else "list")
        rows = await self.runtime.store.read(repo.player_assignments, player_uuid)
        if verb == "list":
            if not rows:
                return ["You have no missions right now."]
            lines = []
            for n, row in enumerate(rows, 1):
                done = sum(p["current"] for p in row["progress"])
                target = sum(p["target"] for p in row["progress"])
                tag = " (offer: /missions accept " + str(n) + ")" if row["state"] == "offered" else ""
                lines.append(f"{n}. {row['title'][:60]} {done}/{target}{_ends(row, self.clock())}{tag}")
            return lines
        if verb not in ("accept", "abandon", "info"):
            return ["Usage: /missions [list|accept <n>|abandon <n>|info <n>]"]
        try:
            index = int(args[1]) - 1
            row = rows[index]
            if index < 0:
                raise IndexError
        except (IndexError, ValueError):
            return [f"No mission #{args[1] if len(args) > 1 else '?'} — see /missions."]
        mission_id = row["mission_id"]
        if verb == "info":
            lines = [f"{row['title']}: {row['description'] or 'no description'}"[:256]]
            for p in row["progress"]:
                lines.append(f"- {p['event'].replace('_', ' ')}: {p['current']}/{p['target']}")
            return lines
        if verb == "accept":
            if row["state"] != "offered":
                return ["That mission is already active."]
            compiled = self._compiled.get(mission_id)
            if compiled is None:
                return ["That mission is no longer available."]
            stamp = self.clock()
            await self.runtime.store.write(
                lambda conn: repo.accept(conn, compiled, player_uuid, stamp)
            )
            return [f"Accepted: {row['title'][:80]}."]
        # abandon
        stamp = self.clock()
        resolved = await self.runtime.store.write(
            lambda conn: repo.resolve_assignment(
                conn, mission_id, player_uuid, "abandoned", stamp, decision_id=row["decision_id"]
            )
        )
        self.counters["abandoned"] += 1
        await self._notify_planner([resolved])
        return [f"Abandoned: {row['title'][:80]}."]

    # --- status ---

    async def status(self) -> dict[str, Any]:
        backlog = await self.runtime.store.read(repo.report_backlog)
        return {
            "active_missions": len(self._compiled),
            "counters": dict(self.counters),
            "report_backlog": backlog,
        }


def _ends(row: dict[str, Any], now: float) -> str:
    expires = row.get("expires_at")
    if not expires:
        return ""
    left = max(0.0, float(expires) - now)
    if left >= 3600:
        return f" (ends in {int(left // 3600)}h)"
    return f" (ends in {max(1, int(left // 60))}m)"
