# Mission Planner

The Mission Planner generates personal missions for players on one server, using that server's
own economy: what items are worth on this modpack, how fast this player actually gathers, mines
and fights, how dangerous the world is, and how rare a reward should be. It runs inside
CultAgent, in pure Python, inside a small CPU budget, and it can be switched off at any time
without affecting rules or guild missions.

Code: `src/cultagent/automation/planner/`. Offline tooling: `tools/planner_lab/`.

## Turning it on and off

| Switch | Effect |
|---|---|
| `automation.enabled: false` (config) | Everything automation-related is off. |
| `automation.planner.enabled: false` (config or `automation.planner.configure enabled=false`) | Planner off on every server; rules and guild/local missions keep working. |
| `automation.configure server_id=… planner=false` | Planner off on one server. |

The switches are checked on every planner action, so a change takes effect immediately; the
planner also drops its extra event subscriptions when disabled.

## What happens, step by step

1. **Valuation** (`valuation.py`, only when the modset changes). Vanilla raw materials have
   curated seed values (cobblestone 1, oak log 4, coal 16, raw iron 32, diamond 1024, ancient
   debris 4096, …). Every recipe the mod exported (plus a small built-in vanilla set) is relaxed
   to a fixed point: `value(output) = min over recipes of 1.05 × (Σ cheapest ingredient + process
   cost − remainders) / count`, at most 50 passes; `min` makes cycles (ingot ↔ block) harmless.
   Modded raw materials and gems get a seed from their tags (`forge:raw_materials`,
   `forge:gems`), so what is made from them has a price too. Recipes the bridge shows only one
   step of (Create's sequenced assembly) are left out.
   Items with no seed and no recipe path get `rarity_base[Forge rarity] × scarcity` and are marked
   `fallback` (never used as rewards unless allowed). Owner overrides win. Rarity tier is the
   higher of the Forge rarity and the value percentile (`<p50` common, `p50–p80` uncommon,
   `p80–p95` rare, `p95–p99` epic, `≥p99` legendary). Values are cached in `item_value`.
2. **Player context** (`service.py`). Ledger metrics, vanilla statistics from the last
   `player_snapshot` (so history from before automation counts), inventory worth (inventory,
   armour, offhand, ender chest; enchantments and durability included), progression tier 0–5
   (best tool/armour, key advancements, dimensions visited), deaths per hour, sessions in the last
   7 days, recent missions and outcomes.
3. **Effort** (`effort.py`, `generator.py`). Rate per active minute
   `max((C + 30·λ_server)/(T + 30), skill · λ_server)` where `skill` is the player's overall speed
   relative to the server (see "Deviations"). Expected effort `E = N / rate`; risk `ρ` from world
   difficulty (peaceful 0.8 … hard 1.35, hardcore ×1.5), local difficulty, dimension (nether 1.4,
   end 1.6), mob danger and the player's death rate. Difficulty `D = E · ρ`.
4. **Candidates** (`generator.py`): gather N items, mine N blocks, kill N mobs, craft/smelt N
   items, reach an XP level, enter the Nether/End. Feasibility: item exists in this modset, is
   not denylisted, the player's tools can get it and it is at most 2 tiers beneath them, the
   player has been to its dimension, they do not already hold that many (or a full stack), and it
   is not about the same item as the last 6 missions. On peaceful nothing asks for hostile mobs
   or their drops; farm animals are for tiers 0–1. Craft/smelt objectives must be made by hand or
   in a furnace (the bridge reports nothing else), trace back to raw materials the player can
   reach, and be good for something (`craft_table`): better gear, a tool, a staple
   (`CRAFT_GOALS`), a part of at least 4 kinds of things, or a machine with 3 or more different
   ingredients. Their effort is the time to get the materials. Quantities fit the use (one tool,
   4 chests, 64 torches, whole crafting batches; never above 128). Quantities are generated around the comfort target `D*`; only
   candidates with `0.5·D* ≤ D ≤ 2·D*` survive; at most 200 are scored.
5. **Policy** (`policy.py`): LinUCB on a 22-feature context (tier, tier gap, worth and its
   percentile, playtime, sessions, death rate, XP level, world/local difficulty, dimension,
   template family, `log D`, `log D/D*`, reward budget and rarity cap, window length, past
   completion rate). `score = θ·φ + α·√(φᵀA⁻¹φ)`, `α = α₀/√(1+n/200)`; `A⁻¹` is updated with
   Sherman–Morrison. Selection is ε-greedy (ε = 0.1) over the UCB ranking and the propensity of
   every choice is stored for offline evaluation.
6. **Reward** (`rewards.py`): budget `B = β·E·ρ·tier_scale[tier]` clamped to
   `[4, B_max(tier)]`, where `β` is the median value collected per active minute on this server.
   Rarity cap `min(tier cap, difficulty cap(D/D*))`: stone tier never above uncommon, epic only for
   hard missions at tier ≥ 4, legendary never from the planner. Need-aware utility
   `v / (1 + owned/max_stack)` (×1.5 for the next-tier tool/armour piece the player lacks), varied a little per mission; never the objective's own item, its
   ingredients or its products, gear no better than the player's, or decoration; greedy
   fill to `[0.8·B, 1.1·B]` with at most 4 distinct items; XP levels as a fallback.
7. **Economy guard**: per-player daily cap = 15 % of the median inventory worth of active players
   (floor 64), counting rewards issued today plus open offers; if reward value issued per day
   exceeds 5 % of the total tracked worth, `β` is scaled down proportionally.
8. **Offer** — the mission document (§5.1 format, `source: planner`, `assignment: auto`, window
   24–72 h) goes to the missions service, with an explanation in `meta.explain` (comfort target,
   rate, risk, budget, rarity cap, the top 5 candidates and their scores).
9. **Learning** — when the mission resolves the model is updated with reward 1 (completed),
   0 (expired) or −0.25 (abandoned), the comfort target moves (see below) and completed reward
   value is recorded in `reward_issued`. Resolution is idempotent per decision.

When it runs: on player join, after a mission resolves, and every `decision_interval_s`
(default 30 min) for online players with free slots (max 3 active missions, max 6 offers per
day per player).

## Resource budget

* CPU: token bucket of `cpu_budget_pct` (default 2 %) of one core over 60 s, charged with
  `time.process_time()` spent in planner code only; planner work yields to the event loop at
  least every ~5 ms and waits when the bucket is empty. No threads or processes.
* A decision for one player with 200 candidates takes a few milliseconds; the budget test runs
  100 players × 200 candidates well inside one minute's budget.
* SQLite access goes through the automation store (writer thread / read-only readers).
* No numpy/scikit-learn at runtime (tested); they are used only in `tools/planner_lab`.

## Commands

| Command | Role (default) | Notes |
|---|---|---|
| `automation.planner.status` | read roles | Settings, kill-switch reason, budget, valuation, counters, recent decisions, completion rate. |
| `automation.planner.configure` | admin | Agent-wide: `enabled`, `cpu_budget_pct`, `epsilon`, `alpha0`, `decision_interval_s`, `snapshot_interval_s`. Audited. |
| `automation.planner.run` | admin | Plan now for all online players or `player=<uuid>`. Audited. |
| `automation.economy.read` | read roles | Item values, method, rarity, thresholds, β, daily cap, overrides, lists, issued value by day. |
| `automation.economy.override` | admin (role templates), HIGH_RISK (confirm) | `item` + `value` (null clears) and/or `allow` / `deny` / `allow_fallback` lists. Audited (ids and numbers only). |

## Deviations from the plan (§5.3) and why

* **Comfort target controller.** The plan's `D* = geometric mean of the last 5 completed × 1.1`
  shrinks when the policy prefers easier candidates (which a completion-reward bandit does), and
  missions then drift to trivial. `D*` is now a staircase: ×1.1 per completion, ×0.85 per expiry
  (twice in a row: ×0.85²), ×0.8 per abandon, capped at 2.5× the geometric mean of recent
  completed difficulties. Its equilibrium is ≈ 63–70 % completion, inside the 55–80 % target;
  the simulator converges to ~0.70 for both the LinUCB and heuristic policies.
* **Rate estimate.** The plan's per-metric EB rate `(C + Kλ)/(T + K)` uses total active minutes
  `T`, so for activities a player rarely does it tends to 0 and objectives look much harder
  than they are. The planner uses `max(EB rate, skill · λ_server)`, with `skill` the player's
  overall speed relative to the server (EB over all counted activities, clamped 0.25–4).
* **Reward features before reward selection.** Following the plan's pipeline order, the policy
  scores candidates with the provisional budget and rarity cap; the reward bundle is built only
  for the chosen candidate (falling back down the ranking if nothing affordable fits).
* **Seeds and defaults are Python constants** (`base_values.py`) instead of
  `base_values.json`/`defaults.json`, so the Nuitka build needs no extra data files.

## Offline lab

See `tools/planner_lab/README.md`: export decisions, fit rate priors (PoissonRegressor),
off-policy evaluation (IPS / SNIPS / DR), and simulator-based tuning of α₀ and ε.
