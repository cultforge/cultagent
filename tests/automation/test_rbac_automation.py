"""Role matrix (plan §4.10) through app.dispatch(enforce_local=True); audit; redaction."""

from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest

from cultagent.sidecars import CHLOE_BOT_USER_ID

from .conftest import stone_age

SID = "srv_rbac"


@pytest.fixture
async def agent(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("CULTAGENT_DATA_DIR", str(tmp_path / "data"))
    from cultagent.app import create_app

    app = create_app()
    app.bootstrap_identity()
    await app.servers.create("Forge", minecraft_version="1.20.1", loader="forge", server_id=SID)
    out = await app.dispatch("automation.configure", params={"server_id": SID, "enabled": True})
    assert out["ok"], out
    for actor, role in (("u_admin", "admin"), ("u_mod", "moderator"), ("u_player", "player")):
        app.authorizer.grant_role(actor, role)
    app.authorizer.grant_role("u_owner", "owner")
    yield app
    for runtime in list(app.automation.runtimes.values()):
        await runtime.stop()


async def run(app, actor, command, **params):
    return await app.dispatch(
        command,
        params={"server_id": SID, **params},
        actor_id=actor,
        resource_id=SID,
        enforce_local=True,
    )


def _forbidden(out) -> bool:
    return out["ok"] is False and str(out["error"]).startswith("forbidden")


async def test_read_roles(agent) -> None:
    for actor in (CHLOE_BOT_USER_ID, "u_mod", "u_admin", "u_owner"):
        assert (await run(agent, actor, "automation.status"))["ok"], actor
        assert (await run(agent, actor, "automation.rules.list"))["ok"], actor
        assert (await run(agent, actor, "automation.executions.list"))["ok"], actor
    assert _forbidden(await run(agent, "u_player", "automation.status"))


async def test_write_roles(agent) -> None:
    rule = stone_age()
    assert _forbidden(await run(agent, CHLOE_BOT_USER_ID, "automation.rules.upsert", rule=rule))
    assert _forbidden(await run(agent, "u_mod", "automation.rules.upsert", rule=rule))
    out = await run(agent, "u_admin", "automation.rules.upsert", rule=rule)
    assert out["ok"], out
    assert out["data"]["revision"] == 1
    # moderator may retry, not cancel
    retry = await run(agent, "u_mod", "automation.executions.retry", exec_id="ex_missing")
    assert not _forbidden(retry) and "unknown execution" in str(retry["error"])
    assert _forbidden(await run(agent, "u_mod", "automation.executions.cancel", exec_id="x"))
    # owner-only policy
    assert _forbidden(await run(agent, "u_admin", "automation.missions.policy", confirm=True))


async def test_high_risk_requires_confirm(agent) -> None:
    await run(agent, "u_admin", "automation.rules.upsert", rule=stone_age())
    out = await run(agent, "u_admin", "automation.rules.delete", rule_id="stone_age")
    assert out["ok"] is False and out["data"].get("needs_confirm")
    out = await run(agent, "u_admin", "automation.rules.delete", rule_id="stone_age", confirm=True)
    assert out["ok"], out


def _command_rule() -> dict:
    doc = copy.deepcopy(stone_age())
    doc["id"] = "speedy"
    doc["actions"] = [{"run_command": {"command": "effect give {player} minecraft:speed 30"}}]
    return doc


async def test_command_rules_need_confirm_and_both_permissions(agent) -> None:
    out = await run(agent, "u_admin", "automation.rules.upsert", rule=_command_rule())
    assert out["data"].get("needs_confirm"), out
    out = await run(agent, "u_admin", "automation.rules.upsert", rule=_command_rule(), confirm=True)
    assert out["ok"], out
    # An actor who may edit rules and author commands but has no console access:
    for perm in ("automation.rules.upsert", "automation.rules.commands"):
        agent.authorizer.grant("u_author", perm)
    out = await run(agent, "u_author", "automation.rules.upsert", rule=_command_rule(), confirm=True)
    assert _forbidden(out) and "server.console.execute" in out["error"]
    # Moderator has console access but not automation.rules.commands.
    agent.authorizer.grant("u_mod", "automation.rules.upsert")
    out = await run(agent, "u_mod", "automation.rules.upsert", rule=_command_rule(), confirm=True)
    assert _forbidden(out) and "automation.rules.commands" in out["error"]


async def test_command_root_must_be_allowlisted(agent) -> None:
    doc = _command_rule()
    doc["actions"] = [{"run_command": {"command": "op {player}"}}]
    out = await run(agent, "u_owner", "automation.rules.upsert", rule=doc, confirm=True)
    assert _forbidden(out) and "allowlist" in out["error"]


async def test_audit_records_rule_changes_without_body(agent) -> None:
    await run(agent, "u_admin", "automation.rules.upsert", rule=stone_age())
    lines = (agent.paths.audit_dir / "audit.jsonl").read_text(encoding="utf-8").splitlines()
    entries = [json.loads(x) for x in lines if "automation.rules.upsert" in x]
    assert entries and entries[-1]["actor_id"] == "u_admin"
    extra = entries[-1]["extra"]
    assert extra["rule_id"] == "stone_age" and len(extra["sha256"]) == 64
    assert "actions" not in json.dumps(extra)  # never the full rule body


async def test_validate_and_schema(agent) -> None:
    out = await run(agent, CHLOE_BOT_USER_ID, "automation.rules.validate", rule=stone_age())
    assert out["ok"] and out["data"]["valid"] is True
    bad = stone_age()
    bad["actions"] = []
    out = await run(agent, CHLOE_BOT_USER_ID, "automation.rules.validate", rule=bad)
    assert out["data"]["valid"] is False and out["data"]["errors"]
    schema = await run(agent, CHLOE_BOT_USER_ID, "automation.rules.schema")
    assert schema["data"]["schema"]["$id"] == "cultagent.automation/v1"


async def test_status_never_contains_tokens(agent) -> None:
    svc = agent.automation
    svc._tokens[SID] = "cbt_supersecret"
    out = await run(agent, "u_owner", "automation.status")
    assert "cbt_supersecret" not in json.dumps(out)


def _local_mission(**over) -> dict:
    doc = {
        "mission_id": "local:wood",
        "title": "Lumberjack",
        "objectives": [{"event": "item_collected", "match": {"item": "minecraft:oak_log"}, "count": 16}],
        "rewards": [{"add_xp": {"levels": 2}}],
    }
    doc.update(over)
    return doc


async def test_missions_permissions_and_source_rules(agent) -> None:
    assert _forbidden(await run(agent, "u_mod", "automation.missions.upsert", mission=_local_mission()))
    out = await run(agent, "u_admin", "automation.missions.upsert", mission=_local_mission())
    assert out["ok"], out
    listed = await run(agent, CHLOE_BOT_USER_ID, "automation.missions.list")
    assert listed["ok"] and listed["data"]["missions"][0]["mission_id"] == "local:wood"
    guild = _local_mission(mission_id="guild:g:x", source="guild", guild_id="g")
    out = await run(agent, "u_admin", "automation.missions.upsert", mission=guild)
    assert out["ok"] is False and "only local missions" in str(out["error"])
    cmd = _local_mission(rewards=[{"run_command": {"command": "give {player} minecraft:diamond"}}])
    out = await run(agent, "u_owner", "automation.missions.upsert", mission=cmd)
    assert out["ok"] is False
    # Owner-only, HIGH_RISK policy change.
    out = await run(agent, "u_owner", "automation.missions.policy", guild_source="auto")
    assert out["ok"] is False and out["data"].get("needs_confirm")
    out = await run(
        agent, "u_owner", "automation.missions.policy", guild_source="auto", confirm=True
    )
    assert out["ok"] and out["data"]["prefs"]["guild_source"] == "auto"
    # automation.configure (admin) can no longer change the guild trust policy.
    out = await run(agent, "u_admin", "automation.configure", guild_source="off")
    assert out["data"]["prefs"]["guild_source"] == "auto"
