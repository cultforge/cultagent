"""Advanced settings for the local panel: agent-wide config.yaml keys and per-server record fields.

Each spec carries what the panel needs to render, validate and explain a field (label, help,
bounds, default, danger note). Only keys the agent really reads are listed. Writes are
validated again here; the panel's checks are a convenience.
"""

from __future__ import annotations

import logging
import shutil
from pathlib import Path
from typing import Any

import yaml

from cultagent.servers.java import check_java, required_java_major
from cultagent.servers.models import ServerRecord
from cultagent.settings import AgentConfig

logger = logging.getLogger("cultagent.config.advanced")

Spec = dict[str, Any]


def _spec(key: str, group: str, label: str, help: str, kind: str, **extra: Any) -> Spec:
    return {"key": key, "group": group, "label": label, "help": help, "type": kind, **extra}


AGENT_SPECS: list[Spec] = [
    _spec("local.bind_port", "Panel", "Panel port", "Port of this panel and the local API on 127.0.0.1. The launcher looks for the agent here.", "int", min=1024, max=65535, restart=True,
          danger="The panel moves to the new port after the agent restarts. Update any bookmark or launcher setting that points at the old port."),
    _spec("logging.level", "Panel", "Log level", "How much the agent writes to its log file. DEBUG is noisy; use it only while chasing a problem.", "choice", choices=["DEBUG", "INFO", "WARNING", "ERROR"]),
    _spec("local.auto_start_servers", "Servers", "Start servers with the agent", "Starts every server marked 'Start with the agent' when CultAgent starts.", "bool", restart=True),
    _spec("servers.java_path", "Servers", "Default Java", "Java used by servers that have no Java of their own, when it is new enough for them. Automatic picks the newest installed Java each server can run on.", "java", placeholder="automatic"),
    _spec("cloud.poll_interval_seconds", "Cloud sync", "Command poll interval", "Seconds between checks for commands from CultForge when the realtime link is off.", "int", min=5, max=3600, restart=True),
    _spec("cloud.telemetry_interval_seconds", "Cloud sync", "Telemetry interval", "Seconds between status and metrics reports to CultForge.", "int", min=5, max=3600, restart=True),
    _spec("cloud.live_share_interval_seconds", "Cloud sync", "Live share interval", "Seconds between live player and console updates shared with CultForge (3 to 10).", "int", min=3, max=10, restart=True),
    _spec("cloud.realtime_enabled", "Cloud sync", "Realtime link", "Use the CultForge WebSocket when the cloud offers one; otherwise poll over HTTPS.", "bool", restart=True),
    _spec("cloud.control_plane_enabled", "Cloud sync", "Remote control from CultForge", "Lets CultForge send commands (start, stop, install) to this agent.", "bool", restart=True,
          danger="Turning this off stops all remote control from the website and the launcher's cloud features."),
    _spec("updates.auto_update", "Updates", "Automatic updates", "Download new cf-agent releases from GitHub, check them, and install them while no server is running. The agent restarts itself.", "bool", restart=True),
    _spec("updates.check_interval_hours", "Updates", "Update check interval", "Hours between update checks (the agent also checks shortly after it starts).", "float", min=0.25, max=168, restart=True),
    _spec("automation.enabled", "Automation", "Automation", "Agent-wide switch for player automation. Servers still opt in one by one.", "bool", restart=True),
    _spec("automation.planner.enabled", "Automation", "Mission planner", "Lets the planner offer missions to players on servers that use automation.", "bool", restart=True),
    _spec("automation.missions.max_active_per_player", "Automation", "Active missions per player", "Most missions one player can hold at once.", "int", min=0, max=50, restart=True),
    _spec("automation.missions.max_offers_per_day", "Automation", "Offers per player per day", "Most mission offers one player gets in a day.", "int", min=0, max=100, restart=True),
    _spec("automation.missions.guild_source", "Automation", "Guild missions", "auto runs missions your guild publishes, approve waits for you, off ignores them.", "choice", choices=["auto", "approve", "off"], restart=True),
    _spec("automation.missions.reward_over_cap", "Automation", "Rewards over the cap", "What to do with a guild mission whose rewards exceed the value cap.", "choice", choices=["clamp", "approve", "reject"], restart=True),
    _spec("automation.missions.reward_value_cap", "Automation", "Reward value cap", "Highest reward value one guild mission may give (1 = one cobblestone).", "float", min=0, max=1_000_000, restart=True),
    _spec("automation.missions.allow_cloud_commands", "Automation", "Commands in guild missions", "Lets guild missions run their own server commands as rewards.", "bool", restart=True,
          danger="Guild missions could then run commands on your server. Turn on only for guilds you trust."),
    _spec("automation.storage.event_retention_days", "Automation", "Event history", "Days of automation events kept on disk.", "int", min=1, max=3650, restart=True),
]

SERVER_SPECS: list[Spec] = [
    _spec("auto_start", "Lifecycle", "Start with the agent", "Start this server when CultAgent starts (needs 'Start servers with the agent' in Agent settings).", "bool"),
    _spec("crash_detection", "Lifecycle", "Crash detection", "Watch the server process and record crashes.", "bool"),
    _spec("auto_restart", "Lifecycle", "Restart after a crash", "Restart a crashed server automatically. After 3 crashes in 10 minutes the agent stops retrying.", "bool"),
    _spec("stop_command", "Lifecycle", "Stop command", "Console command sent to stop the server cleanly.", "str", maxlength=100,
          danger="If the server does not understand this command it is killed after the stop timeout, which can lose unsaved world data."),
    _spec("shutdown_timeout_seconds", "Lifecycle", "Stop timeout", "Seconds to wait for a clean stop before the process is killed.", "int", min=5, max=900),
    _spec("java_path", "Java", "Java for this server", "Java that runs this server. Automatic uses the agent default if it is new enough, otherwise the newest Java that fits this Minecraft version.", "java", placeholder="automatic"),
]


def _defaults_from(model: Any, specs: list[Spec]) -> None:
    for spec in specs:
        node: Any = model
        for part in spec["key"].split("."):
            node = getattr(node, part)
        spec["default"] = node


_defaults_from(AgentConfig(), AGENT_SPECS)
for _s in SERVER_SPECS:
    _s["default"] = ServerRecord.model_fields[_s["key"]].default

_AGENT_BY_KEY = {s["key"]: s for s in AGENT_SPECS}
_SERVER_BY_KEY = {s["key"]: s for s in SERVER_SPECS}


def coerce(spec: Spec, value: Any) -> Any:
    """Validate one value against its spec; raise ValueError with a readable message."""
    label = spec["label"]
    kind = spec["type"]
    if kind == "bool":
        if not isinstance(value, bool):
            raise ValueError(f"{label}: expected on/off")
        return value
    if kind in {"int", "float"}:
        if isinstance(value, bool) or not isinstance(value, (int, float, str)):
            raise ValueError(f"{label}: expected a number")
        try:
            num = int(value) if kind == "int" else float(value)
        except (TypeError, ValueError):
            raise ValueError(f"{label}: expected a {'whole ' if kind == 'int' else ''}number") from None
        if kind == "int" and float(value) != num:
            raise ValueError(f"{label}: expected a whole number")
        lo, hi = spec.get("min"), spec.get("max")
        if (lo is not None and num < lo) or (hi is not None and num > hi):
            raise ValueError(f"{label}: must be between {lo} and {hi}")
        return num
    text = str(value if value is not None else "").strip()
    if "\n" in text or "\r" in text:
        raise ValueError(f"{label}: must be one line")
    if kind == "choice":
        if text not in spec["choices"]:
            raise ValueError(f"{label}: must be one of {', '.join(spec['choices'])}")
        return text
    if kind == "java" and text.lower() == "auto":
        return ""
    if kind in {"path", "java"}:
        if text and not Path(text).expanduser().is_file():
            raise ValueError(f"{label}: no file at {text}")
        if kind == "java" and text:
            try:
                check_java(text)
            except ValueError as exc:
                raise ValueError(f"{label}: {exc}") from None
        return text
    if len(text) > int(spec.get("maxlength") or 500):
        raise ValueError(f"{label}: too long")
    if spec["key"] == "stop_command":
        text = text.lstrip("/")
        if not text:
            raise ValueError(f"{label}: cannot be empty")
    return text


# ------------------------------------------------------------------ agent-wide


def _read_raw(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {}
    with path.open(encoding="utf-8") as fh:
        raw = yaml.safe_load(fh) or {}
    if not isinstance(raw, dict):
        raise ValueError(f"{path} is not a YAML mapping")
    return raw


def _get(tree: dict[str, Any], key: str) -> Any:
    node: Any = tree
    for part in key.split("."):
        if not isinstance(node, dict) or part not in node:
            return None
        node = node[part]
    return node


def agent_settings_payload(config: AgentConfig, path: Path) -> dict[str, Any]:
    raw = _read_raw(path)
    values: dict[str, Any] = {}
    for spec in AGENT_SPECS:
        node: Any = config
        for part in spec["key"].split("."):
            node = getattr(node, part)
        values[spec["key"]] = node
    return {
        "ok": True,
        "config_path": str(path),
        "config_exists": path.is_file(),
        "specs": AGENT_SPECS,
        "values": values,
        "in_file": [s["key"] for s in AGENT_SPECS if _get(raw, s["key"]) is not None],
    }


def save_agent_settings(path: Path, changes: dict[str, Any]) -> dict[str, Any]:
    """Merge validated changes into config.yaml (a .bak copy is kept). Returns applied keys."""
    if not isinstance(changes, dict) or not changes:
        raise ValueError("no changes")
    clean: dict[str, Any] = {}
    for key, value in changes.items():
        spec = _AGENT_BY_KEY.get(key)
        if spec is None:
            raise ValueError(f"unknown or read-only setting: {key}")
        clean[key] = coerce(spec, value)
    raw = _read_raw(path)
    for key, value in clean.items():
        node = raw
        *parents, leaf = key.split(".")
        for part in parents:
            child = node.get(part)
            if not isinstance(child, dict):
                child = node[part] = {}
            node = child
        node[leaf] = value
    AgentConfig.model_validate(raw)  # whole file must still load
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.is_file():
        shutil.copy2(path, path.with_name(path.name + ".bak"))
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(yaml.safe_dump(raw, sort_keys=False, allow_unicode=True), encoding="utf-8")
    tmp.replace(path)
    if "logging.level" in clean:
        logging.getLogger().setLevel(clean["logging.level"])
    restart = [k for k in clean if _AGENT_BY_KEY[k].get("restart")]
    return {"ok": True, "saved": sorted(clean), "restart_required": restart, "config_path": str(path)}


# ------------------------------------------------------------------ per server


def server_settings_payload(record: ServerRecord) -> dict[str, Any]:
    return {
        "ok": True,
        "specs": SERVER_SPECS,
        "values": {s["key"]: getattr(record, s["key"]) for s in SERVER_SPECS},
    }


def apply_server_settings(record: ServerRecord, changes: dict[str, Any]) -> tuple[ServerRecord, list[str]]:
    if not isinstance(changes, dict) or not changes:
        raise ValueError("no changes")
    clean: dict[str, Any] = {}
    for key, value in changes.items():
        spec = _SERVER_BY_KEY.get(key)
        if spec is None:
            raise ValueError(f"unknown or read-only setting: {key}")
        clean[key] = coerce(spec, value)
    if clean.get("java_path"):
        try:
            check_java(clean["java_path"], required_java_major(record.minecraft_version), record.minecraft_version)
        except ValueError as exc:
            raise ValueError(f"Java for this server: {exc}") from None
    return record.model_copy(update=clean), sorted(clean)
