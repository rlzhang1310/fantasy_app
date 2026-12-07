"""Read-only HTTP API over published snapshots.

Run:  uvicorn fantasy.api:app --port 8001      (FANTASY_DB selects the database)

While the server runs, a background thread refreshes live quotes every
FANTASY_REFRESH_INTERVAL seconds (default 600; 0 turns it off). It does
nothing for a fixture database, and the refresh lock file keeps it from
overlapping a separate ``python -m fantasy.refresh`` process.

Every view (Games, Teams, Rankings) reads the same rows from
``/api/projections``; the detail panel reads ``/api/subject``. Points are
computed from the published stat line with the requested platform and
reception setting, ranked on full precision, and rounded only by the UI.
"""

from __future__ import annotations

import json
import logging
import os
import sqlite3
import threading
from collections import OrderedDict
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, AsyncIterator

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from . import storage
from .config import (FLEX_POSITIONS, PLATFORM_LABELS, PLATFORMS, POSITIONS, RECEPTION_LABELS, RECEPTIONS, REPO_ROOT,
                     estimation, preset, presets)
from .projections.distribution import points_distribution
from .projections.scoring import score_subject
from .results.actuals import game_state
from .results.outcomes import actual_points, forecast_grid, outcome, result_status, valid_pregame
from .sources import teams as T
from .sources.nflverse import ET

DB_PATH = Path(os.environ.get("FANTASY_DB") or storage.DEFAULT_DB)
REFRESH_INTERVAL = int(os.environ.get("FANTASY_REFRESH_INTERVAL", "600"))
log = logging.getLogger("fantasy.api")


def _refresh_forever(stop: threading.Event, interval: int) -> None:
    """Refresh live quotes now and then every ``interval`` seconds until ``stop`` is set."""
    from .refresh import refresh_live
    conn = storage.connect(DB_PATH)
    while not stop.is_set():
        if storage.get_meta(conn, "mode") == "fixture":
            log.info("auto-refresh off: %s is a recorded fixture database", DB_PATH)
            return
        storage.set_meta(conn, "mode", "live")
        try:
            stats = refresh_live(conn, DB_PATH, "loop")
            if "error" in stats:
                log.warning("auto-refresh failed: %s", stats["error"])
            else:
                log.info("auto-refresh done (%s Kalshi requests)", stats.get("kalshi_requests"))
        except Exception:  # keep the thread alive; the last published snapshots stay live
            log.exception("auto-refresh crashed")
        stop.wait(interval)


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    stop = threading.Event()
    if REFRESH_INTERVAL > 0:
        if not logging.getLogger().handlers:  # uvicorn only configures its own loggers
            logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
            logging.getLogger("httpx").setLevel(logging.WARNING)
        log.info("auto-refresh every %ss", REFRESH_INTERVAL)
        threading.Thread(target=_refresh_forever, args=(stop, REFRESH_INTERVAL), name="auto-refresh",
                         daemon=True).start()
    yield
    stop.set()


app = FastAPI(title="Kalshi NFL expected fantasy points", version="0.1.0", lifespan=lifespan)
_local = threading.local()
_cache: OrderedDict[int, dict[str, Any]] = OrderedDict()
_cache_lock = threading.Lock()


def db() -> sqlite3.Connection:
    conn = getattr(_local, "conn", None)
    if conn is None:
        conn = storage.connect(DB_PATH)
        _local.conn = conn
    return conn


def payload(snapshot_id: int) -> dict[str, Any]:
    with _cache_lock:
        if snapshot_id in _cache:
            _cache.move_to_end(snapshot_id)
            return _cache[snapshot_id]
    p = storage.snapshot_payload(db(), snapshot_id)
    if p is None:
        raise HTTPException(404, "snapshot not found")
    with _cache_lock:
        _cache[snapshot_id] = p
        while len(_cache) > 64:
            _cache.popitem(last=False)
    return p


def clock() -> datetime:
    """Wall clock, or the recording time when serving a recorded fixture."""
    if storage.get_meta(db(), "mode") == "fixture":
        rec = storage.get_meta(db(), "clock")
        if rec:
            return datetime.fromisoformat(rec)
    return datetime.now(timezone.utc)


def et_fields(kickoff_utc: str) -> dict[str, str]:
    ko = datetime.fromisoformat(kickoff_utc).astimezone(ET)
    hour = ko.strftime("%I").lstrip("0")
    return {"et_date": ko.date().isoformat(), "et_day": f"{ko:%A}, {ko:%b} {ko.day}",
            "et_time": f"{hour}:{ko:%M} {ko:%p} ET", "et_weekday": f"{ko:%A}"}


def _season_week(season: int | None, week: int | None) -> tuple[int, int]:
    conn = db()
    if season is None:
        row = conn.execute("SELECT MAX(season) s FROM games").fetchone()
        if not row or row["s"] is None:
            raise HTTPException(503, "no schedule loaded yet: run a refresh first")
        season = int(row["s"])
    if week is None:
        from .refresh import current_week
        week = current_week(storage.games_for(conn, season), clock())
    return season, week


def _game_status(game: dict[str, Any], pub: dict[str, Any] | None, now: datetime) -> dict[str, Any]:
    started = datetime.fromisoformat(game["kickoff_utc"]) <= now
    if pub is None:
        status = "no_pregame_snapshot" if started else "awaiting_data"
    else:
        status = "frozen" if (pub["frozen"] or started) else "pregame"
    return {"freeze_status": status, "snapshot_id": pub["snapshot_id"] if pub else None,
            "quote_time": pub["quote_time"] if pub else None, "snapshot_time": pub["snapshot_time"] if pub else None,
            "published_at": pub["published_at"] if pub else None, "source": pub["source"] if pub else None,
            "frozen_at": pub["frozen_at"] if pub else None}


@app.get("/api/health")
def health() -> dict[str, Any]:
    return {"ok": True, "db": str(DB_PATH)}


def _venue_summary(run: dict[str, Any] | None) -> dict[str, Any] | None:
    """Second-venue counts from the last successful refresh (thresholds tightened/filled, conflicts)."""
    try:
        pm = json.loads(run["stats"] or "{}").get("polymarket") if run else None
    except (TypeError, ValueError):
        return None
    if not pm or not pm.get("enabled"):
        return None
    th, cf = pm.get("thresholds") or {}, pm.get("conflicts") or {}
    return {"events": pm.get("events", 0), "mapped_markets": pm.get("mapped", 0), "errors": pm.get("errors") or [],
            "tightened": th.get("tightened", 0), "filled": th.get("filled", 0), "unchanged": th.get("unchanged", 0),
            "crossed": cf.get("crossed", 0), "cleared_on_recheck": cf.get("cleared_on_recheck", 0),
            "resolved_kalshi": cf.get("resolved_depth_kalshi", 0),
            "resolved_polymarket": cf.get("resolved_depth_polymarket", 0),
            "resolved_fallback": cf.get("resolved_fallback_kalshi", 0) + cf.get("resolved_fallback_polymarket", 0)}


def _px_summary(run: dict[str, Any] | None) -> dict[str, Any] | None:
    """ProphetX state and counts from the last successful refresh (None before its first run)."""
    try:
        px = json.loads(run["stats"] or "{}").get("prophetx") if run else None
    except (TypeError, ValueError):
        return None
    if not px:
        return None
    th, cf = px.get("thresholds") or {}, px.get("conflicts") or {}
    return {"enabled": bool(px.get("enabled")), "reason": px.get("reason"), "unauthorized": bool(px.get("unauthorized")),
            "errors": px.get("errors") or [], "events": px.get("events", 0), "usable_lines": px.get("mapped", 0),
            "tightened": th.get("tightened", 0), "added": th.get("added", 0), "unchanged": th.get("unchanged", 0),
            "conflicts": cf.get("persistent", 0), "won": th.get("won_conflict", 0), "lost": th.get("lost_conflict", 0),
            "dropped": th.get("dropped", 0)}


@app.get("/api/meta")
def meta() -> dict[str, Any]:
    conn = db()
    seasons = [r["season"] for r in conn.execute("SELECT DISTINCT season FROM games ORDER BY season DESC")]
    try:
        season, week = _season_week(None, None)
        weeks = sorted({g["week"] for g in storage.games_for(conn, season)})
    except HTTPException:
        season, week, weeks = None, None, []
    runs = storage.last_runs(conn, 5)
    sources = [dict(r) for r in conn.execute("SELECT * FROM source_status ORDER BY source")]
    last_ok = next((r for r in runs if r["status"] == "ok"), None)
    return {
        "venue_summary": _venue_summary(last_ok),
        "prophetx_summary": _px_summary(last_ok),
        "mode": storage.get_meta(conn, "mode") or "live", "fixture_note": storage.get_meta(conn, "fixture_note"),
        "now": clock().isoformat(), "seasons": seasons, "season": season, "week": week, "weeks": weeks,
        "platforms": [{"key": k, "label": PLATFORM_LABELS[k]} for k in PLATFORMS],
        "receptions": [{"key": k, "label": RECEPTION_LABELS[k], "points": v} for k, v in RECEPTIONS.items()],
        "positions": list(POSITIONS), "defaults": {"platform": "espn", "reception": "ppr", "position": "All"},
        "last_publish": storage.get_meta(conn, "last_publish"), "last_successful_refresh": last_ok,
        "recent_runs": runs, "sources": sources, "estimation_version": estimation()["version"],
        "timezone_note": "Dates and times are shown in America/New_York (ET); stored in UTC.",
    }


@app.get("/api/schedule")
def schedule(season: int | None = None, week: int | None = None) -> dict[str, Any]:
    season, week = _season_week(season, week)
    conn = db()
    games = storage.games_for(conn, season, week)
    pubs = storage.published_snapshots(conn, [g["game_id"] for g in games])
    now = clock()
    out = []
    for g in games:
        st = _game_status(g, pubs.get(g["game_id"]), now)
        out.append({**g, **et_fields(g["kickoff_utc"]), **st,
                    "away_name": T.BY_ID[g["away_team"]].full_name, "home_name": T.BY_ID[g["home_team"]].full_name})
    all_weeks = sorted({x["week"] for x in storage.games_for(conn, season)})
    return {"season": season, "week": week, "weeks": all_weeks, "games": out}


@app.get("/api/teams")
def teams(season: int | None = None, week: int | None = None) -> dict[str, Any]:
    season, week = _season_week(season, week)
    conn = db()
    games = storage.games_for(conn, season, week)
    pubs = storage.published_snapshots(conn, [g["game_id"] for g in games])
    now = clock()
    by_team: dict[str, dict[str, Any]] = {}
    for g in games:
        st = _game_status(g, pubs.get(g["game_id"]), now)
        for side, team, opp in (("away", g["away_team"], g["home_team"]), ("home", g["home_team"], g["away_team"])):
            by_team[team] = {"game_id": g["game_id"], "opponent": opp, "home_away": side,
                             "kickoff_utc": g["kickoff_utc"], **et_fields(g["kickoff_utc"]), **st}
    confs = []
    for conf in ("AFC", "NFC"):
        divs = []
        for div in ("East", "North", "South", "West"):
            rows = []
            for t in T.TEAMS:
                if t.conference != conf or t.division != div:
                    continue
                g = by_team.get(t.team_id)
                rows.append({"team_id": t.team_id, "name": t.full_name, "nickname": t.nickname,
                             "status": "bye" if g is None else ("available" if g["snapshot_id"] else "unavailable"),
                             "game": g})
            divs.append({"division": f"{conf} {div}", "teams": rows})
        confs.append({"conference": conf, "divisions": divs})
    return {"season": season, "week": week, "conferences": confs}


def _row_result(g: dict[str, Any], pub: dict[str, Any] | None, s: dict[str, Any] | None,
                act: dict[str, Any] | None, pr: Any, now: datetime, game_has_stats: bool) -> dict[str, Any]:
    """Game state, actual points and (when valid) finish percentile under the view's scoring.

    Once a final game's official stats are published, a subject with no line recorded no stats
    (did not play): that is a real 0, not a pending score.
    """
    state = game_state(g, now)
    pts = actual_points(act, pr)
    note = None
    if act is None and state == "final" and game_has_stats:
        pts, note = 0.0, "no stats recorded (did not play)"
    status = result_status(state, pts is not None)
    grid = None
    if s is not None and pub is not None and valid_pregame(pub.get("snapshot_time"), g["kickoff_utc"]):
        grid, _ = forecast_grid(pub["snapshot_id"], s, pr)
    res = outcome(grid, status, pts)
    res["actual_note"] = note
    res["forecast_available"] = grid is not None
    res["actual_revision"] = act["revision"] if act else None
    return res


def _rows(season: int, week: int, platform: str, reception: str) -> list[dict[str, Any]]:
    conn = db()
    games = storage.games_for(conn, season, week)
    pubs = storage.published_snapshots(conn, [g["game_id"] for g in games])
    acts = storage.actuals_for(conn, [g["game_id"] for g in games])
    pr = preset(platform, reception)
    now = clock()
    rows = []
    for g in games:
        pub = pubs.get(g["game_id"])
        st = _game_status(g, pub, now)
        seen: set[str] = set()
        has_stats = any(gid == g["game_id"] for gid, _ in acts)
        if pub:
            p = payload(pub["snapshot_id"])
            for s in p["subjects"]:
                sc = score_subject(s, pr)
                d = s.get("direct") or {}
                mm = d.get("market_mean") or {}
                act = acts.get((g["game_id"], s["subject_id"]))
                seen.add(s["subject_id"])
                if s["position"] == "K":  # the kicker forecast is team-based: fall back to the team's kicker
                    team_k = acts.get((g["game_id"], f"K_{s['team']}"))
                    act = act or team_k
                    if team_k:
                        seen.add(team_k["extra"].get("kicker_id", ""))
                rows.append({
                    "subject_id": s["subject_id"], "game_id": g["game_id"], "name": s["name"], "team": s["team"],
                    "opponent": s["opponent"], "home_away": "home" if s["team"] == g["home_team"] else "away",
                    "position": s["position"], "points": sc["points"], "low": sc["low"], "high": sc["high"],
                    "complete": s["complete"], "missing_required": s["missing_required"], "coverage": s["coverage"],
                    "flags": s["flags"], "kickoff_utc": g["kickoff_utc"], **et_fields(g["kickoff_utc"]),
                    "quote_time": p.get("quote_time"), "snapshot_time": p["snapshot_time"], "source": p["source"],
                    "freeze_status": st["freeze_status"], "roster_status": s.get("roster_status"),
                    "direct_market_mean": mm.get("mean"), "has_direct": bool(d),
                    "kicker_confidence": (s.get("kicker") or {}).get("confidence"),
                    **_row_result(g, pub, s, act, pr, now, has_stats),
                })
        # Actual results with no saved pregame forecast: shown, never ranked, no percentile.
        for (gid, sid), act in acts.items():
            if gid != g["game_id"] or sid in seen or sid.startswith("K_"):
                continue
            rows.append({
                "subject_id": sid, "game_id": gid, "name": act["name"], "team": act["team"],
                "opponent": act["opponent"], "home_away": "home" if act["team"] == g["home_team"] else "away",
                "position": act["position"], "points": None, "low": None, "high": None, "complete": False,
                "missing_required": [], "coverage": {}, "flags": [], "kickoff_utc": g["kickoff_utc"],
                **et_fields(g["kickoff_utc"]), "quote_time": None, "snapshot_time": None, "source": act["source"],
                "freeze_status": st["freeze_status"], "roster_status": None, "direct_market_mean": None,
                "has_direct": False, "kicker_confidence": None, **_row_result(g, None, None, act, pr, now, True),
            })
    return rows


def _filter_position(rows: list[dict[str, Any]], position: str) -> list[dict[str, Any]]:
    if position == "All":
        return rows
    if position == "FLEX":
        return [r for r in rows if r["position"] in FLEX_POSITIONS]
    return [r for r in rows if r["position"] == position]


@app.get("/api/projections")
def projections(season: int | None = None, week: int | None = None, platform: str = "espn",
                reception: str = "ppr", position: str = "All", game_id: str | None = None,
                team: str | None = None, q: str | None = None) -> dict[str, Any]:
    if platform not in PLATFORMS or reception not in RECEPTIONS or position not in POSITIONS:
        raise HTTPException(400, "unknown platform, reception or position")
    season, week = _season_week(season, week)
    rows = _filter_position(_rows(season, week, platform, reception), position)
    if game_id:
        rows = [r for r in rows if r["game_id"] == game_id]
    if team:
        rows = [r for r in rows if r["team"] == team]
    if q:
        ql = q.lower()
        rows = [r for r in rows if ql in r["name"].lower() or ql in r["team"].lower()]
    rows.sort(key=lambda r: (not r["complete"], r["points"] is None, -(r["points"] or 0.0),
                             -(r["actual"] or 0.0), r["name"]))
    rank = 0
    for r in rows:
        if r["complete"]:
            rank += 1
            r["rank"] = rank
        else:
            r["rank"] = None
    pr = presets()[platform]
    return {"season": season, "week": week, "platform": platform, "reception": reception, "position": position,
            "preset_version": pr.version, "rows": rows}


@app.get("/api/subject")
def subject(game_id: str, subject_id: str, platform: str = "espn", reception: str = "ppr") -> dict[str, Any]:
    return subject_detail(game_id, subject_id, preset(platform, reception))


def subject_detail(game_id: str, subject_id: str, pr: Any) -> dict[str, Any]:
    """Player detail under one scoring preset (a platform preset, or a league's translated rules)."""
    conn = db()
    pubs = storage.published_snapshots(conn, [game_id])
    game_row = conn.execute("SELECT * FROM games WHERE game_id=?", (game_id,)).fetchone()
    if game_row is None:
        raise HTTPException(404, "unknown game")
    game = dict(game_row)
    acts = storage.actuals_for(conn, [game_id])
    now = clock()
    p = payload(pubs[game_id]["snapshot_id"]) if game_id in pubs else None
    s = next((x for x in p["subjects"] if x["subject_id"] == subject_id), None) if p else None
    act = acts.get((game_id, subject_id))
    if s is not None and s["position"] == "K":
        act = act or acts.get((game_id, f"K_{s['team']}"))
    has_stats = bool(acts)
    preset_info = {"key": pr.key, "label": pr.label, "version": pr.version, "verified_on": pr.verified_on,
                   "reception": pr.reception, "sources": list(pr.sources), "assumptions": list(pr.assumptions)}
    result = _row_result(game, pubs.get(game_id), s, act, pr, now, has_stats)
    actual = {**result, "stats": act["stats"] if act else None, "source": act["source"] if act else None,
              "updated_at": act["updated_at"] if act else None, "name": act["name"] if act else None}
    if s is None:
        if act is None:
            raise HTTPException(404, "subject not in snapshot and no actual result")
        # Actual result with no saved pregame forecast: no distribution, no percentile.
        return {"subject": {"subject_id": subject_id, "name": act["name"], "kalshi_name": None, "team": act["team"],
                            "opponent": act["opponent"], "position": act["position"], "kind": act["kind"],
                            "roster_status": None, "coverage": {}, "flags": [], "missing_required": [],
                            "complete": False, "direct": None},
                "game": {**game, **et_fields(game["kickoff_utc"])}, "forecast_available": False,
                "scoring": None, "components": {}, "distribution": None, "ladders": {}, "actual": actual,
                "snapshot": {**_game_status(game, pubs.get(game_id), now), "model_version": None,
                             "estimation_version": None, "historical_version": None},
                "preset": preset_info}
    assert p is not None
    sc = score_subject(s, pr)
    ladder_keys = {c["ladder"] for c in s["components"].values() if c.get("ladder")}
    if s.get("components", {}).get("pat_made", {}).get("ladder"):
        ladder_keys.add(s["components"]["pat_made"]["ladder"])
    st = _game_status(game, pubs[game_id], now)
    return {
        "subject": {k: v for k, v in s.items() if k != "components"}, "game": {**game, **et_fields(game["kickoff_utc"])},
        "forecast_available": result["forecast_available"],
        "scoring": sc, "components": s["components"], "distribution": points_distribution(s, sc, pr),
        "actual": actual,
        "ladders": {k: p["ladders"][k] for k in ladder_keys if k in p["ladders"]},
        "snapshot": {"snapshot_time": p["snapshot_time"], "quote_time": p.get("quote_time"), "source": p["source"],
                     "model_version": p["model_version"], "estimation_version": p["estimation_version"],
                     "historical_version": p.get("historical_version"), **st},
        "preset": preset_info,
    }


@app.get("/api/unmapped")
def unmapped(season: int | None = None, week: int | None = None) -> dict[str, Any]:
    season, week = _season_week(season, week)
    ids = [g["game_id"] for g in storage.games_for(db(), season, week)]
    rows = storage.unmapped_contracts(db(), ids)
    by_design = ("protected variant", "partial-game period", "season-long or weekly-leader")
    unmapped_rows = [r for r in rows if not (r["excluded_reason"] or "").startswith(by_design)]
    excluded: dict[str, int] = {}
    for r in rows:
        if r not in unmapped_rows:
            excluded[r["excluded_reason"]] = excluded.get(r["excluded_reason"], 0) + 1
    return {"season": season, "week": week, "unmapped_count": len(unmapped_rows), "unmapped": unmapped_rows,
            "excluded_by_design": excluded}


@app.get("/api/presets")
def preset_list() -> dict[str, Any]:
    return {k: {"label": v.label, "version": v.version, "verified_on": v.verified_on, "sources": list(v.sources),
                "offense": v.offense, "kicking": v.kicking, "dst": v.dst, "assumptions": list(v.assumptions)}
            for k, v in presets().items()}


from .league_api import router as league_router  # noqa: E402  (My League endpoints)

app.include_router(league_router)

DIST = REPO_ROOT / "frontend" / "dist"
if DIST.exists():
    app.mount("/assets", StaticFiles(directory=DIST / "assets"), name="assets")

    @app.get("/{path:path}", include_in_schema=False)
    def spa(path: str) -> FileResponse:
        target = DIST / path
        if path and target.is_file():
            return FileResponse(target)
        return FileResponse(DIST / "index.html")
