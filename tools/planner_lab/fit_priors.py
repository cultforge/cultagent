"""Fit per-subject rate priors (units per active minute) with scikit-learn's PoissonRegressor.

count_pm ~ Poisson(minutes_p * exp(w . x_m)), x_m = [family one-hot, log value(m), subject
one-hot for subjects with enough data]. Output: PRIOR_RATE-compatible JSON.
"""

from __future__ import annotations

import argparse
import json
import math
from pathlib import Path

import pandas as pd
from sklearn.linear_model import PoissonRegressor

from cultagent.automation.planner.base_values import MINEABLE, MOBS
from cultagent.automation.planner.valuation import compute_valuation

FAMILIES = ("item_collected", "block_broken", "entity_killed", "item_crafted", "item_smelted")
MIN_ROWS_PER_SUBJECT = 5


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("metrics_csv", type=Path)
    parser.add_argument("out_json", type=Path)
    parser.add_argument("--alpha", type=float, default=1e-3)
    args = parser.parse_args()

    df = pd.read_csv(args.metrics_csv)
    df = df[df["minutes"] >= 10]
    df["family"] = df["metric"].str.split(":", n=1).str[0]
    df = df[df["family"].isin(FAMILIES)].copy()
    df["subject"] = df["metric"].str.split(":", n=1).str[1]
    valuation = compute_valuation({}, [])

    def value(row: pd.Series) -> float:
        if row.family == "entity_killed":
            return MOBS.get(row.subject, (0, None, 1.0, 8.0))[3]
        item = MINEABLE.get(row.subject, row.subject) if row.family == "block_broken" else (
            row.subject
        )
        return max(valuation.value(item), 0.5)

    df["log_value"] = df.apply(lambda r: math.log(value(r)), axis=1)
    common = df["metric"].value_counts()
    common = set(common[common >= MIN_ROWS_PER_SUBJECT].index)
    x = pd.get_dummies(df["family"]).astype(float)
    x["log_value"] = df["log_value"]
    subjects = pd.get_dummies(df["metric"].where(df["metric"].isin(common), "other"))
    x = pd.concat([x, subjects.astype(float)], axis=1)
    y = df["count"].to_numpy(dtype=float) / df["minutes"].to_numpy(dtype=float)
    model = PoissonRegressor(alpha=args.alpha, max_iter=1000)
    model.fit(x.to_numpy(), y, sample_weight=df["minutes"].to_numpy(dtype=float))

    out = {}
    for metric in sorted(common):
        row = x[df["metric"] == metric].iloc[[0]].to_numpy()
        out[metric] = round(float(model.predict(row)[0]), 5)
    args.out_json.write_text(json.dumps(out, indent=2, sort_keys=True), encoding="utf-8")
    score = model.score(x.to_numpy(), y)
    print(f"wrote {len(out)} priors to {args.out_json} (D^2 score {score:.3f})")


if __name__ == "__main__":
    main()
