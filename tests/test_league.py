"""My League end to end: Sleeper-format Thursday-through-Monday fixture over the recorded Kalshi week.

tests/fixtures/league_week13/sleeper.json is a synthetic league in the exact Sleeper API
response shape (see build.py); its starters are real players with real pregame
forecasts from tests/fixtures/week13_2026. A fake HTTP layer serves one timeline stage
at a time and the API clock is moved to match.
"""

import copy
import json
import threading
from datetime import datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from fantasy import api, league_api, storage
from fantasy.league import matchup as matchup_mod
from fantasy.league import service
from fantasy.league.model import Http, ProviderError
from fantasy.league.providers import espn, sleeper, yahoo
from fantasy.league.service import detect_provider
from fantasy.refresh import load_fixture_nfl, run_refresh
from fantasy.results import live, outcomes
from fantasy.results.actuals import ActualLine
from fantasy.sources.kalshi import FixtureKalshi

ROOT = Path(__file__).parent / "fixtures"
FIXTURE = ROOT / "week13_2026"
LEAGUE = json.loads((ROOT / "league_week13" / "sleeper.json").read_text(encoding="utf-8"))
LID = LEAGUE["league"]["league_id"]
KEY = f"sleeper:{LID}:2026"
needs_fixture = pytest.mark.skipif(not (FIXTURE / "kalshi.json.gz").exists(), reason="recorded fixture missing")


class FakeSleeper(Http):
    """Serves the fixture like api.sleeper.app, one timeline stage at a time."""

    def __init__(self):
        super().__init__(replay_dir=ROOT)  # non-None replay: never writes the real player cache
        self.stage = "thu_pre"
        self.traded = False

    def get(self, url, params=None, headers=None):
        self.requests += 1
        path = url.replace(sleeper.BASE, "")
        L = LEAGUE
        table = {
            "/state/nfl": L["state"], "/user/fixture_me": L["user"],
            f"/user/{L['user']['user_id']}/leagues/nfl/2026": L["user_leagues"], f"/league/{LID}": L["league"],
            f"/league/{LID}/users": L["users"],
            f"/league/{LID}/rosters": L["rosters_after_trade" if self.traded else "rosters"],
            f"/league/{LID}/matchups/12": L["matchups"]["12_rewritten" if self.traded else "12"],
            f"/league/{LID}/matchups/13": L["matchups"]["13"][self.stage], "/players/nfl": L["players"],
        }
        if path not in table:
            raise ProviderError(f"{url}: not found", "not_found")
        return json.loads(json.dumps(table[path]))


@pytest.fixture(scope="module")
def replay(tmp_path_factory):
    if not (FIXTURE / "kalshi.json.gz").exists():
        pytest.skip("recorded fixture missing")
    db = tmp_path_factory.mktemp("db") / "league.db"
    conn = storage.connect(db)
    src = FixtureKalshi(FIXTURE / "kalshi.json.gz")
    nfl, week = load_fixture_nfl(FIXTURE)
    storage.set_meta(conn, "mode", "fixture")
    stats = run_refresh(conn, src, nfl, week, src.now(), "replay")
    assert "error" not in stats
    return conn, db, nfl


@pytest.fixture()
def env(replay, monkeypatch):
    conn, db, nfl = replay
    fake = FakeSleeper()
    state = {"clock": LEAGUE["clocks"]["thu_pre"]}
    monkeypatch.setattr(api, "DB_PATH", db)
    monkeypatch.setattr(api, "_local", threading.local())
    monkeypatch.setattr(api, "clock", lambda: datetime.fromisoformat(state["clock"]))
    monkeypatch.setattr(league_api, "_http", lambda: fake)
    monkeypatch.setattr(league_api, "roster_rows", lambda season: nfl.roster_rows)
    monkeypatch.setattr(league_api, "_background", lambda fn: fn())  # deterministic: backfill runs inline
    league_api._mappers.clear()
    api._cache.clear()
    matchup_mod._cache.clear()
    outcomes._grids.clear()
    service._shared.clear()
    for t in ("leagues", "league_teams", "league_lineups", "league_matchups", "league_weeks", "live_games"):
        conn.execute(f"DELETE FROM {t}")
    client = TestClient(api.app)

    def stage(name):
        fake.stage = name
        state["clock"] = LEAGUE["clocks"][name]

    return client, fake, stage, conn


def mu(client, week=13):
    r = client.get(f"/api/leagues/{KEY}/matchup", params={"week": week})
    assert r.status_code == 200, r.text
    return r.json()


def starters(m, side="mine"):
    return {s["name"]: s for s in m["matchup"][side]["starters"]}


# -- import UX ----------------------------------------------------------------------------------

def test_provider_detection_and_input_parsing():
    assert detect_provider("https://sleeper.com/leagues/123456789012345678/team") == "sleeper"
    assert detect_provider("https://fantasy.espn.com/football/league?leagueId=123&seasonId=2026") == "espn"
    assert detect_provider("https://football.fantasysports.yahoo.com/f1/12345") == "yahoo"
    assert sleeper.parse_input("https://sleeper.com/leagues/900000000000000100/matchup") == ("league", LID)
    assert sleeper.parse_input("fixture_me") == ("username", "fixture_me")
    assert espn.parse_input("https://fantasy.espn.com/football/team?leagueId=4242&seasonId=2026&teamId=7") == \
        ("4242", 2026, "7")


@needs_fixture
def test_username_import_skips_redundant_steps(env):
    client, fake, stage, _ = env
    r = client.post("/api/leagues/import", json={"provider": "sleeper", "input": "fixture_me"}).json()
    assert r["status"] == "imported" and r["team_id"] == "1" and r["week"] == 13  # one league, team known
    lst = client.get("/api/leagues").json()["leagues"]
    assert [x["league_key"] for x in lst] == [KEY]
    # Another browser session does not see it.
    other = TestClient(api.app)
    assert other.get("/api/leagues").json()["leagues"] == []


@needs_fixture
def test_league_url_import_asks_for_the_team_only_when_ambiguous(env):
    client, *_ = env
    r = client.post("/api/leagues/import", json={"input": f"https://sleeper.com/leagues/{LID}/team"}).json()
    assert r["status"] == "choose_team" and {t["team_id"] for t in r["teams"]} == {"1", "2", "3"}
    assert client.post(f"/api/leagues/{KEY}/team", json={"team_id": "1"}).json()["user_team_id"] == "1"
    assert mu(client)["matchup"]["mine"]["name"] == "Thursday Heroes"


# -- Thursday through Monday ------------------------------------------------------------------------

@needs_fixture
def test_thursday_to_monday_timeline(env):
    client, fake, stage, conn = env
    client.post("/api/leagues/import", json={"provider": "sleeper", "input": "fixture_me"})

    m0 = mu(client)
    s0 = starters(m0)
    assert all(s["state"] == "upcoming" for s in s0.values())
    assert not m0["matchup"]["coverage_gaps"], m0["matchup"]["coverage_gaps"]
    sim0 = m0["matchup"]["simulation"]
    assert sim0["margin"]["win"] is not None and sim0["margin"]["win"] + sim0["margin"]["tie"] + \
        sim0["margin"]["loss"] == pytest.approx(1.0)
    assert mu(client)["matchup"]["simulation"]["margin"]["win"] == sim0["margin"]["win"]  # deterministic
    kyren_fc, staff_fc = s0["Kyren Williams"]["forecast"]["mean"], s0["Matthew Stafford"]["forecast"]["mean"]
    kelce_fc = starters(m0, "opponent")["Travis Kelce"]["forecast"]["mean"]

    # Thursday game final: Kyren 22.0 replaces his ~14 projection; zero remaining variance from him.
    stage("thu_final")
    assert client.post(f"/api/leagues/{KEY}/refresh").json()["status"] == "ok"
    m1 = mu(client)
    s1 = starters(m1)
    k = s1["Kyren Williams"]
    assert k["state"] == "final" and k["contribution"] == "actual" and k["actual"] == 22.0
    assert 0 < k["percentile"] < 100 and k["forecast"]["basis"] == "frozen pregame"
    expect = sim0["team"]["mean"] - kyren_fc - staff_fc + 22.0 + 15.2
    assert m1["matchup"]["simulation"]["team"]["mean"] == pytest.approx(expect, abs=1e-6)
    exp_margin = sim0["margin"]["mean"] + (22.0 - kyren_fc) + (15.2 - staff_fc) - (7.5 - kelce_fc)
    assert m1["matchup"]["simulation"]["margin"]["mean"] == pytest.approx(exp_margin, abs=1e-6)
    assert m1["matchup"]["mine"]["current_points"] == pytest.approx(37.2)

    # Sunday live without a game clock (the fixture DB has the feed off): live points on the scoreboard, the
    # full pregame draw for the rest; see the live-scoring test for the clock-driven projection.
    stage("sun_live")
    client.post(f"/api/leagues/{KEY}/refresh")
    m2 = mu(client)
    g = starters(m2)["Jahmyr Gibbs"]
    assert g["state"] == "in_progress" and g["live_points"] == 9.4 and g["contribution"] == "forecast"
    assert g["forecast"]["basis"] == "frozen pregame"
    assert m2["matchup"]["simulation"]["team"]["mean"] == pytest.approx(m1["matchup"]["simulation"]["team"]["mean"])
    assert "Jahmyr Gibbs" in m2["matchup"]["mine"]["live_using_pregame"]
    assert m2["matchup"]["mine"]["current_points"] == pytest.approx(37.2 + 9.4 + 4.2 + 0.0 + 7.7 + 3.0)  # DEN (4:05 PM) not started

    # Monday: exact zero, a negative score, and a missing official score.
    stage("mon_pending")
    client.post(f"/api/leagues/{KEY}/refresh")
    m3 = mu(client)
    s3 = starters(m3)
    assert s3["Chris Olave"]["state"] == "final" and s3["Chris Olave"]["actual"] == 0.0
    assert s3["DEN D/ST"]["state"] == "final" and s3["DEN D/ST"]["actual"] == -3.0
    assert s3["Hunter Henry"]["state"] == "final_pending" and s3["Hunter Henry"]["actual"] is None
    assert m3["matchup"]["incomplete"] and m3["matchup"]["awaiting_scores"] == ["Hunter Henry"]
    assert not m3["matchup"]["complete"]
    finals = sum(s["actual"] for s in s3.values() if s["state"] == "final")
    assert m3["matchup"]["simulation"]["team"]["mean"] == pytest.approx(finals + s3["Hunter Henry"]["forecast"]["mean"])

    # Everyone final: collapse to the official totals, opponent's +1.5 adjustment shown separately.
    stage("mon_final")
    client.post(f"/api/leagues/{KEY}/refresh")
    m4 = mu(client)["matchup"]
    mine_total = sum(s["actual"] for s in m4["mine"]["starters"])
    assert m4["complete"] and m4["simulation"]["team"]["collapsed"]
    assert m4["opponent"]["adjustment"] == pytest.approx(1.5) and m4["mine"]["adjustment"] is None
    assert m4["result"]["mine"] == pytest.approx(round(mine_total, 2))
    assert m4["result"]["margin"] == pytest.approx(round(m4["result"]["mine"] - m4["result"]["theirs"], 2))
    assert m4["simulation"]["margin"]["win"] in (0.0, 1.0)

    # A stat correction updates the result exactly once.
    stage("correction")
    first = client.post(f"/api/leagues/{KEY}/refresh").json()["stats"]
    second = client.post(f"/api/leagues/{KEY}/refresh").json()["stats"]
    assert first["lineups_revised"] >= 1 and second["lineups_revised"] == 0
    m5 = mu(client)["matchup"]
    assert m5["result"]["mine"] == pytest.approx(m4["result"]["mine"] + 1.5)
    rev = conn.execute("SELECT revision FROM league_lineups WHERE league_key=? AND week=13 AND team_id='1'",
                       (KEY,)).fetchone()["revision"]
    assert rev == 6  # one revision per stage that changed the lineup's points (5 changes after the first import)


@needs_fixture
def test_week12_bench_flex_and_later_trade(env):
    client, fake, stage, _ = env
    stage("thu_final")
    client.post("/api/leagues/import", json={"provider": "sleeper", "input": "fixture_me"})
    m = mu(client, 12)["matchup"]
    names = [s["name"] for s in m["mine"]["starters"]]
    assert len(names) == 9 and "Bucky Irving" not in names  # bench excluded even though he outscored starters
    assert names.count("Christian McCaffrey") == 1  # FLEX-eligible RB counted once
    assert m["complete"] and m["result"]["mine"] == pytest.approx(97.4)
    bench = {b["name"]: b["points"] for b in mu(client, 12)["bench"]}
    assert bench["Bucky Irving"] == 25.0 > starters(mu(client, 12))["Davante Adams"]["actual"]
    # Later trade: Adams moves to the rival; a provider re-read even reports a different week-12 lineup.
    fake.traded = True
    client.post(f"/api/leagues/{KEY}/refresh")
    m2 = mu(client, 12)["matchup"]
    assert "Davante Adams" in [s["name"] for s in m2["mine"]["starters"]]
    assert m2["result"]["mine"] == pytest.approx(97.4)


@needs_fixture
def test_league_player_detail_matches_the_lineup_row(env):
    """The player panel opened from My League uses the league's scoring and the lineup's own actual and
    percentile; bench players carry the same display fields as starters (never counted)."""
    client, _, stage, _ = env
    stage("thu_final")
    client.post("/api/leagues/import", json={"provider": "sleeper", "input": "fixture_me"})
    body = mu(client)
    final = [s for s in body["matchup"]["mine"]["starters"] if s["state"] == "final" and s["percentile"] is not None]
    assert final
    for s in final:
        d = client.get(f"/api/leagues/{KEY}/subject",
                       params={"week": 13, "game_id": s["game_id"], "subject_id": s["subject_id"]}).json()
        assert d["actual"]["actual"] == pytest.approx(s["actual"])
        assert d["actual"]["percentile"] == pytest.approx(s["percentile"])
        assert d["distribution"]["mean"] == pytest.approx(s["forecast"]["mean"])
        assert d["preset"]["league"] is True
    week12 = mu(client, 12)
    bench = {b["name"]: b for b in week12["bench"]}
    assert bench["Bucky Irving"]["points"] == 25.0 and bench["Bucky Irving"]["state"] == "final"
    assert {"forecast", "kickoff_utc", "slot_label", "percentile"} <= set(bench["Bucky Irving"])
    assert "opponent_bench" in week12
    assert week12["matchup"]["result"]["mine"] == pytest.approx(97.4)  # bench still never counted


# -- actuals in the general views --------------------------------------------------------------------

def _line(game_id, sid, week, team, opp, pos, name, **stats):
    base = {"pass_yds": 0, "pass_td": 0, "pass_int": 0, "rush_yds": 0, "rec": 0, "rec_yds": 0, "td": 0, "two_pt": 0,
            "fumbles_lost": 0}
    return ActualLine(game_id, sid, 2026, week, team, opp, pos, "player", name, {**base, **stats})


@needs_fixture
def test_general_views_show_actuals_and_percentiles(env):
    client, _, stage, conn = env
    stage("thu_final")
    now = datetime.fromisoformat(LEAGUE["clocks"]["thu_final"])
    storage.upsert_actuals(conn, [_line("2026_13_KC_LA", "00-0037840", 13, "LA", "KC", "RB", "Kyren Williams",
                                        rush_yds=95, rec=3, rec_yds=25, td=1)], now)
    rows = client.get("/api/projections", params={"week": 13, "platform": "espn", "reception": "ppr",
                                                  "game_id": "2026_13_KC_LA"}).json()["rows"]
    k = next(r for r in rows if r["subject_id"] == "00-0037840")
    assert k["result_status"] == "final" and k["actual"] == pytest.approx(9.5 + 3 + 2.5 + 6)
    assert k["forecast_available"] and 0 < k["percentile"] < 100
    assert k["outcome"]["p10"] < k["outcome"]["p50"] < k["outcome"]["p90"]
    # Stafford has no line yet but the game's stats are published: a real 0 (did not record stats).
    staff = next(r for r in rows if r["subject_id"] == "00-0026498")
    assert staff["actual"] == 0.0 and staff["actual_note"]
    upcoming = client.get("/api/projections", params={"week": 13, "game_id": "2026_13_DET_ATL"}).json()["rows"]
    assert all(r["result_status"] == "upcoming" and r["actual"] is None for r in upcoming)
    d = client.get("/api/subject", params={"game_id": "2026_13_KC_LA", "subject_id": "00-0037840"}).json()
    assert d["actual"]["actual"] == k["actual"] and d["actual"]["percentile"] == pytest.approx(k["percentile"])
    assert d["distribution"]["quantiles"]["p50"] > 0


@needs_fixture
def test_actual_without_forecast_never_gets_a_percentile(env):
    client, _, stage, conn = env
    stage("thu_final")
    wk12 = next(g for g in storage.games_for(conn, 2026, 12) if "BUF" in (g["home_team"], g["away_team"]))
    opp = wk12["home_team"] if wk12["away_team"] == "BUF" else wk12["away_team"]
    storage.upsert_actuals(conn, [_line(wk12["game_id"], "00-0034857", 12, "BUF", opp, "QB", "Josh Allen",
                                        pass_yds=250, pass_td=2, rush_yds=30)], datetime.fromisoformat(
        LEAGUE["clocks"]["thu_final"]))
    rows = client.get("/api/projections", params={"week": 12, "game_id": wk12["game_id"]}).json()["rows"]
    r = next(x for x in rows if x["subject_id"] == "00-0034857")
    assert r["points"] is None and r["forecast_available"] is False and r["percentile"] is None
    assert r["actual"] == pytest.approx(10 + 8 + 3)
    d = client.get("/api/subject", params={"game_id": wk12["game_id"], "subject_id": "00-0034857"}).json()
    assert d["forecast_available"] is False and d["distribution"] is None and d["actual"]["percentile"] is None


def test_stat_corrections_are_idempotent(tmp_path):
    conn = storage.connect(tmp_path / "a.db")
    now = datetime.fromisoformat("2026-12-08T00:00:00+00:00")
    ln = _line("g1", "p1", 13, "BUF", "NE", "QB", "X", pass_yds=200)
    assert storage.upsert_actuals(conn, [ln], now)["new"] == 1
    assert storage.upsert_actuals(conn, [ln], now)["unchanged"] == 1
    ln.stats["pass_yds"] = 210
    assert storage.upsert_actuals(conn, [ln], now)["revised"] == 1
    assert storage.upsert_actuals(conn, [ln], now)["unchanged"] == 1
    assert storage.actuals_for(conn, ["g1"])[("g1", "p1")]["revision"] == 2
    assert conn.execute("SELECT COUNT(*) c FROM actual_revisions").fetchone()["c"] == 2


# -- ESPN ------------------------------------------------------------------------------------------

def espn_body(private=False, extra_scoring=()):
    entry = lambda pid, slot, name, pos, team, pts: {  # noqa: E731
        "playerId": pid, "lineupSlotId": slot,
        "playerPoolEntry": {"appliedStatTotal": pts, "player": {"fullName": name, "defaultPositionId": pos,
                                                                 "proTeamId": team}}}
    return {
        "id": 4242, "seasonId": 2026, "scoringPeriodId": 13,
        "settings": {"name": "ESPN Fixture", "rosterSettings": {"lineupSlotCounts": {"0": 1, "2": 1, "4": 1,
                                                                                     "23": 1, "20": 2}},
                     "scoringSettings": {"matchupTieRule": "NONE", "scoringItems": [
                         {"statId": 3, "points": 0.04}, {"statId": 4, "points": 4}, {"statId": 24, "points": 0.1},
                         {"statId": 42, "points": 0.1}, {"statId": 53, "points": 0.5, "pointsOverrides": {"6": 1.0}},
                         {"statId": 25, "points": 6}, {"statId": 43, "points": 6}, {"statId": 15, "points": 2},
                         {"statId": 16, "points": 5}, {"statId": 89, "points": 5}, {"statId": 125, "points": -5},
                         *extra_scoring]}},
        "members": [{"id": "{A}", "displayName": "espn_me"}],
        "teams": [{"id": 1, "name": "ESPN One", "primaryOwner": "{A}", "owners": ["{A}"]},
                  {"id": 2, "location": "ESPN", "nickname": "Two", "owners": []}],
        "schedule": [{"id": 77, "matchupPeriodId": 13,
                      "home": {"teamId": 1, "totalPoints": 0, "rosterForCurrentScoringPeriod": {"entries": [
                          entry(1, 0, "Josh Allen", 1, 2, 0), entry(2, 2, "Jahmyr Gibbs", 2, 8, 0),
                          entry(3, 4, "Drake London", 3, 1, 0), entry(4, 20, "Bucky Irving", 2, 27, 0)]}},
                      "away": {"teamId": 2, "totalPoints": 0, "rosterForCurrentScoringPeriod": {"entries": [
                          entry(5, 0, "Jared Goff", 1, 8, 0), entry(6, 2, "Bijan Robinson", 2, 1, 0),
                          entry(7, 4, "Chris Olave", 3, 18, 0), entry(8, 23, "James Cook", 2, 2, 0)]}}}],
    }


class FakeEspn(Http):
    def __init__(self, private=False, extra_scoring=()):
        super().__init__(replay_dir=ROOT)
        self.private = private
        self.extra_scoring = extra_scoring

    def get(self, url, params=None, headers=None):
        if self.private:
            raise ProviderError(f"{url}: access denied (401)", "private")
        if "scoringPeriodId=" in url and "scoringPeriodId=13" not in url:
            raise ProviderError("not found", "not_found")
        return espn_body(extra_scoring=self.extra_scoring)


def test_espn_scoring_and_lineups_parse():
    lg = espn.parse_league(espn_body(), "live", "1")
    c = lg.scoring.canonical
    assert c["rec"] == 0.5 and c["bonus_rec_te"] == 0.5 and c["bonus_pass_yd_300"] == 2 and c["bonus_pass_yd_400"] == 3
    assert lg.scoring.pa_brackets == [[0, 0, 5.0], [46, 999, -5.0]]
    mine = next(t for t in lg.weeks[13] if t.team_id == "1")
    assert [s.slot for s in mine.starters] == ["QB", "RB", "WR", "FLEX"] and mine.starters[-1].provider_player_id is None
    assert [b.name for b in mine.bench] == ["Bucky Irving"]


@needs_fixture
def test_espn_public_private_and_snapshot(env, monkeypatch):
    client, *_ = env
    monkeypatch.setattr(league_api, "_http", lambda: FakeEspn())
    r = client.post("/api/leagues/import", json={"input": "https://fantasy.espn.com/football/team?leagueId=4242"
                                                           "&seasonId=2026&teamId=1"}).json()
    assert r["status"] == "imported" and r["team_id"] == "1" and r["connection"] == "live"
    m = client.get("/api/leagues/espn:4242:2026/matchup", params={"week": 13}).json()["matchup"]
    assert [s["state"] for s in m["mine"]["starters"]][-1] == "empty"

    monkeypatch.setattr(league_api, "_http", lambda: FakeEspn(private=True))
    p = client.post("/api/leagues/import", json={"provider": "espn", "input": "999"}).json()
    assert p["status"] == "private" and "leagueId" not in p["message"] and p["snapshot"]["api_url"].startswith("https://")

    example = client.get("/api/leagues/snapshot-example")
    assert example.status_code == 200
    s = client.post("/api/leagues/snapshot", json=example.json()).json()
    assert s["status"] == "imported" and s["team_id"] == "1" and s["connection"] == "snapshot"
    lg = client.get("/api/leagues/espn:example-league:2026").json()
    assert lg["connection"] == "snapshot"
    assert client.post("/api/leagues/espn:example-league:2026/refresh").json()["status"] == "snapshot"
    raw = client.post("/api/leagues/snapshot", json=espn_body()).json()  # raw ESPN JSON saved from a browser
    assert raw["status"] in ("imported", "choose_team")


@needs_fixture
def test_espn_rare_event_rules_do_not_withhold_win_probability(env, monkeypatch):
    """espn_stat_206 = 2 (two-point conversion return) and espn_stat_209 = 1 (one-point safety) are known
    rare events worth 0 pregame points: no coverage warning on James Cook, and the win probability shows."""
    client, *_ = env
    rare = ({"statId": 206, "points": 2}, {"statId": 209, "points": 1})
    monkeypatch.setattr(league_api, "_http", lambda: FakeEspn(extra_scoring=rare))
    url = "https://fantasy.espn.com/football/team?leagueId=4242&seasonId=2026&teamId=1"
    assert client.post("/api/leagues/import", json={"input": url}).json()["status"] == "imported"
    m = client.get("/api/leagues/espn:4242:2026/matchup", params={"week": 13}).json()["matchup"]
    cook = next(s for s in m["opponent"]["starters"] if s["name"] == "James Cook")
    assert cook["state"] == "upcoming" and cook["forecast"] is not None and cook["gaps"] == []
    assert not m["coverage_gaps"] and m["probability_withheld"] is False
    mg = m["simulation"]["margin"]
    assert mg["win"] is not None and 0 < mg["win"] < 1
    assert mg["win"] + mg["tie"] + mg["loss"] == pytest.approx(1.0)

    # Only those exact weights are known: the same stat at another weight is still a material gap.
    rules = espn.scoring_from_espn({"scoringSettings": {"scoringItems": [{"statId": 206, "points": 6}]}})
    from fantasy.league.scoring import to_preset
    assert [g["rule"] for g in to_preset(rules, "espn", "x", "v").material_gaps("RB")] == ["espn_stat_206"]


# -- Yahoo (fixture-tested only) ------------------------------------------------------------------------

def yahoo_bodies():
    meta = lambda **kw: [{k: v} for k, v in kw.items()]  # noqa: E731
    league = [{"league_key": "449.l.777", "name": "Yahoo Fixture", "season": "2026", "num_teams": 2,
               "current_week": 13, "start_week": 13}]
    team = lambda key, name, owned: [meta(team_key=key, team_id=key[-1], name=name,  # noqa: E731
                                          is_owned_by_current_login=owned,
                                          managers=[{"manager": {"nickname": name, "is_current_login": owned}}])]
    player = lambda key, name, pos, team, slot, pts: {"player": [  # noqa: E731
        meta(player_key=key, name={"full": name}, editorial_team_abbr=team, display_position=pos,
             primary_position=pos), {"selected_position": [{"coverage_type": "week"}, {"position": slot}]},
        {"player_points": {"coverage_type": "week", "total": pts}}]}
    stats = lambda *ids: {"stats": [{"stat": {"stat_id": i, "name": n}} for i, n in ids]}  # noqa: E731
    return {
        "users;use_login=1/games;game_keys=nfl/leagues": {"fantasy_content": {"users": {"0": {"user": [
            {"guid": "G"}, {"games": {"0": {"game": [{"game_key": "449"}, {"leagues": {
                "0": {"league": league}, "count": 1}}]}, "count": 1}}]}, "count": 1}}},
        "league/449.l.777": {"fantasy_content": {"league": league}},
        "league/449.l.777/settings": {"fantasy_content": {"league": [league[0], {"settings": [{
            "roster_positions": [{"roster_position": {"position": "QB", "count": 1}},
                                 {"roster_position": {"position": "W/R/T", "count": 1}},
                                 {"roster_position": {"position": "BN", "count": 1}}],
            "stat_categories": stats((4, "Passing Yards"), (11, "Receptions"), (12, "Receiving Yards"),
                                     (31, "Points Allowed 0 points"), (57, "Yards Allowed 0-99")),
            "stat_modifiers": {"stats": [{"stat": {"stat_id": 4, "value": "0.04"}},
                                         {"stat": {"stat_id": 11, "value": "1"}},
                                         {"stat": {"stat_id": 12, "value": "0.1",
                                                   "bonuses": [{"bonus": {"target": "100", "points": "2"}}]}}]}}]}]}},
        "league/449.l.777/teams": {"fantasy_content": {"league": [league[0], {"teams": {
            "0": {"team": team("449.l.777.t.1", "Yahoo Mine", 1)},
            "1": {"team": team("449.l.777.t.2", "Yahoo Rival", 0)}, "count": 2}}]}},
        "league/449.l.777/scoreboard;week=13": {"fantasy_content": {"league": [league[0], {"scoreboard": {"0": {
            "matchups": {"0": {"matchup": {"week": "13", "0": {"teams": {
                "0": {"team": [team("449.l.777.t.1", "Yahoo Mine", 1)[0], {"team_points": {"total": "0"}}]},
                "1": {"team": [team("449.l.777.t.2", "Yahoo Rival", 0)[0], {"team_points": {"total": "0"}}]},
                "count": 2}}}}, "count": 1}}}}]}},
        "team/449.l.777.t.1/roster;week=13/players/stats;type=week;week=13": {"fantasy_content": {"team": [
            [], {"roster": {"0": {"players": {"0": player("p.1", "Josh Allen", "QB", "Buf", "QB", ""),
                                              "1": player("p.2", "Jahmyr Gibbs", "RB", "Det", "W/R/T", ""),
                                              "2": player("p.3", "Bucky Irving", "RB", "TB", "BN", ""),
                                              "count": 3}}}}]}},
        "team/449.l.777.t.2/roster;week=13/players/stats;type=week;week=13": {"fantasy_content": {"team": [
            [], {"roster": {"0": {"players": {"0": player("p.4", "Jared Goff", "QB", "Det", "QB", ""),
                                              "count": 1}}}}]}},
    }


class FakeYahoo(Http):
    def __init__(self):
        super().__init__(replay_dir=ROOT)
        self.bodies = yahoo_bodies()

    def get(self, url, params=None, headers=None):
        assert headers and headers["Authorization"].startswith("Bearer ")
        path = url.replace(yahoo.API + "/", "")
        if path not in self.bodies:
            raise ProviderError(f"{url}: not found", "not_found")
        return self.bodies[path]


def test_yahoo_discovery_scoring_and_lineups():
    client = yahoo.YahooClient(FakeYahoo(), {"access_token": "t"})
    assert [x["league_id"] for x in yahoo.discover(client)] == ["449.l.777"]
    lg = yahoo.import_league(client, "449.l.777")
    assert lg.user_team_id == "449.l.777.t.1" and lg.roster_slots == ["QB", "FLEX", "BN"]
    assert lg.scoring.canonical["rec"] == 1 and lg.scoring.canonical["bonus_rec_yd_100"] == 2
    mine = next(t for t in lg.weeks[13] if t.team_id == "449.l.777.t.1")
    assert [s.slot for s in mine.starters] == ["QB", "FLEX"] and mine.bench[0].name == "Bucky Irving"
    assert mine.starters[0].nfl_team == "BUF"
    # The week's scoreboard is the schedule: one pairing keyed by its two teams.
    [p] = lg.schedule[13]
    assert sorted(p.teams) == ["449.l.777.t.1", "449.l.777.t.2"] and p.kind == "regular" and p.weeks == [13]


def test_espn_schedule_multi_week_periods_and_byes():
    """ESPN publishes the season schedule in every response; matchupPeriods maps a two-week playoff period."""
    body = espn_body()
    body["settings"]["scheduleSettings"] = {"matchupPeriods": {"13": [13], "14": [14], "15": [15, 16]}}
    body["status"] = {"latestScoringPeriod": 13}
    body["schedule"] += [
        {"id": 78, "matchupPeriodId": 14, "home": {"teamId": 2}, "away": {"teamId": 1}},
        {"id": 90, "matchupPeriodId": 15, "playoffTierType": "WINNERS_BRACKET",
         "home": {"teamId": 1, "pointsByScoringPeriod": {"15": 101.5}, "totalPoints": 101.5}},
        {"id": 91, "matchupPeriodId": 15, "playoffTierType": "WINNERS_BRACKET",
         "home": {"teamId": 2}, "away": {"teamId": 3}},
    ]
    lg = espn.parse_league(body, "live")
    assert lg.current_week == 13 and lg.season_weeks == (13, 16)
    assert [(p.key, p.teams) for p in lg.schedule[14]] == [("e78", ["2", "1"])]
    bye, final = lg.schedule[15]
    assert bye.kind == "bye" and bye.teams == ["1", None] and bye.weeks == [15, 16]
    assert final.kind == "playoff" and final.label == "Playoff round 1" and lg.schedule[16] == [bye, final]
    assert sorted(lg.weeks) == [13]  # lineups only for the requested scoring period


@needs_fixture
def test_yahoo_oauth_endpoints(env, monkeypatch):
    client, *_ = env
    monkeypatch.delenv("YAHOO_CLIENT_ID", raising=False)
    assert client.get("/api/yahoo/login", follow_redirects=False).status_code == 400
    r = client.post("/api/leagues/import", json={"provider": "yahoo", "input": ""}).json()
    assert r["status"] == "error" and "not configured" in r["message"]
    monkeypatch.setenv("YAHOO_CLIENT_ID", "cid")
    monkeypatch.setenv("YAHOO_CLIENT_SECRET", "secret")
    r = client.post("/api/leagues/import", json={"provider": "yahoo", "input": ""}).json()
    assert r["status"] == "auth_required"
    login = client.get("/api/yahoo/login", follow_redirects=False)
    assert login.status_code in (302, 307) and "client_id=cid" in login.headers["location"]
    assert "secret" not in login.headers["location"]
    bad = client.get("/api/yahoo/callback", params={"code": "c", "state": "forged"}, follow_redirects=False)
    assert bad.status_code == 400
    monkeypatch.setattr(yahoo, "exchange_code", lambda code: {"access_token": "t", "refresh_token": "r",
                                                              "expires_at": 9e12})
    monkeypatch.setattr(league_api, "_http", lambda: FakeYahoo())
    assert client.post("/api/yahoo/code", json={"code": "abc"}).json()["connected"]
    r = client.post("/api/leagues/import", json={"provider": "yahoo", "input": ""}).json()
    assert r["status"] == "imported" and r["team_id"] == "449.l.777.t.1"


# -- UI contract ----------------------------------------------------------------------------------

FRONTEND_FIXTURE = Path(__file__).parents[1] / "frontend" / "src" / "__tests__" / "fixtures" / "matchup_thu_final.json"


def _shape(v):
    if isinstance(v, dict):
        return {k: _shape(x) for k, x in v.items()}
    if isinstance(v, list):
        return [_shape(v[0])] if v else []
    return None


@needs_fixture
def test_frontend_matchup_fixture_matches_api(env, request):
    """The My League UI tests render real responses. Regenerate with
    FANTASY_WRITE_UI_FIXTURE=1 pytest tests/test_league.py -k frontend; this fails if the shape drifts."""
    import os
    client, _, stage, _ = env
    stage("thu_final")
    client.post("/api/leagues/import", json={"provider": "sleeper", "input": "fixture_me"})
    bodies = {"matchup_thu_final.json": mu(client),
              "scoreboard_thu_final.json": client.get(f"/api/leagues/{KEY}/scoreboard", params={"week": 13}).json()}
    for name, body in bodies.items():
        path = FRONTEND_FIXTURE.parent / name
        if os.environ.get("FANTASY_WRITE_UI_FIXTURE"):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(body, indent=1, sort_keys=True), encoding="utf-8")
        saved = json.loads(path.read_text(encoding="utf-8"))
        assert _shape(saved) == _shape(body), name


# -- live scoring with the NFL game clock ----------------------------------------------------------

def espn_scoreboard(games, now, live_clock):
    """ESPN's public scoreboard shape: games past their window are final, kicked-off ones show ``live_clock``."""
    period, clock, name, disp = live_clock
    events = []
    for g in games:
        ko = datetime.fromisoformat(g["kickoff_utc"])
        if now >= ko + timedelta(hours=5):
            st = {"type": {"state": "post", "name": "STATUS_FINAL"}, "period": 4, "clock": 0.0, "displayClock": "0:00"}
        elif now >= ko:
            st = {"type": {"state": "in", "name": name}, "period": period, "clock": clock, "displayClock": disp}
        else:
            st = {"type": {"state": "pre", "name": "STATUS_SCHEDULED"}, "period": 0, "clock": 0.0, "displayClock": "0:00"}
        events.append({"competitions": [{"status": st, "competitors": [
            {"homeAway": "home", "team": {"abbreviation": g["home_team"]}, "score": "17"},
            {"homeAway": "away", "team": {"abbreviation": g["away_team"]}, "score": "10"}]}]})
    return {"events": events}


@needs_fixture
def test_live_scoring_mixed_lineup_pace_projection_polling_and_corrections(env, monkeypatch):
    client, fake, stage, conn = env
    monkeypatch.setattr(live, "feed_enabled", lambda c: True)  # the recorded-fixture DB turns the feed off
    feed = {"clock": (3, 247.5, "STATUS_IN_PROGRESS", "4:07"), "fail": False, "calls": 0}
    orig = fake.get

    def get(url, params=None, headers=None):
        if url.startswith(live.SCOREBOARD):
            feed["calls"] += 1
            if feed["fail"]:
                raise ProviderError(f"{url}: 503 Service Unavailable", "unavailable")
            return espn_scoreboard(storage.games_for(conn, 2026, 13), api.clock(), feed["clock"])
        return orig(url, params, headers)
    monkeypatch.setattr(fake, "get", get)

    client.post("/api/leagues/import", json={"provider": "sleeper", "input": "fixture_me"})
    stage("thu_final")
    client.post(f"/api/leagues/{KEY}/refresh")
    stage("sun_live")
    client.post(f"/api/leagues/{KEY}/refresh")
    t = {"now": datetime.fromisoformat(LEAGUE["clocks"]["sun_live"])}
    monkeypatch.setattr(api, "clock", lambda: t["now"])

    sb = client.get(f"/api/leagues/{KEY}/scoreboard", params={"week": 13}).json()
    assert sb["live"]["active"] and sb["live"]["poll_seconds"] == 60 and sb["live"]["clock_error"] is None
    assert sb["live"]["clock_fetched_at"] == t["now"].isoformat() and feed["calls"] == 1

    # Mixed lineup: Thursday final, Sunday 1 PM live (Q3 4:07), Sunday 4 PM not started.
    m = mu(client)
    s = starters(m)
    kyren, gibbs, den = s["Kyren Williams"], s["Jahmyr Gibbs"], s["DEN D/ST"]
    assert kyren["state"] == "final" and kyren["projection_basis"] == "final" and kyren["projected_final"] == 22.0
    assert den["state"] == "upcoming" and den["live_points"] is None and den["projection_basis"] == "pregame"
    assert den["projected_final"] == pytest.approx(den["forecast"]["mean"])
    assert gibbs["state"] == "in_progress" and gibbs["projection_basis"] == "pace"
    assert gibbs["clock"]["display"] == "Q3 4:07" and gibbs["fraction_remaining"] == pytest.approx(0.31875)
    fc = gibbs["forecast"]["mean"]  # the frozen pregame value stays alongside
    assert gibbs["remaining"] == pytest.approx(fc * 0.31875)
    assert gibbs["projected_final"] == pytest.approx(9.4 + fc * 0.31875)  # the 9.4 counts once
    mine = m["matchup"]["mine"]
    assert "Jahmyr Gibbs" in mine["live_pace"] and "Jahmyr Gibbs" not in mine["live_using_pregame"]
    total = sum(x["projected_final"] for x in mine["starters"])
    assert mine["expected_points"] == pytest.approx(total)
    assert m["matchup"]["simulation"]["team"]["mean"] == pytest.approx(total, abs=1e-6)
    assert m["matchup"]["live_estimate"]
    row = sb["matchups"][0]
    assert row["is_mine"] and row["sides"][0]["expected_points"] == pytest.approx(total) and row["sides"][0]["live_estimate"]

    # Player panel: the same numbers, and no finish percentile for a partial score.
    d = client.get(f"/api/leagues/{KEY}/subject", params={"week": 13, "game_id": gibbs["game_id"],
                                                          "subject_id": gibbs["subject_id"]}).json()["actual"]
    assert d["result_status"] == "in_progress" and d["live"] == 9.4 and d["percentile"] is None
    assert d["projected_final"] == pytest.approx(gibbs["projected_final"]) and d["pregame"] == pytest.approx(fc)

    # Reloading (twice) gives the same numbers and reuses the shared clock.
    again = [mu(client) for _ in range(2)]
    for a in again:
        assert a["matchup"]["mine"]["expected_points"] == mine["expected_points"]
        assert a["matchup"]["simulation"]["margin"]["win"] == m["matchup"]["simulation"]["margin"]["win"]
    assert feed["calls"] == 1

    # Halftime of the next poll: f = 0.5.
    feed["clock"] = (2, 0.0, "STATUS_HALFTIME", "0:00")
    t["now"] += timedelta(seconds=31)
    g2 = starters(mu(client))["Jahmyr Gibbs"]
    assert g2["fraction_remaining"] == 0.5 and g2["clock"]["display"] == "Halftime"
    assert g2["projected_final"] == pytest.approx(9.4 + 0.5 * fc)
    fetched = t["now"].isoformat()

    # The clock feed fails: keep the last clock and its time, and say so.
    feed["fail"] = True
    t["now"] += timedelta(seconds=31)
    sb2 = client.get(f"/api/leagues/{KEY}/scoreboard", params={"week": 13}).json()
    assert "503" in sb2["live"]["clock_error"] and sb2["live"]["clock_fetched_at"] == fetched
    assert starters(mu(client))["Jahmyr Gibbs"]["fraction_remaining"] == 0.5
    feed["fail"] = False

    # A stat correction during play lowers the score; the projection follows from the corrected 8.1.
    down = copy.deepcopy(LEAGUE["matchups"]["13"]["sun_live"])
    for r in down:
        if "f03" in (r.get("players_points") or {}):
            r["players_points"]["f03"] = 8.1
            r["starters_points"] = [8.1 if p == "f03" else v for p, v in zip(r["starters"], r["starters_points"])]
            r["points"] = round(r["points"] - 1.3, 2)
    monkeypatch.setitem(LEAGUE["matchups"]["13"], "sun_live_down", down)
    fake.stage = "sun_live_down"
    t["now"] += timedelta(seconds=61)
    assert client.get(f"/api/leagues/{KEY}/scoreboard", params={"week": 13}).json()["schedule"]["freshness"] == "stale"
    r = client.post(f"/api/leagues/{KEY}/weeks/13/refresh").json()
    assert r["live"]["scores_updated_at"] == t["now"].isoformat()
    m3 = mu(client)
    g3 = starters(m3)["Jahmyr Gibbs"]
    assert g3["live_points"] == 8.1 and g3["projected_final"] == pytest.approx(8.1 + 0.5 * fc)
    assert m3["matchup"]["mine"]["current_points"] == pytest.approx(mine["current_points"] - 1.3)
    # The frozen pregame forecast is unchanged by everything above.
    assert g3["forecast"]["mean"] == fc
