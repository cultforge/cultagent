# CultBridge protocol v1 (mod <-> CultAgent)

Normative reference for `forge/cultbridge` (Java) and `cultagent.automation.bridge` (Python).
The Python models in `src/cultagent/automation/bridge/protocol.py` are the source of truth;
this page mirrors them. Plan reference: §4.1–4.2.

## Transport

* `ws://127.0.0.1:<port>/bridge/v1`, text frames, UTF-8 JSON, one JSON object per frame.
* The mod is the client. It reads the endpoint file named by the environment variable
  `CULTBRIDGE_ENDPOINT_FILE` on **every** connection attempt:
  `{"proto":1,"host":"127.0.0.1","port":53211,"token":"cbt_…","server_id":"srv_…","issued_at":1733812345}`.
  `CULTBRIDGE_SERVER_ID` carries the server id as a cross-check (the mod refuses an endpoint
  file whose `server_id` differs). If `CULTBRIDGE_ENDPOINT_FILE` is unset the mod is dormant.
* The mod never sends an `Origin` header. CultAgent rejects handshakes that carry one, and any
  non-loopback peer.
* Reconnect backoff: 0.5 s doubling to 30 s, full jitter. Reset after a `welcome`.
* WebSocket protocol-level pings are sent by CultAgent every 15 s (the JDK client answers them
  automatically). Application `{"t":"ping"}` / `{"t":"pong"}` frames are also accepted in both
  directions.

## Limits (CultAgent closes the socket with code 1008 and a non-secret reason on violation)

| Limit | Value |
|---|---|
| frame size | 256 KiB (`1009` close) |
| events per `events` frame | 500 |
| sustained frame rate | 50 frames/s (burst 100) |
| strings | ≤ 256 chars (player names ≤ 32) |
| counts | 1 … 100 000 |
| registry ids | `^[a-z0-9_.-]+:[a-z0-9_./-]+$` |
| UUIDs | canonical lowercase `8-4-4-4-12` |
| unknown fields | rejected |
| handshake | first frame must be `hello` within 5 s |

## Handshake

```jsonc
// mod -> agent (first frame)
{"t":"hello","proto":1,"server_id":"srv_x","token":"cbt_…","boot_id":"<uuid>","stream_id":"<uuid>",
 "next_seq":1043,"world_id":"<uuid>","game_time":1234567,"mod_version":"1.0.0","forge":"47.4.29",
 "mc":"1.20.1","pid":4242,"difficulty":"normal","hardcore":false,
 "catalog_hashes":{"items":"<sha256>","recipes":"<sha256>"},"caps":["give_items","message",…],
 "online":["<uuid>",…]}

// agent -> mod
{"t":"welcome","session":"<uuid>","ack_seq":1039,
 "config":{"subscriptions":["player_join","item_collected",…],"aggregate_ms":500,
           "snapshot_interval_s":600,"command_allowlist":["give",…],"command_permission_level":2,
           "force_player_save":true},
 "need":{"items":false,"recipes":true}}
{"t":"config","config":{…same shape as welcome.config…}}
{"t":"reject","reason":"bad_token|server_mismatch|proto_unsupported|duplicate_session|bad_frame|pid_mismatch"}
```

* `next_seq` is the seq the mod will assign to its next new event. Events with
  `seq <= ack_seq` that the mod still holds in its outbox can be deleted; everything after
  `ack_seq` must be (re)sent, in order.
* `boot_id` is random per JVM start. A new `hello` for the same `server_id` with a different
  `boot_id` replaces the old session; the same `boot_id` while the old session is open gets
  `duplicate_session`.
* `stream_id` is created once and stored in `<server>/cultbridge/state.json`; it survives restarts.
* `world_id` is a random UUID stored in overworld `SavedData` (`cultbridge_world`).
* `online` lists the UUIDs of players online at handshake time (max 1000). Join events are not
  replayed after a reconnect, so this is how CultAgent re-syncs presence and wakes rewards that
  were deferred with `player_offline`.
* `game_time` is `overworld.getGameTime()` at handshake. A lower value than previously seen for the
  same `world_id` means a world rollback.
* `config.subscriptions` lists the event types CultAgent wants. Handlers for other types return
  immediately. `player_join`, `player_leave` and `player_command` are always on.
* `config` may arrive at any time after `welcome` (e.g. a rule was added that needs a new event
  type). The mod replaces its whole config with it; events already queued are still sent.

## Events (mod -> agent)

```jsonc
{"t":"events","from":1040,"to":1046,"items":[
  {"seq":1040,"ts":1733812345123,"type":"item_collected",
   "player":{"uuid":"…","name":"Steve","gm":"survival","op":0},"dim":"minecraft:overworld",
   "data":{"item":"minecraft:cobblestone","count":12,"source":"world"}}, …]}
{"t":"ack","seq":1046}        // agent -> mod, sent only after the SQLite commit
{"t":"gap","from":2001,"to":2140,"reason":"queue_full|outbox_cap|outbox_lost"}
```

* `items[i].seq == from + i`, `to == from + len(items) - 1`. A frame whose `from` is greater than
  `ack_seq + 1` is not ingested; CultAgent answers with `ack` of its current cursor so the mod
  resends from there. Already-acknowledged seqs are ignored (replay is safe).
* A `gap` frame consumes the seq range `[from, to]` (those seqs will never be sent). CultAgent
  records the gap and advances its cursor.
  `outbox_lost`: after a restart the mod no longer holds seqs the agent has not acknowledged (outbox
  file lost or truncated); the gap covers them.
* `player.gm` is the game mode (`survival|creative|adventure|spectator`), `player.op` the
  permission level 0–4, both optional.

| `type` | `data` |
|---|---|
| `player_join` | `{"first_join":bool}` |
| `player_leave` | `{"session_s":int}` |
| `item_collected` | `{"item":id,"count":n,"source":"world|player_drop|reward"}` (aggregated per player/item/source for `aggregate_ms`) |
| `item_dropped` | `{"item":id,"count":n}` |
| `block_broken` | `{"block":id}` |
| `block_placed` | `{"block":id}` |
| `player_death` | `{"cause":str,"killer":id?}` |
| `player_respawn` | `{}` |
| `dimension_changed` | `{"from":id,"to":id}` |
| `xp_changed` | `{"amount":int}` |
| `level_changed` | `{"level":int}` |
| `item_crafted` / `item_smelted` / `item_consumed` | `{"item":id,"count":n}` |
| `entity_killed` | `{"entity":id}` |
| `advancement_earned` | `{"advancement":id}` |
| `player_command` | `{"args":[str,…]}` (from `/missions …`, max 8 args, 1/s per player) |
| `region_entered` | `{"region":str}` |

Items dropped by players (`ItemTossEvent`) and reward overflow drops carry the persistent tag
`cultbridge:src` = `player_drop` / `reward` on the `ItemEntity`; picking them up reports that
`source`. Only `source:"world"` counts toward progress.

## Actions (agent -> mod -> agent)

```jsonc
{"t":"action","key":"ex_9f…:0","kind":"give_items","player":"<uuid>","params":{…},"deadline_ms":10000}
{"t":"action_result","key":"ex_9f…:0","status":"applied|already_applied|deferred|failed",
 "retryable":true,"code":"player_offline|inventory_full|unknown_item|…","durable":false,"detail":{…}}
{"t":"durable","keys":["ex_9f…:0"]}
```

* Actions are validated on the bridge thread and executed with `server.execute(...)` on the
  server thread.
* Idempotency: before applying a player action the mod looks for `key` in the player's persisted
  NBT (`PlayerPersisted.cultbridge.m`). Present => `already_applied` (no effect). Absent => apply,
  write the marker in the same tick, report `applied`.
* `durable:true` in a result means the marker is already on disk (no pending save). Otherwise the
  key is pending until `PlayerEvent.SaveToFile` for that player, when the mod sends
  `durable{keys}`. With `force_player_save` the mod saves the player data file right after
  applying. Durable notifications that could not be sent are retried after reconnect.
* World-level actions (`message` to all, `run_command` without player) are durable on apply.

| `kind` | `params` | result `detail` |
|---|---|---|
| `give_items` | `{"items":[{"item":id,"count":n}],"atomic":true,"on_full":"defer|drop|fail"}` | `{"inserted":[…],"overflow":[…],"policy_applied":str}` |
| `remove_items` | `{"items":[…],"exact":bool}` | `{"removed":[…]}` |
| `message` | `{"to":"player|all","text":str}` (literal text, never parsed as JSON) | `{}` |
| `add_xp` | `{"levels":int}` or `{"points":int}` | `{"level":int}` |
| `set_xp_level` | `{"level":int}` | `{"level":int}` |
| `teleport` | `{"dim":id,"x":f,"y":f,"z":f}` | `{"from":[…],"to":[…]}` |
| `run_command` | `{"command":str}` | `{"success_count":int,"output":[str]}` |

Failure codes: `player_offline` (deferred), `inventory_full` (deferred or failed per `on_full`),
`unknown_item`, `bad_params`, `command_denied`, `command_failed`, `unknown_kind`,
`unsafe_destination`, `insufficient_items` (`remove_items`), `server_not_ready` (retryable: the
server is still starting or already stopping), `internal` (`detail.reason`:
`not_on_server_thread` | `chunk_not_loaded` | …).

## Queries and catalogs

```jsonc
{"t":"query","id":"q1","kind":"player_snapshot|online_players|marker_check","params":{…}}
{"t":"query_result","id":"q1","ok":true,"data":{…}}
{"t":"catalog_chunk","kind":"items|recipes","hash":"<sha256>","i":0,"n":7,"gz_b64":"…"}
{"t":"need","items":true,"recipes":false}   // agent -> mod: (re)send catalogs
{"t":"server_stopping"}                     // mod -> agent
```

A failed query answers `{"t":"query_result","id":…,"ok":false,"data":{"error":"<reason>"}}`.
`online_players` params `{}` -> data `{"players":[{"uuid":…,"name":…,"gm":…,"dim":…}]}`.
`marker_check` params `{"player":uuid,"keys":[…]}` -> data `{"present":[…],"missing":[…]}`.
`player_snapshot` params `{"player":uuid}` -> data with `inventory`, `ender_chest`, `armor`,
`offhand` (`[{"item":id,"count":n}]`), `stats` (`{"mined":{id:n},"picked_up":{…},"crafted":{…},
"killed":{…},"custom":{…}}`), `advancements` (ids), `pos`, `dim`, `gm`, `xp_level`.
Catalog payloads (gzip JSON): items `[{"id":id,"rarity":"common|uncommon|rare|epic",
"max_stack":n,"tags":[…]}]`, recipes `[{"id":id,"type":id,"out":id,"count":n,"in":[[id,…],…]}]`.
