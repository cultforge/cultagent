"""Multi-server registry + lifecycle orchestration."""

from __future__ import annotations

import asyncio
import inspect
import json
import logging
import shutil
import time
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from cultagent.content.progress import (
    ProgressEvent,
    current_progress,
    install_progress,
    report_progress,
)
from cultagent.servers.eula import EULA_URL, EulaRequired, is_eula_accepted, write_eula
from cultagent.servers.install import (
    bootstrap_server_dir,
    download_server_jar,
    jar_present,
)
from cultagent.servers.java import JavaRuntime
from cultagent.servers.models import ServerRecord, ServerState, ServerStatus
from cultagent.servers.process import ManagedProcess

logger = logging.getLogger("cultagent.servers")


@dataclass(frozen=True)
class LifecycleEvent:
    """``kind``: started | exited | removed | updated | content_changed."""

    kind: str
    server_id: str
    data: dict[str, Any] = field(default_factory=dict)


LifecycleCallback = Callable[[LifecycleEvent], Any]
LaunchEnvProvider = Callable[[ServerRecord], Awaitable[dict[str, str] | None]]


class SetupInProgress(RuntimeError):
    """Start refused: the server is still being installed (jar, loader or build content)."""

    def __init__(self, server_id: str, setup: dict[str, Any]) -> None:
        self.server_id = server_id
        self.setup = dict(setup)
        super().__init__(
            f"{server_id} is still setting up: {setup.get('percent', 0)}% "
            f"({setup.get('stage') or 'installing'}). Start it again when setup finishes."
        )


class _SetupProgress:
    """Turns install progress events into one percent + stage for a setting-up server."""

    def __init__(self, state: dict[str, Any]) -> None:
        self.state = state
        self.files_total = 0
        self.begun: set[str] = set()

    def __call__(self, event: ProgressEvent) -> None:
        kind = event.get("type")
        if kind == "stage":
            self.state["stage"] = str(event.get("stage") or self.state["stage"])
        elif kind == "install_start":
            self.state["stage"] = "installing mods"
            self.files_total = int(event.get("total_files") or 0)
            self.begun.clear()
        elif kind in {"file_begin", "file_hash_start"}:
            self.begun.add(str(event.get("path")))
        elif kind == "deps_start":
            self.state["stage"] = "installing dependencies"
        elif kind == "file_progress":
            total, done = event.get("total"), event.get("downloaded") or 0
            frac = min(1.0, done / total) if total else 0.0
            if self.files_total:
                frac = (max(len(self.begun) - 1, 0) + frac) / self.files_total
            elif str(event.get("path") or "").endswith(".jar"):
                self.state["stage"] = f"downloading {event.get('path')}"
            self.state["percent"] = min(99, int(frac * 100))


async def _rmtree_when_free(path: Path) -> None:
    """rmtree, retried while Windows still holds a file of a JVM that just exited."""
    from cultagent.content.install import REPLACE_DELAYS, file_busy

    for delay in (*REPLACE_DELAYS, None):
        try:
            shutil.rmtree(path)
            return
        except OSError as exc:
            if not file_busy(exc):
                raise
            if delay is None:  # not PermissionError: the command layer would say 'forbidden'
                raise RuntimeError(f'files in {path.name} are still in use: {exc}') from exc
            await asyncio.sleep(delay)


def _log_task_failure(task: asyncio.Future[Any]) -> None:
    if task.cancelled():
        return
    exc = task.exception()
    if exc is not None:
        logger.error("lifecycle subscriber task failed", exc_info=exc)


class ServerManager:
    """Local multi-server registry + process lifecycle.

    Process/console patterns follow Crafty's responsibilities (Popen pipes,
    stop-command, virtual console) without importing Crafty code.
    """

    def __init__(
        self,
        servers_dir: Path,
        catalog_path: Path | None = None,
        *,
        default_java_path: str = "",
    ) -> None:
        self.servers_dir = servers_dir
        self.catalog_path = catalog_path or (servers_dir / "catalog.json")
        self.default_java_path = default_java_path
        self._processes: dict[str, ManagedProcess] = {}
        # One lock per server: installs and starts never overlap (a JVM starting on a jar
        # that is still being written or replaced fails with "file in use / busy").
        self._locks: dict[str, asyncio.Lock] = {}
        self._setup: dict[str, dict[str, Any]] = {}
        self._subscribers: list[LifecycleCallback] = []
        # Async callables contributing extra environment variables to a server launch
        # (plan §2.2 #1). Empty list => the child inherits the environment unchanged.
        self.launch_env_providers: list[LaunchEnvProvider] = []

    # --- lifecycle pub/sub (plan P0.3) ---

    def subscribe(self, callback: LifecycleCallback) -> Callable[[], None]:
        """Register ``callback(LifecycleEvent)``; returns an unsubscribe function.

        Callbacks may be plain functions or coroutine functions. They run on the event loop;
        exceptions are logged and never propagate into lifecycle operations.
        """
        self._subscribers.append(callback)

        def _unsubscribe() -> None:
            if callback in self._subscribers:
                self._subscribers.remove(callback)

        return _unsubscribe

    def emit(self, kind: str, server_id: str, **data: Any) -> None:
        event = LifecycleEvent(kind=kind, server_id=server_id, data=dict(data))
        for callback in list(self._subscribers):
            try:
                result = callback(event)
                if inspect.isawaitable(result):
                    task = asyncio.ensure_future(result)
                    task.add_done_callback(_log_task_failure)
            except Exception:  # subscriber boundary
                logger.exception("lifecycle subscriber failed for %s %s", kind, server_id)

    def _on_process_exit(self, proc: ManagedProcess, code: int | None, intentional: bool) -> None:
        self.emit(
            "exited",
            proc.record.server_id,
            reason="intentional" if intentional else "crash",
            exit_code=code,
        )

    def _lock(self, server_id: str) -> asyncio.Lock:
        return self._locks.setdefault(server_id, asyncio.Lock())

    def setup_state(self, server_id: str) -> dict[str, Any] | None:
        """``{stage, percent, started_at}`` while the server is being installed, else None."""
        state = self._setup.get(server_id)
        if state is None:
            return None
        return {k: v for k, v in state.items() if k != "task"}

    def ensure_not_setting_up(self, server_id: str) -> None:
        state = self.setup_state(server_id)
        if state is not None:
            raise SetupInProgress(server_id, state)

    @asynccontextmanager
    async def provisioning(
        self, server_id: str, stage: str = "installing"
    ) -> AsyncIterator[dict[str, Any]]:
        """Hold the server's setup lock while installing its jar, loader or content.

        Starts are refused meanwhile (:class:`SetupInProgress`); a second install waits its
        turn. Re-entrant within one task (a build install runs the platform install).
        """
        task = asyncio.current_task()
        state = self._setup.get(server_id)
        if state is not None and state.get("task") is task:
            yield state
            return
        async with self._lock(server_id):
            if self.is_process_running(server_id):
                raise RuntimeError(
                    f"{server_id} is running: stop it before installing (its jars are in use)"
                )
            state = {"task": task, "stage": stage, "percent": 0, "started_at": time.time()}
            self._setup[server_id] = state
            outer = current_progress()
            tracker = _SetupProgress(state)

            def _both(event: ProgressEvent) -> None:
                tracker(event)
                if outer is not None:
                    outer(event)

            try:
                with install_progress(_both):
                    yield state
            finally:
                self._setup.pop(server_id, None)

    def _new_proc(self, record: ServerRecord) -> ManagedProcess:
        return ManagedProcess(record, on_exit=self._on_process_exit)

    async def _launch_env(self, record: ServerRecord) -> dict[str, str]:
        extra: dict[str, str] = {}
        for provider in list(self.launch_env_providers):
            try:
                contributed = await provider(record)
            except Exception:  # a provider must never block a start
                logger.exception("launch env provider failed for %s", record.server_id)
                continue
            if contributed:
                extra.update({str(k): str(v) for k, v in contributed.items()})
        return extra

    def ensure(self) -> None:
        self.servers_dir.mkdir(parents=True, exist_ok=True)
        if not self.catalog_path.is_file():
            self._write_catalog([])

    def _read_catalog(self) -> list[ServerRecord]:
        if not self.catalog_path.is_file():
            return []
        raw = json.loads(self.catalog_path.read_text(encoding="utf-8"))
        return [ServerRecord.model_validate(item) for item in raw.get("servers", [])]

    def _write_catalog(self, servers: list[ServerRecord]) -> None:
        self.catalog_path.parent.mkdir(parents=True, exist_ok=True)
        payload = {"servers": [s.model_dump() for s in servers]}
        self.catalog_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")

    def _upsert(self, record: ServerRecord) -> None:
        servers = self._read_catalog()
        out: list[ServerRecord] = []
        replaced = False
        for existing in servers:
            if existing.server_id == record.server_id:
                out.append(record)
                replaced = True
            else:
                out.append(existing)
        if not replaced:
            out.append(record)
        self._write_catalog(out)

    def _proc(self, record: ServerRecord) -> ManagedProcess:
        existing = self._processes.get(record.server_id)
        if existing is None:
            self._processes[record.server_id] = self._new_proc(record)
            return self._processes[record.server_id]
        # Never replace a live supervisor — binding/metadata sync used to
        # construct a fresh ManagedProcess and orphan the Java PID (UI=Stopped
        # while Minecraft kept running).
        existing.record = record
        return existing

    async def list_servers(self) -> list[ServerRecord]:
        return self._read_catalog()

    def resolve_local_id(self, server_id: str) -> str | None:
        """Return the catalog id for a local or cloud server id, if installed."""
        sid = str(server_id or "").strip()
        if not sid:
            return None
        for rec in self._read_catalog():
            if rec.server_id == sid:
                return rec.server_id
            meta = rec.metadata or {}
            for key in (
                "guild_server_id",
                "personal_server_id",
                "cloud_server_id",
                "server_id",
            ):
                if str(meta.get(key) or "") == sid:
                    return rec.server_id
        return None

    async def get(self, server_id: str) -> ServerRecord | None:
        for server in self._read_catalog():
            if server.server_id == server_id:
                return server
        return None

    async def create(
        self,
        name: str,
        *,
        minecraft_version: str | None = None,
        loader: str | None = "vanilla",
        port: int = 25565,
        download_jar: bool = False,
        jvm_args: str = "-Xms1G -Xmx2G",
        server_id: str | None = None,
    ) -> ServerRecord:
        servers = self._read_catalog()
        wanted = str(server_id or "").strip()
        if wanted:
            mapped = self.resolve_local_id(wanted)
            if mapped:
                for existing in servers:
                    if existing.server_id == mapped:
                        return existing
        server_id = wanted or f"srv_{uuid.uuid4().hex[:12]}"
        path = self.servers_dir / server_id
        path.mkdir(parents=True, exist_ok=True)
        record = ServerRecord(
            server_id=server_id,
            name=name,
            path=str(path),
            minecraft_version=minecraft_version,
            loader=loader or "vanilla",
            port=port,
            jvm_args=jvm_args,
        )
        bootstrap_server_dir(record)
        if download_jar:
            if not minecraft_version:
                raise ValueError("minecraft_version required when download_jar=True")
            async with self.provisioning(server_id, "downloading the server jar"):
                await download_server_jar(
                    record, version=minecraft_version, loader=loader or "vanilla"
                )
            # Forge/NeoForge mutate execution_command on the record.
        servers.append(record)
        self._write_catalog(servers)
        self._processes[server_id] = self._new_proc(record)
        logger.info("Created server %s (%s)", name, server_id)
        return record

    async def update_record(self, record: ServerRecord) -> ServerRecord:
        self._upsert(record)
        existing = self._processes.get(record.server_id)
        if existing is not None:
            existing.record = record
        else:
            self._processes[record.server_id] = self._new_proc(record)
        self.emit("updated", record.server_id)
        return record

    async def remove(
        self,
        server_id: str,
        *,
        delete_files: bool = True,
        force_stop: bool = True,
    ) -> dict[str, Any]:
        """Unregister a local server; optionally delete its folder.

        Stops a running process first (when ``force_stop``). File delete is
        confined to directories under ``servers_dir``.
        """
        record = await self.get(server_id)
        if record is None:
            raise KeyError(f"unknown server: {server_id}")

        stopped = False
        proc = self._processes.get(server_id)
        if proc is not None and proc.is_running():
            if not force_stop:
                raise RuntimeError(f"server {server_id} is running — stop it first")
            await proc.stop()
            stopped = True

        servers = [s for s in self._read_catalog() if s.server_id != server_id]
        self._write_catalog(servers)
        self._processes.pop(server_id, None)

        path = Path(record.path)
        files_deleted = False
        if delete_files and path.exists():
            try:
                path.resolve().relative_to(self.servers_dir.resolve())
            except ValueError as exc:
                raise RuntimeError(
                    f"refusing to delete path outside servers_dir: {path}"
                ) from exc
            await _rmtree_when_free(path)
            files_deleted = True

        logger.info(
            "Removed server %s (%s) files_deleted=%s stopped=%s",
            record.name,
            server_id,
            files_deleted,
            stopped,
        )
        self.emit("removed", server_id, delete_files=bool(delete_files))
        return {
            "ok": True,
            "removed": True,
            "server_id": server_id,
            "name": record.name,
            "path": record.path,
            "stopped": stopped,
            "files_deleted": files_deleted,
            "kept_files": bool(path.exists()) if not files_deleted else False,
        }

    async def accept_eula(
        self, server_id: str, *, actor_id: str | None = None, via: str = ""
    ) -> dict[str, Any]:
        """Write eula=true and record who accepted and when. Only for an explicit user action."""
        record = await self.get(server_id)
        if record is None:
            raise KeyError(f"unknown server: {server_id}")
        write_eula(Path(record.path), accepted=True)
        accepted = {
            "accepted_by": actor_id or "local",
            "accepted_at": datetime.now(UTC).isoformat(),
            "via": via or "unknown",
            "url": EULA_URL,
        }
        record.metadata = {**(record.metadata or {}), "eula": accepted}
        await self.update_record(record)
        logger.info("EULA accepted for %s by %s via %s", server_id, accepted["accepted_by"], via)
        return {"server_id": server_id, "eula": True, **accepted}

    async def eula_state(self, server_id: str) -> dict[str, Any]:
        record = await self.get(server_id)
        if record is None:
            raise KeyError(f"unknown server: {server_id}")
        return {
            "accepted": is_eula_accepted(Path(record.path)),
            "url": EULA_URL,
            **((record.metadata or {}).get("eula") or {}),
        }

    async def install_vanilla(self, server_id: str, version: str | None = None) -> dict[str, Any]:
        return await self.install_loader(server_id, loader="vanilla", version=version)

    async def install_loader(
        self,
        server_id: str,
        *,
        loader: str = "vanilla",
        version: str | None = None,
        loader_version: str | None = None,
    ) -> dict[str, Any]:
        record = await self.get(server_id)
        if record is None:
            raise KeyError(f"unknown server: {server_id}")
        mc_version = version or record.minecraft_version
        if not mc_version:
            raise ValueError("minecraft_version required")
        async with self.provisioning(server_id, f"installing {loader} {mc_version}"):
            report_progress({"type": "stage", "stage": f"installing {loader} {mc_version}"})
            path = await download_server_jar(
                record,
                version=mc_version,
                loader=loader,
                loader_version=loader_version,
            )
            # Saved before the lock is released: a start must see the new launch command.
            record.minecraft_version = mc_version
            record.loader = loader
            self._upsert(record)
            existing = self._processes.get(server_id)
            if existing is not None:
                existing.record = record
            else:
                self._processes[server_id] = self._new_proc(record)
        self.emit("updated", server_id, loader=loader, minecraft_version=mc_version)
        return {
            "server_id": server_id,
            "jar": str(path),
            "version": mc_version,
            "loader": loader,
            "execution_command": record.execution_command,
            "metadata": record.metadata,
        }

    async def status(self, server_id: str) -> ServerStatus:
        record = await self.get(server_id)
        if record is None:
            raise KeyError(f"unknown server: {server_id}")
        status = self._proc(record).status()
        status.setup = self.setup_state(server_id)
        return status

    def running_java(self, server_id: str) -> JavaRuntime | None:
        """The Java a running server was started with."""
        proc = self._processes.get(server_id)
        return proc.java if proc is not None and proc.is_running() else None

    async def start(self, server_id: str) -> dict[str, Any]:
        self.ensure_not_setting_up(server_id)
        async with self._lock(server_id):
            return await self._start_locked(server_id)

    async def _start_locked(self, server_id: str) -> dict[str, Any]:
        record = await self.get(server_id)
        if record is None:
            raise KeyError(f"unknown server: {server_id}")
        if not jar_present(record):
            raise FileNotFoundError(
                f"missing executable {record.executable} in {record.path} — "
                "run install or place a jar"
            )
        # Never accept here: the server would otherwise write eula=false and exit at first launch.
        if not is_eula_accepted(Path(record.path)):
            raise EulaRequired(server_id)

        proc = self._proc(record)
        extra_env = await self._launch_env(record) if self.launch_env_providers else None
        status = await proc.start(
            java_path=self.default_java_path or None,
            extra_env=extra_env or None,
        )
        if status.state == ServerState.RUNNING:
            self.emit("started", server_id, pid=status.pid)
        return {
            "server_id": server_id,
            "state": status.state.value,
            "pid": status.pid,
            "exit_code": status.exit_code,
            "stub": False,
        }

    async def stop(self, server_id: str) -> dict[str, Any]:
        record = await self.get(server_id)
        if record is None:
            raise KeyError(f"unknown server: {server_id}")
        status = await self._proc(record).stop()
        return {
            "server_id": server_id,
            "state": status.state.value,
            "exit_code": status.exit_code,
            "stub": False,
        }

    async def restart(self, server_id: str) -> dict[str, Any]:
        await self.stop(server_id)
        return await self.start(server_id)

    def busy_server_ids(self) -> list[str]:
        """Servers that are running or being set up: the agent must not stop for an update."""
        running = [sid for sid in self._processes if self.is_process_running(sid)]
        return sorted(set(running) | set(self._setup))

    def is_process_running(self, server_id: str) -> bool:
        proc = self._processes.get(server_id)
        return bool(proc is not None and proc.is_running())

    def process_pid(self, server_id: str) -> int | None:
        """PID of the managed Java process, if CultAgent started it and it is alive."""
        proc = self._processes.get(server_id)
        return proc.pid if proc is not None else None

    async def console_read(self, server_id: str, *, limit: int = 200, after_seq: int = 0) -> dict[str, Any]:
        record = await self.get(server_id)
        if record is None:
            raise KeyError(f"unknown server: {server_id}")
        return self._proc(record).console.read(limit=limit, after_seq=after_seq)

    async def console_wait(
        self,
        server_id: str,
        *,
        after_seq: int = 0,
        timeout: float = 25.0,
    ) -> dict[str, Any]:
        """Block until new console lines (or timeout) — used by WebSocket streaming."""
        record = await self.get(server_id)
        if record is None:
            raise KeyError(f"unknown server: {server_id}")
        return await self._proc(record).console.wait_for_lines(
            after_seq=after_seq,
            timeout=timeout,
        )

    async def console_execute(self, server_id: str, command: str) -> dict[str, Any]:
        record = await self.get(server_id)
        if record is None:
            raise KeyError(f"unknown server: {server_id}")
        ok = await self._proc(record).send_command(command)
        if not ok:
            raise RuntimeError("server not running")
        return {"server_id": server_id, "command": command, "sent": True}

    async def stop_all(self) -> None:
        for server_id, proc in list(self._processes.items()):
            if proc.is_running():
                logger.info("Stopping server %s during shutdown", server_id)
                await proc.stop()
