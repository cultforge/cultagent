"""CultStore limits reach the server console only when needed and only when well formed."""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from cultagent.automation.cultstore import CultStoreSync
from cultagent.cloud.client import CloudError

KEY = "MCowBQYDK2VwAyEA" + "A" * 43 + "="
GRANT = "WM1.eyJ0IjoxfQ." + "a" * 86


class Rig:
    def __init__(self, root, answer):
        self.sent, self.posts, self.now = [], [], 1000.0
        world = root / "world" / "serverconfig"
        world.mkdir(parents=True)
        self.file = world / "worldmint-cultstore.json"
        self.link()

        async def post(token, body):
            self.posts.append(body)
            if isinstance(answer, Exception):
                raise answer
            return {"status": True, "data": answer}

        async def get(_id):
            return SimpleNamespace(path=str(root))

        async def execute(server_id, command):
            self.sent.append((server_id, command))

        bindings = SimpleNamespace(
            primary_bindings=lambda: [{"guild_server_id": "gs1"}, {"personal_server_id": "p1"}],
            local_id_for_binding=lambda b: "loc",
        )
        app = SimpleNamespace(
            bindings=bindings,
            cloud_client=SimpleNamespace(post_cultstore_grant=post),
            identity_store=SimpleNamespace(load_credentials=lambda: SimpleNamespace(token="t")),
        )
        self.runtimes = {"loc": SimpleNamespace(session=object())}
        servers = SimpleNamespace(get=get, console_execute=execute)
        self.sync = CultStoreSync(app=app, servers=servers, runtimes=self.runtimes, clock=lambda: self.now)

    def link(self, **extra):
        self.file.write_text(json.dumps({"publicKey": "pub", "privateKey": "SECRET", **extra}), encoding="utf-8")


@pytest.mark.asyncio
async def test_sends_changes_once_and_never_the_private_key(tmp_path):
    rig = Rig(tmp_path, {"store_key": KEY, "grant": GRANT})
    await rig.sync.tick()
    assert rig.sent == [("loc", f"worldmint store key {KEY}"), ("loc", f"worldmint store grant {GRANT}")]
    assert rig.posts == [{"guild_server_id": "gs1", "local_server_id": "loc", "public_key": "pub"}]
    await rig.sync.tick()
    assert len(rig.posts) == 1, "waits between checks"
    rig.link(storeKey=KEY, grant=GRANT)
    rig.now += 301
    await rig.sync.tick()
    assert len(rig.posts) == 2 and len(rig.sent) == 2, "nothing changed"


@pytest.mark.asyncio
async def test_strange_answers_never_reach_the_console(tmp_path):
    for i, grant in enumerate((GRANT + "\nop someone", "stop", "", GRANT + " x")):
        root = tmp_path / str(i)
        root.mkdir()
        rig = Rig(root, {"store_key": KEY, "grant": grant})
        await rig.sync.tick()
        assert rig.sent == []


@pytest.mark.asyncio
async def test_waits_for_the_bridge_and_for_worldmint(tmp_path):
    rig = Rig(tmp_path, {"store_key": KEY, "grant": GRANT})
    rig.runtimes["loc"].session = None
    await rig.sync.tick()
    rig.runtimes["loc"].session = object()
    rig.file.unlink()
    rig.now += 301
    await rig.sync.tick()
    assert rig.posts == [] and rig.sent == []


@pytest.mark.asyncio
async def test_an_older_api_is_asked_rarely(tmp_path):
    rig = Rig(tmp_path, CloudError("nope", status_code=404))
    await rig.sync.tick()
    rig.now += 301
    await rig.sync.tick()
    assert len(rig.posts) == 1
