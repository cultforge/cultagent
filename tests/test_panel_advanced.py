"""Panel advanced settings (agent config.yaml + per-server record) and embed headers."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml
from starlette.testclient import TestClient

BASE = "http://127.0.0.1:8720"


@pytest.fixture
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    cfg = tmp_path / "config.yaml"
    cfg.write_text("# my comment\nlocal:\n  bind_port: 8720\ncloud:\n  poll_interval_seconds: 15\n", encoding="utf-8")
    monkeypatch.setenv("CULTAGENT_CONFIG", str(cfg))
    monkeypatch.setenv("CULTAGENT_DATA_DIR", str(tmp_path / "data"))
    from cultagent.app import create_app
    from cultagent.web.app import create_web_app

    agent = create_app()
    agent.bootstrap_identity()
    with TestClient(create_web_app(agent), base_url=BASE) as test_client:
        test_client.agent = agent  # type: ignore[attr-defined]
        test_client.cfg = cfg  # type: ignore[attr-defined]
        yield test_client


def test_panel_html_frame_ancestors(client) -> None:
    res = client.get("/panel/dashboard")
    assert res.status_code in {200, 503}
    csp = res.headers["content-security-policy"]
    assert csp == "frame-ancestors 'self' http://tauri.localhost tauri://localhost http://127.0.0.1:8892 http://localhost:8892"
    assert "content-security-policy" not in client.get("/v1/status").headers


def test_root_redirect_keeps_embed_query(client) -> None:
    res = client.get("/?embed=1&theme=light", follow_redirects=False)
    assert res.status_code in {302, 307}
    assert res.headers["location"] == "/panel/dashboard?embed=1&theme=light"
    assert client.get("/", follow_redirects=False).headers["location"] == "/panel/dashboard"


def test_health_reports_version(client) -> None:
    from cultagent import __version__

    body = client.get("/health").json()
    assert body["service"] == "cultagent-local" and body["version"] == __version__


def test_agent_settings_roundtrip(client) -> None:
    res = client.get("/v1/agent/settings").json()
    assert res["config_path"] == str(client.cfg)
    keys = {s["key"] for s in res["specs"]}
    assert {"local.bind_port", "logging.level", "cloud.poll_interval_seconds"} <= keys
    spec = next(s for s in res["specs"] if s["key"] == "cloud.poll_interval_seconds")
    assert spec["default"] == 15 and spec["min"] == 5
    assert res["values"]["local.bind_port"] == 8720

    saved = client.put(
        "/v1/agent/settings",
        json={"values": {"cloud.poll_interval_seconds": 30, "automation.missions.guild_source": "off"}},
    )
    assert saved.status_code == 200, saved.text
    body = saved.json()
    assert body["saved"] == ["automation.missions.guild_source", "cloud.poll_interval_seconds"]
    assert "cloud.poll_interval_seconds" in body["restart_required"]
    data = yaml.safe_load(client.cfg.read_text(encoding="utf-8"))
    assert data["cloud"]["poll_interval_seconds"] == 30
    assert data["local"]["bind_port"] == 8720  # untouched keys stay
    assert data["automation"]["missions"]["guild_source"] == "off"
    assert "# my comment" in client.cfg.with_name("config.yaml.bak").read_text(encoding="utf-8")
    assert body["values"]["cloud.poll_interval_seconds"] == 30


@pytest.mark.parametrize(
    "values, message",
    [
        ({"cloud.poll_interval_seconds": 2}, "between 5 and 3600"),
        ({"local.bind_port": "abc"}, "expected a whole number"),
        ({"logging.level": "LOUD"}, "must be one of"),
        ({"local.bind_host": "0.0.0.0"}, "unknown or read-only"),
        ({"servers.java_path": "Z:/nope/java.exe"}, "no file at"),
        ({"cloud.realtime_enabled": "yes"}, "expected on/off"),
        ({}, "no changes"),
    ],
)
def test_agent_settings_validation(client, values, message) -> None:
    before = client.cfg.read_text(encoding="utf-8")
    res = client.put("/v1/agent/settings", json={"values": values})
    assert res.status_code == 400 and message in res.json()["error"]
    assert client.cfg.read_text(encoding="utf-8") == before


def _make_server(client) -> str:
    res = client.post("/v1/servers", json={"name": "adv", "loader": "vanilla", "minecraft_version": "1.20.1"})
    assert res.status_code == 200, res.text
    return res.json()["data"]["server_id"]


def test_server_settings_roundtrip(client, fake_javas) -> None:
    sid = _make_server(client)
    res = client.get(f"/v1/servers/{sid}/settings").json()
    assert res["values"]["stop_command"] == "stop"
    assert {s["key"] for s in res["specs"]} == {
        "auto_start", "crash_detection", "auto_restart", "stop_command", "shutdown_timeout_seconds", "java_path",
    }
    java = fake_javas("jdk-17", "17.0.12")
    saved = client.put(
        f"/v1/servers/{sid}/settings",
        json={"values": {"auto_restart": False, "stop_command": "/end", "shutdown_timeout_seconds": 120, "java_path": java}},
    )
    assert saved.status_code == 200, saved.text
    record = client.get(f"/v1/servers/{sid}/settings").json()["values"]
    assert record["auto_restart"] is False and record["stop_command"] == "end"
    assert record["shutdown_timeout_seconds"] == 120 and record["java_path"] == java


@pytest.mark.parametrize(
    "values, message",
    [
        ({"shutdown_timeout_seconds": 1}, "between 5 and 900"),
        ({"stop_command": "stop\nop me"}, "one line"),
        ({"stop_command": "/"}, "cannot be empty"),
        ({"execution_command": "calc.exe"}, "unknown or read-only"),
        ({"port": 1}, "unknown or read-only"),
    ],
)
def test_server_settings_validation(client, values, message) -> None:
    sid = _make_server(client)
    res = client.put(f"/v1/servers/{sid}/settings", json={"values": values})
    assert res.status_code == 400 and message in res.json()["error"]


def test_server_settings_unknown_server(client) -> None:
    assert client.get("/v1/servers/nope/settings").status_code == 404


def test_network_advanced_configures_playit_without_switching(client) -> None:
    def use(**params):
        return client.post("/v1/command", json={"command": "network.use", "params": params}).json()

    res = use(target_provider="playit", target_host="127.0.0.1", target_port=25570, auto_start=True)
    assert res["ok"] is True, res
    net = res["data"]
    assert net["active"] == "direct"  # configured, not switched
    playit = net["playit"]["details"]
    assert playit["target_port"] == 25570 and playit["auto_start"] is True
    assert client.agent.network.playit.load_state()["target_port"] == 25570

    bad = use(target_provider="playit", target_port=70000)
    assert bad["ok"] is False and "between 1 and 65535" in bad["error"]
    bad = use(target_provider="playit", binary_path="Z:/missing/playit.exe")
    assert bad["ok"] is False and "no playit binary" in bad["error"]


def test_server_java_choice(client, fake_javas) -> None:
    sid = _make_server(client)  # Minecraft 1.20.1 needs Java 17+
    j8 = fake_javas("jre-8", "1.8.0_402")
    j21 = fake_javas("jdk-21", "21.0.5")
    tool = fake_javas("tool", None)

    def put(value):
        return client.put(f"/v1/servers/{sid}/settings", json={"values": {"java_path": value}})

    res = put(j8)
    assert res.status_code == 400 and "requires Java 17+" in res.json()["error"]
    res = put(tool)
    assert res.status_code == 400 and "not a working Java" in res.json()["error"]
    assert put(j21).status_code == 200

    info = client.get(f"/v1/java?server_id={sid}").json()
    assert [r["major"] for r in info["runtimes"]] == [21, 8]
    server = info["server"]
    assert server["required_major"] == 17 and server["running"] is None
    assert server["next_start"]["source"] == "server" and server["next_start"]["java"]["major"] == 21
    assert server["auto"]["java"]["major"] == 21

    assert put("auto").json()["values"]["java_path"] == ""
    assert client.get("/v1/java?server_id=nope").status_code == 404


def test_agent_default_java_applies_without_restart(client, fake_javas) -> None:
    j17 = fake_javas("jdk-17", "17.0.12")
    res = client.put("/v1/agent/settings", json={"values": {"servers.java_path": j17}})
    assert res.status_code == 200, res.text
    assert res.json()["restart_required"] == []
    assert client.agent.servers.default_java_path == j17
    assert client.get("/v1/java").json()["default"] == j17
