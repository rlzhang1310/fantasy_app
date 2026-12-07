"""Historical rates used where markets are silent.

Everything here is computed from nflverse weekly data strictly before the
target week (pregame-only) and stored inside each snapshot so a published
projection can be reproduced. See docs/pricing.md "Historical assumptions".
"""

from __future__ import annotations

from collections import defaultdict
from statistics import pstdev
from typing import Any

from ..config import estimation
from ..sources.nflverse import fumbles_lost, net_offense_yards, sack_yards, to_float

HIST_VERSION = "historical-2026.12.05.1"  # sack-yard sign, D/ST fumble-return TDs, all lost fumbles
FG_BUCKETS = ("0_19", "20_29", "30_39", "40_49", "50_59", "60_")
BUCKET_RANGES = {"0_19": (0, 19), "20_29": (20, 29), "30_39": (30, 39), "40_49": (40, 49),
                 "50_59": (50, 59), "60_": (60, 99)}
FANTASY_POS = {"QB", "RB", "WR", "TE", "FB"}


def _before(row: dict[str, str], season: int, week: int) -> bool:
    s, w = int(row["season"]), int(row["week"])
    if row.get("season_type", "REG") not in ("REG", "POST"):
        return False
    return s < season or (s == season and w < week)


def compute_priors(player_rows: list[dict[str, str]], team_rows: list[dict[str, str]],
                   team_scores: list[int], season: int, week: int) -> dict[str, Any]:
    cfg = estimation()
    team_rows = [r for r in team_rows if _before(r, season, week)]
    player_rows = [r for r in player_rows if _before(r, season, week)]
    f = to_float

    # ---- league team-game rates -------------------------------------------------
    n = max(1, len(team_rows))
    tot: dict[str, float] = defaultdict(float)
    net_yards: list[float] = []
    for r in team_rows:
        for k in ("fg_att", "fg_made", "pat_att", "pat_made", "passing_tds", "rushing_tds", "special_teams_tds",
                  "def_tds", "fumble_recovery_opp", "def_fumbles_forced", "def_fg_blocks", "def_punt_blocks",
                  "def_pat_blocks", "def_safeties", "sacks_suffered", "rushing_yards", "fumble_recovery_tds",
                  "def_sacks", "def_interceptions", "passing_2pt_conversions", "rushing_2pt_conversions"):
            tot[k] += f(r.get(k))
        tot["sack_yards"] += sack_yards(r)
        for b in FG_BUCKETS:
            tot["fg_made_" + b] += f(r.get("fg_made_" + b))
        net_yards.append(net_offense_yards(r))

    made_total = sum(tot["fg_made_" + b] for b in FG_BUCKETS) or 1.0
    # Fumble-return TDs are their own nflverse column (not in def_tds); ESPN, Sleeper and Yahoo score them as D/ST TDs.
    dst_tds = tot["def_tds"] + tot["special_teams_tds"] + tot["fumble_recovery_tds"]
    tds = tot["passing_tds"] + tot["rushing_tds"] + dst_tds
    league = {
        "team_games": len(team_rows),
        "fg_distance_mix": {b: tot["fg_made_" + b] / made_total for b in FG_BUCKETS},
        "fg_accuracy": tot["fg_made"] / tot["fg_att"] if tot["fg_att"] else 0.84,
        "pat_choice_rate": min(1.0, tot["pat_att"] / tds) if tds else 0.92,
        "pat_success": tot["pat_made"] / tot["pat_att"] if tot["pat_att"] else 0.95,
        "two_point_success": float(cfg["kicker"]["two_point_success"]),
        "fumble_recoveries_pg": tot["fumble_recovery_opp"] / n,
        "forced_fumbles_pg": tot["def_fumbles_forced"] / n,
        "blocked_kicks_pg": (tot["def_fg_blocks"] + tot["def_punt_blocks"] + tot["def_pat_blocks"]) / n,
        "safeties_pg": tot["def_safeties"] / n,
        "def_td_share": (tot["def_tds"] + tot["fumble_recovery_tds"]) / dst_tds if dst_tds else float(cfg["dst"]["defensive_td_share_default"]),
        "dst_tds_pg": dst_tds / n,
        "team_tds_pg": tds / n,
        "fg_made_pg": tot["fg_made"] / n,
        "yards_per_sack": tot["sack_yards"] / tot["sacks_suffered"] if tot["sacks_suffered"] else 6.5,
        "net_yards_mean": sum(net_yards) / len(net_yards) if net_yards else 330.0,
        "net_yards_sd": pstdev(net_yards) if len(net_yards) > 2 else 80.0,
        "rush_yards_pg": tot["rushing_yards"] / n,
        "sacks_pg": tot["def_sacks"] / n,
        "interceptions_pg": tot["def_interceptions"] / n,
    }

    # Team points frequency template (spacing and tails for points-allowed).
    pmf_len = int(cfg["tails"]["max_value"]["team_points"]) + 1
    counts = [0.5] * pmf_len  # light smoothing so every score has positive mass
    for s in team_scores:
        counts[min(s, pmf_len - 1)] += 1
    total = sum(counts)
    league["team_points_pmf"] = [c / total for c in counts]

    # ---- team-level -------------------------------------------------------------
    teams: dict[str, dict[str, float]] = defaultdict(lambda: defaultdict(float))
    for r in team_rows:
        t = teams[r["team"]]
        t["games"] += 1
        t["rushing_yards"] += f(r["rushing_yards"])
        t["net_yards"] += net_offense_yards(r)
        t["fumbles_lost"] += f(r.get("fumbles_lost_total"))
    team_out = {}
    k = 4.0
    for code, t in teams.items():
        g = t["games"]
        team_out[code] = {
            "games": g,
            "rush_yards_pg": (t["rushing_yards"] + k * league["rush_yards_pg"]) / (g + k),
            "net_yards_pg": (t["net_yards"] + k * league["net_yards_mean"]) / (g + k),
        }

    # ---- players ------------------------------------------------------------------
    pl: dict[str, dict[str, Any]] = {}
    for r in player_rows:
        pos = r["position"]
        pid = r["player_id"]
        p = pl.setdefault(pid, {"name": r["player_display_name"], "position": pos, "team": r["team"], "games": 0.0,
                                "last": (0, 0), "sums": defaultdict(float), "neg": defaultdict(float)})
        sw = (int(r["season"]), int(r["week"]))
        if sw >= p["last"]:
            p["last"], p["team"], p["position"] = sw, r["team"], pos
        p["games"] += 1
        s = p["sums"]
        s["fumbles_lost"] += fumbles_lost(r)
        s["two_pt"] += f(r["rushing_2pt_conversions"]) + f(r["receiving_2pt_conversions"])
        s["pass_two_pt"] += f(r["passing_2pt_conversions"])
        for col, key in (("receptions", "rec"), ("receiving_yards", "rec_yds"), ("rushing_yards", "rush_yds"),
                         ("passing_yards", "pass_yds"), ("carries", "carries"), ("targets", "targets"),
                         ("passing_tds", "pass_td"), ("passing_interceptions", "pass_int"),
                         ("rushing_tds", "rush_td"), ("receiving_tds", "rec_td"), ("special_teams_tds", "st_td")):
            s[key] += f(r.get(col))
        for key, col in (("rush_yds", "rushing_yards"), ("rec_yds", "receiving_yards"), ("pass_yds", "passing_yards")):
            p["neg"][key] += max(0.0, -f(r.get(col)))
        if pos == "K":
            for b in FG_BUCKETS:
                s["fg_made_" + b] += f(r.get("fg_made_" + b))
            for col in ("fg_att", "fg_made", "pat_att", "pat_made"):
                s[col] += f(r.get(col))

    pos_tot: dict[str, dict[str, float]] = defaultdict(lambda: defaultdict(float))
    for p in pl.values():
        pos = "RB" if p["position"] == "FB" else p["position"]
        pt = pos_tot[pos]
        pt["games"] += p["games"]
        for key, v in p["sums"].items():
            pt[key] += v
        for key, v in p["neg"].items():
            pt["neg_" + key] += v
    position_means = {pos: {key: v / pt["games"] for key, v in pt.items() if key != "games"}
                      for pos, pt in pos_tot.items() if pt["games"]}

    players_out: dict[str, Any] = {}
    kickers_out: dict[str, Any] = {}
    for pid, p in pl.items():
        pos = "RB" if p["position"] == "FB" else p["position"]
        base = {"name": p["name"], "position": pos, "team": p["team"], "games": p["games"],
                "last_season": p["last"][0], "last_week": p["last"][1]}
        if pos == "K":
            kickers_out[pid] = {**base, **{k: v for k, v in p["sums"].items() if k.startswith(("fg_", "pat_"))}}
        elif pos in FANTASY_POS or pos == "RB":
            players_out[pid] = {**base, "sums": {k: round(v, 3) for k, v in p["sums"].items()}}

    return {
        "version": HIST_VERSION, "season": season, "week": week,
        "seasons_used": sorted({int(r["season"]) for r in team_rows}),
        "league": league, "teams": team_out, "position_means": position_means,
        "players": players_out, "kickers": kickers_out,
    }


def player_rate(priors: dict[str, Any], player_id: str, position: str, key: str) -> tuple[float, str]:
    """Per-game rate shrunk toward the position mean, with a description."""
    k = float(estimation()["fallback"]["shrink_games"])
    pm = priors["position_means"].get(position, {}).get(key, 0.0)
    p = priors["players"].get(player_id)
    if not p:
        return pm, f"{position} average {pm:.3f}/game (no player history)"
    g = p["games"]
    s = p["sums"].get(key, 0.0)
    rate = (s + k * pm) / (g + k)
    return rate, f"{s:g} in {g:g} games, shrunk to {position} avg {pm:.3f} with {k:g} pseudo-games"


def negative_mean(priors: dict[str, Any], position: str, stat: str) -> float:
    return float(priors["position_means"].get(position, {}).get("neg_" + stat, 0.0))
