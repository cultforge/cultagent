"""Automatic self-update: check the feed, stage a verified binary, swap it when no server runs."""

from __future__ import annotations

import asyncio
import logging
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from cultagent import __version__, updates

logger = logging.getLogger("cultagent.updates")

STARTUP_DELAY_SECONDS = 30.0
BUSY_RETRY_SECONDS = 300.0


class AutoUpdater:
    """Owns the update state shown in the panel and reported in status."""

    def __init__(self, app: Any) -> None:
        self.app = app
        self.state: dict[str, Any] = {"state": "idle", "current": __version__, "latest": None, "message": ""}
        self.swapped = False

    def _set(self, state: str, message: str = "", **extra: Any) -> dict[str, Any]:
        extra.setdefault("waiting_for", [])
        self.state.update(state=state, message=message, updated_at=time.time(), **extra)
        if message:
            logger.info("Self-update: %s", message)
        return dict(self.state)

    def status(self) -> dict[str, Any]:
        cfg = self.app.config.updates
        return {**self.state, "auto": cfg.auto_update, "check_interval_hours": cfg.check_interval_hours}

    def _busy(self) -> list[str]:
        return self.app.servers.busy_server_ids()

    async def _names(self, server_ids: list[str]) -> list[str]:
        """Display names of the servers the update waits for (ids when a name is unknown)."""
        get = getattr(self.app.servers, "get", None)
        names = []
        for sid in server_ids:
            try:
                rec = await get(sid) if get is not None else None
            except Exception:  # noqa: BLE001 - a name is cosmetic
                rec = None
            names.append(str(getattr(rec, "name", "") or sid))
        return names

    def cloud_state(self) -> dict[str, Any]:
        """The heartbeat's ``update`` object: the API stores it for the launcher's node card."""
        state = self.state
        latest = state.get("latest")
        checked = state.get("checked_at")
        return {
            "state": state.get("state"),
            "current_version": __version__,
            "available_version": latest if latest and latest != __version__ else None,
            "waiting_for": list(state.get("waiting_for") or []),
            "last_error": state.get("message") if state.get("state") == "failed" else None,
            "checked_at": datetime.fromtimestamp(checked, UTC).isoformat() if checked else None,
        }

    async def run(self) -> None:
        """Background loop: once shortly after start, then every ``check_interval_hours``."""
        cfg = self.app.config.updates
        if not cfg.auto_update:
            self._set("off", "automatic updates are off (updates.auto_update in config.yaml)")
            return
        if not updates.is_frozen_binary():
            self._set("source", "running from source: self-update only applies to built binaries")
            return
        await asyncio.sleep(STARTUP_DELAY_SECONDS)
        while self.app._running:
            result = await self.run_once()
            delay = BUSY_RETRY_SECONDS if result["state"] == "pending" else cfg.check_interval_hours * 3600
            await asyncio.sleep(max(60.0, delay))

    async def run_once(self, *, restart: bool = True) -> dict[str, Any]:
        """Check, stage and (when no server is running) swap; then ask the app to restart."""
        try:
            return await self._run_once(restart=restart)
        except Exception as exc:  # a failed check or download is reported, never fatal
            logger.exception("Self-update failed")
            return self._set("failed", str(exc))

    async def _run_once(self, *, restart: bool) -> dict[str, Any]:
        if not updates.is_frozen_binary():
            return self._set("source", "running from source: self-update only applies to built binaries")
        if not self.swapped:
            self._set("checking")
            check = await updates.check_for_update()
            self.state["checked_at"] = time.time()
            if not check.get("checked"):
                return self._set("failed", str(check.get("notes") or "update check failed"))
            latest = str(check.get("latest") or "")
            self.state["latest"] = latest or None
            if not check.get("update_available"):
                return self._set("up_to_date", f"{__version__} is the latest")
            suffix = updates.current_executable().suffix
            staged = Path(self.app.paths.root) / "updates" / f"cf-agent-{latest}{suffix}"
            self._set("downloading", f"downloading {latest}")
            await updates.download_verified(check, staged)
            busy = self._busy()
            if busy:
                return self._set(
                    "pending",
                    f"update pending: waiting for {', '.join(busy)} to stop",
                    waiting_for=await self._names(busy),
                )
            self._set("applying", f"installing {latest}")
            result = await asyncio.to_thread(
                updates.swap_binary, updates.current_executable(), staged, latest
            )
            if not result.get("ok"):
                return self._set("failed", str(result.get("error")))
            self.swapped = True
        if not restart:
            return self._set("installed", f"{self.state['latest']} installed; restart cf-agent to use it")
        # A server may have started while the binary was swapped: never stop it for an update.
        busy = self._busy()
        if busy:
            return self._set(
                "pending",
                f"update pending: waiting for {', '.join(busy)} to stop",
                waiting_for=await self._names(busy),
            )
        self.app.request_restart()
        return self._set("restarting", f"restarting into {self.state['latest']}")
