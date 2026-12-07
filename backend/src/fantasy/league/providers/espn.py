"""ESPN: public leagues over the read-only fantasy API; private leagues by snapshot.

Public:  GET lm-api-reads.fantasy.espn.com/apis/v3/games/ffl/seasons/{season}/segments/0/leagues/{id}
         ?view=mSettings&view=mTeam&view=mBoxscore&view=mMatchupScore&scoringPeriodId={week}
         A private league answers 401; we then offer the snapshot import.

Snapshot (connection = "snapshot", never refreshes by itself): either
  * the raw JSON of that same URL, saved from a browser tab where the user is
    signed in to ESPN (one file per week; re-import to add or update weeks), or
  * the documented provider-neutral format in docs/leagues.md
    (``"format": "fantasy-league-snapshot/1"``; example at /api/leagues/snapshot-example).
We never ask for passwords or cookies.

Schedule: every response carries the whole season's ``schedule`` (home/away team
IDs per ``matchupPeriodId``); lineups are present only for the requested scoring
period. ``settings.scheduleSettings.matchupPeriods`` maps a matchup period to its
NFL weeks, so a two-week playoff matchup is one matchup under both weeks. An entry
without an away team is a confirmed bye. ESPN publishes playoff entries only once
the teams are known and exposes no "winner of" dependency, so unresolved ESPN
playoff slots are not shown.

The stat-ID table follows ESPN's public API field names (statId -> points per
unit). It is fixture-tested; rules we cannot translate become coverage gaps.
"""

from __future__ import annotations

import re
from typing import Any

from ..model import Http, ImportedLeague, LeagueTeam, Pairing, ProviderError, Starter, TeamWeek
from ..scoring import CANONICAL, YARD_BONUS, LeagueScoring, yard_bonus_key

API = "https://lm-api-reads.fantasy.espn.com/apis/v3/games/ffl/seasons/{season}/segments/0/leagues/{league_id}"
VIEWS = ["mSettings", "mTeam", "mBoxscore", "mMatchupScore"]
SNAPSHOT_FORMAT = "fantasy-league-snapshot/1"

PRO_TEAM = {1: "ATL", 2: "BUF", 3: "CHI", 4: "CIN", 5: "CLE", 6: "DAL", 7: "DEN", 8: "DET", 9: "GB", 10: "TEN",
            11: "IND", 12: "KC", 13: "LV", 14: "LA", 15: "MIA", 16: "MIN", 17: "NE", 18: "NO", 19: "NYG", 20: "NYJ",
            21: "PHI", 22: "ARI", 23: "PIT", 24: "LAC", 25: "SF", 26: "SEA", 27: "TB", 28: "WAS", 29: "CAR", 30: "JAX",
            33: "BAL", 34: "HOU"}
POSITION = {1: "QB", 2: "RB", 3: "WR", 4: "TE", 5: "K", 16: "D/ST"}
SLOT = {0: "QB", 2: "RB", 3: "WRRB_FLEX", 4: "WR", 5: "WRTE_FLEX", 6: "TE", 7: "SUPER_FLEX", 16: "DEF", 17: "K",
        20: "BN", 21: "IR", 23: "FLEX"}
# statId -> canonical key (points per unit)
STAT = {3: "pass_yd", 4: "pass_td", 19: "pass_2pt", 20: "pass_int", 24: "rush_yd", 25: "rush_td", 26: "rush_2pt",
        42: "rec_yd", 43: "rec_td", 44: "rec_2pt", 53: "rec", 72: "fum_lost", 63: "fum_rec_td",
        74: "fgm_50p", 77: "fgm_40_49", 80: "fgm_0_39", 198: "fgm_50_59", 201: "fgm_60p", 85: "fgmiss",
        86: "xpm", 88: "xpmiss", 95: "int", 96: "fum_rec", 97: "blk_kick", 98: "safe", 99: "sack",
        106: "ff", 93: "def_td", 101: "def_st_td", 102: "def_st_td", 103: "def_td", 104: "def_td",
        0: "pass_att", 1: "pass_cmp", 2: "pass_inc", 23: "rush_att", 58: "rec_tgt", 68: "fum", 64: "pass_sack",
        114: "kr_yd", 115: "pr_yd", 120: "pts_allow", 127: "yds_allow"}
PA = {89: (0, 0), 90: (1, 6), 91: (7, 13), 92: (14, 17), 121: (18, 21), 122: (22, 27), 123: (28, 34), 124: (35, 45),
      125: (46, 999)}
YA = {128: (-999, 99), 129: (100, 199), 130: (200, 299), 131: (300, 349), 132: (350, 399), 133: (400, 449),
      134: (450, 499), 135: (500, 549), 136: (550, 9999)}
# Bracketed game bonuses (300-399 then 400+): turned into cumulative threshold bonuses.
GAME_BONUS = {15: ("pass", 300), 16: ("pass", 400), 35: ("rush", 100), 36: ("rush", 200), 56: ("rec", 100),
              57: ("rec", 200)}
SLOT_REC_BONUS = {"0": "bonus_rec_qb", "2": "bonus_rec_rb", "4": "bonus_rec_wr", "6": "bonus_rec_te"}
# Team-defense rules. ESPN often stores their value only as a D/ST override (``pointsOverrides["16"]``,
# 16 = the D/ST slot) with ``points`` 0, so the override is the value that applies to a D/ST.
DST_SLOT = "16"
DST_KEYS = {"int", "fum_rec", "blk_kick", "safe", "sack", "ff", "def_td", "def_st_td", "pts_allow", "yds_allow"}
DST_STAT_IDS = set(PA) | set(YA) | {sid for sid, k in STAT.items() if k in DST_KEYS} | {206, 209}


def _item_points(item: dict[str, Any]) -> float:
    """Points per unit for one scoring item; a team-defense stat uses its D/ST override when it has one."""
    sid = int(item["statId"])
    over = (item.get("pointsOverrides") or {}).get(DST_SLOT)
    if sid in DST_STAT_IDS and over is not None:
        return float(over)
    return float(item.get("points") or 0)


def parse_input(text: str) -> tuple[str, int | None, str | None]:
    """(league_id, season, team_id) from an ESPN URL or a bare ID."""
    t = text.strip()
    lid = re.search(r"leagueId=(\d+)", t)
    if lid:
        season = re.search(r"seasonId=(\d{4})", t)
        team = re.search(r"teamId=(\d+)", t)
        return lid.group(1), int(season.group(1)) if season else None, team.group(1) if team else None
    if re.fullmatch(r"\d{3,12}", t):
        return t, None, None
    raise ProviderError("Enter an ESPN league URL (it contains leagueId=...) or the numeric league ID")


def api_url(league_id: str, season: int, week: int | None = None) -> str:
    q = "&".join(f"view={v}" for v in VIEWS)
    return API.format(season=season, league_id=league_id) + f"?{q}" + (f"&scoringPeriodId={week}" if week else "")


def scoring_from_espn(settings: dict[str, Any]) -> LeagueScoring:
    canon: dict[str, float] = {}
    unknown: dict[str, float] = {}
    pa, ya = [], []
    bonus: dict[str, dict[int, float]] = {}
    for item in (settings.get("scoringSettings") or {}).get("scoringItems") or []:
        sid, pts = int(item["statId"]), _item_points(item)
        if sid in PA:
            pa.append([*PA[sid], pts])
        elif sid in YA:
            ya.append([*YA[sid], pts])
        elif sid in GAME_BONUS:
            kind, thr = GAME_BONUS[sid]
            bonus.setdefault(kind, {})[thr] = pts
        elif sid in STAT:
            key = STAT[sid]
            if key == "fgm_0_39":
                for k in ("fgm_0_19", "fgm_20_29", "fgm_30_39"):
                    canon[k] = pts
            elif key == "fgm_50p":
                canon.setdefault("fgm_50_59", pts)
                canon.setdefault("fgm_60p", pts)
            elif key in CANONICAL:
                canon[key] = pts
            else:
                unknown[key] = pts
            if key == "rec":
                for slot, override in (item.get("pointsOverrides") or {}).items():
                    if slot in SLOT_REC_BONUS:
                        canon[SLOT_REC_BONUS[slot]] = float(override) - pts
        elif pts:
            unknown[f"espn_stat_{sid}"] = pts
    for kind, steps in bonus.items():  # 300-399: b1, 400+: b2  ->  >=300: b1, >=400: b2 - b1
        prev = 0.0
        for thr in sorted(steps):
            key = f"bonus_{kind}_yd_{thr}"
            if key in YARD_BONUS:
                canon[key] = steps[thr] - prev
                prev = steps[thr]
    sc = settings.get("scoringSettings") or {}
    tie = sc.get("matchupTieRule")
    return LeagueScoring(canon, sorted(pa) or None, sorted(ya) or None, unknown, precision=2,
                         tiebreak=None if tie in (None, "NONE") else str(tie))


def _team_name(t: dict[str, Any]) -> str:
    return t.get("name") or " ".join(x for x in (t.get("location"), t.get("nickname")) if x) or f"Team {t['id']}"


def _entry(e: dict[str, Any]) -> Starter:
    pl = (e.get("playerPoolEntry") or {}).get("player") or {}
    pos = POSITION.get(pl.get("defaultPositionId"), "")
    team = PRO_TEAM.get(pl.get("proTeamId"))
    pts = (e.get("playerPoolEntry") or {}).get("appliedStatTotal")
    name = pl.get("fullName") or str(e.get("playerId"))
    return Starter(SLOT.get(e.get("lineupSlotId"), "BN"), str(e.get("playerId")), name, pos, team,
                   None if pts is None else float(pts))


def parse_league(body: dict[str, Any], connection: str, team_hint: str | None = None) -> ImportedLeague:
    """Parse an ESPN league API response (public fetch or saved snapshot) for one scoring period."""
    if "settings" not in body or "teams" not in body:
        raise ProviderError("That file is not an ESPN league API response (missing settings/teams)")
    settings = body["settings"]
    members = {m.get("id"): m.get("displayName") or "" for m in body.get("members") or []}
    teams = [LeagueTeam(str(t["id"]), _team_name(t), members.get(t.get("primaryOwner"), ""),
                        [o for o in t.get("owners") or [] if o]) for t in body["teams"]]
    counts = (settings.get("rosterSettings") or {}).get("lineupSlotCounts") or {}
    slots: list[str] = []
    for sid, n in sorted(counts.items(), key=lambda kv: int(kv[0])):
        if int(n) and int(sid) in SLOT:
            slots += [SLOT[int(sid)]] * int(n)
    period = int(body.get("scoringPeriodId") or (body.get("status") or {}).get("currentMatchupPeriod") or 1)
    periods = {int(k): sorted(int(x) for x in v)
               for k, v in ((settings.get("scheduleSettings") or {}).get("matchupPeriods") or {}).items()}
    weeks: dict[int, list[TeamWeek]] = {}
    schedule: dict[int, list[Pairing]] = {}
    playoff_mps = sorted({int(m.get("matchupPeriodId") or 0) for m in body.get("schedule") or []
                          if (m.get("playoffTierType") or "NONE") != "NONE"})
    for i, m in enumerate(body.get("schedule") or []):
        mp = int(m.get("matchupPeriodId") or 0)
        legs = periods.get(mp) or [mp]
        tier = m.get("playoffTierType") or "NONE"
        home, away = (m.get("home") or {}).get("teamId"), (m.get("away") or {}).get("teamId")
        kind = "regular" if tier == "NONE" else "playoff" if tier == "WINNERS_BRACKET" else "consolation"
        label = None if kind == "regular" else (
            f"Playoff round {playoff_mps.index(mp) + 1}" if kind == "playoff" else "Consolation")
        if home is not None and away is None:
            p = Pairing(f"e{m.get('id', i)}", legs, [str(home), None], [None, "Bye"], "bye", label or "Bye", i)
        else:
            p = Pairing(f"e{m.get('id', i)}", legs, [None if home is None else str(home),
                                                     None if away is None else str(away)],
                        [None if home is not None else "Opponent TBD", None if away is not None else "Opponent TBD"],
                        kind, label, i)
        for w in legs:
            schedule.setdefault(w, []).append(p)
        for side in ("home", "away"):
            t = m.get(side)
            if not t:
                continue
            ros = (t.get("rosterForCurrentScoringPeriod") or t.get("rosterForMatchupPeriod") or {}).get("entries")
            if ros is None or period not in legs:
                continue  # lineups are only present for the requested scoring period
            entries = [_entry(e) for e in ros]
            starters = [e for e in entries if e.slot not in ("BN", "IR")]
            bench = [e for e in entries if e.slot in ("BN", "IR")]
            # Slots with no entry are explicitly empty.
            need = list(slots)
            for s in starters:
                if s.slot in need:
                    need.remove(s.slot)
            starters += [Starter(s, None, "Empty", "", None, 0.0, None, "empty slot") for s in need
                         if s not in ("BN", "IR")]
            official = t.get("totalPoints")
            if len(legs) > 1:  # multi-week matchup: this period's points, not the running total
                official = (t.get("pointsByScoringPeriod") or {}).get(str(period))
            weeks.setdefault(period, []).append(TeamWeek(str(t["teamId"]), str(m.get("id")), starters, bench,
                                                         None if official is None else float(official)))
    all_weeks = sorted({w for legs in periods.values() for w in legs} | set(schedule))
    for w in range(all_weeks[0] if all_weeks else 1, (all_weeks[-1] if all_weeks else 0) + 1):
        schedule.setdefault(w, [])
    return ImportedLeague("espn", str(body.get("id")), int(body.get("seasonId")), settings.get("name") or
                          f"ESPN league {body.get('id')}", connection, scoring_from_espn(settings), slots, teams,
                          weeks, int((body.get("status") or {}).get("latestScoringPeriod") or period), team_hint,
                          raw_scoring=settings.get("scoringSettings") or {},
                          schedule=schedule, season_weeks=(all_weeks[0], all_weeks[-1]) if all_weeks else None)


def fetch_public(http: Http, league_id: str, season: int, week: int | None, team_hint: str | None,
                 history: bool = True) -> ImportedLeague:
    try:
        first = http.get(api_url(league_id, season, week))
    except ProviderError as exc:
        if exc.kind in ("private", "not_found"):
            raise ProviderError(
                "This ESPN league is private (or not found for that season), so it can't be read without signing in. "
                "Import a snapshot instead.", "private",
                {"league_id": league_id, "season": season, "api_url": api_url(league_id, season, week)}) from exc
        raise
    league = parse_league(first, "live", team_hint)
    if history:
        for wk in range(1, league.current_week):
            if wk in league.weeks:
                continue
            try:
                league.weeks.update(parse_league(http.get(api_url(league_id, season, wk)), "live").weeks)
            except ProviderError:
                break
    return league


def parse_snapshot(body: dict[str, Any]) -> ImportedLeague:
    """Documented snapshot format, or raw ESPN API JSON saved from a signed-in browser tab."""
    if body.get("format") != SNAPSHOT_FORMAT:
        return parse_league(body, "snapshot")
    sc = dict(body.get("scoring") or {})
    pa = sc.pop("points_allowed", None)
    ya = sc.pop("yards_allowed", None)
    canon = {k: float(v) for k, v in sc.items() if k in CANONICAL or yard_bonus_key(k)}
    unknown = {k: float(v) for k, v in sc.items() if k not in canon and isinstance(v, (int, float))}
    weeks: dict[int, list[TeamWeek]] = {}
    for wk, rows in (body.get("weeks") or {}).items():
        tw = []
        for r in rows:
            def st(x: dict[str, Any], default_slot: str) -> Starter:
                if x.get("empty"):
                    return Starter(x.get("slot") or default_slot, None, "Empty", "", None, 0.0, None, "empty slot")
                return Starter(x.get("slot") or default_slot, str(x.get("id") or x.get("name")), x.get("name") or "",
                               x.get("position") or "", x.get("nfl_team"),
                               None if x.get("points") is None else float(x["points"]))
            tw.append(TeamWeek(str(r["team_id"]), None if r.get("matchup_id") is None else str(r["matchup_id"]),
                               [st(x, "FLEX") for x in r.get("starters") or []],
                               [st(x, "BN") for x in r.get("bench") or []],
                               None if r.get("official_points") is None else float(r["official_points"])))
        weeks[int(wk)] = tw
    teams = [LeagueTeam(str(t["team_id"]), t.get("name") or f"Team {t['team_id']}", t.get("owner") or "")
             for t in body.get("teams") or []]
    current = int(body.get("current_week") or (max(weeks) if weeks else 1))
    schedule: dict[int, list[Pairing]] = {}
    for wk, rows in weeks.items():
        groups: dict[str, list[str]] = {}
        for r in rows:
            if r.matchup_id is not None:
                groups.setdefault(r.matchup_id, []).append(r.team_id)
        schedule[wk] = [Pairing(f"m{mid}", [wk], (tids + [None, None])[:2], order=i)
                        for i, (mid, tids) in enumerate(sorted(groups.items()))]
    for wk, rows in (body.get("schedule") or {}).items():  # optional: future pairings without lineups
        schedule[int(wk)] = [Pairing(str(r.get("key") or f"s{int(wk)}-{i}"), [int(x) for x in r.get("weeks") or [wk]],
                                     ([None if t is None else str(t) for t in r.get("teams") or []] + [None, None])[:2],
                                     list(r.get("placeholders") or [None, None]), r.get("kind") or "regular",
                                     r.get("label"), i) for i, r in enumerate(rows)]
    return ImportedLeague(body.get("provider") or "espn", str(body.get("league_id") or "snapshot"),
                          int(body["season"]), body.get("name") or "Imported league", "snapshot",
                          LeagueScoring(canon, pa, ya, unknown, int(body.get("precision", 2))),
                          list(body.get("roster_slots") or []), teams, weeks, current,
                          str(body["my_team_id"]) if body.get("my_team_id") is not None else None, raw_scoring=sc,
                          schedule=schedule)
