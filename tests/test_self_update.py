"""Self-update: check, verified download, defer while servers run, swap + rollback, restart."""

from __future__ import annotations

import hashlib
import os
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from cultagent import updates
from cultagent.settings import UpdatesSection
from cultagent.updates.auto import AutoUpdater

BINARY = b"new cf-agent binary"
DIGEST = hashlib.sha256(BINARY).hexdigest()


def _check(**extra: Any) -> dict[str, Any]:
    return {
        "checked": True,
        "update_available": True,
        "latest": "9.9.9",
        "filelink": "https://example.test/cf-agent",
        "hash": f"sha256:{DIGEST}",
        **extra,
    }


@pytest.fixture
def fake_http(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    requested: list[str] = []
    real = httpx.AsyncClient

    def handler(request: httpx.Request) -> httpx.Response:
        requested.append(str(request.url))
        return httpx.Response(200, content=BINARY)

    monkeypatch.setattr(
        httpx, "AsyncClient", lambda **kw: real(transport=httpx.MockTransport(handler), **kw)
    )
    return requested


async def test_download_verified_checks_sha256(tmp_path: Path, fake_http: list[str]) -> None:
    dest = tmp_path / "staged"
    assert await updates.download_verified(_check(), dest) == dest
    assert dest.read_bytes() == BINARY
    # Already staged with the right hash: no second download.
    await updates.download_verified(_check(), dest)
    assert len(fake_http) == 1

    with pytest.raises(RuntimeError, match="SHA-256 mismatch"):
        await updates.download_verified(_check(hash="0" * 64), tmp_path / "bad")
    assert not (tmp_path / "bad").exists()
    assert not list(tmp_path.glob("*.part"))

    with pytest.raises(RuntimeError, match="no sha256"):
        await updates.download_verified(_check(hash=None), tmp_path / "nohash")


async def test_check_reads_flat_github_latest_json(monkeypatch: pytest.MonkeyPatch) -> None:
    feed = {"version": "9.9.9", "platforms": {updates.platform_key(): _check()}}
    real = httpx.AsyncClient
    monkeypatch.setattr(
        httpx,
        "AsyncClient",
        lambda **kw: real(transport=httpx.MockTransport(lambda r: httpx.Response(200, json=feed)), **kw),
    )
    check = await updates.check_for_update(current="0.2.6", url="https://feed.test/latest.json")
    assert check["update_available"] and check["latest"] == "9.9.9"
    assert check["url"] == "https://feed.test/latest.json"


def _binaries(tmp_path: Path) -> tuple[Path, Path]:
    target = tmp_path / "cf-agent.exe"
    target.write_bytes(b"old")
    staged = tmp_path / "staged"
    staged.write_bytes(b"new")
    return target, staged


def test_swap_keeps_backup(tmp_path: Path) -> None:
    target, staged = _binaries(tmp_path)
    result = updates.swap_binary(target, staged, "9.9.9", verify=lambda p, v: True)
    assert result["ok"]
    assert target.read_bytes() == b"new"
    assert (tmp_path / "cf-agent.bak.exe").read_bytes() == b"old"
    assert not (tmp_path / "cf-agent.new.exe").exists()


def test_swap_refuses_binary_that_fails_version_check(tmp_path: Path) -> None:
    target, staged = _binaries(tmp_path)
    result = updates.swap_binary(target, staged, "9.9.9", verify=lambda p, v: False)
    assert not result["ok"] and not result.get("rolled_back")
    assert target.read_bytes() == b"old"
    assert not (tmp_path / "cf-agent.new.exe").exists()


def test_swap_rolls_back_when_installed_binary_fails(tmp_path: Path) -> None:
    target, staged = _binaries(tmp_path)
    calls: list[Path] = []

    def verify(path: Path, version: str) -> bool:
        calls.append(path)
        return path.name != "cf-agent.exe"  # staged copy runs, installed one doesn't

    result = updates.swap_binary(target, staged, "9.9.9", verify=verify)
    assert result["rolled_back"]
    assert target.read_bytes() == b"old"
    assert len(calls) == 2


def test_binary_reports_version_runs_the_binary() -> None:
    assert updates.binary_reports_version(Path(sys.executable), sys.version.split()[0])
    assert not updates.binary_reports_version(Path(sys.executable), "0.0.0-nope")
    assert not updates.binary_reports_version(Path("does-not-exist"), "1.0")


def test_current_executable_uses_onefile_argv0(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    binary = tmp_path / "cf-agent.exe"
    binary.write_bytes(b"x")
    main = SimpleNamespace(__compiled__=SimpleNamespace(original_argv0=str(binary)))
    monkeypatch.setitem(sys.modules, "__main__", main)
    assert updates.current_executable() == binary.resolve()


class FakeApp:
    def __init__(self, root: Path, busy: list[str] | None = None) -> None:
        self.config = SimpleNamespace(updates=UpdatesSection())
        self.paths = SimpleNamespace(root=root)
        self.busy = busy or []
        self.servers = SimpleNamespace(busy_server_ids=lambda: list(self.busy))
        self.restarts = 0
        self._running = True

    def request_restart(self) -> None:
        self.restarts += 1


@pytest.fixture
def frozen(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """A frozen build at tmp/cf-agent.exe with a fake feed; records swaps."""
    target = tmp_path / "cf-agent.exe"
    target.write_bytes(b"old")
    seen: dict[str, Any] = {"swaps": [], "check": _check()}

    async def check(**_: Any) -> dict[str, Any]:
        return dict(seen["check"])

    async def download(check: dict[str, Any], dest: Path, **_: Any) -> Path:
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(BINARY)
        return dest

    def swap(t: Path, staged: Path, version: str) -> dict[str, Any]:
        seen["swaps"].append((t, staged, version))
        return {"ok": True}

    monkeypatch.setattr(updates, "is_frozen_binary", lambda: True)
    monkeypatch.setattr(updates, "current_executable", lambda: target)
    monkeypatch.setattr(updates, "check_for_update", check)
    monkeypatch.setattr(updates, "download_verified", download)
    monkeypatch.setattr(updates, "swap_binary", swap)
    return seen


async def test_up_to_date(tmp_path: Path, frozen: dict[str, Any]) -> None:
    frozen["check"] = _check(update_available=False)
    app = FakeApp(tmp_path)
    assert (await AutoUpdater(app).run_once())["state"] == "up_to_date"
    assert not frozen["swaps"] and app.restarts == 0


async def test_defers_while_a_server_runs_then_applies(
    tmp_path: Path, frozen: dict[str, Any]
) -> None:
    app = FakeApp(tmp_path, busy=["survival"])
    updater = AutoUpdater(app)
    state = await updater.run_once()
    assert state["state"] == "pending"
    assert state["message"] == "update pending: waiting for survival to stop"
    assert not frozen["swaps"] and app.restarts == 0

    app.busy = []
    state = await updater.run_once()
    assert state["state"] == "restarting"
    (_, staged, version), = frozen["swaps"]
    assert version == "9.9.9" and staged.name == "cf-agent-9.9.9.exe"
    assert app.restarts == 1


async def test_server_started_during_swap_delays_restart(
    tmp_path: Path, frozen: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    app = FakeApp(tmp_path)

    def swap(t: Path, staged: Path, version: str) -> dict[str, Any]:
        app.busy = ["lobby"]
        return {"ok": True}

    monkeypatch.setattr(updates, "swap_binary", swap)
    updater = AutoUpdater(app)
    assert (await updater.run_once())["state"] == "pending"
    assert app.restarts == 0
    app.busy = []
    assert (await updater.run_once())["state"] == "restarting"
    assert app.restarts == 1


async def test_failed_swap_reports_and_does_not_restart(
    tmp_path: Path, frozen: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        updates, "swap_binary", lambda *a: {"ok": False, "error": "did not report 9.9.9"}
    )
    app = FakeApp(tmp_path)
    state = await AutoUpdater(app).run_once()
    assert state["state"] == "failed" and "9.9.9" in state["message"]
    assert app.restarts == 0


async def test_source_installs_never_update(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    async def boom(**_: Any) -> dict[str, Any]:
        raise AssertionError("must not check")

    monkeypatch.setattr(updates, "check_for_update", boom)
    app = FakeApp(tmp_path)
    assert (await AutoUpdater(app).run_once())["state"] == "source"
    await AutoUpdater(app).run()  # returns at once instead of looping


async def test_off_switch(tmp_path: Path, frozen: dict[str, Any]) -> None:
    app = FakeApp(tmp_path)
    app.config.updates.auto_update = False
    updater = AutoUpdater(app)
    await updater.run()
    assert updater.status()["state"] == "off" and updater.status()["auto"] is False
    assert not frozen["swaps"]


def _posix(monkeypatch: pytest.MonkeyPatch, policy: str | None, calls: list[Any]) -> None:
    fake_os = SimpleNamespace(name="posix", environ=dict(os.environ, NUITKA_ONEFILE_PARENT="1"),
                              execve=lambda *a: calls.append(a))
    monkeypatch.setattr(updates, "os", fake_os)
    monkeypatch.setattr(updates, "current_executable", lambda: Path("/opt/cf-agent"))
    monkeypatch.setattr(updates, "_systemd_restart_policy", lambda: policy)


def test_restart_exits_for_systemd(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[Any] = []
    _posix(monkeypatch, "on-failure", calls)
    with pytest.raises(SystemExit) as exc:
        updates.restart_self()
    assert exc.value.code == updates.SYSTEMD_EXIT_CODE and not calls


def test_restart_execs_without_systemd_restart(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[Any] = []
    _posix(monkeypatch, None, calls)
    updates.restart_self()
    (path, argv, env), = calls
    assert argv[0] == path == str(Path("/opt/cf-agent"))
    assert "NUITKA_ONEFILE_PARENT" not in env


async def test_cloud_state_reports_pending_with_server_names(
    tmp_path: Path, frozen: dict[str, Any]
) -> None:
    app = FakeApp(tmp_path, busy=["srv_1a2b"])

    async def get(sid: str) -> Any:
        return SimpleNamespace(name="Survival") if sid == "srv_1a2b" else None

    app.servers.get = get
    updater = AutoUpdater(app)
    await updater.run_once()
    cloud = updater.cloud_state()
    assert cloud["state"] == "pending" and cloud["waiting_for"] == ["Survival"]
    assert cloud["available_version"] == "9.9.9" and cloud["last_error"] is None
    assert cloud["checked_at"] and cloud["checked_at"].endswith("+00:00")
    assert updater.status()["message"] == "update pending: waiting for srv_1a2b to stop"

    app.busy = []
    await updater.run_once()
    assert updater.cloud_state()["state"] == "restarting"
    assert updater.cloud_state()["waiting_for"] == []


async def test_cloud_state_reports_failures(
    tmp_path: Path, frozen: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(updates, "swap_binary", lambda *a: {"ok": False, "error": "bad binary"})
    updater = AutoUpdater(FakeApp(tmp_path))
    await updater.run_once()
    cloud = updater.cloud_state()
    assert cloud["state"] == "failed" and cloud["last_error"] == "bad binary"
    assert cloud["waiting_for"] == []


async def test_heartbeat_sends_update_state() -> None:
    from cultagent.cloud.client import CultForgeClient
    from cultagent.cloud.control_plane import ControlPlane
    from cultagent.settings import CloudSection

    client = CultForgeClient(CloudSection())
    bodies: list[dict[str, Any]] = []

    async def fake_request(method: str, path: str, **kw: Any) -> dict[str, Any]:
        bodies.append(kw.get("json_body") or {})
        return {}

    client._request = fake_request  # type: ignore[method-assign]
    await client.heartbeat("cagt_x", update={"state": "pending"})
    await client.heartbeat("cagt_x")
    assert bodies[0]["update"] == {"state": "pending"} and "update" not in bodies[1]

    plane = ControlPlane.__new__(ControlPlane)
    plane.app = SimpleNamespace(updater=SimpleNamespace(cloud_state=lambda: {"state": "idle"}))
    assert plane.update_state() == {"state": "idle"}
    plane.app = SimpleNamespace()
    assert plane.update_state() is None
