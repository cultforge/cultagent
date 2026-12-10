"""Multi-server isolation: separate DBs, tokens, sessions, thresholds."""

from __future__ import annotations

from pathlib import Path

from cultagent.automation.testing import FakeBridge

from .conftest import STEVE, add_rule, make_runtime, stone_age


async def test_two_servers_thresholds_30_and_100(tmp_path: Path) -> None:
    a = await make_runtime(tmp_path, "srv_a")
    b = await make_runtime(tmp_path, "srv_b")
    await add_rule(a, stone_age())
    doc = stone_age()
    doc["when"]["all"][0]["progress"]["gte"] = 100
    await add_rule(b, doc)
    assert a.store.db_path != b.store.db_path
    assert a.store.db_path.parent.name == "srv_a"

    fa = FakeBridge("srv_a", "ta")
    fb = FakeBridge("srv_b", "tb")
    await fa.attach_inprocess(a)
    await fb.attach_inprocess(b)
    for fake in (fa, fb):
        fake.join(STEVE)
        fake.pickup(STEVE, "minecraft:cobblestone", 40)
        await fake.settle()

    def count(conn):
        return conn.execute("SELECT COUNT(*) FROM execution").fetchone()[0]

    assert await a.store.read(count) == 1
    assert await b.store.read(count) == 0
    assert fa.players[STEVE].inv["minecraft:stone_pickaxe"] == 1
    assert fb.players[STEVE].inv["minecraft:stone_pickaxe"] == 0
    # B's ledger knows nothing about A's events and vice versa.
    a_events = await a.store.read(lambda c: c.execute("SELECT COUNT(*) FROM event").fetchone()[0])
    b_events = await b.store.read(lambda c: c.execute("SELECT COUNT(*) FROM event").fetchone()[0])
    assert a_events == b_events == 2
    await a.stop()
    await b.stop()


async def test_execution_ids_differ_per_server() -> None:
    from cultagent.automation.rules.engine import exec_id_for

    assert exec_id_for("srv_a", "stone_age", STEVE, 1) != exec_id_for("srv_b", "stone_age", STEVE, 1)
    assert exec_id_for("srv_a", "stone_age", STEVE, 1) == exec_id_for("srv_a", "stone_age", STEVE, 1)
    assert len(exec_id_for("srv_a", "r", STEVE, 1)) == 3 + 24


async def test_commands_require_server_id(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("CULTAGENT_DATA_DIR", str(tmp_path / "data"))
    from cultagent.app import create_app

    agent = create_app()
    agent.bootstrap_identity()
    out = await agent.dispatch("automation.rules.list", params={})
    assert out["ok"] is False and "server_id required" in str(out["error"])
