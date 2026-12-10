"""Local API hardening (plan §2.3 S1/S2, P0.1): cross-origin, text/plain, Host, WS Origin."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from starlette.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

BASE = "http://127.0.0.1:8720"


@pytest.fixture
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("CULTAGENT_DATA_DIR", str(tmp_path / "data"))
    from cultagent.app import create_app
    from cultagent.web.app import create_web_app

    agent = create_app()
    agent.bootstrap_identity()
    with TestClient(create_web_app(agent), base_url=BASE) as test_client:
        test_client.agent = agent  # type: ignore[attr-defined]
        yield test_client


def _command(client, **kwargs):
    return client.post("/v1/command", **kwargs)


def test_same_origin_json_still_works(client) -> None:
    res = _command(
        client,
        json={"command": "node.status"},
        headers={"Origin": BASE},
    )
    assert res.status_code == 200 and res.json()["ok"] is True


def test_no_origin_json_cli_style_works(client) -> None:
    res = _command(client, json={"command": "node.status"})
    assert res.status_code == 200


def test_cross_origin_post_rejected(client) -> None:
    res = _command(
        client,
        json={"command": "node.status"},
        headers={"Origin": "https://evil.example"},
    )
    assert res.status_code == 403 and res.json()["error"] == "cross_origin"


def test_null_origin_rejected(client) -> None:
    res = _command(client, json={"command": "node.status"}, headers={"Origin": "null"})
    assert res.status_code == 403


def test_text_plain_simple_request_rejected(client) -> None:
    res = _command(
        client,
        content=json.dumps({"command": "server.console.execute"}),
        headers={"Content-Type": "text/plain"},
    )
    assert res.status_code == 415 and res.json()["error"] == "json_required"


def test_form_post_rejected(client) -> None:
    res = _command(client, data={"command": "node.status"})
    assert res.status_code == 415


def test_wrong_host_rejected_dns_rebinding(client) -> None:
    res = client.get("/v1/status", headers={"Host": "attacker.example:8720"})
    assert res.status_code == 403 and res.json()["error"] == "bad_host"
    res = client.get("/v1/status", headers={"Host": "localhost:8720"})
    assert res.status_code == 200


def test_body_actor_id_ignored(client) -> None:
    _command(
        client,
        json={
            "command": "server.refresh",
            "params": {"server_id": "srv_none"},
            "actor_id": "usr_owner_spoof",
        },
    )
    audit = client.agent.paths.audit_dir / "audit.jsonl"  # type: ignore[attr-defined]
    text = audit.read_text(encoding="utf-8")
    assert "usr_owner_spoof" not in text
    assert "local:panel" in text


def test_console_ws_foreign_origin_rejected(client) -> None:
    client.agent.servers.ensure()  # type: ignore[attr-defined]
    with pytest.raises(WebSocketDisconnect) as exc, client.websocket_connect(
        "/ws/servers/srv_x/console",
        headers={"Origin": "https://evil.example", "Host": "127.0.0.1:8720"},
    ) as ws:
        ws.receive_json()
    assert exc.value.code == 4403


def test_console_ws_same_origin_passes_guard(client) -> None:
    # Unknown server -> the route itself closes with 4404 (i.e. the guard let it through).
    with pytest.raises(WebSocketDisconnect) as exc, client.websocket_connect(
        "/ws/servers/srv_missing/console",
        headers={"Origin": BASE, "Host": "127.0.0.1:8720"},
    ) as ws:
        ws.receive_json()
    assert exc.value.code == 4404


def test_automation_routes_behind_guard(client) -> None:
    res = client.post(
        "/v1/servers/srv_x/automation/rules",
        json={"rule": {}},
        headers={"Origin": "https://evil.example"},
    )
    assert res.status_code == 403
    res = client.get("/v1/servers/srv_missing/automation")
    assert res.status_code == 404
