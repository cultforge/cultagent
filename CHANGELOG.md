# Changelog

## 0.2.10

### Added

- Pets: the stats report carries each player's tame animals (kind, looks, name tag), read from the world files. Positions are never sent. Only files that changed are read again.

## 0.2.9

### Added

- CultStore: a server that runs WorldMint and the bridge mod gets its signed token limits from CultForge. The agent reports the server's public key, sets the store key once and refreshes the grant when it changes. Values are checked before they reach the console; the private key is never read out. Guild servers only.

### Fixed

- Mission Planner: missions make sense for the player. Nothing asks for decoration, for materials beyond the player's tools or a dimension they have not been to, for something they already hold, or for items made in machines (the bridge cannot count those, so such a mission never progressed). Quantities fit the use. Rewards are useful to the player, vary, and are not the objective's own item or its ingredients. Items made from modded ores now have a price.
- Servers bound after they were created: the agent reports the local server for every bound workload, running or stopped, which fixes "local_server_id is required for server-scoped actions" once the server has been reported.
- Cloud commands find the server by local id, cloud id or workload, also right after binding. An unknown server gives a clear error.
- Binding an existing server no longer creates a second, empty one after an agent restart. A cloud server moved to another local server, or a deleted one, no longer resolves to the old one.
- Progress of guild missions is reported for bound servers (it was looked up by a field the API does not send).
- Backups leave out the server's private CultStore key, so a shared backup doesn't give it away. Restoring keeps the key that is there.
- A bound server's default "stopped" state in the cloud no longer counts as a request to stop it, and a requested restart runs once.

## 0.2.8

### Added

- The agent reports its self-update state (waiting for a server to stop, downloading, failed) to the cloud, so the launcher can show it on the agent's card.
- Live player rows carry session stats (blocks mined, items crafted, kills, deaths, distance) counted from when the player joined. They follow the game's autosaves, about every 5 minutes.
- macOS: the release workflow can build only the macOS binary for an existing tag and add it to that release's feed; the binary's signature is verified in CI.

### Fixed

- Data packs went to `world/` even when the guild's `server.properties` set another `level-name`.

## 0.2.7

### Added

- The agent updates itself. About 30 s after start and then every `updates.check_interval_hours` (default 6) it reads the release feed, downloads the new binary, checks its SHA-256 and its `--version`, and swaps it in with a backup (`cf-agent.bak`). It never stops a running or setting-up server: the update waits ("update pending: waiting for <server> to stop") and retries every 5 minutes. A failed swap restores the backup. Turn it off with `updates.auto_update: false` (also in Advanced settings). Builds run from source never self-update.
- Guild build data packs install into the world's `datapacks/` folder. A data pack that an older manifest listed as a mod (`mods/X.zip.jar`, a `.zip` in `mods/`, or a data-pack-only file) goes to `datapacks/` with a warning.
- Game events carry `occurred_at` and `minecraft_uuid`; the guild roster carries playtime; live rows carry game mode and dimension when the bridge mod runs.
- Java picker: each server's Advanced tab and the agent's Default Java list every installed Java (`GET /v1/java`) next to Automatic and a custom path, and show which Java a running server uses and which the next start will use. A server's own Java is now used as chosen (before, a newer installed Java always won) and one too old for the server's Minecraft version, or a file that is not Java, is refused when saved. The default applies without an agent restart, from each server's next start. `cf-agent java --list` and `cf-agent java --set SERVER PATH|auto` do the same from the command line.

### Fixed

- `cf-agent update` read only wrapped feeds and ignored the GitHub `latest.json`, and in onefile builds it would have replaced the unpacked temporary copy instead of the real binary.
- Tests no longer write to the real agent's log.

## 0.2.6

### Fixed

- Player tracking: the launcher showed 0 players on agent-hosted servers. The agent only read a server's console for players when the server's own metadata named its guild server, so a server bound after it was created (the usual case) was never read and every live share said 0 players. Players are now tracked for every primary-bound server, found through its workload, and personal servers are tracked too (before, only guild servers were).

## 0.2.5

### Fixed

- Guild build dependencies install on the server. Server-side dependencies the build lacks are fetched from Modrinth for the build's loader and Minecraft version (with their own dependencies), a file marked client-only is still installed when a server mod needs it, and library mods (Fabric API, QFAPI/QSL, Cardinal Components) are no longer skipped as "platform".
- Install failures say which mod needed what and why; one failed file no longer stops the rest. Downloads and Modrinth calls retry on rate limits, server errors and network drops (honouring Retry-After) and time out instead of hanging. A dependency already on disk under another file name is not downloaded again.
- "Resource is busy" when pressing Play during setup: each server has a setup lock, a start during setup is refused with "still setting up: N% (stage)", the server jar is downloaded to a .part file and renamed when complete, and a jar Windows still holds is retried. Installing a build while the server runs is refused ("stop it before installing").
- Minecraft 1.20.5+ uses Java 21 (it asked for 17 and the server failed to start), and 26.x uses Java 25.

### Changed

- `server.status` includes `setup`; a start refused during setup returns `setting_up`, `percent` and `stage`.
- Releases publish once Windows and Linux are built; macOS is added when its build finishes.

## 0.2.4

### Added

- Automation: the cultbridge Forge 1.20.1 server mod is bundled, and the agent can run rules, missions and the Mission Planner against it. See `docs/automation/`.
- Guild builds: each file is marked client, server or both; the agent installs only server and shared files, and checks every download against its strongest hash (sha512 or sha256).
- Guild builds: a build can set each file to required, optional or unsupported separately for client and server (the publisher's override, else Modrinth). The server installs what is required or optional on the server and skips what is unsupported; older manifests keep the old rules.
- Guild members can start their guild's server from the launcher when the guild allows it (on by default). An unaccepted EULA still needs an owner.
- Player stats (playtime, blocks, crafting, kills, deaths, distance) and advancements from guild servers are sent to CultForge in batches, kept through outages and never counted twice.
- Remote panel: the local panel can be used from CultForge through api.cultforge.com. Each remote level (viewer, operator, owner) only gets the routes and commands it is allowed; agent settings, tokens and playit secrets stay local only.
- Advanced settings: agent-wide `config.yaml` settings (panel port, log level, default Java, cloud sync, automation defaults) and a per-server Advanced tab (auto start, crash restart, stop command, Java). Saving keeps a `config.yaml.bak`.
- Launcher embed: `?embed=1&theme=dark|light` shows the panel inside the CultForge launcher without its own header.
- `cf-agent --version`.

### Changed

- Panel rebuilt to the CultForge Gen3 launcher look, with an Automation tab. Fonts are bundled, no Google Fonts.
- EULA: the agent no longer accepts Mojang's EULA on its own. Starting a server without an accepted EULA fails with `eula_required` and the EULA link. Accept it in the panel ("Accept and start"), with `cf-agent eula-accept`, or with the `server.eula.accept` action; who accepted and when is recorded.
- Local API is stricter: host allowlist, same-origin checks and JSON-only writes.

### Fixed

- `cf-agent -c config.yaml run` (and every other command) now uses the given config. Before, `-c` placed before the command was ignored and the agent fell back to the default config and data folder.
- playit claim now finishes from the panel. The agent claims through playit's API, shows the code, link and countdown, and reports rejected, expired or already used codes.
- Backups of a running server no longer fail with "Permission denied". The agent pauses world saving, flushes, zips, then resumes; an unfinished backup never looks valid.
- Login approved from the launcher (or the web page) now completes.
- Release builds: `cf-agent run -c config.yaml` no longer exits with "the program tried to call itself with -c".

### Removed

- A sample build manifest with real guild and build ids at the repo root, and unused Vite template images in the panel.
