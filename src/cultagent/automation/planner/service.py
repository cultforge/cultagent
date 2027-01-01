"""Per-server PlannerService (plan §5.3): scheduling, persistence, kill switch, budget.

One instance per :class:`~cultagent.automation.runtime.ServerAutomation` (created even when
disabled; :attr:`PlannerService.enabled` is re-evaluated on every use). All SQLite access goes
through ``runtime.store`` (writer thread / short-lived readers); planner computation runs on
the event loop in small chunks metered by :class:`~.budget.CpuBudget`. Failures are logged and
surfaced in :meth:`status`; they never propagate to callers (rules and missions keep working).
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import random
import sqlite3
import time
from collections.abc import Awaitable, Callable, Iterable
from typing import TYPE_CHECKING, Any

from cultagent.automation import ledger
from cultagent.automation.planner.budget import CpuBudget
from cultagent.automation.planner.effort import (
    Comfort,
    cold_start_comfort,
    progression_tier,
    update_comfort,
)
from cultagent.automation.planner.engine import D_FEATURES, Decision, NoDecision, decide
from cultagent.automation.planner.generator import (
    FAMILY_MEMORY,
    PlayerContext,
    ServerContext,
    craft_table,
)
from cultagent.automation.planner.policy import LinUCB
from cultagent.automation.planner.rewards import (
    DEFAULT_BETA,
    daily_cap,
    inflation_scale,
)
from cultagent.automation.planner.valuation import (
    ItemValue,
    Valuation,
    inventory_worth,
    modset_hash,
    owned_counts,
    valuation_steps,
    worth_percentile,
)
from cultagent.automation.store import dumps, kv_get, kv_set

if TYPE_CHECKING:
    from cultagent.automation.config import PlannerSettings
    from cultagent.automation.runtime import ServerAutomation

logger = logging.getLogger("cultagent.automation.planner")

OfferFn = Callable[[str, dict, str], Awaitable[bool]]
CountFn = Callable[[str], Awaitable[int]]

#: Events the planner needs on top of the rules' own subscriptions.
PLANNER_EVENTS = (
    "item_collected",
    "block_broken",
    "entity_killed",
    "item_crafted",
    "item_smelted",
    "xp_changed",
    "level_changed",
    "dimension_changed",
    "advancement_earned",
    "player_death",
)
OUTCOME_REWARD = {"completed": 1.0, "expired": 0.0, "abandoned": -0.25}
MODEL_NAME = "linucb"
SERVER_CONTEXT_TTL_S = 300.0
STATS_TO_METRIC = {
    "picked_up": "item_collected",
    "mined": "block_broken",
    "killed": "entity_killed",
    "crafted": "item_crafted",
}
RATE_FAMILIES = ("item_collected", "block_broken", "entity_killed", "item_crafted",
                 "item_smelted")
GATHER_TAG_PREFIXES = ("forge:raw_materials", "forge:gems", "c:raw_materials", "c:gems")
MIN_SERVER_MINUTES = 60.0


def _day(ts: float) -> str:
    return time.strftime("%Y-%m-%d", time.gmtime(ts))


def _day_start(ts: float) -> float:
    return float(int(ts // 86400) * 86400)


class PlannerService:
    def __init__(
        self,
        runtime: ServerAutomation,
        settings: PlannerSettings,
        *,
        offer: OfferFn,
        active_count: CountFn,
        clock: Callable[[], float] = time.time,
        rng: random.Random | None = None,
        max_active: int | None = None,
        max_offers_per_day: int | None = None,
    ) -> None:
        self.runtime = runtime
        self.settings = settings
        self.offer = offer
        self.active_count = active_count
        self.clock = clock
        self.rng = rng or random.Random()
        missions = getattr(getattr(runtime, "settings", None), "missions", None)
        self.max_active = max_active or int(getattr(missions, "max_active_per_player", 3))
        self.max_offers_per_day = max_offers_per_day or int(
            getattr(missions, "max_offers_per_day", 6)
        )
        self.budget = CpuBudget(settings.cpu_budget_pct)
        self._valuation: Valuation | None = None
        self._valuation_lock = asyncio.Lock()
        self._server_ctx: tuple[float, ServerContext] | None = None
        self._task: asyncio.Task[None] | None = None
        self._bg: set[asyncio.Task[Any]] = set()
        self._planning: set[str] = set()
        self._last_planned: dict[str, float] = {}
        self._subscribed = False
        self.last_error: str | None = None
        self.last_round_at: float | None = None
        self.counters = {"decisions": 0, "offers": 0, "offers_rejected": 0, "no_decision": 0,
                         "resolved": 0, "errors": 0}
        self.last_no_decision: dict[str, Any] | None = None

    # --- kill switch -------------------------------------------------------------------

    @property
    def enabled(self) -> bool:
        agent = getattr(self.runtime, "settings", None)
        if agent is not None and not getattr(agent, "enabled", True):
            return False
        if not self.settings.enabled:
            return False
        prefs = getattr(self.runtime, "prefs", None)
        return bool(getattr(prefs, "planner", True)) if prefs is not None else True

    def _disabled_reason(self) -> str | None:
        agent = getattr(self.runtime, "settings", None)
        if agent is not None and not getattr(agent, "enabled", True):
            return "automation.enabled=false"
        if not self.settings.enabled:
            return "automation.planner.enabled=false"
        prefs = getattr(self.runtime, "prefs", None)
        if prefs is not None and not getattr(prefs, "planner", True):
            return "server prefs planner=false"
        return None

    # --- lifecycle ---------------------------------------------------------------------

    async def start(self) -> None:
        if self._task is None or self._task.done():
            self._task = asyncio.create_task(self._loop(), name=f"planner-{self.runtime.server_id}")

    async def stop(self) -> None:
        tasks = [t for t in [self._task, *self._bg] if t is not None]
        self._task = None
        for task in tasks:
            task.cancel()
        for task in tasks:
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task
        self._bg.clear()

    def _spawn(self, coro: Awaitable[Any]) -> None:
        task = asyncio.ensure_future(coro)
        self._bg.add(task)
        task.add_done_callback(self._bg.discard)

    async def _sync_subscriptions(self) -> None:
        want = self.enabled
        if want == self._subscribed:
            return
        setter = getattr(self.runtime, "set_extra_subscriptions", None)
        if setter is None:
            return
        types = list(PLANNER_EVENTS) if want else []
        try:
            await setter(types, owner="planner")
        except TypeError:  # older runtime without owners
            await setter(types)
        self._subscribed = want

    async def _loop(self) -> None:
        while True:
            try:
                await self._sync_subscriptions()
                if self.enabled:
                    await self._round(force=False)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - planner failure never stops the agent
                self._fail("round", exc)
            await asyncio.sleep(min(60.0, max(5.0, float(self.settings.decision_interval_s))))

    def _fail(self, where: str, exc: BaseException) -> None:
        self.counters["errors"] += 1
        self.last_error = f"{where}: {type(exc).__name__}: {str(exc)[:200]}"
        logger.warning("planner %s %s failed: %s", self.runtime.server_id, where, exc,
                       exc_info=logger.isEnabledFor(logging.DEBUG))

    # --- public hooks ------------------------------------------------------------------

    async def on_player_join(self, player_uuid: str) -> None:
        if not self.enabled:
            return
        self._spawn(self._safe_plan(player_uuid, refresh_snapshot=True))

    async def on_assignment_resolved(self, decision_id: str, outcome: str) -> None:
        try:
            player = await self.runtime.store.write(
                _resolve_decision, decision_id, outcome, self.clock(), self.settings.alpha0
            )
        except Exception as exc:  # noqa: BLE001
            self._fail("resolve", exc)
            return
        if player is None:
            return  # unknown or already resolved (idempotent)
        self.counters["resolved"] += 1
        self._server_ctx = None
        if self.enabled:
            self._spawn(self._safe_plan(player, refresh_snapshot=False))

    async def run_once(self, player_uuid: str | None = None) -> dict[str, Any]:
        if not self.enabled:
            return {"ran": False, "reason": self._disabled_reason()}
        try:
            if player_uuid:
                result = await self._plan_player(player_uuid, refresh_snapshot=True, force=True)
                return {"ran": True, "results": [result]}
            return {"ran": True, "results": await self._round(force=True)}
        except Exception as exc:  # noqa: BLE001
            self._fail("run_once", exc)
            return {"ran": False, "reason": self.last_error}

    async def value_items(self, item_ids: Iterable[str]) -> dict[str, float]:
        """Planner valuation of items (0.0 for unknown items)."""
        details = await self.value_details(item_ids)
        return {k: v["value"] for k, v in details.items()}

    async def value_details(self, item_ids: Iterable[str]) -> dict[str, dict[str, Any]]:
        try:
            valuation = await self.ensure_valuation()
        except Exception as exc:  # noqa: BLE001
            self._fail("valuation", exc)
            valuation = Valuation()
        out = {}
        for item in item_ids:
            iv = valuation.values.get(item)
            out[item] = {
                "value": iv.value if iv else 0.0,
                "method": iv.method if iv else "unknown",
                "rarity": iv.rarity_tier if iv else "common",
            }
        return out

    def rarity_of(self, value: float) -> str:
        if self._valuation is None:
            return "common"
        return self._valuation.rarity_of(value)

    def status(self) -> dict[str, Any]:
        val = self._valuation
        return {
            "enabled": self.enabled,
            "disabled_reason": self._disabled_reason(),
            "settings": self.settings.model_dump(),
            "counters": dict(self.counters),
            "last_round_at": self.last_round_at,
            "last_error": self.last_error,
            "last_no_decision": self.last_no_decision,
            "budget": self.budget.status(),
            "valuation": None if val is None else {
                "items": len(val.values),
                "modset_hash": val.modset_hash,
                "passes": val.passes,
                "thresholds": [round(t, 3) for t in val.thresholds],
            },
        }

    # --- planning ----------------------------------------------------------------------

    async def _round(self, *, force: bool) -> list[dict[str, Any]]:
        players = await self.runtime.store.read(
            lambda c: [r[0] for r in c.execute("SELECT player_uuid FROM player WHERE online=1")]
        )
        now = self.clock()
        results = []
        for uuid_ in players:
            due = now - self._last_planned.get(uuid_, 0.0) >= self.settings.decision_interval_s
            if force or due:
                results.append(await self._plan_player(uuid_, refresh_snapshot=False, force=force))
        self.last_round_at = now
        return results

    async def _safe_plan(self, player_uuid: str, *, refresh_snapshot: bool) -> None:
        try:
            await self._plan_player(player_uuid, refresh_snapshot=refresh_snapshot)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            self._fail("plan", exc)

    async def _plan_player(
        self, player_uuid: str, *, refresh_snapshot: bool, force: bool = False
    ) -> dict[str, Any]:
        if player_uuid in self._planning:
            return {"player": player_uuid, "result": "busy"}
        self._planning.add(player_uuid)
        try:
            return await self._plan_player_locked(player_uuid, refresh_snapshot, force)
        finally:
            self._planning.discard(player_uuid)

    async def _plan_player_locked(
        self, player_uuid: str, refresh_snapshot: bool, force: bool
    ) -> dict[str, Any]:
        self._last_planned[player_uuid] = self.clock()
        self.budget.pct = max(float(self.settings.cpu_budget_pct), 0.01)  # live config
        active = await self.active_count(player_uuid)
        if active >= self.max_active:
            return {"player": player_uuid, "result": "slots_full", "active": active}
        await self.budget.checkpoint()  # defers here while over budget
        valuation = await self.ensure_valuation()
        if refresh_snapshot or force:
            await self._refresh_snapshot(player_uuid)
        server = await self.server_context(valuation)
        now = self.clock()
        player = await self.runtime.store.read(
            _load_player, player_uuid, valuation, now, server_rates=server.server_rates
        )
        if player is None:
            return {"player": player_uuid, "result": "unknown_player"}
        if player.offers_today >= self.max_offers_per_day:
            return {"player": player_uuid, "result": "offers_per_day_reached"}
        model_raw = await self.runtime.store.read(_load_model)
        model = LinUCB.from_json(model_raw, D_FEATURES, self.settings.alpha0)
        self.budget.begin()
        outcome = decide(player, server, model=model, rng=self.rng,
                         epsilon=self.settings.epsilon)
        self.budget.end()
        if isinstance(outcome, NoDecision):
            self.counters["no_decision"] += 1
            self.last_no_decision = {"player": player_uuid, "reason": outcome.reason}
            return {"player": player_uuid, "result": outcome.reason}
        self.counters["decisions"] += 1
        doc = outcome.mission_doc()
        await self.runtime.store.write(_record_decision, outcome, doc, player, now)
        try:
            accepted = await self.offer(player_uuid, doc, outcome.decision_id)
        except Exception as exc:  # noqa: BLE001
            self._fail("offer", exc)
            accepted = False
        if not accepted:
            self.counters["offers_rejected"] += 1
            await self.runtime.store.write(_drop_decision, outcome.decision_id)
            return {"player": player_uuid, "result": "offer_rejected"}
        self.counters["offers"] += 1
        self._server_ctx = None  # outstanding value changed
        return {"player": player_uuid, "result": "offered", "mission_id": doc["mission_id"],
                "decision_id": outcome.decision_id}

    async def _refresh_snapshot(self, player_uuid: str) -> None:
        try:
            snap = await self.runtime.query("player_snapshot", {"player": player_uuid}, timeout=5)
        except Exception:  # noqa: BLE001 - not connected / timeout: keep the stored one
            return
        if not isinstance(snap, dict) or snap.get("ok") is False:
            return
        data = snap.get("data", snap)
        if isinstance(data, dict):
            await self.runtime.store.write(_store_snapshot, player_uuid, data, self.clock())

    async def ensure_valuation(self) -> Valuation:
        async with self._valuation_lock:
            inputs = await self.runtime.store.read(_valuation_inputs)
            digest = modset_hash(inputs["catalog_hashes"], inputs["overrides"])
            if self._valuation is not None and self._valuation.modset_hash == digest:
                return self._valuation
            cached = await self.runtime.store.read(_load_valuation, digest)
            if cached is not None:
                self._valuation = cached
                return cached
            self.budget.begin()
            gen = valuation_steps(
                inputs["items"],
                inputs["recipes"],
                overrides=inputs["overrides"],
                collect_rates=inputs["collect_rates"],
                catalog_hashes=inputs["catalog_hashes"],
            )
            while True:
                try:
                    next(gen)
                except StopIteration as stop:
                    valuation = stop.value
                    break
                await self.budget.checkpoint()
            self.budget.end()
            await self.runtime.store.write(_save_valuation, valuation)
            self._valuation = valuation
            self._server_ctx = None
            return valuation

    def invalidate_valuation(self) -> None:
        self._valuation = None
        self._server_ctx = None

    async def server_context(self, valuation: Valuation) -> ServerContext:
        now = self.clock()
        if self._server_ctx is not None and now - self._server_ctx[0] < SERVER_CONTEXT_TTL_S:
            ctx = self._server_ctx[1]
            if ctx.valuation is valuation:
                return ctx
        hello = getattr(self.runtime, "hello", None)
        ctx = await self.runtime.store.read(
            _load_server_context,
            valuation,
            now,
            getattr(hello, "difficulty", "normal") or "normal",
            bool(getattr(hello, "hardcore", False)),
        )
        self._server_ctx = (now, ctx)
        return ctx


# --- SQL helpers (run on store threads) -------------------------------------------------


def _valuation_inputs(conn: sqlite3.Connection) -> dict[str, Any]:
    items = {
        r[0]: {"rarity": r[1], "max_stack": r[2], "tags": json.loads(r[3] or "[]")}
        for r in conn.execute("SELECT item_id, rarity, max_stack, tags_json FROM catalog_item")
    }
    recipes = [
        {"id": r[0], "type": r[1], "out": r[2], "count": r[3], "in": json.loads(r[4] or "[]")}
        for r in conn.execute(
            "SELECT recipe_id, type, output, count, inputs_json FROM catalog_recipe"
        )
    ]
    overrides = {
        r[0]: float(r[1])
        for r in conn.execute("SELECT item_id, value FROM item_value_override")
    }
    minutes = _server_minutes(conn)
    collect_rates: dict[str, float] = {}
    if minutes > 0:
        for metric, total in conn.execute(
            "SELECT metric, SUM(value) FROM player_metric WHERE metric LIKE 'item_collected:%' "
            "GROUP BY metric"
        ):
            item = metric.split(":", 1)[1]
            if item != "*":
                collect_rates[item] = float(total) / minutes
    return {
        "items": items,
        "recipes": recipes,
        "overrides": overrides,
        "collect_rates": collect_rates,
        "catalog_hashes": kv_get(conn, "catalog_hashes", {}),
    }


def _server_minutes(conn: sqlite3.Connection) -> float:
    row = conn.execute(
        "SELECT COALESCE(SUM(value), 0) FROM player_metric WHERE metric='playtime_s'"
    ).fetchone()
    return float(row[0]) / 60.0


def _load_valuation(conn: sqlite3.Connection, digest: str) -> Valuation | None:
    meta = kv_get(conn, "planner_valuation", None)
    if not meta or meta.get("modset_hash") != digest:
        return None
    values = {
        r[0]: ItemValue(float(r[1]), r[3], r[2])
        for r in conn.execute(
            "SELECT item_id, value, rarity_tier, method FROM item_value WHERE modset_hash=?",
            (digest,),
        )
    }
    if not values:
        return None
    return Valuation(values=values, thresholds=tuple(meta.get("thresholds") or (0, 0, 0, 0)),
                     modset_hash=digest, passes=int(meta.get("passes") or 0))


def _save_valuation(conn: sqlite3.Connection, valuation: Valuation) -> None:
    conn.execute("DELETE FROM item_value")
    conn.executemany(
        "INSERT INTO item_value(item_id, value, rarity_tier, method, modset_hash) "
        "VALUES(?,?,?,?,?)",
        [
            (item, iv.value, iv.rarity_tier, iv.method, valuation.modset_hash)
            for item, iv in valuation.values.items()
        ],
    )
    kv_set(conn, "planner_valuation", {
        "modset_hash": valuation.modset_hash,
        "thresholds": list(valuation.thresholds),
        "passes": valuation.passes,
    })


def _load_model(conn: sqlite3.Connection) -> dict[str, Any] | None:
    row = conn.execute(
        "SELECT params_json FROM planner_model WHERE name=?", (MODEL_NAME,)
    ).fetchone()
    return json.loads(row[0]) if row else None


def _store_snapshot(conn: sqlite3.Connection, player_uuid: str, data: dict, now: float) -> None:
    conn.execute(
        "UPDATE player SET last_snapshot_json=?, snapshot_at=? WHERE player_uuid=?",
        (dumps(data), now, player_uuid),
    )


def _economy(conn: sqlite3.Connection) -> dict[str, list[str]]:
    raw = kv_get(conn, "planner_economy", {}) or {}
    return {
        "allow": [str(x) for x in raw.get("allow") or []],
        "deny": [str(x) for x in raw.get("deny") or []],
        "allow_fallback": [str(x) for x in raw.get("allow_fallback") or []],
    }


def _load_server_context(
    conn: sqlite3.Connection, valuation: Valuation, now: float, difficulty: str, hardcore: bool
) -> ServerContext:
    from cultagent.automation.planner.base_values import BUILTIN_RECIPES

    minutes = _server_minutes(conn)
    rates: dict[str, float] = {}
    if minutes >= MIN_SERVER_MINUTES:
        clauses = " OR ".join("metric LIKE ?" for _ in RATE_FAMILIES)
        for metric, total in conn.execute(
            f"SELECT metric, SUM(value) FROM player_metric WHERE {clauses} "
            "GROUP BY metric",
            tuple(f"{f}:%" for f in RATE_FAMILIES),
        ):
            rates[metric] = float(total) / minutes
        xp = conn.execute(
            "SELECT COALESCE(SUM(value),0) FROM player_metric WHERE metric='xp_gained'"
        ).fetchone()[0]
        if xp:
            rates["xp_gained"] = float(xp) / minutes

    # beta: median value collected per active minute across players with >= 30 minutes.
    per_player: dict[str, list[float]] = {}
    for uuid_, metric, value in conn.execute(
        "SELECT player_uuid, metric, value FROM player_metric "
        "WHERE metric LIKE 'item_collected:%' OR metric='playtime_s'"
    ):
        acc = per_player.setdefault(uuid_, [0.0, 0.0])
        if metric == "playtime_s":
            acc[1] = float(value) / 60.0
        else:
            item = metric.split(":", 1)[1]
            if item != "*":
                acc[0] += valuation.value(item) * float(value)
    betas = sorted(v / m for v, m in per_player.values() if m >= 30.0 and v > 0)
    beta = betas[len(betas) // 2] if betas else DEFAULT_BETA

    worths = kv_get(conn, "planner_worth", {}) or {}
    recent_cut = now - 7 * 86400
    active_worths = [
        float(w.get("worth", 0.0)) for w in worths.values()
        if float(w.get("at", 0.0)) >= recent_cut
    ]
    total_worth = sum(active_worths)
    issued_7d = conn.execute(
        "SELECT COALESCE(SUM(value),0) FROM reward_issued WHERE created_at>=?", (recent_cut,)
    ).fetchone()[0]
    beta *= inflation_scale(float(issued_7d) / 7.0, total_worth)

    catalog = {
        r[0]: (int(r[1] or 64), json.loads(r[2] or "[]"))
        for r in conn.execute("SELECT item_id, max_stack, tags_json FROM catalog_item")
    }
    available = set(catalog) if catalog else None
    peaceful = difficulty == "peaceful"
    recipes = [] if peaceful in valuation.craft_tables else [
        {"type": r[0], "out": r[1], "count": r[2], "in": json.loads(r[3] or "[]")}
        for r in conn.execute("SELECT type, output, count, inputs_json FROM catalog_recipe")
    ]
    extra_gatherable = sorted(
        item for item, (_stack, tags) in catalog.items()
        if any(str(t).lstrip("#").startswith(GATHER_TAG_PREFIXES) for t in tags)
    )
    eco = _economy(conn)
    ctx = ServerContext(
        valuation=valuation,
        difficulty=difficulty,
        hardcore=hardcore,
        server_rates=rates,
        beta=beta,
        daily_cap=daily_cap(active_worths),
        available=available,
        recipes=recipes or BUILTIN_RECIPES,
        max_stack={k: v[0] for k, v in catalog.items()},
        allowlist=eco["allow"],
        extra_deny=eco["deny"],
        allow_fallback=eco["allow_fallback"],
        extra_gatherable=extra_gatherable,
    )
    craft_table(ctx)  # slow for a big modpack, so here on the store thread and not in decide()
    return ctx


def _merge_stats(metrics: dict[str, float], snapshot: dict[str, Any]) -> float:
    """Vanilla stats include history from before automation; take the max per metric."""
    stats = snapshot.get("stats") or {}
    for key, family in STATS_TO_METRIC.items():
        for subject, count in (stats.get(key) or {}).items():
            metric = f"{family}:{subject}"
            metrics[metric] = max(metrics.get(metric, 0.0), float(count))
    custom = stats.get("custom") or {}
    ticks = float(custom.get("minecraft:play_time") or custom.get("play_time") or 0)
    deaths = float(custom.get("minecraft:deaths") or custom.get("deaths") or 0)
    metrics["deaths"] = max(metrics.get("deaths", 0.0), deaths)
    return ticks / 20.0 / 60.0


def _load_player(
    conn: sqlite3.Connection,
    player_uuid: str,
    valuation: Valuation,
    now: float,
    *,
    server_rates: dict[str, float],
) -> PlayerContext | None:
    row = conn.execute(
        "SELECT last_name, last_snapshot_json, dim FROM player WHERE player_uuid=?",
        (player_uuid,),
    ).fetchone()
    if row is None:
        return None
    snapshot = json.loads(row[1]) if row[1] else {}
    metrics = {k: float(v) for k, v in ledger.player_metrics(conn, player_uuid).items()}
    stats_minutes = _merge_stats(metrics, snapshot)
    active_minutes = max(metrics.get("playtime_s", 0.0) / 60.0, stats_minutes)
    hours = max(active_minutes / 60.0, 1.0)
    week_ms = (now - 7 * 86400) * 1000
    sessions_7d = conn.execute(
        "SELECT COUNT(*) FROM event WHERE player_uuid=? AND type='player_join' AND ts>=?",
        (player_uuid, week_ms),
    ).fetchone()[0]
    dims = {m.split(":", 1)[1] for m in metrics if m.startswith("dimension_changed:")}
    advancements = [m.split(":", 1)[1] for m in metrics if m.startswith("advancement_earned:")]
    for adv in list(advancements) + list(snapshot.get("advancements") or []):
        if str(adv).startswith("minecraft:nether/"):
            dims.add("minecraft:the_nether")
        if str(adv).startswith("minecraft:end/"):
            dims.add("minecraft:the_end")
    dimension = str(snapshot.get("dim") or row[2] or "minecraft:overworld")
    dims.add(dimension)
    tier = progression_tier(snapshot, advancements=advancements, dimensions_visited=dims)
    worth = inventory_worth(valuation, snapshot)

    worths = kv_get(conn, "planner_worth", {}) or {}
    population = [float(w.get("worth", 0.0)) for k, w in worths.items() if k != player_uuid]

    comfort_raw = (kv_get(conn, "planner_comfort", {}) or {}).get(player_uuid)
    cold = cold_start_comfort(metrics.get("playtime_s", 0.0), int(metrics.get("sessions", 0)))
    comfort = Comfort.from_json(comfort_raw, cold)

    day0 = _day_start(now)
    decisions = conn.execute(
        "SELECT context_json, reward, resolved_at, created_at FROM planner_decision "
        "WHERE player_uuid=? ORDER BY created_at DESC LIMIT 200",
        (player_uuid,),
    ).fetchall()
    recent_families: list[str] = []
    completed = resolved = 0
    outstanding_today = 0.0
    offers_today = 0
    for ctx_json, reward, resolved_at, created_at in decisions:
        ctx = json.loads(ctx_json)
        if len(recent_families) < FAMILY_MEMORY:
            recent_families.append(str(ctx.get("family_key")))
        if resolved_at is not None and reward is not None:
            resolved += 1
            completed += 1 if float(reward) >= 1.0 else 0
        if created_at is not None and created_at >= day0:
            offers_today += 1
            if resolved_at is None:
                outstanding_today += float(ctx.get("reward_value") or 0.0)
    issued_today = conn.execute(
        "SELECT COALESCE(SUM(value),0) FROM reward_issued WHERE player_uuid=? AND day=?",
        (player_uuid, _day(now)),
    ).fetchone()[0]
    return PlayerContext(
        uuid=player_uuid,
        name=str(row[0] or ""),
        tier=tier,
        worth=worth,
        worth_percentile=worth_percentile(worth, population),
        active_minutes=active_minutes,
        sessions_7d=float(sessions_7d),
        deaths_per_hour=metrics.get("deaths", 0.0) / hours,
        xp_level=int(snapshot.get("xp_level") or metrics.get("xp_level_max", 0)),
        dimension=dimension,
        dims_visited=dims,
        metrics=metrics,
        owned=owned_counts(snapshot),
        comfort=comfort.target,
        recent_families=list(reversed(recent_families)),
        completion_rate=(completed + 1.0) / (resolved + 2.0),
        issued_today=float(issued_today) + outstanding_today,
        offers_today=offers_today,
    )


def _record_decision(
    conn: sqlite3.Connection, decision: Decision, doc: dict, player: PlayerContext, now: float
) -> None:
    c = decision.candidate
    context = {
        "features": [round(x, 8) for x in decision.features],
        "difficulty": c.difficulty,
        "effort_min": c.effort_min,
        "family_key": c.family_key,
        "template": c.template,
        "reward_value": decision.bundle.value,
        "reward_rarity": decision.bundle.rarity,
        "comfort": player.comfort,
        "explored": decision.explored,
        "mission_id": doc["mission_id"],
    }
    conn.execute(
        "INSERT INTO planner_decision(decision_id, player_uuid, context_json, candidates_json, "
        "chosen, propensity, created_at) VALUES(?,?,?,?,?,?,?)",
        (
            decision.decision_id,
            player.uuid,
            dumps(context),
            dumps(decision.explain.get("top", [])),
            doc["mission_id"],
            decision.propensity,
            now,
        ),
    )
    worths = kv_get(conn, "planner_worth", {}) or {}
    worths[player.uuid] = {"worth": round(player.worth, 4), "at": now}
    kv_set(conn, "planner_worth", worths)


def _drop_decision(conn: sqlite3.Connection, decision_id: str) -> None:
    conn.execute(
        "DELETE FROM planner_decision WHERE decision_id=? AND resolved_at IS NULL", (decision_id,)
    )


def _resolve_decision(
    conn: sqlite3.Connection, decision_id: str, outcome: str, now: float, alpha0: float
) -> str | None:
    """Delayed bandit update + comfort + issued value. Idempotent: returns None if done."""
    if outcome not in OUTCOME_REWARD:
        raise ValueError(f"unknown outcome: {outcome}")
    row = conn.execute(
        "SELECT player_uuid, context_json, resolved_at FROM planner_decision "
        "WHERE decision_id=?",
        (decision_id,),
    ).fetchone()
    if row is None or row[2] is not None:
        return None
    player_uuid, ctx = row[0], json.loads(row[1])
    reward = OUTCOME_REWARD[outcome]
    model = LinUCB.from_json(_load_model(conn), D_FEATURES, alpha0)
    features = [float(x) for x in ctx.get("features") or []]
    if len(features) == D_FEATURES:
        model.update(features, reward)
        conn.execute(
            "INSERT INTO planner_model(name, params_json, updated_at) VALUES(?,?,?) "
            "ON CONFLICT(name) DO UPDATE SET params_json=excluded.params_json, "
            "updated_at=excluded.updated_at",
            (MODEL_NAME, dumps(model.to_json()), now),
        )
    comforts = kv_get(conn, "planner_comfort", {}) or {}
    state = Comfort.from_json(comforts.get(player_uuid), float(ctx.get("comfort") or 15.0))
    comforts[player_uuid] = update_comfort(
        state, outcome, float(ctx.get("difficulty") or 0.0)
    ).to_json()
    kv_set(conn, "planner_comfort", comforts)
    if outcome == "completed":
        conn.execute(
            "INSERT INTO reward_issued(player_uuid, day, value, source, created_at) "
            "VALUES(?,?,?,?,?)",
            (player_uuid, _day(now), float(ctx.get("reward_value") or 0.0), "planner", now),
        )
    conn.execute(
        "UPDATE planner_decision SET reward=?, resolved_at=? WHERE decision_id=?",
        (reward, now, decision_id),
    )
    return player_uuid
