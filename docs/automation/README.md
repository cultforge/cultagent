# CultAgent automation (Forge 1.20.1)

CultAgent can watch what players do on a Forge 1.20.1 server and react to it: rewards for
milestones ("collect 30 cobblestone, get five stone tools"), player missions (local, from your
guild on guilds.cultforge.com, or generated per player by the local Mission Planner).

It works through **CultBridge**, a small server-side Forge mod that CultAgent installs and
manages for you. Players do not need any client mod.

| Document | What it covers |
|---|---|
| [architecture.md](architecture.md) | Components, data flow, exactly-once rewards |
| [rules.md](rules.md) | Rule language reference (triggers, conditions, actions) |
| [missions.md](missions.md) | Missions, `/missions`, guild missions and the cloud contract |
| [planner.md](planner.md) | Mission Planner: valuation, difficulty, learning, budgets |
| [security.md](security.md) | Threat model, permissions, what is audited |
| [operations.md](operations.md) | Backup/restore, rollback and reconcile, data locations |
| [troubleshooting.md](troubleshooting.md) | Bridge not connecting, `degraded` reasons, deferred rewards |
| [protocol.md](protocol.md) | Bridge wire protocol v1 (for mod developers) |
| [spikes.md](spikes.md) | Phase 0 spike results |

## Quick start

1. Create (or pick) a server with loader **forge** and Minecraft **1.20.1**.
2. Enable automation for it (owner or admin):

   ```bash
   curl -s http://127.0.0.1:8720/v1/command -H "Content-Type: application/json" \
        -d '{"command":"automation.configure","params":{"server_id":"<id>","enabled":true}}'
   ```

   (the local API only accepts JSON from the same machine; see [security.md](security.md)).
3. Start the server. CultAgent copies `mods/cultbridge-1.0.0.jar` into the server (verified by
   sha256), writes a per-launch endpoint file and starts the bridge. Within a few seconds
   `automation.status` shows `bridge.state: connected`.
4. Add the example rule:

   ```bash
   python -c "import json,sys; print(json.dumps({'command':'automation.rules.upsert',
     'params':{'server_id':'<id>','rule':open(sys.argv[1]).read()}}))" \
     docs/automation/examples/stone_age.yaml |
   curl -s http://127.0.0.1:8720/v1/command -H "Content-Type: application/json" -d @-
   ```

   `params.rule` accepts the YAML text or the equivalent JSON object. The same call is
   available as `POST /v1/servers/<id>/automation/rules` and from the cloud and sidecars
   (same permissions, same audit).

5. Pick up 30 cobblestone in survival. The five stone tools arrive once, even if the server
   or CultAgent crashes in between.

Disable at any time with `enabled=false`: the jar is removed on the next start and nothing else
changes. The agent-wide kill switch is `automation.enabled: false` in `config.yaml`.

## Requirements and limits

* Forge 1.20.1 (Forge 47.x) dedicated servers only. Other loaders and versions show
  `unsupported: requires forge 1.20.1` in status.
* Automation data lives in `<data_dir>/automation/<server_id>/automation.db` (SQLite), outside the
  server directory. Keep the data directory on a local disk (not a network share).
* Nothing leaves the machine except, for guild missions, mission progress facts (player UUID and
  name, counts, timestamps) sent to api.cultforge.com.
