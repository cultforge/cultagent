# Operating automation

## Where things live

| Path | Contents |
|---|---|
| `<data_dir>/automation/<server_id>/automation.db` (+ `-wal`, `-shm`) | events (30 days), ledger, rules and revisions, executions, missions, planner state |
| `<data_dir>/automation/<server_id>/bridge-endpoint.json` | per-launch port and token (rewritten on every start; never copy it) |
| `<data_dir>/automation/guild_missions.json` | last applied guild mission version |
| `<data_dir>/automation/_archive/<server_id>-<ts>/` | databases of deleted servers |
| `<server>/mods/cultbridge-1.0.0.jar` | installed and verified by CultAgent at every start; do not edit |
| `<server>/world/data/cultbridge_world.dat`, `<server>/cultbridge/outbox/` | the mod's `world_id` and its unacknowledged event outbox (capped; overflow becomes a gap) |
| player `.dat` files (`ForgeData.PlayerPersisted.cultbridge.m`) | per-player reward markers (pruned after 30 days, at most 512 per player) |

## Configuration (`config.yaml`)

```yaml
automation:
  enabled: true                 # agent-wide kill switch (servers still opt in one by one)
  bridge: { handshake_timeout_s: 5, connect_grace_s: 120, max_frame_bytes: 262144, max_frames_per_s: 50 }
  storage: { event_retention_days: 30, synchronous: FULL }
  executor: { max_inflight_per_server: 16, action_deadline_s: 10, force_player_save_on_reward: true }
  commands: { permission_level: 2, allowlist: [give, effect, xp, tp, title, tellraw, playsound, particle, summon, clear, advancement] }
  missions: { max_active_per_player: 3, max_offers_per_day: 6, guild_source: approve,
              allow_cloud_commands: false, reward_over_cap: approve, reward_value_cap: 4096 }
  planner: { enabled: true, cpu_budget_pct: 2.0, snapshot_interval_s: 600, epsilon: 0.1,
             decision_interval_s: 1800 }
```

Per server (stored in the server record's `metadata.automation`, changed with
`automation.configure`): `enabled` (default **false**), `planner`, `guild_missions`.

## Kill switches

| Scope | How | Effect |
|---|---|---|
| Everything | `automation.enabled: false` + restart CultAgent | No listener, no runtimes; jars are removed at each server's next start |
| One server | `automation.configure enabled=false` | Runtime stops now; jar removed at next start |
| One rule | `automation.rules.toggle` | Pending executions of the rule are cancelled |
| Planner | `planner.enabled: false` or `automation.planner.configure` / per-server `planner=false` | No new planner missions; open ones finish normally |
| Guild missions | `automation.missions.policy guild_source=off` or per-server `guild_missions=false` | Guild missions withdrawn locally |

## Backups and restores

* **Back up the automation database together with the world.** Use SQLite's online backup
  (`sqlite3 automation.db ".backup automation-backup.db"`) or stop CultAgent and copy the
  three files. A plain copy of a running database can be inconsistent.
* **World restored from an older backup** (or a crash lost the last save): CultBridge's
  `world_id` stays the same but game time goes backwards, so CultAgent logs and audits
  `world_rollback_detected`. Nothing is re-issued automatically. Run
  `automation.executions.reconcile` (owner/admin, confirmation): CultAgent asks the mod which
  reward markers exist for online players and re-delivers exactly the rewards the rollback
  erased. Players who are offline are checked when you run it again later.
  Only rewards from the last 29 days (and at most the newest 500 per player) are checked, because
  the mod prunes older markers; restoring a world older than that cannot be reconciled
  automatically.
* **Database restored from an older backup** but the world is current: executions created after
  the backup are missing from the database. Their markers are still in the player files, so a
  re-issued execution answers `already_applied` instead of paying twice.
* **World copied to a new server:** the new server has its own database; the copied markers
  prevent rule rewards that were already delivered from being delivered again.

## Event gaps

If the mod's queue overflows or its outbox is lost, it sends a `gap` frame instead of the
events. Status shows `event_gap:<reason>`. On the next snapshot of each online player
(immediately during maintenance), CultAgent compares vanilla statistics (`picked_up`, `mined`,
`crafted`, `killed`) with its ledger and credits the missing amount; the credit is audited as
`automation.gap_reconciled`. Activities without vanilla statistics (e.g. smelting) cannot be
recovered.

## Upgrading

* CultAgent ships the jar and its sha256 in `automation/bridge_assets/`. At each server start the
  installed jar is checked; a different `cultbridge-*.jar` is replaced. A newer mod with an
  older CultAgent is rejected at handshake (`proto_unsupported`) and the server keeps running.
* Database migrations run automatically on open (`PRAGMA user_version`). Keep a backup before
  upgrading CultAgent; there are no down-migrations.
* After changing mods, CultBridge sends new catalog hashes; rules referencing vanished items
  become `invalid` with a reason and the planner revalues items.

## Retention and size

Raw events are pruned after `event_retention_days` (hourly check). Ledger counters, executions,
missions and planner decisions are kept. A busy server produces roughly 10–50 MB of events per
month before pruning.
