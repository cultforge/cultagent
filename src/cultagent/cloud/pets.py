"""Tame animals of each player on a server, read from the world's own files.

Only the kind, looks and name tag of an animal leave the server; never a position. The rules
(tables, ids, names) are the same as the launcher's ``src-tauri/src/pets.rs``, so an animal has
one id everywhere.
"""

from __future__ import annotations

import hashlib
import json
import re
import struct
import zlib
from collections.abc import Iterator
from pathlib import Path
from typing import Any

MAX_PETS = 24  # per player
_MAX_CHUNK = 16 * 1024 * 1024

CATS = ("tabby", "black", "red", "siamese", "british_shorthair", "calico", "persian", "ragdoll", "white", "jellie", "all_black")
PARROTS = ("red_blue", "blue", "green", "yellow_blue", "grey")
HORSES = ("white", "creamy", "chestnut", "brown", "black", "gray", "darkbrown")
MARKS = ("", "white", "whitefield", "whitedots", "blackdots")
LLAMAS = ("creamy", "white", "brown", "gray")
KINDS = {
    "wolf": "wolf", "cat": "cat", "parrot": "parrot", "fox": "fox", "horse": "horse", "donkey": "horse", "mule": "horse",
    "skeleton_horse": "horse", "zombie_horse": "horse", "llama": "llama", "trader_llama": "llama",
}  # fmt: skip


def read_nbt(raw: bytes) -> Any:
    """Minecraft's binary data as plain Python values."""
    pos = 0

    def take(fmt: str) -> Any:
        nonlocal pos
        value = struct.unpack_from(fmt, raw, pos)
        pos += struct.calcsize(fmt)
        return value[0]

    def text() -> str:
        nonlocal pos
        size = take(">H")
        pos += size
        return raw[pos - size : pos].decode("utf-8", "replace")

    def value(kind: int) -> Any:
        nonlocal pos
        if kind in _PLAIN:
            return take(_PLAIN[kind])
        if kind == 8:
            return text()
        if kind in _ARRAYS:
            letter, size = _ARRAYS[kind]
            count = take(">i")
            out = struct.unpack_from(f">{count}{letter}", raw, pos)
            pos += count * size
            return out
        if kind == 9:
            inner, count = take(">b"), take(">i")
            return [value(inner) for _ in range(count)]
        if kind == 10:
            found = {}
            while (inner := take(">b")) != 0:
                name = text()
                found[name] = value(inner)
            return found
        raise ValueError(f"unknown NBT type {kind}")

    kind = take(">b")
    text()
    return value(kind)


_PLAIN = {1: ">b", 2: ">h", 3: ">i", 4: ">q", 5: ">f", 6: ">d"}
_ARRAYS = {7: ("b", 1), 11: ("i", 4), 12: ("q", 8)}


def _uuid(raw: Any) -> str | None:
    """Four numbers (1.16 and newer) or text."""
    if isinstance(raw, tuple) and len(raw) == 4:
        return "".join(f"{n & 0xFFFFFFFF:08x}" for n in raw)
    if isinstance(raw, str) and len(hexed := raw.replace("-", "").lower()) == 32:
        return hexed
    return None


def _name(raw: Any) -> str:
    """A name tag: JSON text, or the text itself since 1.21.5."""

    def flat(v: Any) -> str:
        if isinstance(v, str):
            return v
        if isinstance(v, list):
            return "".join(map(flat, v))
        return flat(v.get("text", "")) + flat(v.get("extra", "")) if isinstance(v, dict) else ""

    if isinstance(raw, str):
        try:
            found = flat(json.loads(raw)) or raw
        except (ValueError, RecursionError):
            found = raw
        raw = "" if found is raw and raw[:1] in ("{", "[", '"') else found
    else:
        raw = flat(raw)
    plain = "".join(c for c in re.sub("§.?", "", raw) if c.isprintable())
    return " ".join(plain.split())[:32]


def read_animal(e: Any) -> tuple[list[str], dict[str, Any]] | None:
    """(owners, animal) when this is a tame one."""
    if not isinstance(e, dict) or not str(e.get("id")).startswith("minecraft:"):
        return None
    kind = e["id"][10:]
    prefix = KINDS.get(kind)
    if prefix is None:
        return None
    if kind == "fox" and isinstance(e.get("Trusted"), list):
        owners = [u for u in map(_uuid, e["Trusted"]) if u]
    else:
        owners = [u for u in [_uuid(e.get("Owner")) or _uuid(e.get("OwnerUUID"))] if u]
    own = _uuid(e.get("UUID"))
    if own is None and isinstance(e.get("UUIDMost"), int) and isinstance(e.get("UUIDLeast"), int):
        own = f"{e['UUIDMost'] & (2**64 - 1):016x}{e['UUIDLeast'] & (2**64 - 1):016x}"
    if own is None or not owners:
        return None

    def number(key: str, default: int = 0) -> int:
        return e[key] if isinstance(e.get(key), int) else default

    def pick(table: tuple[str, ...], i: int) -> str:
        return table[i] if 0 <= i < len(table) else table[0]

    word = re.sub("[^a-z_]", "", str(e.get("variant") or "").rpartition(":")[2])[:20]
    variant, mark = number("Variant"), ""
    if kind == "wolf":
        skin = "wolf_tame" if word in ("", "pale") else f"wolf_{word}_tame"
    elif kind == "cat":
        skin = word or pick(CATS, number("CatType"))
    elif kind == "parrot":
        skin = f"parrot_{pick(PARROTS, variant)}"
    elif kind == "horse":
        skin = f"horse_{pick(HORSES, variant & 255)}"
        mark = pick(MARKS, variant >> 8)
    elif prefix == "llama":
        skin = pick(LLAMAS, variant)
    elif kind == "fox":
        skin = "snow_fox" if e.get("Type") == "snow" else "fox"
    else:
        skin = {"skeleton_horse": "horse_skeleton", "zombie_horse": "horse_zombie"}.get(kind, kind)
    collar = number("CollarColor", 14)
    return owners, {
        "id": hashlib.sha256(own.encode()).hexdigest()[:12],
        "kind": kind,
        "look": f"{prefix}__{skin}",
        "mark": f"horse__horse_markings_{mark}" if mark else "",
        "collar": -1 if kind not in ("wolf", "cat") else collar if 0 <= collar < 16 else 14,
        "baby": number("Age") < 0,
        "name": _name(e.get("CustomName")),
    }


def _chunks(path: Path) -> Iterator[bytes]:
    with path.open("rb") as f:
        head = f.read(4096)
        for i in range(0, len(head) - 3, 4):
            sector = int.from_bytes(head[i : i + 3], "big")
            if not sector:
                continue
            f.seek(sector * 4096)
            lead = f.read(5)
            if len(lead) < 5 or lead[4] not in (1, 2, 3):
                continue
            body = f.read(min(int.from_bytes(lead[:4], "big") - 1, _MAX_CHUNK))
            try:
                yield body if lead[4] == 3 else zlib.decompressobj(47).decompress(body, _MAX_CHUNK)
            except zlib.error:
                continue


def _files(level: Path) -> list[Path]:
    """``entities`` since 1.17, the blocks' own files before that. Paper keeps the other dimensions beside the world."""
    places = [level, level / "DIM-1", level / "DIM1", Path(f"{level}_nether") / "DIM-1", Path(f"{level}_the_end") / "DIM1"]
    places += [d for d in level.glob("dimensions/*/*") if d.is_dir()]
    out: list[Path] = []
    for place in places:
        folder = next((place / n for n in ("entities", "region") if (place / n).is_dir()), None)
        if folder:
            out += sorted(folder.glob("*.mca"))
    return out


Found = list[tuple[list[str], dict[str, Any]]]
# A world's files are big and most don't change between two scans: path -> (time, size, animals in it).
_known: dict[str, tuple[int, int, Found]] = {}


def _animals(path: Path) -> Found:
    st = path.stat()
    old = _known.get(str(path))
    if old and old[:2] == (st.st_mtime_ns, st.st_size):
        return old[2]
    found: Found = []
    for raw in _chunks(path):
        if b"Owner" not in raw and b"Trusted" not in raw:  # most chunks; much faster than reading it all
            continue
        try:
            chunk = read_nbt(raw)
            level = chunk.get("Level")
            entities = chunk.get("Entities") or (level.get("Entities") if isinstance(level, dict) else None) or []
            found += [a for a in map(read_animal, entities) if a]
        except (ValueError, struct.error, RecursionError, AttributeError, TypeError):
            continue
    _known[str(path)] = (st.st_mtime_ns, st.st_size, found)
    return found


def _carried(path: Path) -> Found:
    """On a player's shoulders, or ridden when they left."""
    try:
        raw = zlib.decompressobj(47).decompress(path.read_bytes(), _MAX_CHUNK)
        if b"Owner" not in raw:
            return []
        p = read_nbt(raw)
        ridden = p.get("RootVehicle")
        rows = [p.get("ShoulderEntityLeft"), p.get("ShoulderEntityRight"), ridden.get("Entity") if isinstance(ridden, dict) else None]
        return [a for a in map(read_animal, rows) if a]
    except (OSError, ValueError, struct.error, zlib.error, RecursionError, AttributeError, TypeError):
        return []


def scan_pets(level: Path) -> dict[str, list[dict[str, Any]]]:
    """Player id (with dashes) -> their animals, named ones first."""
    owned: dict[str, dict[str, dict[str, Any]]] = {}
    sources: list[Found] = []
    for path in _files(level):
        try:
            sources.append(_animals(path))
        except OSError:
            continue  # being written or gone: the next scan reads it
    sources += [_carried(p) for p in sorted((level / "playerdata").glob("*.dat"))]
    for found in sources:
        for owners, animal in found:
            for o in owners:
                owned.setdefault(f"{o[:8]}-{o[8:12]}-{o[12:16]}-{o[16:20]}-{o[20:]}", {})[animal["id"]] = animal
    return {
        uid: sorted(pets.values(), key=lambda p: (not p["name"], p["name"], p["id"]))[:MAX_PETS]
        for uid, pets in owned.items()
    }
