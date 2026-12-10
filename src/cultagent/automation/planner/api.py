"""``automation.planner.*`` and ``automation.economy.*`` command handlers (plan §4.10, §5.3).

Registered into the existing CommandRegistry, so authorization and audit follow the same path
as every other command (``app.dispatch``). Role templates / HIGH_RISK entries live in
``cultagent.rbac``; ``automation.economy.override`` is HIGH_RISK (confirm required).
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from cultagent.automation.planner.denylist import DENYLIST, is_denied
from cultagent.automation.store import kv_get, kv_set

if TYPE_CHECKING:
    from cultagent.automation.planner.service import PlannerService
    from cultagent.automation.runtime import ServerAutomation
    from cultagent.automation.service import AutomationService
    from cultagent.commands import CommandContext, CommandRegistry

PLANNER_COMMANDS = (
    "automation.planner.status",
    "automation.planner.configure",
    "automation.planner.run",
    "automation.economy.read",
    "automation.economy.override",
)
CONFIGURABLE = (
    "enabled",
    "cpu_budget_pct",
    "snapshot_interval_s",
    "epsilon",
    "decision_interval_s",
    "alpha0",
)
ECONOMY_LISTS = ("allow", "deny", "allow_fallback")
MAX_LIST = 512


def _service(ctx: CommandContext) -> AutomationService:
    svc = getattr(ctx.app, "automation", None)
    if svc is None:
        raise RuntimeError("automation subsystem not available")
    return svc


def _sid(ctx: CommandContext) -> str:
    from cultagent.commands.handlers import _server_id

    return _server_id(ctx)


async def _runtime(ctx: CommandContext) -> ServerAutomation:
    return await _service(ctx).require_runtime(_sid(ctx))


def _planner(runtime: ServerAutomation) -> PlannerService:
    planner = getattr(runtime, "planner", None)
    if planner is None:
        raise RuntimeError("planner disabled (not attached to this server)")
    return planner


async def _audit(ctx: CommandContext, operation: str, server_id: str, **extra: Any) -> None:
    await ctx.app.audit.record(
        actor_id=ctx.actor_id,
        resource_id=server_id,
        operation=operation,
        result="ok",
        extra=extra or None,
    )


async def planner_status(ctx: CommandContext) -> dict[str, Any]:
    runtime = await _runtime(ctx)
    planner = getattr(runtime, "planner", None)
    if planner is None:
        return {"server_id": runtime.server_id, "enabled": False,
                "disabled_reason": "planner not attached"}

    def _recent(conn):
        rows = conn.execute(
            "SELECT decision_id, player_uuid, chosen, propensity, created_at, reward, resolved_at "
            "FROM planner_decision ORDER BY created_at DESC LIMIT 20"
        ).fetchall()
        model = conn.execute(
            "SELECT params_json, updated_at FROM planner_model WHERE name='linucb'"
        ).fetchone()
        totals = conn.execute(
            "SELECT COUNT(*), SUM(CASE WHEN reward>=1 THEN 1 ELSE 0 END), "
            "SUM(CASE WHEN resolved_at IS NOT NULL THEN 1 ELSE 0 END) FROM planner_decision"
        ).fetchone()
        return [dict(r) for r in rows], model, totals

    recent, model, totals = await runtime.store.read(_recent)
    import json

    model_n = json.loads(model[0]).get("n", 0) if model else 0
    resolved = int(totals[2] or 0)
    return {
        "server_id": runtime.server_id,
        **planner.status(),
        "model": {"updates": model_n, "updated_at": model[1] if model else None},
        "decisions_total": int(totals[0] or 0),
        "completion_rate": (int(totals[1] or 0) / resolved) if resolved else None,
        "recent_decisions": recent,
    }


async def planner_configure(ctx: CommandContext) -> dict[str, Any]:
    """Agent-wide planner settings (mutated in place). Per-server on/off: automation.configure."""
    from cultagent.automation.config import PlannerSettings

    sid = _sid(ctx)
    settings = _service(ctx).settings.planner
    merged = settings.model_dump()
    changed = {}
    for key in CONFIGURABLE:
        if key in ctx.params:
            merged[key] = ctx.params[key]
            changed[key] = ctx.params[key]
    validated = PlannerSettings.model_validate(merged)
    if not 0 < validated.cpu_budget_pct <= 100:
        raise ValueError("cpu_budget_pct must be in (0, 100]")
    if not 0 <= validated.epsilon <= 1:
        raise ValueError("epsilon must be in [0, 1]")
    for key in CONFIGURABLE:
        setattr(settings, key, getattr(validated, key))
    await _audit(ctx, "automation.planner.configure", sid, changed=changed)
    return {"server_id": sid, "planner": settings.model_dump(), "changed": sorted(changed)}


async def planner_run(ctx: CommandContext) -> dict[str, Any]:
    runtime = await _runtime(ctx)
    player = ctx.params.get("player") or ctx.params.get("player_uuid")
    result = await _planner(runtime).run_once(str(player) if player else None)
    await _audit(ctx, "automation.planner.run", runtime.server_id,
                 player=str(player) if player else None,
                 offered=sum(1 for r in result.get("results", []) if r.get("result") == "offered"))
    return {"server_id": runtime.server_id, **result}


async def economy_read(ctx: CommandContext) -> dict[str, Any]:
    runtime = await _runtime(ctx)
    planner = _planner(runtime)
    valuation = await planner.ensure_valuation()
    limit = max(1, min(int(ctx.params.get("limit") or 200), 5000))
    query = str(ctx.params.get("q") or "").strip()

    def _read(conn):
        overrides = [
            dict(r) for r in conn.execute(
                "SELECT item_id, value, author, created_at FROM item_value_override "
                "ORDER BY item_id"
            )
        ]
        issued = conn.execute(
            "SELECT day, ROUND(SUM(value), 2) AS value FROM reward_issued "
            "GROUP BY day ORDER BY day DESC LIMIT 14"
        ).fetchall()
        return overrides, [dict(r) for r in issued], kv_get(conn, "planner_economy", {}) or {}

    overrides, issued, lists = await runtime.store.read(_read)
    items = sorted(valuation.values.items(), key=lambda kv: (-kv[1].value, kv[0]))
    if query:
        items = [(k, v) for k, v in items if query in k]
    server = await planner.server_context(valuation)
    return {
        "server_id": runtime.server_id,
        "modset_hash": valuation.modset_hash,
        "thresholds": dict(zip(("p50", "p80", "p95", "p99"), valuation.thresholds, strict=True)),
        "beta": round(server.beta, 4),
        "daily_cap": round(server.daily_cap, 2),
        "items_total": len(valuation.values),
        "items": [
            {"item": k, "value": v.value, "method": v.method, "rarity": v.rarity_tier,
             "denied": is_denied(k, extra_deny=lists.get("deny") or [],
                                 allow=lists.get("allow") or [])}
            for k, v in items[:limit]
        ],
        "overrides": overrides,
        "lists": {k: lists.get(k) or [] for k in ECONOMY_LISTS},
        "builtin_denylist": sorted(DENYLIST),
        "issued_by_day": issued,
    }


async def economy_override(ctx: CommandContext) -> dict[str, Any]:
    """Set/clear an item value override and/or replace the allow/deny lists (audited)."""
    runtime = await _runtime(ctx)
    item = ctx.params.get("item") or ctx.params.get("item_id")
    has_value = "value" in ctx.params
    lists = {k: ctx.params[k] for k in ECONOMY_LISTS if k in ctx.params}
    if not item and not lists:
        raise ValueError("item (+ value) or one of allow/deny/allow_fallback required")
    if item is not None and not has_value:
        raise ValueError("value required with item (null clears the override)")
    value = ctx.params.get("value")
    if value is not None:
        value = float(value)
        if value < 0 or value > 1e9:
            raise ValueError("value must be in [0, 1e9]")
    clean_lists: dict[str, list[str]] = {}
    for key, raw in lists.items():
        if not isinstance(raw, list) or len(raw) > MAX_LIST:
            raise ValueError(f"{key} must be a list of at most {MAX_LIST} item ids")
        clean_lists[key] = sorted({str(x).strip() for x in raw if str(x).strip()})
    now = runtime.clock()

    def _apply(conn):
        if item:
            if value is None:
                conn.execute("DELETE FROM item_value_override WHERE item_id=?", (str(item),))
            else:
                conn.execute(
                    "INSERT INTO item_value_override(item_id, value, author, created_at) "
                    "VALUES(?,?,?,?) ON CONFLICT(item_id) DO UPDATE SET value=excluded.value, "
                    "author=excluded.author, created_at=excluded.created_at",
                    (str(item), value, ctx.actor_id, now),
                )
        if clean_lists:
            current = kv_get(conn, "planner_economy", {}) or {}
            current.update(clean_lists)
            kv_set(conn, "planner_economy", current)

    await runtime.store.write(_apply)
    planner = getattr(runtime, "planner", None)
    if planner is not None:
        planner.invalidate_valuation()
    await _audit(
        ctx, "automation.economy.override", runtime.server_id,
        item=str(item) if item else None, value=value,
        lists={k: len(v) for k, v in clean_lists.items()} or None,
    )
    return {"server_id": runtime.server_id, "item": item, "value": value,
            "lists": sorted(clean_lists)}


def register(registry: CommandRegistry) -> None:
    registry.register("automation.planner.status", planner_status)
    registry.register("automation.planner.configure", planner_configure)
    registry.register("automation.planner.run", planner_run)
    registry.register("automation.economy.read", economy_read)
    registry.register("automation.economy.override", economy_override)
