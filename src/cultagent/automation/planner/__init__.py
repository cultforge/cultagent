"""Mission Planner (plan §5.3): local, budgeted, explainable mission generation.

Pure Python at runtime (no numpy/scikit-learn; those live in ``tools/planner_lab`` only).

* :mod:`.valuation`  — modpack-aware item values, rarity tiers, inventory worth (§5.3.2)
* :mod:`.effort`     — empirical-Bayes rates, effort, risk, comfort target, tier (§5.3.3)
* :mod:`.generator`  — templates x catalog -> feasible candidates (§5.3.4)
* :mod:`.policy`     — LinUCB with Sherman-Morrison updates, epsilon-greedy logging (§5.3.4)
* :mod:`.rewards`    — budget, rarity caps, need-aware bundles, economy guard (§5.3.5)
* :mod:`.budget`     — CPU token bucket + cooperative yields (§5.3.6)
* :mod:`.engine`     — one decision for one player, with an explanation
* :mod:`.service`    — per-server PlannerService (scheduler, persistence, kill switch)
* :mod:`.api`        — ``automation.planner.*`` / ``automation.economy.*`` commands
"""
