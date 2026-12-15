"""Agent self-update / version check helpers (verified artifacts only)."""

from __future__ import annotations

import hashlib
import logging
import os
import platform
import re
import shutil
import stat
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

import httpx

from cultagent import __version__

logger = logging.getLogger("cultagent.updates")

# Prefer GitHub Releases (source of truth), then cloud mirror / legacy feed.
DEFAULT_GITHUB_LATEST_URL = (
    "https://github.com/cultforge/cultagent/releases/latest/download/latest.json"
)
DEFAULT_LATEST_URL = "https://api.cultforge.com/static/agent/latest.json"
DEFAULT_VERSION_URL = "https://api.cultforge.com/v1/agent/version"

_USER_AGENT = f"CultForge-Agent/{__version__} (cf-agent)"


def platform_key() -> str:
    system = platform.system().lower()
    machine = platform.machine().lower()
    if machine in {"x86_64", "amd64"}:
        arch = "amd64"
    elif machine in {"aarch64", "arm64"}:
        arch = "arm64"
    else:
        arch = machine or "unknown"
    if system.startswith("darwin") or system == "macos":
        os_name = "darwin"
    elif system.startswith("win"):
        os_name = "windows"
    elif system.startswith("linux"):
        os_name = "linux"
    else:
        os_name = system
    return f"{os_name}-{arch}"


def _pick_platform_entry(data: dict[str, Any], key: str) -> dict[str, Any]:
    platforms = data.get("platforms")
    if isinstance(platforms, dict):
        entry = platforms.get(key)
        if isinstance(entry, dict):
            return entry
        # soft fallbacks
        if key.startswith("darwin-"):
            for alt in ("darwin-arm64", "darwin-amd64"):
                if isinstance(platforms.get(alt), dict):
                    return platforms[alt]
    # Flat latest.json (this build's platform only)
    if data.get("hash") or data.get("filelink") or data.get("version"):
        return data
    return {}


def _version_parts(version: str) -> tuple[int, ...]:
    nums = [int(p) for p in re.findall(r"\d+", str(version or ""))]
    return tuple(nums) if nums else (0,)


def is_newer(latest: str, current: str) -> bool:
    """True when ``latest`` is strictly greater than ``current`` (numeric parts)."""
    return _version_parts(latest) > _version_parts(current)


def is_frozen_binary() -> bool:
    """True for Nuitka onefile / PyInstaller frozen builds."""
    if getattr(sys, "frozen", False):
        return True
    # Nuitka sets __compiled__ on the main module
    main = sys.modules.get("__main__")
    if main is not None and hasattr(main, "__compiled__"):
        return True
    exe = Path(sys.executable).resolve()
    name = exe.name.lower()
    if name.startswith("cf-agent") or name in {"cf-agent.exe", "cf-agent"}:
        # Heuristic: not a python interpreter
        if "python" not in name:
            return True
    return False


def current_executable() -> Path:
    """The cf-agent binary on disk.

    Nuitka onefile points ``sys.executable`` at its unpack dir; the real file is the
    original argv[0] (kept by Nuitka on ``__compiled__``).
    """
    compiled = getattr(sys.modules.get("__main__"), "__compiled__", None)
    argv0 = str(getattr(compiled, "original_argv0", None) or sys.argv[0] or "")
    if argv0 and not argv0.endswith(".py"):
        candidates = [Path(argv0)]
        if os.name == "nt":
            candidates.append(Path(argv0 + ".exe"))
        found = shutil.which(argv0)
        if found:
            candidates.append(Path(found))
        for candidate in candidates:
            if candidate.is_file():
                return candidate.resolve()
    return Path(sys.executable).resolve()


def _normalize_hash(value: Any) -> str | None:
    if not value:
        return None
    text = str(value).strip().lower()
    if text.startswith("sha256:"):
        text = text[7:]
    text = text.replace(" ", "")
    if re.fullmatch(r"[0-9a-f]{64}", text):
        return text
    return None


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


async def check_for_update(
    *,
    current: str | None = None,
    url: str | None = None,
    timeout: float = 15.0,
) -> dict[str, Any]:
    """Compare local version to ``latest.json`` (GitHub / cloud mirror).

    Never downloads or executes update packages here — only reports metadata.
    """
    current = current or __version__
    key = platform_key()
    env_latest = os.environ.get("CULTAGENT_LATEST_URL")
    urls = [
        u
        for u in [
            url,
            env_latest,
            DEFAULT_GITHUB_LATEST_URL,
            DEFAULT_LATEST_URL,
            DEFAULT_VERSION_URL,
        ]
        if u
    ]
    # Dedupe preserving order
    seen: set[str] = set()
    ordered: list[str] = []
    for u in urls:
        if u not in seen:
            seen.add(u)
            ordered.append(u)

    result: dict[str, Any] = {
        "current": current,
        "latest": None,
        "latest_version": None,
        "update_available": False,
        "url": ordered[0] if ordered else DEFAULT_GITHUB_LATEST_URL,
        "platform": key,
        "notes": None,
        "checked": False,
        "hash": None,
        "filelink": None,
        "frozen": is_frozen_binary(),
    }

    last_err = "no feed"
    for feed_url in ordered:
        result["url"] = feed_url
        try:
            async with httpx.AsyncClient(timeout=timeout) as client:
                response = await client.get(
                    feed_url,
                    headers={
                        "Accept": "application/json",
                        "User-Agent": _USER_AGENT,
                    },
                    follow_redirects=True,
                )
            if response.status_code == 404:
                last_err = f"404 {feed_url}"
                continue
            response.raise_for_status()
            payload = response.json()
            # GitHub latest.json is flat; the cloud API wraps it in {"data": ...}.
            data = payload.get("data", payload) if isinstance(payload, dict) else payload
            if not isinstance(data, dict):
                last_err = "Unexpected version payload"
                continue

            entry = _pick_platform_entry(data, key)
            latest = str(
                entry.get("version")
                or data.get("version")
                or data.get("latest")
                or ""
            )
            digest = entry.get("hash") or entry.get("sha256") or data.get("sha256")
            filelink = (
                entry.get("filelink")
                or entry.get("download")
                or entry.get("url")
                or data.get("download")
                or data.get("url")
            )
            result["latest"] = latest or None
            result["latest_version"] = latest or None
            result["hash"] = digest
            result["filelink"] = filelink
            result["notes"] = data.get("notes") or data.get("changelog")
            result["download"] = filelink
            result["sha256"] = digest
            result["checked"] = True
            result["released_at"] = data.get("released_at")
            if latest and is_newer(latest, current):
                result["update_available"] = True
            elif latest and latest == current:
                result["notes"] = result.get("notes") or "Up to date"
            elif latest and not is_newer(latest, current):
                result["notes"] = result.get("notes") or "Local version is newer or equal"
            return result
        except Exception as exc:  # noqa: BLE001
            last_err = f"check failed: {exc}"
            continue

    result["notes"] = last_err if last_err != "404" else "Cloud version feed not published yet"
    if "404" in str(last_err):
        result["notes"] = "Version feed not published yet (latest.json)"
    return result




async def download_verified(check: dict[str, Any], dest: Path, *, timeout: float = 300.0) -> Path:
    """Download the feed's binary to ``dest`` (via a temp file) and check its SHA-256.

    Refuses feeds without a hash: an unverified binary is never installed.
    """
    url = check.get("filelink") or check.get("download")
    expected = _normalize_hash(check.get("hash") or check.get("sha256"))
    if not url:
        raise RuntimeError("latest.json has no download link for this platform")
    if not expected:
        raise RuntimeError("latest.json has no sha256 for this platform; not installing")
    if dest.is_file() and _sha256_file(dest) == expected:
        return dest
    dest.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=dest.name + ".", suffix=".part", dir=dest.parent)
    os.close(fd)
    tmp = Path(tmp_name)
    try:
        async with httpx.AsyncClient(
            timeout=timeout, follow_redirects=True, headers={"User-Agent": _USER_AGENT}
        ) as client:
            async with client.stream("GET", str(url)) as response:
                response.raise_for_status()
                with tmp.open("wb") as fh:  # noqa: ASYNC230
                    async for chunk in response.aiter_bytes():
                        fh.write(chunk)
        digest = _sha256_file(tmp)
        if digest != expected:
            raise RuntimeError(f"SHA-256 mismatch (expected {expected}, got {digest})")
        os.replace(tmp, dest)
    finally:
        tmp.unlink(missing_ok=True)
    return dest


def _child_env() -> dict[str, str]:
    # Nuitka onefile bookkeeping of this process must not leak into the new binary.
    return {k: v for k, v in os.environ.items() if not k.startswith("NUITKA_")}


def binary_reports_version(path: Path, version: str) -> bool:
    """True when ``path --version`` runs and prints ``version``."""
    try:
        out = subprocess.run(
            [str(path), "--version"],
            check=False,
            capture_output=True,
            text=True,
            timeout=120,
            env=_child_env(),
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return out.returncode == 0 and version.lstrip("v") in out.stdout.split()


def swap_binary(
    target: Path,
    staged: Path,
    version: str,
    *,
    verify: Any = binary_reports_version,
) -> dict[str, Any]:
    """Replace ``target`` with ``staged``, keeping ``<name>.bak``; roll back if it won't run.

    Windows can't overwrite a running exe but can rename it, so the old binary is renamed
    to the backup and the new one moved in. Elsewhere the backup is a copy and the new
    file replaces the old one atomically.
    """
    new = target.with_name(f"{target.stem}.new{target.suffix}")
    backup = target.with_name(f"{target.stem}.bak{target.suffix}")
    shutil.copy2(staged, new)
    if os.name != "nt":
        new.chmod(new.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    if not verify(new, version):
        new.unlink(missing_ok=True)
        return {"ok": False, "error": f"the new binary did not report {version} on --version; kept the old one"}
    backup.unlink(missing_ok=True)
    if os.name == "nt":
        os.replace(target, backup)
    else:
        shutil.copy2(target, backup)
    try:
        os.replace(new, target)
        ok = verify(target, version)
        error = "" if ok else f"{target.name} did not report {version} after the swap"
    except OSError as exc:
        ok, error = False, f"replace failed: {exc}"
    if not ok:
        new.unlink(missing_ok=True)
        os.replace(backup, target)
        return {"ok": False, "rolled_back": True, "error": error + "; restored the old binary"}
    return {"ok": True, "path": str(target), "backup": str(backup), "version": version}


def _systemd_restart_policy() -> str | None:
    """``Restart=`` of the systemd unit running us, or None when not under systemd."""
    if not os.environ.get("INVOCATION_ID"):
        return None
    try:
        cgroup = Path("/proc/self/cgroup").read_text(encoding="utf-8")
        unit = next(p for p in reversed(cgroup.strip().split("/")) if p.endswith(".service"))
        cmd = ["systemctl", "show", "-p", "Restart", "--value", unit]
        if "/user@" in cgroup:
            cmd.insert(1, "--user")
        out = subprocess.run(cmd, capture_output=True, text=True, timeout=10, check=False)
        return out.stdout.strip() or None
    except (OSError, StopIteration, subprocess.SubprocessError):
        return None


# systemd restarts a unit that exits non-zero under these policies.
SYSTEMD_EXIT_CODE = 75


def restart_self() -> None:
    """Start the (updated) binary with this process's arguments. Call after the agent stopped.

    Windows: launch it and return (the caller exits). systemd with Restart=always/on-failure:
    exit non-zero so the unit restarts it. Otherwise (Linux, macOS): exec in place.
    """
    argv = [str(current_executable()), *sys.argv[1:]]
    if os.name == "nt":
        subprocess.Popen(argv, env=_child_env(), close_fds=True)
        return
    if _systemd_restart_policy() in {"always", "on-failure"}:
        logger.info("Exiting with %s so systemd restarts the updated agent", SYSTEMD_EXIT_CODE)
        sys.exit(SYSTEMD_EXIT_CODE)
    os.execve(argv[0], argv, _child_env())
