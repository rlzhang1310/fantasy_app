"""Apply a scoring preset to one subject's expected stat line.

Expected fantasy points are additive across components, so each component's
contribution is ``weight x E[stat]``. Bracket rules (points allowed, yards
allowed, FG distance) use the stored outcome distribution: each bracket's
points times its probability, summed. The ranking uses full precision; the UI
rounds only for display.

The "Range from quotes" sums each component's extreme contribution, so it is a
conservative envelope of quote uncertainty in the *mean* (tail and historical
assumptions held fixed). It is not the range of outcomes a player could score.
"""

from __future__ import annotations

from typing import Any

from ..config import ScoringPreset, estimation
from .historical import BUCKET_RANGES

OFFENSE_WEIGHT = {
    "pass_yds": "pass_yds", "pass_td": "pass_td", "pass_int": "pass_int", "rush_yds": "rush_yds",
    "rec_yds": "rec_yds", "td": "td", "two_pt": "two_pt", "fumbles_lost": "fumble_lost",
}
DST_WEIGHT = {
    "sacks": "sack", "def_int": "interception", "fumble_recoveries": "fumble_recovery",
    "forced_fumbles": "forced_fumble", "dst_td": "td", "safeties": "safety", "blocked_kicks": "blocked_kick",
}


def bonus_points(k: float, bonuses: list[list[float]]) -> float:
    """Threshold bonuses earned by a stat value ``k`` (e.g. +3 at 100 rushing yards)."""
    return sum(float(pts) for thr, pts in bonuses if k >= thr)


def expected_bonus(comp: dict[str, Any], bonuses: list[list[float]]) -> float:
    """E[bonus] from the component's stat PMF; a point mass at the mean without one."""
    pmf = (comp.get("detail") or {}).get("stat_pmf")
    if pmf:
        return sum(p * bonus_points(k, bonuses) for k, p in enumerate(pmf))
    return bonus_points(comp.get("mean") or 0.0, bonuses)


def _bracket_points(brackets: list[list[float]], lo: int, hi: int) -> float:
    mid = (lo + hi) / 2
    for a, b, pts in brackets:
        if a <= mid <= b:
            return float(pts)
    return 0.0


def fg_points_per_make(mix: dict[str, float], preset: ScoringPreset) -> float:
    return sum(share * _bracket_points(preset.kicking["fg_made"], *BUCKET_RANGES[b]) for b, share in mix.items())


def points_allowed_value(pmf: list[float], brackets: list[list[float]]) -> float:
    total = 0.0
    for k, p in enumerate(pmf):
        for a, b, pts in brackets:
            if a <= k <= b:
                total += p * pts
                break
    return total


def yards_allowed_value(at_least: dict[str, float], brackets: list[list[float]]) -> float:
    """``at_least[str(v)] = P(Y >= v)`` on a 10-yard grid."""
    def p_ge(v: float) -> float:
        if v <= 0:
            return 1.0
        key = str(int(v))
        if key in at_least:
            return at_least[key]
        # Brackets in the presets all fall on the grid; nearest grid point otherwise.
        grid = sorted(int(k) for k in at_least)
        near = min(grid, key=lambda g: abs(g - v))
        return at_least[str(near)]
    total = 0.0
    for a, b, pts in brackets:
        total += pts * max(0.0, p_ge(a) - p_ge(b + 1))
    return total


def _weight(component: str, preset: ScoringPreset, position: str | None = None) -> float | None:
    if component == "rec":
        return preset.reception_points(position)
    if component in OFFENSE_WEIGHT:
        return float(preset.offense[OFFENSE_WEIGHT[component]])
    if component in DST_WEIGHT:
        return float(preset.dst[DST_WEIGHT[component]])
    if component == "fg_missed":
        return float(preset.kicking["fg_missed"])
    if component == "pat_made":
        return float(preset.kicking["pat_made"])
    if component == "pat_missed":
        return float(preset.kicking["pat_missed"])
    return None


def score_subject(subject: dict[str, Any], preset: ScoringPreset) -> dict[str, Any]:
    contributions = []
    total = low = high = 0.0
    missing = []
    for key, comp in subject["components"].items():
        status = comp["status"]
        entry = {"key": key, "label": comp["label"], "status": status, "stat_mean": comp["mean"],
                 "stat_low": comp["low"], "stat_high": comp["high"], "source": comp["source"],
                 "flags": comp["flags"], "parts": comp.get("parts", {}), "ladder": comp.get("ladder"),
                 "points": None, "points_low": None, "points_high": None, "weight": None}
        if status == "unavailable":
            missing.append(key)
            contributions.append(entry)
            continue
        if key == "fg_made":
            per = fg_points_per_make(comp["detail"]["distance_mix"], preset)
            vals = [comp["mean"] * per, comp["low"] * per, comp["high"] * per]
            entry["weight"] = per
            entry["note"] = "points per made FG from the historical distance mix of successful kicks"
        elif key == "points_allowed":
            definition = preset.dst["points_allowed_definition"]
            dist = comp["detail"]["pmf"][definition]
            vals = [points_allowed_value(dist[w], preset.dst["points_allowed"]) for w in ("estimate", "lower", "upper")]
            entry["note"] = f"bracket points x probability, chargeable points: {definition.replace('_', ' ')}"
            entry["brackets"] = _pa_brackets(dist["estimate"], preset.dst["points_allowed"])
        elif key == "yards_allowed":
            brackets = preset.dst.get("yards_allowed") or []
            if not brackets:
                entry.update(points=0.0, points_low=0.0, points_high=0.0, weight=0.0,
                             note=f"{preset.label} default scoring has no yards-allowed points")
                contributions.append(entry)
                continue
            dist = comp["detail"]["at_least"]
            vals = [yards_allowed_value(dist[w], brackets) for w in ("estimate", "lower", "upper")]
            entry["note"] = "bracket points x probability of opponent net yards in each bracket"
            entry["brackets"] = _ya_brackets(dist["estimate"], brackets)
        else:
            w = _weight(key, preset, subject.get("position"))
            if w is None:
                continue
            entry["weight"] = w
            vals = [comp["mean"] * w, comp["low"] * w, comp["high"] * w]
            bonuses = preset.yard_bonuses.get(key)
            if bonuses:
                b = expected_bonus(comp, bonuses)
                vals = [v + b for v in vals]
                entry["bonuses"] = bonuses
                entry["bonus_points"] = b
                entry["note"] = "includes expected yardage bonuses from the stat distribution"
        entry["points"] = vals[0]
        entry["points_low"], entry["points_high"] = min(vals), max(vals)
        total += vals[0]
        low += min(vals)
        high += max(vals)
        contributions.append(entry)
    required = estimation()["coverage"]["required"].get(subject["position"], [])
    missing_required = [k for k in required if k in missing]
    return {
        "points": total, "low": low, "high": high, "contributions": contributions,
        "missing": missing, "missing_required": missing_required, "complete": not missing_required,
    }


def _pa_brackets(pmf: list[float], brackets: list[list[float]]) -> list[dict[str, Any]]:
    out = []
    for a, b, pts in brackets:
        p = sum(pmf[k] for k in range(len(pmf)) if a <= k <= b)
        out.append({"range": f"{int(a)}" if a == b else (f"{int(a)}+" if b >= 999 else f"{int(a)}-{int(b)}"),
                    "points": pts, "probability": p})
    return out


def _ya_brackets(at_least: dict[str, float], brackets: list[list[float]]) -> list[dict[str, Any]]:
    out = []
    for a, b, pts in brackets:
        pa = 1.0 if a <= 0 else at_least.get(str(int(a)), 0.0)
        pb = at_least.get(str(int(b + 1)), 0.0)
        label = f"<{int(b) + 1}" if a < 0 else (f"{int(a)}+" if b >= 9999 else f"{int(a)}-{int(b)}")
        out.append({"range": label, "points": pts, "probability": max(0.0, pa - pb)})
    return out
