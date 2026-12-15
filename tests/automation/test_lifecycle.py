"""Lifecycle integration (plan §4.8, P0.3–P0.5): pub/sub, launch env, jar, endpoint, removal,
rollback detection and reconcile."""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import sys
from pathlib import Path

import pytest

from cultagent.automation.bridge import jar as bridge_jar
from cultagent.automation.bridge.endpoint import ENV_ENDPOINT_FILE, ENV_SERVER_ID
from cultagent.automation.config import AutomationSection
from cultagent.automation.reconcile import reconcile_markers
from cultagent.automation.service import AutomationService
from cultagent.automation.testing import FakeBridge
from cultagent.content.refresh import prune_unmanaged_content
from cultagent.servers.manager import LifecycleEvent, ServerManager
from cultagent.servers.models import ServerRecord

from .conftest import STEVE, STONE_TOOLS, Clock, add_rule, make_runtime, stone_age


def make_jar_dir(base: Path, payload: bytes = b"PK-fake-jar", version: str = "1.0.0") -> Path:
    base.mkdir(parents=True, exist_ok=True)
    name = f"cultbridge-{version}.jar"
    (base / name).write_bytes(payload)
    (base / "manifest.json").write_text(
        json.dumps(
            {
                "version": version,
                "file": name,
                "sha256": hashlib.sha256(payload).hexdigest(),
                "mc": "1.20.1",
                "forge_range": "[47,)",
            }
        ),
        encoding="utf-8",
    )
    return base


def write_echo_server(path: Path) -> None:
    """A tiny stand-in 'server' that prints the bridge env and exits on stop."""
    (path / "server.jar").write_bytes(b"")
    (path / "eula.txt").write_text("eula=true\n", encoding="utf-8")
    (path / "child.py").write_text(
        "import os, sys\n"
        "print('ENDPOINT=' + os.environ.get('CULTBRIDGE_ENDPOINT_FILE', '-'), flush=True)\n"
        "print('SERVER=' + os.environ.get('CULTBRIDGE_SERVER_ID', '-'), flush=True)\n"
        "for line in sys.stdin:\n"
        "    if line.strip() == 'stop':\n"
        "        break\n",
        encoding="utf-8",
    )


async def _manager_with_child(tmp_path: Path, *, loader: str = "forge") -> ServerManager:
    mgr = ServerManager(tmp_path / "servers")
    mgr.ensure()
    record = await mgr.create(
        "child", minecraft_version="1.20.1", loader=loader, server_id="srv_child"
    )
    write_echo_server(Path(record.path))
    record.execution_command = f'"{sys.executable}" child.py'
    await mgr.update_record(record)
    return mgr


async def _wait_for(predicate, timeout: float = 10.0) -> None:
    loop = asyncio.get_running_loop()
    end = loop.time() + timeout
    while loop.time() < end:
        if predicate():
            return
        await asyncio.sleep(0.05)
    raise AssertionError("timed out")


# --- P0.3 / P0.4 ------------------------------------------------------------------------


async def test_lifecycle_events_and_env_providers(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr("cultagent.servers.process.choose_java", _fake_java)
    mgr = await _manager_with_child(tmp_path)
    events: list[LifecycleEvent] = []
    unsubscribe = mgr.subscribe(events.append)

    async def provider(record: ServerRecord) -> dict[str, str]:
        return {"CULTBRIDGE_ENDPOINT_FILE": "/x/endpoint.json", "CULTBRIDGE_SERVER_ID": record.server_id}

    mgr.launch_env_providers.append(provider)
    await mgr.start("srv_child")
    console = mgr._processes["srv_child"].console
    await _wait_for(lambda: "SERVER=srv_child" in "".join(_lines(console)))
    assert "ENDPOINT=/x/endpoint.json" in "".join(_lines(console))
    await mgr.stop("srv_child")
    await _wait_for(lambda: any(e.kind == "exited" for e in events))
    kinds = [e.kind for e in events]
    assert kinds[0] == "started"
    exited = next(e for e in events if e.kind == "exited")
    assert exited.data["reason"] == "intentional"
    unsubscribe()
    await mgr.remove("srv_child", delete_files=False)
    assert "removed" not in [e.kind for e in events[len(kinds):]]  # unsubscribed


async def test_no_providers_means_inherited_env(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr("cultagent.servers.process.choose_java", _fake_java)
    monkeypatch.delenv("CULTBRIDGE_ENDPOINT_FILE", raising=False)
    mgr = await _manager_with_child(tmp_path)
    await mgr.start("srv_child")
    console = mgr._processes["srv_child"].console
    await _wait_for(lambda: "ENDPOINT=-" in "".join(_lines(console)))
    await mgr.stop("srv_child")


async def test_crash_exit_reported_and_failing_provider_ignored(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr("cultagent.servers.process.choose_java", _fake_java)
    mgr = await _manager_with_child(tmp_path)
    record = await mgr.get("srv_child")
    (Path(record.path) / "child.py").write_text(
        "import time\nprint('up', flush=True)\ntime.sleep(0.5)\nraise SystemExit(3)\n",
        encoding="utf-8",
    )
    events: list[LifecycleEvent] = []

    async def async_subscriber(event: LifecycleEvent) -> None:
        events.append(event)

    async def broken(_record):
        raise RuntimeError("provider bug")

    mgr.subscribe(async_subscriber)
    mgr.launch_env_providers.append(broken)
    await mgr.start("srv_child")
    await _wait_for(lambda: any(e.kind == "exited" for e in events))
    exited = next(e for e in events if e.kind == "exited")
    assert exited.data == {"reason": "crash", "exit_code": 3}
    status = await mgr.status("srv_child")
    assert status.state.value == "crashed"  # crash-watch input unchanged


def _lines(console) -> list[str]:
    return [str(line.get("text", "")) for line in console.read(limit=100)["lines"]]


def _fake_java(*_a, **_k):
    from cultagent.servers.java import JavaRuntime

    return JavaRuntime(path=sys.executable, version="17.0.12"), "auto"


# --- P0.5 keep set ----------------------------------------------------------------------


def test_prune_keeps_bridge_jar(tmp_path: Path) -> None:
    mods = tmp_path / "mods"
    mods.mkdir()
    (mods / "cultbridge-1.0.0.jar").write_bytes(b"x")
    (mods / "random-mod.jar").write_bytes(b"y")
    removed = prune_unmanaged_content(tmp_path, keep=set())
    assert [r["path"] for r in removed] == ["mods/random-mod.jar"]
    assert (mods / "cultbridge-1.0.0.jar").exists()


# --- jar install / verify ---------------------------------------------------------------


def test_jar_install_verify_replace(tmp_path: Path) -> None:
    assets = make_jar_dir(tmp_path / "assets")
    server = tmp_path / "server"
    (server / "mods").mkdir(parents=True)
    (server / "mods" / "cultbridge-0.9.0.jar").write_bytes(b"old")
    first = bridge_jar.install_bridge_jar(server, directory=assets)
    assert first["changed"] and first["removed"] == ["cultbridge-0.9.0.jar"]
    again = bridge_jar.install_bridge_jar(server, directory=assets)
    assert not again["changed"]
    (server / "mods" / "cultbridge-1.0.0.jar").write_bytes(b"tampered")
    repaired = bridge_jar.install_bridge_jar(server, directory=assets)
    assert repaired["changed"]
    assert (server / "mods" / "cultbridge-1.0.0.jar").read_bytes() == b"PK-fake-jar"


def test_corrupt_bundled_jar_refused(tmp_path: Path) -> None:
    assets = make_jar_dir(tmp_path / "assets")
    (assets / "cultbridge-1.0.0.jar").write_bytes(b"evil")
    with pytest.raises(bridge_jar.BridgeJarError) as exc:
        bridge_jar.install_bridge_jar(tmp_path / "server", directory=assets)
    assert exc.value.code == "bridge_jar_corrupt"


def test_bundled_manifest_matches_jar_when_present() -> None:
    """The real bundled jar (built by forge/cultbridge) must match manifest.json."""
    try:
        jar, manifest = bridge_jar.bundled_jar()
    except bridge_jar.BridgeJarError as exc:
        pytest.skip(f"bundled jar not available: {exc.code}")
    assert jar.name == manifest.file
    assert bridge_jar.sha256_file(jar) == manifest.sha256


# --- AutomationService start path --------------------------------------------------------


async def _service(tmp_path: Path, mgr: ServerManager) -> AutomationService:
    svc = AutomationService(
        AutomationSection(),
        tmp_path / "data",
        servers=mgr,
        jar_dir=make_jar_dir(tmp_path / "assets"),
    )
    await svc.start()
    return svc


async def test_launch_env_installs_jar_and_writes_endpoint(tmp_path: Path) -> None:
    mgr = ServerManager(tmp_path / "servers")
    mgr.ensure()
    record = await mgr.create("f", minecraft_version="1.20.1", loader="forge", server_id="srv_f")
    record.metadata = {"automation": {"enabled": True}}
    await mgr.update_record(record)
    svc = await _service(tmp_path, mgr)
    env = await svc.launch_env(record)
    assert env is not None and env[ENV_SERVER_ID] == "srv_f"
    endpoint = Path(env[ENV_ENDPOINT_FILE])
    data = json.loads(endpoint.read_text(encoding="utf-8"))
    assert data["port"] == svc.listener.port and data["token"].startswith("cbt_")
    assert data["token"] not in json.dumps(env)  # env carries only the path
    assert tmp_path / "data" in endpoint.parents  # outside the server directory
    if os.name != "nt":
        assert (endpoint.stat().st_mode & 0o777) == 0o600
    assert (Path(record.path) / "mods" / "cultbridge-1.0.0.jar").exists()
    token1 = data["token"]
    env2 = await svc.launch_env(record)
    assert json.loads(Path(env2[ENV_ENDPOINT_FILE]).read_text())["token"] != token1  # rotated
    await svc.stop()


async def test_ineligible_server_gets_no_env_and_jar_removed(tmp_path: Path) -> None:
    mgr = ServerManager(tmp_path / "servers")
    mgr.ensure()
    record = await mgr.create("p", minecraft_version="1.21.1", loader="paper", server_id="srv_p")
    (Path(record.path) / "mods").mkdir()
    (Path(record.path) / "mods" / "cultbridge-1.0.0.jar").write_bytes(b"x")
    svc = await _service(tmp_path, mgr)
    assert await svc.launch_env(record) is None
    assert not (Path(record.path) / "mods" / "cultbridge-1.0.0.jar").exists()
    status = await svc.status("srv_p")
    assert status["eligible"] is False and "unsupported" in status["eligibility"]
    await svc.stop()


async def test_remove_archives_db_and_delete_removes_it(tmp_path: Path) -> None:
    mgr = ServerManager(tmp_path / "servers")
    mgr.ensure()
    for sid in ("srv_x", "srv_y"):
        rec = await mgr.create(sid, minecraft_version="1.20.1", loader="forge", server_id=sid)
        rec.metadata = {"automation": {"enabled": True}}
        await mgr.update_record(rec)
    svc = await _service(tmp_path, mgr)
    assert set(svc.runtimes) == {"srv_x", "srv_y"}
    await mgr.remove("srv_x", delete_files=False)
    await _wait_for(lambda: "srv_x" not in svc.runtimes)
    await _wait_for(lambda: (tmp_path / "data" / "automation" / "_archive").exists())
    archived = list((tmp_path / "data" / "automation" / "_archive").iterdir())
    assert archived and archived[0].name.startswith("srv_x-")
    await mgr.remove("srv_y", delete_files=True)
    await _wait_for(lambda: not (tmp_path / "data" / "automation" / "srv_y").exists())
    await svc.stop()


# --- rollback + reconcile -----------------------------------------------------------------


async def test_rollback_detected_and_reconcile_redispatches(tmp_path: Path) -> None:
    audits: list[dict] = []

    async def audit(**kwargs):
        audits.append(kwargs)

    runtime = await make_runtime(tmp_path)
    runtime.audit = audit
    await add_rule(runtime, stone_age())
    fake = FakeBridge("srv_test", "t", force_save=True)
    await fake.attach_inprocess(runtime)
    fake.join(STEVE)
    fake.pickup(STEVE, "minecraft:cobblestone", 30)
    await fake.settle()
    assert fake.players[STEVE].disk_inv["minecraft:stone_pickaxe"] == 1
    # Restore a backup from before the reward: player file and world time roll back.
    from collections import Counter

    p = fake.players[STEVE]
    p.inv, p.disk_inv = Counter(), Counter()
    p.markers, p.disk_markers = {}, {}
    fake.game_time = fake.disk_game_time = 10
    fake.boot_id = "00000000-0000-4000-8000-000000000001"
    await runtime.detach(fake._session, "restart")
    fake._drop_session()
    await fake.attach_inprocess(runtime)
    assert runtime.rollback is not None and runtime.state_reason == "world_rollback_detected"
    assert any(a["operation"] == "automation.world_rollback" for a in audits)
    await fake.settle()
    assert p.inv["minecraft:stone_pickaxe"] == 0  # no automatic re-issue

    async def reconcile() -> dict:
        task = asyncio.create_task(reconcile_markers(runtime))
        while not task.done():  # the fake answers queries when its inbox is flushed
            await asyncio.sleep(0.01)
            await fake.flush()
        return task.result()

    result = await reconcile()
    assert len(result["redispatched"]) == 1
    await fake.settle()
    assert all(p.disk_inv[t] == 1 for t in STONE_TOOLS)
    # Running it again finds every marker present: nothing re-dispatched.
    again = await reconcile()
    assert again["redispatched"] == []
    await runtime.stop()


async def test_reconcile_ignores_rewards_older_than_the_mod_marker_horizon(tmp_path: Path) -> None:
    """CultBridge prunes markers after 30 days: an old missing marker is not a rollback."""
    clock = Clock()
    runtime = await make_runtime(tmp_path, clock=clock)
    await add_rule(runtime, stone_age())
    fake = FakeBridge("srv_test", "t", force_save=True)
    await fake.attach_inprocess(runtime)
    fake.join(STEVE)
    fake.pickup(STEVE, "minecraft:cobblestone", 30)
    await fake.settle()
    p = fake.players[STEVE]
    assert p.inv["minecraft:stone_pickaxe"] == 1
    clock.advance(31 * 86400)
    p.markers, p.disk_markers = {}, {}  # the mod pruned them
    result = await fake.drive(reconcile_markers(runtime))
    assert result["redispatched"] == []
    await fake.settle()
    assert p.inv["minecraft:stone_pickaxe"] == 1
    await runtime.stop()
