"""Remote panel relay (api.cultforge.com -> this agent): one policy table, in-process execution.

The cloud forwards the panel's own HTTP calls over the realtime link as ``relay.request``
frames. The cloud decides the actor level (viewer / operator / owner) from its permissions;
this module decides what each level may do. Anything not classified here is ``local_only``.

Requests run in-process against the panel's ASGI app with a loopback ``Host`` and no
``Origin``, so ``LocalOriginGuard`` passes them without any change to its rules. The actor
is carried in a context variable (never in a header a browser could forge) and audit
records it as ``remote:<user_id>``.
"""

from __future__ import annotations

import asyncio
import base64
import contextvars
import json
import logging
import re
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from cultagent.app import CultAgentApp

logger = logging.getLogger("cultagent.web.remote")

VIEWER, OPERATOR, OWNER, LOCAL_ONLY = "viewer", "operator", "owner", "local_only"
LEVELS = (VIEWER, OPERATOR, OWNER)
_RANK = {VIEWER: 1, OPERATOR: 2, OWNER: 3}

MAX_REQUEST_BYTES = 1024 * 1024
MAX_RESPONSE_BYTES = 8 * 1024 * 1024
RELAY_METHODS = frozenset({"GET", "POST", "PUT", "PATCH", "DELETE"})
MAX_CONCURRENT = 8

#: Set only while a relayed request runs in-process: {"user_id", "level", "actor"}.
REMOTE_CALL: contextvars.ContextVar[dict[str, str] | None] = contextvars.ContextVar(
    "cultagent_remote_call", default=None
)


def remote_call() -> dict[str, str] | None:
    return REMOTE_CALL.get()


def remote_actor() -> str | None:
    call = REMOTE_CALL.get()
    return call["actor"] if call else None


# --------------------------------------------------------------------------- policy

_S = "/v1/servers/{server_id}"
_LO_WS = "WebSocket: not relayed; the panel polls the matching /v1 route in remote mode."

#: (method, starlette route path) -> level. "WS" marks WebSocket routes.
ROUTE_POLICY: dict[tuple[str, str], str] = {
    # Panel shell and static bundle.
    ("GET", "/"): VIEWER,
    ("GET", "/panel"): VIEWER,
    **{
        ("GET", p): VIEWER
        for p in (
            "/panel/dashboard", "/panel/servers", "/panel/servers/new",
            "/panel/servers/{server_id}", "/panel/servers/{server_id}/console",
            "/panel/servers/{server_id}/files", "/panel/servers/{server_id}/config",
            "/panel/servers/{server_id}/tuner", "/panel/servers/{server_id}/backups",
            "/panel/servers/{server_id}/mods", "/panel/servers/{server_id}/metrics",
            "/panel/servers/{server_id}/admin", "/panel/servers/{server_id}/mod-config",
            "/panel/servers/{server_id}/automation", "/panel/servers/{server_id}/advanced",
            "/panel/advanced", "/panel/system", "/panel/builds", "/panel/network",
            "/panel/cloud", "/panel/profiles",
        )
    },
    ("GET", "/static"): VIEWER,
    ("GET", "/health"): VIEWER,
    # Agent-wide reads.
    ("GET", "/v1/status"): VIEWER,
    ("GET", "/v1/metrics"): VIEWER,
    ("GET", "/v1/network"): VIEWER,
    ("GET", "/v1/builds"): VIEWER,
    ("GET", "/v1/dashboard"): VIEWER,
    ("GET", "/v1/cloud/health"): VIEWER,
    ("GET", "/v1/cloud/manifest"): VIEWER,
    ("GET", "/v1/commands"): VIEWER,
    ("GET", "/v1/remote/policy"): VIEWER,
    # Generic command endpoint: classified per command in COMMAND_POLICY.
    ("POST", "/v1/command"): "command",
    ("POST", "/v1/sidecar/command"): LOCAL_ONLY,
    # Servers.
    ("GET", "/v1/servers"): VIEWER,
    ("POST", "/v1/servers"): OWNER,
    ("GET", _S): VIEWER,
    ("GET", f"{_S}/console"): OPERATOR,
    ("POST", f"{_S}/console"): OPERATOR,
    ("WS", "/ws/servers/{server_id}/console"): LOCAL_ONLY,
    ("GET", f"{_S}/backups"): OPERATOR,
    ("POST", f"{_S}/backups"): OPERATOR,
    ("GET", f"{_S}/mods"): VIEWER,
    ("GET", f"{_S}/eula"): VIEWER,
    ("POST", f"{_S}/eula"): OWNER,
    ("GET", f"{_S}/config"): OPERATOR,
    ("PUT", f"{_S}/config"): OWNER,
    ("GET", f"{_S}/worlds"): VIEWER,
    ("PUT", f"{_S}/worlds"): OWNER,
    ("GET", f"{_S}/jvm"): OPERATOR,
    ("PUT", f"{_S}/jvm"): OWNER,
    ("GET", f"{_S}/settings"): OPERATOR,
    ("PUT", f"{_S}/settings"): OWNER,
    ("GET", "/v1/agent/settings"): OWNER,
    ("PUT", "/v1/agent/settings"): LOCAL_ONLY,
    ("GET", "/v1/java"): OPERATOR,
    ("GET", f"{_S}/files"): OPERATOR,
    ("GET", f"{_S}/files/content"): OWNER,
    ("PUT", f"{_S}/files/content"): OWNER,
    ("GET", f"{_S}/mod-configs"): OWNER,
    ("PUT", f"{_S}/mod-configs"): OWNER,
    ("POST", f"{_S}/{{action}}"): OPERATOR,  # start / stop / restart
    # Automation and missions (automation/web.py).
    ("GET", f"{_S}/automation"): VIEWER,
    ("POST", f"{_S}/automation"): OWNER,
    ("GET", f"{_S}/automation/rules"): VIEWER,
    ("POST", f"{_S}/automation/rules"): OWNER,
    ("POST", f"{_S}/automation/rules:validate"): OPERATOR,
    ("GET", f"{_S}/automation/rules:schema"): VIEWER,
    ("POST", f"{_S}/automation/rules/{{rule_id}}:toggle"): OPERATOR,
    ("GET", f"{_S}/automation/rules/{{rule_id}}"): VIEWER,
    ("PUT", f"{_S}/automation/rules/{{rule_id}}"): OWNER,
    ("DELETE", f"{_S}/automation/rules/{{rule_id}}"): OWNER,
    ("GET", f"{_S}/automation/players"): VIEWER,
    ("GET", f"{_S}/automation/players/{{player}}"): VIEWER,
    ("GET", f"{_S}/automation/executions"): VIEWER,
    ("POST", f"{_S}/automation/executions/{{exec_id}}:{{action}}"): OPERATOR,
    ("GET", f"{_S}/automation/events"): VIEWER,
    ("GET", f"{_S}/missions"): VIEWER,
    ("POST", f"{_S}/missions"): OWNER,
    ("POST", f"{_S}/missions/{{mission_id}}:{{action}}"): OPERATOR,
    ("GET", f"{_S}/missions/planner"): VIEWER,
    ("PUT", f"{_S}/missions/planner"): OWNER,
    ("POST", f"{_S}/missions/planner"): OWNER,
    ("GET", f"{_S}/economy/items"): VIEWER,
    ("PUT", f"{_S}/economy/items"): OWNER,
    ("WS", "/ws/servers/{server_id}/automation"): LOCAL_ONLY,
}

#: Why a route or command is local_only (shown greyed out in the remote panel).
LOCAL_ONLY_REASONS: dict[str, str] = {
    "/v1/sidecar/command": "Sidecar tokens are for programs on the agent's PC.",
    "/v1/agent/settings": "Agent settings hold the panel port and the remote-control switch; change them on the agent's PC.",
    "/ws/servers/{server_id}/console": _LO_WS,
    "/ws/servers/{server_id}/automation": _LO_WS,
    "playit.secret": "The playit secret never leaves the agent's PC.",
    "playit.setup": "playit setup can take a secret; use the claim flow remotely.",
    "playit.claim.wait": "Legacy claim through the playit binary; use the claim flow.",
    "playit.reset": "Deletes the playit secret; only on the agent's PC.",
    "playit.logs": "playit logs can show the tunnel secret.",
    "node.update.apply": "Agent self-update runs only from the agent's PC.",
    "sidecar.list": "Sidecar tokens are for programs on the agent's PC.",
    "sidecar.issue": "Sidecar tokens are for programs on the agent's PC.",
    "sidecar.revoke": "Sidecar tokens are for programs on the agent's PC.",
    "runtime.upsert": "Cloud reporting runs inside the agent.",
    "servers.tunnel": "Cloud reporting runs inside the agent.",
}

#: POST /v1/command, by normalized command name. Missing -> local_only.
COMMAND_POLICY: dict[str, str] = {
    **{c: VIEWER for c in (
        "node.status", "node.metrics", "node.update.check", "server.list", "server.status",
        "server.mods.list", "server.mods.search", "server.mods.project", "server.mods.versions",
        "builds.list", "builds.manifest", "agent.bindings.list", "agent.servers.list",
        "guild.servers.get", "network.status", "config.profile.list",
        "automation.status", "automation.rules.list", "automation.rules.get",
        "automation.rules.schema", "automation.progress.read", "automation.executions.list",
        "automation.events.list", "automation.missions.list", "automation.planner.status",
        "automation.economy.read",
    )},
    **{c: OPERATOR for c in (
        "node.doctor", "server.start", "server.stop", "server.restart", "server.refresh",
        "server.console.read", "server.console.execute", "server.player.kick",
        "server.player.ban", "server.config.read", "server.backup.create",
        "automation.rules.validate", "automation.rules.toggle", "automation.executions.retry",
        "automation.executions.cancel", "automation.executions.reconcile",
        "automation.missions.assign", "automation.missions.withdraw",
        "automation.missions.approve",
    )},
    **{c: OWNER for c in (
        "server.config.update", "server.eula.accept", "server.backup.restore", "server.mods.install",
        "server.mods.remove", "server.mods.update", "server.mods.resolve", "builds.provision",
        "server.clone", "server.remove", "network.restart", "network.use",
        "playit.claim.start", "playit.claim.status", "playit.claim.cancel", "playit.start",
        "playit.stop", "config.profile.save", "config.profile.delete",
        "config.profile.capture", "config.profile.apply", "automation.configure",
        "automation.rules.upsert", "automation.rules.delete", "automation.progress.reset",
        "automation.missions.upsert", "automation.missions.policy",
        "automation.planner.configure", "automation.planner.run",
        "automation.economy.override",
    )},
    **{c: LOCAL_ONLY for c in (
        "playit.secret", "playit.setup", "playit.claim.wait", "playit.reset", "playit.logs",
        "node.update.apply", "sidecar.list", "sidecar.issue", "sidecar.revoke",
        "runtime.upsert", "servers.tunnel",
    )},
}

#: Keys hidden from non-owners: whoever approves a playit claim owns the agent's tunnel.
_CLAIM_KEYS = frozenset(
    {"claim", "claim_code", "claim_url", "setup_url", "setup_claim_url", "setup_secret_url"}
)


def command_level(name: str) -> str:
    from cultagent.cloud.registration import normalize_action

    return COMMAND_POLICY.get(normalize_action(str(name or "")), LOCAL_ONLY)


def _refusal(level_needed: str, actor_level: str, key: str) -> str | None:
    """None when allowed, else the reason shown to the user."""
    if level_needed == LOCAL_ONLY:
        return LOCAL_ONLY_REASONS.get(key, "Only available on the agent's own PC.")
    if _RANK.get(actor_level, 0) < _RANK[level_needed]:
        return f"Needs {level_needed} access (you have {actor_level})."
    return None


def find_route(asgi: Any, method: str, path: str) -> tuple[str, str] | None:
    """The (method, route path) policy key of the route that would serve this request."""
    from starlette.routing import Match

    scope = {"type": "http", "method": method, "path": path, "root_path": "", "headers": []}
    for route in asgi.routes:
        match, _ = route.matches(scope)
        if match == Match.FULL:
            return (method, route.path)
    return None


def classify(asgi: Any, method: str, path: str, body: Any) -> tuple[str, str]:
    """(level needed, reason key) for a request; unknown routes are local_only."""
    key = find_route(asgi, method, path)
    level = ROUTE_POLICY.get(key) if key else None
    if level is None:
        return LOCAL_ONLY, path
    if level == "command":
        name = body.get("command") if isinstance(body, dict) else None
        from cultagent.cloud.registration import normalize_action

        name = normalize_action(str(name or ""))
        return command_level(name), name
    return level, key[1]


def policy_payload(asgi: Any, level: str | None) -> dict[str, Any]:
    """GET /v1/remote/policy: every relayable route and command with the actor's verdict."""
    from starlette.routing import Mount, WebSocketRoute

    def row(method: str, path: str, needed: str, key: str) -> dict[str, Any]:
        reason = _refusal(needed, level, key) if level else None
        return {"method": method, "path": path, "level": needed, "allowed": reason is None, "reason": reason}

    routes: list[dict[str, Any]] = []
    for route in asgi.routes:
        if isinstance(route, WebSocketRoute):
            continue
        methods = ["GET"] if isinstance(route, Mount) else sorted(set(route.methods or ()) - {"HEAD"})
        for method in methods:
            needed = ROUTE_POLICY.get((method, route.path), LOCAL_ONLY)
            if needed == "command":
                continue
            path = route.path + ("/{path}" if isinstance(route, Mount) else "")
            routes.append(row(method, path, needed, route.path))
    commands = [row("POST", name, needed, name) for name, needed in sorted(COMMAND_POLICY.items())]
    return {"ok": True, "remote": level is not None, "level": level or "local", "routes": routes, "commands": commands}


def hide_claim(payload: Any) -> Any:
    if isinstance(payload, dict):
        return {k: hide_claim(v) for k, v in payload.items() if k not in _CLAIM_KEYS}
    if isinstance(payload, list):
        return [hide_claim(v) for v in payload]
    return payload


# --------------------------------------------------------------------------- gate

_gate_cache: dict[str, Any] = {"key": None, "value": True}


def remote_enabled(agent: CultAgentApp) -> bool:
    """The Advanced-page switch "Remote control from CultForge", read live from config.yaml.

    Turning it off refuses relayed requests at once (409), before the agent restarts and
    drops the cloud link.
    """
    path = getattr(agent, "config_path", None)
    try:
        if path is not None and Path(path).is_file():
            stamp = (str(path), Path(path).stat().st_mtime_ns)
            if _gate_cache["key"] != stamp:
                from cultagent.settings import load_config

                _gate_cache["value"] = bool(load_config(Path(path)).cloud.control_plane_enabled)
                _gate_cache["key"] = stamp
            return bool(_gate_cache["value"]) and bool(agent.config.cloud.control_plane_enabled)
    except Exception:  # noqa: BLE001 — unreadable config: fail closed
        return False
    return bool(agent.config.cloud.control_plane_enabled)


# --------------------------------------------------------------------------- execution

_PATH_RE = re.compile(r"^/[A-Za-z0-9._~!$&'()*+,;=:@%/-]*$")


def valid_path(path: Any) -> bool:
    """Same rules as the cloud: only /v1, /panel, /static, /assets; no host, no '..'."""
    if not isinstance(path, str) or not path.startswith("/") or len(path) > 2048:
        return False
    low = path.lower()
    if path.startswith("//") or "\\" in path or ".." in path or "%2e" in low or "%2f" in low or "%5c" in low:
        return False
    if not _PATH_RE.match(path):
        return False
    return path == "/panel" or path.startswith(("/v1/", "/panel/", "/assets/", "/static/"))


def _asgi_for(agent: CultAgentApp) -> Any:
    asgi = getattr(agent, "_relay_asgi", None)
    if asgi is None:
        from cultagent.web.app import create_web_app

        asgi = create_web_app(agent)
        agent._relay_asgi = asgi  # type: ignore[attr-defined]
    return asgi


def _error(request_id: Any, code: str, message: str) -> dict[str, Any]:
    return {"type": "relay.response", "request_id": request_id, "relay_error": code, "message": message}


def _reply(request_id: Any, status: int, body: Any) -> dict[str, Any]:
    return {
        "type": "relay.response",
        "request_id": request_id,
        "status": status,
        "headers": {"content-type": "application/json"},
        "body": body,
        "body_b64": None,
    }


_semaphore: asyncio.Semaphore | None = None


async def handle_relay_request(agent: CultAgentApp, msg: dict[str, Any]) -> dict[str, Any]:
    """Run one relay.request frame and return the relay.response frame (never raises)."""
    global _semaphore
    rid = msg.get("request_id")
    if not remote_enabled(agent):
        return _error(rid, "remote_disabled", "Remote control is turned off on this agent.")
    actor = msg.get("actor") if isinstance(msg.get("actor"), dict) else {}
    level = str(actor.get("level") or "")
    user_id = str(actor.get("user_id") or "")[:64]
    method = str(msg.get("method") or "").upper()
    path = msg.get("path")
    query = msg.get("query") or ""
    if level not in LEVELS or not user_id:
        return _error(rid, "bad_request", "actor missing")
    if method not in RELAY_METHODS or not valid_path(path) or not isinstance(query, str) or len(query) > 4096 or "#" in query:
        return _error(rid, "bad_request", "invalid method, path or query")

    content: bytes | None = None
    body = msg.get("body")
    if msg.get("body_b64"):
        try:
            content = base64.b64decode(str(msg["body_b64"]), validate=True)
        except ValueError:
            return _error(rid, "bad_request", "body_b64 is not base64")
        try:
            body = json.loads(content)
        except ValueError:
            body = None
    elif body is not None:
        content = json.dumps(body).encode("utf-8")
    if content is not None and len(content) > MAX_REQUEST_BYTES:
        return _error(rid, "too_large", "request body over 1 MiB")

    asgi = _asgi_for(agent)
    needed, key = classify(asgi, method, path, body)
    reason = _refusal(needed, level, key)
    actor_id = f"remote:{user_id}"
    if reason is not None:
        await agent.audit.record(
            operation="remote.relay", actor_id=actor_id, result="refused",
            failure_reason=needed, extra={"method": method, "path": path, "level": level},
        )
        error = "local_only" if needed == LOCAL_ONLY else "forbidden"
        return _reply(rid, 403, {"ok": False, "error": error, "needs": needed, "reason": reason})

    try:
        timeout = min(30.0, max(1.0, int(msg.get("timeout_ms") or 15000) / 1000.0))
    except (TypeError, ValueError):
        timeout = 15.0
    if _semaphore is None:
        _semaphore = asyncio.Semaphore(MAX_CONCURRENT)

    import httpx

    port = int(agent.config.local.bind_port)
    headers = {"host": f"127.0.0.1:{port}"}
    if content is not None:
        headers["content-type"] = "application/json"
    url = f"http://127.0.0.1:{port}{path}" + (f"?{query}" if query else "")
    token = REMOTE_CALL.set({"user_id": user_id, "level": level, "actor": actor_id})
    started = time.monotonic()
    try:
        async with _semaphore:
            transport = httpx.ASGITransport(app=asgi)
            async with httpx.AsyncClient(transport=transport, timeout=timeout) as client:
                res = await asyncio.wait_for(
                    client.request(method, url, content=content, headers=headers), timeout
                )
    except (asyncio.TimeoutError, httpx.TimeoutException):
        return _error(rid, "timeout", "agent route timed out")
    except Exception as exc:  # noqa: BLE001
        logger.warning("Relay %s %s failed: %s", method, path, exc)
        return _reply(rid, 500, {"ok": False, "error": "relay_internal_error"})
    finally:
        REMOTE_CALL.reset(token)

    raw = res.content
    if len(raw) > MAX_RESPONSE_BYTES:
        return _error(rid, "too_large", "response over 8 MiB; page the request (offset/limit)")
    ctype = res.headers.get("content-type", "")
    out_headers = {k: res.headers[k] for k in ("content-type", "etag", "cache-control") if k in res.headers}
    if path.startswith("/static/spa/assets/") and res.status_code == 200:
        # Vite content-hashed names: safe for the launcher to cache forever.
        out_headers.setdefault("cache-control", "public, max-age=31536000, immutable")
    frame = {"type": "relay.response", "request_id": rid, "status": res.status_code, "headers": out_headers, "body": None, "body_b64": None}
    if msg.get("accept") != "bytes" and ctype.startswith("application/json"):
        try:
            data = agent.visibility.redact_secrets(json.loads(raw)) if raw else None
            frame["body"] = data if level == OWNER else hide_claim(data)
        except ValueError:
            frame["body_b64"] = base64.b64encode(raw).decode("ascii")
    else:
        frame["body_b64"] = base64.b64encode(raw).decode("ascii")
    if method != "GET":
        await agent.audit.record(
            operation="remote.relay", actor_id=actor_id, result=str(res.status_code),
            extra={"method": method, "path": path, "level": level, "ms": int((time.monotonic() - started) * 1000)},
        )
    return frame
