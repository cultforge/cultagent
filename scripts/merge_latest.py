#!/usr/bin/env python3
"""Merge the per-platform ``latest.json`` files from CI into one release bundle.

Usage (CI, after downloading every build artifact into ``artifacts/``)::

    python scripts/merge_latest.py artifacts release-out --repo cultforge/cultagent --tag v0.2.4

Writes ``release-out/latest.json`` (the self-update feed), copies the binaries next to it and
writes ``release-out/SHA256SUMS.txt``.

The merged feed has no top-level ``hash``/``filelink``: agents (0.2.3 included) fall back to
those for a platform missing from ``platforms``, which would hand e.g. a linux-arm64 agent the
Windows binary. Without them such an agent gets "No download URL" and keeps running.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import shutil
from datetime import UTC, datetime
from pathlib import Path

# Platforms agents know but CI may not build. Agents fall back from darwin-amd64 to
# darwin-arm64, so without this stub an Intel Mac would install an arm64 binary.
KNOWN_UNBUILT = ("darwin-amd64",)
# The release may go out without macOS (its runner can be unavailable), never without these.
REQUIRED = ("windows-amd64", "linux-amd64")


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def merge(
    artifacts: Path, out: Path, *, repo: str, tag: str | None, base_feed: Path | None = None
) -> dict:
    """``base_feed``: the release's current latest.json (a macOS-only rerun); the new builds are
    added to its platforms, so Windows/Linux stay without their binaries being rebuilt."""
    out.mkdir(parents=True, exist_ok=True)
    platforms: dict = {}
    version = None
    base_version = None
    if base_feed:
        base = json.loads(base_feed.read_text(encoding="utf-8"))
        base_version = base.get("version")
        platforms.update(base.get("platforms") or {})
    for art in sorted(p for p in artifacts.iterdir() if p.is_dir()):
        latest = art / "latest.json"
        if latest.is_file():
            data = json.loads(latest.read_text(encoding="utf-8"))
            version = data.get("version") or version
            plats = data.get("platforms") or {}
            if isinstance(plats, dict):
                platforms.update(plats)
        for f in art.glob("cf-agent-*"):
            shutil.copy2(f, out / f.name)

    if not version:
        raise SystemExit("No latest.json in any artifact")
    tag = tag or f"v{version}"
    if tag != f"v{version}":
        raise SystemExit(f"Tag {tag} does not match built version {version}")
    if base_feed and base_version != version:
        raise SystemExit(f"{base_feed} is version {base_version}, built {version}")

    base = f"https://github.com/{repo}/releases/download/{tag}"
    for key, entry in list(platforms.items()):
        if isinstance(entry, dict) and entry.get("filename"):
            platforms[key] = {**entry, "filelink": f"{base}/{entry['filename']}"}
    for key in KNOWN_UNBUILT:
        platforms.setdefault(
            key, {"version": version, "note": f"No {key} build in {tag}; update by hand."}
        )

    feed = {
        "version": version,
        "released_at": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "platforms": platforms,
    }
    (out / "latest.json").write_text(json.dumps(feed, indent=2) + "\n", encoding="utf-8")

    # Every binary's digest must match the one its platform entry advertises.
    sums = []
    for f in sorted(out.glob("cf-agent-*")):
        digest = _sha256(f)
        listed = [e for e in platforms.values() if isinstance(e, dict) and e.get("filename") == f.name]
        for e in listed:
            if str(e.get("hash", "")).removeprefix("sha256:") != digest:
                raise SystemExit(f"{f.name}: sha256 {digest} != latest.json {e.get('hash')}")
        sums.append(f"{digest}  {f.name}")
    # Binaries already on the release (base feed) keep their line.
    for e in platforms.values():
        if isinstance(e, dict) and e.get("filename") and not (out / e["filename"]).is_file():
            sums.append(f"{str(e.get('hash', '')).removeprefix('sha256:')}  {e['filename']}")
    sums.sort(key=lambda line: line.split("  ", 1)[1])
    sums.append(f"{_sha256(out / 'latest.json')}  latest.json")
    (out / "SHA256SUMS.txt").write_text("\n".join(sums) + "\n", encoding="utf-8")
    missing = [k for k in REQUIRED if not (platforms.get(k) or {}).get("filename")]
    if missing:
        raise SystemExit(f"No {', '.join(missing)} build: not publishing {tag}")
    return feed


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("artifacts", type=Path)
    parser.add_argument("out", type=Path)
    parser.add_argument("--repo", required=True)
    parser.add_argument("--tag", default=None, help="vX.Y.Z; defaults to v<version>")
    parser.add_argument("--base-feed", type=Path, default=None, help="the release's latest.json to add to")
    args = parser.parse_args()
    feed = merge(args.artifacts, args.out, repo=args.repo, tag=args.tag, base_feed=args.base_feed)
    print(json.dumps(feed, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
