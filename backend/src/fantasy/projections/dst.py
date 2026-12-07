"""D/ST projection for one team unit.

* Sacks: the team's KXNFLTEAMSACK ladder.
* Interceptions: the opposing starting passer's KXNFLPASSINT ladder (backup
  passer interceptions are not covered and are flagged).
* D/ST TDs: the unit's own line in KXNFLTD ("CLE Browns D/ST: 1+").
  A pick-six earns interception points AND TD points: both components count it.
* Safeties: the game-level KXNFLSFTY probability p implies a Poisson rate
  -ln(1 - p) for the game, split evenly between the two defenses.
* Fumble recoveries, forced fumbles, blocked kicks: documented historical
  league rates per team-game.
* Points allowed: the opponent's KXNFLTEAMTOTAL ladder is a scoreboard total.
  Platforms that do not charge opponent defensive TDs see
  C = X - 6 with probability q (q = opponent D/ST TD rate x defensive share),
  so P(C = k) = (1 - q) P(X = k) + q P(X = k + 6). The try after such a TD
  stays chargeable. Each bracket's points times its probability are summed.
* Yards allowed: the opponent's KXNFLTEAMYDS ladder is official *net* yards,
  so sack yardage is already removed and is not subtracted again. Without that
  ladder, net = opposing QB gross passing yards - our sacks x yards per sack
  + opponent historical rushing yards, with a historical normal spread.
"""

from __future__ import annotations

import math
from statistics import NormalDist
from typing import Any

from ..markets.ladder import Curve, StatEstimate
from .components import DST_STATS, Component
from .context import GameContext, curve_spec

YARD_GRID = list(range(0, 1001, 10))


def game_safeties(ctx: GameContext) -> tuple[float, float, float, str, list[str]]:
    """Per-team expected safeties (mean, low, high), source, tickers."""
    gk = ctx.contracts[0].game_key if ctx.contracts else None
    cs = [c for c in ctx.contracts if c.stat == "game_safety" and c.usage == "projection"]
    est = ctx.estimate(cs, "game_safety", None, f"{gk}:game_safety") if cs else None
    if est is None:
        r = ctx.priors["league"]["safeties_pg"]
        return r, r, r, "historical league safeties per team-game", []
    p = [pt for pt in est.ladder.points if pt.threshold == 0.5]
    if p and p[0].estimate is not None:
        def lam(x: float) -> float:
            return -math.log(max(1e-9, 1 - min(x, 0.999))) / 2
        return (lam(p[0].estimate), lam(p[0].lower), lam(p[0].upper),
                f"KXNFLSFTY game safety P={p[0].estimate:.3f}, Poisson rate split evenly between defenses",
                [t for pt in est.ladder.points for t in pt.tickers])
    return est.mean / 2, est.low / 2, est.high / 2, "KXNFLSFTY ladder split evenly", []


def _pmf(curve: Curve, n: int = 91) -> list[float]:
    s = [1.0] + [curve.survival(k + 0.5) for k in range(n)]
    pmf = [max(0.0, s[k] - s[k + 1]) for k in range(n)]
    pmf[-1] += s[n]
    return pmf


def _shift(pmf: list[float], q: float, by: int = 6) -> list[float]:
    out = [(1 - q) * p for p in pmf]
    for k in range(len(pmf)):
        j = k + by
        if j < len(pmf):
            out[k] += q * pmf[j]
    # Mass that would go negative (scoreboard < 6 with a defensive TD) lands on 0.
    out[0] += q * sum(pmf[j] for j in range(0, min(by, len(pmf))))
    return out


def _curves(est: StatEstimate, ctx: GameContext, stat: str) -> dict[str, Curve]:
    spec = curve_spec(stat, None, ctx.priors)
    return {"estimate": est.curve,
            "lower": Curve.fit(est.ladder, spec, "lower", fixed_params=est.curve.params),
            "upper": Curve.fit(est.ladder, spec, "upper", fixed_params=est.curve.params)}


def project_dst(ctx: GameContext, team: str, safeties: tuple[float, float, float, str, list[str]],
                qb_lookup: dict[str, list[str]]) -> dict[str, Any]:
    league = ctx.priors["league"]
    opp = ctx.opponent(team)
    comps: dict[str, Component] = {}
    flags: list[str] = []

    # Sacks.
    lk = f"{team}:team_sacks"
    est = ctx.estimate(ctx.select(stat="team_sacks", subject_type="team", key=team), "team_sacks", None, lk)
    comps["sacks"] = (Component.from_estimate("sacks", est, f"KXNFLTEAMSACK {team} sack ladder", lk) if est
                      else Component.unavailable("sacks", "no usable team-sack ladder"))

    # Interceptions from the opposing passer(s).
    best = None
    for qb in qb_lookup.get(opp, []):
        cs = ctx.select(stat="pass_int", subject_type="player", key=qb)
        lk = f"{opp}:{qb}:pass_int"
        e = ctx.estimate(cs, "pass_int", "QB", lk)
        n_pass = len(ctx.select(stat="pass_yds", subject_type="player", key=qb))
        if e is not None and (best is None or n_pass > best[2]):
            best = (qb, e, n_pass, lk)
    if best:
        qb, e, _, lk = best
        name = ctx.roster.players[qb].name if qb in ctx.roster.players else qb
        c = Component.from_estimate("def_int", e, f"KXNFLPASSINT {name} interceptions thrown", lk)
        c.flags.append("backup_passer_not_covered")
        comps["def_int"] = c
    else:
        r = league["interceptions_pg"]
        comps["def_int"] = Component.historical("def_int", r, "historical league interceptions per team-game")

    # D/ST touchdowns.
    lk = f"{team}:dst_td"
    est = ctx.estimate(ctx.select(stat="td", subject_type="dst", key=f"DST_{team}"), "td", None, lk)
    comps["dst_td"] = (Component.from_estimate("dst_td", est, f"KXNFLTD {team} D/ST touchdown line", lk) if est
                       else Component.historical("dst_td", league["dst_tds_pg"],
                                                 "historical league D/ST TDs per team-game"))

    s_mean, s_lo, s_hi, s_src, s_t = safeties
    comps["safeties"] = Component("safeties", "market" if s_t else "historical", s_mean, s_lo, s_hi, s_src,
                                  {"interpolated" if s_t else "historical": s_mean}, [], None, {}, s_t)
    comps["fumble_recoveries"] = Component.historical(
        "fumble_recoveries", league["fumble_recoveries_pg"], "historical league opponent fumbles recovered per team-game")
    comps["forced_fumbles"] = Component.historical(
        "forced_fumbles", league["forced_fumbles_pg"], "historical league forced fumbles per team-game")
    comps["blocked_kicks"] = Component.historical(
        "blocked_kicks", league["blocked_kicks_pg"], "historical league blocked FGs, punts and PATs per team-game")

    # Points allowed.
    plk = f"{opp}:team_points"
    pts = ctx.estimate(ctx.select(stat="team_points", subject_type="team", key=opp), "team_points", None, plk)
    if pts is None:
        comps["points_allowed"] = Component.unavailable("points_allowed", f"no usable {opp} team-total ladder")
    else:
        opp_dst = ctx.estimate(ctx.select(stat="td", subject_type="dst", key=f"DST_{opp}"), "td", None,
                               f"{opp}:dst_td")
        opp_dst_rate = opp_dst.mean if opp_dst else league["dst_tds_pg"]
        share = league["def_td_share"]
        q = min(1.0, opp_dst_rate * share)
        curves = _curves(pts, ctx, "team_points")
        pmf = {"scoreboard": {}, "exclude_opponent_defensive_td": {}}
        for w, cv in curves.items():
            base = _pmf(cv)
            pmf["scoreboard"][w] = [round(x, 7) for x in base]
            pmf["exclude_opponent_defensive_td"][w] = [round(x, 7) for x in _shift(base, q)]
        c = Component.from_estimate("points_allowed", pts, f"KXNFLTEAMTOTAL {opp} team-total ladder", plk)
        c.detail.update(pmf=pmf, opponent_defensive_td_rate=q,
                        chargeable_note=(f"opponent defensive-TD probability {q:.3f} = {opp} D/ST TD rate "
                                         f"{opp_dst_rate:.3f} x defensive share {share:.2f} (historical)"))
        comps["points_allowed"] = c

    # Yards allowed (opponent net yards).
    ylk = f"{opp}:team_net_yds"
    yds = ctx.estimate(ctx.select(stat="team_net_yds", subject_type="team", key=opp), "team_net_yds", None, ylk)
    if yds is not None:
        curves = _curves(yds, ctx, "team_net_yds")
        at_least = {w: {str(v): round(cv.survival(v - 0.5), 7) for v in YARD_GRID} for w, cv in curves.items()}
        c = Component.from_estimate("yards_allowed", yds, f"KXNFLTEAMYDS {opp} total net yards ladder (already net "
                                    "of sack yardage)", ylk)
        c.detail.update(at_least=at_least)
        comps["yards_allowed"] = c
    else:
        comps["yards_allowed"] = _derived_yards(ctx, team, opp, comps, qb_lookup)
    return {"components": {k: comps[k].to_dict() for k in DST_STATS if k in comps}, "flags": flags}


def net_yards_from_components(gross_pass: float, sacks: float, yards_per_sack: float, rush: float) -> float:
    """Gross passing yards minus sack yardage (once) plus rushing yards."""
    return gross_pass - sacks * yards_per_sack + rush


def _derived_yards(ctx: GameContext, team: str, opp: str, comps: dict[str, Component],
                   qb_lookup: dict[str, list[str]]) -> Component:
    league = ctx.priors["league"]
    sd = league["net_yards_sd"]
    pass_mean = None
    for qb in qb_lookup.get(opp, []):
        e = ctx.estimate(ctx.select(stat="pass_yds", subject_type="player", key=qb), "pass_yds", "QB",
                         f"{opp}:{qb}:pass_yds")
        if e is not None and (pass_mean is None or e.mean > pass_mean):
            pass_mean = e.mean
    rush = ctx.priors["teams"].get(opp, {}).get("rush_yards_pg", league["rush_yards_pg"])
    sacks = comps["sacks"].mean if comps["sacks"].available else league["sacks_pg"]
    if pass_mean is not None:
        mean = net_yards_from_components(pass_mean, sacks, league["yards_per_sack"], rush)  # type: ignore[arg-type]
        src = (f"derived: {opp} QB gross passing {pass_mean:.0f} - sacks {sacks:.2f} x {league['yards_per_sack']:.1f} "
               f"yds + {opp} historical rushing {rush:.0f}; normal spread sd {sd:.0f} (historical)")
        status = "derived"
    else:
        mean = ctx.priors["teams"].get(opp, {}).get("net_yards_pg", league["net_yards_mean"])
        src = f"historical {opp} net yards per game {mean:.0f}, normal spread sd {sd:.0f}"
        status = "historical"
    nd = NormalDist(mean, sd)
    at = {str(v): round(1 - nd.cdf(v - 0.5), 7) for v in YARD_GRID}
    return Component("yards_allowed", status, mean, mean, mean, src, {"historical": mean}, ["no_team_yards_market"],
                     None, {"at_least": {"estimate": at, "lower": at, "upper": at}})
