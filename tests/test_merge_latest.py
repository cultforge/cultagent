"""scripts/merge_latest.py: the release feed agents self-update from."""

from __future__ import annotations

import hashlib
import importlib.util
import json
from pathlib import Path

import pytest

from cultagent.updates import _pick_platform_entry

_SPEC = importlib.util.spec_from_file_location(
    "merge_latest", Path(__file__).resolve().parents[1] / "scripts" / "merge_latest.py"
)
merge_latest = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(merge_latest)


def _artifact(root: Path, key: str, payload: bytes, *, version: str = "0.2.4") -> None:
    art = root / f"cf-agent-{key}"
    art.mkdir(parents=True)
    name = f"cf-agent-{version}-{key}" + (".exe" if key.startswith("windows") else "")
    (art / name).write_bytes(payload)
    digest = hashlib.sha256(payload).hexdigest()
    entry = {
        "version": version,
        "hash": f"sha256:{digest}",
        "filelink": f"https://example/{name}",
        "filename": name,
    }
    # The per-platform file build_release.py writes: flat fields + platforms.
    (art / "latest.json").write_text(json.dumps({**entry, "platforms": {key: entry}}))


def test_merge_feed_and_checksums(tmp_path: Path) -> None:
    arts = tmp_path / "artifacts"
    _artifact(arts, "windows-amd64", b"win")
    _artifact(arts, "linux-amd64", b"linux")
    _artifact(arts, "darwin-arm64", b"mac")
    out = tmp_path / "out"

    feed = merge_latest.merge(arts, out, repo="cultforge/cultagent", tag="v0.2.4")

    assert "hash" not in feed and "filelink" not in feed
    linux = feed["platforms"]["linux-amd64"]
    assert linux["filelink"] == (
        "https://github.com/cultforge/cultagent/releases/download/v0.2.4/cf-agent-0.2.4-linux-amd64"
    )
    # Unbuilt platforms get no binary: not the flat Windows one, not arm64 for an Intel Mac.
    assert not _pick_platform_entry(feed, "linux-arm64").get("filelink")
    assert not _pick_platform_entry(feed, "darwin-amd64").get("filelink")
    assert _pick_platform_entry(feed, "darwin-arm64")["filelink"].endswith("darwin-arm64")

    sums = (out / "SHA256SUMS.txt").read_text().splitlines()
    assert f"{hashlib.sha256(b'linux').hexdigest()}  cf-agent-0.2.4-linux-amd64" in sums
    assert sums[-1].endswith("  latest.json")


def test_merge_refuses_tag_mismatch_and_bad_hash(tmp_path: Path) -> None:
    arts = tmp_path / "artifacts"
    _artifact(arts, "linux-amd64", b"linux")
    with pytest.raises(SystemExit, match="does not match"):
        merge_latest.merge(arts, tmp_path / "a", repo="r/r", tag="v0.2.5")

    (arts / "cf-agent-linux-amd64" / "cf-agent-0.2.4-linux-amd64").write_bytes(b"tampered")
    with pytest.raises(SystemExit, match="sha256"):
        merge_latest.merge(arts, tmp_path / "b", repo="r/r", tag="v0.2.4")


def test_merge_needs_windows_and_linux_not_macos(tmp_path: Path) -> None:
    arts = tmp_path / "artifacts"
    _artifact(arts, "linux-amd64", b"linux")
    with pytest.raises(SystemExit, match="windows-amd64"):
        merge_latest.merge(arts, tmp_path / "a", repo="r/r", tag="v0.2.4")
    _artifact(arts, "windows-amd64", b"win")
    feed = merge_latest.merge(arts, tmp_path / "b", repo="r/r", tag="v0.2.4")
    assert "darwin-arm64" not in feed["platforms"]


def test_macos_only_rerun_keeps_the_release(tmp_path: Path) -> None:
    first = tmp_path / "first"
    _artifact(first, "windows-amd64", b"win")
    _artifact(first, "linux-amd64", b"linux")
    merge_latest.merge(first, tmp_path / "rel", repo="r/r", tag="v0.2.4")
    base = tmp_path / "rel" / "latest.json"

    mac = tmp_path / "mac"
    _artifact(mac, "darwin-arm64", b"mac")
    out = tmp_path / "out"
    feed = merge_latest.merge(mac, out, repo="r/r", tag="v0.2.4", base_feed=base)

    assert {"windows-amd64", "linux-amd64", "darwin-arm64"} <= set(feed["platforms"])
    assert feed["platforms"]["linux-amd64"]["filelink"].endswith("/v0.2.4/cf-agent-0.2.4-linux-amd64")
    assert sorted(p.name for p in out.glob("cf-agent-*")) == ["cf-agent-0.2.4-darwin-arm64"]
    sums = (out / "SHA256SUMS.txt").read_text().splitlines()
    for payload, name in ((b"win", "cf-agent-0.2.4-windows-amd64.exe"), (b"mac", "cf-agent-0.2.4-darwin-arm64")):
        assert f"{hashlib.sha256(payload).hexdigest()}  {name}" in sums
    assert sums[-1].endswith("  latest.json")

    other = tmp_path / "other"
    _artifact(other, "darwin-arm64", b"mac", version="0.2.5")
    with pytest.raises(SystemExit, match="built 0.2.5"):
        merge_latest.merge(other, tmp_path / "x", repo="r/r", tag="v0.2.5", base_feed=base)


def test_build_release_feed_has_no_flat_binary(tmp_path: Path, monkeypatch) -> None:
    spec = importlib.util.spec_from_file_location(
        "build_release", Path(__file__).resolve().parents[1] / "scripts" / "build_release.py"
    )
    build_release = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(build_release)
    monkeypatch.setattr(build_release, "DIST", tmp_path)
    exe = tmp_path / "cf-agent-0.2.4-windows-amd64.exe"
    exe.write_bytes(b"win")
    feed = build_release._merge_latest(
        version="0.2.4", platform_key="windows-amd64", artifact=exe, digest="ab" * 32,
        filelink="https://example/x.exe",
    )
    assert _pick_platform_entry(feed, "windows-amd64")["filelink"] == "https://example/x.exe"
    # A locally built feed copied to the API mirror must not send Linux agents the .exe.
    assert not _pick_platform_entry(feed, "linux-amd64").get("filelink")
