"""League scoring settings -> the existing scoring engine (``ScoringPreset``).

Each provider adapter translates its settings into one *canonical* dict (keys
follow Sleeper's names, see ``CANONICAL``) plus the raw keys it could not
translate. ``to_preset`` turns that into a ``ScoringPreset`` the projection,
distribution and actual-scoring code already understand, and lists:

* ``notes``: approximations that do not materially move a forecast;
* ``gaps``: rules the market-based forecast cannot represent. Each has the
  positions it affects and a rough per-game impact (|points per unit| x a
  typical per-game volume). A gap at or above ``MATERIAL_POINTS`` for a
  starter's position withholds the matchup win probability.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from ..config import ScoringPreset, presets

MATERIAL_POINTS = 0.5
ALL = ("QB", "RB", "WR", "TE", "K", "D/ST")

# Canonical keys understood by to_preset (values: points per unit or per event).
CANONICAL = {
    "pass_yd", "pass_td", "pass_int", "pass_2pt", "rush_yd", "rush_td", "rush_2pt", "rec", "rec_yd", "rec_td",
    "rec_2pt", "fum_lost", "st_td", "fum_rec_td", "bonus_rec_qb", "bonus_rec_rb", "bonus_rec_wr", "bonus_rec_te",
    "fgm", "fgm_0_19", "fgm_20_29", "fgm_30_39", "fgm_40_49", "fgm_50_59", "fgm_60p", "fgm_yds", "fgmiss",
    "fgmiss_0_19", "fgmiss_20_29", "fgmiss_30_39", "fgmiss_40_49", "fgmiss_50p", "xpm", "xpmiss",
    "sack", "int", "fum_rec", "ff", "def_td", "def_st_td", "safe", "blk_kick", "def_st_ff", "def_st_fum_rec",
    "st_ff", "st_fum_rec",
}
# Rules we can't forecast from markets, with a typical per-game volume by position (for materiality).
VOLUME: dict[str, dict[str, float]] = {
    "pass_att": {"QB": 33}, "pass_cmp": {"QB": 22}, "pass_inc": {"QB": 11}, "pass_sack": {"QB": 2.3},
    "pass_fd": {"QB": 11}, "pass_cmp_40p": {"QB": 0.7}, "pass_td_40p": {"QB": 0.15}, "pass_int_td": {"QB": 0.06},
    "rush_att": {"QB": 5, "RB": 13, "WR": 0.4}, "rush_fd": {"QB": 1.5, "RB": 3, "WR": 0.1},
    "rush_40p": {"RB": 0.1}, "rush_td_40p": {"RB": 0.05},
    "rec_tgt": {"RB": 3.5, "WR": 6.5, "TE": 4.5}, "rec_fd": {"RB": 1, "WR": 3, "TE": 2.2},
    "rec_40p": {"WR": 0.25, "TE": 0.1}, "rec_td_40p": {"WR": 0.08},
    "fum": {"QB": 0.35, "RB": 0.15, "WR": 0.08, "TE": 0.06},
    "kr_yd": {"RB": 6, "WR": 6}, "pr_yd": {"WR": 3}, "idp_tkl": {}, "pts_allow": {"D/ST": 22},
    "yds_allow": {"D/ST": 330}, "def_pass_def": {"D/ST": 5}, "tkl_loss": {"D/ST": 5}, "qb_hit": {"D/ST": 5},
    "def_2pt": {"D/ST": 0.02}, "def_kr_yd": {"D/ST": 45}, "def_pr_yd": {"D/ST": 10}, "def_3_and_out": {"D/ST": 3},
    "def_4_and_stop": {"D/ST": 1}, "fg_ret_yd": {}, "xp_blk": {}, "bonus_fd_qb": {"QB": 13}, "bonus_fd_rb": {"RB": 4},
    "bonus_fd_wr": {"WR": 3}, "bonus_fd_te": {"TE": 2.2},
}
# Threshold bonuses we CAN model from the stat distribution: canonical key -> (component, threshold).
YARD_BONUS = {
    "bonus_pass_yd_300": ("pass_yds", 300), "bonus_pass_yd_400": ("pass_yds", 400),
    "bonus_rush_yd_100": ("rush_yds", 100), "bonus_rush_yd_200": ("rush_yds", 200),
    "bonus_rec_yd_100": ("rec_yds", 100), "bonus_rec_yd_200": ("rec_yds", 200),
}
_BONUS_RE = re.compile(r"^bonus_(pass|rush|rec)_yd_(\d+)$")
_BONUS_COMP = {"pass": "pass_yds", "rush": "rush_yds", "rec": "rec_yds"}


def yard_bonus_key(key: str) -> tuple[str, int] | None:
    """``bonus_rush_yd_100`` -> ("rush_yds", 100): a one-time bonus at a yardage threshold."""
    m = _BONUS_RE.match(key)
    return (_BONUS_COMP[m.group(1)], int(m.group(2))) if m else None


IGNORED_PREFIXES = ("idp_", "bonus_def_", "bonus_tkl", "bonus_sack")  # individual defensive players: not rostered

# Provider rules we recognise as rare events with no pregame contribution: no market prices them
# and they almost never happen, so the forecast adds 0 points, the actual score still counts them
# (provider points), and they are not coverage gaps. Matched on the exact weight; the same stat at
# any other weight keeps the normal unknown-rule handling.
KNOWN_RARE: dict[tuple[str, str], tuple[float, str]] = {
    ("espn", "espn_stat_206"): (2.0, "two-point conversion return"),
    ("espn", "espn_stat_209"): (1.0, "one-point safety"),
}


@dataclass
class LeagueScoring:
    canonical: dict[str, float]
    pa_brackets: list[list[float]] | None = None  # [[lo, hi, pts]], None = provider default
    ya_brackets: list[list[float]] | None = None
    unknown: dict[str, float] = field(default_factory=dict)  # raw provider keys we could not translate
    precision: int = 2
    tiebreak: str | None = None


@dataclass
class TranslatedRules:
    preset: ScoringPreset
    notes: list[str]
    gaps: list[dict[str, Any]]

    def material_gaps(self, position: str) -> list[dict[str, Any]]:
        return [g for g in self.gaps if position in g["positions"] and g["impact"] >= MATERIAL_POINTS]


def _g(c: dict[str, float], k: str, default: float = 0.0) -> float:
    v = c.get(k)
    return default if v is None else float(v)


def to_preset(ls: LeagueScoring, provider: str, label: str, version: str) -> TranslatedRules:
    """Build a ScoringPreset (reusing the engine) and list approximations and coverage gaps."""
    c, base = ls.canonical, presets()[provider if provider in presets() else "sleeper"]
    notes: list[str] = []
    gaps: list[dict[str, Any]] = []

    rush_td, rec_td = _g(c, "rush_td", 6), _g(c, "rec_td", 6)
    if abs(rush_td - rec_td) > 1e-9:
        gaps.append({"rule": "rush_td vs rec_td", "positions": ["RB", "WR", "TE", "QB"],
                     "impact": abs(rush_td - rec_td) * 0.35,
                     "text": f"rushing TDs ({rush_td:g}) and receiving TDs ({rec_td:g}) score differently; the "
                             "anytime-TD market does not split them (receiving value used)"})
    st_td = _g(c, "st_td", rec_td)
    if abs(st_td - rec_td) > 1e-9:
        notes.append(f"return TDs by offensive players ({st_td:g}) use the receiving-TD value ({rec_td:g})")
    two = _g(c, "rush_2pt", _g(c, "rec_2pt", 2))
    if abs(_g(c, "pass_2pt", two) - two) > 1e-9:
        notes.append("passing two-point conversions use the rushing/receiving two-point value")
    offense = {"pass_yds": _g(c, "pass_yd", 0.04), "pass_td": _g(c, "pass_td", 4), "pass_int": _g(c, "pass_int", -2),
               "rush_yds": _g(c, "rush_yd", 0.1), "rec_yds": _g(c, "rec_yd", 0.1), "td": rec_td, "two_pt": two,
               "fumble_lost": _g(c, "fum_lost", -2)}
    rec_bonus = {pos: _g(c, f"bonus_rec_{pos.lower()}") for pos in ("QB", "RB", "WR", "TE")
                 if _g(c, f"bonus_rec_{pos.lower()}")}
    yard_bonuses: dict[str, list[list[float]]] = {}
    for key, val in c.items():
        b = yard_bonus_key(key)
        if b and val:
            yard_bonuses.setdefault(b[0], []).append([float(b[1]), float(val)])
    for v in yard_bonuses.values():
        v.sort()

    # Kicking: per-bucket made-FG points (+ flat per-make and per-yard values folded in at bucket midpoints).
    flat, per_yd = _g(c, "fgm"), _g(c, "fgm_yds")
    def bucket(key: str, lo: int, hi: int, fallback: float) -> list[float]:
        mid = (lo + min(hi, 65)) / 2
        return [lo, hi, _g(c, key, fallback) + flat + per_yd * mid]
    b50 = _g(c, "fgm_50_59", _g(c, "fgm_50p", 5))
    fg_made = [bucket("fgm_0_19", 0, 19, 3), bucket("fgm_20_29", 20, 29, 3), bucket("fgm_30_39", 30, 39, 3),
               bucket("fgm_40_49", 40, 49, 4), [50, 59, b50 + flat + per_yd * 54.5],
               bucket("fgm_60p", 60, 99, b50)]
    if per_yd:
        notes.append(f"{per_yd:g} pts per FG yard is applied at each distance bucket's midpoint")
    misses = [_g(c, k) for k in ("fgmiss_0_19", "fgmiss_20_29", "fgmiss_30_39", "fgmiss_40_49", "fgmiss_50p")]
    fg_missed = _g(c, "fgmiss") + (sum(misses) / len(misses) if any(misses) else 0.0)
    if any(misses) and len(set(misses)) > 1:
        notes.append("distance-specific missed-FG penalties use their average")
    kicking = {"fg_made": fg_made, "fg_missed": fg_missed, "pat_made": _g(c, "xpm", 1), "pat_missed": _g(c, "xpmiss")}

    def_td = _g(c, "def_td", 6)
    if abs(_g(c, "def_st_td", def_td) - def_td) > 1e-9:
        notes.append("D/ST special-teams TDs use the defensive-TD value")
    dst = dict(base.dst)
    dst.update(sack=_g(c, "sack", 1), interception=_g(c, "int", 2),
               fumble_recovery=_g(c, "fum_rec", 2) + _g(c, "def_st_fum_rec"),
               forced_fumble=_g(c, "ff") + _g(c, "def_st_ff"), td=def_td, safety=_g(c, "safe", 2),
               blocked_kick=_g(c, "blk_kick", 2))
    if ls.pa_brackets is not None:
        dst["points_allowed"] = ls.pa_brackets
    if ls.ya_brackets is not None:
        dst["yards_allowed"] = ls.ya_brackets

    for key, val in sorted(ls.unknown.items()):
        if not val or key.startswith(IGNORED_PREFIXES):
            continue
        rare = KNOWN_RARE.get((provider, key))
        if rare is not None and abs(float(val) - rare[0]) < 1e-9:
            notes.append(f"{key} = {float(val):g} ({rare[1]}): rare event, 0 pregame points; included in actual scores")
            continue
        vol = VOLUME.get(key)
        if vol is None:  # longest matching prefix (pass_cmp_40p must not use pass_cmp's volume)
            prefixes = [k for k in VOLUME if key.startswith(k + "_")]
            vol = VOLUME[max(prefixes, key=len)] if prefixes else None
        if vol is None:
            gaps.append({"rule": key, "positions": list(ALL), "impact": abs(float(val)),
                         "text": f"unrecognised rule {key} = {float(val):g} (not modelled; effect unknown)"})
            continue
        for pos, n in vol.items():
            gaps.append({"rule": key, "positions": [pos], "impact": abs(float(val)) * n,
                         "text": f"{key} = {float(val):g} per event is not covered by markets "
                                 f"(about {abs(float(val)) * n:.1f} pts per game for a typical {pos})"})
    preset = ScoringPreset(key=f"league:{provider}", label=label, version=version, verified_on="imported",
                           sources=(), offense=offense, kicking=kicking, dst=dst,
                           assumptions=tuple(notes), reception=_g(c, "rec"), reception_key="league",
                           rec_bonus=rec_bonus, yard_bonuses=yard_bonuses, precision=ls.precision)
    return TranslatedRules(preset, notes, gaps)


def sleeper_scoring(settings: dict[str, Any]) -> LeagueScoring:
    """Sleeper ``scoring_settings`` are already canonical except points/yards allowed brackets."""
    canon: dict[str, float] = {}
    unknown: dict[str, float] = {}
    pa_keys = {"pts_allow_0": (0, 0), "pts_allow_1_6": (1, 6), "pts_allow_7_13": (7, 13),
               "pts_allow_14_20": (14, 20), "pts_allow_21_27": (21, 27), "pts_allow_28_34": (28, 34),
               "pts_allow_35p": (35, 999)}
    ya_keys = {"yds_allow_0_100": (-999, 99), "yds_allow_100_199": (100, 199), "yds_allow_200_299": (200, 299),
               "yds_allow_300_349": (300, 349), "yds_allow_350_399": (350, 399), "yds_allow_400_449": (400, 449),
               "yds_allow_450_499": (450, 499), "yds_allow_500_549": (500, 549), "yds_allow_550p": (550, 9999)}
    pa, ya = [], []
    for k, v in settings.items():
        v = float(v or 0)
        if k in pa_keys:
            pa.append([*pa_keys[k], v])
        elif k in ya_keys:
            ya.append([*ya_keys[k], v])
        elif k in CANONICAL or yard_bonus_key(k) or k == "fgm_50p":
            canon[k] = v
        elif k in ("fum_rec_td",):
            canon[k] = v
        else:
            unknown[k] = v
    # st_ff / st_fum_rec are special-teams turnovers by offensive players: tiny volume, noted not gapped.
    for k in ("st_ff", "st_fum_rec"):
        unknown.pop(k, None)
    return LeagueScoring(canon, sorted(pa) or None, sorted(ya) or None, unknown, precision=2)
