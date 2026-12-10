# Automation architecture

```text
 Forge 1.20.1 dedicated server (JVM)                 CultAgent (Python, asyncio)
┌──────────────────────────────────────┐            ┌───────────────────────────────────────────┐
│ cultbridge mod                       │  WebSocket │ BridgeListener 127.0.0.1:<ephemeral>       │
│  Forge events → aggregator → outbox  │ ─────────► │  /bridge/v1, token + PID check, limits    │
│  (seq, fsync'd file)                 │  events    │        │                                  │
│  actions on the server thread        │ ◄───────── │  ServerAutomation (one per server)        │
│  player-file idempotency markers     │  actions   │   ingest ─► ledger ─► rules / missions    │
│  queries: snapshot, markers, online  │            │   executor (durable state machine)        │
└──────────────────────────────────────┘            │   SQLite <data>/automation/<id>/…db       │
                                                    │  MissionService · PlannerService          │
                                                    │  GuildMissionSync ◄──► api.cultforge.com  │
                                                    └───────────────────────────────────────────┘
```

## Components (Python: `src/cultagent/automation/`)

| Module | Role |
|---|---|
| `service.py` | `AutomationService`: one bridge listener, one runtime per eligible server, lifecycle hooks (`ServerManager.subscribe`, `launch_env_providers`), jar install, endpoint files, archive on delete |
| `bridge/listener.py` | WebSocket server on loopback; rejects `Origin` headers, non-loopback peers, wrong paths; handshake timeout; token (`hmac.compare_digest`); peer-PID check (managed PID or a descendant); frame size and rate limits |
| `bridge/protocol.py` | Strict Pydantic models for every frame (unknown fields rejected, sizes bounded) |
| `runtime.py` | `ServerAutomation`: session handling, ingest, ack after commit, catalogs, queries, snapshots, maintenance, live feed |
| `store.py` | Per-server SQLite: WAL, `synchronous=FULL`, one writer thread, migrations by `user_version` |
| `ingest.py`, `events.py`, `ledger.py` | `(stream_id, seq)` dedupe, event normalisation, cumulative counters per player |
| `rules/` | Rule schema, compiler, evaluator, revisions |
| `executor.py` | Execution state machine, retries, deferral, timeouts, reconnect re-dispatch |
| `missions/` | Missions, assignments, `/missions`, guild sync + report outbox |
| `planner/` | Mission Planner (valuation, effort, generator, LinUCB, rewards, CPU budget) |
| `snapshots.py` | Player snapshots, gap reconciliation from vanilla statistics, retention |
| `reconcile.py` | Marker reconcile after a world rollback |
| `api.py`, `missions/api.py`, `planner/api.py`, `web.py` | Commands (RBAC via `app.dispatch`) and REST/WS wrappers |
| `testing.py` | `FakeBridge`, a faithful in-process/WebSocket simulation of the mod used by the tests |

## Cobblestone, end to end

1. A player picks up cobblestone. The mod's `ItemPickupEvent` handler records
   `(player, item, count)` (partial pickups are measured at the end of the tick) and returns.
2. Every 500 ms the bridge thread appends an `item_collected` event with the next `seq` to the
   outbox file and sends an `events` frame.
3. CultAgent, in **one SQLite transaction**: dedupes by `(stream_id, seq)`, stores the event,
   adds the count to the ledger (`item_collected:minecraft:cobblestone`), evaluates the
   matching rules and, when the threshold is reached, inserts an execution whose id is
   `sha256(server | rule | player | ordinal)` — a second insert is impossible.
4. Only after the commit does CultAgent send `ack`; the mod trims its outbox.
5. The executor dispatches `give_items` with key `exec_id:0`. On the server thread the mod checks
   the marker for that key in the player's persistent data: absent → give atomically and write
   the marker; present → `already_applied`.
6. When the player file is saved (forced right away by default) the mod reports `durable`; the
   execution becomes `COMPLETED`.

## Why rewards happen exactly once

| Failure | What happens |
|---|---|
| Event frame resent (lost ack, reconnect) | `(stream_id, seq)` already ingested → ignored |
| CultAgent crashes after commit, before ack | Mod resends; dedupe ignores it; execution already exists |
| CultAgent crashes after dispatch | Restart re-dispatches the same key; the marker answers `already_applied` |
| Server crashes after giving, before saving | Items and marker vanish together; same key is applied again → exactly one set survives |
| Server crashes after saving, before `durable` reaches CultAgent | Re-dispatch → `already_applied` + `durable` |
| Rule edited, mission revised | Execution ids exclude the revision |
| Player offline / inventory full | `DEFERRED`; retried on join or when space frees |

The randomized crash suite (`tests/automation/test_executor_exactly_once.py`) runs 1,000
schedules with crashes at every state boundary of both sides and asserts one reward per player.

## Lifecycle (plan §4.8)

| Event | Behaviour |
|---|---|
| Server start | Jar verified/installed by sha256; fresh token + endpoint file; env `CULTBRIDGE_ENDPOINT_FILE`, `CULTBRIDGE_SERVER_ID`; `waiting_for_bridge` → `connected`, or `degraded: bridge_not_connected` after 120 s |
| Stop / crash / kill | Session ends; in-flight actions are re-dispatched with the same key on the next connect; outbox replays |
| CultAgent restart, server still running | Endpoint rewritten with a new port/token; the mod re-reads it on reconnect |
| Mods changed | New catalog hashes → catalogs re-sent → rules re-validated (`invalid` with reasons) → planner revaluation |
| Server deleted | DB archived to `automation/_archive/<id>-<ts>` (or deleted with the files); audited |
| World rollback | Detected via `world_id` + game time; warning + audit; `automation.executions.reconcile` re-delivers erased rewards |
| Event gap (mod queue overflow) | Gap recorded and surfaced; next snapshot credits the shortfall from vanilla statistics |

## Performance

* Mod: handlers only enqueue (no I/O on the server thread); one inventory operation per action.
* CultAgent: all SQLite work on one writer thread per server; the event loop never blocks.
* Planner: ≤ 2 % of one core, cooperative, no extra threads (see [planner.md](planner.md)).
