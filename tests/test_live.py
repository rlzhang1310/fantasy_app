"""Game clock parsing and the pace-based live projection (results/live.py)."""

import pytest

from fantasy.results.live import GameClock, fraction_remaining, pace_projection, parse_scoreboard, scoreboard_url


def clk(state="in", status="STATUS_IN_PROGRESS", period=1, seconds=900.0):
    return GameClock("g", state, status, period, seconds, None, None, None, "2026-12-06T19:30:00+00:00")


def test_fraction_remaining_through_a_game():
    assert fraction_remaining(None) is None  # no clock: the live projection is unavailable
    assert fraction_remaining(clk("pre", "STATUS_SCHEDULED", 0, 0.0)) == 1.0
    assert fraction_remaining(clk(period=1, seconds=900.0)) == 1.0
    assert fraction_remaining(clk(period=3, seconds=247.5)) == pytest.approx(0.31875)
    assert fraction_remaining(clk(status="STATUS_HALFTIME", period=2, seconds=0.0)) == 0.5
    assert fraction_remaining(clk(status="STATUS_END_PERIOD", period=3, seconds=None)) == pytest.approx(0.25)
    assert fraction_remaining(clk(period=4, seconds=0.0)) == 0.0
    assert fraction_remaining(clk(period=5, seconds=412.0)) == 0.0  # overtime: no expected points beyond those scored
    assert fraction_remaining(clk("post", "STATUS_FINAL", 5, 0.0)) == 0.0
    assert fraction_remaining(clk(period=2, seconds=None)) is None


def test_pace_projection_counts_the_scored_points_once():
    # 16.0 pregame, 9.4 scored, 5.1 expected remaining -> 14.5 projected final (f = 5.1 / 16 = Q3 4:07.5 left).
    f = fraction_remaining(clk(period=3, seconds=247.5))
    remaining, final = pace_projection(16.0, 9.4, f)
    assert remaining == pytest.approx(5.1) and final == pytest.approx(14.5)
    assert pace_projection(16.0, 0.0, 1.0) == (16.0, 16.0)  # just kicked off: the pregame projection
    assert pace_projection(16.0, -2.0, 0.0) == (0.0, -2.0)  # negatives stand


def test_parse_scoreboard_matches_our_games_and_reads_the_clock():
    games = [{"game_id": "2026_13_WAS_LA", "home_team": "LA", "away_team": "WAS"},
             {"game_id": "2026_13_DET_GB", "home_team": "GB", "away_team": "DET"}]

    def ev(home, away, state, name, period, clock, disp):
        return {"competitions": [{"status": {"type": {"state": state, "name": name}, "period": period, "clock": clock,
                                             "displayClock": disp},
                                  "competitors": [{"homeAway": "home", "team": {"abbreviation": home}, "score": "21"},
                                                  {"homeAway": "away", "team": {"abbreviation": away}, "score": "3"}]}]}
    body = {"events": [ev("LAR", "WSH", "in", "STATUS_IN_PROGRESS", 3, 247.0, "4:07"),
                       ev("GB", "DET", "post", "STATUS_FINAL", 5, 0.0, "0:00"),
                       ev("NYG", "DAL", "pre", "STATUS_SCHEDULED", 0, 0.0, "0:00")]}
    out = {c.game_id: c for c in parse_scoreboard(body, games, "t")}
    assert set(out) == {"2026_13_WAS_LA", "2026_13_DET_GB"}  # other games ignored
    a = out["2026_13_WAS_LA"]
    assert (a.state, a.period, a.clock_seconds, a.display, a.home_score, a.away_score) == ("in", 3, 247.0, "Q3 4:07", 21, 3)
    assert out["2026_13_DET_GB"].display == "Final/OT"


def test_scoreboard_url_by_week_type():
    assert scoreboard_url(2026, 13, "REG").endswith("seasontype=2&week=13&dates=2026")
    assert scoreboard_url(2026, 20, "DIV").endswith("seasontype=3&week=2&dates=2026")
