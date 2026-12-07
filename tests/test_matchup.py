"""Matchup engine on synthetic distributions (exact numbers for the acceptance checks)."""

import math
from statistics import pvariance

import pytest

from fantasy.league.matchup import StarterResult, simulate, team_samples
from fantasy.league.scoring import LeagueScoring, sleeper_scoring, to_preset
from fantasy.projections.distribution import PointsGrid


def grid(mean: float, sd: float) -> PointsGrid:
    """Symmetric discretised normal on the 0.1 grid: its mean is exactly ``mean``."""
    c = round(mean * 10)
    half = int(4 * sd * 10)
    w = [math.exp(-0.5 * ((i * 0.1) / sd) ** 2) for i in range(-half, half + 1)]
    t = sum(w)
    return PointsGrid(tuple(x / t for x in w), c - half)


def fc(name: str, mean: float, sd: float = 6.0, state: str = "upcoming") -> StarterResult:
    return StarterResult("FLEX", name, "WR", "BUF", name, "test", state, "forecast", grid=grid(mean, sd))


def done(name: str, pts: float) -> StarterResult:
    return StarterResult("FLEX", name, "WR", "BUF", name, "test", "final", "actual", actual=pts)


def test_acceptance_1_thursday_finisher_moves_mean_and_margin():
    others = [fc(f"m{i}", 22.5) for i in range(4)]            # remaining starters average 90 in total
    opp = [fc(f"o{i}", 21.0) for i in range(5)]               # opponent averages 105
    before = simulate([fc("thursday", 14.0)] + others, opp, 2, "k1")
    assert before["team"]["mean"] == pytest.approx(104.0)
    assert before["margin"]["mean"] == pytest.approx(-1.0)
    after = simulate([done("thursday", 22.0)] + others, opp, 2, "k2")
    assert after["team"]["mean"] == pytest.approx(112.0)
    assert after["margin"]["mean"] == pytest.approx(7.0)
    assert after["margin"]["win"] > before["margin"]["win"]
    # The finalised player contributes zero remaining variance: same value in every draw.
    alone, _ = team_samples([done("thursday", 22.0)], "k3", "A", 500)
    assert set(alone) == {22.0}
    with_t, _ = team_samples([done("thursday", 22.0)] + others, "k4", "A", 20000)
    without, _ = team_samples(others, "k4", "A", 20000)
    assert pvariance(with_t) == pytest.approx(pvariance(without), rel=1e-9)


def test_acceptance_2_zero_negative_and_pending_aggregate():
    zero, neg = done("zero", 0.0), done("neg", -3.0)
    pending = fc("pending", 8.0, state="final_pending")  # official score missing: frozen forecast stands in
    res = simulate([zero, neg, pending], None, 2, "k5")
    assert res["team"]["mean"] == pytest.approx(5.0)
    assert min(team_samples([zero, neg], "k", "A", 100)[0]) == -3.0


def test_acceptance_3_live_points_are_not_added_to_the_draw():
    live = fc("live", 15.0, state="in_progress")
    live.live_points = 30.0  # shown on the scoreboard only
    res = simulate([live], None, 2, "k6")
    assert res["team"]["mean"] == pytest.approx(15.0)


def test_ties_use_league_precision_and_collapse():
    a, b = [done("a", 100.004)], [done("b", 100.001)]
    res = simulate(a, b, 2, "k7")  # both round to 100.00
    assert res["margin"]["tie"] == 1.0 and res["margin"]["win"] == 0.0
    assert res["margin"]["collapsed"] and res["team"]["collapsed"]
    res1 = simulate(a, b, 3, "k7")
    assert res1["margin"]["win"] == 1.0


def test_identical_inputs_give_identical_probabilities():
    mine, opp = [fc("x", 20.0), fc("y", 12.0)], [fc("z", 31.0)]
    r1, r2 = simulate(mine, opp, 2, "same"), simulate(mine, opp, 2, "same")
    assert r1["margin"]["win"] == r2["margin"]["win"] and r1["team"]["p10"] == r2["team"]["p10"]
    assert sum(b["p"] for b in r1["margin"]["histogram"]["bins"]) == pytest.approx(1.0)


def test_empty_slot_contributes_zero():
    empty = StarterResult("FLEX", "Empty", "", None, None, "empty slot", "empty", "zero", actual=0.0)
    res = simulate([empty, done("a", 10.0)], None, 2, "k8")
    assert res["team"]["mean"] == 10.0


def test_sleeper_scoring_translation_and_gaps():
    ls = sleeper_scoring({"rec": 1, "bonus_rec_te": 0.5, "pass_yd": 0.04, "rush_td": 6, "rec_td": 6,
                          "bonus_rush_yd_100": 3, "pass_cmp": 0.1, "pass_cmp_40p": 1, "pts_allow_0": 10,
                          "pts_allow_35p": -4, "idp_tkl": 1, "fgm_yds": 0.1})
    t = to_preset(ls, "sleeper", "L", "v")
    p = t.preset
    assert p.reception_points("TE") == 1.5 and p.reception_points("WR") == 1.0
    assert p.yard_bonuses == {"rush_yds": [[100.0, 3.0]]}
    assert [0, 0, 10.0] in p.dst["points_allowed"]
    impacts = {g["rule"]: g["impact"] for g in t.gaps}
    assert impacts["pass_cmp"] == pytest.approx(2.2)
    assert impacts["pass_cmp_40p"] == pytest.approx(0.7)  # its own volume, not pass_cmp's
    assert "idp_tkl" not in impacts  # individual defensive players are not rostered here
    assert t.material_gaps("QB") and not t.material_gaps("RB")
    assert any("FG yard" in n for n in t.notes)


def test_different_rush_and_rec_td_values_are_a_gap():
    t = to_preset(LeagueScoring({"rush_td": 6, "rec_td": 4}), "sleeper", "L", "v")
    assert t.material_gaps("RB")


def test_starters_display_in_espn_slot_order():
    from fantasy.league.matchup import _side

    def st(slot: str, name: str) -> StarterResult:
        return StarterResult(slot, name, "WR", "BUF", name, "test", "final", "actual", actual=1.0)

    host_order = [st("K", "kicker"), st("FLEX", "flex"), st("WR", "wr1"), st("DEF", "dst"), st("RB", "rb1"),
                  st("TE", "te"), st("QB", "qb"), st("WR", "wr2"), st("RB", "rb2")]
    side = _side({"team_id": "1"}, [(13, {"official_points": None}, host_order)], 13)
    assert [s["name"] for s in side["starters"]] == ["qb", "rb1", "rb2", "wr1", "wr2", "te", "flex", "dst", "kicker"]
    assert [s["slot_label"] for s in side["starters"]] == ["QB", "RB", "RB", "WR", "WR", "TE", "FLEX", "D/ST", "K"]


def test_untallied_zero_host_total_does_not_wipe_finished_starters():
    """ESPN reports totalPoints 0 until the week is tallied, even once every starter's game is over."""
    from fantasy.league.matchup import _side

    finished = [done("a", 12.5), done("b", 7.25)]
    side = _side({"team_id": "1"}, [(13, {"official_points": 0.0}, finished)], 13)
    assert side["current_points"] == pytest.approx(19.75)
    assert side["adjustment"] is None
    assert side["provider_total"] is None
    # A tallied host total still wins, adjustment included.
    side = _side({"team_id": "1"}, [(13, {"official_points": 21.75}, finished)], 13)
    assert side["current_points"] == pytest.approx(21.75)
    assert side["adjustment"] == pytest.approx(2.0)
    # A genuine zero (all starters scored zero) stays zero.
    side = _side({"team_id": "1"}, [(13, {"official_points": 0.0}, [done("z", 0.0)])], 13)
    assert side["current_points"] == 0.0
