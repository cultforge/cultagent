"""Automation command handlers, registered into the existing CommandRegistry (plan §4.10).

Every automation operation goes through ``app.dispatch`` so cloud, sidecar (``enforce_local``)
and panel share one authorization and audit path.
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

from cultagent.automation import executor as ex
from cultagent.automation import ledger
from cultagent.automation.config import ServerAutomationPrefs, server_prefs
from cultagent.automation.rules import repo
from cultagent.automation.rules.compile import compile_rule, definition_sha256
from cultagent.automation.rules.engine import read_progress
from cultagent.automation.rules.schema import RuleValidationError, json_schema, parse_rule

if TYPE_CHECKING:
    from cultagent.automation.service import AutomationService
    from cultagent.commands import CommandContext, CommandRegistry

#: Capability permission (not a command): authoring rules that contain ``run_command``.
RULE_COMMANDS_PERMISSION = "automation.rules.commands"

AUTOMATION_COMMANDS = (
    "automation.status",
    "automation.configure",
    "automation.rules.list",
    "automation.rules.get",
    "automation.rules.validate",
    "automation.rules.schema",
    "automation.rules.upsert",
    "automation.rules.toggle",
    "automation.rules.delete",
    "automation.progress.read",
    "automation.progress.reset",
    "automation.executions.list",
    "automation.executions.retry",
    "automation.executions.cancel",
    "automation.executions.reconcile",
    "automation.events.list",
)


def _service(ctx: CommandContext) -> AutomationService:
    svc = getattr(ctx.app, "automation", None)
    if svc is None:
        raise RuntimeError("automation subsystem not available")
    return svc


def _sid(ctx: CommandContext) -> str:
    from cultagent.commands.handlers import _server_id

    return _server_id(ctx)


async def _audit(
    ctx: CommandContext, operation: str, server_id: str, **extra: Any
) -> None:
    await ctx.app.audit.record(
        actor_id=ctx.actor_id,
        resource_id=server_id,
        operation=operation,
        result="ok",
        extra=extra or None,
    )


def _definition(ctx: CommandContext) -> dict[str, Any]:
    raw = ctx.params.get("rule", ctx.params.get("definition"))
    if isinstance(raw, str):
        import yaml

        raw = yaml.safe_load(raw)
    if not isinstance(raw, dict):
        raise TypeError("params.rule must be a rule document (mapping or YAML text)")
    return raw


def _require_command_rights(ctx: CommandContext, server_id: str) -> None:
    """Rules with ``run_command`` need ``automation.rules.commands`` AND console rights."""
    if not getattr(ctx, "enforce_local", False):
        return  # cloud path: cloud RBAC is authoritative
    authorizer = ctx.app.authorizer
    authorizer.require(ctx.actor_id, RULE_COMMANDS_PERMISSION, server_id)
    authorizer.require(ctx.actor_id, "server.console.execute", server_id)


def _check_allowlist(ctx: CommandContext, rule: Any) -> None:
    allow = {c.lower() for c in ctx.app.config.automation.commands.allowlist}
    for action in rule.actions:
        if action.kind == "run_command" and action.spec.root not in allow:
            raise PermissionError(f"command root '{action.spec.root}' is not in the allowlist")


# --- status / configure ---------------------------------------------------------------


async def automation_status(ctx: CommandContext) -> dict[str, Any]:
    return await _service(ctx).status(_sid(ctx))


async def automation_configure(ctx: CommandContext) -> dict[str, Any]:
    sid = _sid(ctx)
    svc = _service(ctx)
    record = await ctx.app.servers.get(sid)
    if record is None:
        raise KeyError(f"unknown server: {sid}")
    prefs = server_prefs(record.metadata).model_dump()
    # guild_source / allow_cloud_commands are owner policy: automation.missions.policy only.
    for key in ("enabled", "planner", "guild_missions"):
        if key in ctx.params:
            prefs[key] = ctx.params[key]
    validated = ServerAutomationPrefs.model_validate(prefs)
    record.metadata = {**(record.metadata or {}), "automation": validated.model_dump()}
    await ctx.app.servers.update_record(record)
    if validated.enabled:
        try:
            await svc.require_runtime(sid)
        except RuntimeError:
            pass  # not eligible (loader/version): status explains why
    await _audit(ctx, "automation.configure", sid, prefs=validated.model_dump())
    return {"server_id": sid, "prefs": validated.model_dump(), "note": "applies on next start"}


# --- rules ------------------------------------------------------------------------------


async def rules_list(ctx: CommandContext) -> dict[str, Any]:
    runtime = await _service(ctx).require_runtime(_sid(ctx))
    return {"rules": await runtime.store.read(repo.list_rules)}


async def rules_get(ctx: CommandContext) -> dict[str, Any]:
    runtime = await _service(ctx).require_runtime(_sid(ctx))
    rule_id = str(ctx.params.get("rule_id") or "")
    loaded = await runtime.store.read(repo.load_rule, rule_id)
    if loaded is None:
        raise KeyError(f"unknown rule: {rule_id}")
    rule, meta = loaded
    return {**meta, "definition": rule.model_dump(mode="json", by_alias=True, exclude_none=True)}


async def rules_validate(ctx: CommandContext) -> dict[str, Any]:
    sid = _sid(ctx)
    try:
        rule = parse_rule(_definition(ctx))
    except RuleValidationError as exc:
        return {"valid": False, "errors": exc.errors, "warnings": []}
    warnings: list[str] = []
    runtime = _service(ctx).runtimes.get(sid)
    if runtime is not None:
        items, tags = await runtime.store.read(
            lambda conn: (repo.catalog_items(conn), repo.catalog_tags(conn))
        )
        warnings = repo.catalog_problems(rule, items, tags)
        if not items:
            warnings.append("item catalog not received yet (server never connected)")
    try:
        _check_allowlist(ctx, rule)
    except PermissionError as exc:
        return {"valid": False, "errors": [{"loc": "actions", "msg": str(exc)}], "warnings": warnings}
    return {
        "valid": True,
        "errors": [],
        "warnings": warnings,
        "rule_id": rule.id,
        "uses_commands": rule.uses_commands,
        "sha256": definition_sha256(rule.model_dump(mode="json", by_alias=True, exclude_none=True)),
    }


async def rules_schema(ctx: CommandContext) -> dict[str, Any]:
    return {"schema": json_schema()}


async def rules_upsert(ctx: CommandContext) -> dict[str, Any]:
    sid = _sid(ctx)
    definition = _definition(ctx)
    rule = parse_rule(definition)  # raises RuleValidationError -> command error
    if rule.uses_commands:
        _require_command_rights(ctx, sid)
        _check_allowlist(ctx, rule)
    runtime = await _service(ctx).require_runtime(sid)
    result = await runtime.store.write(
        repo.upsert_rule, definition, author=ctx.actor_id, now=runtime.clock()
    )
    await runtime.reload_rules()
    if not result.get("unchanged"):
        await _audit(
            ctx,
            "automation.rules.upsert",
            sid,
            rule_id=result["rule_id"],
            revision=result["revision"],
            sha256=result["sha256"],
            uses_commands=rule.uses_commands,
        )
    return result


async def rules_toggle(ctx: CommandContext) -> dict[str, Any]:
    sid = _sid(ctx)
    runtime = await _service(ctx).require_runtime(sid)
    rule_id = str(ctx.params.get("rule_id") or "")
    loaded = await runtime.store.read(repo.load_rule, rule_id)
    if loaded is None:
        raise KeyError(f"unknown rule: {rule_id}")
    if loaded[0].uses_commands:
        _require_command_rights(ctx, sid)
        if getattr(ctx, "enforce_local", False) and not ctx.params.get("confirm"):
            raise PermissionError("confirm=true required to toggle a rule with run_command")
    enabled = bool(ctx.params.get("enabled", not loaded[1]["enabled"]))
    result = await runtime.store.write(repo.set_enabled, rule_id, enabled, runtime.clock())
    await runtime.reload_rules()
    await _audit(ctx, "automation.rules.toggle", sid, rule_id=rule_id, enabled=enabled)
    return result


async def rules_delete(ctx: CommandContext) -> dict[str, Any]:
    sid = _sid(ctx)
    runtime = await _service(ctx).require_runtime(sid)
    rule_id = str(ctx.params.get("rule_id") or "")
    result = await runtime.store.write(repo.delete_rule, rule_id, runtime.clock())
    await runtime.reload_rules()
    await _audit(ctx, "automation.rules.delete", sid, rule_id=rule_id)
    return result


# --- progress ---------------------------------------------------------------------------


def _resolve_player(conn: Any, player: str) -> str | None:
    row = conn.execute(
        "SELECT player_uuid FROM player WHERE player_uuid=? OR lower(last_name)=lower(?)",
        (player, player),
    ).fetchone()
    return row[0] if row else None


def _progress_report(conn: Any, player: str) -> dict[str, Any]:
    uuid = _resolve_player(conn, player)
    if uuid is None:
        raise KeyError(f"unknown player: {player}")
    tags = repo.catalog_tags(conn)
    rules = []
    for (rule_id,) in conn.execute("SELECT rule_id FROM rule WHERE kind='rule' ORDER BY rule_id"):
        loaded = repo.load_rule(conn, rule_id)
        if loaded is None:
            continue
        rule, meta = loaded
        compiled = compile_rule(rule, int(meta["revision"]), tags)
        row = read_progress(conn, rule_id, uuid)
        value = ledger.sum_metrics(conn, uuid, compiled.metrics)
        baseline = 0 if rule.progress.baseline == "all_time" else row.baseline_value
        rules.append(
            {
                "rule_id": rule_id,
                "progress": max(0, value - baseline),
                "threshold": rule.threshold,
                "completions": row.completions,
                "repeat": rule.repeat.mode,
                "enabled": meta["enabled"],
            }
        )
    player_row = conn.execute("SELECT * FROM player WHERE player_uuid=?", (uuid,)).fetchone()
    executions = [
        dict(r)
        for r in conn.execute(
            "SELECT exec_id, rule_id, ordinal, state, failure_code, created_at, updated_at "
            "FROM execution WHERE player_uuid=? ORDER BY created_at DESC LIMIT 50",
            (uuid,),
        )
    ]
    return {
        "player_uuid": uuid,
        "name": player_row["last_name"],
        "online": bool(player_row["online"]),
        "rules": rules,
        "metrics": ledger.player_metrics(conn, uuid),
        "executions": executions,
    }


async def progress_read(ctx: CommandContext) -> dict[str, Any]:
    runtime = await _service(ctx).require_runtime(_sid(ctx))
    player = str(ctx.params.get("player") or "")
    if not player:
        rows = await runtime.store.read(
            lambda c: [
                dict(r)
                for r in c.execute(
                    "SELECT player_uuid, last_name, online, last_seen FROM player "
                    "ORDER BY last_seen DESC LIMIT 200"
                )
            ]
        )
        return {"players": rows}
    return await runtime.store.read(_progress_report, player)


async def progress_reset(ctx: CommandContext) -> dict[str, Any]:
    sid = _sid(ctx)
    runtime = await _service(ctx).require_runtime(sid)
    rule_id = str(ctx.params.get("rule_id") or "")
    player = ctx.params.get("player")
    uuid = None
    if player:
        uuid = await runtime.store.read(_resolve_player, str(player))
        if uuid is None:
            raise KeyError(f"unknown player: {player}")
    result = await runtime.store.write(repo.reset_progress, rule_id, uuid, runtime.clock())
    await _audit(ctx, "automation.progress.reset", sid, rule_id=rule_id, player_uuid=uuid)
    return result


# --- executions -------------------------------------------------------------------------


def _list_executions(conn: Any, params: dict[str, Any]) -> dict[str, Any]:
    where, args = [], []
    for key, column in (("player", "player_uuid"), ("rule", "rule_id"), ("state", "state")):
        if params.get(key):
            where.append(f"{column}=?")
            args.append(str(params[key]))
    cursor = params.get("cursor")
    if cursor:
        ts, _, exec_id = str(cursor).partition("|")
        where.append("(created_at < ? OR (created_at = ? AND exec_id < ?))")
        args.extend([float(ts), float(ts), exec_id])
    limit = max(1, min(int(params.get("limit") or 50), 500))
    sql = "SELECT * FROM execution"
    if where:
        sql += " WHERE " + " AND ".join(where)
    sql += " ORDER BY created_at DESC, exec_id DESC LIMIT ?"
    rows = [dict(r) for r in conn.execute(sql, (*args, limit + 1))]
    next_cursor = None
    if len(rows) > limit:
        rows = rows[:limit]
        last = rows[-1]
        next_cursor = f"{last['created_at']}|{last['exec_id']}"
    for row in rows:
        row["actions"] = [
            {
                "action_key": a["action_key"],
                "kind": a["kind"],
                "state": a["state"],
                "attempts": a["attempts"],
                "result": json.loads(a["result_json"]) if a["result_json"] else None,
            }
            for a in conn.execute(
                "SELECT * FROM execution_action WHERE exec_id=? ORDER BY idx", (row["exec_id"],)
            )
        ]
    return {"executions": rows, "next_cursor": next_cursor}


async def executions_list(ctx: CommandContext) -> dict[str, Any]:
    runtime = await _service(ctx).require_runtime(_sid(ctx))
    return await runtime.store.read(_list_executions, dict(ctx.params))


async def executions_retry(ctx: CommandContext) -> dict[str, Any]:
    sid = _sid(ctx)
    runtime = await _service(ctx).require_runtime(sid)
    exec_id = str(ctx.params.get("exec_id") or "")
    result = await runtime.store.write(ex.admin_retry, exec_id, runtime.clock())
    runtime.executor.wake()
    await _audit(ctx, "automation.executions.retry", sid, exec_id=exec_id)
    return result


async def executions_cancel(ctx: CommandContext) -> dict[str, Any]:
    sid = _sid(ctx)
    runtime = await _service(ctx).require_runtime(sid)
    exec_id = str(ctx.params.get("exec_id") or "")
    result = await runtime.store.write(ex.admin_cancel, exec_id, runtime.clock())
    await _audit(ctx, "automation.executions.cancel", sid, exec_id=exec_id)
    return result


async def executions_reconcile(ctx: CommandContext) -> dict[str, Any]:
    """After a world rollback: re-dispatch completed rewards whose markers vanished."""
    from cultagent.automation.reconcile import reconcile_markers

    sid = _sid(ctx)
    runtime = await _service(ctx).require_runtime(sid)
    result = await reconcile_markers(runtime)
    await _audit(
        ctx,
        "automation.executions.reconcile",
        sid,
        checked=result["checked"],
        redispatched=len(result["redispatched"]),
    )
    return result


async def events_list(ctx: CommandContext) -> dict[str, Any]:
    runtime = await _service(ctx).require_runtime(_sid(ctx))
    since = int(ctx.params.get("since") or 0)
    ev_type = ctx.params.get("type")
    limit = max(1, min(int(ctx.params.get("limit") or 100), 1000))

    def _q(conn: Any) -> dict[str, Any]:
        sql = "SELECT seq, type, player_uuid, ts, payload_json FROM event WHERE ts>=?"
        args: list[Any] = [since]
        if ev_type:
            sql += " AND type=?"
            args.append(str(ev_type))
        sql += " ORDER BY id DESC LIMIT ?"
        args.append(limit)
        return {
            "events": [
                {**json.loads(r["payload_json"]), "seq": r["seq"]} for r in conn.execute(sql, args)
            ]
        }

    return await runtime.store.read(_q)


def register(registry: CommandRegistry) -> None:
    registry.register("automation.status", automation_status)
    registry.register("automation.configure", automation_configure)
    registry.register("automation.rules.list", rules_list)
    registry.register("automation.rules.get", rules_get)
    registry.register("automation.rules.validate", rules_validate)
    registry.register("automation.rules.schema", rules_schema)
    registry.register("automation.rules.upsert", rules_upsert)
    registry.register("automation.rules.toggle", rules_toggle)
    registry.register("automation.rules.delete", rules_delete)
    registry.register("automation.progress.read", progress_read)
    registry.register("automation.progress.reset", progress_reset)
    registry.register("automation.executions.list", executions_list)
    registry.register("automation.executions.retry", executions_retry)
    registry.register("automation.executions.cancel", executions_cancel)
    registry.register("automation.executions.reconcile", executions_reconcile)
    registry.register("automation.events.list", events_list)
