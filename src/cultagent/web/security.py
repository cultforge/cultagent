"""Local API hardening (plan §2.3 S1/S2).

The panel API listens on loopback only, but any web page open in a browser on the same
machine can still reach ``127.0.0.1``. This ASGI middleware closes the cross-site and
DNS-rebinding paths:

* ``Host`` must name the loopback listener (``127.0.0.1:<port>``, ``localhost:<port>`` or
  ``[::1]:<port>``). A rebinding attack arrives with the attacker's host name and is refused.
* ``Origin``, when present, must be the same loopback origin. Browsers always send ``Origin``
  on cross-origin POSTs and WebSocket handshakes, so cross-site requests are refused.
* Mutating HTTP requests (``POST``/``PUT``/``PATCH``/``DELETE``) must declare
  ``Content-Type: application/json``. That turns every cross-site write into a CORS
  pre-flighted request, which this API never approves.

Non-browser clients (CLI, sidecars, curl) send no ``Origin`` and are unaffected as long as
they send JSON with a loopback ``Host`` header.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Awaitable, Callable, Iterable
from typing import Any

logger = logging.getLogger("cultagent.web.security")

Scope = dict[str, Any]
Receive = Callable[[], Awaitable[dict[str, Any]]]
Send = Callable[[dict[str, Any]], Awaitable[None]]
ASGIApp = Callable[[Scope, Receive, Send], Awaitable[None]]

LOOPBACK_NAMES = ("127.0.0.1", "localhost", "[::1]")
MUTATING_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})

#: Actor recorded for unauthenticated loopback panel calls (body ``actor_id`` is ignored).
LOCAL_PANEL_ACTOR = "local:panel"


def allowed_hosts_for_port(port: int, extra: Iterable[str] = ()) -> frozenset[str]:
    hosts = {f"{name}:{port}" for name in LOOPBACK_NAMES}
    if port == 80:
        hosts.update(LOOPBACK_NAMES)
    hosts.update(h.lower() for h in extra)
    return frozenset(hosts)


def _header(scope: Scope, name: bytes) -> str | None:
    for key, value in scope.get("headers") or []:
        if key.lower() == name:
            return value.decode("latin-1")
    return None


class LocalOriginGuard:
    """ASGI middleware enforcing loopback Host, same-origin Origin and JSON-only writes."""

    def __init__(self, app: ASGIApp, *, allowed_hosts: Iterable[str]) -> None:
        self.app = app
        self.allowed_hosts = frozenset(h.lower() for h in allowed_hosts)

    def _origin_ok(self, origin: str | None) -> bool:
        if origin is None:
            return True
        origin = origin.strip().lower()
        if origin == "null":
            return False
        for scheme in ("http://", "https://"):
            if origin.startswith(scheme):
                return origin[len(scheme):].rstrip("/") in self.allowed_hosts
        return False

    def check(self, scope: Scope) -> str | None:
        """Return a rejection reason, or ``None`` when the request may proceed."""
        host = (_header(scope, b"host") or "").strip().lower()
        if host not in self.allowed_hosts:
            return "bad_host"
        if not self._origin_ok(_header(scope, b"origin")):
            return "cross_origin"
        if scope["type"] == "http" and str(scope.get("method", "")).upper() in MUTATING_METHODS:
            ctype = (_header(scope, b"content-type") or "").split(";", 1)[0].strip().lower()
            if ctype != "application/json":
                return "json_required"
        return None

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] not in {"http", "websocket"}:
            await self.app(scope, receive, send)
            return
        reason = self.check(scope)
        if reason is None:
            await self.app(scope, receive, send)
            return
        logger.warning(
            "Local API request refused (%s): %s %s",
            reason,
            scope.get("method", "WS"),
            scope.get("path"),
        )
        if scope["type"] == "websocket":
            # Must consume the connect event before closing the handshake.
            message = await receive()
            if message.get("type") == "websocket.connect":
                await send({"type": "websocket.close", "code": 4403, "reason": reason})
            return
        status = 415 if reason == "json_required" else 403
        body = json.dumps({"ok": False, "error": reason}).encode("utf-8")
        await send(
            {
                "type": "http.response.start",
                "status": status,
                "headers": [
                    (b"content-type", b"application/json"),
                    (b"content-length", str(len(body)).encode("ascii")),
                ],
            }
        )
        await send({"type": "http.response.body", "body": body})


#: Who may show the panel in a frame: the panel itself and the CultForge Gen3 launcher
#: (Tauri webview origins on Windows and macOS/Linux, plus its Vite dev server on 8892).
PANEL_FRAME_ANCESTORS = (
    "'self' http://tauri.localhost tauri://localhost http://127.0.0.1:8892 http://localhost:8892"
)


class PanelFrameHeaders:
    """Adds ``Content-Security-Policy: frame-ancestors …`` to every HTML response.

    Without it any site could frame the panel (clickjacking); with it only the panel and
    the launcher can. JSON, assets and WebSockets are untouched.
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app
        self.csp = f"frame-ancestors {PANEL_FRAME_ANCESTORS}".encode("latin-1")

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        async def send_with_csp(message: dict[str, Any]) -> None:
            if message["type"] == "http.response.start":
                headers = list(message.get("headers") or [])
                ctype = next((v for k, v in headers if k.lower() == b"content-type"), b"")
                if ctype.lower().startswith(b"text/html"):
                    headers.append((b"content-security-policy", self.csp))
                    message = {**message, "headers": headers}
            await send(message)

        await self.app(scope, receive, send_with_csp)
