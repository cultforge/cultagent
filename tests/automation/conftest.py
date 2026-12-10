"""Shared fixtures for automation tests (FakeBridge, runtimes, the stone_age example)."""

from __future__ import annotations

import time
import uuid
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
import yaml

from cultagent.automation.config import AutomationSection
from cultagent.automation.rules import repo
from cultagent.automation.runtime import ServerAutomation
from cultagent.automation.testing import FakeBridge

REPO_ROOT = Path(__file__).resolve().parents[2]
STONE_AGE_PATH = REPO_ROOT / "docs" / "automation" / "examples" / "stone_age.yaml"
STONE_TOOLS = (
    "minecraft:stone_pickaxe",
    "minecraft:stone_axe",
    "minecraft:stone_sword",
    "minecraft:stone_shovel",
    "minecraft:stone_hoe",
)
STEVE = "11111111-2222-3333-4444-555555555555"
ALEX = "66666666-7777-8888-9999-aaaaaaaaaaaa"


def stone_age() -> dict[str, Any]:
    return yaml.safe_load(STONE_AGE_PATH.read_text(encoding="utf-8"))


def fast_settings() -> AutomationSection:
    settings = AutomationSection()
    settings.executor.retry_base_s = 0.0
    settings.executor.deferred_retry_s = 0.0
    settings.executor.force_player_save_on_reward = False
    return settings


class Clock:
    """Controllable clock (seconds)."""

    def __init__(self, start: float | None = None) -> None:
        self.now = start if start is not None else time.time()

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


async def make_runtime(
    tmp_path: Path,
    server_id: str = "srv_test",
    *,
    clock: Clock | None = None,
    faults: Any = None,
    settings: AutomationSection | None = None,
) -> ServerAutomation:
    runtime = ServerAutomation(
        server_id,
        tmp_path / "automation" / server_id / "automation.db",
        settings or fast_settings(),
        clock=clock or Clock(),
        faults=faults,
    )
    await runtime.start(run_executor=False)
    return runtime


async def add_rule(runtime: ServerAutomation, definition: dict[str, Any]) -> dict[str, Any]:
    result = await runtime.store.write(
        repo.upsert_rule, definition, author="test", now=runtime.clock()
    )
    await runtime.reload_rules()
    return result


@pytest.fixture
async def runtime(tmp_path: Path) -> AsyncIterator[ServerAutomation]:
    rt = await make_runtime(tmp_path)
    yield rt
    await rt.stop()


@pytest.fixture
def fake() -> FakeBridge:
    return FakeBridge("srv_test", token="cbt_test-" + uuid.uuid4().hex)
