# Troubleshooting automation

Start with `automation.status` for the server (`GET /v1/servers/<id>/automation`). The
`bridge.state` and `state_reason` fields say what is wrong.

| State / reason | Meaning | What to do |
|---|---|---|
| `unsupported: requires forge 1.20.1 (got …)` | Loader or version is not Forge 1.20.1 | Automation only supports Forge 47.x on 1.20.1 |
| `disabled` | Automation not enabled for this server | `automation.configure enabled=true`, then restart the server |
| `waiting_for_bridge` | Server starting, or not started since enabling | Wait for the server to finish loading |
| `degraded: bridge_not_connected` | Server running for 120 s without a handshake | See "Bridge never connects" |
| `server_<reason>` | Server stopped or crashed; actions resume on reconnect | Nothing (crash-watch restarts it if enabled) |
| `world_rollback_detected` | World game time went backwards (backup restored, crash before save) | Run `automation.executions.reconcile` while affected players are online |
| `event_gap:queue_full` / `outbox_cap` / `outbox_lost` | The mod could not deliver some events | Usually self-healing: the next snapshot credits the shortfall from vanilla statistics (audited as `automation.gap_reconciled`) |

## Bridge never connects

1. Check that `mods/cultbridge-1.0.0.jar` exists in the server folder. If `status.bridge_jar`
   shows an error, the CultAgent install is incomplete (the bundled jar is missing or its sha256
   does not match the manifest).
2. Look in the server log for `CultBridge` lines:
   * `CULTBRIDGE_ENDPOINT_FILE not set, staying dormant` — the server was not started by CultAgent (for
     example started by hand). Start it from CultAgent.
   * `rejected by CultAgent: bad_token` / `server_mismatch` — the endpoint file is stale (copied server
     folder, or CultAgent restarted while a different instance runs). Restart the server from
     CultAgent.
   * `rejected by CultAgent: pid_mismatch` — the connection did not come from the process CultAgent started
     (a wrapper script that detaches, or a second server sharing the folder).
   * `rejected by CultAgent: proto_unsupported` — the mod is newer than CultAgent; update CultAgent.
3. Another mod or a firewall that blocks loopback connections from Java can prevent the
   connection. CultAgent only listens on `127.0.0.1`.

## A player did not get a reward

* `automation.executions.list` with `player=<uuid>` shows every execution and its state:
  * `DEFERRED` with `player_offline` — delivered when the player joins.
  * `DEFERRED` with `inventory_full` — the player got a chat message; delivered when space frees
    (checked on join and every minute), or change the rule's `on_full`.
  * `RETRY_WAIT` — a retryable failure (timeout, server not ready); retried with backoff.
  * `FAILED` with `unknown_item` / `command_denied` / `insufficient_items` / `invalid` — fix
    the rule, then `automation.executions.retry`.
  * `CANCELLED` — the rule was disabled or an admin cancelled it.
* No execution at all: check `automation.progress.read` for the player. Pickups in creative or
  spectator mode, items dropped by players and items dropped by rewards never count.
  Progress counts from the moment the rule was activated (`baseline: rule_start`).
* `circuit_breaker` alert: the rule fired more than `max_executions_per_minute`; it was paused.
  Fix the rule and re-enable it with `automation.rules.toggle`.

## Missions

* A guild mission is missing: it only runs on the guild server's **primary** host, and only
  when `guild_source` is not `off`. With the default `approve`, it waits in `pending_approval`
  (`automation.missions.list`) until an owner/admin runs `automation.missions.approve`.
  `status.guild.capability: unsupported` means the cloud does not offer guild missions yet.
* Players see no planner missions: check `automation.planner.status` (`disabled_reason`,
  `last_error`), the per-server `planner` preference and the daily offer limit (6 per player).

## Collecting diagnostics

`automation.status`, `automation.executions.list`, `automation.events.list` (last events) and
the server's `logs/latest.log` lines containing `CultBridge` are usually enough. Never send the
`bridge-endpoint.json` file: it contains the per-launch token.
