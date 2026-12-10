"""Panel-ready REST routes (plan §4.11): thin wrappers over ``agent.dispatch``.

Authorization and audit are therefore identical to ``POST /v1/command``. All routes sit
behind the local-API hardening middleware (loopback Host, same-origin, JSON-only writes).
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from typing import Any

logger = logging.getLogger("cultagent.automation.web")

PANEL_ACTOR = "local:panel"


def automation_routes(agent: Any) -> list[Any]:
    from starlette.requests import Request
    from starlette.responses import JSONResponse
    from starlette.routing import Route, WebSocketRoute
    from starlette.websockets import WebSocket, WebSocketDisconnect

    async def _body(request: Request) -> dict[str, Any]:
        if request.method in {"GET", "DELETE"}:
            return {}
        try:
            body = await request.json()
        except ValueError:
            return {}
        return body if isinstance(body, dict) else {}

    async def _run(command: str, server_id: str, params: dict[str, Any]) -> JSONResponse:
        result = await agent.dispatch(
            command,
            params={**params, "server_id": server_id},
            actor_id=PANEL_ACTOR,
            resource_id=server_id,
        )
        status = 200 if result.get("ok") else (404 if "unknown" in str(result.get("error")) else 400)
        return JSONResponse(agent.visibility.redact_secrets(result), status_code=status)

    def _query(request: Request) -> dict[str, Any]:
        return {k: v for k, v in request.query_params.items()}

    async def status(request: Request) -> JSONResponse:
        sid = request.path_params["server_id"]
        if request.method == "POST":
            return await _run("automation.configure", sid, await _body(request))
        return await _run("automation.status", sid, {})

    async def rules(request: Request) -> JSONResponse:
        sid = request.path_params["server_id"]
        if request.method == "POST":
            return await _run("automation.rules.upsert", sid, await _body(request))
        return await _run("automation.rules.list", sid, {})

    async def rules_validate(request: Request) -> JSONResponse:
        sid = request.path_params["server_id"]
        return await _run("automation.rules.validate", sid, await _body(request))

    async def rules_schema(request: Request) -> JSONResponse:
        return await _run("automation.rules.schema", request.path_params["server_id"], {})

    async def rule_item(request: Request) -> JSONResponse:
        sid = request.path_params["server_id"]
        rule_id = request.path_params["rule_id"]
        if request.method == "PUT":
            body = await _body(request)
            rule = body.get("rule") or body
            if isinstance(rule, dict):
                rule = {**rule, "id": rule_id}
            return await _run("automation.rules.upsert", sid, {"rule": rule})
        if request.method == "DELETE":
            return await _run(
                "automation.rules.delete", sid, {"rule_id": rule_id, "confirm": True}
            )
        return await _run("automation.rules.get", sid, {"rule_id": rule_id})

    async def rule_toggle(request: Request) -> JSONResponse:
        sid = request.path_params["server_id"]
        body = await _body(request)
        return await _run(
            "automation.rules.toggle", sid, {**body, "rule_id": request.path_params["rule_id"]}
        )

    async def players(request: Request) -> JSONResponse:
        sid = request.path_params["server_id"]
        return await _run("automation.progress.read", sid, {})

    async def player_item(request: Request) -> JSONResponse:
        sid = request.path_params["server_id"]
        return await _run(
            "automation.progress.read", sid, {"player": request.path_params["player"]}
        )

    async def executions(request: Request) -> JSONResponse:
        return await _run(
            "automation.executions.list", request.path_params["server_id"], _query(request)
        )

    async def execution_action(request: Request) -> JSONResponse:
        sid = request.path_params["server_id"]
        action = request.path_params["action"]
        if action not in {"retry", "cancel"}:
            return JSONResponse({"ok": False, "error": "unknown_action"}, status_code=404)
        body = await _body(request)
        return await _run(
            f"automation.executions.{action}",
            sid,
            {**body, "exec_id": request.path_params["exec_id"]},
        )

    async def events(request: Request) -> JSONResponse:
        return await _run(
            "automation.events.list", request.path_params["server_id"], _query(request)
        )

    async def missions(request: Request) -> JSONResponse:
        sid = request.path_params["server_id"]
        if request.method == "POST":
            return await _run("automation.missions.upsert", sid, await _body(request))
        return await _run("automation.missions.list", sid, _query(request))

    async def mission_action(request: Request) -> JSONResponse:
        sid = request.path_params["server_id"]
        action = request.path_params["action"]
        if action not in {"withdraw", "assign", "approve"}:
            return JSONResponse({"ok": False, "error": "unknown_action"}, status_code=404)
        body = await _body(request)
        return await _run(
            f"automation.missions.{action}",
            sid,
            {**body, "mission_id": request.path_params["mission_id"]},
        )

    async def planner(request: Request) -> JSONResponse:
        sid = request.path_params["server_id"]
        if request.method == "PUT":
            return await _run("automation.planner.configure", sid, await _body(request))
        if request.method == "POST":
            return await _run("automation.planner.run", sid, await _body(request))
        return await _run("automation.planner.status", sid, {})

    async def economy(request: Request) -> JSONResponse:
        sid = request.path_params["server_id"]
        if request.method == "PUT":
            return await _run(
                "automation.economy.override", sid, {**await _body(request), "confirm": True}
            )
        return await _run("automation.economy.read", sid, _query(request))

    async def ws_feed(websocket: WebSocket) -> None:
        """Live automation activity for the panel (same Origin rules as the console WS)."""
        sid = websocket.path_params["server_id"]
        svc = getattr(agent, "automation", None)
        runtime = svc.runtimes.get(sid) if svc is not None else None
        if runtime is None:
            await websocket.close(code=4404)
            return
        await websocket.accept()
        queue = runtime.subscribe_feed()
        try:
            await websocket.send_json({"type": "snapshot", **await runtime.status()})
            while True:
                try:
                    message = await asyncio.wait_for(queue.get(), timeout=20.0)
                except TimeoutError:
                    message = {"type": "ping"}
                await websocket.send_json(message)
        except (WebSocketDisconnect, RuntimeError):
            pass
        finally:
            runtime.unsubscribe_feed(queue)
            with contextlib.suppress(Exception):
                await websocket.close()

    prefix = "/v1/servers/{server_id}"
    return [
        Route(f"{prefix}/automation", status, methods=["GET", "POST"]),
        Route(f"{prefix}/automation/rules", rules, methods=["GET", "POST"]),
        Route(f"{prefix}/automation/rules:validate", rules_validate, methods=["POST"]),
        Route(f"{prefix}/automation/rules:schema", rules_schema, methods=["GET"]),
        Route(
            f"{prefix}/automation/rules/{{rule_id}}:toggle", rule_toggle, methods=["POST"]
        ),
        Route(
            f"{prefix}/automation/rules/{{rule_id}}", rule_item, methods=["GET", "PUT", "DELETE"]
        ),
        Route(f"{prefix}/automation/players", players, methods=["GET"]),
        Route(f"{prefix}/automation/players/{{player}}", player_item, methods=["GET"]),
        Route(f"{prefix}/automation/executions", executions, methods=["GET"]),
        Route(
            f"{prefix}/automation/executions/{{exec_id}}:{{action}}",
            execution_action,
            methods=["POST"],
        ),
        Route(f"{prefix}/automation/events", events, methods=["GET"]),
        Route(f"{prefix}/missions", missions, methods=["GET", "POST"]),
        Route(
            f"{prefix}/missions/{{mission_id}}:{{action}}", mission_action, methods=["POST"]
        ),
        Route(f"{prefix}/missions/planner", planner, methods=["GET", "PUT", "POST"]),
        Route(f"{prefix}/economy/items", economy, methods=["GET", "PUT"]),
        WebSocketRoute("/ws/servers/{server_id}/automation", ws_feed),
    ]
