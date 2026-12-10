# Phase 0 spikes: results

Recorded on the Windows 11 build box ("glitch"): Python 3.12.4, `websockets` 17.4, `psutil` 7.2.2,
Temurin/Oracle JDK 17.0.12, Forge 1.20.1-47.4.29. Each spike lists what was run and what changed
in the design because of it.

| Spike | Status | Result |
|---|---|---|
| S-a Forge dev env + GameTest server | **Run** | See below. The Forge MDK is now ForgeGradle **7**, not 6. |
| S-b Player-file save timing | Not run | Needs a running dedicated server with real players. Covered in design by the `durable` handshake plus force-save on reward (default on). |
| S-c Inventory-change event coverage | Not run | Needs a live game; the mod uses pickup + crafting + smelting events and periodic snapshots as designed. |
| S-d Loot/toss tagging edge cases | Not run | Needs a live game; FakeBridge models `source: player_drop/reward` only. |
| S-e JDK WebSocket <-> `websockets` interop | **Run, pass** | See below. |
| S-f `psutil` peer-PID check on Windows | **Run, pass with a design change** | See below. |

## S-a Forge development environment

* The current 1.20.1 MDK (47.4.29) ships **ForgeGradle 7**, **Gradle 9.8.2** and the
  `net.minecraftforge.renamer` plugin, with the configuration cache on. The plan assumed FG6 and
  `reobfJar`; with FG7 the production (SRG-named) jar comes from the `renameJar` task and the
  plain `jar` output carries the `unobfuscated` classifier.
* Official (Mojang) mappings work for development; `javap` against the dev jars was used to check
  every Forge/Minecraft API the mod calls.
* First build downloads ~1.5 GB into `%USERPROFILE%\.gradle`; warm builds take well under a minute.
* GameTest: see `forge/cultbridge/README` / the Phase 2 commit message for whether `runGameTestServer`
  ran headless on this box.

## S-e JDK `java.net.http.WebSocket` client against the Python listener

Single-file Java program (`java WsSpike.java`) against a `websockets.asyncio.server` with
`max_size=262144`, `compression=None`:

| Check | Result |
|---|---|
| Client ping -> server pong | answered |
| Server ping -> client pong (JDK auto-pong) | answered, RTT < 1 ms |
| 256 KiB - 64 B text message | echoed intact (the JDK splits it into 16 KiB continuation frames; `websockets` reassembles) |
| Explicitly fragmented text (`last=false`) | reassembled correctly |
| Message over `max_size` | server closes **1009** ("message too big"); the JDK sees `onClose(1009, …)` |
| Server policy close | JDK sees `onClose(1008, "rate_limited")` with the reason intact |
| Upgrade request headers | `User-Agent: Java-http-client/17.0.12`, **no `Origin` header**, `Content-Length: 0` (accepted) |

Consequences: the listener can keep rejecting any request that carries `Origin` (browsers always
send it; the JDK never does). No extra WebSocket library is needed in the mod.

Found while testing the rate limiter: with `websockets`' default inbound queue, a peer that floods
frames fills the queue, reading stops, and our close handshake waits the full 10 s close timeout.
The listener now uses `max_queue=64` (bounded memory: 64 x 256 KiB) and `close_timeout=2`, so a
flooding peer is dropped within 2 s.

## S-f Peer-PID verification with `psutil` on Windows

* `psutil.Process(pid).net_connections("tcp")` works for processes of the same user without
  elevation; a lookup takes ~3 ms (run in a worker thread). System-wide `net_connections` also works
  when elevated.
* **Finding:** the PID CultAgent manages is often not the process that owns the socket: Forge
  installs without `win_args.txt` start through `cmd /c run.bat`, and a venv `python.exe` on
  Windows is a launcher that spawns the real interpreter. Checking only the managed PID rejected a
  legitimate connection in the spike. `peer_owned_by_pid` now accepts the managed PID **or any of
  its descendants** (`children(recursive=True)`), still rejects unrelated processes
  (`pid_mismatch`), and returns "unknown" (token-only auth, logged) when psutil cannot inspect.

## Other plan corrections found during implementation

* Players already online when the bridge reconnects are not replayed as `player_join` events, so
  `hello` gained `online: [uuid…]`; the agent uses it to re-sync presence and wake deferred rewards.
* Subscriptions can change while connected (a rule is added), so the protocol gained an
  agent -> mod `config` frame with the same shape as `welcome.config`.
* The baseline suite was 186 passed / 0 failed here (the plan expected 184 + 2 network failures):
  the two cloud tests only fail where the default API host is unreachable. They now use a mocked
  transport so they are deterministic everywhere.
