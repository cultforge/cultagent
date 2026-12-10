# Missions

A **mission** is a player-facing goal with a lifecycle: offered, accepted, progressing,
completed (reward delivered), expired, abandoned or withdrawn. Missions come from three sources
and share one model and one reward path:

| Source | Created by | Id prefix |
|---|---|---|
| `local` | server owner/admin (`automation.missions.upsert`) | `local:` |
| `guild` | guild staff on guilds.cultforge.com, synced by CultAgent | `guild:` |
| `planner` | the local [Mission Planner](planner.md), per player | `planner:` |

Missions have no engine of their own: an assignment is a ledger baseline plus objective
predicates, and the reward is an ordinary execution — the same exactly-once guarantees as rules.
The execution id is `hash(server | mission | player | 1)`; the mission revision is not part of
it, so editing a mission never pays twice.

## Document

```yaml
mission_id: local:wood_week
source: local
title: Lumberjack
description: Chop 64 oak logs this week.
assignment: { mode: auto }          # auto | offer | opt_in | players (+ players: [uuid…])
window: { duration: 7d }            # and/or ends_at: "2027-01-01T00:00:00Z"
objectives:                          # 1–8, all must be met
  - { event: block_broken, match: { block: minecraft:oak_log }, count: 64 }
  - { event: level_changed, level_gte: 10 }
rewards:                             # ≤ 8 actions (same action kinds as rules)
  - give_items: { items: [ { item: minecraft:iron_axe } ] }
```

Objective events: counted — `item_collected`, `block_broken`, `entity_killed`, `item_crafted`,
`item_smelted` (need a `match`, counted from the ledger since assignment); single-event —
`level_changed` (`level_gte`), `dimension_changed` (`to`), `advancement_earned`
(`match.advancement`).

Assignment modes: `auto` assigns to every player when they join or when the mission becomes
active; `offer` and `opt_in` show the mission in `/missions` and wait for `accept`; `players`
assigns to the listed UUIDs only.

Limits per player: at most 3 active missions (`max_active_per_player`), guild missions first,
then local, then planner; at most 6 planner offers per day (`max_offers_per_day`).

## Players: `/missions`

The mod reports `/missions …` chat commands as `player_command` events (players need no
permission and no client mod):

| Command | Effect |
|---|---|
| `/missions` or `/missions list` | numbered list: active missions with progress, then offers |
| `/missions accept <n>` | accept offer *n* (progress starts now) |
| `/missions abandon <n>` | give up mission *n* (the planner learns from it) |
| `/missions info <n>` | objectives and reward |

Players also get one message at 50 % progress, one on completion ("Mission complete: X. Reward
delivered.") and one if a reward waits for inventory space. Each of these messages is itself an
exactly-once execution, so a crash never repeats or loses one. Replies are rate-limited to one
per second per player.

## Guild missions

Guild missions are defined by guild staff and synced to each guild server's primary host. They
are **disabled automatically** until the cloud advertises the contract: CultAgent asks for
`missions.v1`; a `404/405/501` from the endpoints marks the capability `unsupported`, retried
hourly. Nothing else changes.

A guild mission is applied to a local server only when all hold:

1. the mission's `guild_id` matches a binding of this node, and the binding is **active and
   primary** for that guild server (non-primary hosts never run guild missions);
2. `guild_server_ids` is empty or contains that guild server;
3. the server has automation enabled and `guild_missions` not switched off;
4. local policy accepts it.

**Local policy** (owner only, `automation.missions.policy`):

| Setting | Default | Meaning |
|---|---|---|
| `guild_source` | `approve` | `auto`: activate on arrival; `approve`: `pending_approval` until an owner/admin runs `automation.missions.approve`; `off`: ignore guild missions |
| `allow_cloud_commands` | `false` | without it, any guild mission containing `run_command` is rejected |
| `missions.reward_value_cap` (config) | `4096` | max reward value (planner valuation units, 1 = cobblestone) |
| `missions.reward_over_cap` (config) | `approve` | `clamp` (scale counts down), `approve` (require approval) or `reject` |

Rewards from guild missions may only be `give_items`, `add_xp` and `message` (plus
`run_command` with the opt-in). Items on the planner denylist (command blocks, spawn eggs,
barriers, …) and items missing from the server's catalog are rejected. An approval is bound to
the exact reward bundle: if the guild changes the rewards, the mission returns to
`pending_approval` and open assignments are withdrawn.

### Proposed cloud contract (needs sign-off by the cloud team)

Implemented against a mock (`tests/automation/test_guild_missions.py`); paths and fields may
change before release.

* **Capability:** the heartbeat lists `automation.v1` and `missions.v1` in `capabilities`.
* **Desired set:** `GET /v1/agent/guild/missions?since_version=N` →
  `{"version": 12, "missions": [<mission document>…]}` (full set; missions missing from the set
  are withdrawn). The same body may arrive as a `desired_missions` item in the control-plane poll
  or as a `desired_missions` realtime message. Stale versions are ignored; the last applied
  version is stored in `<data_dir>/automation/guild_missions.json`.
* **Progress upstream:** `POST /v1/agent/guild/missions/progress`, idempotent by `batch_id`:

  ```json
  {"batch_id": "…", "batch_seq": 7, "agent_node_id": "…", "session_fingerprint": "…",
   "binding_id": "…", "guild_server_id": "…", "local_server_id": "…",
   "items":    [{"kind": "progress", "mission_id": "guild:…", "revision": 3,
                 "player_uuid": "…", "player_name": "Steve", "state": "completed",
                 "progress": {"current": 64, "target": 64}, "reward_status": "delivered",
                 "completed_at": 1767225600.0, "at": 1767225600.0}],
   "missions": [{"kind": "status", "mission_id": "guild:…", "state": "pending_owner_approval",
                 "reason": "reward_over_cap"}]}
  ```

  Batches are sealed before the first send and retried with the same `batch_id` until
  acknowledged. `403` (unverified guild) drops the batch, like score batches.
* Only these facts leave the machine: player UUID and name, mission progress counts, states and
  timestamps.

## Commands

| Command | owner | admin | moderator | chloe |
|---|---|---|---|---|
| `automation.missions.list` | ✓ | ✓ | ✓ | ✓ |
| `automation.missions.upsert` / `.assign` / `.withdraw` / `.approve` | ✓ | ✓ | | |
| `automation.missions.policy` | ✓ (confirmation) | | | |

`upsert` accepts `local` missions only; guild missions come from the cloud and planner missions
from the planner.
