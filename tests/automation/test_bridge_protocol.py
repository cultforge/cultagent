"""Bridge listener over real WebSockets: handshake, auth, limits, hostile frames, no secrets."""

from __future__ import annotations

import asyncio
import json
import logging
import os
from pathlib import Path

import pytest
from websockets.asyncio.client import connect
from websockets.exceptions import ConnectionClosed, InvalidStatus

from cultagent.automation.bridge.listener import BridgeListener, peer_owned_by_pid
from cultagent.automation.config import BridgeSettings
from cultagent.automation.testing import FakeBridge

from .conftest import STEVE, STONE_TOOLS, add_rule, make_runtime, stone_age

TOKEN = "cbt_" + "s3cr3t" * 7


class Harness:
    def __init__(self, tmp_path: Path, settings: BridgeSettings | None = None) -> None:
        self.tmp_path = tmp_path
        self.runtimes: dict = {}
        self.tokens: dict = {}
        self.pids: dict = {}
        self.audits: list = []

        async def audit(**kwargs):
            self.audits.append(kwargs)

        self.listener = BridgeListener(
            settings or BridgeSettings(handshake_timeout_s=0.5),
            resolve_runtime=self.runtimes.get,
            token_for=self.tokens.get,
            pid_for=self.pids.get,
            audit=audit,
        )

    async def __aenter__(self) -> Harness:  # noqa: PYI034
        await self.listener.start()
        return self

    async def __aexit__(self, *exc) -> None:
        await self.listener.stop()
        for rt in self.runtimes.values():
            await rt.stop()

    @property
    def url(self) -> str:
        return f"ws://127.0.0.1:{self.listener.port}/bridge/v1"

    async def add_server(self, server_id: str, token: str = TOKEN):
        rt = await make_runtime(self.tmp_path, server_id)
        await rt.start()  # executor loop running (real-time path)
        self.runtimes[server_id] = rt
        self.tokens[server_id] = token
        return rt


async def _recv_reject(ws) -> str:
    frame = json.loads(await asyncio.wait_for(ws.recv(), 2))
    assert frame["t"] == "reject"
    return frame["reason"]


async def _wait(predicate, timeout: float = 5.0) -> None:
    loop = asyncio.get_running_loop()
    end = loop.time() + timeout
    while loop.time() < end:
        if await predicate():
            return
        await asyncio.sleep(0.02)
    raise AssertionError("condition not met in time")


async def test_end_to_end_cobblestone_over_websocket(tmp_path: Path) -> None:
    async with Harness(tmp_path) as h:
        rt = await h.add_server("srv_a")
        await add_rule(rt, stone_age())
        fake = FakeBridge("srv_a", TOKEN)
        await fake.connect_ws(h.url)
        await _wait(lambda: _true(fake.connected))
        fake.join(STEVE)
        for _ in range(3):
            fake.pickup(STEVE, "minecraft:cobblestone", 10)
        await fake.send_events_ws()

        async def rewarded() -> bool:
            return fake.players[STEVE].inv["minecraft:stone_hoe"] == 1

        await _wait(rewarded)
        fake.save(STEVE)
        await fake.send_events_ws()

        async def completed() -> bool:
            rows = await rt.store.read(
                lambda c: [r[0] for r in c.execute("SELECT state FROM execution")]
            )
            return rows == ["COMPLETED"]

        await _wait(completed)
        assert all(fake.players[STEVE].disk_inv[t] == 1 for t in STONE_TOOLS)
        assert fake.outbox == []  # everything acknowledged
        await fake.close_ws()


async def _true(value):
    return bool(value)


async def test_bad_token_rejected_and_audited(tmp_path: Path, caplog) -> None:
    caplog.set_level(logging.DEBUG)
    async with Harness(tmp_path) as h:
        await h.add_server("srv_a")
        fake = FakeBridge("srv_a", "cbt_wrong")
        async with connect(h.url) as ws:
            await ws.send(json.dumps(fake.hello()))
            assert await _recv_reject(ws) == "bad_token"
        assert h.audits and h.audits[0]["failure_reason"] == "bad_token"
        assert TOKEN not in caplog.text and "cbt_wrong" not in caplog.text


async def test_token_for_server_a_rejected_for_server_b(tmp_path: Path) -> None:
    async with Harness(tmp_path) as h:
        await h.add_server("srv_a", TOKEN)
        await h.add_server("srv_b", "cbt_other")
        fake = FakeBridge("srv_b", TOKEN)  # A's token, B's id
        async with connect(h.url) as ws:
            await ws.send(json.dumps(fake.hello()))
            assert await _recv_reject(ws) == "bad_token"


async def test_unknown_server_and_proto(tmp_path: Path) -> None:
    async with Harness(tmp_path) as h:
        fake = FakeBridge("srv_nope", TOKEN)
        async with connect(h.url) as ws:
            await ws.send(json.dumps(fake.hello()))
            assert await _recv_reject(ws) == "server_mismatch"
        await h.add_server("srv_a")
        hello = FakeBridge("srv_a", TOKEN).hello()
        hello["proto"] = 99
        async with connect(h.url) as ws:
            await ws.send(json.dumps(hello))
            assert await _recv_reject(ws) == "proto_unsupported"


async def test_handshake_timeout(tmp_path: Path) -> None:
    async with Harness(tmp_path) as h, connect(h.url) as ws:
        assert await _recv_reject(ws) == "handshake_timeout"


async def test_malformed_and_unknown_fields(tmp_path: Path) -> None:
    async with Harness(tmp_path) as h:
        await h.add_server("srv_a")
        async with connect(h.url) as ws:
            await ws.send("{not json")
            assert (await _recv_reject(ws)).startswith("bad_frame:malformed_json")
        hello = FakeBridge("srv_a", TOKEN).hello()
        hello["extra"] = "x"
        async with connect(h.url) as ws:
            await ws.send(json.dumps(hello))
            reason = await _recv_reject(ws)
            assert reason.startswith("bad_frame:invalid_hello")
            assert TOKEN not in reason


async def test_duplicate_session_and_replacement(tmp_path: Path) -> None:
    async with Harness(tmp_path) as h:
        rt = await h.add_server("srv_a")
        first = FakeBridge("srv_a", TOKEN)
        await first.connect_ws(h.url)
        await _wait(lambda: _true(first.connected))
        same_boot = first.hello()
        async with connect(h.url) as ws:
            await ws.send(json.dumps(same_boot))
            assert await _recv_reject(ws) == "duplicate_session"
        # A new boot replaces the old session.
        second = FakeBridge("srv_a", TOKEN)
        second.stream_id = first.stream_id
        await second.connect_ws(h.url)
        await _wait(lambda: _true(second.connected))
        await _wait(lambda: _true(not first.connected))
        assert rt.hello.boot_id == second.boot_id
        await second.close_ws()
        await first.close_ws()


async def test_origin_header_and_wrong_path_refused(tmp_path: Path) -> None:
    async with Harness(tmp_path) as h:
        with pytest.raises(InvalidStatus) as exc:
            async with connect(h.url, additional_headers={"Origin": "http://evil.example"}):
                pass
        assert exc.value.response.status_code == 403
        with pytest.raises(InvalidStatus) as exc:
            async with connect(h.url.replace("/bridge/v1", "/other")):
                pass
        assert exc.value.response.status_code == 404


async def test_oversize_frame_closes_socket(tmp_path: Path) -> None:
    async with Harness(tmp_path, BridgeSettings(max_frame_bytes=4096)) as h:
        await h.add_server("srv_a")
        fake = FakeBridge("srv_a", TOKEN)
        async with connect(h.url, max_size=None) as ws:
            await ws.send(json.dumps(fake.hello()))
            welcome = json.loads(await ws.recv())
            assert welcome["t"] == "welcome"
            await ws.send("x" * 10000)
            with pytest.raises(ConnectionClosed) as exc:
                for _ in range(5):
                    await asyncio.wait_for(ws.recv(), 2)
            assert exc.value.rcvd is not None and exc.value.rcvd.code == 1009


async def test_rate_limit_closes_socket(tmp_path: Path) -> None:
    async with Harness(tmp_path, BridgeSettings(max_frames_per_s=5)) as h:
        await h.add_server("srv_a")
        fake = FakeBridge("srv_a", TOKEN)
        async with connect(h.url) as ws:
            await ws.send(json.dumps(fake.hello()))
            await ws.recv()  # welcome
            with pytest.raises(ConnectionClosed) as exc:
                for _ in range(40):  # fits the 64-frame inbound queue: the close code arrives
                    await ws.send('{"t":"ping"}')
                for _ in range(80):
                    await asyncio.wait_for(ws.recv(), 2)
            assert exc.value.rcvd is not None and exc.value.rcvd.code == 1008
            assert exc.value.rcvd.reason == "rate_limited"
        assert h.listener.stats["closed_policy"] >= 1


async def test_pid_mismatch_rejected(tmp_path: Path) -> None:
    async with Harness(tmp_path) as h:
        await h.add_server("srv_a")
        # The managed server's PID is an unrelated process: our client socket is not its.
        import sys

        other = await asyncio.create_subprocess_exec(
            sys.executable, "-c", "import time; time.sleep(5)"
        )
        h.pids["srv_a"] = other.pid
        fake = FakeBridge("srv_a", TOKEN)
        try:
            async with connect(h.url) as ws:
                await ws.send(json.dumps(fake.hello()))
                reason = await _recv_reject(ws)
        finally:
            other.kill()
            await other.wait()
        if reason != "pid_mismatch":  # pragma: no cover - psutil could not inspect
            pytest.skip(f"psutil could not verify peer ownership here ({reason})")


async def test_pid_check_accepts_own_socket(tmp_path: Path) -> None:
    async with Harness(tmp_path) as h:
        await h.add_server("srv_a")
        h.pids["srv_a"] = os.getpid()  # the client socket belongs to this process
        fake = FakeBridge("srv_a", TOKEN)
        await fake.connect_ws(h.url)
        await _wait(lambda: _true(fake.connected or fake.rejected))
        assert fake.connected, fake.rejected
        await fake.close_ws()


def test_peer_owned_by_pid_unknown_process() -> None:
    assert peer_owned_by_pid(2**30, 1, 2) in (None, False)


async def test_peer_owned_by_descendant_of_managed_pid() -> None:
    """The managed PID may be a wrapper (cmd /c run.bat, venv launcher): descendants count."""
    import sys

    peers: list = []

    async def on_conn(reader, writer) -> None:
        peers.append(writer.get_extra_info("peername"))
        await reader.read()
        writer.close()

    server = await asyncio.start_server(on_conn, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    inner = f"import socket,time;s=socket.create_connection(('127.0.0.1',{port}));time.sleep(3)"
    outer = f"import subprocess,sys;subprocess.run([sys.executable,'-c',{inner!r}])"
    child = await asyncio.create_subprocess_exec(sys.executable, "-c", outer)
    try:
        loop = asyncio.get_running_loop()
        end = loop.time() + 10
        while not peers and loop.time() < end:
            await asyncio.sleep(0.02)
        assert peers
        owned = await asyncio.to_thread(peer_owned_by_pid, child.pid, peers[0][1], port)
        if owned is None:  # pragma: no cover
            pytest.skip("psutil cannot inspect sockets here")
        assert owned is True
    finally:
        await child.wait()
        server.close()
