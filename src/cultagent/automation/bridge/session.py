"""Bridge sessions: one per connected mod (plan §4.2 "one active session per server_id")."""

from __future__ import annotations

import json
import logging
import uuid
from typing import Any, Protocol

logger = logging.getLogger("cultagent.automation.session")


class BridgeSession(Protocol):
    session_id: str
    server_id: str
    boot_id: str

    @property
    def closed(self) -> bool: ...

    async def send(self, frame: dict[str, Any]) -> None: ...

    async def close(self, code: int = 1000, reason: str = "") -> None: ...


class WebSocketSession:
    """Session over a ``websockets`` server connection."""

    def __init__(self, ws: Any, *, server_id: str, boot_id: str, peer: str = "") -> None:
        self.ws = ws
        self.server_id = server_id
        self.boot_id = boot_id
        self.peer = peer
        self.session_id = str(uuid.uuid4())
        self._closed = False

    @property
    def closed(self) -> bool:
        return self._closed

    def mark_closed(self) -> None:
        self._closed = True

    async def send(self, frame: dict[str, Any]) -> None:
        if self._closed:
            raise ConnectionError("bridge session closed")
        try:
            await self.ws.send(json.dumps(frame, separators=(",", ":")))
        except Exception as exc:
            self._closed = True
            raise ConnectionError("bridge session closed") from exc

    async def close(self, code: int = 1000, reason: str = "") -> None:
        self._closed = True
        try:
            await self.ws.close(code=code, reason=reason[:120])
        except Exception:
            logger.debug("bridge close failed", exc_info=True)
