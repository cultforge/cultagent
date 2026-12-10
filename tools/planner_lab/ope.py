"""Off-policy evaluation of planner decisions from logged propensities.

Logged policy: epsilon-greedy over the LinUCB ranking; each decision row has the chosen
context features, the propensity of the chosen candidate and the delayed reward
(1 completed, 0 expired, -0.25 abandoned).

Estimates:
* on-policy value of the logging policy (mean reward),
* IPS and self-normalised IPS for the greedy (epsilon = 0) target policy: the chosen action is
  the greedy one iff its propensity exceeds epsilon / K (the explored-but-top case included),
* doubly robust with a ridge reward model fitted on the logged contexts.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import numpy as np
from sklearn.linear_model import Ridge


def load(path: Path) -> list[dict]:
    rows = []
    with path.open(encoding="utf-8") as fh:
        for line in fh:
            row = json.loads(line)
            if row.get("reward") is not None and row.get("features"):
                rows.append(row)
    return rows


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("decisions", type=Path)
    parser.add_argument("--epsilon", type=float, default=0.1)
    args = parser.parse_args()
    rows = load(args.decisions)
    if not rows:
        raise SystemExit("no resolved decisions with features")
    x = np.array([r["features"] for r in rows], dtype=float)
    r = np.array([r["reward"] for r in rows], dtype=float)
    p = np.clip(np.array([row["propensity"] for row in rows], dtype=float), 1e-6, 1.0)
    # Greedy target: pi_t(a|x) = 1 if a was the top-ranked candidate. A chosen action was top
    # iff its propensity contains the (1 - epsilon) greedy mass.
    greedy = (p > 1.0 - args.epsilon - 1e-9).astype(float)
    w = greedy / p
    ips = float(np.mean(w * r))
    snips = float(np.sum(w * r) / max(np.sum(w), 1e-9))
    model = Ridge(alpha=1.0).fit(x, r)
    r_hat = model.predict(x)
    # DR with the direct method estimate for the greedy action approximated by r_hat on the
    # logged context (the logged context equals the greedy context whenever greedy == 1).
    dr = float(np.mean(r_hat + w * (r - r_hat)))
    print(json.dumps({
        "decisions": len(rows),
        "logging_policy_value": round(float(r.mean()), 4),
        "completion_rate": round(float((r >= 1).mean()), 4),
        "greedy_share": round(float(greedy.mean()), 4),
        "ips_greedy": round(ips, 4),
        "snips_greedy": round(snips, 4),
        "dr_greedy": round(dr, 4),
    }, indent=2))


if __name__ == "__main__":
    main()
