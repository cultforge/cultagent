"""Tests for agent bindings cache and unified build client paths."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from cultagent.app import CultAgentApp
from cultagent.cloud.bindings import BindingCache, agent_mode
from cultagent.cloud.client import CultForgeClient
from cultagent.identity import AgentIdentity, AgentStatus
from cultagent.settings import AgentConfig, CloudSection


def test_agent_mode_personal_vs_guild() -> None:
    personal = AgentIdentity(node_id="anode_1", guild_id=None)
    guild = AgentIdentity(node_id="anode_2", guild_id="gld_x")
    assert agent_mode(personal) == "personal"
    assert agent_mode(guild) == "guild"


@pytest.mark.asyncio
async def test_binding_cache_refresh_and_lookup() -> None:
    cache = BindingCache()

    async def fake_bindings(token: str) -> dict[str, Any]:
        assert token == "cagt_test"
        return {
            "data": [
                {
                    "id": "cagb_1",
                    "scope": "guild",
                    "guild_server_id": "srv_a",
                    "workload_id": "awlk_1",
                    "revoked_at": None,
                }
            ]
        }

    async def fake_servers(token: str, *, limit: int = 100) -> dict[str, Any]:
        return {
            "data": [
                {
                    "binding": {"id": "cagb_1", "scope": "guild"},
                    "server": {
                        "id": "srv_a",
                        "effective_address": "play.example.com",
                        "effective_port": 25565,
                    },
                }
            ]
        }

    client = CultForgeClient(CloudSection())
    client.list_bindings = fake_bindings  # type: ignore[method-assign]
    client.list_agent_servers = fake_servers  # type: ignore[method-assign]

    identity = AgentIdentity(node_id="anode_1", guild_id="gld_x", status=AgentStatus.ONLINE)
    summary = await cache.refresh(client, "cagt_test", identity=identity)
    assert summary["mode"] == "guild"
    assert summary["bindings"] == 1
    assert summary["servers"] == 1

    binding = cache.binding_for_workload("awlk_1")
    assert binding is not None
    assert binding["guild_server_id"] == "srv_a"
    assert cache.is_bound("srv_a")


@pytest.mark.asyncio
async def test_binding_cache_drops_foreign_node_bindings() -> None:
    cache = BindingCache()

    async def fake_bindings(token: str) -> dict[str, Any]:
        return {
            "data": [
                {
                    "id": "cagb_mine",
                    "node_id": "anode_me",
                    "scope": "guild",
                    "guild_server_id": "srv_mine",
                    "workload_id": "awlk_mine",
                },
                {
                    "id": "cagb_friend",
                    "node_id": "anode_friend",
                    "scope": "guild",
                    "guild_server_id": "srv_friend",
                    "workload_id": "awlk_friend",
                },
            ]
        }

    async def fake_servers(token: str, *, limit: int = 100) -> dict[str, Any]:
        return {"data": []}

    client = CultForgeClient(CloudSection())
    client.list_bindings = fake_bindings  # type: ignore[method-assign]
    client.list_agent_servers = fake_servers  # type: ignore[method-assign]

    identity = AgentIdentity(
        node_id="anode_me",
        cloud_node_id="anode_me",
        guild_id="gld_x",
        status=AgentStatus.ONLINE,
    )
    summary = await cache.refresh(client, "cagt_test", identity=identity)
    assert summary["bindings"] == 1
    assert summary.get("bindings_foreign_dropped") == 1
    assert cache.is_bound("srv_mine")
    assert not cache.is_bound("srv_friend")
    assert cache.binding_for_workload("awlk_friend") is None


@pytest.mark.asyncio
async def test_builds_search_fallback_to_guild(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    config = AgentConfig()
    config.agent.data_dir = str(tmp_path / "data")
    app = CultAgentApp(config)
    app.bootstrap_identity()

    calls: list[str] = []

    async def fake_search(*args: Any, **kwargs: Any) -> dict[str, Any]:
        calls.append("search")
        raise Exception("use CloudError")  # noqa: TRY002

    async def fake_guild_list(token: str, *, limit: int = 50) -> dict[str, Any]:
        calls.append("guild")
        return {"data": [{"id": "bld_1", "name": "Guild Pack"}]}

    from cultagent.cloud.client import CloudError

    async def fake_search_err(*args: Any, **kwargs: Any) -> dict[str, Any]:
        calls.append("search")
        raise CloudError("not found", status_code=404)

    app.cloud_client.search_builds = fake_search_err  # type: ignore[method-assign]
    app.cloud_client.list_guild_builds = fake_guild_list  # type: ignore[method-assign]

    # Patch token
    from cultagent.identity import AgentCredentials

    app.identity_store.save_credentials(AgentCredentials(agent_token="cagt_x"))

    builds = await app.builds.list_builds(limit=10)
    assert calls == ["search", "guild"]
    assert builds[0]["id"] == "bld_1"


@pytest.mark.asyncio
async def test_ensure_bound_creates_local_using_cloud_id(tmp_path: Path) -> None:
    config = AgentConfig()
    config.agent.data_dir = str(tmp_path / "data")
    app = CultAgentApp(config)
    app.bootstrap_identity()
    app.bindings.mode = "guild"
    app.bindings.bindings = [
        {
            "id": "cagb_1",
            "scope": "guild",
            "guild_server_id": "srv_1hAMv7Fw",
            "workload_id": "awlk_1",
            "revoked_at": None,
        }
    ]
    app.bindings.servers = [{"id": "srv_1hAMv7Fw", "name": "AdAstra"}]

    first = await app.control_plane._ensure_bound_locals()  # noqa: SLF001
    assert first["created"] == ["srv_1hAMv7Fw"]
    record = await app.servers.get("srv_1hAMv7Fw")
    assert record is not None
    assert record.name == "AdAstra"
    assert record.metadata.get("guild_server_id") == "srv_1hAMv7Fw"

    second = await app.control_plane._ensure_bound_locals()  # noqa: SLF001
    assert second["created"] == []
    assert "srv_1hAMv7Fw" in second["already"]

    status = await app.dispatch("server.status", resource_id="srv_1hAMv7Fw")
    assert status["ok"] is True
    assert status["data"]["server_id"] == "srv_1hAMv7Fw"
    assert status["data"]["state"] in {"stopped", "unknown"}


@pytest.mark.asyncio
async def test_ensure_bound_copies_build_id(tmp_path: Path) -> None:
    config = AgentConfig()
    config.agent.data_dir = str(tmp_path / "data")
    app = CultAgentApp(config)
    app.bootstrap_identity()
    app.bindings.mode = "guild"
    app.bindings.bindings = [
        {
            "id": "cagb_1",
            "scope": "guild",
            "guild_server_id": "srv_1hAMv7Fw",
            "workload_id": "awlk_1",
            "revoked_at": None,
        }
    ]
    app.bindings.servers = [
        {
            "id": "srv_1hAMv7Fw",
            "name": "AdAstra",
            "build_id": "bld_pack",
            "loader": "neoforge",
            "minecraft_version": "1.21.1",
        }
    ]

    await app.control_plane._ensure_bound_locals()  # noqa: SLF001
    record = await app.servers.get("srv_1hAMv7Fw")
    assert record is not None
    assert record.build_id == "bld_pack"
    assert record.loader == "neoforge"
    assert record.minecraft_version == "1.21.1"
    assert record.metadata.get("build_id") == "bld_pack"

    # Second pass still syncs if the cloud row gains a build later
    app.bindings.servers[0]["build_id"] = "bld_pack2"
    await app.control_plane._ensure_bound_locals()  # noqa: SLF001
    record = await app.servers.get("srv_1hAMv7Fw")
    assert record is not None
    assert record.build_id == "bld_pack2"


@pytest.mark.asyncio
async def test_start_installs_missing_jar(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = AgentConfig()
    config.agent.data_dir = str(tmp_path / "data")
    app = CultAgentApp(config)
    app.bootstrap_identity()
    record = await app.servers.create("AdAstra", server_id="srv_1hAMv7Fw")
    record.build_id = "bld_pack"
    await app.servers.update_record(record)

    installed: list[str] = []

    async def fake_install(build_id: str, server_id: str, **kwargs: Any) -> dict[str, Any]:
        installed.append(build_id)
        assert server_id == "srv_1hAMv7Fw"
        return {"ok": True, "build_id": build_id}

    started: list[dict[str, Any]] = []

    async def fake_start(server_id: str) -> dict[str, Any]:
        started.append({"server_id": server_id})
        return {"server_id": server_id, "state": "starting"}

    monkeypatch.setattr(
        "cultagent.commands.handlers.jar_present", lambda _record: False
    )
    app.builds.install_to_server = fake_install  # type: ignore[method-assign]
    app.servers.start = fake_start  # type: ignore[method-assign]

    result = await app.dispatch(
        "server.start",
        resource_id="srv_1hAMv7Fw",
        params={"accept_eula": True},
    )
    assert result["ok"] is True
    assert installed == ["bld_pack"]
    # accept_eula is ignored: only server.eula.accept may accept the EULA.
    assert started == [{"server_id": "srv_1hAMv7Fw"}]


# --- 0.2.9: which local server a cloud server runs on ---


def _bound_app(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, scope: str = "guild"):
    """App whose API knows one binding (cloud srv_cloud, workload wl_1) and nothing else."""
    config = AgentConfig()
    config.agent.data_dir = str(tmp_path / "data")
    app = CultAgentApp(config)
    app.bootstrap_identity()
    app.bindings.mode = scope
    app.bindings.bindings = [
        {"id": "cagb_1", "scope": scope, f"{scope}_server_id": "srv_cloud", "workload_id": "wl_1"}
    ]
    app.bindings.servers = [{"id": "srv_cloud", "name": "AdAstra"}]
    sent: dict[str, list[Any]] = {"reports": [], "results": []}

    async def report(_token: str, reports: list[dict[str, Any]]) -> dict[str, Any]:
        sent["reports"].append({r["workload_id"]: r for r in reports})
        return {}

    async def result(_token: str, command_id: str, *, success: bool, result: Any) -> dict[str, Any]:
        sent["results"].append((success, result))
        return {}

    async def nothing(*_a: Any, **_k: Any) -> dict[str, Any]:
        return {}

    client = app.cloud_client
    monkeypatch.setattr(client, "report_workloads", report)
    monkeypatch.setattr(client, "report_command_result", result)
    for name in ("upsert_guild_runtime", "upsert_personal_runtime"):
        monkeypatch.setattr(client, name, nothing)
    return app, sent


@pytest.mark.asyncio
@pytest.mark.parametrize("scope", ["guild", "personal"])
async def test_reports_carry_local_id_for_every_bound_workload(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, scope: str
) -> None:
    app, sent = _bound_app(tmp_path, monkeypatch, scope=scope)
    plane = app.control_plane
    await plane._ensure_bound_locals()  # noqa: SLF001
    # The API row has no local id yet, and then the workload is missing from the poll.
    await plane._sync_workloads("t", [{"id": "wl_1", "desired_state": "stopped"}])  # noqa: SLF001
    await plane._sync_workloads("t", [])  # noqa: SLF001
    for reports in sent["reports"]:
        assert reports["wl_1"]["local_server_id"] == "srv_cloud"
        assert reports["wl_1"]["reported_state"] == "stopped"


@pytest.mark.asyncio
async def test_bound_after_creation_reuses_the_local_server(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app, _sent = _bound_app(tmp_path, monkeypatch)
    plane = app.control_plane
    mine = await app.servers.create("Mine", server_id="srv_mine")
    plane._learn_locals([{"id": "wl_1", "local_server_id": "srv_mine"}])  # noqa: SLF001
    assert (await plane._ensure_bound_locals())["created"] == []  # noqa: SLF001
    assert [s.server_id for s in await app.servers.list_servers()] == [mine.server_id]
    # Guild missions look servers up in both directions; bindings carry no local id.
    from cultagent.automation.missions.guild import GuildMissionSync

    assert app.bindings.local_server_id_for("srv_cloud") == "srv_mine"
    holder = type("Sync", (), {"app": app})()
    assert GuildMissionSync._binding_for_local(holder, "srv_mine")["id"] == "cagb_1"  # noqa: SLF001

    # Rebound to another local server: the first one stops answering to the cloud id.
    await app.servers.create("Other", server_id="srv_other")
    plane._learn_locals([{"id": "wl_1", "local_server_id": "srv_other"}])  # noqa: SLF001
    await plane._ensure_bound_locals()  # noqa: SLF001
    assert app.servers.resolve_local_id("srv_cloud") == "srv_other"

    # That server is deleted: the remembered id is not used any more.
    await app.servers.remove("srv_other")
    plane._learn_locals([])  # noqa: SLF001
    assert plane._local_for(app.bindings.bindings[0]) is None  # noqa: SLF001


@pytest.mark.asyncio
@pytest.mark.parametrize("payload", [
    {"server_id": "srv_cloud"},
    {"local_server_id": "srv_cloud", "server_id": "srv_cloud", "workload_id": "wl_1"},
    {"local_server_id": "srv_mine"},
    {"local_server_id": "srv_deleted", "workload_id": "wl_1"},
    {"workload_id": "wl_1"},
])
async def test_commands_find_the_server_by_any_id(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, payload: dict[str, Any]
) -> None:
    app, sent = _bound_app(tmp_path, monkeypatch)
    await app.servers.create("Mine", server_id="srv_mine")
    app.bindings.workload_local["wl_1"] = "srv_mine"
    await app.control_plane._execute_command(  # noqa: SLF001
        "t", {"id": "c1", "action": "server.status", "payload": payload}
    )
    success, result = sent["results"][0]
    assert success and result["data"]["server_id"] == "srv_mine"


@pytest.mark.asyncio
async def test_command_for_a_server_bound_a_moment_ago_and_for_an_unknown_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app, sent = _bound_app(tmp_path, monkeypatch)
    rows, app.bindings.bindings = app.bindings.bindings, []

    async def refresh(*_a: Any, **_k: Any) -> dict[str, Any]:
        app.bindings.bindings = rows
        return {}

    monkeypatch.setattr(app.bindings, "refresh", refresh)
    run = app.control_plane._execute_command  # noqa: SLF001
    await run("t", {"id": "c1", "action": "server.status", "payload": {"workload_id": "wl_1"}})
    assert sent["results"][0][0] is True
    await run("t", {"id": "c2", "action": "server.start", "payload": {"server_id": "srv_nope"}})
    success, result = sent["results"][1]
    assert success is False
    assert "srv_nope" in result["error"] and "not found on this agent" in result["error"]


@pytest.mark.asyncio
async def test_default_stopped_state_never_stops_a_running_server(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from types import SimpleNamespace

    app, sent = _bound_app(tmp_path, monkeypatch)
    await app.control_plane._ensure_bound_locals()  # noqa: SLF001
    calls: list[str] = []

    async def status(_sid: str) -> Any:
        return SimpleNamespace(state=SimpleNamespace(value="running"), pid=1, name="AdAstra")

    async def stop(_sid: str) -> None:
        calls.append("stop")

    async def restart(_sid: str) -> None:
        calls.append("restart")

    monkeypatch.setattr(app.servers, "status", status)
    monkeypatch.setattr(app.servers, "stop", stop)
    monkeypatch.setattr(app.servers, "restart", restart)

    async def poll(desired: str) -> dict[str, Any]:
        await app.control_plane._sync_workloads(  # noqa: SLF001
            "t", [{"id": "wl_1", "desired_state": desired, "local_server_id": "srv_cloud"}]
        )
        return sent["reports"][-1]["wl_1"]

    await poll("stopped")
    await poll("stopped")
    assert calls == [], "bound servers start out as 'stopped' in the cloud"
    assert (await poll("restart"))["ack_desired"] is True
    await poll("running")
    await poll("stopped")
    assert calls == ["restart", "stop"], "a real change is still followed"
