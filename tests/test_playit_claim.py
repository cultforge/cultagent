"""playit claim flow against a stubbed playit HTTP API (/claim/setup, /claim/exchange)."""

from __future__ import annotations

import asyncio
import json
import re
import time
from pathlib import Path
from typing import Any

import httpx
import pytest

from cultagent.network import NetworkManager
from cultagent.network.playit import PlayitAgent
from cultagent.settings import NetworkSection

SECRET = "ab" * 32


class FakePlayit:
    """Scripted playit API. ``setup``/``exchange`` are queues; the last entry repeats.

    Entries are a setup state string / secret string, ``("fail", Code)`` or ``"offline"``.
    """

    def __init__(self, setup: list[Any], exchange: list[Any] | None = None) -> None:
        self.setup = list(setup)
        self.exchange = list(exchange or [SECRET])
        self.calls: list[tuple[str, dict[str, Any], dict[str, str]]] = []

    @staticmethod
    def _next(queue: list[Any]) -> Any:
        return queue.pop(0) if len(queue) > 1 else queue[0]

    def __call__(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content or b"{}")
        self.calls.append((request.url.path, body, dict(request.headers)))
        queue = {"/claim/setup": self.setup, "/claim/exchange": self.exchange}.get(request.url.path)
        if queue is None:
            return httpx.Response(404, json={"status": "error", "data": {"type": "path-not-found"}})
        item = self._next(queue)
        if item == "offline":
            raise httpx.ConnectError("no route to host", request=request)
        if isinstance(item, tuple):
            return httpx.Response(400, json={"status": "fail", "data": item[1]})
        if request.url.path == "/claim/exchange":
            return httpx.Response(200, json={"status": "success", "data": {"secret_key": item}})
        return httpx.Response(200, json={"status": "success", "data": item})

    def paths(self) -> list[str]:
        return [c[0] for c in self.calls]


def make_agent(tmp_path: Path, fake: FakePlayit) -> PlayitAgent:
    agent = PlayitAgent(tmp_path / "playit")
    agent.http_transport = httpx.MockTransport(fake)
    agent.claim_poll_s = 0.01
    return agent


async def run_background(agent: PlayitAgent, **kwargs: Any) -> dict[str, Any]:
    status = await agent.claim_begin(background=True, **kwargs)
    assert status["active"] is True
    assert agent._claim_task is not None  # noqa: SLF001
    return await asyncio.wait_for(agent._claim_task, 5)  # noqa: SLF001


@pytest.mark.asyncio
async def test_claim_full_flow_stores_secret(tmp_path: Path) -> None:
    fake = FakePlayit(
        ["WaitingForUserVisit", "WaitingForUser", "UserAccepted"],
        [("fail", "NotAccepted"), SECRET],
    )
    agent = make_agent(tmp_path, fake)
    first = await agent.claim_begin(background=True)
    assert re.fullmatch(r"[0-9a-f]{10}", first["code"])
    assert first["url"] == f"https://playit.gg/claim/{first['code']}"
    assert first["state"] == "waiting_visit"
    assert first["seconds_left"] > 500
    final = await asyncio.wait_for(agent._claim_task, 5)  # noqa: SLF001
    assert final["state"] == "claimed" and final["active"] is False
    assert agent.read_secret() == SECRET
    assert agent.secret_path.read_text(encoding="utf-8") == f'secret_key = "{SECRET}"\n'
    # Same wire format as playit-cli: no auth header, self-managed agent, version text.
    path, body, headers = fake.calls[0]
    assert path == "/claim/setup"
    assert body == {"code": first["code"], "agent_type": "self-managed", "version": body["version"]}
    assert body["version"].startswith("CultAgent ")
    assert "authorization" not in {k.lower() for k in headers}
    assert fake.paths().count("/claim/exchange") == 2
    assert agent.load_state()["claim_code"] == first["code"]


@pytest.mark.asyncio
async def test_claim_rejected(tmp_path: Path) -> None:
    agent = make_agent(tmp_path, FakePlayit(["WaitingForUser", "UserRejected"]))
    final = await run_background(agent)
    assert final["state"] == "rejected" and "rejected" in final["message"]
    assert not agent.has_secret()


@pytest.mark.asyncio
async def test_claim_code_expired(tmp_path: Path) -> None:
    agent = make_agent(tmp_path, FakePlayit(["WaitingForUserVisit", ("fail", "CodeExpired")]))
    final = await run_background(agent)
    assert final["state"] == "expired" and final["error"] == "CodeExpired"
    assert "expired" in final["message"]


@pytest.mark.asyncio
async def test_claim_code_already_used_at_exchange(tmp_path: Path) -> None:
    agent = make_agent(tmp_path, FakePlayit(["UserAccepted"], [("fail", "CodeNotFound")]))
    with pytest.raises(RuntimeError, match="already used or it expired"):
        await agent.claim_begin(background=True)
    assert agent.claim_status()["state"] == "expired"


@pytest.mark.asyncio
async def test_claim_timeout(tmp_path: Path) -> None:
    agent = make_agent(tmp_path, FakePlayit(["WaitingForUser"]))
    await agent.claim_begin(background=True)
    agent._claim["expires_at"] = time.time() + 0.05  # noqa: SLF001
    final = await asyncio.wait_for(agent._claim_task, 5)  # noqa: SLF001
    assert final["state"] == "timeout" and "Timed out waiting for approval" in final["message"]


@pytest.mark.asyncio
async def test_claim_refused_when_already_claimed(tmp_path: Path) -> None:
    fake = FakePlayit(["UserAccepted"], ["cd" * 32])
    agent = make_agent(tmp_path, fake)
    agent.write_secret(SECRET)
    with pytest.raises(RuntimeError, match="already has a playit secret"):
        await agent.claim_begin(background=True)
    assert fake.calls == []  # nothing sent to playit
    assert agent.read_secret() == SECRET
    # Explicit replace swaps it.
    status = await agent.claim_begin(replace=True)
    assert status["state"] == "claimed" and agent.read_secret() == "cd" * 32


@pytest.mark.asyncio
async def test_claim_offline_at_start(tmp_path: Path) -> None:
    agent = make_agent(tmp_path, FakePlayit(["offline"]))
    with pytest.raises(RuntimeError, match="Can't reach playit.gg"):
        await agent.claim_begin(background=True)
    status = agent.claim_status()
    assert status["state"] == "offline" and status["active"] is False
    assert agent._claim_task is None  # noqa: SLF001


@pytest.mark.asyncio
async def test_claim_survives_brief_outage(tmp_path: Path) -> None:
    fake = FakePlayit(["WaitingForUser", "offline", "offline", "UserAccepted"])
    agent = make_agent(tmp_path, fake)
    await agent.claim_begin(background=True)
    final = await asyncio.wait_for(agent._claim_task, 5)  # noqa: SLF001
    assert final["state"] == "claimed" and final["offline"] is False


@pytest.mark.asyncio
async def test_claim_offline_until_deadline(tmp_path: Path) -> None:
    agent = make_agent(tmp_path, FakePlayit(["WaitingForUser", "offline"]))
    await agent.claim_begin(background=True)
    agent._claim["expires_at"] = time.time() + 0.1  # noqa: SLF001
    final = await asyncio.wait_for(agent._claim_task, 5)  # noqa: SLF001
    assert final["state"] == "timeout" and "unreachable" in final["message"]


@pytest.mark.asyncio
async def test_claim_rate_limited_keeps_polling(tmp_path: Path) -> None:
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        if request.url.path == "/claim/exchange":
            return httpx.Response(200, json={"status": "success", "data": {"secret_key": SECRET}})
        if calls["n"] == 2:
            return httpx.Response(429, text="slow down")
        state = "WaitingForUser" if calls["n"] < 3 else "UserAccepted"
        return httpx.Response(200, json={"status": "success", "data": state})

    agent = PlayitAgent(tmp_path / "playit")
    agent.http_transport = httpx.MockTransport(handler)
    agent.claim_poll_s = 0.01
    final = await run_background(agent)
    assert final["state"] == "claimed"


@pytest.mark.asyncio
async def test_cancel_and_pasted_secret_stop_the_claim(tmp_path: Path) -> None:
    manager = NetworkManager(NetworkSection(), data_dir=tmp_path / "playit")
    manager.playit.http_transport = httpx.MockTransport(FakePlayit(["WaitingForUser"]))
    manager.playit.claim_poll_s = 0.01
    started = await manager.start_playit_claim()
    assert started["state"] == "waiting_approval"
    await manager.set_secret(SECRET)
    status = manager.playit_claim_status()
    assert status["state"] == "cancelled" and "pasted" in status["message"]
    assert manager.playit.read_secret() == SECRET

    await manager.start_playit_claim(replace=True)
    cancelled = await manager.cancel_playit_claim()
    assert cancelled["state"] == "cancelled" and cancelled["active"] is False


@pytest.mark.asyncio
async def test_cli_setup_then_wait(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """`cf-agent playit-setup` path: register the code, then poll in the foreground."""
    fake = FakePlayit(["WaitingForUserVisit", "WaitingForUser", "UserAccepted"])
    agent = make_agent(tmp_path, fake)
    monkeypatch.setattr("cultagent.network.playit.platform_asset_name", lambda: None)
    monkeypatch.setattr(agent, "binary_path", lambda: tmp_path / "playit.exe")
    opened: list[str] = []
    monkeypatch.setattr("webbrowser.open", lambda url, new=2: opened.append(url) or True)
    setup = await agent.setup(open_browser=True, wait_exchange=False)
    assert setup["ok"] is True and setup["claim_code"]
    assert opened == [setup["claim_url"]]
    assert agent._claim_task is None  # noqa: SLF001 — CLI polls in the foreground
    done = await agent.wait_claim(setup["claim_code"], timeout=5)
    assert done["claim_exchanged"] is True and agent.read_secret() == SECRET


@pytest.mark.asyncio
async def test_cli_wait_reports_rejection(tmp_path: Path) -> None:
    agent = make_agent(tmp_path, FakePlayit(["UserRejected"]))
    with pytest.raises(RuntimeError, match="rejected"):
        await agent.wait_claim("0123456789", timeout=5)


def test_panel_api_claim_flow(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Panel path: POST playit.claim.start, poll playit.claim.status until claimed."""
    from starlette.testclient import TestClient

    from cultagent.app import create_app
    from cultagent.web.app import create_web_app

    monkeypatch.setenv("CULTAGENT_DATA_DIR", str(tmp_path / "data"))
    agent = create_app()
    agent.bootstrap_identity()
    fake = FakePlayit(["WaitingForUserVisit", "WaitingForUser", "UserAccepted"])
    agent.network.playit.http_transport = httpx.MockTransport(fake)
    agent.network.playit.claim_poll_s = 0.01
    base = "http://127.0.0.1:8720"
    with TestClient(create_web_app(agent), base_url=base) as client:
        def command(name: str, **params: Any) -> dict[str, Any]:
            res = client.post("/v1/command", json={"command": name, "params": params}, headers={"Origin": base})
            return res.json()

        started = command("playit.claim.start")
        assert started["ok"] is True and started["data"]["state"] == "waiting_visit"
        code = started["data"]["code"]
        deadline = time.time() + 5
        status: dict[str, Any] = {}
        while time.time() < deadline:
            status = command("playit.claim.status")["data"]
            if not status["active"]:
                break
            time.sleep(0.02)
        assert status["state"] == "claimed" and status["code"] == code
        net = client.get("/v1/network").json()["network"]
        # Direct is the default provider; playit state then sits under "playit".
        details = (net.get("playit") or net)["details"]
        assert details["has_secret"] is True and details["claim"]["state"] == "claimed"
        again = command("playit.claim.start")
        assert again["ok"] is False and "already has a playit secret" in again["error"]
