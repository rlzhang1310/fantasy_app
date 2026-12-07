"""Expected-stat components shared by offense, kicker and D/ST projections.

A component is one expected stat (or one outcome distribution for bracket
scoring) for one subject in one game snapshot. ``status`` distinguishes:

  market       estimated from Kalshi quotes (possibly with interpolation/tails)
  derived      computed from market components plus a documented assumption
  historical   documented historical rate (no market)
  unavailable  required inputs missing; NOT the same as zero
  zero         genuinely zero by definition (e.g. no D/ST yards allowed rule)
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any

from ..markets.ladder import StatEstimate

LABELS = {
    "pass_yds": "Passing yards", "pass_td": "Passing TDs", "pass_int": "Interceptions thrown",
    "rush_yds": "Rushing yards", "rec": "Receptions", "rec_yds": "Receiving yards",
    "td": "Rushing/receiving/return TDs", "two_pt": "Two-point conversions", "fumbles_lost": "Fumbles lost",
    "fg_made": "Field goals made", "fg_missed": "Field goals missed", "pat_made": "Extra points made",
    "pat_missed": "Extra points missed", "sacks": "Sacks", "def_int": "Interceptions",
    "fumble_recoveries": "Fumble recoveries", "forced_fumbles": "Forced fumbles", "dst_td": "D/ST touchdowns",
    "safeties": "Safeties", "blocked_kicks": "Blocked kicks", "points_allowed": "Points allowed",
    "yards_allowed": "Yards allowed",
}

OFFENSE_STATS = {
    "QB": ["pass_yds", "pass_td", "pass_int", "rush_yds", "td", "two_pt", "fumbles_lost"],
    "RB": ["rush_yds", "rec", "rec_yds", "td", "two_pt", "fumbles_lost"],
    "WR": ["rec", "rec_yds", "rush_yds", "td", "two_pt", "fumbles_lost"],
    "TE": ["rec", "rec_yds", "rush_yds", "td", "two_pt", "fumbles_lost"],
}
KICKER_STATS = ["fg_made", "fg_missed", "pat_made", "pat_missed"]
DST_STATS = ["sacks", "def_int", "fumble_recoveries", "forced_fumbles", "dst_td", "safeties", "blocked_kicks",
             "points_allowed", "yards_allowed"]


@dataclass
class Component:
    key: str
    status: str
    mean: float | None = None
    low: float | None = None
    high: float | None = None
    source: str = ""
    parts: dict[str, float] = field(default_factory=dict)
    flags: list[str] = field(default_factory=list)
    ladder: str | None = None  # key into subject["ladders"] for charting
    detail: dict[str, Any] = field(default_factory=dict)
    tickers: list[str] = field(default_factory=list)

    @property
    def label(self) -> str:
        return LABELS.get(self.key, self.key)

    @property
    def available(self) -> bool:
        return self.status not in ("unavailable",)

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["label"] = self.label
        for k in ("mean", "low", "high"):
            if d[k] is not None:
                d[k] = round(d[k], 6)
        return d

    @classmethod
    def from_estimate(cls, key: str, est: StatEstimate, source: str, ladder_key: str) -> "Component":
        tickers = sorted({t for p in est.ladder.points for t in p.tickers})
        # stat_pmf: P(stat = k), k = 0.. (central curve); feeds the naive fantasy-points distribution.
        detail: dict[str, Any] = {"quantiles": est.quantiles}
        pmf = est.curve.pmf()
        if pmf:
            detail["stat_pmf"] = [round(p, 7) for p in pmf]
        return cls(key, "market", est.mean, est.low, est.high, source, dict(est.parts), list(est.flags), ladder_key,
                   detail, tickers)

    @classmethod
    def historical(cls, key: str, value: float, source: str) -> "Component":
        return cls(key, "historical", value, value, value, source, {"historical": value})

    @classmethod
    def unavailable(cls, key: str, reason: str) -> "Component":
        return cls(key, "unavailable", None, None, None, reason)
