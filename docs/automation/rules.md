# Rule reference (`cultagent.automation/v1`)

Rules are YAML or JSON documents, validated strictly (unknown keys are errors). The JSON Schema
is available from `automation.rules.schema` / `GET /v1/servers/{id}/automation/rules:schema`.
A complete example: [examples/stone_age.yaml](examples/stone_age.yaml).

```yaml
schema: cultagent.automation/v1
id: stone_age                 # [a-z0-9_-]{1,64}, unique per server
name: Stone Age Reward
enabled: true
trigger:
  event: item_collected
  match: { item: "minecraft:cobblestone" }
progress: { measure: count, baseline: rule_start }
when:
  all:
    - progress: { gte: 30 }
    - player: { gamemode: [survival, adventure] }
repeat: { mode: once }
actions:
  - give_items:
      atomic: true
      on_full: defer
      items:
        - { item: "minecraft:stone_pickaxe" }
        - { item: "minecraft:stone_axe" }
  - message: { to: player, text: "Stone Age reached, {player}!" }
on_failure:
  retry: { max_attempts: 10, backoff: exponential, max_delay: 10m }
  continue_after_failed_action: false
limits: { max_executions_per_minute: 120 }
```

## Triggers

`trigger.event` is one of the bridge event types; `trigger.match` filters by subject. A list
means "any of". `tag` (`#forge:cobblestone`) expands through the server's item catalog.

| Event | `match` keys | Counted quantity |
|---|---|---|
| `item_collected` | `item`, `tag` | items picked up (partial pickups counted exactly; items dropped by rewards or by players are never counted) |
| `item_crafted`, `item_smelted`, `item_consumed`, `item_dropped` | `item`, `tag` | items |
| `block_broken`, `block_placed` | `block`, `tag` | blocks |
| `entity_killed` | `entity` | kills |
| `advancement_earned` | `advancement` | 1 |
| `dimension_changed` | `dimension` (destination) | 1 |
| `player_join`, `player_leave`, `player_death`, `player_respawn`, `xp_changed`, `level_changed` | — | 1 |
| `region_entered` | `region` | **reserved**: accepted by the schema, not emitted by CultBridge 1.0.0 |

Events from creative/spectator players are recorded but the default rule condition excludes
them (add a `player.gamemode` condition to be explicit).

## Progress

* `measure: count` sums quantities; `occurrences` counts events.
* `baseline: rule_start` (default) counts from the moment the rule was activated for that
  player; `all_time` includes everything CultAgent has seen since the server was enabled.
* Progress is read from the shared per-player ledger, so adding a rule never re-reads history.

## Conditions (`when`)

A tree of `all` / `any` / `not` nodes; at most depth 4 and 32 nodes. Leaves:

| Leaf | Example | Meaning |
|---|---|---|
| `progress` | `{gte: 30}` | progress since baseline (`gte`, `lte`, `eq`) |
| `player` | `{gamemode: [survival], permission_level_gte: 0}` | player state at event time |
| `dimension` | `[minecraft:the_nether]` | player's dimension at event time |
| `time_window` | `{days: [sat, sun], start: "18:00", end: "23:00", tz: local}` | agent wall clock |
| `cooldown` | `30m` | time since this player's last completion of the rule |
| `metric` | `{metric: "entity_killed:minecraft:zombie", gte: 100}` | any ledger counter |
| `has_items` | `{items: [{item: minecraft:crafting_table, count: 1}]}` | from the player's latest snapshot (taken on join, every `snapshot_interval_s`, and refreshed on demand) |
| `event_combo` | `{event: block_broken, match: {block: minecraft:diamond_ore}, within: 5m}` | another event occurred within the window |

Durations: `30s`, `10m`, `2h`, `1d`.

## Repeat

* `once` (default): one completion per player, ever.
* `repeatable`: needs a top-level `progress: {gte: N}`. Options: `cooldown`, `max_per_player`,
  `carry_over` (default true: 65 cobblestone with N=30 completes twice and keeps 5), `max_burst`
  (completions per single event, default 3).

## Actions

At most 16 per rule; they run in order, each exactly once.

| Action | Parameters | Notes |
|---|---|---|
| `give_items` | `items` (≤16, `count` ≤ 6400), `atomic` (true), `on_full: defer\|drop\|fail` | `defer` waits until the inventory has room (retried on join and every minute); `drop` drops the rest at the player's feet (tagged so it never counts as collected) |
| `remove_items` | `items`, `exact` | fails with `insufficient_items` when the player lacks them |
| `message` | `to: player\|all`, `text` (≤256) | literal text component, never parsed as JSON/commands |
| `add_xp` | `levels` or `points` | |
| `set_xp_level` | `level` | |
| `teleport` | `dim`, `x`, `y`, `z` | |
| `run_command` | `command` (single line, ≤256) | runs at permission level ≤ 2; the root (`give`, `effect`, …) must be in `automation.commands.allowlist` both in CultAgent and in the mod; saving needs `automation.rules.commands` + `server.console.execute`; every execution is audited |

Placeholders: `{player}` (validated name), `{player_uuid}`, `{rule}`, `{count}`. In
`run_command`, `{player}` is replaced by the UUID, never by the name.

## Failure handling

`on_failure.retry` controls retryable failures (`timeout`, bridge disconnect, `server_not_ready`).
Permanent failures (`unknown_item`, `command_denied`, `invalid`, `insufficient_items`) stop the
execution in `FAILED`; an operator can `automation.executions.retry` it after fixing the cause.
`continue_after_failed_action: true` lets later actions run anyway.

`limits.max_executions_per_minute` is a circuit breaker: when exceeded the rule pauses, an alert
is logged and audited, and an admin re-enables it with `automation.rules.toggle`.

## Editing rules

Every save creates an immutable revision. Changing thresholds, conditions or actions keeps
everyone's progress; changing the trigger subject starts a new baseline (the upsert response says
so). Completed executions are never repeated by an edit: execution ids do not include the
revision. Item ids are checked against the server's item catalog; after a modpack change rules
referencing vanished items become `invalid` with a reason.

## Commands

| Command | Who |
|---|---|
| `automation.rules.list` / `.get` / `.validate` / `.schema` | owner, admin, moderator, chloe |
| `automation.rules.upsert` / `.toggle` | owner, admin (confirmation required when the rule contains `run_command`) |
| `automation.rules.delete`, `automation.progress.reset` | owner, admin (confirmation) |
| `automation.progress.read`, `automation.executions.list`, `automation.events.list` | owner, admin, moderator, chloe |
| `automation.executions.retry` | owner, admin, moderator |
| `automation.executions.cancel` / `.reconcile` | owner, admin (confirmation) |
