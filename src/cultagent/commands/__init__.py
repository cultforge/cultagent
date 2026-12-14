"""Controlled command surface for CultAgent."""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

from cultagent.constants import COMMANDS
from cultagent.servers.eula import EULA_URL, EulaRequired
from cultagent.servers.manager import SetupInProgress

logger = logging.getLogger("cultagent.commands")

CommandHandler = Callable[["CommandContext"], Awaitable[dict[str, Any]]]


@dataclass
class CommandContext:
    name: str
    params: dict[str, Any] = field(default_factory=dict)
    actor_id: str | None = None
    resource_id: str | None = None
    # Injected by the app at runtime.
    app: Any = None
    # True when the caller came through the sidecar path (local RBAC enforced).
    enforce_local: bool = False


@dataclass
class CommandResult:
    ok: bool
    command: str
    data: dict[str, Any] = field(default_factory=dict)
    error: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "command": self.command,
            "data": self.data,
            "error": self.error,
        }


class CommandRegistry:
    def __init__(self) -> None:
        self._handlers: dict[str, CommandHandler] = {}

    def register(self, name: str, handler: CommandHandler) -> None:
        if name not in COMMANDS:
            logger.warning("Registering non-standard command: %s", name)
        self._handlers[name] = handler

    def list_commands(self) -> list[str]:
        return sorted(self._handlers.keys())

    async def dispatch(self, ctx: CommandContext) -> CommandResult:
        handler = self._handlers.get(ctx.name)
        if handler is None:
            return CommandResult(ok=False, command=ctx.name, error="unknown_command")
        try:
            data = await handler(ctx)
            return CommandResult(ok=True, command=ctx.name, data=data)
        except EulaRequired as exc:
            return CommandResult(
                ok=False,
                command=ctx.name,
                data={"eula_required": True, "eula_url": EULA_URL, "server_id": exc.server_id},
                error=f"eula_required: {exc}",
            )
        except SetupInProgress as exc:
            return CommandResult(
                ok=False,
                command=ctx.name,
                data={"setting_up": True, "server_id": exc.server_id, **exc.setup},
                error=f"setting_up: {exc}",
            )
        except PermissionError as exc:
            return CommandResult(ok=False, command=ctx.name, error=f"forbidden: {exc}")
        except Exception as exc:  # noqa: BLE001 — command boundary
            logger.exception("Command failed: %s", ctx.name)
            return CommandResult(ok=False, command=ctx.name, error=str(exc))


def build_default_registry() -> CommandRegistry:
    from cultagent.commands import handlers

    registry = CommandRegistry()
    handlers.register_all(registry)
    from cultagent.automation import api as automation_api

    automation_api.register(registry)
    from cultagent.automation.missions import api as missions_api

    missions_api.register(registry)
    from cultagent.automation.planner import api as planner_api

    planner_api.register(registry)
    return registry
