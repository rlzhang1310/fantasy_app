"""Weekly league scoreboard: every published pairing, future weeks before props, playoffs, failures.

A synthetic 12-team league in the exact Sleeper API shape (``FakeHost``) is staffed
with real players that have complete week-13 forecasts in the recorded Kalshi
fixture (tests/fixtures/week13_2026). Each test starts from a database that has
the NFL calendar but **no Kalshi props**; ``add_props`` later copies the recorded
week-13 snapshots in, the way a refresh would publish them.
"""

import json
import sqlite3
import threading
from datetime import datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from fantasy import api, league_api, storage
from fantasy.league import matchup as matchup_mod
from fantasy.league import service, store
from fantasy.league.model import Http, ProviderError
from fantasy.league.providers import sleeper
from fantasy.refresh import load_fixture_nfl, run_refresh
from fantasy.results import outcomes
from fantasy.sources.kalshi import FixtureKalshi

ROOT = Path(__file__).parent / "fixtures"
FIXTURE = ROOT / "week13_2026"
SCORING = json.loads((ROOT / "league_week13" / "sleeper.json").read_text(encoding="utf-8"))["league"][
    "scoring_settings"]
UI_FIXTURES = Path(__file__).parents[1] / "frontend" / "src" / "__tests__" / "fixtures"
needs_fixture = pytest.mark.skipif(not (FIXTURE / "kalshi.json.gz").exists(), reason="recorded fixture missing")

LID = "910000000000000200"
NAMES = [f"Team {c}" for c in "ABCDEFGHIJKL"]  # roster_id i+1 -> NAMES[i]; I am Team A (roster 1)
SLOTS = ["QB", "RB", "RB", "WR", "WR", "TE", "FLEX", "K", "DEF", "BN"]
CLOCK = {"pre": "2026-12-03T23:00:00+00:00",  # week 12 final, week 13 not started
         "thu_final": "2026-12-04T22:40:00+00:00",  # week 13's Thursday-night game final, the rest to come
         "wk13_done": "2026-12-09T12:00:00+00:00",
         "wk15_done": "2026-12-23T12:00:00+00:00"}
# Who plays whom (roster IDs, host's matchup_id order). Team A is deliberately not in matchup 1.
PAIRS = {12: [(1, 2), (3, 4), (5, 6), (7, 8), (9, 10), (11, 12)],
         13: [(2, 3), (4, 5), (6, 7), (8, 9), (1, 10), (11, 12)],
         14: [(1, 12), (2, 11), (3, 10), (4, 9), (5, 8), (6, 7)]}


class FakeHost(Http):
    """A Sleeper league served from memory; tests mutate it between refreshes."""

    def __init__(self, players: dict[str, dict], lineups: dict[int, dict[int, list[str]]]):
        super().__init__(replay_dir=ROOT)  # non-None replay: never touches the real player cache
        self.players, self.lineups = players, lineups
        self.week = 12
        self.status = "in_season"
        self.settings = {"start_week": 12, "playoff_week_start": 15, "playoff_teams": 6, "playoff_round_type": 0}
        self.pairs = {w: list(v) for w, v in PAIRS.items()}
        self.points: dict[int, dict[str, float]] = {}
        self.official: dict[int, dict[int, float]] = {}
        self.winners: list[dict] = []
        self.fail: set[str] = set()

    def get(self, url, params=None, headers=None):
        self.requests += 1
        path = url.replace(sleeper.BASE, "")
        if path in self.fail:
            raise ProviderError(f"{url}: HTTP 503")
        users = [{"user_id": f"u{i}", "display_name": f"owner{i}", "metadata": {"team_name": NAMES[i - 1]}}
                 for i in range(1, 13)]
        if path == "/state/nfl":
            return {"week": self.week, "display_week": self.week, "leg": self.week, "season": "2026",
                    "season_type": "regular"}
        if path == "/user/me_user":
            return {"user_id": "u1", "display_name": "me_user"}
        if path == "/user/u1/leagues/nfl/2026":
            return [{"league_id": LID, "name": "Twelve Team Test", "season": "2026", "total_rosters": 12}]
        if path == f"/league/{LID}":
            return {"league_id": LID, "name": "Twelve Team Test", "season": "2026", "sport": "nfl",
                    "status": self.status, "total_rosters": 12, "roster_positions": SLOTS,
                    "settings": self.settings, "scoring_settings": SCORING}
        if path == f"/league/{LID}/users":
            return users
        if path == f"/league/{LID}/rosters":
            return [{"roster_id": i, "owner_id": f"u{i}", "co_owners": None, "reserve": []} for i in range(1, 13)]
        if path == "/players/nfl":
            return self.players
        if path == f"/league/{LID}/winners_bracket":
            return json.loads(json.dumps(self.winners))
        if path == f"/league/{LID}/losers_bracket":
            return []
        if path.startswith(f"/league/{LID}/matchups/"):
            w = int(path.rsplit("/", 1)[1])
            pairs = self.pairs.get(w) or [(2 * i + 1, 2 * i + 2) for i in range(6)]  # playoff weeks: any IDs
            rows = []
            for mid, (t1, t2) in enumerate(pairs, start=1):
                for rid in (t1, t2):
                    st = self.lineups.get(w, {}).get(rid, [])
                    pts = {p: self.points.get(w, {}).get(p, 0.0) for p in st}
                    rows.append({"roster_id": rid, "matchup_id": mid, "starters": st, "players": st,
                                 "players_points": pts, "points": round(sum(pts.values()), 2),
                                 "custom_points": self.official.get(w, {}).get(rid)})
            return rows
        raise ProviderError(f"{url}: not found", "not_found")


@pytest.fixture(scope="module")
def world(tmp_path_factory):
    """The recorded week-13 forecasts (to copy in later) and a 12-team roster built from them."""
    if not (FIXTURE / "kalshi.json.gz").exists():
        pytest.skip("recorded fixture missing")
    props = tmp_path_factory.mktemp("props") / "props.db"
    conn = storage.connect(props)
    src = FixtureKalshi(FIXTURE / "kalshi.json.gz")
    nfl, week = load_fixture_nfl(FIXTURE)
    storage.set_meta(conn, "mode", "fixture")
    assert "error" not in run_refresh(conn, src, nfl, week, src.now(), "replay")
    by_pos: dict[str, list[dict]] = {}
    gids = [g["game_id"] for g in storage.games_for(conn, 2026, 13)]
    for gid, pub in sorted(storage.published_snapshots(conn, gids).items()):
        for s in storage.snapshot_payload(conn, pub["snapshot_id"])["subjects"]:
            if s["complete"]:
                by_pos.setdefault(s["position"], []).append(s)
    for v in by_pos.values():
        v.sort(key=lambda s: s["subject_id"])
    players: dict[str, dict] = {}
    teams: dict[int, list[str]] = {}

    def pid(s: dict) -> str:
        if s["position"] == "D/ST":
            players[s["team"]] = {"position": "DEF", "team": s["team"]}
            return s["team"]
        players[s["subject_id"]] = {"full_name": s["name"], "position": s["position"], "team": s["team"]}
        return s["subject_id"]

    for i in range(12):
        teams[i + 1] = [pid(by_pos["QB"][i]), pid(by_pos["RB"][2 * i]), pid(by_pos["RB"][2 * i + 1]),
                        pid(by_pos["WR"][2 * i]), pid(by_pos["WR"][2 * i + 1]), pid(by_pos["TE"][i]),
                        pid(by_pos["WR"][24 + i]), pid(by_pos["K"][i]), pid(by_pos["D/ST"][i])]
    conn.close()
    return {"props": props, "nfl": nfl, "players": players, "teams": teams}


@pytest.fixture()
def env(world, tmp_path, monkeypatch):
    db = tmp_path / "league.db"
    conn = storage.connect(db)
    storage.set_meta(conn, "mode", "fixture")
    storage.upsert_games(conn, world["nfl"].games, datetime.fromisoformat(CLOCK["pre"]))  # calendar, no props
    host = FakeHost(world["players"], {12: dict(world["teams"])})
    clock = {"now": CLOCK["pre"]}
    monkeypatch.setattr(api, "DB_PATH", db)
    monkeypatch.setattr(api, "_local", threading.local())
    monkeypatch.setattr(api, "clock", lambda: datetime.fromisoformat(clock["now"]))
    monkeypatch.setattr(league_api, "_http", lambda: host)
    monkeypatch.setattr(league_api, "roster_rows", lambda season: world["nfl"].roster_rows)
    monkeypatch.setattr(league_api, "_background", lambda fn: fn())  # deterministic backfill
    league_api._mappers.clear()
    api._cache.clear()
    matchup_mod._cache.clear()
    outcomes._grids.clear()
    client = TestClient(api.app)

    def add_props() -> None:
        conn.execute("ATTACH DATABASE ? AS src", (str(world["props"]),))
        conn.execute("INSERT INTO snapshots SELECT * FROM src.snapshots")
        conn.execute("INSERT OR REPLACE INTO published SELECT * FROM src.published")
        conn.execute("DETACH DATABASE src")

    def at(name: str) -> None:
        clock["now"] = CLOCK[name] if name in CLOCK else name

    return {"client": client, "host": host, "conn": conn, "db": db, "add_props": add_props, "at": at,
            "teams": world["teams"], "players": world["players"]}


def board(client, week: int) -> dict:
    r = client.get(f"/api/leagues/sleeper:{LID}:2026/scoreboard", params={"week": week})
    assert r.status_code == 200, r.text
    return r.json()


def names(row: dict) -> list:
    return [s["name"] or s["placeholder"] for s in row["sides"]]


def import_me(client) -> dict:
    r = client.post("/api/leagues/import", json={"provider": "sleeper", "input": "me_user"}).json()
    assert r["status"] == "imported" and r["team_id"] == "1", r
    return r


# -- the weekly scoreboard ----------------------------------------------------------------------------

@needs_fixture
def test_all_six_matchups_my_matchup_first_and_another_opens_with_its_own_lineups(env):
    c, host = env["client"], env["host"]
    import_me(c)
    b12 = board(c, 12)
    assert len(b12["matchups"]) == 6 and b12["matchups"][0]["is_mine"]
    assert names(b12["matchups"][0]) == ["Team A", "Team B"] and b12["my_matchup"] == "m1"

    # Week 13: published by the host, but no lineups and no Kalshi props yet. All six pairings still show.
    b13 = board(c, 13)
    rows = b13["matchups"]
    assert b13["schedule"]["status"] == "published" and b13["schedule"]["freshness"] == "fresh"
    assert len(rows) == 6 and rows[0]["is_mine"] and names(rows[0]) == ["Team A", "Team J"]
    assert [names(r) for r in rows[1:]] == [["Team B", "Team C"], ["Team D", "Team E"], ["Team F", "Team G"],
                                           ["Team H", "Team I"], ["Team K", "Team L"]]  # host order, stable
    assert {r["status"] for r in rows} == {"lineup_pending"}
    keys13 = [r["key"] for r in rows]

    # A later future week with zero props: every pairing visible too.
    b14 = board(c, 14)
    assert len(b14["matchups"]) == 6 and names(b14["matchups"][0]) == ["Team A", "Team L"]

    # The host publishes week-13 lineups: the same rows now say what they are waiting for.
    host.lineups[13] = dict(env["teams"])
    r = c.post(f"/api/leagues/sleeper:{LID}:2026/weeks/13/refresh").json()
    assert [x["key"] for x in r["matchups"]] == keys13
    assert {x["status"] for x in r["matchups"]} == {"projections_pending"}
    assert r["matchups"][0]["sides"][0]["coverage"] == {"projected": 0, "starters": 9}
    pending = c.get(f"/api/leagues/sleeper:{LID}:2026/matchup", params={"week": 13}).json()
    assert pending["matchup"]["mine"]["expected_points"] is None and pending["matchup"]["probability_withheld"]
    assert "no Kalshi markets for this player yet" in pending["matchup"]["coverage_gaps"][0]

    # Kalshi lists the props. The same rows fill in.
    env["add_props"]()
    r = c.post(f"/api/leagues/sleeper:{LID}:2026/weeks/13/refresh").json()
    assert r["refresh"]["status"] == "ok"
    rows = r["matchups"]
    assert [x["key"] for x in rows] == keys13
    assert env["conn"].execute("SELECT COUNT(*) FROM league_matchups WHERE week=13").fetchone()[0] == 6
    assert {x["status"] for x in rows} == {"upcoming"}
    for x in rows:
        for side in x["sides"]:
            assert side["coverage"] == {"projected": 9, "starters": 9} and side["expected_points"] > 50

    # Open someone else's matchup in one call: their lineups, and the margin is A minus B with their names.
    other = rows[3]
    d = c.get(f"/api/leagues/sleeper:{LID}:2026/matchup", params={"week": 13, "matchup": other["key"]}).json()
    m = d["matchup"]
    a_id, b_id = other["sides"][0]["team_id"], other["sides"][1]["team_id"]
    assert (d["team_id"], m["mine"]["name"], m["opponent"]["name"]) == (a_id, "Team F", "Team G")
    expect_a = {env["players"][p].get("full_name") for p in env["teams"][int(a_id)]} - {None}
    assert expect_a <= {s["name"] for s in m["mine"]["starters"]}
    assert not ({s["name"] for s in m["mine"]["starters"]} & {s["name"] for s in m["opponent"]["starters"]})
    assert d["is_mine"] is False and not m["coverage_gaps"]
    mg = m["simulation"]["margin"]
    assert mg["win"] is not None and mg["mean"] == pytest.approx(m["mine"]["expected_points"] -
                                                                 m["opponent"]["expected_points"], abs=1e-6)
    assert mg["mean"] == pytest.approx(other["sides"][0]["expected_points"] - other["sides"][1]["expected_points"])

    # Following Team F into week 14 opens Team F's matchup, Team F as side A.
    d14 = c.get(f"/api/leagues/sleeper:{LID}:2026/matchup", params={"week": 14, "team_id": a_id}).json()
    assert d14["team_id"] == a_id and d14["matchup"]["mine"]["name"] == "Team F"
    assert d14["matchup"]["opponent"]["name"] == "Team G" and d14["matchup"]["mine"]["lineup_pending"]

    # Contract for the UI tests (regenerate with FANTASY_WRITE_UI_FIXTURE=1).
    import os
    mine = c.get(f"/api/leagues/sleeper:{LID}:2026/matchup", params={"week": 13}).json()
    assert mine["is_mine"] and mine["pairing"]["key"] == rows[0]["key"] and mine["matchup"]["mine"]["name"] == "Team A"
    for name, body in (("scoreboard_week13.json", r), ("matchup_other_week13.json", d),
                       ("matchup_mine_week13.json", mine), ("matchup_pending_week13.json", pending)):
        path = UI_FIXTURES / name
        if os.environ.get("FANTASY_WRITE_UI_FIXTURE"):
            path.write_text(json.dumps(body, indent=1, sort_keys=True), encoding="utf-8")
        assert _shape(json.loads(path.read_text(encoding="utf-8"))) == _shape(body), name


def _shape(v):
    if isinstance(v, dict):
        return {k: _shape(x) for k, x in v.items()}
    if isinstance(v, list):
        return [_shape(v[0])] if v else []
    return None


@needs_fixture
def test_failed_refresh_keeps_the_cached_schedule_and_says_sync_failed(env):
    c, host = env["client"], env["host"]
    import_me(c)
    before = board(c, 13)
    host.fail.add(f"/league/{LID}/matchups/13")
    r = c.post(f"/api/leagues/sleeper:{LID}:2026/weeks/13/refresh").json()
    assert r["refresh"]["status"] == "error" and "503" in r["refresh"]["message"]
    assert [x["key"] for x in r["matchups"]] == [x["key"] for x in before["matchups"]]
    assert r["schedule"]["status"] == "published" and "503" in r["schedule"]["error"]
    assert r["schedule"]["fetched_at"] == before["schedule"]["fetched_at"]
    assert r["league"]["last_sync_ok"] is False

    # A week that was never fetched and fails: "Sync failed", not "Schedule not published".
    host.fail.add(f"/league/{LID}/matchups/16")
    env["conn"].execute("DELETE FROM league_weeks WHERE week=16")
    env["conn"].execute("DELETE FROM league_matchups WHERE week=16")
    b16 = board(c, 16)
    assert b16["schedule"]["status"] == "never_fetched" and "503" in b16["schedule"]["error"]
    assert b16["matchups"] == []

    # The host recovers: the week loads and the error clears.
    host.fail.clear()
    ok = c.post(f"/api/leagues/sleeper:{LID}:2026/weeks/13/refresh").json()
    assert ok["refresh"]["status"] == "ok" and ok["schedule"]["error"] is None


@needs_fixture
def test_overlapping_refreshes_update_the_same_matchups(env):
    c, host = env["client"], env["host"]
    import_me(c)
    lg = store.get_league(env["conn"], _owner(c), f"sleeper:{LID}:2026")
    errors = []

    def run() -> None:
        conn = storage.connect(env["db"])
        try:
            for _ in range(3):
                res = service.fetch_weeks(conn, _owner(c), lg, [13, 14], league_api.mapper_for,
                                          datetime.fromisoformat(CLOCK["pre"]), host)
                assert res["status"] == "ok", res
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)
        finally:
            conn.close()

    threads = [threading.Thread(target=run) for _ in range(3)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert not errors, errors
    rows = env["conn"].execute("SELECT week, COUNT(*), MAX(revision) FROM league_matchups WHERE week IN (13, 14) "
                               "GROUP BY week").fetchall()
    assert [tuple(r) for r in rows] == [(13, 6, 1), (14, 6, 1)]
    # A commissioner edit rewrites the same keys (no duplicates), bumping the revision.
    host.pairs[13] = [(3, 2), (4, 5), (6, 7), (8, 9), (1, 11), (10, 12)]
    c.post(f"/api/leagues/sleeper:{LID}:2026/weeks/13/refresh")
    rows = board(c, 13)["matchups"]
    assert len(rows) == 6 and names(rows[0]) == ["Team A", "Team K"]
    assert env["conn"].execute("SELECT COUNT(*) FROM league_matchups WHERE week=13").fetchone()[0] == 6


def _owner(client) -> str:
    return client.cookies.get("fsid")


# -- playoffs --------------------------------------------------------------------------------------------

BRACKET = [  # Sleeper winners_bracket shape; 6 teams, top two seeds (rosters 1, 2) on a bye
    {"r": 1, "m": 1, "t1": 3, "t2": 6, "w": None, "l": None},
    {"r": 1, "m": 2, "t1": 4, "t2": 5, "w": None, "l": None},
    {"r": 2, "m": 3, "t1": 1, "t2": None, "t2_from": {"w": 1}, "w": None, "l": None},
    {"r": 2, "m": 4, "t1": 2, "t2": None, "t2_from": {"w": 2}, "w": None, "l": None},
    {"r": 3, "m": 5, "p": 1, "t1": None, "t2": None, "t1_from": {"w": 3}, "t2_from": {"w": 4}, "w": None, "l": None},
    {"r": 3, "m": 6, "p": 3, "t1": None, "t2": None, "t1_from": {"l": 3}, "t2_from": {"l": 4}, "w": None, "l": None},
]


@needs_fixture
def test_playoff_placeholders_resolve_without_duplicates(env):
    c, host = env["client"], env["host"]
    host.winners = json.loads(json.dumps(BRACKET))
    host.week = 14  # regular season not over: seeding unresolved
    import_me(c)
    w15 = board(c, 15)["matchups"]
    assert [r["label"] for r in w15] == ["Quarterfinal 1", "Quarterfinal 2"]
    assert all(names(r) == ["Opponent TBD", "Opponent TBD"] and r["status"] == "tbd" for r in w15)
    w16 = board(c, 16)["matchups"]
    assert [names(r) for r in w16] == [["Opponent TBD", "Winner of Quarterfinal 1"],
                                       ["Opponent TBD", "Winner of Quarterfinal 2"]]
    w17 = board(c, 17)["matchups"]
    assert [(r["label"], names(r)) for r in w17] == [
        ("Championship", ["Winner of Semifinal 1", "Winner of Semifinal 2"]),
        ("3rd place game", ["Loser of Semifinal 1", "Loser of Semifinal 2"])]

    # Seeding final (week 15 under way): real teams, confirmed byes, and a dependency for my semifinal.
    host.week = 15
    assert c.post(f"/api/leagues/sleeper:{LID}:2026/refresh").json()["status"] == "ok"
    w15 = board(c, 15)
    rows = w15["matchups"]
    assert rows[0]["is_mine"] and rows[0]["status"] == "bye" and names(rows[0]) == ["Team A", "Bye"]
    assert [names(r) for r in rows if r["kind"] == "playoff"] == [["Team C", "Team F"], ["Team D", "Team E"]]
    assert {tuple(names(r)) for r in rows if r["kind"] == "bye"} == {("Team A", "Bye"), ("Team B", "Bye")}
    sf = board(c, 16)["matchups"]
    assert sf[0]["is_mine"] and names(sf[0]) == ["Team A", "Winner of Quarterfinal 1"] and sf[0]["key"] == "wb3"

    # Quarterfinal 1 is decided after week 15's games; the recheck replaces the placeholder in place.
    env["at"]("wk15_done")
    host.winners[0]["w"], host.winners[0]["l"] = 6, 3
    host.winners[2]["t2"] = 6
    assert board(c, 16)["schedule"]["freshness"] == "stale"
    sf = c.post(f"/api/leagues/sleeper:{LID}:2026/weeks/16/refresh").json()["matchups"]
    assert names(sf[0]) == ["Team A", "Team F"] and sf[0]["key"] == "wb3" and sf[0]["status"] != "tbd"
    rows = env["conn"].execute("SELECT matchup_key, revision FROM league_matchups WHERE week=16 ORDER BY ord")
    # One row per matchup; each change (seeding final, then the quarterfinal decided) revised it in place.
    assert [tuple(r) for r in rows] == [("wb3", 3), ("wb4", 2)]


@needs_fixture
def test_two_week_playoff_carries_the_first_leg_into_the_second(env):
    """Team A leads 110-100 after week 12 and trails 20-25 so far in week 13: cumulative 130-125."""
    c, host, teams = env["client"], env["host"], env["teams"]
    host.settings = {"start_week": 11, "playoff_week_start": 12, "playoff_teams": 2, "playoff_round_type": 1}
    host.winners = [{"r": 1, "m": 1, "p": 1, "t1": 1, "t2": 2, "w": None, "l": None}]
    host.week = 13
    host.lineups = {12: {1: teams[1], 2: teams[2]}, 13: {1: teams[1], 2: teams[2]}}
    host.official[12] = {1: 110.0, 2: 100.0}
    host.points[12] = {teams[1][0]: 110.0, teams[2][0]: 100.0}
    # Week 13's Thursday-night game is final: one starter from it on each side has scored.
    thu = min(storage.games_for(env["conn"], 2026, 13), key=lambda g: g["kickoff_utc"])
    pos = lambda p: env["players"][p]["position"]  # noqa: E731
    pool = [p for t in teams.values() for p in t if env["players"][p].get("team") in (thu["away_team"],
                                                                                     thu["home_team"])]
    others = [p for t in (teams[1], teams[2]) for p in t]
    a_th = next(p for p in pool if p not in others and pos(p) != "DEF")
    b_th = next(p for p in pool if p not in others and p != a_th and pos(p) != "DEF")

    def with_player(lineup: list[str], p: str) -> list[str]:
        i = next(i for i, x in enumerate(lineup) if pos(x) == pos(p))
        return lineup[:i] + [p] + lineup[i + 1:]

    host.lineups[13] = {1: with_player(teams[1], a_th), 2: with_player(teams[2], b_th)}
    host.points[13] = {a_th: 20.0, b_th: 25.0}
    env["add_props"]()
    env["at"]("thu_final")
    import_me(c)

    w13 = board(c, 13)["matchups"]
    assert len(w13) == 1 and w13[0]["label"] == "Championship" and w13[0]["weeks"] == [12, 13]
    assert w13[0]["leg"] == 2 and w13[0]["legs_total"] == 2 and w13[0]["status"] == "live"
    assert [s["current_points"] for s in w13[0]["sides"]] == [pytest.approx(130.0), pytest.approx(125.0)]
    w12 = board(c, 12)["matchups"]
    assert w12[0]["key"] == w13[0]["key"] and w12[0]["leg"] == 1  # both weeks open the same matchup

    for wk in (12, 13):
        d = c.get(f"/api/leagues/sleeper:{LID}:2026/matchup", params={"week": wk}).json()
        m = d["matchup"]
        assert m["legs"] == [12, 13] and m["leg_index"] == wk - 12
        assert (m["mine"]["current_points"], m["opponent"]["current_points"]) == (pytest.approx(130.0),
                                                                                 pytest.approx(125.0))
        assert [leg["points"] for leg in m["mine"]["legs"]] == [pytest.approx(110.0), pytest.approx(20.0)]
        assert not m["complete"] and m["result"] is None  # the full scoring period has not ended
        assert m["simulation"]["team"]["p10"] > 130.0  # the remaining week-13 starters are still to play

    # After the second leg: final on the cumulative score.
    host.points[13] = {**{p: 10.0 for p in host.lineups[13][1] + host.lineups[13][2]}, a_th: 20.0, b_th: 25.0}
    host.official[13] = {1: 100.0, 2: 106.0}
    env["at"]("wk13_done")
    assert c.post(f"/api/leagues/sleeper:{LID}:2026/refresh").json()["status"] == "ok"
    d = c.get(f"/api/leagues/sleeper:{LID}:2026/matchup", params={"week": 13}).json()["matchup"]
    assert d["complete"] and d["result"]["mine"] == 210.0 and d["result"]["theirs"] == 206.0
    assert d["result"]["outcome"] == "Win"
    assert board(c, 12)["matchups"][0]["status"] == "final"


def test_sleeper_bracket_labels_legs_and_unresolved_seeding():
    settings = {"playoff_week_start": 15, "playoff_round_type": 1}
    out = sleeper.bracket_pairings(BRACKET, [], settings, resolved=False)
    assert sorted(out) == [15, 16, 17, 18]  # two-week championship round
    final = next(p for p in out[17] if p.label == "Championship")
    assert final.weeks == [17, 18] and final is next(p for p in out[18] if p.label == "Championship")
    assert all(p.teams == [None, None] for p in out[15])  # provisional seeds are never shown
    assert sleeper.season_last_week({"playoff_week_start": 15, "playoff_teams": 6, "playoff_round_type": 0}) == 17


def test_freshness_policy(tmp_path):
    conn = storage.connect(tmp_path / "f.db")
    now = datetime.fromisoformat(CLOCK["pre"])
    lg = {"league_key": "k", "connection": "live", "season": 2026, "current_week": 12,
          "settings": {"season_weeks": [12, 17]}}
    assert service.week_freshness(conn, "o", lg, 13, now) == "missing"
    conn.execute("INSERT INTO league_weeks(owner, league_key, week, status, fetched_at) VALUES ('o','k',13,"
                 "'published',?), ('o','k',16,'published',?)", ((now - timedelta(minutes=11)).isoformat(),
                                                                 (now - timedelta(hours=1)).isoformat()))
    assert service.week_freshness(conn, "o", lg, 13, now) == "stale"  # upcoming week: 10 minutes
    assert service.week_freshness(conn, "o", lg, 16, now) == "fresh"  # later week: 6 hours
    assert service.backfill_weeks(conn, "o", lg, now) == [12, 13, 14, 15, 17]
    assert service.week_freshness(conn, "o", {**lg, "connection": "snapshot"}, 13, now) == "snapshot"

    # An unresolved playoff slot is rechecked within minutes once the round before it has finished.
    nfl, _ = load_fixture_nfl(FIXTURE)
    storage.upsert_games(conn, nfl.games, now)
    after16 = datetime.fromisoformat("2026-12-30T12:00:00+00:00")  # week 16's games final, week 17 to come
    fetched = (after16 - timedelta(minutes=11)).isoformat()
    conn.execute("INSERT INTO league_weeks(owner, league_key, week, status, fetched_at) VALUES ('o','k',17,"
                 "'published',?), ('o','k',18,'published',?)", (fetched, fetched))
    conn.execute("INSERT INTO league_matchups(owner, league_key, week, matchup_key, ord, kind, label, weeks, teams, "
                 "placeholders, content_sha, revision, first_seen, updated_at) VALUES "
                 "('o','k',17,'wb5',0,'playoff','Championship','[17]','[\"1\", null]',"
                 "'[null, \"Winner of Semifinal 2\"]','x',1,?,?), "
                 "('o','k',18,'m1',0,'regular',NULL,'[18]','[\"1\", \"2\"]','[null, null]','y',1,?,?)",
                 (fetched, fetched, fetched, fetched))
    assert service.week_freshness(conn, "o", lg, 17, after16) == "stale"
    assert service.week_freshness(conn, "o", lg, 18, after16) == "fresh"  # resolved, not the current week
    assert isinstance(conn, sqlite3.Connection)
