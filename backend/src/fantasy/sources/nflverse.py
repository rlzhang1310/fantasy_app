"""nflverse schedule, rosters and weekly stats, cached on disk.

Schedule:  https://github.com/nflverse/nfldata/raw/master/data/games.csv
Rosters:   nflverse-data release ``weekly_rosters/roster_weekly_{season}.csv``
Stats:     nflverse-data releases ``stats_player/stats_player_week_{season}.csv``
           and ``stats_team/stats_team_week_{season}.csv``

Schedule and roster data change slowly, so they are cached (6h / 12h); weekly
stats are cached for 24h. A failed download falls back to the cached copy and
the failure is reported through ``SourceReport``.
"""

from __future__ import annotations

import csv
import io
import logging
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import httpx

from ..config import DATA_DIR
from .kalshi import SourceError

log = logging.getLogger(__name__)
ET = ZoneInfo("America/New_York")

RELEASES = "https://github.com/nflverse/nflverse-data/releases/download"
URLS = {
    "schedule": "https://github.com/nflverse/nfldata/raw/master/data/games.csv",
    "roster_weekly": RELEASES + "/weekly_rosters/roster_weekly_{season}.csv",
    "player_week": RELEASES + "/stats_player/stats_player_week_{season}.csv",
    "team_week": RELEASES + "/stats_team/stats_team_week_{season}.csv",
}
MAX_AGE_H = {"schedule": 6, "roster_weekly": 12, "player_week": 24, "team_week": 24}


@dataclass
class SourceReport:
    ok: bool = True
    messages: list[str] = field(default_factory=list)

    def warn(self, msg: str) -> None:
        self.ok = False
        self.messages.append(msg)
        log.warning(msg)


def _cache_path(kind: str, season: int | None) -> Path:
    name = f"{kind}.csv" if season is None else f"{kind}_{season}.csv"
    return DATA_DIR / "cache" / "nflverse" / name


def fetch_csv(kind: str, season: int | None = None, report: SourceReport | None = None,
              force: bool = False, max_age_h: float | None = None) -> list[dict[str, str]]:
    path = _cache_path(kind, season)
    url = URLS[kind].format(season=season)
    age_limit = MAX_AGE_H[kind] if max_age_h is None else max_age_h
    fresh = path.exists() and (time.time() - path.stat().st_mtime) < age_limit * 3600
    if not fresh or force:
        try:
            resp = httpx.get(url, follow_redirects=True, timeout=60)
            if resp.status_code != 200:
                raise SourceError(f"HTTP {resp.status_code}")
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(".tmp")
            tmp.write_bytes(resp.content)
            tmp.replace(path)
        except (httpx.HTTPError, SourceError) as exc:
            msg = f"nflverse {kind} {season or ''} download failed ({exc})"
            if path.exists():
                age_h = (time.time() - path.stat().st_mtime) / 3600
                (report or SourceReport()).warn(f"{msg}; using cached copy {age_h:.1f}h old")
            else:
                raise SourceError(msg) from exc
    with open(path, encoding="utf-8", newline="") as fh:
        return list(csv.DictReader(fh))


def kickoff_utc(gameday: str, gametime: str) -> datetime:
    """nflverse gameday/gametime are America/New_York local; store UTC."""
    hh, mm = (gametime or "13:00").split(":")[:2]
    local = datetime.fromisoformat(gameday).replace(hour=int(hh), minute=int(mm), tzinfo=ET)
    return local.astimezone(timezone.utc)


def parse_schedule(rows: list[dict[str, str]], season: int) -> list[dict[str, Any]]:
    games = []
    for r in rows:
        if int(r["season"]) != season:
            continue
        def score(v: str) -> int | None:
            return int(float(v)) if v not in ("", "NA", None) else None
        games.append({
            "game_id": r["game_id"], "season": season, "week": int(r["week"]), "game_type": r["game_type"],
            "kickoff_utc": kickoff_utc(r["gameday"], r["gametime"]).isoformat(),
            "away_team": r["away_team"], "home_team": r["home_team"],
            "away_score": score(r["away_score"]), "home_score": score(r["home_score"]),
            "stadium": r.get("stadium") or "",
        })
    return games


def team_scores(rows: list[dict[str, str]], seasons: list[int]) -> list[int]:
    out = []
    for r in rows:
        if int(r["season"]) in seasons and r["away_score"] not in ("", "NA"):
            out += [int(float(r["away_score"])), int(float(r["home_score"]))]
    return out


def roster_for_week(rows: list[dict[str, str]], week: int) -> list[dict[str, str]]:
    weeks = sorted({int(r["week"]) for r in rows if r.get("week")})
    eligible = [w for w in weeks if w <= week] or weeks
    use = eligible[-1] if eligible else week
    return [r for r in rows if r.get("week") and int(r["week"]) == use]


def to_float(v: Any) -> float:
    try:
        if v in ("", "NA", None):
            return 0.0
        return float(v)
    except (TypeError, ValueError):
        return 0.0


def sack_yards(row: dict[str, Any]) -> float:
    """Yards lost to sacks as a positive number. nflverse stores ``sack_yards_lost`` as a negative value
    (-25 for 25 yards lost); taking the magnitude keeps net yards right whichever sign a release uses."""
    return abs(to_float(row.get("sack_yards_lost")))


def fumbles_lost(row: dict[str, Any]) -> float:
    """All lost fumbles. ``fumbles_lost_total`` also covers fumbles on returns and after turnovers, which the
    rushing/receiving/sack columns miss; platforms charge those too."""
    parts = sum(to_float(row.get(k)) for k in ("rushing_fumbles_lost", "receiving_fumbles_lost", "sack_fumbles_lost"))
    return max(parts, to_float(row.get("fumbles_lost_total")))


def net_offense_yards(row: dict[str, Any]) -> float:
    """A team's net offensive yards (the D/ST "yards allowed" of its opponent): passing - sack yards + rushing."""
    return to_float(row.get("passing_yards")) - sack_yards(row) + to_float(row.get("rushing_yards"))


def read_csv_text(text: str) -> list[dict[str, str]]:
    return list(csv.DictReader(io.StringIO(text)))
