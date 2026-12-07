"""QB / RB / WR / TE expected stat lines.

Overlap rules:
* KXNFLTD counts rushing, receiving and return TDs (not passing TDs for the
  passer). It is the only TD source for skill players; there are no separate
  rushing-TD / receiving-TD ladders this season, so nothing is double counted.
  All three presets score every non-passing TD at the same 6 points, which a
  config test enforces.
* KXNFLRRYDS (rush + receiving) overlaps both yardage ladders and is never
  added; it is kept as a diagnostic ladder.
"""

from __future__ import annotations

from typing import Any

from .components import OFFENSE_STATS, Component
from .context import GameContext
from .historical import player_rate

SERIES_FOR = {"pass_yds": "KXNFLPASSYDS", "pass_td": "KXNFLPASSTDS", "pass_int": "KXNFLPASSINT",
              "rush_yds": "KXNFLRSHYDS", "rec_yds": "KXNFLRECYDS", "rec": "KXNFLREC", "td": "KXNFLTD"}


def project_player(ctx: GameContext, player_id: str, position: str, team: str) -> dict[str, Any]:
    comps: dict[str, Component] = {}
    ests = {}
    for stat in OFFENSE_STATS[position]:
        if stat in ("two_pt", "fumbles_lost"):
            continue
        contracts = ctx.select(stat=stat, subject_type="player", key=player_id)
        lk = f"{team}:{player_id}:{stat}"
        est = ctx.estimate(contracts, stat, position, lk)
        if est is not None:
            n = sum(1 for p in est.ladder.points)
            comps[stat] = Component.from_estimate(stat, est, f"{SERIES_FOR[stat]} ladder ({n} thresholds)", lk)
            ests[stat] = est
        elif contracts:
            comps[stat] = Component.unavailable(stat, f"{SERIES_FOR[stat]} quotes too wide or missing to anchor")
            comps[stat].tickers = [c.ticker for c in contracts]

    # Documented fallbacks for components without usable markets.
    if "rec" in OFFENSE_STATS[position] and not (comps.get("rec") and comps["rec"].available):
        if "rec_yds" in comps and comps["rec_yds"].available:
            ypr_y, _ = player_rate(ctx.priors, player_id, position, "rec_yds")
            ypr_r, _ = player_rate(ctx.priors, player_id, position, "rec")
            ypr = ypr_y / ypr_r if ypr_r > 0 else 9.0
            ry = comps["rec_yds"]
            comps["rec"] = Component(
                "rec", "derived", ry.mean / ypr, ry.low / ypr, ry.high / ypr,  # type: ignore[operator]
                f"receiving yards / historical {ypr:.1f} yards per catch (no receptions ladder)",
                {"historical": ry.mean / ypr}, ["derived_from_yards"])  # type: ignore[operator]
        else:
            comps["rec"] = Component.unavailable("rec", "no receptions or receiving-yards market")
    if "rush_yds" not in comps:
        if position in ("WR", "TE"):
            v, desc = player_rate(ctx.priors, player_id, position, "rush_yds")
            comps["rush_yds"] = Component.historical("rush_yds", v, f"historical: {desc}")
        else:
            comps["rush_yds"] = Component.unavailable("rush_yds", "no rushing-yards market")
    if position in ("RB",) and "rec_yds" not in comps:
        comps["rec_yds"] = Component.unavailable("rec_yds", "no receiving-yards market")
    if position in ("WR", "TE") and "rec_yds" not in comps:
        comps["rec_yds"] = Component.unavailable("rec_yds", "no receiving-yards market")
    if "td" not in comps:
        if position == "QB":
            v, desc = player_rate(ctx.priors, player_id, position, "rush_td")
            comps["td"] = Component.historical("td", v, f"historical rushing TDs: {desc}")
        else:
            comps["td"] = Component.unavailable("td", "no anytime-TD market")
    if position == "QB":
        for stat in ("pass_yds", "pass_td", "pass_int"):
            comps.setdefault(stat, Component.unavailable(stat, f"no {SERIES_FOR[stat]} market"))

    v2, d2 = player_rate(ctx.priors, player_id, position, "two_pt")
    if position == "QB":
        p2, dp = player_rate(ctx.priors, player_id, position, "pass_two_pt")
        comps["two_pt"] = Component.historical("two_pt", v2 + p2, f"historical: rushing/receiving {d2}; passing {dp}")
    else:
        comps["two_pt"] = Component.historical("two_pt", v2, f"historical: {d2}")
    vf, df = player_rate(ctx.priors, player_id, position, "fumbles_lost")
    comps["fumbles_lost"] = Component.historical("fumbles_lost", vf, f"historical: {df}")

    order = OFFENSE_STATS[position]
    return {"components": {k: comps[k].to_dict() for k in order if k in comps}}
