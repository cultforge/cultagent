# Planner lab (offline only)

Offline tooling for the Mission Planner (plan §5.3.4, Phase 6e). **Nothing here is imported by
CultAgent at runtime**; the runtime planner is pure Python and a test
(`tests/automation/test_planner_budget.py`) asserts it never imports numpy/scikit-learn.

Install the extra (from the repo root):

```bash
pip install -e ".[dev,planner-lab]"
```

| Script | What it does |
|---|---|
| `export.py <automation.db> <out_dir>` | Copies decisions (`planner_decision`) and ledger rates (`player_metric`) out of a server's `automation.db` into `decisions.jsonl` / `metrics.csv`. Read-only (opens the DB with `mode=ro`). Player UUIDs are replaced by salted hashes unless `--keep-ids`. |
| `fit_priors.py <metrics.csv> <priors.json>` | Fits per-subject rate priors with `sklearn.linear_model.PoissonRegressor` (count ~ exposure minutes, features: family one-hot + log item value) and writes a `PRIOR_RATE`-compatible JSON (`{"item_collected:minecraft:oak_log": 3.1, …}`) to paste into `planner/base_values.py`. |
| `ope.py <decisions.jsonl>` | Off-policy evaluation from logged propensities: value of the logging policy, IPS / self-normalised IPS estimate of the greedy (ε = 0) policy, and a doubly-robust estimate using a ridge reward model on the logged context features. |
| `tune.py` | Grid search of `alpha0` × `epsilon` (and optionally the comfort-controller steps) on the closed-loop simulator (`cultagent.automation.planner.simulate`); prints completion rate (target band 55-80 %) and regret proxy. |

Outputs are JSON constants that are reviewed and copied into the runtime modules by hand; the
runtime never reads lab output files.

Privacy: exports contain gameplay facts only (counts, timestamps, decision features). Inventory
snapshots are not exported.
