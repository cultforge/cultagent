"""Ingest: (stream, seq) dedupe, replay, out-of-order, gaps, ack-after-commit, restarts."""

from __future__ import annotations

import json
from pathlib import Path

from cultagent.automation import ledger
from cultagent.automation.bridge import protocol

from .conftest import STEVE, STONE_TOOLS, add_rule, make_runtime, stone_age


def _cobble(runtime):
    return runtime.store.read(
        lambda c: ledger.value(c, STEVE, "item_collected:minecraft:cobblestone")
    )


async def test_duplicate_frames_counted_once(runtime, fake) -> None:
    await runtime.set_extra_subscriptions(["item_collected"])
    await fake.attach_inprocess(runtime)
    fake.join(STEVE)
    fake.pickup(STEVE, "minecraft:cobblestone", 7)
    fake.queue_events()
    frame = json.loads(json.dumps(fake.to_agent[0]))
    await fake.flush()
    # The mod resends the same frame (e.g. ack lost): nothing double counts.
    await runtime.handle_frame(fake._session, protocol.parse_frame(json.dumps(frame)))
    assert await _cobble(runtime) == 7
    assert runtime.counters["duplicates"] == 2


async def test_out_of_order_frame_rejected_and_resynced(runtime, fake) -> None:
    await fake.attach_inprocess(runtime)
    fake.join(STEVE)
    fake.queue_events()
    await fake.flush()
    acks_before = [f for f in fake.received if f["t"] == "ack"]
    frame = {
        "t": "events",
        "from": 50,
        "to": 50,
        "items": [
            {
                "seq": 50,
                "ts": 1,
                "type": "item_collected",
                "player": {"uuid": STEVE, "name": "Steve"},
                "dim": "minecraft:overworld",
                "data": {"item": "minecraft:cobblestone", "count": 3, "source": "world"},
            }
        ],
    }
    await runtime.handle_frame(fake._session, protocol.parse_frame(json.dumps(frame)))
    acks = [f for f in fake.received if f["t"] == "ack"]
    assert acks[-1]["seq"] == acks_before[-1]["seq"] == 0  # cursor unchanged: resend from 1
    assert await _cobble(runtime) == 0
    assert runtime.counters["rejected"] == 1


async def test_gap_marker_advances_cursor_and_is_surfaced(runtime, fake) -> None:
    await runtime.set_extra_subscriptions(["item_collected"])
    await fake.attach_inprocess(runtime)
    fake.join(STEVE)
    fake.queue_events()
    await fake.flush()
    gap = protocol.parse_frame(json.dumps({"t": "gap", "from": 1, "to": 9, "reason": "queue_full"}))
    await runtime.handle_frame(fake._session, gap)
    fake.next_seq = 10
    fake.pickup(STEVE, "minecraft:cobblestone", 4)
    fake.queue_events()
    await fake.flush()
    assert await _cobble(runtime) == 4
    status = await runtime.status()
    assert status["open_gaps"] == 1
    assert runtime.state_reason == "event_gap:queue_full"


async def test_ack_only_after_commit(tmp_path: Path, fake) -> None:
    """A crash between commit and ack replays the frame; dedupe keeps counts exact."""
    from cultagent.automation.executor import SimulatedCrash

    armed = {"on": True}

    def faults(point: str) -> None:
        if point == "after_ingest_commit" and armed["on"]:
            armed["on"] = False
            raise SimulatedCrash(point)

    runtime = await make_runtime(tmp_path, faults=faults)
    await runtime.set_extra_subscriptions(["item_collected"])
    await fake.attach_inprocess(runtime)
    fake.join(STEVE)
    fake.pickup(STEVE, "minecraft:cobblestone", 5)
    fake.queue_events()
    try:
        await fake.flush()
    except SimulatedCrash:
        pass
    assert not [f for f in fake.received if f["t"] == "ack"]  # no ack was sent
    await runtime.stop()
    # Agent restarts; the mod replays its outbox.
    runtime = await make_runtime(tmp_path)
    await fake.detach_inprocess()
    await fake.attach_inprocess(runtime)
    await fake.settle()
    assert await _cobble(runtime) == 5
    await runtime.stop()


async def test_ten_then_restart_then_twenty_rewards(tmp_path: Path, fake) -> None:
    runtime = await make_runtime(tmp_path)
    await add_rule(runtime, stone_age())
    await fake.attach_inprocess(runtime)
    fake.join(STEVE)
    fake.pickup(STEVE, "minecraft:cobblestone", 10)
    await fake.settle()
    fake.leave(STEVE)
    await fake.settle()
    await runtime.stop()
    # CultAgent restart + server restart (new boot id); progress survives in SQLite.
    fake.crash()
    runtime = await make_runtime(tmp_path)
    await fake.attach_inprocess(runtime)
    fake.join(STEVE)
    fake.pickup(STEVE, "minecraft:cobblestone", 20)
    await fake.settle()
    fake.save(STEVE)
    await fake.settle()
    states = await runtime.store.read(
        lambda c: [r[0] for r in c.execute("SELECT state FROM execution")]
    )
    assert states == ["COMPLETED"]
    assert all(fake.players[STEVE].disk_inv[t] == 1 for t in STONE_TOOLS)
    await runtime.stop()


async def test_unknown_event_fields_rejected() -> None:
    bad = {
        "t": "events",
        "from": 0,
        "to": 0,
        "items": [
            {
                "seq": 0,
                "ts": 1,
                "type": "item_collected",
                "player": {"uuid": STEVE, "name": "Steve"},
                "data": {"item": "minecraft:cobblestone", "count": 3, "rule": "stone_age"},
            }
        ],
    }
    try:
        protocol.parse_frame(json.dumps(bad))
    except protocol.FrameError as exc:
        assert exc.reason.startswith("invalid_events")
    else:  # pragma: no cover
        raise AssertionError("unknown field accepted")


async def test_count_bounds_enforced() -> None:
    frame = {
        "t": "events",
        "from": 0,
        "to": 0,
        "items": [
            {
                "seq": 0,
                "ts": 1,
                "type": "item_collected",
                "player": {"uuid": STEVE, "name": "Steve"},
                "data": {"item": "minecraft:cobblestone", "count": 100001},
            }
        ],
    }
    try:
        protocol.parse_frame(json.dumps(frame))
    except protocol.FrameError:
        return
    raise AssertionError("count above 100000 accepted")


async def test_rule_added_while_connected_pushes_config(runtime, fake) -> None:
    await fake.attach_inprocess(runtime)
    fake.join(STEVE)
    fake.pickup(STEVE, "minecraft:cobblestone", 9)  # not subscribed yet: never sent
    assert "item_collected" not in fake.subscriptions
    await add_rule(runtime, stone_age())
    configs = [f for f in fake.received if f["t"] == "config"]
    assert configs and "item_collected" in configs[-1]["config"]["subscriptions"]
    assert "item_dropped" in fake.subscriptions
    fake.pickup(STEVE, "minecraft:cobblestone", 30)
    await fake.settle()
    assert await _cobble(runtime) == 30
    assert all(fake.players[STEVE].inv[t] == 1 for t in STONE_TOOLS)
