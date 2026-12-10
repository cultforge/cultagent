"""Export planner decisions and ledger metrics from one server's automation.db (read-only)."""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import secrets
import sqlite3
from pathlib import Path


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("db", type=Path)
    parser.add_argument("out", type=Path)
    parser.add_argument("--keep-ids", action="store_true", help="do not hash player UUIDs")
    args = parser.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    salt = secrets.token_hex(8)

    def pid(uuid: str) -> str:
        if args.keep_ids:
            return uuid
        return hashlib.sha256(f"{salt}|{uuid}".encode()).hexdigest()[:16]

    conn = sqlite3.connect(f"file:{args.db.as_posix()}?mode=ro", uri=True)
    n = 0
    with (args.out / "decisions.jsonl").open("w", encoding="utf-8") as fh:
        for row in conn.execute(
            "SELECT decision_id, player_uuid, context_json, candidates_json, propensity, "
            "created_at, reward, resolved_at FROM planner_decision ORDER BY created_at"
        ):
            ctx = json.loads(row[2])
            fh.write(json.dumps({
                "decision_id": row[0],
                "player": pid(row[1]),
                "features": ctx.get("features"),
                "explored": ctx.get("explored"),
                "template": ctx.get("template"),
                "difficulty": ctx.get("difficulty"),
                "comfort": ctx.get("comfort"),
                "reward_value": ctx.get("reward_value"),
                "top": json.loads(row[3]),
                "propensity": row[4],
                "created_at": row[5],
                "reward": row[6],
                "resolved_at": row[7],
            }) + "\n")
            n += 1
    minutes = {
        r[0]: float(r[1]) / 60.0
        for r in conn.execute(
            "SELECT player_uuid, value FROM player_metric WHERE metric='playtime_s'"
        )
    }
    with (args.out / "metrics.csv").open("w", newline="", encoding="utf-8") as fh:
        writer = csv.writer(fh)
        writer.writerow(["player", "metric", "count", "minutes"])
        for uuid, metric, value in conn.execute(
            "SELECT player_uuid, metric, value FROM player_metric WHERE metric LIKE '%:%' "
            "AND metric NOT LIKE '%:*' AND metric NOT LIKE '%#n:%'"
        ):
            writer.writerow([pid(uuid), metric, value, round(minutes.get(uuid, 0.0), 2)])
    conn.close()
    print(f"exported {n} decisions to {args.out}")


if __name__ == "__main__":
    main()
