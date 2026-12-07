"""League import / sync orchestration. Returns the *next step* the UI should show.

Statuses:
  imported        league saved; ``team_id`` set when the user's team is known
  choose_league   several leagues found for the user (Sleeper username / Yahoo account)
  choose_team     league saved but the owned team is ambiguous (``teams`` listed)
  auth_required   Yahoo needs OAuth first (``login_url``)
  private         ESPN league is private: offer the snapshot import (``snapshot`` instructions)
  error           human-readable ``message``

Redundant steps are skipped: one league and a known team open the matchup directly.

Schedule refresh (``fetch_weeks``) is the single path every refresh uses: the
import (current week first), ``sync`` (current and upcoming week plus anything
missing), a direct request when a never-fetched week is opened, and the background
backfill of the rest of the published season. ``week_freshness`` decides when a
cached week is refetched:

  * the current and upcoming week, and a week still reporting "not published",
    after 10 minutes;
  * a week with an unresolved playoff slot once the preceding week's NFL games
    are final (the round that decides it has finished), after 10 minutes;
  * any other future week after 6 hours (commissioner schedule edits);
  * a finished (locked) week never.
"""

from __future__ import annotations

import copy
import re
import sqlite3
import threading
from datetime import datetime, timedelta
from typing import Any, Callable

from .. import storage
from ..results import live
from . import store
from .identity import PlayerMapper
from .model import Http, ImportedLeague, ProviderError
from .providers import espn, sleeper, yahoo

PROVIDERS = ("sleeper", "espn", "yahoo")


def detect_provider(text: str) -> str | None:
    t = text.strip().lower()
    if "sleeper.com" in t or "sleeper.app" in t:
        return "sleeper"
    if "espn.com" in t or "leagueid=" in t:
        return "espn"
    if "yahoo.com" in t:
        return "yahoo"
    return None


def _saved(conn: sqlite3.Connection, owner: str, lg: ImportedLeague, mapper: PlayerMapper, now: datetime,
           team_id: str | None = None) -> dict[str, Any]:
    stats = store.save_league(conn, owner, lg, mapper, now, team_id)
    league = store.get_league(conn, owner, lg.key)
    assert league is not None
    teams = store.teams(conn, owner, lg.key)
    out = {"status": "imported", "league_key": lg.key, "team_id": league["user_team_id"], "week": lg.current_week,
           "stats": stats, "connection": lg.connection}
    if not league["user_team_id"]:
        out.update(status="choose_team", teams=[{"team_id": k, "name": v["name"], "owner_name": v["owner_name"]}
                                                for k, v in sorted(teams.items(), key=lambda kv: kv[1]["name"] or "")])
    return out


def import_league(conn: sqlite3.Connection, owner: str, provider: str | None, text: str, season: int,
                  mapper_for: Callable[[int], PlayerMapper], now: datetime, http: Http | None = None,
                  user_id: str | None = None, yahoo_token: dict[str, Any] | None = None) -> dict[str, Any]:
    http = http or Http()
    provider = provider or detect_provider(text)
    if provider is None:
        if re.fullmatch(r"\d{15,}", text.strip()):
            provider = "sleeper"
        else:
            return {"status": "error", "message": "Pick ESPN, Sleeper or Yahoo, or paste a league URL from one of them."}
    try:
        if provider == "sleeper":
            kind, value = sleeper.parse_input(text)
            if kind == "username":
                uid, leagues = sleeper.discover(http, value, season)
                if not leagues:
                    return {"status": "error", "message": f"{value} has no Sleeper NFL leagues for {season}."}
                if len(leagues) > 1:
                    return {"status": "choose_league", "provider": "sleeper", "user_id": uid, "leagues": leagues}
                value, user_id = leagues[0]["league_id"], uid
            lg = sleeper.import_league(http, value, user_id)
            return _saved(conn, owner, lg, mapper_for(lg.season), now)
        if provider == "espn":
            lid, s, team = espn.parse_input(text)
            lg = espn.fetch_public(http, lid, s or season, None, team)
            return _saved(conn, owner, lg, mapper_for(lg.season), now, team)
        if provider == "yahoo":
            if not yahoo.configured():
                return {"status": "error", "message": "Yahoo import is not configured on this server "
                        "(YAHOO_CLIENT_ID / YAHOO_CLIENT_SECRET; see docs/leagues.md)."}
            if not yahoo_token:
                return {"status": "auth_required", "provider": "yahoo", "login_url": "/api/yahoo/login"}
            client = yahoo.YahooClient(http, yahoo_token)
            m = re.search(r"(\d+\.l\.\d+)", text or "")
            if m:
                key = m.group(1)
            else:
                leagues = [x for x in yahoo.discover(client) if not x["season"] or x["season"] == season] or \
                    yahoo.discover(client)
                if not leagues:
                    return {"status": "error", "message": "No Yahoo NFL leagues on this account."}
                if len(leagues) > 1 and not (text or "").strip():
                    return {"status": "choose_league", "provider": "yahoo", "leagues": leagues}
                key = (text or "").strip() or leagues[0]["league_id"]
            lg = yahoo.import_league(client, key)
            return _saved(conn, owner, lg, mapper_for(lg.season), now)
    except ProviderError as exc:
        if exc.kind == "private":
            return {"status": "private", "provider": "espn", "message": str(exc), "snapshot": exc.detail}
        if exc.kind == "auth_required":
            return {"status": "auth_required", "provider": provider, "login_url": "/api/yahoo/login",
                    "message": str(exc)}
        return {"status": "error", "message": str(exc)}
    return {"status": "error", "message": f"unknown provider {provider!r}"}


def import_snapshot(conn: sqlite3.Connection, owner: str, body: dict[str, Any],
                    mapper_for: Callable[[int], PlayerMapper], now: datetime) -> dict[str, Any]:
    try:
        lg = espn.parse_snapshot(body)
    except (ProviderError, KeyError, ValueError, TypeError) as exc:
        return {"status": "error", "message": f"Could not read that snapshot: {exc}"}
    lg.connection = "snapshot"
    return _saved(conn, owner, lg, mapper_for(lg.season), now)


FRESH_SOON = timedelta(minutes=10)
FRESH_LATER = timedelta(hours=6)


_shared: dict[tuple[Any, ...], tuple[datetime, ImportedLeague]] = {}
_shared_lock = threading.Lock()


def _fetch(league: dict[str, Any], weeks: list[int], http: Http, yahoo_token: dict[str, Any] | None,
           lineups_through: int | None, now: datetime | None = None) -> ImportedLeague:
    """With ``now`` (live weeks only), one host response per league and week set is shared by every viewer for a
    few seconds (ESPN and Sleeper; Yahoo reads use the viewer's own token and are never shared)."""
    if league["provider"] == "yahoo" or now is None:
        return _fetch_now(league, weeks, http, yahoo_token, lineups_through)
    key = (league["provider"], league["league_id"], league["season"], tuple(weeks), lineups_through)
    ttl = timedelta(seconds=float(live.settings().get("provider_cache_seconds", 30)))
    with _shared_lock:
        hit = _shared.get(key)
        if hit and timedelta(0) <= now - hit[0] < ttl:
            return copy.deepcopy(hit[1])
        lg = _fetch_now(league, weeks, http, yahoo_token, lineups_through)
        _shared[key] = (now, copy.deepcopy(lg))
        if len(_shared) > 256:
            _shared.pop(next(iter(_shared)))
        return lg


def _fetch_now(league: dict[str, Any], weeks: list[int], http: Http, yahoo_token: dict[str, Any] | None,
               lineups_through: int | None) -> ImportedLeague:
    if league["provider"] == "sleeper":
        return sleeper.import_league(http, league["league_id"], weeks=weeks)
    if league["provider"] == "espn":
        lg = espn.parse_league(http.get(espn.api_url(league["league_id"], league["season"], weeks[0])), "live")
        for w in weeks[1:]:
            more = espn.parse_league(http.get(espn.api_url(league["league_id"], league["season"], w)), "live")
            lg.weeks.update(more.weeks)
            lg.schedule.update(more.schedule)
        return lg
    if league["provider"] == "yahoo":
        if not yahoo_token:
            raise ProviderError("Connect Yahoo again to refresh this league", "auth_required")
        return yahoo.import_league(yahoo.YahooClient(http, yahoo_token), league["league_id"], weeks, lineups_through)
    raise ProviderError(f"unknown provider {league['provider']!r}")


def fetch_weeks(conn: sqlite3.Connection, owner: str, league: dict[str, Any], weeks: list[int],
                mapper_for: Callable[[int], PlayerMapper], now: datetime, http: Http | None = None,
                yahoo_token: dict[str, Any] | None = None, lineups_through: int | None = None) -> dict[str, Any]:
    """Fetch the host's schedule and lineups for ``weeks`` and store them in one transaction.

    On failure nothing stored is touched except the error note, so the last good
    schedule keeps showing and the UI can say "Sync failed" instead of "not published".
    """
    weeks = sorted(set(weeks))
    if league["connection"] != "live":
        return {"status": "snapshot", "message": "Imported snapshot: re-import a new file to update it."}
    if not weeks:
        return {"status": "ok", "stats": {}, "weeks": []}
    try:
        # While games are live every open page polls: share one host response between them for a few seconds.
        shared = all(week_live(conn, league["season"], w, now) for w in weeks)
        lg = _fetch(league, weeks, http or Http(), yahoo_token, lineups_through, now if shared else None)
    except ProviderError as exc:
        store.mark_week_error(conn, owner, league["league_key"], weeks, str(exc), now)
        store.mark_sync(conn, owner, league["league_key"], False, str(exc), now)
        if exc.kind == "auth_required":
            return {"status": "auth_required", "login_url": "/api/yahoo/login", "message": str(exc)}
        return {"status": "error", "message": str(exc)}
    for w in weeks:  # every requested week was checked, even if the host had nothing for it
        lg.schedule.setdefault(w, [])
    stats = store.save_league(conn, owner, lg, mapper_for(lg.season), now, league.get("user_team_id"))
    return {"status": "ok", "stats": stats, "week": lg.current_week, "weeks": weeks}


def season_weeks(conn: sqlite3.Connection, owner: str, league: dict[str, Any]) -> list[int]:
    sw = (league.get("settings") or {}).get("season_weeks")
    if sw:
        return list(range(int(sw[0]), int(sw[1]) + 1))
    known = set(store.weeks(conn, owner, league["league_key"])) | set(store.week_states(conn, owner,
                                                                                         league["league_key"]))
    if league.get("current_week"):
        known.add(int(league["current_week"]))
    return sorted(known)


def week_freshness(conn: sqlite3.Connection, owner: str, league: dict[str, Any], week: int,
                   now: datetime) -> str:
    """'fresh' | 'stale' | 'missing' (never fetched) | 'snapshot' (cannot refresh)."""
    if league["connection"] != "live":
        return "snapshot"
    st = store.week_states(conn, owner, league["league_key"]).get(week)
    if not st or not st.get("fetched_at"):
        return "missing"
    age = now - datetime.fromisoformat(st["fetched_at"])
    if week_live(conn, league["season"], week, now):  # live scores: refetch on every load past a short TTL
        return "stale" if age > timedelta(seconds=float(live.settings().get("league_live_ttl_seconds", 60))) else "fresh"
    if st["status"] == "published" and store.week_locked(conn, league["season"], week, now):
        return "fresh"
    cur = int(league.get("current_week") or 1)
    unresolved = any(p.kind != "bye" and None in p.teams
                     for p in store.schedule(conn, owner, league["league_key"], week))
    soon = (week in (cur, cur + 1) or st["status"] != "published"
            or (unresolved and store.week_locked(conn, league["season"], week - 1, now)))
    return "stale" if age > (FRESH_SOON if soon else FRESH_LATER) else "fresh"


def week_live(conn: sqlite3.Connection, season: int, week: int, now: datetime) -> bool:
    """A game of this NFL week may be in progress (kicked off, not known final)."""
    games = storage.games_for(conn, season, week)
    return live.live_window(games, live.clocks_for(conn, [g["game_id"] for g in games]), now)


def backfill_weeks(conn: sqlite3.Connection, owner: str, league: dict[str, Any], now: datetime) -> list[int]:
    """Season weeks from the current one on that were never fetched or are stale."""
    cur = int(league.get("current_week") or 1)
    return [w for w in season_weeks(conn, owner, league) if w >= cur
            and week_freshness(conn, owner, league, w, now) in ("missing", "stale")]


def sync(conn: sqlite3.Connection, owner: str, league: dict[str, Any], mapper_for: Callable[[int], PlayerMapper],
         now: datetime, http: Http | None = None, yahoo_token: dict[str, Any] | None = None) -> dict[str, Any]:
    """Re-read a live league: the previous week (stat corrections), the current and upcoming week, and any
    earlier week not yet stored. The rest of the season is left to the background backfill."""
    http = http or Http()
    if league["connection"] != "live":
        return {"status": "snapshot", "message": "Imported snapshot: re-import a new file to update it."}
    have = set(store.weeks(conn, owner, league["league_key"]))
    cur = int(league.get("current_week") or 1)
    if league["provider"] == "sleeper":
        try:
            st = sleeper.state(http)
            if str(st.get("season")) == str(league["season"]):
                cur = int(st.get("display_week") or st.get("week") or cur)
        except ProviderError as exc:
            store.mark_sync(conn, owner, league["league_key"], False, str(exc), now)
            return {"status": "error", "message": str(exc)}
    sw = season_weeks(conn, owner, league)
    last = sw[-1] if sw else cur
    want = sorted({w for w in range(sw[0] if sw else 1, cur + 1) if w not in have}
                  | {w for w in (cur - 1, cur, cur + 1) if 1 <= w <= max(last, cur)})
    return fetch_weeks(conn, owner, league, want, mapper_for, now, http, yahoo_token, lineups_through=cur + 1)
