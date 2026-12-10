"""Loopback WebSocket listener for bridge mods (plan §3.1, §4.2, §4.9).

Separate auth realm from the panel API: per-launch token bound to ``server_id``
(``hmac.compare_digest``), loopback peers only, no ``Origin`` header, best-effort peer-PID
check, strict frame models, size and rate limits.
"""

from __future__ import annotations

import asyncio
import ipaddress
import logging
import time
from collections.abc import Awaitable, Callable
from typing import Any

from cultagent.automation.bridge import protocol
from cultagent.automation.bridge.endpoint import tokens_match
from cultagent.automation.bridge.session import WebSocketSession
from cultagent.automation.config import BridgeSettings

logger = logging.getLogger("cultagent.automation.bridge")

BRIDGE_PATH = "/bridge/v1"
CLOSE_POLICY = 1008


class RateLimiter:
    """Token bucket: ``rate`` frames/s sustained, ``burst`` capacity."""

    def __init__(self, rate: float, burst: float, clock: Callable[[], float] = time.monotonic):
        self.rate = rate
        self.capacity = burst
        self.tokens = burst
        self.clock = clock
        self.stamp = clock()

    def allow(self) -> bool:
        now = self.clock()
        self.tokens = min(self.capacity, self.tokens + (now - self.stamp) * self.rate)
        self.stamp = now
        if self.tokens >= 1:
            self.tokens -= 1
            return True
        return False


def is_loopback(host: str | None) -> bool:
    if not host:
        return False
    try:
        return ipaddress.ip_address(host.split("%", 1)[0]).is_loopback
    except ValueError:
        return host == "localhost"


def peer_owned_by_pid(pid: int, peer_port: int, listen_port: int) -> bool | None:
    """True/False when psutil can tell whether ``pid`` (or a descendant) owns the peer socket.

    None if unknown. Descendants count because the managed PID is often a wrapper: ``cmd /c
    run.bat`` for Forge installs without win_args.txt, or a venv launcher in tests (spike S-f).
    Blocking (psutil walks the process' sockets): run in a worker thread.
    """
    try:
        import psutil

        root = psutil.Process(pid)
        procs = [root, *root.children(recursive=True)]
        for proc in procs:
            getter = getattr(proc, "net_connections", None) or proc.connections
            try:
                conns = getter(kind="tcp")
            except psutil.NoSuchProcess:
                continue
            for conn in conns:
                laddr = getattr(conn, "laddr", None)
                raddr = getattr(conn, "raddr", None)
                if laddr and raddr and laddr.port == peer_port and raddr.port == listen_port:
                    return True
        return False
    except Exception:  # noqa: BLE001 — AccessDenied, NoSuchProcess, unsupported platform
        return None


Resolver = Callable[[str], Any]


class BridgeListener:
    def __init__(
        self,
        settings: BridgeSettings,
        *,
        resolve_runtime: Resolver,
        token_for: Callable[[str], str | None],
        pid_for: Callable[[str], int | None],
        audit: Callable[..., Awaitable[Any]] | None = None,
    ) -> None:
        self.settings = settings
        self.resolve_runtime = resolve_runtime
        self.token_for = token_for
        self.pid_for = pid_for
        self.audit = audit
        self.port: int | None = None
        self.host = settings.bind_host
        self._server: Any = None
        self._auth_fail_logged: dict[str, float] = {}
        self.stats = {"accepted": 0, "rejected": 0, "closed_policy": 0}

    async def start(self) -> int:
        from websockets.asyncio.server import serve

        self._server = await serve(
            self._handler,
            self.host,
            self.settings.port,
            max_size=self.settings.max_frame_bytes,
            process_request=self._process_request,
            ping_interval=self.settings.ping_interval_s,
            ping_timeout=max(5.0, self.settings.idle_timeout_s - self.settings.ping_interval_s),
            compression=None,
            # Bounded inbound queue (64 x max frame). If a flooding peer fills it, websockets
            # stops reading and our close handshake cannot complete: close_timeout then aborts
            # the TCP connection after 2 s instead of the default 10 s.
            max_queue=64,
            close_timeout=2.0,
        )
        sock = next(iter(self._server.sockets))
        self.port = int(sock.getsockname()[1])
        logger.info("Bridge listener on ws://%s:%s%s", self.host, self.port, BRIDGE_PATH)
        return self.port

    async def stop(self) -> None:
        if self._server is not None:
            self._server.close()
            await self._server.wait_closed()
            self._server = None

    # --- handshake gate (before the WebSocket upgrade) ---

    def _process_request(self, connection: Any, request: Any) -> Any:
        from http import HTTPStatus

        remote = connection.remote_address[0] if connection.remote_address else None
        if not is_loopback(remote):
            self.stats["rejected"] += 1
            return connection.respond(HTTPStatus.FORBIDDEN, "loopback only\n")
        if request.path != BRIDGE_PATH:
            self.stats["rejected"] += 1
            return connection.respond(HTTPStatus.NOT_FOUND, "not found\n")
        if request.headers.get("Origin") is not None:
            # Browsers always send Origin; the mod never does.
            self.stats["rejected"] += 1
            return connection.respond(HTTPStatus.FORBIDDEN, "origin not allowed\n")
        return None

    async def _audit_auth_failure(self, server_id: str, reason: str) -> None:
        now = time.monotonic()
        key = f"{server_id}:{reason}"
        if now - self._auth_fail_logged.get(key, -1e9) < 60:
            return  # rate-limited: one audit entry per server/reason per minute
        self._auth_fail_logged[key] = now
        logger.warning("bridge handshake rejected for %s: %s", server_id, reason)
        if self.audit:
            await self.audit(
                operation="automation.bridge.auth_failure",
                resource_id=server_id,
                result="rejected",
                failure_reason=reason,
            )

    async def _reject(self, ws: Any, reason: str, server_id: str = "?") -> None:
        self.stats["rejected"] += 1
        await self._audit_auth_failure(server_id, reason)
        try:
            await ws.send(protocol_json(protocol.reject(reason)))
            await ws.close(code=CLOSE_POLICY, reason=reason)
        except Exception:  # noqa: BLE001
            logger.debug("bridge reject: peer went away before the close handshake")

    async def _handler(self, ws: Any) -> None:
        peer = ws.remote_address
        try:
            raw = await asyncio.wait_for(ws.recv(), timeout=self.settings.handshake_timeout_s)
        except TimeoutError:
            await self._reject(ws, "handshake_timeout")
            return
        except Exception:  # noqa: BLE001 — peer went away
            return
        try:
            hello = protocol.parse_frame(raw)
        except protocol.FrameError as exc:
            await self._reject(ws, f"bad_frame:{exc.reason}")
            return
        if not isinstance(hello, protocol.Hello):
            await self._reject(ws, "hello_required")
            return
        server_id = hello.server_id
        if hello.proto != protocol.PROTO_VERSION:
            await self._reject(ws, "proto_unsupported", server_id)
            return
        runtime = self.resolve_runtime(server_id)
        expected = self.token_for(server_id)
        if runtime is None or expected is None:
            await self._reject(ws, "server_mismatch", server_id)
            return
        if not tokens_match(expected, hello.token):
            await self._reject(ws, "bad_token", server_id)
            return
        managed_pid = self.pid_for(server_id)
        if managed_pid and peer and self.port:
            owned = await asyncio.to_thread(peer_owned_by_pid, managed_pid, int(peer[1]), self.port)
            if owned is False:
                await self._reject(ws, "pid_mismatch", server_id)
                return
            if owned is None:
                logger.info("bridge %s: peer PID could not be verified (best effort)", server_id)
        elif not managed_pid:
            logger.info("bridge %s: no managed PID (orphaned or external server)", server_id)

        session = WebSocketSession(
            ws, server_id=server_id, boot_id=hello.boot_id, peer=f"{peer[0]}:{peer[1]}" if peer else ""
        )
        try:
            reply = await runtime.attach(session, hello)
        except Exception:
            logger.exception("bridge attach failed for %s", server_id)
            await ws.close(code=1011, reason="attach_failed")
            return
        if reply.get("t") == "reject":
            await self._reject(ws, str(reply.get("reason")), server_id)
            return
        self.stats["accepted"] += 1
        limiter = RateLimiter(self.settings.max_frames_per_s, self.settings.max_frames_per_s * 2)
        close_reason = "closed"
        try:
            async for raw in ws:
                if not limiter.allow():
                    close_reason = "rate_limited"
                    self.stats["closed_policy"] += 1
                    await ws.close(code=CLOSE_POLICY, reason=close_reason)
                    break
                try:
                    frame = protocol.parse_frame(raw)
                except protocol.FrameError as exc:
                    close_reason = exc.reason
                    self.stats["closed_policy"] += 1
                    logger.warning("bridge %s: closing on bad frame (%s)", server_id, exc.reason)
                    await ws.close(code=CLOSE_POLICY, reason=exc.reason[:120])
                    break
                if isinstance(frame, protocol.Hello):
                    close_reason = "unexpected_hello"
                    await ws.close(code=CLOSE_POLICY, reason=close_reason)
                    break
                await runtime.handle_frame(session, frame)
        except Exception as exc:  # noqa: BLE001 — ConnectionClosed and friends
            close_reason = type(exc).__name__
        finally:
            session.mark_closed()
            await runtime.detach(session, close_reason)


def protocol_json(frame: dict[str, Any]) -> str:
    import json

    return json.dumps(frame, separators=(",", ":"))
