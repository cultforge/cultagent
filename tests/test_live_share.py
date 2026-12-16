"""Live share payload + primary gates."""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from cultagent.cloud.guild_payloads import build_live_body
from cultagent.cloud.live_share import (
    LiveSharePublisher,
    build_live_players_from_presence,
    clamp_live_interval,
)
from cultagent.cloud.client import CloudError, CultForgeClient
from cultagent.settings import CloudSection


def test_clamp_live_interval() -> None:
    assert clamp_live_interval(1) == 3.0
    assert clamp_live_interval(5) == 5.0
    assert clamp_live_interval(99) == 10.0


def test_build_live_body_empty_roster() -> None:
    body = build_live_body(
        workload_id="awlk_1",
        guild_server_id="gms_1",
        reported_state="running",
        minecraft_version="1.20.1",
        players=[],
        server_facet={"game_mode": "survival", "cheats": False, "loader": "forge"},
    )
    assert body["player_count"] == 0
    assert body["players"] == []
    assert body["workload_id"] == "awlk_1"
    assert body["guild_server_id"] == "gms_1"
    assert body["server_facet"]["game_mode"] == "survival"
    assert "secret" not in body.get("server_facet", {})


def test_build_live_body_allowlists_session_stats() -> None:
    body = build_live_body(
        workload_id="awlk_1",
        reported_state="running",
        players=[
            {
                "minecraft_name": "Steve",
                "minecraft_uuid": "u-1",
                "session_stats": {
                    "deaths": 2,
                    "playtime_seconds": 90,
                    "score_total": 9999,  # stripped
                },
                "position": {"x": 1.5, "y": 64, "z": -2},
            }
        ],
    )
    player = body["players"][0]
    assert player["session_stats"] == {"deaths": 2, "playtime_seconds": 90}
    assert player["position"]["x"] == 1.5


def test_build_live_players_from_presence() -> None:
    rows = build_live_players_from_presence(
        {
            "players": [
                {
                    "minecraft_name": "Alex",
                    "uuid": "u-2",
                    "joined_at": "2000-01-01T00:00:00Z",
                    "session_stats": {"deaths": 1},
                }
            ]
        }
    )
    assert rows[0]["minecraft_uuid"] == "u-2"
    assert rows[0]["session_stats"]["deaths"] == 1
    assert rows[0]["session_stats"]["playtime_seconds"] > 0


@pytest.mark.asyncio
async def test_post_guild_live_client() -> None:
    client = CultForgeClient(CloudSection())
    calls: list[tuple[str, str, dict[str, Any]]] = []

    async def fake_request(
        method: str,
        path: str,
        *,
        agent_token: str | None = None,
        user_jwt: str | None = None,
        json_body: dict[str, Any] | None = None,
        params: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        calls.append((method, path, json_body or {}))
        return {"ok": True}

    client._request = fake_request  # type: ignore[method-assign]
    await client.post_guild_live(
        "cagt_x",
        workload_id="awlk_1",
        guild_server_id="gms_1",
        reported_state="running",
        players=[],
    )
    assert calls[0][0] == "POST"
    assert calls[0][1] == "/v1/agent/guild/live"
    assert calls[0][2]["player_count"] == 0


@pytest.mark.asyncio
async def test_live_publisher_skips_non_primary() -> None:
    app = MagicMock()
    app.config.cloud.live_share_interval_seconds = 5
    app.bindings.active_bindings.return_value = [
        {
            "workload_id": "awlk_1",
            "scope": "guild",
            "guild_server_id": "gms_1",
            "local_server_id": "srv_1",
            "is_primary": False,
        }
    ]
    app.bindings.is_primary_binding = MagicMock(return_value=False)
    app.cloud_client.post_guild_live = AsyncMock()
    pub = LiveSharePublisher(app)
    result = await pub.flush("cagt_x")
    assert result["skipped"] >= 1
    assert result["posted"] == 0
    app.cloud_client.post_guild_live.assert_not_called()


@pytest.mark.asyncio
async def test_live_publisher_posts_empty_roster() -> None:
    app = MagicMock()
    app.config.cloud.live_share_interval_seconds = 5
    app.bindings.active_bindings.return_value = [
        {
            "workload_id": "awlk_1",
            "scope": "guild",
            "guild_server_id": "gms_1",
            "local_server_id": "srv_1",
            "is_primary": True,
        }
    ]
    app.bindings.is_primary_binding = MagicMock(return_value=True)
    app.servers.is_process_running = MagicMock(return_value=True)
    rec = MagicMock()
    rec.path = "."
    rec.minecraft_version = "1.20.1"
    rec.loader = "forge"
    rec.build_id = None
    rec.metadata = {}
    app.servers.get = AsyncMock(return_value=rec)
    app.metrics.collect = AsyncMock(return_value={"minecraft": {}})
    app.cloud_client.post_guild_live = AsyncMock(return_value={"ok": True})

    pub = LiveSharePublisher(app)
    result = await pub.flush("cagt_x")
    assert result["posted"] == 1
    kwargs = app.cloud_client.post_guild_live.await_args
    body = kwargs.kwargs.get("body") or {}
    assert body["player_count"] == 0
    assert body["players"] == []


@pytest.mark.asyncio
async def test_live_publisher_403_clear() -> None:
    app = MagicMock()
    app.config.cloud.live_share_interval_seconds = 5
    app.bindings.active_bindings.return_value = [
        {
            "workload_id": "awlk_1",
            "scope": "guild",
            "guild_server_id": "gms_1",
            "local_server_id": "srv_1",
            "is_primary": True,
        }
    ]
    app.bindings.is_primary_binding = MagicMock(return_value=True)
    app.servers.is_process_running = MagicMock(return_value=True)
    rec = MagicMock()
    rec.path = "."
    rec.minecraft_version = "1.20.1"
    rec.loader = "forge"
    rec.build_id = None
    rec.metadata = {}
    app.servers.get = AsyncMock(return_value=rec)
    app.metrics.collect = AsyncMock(return_value={})
    app.cloud_client.post_guild_live = AsyncMock(
        side_effect=CloudError("guild_not_verified", status_code=403)
    )
    pub = LiveSharePublisher(app)
    result = await pub.flush("cagt_x")
    assert result["errors"] == 1


def test_local_id_for_binding_prefers_workload_over_metadata() -> None:
    from cultagent.cloud.bindings import BindingCache

    cache = BindingCache()
    binding = {"workload_id": "awlk_1", "scope": "guild", "guild_server_id": "gms_1"}
    # Bound after creation: the catalog doesn't know gms_1, the workload does.
    assert cache.local_id_for_binding(binding, lambda _cloud: None) is None
    cache.workload_local["awlk_1"] = "srv_9"
    assert cache.local_id_for_binding(binding, lambda _cloud: None) == "srv_9"
    assert cache.local_id_for_binding({**binding, "local_server_id": "srv_1"}) == "srv_1"
    assert cache.local_id_for_binding({"scope": "personal", "personal_server_id": "ps_1"}, {"ps_1": "srv_p"}.get) == "srv_p"


@pytest.mark.asyncio
async def test_presence_reads_console_for_bound_server_and_personal() -> None:
    from cultagent.cloud.bindings import BindingCache
    from cultagent.cloud.control_plane import ControlPlane
    from cultagent.cloud.presence import get_presence_tracker

    cache = BindingCache()
    cache.bindings = [
        {"workload_id": "awlk_g", "scope": "guild", "guild_server_id": "gms_g", "is_primary": True},
        {"workload_id": "awlk_p", "scope": "personal", "personal_server_id": "ps_p", "is_primary": True},
    ]
    cache.workload_local = {"awlk_g": "srv_g", "awlk_p": "srv_p"}
    app = MagicMock()
    app.bindings = cache
    app.servers.resolve_local_id = MagicMock(return_value=None)  # metadata knows neither
    app.servers.is_process_running = MagicMock(return_value=True)
    lines = {
        "srv_g": [{"text": "[Server thread/INFO]: Steve joined the game"}],
        "srv_p": [{"text": "[Server thread/INFO]: Alex joined the game"}],
    }
    app.servers.console_read = AsyncMock(side_effect=lambda sid, **_: {"lines": lines.pop(sid, []), "seq": 1})
    app.servers.console_execute = AsyncMock()
    client = MagicMock()
    client.replace_guild_players = AsyncMock()
    client.append_guild_events = AsyncMock()
    cp = ControlPlane.__new__(ControlPlane)
    cp.app = app
    cp.client = client

    summary = await cp._sync_guild_presence("cagt_x")
    tracker = get_presence_tracker()
    assert summary["servers"] == 2
    assert tracker.snapshot("srv_g")["player_count"] == 1
    assert tracker.snapshot("srv_p")["player_count"] == 1
    client.replace_guild_players.assert_awaited_once()  # guild only


async def test_live_rows_get_gamemode_and_dimension_from_automation() -> None:
    rows = [{"player_uuid": "0123-abcd", "gamemode": "survival", "dim": "minecraft:the_nether"}]

    async def read(fn: Any) -> Any:
        return rows

    app = MagicMock()
    app.automation.runtimes = {"s1": MagicMock(store=MagicMock(read=read))}
    players: list[dict[str, Any]] = [
        {"minecraft_name": "Steve", "minecraft_uuid": "0123ABCD"},
        {"minecraft_name": "Alex", "minecraft_uuid": "ffff"},
    ]
    await LiveSharePublisher(app).add_automation_state("s1", players)
    assert players[0]["gamemode"] == "survival"
    assert players[0]["dimension"] == "minecraft:the_nether"
    assert "gamemode" not in players[1]
    await LiveSharePublisher(app).add_automation_state("missing", players)  # no runtime: no-op


def test_session_baselines_count_from_join(tmp_path: Any) -> None:
    import json

    from cultagent.cloud.player_stats import SessionBaselines

    uid = "0123456789abcdef0123456789abcdef"
    dashed = "01234567-89ab-cdef-0123-456789abcdef"
    stats_dir = tmp_path / "world" / "stats"
    stats_dir.mkdir(parents=True)

    def write(mined: int, zombies: int, deaths: int) -> None:
        doc = {"stats": {"minecraft:mined": {"minecraft:stone": mined},
                         "minecraft:custom": {"minecraft:mob_kills": zombies,
                                              "minecraft:deaths": deaths,
                                              "minecraft:walk_one_cm": 50000}}}
        (stats_dir / f"{dashed}.json").write_text(json.dumps(doc), encoding="utf-8")

    def rows() -> list[dict[str, Any]]:
        return [{"minecraft_name": "Steve", "minecraft_uuid": uid,
                 "session_stats": {"playtime_seconds": 60}}]

    presence = [{"minecraft_uuid": uid, "joined_at": "2026-12-16T10:00:00+00:00"}]
    sb = SessionBaselines()
    write(100, 5, 1)  # totals at join (saved at the last logout)
    first = rows()
    sb.apply("srv_1", str(tmp_path), first, presence)
    assert first[0]["session_stats"] == {
        "playtime_seconds": 60, "blocks_mined": 0, "items_crafted": 0, "kills_mobs": 0,
        "kills_players": 0, "deaths": 0, "distance_m": 0,
    }
    write(130, 7, 1)  # autosave mid-session
    later = rows()
    sb.apply("srv_1", str(tmp_path), later, presence)
    assert later[0]["session_stats"]["blocks_mined"] == 30
    assert later[0]["session_stats"]["kills_mobs"] == 2
    assert later[0]["session_stats"]["playtime_seconds"] == 60  # the presence value wins

    # Leave, then rejoin: a fresh baseline.
    sb.apply("srv_1", str(tmp_path), [], [])
    rejoin = rows()
    sb.apply("srv_1", str(tmp_path), rejoin,
             [{"minecraft_uuid": uid, "joined_at": "2026-12-16T12:00:00+00:00"}])
    assert rejoin[0]["session_stats"]["blocks_mined"] == 0
    # No usable uuid or server path: rows are left alone.
    bare = [{"minecraft_name": "Alex"}]
    sb.apply("srv_1", str(tmp_path), bare, [])
    sb.apply("srv_2", None, rows(), presence)
    assert bare == [{"minecraft_name": "Alex"}]
