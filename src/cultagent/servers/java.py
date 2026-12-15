"""Java runtime detection (Crafty-inspired, original implementation)."""

from __future__ import annotations

import logging
import os
import re
import shutil
import subprocess
import time
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

logger = logging.getLogger("cultagent.servers.java")

_VERSION_RE = re.compile(r'version "(?P<ver>[^"]+)"')
# (text in `java -version` output, vendor shown in the panel); first match wins.
_VENDORS = (
    ("Temurin", "Temurin"),
    ("Microsoft", "Microsoft"),
    ("Zulu", "Zulu"),
    ("Corretto", "Corretto"),
    ("GraalVM", "GraalVM"),
    ("BellSoft", "Liberica"),
    ("Java(TM)", "Oracle"),
    ("OpenJDK", "OpenJDK"),
)
_PROBE_TTL = 60.0
_probe_cache: dict[str, tuple[float, JavaRuntime | None]] = {}


@dataclass(frozen=True)
class JavaRuntime:
    path: str
    version: str | None = None
    vendor: str | None = None

    @property
    def major(self) -> int | None:
        return parse_java_major(self.version)

    def as_dict(self) -> dict[str, Any]:
        return {"path": self.path, "version": self.version, "major": self.major, "vendor": self.vendor}


def parse_java_major(version: str | None) -> int | None:
    """Parse a Java version string into its major release (8, 17, 21, …)."""
    if not version:
        return None
    ver = version.strip()
    if ver.startswith("1."):
        parts = ver.split(".")
        if len(parts) >= 2 and parts[1].isdigit():
            return int(parts[1])
    match = re.match(r"(\d+)", ver)
    return int(match.group(1)) if match else None


def required_java_major(minecraft_version: str | None) -> int:
    """Minimum Java major version for a Minecraft release."""
    if not minecraft_version:
        return 17
    parts = str(minecraft_version).strip().split(".")
    try:
        major = int(parts[0])
        minor = int(parts[1]) if len(parts) > 1 else 0
        patch = int(parts[2]) if len(parts) > 2 else 0
    except ValueError:
        return 17
    if major >= 26:  # year-numbered releases (26.1+) need Java 25
        return 25
    # 1.20.5+ is compiled for Java 21: Java 17 fails in the bundler (UnsupportedClassVersionError).
    if minor > 20 or (minor == 20 and patch >= 5):
        return 21
    if minor >= 18:
        return 17
    if minor == 17:
        return 16
    if minor >= 1:
        return 8
    return 17


def java_requirement_message(
    *,
    minecraft_version: str | None,
    found: JavaRuntime | None,
) -> str:
    """Human-readable hint when Java is missing or too old."""
    need = required_java_major(minecraft_version)
    mc = minecraft_version or "this server"
    if found is None:
        return (
            f"Minecraft {mc} requires Java {need}+. "
            "Install Eclipse Temurin 17 or 21, then run "
            "`cf-agent java` or set servers.java_path in config.yaml."
        )
    found_major = found.major
    label = found.version or "unknown"
    return (
        f"Minecraft {mc} requires Java {need}+, but the selected runtime is "
        f"Java {label} ({found.path}). Install a newer JDK and run `cf-agent java`, "
        "or set servers.java_path to the java.exe path."
        + (f" Detected major={found_major}." if found_major is not None else "")
    )


def _probe(path: str) -> JavaRuntime | None:
    try:
        completed = subprocess.run(
            [path, "-version"],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    blob = (completed.stderr or "") + (completed.stdout or "")
    match = _VERSION_RE.search(blob)
    version = match.group("ver") if match else None
    vendor = next((name for key, name in _VENDORS if key in blob), None)
    return JavaRuntime(path=path, version=version, vendor=vendor)


def probe_java(path: str) -> JavaRuntime | None:
    """`java -version` for one path, cached for a minute (the panel lists every runtime often)."""
    key = os.path.normcase(os.path.abspath(path))
    hit = _probe_cache.get(key)
    if hit is not None and time.monotonic() - hit[0] < _PROBE_TTL:
        return hit[1]
    runtime = _probe(path) if Path(path).is_file() or shutil.which(path) else None
    _probe_cache[key] = (time.monotonic(), runtime)
    return runtime


def _java_candidate_paths() -> list[str]:
    candidates: list[str] = []
    java_home = os.environ.get("JAVA_HOME", "").strip()
    if java_home:
        bin_name = "java.exe" if os.name == "nt" else "java"
        candidates.append(str(Path(java_home) / "bin" / bin_name))

    search_roots: list[Path] = []
    if os.name == "nt":
        search_roots.extend(
            [
                Path(os.environ.get("ProgramFiles", r"C:\Program Files")),
                Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")),
            ]
        )
        local = os.environ.get("LOCALAPPDATA", "").strip()
        if local:
            search_roots.append(Path(local) / "Programs")

    for root in search_roots:
        if not root.is_dir():
            continue
        for vendor in (
            "Java",
            "Eclipse Adoptium",
            "Microsoft",
            "Zulu",
            "BellSoft",
        ):
            base = root / vendor
            if not base.is_dir():
                continue
            pattern = "**/bin/java.exe" if os.name == "nt" else "**/bin/java"
            for java_bin in base.glob(pattern):
                candidates.append(str(java_bin))

    # PATH last: on Windows it is often a copy of an installed JDK (Oracle javapath).
    which = shutil.which("java")
    if which:
        candidates.append(which)
    return candidates


def list_java_runtimes(extra: Iterable[str] = ()) -> list[JavaRuntime]:
    """Every working Java found (``extra`` paths first, then JAVA_HOME, install dirs, PATH).

    Deduped by resolved path and by version + vendor (PATH entries are often links to, or
    copies of, an installed JDK), newest first.
    """
    seen: set[object] = set()
    runtimes: list[JavaRuntime] = []
    for candidate in [*extra, *_java_candidate_paths()]:
        candidate = candidate.strip()
        if not candidate:
            continue
        if Path(candidate).is_file():
            candidate = os.path.realpath(candidate)
        key = os.path.normcase(os.path.abspath(candidate))
        if key in seen:
            continue
        seen.add(key)
        runtime = probe_java(candidate)
        if runtime is not None and runtime.major is not None and (runtime.version, runtime.vendor) not in seen:
            seen.add((runtime.version, runtime.vendor))
            runtimes.append(runtime)
    runtimes.sort(key=lambda r: r.major or 0, reverse=True)
    return runtimes


def check_java(path: str, need: int | None = None, minecraft_version: str | None = None) -> JavaRuntime:
    """Probe a chosen java; ValueError if it is not Java or older than ``need``."""
    runtime = probe_java(path)
    if runtime is None or runtime.major is None:
        raise ValueError(f"{path} is not a working Java (`java -version` failed)")
    if need is not None and runtime.major < need:
        raise ValueError(java_requirement_message(minecraft_version=minecraft_version, found=runtime))
    return runtime


def choose_java(
    server_java: str | None,
    default_java: str | None,
    minecraft_version: str | None,
) -> tuple[JavaRuntime, str]:
    """The Java a server starts with and where it came from: "server", "default" or "auto".

    A server's own Java is used as chosen and refused when too old. The agent default is used
    when it is new enough for this server; otherwise the newest installed Java that fits.
    Raises ValueError with a readable message.
    """
    need = required_java_major(minecraft_version)
    server_java = (server_java or "").strip()
    default_java = (default_java or "").strip()
    # Servers created before 0.2.7 copied the agent default into java_path: that still follows the default.
    if server_java and os.path.normcase(server_java) != os.path.normcase(default_java):
        return check_java(server_java, need, minecraft_version), "server"
    if default_java:
        runtime = probe_java(default_java)
        if runtime is not None and (runtime.major or 0) >= need:
            return runtime, "default"
    runtime = detect_java(min_major=need)
    if runtime is None:
        raise ValueError(java_requirement_message(minecraft_version=minecraft_version, found=detect_java()))
    return runtime, "auto"


def detect_java(
    preferred: str | None = None,
    *,
    min_major: int | None = None,
) -> JavaRuntime | None:
    """Resolve the best usable java executable.

    Scans explicit path, JAVA_HOME, PATH, and common install locations, then
    returns the highest major version found (optionally filtered by ``min_major``).
    """
    runtimes = list_java_runtimes([preferred or ""])
    if not runtimes:
        logger.warning("No Java runtime detected")
        return None

    chosen = runtimes[0]
    if min_major is not None:
        for runtime in runtimes:
            major = runtime.major
            if major is not None and major >= min_major:
                chosen = runtime
                break
        else:
            logger.warning(
                "Java %s at %s is below required %s+",
                chosen.version,
                chosen.path,
                min_major,
            )
            return None

    logger.info("Detected Java %s at %s", chosen.version, chosen.path)
    return chosen
