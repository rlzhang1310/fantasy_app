"""Weekly league scoreboard: every published pairing of a week, plus one opened matchup.

The rows come from the host's schedule (``league_matchups``). Lineups, actual
scores and projections are attached to a pairing independently, so a pairing
whose lineups or Kalshi props don't exist yet is still listed ("Lineup pending",
"Projections pending"). Leagues imported before schedules were stored fall back to
the pairings implied by their stored lineups' matchup IDs.

Sides are A and B. In the user's own matchup A is the user's team; otherwise A is
the host's first team (or the team the caller asked to follow).
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from datetime import datetime
from typing import Any, Callable

from .. import storage
from ..config import MODEL_VERSION
from ..results import live
from . import store
from .matchup import Context, Leg, StarterResult, build_pairing, resolve_starter, summarize_pairing
from .model import Pairing


class Weeks:
    """Per-request cache of NFL-week contexts and stored lineups."""

    def __init__(self, conn: sqlite3.Connection, owner: str, league: dict[str, Any], now: datetime,
                 payload: Callable[[int], dict[str, Any]]):
        self.conn, self.owner, self.league, self.now, self.payload = conn, owner, league, now, payload
        self._ctx: dict[int, Context] = {}
        self._lus: dict[int, dict[str, dict[str, Any]]] = {}

    def ctx(self, week: int) -> Context:
        if week not in self._ctx:
            games = storage.games_for(self.conn, self.league["season"], week)
            gids = [g["game_id"] for g in games]
            self._ctx[week] = Context(self.now, games, storage.published_snapshots(self.conn, gids), self.payload,
                                      storage.actuals_for(self.conn, gids), live.clocks_for(self.conn, gids))
        return self._ctx[week]

    def lineups(self, week: int) -> dict[str, dict[str, Any]]:
        if week not in self._lus:
            self._lus[week] = store.lineups(self.conn, self.owner, self.league["league_key"], week)
        return self._lus[week]

    def legs(self, p: Pairing, a: str | None, b: str | None) -> list[Leg]:
        return [Leg(w, self.ctx(w), self.lineups(w).get(a) if a else None, self.lineups(w).get(b) if b else None)
                for w in p.weeks]

    def versions(self, weeks: list[int]) -> dict[str, Any]:
        snaps, acts = {}, []
        for w in weeks:
            c = self.ctx(w)
            snaps.update({g: p["snapshot_id"] for g, p in c.pubs.items()})
            acts += [(f"{g}|{s}", a["revision"]) for (g, s), a in c.actuals.items()]
        return {"model": MODEL_VERSION, "snapshots": snaps,
                "actuals": hashlib.sha1(json.dumps(sorted(acts)).encode()).hexdigest()[:12]}


def pairings(conn: sqlite3.Connection, owner: str, league: dict[str, Any], week: int) -> list[Pairing]:
    rows = store.schedule(conn, owner, league["league_key"], week)
    if rows:
        return rows
    if store.week_states(conn, owner, league["league_key"]).get(week):
        return []  # fetched: the host has nothing published for this week
    return store.pairings_from_lineups(store.lineups(conn, owner, league["league_key"], week), week)


def orient(p: Pairing, user_team: str | None, follow: str | None = None) -> tuple[int, int]:
    """Indices (A, B) into ``p.teams``: the followed team, else the user's team, else a known team first."""
    for t in (follow, user_team):
        if t and t in p.teams:
            i = p.teams.index(t)
            return i, 1 - i
    return (0, 1) if p.teams[0] is not None or p.teams[1] is None else (1, 0)


def _team(teams: dict[str, dict[str, Any]], tid: str | None) -> dict[str, Any] | None:
    if tid is None:
        return None
    return {"team_id": tid, **{k: v for k, v in teams.get(tid, {}).items() if k in ("name", "owner_name")}}


def pairing_public(p: Pairing, week: int) -> dict[str, Any]:
    return {"key": p.key, "kind": p.kind, "label": p.label, "weeks": p.weeks,
            "leg": p.weeks.index(week) + 1 if week in p.weeks else 1, "legs_total": len(p.weeks),
            "teams": p.teams, "placeholders": p.placeholders}


def _status(p: Pairing, a: dict | None, b: dict | None) -> str:
    if p.kind == "bye":
        return "bye"
    if a is None or b is None:
        return "tbd"
    if a["all_final"] and b["all_final"] and not a["lineup_pending"] and not b["lineup_pending"]:
        return "final"
    if a["started"] or b["started"]:
        return "live"
    if a["lineup_pending"] or b["lineup_pending"]:
        return "lineup_pending"
    if a["expected_points"] is None or b["expected_points"] is None:
        return "projections_pending"
    return "upcoming"


def _side_row(side: dict | None, placeholder: str | None) -> dict[str, Any]:
    if side is None:
        return {"team_id": None, "name": None, "placeholder": placeholder or "Opponent TBD"}
    return {k: side[k] for k in ("team_id", "name", "owner_name", "current_points", "expected_points",
                                 "lineup_pending", "coverage", "all_final", "started", "provider_total")} | {
        "placeholder": None, "live_estimate": bool(side.get("live_pace")),
        "legs": [{k: leg[k] for k in ("week", "lineup", "points", "all_final")}
                                      for leg in side["legs"]]}


def build_scoreboard(conn: sqlite3.Connection, owner: str, league: dict[str, Any], week: int, now: datetime,
                     payload: Callable[[int], dict[str, Any]], rules: Any) -> dict[str, Any]:
    wk = Weeks(conn, owner, league, now, payload)
    teams = store.teams(conn, owner, league["league_key"])
    me = league.get("user_team_id")
    rows = []
    for p in pairings(conn, owner, league, week):
        i, j = orient(p, me)
        a, b = p.teams[i], p.teams[j]
        s = summarize_pairing(rules, week, wk.legs(p, a, b), _team(teams, a), _team(teams, b))
        rows.append({**pairing_public(p, week), "is_mine": bool(me) and me in p.teams,
                     "status": _status(p, s["a"], s["b"]),
                     "sides": [_side_row(s["a"], p.placeholders[i]), _side_row(s["b"], p.placeholders[j])]})
    rows.sort(key=lambda r: not r["is_mine"])  # stable sort: my matchup first, then host order
    mine = next((r["key"] for r in rows if r["is_mine"]), None)
    return {"week": week, "matchups": rows, "my_matchup": mine}


def build_detail(conn: sqlite3.Connection, owner: str, league: dict[str, Any], week: int, now: datetime,
                 payload: Callable[[int], dict[str, Any]], rules: Any, key: str | None,
                 team_id: str | None) -> dict[str, Any]:
    pairs = pairings(conn, owner, league, week)
    me = league.get("user_team_id")
    p = next((x for x in pairs if x.key == key), None) if key else None
    if p is None:
        want = team_id or me
        p = next((x for x in pairs if want and want in x.teams), None)
    if p is None:
        return {"pairing": None, "matchup": None,
                "message": "Schedule not published for this week yet." if not pairs else
                "Your team has no matchup this week."}
    i, j = orient(p, me, team_id)
    a, b = p.teams[i], p.teams[j]
    if a is None:
        return {"pairing": pairing_public(p, week), "matchup": None, "team_id": None,
                "message": "Both teams are still to be decided."}
    wk = Weeks(conn, owner, league, now, payload)
    teams = store.teams(conn, owner, league["league_key"])
    legs = wk.legs(p, a, b)
    m = build_pairing(league, rules, week, legs, _team(teams, a), _team(teams, b),  # type: ignore[arg-type]
                      wk.versions(p.weeks))
    sel = next((leg for leg in legs if leg.week == week), legs[0])
    placeholder = p.placeholders[j] if b is None else None
    return {"pairing": pairing_public(p, week), "matchup": m, "team_id": a, "opponent_placeholder": placeholder,
            "is_mine": bool(me) and me in p.teams,
            "bench": _bench(sel.a, rules, sel.ctx), "opponent_bench": _bench(sel.b, rules, sel.ctx),
            "lineup_locked": bool(sel.a and sel.a["locked"]),
            "lineup_updated_at": sel.a["updated_at"] if sel.a else None}


def _bench(lu: dict[str, Any] | None, rules: Any, ctx: Context) -> list[dict[str, Any]]:
    """Bench and IR players with the same state, forecast and actual fields as starters (display only: never
    counted). ``points`` is the host's reported number."""
    out = []
    for s in (lu or {}).get("bench", []):
        r = resolve_starter(s, rules, ctx)
        out.append({**r.public(), "slot": s["slot"], "points": s["points"]})
    return out


def league_player(conn: sqlite3.Connection, owner: str, league: dict[str, Any], week: int, now: datetime,
                  payload: Callable[[int], dict[str, Any]], rules: Any, game_id: str,
                  subject_id: str) -> StarterResult | None:
    """The player as the week's lineups resolve them (host points first, league scoring), so the player panel
    shows the same actual and percentile as the lineup row."""
    wk = Weeks(conn, owner, league, now, payload)
    for lu in wk.lineups(week).values():
        for s in [*lu["starters"], *lu.get("bench", [])]:
            if s.get("subject_id") == subject_id and s.get("provider_player_id") is not None:
                r = resolve_starter(s, rules, wk.ctx(week))
                if r.game_id == game_id:
                    return r
    return None
