"""``automation.missions.*`` command handlers (plan §4.10, §5)."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from cultagent.automation.api import _audit, _service, _sid
from cultagent.automation.config import ServerAutomationPrefs, server_prefs
from cultagent.automation.store import kv_set

from . import repo
from .guild import approval_key, rewards_sha
from .models import parse_mission

if TYPE_CHECKING:
    from cultagent.commands import CommandContext, CommandRegistry

MISSION_COMMANDS = (
    "automation.missions.list",
    "automation.missions.upsert",
    "automation.missions.assign",
    "automation.missions.withdraw",
    "automation.missions.approve",
    "automation.missions.policy",
)


async def _missions(ctx: CommandContext):
    runtime = await _service(ctx).require_runtime(_sid(ctx))
    service = getattr(runtime, "missions", None)
    if service is None:
        raise RuntimeError("missions unavailable for this server")
    return runtime, service


async def missions_list(ctx: CommandContext) -> dict[str, Any]:
    runtime, service = await _missions(ctx)
    player = ctx.params.get("player")
    state = ctx.params.get("state")
    out: dict[str, Any] = {
        "missions": await runtime.store.read(repo.list_missions, state),
        "status": await service.status(),
    }
    if player:
        states = ("offered", "active", "completed", "expired", "abandoned", "withdrawn")
        out["assignments"] = await runtime.store.read(
            repo.player_assignments, str(player), states
        )
    return out


async def missions_upsert(ctx: CommandContext) -> dict[str, Any]:
    sid = _sid(ctx)
    raw = ctx.params.get("mission")
    if isinstance(raw, str):
        import yaml

        raw = yaml.safe_load(raw)
    if not isinstance(raw, dict):
        raise TypeError("params.mission must be a mission document")
    raw = {**raw, "source": raw.get("source", "local")}
    mission = parse_mission(raw)
    if mission.source != "local":
        raise ValueError("only local missions can be authored here (guild missions sync from "
                         "the cloud; planner missions are generated)")
    if "run_command" in mission.reward_kinds():
        raise PermissionError("run_command rewards are not allowed in missions; use a rule")
    _runtime, service = await _missions(ctx)
    result = await service.upsert(mission, state="active")
    await _audit(
        ctx,
        "automation.missions.upsert",
        sid,
        mission_id=mission.mission_id,
        revision=result["revision"],
    )
    return result


async def missions_assign(ctx: CommandContext) -> dict[str, Any]:
    sid = _sid(ctx)
    mission_id = str(ctx.params.get("mission_id") or "")
    player = str(ctx.params.get("player") or "")
    if not mission_id or not player:
        raise ValueError("mission_id and player are required")
    runtime, service = await _missions(ctx)
    player_uuid = await runtime.store.read(_resolve_player, player)
    created = await service.assign(mission_id, player_uuid)
    runtime.executor.wake()
    await _audit(ctx, "automation.missions.assign", sid, mission_id=mission_id, player=player_uuid)
    return {"mission_id": mission_id, "player_uuid": player_uuid, "created": created}


async def missions_withdraw(ctx: CommandContext) -> dict[str, Any]:
    sid = _sid(ctx)
    mission_id = str(ctx.params.get("mission_id") or "")
    runtime, service = await _missions(ctx)
    player = ctx.params.get("player")
    if player:
        player_uuid = await runtime.store.read(_resolve_player, str(player))
        result = await service.withdraw_player(mission_id, player_uuid)
    else:
        result = await service.set_state(mission_id, "withdrawn", "withdrawn_by_owner")
    await _audit(ctx, "automation.missions.withdraw", sid, mission_id=mission_id, player=player)
    return result


async def missions_approve(ctx: CommandContext) -> dict[str, Any]:
    sid = _sid(ctx)
    mission_id = str(ctx.params.get("mission_id") or "")
    runtime, service = await _missions(ctx)
    loaded = await runtime.store.read(repo.load_mission, mission_id)
    if loaded is None:
        raise KeyError(f"unknown mission: {mission_id}")
    mission, row = loaded
    if row["state"] != "pending_approval":
        raise ValueError(f"mission is {row['state']}, not pending_approval")
    digest = rewards_sha(mission)
    await runtime.store.write(lambda conn: kv_set(conn, approval_key(mission_id), digest))
    result = await service.set_state(mission_id, "active", None)
    now = service.clock()
    await runtime.store.write(lambda conn: repo.report_status(conn, mission, "active", now))
    await _audit(
        ctx, "automation.missions.approve", sid, mission_id=mission_id, rewards_sha256=digest
    )
    return result


async def missions_policy(ctx: CommandContext) -> dict[str, Any]:
    """Owner-only local trust policy for cloud-sourced missions (HIGH_RISK)."""
    sid = _sid(ctx)
    record = await ctx.app.servers.get(sid)
    if record is None:
        raise KeyError(f"unknown server: {sid}")
    prefs = server_prefs(record.metadata).model_dump()
    for key in ("guild_source", "allow_cloud_commands", "guild_missions"):
        if key in ctx.params:
            prefs[key] = ctx.params[key]
    validated = ServerAutomationPrefs.model_validate(prefs)
    record.metadata = {**(record.metadata or {}), "automation": validated.model_dump()}
    await ctx.app.servers.update_record(record)
    await _audit(
        ctx,
        "automation.missions.policy",
        sid,
        guild_source=validated.guild_source,
        allow_cloud_commands=validated.allow_cloud_commands,
        guild_missions=validated.guild_missions,
    )
    return {"server_id": sid, "prefs": validated.model_dump()}


def _resolve_player(conn, player: str) -> str:
    row = conn.execute(
        "SELECT player_uuid FROM player WHERE player_uuid=? OR lower(last_name)=lower(?)",
        (player, player),
    ).fetchone()
    if row is None:
        raise KeyError(f"unknown player: {player}")
    return str(row[0])


def register(registry: CommandRegistry) -> None:
    registry.register("automation.missions.list", missions_list)
    registry.register("automation.missions.upsert", missions_upsert)
    registry.register("automation.missions.assign", missions_assign)
    registry.register("automation.missions.withdraw", missions_withdraw)
    registry.register("automation.missions.approve", missions_approve)
    registry.register("automation.missions.policy", missions_policy)
