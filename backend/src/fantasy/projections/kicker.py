"""Kicker projection.

* Made FGs: the team KXNFLFG ladder (1+ .. 4+) gives E[made FGs] directly,
  including a Poisson-shaped tail beyond the top quoted threshold. Accuracy is
  NOT applied to it again; the market already prices made kicks.
* Distance bonuses: the historical distance mix of *successful* kicks
  (kicker-specific, shrunk to league) converts made FGs into points.
* Misses (only scored where a preset penalises them):
  E[missed] = E[made] x (1 - accuracy) / accuracy.
* PATs: team TDs implied by the team-points ladder,
  E[TD] = (E[pts] - 3 E[FG] - 2 E[safeties]) / (6 + c*p + 2*(1-c)*q),
  with c = PAT choice rate, p = PAT success, q = two-point success.
  E[PAT made] = E[TD] c p, E[PAT missed] = E[TD] c (1 - p).
* Attribution: the active roster kicker for the week; uncertain when the
  roster shows zero or several active kickers or disagrees with the last game.
"""

from __future__ import annotations

from typing import Any

from ..config import estimation
from .components import KICKER_STATS, Component
from .context import GameContext
from .historical import FG_BUCKETS


def assign_kicker(ctx: GameContext, team: str, market_kickers: set[str]) -> dict[str, Any]:
    roster = ctx.roster.kickers(team)
    active = [k for k in roster if k.status == "ACT"]
    hist = ctx.priors["kickers"]
    recent = sorted(((v["last_season"], v["last_week"], pid) for pid, v in hist.items() if v["team"] == team),
                    reverse=True)
    last_pid = recent[0][2] if recent else None
    reasons = []
    chosen = None
    if len(active) == 1:
        chosen = active[0]
    elif len(active) > 1:
        pref = [k for k in active if k.player_id == last_pid] or [k for k in active if k.player_id in market_kickers]
        chosen = pref[0] if pref else active[0]
        reasons.append(f"{len(active)} active kickers on the roster")
    elif roster:
        chosen = roster[0]
        reasons.append(f"no active kicker; roster status {roster[0].status}")
    if chosen is None:
        return {"player_id": None, "name": None, "confidence": "unknown",
                "reasons": ["no kicker found on the weekly roster"]}
    if last_pid and last_pid != chosen.player_id:
        reasons.append(f"most recent game kicker was {hist[last_pid]['name']}")
    if market_kickers and chosen.player_id not in market_kickers:
        reasons.append("Kalshi fantasy market lists a different kicker")
    evidence = ["weekly roster"]
    if last_pid == chosen.player_id:
        evidence.append("kicked in the team's most recent game")
    if chosen.player_id in market_kickers:
        evidence.append("listed in Kalshi fantasy-points market")
    return {"player_id": chosen.player_id, "name": chosen.name, "status": chosen.status,
            "confidence": "uncertain" if reasons else "confirmed", "reasons": reasons, "evidence": evidence}


def kicker_rates(ctx: GameContext, player_id: str | None) -> dict[str, Any]:
    k = float(estimation()["kicker"]["shrink_kicks"])
    league = ctx.priors["league"]
    h = ctx.priors["kickers"].get(player_id or "", {})
    made = sum(h.get("fg_made_" + b, 0.0) for b in FG_BUCKETS)
    mix = {b: (h.get("fg_made_" + b, 0.0) + k * league["fg_distance_mix"][b]) / (made + k) for b in FG_BUCKETS}
    acc = (h.get("fg_made", 0.0) + k * league["fg_accuracy"]) / (h.get("fg_att", 0.0) + k)
    pat = (h.get("pat_made", 0.0) + k * league["pat_success"]) / (h.get("pat_att", 0.0) + k)
    return {"distance_mix": mix, "accuracy": acc, "pat_success": pat, "history_made": made,
            "history_attempts": h.get("fg_att", 0.0)}


def project_kicker(ctx: GameContext, team: str, safeties_per_team: tuple[float, float, float] | None,
                   market_kickers: set[str]) -> dict[str, Any]:
    assignment = assign_kicker(ctx, team, market_kickers)
    rates = kicker_rates(ctx, assignment.get("player_id"))
    league = ctx.priors["league"]
    comps: dict[str, Component] = {}

    fg_contracts = ctx.select(stat="team_fg", subject_type="team", key=team)
    lk = f"{team}:team_fg"
    fg = ctx.estimate(fg_contracts, "team_fg", None, lk)
    if fg is None:
        comps["fg_made"] = Component.unavailable("fg_made", "no usable KXNFLFG team field-goal ladder")
        fg_mean = fg_low = fg_high = None
    else:
        c = Component.from_estimate("fg_made", fg, f"KXNFLFG {team} team field-goal ladder", lk)
        c.detail.update(distance_mix=rates["distance_mix"],
                        distance_source=(f"historical mix of made FGs: kicker {rates['history_made']:g} makes, "
                                         f"shrunk to league with {estimation()['kicker']['shrink_kicks']:g} pseudo-kicks"))
        comps["fg_made"] = c
        fg_mean, fg_low, fg_high = fg.mean, fg.low, fg.high
        acc = rates["accuracy"]
        f = (1 - acc) / acc
        comps["fg_missed"] = Component("fg_missed", "derived", fg_mean * f, fg_low * f, fg_high * f,
                                       f"made FGs x (1 - {acc:.3f}) / {acc:.3f} historical accuracy",
                                       {"historical": fg_mean * f}, [], None, {"accuracy": acc})

    pts_contracts = ctx.select(stat="team_points", subject_type="team", key=team)
    plk = f"{team}:team_points"
    pts = ctx.estimate(pts_contracts, "team_points", None, plk)
    c_rate, p_k, q2 = league["pat_choice_rate"], rates["pat_success"], league["two_point_success"]
    denom = 6 + c_rate * p_k + 2 * (1 - c_rate) * q2
    if pts is not None and fg_mean is not None:
        saf = safeties_per_team or (league["safeties_pg"],) * 3
        td = max(0.0, (pts.mean - 3 * fg_mean - 2 * saf[0]) / denom)
        td_lo = max(0.0, (pts.low - 3 * fg_high - 2 * saf[2]) / denom)
        td_hi = max(0.0, (pts.high - 3 * fg_low - 2 * saf[1]) / denom)
        src = (f"team TDs implied by KXNFLTEAMTOTAL ({pts.mean:.1f} pts) less FGs and safeties; "
               f"PAT choice {c_rate:.3f}, success {p_k:.3f} (historical)")
        status = "derived"
        detail = {"team_points": pts.mean, "team_tds": td, "pat_choice_rate": c_rate, "pat_success": p_k,
                  "two_point_success": q2, "team_points_ladder": plk}
    else:
        td = td_lo = td_hi = float(league["team_tds_pg"])
        src = f"historical league average of {td:.2f} team TDs per game (no usable team-points or FG ladder)"
        status = "historical"
        detail = {"team_tds": td}
    comps["pat_made"] = Component("pat_made", status, td * c_rate * p_k, td_lo * c_rate * p_k, td_hi * c_rate * p_k,
                                  src, {"historical" if status == "historical" else "interpolated": td * c_rate * p_k},
                                  [], plk if pts else None, detail)
    miss = c_rate * (1 - p_k)
    comps["pat_missed"] = Component("pat_missed", status, td * miss, td_lo * miss, td_hi * miss,
                                    f"team TDs x PAT choice x (1 - {p_k:.3f})", {"historical": td * miss}, [], None,
                                    detail)
    if "fg_missed" not in comps:
        comps["fg_missed"] = Component.unavailable("fg_missed", "needs the made-FG estimate")
    flags = []
    if assignment["confidence"] != "confirmed":
        flags.append("kicker_assignment_uncertain")
    return {"components": {k: comps[k].to_dict() for k in KICKER_STATS if k in comps},
            "kicker": assignment, "flags": flags}
