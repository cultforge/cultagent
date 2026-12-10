"""Automation configuration (plan Appendix A) and per-server opt-in metadata."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator

DEFAULT_COMMAND_ALLOWLIST = (
    "give",
    "effect",
    "xp",
    "tp",
    "title",
    "tellraw",
    "playsound",
    "particle",
    "summon",
    "clear",
    "advancement",
)

#: The only (loader, Minecraft version) pair the bundled bridge supports.
SUPPORTED_LOADER = "forge"
SUPPORTED_MC_VERSION = "1.20.1"


class BridgeSettings(BaseModel):
    bind_host: str = "127.0.0.1"
    port: int = 0
    handshake_timeout_s: float = 5.0
    connect_grace_s: float = 120.0
    max_frame_bytes: int = 262144
    max_frames_per_s: int = 50
    ping_interval_s: float = 15.0
    idle_timeout_s: float = 45.0

    @field_validator("bind_host")
    @classmethod
    def _loopback_only(cls, value: str) -> str:
        # Forced to loopback like the panel; a non-loopback value is ignored.
        return value if value in {"127.0.0.1", "::1", "localhost"} else "127.0.0.1"


class StorageSettings(BaseModel):
    event_retention_days: int = 30
    # FULL: every ingest/execution commit is fsynced before the mod gets its ack (plan §4.7).
    synchronous: Literal["FULL", "NORMAL"] = "FULL"


class ExecutorSettings(BaseModel):
    max_inflight_per_server: int = 16
    action_deadline_s: float = 10.0
    force_player_save_on_reward: bool = True
    retry_base_s: float = 2.0
    deferred_retry_s: float = 60.0


class CommandSettings(BaseModel):
    permission_level: int = Field(default=2, ge=0, le=4)
    allowlist: list[str] = Field(default_factory=lambda: list(DEFAULT_COMMAND_ALLOWLIST))

    @field_validator("permission_level")
    @classmethod
    def _cap_level(cls, value: int) -> int:
        # Levels above 2 need owner + explicit config; the mod caps at 2 regardless.
        return min(value, 2)


class MissionSettings(BaseModel):
    max_active_per_player: int = 3
    max_offers_per_day: int = 6
    guild_source: Literal["auto", "approve", "off"] = "approve"
    allow_cloud_commands: bool = False
    reward_over_cap: Literal["clamp", "approve", "reject"] = "approve"
    #: Local value cap for one guild mission's rewards (planner valuation units; 1 = cobblestone).
    reward_value_cap: float = Field(default=4096.0, ge=0)
    #: Seconds between mission maintenance passes (expiry, offers, upstream reports).
    tick_s: float = Field(default=30.0, ge=1)


class PlannerSettings(BaseModel):
    enabled: bool = True
    cpu_budget_pct: float = 2.0
    snapshot_interval_s: int = 600
    epsilon: float = 0.1
    decision_interval_s: int = 1800
    alpha0: float = 1.0


class AutomationSection(BaseModel):
    """``automation:`` section of config.yaml. Servers still opt in individually."""

    enabled: bool = True
    bridge: BridgeSettings = Field(default_factory=BridgeSettings)
    storage: StorageSettings = Field(default_factory=StorageSettings)
    executor: ExecutorSettings = Field(default_factory=ExecutorSettings)
    commands: CommandSettings = Field(default_factory=CommandSettings)
    missions: MissionSettings = Field(default_factory=MissionSettings)
    planner: PlannerSettings = Field(default_factory=PlannerSettings)


class ServerAutomationPrefs(BaseModel):
    """``ServerRecord.metadata["automation"]`` (no catalog migration needed)."""

    enabled: bool = False
    planner: bool = True
    guild_missions: bool = True
    guild_source: Literal["auto", "approve", "off"] | None = None
    allow_cloud_commands: bool | None = None


def server_prefs(metadata: dict[str, Any] | None) -> ServerAutomationPrefs:
    raw = (metadata or {}).get("automation")
    if not isinstance(raw, dict):
        return ServerAutomationPrefs()
    try:
        return ServerAutomationPrefs.model_validate(raw)
    except Exception:  # noqa: BLE001 — malformed metadata never enables automation
        return ServerAutomationPrefs()


def eligibility(record: Any) -> tuple[bool, str]:
    """Return ``(eligible, reason)`` for a ServerRecord (plan §4.8 first row)."""
    loader = str(getattr(record, "loader", "") or "").lower()
    version = str(getattr(record, "minecraft_version", "") or "")
    if loader != SUPPORTED_LOADER or version != SUPPORTED_MC_VERSION:
        got = f"{loader or '?'} {version or '?'}"
        return False, f"unsupported: requires forge {SUPPORTED_MC_VERSION} (got {got})"
    if not server_prefs(getattr(record, "metadata", None)).enabled:
        return False, "disabled"
    return True, "eligible"
