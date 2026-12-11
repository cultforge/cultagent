"""Guild missions with the cloud mocked by httpx.MockTransport (plan §5.2, §7.1).

The cloud contract is proposed, not agreed: these tests pin the agent side of it.
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from cultagent.automation.missions import repo
from cultagent.automation.missions.api import missions_approve
from cultagent.automation.missions.guild import GuildMissionSync
from cultagent.automation.missions.service import MissionService
from cultagent.automation.testing import FakeBridge
from cultagent.cloud.bindings import BindingCache
from cultagent.cloud.client import CultForgeClient
from cultagent.settings import CloudSection

from .conftest import STEVE, make_runtime

GUILD = "gld_1"


def gm(n: int, **over: Any) -> dict[str, Any]:
    doc = {
        "mission_id": f"guild:{GUILD}:gm{n}",
        "guild_id": GUILD,
        "guild_server_ids": ["gs_A", "gs_B"],
        "revision": 1,
        "title": f"Guild mission {n}",
        "assignment": {"mode": "auto"},
        "window": {"duration": "48h"},
        "objectives": [
            {"event": "block_broken", "match": {"block": "minecraft:iron_ore"}, "count": 3}
        ],
        "rewards": [{"give_items": {"items": [{"item": "minecraft:iron_ingot", "count": 4}]}}],
    }
    doc.update(over)
    return doc


class StubPlanner:
    """Valuation only (the real planner provides value_items/rarity_of)."""

    def __init__(self, values: dict[str, float] | None = None) -> None:
        self.values = values or {"minecraft:iron_ingot": 32.0, "minecraft:diamond": 1024.0}

    async def value_items(self, item_ids):
        return {i: {"value": self.values.get(i), "method": "seed"} for i in item_ids}

    def rarity_of(self, value: float) -> str:
        return "rare" if value > 500 else "common"

    async def on_player_join(self, _uuid):
        return None

    async def on_assignment_resolved(self, *_a):
        return None

    async def stop(self):
        return None


class Cloud:
    """MockTransport handler recording requests; responses are programmable."""

    def __init__(self) -> None:
        self.requests: list[tuple[str, str, Any]] = []
        self.get_response: tuple[int, Any] = (404, {"detail": "not found"})
        self.post_status: int = 200

    def __call__(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content) if request.content else None
        self.requests.append((request.method, request.url.path, body))
        if request.method == "GET":
            status, payload = self.get_response
            return httpx.Response(status, json=payload)
        return httpx.Response(self.post_status, json={"ok": self.post_status < 400})


@pytest.fixture
async def env(tmp_path: Path):
    cloud = Cloud()
    client = CultForgeClient(CloudSection())
    client._http = httpx.AsyncClient(transport=httpx.MockTransport(cloud))
    bindings = BindingCache()
    bindings.bindings = [
        {"id": "b1", "scope": "guild", "guild_server_id": "gs_A", "local_server_id": "srv_test",
         "is_primary": True},
        {"id": "b2", "scope": "guild", "guild_server_id": "gs_B", "local_server_id": "srv_b",
         "is_primary": False},
    ]
    identity = SimpleNamespace(guild_id=GUILD, node_id="node_1", cloud_node_id="cn_1")
    app = SimpleNamespace(
        identity_store=SimpleNamespace(
            load_credentials=lambda: SimpleNamespace(token="agt_tok"),
            load_identity=lambda: identity,
        ),
        bindings=bindings,
        cloud_client=client,
    )
    prefs: dict[str, dict[str, Any]] = {
        "srv_test": {"enabled": True, "guild_source": "auto"},
        "srv_b": {"enabled": True, "guild_source": "auto"},
    }

    async def get(server_id):
        return SimpleNamespace(metadata={"automation": prefs.get(server_id, {})})

    runtimes = {}
    services = {}
    for sid in ("srv_test", "srv_b"):
        rt = await make_runtime(tmp_path, sid)
        rt.planner = StubPlanner()
        services[sid] = MissionService(rt, rt.settings.missions)
        await services[sid].start()
        runtimes[sid] = rt
    audits: list[dict] = []

    async def audit(**kw):
        audits.append(kw)

    sync = GuildMissionSync(
        runtimes["srv_test"].settings,
        state_file=tmp_path / "guild_missions.json",
        runtimes=runtimes,
        servers=SimpleNamespace(get=get),
        app=app,
        audit=audit,
    )
    ns = SimpleNamespace(
        cloud=cloud, sync=sync, runtimes=runtimes, services=services, prefs=prefs, app=app,
        audits=audits, identity=identity,
    )
    yield ns
    for rt in runtimes.values():
        await rt.stop()
    await client.aclose()


async def missions_of(runtime) -> dict[str, dict]:
    rows = await runtime.store.read(repo.list_missions, None)
    return {r["mission_id"]: r for r in rows}


async def test_gating_and_policy(env) -> None:
    docs = [
        gm(1),
        gm(2, guild_id="gld_other", mission_id="guild:gld_other:x"),
        gm(3, rewards=[{"run_command": {"command": "give {player} minecraft:diamond 64"}}]),
        gm(4, rewards=[{"give_items": {"items": [{"item": "minecraft:command_block"}]}}]),
        gm(5, objectives=[{"event": "player_death", "count": 1}]),
        gm(6, rewards=[{"teleport": {"x": 0, "y": 80, "z": 0}}]),
    ]
    out = await env.sync.apply_desired(1, docs)
    rejected = {r["mission_id"]: r["reason"] for r in out["rejected"]}
    assert rejected["guild:gld_other:x"] == "foreign_guild"
    assert rejected[f"guild:{GUILD}:gm5"] == "unsupported_objective"
    test_missions = await missions_of(env.runtimes["srv_test"])
    assert test_missions[f"guild:{GUILD}:gm1"]["state"] == "active"
    assert test_missions[f"guild:{GUILD}:gm1"]["meta"]["reward_value"] == 128.0
    assert test_missions[f"guild:{GUILD}:gm3"]["state_reason"] == "policy_rejected:cloud_commands"
    assert test_missions[f"guild:{GUILD}:gm4"]["state_reason"] == "policy_rejected:denylisted_item"
    assert test_missions[f"guild:{GUILD}:gm6"]["state_reason"] == "policy_rejected:reward_kind"
    # srv_b is bound through a non-primary binding: zero missions, zero rewards.
    assert await missions_of(env.runtimes["srv_b"]) == {}
    assert env.audits and env.audits[-1]["operation"] == "automation.guild_missions.sync"


async def test_cloud_commands_allowed_only_with_opt_in(env) -> None:
    env.prefs["srv_test"]["allow_cloud_commands"] = True
    doc = gm(3, rewards=[{"run_command": {"command": "effect give {player} minecraft:speed 30"}}])
    await env.sync.apply_desired(1, [doc])
    assert (await missions_of(env.runtimes["srv_test"]))[doc["mission_id"]]["state"] == "active"


async def test_stale_version_ignored_and_removal_withdraws(env) -> None:
    await env.sync.apply_desired(5, [gm(1), gm(2)])
    out = await env.sync.apply_desired(4, [])
    assert out["ignored"] == "stale_version"
    await env.sync.apply_desired(6, [gm(2)])
    missions = await missions_of(env.runtimes["srv_test"])
    assert missions[f"guild:{GUILD}:gm1"]["state"] == "withdrawn"
    assert missions[f"guild:{GUILD}:gm2"]["state"] == "active"
    # The version survives a restart of the sync object.
    again = GuildMissionSync(
        env.sync.settings,
        state_file=env.sync.state_file,
        runtimes=env.runtimes,
        servers=env.sync.servers,
        app=env.app,
    )
    assert again.version == 6


def _ctx(env, mission_id: str):
    async def require_runtime(_sid):
        return env.runtimes["srv_test"]

    async def record(**_kw):
        return None

    return SimpleNamespace(
        params={"server_id": "srv_test", "mission_id": mission_id},
        resource_id=None,
        actor_id="usr_owner",
        app=SimpleNamespace(
            automation=SimpleNamespace(require_runtime=require_runtime),
            audit=SimpleNamespace(record=record),
            servers=SimpleNamespace(resolve_local_id=lambda sid: sid),
        ),
    )


async def test_owner_approval_flow_and_reward_change_needs_reapproval(env) -> None:
    env.prefs["srv_test"]["guild_source"] = "approve"
    rt = env.runtimes["srv_test"]
    fake = FakeBridge("srv_test", "t")
    await fake.attach_inprocess(rt)
    fake.join(STEVE)
    await env.sync.apply_desired(1, [gm(1)])
    mid = f"guild:{GUILD}:gm1"
    assert (await missions_of(rt))[mid]["state"] == "pending_approval"
    await fake.settle()
    assert await env.services["srv_test"].open_count(STEVE) == 0  # nothing before approval
    await missions_approve(_ctx(env, mid))
    assert (await missions_of(rt))[mid]["state"] == "active"
    assert await env.services["srv_test"].open_count(STEVE) == 1  # online player assigned
    # Same rewards in a newer version: stays approved.
    await env.sync.apply_desired(2, [gm(1, title="Renamed")])
    assert (await missions_of(rt))[mid]["state"] == "active"
    # Bigger rewards: approval is bound to the reward bundle.
    richer = gm(1, rewards=[{"give_items": {"items": [{"item": "minecraft:iron_ingot", "count": 9}]}}])
    await env.sync.apply_desired(3, [richer])
    assert (await missions_of(rt))[mid]["state"] == "pending_approval"
    assert await env.services["srv_test"].open_count(STEVE) == 0  # open assignment withdrawn


async def test_reward_over_cap_modes(env) -> None:
    settings = env.sync.settings
    big = gm(7, rewards=[{"give_items": {"items": [{"item": "minecraft:diamond", "count": 64}]}}])
    settings.missions.reward_over_cap = "reject"
    await env.sync.apply_desired(1, [big])
    rows = await missions_of(env.runtimes["srv_test"])
    assert rows[big["mission_id"]]["state_reason"] == "policy_rejected:reward_over_cap"
    settings.missions.reward_over_cap = "clamp"
    await env.sync.apply_desired(2, [big])
    loaded = await env.runtimes["srv_test"].store.read(repo.load_mission, big["mission_id"])
    mission, row = loaded
    assert row["state"] == "active"
    assert mission.reward_items()["minecraft:diamond"] == 4  # 4096 cap / 1024 per diamond
    settings.missions.reward_over_cap = "approve"


async def test_progress_reports_are_idempotent_batches(env) -> None:
    rt = env.runtimes["srv_test"]
    env.sync.capability = "supported"
    fake = FakeBridge("srv_test", "t", force_save=True)
    await fake.attach_inprocess(rt)
    await env.sync.apply_desired(1, [gm(1)])
    fake.join(STEVE)
    for _ in range(3):
        fake.break_block(STEVE, "minecraft:iron_ore")
    await fake.settle()
    env.cloud.post_status = 500
    first = await env.sync.flush_reports()
    assert first["failed"] == 1
    posted = [b for m, p, b in env.cloud.requests if m == "POST"]
    env.cloud.post_status = 200
    second = await env.sync.flush_reports()
    assert second["sent"] >= 1
    posted = [b for m, p, b in env.cloud.requests if m == "POST"]
    assert posted[0]["batch_id"] == posted[1]["batch_id"]  # retried with the same id
    assert posted[1]["guild_server_id"] == "gs_A" and posted[1]["binding_id"] == "b1"
    states = [i["state"] for b in posted[1:] for i in b["items"]]
    assert "completed" in states
    assert all(set(i) <= {"kind", "mission_id", "revision", "player_uuid", "player_name", "state",
                          "at", "progress", "completed_at", "reward_status"}
               for b in posted for i in b["items"])  # only progress facts go upstream
    assert (await rt.store.read(repo.report_backlog)).get("sealed", 0) == 0


async def test_403_is_non_fatal_and_drops_batch(env) -> None:
    rt = env.runtimes["srv_test"]
    env.sync.capability = "supported"
    await env.sync.apply_desired(1, [gm(1)])
    env.cloud.post_status = 403
    out = await env.sync.flush_reports()
    assert out["dropped_403"] == 1
    assert await rt.store.read(repo.report_backlog) == {}


async def test_capability_check_and_fetch(env) -> None:
    out = await env.sync.fetch()
    assert out == {"skipped": "unsupported"} and env.sync.capability == "unsupported"
    assert (await env.sync.flush_reports())["skipped"] == "unsupported"
    assert (await env.sync.fetch())["skipped"] == "unsupported"  # backs off (no new GET)
    assert sum(1 for m, *_ in env.cloud.requests if m == "GET") == 1
    env.cloud.get_response = (200, {"data": {"version": 3, "missions": [gm(1)]}})
    out = await env.sync.fetch(force=True)
    assert env.sync.capability == "supported" and out["version"] == 3
    get_paths = [p for m, p, _ in env.cloud.requests if m == "GET"]
    assert get_paths[-1] == "/v1/agent/guild/missions"


async def test_no_guild_identity_means_no_sync(env) -> None:
    env.identity.guild_id = None
    assert (await env.sync.fetch(force=True)) == {"skipped": "no_guild"}
    out = await env.sync.apply_desired(1, [gm(1)])
    assert out["rejected"][0]["reason"] == "foreign_guild"


async def test_real_backend_pull_response_applies(env) -> None:
    """Contract proof: the body is captured from cult_core2's GET /v1/agent/guild/missions
    (RX02 backend test, guild gld_1, node primary for gs_A), not hand-written."""
    body = json.loads((Path(__file__).parent / "fixtures" / "guild_missions_pull.json").read_text())
    (doc,) = body["data"]["missions"]
    env.cloud.get_response = (200, body)
    out = await env.sync.fetch(force=True)
    assert env.sync.capability == "supported" and out["version"] == body["data"]["version"]
    assert out["rejected"] == []
    assert (await missions_of(env.runtimes["srv_test"]))[doc["mission_id"]]["state"] == "active"
    assert await missions_of(env.runtimes["srv_b"]) == {}  # gs_B is not in the served scope
    assert (await env.sync.fetch(force=True))["ignored"] == "stale_version"  # same version again
