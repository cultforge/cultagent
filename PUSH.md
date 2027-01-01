# PUSH.md: CultAgent (cf-agent)

For coding agents (Cursor, Claude, ...) and the maintainer. Read it before you commit, push or tag.
The cross-project index is `G:\CultForge\PUSH.md`; the deploy checklist is
`G:\CultForge\DEPLOY-2026-12-14.md` (section 5 has the version matrix and rollout order).

## What it is

`cf-agent`, the machine-side agent that runs Minecraft servers for CultForge. Python 3.11+,
shipped as one Nuitka binary per platform plus `latest.json`, the feed agents self-update from.

| | |
|---|---|
| Remote | `https://github.com/cultforge/cultagent.git` (`origin`) |
| Default branch | `main` (it is `v0.2.3`, commit `9119d33`) |
| Main checkout on glitch | `G:\CultForge\library\pYThON\cultserve\0.1` (branch `main`) |
| Release worktrees | `0.1-automation` (`feat/automation-missions`), `0.1-optional` (`feat/manifest-optional`), `0.1-push` (`chore/push-and-brakes`) |
| Version | `0.2.10`, in `pyproject.toml` **and** `src/cultagent/__init__.py` |

`0.1-release` (`fix/agent-release-blockers`) and `0.1-clean` (`chore/clean-release`) are already
merged into `feat/automation-missions`. Don't merge them again.

## What goes into the release

Merge in this order into `main`, each with `--no-ff`:

1. `feat/automation-missions` (0.2.4: relay, EULA, guild missions, side-aware installs, player stats)
2. `feat/manifest-optional` (per-file client/server required/optional/unsupported)
3. `chore/push-and-brakes` (this file, release workflow without brakes)

```powershell
cd G:\CultForge\library\pYThON\cultserve\0.1
git status --short                      # must be empty; never commit stray local files from here
git fetch origin
git checkout main
git merge --ff-only origin/main
git merge --no-ff feat/automation-missions -m "Merge feat/automation-missions (0.2.4)"
git merge --no-ff feat/manifest-optional   -m "Merge feat/manifest-optional"
git merge --no-ff chore/push-and-brakes    -m "Merge chore/push-and-brakes"
```

If a merge reports a conflict in `src/cultagent/web/static/spa/`, take either side and rebuild
the panel (`cd panel-ui; npm ci; npm run build`), then commit the rebuilt `spa/` folder.

## Commit / never commit

Commit: `src/`, `tests/`, `scripts/`, `panel-ui/` sources, the built panel in
`src/cultagent/web/static/spa/`, `docs/`, `CHANGELOG.md`, `pyproject.toml`, `.github/`.

Never commit (most are in `.gitignore`; check `git status` anyway):

- `.venv/`, `venv/`, `dist/`, `build/`, `*.egg-info/`, `panel-ui/node_modules/`, `panel-ui/dist/`
- `data/`, `playit/`, `*.local.yaml`, `.env`, `.env.*`, any agent identity, token or key file
- `_removed-mock-*` folders, logs, `.cursor/`
- Anything copied from the API (`cult_core2`) or the launcher

## Pre-push checks

```powershell
cd G:\CultForge\library\pYThON\cultserve\0.1
uv venv .venv --python 3.11
uv pip install --python .venv\Scripts\python.exe -e ".[dev]"
$env:PYTHONPATH = "src"
.venv\Scripts\python.exe -m pytest -q                       # all must pass (443+ on 2026-12-14)
.venv\Scripts\ruff.exe check src/cultagent/automation tests/automation
git diff origin/main --stat                                 # no binaries, venvs or secrets
```

Linux (WSL) gives the same result as the Ubuntu CI job:
`uv venv -p 3.11 .venv && uv pip install -p .venv/bin/python -e '.[dev]' && PYTHONPATH=src .venv/bin/python -m pytest -q`

## Version and tag

1. Set the version in **both** `pyproject.toml` (`version = "X.Y.Z"`) and
   `src/cultagent/__init__.py` (`__version__ = "X.Y.Z"`). Add a `CHANGELOG.md` entry.
2. Commit on `main`, run the checks above, then:

```powershell
git push origin main
git tag -a vX.Y.Z -m "CultAgent X.Y.Z"
git push origin vX.Y.Z
```

For this release: `v0.2.4`. Never move or reuse a pushed tag; ship `v0.2.5` instead.

## What the tag triggers

`.github/workflows/release-binaries.yml` on `push: tags: v*`:

1. `select`: fails unless the tag equals `v` + the version in `pyproject.toml` and `__init__.py`.
2. `build` on `windows-latest`, `ubuntu-22.04`, `macos-14`: `pytest -q` (must pass), panel build,
   Nuitka binary, smoke test (`--help`).
3. `merge-latest` (once Windows and Linux built; macOS is added when its job finishes or is re-run): `scripts/merge_latest.py` writes `latest.json`
   (per-platform `filelink` + `sha256`; a `darwin-amd64` stub with no download unless the Intel
   build ran) and `SHA256SUMS.txt`, and refuses on a tag/version or hash mismatch.
4. Publishes the GitHub release `vX.Y.Z` (not draft, not prerelease, **marked Latest**) with the
   binaries, `latest.json` and `SHA256SUMS.txt`.

Pull requests and manual runs (`workflow_dispatch`) build and test only; they never publish.

**macOS missing from a release** (its runner was never assigned): build it later for that tag.
It builds only macOS from the tag, uploads the binary and merges `darwin-arm64` into the
release's existing `latest.json` / `SHA256SUMS.txt` (Windows/Linux entries stay; notes and the
Latest flag are untouched). Then copy the new `latest.json` to the API mirror again.

```powershell
gh workflow run release-binaries.yml -R cultforge/cultagent -f tag=v0.2.8   # add -f macos_runner=macos-14 if macos-15 queues
```

The Mac binary is ad-hoc signed (Nuitka does it; CI checks it with `codesign --verify`). No
Developer ID, so a copy downloaded in a browser is quarantined: run
`xattr -d com.apple.quarantine cf-agent-<version>-darwin-arm64` once (or download it with
`curl -fLO`, which doesn't quarantine). Self-updates are downloaded by the agent itself and
aren't quarantined.
`forge-bridge.yml` runs on pull requests that touch `forge/cultbridge/**` or automation code.

**Secrets:** none beyond the automatic `GITHUB_TOKEN`. Repo setting: Actions → General →
Workflow permissions **Read and write** (the workflow asks for `contents: write`).

## After the tag (not on GitHub)

Agents read `https://github.com/cultforge/cultagent/releases/latest/download/latest.json`
first, then `https://api.cultforge.com/static/agent/latest.json`. Copy the release's
`latest.json` to `<API ROOT>/static/agent/latest.json` on the API host so the mirror matches.

Check on a test machine: `cf-agent --version` prints the new version, and
`http://127.0.0.1:8720/health` shows it.

## Rollout order

API bundles first (0.2.4 needs `server.eula.accept`, the relay and the stats route), then this
tag, then the launcher. Full order: `G:\CultForge\PUSH.md` and
`G:\CultForge\DEPLOY-2026-12-14.md` section 5.

## Rollback

- On GitHub, mark `v0.2.3` as Latest again (agents check GitHub first) and put 0.2.3's
  `latest.json` back at `static/agent/latest.json` on the API host.
- Agents that already updated stay on 0.2.4 until reinstalled (self-update never downgrades).
- Bad code on `main`: `git revert -m 1 <merge commit>` and push. Never force-push `main`.
