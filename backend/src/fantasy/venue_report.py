"""ProphetX contribution report: Kalshi + Polymarket vs all three venues on the same pregame snapshots.

    python -m fantasy.venue_report [--db data/fantasy.db] [--run RUN_ID] [--platform espn --reception ppr]

For each game published by the chosen refresh run (default: the latest successful one), both versions
are rebuilt from the run's stored quotes, at the snapshot time, with the cross and conflict decisions
that run recorded. Nothing is fetched and nothing is written. The report lists games scanned, usable
ProphetX lines by stat, thresholds added / tightened / unchanged, conflicts and how they were decided,
settlement and matching exclusions, player fantasy-point deltas and a few example thresholds. It tells
apart "ProphetX not configured or unreachable" from "configured, but zero usable coverage".
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from datetime import datetime
from pathlib import Path
from typing import Any

from . import storage
from .config import preset
from .markets.combine import POLYMARKET, PROPHETX, Resolution
from .markets.identity import RosterIndex
from .projections.context import QuoteBook
from .projections.engine import build_game_snapshot
from .projections.scoring import score_subject


def _resolutions(conn, run_id: int) -> dict[str, dict[tuple, Resolution]]:
    out: dict[str, dict[tuple, Resolution]] = {}
    for r in conn.execute("SELECT * FROM quote_conflicts WHERE run_id=? AND cleared=0", (run_id,)):
        body = json.loads(r["body"] or "{}")
        key: tuple = (r["stat"], r["subject"], float(r["threshold"]))
        if r["other_venue"] == PROPHETX:
            key = (*key, PROPHETX)
        out.setdefault(r["game_id"], {})[key] = Resolution(
            r["winner"], r["basis"], r["side"], r["kalshi_depth"], r["other_depth"], r["reason"] or "", True,
            body.get("base_venue", "kalshi"), r["other_venue"], body.get("depth_unit"))
    return out


def report(conn, run_id: int | None = None, platform: str = "espn", reception: str = "ppr",
           roster_rows: list[dict[str, Any]] | None = None, samples: int = 6) -> dict[str, Any]:
    run = conn.execute("SELECT * FROM refresh_runs WHERE status='ok' " + ("AND run_id=? " if run_id else "") +
                       "ORDER BY run_id DESC LIMIT 1", (run_id,) if run_id else ()).fetchone()
    if run is None:
        return {"error": "no successful refresh run"}
    stats = json.loads(run["stats"] or "{}")
    px_stats = stats.get("prophetx") or {}
    st = conn.execute("SELECT * FROM source_status WHERE source='prophetx'").fetchone()
    out: dict[str, Any] = {"run_id": run["run_id"], "run_started": run["started_at"], "preset": f"{platform}/{reception}"}
    if not px_stats.get("enabled"):
        out["prophetx"] = "unavailable: " + (px_stats.get("reason") or (st["message"] if st else "never configured"))
    elif px_stats.get("errors") and not px_stats.get("events"):
        out["prophetx"] = "unavailable: " + "; ".join(px_stats["errors"][:3])
    else:
        out["prophetx"] = f"configured: {px_stats.get('events', 0)} events, {px_stats.get('usable', 0)} usable lines"
    if roster_rows is None and stats.get("roster_sha"):
        roster_rows = storage.load_input(conn, stats["roster_sha"])
    if roster_rows is None:
        out["error"] = "this run has no stored roster; pass --roster roster.json"
        return out
    roster = RosterIndex(roster_rows)
    pr = preset(platform, reception)
    res_all = _resolutions(conn, run["run_id"])
    tickers = {r[0] for r in conn.execute("SELECT DISTINCT ticker FROM quote_observations WHERE run_id=?",
                                          (run["run_id"],))}
    snaps = conn.execute("SELECT s.* FROM snapshots s WHERE s.run_id=? ORDER BY s.game_id", (run["run_id"],)).fetchall()
    games = {g["game_id"]: g for g in storage.games_for(conn, run["season"], run["week"])}
    th: Counter = Counter()
    by_stat: Counter = Counter()
    excluded: Counter = Counter(px_stats.get("excluded") or {})  # counted at collection (no quote is stored)
    deltas, examples = [], []
    matches = 0
    for s in snaps:
        g = games.get(s["game_id"])
        priors = storage.load_input(conn, s["priors_sha"]) if s["priors_sha"] else None
        if g is None or priors is None:
            continue
        at = datetime.fromisoformat(s["snapshot_time"])
        cs = [c for c in storage.load_contracts(conn, [g["game_id"]]) if c.ticker in tickers]
        display = {c.ticker: c.display for c in cs}
        for c in cs:
            if c.venue == PROPHETX and c.usage == "projection" and c.player_id:
                by_stat[c.stat] += 1
        ko = datetime.fromisoformat(g["kickoff_utc"])
        book = QuoteBook(storage.load_quotes(conn, [c.ticker for c in cs], at), {c.ticker: ko for c in cs})
        res = res_all.get(g["game_id"], {})
        base = build_game_snapshot(g, [c for c in cs if c.venue != PROPHETX], book, roster, priors, at, s["source"],
                                   {k: v for k, v in res.items() if len(k) == 3})
        full = build_game_snapshot(g, cs, book, roster, priors, at, s["source"], res)
        th.update(full["venues"]["prophetx"]["thresholds"])
        published = storage.snapshot_payload(conn, s["snapshot_id"]) or {}
        matches += json.dumps(full["subjects"], sort_keys=True, default=str) ==             json.dumps(published.get("subjects"), sort_keys=True, default=str)
        bsub = {x["subject_id"]: x for x in base["subjects"]}
        for x in full["subjects"]:
            b = bsub.get(x["subject_id"])
            if b is None or x["kind"] != "player":
                continue
            a, z = score_subject(b, pr)["points"], score_subject(x, pr)["points"]
            deltas.append({"name": x["name"], "pos": x["position"], "game": g["game_id"], "base": round(a, 3),
                           "with_prophetx": round(z, 3), "delta": round(z - a, 4), "complete": x["complete"]})
        for lad in full["ladders"].values():
            for p in lad["ladder"]["points"]:
                info = (p.get("combine") or {}).get("prophetx")
                if info and info["outcome"] not in ("unchanged", "not_used"):
                    px_t = next((v["ticker"] for v in p.get("venues") or [] if v["venue"] == PROPHETX), "")
                    examples.append({"ladder": lad["stat"], "game": g["game_id"], "threshold": p["threshold"],
                                     "display": display.get(px_t, px_t),
                                     "baseline": info["base"], "prophetx": info["quote"], "merged": [p["bid"], p["ask"]],
                                     "outcome": info["outcome"]})
    changed = [d for d in deltas if abs(d["delta"]) > 1e-9]
    conflicts = [dict(r) for r in conn.execute(
        "SELECT game_id, stat, subject, threshold, cleared, winner, basis, kalshi_depth, other_depth "
        "FROM quote_conflicts WHERE run_id=? AND other_venue='prophetx'", (run["run_id"],))]
    out.update({
        "games_scanned": len(snaps), "rebuild_matches_published": matches, "usable_lines_by_stat": dict(by_stat), "exclusions": dict(excluded),
        "thresholds": dict(th), "conflicts": conflicts,
        "players": len(deltas), "players_changed": len(changed),
        "sum_abs_delta": round(sum(abs(d["delta"]) for d in deltas), 4),
        "max_abs_delta": round(max((abs(d["delta"]) for d in deltas), default=0.0), 4),
        "largest_changes": sorted(changed, key=lambda d: -abs(d["delta"]))[:10],
        "examples": sorted(examples, key=lambda e: (e["outcome"], e["game"], e["ladder"], e["threshold"]))[:samples],
    })
    if out["prophetx"].startswith("configured") and not by_stat:
        out["note"] = "ProphetX was reachable but listed no usable player props for these games (a real zero)."
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m fantasy.venue_report", description=__doc__.split("\n")[0])
    ap.add_argument("--db", default=None)
    ap.add_argument("--run", type=int)
    ap.add_argument("--platform", default="espn")
    ap.add_argument("--reception", default="ppr")
    ap.add_argument("--roster", help="roster.json for runs recorded before rosters were stored")
    ap.add_argument("--samples", type=int, default=6)
    ap.add_argument("--json", action="store_true", help="print the full report as JSON")
    a = ap.parse_args(argv)
    conn = storage.connect(Path(a.db or storage.DEFAULT_DB))
    rows = json.loads(Path(a.roster).read_text()) if a.roster else None
    r = report(conn, a.run, a.platform, a.reception, rows, a.samples)
    if a.json or "error" in r:
        print(json.dumps(r, indent=1, default=str))
        return 1 if "error" in r else 0
    print(f"run {r['run_id']} ({r['run_started']}), scoring {r['preset']}")
    print(f"ProphetX: {r['prophetx']}")
    print(f"games scanned: {r['games_scanned']} (rebuild identical to the published snapshot: "
          f"{r['rebuild_matches_published']})")
    print(f"usable ProphetX lines by stat: {r['usable_lines_by_stat'] or 'none'}")
    print(f"exclusions: {r['exclusions'] or 'none'}")
    print(f"thresholds: {r['thresholds'] or 'none'}")
    print(f"conflicts: {len(r['conflicts'])} ({sum(1 for c in r['conflicts'] if not c['cleared'])} persistent)")
    for c in r["conflicts"]:
        print(f"  {c['game_id']} {c['stat']} {c['subject']} >{c['threshold']}: "
              f"{'cleared on recheck' if c['cleared'] else c['winner'] + ' by ' + c['basis']}")
    print(f"players: {r['players']}, changed: {r['players_changed']}, sum |delta| {r['sum_abs_delta']} pts, "
          f"max |delta| {r['max_abs_delta']} pts")
    for d in r["largest_changes"]:
        print(f"  {d['name']:24} {d['pos']:3} {d['game']:16} {d['base']:7.3f} -> {d['with_prophetx']:7.3f} "
              f"({d['delta']:+.3f})")
    if r["examples"]:
        print("example thresholds: line, baseline (Kalshi+Polymarket), ProphetX, merged, outcome")
        for e in r["examples"]:
            f = lambda v: "-".join("none" if x is None else f"{x:.3f}" for x in v)  # noqa: E731
            print(f"  {e['display'][:44]:44} {f(e['baseline']):13} {f(e['prophetx']):13} {f(e['merged']):13} "
                  f"{e['outcome']}")
    if r.get("note"):
        print(r["note"])
    return 0


if __name__ == "__main__":
    sys.exit(main())
