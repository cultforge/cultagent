"""AutomationService: wiring, per-server runtimes, lifecycle integration (plan §4.3, §4.8)."""

from __future__ import annotations

import asyncio
import logging
import shutil
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any

from cultagent.automation.bridge import jar as bridge_jar
from cultagent.automation.bridge.endpoint import (
    ENV_ENDPOINT_FILE,
    ENV_SERVER_ID,
    issue_token,
    remove_endpoint_file,
    write_endpoint_file,
)
from cultagent.automation.bridge.listener import BridgeListener
from cultagent.automation.config import AutomationSection, eligibility, server_prefs
from cultagent.automation.cultstore import CultStoreSync
from cultagent.automation.missions.guild import CAPABILITIES as GUILD_CAPABILITIES
from cultagent.automation.missions.guild import GuildMissionSync
from cultagent.automation.missions.service import MissionService
from cultagent.automation.runtime import ServerAutomation

if TYPE_CHECKING:
    from cultagent.servers.manager import LifecycleEvent
    from cultagent.servers.models import ServerRecord

logger = logging.getLogger("cultagent.automation")


class AutomationService:
    """Agent-wide automation: one bridge listener, one runtime (and DB) per server."""

    def __init__(
        self,
        settings: AutomationSection,
        data_dir: Path,
        *,
        servers: Any,
        audit: Any = None,
        jar_dir: Path | None = None,
        app: Any = None,
    ) -> None:
        self.settings = settings
        self.root = Path(data_dir) / "automation"
        self.servers = servers
        self.audit = audit
        self.jar_dir = jar_dir
        self.runtimes: dict[str, ServerAutomation] = {}
        self._tokens: dict[str, str] = {}
        self._status: dict[str, dict[str, Any]] = {}
        self._grace_tasks: dict[str, asyncio.Task[None]] = {}
        self.listener = BridgeListener(
            settings.bridge,
            resolve_runtime=self.runtimes.get,
            token_for=self._tokens.get,
            pid_for=self._pid_for,
            audit=self._audit,
        )
        self.app = app
        self.guild: GuildMissionSync | None = None
        self.cultstore: CultStoreSync | None = None
        self._guild_task: asyncio.Task[None] | None = None
        self._unsubscribe: Any = None
        self._started = False

    # --- helpers ---

    async def _audit(self, **kwargs: Any) -> None:
        if self.audit is not None:
            await self.audit.record(**kwargs)

    def _pid_for(self, server_id: str) -> int | None:
        getter = getattr(self.servers, "process_pid", None)
        return getter(server_id) if callable(getter) else None

    def server_dir(self, server_id: str) -> Path:
        return self.root / server_id

    def endpoint_path(self, server_id: str) -> Path:
        return self.server_dir(server_id) / "bridge-endpoint.json"

    # --- lifecycle ---

    async def start(self) -> None:
        if self._started:
            return
        self._started = True
        if not self.settings.enabled:
            logger.info("Automation disabled in config (automation.enabled=false)")
            return
        self.root.mkdir(parents=True, exist_ok=True)
        await self.listener.start()
        self.servers.launch_env_providers.append(self.launch_env)
        self._unsubscribe = self.servers.subscribe(self.on_lifecycle)
        self.guild = GuildMissionSync(
            self.settings,
            state_file=self.root / "guild_missions.json",
            runtimes=self.runtimes,
            servers=self.servers,
            app=self.app,
            audit=self._audit,
        )
        if self.app is not None:
            self.cultstore = CultStoreSync(app=self.app, servers=self.servers, runtimes=self.runtimes)
            self._guild_task = asyncio.create_task(self._guild_loop(), name="guild-missions")
        for record in await self.servers.list_servers():
            ok, _reason = eligibility(record)
            if ok:
                await self.ensure_runtime(record.server_id)
                # Re-publish an endpoint so a server still running from before a CultAgent
                # restart (orphan, plan §2.3 S7) can reconnect: the mod re-reads the file.
                if not self.servers.is_process_running(record.server_id):
                    await self._write_endpoint(record.server_id)

    async def _attach_extensions(self, runtime: ServerAutomation) -> None:
        """Missions and the planner (Phases 5-6) hook into every runtime."""
        record = await self.servers.get(runtime.server_id)
        runtime.prefs = server_prefs(getattr(record, "metadata", None))
        missions = MissionService(runtime, self.settings.missions)
        try:
            from cultagent.automation.planner.service import PlannerService

            runtime.planner = PlannerService(
                runtime,
                self.settings.planner,
                offer=missions.offer_planner_mission,
                active_count=missions.open_count,
            )
        except Exception:
            logger.exception("planner unavailable for %s", runtime.server_id)
            runtime.planner = None
        await missions.start()
        if runtime.planner is not None:
            try:
                await runtime.planner.start()
            except Exception:
                logger.exception("planner failed to start for %s", runtime.server_id)

    async def _guild_loop(self) -> None:
        while True:
            try:
                if self.guild is not None:
                    await self.guild.tick()
            except asyncio.CancelledError:
                raise
            except Exception:  # never let the sync loop die
                logger.exception("guild mission sync failed")
            try:
                if self.cultstore is not None:
                    await self.cultstore.tick()
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("CultStore limit sync failed")
            await asyncio.sleep(60)

    def capabilities(self) -> list[str]:
        return list(GUILD_CAPABILITIES) if self.settings.enabled else []

    async def stop(self) -> None:
        if self._unsubscribe:
            self._unsubscribe()
            self._unsubscribe = None
        if self.launch_env in getattr(self.servers, "launch_env_providers", []):
            self.servers.launch_env_providers.remove(self.launch_env)
        for task in self._grace_tasks.values():
            task.cancel()
        self._grace_tasks.clear()
        if self._guild_task is not None:
            self._guild_task.cancel()
            await asyncio.gather(self._guild_task, return_exceptions=True)
            self._guild_task = None
        for runtime in list(self.runtimes.values()):
            await runtime.stop()
        self.runtimes.clear()
        await self.listener.stop()
        self._started = False

    async def ensure_runtime(self, server_id: str) -> ServerAutomation:
        runtime = self.runtimes.get(server_id)
        if runtime is not None:
            return runtime
        runtime = ServerAutomation(
            server_id,
            self.server_dir(server_id) / "automation.db",
            self.settings,
            audit=self._audit,
        )
        await runtime.start()
        self.runtimes[server_id] = runtime
        await self._attach_extensions(runtime)
        return runtime

    async def _write_endpoint(self, server_id: str) -> Path:
        token = issue_token()
        self._tokens[server_id] = token
        path = self.endpoint_path(server_id)
        port = self.listener.port or 0
        await asyncio.to_thread(
            write_endpoint_file,
            path,
            host=self.listener.host,
            port=port,
            token=token,
            server_id=server_id,
        )
        return path

    async def launch_env(self, record: ServerRecord) -> dict[str, str] | None:
        """``ServerManager.launch_env_providers`` hook: install jar, rotate token, set env."""
        ok, reason = eligibility(record)
        if not ok:
            self._status[record.server_id] = {"state": "disabled", "reason": reason}
            if self.settings.enabled and record.server_id in self.runtimes:
                remove_endpoint_file(self.endpoint_path(record.server_id))
            removed = await asyncio.to_thread(bridge_jar.remove_bridge_jar, Path(record.path))
            if removed:
                logger.info("Removed bridge jar from %s (automation off)", record.server_id)
            return None
        if not self.settings.enabled:
            return None
        try:
            installed = await asyncio.to_thread(
                bridge_jar.install_bridge_jar, Path(record.path), directory=self.jar_dir
            )
        except bridge_jar.BridgeJarError as exc:
            self._status[record.server_id] = {"state": "unsupported", "reason": exc.code}
            logger.error("Bridge jar unavailable for %s: %s", record.server_id, exc)
            return None
        runtime = await self.ensure_runtime(record.server_id)
        path = await self._write_endpoint(record.server_id)
        runtime.bridge_state = "waiting_for_bridge"
        runtime.state_reason = None
        self._status[record.server_id] = {"state": "starting", "jar": installed}
        self._arm_grace(record.server_id)
        return {ENV_ENDPOINT_FILE: str(path), ENV_SERVER_ID: record.server_id}

    def _arm_grace(self, server_id: str) -> None:
        old = self._grace_tasks.pop(server_id, None)
        if old is not None:
            old.cancel()

        async def _grace() -> None:
            await asyncio.sleep(self.settings.bridge.connect_grace_s)
            runtime = self.runtimes.get(server_id)
            if (
                runtime is not None
                and runtime.session is None
                and self.servers.is_process_running(server_id)
            ):
                runtime.bridge_state = "degraded"
                runtime.state_reason = "bridge_not_connected"
                logger.warning(
                    "Bridge for %s did not connect within %ss",
                    server_id,
                    self.settings.bridge.connect_grace_s,
                )

        self._grace_tasks[server_id] = asyncio.create_task(_grace())

    async def on_lifecycle(self, event: LifecycleEvent) -> None:
        runtime = self.runtimes.get(event.server_id)
        if event.kind == "exited" and runtime is not None:
            if runtime.session is None:
                runtime.bridge_state = "stopped"
            runtime.state_reason = f"server_{event.data.get('reason', 'exited')}"
        elif event.kind == "removed":
            await self.remove_server(event.server_id, delete=bool(event.data.get("delete_files")))
        elif event.kind == "updated":
            record = await self.servers.get(event.server_id)
            if record is not None and runtime is not None:
                runtime.prefs = server_prefs(record.metadata)
                if not eligibility(record)[0]:
                    runtime.bridge_state = "disabled"

    async def remove_server(self, server_id: str, *, delete: bool) -> dict[str, Any]:
        runtime = self.runtimes.pop(server_id, None)
        self._tokens.pop(server_id, None)
        task = self._grace_tasks.pop(server_id, None)
        if task is not None:
            task.cancel()
        if runtime is not None:
            await runtime.stop()
        directory = self.server_dir(server_id)
        outcome: dict[str, Any] = {"server_id": server_id, "deleted": False, "archived": None}
        if directory.exists():
            if delete:
                await asyncio.to_thread(shutil.rmtree, directory, True)
                outcome["deleted"] = True
            else:
                archive = self.root / "_archive" / f"{server_id}-{int(time.time())}"
                archive.parent.mkdir(parents=True, exist_ok=True)
                remove_endpoint_file(self.endpoint_path(server_id))
                await asyncio.to_thread(shutil.move, str(directory), str(archive))
                outcome["archived"] = str(archive)
        await self._audit(
            operation="automation.server_removed",
            resource_id=server_id,
            result="deleted" if delete else "archived",
        )
        return outcome

    # --- status ---

    async def status(self, server_id: str) -> dict[str, Any]:
        record = await self.servers.get(server_id)
        if record is None:
            raise KeyError(f"unknown server: {server_id}")
        ok, reason = eligibility(record)
        prefs = server_prefs(record.metadata)
        base: dict[str, Any] = {
            "server_id": server_id,
            "agent_enabled": self.settings.enabled,
            "eligible": ok,
            "eligibility": reason,
            "prefs": prefs.model_dump(),
            "listener": {"host": self.listener.host, "port": self.listener.port},
        }
        try:
            _jar, manifest = bridge_jar.bundled_jar(self.jar_dir)
            base["bridge_jar"] = {"version": manifest.version, "sha256": manifest.sha256}
        except bridge_jar.BridgeJarError as exc:
            base["bridge_jar"] = {"error": exc.code}
        base.update(self._status.get(server_id, {}))
        runtime = self.runtimes.get(server_id)
        if runtime is not None:
            base.update(await runtime.status())
            base["state"] = runtime.bridge_state
        else:
            base.setdefault("state", "disabled" if not ok else "idle")
        if runtime is not None and runtime.planner is not None:
            try:
                base["planner"] = runtime.planner.status()
            except Exception as exc:  # noqa: BLE001
                base["planner"] = {"error": str(exc)[:200]}
        if self.guild is not None:
            base["guild_missions"] = self.guild.status()
        return base

    async def require_runtime(self, server_id: str) -> ServerAutomation:
        runtime = self.runtimes.get(server_id)
        if runtime is not None:
            return runtime
        record = await self.servers.get(server_id)
        if record is None:
            raise KeyError(f"unknown server: {server_id}")
        if not self.settings.enabled:
            raise RuntimeError("automation disabled (automation.enabled=false)")
        ok, reason = eligibility(record)
        if not ok:
            raise RuntimeError(f"automation not enabled for {server_id}: {reason}")
        return await self.ensure_runtime(server_id)
