"""Sleeper: public, read-only API (https://docs.sleeper.com/). No credentials.

Input may be a username, a league URL (sleeper.com/leagues/<id>/...) or a
league ID. A username discovers that season's NFL leagues and the user's team
(roster ``owner_id`` / ``co_owners``). Each week's matchup carries that week's
starters, per-player points and the official team total (``custom_points``
overrides ``points`` when a commissioner sets it).

Sleeper reports 0.0 for players whose game has not started, so provider points
are used only once the player's game has kicked off (see league/matchup.py).
The ~14 MB player directory is cached for a day as a compact file.

Schedule (checked against the live API on 2026-12-05):
  * Regular season: ``/matchups/{week}`` is published for every remaining week,
    with ``matchup_id`` pairing roster rows and a copy of the current lineup.
  * Playoffs (week >= ``playoff_week_start``): ``/matchups`` IDs are not the
    bracket, so pairings come from ``/winners_bracket`` and ``/losers_bracket``
    (``r`` round, ``m`` match, ``t1``/``t2`` roster IDs, ``t1_from``/``t2_from`` =
    {"w"|"l": match}, ``p`` placement game). Until the regular season ends the
    bracket's teams are provisional, so they are shown as "Opponent TBD".
  * ``playoff_round_type``: 0 = one week per round, 1 = two-week championship,
    2 = two weeks per round (multi-week rounds share one matchup key).
"""

from __future__ import annotations

import json
import math
import re
import time
from typing import Any

from ...config import DATA_DIR
from ..model import Http, ImportedLeague, LeagueTeam, Pairing, ProviderError, Starter, TeamWeek
from ..scoring import sleeper_scoring

BASE = "https://api.sleeper.app/v1"
POS = {"QB": "QB", "RB": "RB", "WR": "WR", "TE": "TE", "K": "K", "DEF": "D/ST", "FB": "RB"}
NON_STARTER = {"BN", "IR", "TAXI"}
PLAYERS_CACHE = DATA_DIR / "cache" / "sleeper" / "players_compact.json"


def parse_input(text: str) -> tuple[str, str]:
    """('league', id) | ('username', name)."""
    t = text.strip()
    m = re.search(r"sleeper\.(?:com|app)/leagues/(\d+)", t)
    if m:
        return "league", m.group(1)
    if re.fullmatch(r"\d{10,}", t):
        return "league", t
    if re.fullmatch(r"[A-Za-z0-9_\-.]{2,40}", t):
        return "username", t
    raise ProviderError("Enter a Sleeper username, league URL or league ID", "error")


def state(http: Http) -> dict[str, Any]:
    return http.get(f"{BASE}/state/nfl")


def discover(http: Http, username: str, season: int) -> tuple[str, list[dict[str, Any]]]:
    user = http.get(f"{BASE}/user/{username}")
    if not user:
        raise ProviderError(f"No Sleeper user named {username!r}", "not_found")
    leagues = http.get(f"{BASE}/user/{user['user_id']}/leagues/nfl/{season}") or []
    return user["user_id"], [{"league_id": lg["league_id"], "name": lg.get("name") or lg["league_id"],
                              "season": int(lg.get("season") or season), "teams": lg.get("total_rosters"),
                              "status": lg.get("status")} for lg in leagues]


def players(http: Http) -> dict[str, list[Any]]:
    """{sleeper_id: [full_name, position, team]}; cached for a day (Sleeper asks for at most daily pulls)."""
    if http.replay is None and PLAYERS_CACHE.exists() and time.time() - PLAYERS_CACHE.stat().st_mtime < 86400:
        return json.loads(PLAYERS_CACHE.read_text(encoding="utf-8"))
    raw = http.get(f"{BASE}/players/nfl") or {}
    compact = {pid: [p.get("full_name") or " ".join(x for x in (p.get("first_name"), p.get("last_name")) if x)
                     or pid, p.get("position"), p.get("team")] for pid, p in raw.items()}
    if http.replay is None:
        PLAYERS_CACHE.parent.mkdir(parents=True, exist_ok=True)
        PLAYERS_CACHE.write_text(json.dumps(compact), encoding="utf-8")
    return compact


def _starter(pid: str | None, slot: str, directory: dict[str, list[Any]], points: float | None) -> Starter:
    if not pid or pid == "0":
        return Starter(slot, None, "Empty", "", None, 0.0, None, "empty slot")
    name, pos, team = (directory.get(pid) or [pid, None, None])[:3]
    if pos == "DEF" or (pos is None and re.fullmatch(r"[A-Z]{2,3}", pid)):
        team = team or pid
        pos = "DEF"
        name = f"{team} D/ST"
    return Starter(slot, pid, name or pid, POS.get(pos or "", pos or ""), team, points)


def _round_names(matches: list[dict[str, Any]], rounds: int) -> dict[int, str]:
    """Winners-bracket match id -> "Quarterfinal 2" / "Semifinal 1" / "Championship" / "3rd place game"."""
    names: dict[int, str] = {}
    by_round: dict[int, list[dict[str, Any]]] = {}
    for m in matches:
        if m.get("p"):
            p = int(m["p"])
            names[int(m["m"])] = "Championship" if p == 1 else f"{p}{'rd' if p == 3 else 'th'} place game"
        else:
            by_round.setdefault(int(m["r"]), []).append(m)
    for r, ms in by_round.items():
        base = {rounds: "Championship", rounds - 1: "Semifinal", rounds - 2: "Quarterfinal"}.get(r, f"Round {r}")
        for i, m in enumerate(sorted(ms, key=lambda x: int(x["m"])), start=1):
            names[int(m["m"])] = base if len(ms) == 1 else f"{base} {i}"
    return names


def playoff_legs(start: int, round_type: int, rounds: int, r: int) -> list[int]:
    if round_type == 2:
        w = start + 2 * (r - 1)
        return [w, w + 1]
    w = start + r - 1
    return [w, w + 1] if round_type == 1 and r == rounds else [w]


def bracket_pairings(winners: list[dict[str, Any]], losers: list[dict[str, Any]], settings: dict[str, Any],
                     resolved: bool) -> dict[int, list[Pairing]]:
    """Playoff pairings per NFL week from Sleeper's brackets."""
    start = int(settings.get("playoff_week_start") or 0)
    rtype = int(settings.get("playoff_round_type") or 0)
    out: dict[int, list[Pairing]] = {}
    for bracket, prefix, kind in ((winners, "wb", "playoff"), (losers, "lb", "consolation")):
        if not bracket:
            continue
        rounds = max(int(m["r"]) for m in bracket)
        if kind == "playoff":
            names = _round_names(bracket, rounds)
        else:  # "Consolation round 2, game 3": numbered so "Winner of ..." names exactly one game
            names = {}
            for r in {int(m["r"]) for m in bracket}:
                ms = sorted((m for m in bracket if int(m["r"]) == r), key=lambda x: int(x["m"]))
                for i, m in enumerate(ms, start=1):
                    names[int(m["m"])] = f"Consolation round {r}" + (f", game {i}" if len(ms) > 1 else "")
        for m in sorted(bracket, key=lambda x: (int(x["r"]), int(x["m"]))):
            teams: list[str | None] = []
            ph: list[str | None] = []
            for side in ("t1", "t2"):
                src = m.get(f"{side}_from") or {}
                tid = m.get(side) if resolved else None
                teams.append(None if tid is None else str(tid))
                if tid is not None and resolved:
                    ph.append(None)
                elif src:
                    (how, ref), = src.items()
                    ph.append(f"{'Winner' if how == 'w' else 'Loser'} of {names.get(int(ref), f'match {ref}')}")
                else:
                    ph.append("Opponent TBD")
            legs = playoff_legs(start, rtype, rounds, int(m["r"]))
            p = Pairing(f"{prefix}{m['m']}", legs, teams, ph, kind, names.get(int(m["m"])),
                        order=(0 if kind == "playoff" else 1000) + int(m["r"]) * 100 + int(m["m"]))
            for w in legs:
                out.setdefault(w, []).append(p)
        if kind == "playoff" and resolved:
            # Teams that enter in round 2 without coming from round 1 have a confirmed first-round bye.
            r1 = {str(t) for m in bracket if int(m["r"]) == 1 for t in (m.get("t1"), m.get("t2")) if t is not None}
            for m in bracket:
                if int(m["r"]) != 2:
                    continue
                for side in ("t1", "t2"):
                    t = m.get(side)
                    if t is not None and not m.get(f"{side}_from") and str(t) not in r1 and not m.get("p"):
                        for w in playoff_legs(start, rtype, rounds, 1):
                            out.setdefault(w, []).append(Pairing(f"bye{t}", playoff_legs(start, rtype, rounds, 1),
                                                                 [str(t), None], [None, "Bye"], "bye",
                                                                 "First-round bye", order=900 + int(t)))
    return out


def season_last_week(settings: dict[str, Any], rounds: int | None = None) -> int:
    start = int(settings.get("playoff_week_start") or 0)
    if not start:
        return int(settings.get("last_week") or 17)
    teams = int(settings.get("playoff_teams") or 0)
    r = rounds or (math.ceil(math.log2(teams)) if teams > 1 else 1)
    return playoff_legs(start, int(settings.get("playoff_round_type") or 0), r, r)[-1]


def import_league(http: Http, league_id: str, user_id: str | None = None,
                  weeks: list[int] | None = None) -> ImportedLeague:
    lg = http.get(f"{BASE}/league/{league_id}")
    if not lg:
        raise ProviderError(f"No Sleeper league {league_id}", "not_found")
    if lg.get("sport", "nfl") != "nfl":
        raise ProviderError("That Sleeper league is not an NFL league", "error")
    st = state(http)
    season = int(lg.get("season") or st.get("season"))
    current = int(st.get("display_week") or st.get("week") or 1) if str(st.get("season")) == str(season) else 18
    users = {u["user_id"]: u for u in http.get(f"{BASE}/league/{league_id}/users") or []}
    rosters = http.get(f"{BASE}/league/{league_id}/rosters") or []
    teams, user_team = [], None
    for r in rosters:
        owners = [r.get("owner_id")] + list(r.get("co_owners") or [])
        owners = [o for o in owners if o]
        u = users.get(r.get("owner_id") or "", {})
        name = (u.get("metadata") or {}).get("team_name") or u.get("display_name") or f"Team {r['roster_id']}"
        teams.append(LeagueTeam(str(r["roster_id"]), name, u.get("display_name") or "", owners))
        if user_id and user_id in owners:
            user_team = str(r["roster_id"])
    reserve = {str(r["roster_id"]): set(r.get("reserve") or []) for r in rosters}
    slots = [s for s in lg.get("roster_positions") or [] if s not in NON_STARTER]
    directory = players(http)
    settings = lg.get("settings") or {}
    start = int(settings.get("start_week") or 1)
    po_start = int(settings.get("playoff_week_start") or 0)
    brackets: tuple[list, list] | None = None
    if po_start:
        try:
            brackets = (http.get(f"{BASE}/league/{league_id}/winners_bracket") or [],
                        http.get(f"{BASE}/league/{league_id}/losers_bracket") or [])
        except ProviderError as exc:
            if exc.kind != "not_found":
                raise
    rounds = max((int(m["r"]) for m in brackets[0]), default=0) if brackets else 0
    last = season_last_week(settings, rounds or None)
    resolved = lg.get("status") in ("post_season", "complete") or (bool(po_start) and current >= po_start)
    playoff = bracket_pairings(*brackets, settings, resolved) if brackets else {}
    wk_list = weeks or list(range(start, max(start, min(current, last)) + 1))
    out: dict[int, list[TeamWeek]] = {}
    schedule: dict[int, list[Pairing]] = {}
    for wk in wk_list:
        if wk < start or wk > last:
            continue
        try:
            ms = http.get(f"{BASE}/league/{league_id}/matchups/{wk}") or []
        except ProviderError as exc:
            if exc.kind != "not_found":
                raise
            ms = []
        if po_start and wk >= po_start:
            schedule[wk] = playoff.get(wk, [])
        else:
            groups: dict[int, list[str]] = {}
            for m in ms:
                if m.get("matchup_id") is not None:
                    groups.setdefault(int(m["matchup_id"]), []).append(str(m["roster_id"]))
            schedule[wk] = [Pairing(f"m{mid}", [wk], (sorted(t, key=int) + [None, None])[:2], order=mid)
                            for mid, t in sorted(groups.items())]
        tw = []
        for m in ms:
            if not m.get("starters"):
                continue  # lineup not supplied for this week yet
            pp = m.get("players_points") or {}
            starters_ids = list(m.get("starters") or [])
            starters = [_starter(pid, slots[i] if i < len(slots) else "FLEX", directory,
                                 (pp.get(pid) if pid in pp else None) if pid and pid != "0" else 0.0)
                        for i, pid in enumerate(starters_ids)]
            rid = str(m["roster_id"])
            bench = [_starter(pid, "IR" if pid in reserve.get(rid, set()) else "BN", directory, pp.get(pid))
                     for pid in m.get("players") or [] if pid not in starters_ids]
            official = m.get("custom_points") if m.get("custom_points") is not None else m.get("points")
            tw.append(TeamWeek(rid, None if m.get("matchup_id") is None else str(m["matchup_id"]), starters, bench,
                               None if official is None else float(official)))
        if tw:
            out[wk] = tw
    return ImportedLeague("sleeper", str(league_id), season, lg.get("name") or str(league_id), "live",
                          sleeper_scoring(lg.get("scoring_settings") or {}), list(lg.get("roster_positions") or []),
                          teams, out, current, user_team, raw_scoring=lg.get("scoring_settings") or {},
                          schedule=schedule, season_weeks=(start, last))
