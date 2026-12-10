"""Grid-search planner constants on the closed-loop simulator (pure Python, no sklearn needed).

    python tools/planner_lab/tune.py --players 30 --decisions 100

Prints completion rate in the second half of the run for each (alpha0, epsilon). The target
band is 55-80 %; prefer settings in the band with the lowest variance across seeds.
"""

from __future__ import annotations

import argparse
import itertools
import json
import statistics

from cultagent.automation.planner.simulate import simulate


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--players", type=int, default=30)
    parser.add_argument("--decisions", type=int, default=100)
    parser.add_argument("--seeds", type=int, default=3)
    parser.add_argument("--alphas", default="0.25,0.5,1.0,2.0")
    parser.add_argument("--epsilons", default="0.0,0.05,0.1,0.2")
    args = parser.parse_args()
    results = []
    for alpha0, eps in itertools.product(
        [float(a) for a in args.alphas.split(",")], [float(e) for e in args.epsilons.split(",")]
    ):
        rates = []
        for seed in range(args.seeds):
            out = simulate(seed=seed, players=args.players, decisions=args.decisions,
                           use_model=True, epsilon=eps, alpha0=alpha0)
            rates.append(out["second_half"])
        results.append({
            "alpha0": alpha0,
            "epsilon": eps,
            "completion_mean": round(statistics.mean(rates), 4),
            "completion_sd": round(statistics.pstdev(rates), 4),
            "in_band": all(0.55 <= x <= 0.80 for x in rates),
        })
        print(json.dumps(results[-1]))


if __name__ == "__main__":
    main()
