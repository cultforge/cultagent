"""Guild build sides on server installs + synced player stats (2026-12-15)."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from cultagent.cloud.client import CloudError
from cultagent.cloud.player_stats import (
    PlayerStatsSync,
    advancements_done,
    scan_world,
    stats_from_vanilla,
)
from cultagent.content import install as inst
from cultagent.content.install import entry_side, install_manifest, server_needs

# --- install: sides, strongest hash, specific errors -------------------------------------


def _h512(b: bytes) -> str:
    return hashlib.sha512(b).hexdigest()


def _manifest(files: list[dict], unresolved: list[dict] | None = None) -> dict[str, Any]:
    return {
        "mode": "resolved",
        "build_id": "bld_s",
        "files": files,
        "unresolved": unresolved or [],
        "manifest_sha256": "a" * 64,
        "shared_sha256": "b" * 64,
    }


def test_entry_side_rules() -> None:
    assert entry_side({"kind": "shader", "side": "both"}) == "client"
    assert entry_side({"env": "server"}) == "server"
    assert entry_side({"side": "client", "env": "both"}) == "client"
    assert entry_side({}) == "both"  # older manifests
    assert server_needs({"side": "client"}) is False
    assert server_needs({"side": "both", "optional": True}) is False
    assert server_needs({"kind": "datapack", "side": "client"}) is True
    assert server_needs({"name": "x"}) is True


@pytest.mark.asyncio
async def test_server_installs_server_and_both_only(tmp_path: Path) -> None:
    srv = tmp_path / "srv"
    (srv / "mods").mkdir(parents=True)
    for name in ("both.jar", "server.jar"):
        (srv / "mods" / name).write_bytes(name.encode())
    files = [
        {"path": "mods/both.jar", "urls": ["https://x.invalid/b"], "sha512": _h512(b"both.jar"), "side": "both", "kind": "mod"},
        {"path": "mods/server.jar", "urls": ["https://x.invalid/s"], "sha512": _h512(b"server.jar"), "side": "server", "kind": "mod"},
        {"path": "mods/minimap.jar", "urls": ["https://x.invalid/c"], "sha512": _h512(b"c"), "side": "client", "env": "client", "kind": "mod"},
        {"path": "shaderpacks/s.zip", "urls": ["https://x.invalid/z"], "sha512": _h512(b"z"), "kind": "shader"},
    ]
    res = await install_manifest(_manifest(files, unresolved=[
        {"name": "ClientThing", "side": "client", "reason": "not found"},
        {"name": "OptionalThing", "side": "both", "optional": True, "reason": "not found"},
    ]), srv)
    assert res["ok"] is True, res
    reasons = {s["path"]: s["reason"] for s in res["skipped"]}
    assert reasons["mods/both.jar"] == "already_present"
    assert reasons["mods/server.jar"] == "already_present"
    assert reasons["mods/minimap.jar"] == "client_only"
    assert reasons["shaderpacks/s.zip"] == "client_only"
    assert res["manifest_sha256"] == "a" * 64 and res["shared_sha256"] == "b" * 64


@pytest.mark.asyncio
async def test_unresolved_server_mod_blocks_with_side(tmp_path: Path) -> None:
    res = await install_manifest(
        _manifest(
            [{"path": "mods/a.jar", "urls": ["u"], "side": "both"}],
            unresolved=[{"name": "ServerCore", "side": "server", "reason": "version pin not found"}],
        ),
        tmp_path / "srv",
    )
    assert res["ok"] is False
    assert "ServerCore (server: version pin not found)" in res["errors"][0]


@pytest.mark.asyncio
async def test_sha512_wins_over_a_stale_sha256(tmp_path: Path) -> None:
    srv = tmp_path / "srv"
    (srv / "mods").mkdir(parents=True)
    (srv / "mods" / "a.jar").write_bytes(b"real")
    res = await install_manifest(
        _manifest([{"path": "mods/a.jar", "urls": ["u"], "side": "both", "sha512": _h512(b"real"), "sha256": "0" * 64}]),
        srv,
    )
    assert res["ok"] is True
    assert res["skipped"][0]["reason"] == "already_present"


@pytest.mark.asyncio
async def test_hash_mismatch_names_mod_side_and_hashes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    real = httpx.AsyncClient
    transport = httpx.MockTransport(lambda req: httpx.Response(200, content=b"tampered"))
    monkeypatch.setattr(inst.httpx, "AsyncClient", lambda **kw: real(transport=transport, **kw))
    res = await install_manifest(
        _manifest([{"path": "mods/create.jar", "name": "Create", "urls": ["https://x.invalid/c"],
                    "side": "both", "sha512": _h512(b"good")}]),
        tmp_path / "srv",
    )
    assert res["ok"] is False
    err = res["errors"][0]
    assert err.startswith("Create (both, mods/create.jar)")
    assert "sha512 mismatch" in err and _h512(b"good")[:16] in err and _h512(b"tampered")[:16] in err
    assert not (tmp_path / "srv" / "mods" / "create.jar").exists()


@pytest.mark.asyncio
async def test_missing_server_dependency_is_a_warning(tmp_path: Path) -> None:
    srv = tmp_path / "srv"
    (srv / "mods").mkdir(parents=True)
    (srv / "mods" / "a.jar").write_bytes(b"a")
    m = _manifest([{"path": "mods/a.jar", "urls": ["u"], "side": "both", "sha512": _h512(b"a")}])
    m["missing_dependencies"] = [
        {"project_id": "LIB", "required_by": "Create", "side": "both"},
        {"project_id": "CLIB", "required_by": "Minimap", "side": "client"},
    ]
    res = await install_manifest(m, srv)
    assert any("Create needs Modrinth project LIB" in w for w in res["warnings"])
    assert not any("CLIB" in w for w in res["warnings"])


# --- per-side settings (client / server: required, optional, unsupported) -------------------

SETTINGS = ("required", "optional", "unsupported")


@pytest.mark.asyncio
@pytest.mark.parametrize("client", SETTINGS)
@pytest.mark.parametrize("server", SETTINGS)
async def test_server_setting_decides_install(tmp_path: Path, client: str, server: str) -> None:
    from cultagent.content.refresh import expected_content_paths

    srv = tmp_path / "srv"
    (srv / "mods").mkdir(parents=True)
    (srv / "mods" / "a.jar").write_bytes(b"a")
    # Contradicting legacy fields: a manifest with client/server is decided by "server" alone.
    entry = {"path": "mods/a.jar", "urls": ["u"], "sha512": _h512(b"a"), "kind": "mod",
             "client": client, "server": server, "side": "client", "optional": True}
    runs = server != "unsupported"
    res = await install_manifest(_manifest([entry]), srv)
    reasons = {s["path"]: s["reason"] for s in res["skipped"]}
    assert res["ok"] is True, res
    assert reasons["mods/a.jar"] == ("already_present" if runs else "client_only")
    assert ("mods/a.jar" in expected_content_paths(_manifest([entry]), srv)) is runs
    assert server_needs({"name": "x", "client": client, "server": server}) is (server == "required")


def test_older_manifests_keep_their_rules() -> None:
    from cultagent.content.install import server_skip_reason

    assert server_skip_reason({"side": "both", "optional": True}) == "optional"
    assert server_skip_reason({"side": "both", "optional": True}, include_optional=True) is None
    assert server_skip_reason({"side": "client"}) == "client_only"
    assert server_skip_reason({"env": "server"}) is None
    assert server_skip_reason({"kind": "datapack", "side": "client", "path": "datapacks/d.zip"}) is None
    assert server_skip_reason({"server": "bogus", "side": "client"}) == "client_only"


# --- player stats --------------------------------------------------------------------------

UA = "0f0f0f0f-1111-2222-3333-444444444444"
UB = "0a0a0a0a-1111-2222-3333-555555555555"


def _world(root: Path, uuid: str, *, play_ticks: int, mined: int, adv_time: str = "2026-01-02 03:04:05 +0000") -> None:
    root.mkdir(parents=True, exist_ok=True)
    (root / "server.properties").write_text("level-name=realm\n", encoding="utf-8")
    level = root / "realm"
    (level / "stats").mkdir(parents=True, exist_ok=True)
    (level / "advancements").mkdir(parents=True, exist_ok=True)
    (level / "stats" / f"{uuid}.json").write_text(json.dumps({"stats": {
        "minecraft:custom": {"minecraft:play_time": play_ticks, "minecraft:deaths": 2,
                             "minecraft:walk_one_cm": 250, "minecraft:sprint_one_cm": 50,
                             "minecraft:mob_kills": 3},
        "minecraft:mined": {"minecraft:stone": mined, "minecraft:dirt": 1},
        "minecraft:crafted": {"minecraft:torch": 4},
    }}), encoding="utf-8")
    (level / "advancements" / f"{uuid}.json").write_text(json.dumps({
        "minecraft:story/mine_stone": {"criteria": {"get_stone": adv_time}, "done": True},
        "minecraft:recipes/misc/torch": {"criteria": {"x": adv_time}, "done": True},
        "minecraft:story/smelt_iron": {"criteria": {}, "done": False},
        "DataVersion": 3700,
    }), encoding="utf-8")
    (root / "usercache.json").write_text(json.dumps([{"uuid": uuid, "name": "Alice"}]), encoding="utf-8")


def test_vanilla_parsing() -> None:
    s = stats_from_vanilla({"stats": {"minecraft:custom": {"minecraft:play_one_minute": 2400}}})
    assert s["playtime_seconds"] == 120  # pre-1.17 name
    adv = advancements_done({"minecraft:a/b": {"criteria": {"c": "2026-01-02 03:04:05 +0000"}, "done": True},
                             "minecraft:recipes/x": {"done": True}, "DataVersion": 1})
    assert adv == [("minecraft:a/b", "2026-01-02T03:04:05Z")]


def test_scan_world_reads_only_defined_stats(tmp_path: Path) -> None:
    _world(tmp_path, UA, play_ticks=72000, mined=10)
    (tmp_path / "realm" / "stats" / "not-a-uuid.json").write_text("{}", encoding="utf-8")
    out = scan_world(tmp_path)
    p = out["players"][UA]
    assert p["stats"] == {"playtime_seconds": 3600, "blocks_mined": 11, "items_crafted": 4, "mob_kills": 3,
                          "player_kills": 0, "deaths": 2, "distance_m": 3}
    assert p["name"] == "Alice"
    assert [u["key"] for u in out["unlocks"]] == ["minecraft:story/mine_stone"]


class FakeCloud:
    def __init__(self) -> None:
        self.calls: list[dict] = []
        self.fail: CloudError | None = None
        self.seen: set[str] = set()

    async def post_player_stats(self, token: str, body: dict) -> dict:
        if self.fail is not None:
            raise self.fail
        self.calls.append(body)
        items = body["players"] + body["unlocks"]
        dup = sum(1 for i in items if i["event_id"] in self.seen)
        self.seen |= {i["event_id"] for i in items}
        return {"status": True, "data": {"accepted": len(items) - dup, "duplicates": dup}}


def _app(tmp_path: Path, worlds: dict[str, Path], cloud: FakeCloud) -> Any:
    bindings = SimpleNamespace(
        primary_bindings=lambda: [{"scope": "guild", "guild_server_id": gs, "local_server_id": f"loc_{gs}"} for gs in worlds],
        cloud_server_id=lambda b: b["guild_server_id"],
        local_id_for_binding=lambda b, _resolve: b["local_server_id"],
    )

    async def get(local: str):
        return SimpleNamespace(path=str(worlds[local[4:]]))

    servers = SimpleNamespace(resolve_local_id=lambda cid: f"loc_{cid}", get=get)
    return SimpleNamespace(bindings=bindings, servers=servers, cloud_client=cloud)


@pytest.mark.asyncio
async def test_sync_two_servers_retry_and_dedupe(tmp_path: Path) -> None:
    w1, w2 = tmp_path / "w1", tmp_path / "w2"
    _world(w1, UA, play_ticks=72000, mined=10)
    _world(w2, UA, play_ticks=12000, mined=5, adv_time="2025-12-01 00:00:00 +0000")
    _world(w2, UB, play_ticks=20, mined=0)
    cloud = FakeCloud()
    state = tmp_path / "data" / "player_stats.json"
    clock = [1000.0]
    sync = PlayerStatsSync(_app(tmp_path, {"gs1": w1, "gs2": w2}, cloud), state_file=state, clock=lambda: clock[0])

    # Offline: everything stays in the outbox, on disk.
    cloud.fail = CloudError("offline", status_code=None)
    out = await sync.tick("tok")
    assert out["pending"] == 6  # players: gs1 A, gs2 A+B; advancements: one each
    assert json.loads(state.read_text(encoding="utf-8"))["outbox"]
    assert cloud.calls == []

    # Agent restarts; the API is back. The same event ids are sent, one batch per server.
    cloud.fail = None
    sync2 = PlayerStatsSync(sync.app, state_file=state, clock=lambda: clock[0])
    out = await sync2.tick("tok")
    assert out["pending"] == 0 and out["accepted"] == 6
    assert sorted(c["guild_server_id"] for c in cloud.calls) == ["gs1", "gs2"]
    ids_first = {i["event_id"] for c in cloud.calls for i in c["players"] + c["unlocks"]}

    # Nothing changed: the next scan sends nothing.
    clock[0] += 400
    cloud.calls.clear()
    out = await sync2.tick("tok")
    assert cloud.calls == [] and out.get("sent", 0) == 0

    # A stat changes: one new snapshot with a new event id, unlocks not resent.
    _world(w1, UA, play_ticks=80000, mined=10)
    clock[0] += 400
    await sync2.tick("tok")
    assert len(cloud.calls) == 1 and len(cloud.calls[0]["players"]) == 1 and not cloud.calls[0]["unlocks"]
    assert cloud.calls[0]["players"][0]["event_id"] not in ids_first

    # A retried batch that already reached the API is a duplicate, not a double count.
    again = await cloud.post_player_stats("tok", cloud.calls[0])
    assert again["data"] == {"accepted": 0, "duplicates": 1}


@pytest.mark.asyncio
async def test_sync_old_api_and_403(tmp_path: Path) -> None:
    w1 = tmp_path / "w1"
    _world(w1, UA, play_ticks=100, mined=1)
    cloud = FakeCloud()
    clock = [0.0]
    sync = PlayerStatsSync(_app(tmp_path, {"gs1": w1}, cloud), state_file=tmp_path / "ps.json", clock=lambda: clock[0])
    cloud.fail = CloudError("nope", status_code=404)
    out = await sync.tick("tok")
    assert out.get("unsupported") is True and sync.pending() == 2
    clock[0] += 60
    assert (await sync.tick("tok")) == {"skipped": "unsupported"}
    cloud.fail = CloudError("not primary", status_code=403)
    out = await sync.tick("tok", force=True)
    assert sync.pending() == 0  # dropped, not retried forever


def _nbt(v) -> tuple[int, bytes]:
    """Enough of NBT to write a test chunk: int, str, tuple (int array), list, dict."""
    import struct

    if isinstance(v, int):
        return 3, struct.pack(">i", v)
    if isinstance(v, str):
        return 8, struct.pack(">H", len(v.encode())) + v.encode()
    if isinstance(v, tuple):
        return 11, struct.pack(f">i{len(v)}i", len(v), *v)
    if isinstance(v, list):
        rows = [_nbt(x) for x in v]
        return 9, struct.pack(">bi", rows[0][0] if rows else 0, len(rows)) + b"".join(b for _, b in rows)
    out = b""
    for k, x in v.items():
        kind, body = _nbt(x)
        out += struct.pack(">bH", kind, len(k)) + k.encode() + body
    return 10, out + b"\0"


def test_scan_reads_each_players_tame_animals(tmp_path: Path) -> None:
    import gzip
    import struct
    import zlib

    _world(tmp_path, UA, play_ticks=20, mined=1)
    who = tuple(struct.unpack(">4i", bytes.fromhex(UA.replace("-", ""))))
    chunk = {"DataVersion": 3465, "Entities": [
        {"id": "minecraft:wolf", "UUID": (1, 2, 3, 1), "Owner": who, "CollarColor": 3, "CustomName": '{"text":"§aBruno"}', "variant": "minecraft:ashen"},
        {"id": "minecraft:horse", "UUID": (1, 2, 3, 2), "Owner": who, "Variant": 0x202, "Age": -500},
        {"id": "minecraft:cat", "UUID": (1, 2, 3, 4), "Owner": (9, 9, 9, 9), "variant": "minecraft:tabby"},
        {"id": "minecraft:wolf", "UUID": (1, 2, 3, 5)},
    ]}
    body = zlib.compress(b"\x0a\0\0" + _nbt(chunk)[1])
    folder = tmp_path / "realm" / "entities"
    folder.mkdir()
    head = bytearray(8192)
    head[2], head[3] = 2, 1
    (folder / "r.0.0.mca").write_bytes(bytes(head) + struct.pack(">ib", len(body) + 1, 2) + body)
    (folder / "r.0.1.mca").write_bytes(b"not a region file")
    (tmp_path / "realm" / "playerdata").mkdir()
    parrot = {"ShoulderEntityLeft": {"id": "minecraft:parrot", "UUID": (1, 2, 3, 6), "Owner": who, "Variant": 4, "CustomName": '"Kiwi"'}}
    (tmp_path / "realm" / "playerdata" / f"{UA}.dat").write_bytes(gzip.compress(b"\x0a\0\0" + _nbt(parrot)[1]))
    out = scan_world(tmp_path)["players"][UA]["pets"]
    assert [(p["kind"], p["look"], p["mark"], p["collar"], p["baby"], p["name"]) for p in out] == [
        ("wolf", "wolf__wolf_ashen_tame", "", 3, False, "Bruno"),
        ("parrot", "parrot__parrot_grey", "", -1, False, "Kiwi"),
        ("horse", "horse__horse_chestnut", "horse__horse_markings_whitefield", -1, True, ""),
    ]
    assert all(len(p["id"]) == 12 for p in out) and scan_world(tmp_path)["players"][UA]["pets"] == out
