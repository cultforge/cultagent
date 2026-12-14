"""Server setup vs start: a start during provisioning is refused, never a JVM on a half-written jar."""

from __future__ import annotations

import asyncio
import errno
from pathlib import Path
from typing import Any

import httpx
import pytest

from cultagent.app import CultAgentApp
from cultagent.content import install as inst
from cultagent.servers import install as srv_install
from cultagent.settings import AgentConfig

JAR = b"PK" + b"x" * 4094  # 4096 bytes: the first 1024 are 25%


def _blocking_transport(gate: asyncio.Event, sent_first: asyncio.Event) -> httpx.MockTransport:
    async def body() -> Any:
        yield JAR[:1024]
        sent_first.set()
        await gate.wait()
        yield JAR[1024:]

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=body(), headers={"Content-Length": str(len(JAR))})

    return httpx.MockTransport(handler)


@pytest.mark.asyncio
async def test_start_during_provisioning_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = AgentConfig()
    config.agent.data_dir = str(tmp_path / "data")
    app = CultAgentApp(config)
    app.bootstrap_identity()
    record = await app.servers.create("Race", minecraft_version="1.21.4", loader="vanilla")
    sid = record.server_id
    await app.servers.accept_eula(sid, via="test")  # only setup may block this start

    gate, sent_first = asyncio.Event(), asyncio.Event()
    transport = _blocking_transport(gate, sent_first)
    real = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: real(transport=transport, **kw))

    async def fake_url(_version: str) -> dict[str, Any]:
        return {"url": "https://piston.invalid/server.jar"}

    monkeypatch.setattr(srv_install, "resolve_vanilla_server_jar_url", fake_url)
    started: list[Any] = []

    async def no_jvm(self: Any, **_kw: Any) -> Any:  # a real start would need Java
        started.append(self.record.server_id)
        return self.status()

    monkeypatch.setattr("cultagent.servers.process.ManagedProcess.start", no_jvm)

    install = asyncio.create_task(app.servers.install_loader(sid, loader="vanilla"))
    await asyncio.wait_for(sent_first.wait(), 5)
    root = Path(record.path)
    # Mid-download: only the .part exists, so nothing can open a half jar as server.jar.
    assert (root / "server.jar.part").is_file()
    assert not (root / "server.jar").exists()

    result = await app.dispatch("server.start", resource_id=sid)
    assert result["ok"] is False
    assert result["error"].startswith("setting_up: ")
    assert "still setting up: 25%" in result["error"]
    assert result["data"]["setting_up"] is True and result["data"]["percent"] == 25
    status = await app.dispatch("server.status", resource_id=sid)
    assert status["data"]["setup"]["percent"] == 25
    assert started == []

    gate.set()
    await asyncio.wait_for(install, 5)
    assert (root / "server.jar").read_bytes() == JAR
    assert not (root / "server.jar.part").exists()
    assert app.servers.setup_state(sid) is None

    result = await app.dispatch("server.start", resource_id=sid)
    assert result["ok"] is True, result
    assert started == [sid]


@pytest.mark.asyncio
async def test_install_refused_while_server_runs(tmp_path: Path) -> None:
    config = AgentConfig()
    config.agent.data_dir = str(tmp_path / "data")
    app = CultAgentApp(config)
    app.bootstrap_identity()
    record = await app.servers.create("Busy", minecraft_version="1.21.4")
    app.servers.is_process_running = lambda _sid: True  # type: ignore[method-assign]
    with pytest.raises(RuntimeError, match="stop it before installing"):
        await app.servers.install_loader(record.server_id)


@pytest.mark.asyncio
async def test_replace_retries_while_file_is_busy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(inst, "REPLACE_DELAYS", (0, 0, 0))
    src, dest = tmp_path / "a.part", tmp_path / "a.jar"
    src.write_bytes(b"new")
    real_replace = inst.os.replace
    calls: list[int] = []

    def flaky(a: Any, b: Any) -> None:
        calls.append(1)
        if len(calls) < 3:
            raise OSError(errno.EBUSY, "Device or resource busy")
        real_replace(a, b)

    monkeypatch.setattr(inst.os, "replace", flaky)
    await inst.replace_file(src, dest)
    assert dest.read_bytes() == b"new" and len(calls) == 3

    # Still busy after every retry: a clear error, and no .part left behind.
    src.write_bytes(b"newer")
    monkeypatch.setattr(inst.os, "replace", lambda *_a: (_ for _ in ()).throw(OSError(errno.EBUSY, "busy")))
    with pytest.raises(RuntimeError, match="in use by another program"):
        await inst.replace_file(src, dest)
    assert not src.exists() and dest.read_bytes() == b"new"


@pytest.mark.asyncio
async def test_download_retries_429_and_cleans_part(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(inst, "RETRY_DELAYS", (0, 0, 0))
    hits: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        hits.append(str(request.url))
        if "flaky" in str(request.url) and len(hits) == 1:
            return httpx.Response(429, headers={"Retry-After": "0"})
        if "down" in str(request.url):
            return httpx.Response(503)
        return httpx.Response(200, content=b"mod")

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        out = await inst._download(client, ["https://cdn.invalid/flaky"], tmp_path / "m.jar")
        assert out["size"] == 3 and len(hits) == 2
        hits.clear()
        with pytest.raises(RuntimeError, match="all download URLs failed"):
            await inst._download(client, ["https://cdn.invalid/down"], tmp_path / "d.jar")
        assert len(hits) == 4  # first try + 3 retries
    assert not (tmp_path / "d.jar").exists() and not (tmp_path / "d.jar.part").exists()
