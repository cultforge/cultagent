"""Install CultForge build manifests onto a local server directory."""

from __future__ import annotations

import asyncio
import errno
import hashlib
import logging
import os
import shutil
import zipfile
from pathlib import Path
from typing import Any

import httpx

from cultagent.cache import cache_file_path
from cultagent.content.progress import report_progress

logger = logging.getLogger("cultagent.content.install")

# No total timeout (server jars and packs are big), but a stalled connection fails.
DOWNLOAD_TIMEOUT = httpx.Timeout(120.0, connect=30.0)
# Waits before retrying a transient failure (HTTP 429 / 5xx, network errors).
RETRY_DELAYS: tuple[float, ...] = (1.0, 3.0, 8.0)
_MAX_RETRY_AFTER = 30.0
# Waits before retrying a rename that Windows refuses because something holds the file
# (antivirus, the search indexer, a JVM reading the jar).
REPLACE_DELAYS: tuple[float, ...] = (0.2, 0.5, 1.0, 2.0, 4.0)
_BUSY_WINERRORS = {5, 32, 33}  # access denied, sharing violation, lock violation


def retry_delay(exc: BaseException, attempt: int) -> float | None:
    """Seconds to wait before retry ``attempt`` (0-based), or None when ``exc`` isn't transient."""
    if attempt >= len(RETRY_DELAYS):
        return None
    if isinstance(exc, httpx.HTTPStatusError):
        status = exc.response.status_code
        if status != 429 and status < 500:
            return None
        after = exc.response.headers.get("retry-after", "").strip()
        if after.isdigit():
            return min(float(after), _MAX_RETRY_AFTER)
    elif not isinstance(exc, httpx.TransportError):
        return None
    return RETRY_DELAYS[attempt]


def file_busy(exc: OSError) -> bool:
    """True for "file in use" errors that clear on their own."""
    if getattr(exc, "winerror", None) in _BUSY_WINERRORS:
        return True
    return exc.errno in {errno.EBUSY, errno.ETXTBSY}


async def replace_file(src: Path, dest: Path) -> None:
    """Move a finished download over ``dest`` in one step, retrying while the file is held."""
    for delay in (*REPLACE_DELAYS, None):
        try:
            os.replace(src, dest)
            return
        except OSError as exc:
            if delay is None or not file_busy(exc):
                src.unlink(missing_ok=True)
                if file_busy(exc):
                    raise RuntimeError(
                        f"{dest.name} is in use by another program (a running server, "
                        f"antivirus?) and could not be replaced: {exc}"
                    ) from exc
                raise
            await asyncio.sleep(delay)


def part_path(dest: Path) -> Path:
    return dest.with_name(dest.name + ".part")

_KIND_DIRS = {
    "mod": "mods",
    "mods": "mods",
    "shader": "shaderpacks",
    "shaders": "shaderpacks",
    "shaderpack": "shaderpacks",
    "resourcepack": "resourcepacks",
    "resourcepacks": "resourcepacks",
    "resource_pack": "resourcepacks",
    "datapack": "datapacks",
    "datapacks": "datapacks",
    "data_pack": "datapacks",
    "config": "config",
}

_CONTENT_ROOT_FOLDERS = ("mods", "resourcepacks", "shaderpacks", "datapacks", "plugins")


def read_level_name(server_root: Path) -> str:
    """Active world folder from server.properties (default ``world``)."""
    props = Path(server_root) / "server.properties"
    if not props.is_file():
        return "world"
    try:
        for line in props.read_text(encoding="utf-8", errors="replace").splitlines():
            raw = line.strip()
            if not raw or raw.startswith("#") or "=" not in raw:
                continue
            key, _, value = raw.partition("=")
            if key.strip() == "level-name":
                name = value.strip() or "world"
                # Reject path traversal / absolute paths
                if "/" in name or "\\" in name or name in {".", ".."}:
                    return "world"
                return name
    except OSError:
        pass
    return "world"


def datapack_dir(server_root: Path) -> Path:
    """Minecraft loads datapacks from ``<level-name>/datapacks/``, not server-root."""
    return Path(server_root) / read_level_name(server_root) / "datapacks"


def resolve_entry_path(entry: dict[str, Any], server_root: Path | None = None) -> str:
    """Normalize relative install path; place bare filenames under kind dirs.

    Datapacks always target ``{level-name}/datapacks/…`` so the server actually
    loads them (vanilla / Forge / NeoForge).
    """
    rel = str(entry.get("path") or "").replace("\\", "/").lstrip("/")
    kind = str(entry.get("kind") or "").lower().replace(" ", "")
    if not rel:
        return rel

    # Remap legacy / mistaken server-root datapacks/… → world/datapacks/…
    lower = rel.lower()
    if lower.startswith("datapacks/") or kind in {"datapack", "datapacks", "data_pack"} or (
        is_misfiled_datapack(entry)
    ):
        name = Path(rel).name
        if name.lower().endswith(".zip.jar"):
            name = name[:-4]
        if server_root is not None:
            level = read_level_name(server_root)
            return f"{level}/datapacks/{name}"
        return f"world/datapacks/{name}"

    if "/" in rel:
        return rel
    folder = _KIND_DIRS.get(kind)
    if folder == "datapacks":
        if server_root is not None:
            level = read_level_name(server_root)
            return f"{level}/datapacks/{rel}"
        return f"world/datapacks/{rel}"
    if folder:
        return f"{folder}/{rel}"
    return rel


def _config_rel(rel: Any) -> str:
    return str(rel).replace("\\", "/").lstrip("/")


def _write_config(server_root: Path, rel: Any, body: Any) -> None:
    """Write one ``manifest["config"]`` entry (dict/list bodies as JSON) under the server root."""
    import json

    path = _safe_join(server_root, _config_rel(rel))
    path.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(body, (dict, list)):
        path.write_text(json.dumps(body, indent=2) + "\n", encoding="utf-8")
    else:
        path.write_text(str(body), encoding="utf-8")


def migrate_root_datapacks(server_root: Path) -> list[str]:
    """Move leftover ``server/datapacks/*`` into the active world datapacks folder."""
    root = Path(server_root).resolve()
    legacy = root / "datapacks"
    if not legacy.is_dir():
        return []
    dest = datapack_dir(root)
    dest.mkdir(parents=True, exist_ok=True)
    moved: list[str] = []
    for item in list(legacy.iterdir()):
        if not item.is_file():
            continue
        target = dest / item.name
        try:
            if target.exists():
                item.unlink(missing_ok=True)
            else:
                shutil.move(str(item), str(target))
                moved.append(str(target.relative_to(root)).replace("\\", "/"))
        except OSError as exc:
            logger.warning("datapack migrate %s failed: %s", item.name, exc)
    try:
        if legacy.is_dir() and not any(legacy.iterdir()):
            legacy.rmdir()
    except OSError:
        pass
    return moved


def _safe_join(root: Path, relative: str) -> Path:
    target = (root / relative).resolve()
    if not str(target).startswith(str(root.resolve())):
        raise PermissionError(f"path escapes server root: {relative}")
    return target


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 64), b""):
            h.update(chunk)
    return h.hexdigest()


def _sha512_file(path: Path) -> str:
    h = hashlib.sha512()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 64), b""):
            h.update(chunk)
    return h.hexdigest()


async def _copy_from_cache(cache_path: Path, dest: Path) -> dict[str, Any]:
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = part_path(dest)
    shutil.copy2(cache_path, part)
    await replace_file(part, dest)
    digest = _sha256_file(dest)
    return {
        "path": str(dest),
        "url": "cache",
        "sha256": digest,
        "size": dest.stat().st_size,
        "cached": True,
    }


def _file_matches_hashes(
    path: Path,
    *,
    expected_sha256: str | None = None,
    expected_sha512: str | None = None,
) -> bool:
    # The strongest hash the entry has decides.
    if expected_sha512:
        return _sha512_file(path).lower() == str(expected_sha512).lower()
    if expected_sha256:
        return _sha256_file(path).lower() == str(expected_sha256).lower()
    return False


_CLIENT_ONLY_KINDS = {"shader", "shaders", "shaderpack", "resourcepack", "resourcepacks", "resource_pack"}


def entry_side(entry: dict[str, Any]) -> str:
    """client / server / both for a manifest file or unresolved item (no side: both)."""
    kind = str(entry.get("kind") or "").lower().replace(" ", "")
    if kind in _CLIENT_ONLY_KINDS:
        return "client"
    side = str(entry.get("side") or entry.get("env") or "both").lower().replace("-", "_")
    if side in {"client", "client_only"}:
        return "client"
    if side in {"server", "server_only"}:
        return "server"
    return "both"


_SETTINGS = {"required", "optional", "unsupported"}


def server_setting(entry: dict[str, Any]) -> str | None:
    """The build's server setting: required / optional / unsupported (None on older manifests)."""
    value = str(entry.get("server") or "").strip().lower()
    return value if value in _SETTINGS else None


def server_dependency_ids(manifest: dict[str, Any]) -> set[str]:
    """Modrinth projects a mod on the server needs but the build doesn't ship for the server.

    The API lists them in ``missing_dependencies`` per side; the server reads its own rows
    (``server`` and ``both``). Optional rows count too: the server installs optional mods.
    """
    return {
        str(d["project_id"])
        for d in manifest.get("missing_dependencies") or []
        if isinstance(d, dict) and d.get("project_id") and d.get("side") in {"server", "both"}
    }


def server_skip_reason(
    entry: dict[str, Any],
    *,
    include_optional: bool = False,
    server_deps: set[str] | frozenset[str] = frozenset(),
) -> str | None:
    """Why the server leaves a manifest file out ("optional" / "client_only"), or None.

    Manifests that carry ``server`` decide by it alone: required and optional files are
    installed, unsupported ones aren't. Older manifests: optional files only with
    ``include_optional``, client-only files never. A client-only mod that a server mod
    depends on (``server_deps``, from :func:`server_dependency_ids`) is installed anyway.
    """
    reason = _server_skip_reason(entry, include_optional=include_optional)
    if (
        reason == "client_only"
        and str(entry.get("project_id") or "") in server_deps
        and str(entry.get("kind") or "").lower().replace(" ", "") not in _CLIENT_ONLY_KINDS
    ):
        return None
    return reason


def _server_skip_reason(entry: dict[str, Any], *, include_optional: bool) -> str | None:
    setting = server_setting(entry)
    if setting is not None:
        return "client_only" if setting == "unsupported" else None
    if not include_optional and entry.get("optional"):
        return "optional"
    return None if _should_install_file(entry, server_side=True) else "client_only"


def server_needs(item: Any) -> bool:
    """An unresolved item only blocks a server install when the server requires it."""
    if not isinstance(item, dict):
        return True
    setting = server_setting(item)
    if setting is not None:
        return setting == "required"
    if item.get("optional"):
        return False
    return _is_datapack_entry(item) or entry_side(item) != "client"


def _label(entry: dict[str, Any]) -> str:
    return str(entry.get("name") or entry.get("slug") or entry.get("path") or "file")


async def _download(
    client: httpx.AsyncClient,
    urls: list[str],
    dest: Path,
    *,
    expected_sha256: str | None = None,
    expected_sha512: str | None = None,
    expected_size: int | None = None,
    label: str = "",
    cache_dir: Path | None = None,
) -> dict[str, Any]:
    name = label or dest.name
    if cache_dir and expected_sha256:
        cached = cache_file_path(cache_dir, sha256=str(expected_sha256))
        if cached.is_file():
            try:
                if _sha256_file(cached).lower() == str(expected_sha256).lower() and (
                    not expected_sha512
                    or _sha512_file(cached).lower() == str(expected_sha512).lower()
                ):
                    size = cached.stat().st_size
                    report_progress(
                        {
                            "type": "file_progress",
                            "path": name,
                            "downloaded": size,
                            "total": size,
                            "cached": True,
                        }
                    )
                    return await _copy_from_cache(cached, dest)
            except OSError:
                pass

    last_error: Exception | None = None
    for url in urls:
        for attempt in range(len(RETRY_DELAYS) + 1):
            try:
                return await _fetch(
                    client,
                    url,
                    dest,
                    name=name,
                    expected_sha256=expected_sha256,
                    expected_sha512=expected_sha512,
                    expected_size=expected_size,
                    cache_dir=cache_dir,
                )
            except Exception as exc:  # noqa: BLE001
                last_error = exc
                delay = retry_delay(exc, attempt)
                if delay is None:
                    logger.warning("download failed %s: %s", url, exc)
                    break
                logger.info("download of %s failed (%s), retry in %.0fs", url, exc, delay)
                report_progress({"type": "file_retry", "path": name, "error": str(exc)})
                await asyncio.sleep(delay)
    raise RuntimeError(f"all download URLs failed: {last_error}")


async def _fetch(
    client: httpx.AsyncClient,
    url: str,
    dest: Path,
    *,
    name: str,
    expected_sha256: str | None,
    expected_sha512: str | None,
    expected_size: int | None,
    cache_dir: Path | None,
) -> dict[str, Any]:
    """One attempt: stream into ``<dest>.part``, verify, then move over ``dest``.

    ``dest`` is never open for writing, so a start (or a JVM reading the old file) can't
    see half a file, and a failed or killed download leaves only the ``.part`` behind.
    """
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = part_path(dest)
    try:
        async with client.stream("GET", url) as response:
            response.raise_for_status()
            hasher256 = hashlib.sha256()
            hasher512 = hashlib.sha512() if expected_sha512 else None
            total = 0
            header_len = response.headers.get("content-length")
            known_total: int | None = None
            if header_len and header_len.isdigit():
                known_total = int(header_len)
            elif expected_size is not None:
                known_total = int(expected_size)
            report_progress(
                {
                    "type": "file_start",
                    "path": name,
                    "total": known_total,
                    "url": url,
                }
            )
            with part.open("wb") as fh:
                async for chunk in response.aiter_bytes():
                    total += len(chunk)
                    hasher256.update(chunk)
                    if hasher512 is not None:
                        hasher512.update(chunk)
                    fh.write(chunk)
                    report_progress(
                        {
                            "type": "file_progress",
                            "path": name,
                            "downloaded": total,
                            "total": known_total,
                        }
                    )
        digest = hasher256.hexdigest()
        digest512 = hasher512.hexdigest() if hasher512 is not None else None
        # Verify with the strongest hash the entry has (sha512, else sha256).
        if expected_sha512 and digest512 and digest512.lower() != expected_sha512.lower():
            raise RuntimeError(
                f"sha512 mismatch for {dest.name}: expected {expected_sha512[:16]}…, "
                f"found {digest512[:16]}…"
            )
        if not expected_sha512 and expected_sha256 and digest.lower() != expected_sha256.lower():
            raise RuntimeError(
                f"sha256 mismatch for {dest.name}: expected {expected_sha256[:16]}…, "
                f"found {digest[:16]}…"
            )
        if expected_size is not None and total != expected_size:
            logger.warning(
                "size mismatch for %s: expected %s got %s",
                dest.name,
                expected_size,
                total,
            )
        await replace_file(part, dest)
    finally:
        part.unlink(missing_ok=True)
    if cache_dir and digest:
        try:
            cached = cache_file_path(cache_dir, sha256=digest)
            if not cached.is_file():
                cached.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(dest, cached)
        except OSError:
            logger.debug("could not write download cache", exc_info=True)
    report_progress(
        {
            "type": "file_done",
            "path": name,
            "downloaded": total,
            "total": total,
            "sha256": digest,
        }
    )
    out: dict[str, Any] = {
        "path": str(dest),
        "url": url,
        "sha256": digest,
        "size": total,
        "cached": False,
    }
    if digest512:
        out["sha512"] = digest512
    return out


def is_misfiled_datapack(entry: dict[str, Any]) -> bool:
    """A datapack listed as a mod: older manifests named Modrinth datapacks ``mods/X.zip.jar``.

    Also a ``.zip`` under mods/, or a Modrinth version whose only loader is ``datapack``.
    Mod loaders never load these from mods/; the world does from its datapacks folder.
    """
    path = str(entry.get("path") or "").replace("\\", "/").lower()
    loaders = {str(x).lower() for x in entry.get("loaders") or []}
    return (
        path.endswith(".zip.jar")
        or (path.startswith("mods/") and path.endswith(".zip"))
        or loaders == {"datapack"}
    )


def _is_datapack_entry(entry: dict[str, Any]) -> bool:
    kind = str(entry.get("kind") or "").lower().replace(" ", "")
    if kind in {"datapack", "datapacks", "data_pack"}:
        return True
    path = str(entry.get("path") or "").replace("\\", "/").lower()
    return path.startswith("datapacks/") or "/datapacks/" in path or is_misfiled_datapack(entry)


def _should_install_file(entry: dict[str, Any], *, server_side: bool = True) -> bool:
    if entry.get("optional") and entry.get("skip_optional"):
        return False
    # Datapacks load from the world folder on dedicated servers — never treat as
    # client-only even if the chambered build marks env=client.
    if _is_datapack_entry(entry):
        return True
    side = entry_side(entry)
    if server_side and side == "client":
        return False
    if not server_side and side == "server":
        return False
    return True


def _extract_pack(pack_path: Path, server_root: Path, excludes: list[str]) -> list[str]:
    """Extract a pack zip into the server root (best-effort exclude globs)."""
    extracted: list[str] = []
    if not zipfile.is_zipfile(pack_path):
        raise RuntimeError(f"pack is not a zip: {pack_path}")
    with zipfile.ZipFile(pack_path, "r") as zf:
        for info in zf.infolist():
            name = info.filename.replace("\\", "/")
            if name.endswith("/"):
                continue
            # Strip a single top-level folder if present.
            parts = name.split("/")
            rel = "/".join(parts[1:]) if len(parts) > 1 and not parts[0].endswith(".jar") else name
            if any(_match_exclude(rel, pattern) for pattern in excludes):
                continue
            dest = _safe_join(server_root, rel)
            dest.parent.mkdir(parents=True, exist_ok=True)
            with zf.open(info) as src, dest.open("wb") as out:
                out.write(src.read())
            extracted.append(rel)
    return extracted


def _match_exclude(path: str, pattern: str) -> bool:
    # Minimal glob: ** and * support for common exclude patterns.
    import fnmatch

    return fnmatch.fnmatch(path, pattern) or fnmatch.fnmatch(path.split("/")[-1], pattern)


async def install_manifest(
    manifest: dict[str, Any],
    server_root: Path,
    *,
    include_optional: bool = False,
    user_agent: str = "CultForge-Agent/0.1 (cf-agent)",
    cache_dir: Path | None = None,
    modrinth: Any = None,
) -> dict[str, Any]:
    """Download and place files from a CultForge install manifest.

    With a ``modrinth`` client, dependencies the server needs that the build lacks
    (``missing_dependencies``) are installed from Modrinth for the build's loader and
    Minecraft version; without one they are only reported as warnings.
    """
    server_root = server_root.resolve()
    server_root.mkdir(parents=True, exist_ok=True)

    mode = str(manifest.get("mode") or "pending")
    files = list(manifest.get("files") or [])
    excludes = list(manifest.get("excludes") or [])
    warnings = list(manifest.get("warnings") or [])
    unresolved_raw = list(manifest.get("unresolved") or [])
    # Client-only and optional entries never block a server install.
    required_unresolved = [u for u in unresolved_raw if server_needs(u)]
    unresolved = unresolved_raw
    server_deps = server_dependency_ids(manifest)
    shipped = {
        str(e.get("project_id"))
        for e in files
        if isinstance(e, dict) and e.get("project_id")
    }

    if required_unresolved:
        labels = []
        for item in required_unresolved[:12]:
            if isinstance(item, dict):
                label = str(
                    item.get("name")
                    or item.get("path")
                    or item.get("slug")
                    or item.get("project_id")
                    or item
                )
                reason = item.get("reason")
                labels.append(
                    f"{label} ({entry_side(item)}" + (f": {reason})" if reason else ")")
                )
            else:
                labels.append(str(item))
        return {
            "ok": False,
            "mode": mode,
            "installed": [],
            "skipped": [],
            "errors": [
                "manifest has unresolved pinned mods — fix version pins before install: "
                + ", ".join(labels)
            ],
            "warnings": warnings,
            "unresolved": unresolved,
        }

    if mode == "pending" or not files:
        return {
            "ok": False,
            "mode": mode,
            "installed": [],
            "skipped": [],
            "errors": ["manifest not installable (pending or empty files)"],
            "warnings": warnings,
            "unresolved": unresolved,
        }

    installed: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    errors: list[str] = []

    # server.properties from the build config goes first: its level-name decides which world
    # folder datapacks install into. The config pass after the files writes it again (and
    # reports a failure), so config still wins over files and packs.
    config = manifest.get("config")
    config = config if isinstance(config, dict) else {}
    for rel, body in config.items():
        if _config_rel(rel) == "server.properties":
            try:
                _write_config(server_root, rel, body)
            except Exception:
                logger.debug("early server.properties write failed", exc_info=True)

    # Ensure world datapacks folder exists and migrate any root-level leftovers.
    migrated = migrate_root_datapacks(server_root)
    if migrated:
        warnings.append(f"migrated {len(migrated)} datapack(s) into world folder")
    datapack_dir(server_root).mkdir(parents=True, exist_ok=True)

    work = [
        e
        for e in files
        if isinstance(e, dict)
        and server_skip_reason(e, include_optional=include_optional, server_deps=server_deps)
        is None
    ]
    report_progress(
        {
            "type": "install_start",
            "total_files": len(work),
            "build_id": manifest.get("build_id"),
        }
    )

    headers = {"User-Agent": user_agent}
    async with httpx.AsyncClient(
        timeout=DOWNLOAD_TIMEOUT, follow_redirects=True, headers=headers
    ) as client:
        for index, entry in enumerate(files):
            if not isinstance(entry, dict):
                continue
            skip = server_skip_reason(
                entry, include_optional=include_optional, server_deps=server_deps
            )
            if skip is None and server_skip_reason(entry, include_optional=include_optional):
                warnings.append(
                    f"{_label(entry)} is marked client-only in the build, but a server mod "
                    "depends on it: installing it on the server"
                )
            if skip:
                item = {"path": entry.get("path"), "reason": skip}
                if skip == "client_only":
                    item["side"] = "client"
                skipped.append(item)
                report_progress(
                    {
                        "type": "file_skip",
                        "path": entry.get("path"),
                        "reason": skip,
                        "index": index,
                    }
                )
                continue

            rel = resolve_entry_path(entry, server_root)
            if is_misfiled_datapack(entry) and "datapacks/" not in str(entry.get("path") or ""):
                warnings.append(
                    f"{_label(entry)} is a datapack listed as a mod ({entry.get('path')}): "
                    f"installed into {rel}, not mods/"
                )
            urls = [str(u) for u in (entry.get("urls") or [entry.get("url")]) if u]
            if not rel or not urls:
                errors.append(f"{_label(entry)}: invalid file entry (no path or URL)")
                continue

            try:
                dest = _safe_join(server_root, rel)
                if dest.is_file() and (
                    entry.get("sha256") or entry.get("sha512")
                ):
                    report_progress(
                        {
                            "type": "file_hash_start",
                            "path": rel,
                            "index": index,
                            "algo": "sha256" if entry.get("sha256") else "sha512",
                        }
                    )
                    if _file_matches_hashes(
                        dest,
                        expected_sha256=entry.get("sha256"),
                        expected_sha512=entry.get("sha512"),
                    ):
                        skipped.append({"path": rel, "reason": "already_present"})
                        report_progress(
                            {
                                "type": "file_hash_ok",
                                "path": rel,
                                "index": index,
                                "reason": "already_present",
                            }
                        )
                        report_progress(
                            {
                                "type": "file_skip",
                                "path": rel,
                                "reason": "already_present",
                                "index": index,
                            }
                        )
                        continue
                report_progress(
                    {
                        "type": "file_begin",
                        "path": rel,
                        "index": index,
                        "total_files": len(work),
                        "size": entry.get("size"),
                    }
                )
                result = await _download(
                    client,
                    urls,
                    dest,
                    expected_sha256=entry.get("sha256"),
                    expected_sha512=entry.get("sha512"),
                    expected_size=entry.get("size"),
                    label=rel,
                    cache_dir=cache_dir,
                )
                if entry.get("sha256") or entry.get("sha512"):
                    report_progress(
                        {
                            "type": "file_hash_ok",
                            "path": rel,
                            "index": index,
                            "reason": "downloaded",
                        }
                    )
                installed.append({"path": rel, **result})
            except Exception as exc:  # noqa: BLE001
                msg = f"{_label(entry)} ({entry_side(entry)}, {rel}): {exc}"
                errors.append(msg)
                report_progress({"type": "file_error", "path": rel, "error": str(exc)})
                logger.exception("install failed for %s", rel)

    pack_extracted: list[str] = []
    if mode == "pack" and installed:
        for item in installed:
            if item.get("path", "").startswith("_pack/"):
                try:
                    pack_extracted = _extract_pack(
                        Path(item["path"]) if Path(item["path"]).is_absolute()
                        else server_root / item["path"],
                        server_root,
                        excludes,
                    )
                except Exception as exc:  # noqa: BLE001
                    errors.append(f"pack extract failed: {exc}")

    config_written: list[str] = []
    for rel, body in config.items():
        try:
            _write_config(server_root, rel, body)
            config_written.append(str(rel))
        except Exception as exc:  # noqa: BLE001
            errors.append(f"config {rel}: {exc}")

    # Dependencies the server needs that the build doesn't ship at all.
    missing_deps = [
        d
        for d in manifest.get("missing_dependencies") or []
        if isinstance(d, dict)
        and d.get("side") in {"server", "both"}
        and str(d.get("project_id") or "") not in shipped
    ]
    dependencies: dict[str, Any] | None = None
    loader = str(manifest.get("loader") or "").strip().lower()
    game_version = str(manifest.get("minecraft_version") or "").strip()
    if missing_deps and modrinth is not None and loader and game_version:
        from cultagent.content.modrinth import install_missing_dependencies

        report_progress({"type": "deps_start", "total": len(missing_deps)})
        dependencies = await install_missing_dependencies(
            modrinth, server_root, missing_deps, loader=loader, game_version=game_version
        )
        errors.extend(dependencies["errors"])
        warnings.extend(dependencies["warnings"])
    else:
        for d in missing_deps[:8]:
            warnings.append(
                f"{d.get('required_by') or 'a mod'} needs Modrinth project "
                f"{d.get('project_id')} on the server, and the build doesn't include it"
            )

    ok = not errors and (
        bool(installed)
        or bool(skipped)
        or bool(pack_extracted)
        or bool(config_written)
        or bool(dependencies and dependencies["installed"])
    )
    report_progress(
        {
            "type": "install_done",
            "ok": ok,
            "installed": len(installed),
            "skipped": len(skipped),
            "errors": len(errors),
        }
    )
    return {
        "ok": ok and not required_unresolved,
        "mode": mode,
        "build_id": manifest.get("build_id"),
        "manifest_sha256": manifest.get("manifest_sha256"),
        "shared_sha256": manifest.get("shared_sha256"),
        "minecraft_version": manifest.get("minecraft_version"),
        "loader": manifest.get("loader"),
        "installed": installed,
        "skipped": skipped,
        "pack_extracted": pack_extracted,
        "config_written": config_written,
        "server_dependencies": dependencies,
        "errors": errors,
        "warnings": warnings,
        "unresolved": unresolved,
    }
