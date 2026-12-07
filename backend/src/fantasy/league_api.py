"""My League endpoints: import, sync, team choice, Yahoo OAuth, matchup.

Imported leagues belong to a browser session (HttpOnly ``fsid`` cookie), so one
visitor never sees another's league. Provider credentials (Yahoo client secret,
tokens) stay server-side. All provider calls are read-only.

Weekly scoreboard: ``GET /api/leagues/{key}/scoreboard?week=N`` returns cached
pairings at once (fetching the week directly only if it was never fetched) with a
freshness flag; the UI then calls ``POST /api/leagues/{key}/weeks/{N}/refresh``
when it is stale. After an import or a refresh the rest of the published season is
fetched in a background thread (one at a time per league).
"""

from __future__ import annotations

import json
import logging
import re
import secrets
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Body, Depends, HTTPException, Request, Response
from fastapi.responses import FileResponse, RedirectResponse

from . import storage
from .config import REPO_ROOT
from .league import scoreboard, service, store
from .league.identity import PlayerMapper
from .league.model import Http, ProviderError
from .league.providers import yahoo
from .refresh import ROSTER_COLS, season_for
from .results import live
from .sources import nflverse

router = APIRouter()
EXAMPLE = REPO_ROOT / "docs" / "examples" / "league-snapshot.example.json"
_mappers: dict[int, tuple[float, PlayerMapper]] = {}
log = logging.getLogger("fantasy.league")
_inflight: set[tuple[str, str]] = set()
_inflight_lock = threading.Lock()


def _background(fn: Any) -> None:
    threading.Thread(target=fn, name="league-backfill", daemon=True).start()


def _schedule_backfill(owner_id: str, key: str) -> None:
    """Fetch and cache the rest of the published season, one week per request, off the request thread."""
    def run() -> None:
        with _inflight_lock:
            if (owner_id, key) in _inflight:
                return
            _inflight.add((owner_id, key))
        try:
            core = _core()
            conn = core.db()
            lg = store.get_league(conn, owner_id, key)
            if lg is None or lg["connection"] != "live":
                return
            token = _yahoo_token(owner_id) if lg["provider"] == "yahoo" else None
            cur = int(lg.get("current_week") or 1)
            for w in service.backfill_weeks(conn, owner_id, lg, core.clock()):
                res = service.fetch_weeks(conn, owner_id, lg, [w], mapper_for, core.clock(), _http(), token,
                                          lineups_through=cur + 1)
                if res["status"] != "ok":
                    log.warning("schedule backfill %s week %s: %s", key, w, res.get("message"))
        except Exception:  # noqa: BLE001 - a background job must not take the server down
            log.exception("schedule backfill failed for %s", key)
        finally:
            with _inflight_lock:
                _inflight.discard((owner_id, key))
    _background(run)


def _core():  # late import: api.py includes this router
    from . import api
    return api


def owner(request: Request, response: Response) -> str:
    sid = request.cookies.get("fsid") or ""
    if not re.fullmatch(r"[A-Za-z0-9_\-]{20,64}", sid):
        sid = secrets.token_urlsafe(24)
    response.set_cookie("fsid", sid, max_age=400 * 86400, httponly=True, samesite="lax")
    return sid


def roster_rows(season: int) -> list[dict[str, Any]]:
    """Latest nflverse weekly-roster row per player for the season (identity mapping)."""
    rows = nflverse.fetch_csv("roster_weekly", season)
    latest: dict[str, dict[str, Any]] = {}
    for r in rows:
        pid = r.get("gsis_id")
        if pid and (pid not in latest or int(r.get("week") or 0) >= int(latest[pid].get("week") or 0)):
            latest[pid] = {k: r.get(k, "") for k in ROSTER_COLS}
    return list(latest.values())


def mapper_for(season: int) -> PlayerMapper:
    hit = _mappers.get(season)
    if hit and time.time() - hit[0] < 6 * 3600:
        return hit[1]
    m = PlayerMapper(roster_rows(season))
    _mappers[season] = (time.time(), m)
    return m


def _http() -> Http:
    return Http()


def _yahoo_token(owner_id: str) -> dict[str, Any] | None:
    conn = _core().db()
    row = conn.execute("SELECT token FROM oauth_tokens WHERE owner=? AND provider='yahoo'", (owner_id,)).fetchone()
    if row is None:
        return None
    tok = json.loads(row["token"])
    if tok.get("expires_at", 0) < time.time() and tok.get("refresh_token"):
        try:
            tok = yahoo.refresh(tok)
        except ProviderError:
            return None
        _save_token(owner_id, tok)
    return tok


def _save_token(owner_id: str, tok: dict[str, Any]) -> None:
    _core().db().execute(
        "INSERT INTO oauth_tokens(owner, provider, token, updated_at) VALUES (?, 'yahoo', ?, ?) "
        "ON CONFLICT(owner, provider) DO UPDATE SET token=excluded.token, updated_at=excluded.updated_at",
        (owner_id, json.dumps(tok), datetime.now().isoformat()))


def _league_summary(conn: Any, owner_id: str, key: str) -> dict[str, Any]:
    lg = store.get_league(conn, owner_id, key)
    if lg is None:
        raise HTTPException(404, "league not found in this browser session")
    rules = store.rules_for(lg)
    return {"league_key": key, "provider": lg["provider"], "league_id": lg["league_id"], "season": lg["season"],
            "name": lg["name"], "connection": lg["connection"], "user_team_id": lg["user_team_id"],
            "current_week": lg["current_week"], "imported_at": lg["imported_at"], "last_sync_at": lg["last_sync_at"],
            "last_sync_ok": bool(lg["last_sync_ok"]), "sync_message": lg["sync_message"],
            "weeks": store.weeks(conn, owner_id, key), "season_weeks": service.season_weeks(conn, owner_id, lg),
            "roster_slots": lg["settings"]["roster_slots"],
            "scoring_notes": rules.notes, "scoring_gaps": rules.gaps, "tiebreak": lg["tiebreak"],
            "teams": [{"team_id": k, **{x: v[x] for x in ("name", "owner_name")}}
                      for k, v in sorted(store.teams(conn, owner_id, key).items(), key=lambda kv: kv[1]["name"] or "")]}


@router.get("/api/leagues")
def leagues(owner_id: str = Depends(owner)) -> dict[str, Any]:
    conn = _core().db()
    return {"leagues": store.list_leagues(conn, owner_id), "yahoo": {"configured": yahoo.configured(),
            "connected": _yahoo_token(owner_id) is not None, "oob": yahoo.redirect_uri() == "oob"}}


@router.post("/api/leagues/import")
def import_league(body: dict[str, Any] = Body(...), owner_id: str = Depends(owner)) -> dict[str, Any]:
    core = _core()
    text = str(body.get("input") or "").strip()
    provider = body.get("provider") or None
    if provider not in (None, *service.PROVIDERS):
        raise HTTPException(400, "unknown provider")
    now = core.clock()
    res = service.import_league(core.db(), owner_id, provider, text, season_for(now), mapper_for, now, _http(),
                                body.get("user_id"), _yahoo_token(owner_id) if provider == "yahoo" or
                                service.detect_provider(text) == "yahoo" else None)
    if res.get("league_key") and res["status"] in ("imported", "choose_team"):
        _schedule_backfill(owner_id, res["league_key"])
    return res


@router.post("/api/leagues/snapshot")
def import_snapshot(body: dict[str, Any] = Body(...), owner_id: str = Depends(owner)) -> dict[str, Any]:
    core = _core()
    return service.import_snapshot(core.db(), owner_id, body, mapper_for, core.clock())


@router.get("/api/leagues/snapshot-example")
def snapshot_example() -> FileResponse:
    return FileResponse(EXAMPLE, media_type="application/json", filename="league-snapshot.example.json")


@router.get("/api/leagues/{key}")
def league(key: str, owner_id: str = Depends(owner)) -> dict[str, Any]:
    return _league_summary(_core().db(), owner_id, key)


@router.post("/api/leagues/{key}/team")
def choose_team(key: str, body: dict[str, Any] = Body(...), owner_id: str = Depends(owner)) -> dict[str, Any]:
    conn = _core().db()
    if str(body.get("team_id")) not in store.teams(conn, owner_id, key):
        raise HTTPException(400, "unknown team")
    store.set_team(conn, owner_id, key, str(body["team_id"]))
    return _league_summary(conn, owner_id, key)


@router.post("/api/leagues/{key}/refresh")
def refresh_league(key: str, owner_id: str = Depends(owner)) -> dict[str, Any]:
    core = _core()
    conn = core.db()
    lg = store.get_league(conn, owner_id, key)
    if lg is None:
        raise HTTPException(404, "league not found in this browser session")
    res = service.sync(conn, owner_id, lg, mapper_for, core.clock(), _http(),
                       _yahoo_token(owner_id) if lg["provider"] == "yahoo" else None)
    if res["status"] == "ok":
        _schedule_backfill(owner_id, key)
    return {**res, "league": _league_summary(conn, owner_id, key)}


@router.delete("/api/leagues/{key}")
def delete_league(key: str, owner_id: str = Depends(owner)) -> dict[str, Any]:
    store.delete(_core().db(), owner_id, key)
    return {"ok": True}


def _week_state(conn: Any, owner_id: str, lg: dict[str, Any], week: int) -> dict[str, Any]:
    st = store.week_states(conn, owner_id, lg["league_key"]).get(week) or {}
    return {"status": st.get("status") or ("snapshot" if lg["connection"] != "live" else "never_fetched"),
            "fetched_at": st.get("fetched_at"), "error": st.get("error"), "error_at": st.get("error_at"),
            "freshness": service.week_freshness(conn, owner_id, lg, week, _core().clock())}


def _live(conn: Any, owner_id: str, lg: dict[str, Any], week: int, force: bool = False) -> dict[str, Any]:
    """Refresh the shared NFL game clock for the week (rate-limited, one fetch for every viewer) and say how fresh
    the live numbers are: ``active`` while a game may be in progress, so the page polls every ``poll_seconds``."""
    now = _core().clock()
    st = live.ensure_fresh(conn, storage.games_for(conn, int(lg["season"]), week), now, _http(), force)
    ws = store.week_states(conn, owner_id, lg["league_key"]).get(week) or {}
    return {"active": bool(st["active"]), "poll_seconds": int(live.settings().get("poll_seconds", 60)),
            "clock_fetched_at": st["fetched_at"], "clock_error": st["error"],
            "scores_updated_at": ws.get("fetched_at"), "scores_error": ws.get("error"),
            "scores_error_at": ws.get("error_at"), "estimate": "pace", "now": now.isoformat()}


def _default_week(conn: Any, owner_id: str, lg: dict[str, Any]) -> int:
    weeks = service.season_weeks(conn, owner_id, lg)
    return int(lg["current_week"] or (weeks[-1] if weeks else 1))


@router.get("/api/leagues/{key}/scoreboard")
def league_scoreboard(key: str, week: int | None = None, owner_id: str = Depends(owner)) -> dict[str, Any]:
    """Every published pairing of the week, my matchup first. Cached rows come back immediately; a week that was
    never fetched is requested from the host first."""
    core = _core()
    conn = core.db()
    lg = store.get_league(conn, owner_id, key)
    if lg is None:
        raise HTTPException(404, "league not found in this browser session")
    week = week or _default_week(conn, owner_id, lg)
    if service.week_freshness(conn, owner_id, lg, week, core.clock()) == "missing":
        st = store.week_states(conn, owner_id, key).get(week) or {}
        recent_error = st.get("error_at") and (core.clock() - datetime.fromisoformat(st["error_at"])).total_seconds() < 60
        if not recent_error:
            cur = int(lg.get("current_week") or 1)
            service.fetch_weeks(conn, owner_id, lg, [week], mapper_for, core.clock(), _http(),
                                _yahoo_token(owner_id) if lg["provider"] == "yahoo" else None,
                                lineups_through=max(week, cur + 1))
            lg = store.get_league(conn, owner_id, key) or lg
    lv = _live(conn, owner_id, lg, week, force=True)  # an explicit refresh rechecks the clock (still rate-limited)
    sb = scoreboard.build_scoreboard(conn, owner_id, lg, week, core.clock(), core.payload, store.rules_for(lg))
    return {"league": _league_summary(conn, owner_id, key), **sb, "schedule": _week_state(conn, owner_id, lg, week),
            "live": lv}


@router.post("/api/leagues/{key}/weeks/{week}/refresh")
def refresh_week(key: str, week: int, owner_id: str = Depends(owner)) -> dict[str, Any]:
    """Refetch one week's pairings and lineups (stale cache, playoff slot rechecks, commissioner edits)."""
    core = _core()
    conn = core.db()
    lg = store.get_league(conn, owner_id, key)
    if lg is None:
        raise HTTPException(404, "league not found in this browser session")
    res = service.fetch_weeks(conn, owner_id, lg, [week], mapper_for, core.clock(), _http(),
                              _yahoo_token(owner_id) if lg["provider"] == "yahoo" else None, lineups_through=week)
    lg = store.get_league(conn, owner_id, key) or lg
    lv = _live(conn, owner_id, lg, week, force=True)  # an explicit refresh rechecks the clock (still rate-limited)
    sb = scoreboard.build_scoreboard(conn, owner_id, lg, week, core.clock(), core.payload, store.rules_for(lg))
    return {"refresh": {k: v for k, v in res.items() if k in ("status", "message")},
            "league": _league_summary(conn, owner_id, key), **sb, "schedule": _week_state(conn, owner_id, lg, week),
            "live": lv}


@router.get("/api/leagues/{key}/matchup")
def matchup(key: str, week: int | None = None, matchup: str | None = None, team_id: str | None = None,
            owner_id: str = Depends(owner)) -> dict[str, Any]:
    """One pairing in full: both lineups, team distributions, margin (A minus B) and win probability."""
    core = _core()
    conn = core.db()
    summary = _league_summary(conn, owner_id, key)
    lg = store.get_league(conn, owner_id, key)
    assert lg is not None
    week = week or _default_week(conn, owner_id, lg)
    if not matchup and not team_id and not lg["user_team_id"]:
        raise HTTPException(409, "choose your team first")
    lv = _live(conn, owner_id, lg, week)
    d = scoreboard.build_detail(conn, owner_id, lg, week, core.clock(), core.payload, store.rules_for(lg),
                                matchup, team_id)
    return {"league": summary, "week": week, "team_id": d.get("team_id"), **d, "live": lv}


_RESULT_STATUS = {"final": "final", "final_pending": "final_pending", "in_progress": "in_progress",
                  "upcoming": "upcoming"}


@router.get("/api/leagues/{key}/subject")
def league_subject(key: str, week: int, game_id: str, subject_id: str,
                   owner_id: str = Depends(owner)) -> dict[str, Any]:
    """Player detail under this league's scoring. The distribution is the one behind the lineup row, and the actual
    and finish percentile are the lineup's own (host-reported points first), so both views show the same numbers."""
    core = _core()
    conn = core.db()
    lg = store.get_league(conn, owner_id, key)
    if lg is None:
        raise HTTPException(404, "league not found in this browser session")
    rules = store.rules_for(lg)
    d = core.subject_detail(game_id, subject_id, rules.preset)
    d["preset"] = {**d["preset"], "label": f"{lg['name']} league", "league": True}
    r = scoreboard.league_player(conn, owner_id, lg, week, core.clock(), core.payload, rules, game_id, subject_id)
    if r is not None and r.state in _RESULT_STATUS:
        d["actual"] = {**d["actual"], "result_status": _RESULT_STATUS[r.state], "actual": r.actual,
                       # a percentile only for a final score, never for a partial one
                       "percentile": r.percentile if r.state in ("final", "final_pending") else None,
                       "live": r.live_points, "source": r.actual_source or d["actual"].get("source"),
                       "pregame": r.grid.mean() if r.grid is not None else None,
                       "projected_final": r.projected_final, "remaining": r.remaining,
                       "projection_basis": r.projection_basis, "fraction_remaining": r.fraction_remaining,
                       "clock": r.clock}
    return d


# -- Yahoo OAuth ---------------------------------------------------------------------------------

@router.get("/api/yahoo/login")
def yahoo_login(owner_id: str = Depends(owner)) -> Response:
    if not yahoo.configured():
        raise HTTPException(400, "Yahoo is not configured on this server (see docs/leagues.md)")
    state = secrets.token_urlsafe(16)
    _core().db().execute("INSERT INTO oauth_states(state, owner, created_at) VALUES (?,?,?)",
                         (state, owner_id, datetime.now().isoformat()))
    return RedirectResponse(yahoo.authorize_url(state))


@router.get("/api/yahoo/callback")
def yahoo_callback(code: str, state: str, owner_id: str = Depends(owner)) -> Response:
    conn = _core().db()
    row = conn.execute("SELECT owner FROM oauth_states WHERE state=?", (state,)).fetchone()
    conn.execute("DELETE FROM oauth_states WHERE state=?", (state,))
    if row is None or row["owner"] != owner_id:
        raise HTTPException(400, "OAuth state mismatch: start the Yahoo connection again")
    try:
        _save_token(owner_id, yahoo.exchange_code(code))
    except ProviderError as exc:
        raise HTTPException(400, str(exc)) from exc
    return RedirectResponse("/?view=league&yahoo=connected")


@router.post("/api/yahoo/code")
def yahoo_code(body: dict[str, Any] = Body(...), owner_id: str = Depends(owner)) -> dict[str, Any]:
    """Out-of-band flow: the user pastes the code Yahoo displayed."""
    if not yahoo.configured():
        raise HTTPException(400, "Yahoo is not configured on this server")
    try:
        _save_token(owner_id, yahoo.exchange_code(str(body.get("code") or "")))
    except ProviderError as exc:
        raise HTTPException(400, str(exc)) from exc
    return {"connected": True}


def example_path() -> Path:
    return EXAMPLE
