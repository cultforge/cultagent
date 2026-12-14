"""Dependencies a guild build lacks for the server are installed from Modrinth, or named clearly."""

from __future__ import annotations

import hashlib
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from cultagent.content import install as inst
from cultagent.content.install import install_manifest
from cultagent.content.modrinth import ModrinthClient, is_platform_dependency
from cultagent.content.refresh import expected_content_paths
from cultagent.settings import ModrinthSection

REAL_CLIENT = httpx.AsyncClient


def _h512(b: bytes) -> str:
    return hashlib.sha512(b).hexdigest()


# project id -> (slug, server_side, {loader: version}) ; a version's file body is f"{slug}-jar"
PROJECTS: dict[str, tuple[str, str, dict[str, dict[str, Any]]]] = {}


def _version(slug: str, pid: str, loader: str, deps: list[str] | None = None) -> dict[str, Any]:
    body = f"{slug}-jar".encode()
    return {
        "id": f"v-{slug}",
        "project_id": pid,
        "version_number": "1.0",
        "loaders": [loader],
        "game_versions": ["1.21.1"],
        "dependencies": [{"project_id": d, "dependency_type": "required"} for d in deps or []],
        "files": [{
            "primary": True,
            "url": f"https://cdn.modrinth.invalid/{slug}.jar",
            "filename": f"{slug}-1.0.jar",
            "hashes": {"sha512": _h512(body), "sha1": hashlib.sha1(body).hexdigest()},
        }],
    }


class FakeModrinth:
    section = SimpleNamespace(user_agent="test")

    async def project(self, pid: str) -> dict[str, Any]:
        slug, server_side, _ = PROJECTS[pid]
        return {"id": pid, "slug": slug, "project_type": "mod", "server_side": server_side}

    async def version_files(self, pid: str, *, loader: str, game_version: str) -> list[dict[str, Any]]:
        v = PROJECTS[pid][2].get(loader)
        return [v] if v and game_version in v["game_versions"] else []

    async def version(self, vid: str) -> dict[str, Any]:
        raise LookupError(vid)


@pytest.fixture(autouse=True)
def _cdn(monkeypatch: pytest.MonkeyPatch) -> None:
    PROJECTS.clear()
    PROJECTS.update({
        "LIB": ("lib", "required", {"fabric": _version("lib", "LIB", "fabric", ["P7dR8mSH"])}),
        "P7dR8mSH": ("fabric-api", "required", {"fabric": _version("fabric-api", "P7dR8mSH", "fabric")}),
        "FORGEONLY": ("forgelib", "required", {"forge": _version("forgelib", "FORGEONLY", "forge")}),
        "CLIB": ("clib", "unsupported", {"fabric": _version("clib", "CLIB", "fabric")}),
    })
    real = REAL_CLIENT
    transport = httpx.MockTransport(
        lambda req: httpx.Response(200, content=req.url.path.rsplit("/", 1)[-1][:-4].encode() + b"-jar")
    )
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: real(transport=transport, **kw))
    monkeypatch.setattr(inst, "RETRY_DELAYS", (0, 0, 0))


def _manifest(files: list[dict[str, Any]], missing: list[dict[str, Any]]) -> dict[str, Any]:
    return {"mode": "resolved", "build_id": "b", "loader": "fabric", "minecraft_version": "1.21.1",
            "files": files, "unresolved": [], "missing_dependencies": missing}


def _present(srv: Path, fname: str, **extra: Any) -> dict[str, Any]:
    (srv / "mods").mkdir(parents=True, exist_ok=True)
    (srv / "mods" / fname).write_bytes(fname.encode())
    return {"path": f"mods/{fname}", "urls": ["https://x.invalid/a"], "sha512": _h512(fname.encode()),
            "kind": "mod", **extra}


@pytest.mark.asyncio
async def test_missing_server_dependency_installed_with_its_own_deps(tmp_path: Path) -> None:
    srv = tmp_path / "srv"
    m = _manifest([_present(srv, "create.jar")], [
        {"project_id": "LIB", "required_by": "Create", "side": "both"},
        {"project_id": "CLIB", "required_by": "Minimap", "side": "client"},
    ])
    res = await install_manifest(m, srv, modrinth=FakeModrinth())
    assert res["ok"] is True, res
    # LIB's own required dependency is Fabric API: an ordinary mod the server must run.
    assert (srv / "mods" / "lib-1.0.jar").read_bytes() == b"lib-jar"
    assert (srv / "mods" / "fabric-api-1.0.jar").read_bytes() == b"fabric-api-jar"
    assert not (srv / "mods" / "clib-1.0.jar").exists()  # client row: not the server's
    assert [d["slug"] for d in res["server_dependencies"]["installed"]] == ["lib"]
    assert not list((srv / "mods").glob("*.part"))


@pytest.mark.asyncio
async def test_dependency_failures_name_mod_dependency_and_reason(tmp_path: Path) -> None:
    srv = tmp_path / "srv"
    m = _manifest([_present(srv, "create.jar")], [
        {"project_id": "FORGEONLY", "required_by": "Create", "side": "server"},
        {"project_id": "CLIB", "required_by": "Map", "side": "server"},
        {"project_id": "LIB", "required_by": "Create", "side": "server"},
    ])
    res = await install_manifest(m, srv, modrinth=FakeModrinth())
    assert res["ok"] is False
    assert res["errors"] == ["Create needs FORGEONLY: no Modrinth versions for forgelib (fabric/1.21.1)"]
    assert any("Map needs clib, which Modrinth marks client-only" in w for w in res["warnings"])
    assert (srv / "mods" / "lib-1.0.jar").is_file()  # one failure doesn't stop the others


@pytest.mark.asyncio
async def test_client_marked_file_a_server_mod_needs_is_installed(tmp_path: Path) -> None:
    srv = tmp_path / "srv"
    lib = _present(srv, "lib.jar", project_id="LIB", name="Lib", client="required", server="unsupported")
    m = _manifest([lib], [{"project_id": "LIB", "required_by": "Create", "side": "server"}])
    res = await install_manifest(m, srv, modrinth=FakeModrinth())
    assert res["ok"] is True, res
    assert {s["path"]: s["reason"] for s in res["skipped"]} == {"mods/lib.jar": "already_present"}
    assert any("Lib is marked client-only" in w for w in res["warnings"])
    assert res["server_dependencies"] is None  # shipped in the build: no Modrinth lookup
    assert "mods/lib.jar" in expected_content_paths(m, srv)  # a refresh must not prune it


def test_library_mods_are_not_platform() -> None:
    assert is_platform_dependency("fabric-api") is False
    assert is_platform_dependency("P7dR8mSH", "fabric-api") is False
    assert is_platform_dependency("fabric-loader") is True


@pytest.mark.asyncio
async def test_modrinth_api_retries_rate_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[int] = []

    def handler(_req: httpx.Request) -> httpx.Response:
        calls.append(1)
        if len(calls) == 1:
            return httpx.Response(429, headers={"Retry-After": "0"})
        return httpx.Response(200, json={"id": "LIB", "slug": "lib"})

    real = REAL_CLIENT
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: real(transport=httpx.MockTransport(handler), **kw))
    project = await ModrinthClient(ModrinthSection()).project("LIB")
    assert project["slug"] == "lib" and len(calls) == 2
