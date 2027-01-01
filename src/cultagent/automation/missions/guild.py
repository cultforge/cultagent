"""Guild missions: cloud-authored missions for the guild's assigned servers (plan §5.2).

The cloud contract is **proposed, not yet agreed** (plan §11 Q1). Everything here sits behind
a capability check: until the API answers ``GET /v1/agent/guild/missions`` (or pushes a
``desired_missions`` message) the sync stays idle and retries hourly.

Gating, in order: the mission's guild must be the agent's guild; each ``guild_server_id`` must
map to a local server through an **active, primary** binding; the server must have automation
and guild missions enabled. Then the server owner's local policy decides (approve / auto / off,
typed rewards only, denylist, value cap).
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any

from cultagent.automation.config import AutomationSection, server_prefs
from cultagent.automation.rules.repo import catalog_items
from cultagent.automation.rules.schema import RuleValidationError
from cultagent.automation.store import kv_get

from . import repo
from .models import GUILD_REWARD_KINDS, Mission, parse_mission

if TYPE_CHECKING:
    from cultagent.automation.runtime import ServerAutomation

logger = logging.getLogger("cultagent.automation.guild_missions")

CAPABILITIES = ("automation.v1", "missions.v1")
MISSING_CONTRACT = {404, 405, 501}
RETRY_UNSUPPORTED_S = 3600.0
REFRESH_S = 900.0


def is_denied(item_id: str) -> bool:
    try:
        from cultagent.automation.planner.denylist import is_denied as planner_is_denied
    except ImportError:  # pragma: no cover - planner package always ships
        return item_id in _FALLBACK_DENYLIST
    return bool(planner_is_denied(item_id))


_FALLBACK_DENYLIST = frozenset(
    {
        "minecraft:command_block",
        "minecraft:chain_command_block",
        "minecraft:repeating_command_block",
        "minecraft:command_block_minecart",
        "minecraft:structure_block",
        "minecraft:structure_void",
        "minecraft:jigsaw",
        "minecraft:barrier",
        "minecraft:light",
        "minecraft:debug_stick",
        "minecraft:spawner",
        "minecraft:bedrock",
        "minecraft:end_portal_frame",
        "minecraft:knowledge_book",
    }
)


class GuildMissionSync:
    """Agent-wide: one desired-state version, fanned out to per-server MissionServices."""

    def __init__(
        self,
        settings: AutomationSection,
        *,
        state_file: Path,
        runtimes: dict[str, ServerAutomation],
        servers: Any,
        app: Any = None,
        audit: Any = None,
        clock: Any = time.time,
    ) -> None:
        self.settings = settings
        self.state_file = Path(state_file)
        self.runtimes = runtimes
        self.servers = servers
        self.app = app
        self.audit = audit
        self.clock = clock
        self.capability: str = "unknown"  # unknown | supported | unsupported
        self.version: int = -1
        self.last_fetch: float = 0.0
        self.last_error: str | None = None
        self.unavailable: dict[str, dict[str, Any]] = {}
        self._lock = asyncio.Lock()
        self._load_state()

    # --- state ---

    def _load_state(self) -> None:
        try:
            data = json.loads(self.state_file.read_text(encoding="utf-8"))
            self.version = int(data.get("version", -1))
        except (OSError, ValueError):
            self.version = -1

    def _save_state(self) -> None:
        self.state_file.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.state_file.with_suffix(".tmp")
        tmp.write_text(json.dumps({"version": self.version}), encoding="utf-8")
        tmp.replace(self.state_file)

    def _token(self) -> str | None:
        if self.app is None:
            return None
        try:
            return self.app.identity_store.load_credentials().token
        except Exception:  # noqa: BLE001
            return None

    def _guild_id(self) -> str | None:
        if self.app is None:
            return None
        identity = self.app.identity_store.load_identity()
        return str(identity.guild_id) if identity is not None and identity.guild_id else None

    # --- cloud I/O ---

    async def fetch(self, *, force: bool = False) -> dict[str, Any]:
        """Pull ``GET /v1/agent/guild/missions?since_version=N`` (startup / reconnect / hourly)."""
        now = self.clock()
        recently = now - self.last_fetch < RETRY_UNSUPPORTED_S
        if self.capability == "unsupported" and not force and recently:
            return {"skipped": "unsupported"}
        token = self._token()
        if not token or self._guild_id() is None:
            return {"skipped": "no_guild"}
        from cultagent.cloud.client import CloudError

        self.last_fetch = now
        try:
            body = await self.app.cloud_client.get_guild_missions(
                token, since_version=self.version if self.version >= 0 else None
            )
        except CloudError as exc:
            if exc.status_code in MISSING_CONTRACT:
                self.capability = "unsupported"
                self.last_error = f"contract_unavailable ({exc.status_code})"
                return {"skipped": "unsupported"}
            self.last_error = str(exc)[:200]
            return {"error": self.last_error}
        data = body.get("data") if isinstance(body.get("data"), dict) else body
        self.capability = "supported"
        if "missions" not in data:
            return {"unchanged": True}
        return await self.apply_desired(int(data.get("version", 0)), data.get("missions") or [])

    async def tick(self) -> dict[str, Any]:
        out: dict[str, Any] = {}
        if self.clock() - self.last_fetch >= REFRESH_S:
            out["fetch"] = await self.fetch()
        out["reports"] = await self.flush_reports()
        return out

    # --- desired state ---

    async def apply_desired(self, version: int, documents: list[Any]) -> dict[str, Any]:
        """Apply a full desired set (``desired_missions`` poll item / WS message)."""
        async with self._lock:
            self.capability = "supported"
            if version <= self.version:
                return {"ignored": "stale_version", "version": self.version}
            guild_id = self._guild_id()
            per_server: dict[str, list[Mission]] = {sid: [] for sid in self.runtimes}
            rejected: list[dict[str, Any]] = []
            for doc in documents:
                if not isinstance(doc, dict):
                    continue
                mission, reason = self._parse(doc)
                if mission is None:
                    rejected.append({"mission_id": doc.get("mission_id"), "reason": reason})
                    continue
                if guild_id is None or mission.guild_id != guild_id:
                    rejected.append({"mission_id": mission.mission_id, "reason": "foreign_guild"})
                    continue
                for local_id in await self._targets(mission):
                    per_server.setdefault(local_id, []).append(mission)
            applied: dict[str, Any] = {}
            for local_id, missions in per_server.items():
                service = await self._mission_service(local_id)
                if service is None:
                    if missions:
                        self.unavailable[local_id] = {
                            "missions": [m.mission_id for m in missions],
                            "reason": "server_not_eligible",
                        }
                    continue
                self.unavailable.pop(local_id, None)
                applied[local_id] = await apply_guild_missions(
                    service, missions, self.settings, prefs=await self._prefs(local_id)
                )
            self.version = version
            await asyncio.to_thread(self._save_state)
            if self.audit is not None:
                await self.audit(
                    operation="automation.guild_missions.sync",
                    result="applied",
                    extra={"version": version, "servers": sorted(applied), "rejected": len(rejected)},
                )
            return {"version": version, "applied": applied, "rejected": rejected}

    def _parse(self, doc: dict[str, Any]) -> tuple[Mission | None, str]:
        doc = dict(doc)
        doc.setdefault("source", "guild")
        if doc.get("source") != "guild":
            return None, "not_guild_source"
        try:
            return parse_mission(doc), ""
        except RuleValidationError as exc:
            if any("event" in str(e.get("loc")) for e in exc.errors):
                return None, "unsupported_objective"
            return None, "invalid"

    async def _targets(self, mission: Mission) -> list[str]:
        """Local server ids for the mission scope via active **primary** bindings only."""
        bindings = getattr(self.app, "bindings", None)
        if bindings is None:
            return []
        out = []
        for guild_server_id in mission.guild_server_ids:
            binding = bindings.binding_for_server(guild_server_id)
            if binding is None or not bindings.is_primary_binding(binding):
                continue
            local_id = bindings.local_server_id_for(guild_server_id)
            if local_id and local_id not in out:
                out.append(local_id)
        return out

    async def _prefs(self, server_id: str):
        record = await self.servers.get(server_id)
        return server_prefs(getattr(record, "metadata", None))

    async def _mission_service(self, server_id: str):
        runtime = self.runtimes.get(server_id)
        if runtime is None:
            return None
        prefs = await self._prefs(server_id)
        if not prefs.guild_missions:
            return None
        return getattr(runtime, "missions", None)

    # --- reports ---

    async def flush_reports(self) -> dict[str, Any]:
        token = self._token()
        if not token or self.capability != "supported":
            return {"skipped": self.capability if token else "unregistered"}
        from cultagent.cloud.client import CloudError

        sent = failed = dropped = 0
        identity = self.app.identity_store.load_identity()
        node_id = str(getattr(identity, "cloud_node_id", None) or getattr(identity, "node_id", ""))
        for server_id, runtime in list(self.runtimes.items()):
            if getattr(runtime, "missions", None) is None:
                continue
            batches = await runtime.store.write(repo.seal_reports)
            if not batches:
                continue
            binding = self._binding_for_local(server_id)
            guild_server_id = (
                self.app.bindings.cloud_server_id(binding) if binding is not None else None
            )
            if binding is None or not self.app.bindings.is_primary_binding(binding):
                continue  # keep until the server is (again) the primary host
            for batch in batches:
                body = {
                    "batch_id": batch["batch_id"],
                    "batch_seq": batch["batch_seq"],
                    "agent_node_id": node_id,
                    "session_fingerprint": runtime.hello.boot_id if runtime.hello else None,
                    "binding_id": str(binding.get("id") or binding.get("binding_id") or "")
                    or None,
                    "guild_server_id": guild_server_id,
                    "local_server_id": server_id,
                    "items": [i for i in batch["items"] if i.get("kind") == "progress"],
                    "missions": [i for i in batch["items"] if i.get("kind") == "status"],
                }
                try:
                    await self.app.cloud_client.post_guild_mission_progress(token, body)
                except CloudError as exc:
                    if exc.status_code == 403:
                        # Unverified guild: non-fatal, like score batches. Drop the batch.
                        await runtime.store.write(repo.report_sent, batch["batch_id"])
                        dropped += 1
                        continue
                    if exc.status_code in MISSING_CONTRACT:
                        self.capability = "unsupported"
                    await runtime.store.write(repo.report_failed, batch["batch_id"], str(exc))
                    failed += 1
                    break  # keep batch order per server
                await runtime.store.write(repo.report_sent, batch["batch_id"])
                sent += 1
        return {"sent": sent, "failed": failed, "dropped_403": dropped}

    def _binding_for_local(self, local_id: str) -> dict[str, Any] | None:
        for binding in self.app.bindings.active_bindings():
            local = self.app.bindings.local_server_id_for(
                self.app.bindings.cloud_server_id(binding) or ""
            )
            if local == local_id and binding.get("scope", "guild") != "personal":
                return binding
        return None

    def status(self) -> dict[str, Any]:
        return {
            "capability": self.capability,
            "version": self.version,
            "last_error": self.last_error,
            "unavailable": self.unavailable,
        }


async def apply_guild_missions(
    service: Any, missions: list[Mission], settings: AutomationSection, *, prefs: Any
) -> dict[str, Any]:
    """Upsert the server's desired guild missions under the local policy; withdraw the rest."""
    policy = prefs.guild_source or settings.missions.guild_source
    allow_commands = (
        prefs.allow_cloud_commands
        if prefs.allow_cloud_commands is not None
        else settings.missions.allow_cloud_commands
    )
    runtime = service.runtime
    known_items, existing, approvals = await runtime.store.read(_known_and_existing)
    outcome: dict[str, Any] = {"active": [], "pending_approval": [], "unavailable": {}}
    desired_ids = set()
    for mission in missions:
        desired_ids.add(mission.mission_id)
        state, reason, mission = await _policy_state(
            service, mission, policy, allow_commands, known_items, approvals, settings
        )
        await service.upsert(mission, state=state, reason=reason)
        annotations = {
            k: mission.meta.get(k) for k in ("est_minutes", "reward_value", "reward_rarity")
        }
        now = service.clock()
        await runtime.store.write(
            lambda conn, m=mission, s=state, r=reason, a=annotations, t=now: repo.report_status(
                conn,
                m,
                "pending_owner_approval" if s == "pending_approval" else s,
                t,
                reason=r,
                annotations=a,
            )
        )
        if state == "unavailable":
            outcome["unavailable"][mission.mission_id] = reason
        else:
            outcome[state].append(mission.mission_id)
    for mission_id, state in existing.items():
        if mission_id.startswith("guild:") and mission_id not in desired_ids and state in (
            "active",
            "pending_approval",
        ):
            await service.set_state(mission_id, "withdrawn", "removed_by_guild")
            outcome.setdefault("withdrawn", []).append(mission_id)
    return outcome


def rewards_sha(mission: Mission) -> str:
    """Approval is bound to the reward bundle: a guild raising rewards needs a new approval."""
    blob = json.dumps(
        [a.model_dump(mode="json", exclude_none=True) for a in mission.rewards], sort_keys=True
    )
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


def approval_key(mission_id: str) -> str:
    return f"mission_approved:{mission_id}"


def _known_and_existing(conn) -> tuple[set[str], dict[str, str], dict[str, str]]:
    existing = {
        r[0]: r[1]
        for r in conn.execute("SELECT mission_id, state FROM mission WHERE source='guild'")
    }
    approvals = {mid: kv_get(conn, approval_key(mid)) for mid in existing}
    return catalog_items(conn), existing, {k: v for k, v in approvals.items() if v}


async def _policy_state(
    service: Any,
    mission: Mission,
    policy: str,
    allow_commands: bool,
    known_items: set[str],
    approvals: dict[str, str],
    settings: AutomationSection,
) -> tuple[str, str | None, Mission]:
    if policy == "off":
        return "unavailable", "policy_rejected:guild_source_off", mission
    kinds = set(mission.reward_kinds())
    if "run_command" in kinds and not allow_commands:
        return "unavailable", "policy_rejected:cloud_commands", mission
    if kinds - GUILD_REWARD_KINDS - ({"run_command"} if allow_commands else set()):
        return "unavailable", "policy_rejected:reward_kind", mission
    items = set(mission.reward_items()) | mission.objective_items()
    if any(is_denied(i) for i in mission.reward_items()):
        return "unavailable", "policy_rejected:denylisted_item", mission
    if known_items and items - known_items:
        return "unavailable", "unknown_item", mission
    value = await _reward_value(service, mission)
    meta = dict(mission.meta)
    if value is not None:
        meta["reward_value"] = round(value, 2)
        planner = getattr(service.runtime, "planner", None)
        if planner is not None:
            try:
                meta["reward_rarity"] = planner.rarity_of(value)
            except Exception:  # noqa: BLE001
                logger.debug("rarity unavailable for %s", mission.mission_id)
    mission = mission.model_copy(update={"meta": meta})
    cap = settings.missions.reward_value_cap
    over = value is None or value > cap
    if over:
        mode = settings.missions.reward_over_cap
        if mode == "reject":
            return "unavailable", "policy_rejected:reward_over_cap", mission
        if mode == "clamp" and value is not None:
            mission = _clamp(mission, cap / value)
        elif approvals.get(mission.mission_id) != rewards_sha(mission):
            reason = "reward_over_cap" if value is not None else "reward_unvalued"
            return "pending_approval", reason, mission
    if policy == "approve" and approvals.get(mission.mission_id) != rewards_sha(mission):
        return "pending_approval", "owner_approval_required", mission
    return "active", None, mission


async def _reward_value(service: Any, mission: Mission) -> float | None:
    items = mission.reward_items()
    if not items:
        return 0.0
    planner = getattr(service.runtime, "planner", None)
    if planner is None:
        return None
    try:
        values = await planner.value_items(sorted(items))
    except Exception:  # noqa: BLE001 — valuation unavailable: ask the owner
        return None
    total = 0.0
    for item, count in items.items():
        entry = values.get(item)
        value = entry.get("value") if isinstance(entry, dict) else entry
        if value is None:
            return None
        total += float(value) * count
    return total


def _clamp(mission: Mission, factor: float) -> Mission:
    rewards = []
    for action in mission.rewards:
        if action.give_items is not None:
            stacks = [
                s.model_copy(update={"count": max(1, int(s.count * factor))})
                for s in action.give_items.items
            ]
            give = action.give_items.model_copy(update={"items": stacks})
            action = action.model_copy(update={"give_items": give})
        rewards.append(action)
    return mission.model_copy(update={"rewards": rewards})
