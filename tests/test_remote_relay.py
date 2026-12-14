"""Remote panel relay: policy table coverage, in-process execution, gate, audit actor."""

from __future__ import annotations

import asyncio
import base64
import json
from pathlib import Path

import pytest
from starlette.routing import Mount, WebSocketRoute
from starlette.testclient import TestClient

from cultagent.web import remote

BASE = "http://127.0.0.1:8720"


@pytest.fixture
def agent(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("CULTAGENT_DATA_DIR", str(tmp_path / "data"))
    from cultagent.app import create_app

    app = create_app()
    app.bootstrap_identity()
    app.config_path = tmp_path / "config.yaml"  # absent: the gate follows agent.config
    remote._gate_cache["key"] = None
    return app


@pytest.fixture
def web(agent):
    from cultagent.web.app import create_web_app

    return create_web_app(agent)


def relay(agent, method, path, *, level="owner", body=None, query="", accept="json", **extra):
    msg = {
        "type": "relay.request", "request_id": "r1", "actor": {"user_id": "u1", "level": level},
        "method": method, "path": path, "query": query, "body": body, "accept": accept,
        "timeout_ms": 5000, **extra,
    }
    return asyncio.run(remote.handle_relay_request(agent, msg))


def audit_lines(agent) -> list[dict]:
    path = agent.audit.path
    return [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines()] if path.is_file() else []


# ------------------------------------------------------------------ policy table


def test_every_route_is_classified(web) -> None:
    missing = []
    for route in web.routes:
        if isinstance(route, WebSocketRoute):
            keys = [("WS", route.path)]
        elif isinstance(route, Mount):
            keys = [("GET", route.path)]
        else:
            keys = [(m, route.path) for m in sorted(set(route.methods or ()) - {"HEAD"})]
        missing += [k for k in keys if k not in remote.ROUTE_POLICY]
    assert not missing, f"unclassified routes (add them to ROUTE_POLICY): {missing}"


def test_policy_table_has_no_stale_rows(web) -> None:
    live = set()
    for route in web.routes:
        if isinstance(route, WebSocketRoute):
            live.add(("WS", route.path))
        elif isinstance(route, Mount):
            live.add(("GET", route.path))
        else:
            live.update((m, route.path) for m in route.methods or ())
    assert set(remote.ROUTE_POLICY) - live == set()


def test_every_command_is_classified(agent) -> None:
    missing = [c for c in agent.commands.list_commands() if c not in remote.COMMAND_POLICY]
    assert not missing, f"unclassified commands (add them to COMMAND_POLICY): {missing}"


def test_secrets_and_agent_controls_are_local_only() -> None:
    assert remote.ROUTE_POLICY[("PUT", "/v1/agent/settings")] == remote.LOCAL_ONLY
    assert remote.ROUTE_POLICY[("POST", "/v1/sidecar/command")] == remote.LOCAL_ONLY
    for cmd in ("playit.secret", "playit.setup", "playit.reset", "node.update.apply", "sidecar.issue"):
        assert remote.command_level(cmd) == remote.LOCAL_ONLY
    assert remote.command_level("not.a.command") == remote.LOCAL_ONLY
    assert remote.command_level("playit.claim.start") == remote.OWNER
    assert remote.command_level("guild.servers.list") == remote.VIEWER  # alias normalized


def test_unknown_route_defaults_to_local_only(web) -> None:
    assert remote.classify(web, "GET", "/v1/nope", None)[0] == remote.LOCAL_ONLY
    assert remote.classify(web, "DELETE", "/v1/servers", None)[0] == remote.LOCAL_ONLY
    assert remote.classify(web, "GET", "/static/spa/index.html", None)[0] == remote.VIEWER


@pytest.mark.parametrize(
    "path,ok",
    [
        ("/v1/servers", True), ("/panel", True), ("/panel/dashboard", True), ("/static/spa/a.js", True),
        ("/v1/../x", False), ("//evil.com/v1/x", False), ("http://h/v1/x", False), ("/v1/%2e%2e/x", False),
        ("/health", False), ("/ws/servers/a/console", False), ("/v1/a b", False), ("/v1\\x", False),
        ("v1/servers", False), ("/panelx", False),
    ],
)
def test_path_validation(path, ok) -> None:
    assert remote.valid_path(path) is ok


# ------------------------------------------------------------------ execution


def test_viewer_reads_servers(agent) -> None:
    out = relay(agent, "GET", "/v1/servers", level="viewer")
    assert out["status"] == 200 and out["body"]["ok"] is True
    assert out["headers"]["content-type"].startswith("application/json")


def test_viewer_cannot_write(agent) -> None:
    out = relay(agent, "POST", "/v1/servers", level="viewer", body={"name": "x"})
    assert out["status"] == 403 and out["body"]["error"] == "forbidden"
    assert "owner" in out["body"]["reason"]
    out = relay(agent, "POST", "/v1/command", level="viewer", body={"command": "server.start"})
    assert out["status"] == 403 and out["body"]["needs"] == "operator"


def test_owner_still_refused_local_only(agent) -> None:
    out = relay(agent, "PUT", "/v1/agent/settings", body={"values": {"local.bind_port": 9000}})
    assert out["status"] == 403 and out["body"]["error"] == "local_only"
    out = relay(agent, "POST", "/v1/command", body={"command": "playit.secret", "params": {"secret": "x"}})
    assert out["status"] == 403 and out["body"]["error"] == "local_only"


def test_owner_command_runs_and_audit_names_remote_actor(agent) -> None:
    out = relay(agent, "POST", "/v1/command", body={"command": "node.status"})
    assert out["status"] == 200 and out["body"]["ok"] is True
    rows = [r for r in audit_lines(agent) if r["operation"] == "remote.relay"]
    assert rows and rows[-1]["actor_id"] == "remote:u1"
    assert rows[-1]["extra"] == {"method": "POST", "path": "/v1/command", "level": "owner", "ms": rows[-1]["extra"]["ms"]}
    assert "params" not in json.dumps(rows)  # metadata only, never bodies


def test_refusals_are_audited(agent) -> None:
    relay(agent, "PUT", "/v1/agent/settings", level="owner", body={"values": {}})
    row = audit_lines(agent)[-1]
    assert row["actor_id"] == "remote:u1" and row["result"] == "refused" and row["failure_reason"] == "local_only"


def test_actor_context_reaches_handlers(agent) -> None:
    rec = asyncio.run(agent.servers.create("s1", port=25599, download_jar=False))
    out = relay(agent, "PUT", f"/v1/servers/{rec.server_id}/settings", body={"values": {"auto_restart": True}})
    assert out["status"] == 200, out
    rows = [r for r in audit_lines(agent) if r["operation"] == "server.settings.update"]
    assert rows and rows[-1]["actor_id"] == "remote:u1"


def test_console_polling_route_for_ws_view(agent) -> None:
    rec = asyncio.run(agent.servers.create("s2", port=25598, download_jar=False))
    out = relay(agent, "GET", f"/v1/servers/{rec.server_id}/console", level="operator", query="after_seq=0&limit=300")
    assert out["status"] == 200 and "next_seq" in out["body"]["data"]
    assert relay(agent, "GET", f"/v1/servers/{rec.server_id}/console", level="viewer")["status"] == 403


def test_gate_off_is_remote_disabled(agent) -> None:
    agent.config.cloud.control_plane_enabled = False
    out = relay(agent, "GET", "/v1/servers", level="owner")
    assert out["relay_error"] == "remote_disabled"


def test_gate_reads_config_file_live(agent, tmp_path) -> None:
    cfg = tmp_path / "config.yaml"
    cfg.write_text("cloud:\n  control_plane_enabled: false\n", encoding="utf-8")
    remote._gate_cache["key"] = None
    assert relay(agent, "GET", "/v1/servers")["relay_error"] == "remote_disabled"
    cfg.write_text("cloud:\n  control_plane_enabled: true\n", encoding="utf-8")
    remote._gate_cache["key"] = None
    assert relay(agent, "GET", "/v1/servers")["status"] == 200


def test_bad_frames(agent) -> None:
    assert relay(agent, "GET", "/v1/../x")["relay_error"] == "bad_request"
    assert relay(agent, "TRACE", "/v1/servers")["relay_error"] == "bad_request"
    assert relay(agent, "GET", "/v1/servers", level="root")["relay_error"] == "bad_request"
    assert relay(agent, "GET", "/v1/servers", query="a#b")["relay_error"] == "bad_request"
    big = base64.b64encode(b"x" * (remote.MAX_REQUEST_BYTES + 1)).decode()
    assert relay(agent, "POST", "/v1/command", body=None, body_b64=big)["relay_error"] == "too_large"


def test_response_cap(agent, monkeypatch) -> None:
    monkeypatch.setattr(remote, "MAX_RESPONSE_BYTES", 10)
    assert relay(agent, "GET", "/v1/servers")["relay_error"] == "too_large"


def test_static_and_index_as_bytes(agent) -> None:
    out = relay(agent, "GET", "/panel/dashboard", level="viewer")
    assert out["status"] in (200, 503) and out["body_b64"]
    assert out["headers"]["content-type"].startswith("text/html")


def test_hashed_asset_gets_etag_and_cache_control(agent) -> None:
    from cultagent.web import STATIC_DIR

    asset = next((STATIC_DIR / "spa" / "assets").glob("*.css"))
    out = relay(agent, "GET", f"/static/spa/assets/{asset.name}", level="viewer", accept="bytes")
    assert out["status"] == 200 and out["headers"]["etag"]
    assert "immutable" in out["headers"]["cache-control"]


def test_policy_route_remote_and_local(agent, web) -> None:
    out = relay(agent, "GET", "/v1/remote/policy", level="operator")
    body = out["body"]
    assert body["remote"] is True and body["level"] == "operator" and body["enabled"] is True
    rows = {(r["method"], r["path"]): r for r in body["routes"]}
    assert rows[("PUT", "/v1/agent/settings")]["allowed"] is False
    assert "agent's PC" in rows[("PUT", "/v1/agent/settings")]["reason"]
    assert rows[("POST", "/v1/servers/{server_id}/backups")]["allowed"] is True
    assert rows[("PUT", "/v1/servers/{server_id}/config")]["reason"].startswith("Needs owner")
    cmds = {r["path"]: r for r in body["commands"]}
    assert cmds["playit.secret"]["allowed"] is False and cmds["server.start"]["allowed"] is True
    with TestClient(web, base_url=BASE) as client:
        local = client.get("/v1/remote/policy").json()
    assert local["remote"] is False and local["level"] == "local"


def test_claim_details_hidden_from_non_owner() -> None:
    data = {"network": {"details": {"claim_code": "abc", "claim_url": "u", "has_secret": False}}, "join": {"claim_url": "u", "port": 1}}
    out = remote.hide_claim(data)
    assert out == {"network": {"details": {"has_secret": False}}, "join": {"port": 1}}


def test_browser_guard_unchanged(web) -> None:
    with TestClient(web, base_url=BASE) as client:
        res = client.get("/v1/remote/policy", headers={"Origin": "https://evil.example"})
        assert res.status_code == 403
        res = client.get("/v1/servers", headers={"Host": "attacker.example:8720"})
        assert res.status_code == 403
        res = client.post("/v1/command", content=b"{}", headers={"Content-Type": "text/plain"})
        assert res.status_code == 415


def test_remote_actor_not_set_for_local_calls(agent, web) -> None:
    with TestClient(web, base_url=BASE) as client:
        client.post("/v1/command", json={"command": "node.status"})
    assert remote.remote_actor() is None


def test_realtime_dispatches_relay_frames(agent) -> None:
    sent: list[dict] = []

    async def run() -> None:
        rt = agent.realtime

        async def fake_send(payload):
            sent.append(payload)

        rt._ws_send = fake_send  # type: ignore[method-assign]
        await rt._handle_ws_message({
            "type": "relay.request", "request_id": "abc", "actor": {"user_id": "u9", "level": "viewer"},
            "method": "GET", "path": "/v1/servers", "query": "", "body": None, "accept": "json", "timeout_ms": 5000,
        })
        await asyncio.gather(*list(rt._relay_tasks))

    asyncio.run(run())
    assert sent and sent[0]["request_id"] == "abc" and sent[0]["status"] == 200
