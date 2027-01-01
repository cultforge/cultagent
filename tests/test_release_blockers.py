"""Release blockers: explicit EULA acceptance and backups of running servers."""

from __future__ import annotations

import asyncio
import sys
import zipfile
from pathlib import Path
from typing import Any

import pytest

import cultagent.files as files_mod
from cultagent.app import CultAgentApp
from cultagent.commands import CommandContext
from cultagent.commands.handlers import server_backup_create
from cultagent.files import BackupManager
from cultagent.servers.eula import EULA_URL, is_eula_accepted
from cultagent.settings import AgentConfig


def _app(tmp_path: Path) -> CultAgentApp:
    config = AgentConfig()
    config.agent.data_dir = str(tmp_path / "data")
    app = CultAgentApp(config)
    app.bootstrap_identity()
    return app


async def _server_with_jar(app: CultAgentApp) -> Any:
    record = await app.servers.create("Fresh", minecraft_version="1.21.1", loader="vanilla")
    (Path(record.path) / record.executable).write_bytes(b"fake-jar")
    return record


# --- EULA -----------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_fresh_server_start_reports_eula_required(tmp_path: Path) -> None:
    app = _app(tmp_path)
    record = await _server_with_jar(app)
    # A start that asks to accept implicitly is still refused (no silent acceptance).
    res = await app.dispatch(
        "server.start", resource_id=record.server_id, params={"accept_eula": True}
    )
    assert res["ok"] is False
    assert res["error"].startswith("eula_required:")
    assert res["data"] == {
        "eula_required": True,
        "eula_url": EULA_URL,
        "server_id": record.server_id,
    }
    assert not is_eula_accepted(Path(record.path))


@pytest.mark.asyncio
async def test_eula_accept_needs_explicit_true(tmp_path: Path) -> None:
    app = _app(tmp_path)
    record = await _server_with_jar(app)
    for params in ({}, {"accept": "yes"}, {"accept": 1}):
        res = await app.dispatch(
            "server.eula.accept", resource_id=record.server_id, params=params
        )
        assert res["ok"] is False
    assert not is_eula_accepted(Path(record.path))


@pytest.mark.asyncio
async def test_eula_accept_records_actor_then_starts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = _app(tmp_path)
    record = await _server_with_jar(app)
    started: list[str] = []

    async def fake_proc_start(self: Any, **_kw: Any) -> Any:
        started.append(self.record.server_id)
        return self.status()

    monkeypatch.setattr("cultagent.servers.process.ManagedProcess.start", fake_proc_start)
    res = await app.dispatch(
        "server.eula.accept",
        resource_id=record.server_id,
        actor_id="usr_remote",
        params={"accept": True, "start": True},
    )
    assert res["ok"] is True, res
    assert is_eula_accepted(Path(record.path))
    assert started == [record.server_id]
    stored = (await app.servers.get(record.server_id)).metadata["eula"]
    assert stored["accepted_by"] == "usr_remote"
    assert stored["via"] == "cloud"
    assert stored["accepted_at"]
    state = await app.servers.eula_state(record.server_id)
    assert state["accepted"] is True and state["url"] == EULA_URL


@pytest.mark.asyncio
async def test_create_never_overwrites_accepted_eula(tmp_path: Path) -> None:
    app = _app(tmp_path)
    record = await _server_with_jar(app)
    await app.servers.accept_eula(record.server_id, via="test")
    await app.servers.remove(record.server_id, delete_files=False)
    again = await app.servers.create("Fresh", server_id=record.server_id)
    assert is_eula_accepted(Path(again.path))


# --- Backups --------------------------------------------------------------------------


def _world(tmp_path: Path) -> Path:
    src = tmp_path / "server"
    (src / "world" / "region").mkdir(parents=True)
    (src / "world" / "level.dat").write_bytes(b"level")
    (src / "world" / "region" / "r.0.0.mca").write_bytes(b"x" * 5000)
    (src / "world" / "session.lock").write_bytes(b"\xe2\x98\x83")
    (src / "server.properties").write_text("motd=hi\n", encoding="utf-8")
    return src


def _lock(monkeypatch: pytest.MonkeyPatch, name: str, failures: int) -> list[int]:
    """Simulate a Windows lock: opening ``name`` raises PermissionError ``failures`` times."""
    calls = [0]
    real_open = Path.open

    def fake_open(self: Path, *args: Any, **kwargs: Any) -> Any:
        if self.name == name and calls[0] < failures:
            calls[0] += 1
            raise PermissionError(13, "Permission denied", str(self))
        return real_open(self, *args, **kwargs)

    monkeypatch.setattr(Path, "open", fake_open)
    monkeypatch.setattr(files_mod, "_LOCK_RETRY_DELAY", 0.0)
    return calls


def test_backup_retries_locked_file_and_skips_session_lock(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    src = _world(tmp_path)
    calls = _lock(monkeypatch, "level.dat", failures=2)
    mgr = BackupManager(tmp_path / "backups")
    created = mgr.create_backup(src, "srv_lock")
    assert calls[0] == 2
    assert created["skipped"] == ["world/session.lock"]
    with zipfile.ZipFile(created["path"]) as zf:
        names = set(zf.namelist())
        assert zf.testzip() is None
        assert zf.read("world/level.dat") == b"level"
    assert "world/session.lock" not in names
    assert "world/region/r.0.0.mca" in names


def test_backup_failure_leaves_no_zip(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    src = _world(tmp_path)
    _lock(monkeypatch, "r.0.0.mca", failures=99)
    mgr = BackupManager(tmp_path / "backups")
    with pytest.raises(PermissionError, match="r.0.0.mca is locked"):
        mgr.create_backup(src, "srv_lock")
    assert list((tmp_path / "backups").iterdir()) == []
    assert mgr.list_backups("srv_lock") == []


@pytest.mark.skipif(sys.platform != "win32", reason="Windows only")
def test_backup_with_real_windows_byte_range_lock(tmp_path: Path) -> None:
    import msvcrt

    src = _world(tmp_path)
    # Minecraft holds session.lock with a byte-range lock; reads then fail with errno 13.
    with open(src / "world" / "session.lock", "r+b") as held:
        msvcrt.locking(held.fileno(), msvcrt.LK_NBLCK, 1)
        with pytest.raises(PermissionError):
            (src / "world" / "session.lock").read_bytes()
        created = BackupManager(tmp_path / "backups").create_backup(src, "srv_real")
        held.seek(0)
        msvcrt.locking(held.fileno(), msvcrt.LK_UNLCK, 1)
    assert Path(created["path"]).is_file()


class _FakeServers:
    """Running server whose console answers save-all flush."""

    def __init__(self, record: Any, answer: bool = True) -> None:
        self.record, self.answer, self.sent, self.seq = record, answer, [], 10

    def resolve_local_id(self, sid: str) -> str:
        return sid

    async def get(self, _sid: str) -> Any:
        return self.record

    def is_process_running(self, _sid: str) -> bool:
        return True

    async def console_read(self, _sid: str, limit: int = 1) -> dict[str, Any]:
        return {"seq": self.seq, "lines": []}

    async def console_execute(self, _sid: str, command: str) -> dict[str, Any]:
        self.sent.append(command)
        return {"sent": True}

    async def console_wait(self, _sid: str, *, after_seq: int, timeout: float) -> dict[str, Any]:
        if not self.answer:
            await asyncio.sleep(timeout)
            return {"seq": self.seq, "next_seq": self.seq, "lines": []}
        lines = [{"text": "> save-all flush"}, {"text": "[Server thread/INFO]: Saved the game"}]
        return {"seq": self.seq + 2, "next_seq": self.seq + 2, "lines": lines}


class _Audit:
    async def record(self, **_kw: Any) -> None:
        return None


class _App:
    def __init__(self, servers: _FakeServers, backups: BackupManager) -> None:
        self.servers, self.backups, self.audit = servers, backups, _Audit()


@pytest.mark.asyncio
async def test_backup_of_running_server_flushes_then_resumes_saving(tmp_path: Path) -> None:
    src = _world(tmp_path)

    class Rec:
        path = str(src)

    servers = _FakeServers(Rec())
    app = _App(servers, BackupManager(tmp_path / "backups"))
    ctx = CommandContext(name="server.backup.create", resource_id="srv_run", app=app)
    result = await server_backup_create(ctx)
    assert servers.sent == ["save-off", "save-all flush", "save-on"]
    assert result["flushed"] is True and Path(result["path"]).is_file()


@pytest.mark.asyncio
async def test_backup_aborts_when_flush_unconfirmed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from cultagent.commands import handlers

    src = _world(tmp_path)

    class Rec:
        path = str(src)

    async def quick_flush(servers: Any, sid: str, timeout: float = 120.0) -> None:
        await real_flush(servers, sid, timeout=0.05)

    real_flush = handlers._flush_world
    monkeypatch.setattr(handlers, "_flush_world", quick_flush)
    servers = _FakeServers(Rec(), answer=False)
    app = _App(servers, BackupManager(tmp_path / "backups"))
    ctx = CommandContext(name="server.backup.create", resource_id="srv_run", app=app)
    with pytest.raises(RuntimeError, match="did not confirm"):
        await server_backup_create(ctx)
    assert servers.sent[-1] == "save-on"
    assert list((tmp_path / "backups").iterdir()) == []


def test_cli_version_flag() -> None:
    from typer.testing import CliRunner

    from cultagent import __version__
    from cultagent.cli.main import app

    res = CliRunner().invoke(app, ["--version"])
    assert res.exit_code == 0 and __version__ in res.output


def test_backups_leave_out_the_cultstore_private_key(tmp_path):
    import zipfile

    from cultagent.files import BackupManager

    key = tmp_path / "srv" / "world" / "serverconfig" / "worldmint-cultstore.json"
    key.parent.mkdir(parents=True)
    key.write_text("secret", encoding="utf-8")
    (key.parent / "other.toml").write_text("a = 1", encoding="utf-8")
    manager = BackupManager(tmp_path / "backups")
    made = manager.create_backup(tmp_path / "srv", "s1")
    with zipfile.ZipFile(made["path"]) as zf:
        assert zf.namelist() == ["world/serverconfig/other.toml"]
    manager.restore_backup(Path(made["path"]), tmp_path / "srv", confirm=True)
    assert key.read_text(encoding="utf-8") == "secret"
