# Automation security

Automation turns player activity into rewards, so its first job is to make sure nobody but the
real server can claim that activity, and that rewards and commands only come from people who
are allowed to define them.

## Threats and mitigations

| Threat | Mitigation |
|---|---|
| A web page or another local program drives the local API (`127.0.0.1:8720`) | `LocalOriginGuard` (`src/cultagent/web/security.py`): `Host` must be the loopback listener, a present `Origin` must be the same loopback origin, writes must be `application/json`, and the panel WebSocket rejects foreign origins. Blocks DNS rebinding and cross-site form posts. Non-browser clients (CLI, sidecars, curl) are unaffected. |
| A fake bridge injects events to earn rewards | Separate listener on an ephemeral loopback port, path `/bridge/v1`. A per-launch 256-bit token (`cbt_…`) compared with `hmac.compare_digest` and bound to one `server_id`. The token lives only in `<data_dir>/automation/<server_id>/bridge-endpoint.json` (outside the server directory); the server gets just the file *path* in `CULTBRIDGE_ENDPOINT_FILE`. The peer's TCP connection must belong to the managed server process or one of its descendants (`psutil`); requests with any `Origin` header, from non-loopback peers, on other paths, or that do not say hello within 5 s are closed. |
| Token leakage | Never in environment variables, never logged; `bridge_token` is a `SECRET` key in `VisibilityFilter` (redacted in status and command output; covered by a test). |
| Hostile frames | Strict Pydantic models with unknown fields rejected; 256 KiB frame cap (close 1009); 50 frames/s (close 1008); bounded strings and counts. An event can only increase counters: no frame can choose an action, a command, an item or a code path. |
| Rule authors escalate privileges | Rules with `run_command` need `automation.rules.commands` **and** `server.console.execute` on that server, require confirmation, and must use allowlisted roots. The mod runs them at permission level ≤ 2 and enforces its own allowlist even if CultAgent is compromised. Placeholders are validated; commands receive UUIDs, never names. |
| Cloud missions as an escalation path | Guild missions may only use typed rewards (`give_items`, `add_xp`, `message`). `run_command` needs the owner's `allow_cloud_commands` (default off). Rewards are checked against the denylist, the item catalog and a value cap; by default guild missions need owner/admin approval, bound to the reward bundle. `automation.configure` cannot change these: only `automation.missions.policy` (owner, confirmation) can. |
| Runaway rules or loops | Per-rule circuit breaker (`max_executions_per_minute`); reward drops are tagged so they never count as collected. |
| Model tampering | Planner parameters are JSON numbers in SQLite; nothing is unpickled. |
| Cross-server leakage | One SQLite database, one token and one runtime per server; tokens are bound to their server id; tests cover cross-server tokens and isolation. |

Known limitation: on Windows the endpoint file inherits the ACL of the data directory in the
user's profile (other local administrators can read it), and the peer-PID check needs the
server process to be one CultAgent started. A server still running from before a CultAgent
restart reconnects using the rewritten endpoint file.

## Permissions

| Command | owner | admin | moderator | chloe | Confirmation |
|---|---|---|---|---|---|
| `automation.status`, `.rules.list/get/validate/schema`, `.progress.read`, `.executions.list`, `.events.list`, `.missions.list`, `.planner.status`, `.economy.read` | ✓ | ✓ | ✓ | ✓ | |
| `automation.configure`, `.rules.upsert/toggle` | ✓ | ✓ | | | when the rule has `run_command` |
| `automation.rules.commands` (capability) | ✓ | ✓ | | | |
| `automation.rules.delete`, `.progress.reset`, `.executions.cancel/reconcile` | ✓ | ✓ | | | ✓ |
| `automation.executions.retry` | ✓ | ✓ | ✓ | | |
| `automation.missions.upsert/assign/withdraw/approve`, `.planner.configure/run` | ✓ | ✓ | | | |
| `automation.economy.override` | ✓ | ✓ | | | ✓ |
| `automation.missions.policy` | ✓ | | | | ✓ |

The same commands work from the CLI, the local API, sidecars and the cloud, with identical
authorization (everything goes through `app.dispatch`).

## Audit (`audit.jsonl`)

Recorded: every rule, mission and policy change (actor, server, id, revision, definition
sha256 — never the full body); every `run_command` execution (`actor_id =
"automation:<rule>@r<rev>"`); manual retries, cancels and reconciles; world rollbacks; circuit
breaker trips; gap reconciliation credits; guild mission syncs; planner configuration and economy
overrides; bridge authentication failures (rate-limited). Routine `give_items` history stays in
the per-server SQLite database.
