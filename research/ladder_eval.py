"""Hold-out test of ladder interpolation (research only; not in the serving path).

For every published ladder, each *tight interior* quote (informative, with an
informative quote on both sides) is hidden in turn, as if it had been a wide
quote. The ladder is rebuilt with the serving code (``build_ladder``), and the
interpolated estimate is compared with the hidden quote's midpoint.

Errors are reported in probability points by stat and by neighbour spacing (the
threshold distance between the two neighbours used for the interpolation).

    python research/ladder_eval.py                       # data/fantasy.db (or FANTASY_DB)
    python research/ladder_eval.py --db data/fixture.db --json out.json
"""

from __future__ import annotations

import argparse
import json
import math
import sys
from collections import defaultdict
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend" / "src"))

from fantasy import storage  # noqa: E402
from fantasy.config import estimation  # noqa: E402
from fantasy.markets.ladder import RawPoint, build_ladder  # noqa: E402
from fantasy.projections.context import curve_spec  # noqa: E402

SPACING_BUCKETS = {
    "count": [(0, 1.5, "1"), (1.5, 2.5, "2"), (2.5, 99, "3+")],
    "yards": [(0, 15, "<=15"), (15, 30, "15-30"), (30, 60, "30-60"), (60, 1e9, ">60")],
    "points": [(0, 4, "<=3.5"), (4, 8, "4-7"), (8, 1e9, ">7")],
}


def bucket(stat: str, gap: float) -> str:
    kind = "count" if not (stat.endswith("_yds") or stat in ("team_points", "fantasy_points")) else (
        "points" if stat in ("team_points", "fantasy_points") else "yards")
    for lo, hi, label in SPACING_BUCKETS[kind]:
        if lo <= gap < hi:
            return label
    return "?"


def priors_for(conn, snapshot_id: int) -> dict:
    row = conn.execute("SELECT priors_sha FROM snapshots WHERE snapshot_id=?", (snapshot_id,)).fetchone()
    if row and row["priors_sha"]:
        r = conn.execute("SELECT body FROM inputs WHERE sha=?", (row["priors_sha"],)).fetchone()
        if r:
            return storage.unpack(r["body"])
    return {"league": {}, "position_means": {}}


def evaluate(db: Path) -> dict:
    conn = storage.connect(db)
    max_spread = float(estimation()["quotes"]["max_informative_spread"])
    results = []
    for gid, pub in storage.published_map(conn).items():
        payload = storage.snapshot_payload(conn, pub["snapshot_id"])
        priors = priors_for(conn, pub["snapshot_id"])
        snap_t = datetime.fromisoformat(payload["snapshot_time"])
        for key, lad in payload["ladders"].items():
            stat = lad["stat"]
            pts = [p for p in lad["ladder"]["points"] if p["bid"] is not None or p["ask"] is not None]
            tight = [i for i, p in enumerate(pts)
                     if p["bid"] is not None and p["ask"] is not None and p["ask"] - p["bid"] <= max_spread]
            if len(tight) < 3:
                continue
            try:
                spec = curve_spec(stat, None, priors)
            except (KeyError, TypeError):
                continue
            for j in tight[1:-1]:
                left = max(i for i in tight if i < j)
                right = min(i for i in tight if i > j)
                hidden = pts[j]
                raw = [RawPoint(p["threshold"], None if i == j else p["bid"], None if i == j else p["ask"],
                                p["tickers"], snap_t) for i, p in enumerate(pts)]
                est = next(p for p in build_ladder(raw, snap_t, spec).points if p.threshold == hidden["threshold"])
                if est.estimate is None:
                    continue
                truth = (hidden["bid"] + hidden["ask"]) / 2
                gap = pts[right]["threshold"] - pts[left]["threshold"]
                results.append({
                    "game_id": gid, "ladder": key, "stat": stat, "threshold": hidden["threshold"], "gap": gap,
                    "spacing": bucket(stat, gap), "truth": truth, "estimate": est.estimate,
                    "error": est.estimate - truth,
                    "within_quote": hidden["bid"] - 1e-9 <= est.estimate <= hidden["ask"] + 1e-9,
                })
    return summarize(results)


def summarize(results: list[dict]) -> dict:
    groups: dict[tuple[str, str], list[dict]] = defaultdict(list)
    for r in results:
        groups[(r["stat"], r["spacing"])].append(r)
        groups[(r["stat"], "all")].append(r)
        groups[("ALL", "all")].append(r)

    def stats(rs: list[dict]) -> dict:
        e = [r["error"] for r in rs]
        return {"n": len(rs), "mae_pp": 100 * sum(abs(x) for x in e) / len(e), "bias_pp": 100 * sum(e) / len(e),
                "rmse_pp": 100 * math.sqrt(sum(x * x for x in e) / len(e)),
                "within_quote": sum(r["within_quote"] for r in rs) / len(rs)}
    return {"groups": {f"{s}|{b}": stats(rs) for (s, b), rs in sorted(groups.items())}, "holdouts": results}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--db", default=str(storage.DEFAULT_DB))
    ap.add_argument("--json", help="write all hold-outs and summaries to this file")
    args = ap.parse_args(argv)
    out = evaluate(Path(args.db))
    if not out["holdouts"]:
        print("No ladders with three or more tight quotes in the published snapshots.")
        return 1
    print(f"{'stat':<16}{'spacing':<10}{'n':>6}{'MAE pp':>9}{'bias pp':>9}{'RMSE pp':>9}{'in quote':>10}")
    for k, s in out["groups"].items():
        stat, sp = k.split("|")
        print(f"{stat:<16}{sp:<10}{s['n']:>6}{s['mae_pp']:>9.2f}{s['bias_pp']:>9.2f}{s['rmse_pp']:>9.2f}"
              f"{s['within_quote']:>10.0%}")
    if args.json:
        Path(args.json).write_text(json.dumps(out, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
