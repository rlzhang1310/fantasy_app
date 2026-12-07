"""Live game progress (NFL game clock) and the pace-based live projection.

Source: ESPN's public NFL scoreboard (``site.api.espn.com``, no key), one request per
NFL week for every game, stored in ``live_games`` and shared by every viewer and league.
A failed fetch leaves the last stored rows (and their ``fetched_at``) in place.

Pace-based estimate (first version; the repo has no in-game player model):

    fraction_remaining f = share of the 60 regulation minutes still to play
    expected remaining   = pregame expected points × f
    projected final      = points scored so far + expected remaining

* The points already scored are counted once: the remaining part never includes them.
* Halftime is exactly f = 0.5; "end of period" means the period's clock is 0:00.
* Overtime: f = 0. Assumption: overtime adds no expected points beyond those already
  scored (it is short and often scoreless); points scored in overtime still count.
* Without a clock (feed unavailable or not yet reporting the game) or without a live
  score, the live projection is unavailable: the score shows, the projection doesn't.

For the win probability the remaining production is drawn as ``f·μ + √f·(X − μ)``,
X a draw from the frozen pregame distribution with mean μ: the mean scales with time
left and the variance with it too (independent increments). An approximation, labelled
"pace-based" wherever it is shown.
"""

from __future__ import annotations

import os
import threading
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta
from typing import Any

from ..config import estimation
from ..sources import teams as T

SCOREBOARD = "https://site.api.espn.com/apis/site/v2/sports/football/nfl/scoreboard"
QUARTER = 15 * 60
REGULATION = 4 * QUARTER
POST_WEEKS = {"WC": 1, "DIV": 2, "CON": 3, "SB": 5}
_lock = threading.Lock()


def settings() -> dict[str, Any]:
    return estimation().get("live", {})


@dataclass
class GameClock:
    game_id: str
    state: str  # pre | in | post
    status: str  # ESPN status name, e.g. STATUS_IN_PROGRESS, STATUS_HALFTIME, STATUS_END_PERIOD, STATUS_FINAL
    period: int | None
    clock_seconds: float | None  # seconds left in the period
    display: str | None  # "Q3 4:07", "Halftime", "OT 2:11", "Final"
    home_score: int | None
    away_score: int | None
    fetched_at: str
    source: str = "espn_scoreboard"

    def public(self) -> dict[str, Any]:
        return asdict(self)


def fraction_remaining(c: GameClock | None) -> float | None:
    """Share of regulation still to play (0–1), or None when the clock can't tell."""
    if c is None:
        return None
    if c.state == "pre":
        return 1.0
    if c.state == "post":
        return 0.0
    if c.status == "STATUS_HALFTIME":
        return 0.5
    if c.period is None:
        return None
    if c.period >= 5:  # overtime: no expected points beyond those scored (see module docstring)
        return float(settings().get("overtime_remaining_fraction", 0.0))
    if c.period < 1:
        return 1.0
    left = 0.0 if c.status == "STATUS_END_PERIOD" else c.clock_seconds
    if left is None:
        return None
    left = min(max(float(left), 0.0), float(QUARTER))
    elapsed = (c.period - 1) * QUARTER + (QUARTER - left)
    return max(0.0, min(1.0, 1.0 - elapsed / REGULATION))


def pace_projection(pregame_mean: float, scored: float, frac: float) -> tuple[float, float]:
    """(expected remaining, projected final). ``scored`` counts exactly once."""
    remaining = pregame_mean * frac
    return remaining, scored + remaining


def _display(status: str, period: int | None, disp: str | None, state: str) -> str:
    if state == "post":
        return "Final" + ("/OT" if (period or 0) >= 5 else "")
    if state == "pre":
        return "Scheduled"
    if status == "STATUS_HALFTIME":
        return "Halftime"
    q = "OT" if (period or 0) >= 5 else f"Q{period}" if period else "Q?"
    if status == "STATUS_END_PERIOD":
        return f"End of {q}"
    return f"{q} {disp}" if disp else q


def parse_scoreboard(body: dict[str, Any], games: list[dict[str, Any]], fetched_at: str) -> list[GameClock]:
    """ESPN scoreboard events -> clocks for our games (matched on home/away team)."""
    ours = {(g["home_team"], g["away_team"]): g["game_id"] for g in games}
    out = []
    for e in body.get("events") or []:
        comp = (e.get("competitions") or [{}])[0]
        teams = {c.get("homeAway"): c for c in comp.get("competitors") or []}
        if "home" not in teams or "away" not in teams:
            continue
        home = T.team_id(teams["home"].get("team", {}).get("abbreviation", "")) or ""
        away = T.team_id(teams["away"].get("team", {}).get("abbreviation", "")) or ""
        gid = ours.get((home, away))
        if gid is None:
            continue
        st = comp.get("status") or e.get("status") or {}
        typ = st.get("type") or {}
        state = typ.get("state") or "pre"
        status = typ.get("name") or ""
        period = st.get("period")
        clock = st.get("clock")

        def score(side: str) -> int | None:
            v = teams[side].get("score")
            try:
                return int(float(v)) if v not in (None, "") else None
            except ValueError:
                return None
        out.append(GameClock(gid, state, status, int(period) if period is not None else None,
                             float(clock) if clock is not None else None,
                             _display(status, int(period) if period is not None else None, st.get("displayClock"), state),
                             score("home"), score("away"), fetched_at))
    return out


def scoreboard_url(season: int, week: int, game_type: str | None) -> str:
    if game_type and game_type != "REG" and game_type in POST_WEEKS:
        return f"{SCOREBOARD}?seasontype=3&week={POST_WEEKS[game_type]}&dates={season}"
    return f"{SCOREBOARD}?seasontype=2&week={week}&dates={season}"


# -- storage --------------------------------------------------------------------------------

def clocks_for(conn: Any, game_ids: list[str]) -> dict[str, GameClock]:
    if not game_ids:
        return {}
    q = ",".join("?" * len(game_ids))
    rows = conn.execute(f"SELECT * FROM live_games WHERE game_id IN ({q})", game_ids).fetchall()
    return {r["game_id"]: GameClock(r["game_id"], r["state"], r["status"], r["period"], r["clock_seconds"], r["display"],
                                    r["home_score"], r["away_score"], r["fetched_at"], r["source"]) for r in rows}


def _save(conn: Any, clocks: list[GameClock]) -> None:
    conn.execute("BEGIN IMMEDIATE")
    try:
        for c in clocks:
            conn.execute(
                "INSERT INTO live_games(game_id, state, status, period, clock_seconds, display, home_score, away_score, "
                "source, fetched_at) VALUES (?,?,?,?,?,?,?,?,?,?) ON CONFLICT(game_id) DO UPDATE SET state=excluded.state, "
                "status=excluded.status, period=excluded.period, clock_seconds=excluded.clock_seconds, "
                "display=excluded.display, home_score=excluded.home_score, away_score=excluded.away_score, "
                "source=excluded.source, fetched_at=excluded.fetched_at",
                (c.game_id, c.state, c.status, c.period, c.clock_seconds, c.display, c.home_score, c.away_score,
                 c.source, c.fetched_at))
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise


def feed_enabled(conn: Any) -> bool:
    """Off for a recorded-fixture server (its clock is the recording time) or with FANTASY_LIVE_CLOCK=0."""
    from ..storage import get_meta
    return os.environ.get("FANTASY_LIVE_CLOCK", "1") != "0" and get_meta(conn, "mode") != "fixture"


def live_window(games: list[dict[str, Any]], clocks: dict[str, GameClock], now: datetime) -> bool:
    """True while any game of the week could be in progress (kicked off, not known final)."""
    from .actuals import FINAL_AFTER
    for g in games:
        ko = datetime.fromisoformat(g["kickoff_utc"])
        c = clocks.get(g["game_id"])
        if c is not None and c.state == "post":
            continue
        if c is not None and c.state == "in":
            return True
        if ko <= now < ko + FINAL_AFTER and g.get("home_score") is None:
            return True
    return False


def ensure_fresh(conn: Any, games: list[dict[str, Any]], now: datetime, http: Any,
                 force: bool = False) -> dict[str, Any]:
    """Refetch the week's game clocks if a game may be live and the stored ones are older than the TTL.
    One fetch serves every viewer (a lock keeps concurrent requests from fetching twice)."""
    from ..storage import set_source_status
    ids = [g["game_id"] for g in games]
    clocks = clocks_for(conn, ids)
    newest = max((c.fetched_at for c in clocks.values()), default=None)
    status = {"active": live_window(games, clocks, now), "fetched_at": newest, "error": None}
    if not games or not feed_enabled(conn) or not (status["active"] or force):
        return status
    ttl = timedelta(seconds=float(settings().get("clock_ttl_seconds", 30)))
    with _lock:
        clocks = clocks_for(conn, ids)
        newest = max((c.fetched_at for c in clocks.values()), default=None)
        if newest and timedelta(0) <= now - datetime.fromisoformat(newest) < ttl:  # a future stamp is stale
            return {**status, "fetched_at": newest}
        g0 = games[0]
        try:
            body = http.get(scoreboard_url(int(g0["season"]), int(g0["week"]), g0.get("game_type")))
            fresh = parse_scoreboard(body, games, now.isoformat())
        except Exception as exc:  # noqa: BLE001 - any feed failure keeps the last stored clocks
            set_source_status(conn, "nfl_clock", False, now, str(exc)[:300])
            return {**status, "error": str(exc)[:300]}
        if fresh:
            _save(conn, fresh)
        set_source_status(conn, "nfl_clock", True, now, f"{len(fresh)} games")
        clocks = clocks_for(conn, ids)
        return {"active": live_window(games, clocks, now), "fetched_at": now.isoformat() if fresh else newest,
                "error": None}
