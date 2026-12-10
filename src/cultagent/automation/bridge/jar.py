"""Bundled bridge jar: manifest, verification and install into ``mods/`` (plan §4.8)."""

from __future__ import annotations

import hashlib
import json
import logging
import shutil
from dataclasses import dataclass
from importlib import resources
from pathlib import Path
from typing import Any

logger = logging.getLogger("cultagent.automation.jar")

JAR_PREFIX = "cultbridge-"


class BridgeJarError(RuntimeError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class BridgeManifest:
    version: str
    file: str
    sha256: str
    mc: str
    forge_range: str

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> BridgeManifest:
        return cls(
            version=str(raw["version"]),
            file=str(raw["file"]),
            sha256=str(raw["sha256"]).lower(),
            mc=str(raw.get("mc", "1.20.1")),
            forge_range=str(raw.get("forge_range", "[47,)")),
        )


def assets_dir() -> Path:
    return Path(str(resources.files("cultagent.automation") / "bridge_assets"))


def load_manifest(directory: Path | None = None) -> BridgeManifest:
    path = (directory or assets_dir()) / "manifest.json"
    try:
        return BridgeManifest.from_dict(json.loads(path.read_text(encoding="utf-8")))
    except FileNotFoundError as exc:
        raise BridgeJarError("bridge_manifest_missing", str(path)) from exc
    except (KeyError, ValueError) as exc:
        raise BridgeJarError("bridge_manifest_invalid", str(exc)) from exc


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 16), b""):
            digest.update(chunk)
    return digest.hexdigest()


def bundled_jar(directory: Path | None = None) -> tuple[Path, BridgeManifest]:
    """Return the verified bundled jar. Raises if missing or not matching the manifest."""
    base = directory or assets_dir()
    manifest = load_manifest(base)
    jar = base / manifest.file
    if not jar.is_file():
        raise BridgeJarError("bridge_jar_missing", f"bundled jar not found: {manifest.file}")
    actual = sha256_file(jar)
    if actual != manifest.sha256:
        raise BridgeJarError(
            "bridge_jar_corrupt",
            f"bundled jar sha256 {actual[:12]}… does not match manifest {manifest.sha256[:12]}…",
        )
    return jar, manifest


def install_bridge_jar(server_root: Path, *, directory: Path | None = None) -> dict[str, Any]:
    """Verify/install ``mods/cultbridge-<ver>.jar``; remove any other ``cultbridge-*.jar``.

    Blocking file I/O: call through ``asyncio.to_thread``.
    """
    jar, manifest = bundled_jar(directory)
    mods = Path(server_root) / "mods"
    mods.mkdir(parents=True, exist_ok=True)
    target = mods / manifest.file
    removed: list[str] = []
    for other in mods.glob(f"{JAR_PREFIX}*.jar"):
        if other.name != manifest.file:
            other.unlink(missing_ok=True)
            removed.append(other.name)
    changed = False
    if not target.is_file() or sha256_file(target) != manifest.sha256:
        tmp = target.with_name(target.name + ".tmp")
        shutil.copyfile(jar, tmp)
        tmp.replace(target)
        changed = True
    return {
        "installed": f"mods/{manifest.file}",
        "version": manifest.version,
        "sha256": manifest.sha256,
        "changed": changed,
        "removed": removed,
    }


def remove_bridge_jar(server_root: Path) -> list[str]:
    mods = Path(server_root) / "mods"
    removed: list[str] = []
    if mods.is_dir():
        for path in mods.glob(f"{JAR_PREFIX}*.jar"):
            path.unlink(missing_ok=True)
            removed.append(path.name)
    return removed
