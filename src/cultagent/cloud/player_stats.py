"""Synced player stats + advancements for guild servers (CultForge API is the source of truth).

Every few minutes, for each server this agent is the **primary** host of, read the vanilla
world files (``<level>/stats/<uuid>.json``, ``<level>/advancements/<uuid>.json`` and
``usercache.json`` for names) and report changes to ``POST /v1/agent/guild/player-stats``.

What syncs, nothing else (no logs, no chat, no positions):

- stat totals: playtime_seconds, blocks_mined, items_crafted, mob_kills, player_kills,
  deaths, distance_m;
- completed advancements (recipe unlocks are skipped), with their completion time;
- the player's tame animals: kind, looks and name tag (``pets.py``).

Event ids are deterministic (same snapshot or advancement = same id), so a retry after a
crash or an offline stretch is a duplicate on the API, never a double count. Pending items
live in a JSON outbox in the agent data dir until the API accepts them; 404/405/501 means an
older API (retry hourly), 403 drops the batch (not this server's primary any more).
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from cultagent.cloud.pets import scan_pets
from cultagent.content.install import read_level_name

logger = logging.getLogger("cultagent.cloud.player_stats")

STAT_KEYS = (
    "playtime_seconds",
    "blocks_mined",
    "items_crafted",
    "mob_kills",
    "player_kills",
    "deaths",
    "distance_m",
)
INTERVAL_S = 300.0
RETRY_UNSUPPORTED_S = 3600.0
MISSING_CONTRACT = {404, 405, 501}
MAX_PLAYERS = 100
MAX_UNLOCKS = 200
_MAX_FILE_BYTES = 4 * 1024 * 1024


def _event_id(*parts: Any) -> str:
    return hashlib.sha256("|".join(str(p) for p in parts).encode("utf-8")).hexdigest()


def _load_json(path: Path) -> Any:
    try:
        if path.stat().st_size > _MAX_FILE_BYTES:
            return None
        return json.loads(path.read_text(encoding="utf-8", errors="replace"))
    except (OSError, ValueError):
        return None


def _iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def stats_from_vanilla(doc: Any) -> dict[str, int]:
    """The synced totals from one vanilla ``stats/<uuid>.json`` document."""
    stats = doc.get("stats") if isinstance(doc, dict) else None
    if not isinstance(stats, dict):
        return {}

    def group(name: str) -> dict[str, Any]:
        g = stats.get(f"minecraft:{name}")
        return g if isinstance(g, dict) else {}

    def total(g: dict[str, Any]) -> int:
        return sum(int(v) for v in g.values() if isinstance(v, (int, float)))

    custom = group("custom")

    def c(key: str) -> int:
        v = custom.get(f"minecraft:{key}")
        return int(v) if isinstance(v, (int, float)) else 0

    ticks = c("play_time") or c("play_one_minute")  # renamed in 1.17
    distance_cm = sum(
        int(v) for k, v in custom.items() if k.endswith("_one_cm") and isinstance(v, (int, float))
    )
    return {
        "playtime_seconds": ticks // 20,
        "blocks_mined": total(group("mined")),
        "items_crafted": total(group("crafted")),
        "mob_kills": c("mob_kills"),
        "player_kills": c("player_kills"),
        "deaths": c("deaths"),
        "distance_m": distance_cm // 100,
    }


# World stat -> live ``session_stats`` key the API accepts (playtime comes from the join time).
SESSION_KEYS = {
    "blocks_mined": "blocks_mined",
    "items_crafted": "items_crafted",
    "mob_kills": "kills_mobs",
    "player_kills": "kills_players",
    "deaths": "deaths",
    "distance_m": "distance_m",
}


def _dashed_uuid(raw: Any) -> str | None:
    hexs = str(raw or "").replace("-", "").lower()
    if len(hexs) != 32 or any(ch not in "0123456789abcdef" for ch in hexs):
        return None
    return f"{hexs[:8]}-{hexs[8:12]}-{hexs[12:16]}-{hexs[16:20]}-{hexs[20:]}"


class SessionBaselines:
    """This-session stats: a player's world stat totals at join, subtracted from the latest ones.

    Vanilla writes ``<level>/stats/<uuid>.json`` at logout and on autosave, so the file read at
    join holds the previous totals and the session numbers move with each autosave (~5 min).
    shortcut: the baseline is taken when the agent first sees the player, so a session that
    started before the agent (re)started counts from then; persist baselines if that matters.
    """

    def __init__(self) -> None:
        self._base: dict[tuple[str, str], tuple[Any, dict[str, int]]] = {}

    def apply(
        self,
        server_id: str,
        server_root: Any,
        rows: list[dict[str, Any]],
        presence: list[Any],
    ) -> None:
        """Add session stats to live player rows (keys already set are kept)."""
        seen: set[tuple[str, str]] = set()
        if rows and isinstance(server_root, (str, Path)):
            root = Path(server_root)
            stats_dir = root / read_level_name(root) / "stats"
            joined = {
                _dashed_uuid(p.get("minecraft_uuid") or p.get("uuid")): p.get("joined_at")
                for p in presence
                if isinstance(p, dict)
            }
            for row in rows:
                uid = _dashed_uuid(row.get("minecraft_uuid"))
                if uid is None:
                    continue
                key = (server_id, uid)
                seen.add(key)
                totals = stats_from_vanilla(_load_json(stats_dir / f"{uid}.json"))
                base = self._base.get(key)
                if base is None or base[0] != joined.get(uid):  # first sight since this join
                    base = self._base[key] = (joined.get(uid), totals)
                session = row.setdefault("session_stats", {})
                for src, dst in SESSION_KEYS.items():
                    session.setdefault(dst, max(0, totals.get(src, 0) - base[1].get(src, 0)))
        for key in [k for k in self._base if k[0] == server_id and k not in seen]:
            del self._base[key]  # left the server: the next join takes a fresh baseline


def _parse_mc_time(raw: Any) -> str | None:
    """Advancement criteria times look like ``2024-05-01 12:00:00 +0000``."""
    try:
        dt = datetime.strptime(str(raw), "%Y-%m-%d %H:%M:%S %z")
    except ValueError:
        return None
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def advancements_done(doc: Any) -> list[tuple[str, str | None]]:
    """(key, completed_at) for finished advancements, recipes skipped."""
    out: list[tuple[str, str | None]] = []
    if not isinstance(doc, dict):
        return out
    for key, entry in doc.items():
        if not isinstance(entry, dict) or entry.get("done") is not True:
            continue
        if ":recipes/" in key or not isinstance(key, str):
            continue
        times = [t for t in map(_parse_mc_time, (entry.get("criteria") or {}).values()) if t]
        out.append((key[:128], max(times) if times else None))
    return out


def _uuid_from_name(path: Path) -> str | None:
    stem = path.stem.lower()
    parts = stem.split("-")
    if len(stem) == 36 and [len(p) for p in parts] == [8, 4, 4, 4, 12]:
        return stem
    return None


def scan_world(server_root: Path) -> dict[str, Any]:
    """Read one server's world: ``{"players": {uuid: {...}}, "unlocks": [...]}``."""
    root = Path(server_root)
    level = root / read_level_name(root)
    names: dict[str, str] = {}
    cache = _load_json(root / "usercache.json")
    if isinstance(cache, list):
        for row in cache:
            if isinstance(row, dict) and row.get("uuid") and row.get("name"):
                names[str(row["uuid"]).lower()] = str(row["name"])[:16]
    players: dict[str, dict[str, Any]] = {}
    pets = scan_pets(level)
    stats_dir = level / "stats"
    if stats_dir.is_dir():
        for path in sorted(stats_dir.glob("*.json")):
            uid = _uuid_from_name(path)
            if uid is None:
                continue
            stats = stats_from_vanilla(_load_json(path))
            if not stats:
                continue
            try:
                mtime = path.stat().st_mtime
            except OSError:
                continue
            players[uid] = {"stats": stats, "observed_at": _iso(mtime), "name": names.get(uid), "pets": pets.get(uid, [])}
    unlocks: list[dict[str, Any]] = []
    adv_dir = level / "advancements"
    if adv_dir.is_dir():
        for path in sorted(adv_dir.glob("*.json")):
            uid = _uuid_from_name(path)
            if uid is None:
                continue
            for key, at in advancements_done(_load_json(path)):
                unlocks.append({"minecraft_uuid": uid, "key": key, "unlocked_at": at})
    return {"players": players, "unlocks": unlocks}


class PlayerStatsSync:
    """Outbox of stat snapshots + advancement unlocks per guild server, flushed to the API."""

    def __init__(self, app: Any, *, state_file: Path, clock: Any = time.time) -> None:
        self.app = app
        self.state_file = Path(state_file)
        self.clock = clock
        self.last_scan = float("-inf")  # the first tick always scans
        self.unsupported_until = 0.0
        self.state: dict[str, Any] = {"outbox": {}, "sent": {}}
        self._load()

    # --- outbox state ---

    def _load(self) -> None:
        try:
            data = json.loads(self.state_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        if isinstance(data, dict):
            self.state["outbox"] = dict(data.get("outbox") or {})
            self.state["sent"] = dict(data.get("sent") or {})

    def _save(self) -> None:
        self.state_file.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.state_file.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.state, separators=(",", ":")), encoding="utf-8")
        tmp.replace(self.state_file)

    def _box(self, server_id: str) -> dict[str, dict[str, Any]]:
        box = self.state["outbox"].setdefault(server_id, {})
        box.setdefault("players", {})
        box.setdefault("unlocks", {})
        return box

    def _sent(self, server_id: str) -> dict[str, str]:
        return self.state["sent"].setdefault(server_id, {})

    def pending(self, server_id: str | None = None) -> int:
        boxes = (
            [self.state["outbox"].get(server_id) or {}]
            if server_id
            else list(self.state["outbox"].values())
        )
        return sum(len(b.get("players") or {}) + len(b.get("unlocks") or {}) for b in boxes)

    def enqueue(self, server_id: str, scan: dict[str, Any]) -> int:
        """Queue what changed since the last accepted report. Returns how many items were added."""
        box, sent = self._box(server_id), self._sent(server_id)
        added = 0
        for uid, row in (scan.get("players") or {}).items():
            stats = {k: int(row["stats"].get(k, 0)) for k in STAT_KEYS}
            pets = row.get("pets") or []
            facts = [stats, pets] if pets else stats  # without animals the id stays what older versions sent
            digest = _event_id(server_id, uid, json.dumps(facts, sort_keys=True))
            if sent.get(f"p:{uid}") == digest:
                continue
            item = {
                "event_id": digest,
                "minecraft_uuid": uid,
                "observed_at": row.get("observed_at"),
                "stats": stats,
                "pets": pets,
            }
            if row.get("name"):
                item["minecraft_name"] = row["name"]
            if (box["players"].get(uid) or {}).get("event_id") != digest:
                box["players"][uid] = item  # newest snapshot replaces an unsent older one
                added += 1
        for u in scan.get("unlocks") or []:
            eid = _event_id(server_id, u["minecraft_uuid"], "advancement", u["key"])
            if f"u:{eid}" in sent or eid in box["unlocks"]:
                continue
            box["unlocks"][eid] = {
                "event_id": eid,
                "minecraft_uuid": u["minecraft_uuid"],
                "kind": "advancement",
                "key": u["key"],
                "unlocked_at": u.get("unlocked_at"),
            }
            added += 1
        return added

    def _mark_sent(self, server_id: str, players: list[dict], unlocks: list[dict]) -> None:
        box, sent = self._box(server_id), self._sent(server_id)
        for p in players:
            sent[f"p:{p['minecraft_uuid']}"] = p["event_id"]
            if (box["players"].get(p["minecraft_uuid"]) or {}).get("event_id") == p["event_id"]:
                box["players"].pop(p["minecraft_uuid"], None)
        for u in unlocks:
            sent[f"u:{u['event_id']}"] = "1"
            box["unlocks"].pop(u["event_id"], None)

    # --- cycle ---

    def _targets(self) -> list[tuple[str, str]]:
        """(guild_server_id, local server id) for primary guild bindings."""
        bindings = getattr(self.app, "bindings", None)
        if bindings is None:
            return []
        out: list[tuple[str, str]] = []
        for b in bindings.primary_bindings():
            if str(b.get("scope") or "guild") == "personal":
                continue
            cloud_id = bindings.cloud_server_id(b)
            if not cloud_id:
                continue
            local = bindings.local_id_for_binding(b, self.app.servers.resolve_local_id)
            if local:
                out.append((str(cloud_id), local))
        return out

    async def scan(self) -> int:
        added = 0
        for cloud_id, local in self._targets():
            rec = await self.app.servers.get(local)
            if rec is None:
                continue
            try:
                found = await asyncio.to_thread(scan_world, Path(rec.path))
            except Exception as exc:  # noqa: BLE001 — a broken world file must not stop the rest
                logger.warning("player stats scan failed for %s: %s", cloud_id, exc)
                continue
            added += self.enqueue(cloud_id, found)
        self.last_scan = self.clock()
        if added:
            self._save()
        return added

    async def flush(self, token: str) -> dict[str, Any]:
        from cultagent.cloud.client import CloudError

        summary: dict[str, Any] = {"sent": 0, "accepted": 0, "duplicates": 0, "pending": 0}
        for server_id in list(self.state["outbox"]):
            box = self._box(server_id)
            while box["players"] or box["unlocks"]:
                players = list(box["players"].values())[:MAX_PLAYERS]
                unlocks = list(box["unlocks"].values())[:MAX_UNLOCKS]
                body = {"guild_server_id": server_id, "players": players, "unlocks": unlocks}
                try:
                    res = await self.app.cloud_client.post_player_stats(token, body)
                except CloudError as exc:
                    if exc.status_code in MISSING_CONTRACT:
                        self.unsupported_until = self.clock() + RETRY_UNSUPPORTED_S
                        summary["unsupported"] = True
                        summary["pending"] = self.pending()
                        return summary
                    if exc.status_code == 403:
                        # Not this server's primary host any more: the items aren't ours to send.
                        logger.info("player stats for %s refused (403); dropped", server_id)
                        self._mark_sent(server_id, players, unlocks)
                        self._save()
                        continue
                    logger.debug("player stats flush deferred: %s", exc)
                    summary["error"] = str(exc)
                    summary["pending"] = self.pending()
                    return summary  # offline / 5xx / 429: keep the outbox, retry next cycle
                data = res.get("data") if isinstance(res.get("data"), dict) else res
                summary["sent"] += len(players) + len(unlocks)
                summary["accepted"] += int(data.get("accepted") or 0)
                summary["duplicates"] += int(data.get("duplicates") or 0)
                self._mark_sent(server_id, players, unlocks)
                self._save()
            if not box["players"] and not box["unlocks"]:
                self.state["outbox"].pop(server_id, None)
        self._save()
        summary["pending"] = self.pending()
        return summary

    async def tick(self, token: str, *, force: bool = False) -> dict[str, Any]:
        now = self.clock()
        if not force and now < self.unsupported_until:
            return {"skipped": "unsupported"}
        if not force and now - self.last_scan < INTERVAL_S and not self.pending():
            return {"skipped": "interval"}
        added = await self.scan() if force or now - self.last_scan >= INTERVAL_S else 0
        if not self.pending():
            return {"queued": added, "sent": 0, "pending": 0}
        out = await self.flush(token)
        out["queued"] = added
        return out
