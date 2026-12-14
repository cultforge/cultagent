"""cf-agent login finishes when the code is approved elsewhere (launcher / web page)."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest

from cultagent.app import CultAgentApp
from cultagent.cloud.client import CloudError
from cultagent.settings import AgentConfig


def _app(tmp_path: Path) -> tuple[CultAgentApp, Any]:
    config = AgentConfig()
    config.agent.data_dir = str(tmp_path / "data")
    app = CultAgentApp(config)
    app.bootstrap_identity()
    identity = app.identity_store.load_identity()
    assert identity is not None
    return app, identity


async def _start(**kwargs: Any) -> dict[str, Any]:
    return {"data": {"device_code": "dev_x", "user_code": "AB12CD34", "expires_in": 60, "interval": 1}}


def _approved() -> dict[str, Any]:
    return {
        "data": {
            "state": "approved",
            "node": {"id": "cfagenode_launcher", "owner_id": "usr_1", "capabilities": []},
            "agent_token": "cagt_launcher",
        }
    }


@pytest.mark.asyncio
async def test_launcher_approval_finishes_login_while_browser_waits(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app, identity = _app(tmp_path)
    capture_cancelled = asyncio.Event()

    async def hanging_capture(**kwargs: Any) -> Any:
        try:
            await asyncio.Event().wait()  # user never signs in in the browser
        except asyncio.CancelledError:
            capture_cancelled.set()
            raise

    polls = {"n": 0}

    async def token(*, device_code: str) -> dict[str, Any]:
        polls["n"] += 1
        return _approved() if polls["n"] >= 2 else {"data": {"state": "pending", "interval": 1}}

    async def approve(*args: Any, **kwargs: Any) -> dict[str, Any]:
        raise AssertionError("agent must not approve itself here")

    monkeypatch.setattr(app.cloud_client, "device_start", _start)
    monkeypatch.setattr(app.cloud_client, "device_token", token)
    monkeypatch.setattr(app.cloud_client, "device_approve", approve)
    monkeypatch.setattr("cultagent.cloud.browser_auth.capture_oauth_session", hanging_capture)

    updated = await asyncio.wait_for(
        app.registration.device_login(identity, open_browser=False), timeout=15
    )
    assert updated.cloud_node_id == "cfagenode_launcher"
    assert app.identity_store.load_credentials().token == "cagt_launcher"
    assert capture_cancelled.is_set()


@pytest.mark.asyncio
async def test_browser_approve_after_launcher_approval_is_not_fatal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app, identity = _app(tmp_path)

    async def capture(**kwargs: Any) -> Any:
        from cultagent.cloud.browser_auth import BrowserAuthResult

        return BrowserAuthResult(token="session.jwt")

    async def approve(*args: Any, **kwargs: Any) -> dict[str, Any]:
        raise CloudError("already used", status_code=400)

    async def token(*, device_code: str) -> dict[str, Any]:
        return _approved()

    monkeypatch.setattr(app.cloud_client, "device_start", _start)
    monkeypatch.setattr(app.cloud_client, "device_token", token)
    monkeypatch.setattr(app.cloud_client, "device_approve", approve)
    monkeypatch.setattr("cultagent.cloud.browser_auth.capture_oauth_session", capture)

    updated = await app.registration.device_login(identity, open_browser=False)
    assert updated.cloud_node_id == "cfagenode_launcher"


@pytest.mark.asyncio
async def test_browser_signin_error_still_fails_login(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app, identity = _app(tmp_path)

    async def capture(**kwargs: Any) -> Any:
        from cultagent.cloud.browser_auth import BrowserAuthError

        raise BrowserAuthError("signup not finished")

    async def token(*, device_code: str) -> dict[str, Any]:
        return {"data": {"state": "pending", "interval": 1}}

    monkeypatch.setattr(app.cloud_client, "device_start", _start)
    monkeypatch.setattr(app.cloud_client, "device_token", token)
    monkeypatch.setattr("cultagent.cloud.browser_auth.capture_oauth_session", capture)

    with pytest.raises(CloudError, match="signup not finished"):
        await app.registration.device_login(identity, open_browser=False)
