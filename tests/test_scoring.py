"""Scoring presets and bracket math.

Preset *values* live in config/scoring/*.toml with their sources; these tests
pin the documented examples and the boundary behaviour so a config edit that
silently changes a documented rule fails loudly.
"""

import pytest

from fantasy.config import FLEX_POSITIONS, preset, presets
from fantasy.projections.dst import _shift, net_yards_from_components
from fantasy.projections.scoring import fg_points_per_make, points_allowed_value, score_subject, yards_allowed_value


def comp(mean, status="market", low=None, high=None, **extra):
    return {"label": "x", "status": status, "mean": mean, "low": mean if low is None else low,
            "high": mean if high is None else high, "source": "test", "flags": [], **extra}


def wr(**over):
    comps = {"rec_yds": comp(70.0), "rec": comp(5.0), "td": comp(0.5), "rush_yds": comp(2.0, "historical"),
             "two_pt": comp(0.02, "historical"), "fumbles_lost": comp(0.05, "historical")}
    comps.update(over)
    return {"position": "WR", "components": comps}


def test_presets_are_versioned_and_sourced():
    for key, p in presets().items():
        assert p.version and p.verified_on and p.sources, key
        assert all(s["url"].startswith("https://") for s in p.sources)


@pytest.mark.parametrize("platform", ["espn", "sleeper", "yahoo"])
def test_reception_only_changes_per_catch_points(platform):
    std, half, ppr = (score_subject(wr(), preset(platform, r)) for r in ("standard", "half", "ppr"))
    assert half["points"] - std["points"] == pytest.approx(5.0 * 0.5)
    assert ppr["points"] - std["points"] == pytest.approx(5.0 * 1.0)
    others = lambda s: {c["key"]: c["points"] for c in s["contributions"] if c["key"] != "rec"}  # noqa: E731
    assert others(std) == others(half) == others(ppr)


def test_platform_switch_changes_interception_penalty():
    qb = {"position": "QB", "components": {"pass_yds": comp(250.0), "pass_td": comp(1.5), "pass_int": comp(1.0),
                                           "rush_yds": comp(10.0)}}
    espn = score_subject(qb, preset("espn", "ppr"))
    sleeper = score_subject(qb, preset("sleeper", "ppr"))
    yahoo = score_subject(qb, preset("yahoo", "ppr"))
    assert espn["points"] == pytest.approx(250 * 0.04 + 1.5 * 4 - 2 + 1)
    assert sleeper["points"] == pytest.approx(250 * 0.04 + 1.5 * 4 - 1 + 1)
    assert yahoo["points"] == pytest.approx(sleeper["points"])


def test_breakdown_reproduces_total():
    s = score_subject(wr(), preset("espn", "half"))
    assert sum(c["points"] for c in s["contributions"] if c["points"] is not None) == pytest.approx(s["points"])


def test_missing_is_not_zero():
    missing = score_subject(wr(td=comp(None, "unavailable")), preset("espn", "ppr"))
    zero = score_subject(wr(td=comp(0.0)), preset("espn", "ppr"))
    assert missing["missing_required"] == ["td"] and not missing["complete"]
    assert zero["complete"] and zero["missing"] == []
    # The subtotal is equal, but only the zero case is a complete, rankable projection.
    assert missing["points"] == pytest.approx(zero["points"])


def test_flex_is_rb_wr_te():
    assert set(FLEX_POSITIONS) == {"RB", "WR", "TE"}


# -- kickers -------------------------------------------------------------------------------

def test_kicker_distance_scoring():
    mix = {"0_19": 0.0, "20_29": 0.3, "30_39": 0.3, "40_49": 0.25, "50_59": 0.15, "60_": 0.0}
    assert fg_points_per_make(mix, preset("espn", "ppr")) == pytest.approx(0.6 * 3 + 0.25 * 4 + 0.15 * 5)
    assert fg_points_per_make({"60_": 1.0}, preset("espn", "ppr")) == 6.0
    assert fg_points_per_make({"60_": 1.0}, preset("yahoo", "ppr")) == 5.0  # Yahoo tops out at 50+


def test_kicker_misses_scored_separately_and_not_double_discounted():
    k = {"position": "K", "components": {
        "fg_made": comp(2.0, detail={"distance_mix": {"30_39": 1.0}}),
        "fg_missed": comp(0.4, "derived"), "pat_made": comp(2.5, "derived"), "pat_missed": comp(0.05, "derived")}}
    espn = score_subject(k, preset("espn", "ppr"))
    yahoo = score_subject(k, preset("yahoo", "ppr"))
    sleeper = score_subject(k, preset("sleeper", "ppr"))
    # Made FGs are already net of accuracy: 2 makes x 3 points, nothing multiplied by accuracy again.
    assert espn["points"] == pytest.approx(6 - 0.4 + 2.5)
    assert yahoo["points"] == pytest.approx(6 + 2.5)
    assert sleeper["points"] == pytest.approx(6 - 0.4 + 2.5 - 0.05)


# -- D/ST brackets -------------------------------------------------------------------------

@pytest.mark.parametrize("k,espn_pts,sleeper_pts", [
    (0, 5, 10), (1, 4, 7), (6, 4, 7), (7, 3, 4), (13, 3, 4), (14, 1, 1), (17, 1, 1), (18, 0, 1), (20, 0, 1),
    (21, 0, 0), (27, 0, 0), (28, -1, -1), (34, -1, -1), (35, -3, -4), (45, -3, -4), (46, -5, -4), (80, -5, -4)])
def test_points_allowed_bracket_boundaries(k, espn_pts, sleeper_pts):
    pmf = [0.0] * 91
    pmf[k] = 1.0
    assert points_allowed_value(pmf, preset("espn", "ppr").dst["points_allowed"]) == espn_pts
    assert points_allowed_value(pmf, preset("sleeper", "ppr").dst["points_allowed"]) == sleeper_pts


def test_chargeable_points_shift_excludes_opponent_defensive_td():
    pmf = [0.0] * 40
    pmf[13] = 0.5
    pmf[3] = 0.5
    out = _shift(pmf, 0.2)
    assert sum(out) == pytest.approx(1.0)
    assert out[13] == pytest.approx(0.4) and out[7] == pytest.approx(0.1)  # 13 with a pick-six -> 7 chargeable
    assert out[3] == pytest.approx(0.4) and out[0] == pytest.approx(0.1)   # cannot go below 0


@pytest.mark.parametrize("yards,pts", [(0, 5), (99, 5), (100, 3), (199, 3), (200, 2), (299, 2), (300, 0),
                                       (349, 0), (350, -1), (399, -1), (400, -3), (449, -3), (450, -5),
                                       (500, -6), (549, -6), (550, -7), (700, -7)])
def test_espn_yards_allowed_boundaries(yards, pts):
    at_least = {str(v): (1.0 if v <= yards else 0.0) for v in range(0, 1010, 10)}
    # Off-grid point masses are not representable on the 10-yard grid; test on-grid values plus
    # the bracket edges, which all sit on the grid (x99 -> next bracket starts at x00).
    at_least.update({str(yards): 1.0, str(yards + 1): 0.0})
    assert yards_allowed_value(at_least, preset("espn", "ppr").dst["yards_allowed"]) == pts


def test_yards_allowed_only_on_espn():
    assert preset("espn", "ppr").dst["yards_allowed"]
    assert not preset("sleeper", "ppr").dst.get("yards_allowed")
    assert not preset("yahoo", "ppr").dst.get("yards_allowed")


def test_sack_yardage_subtracted_once():
    # Starting from gross passing yards, sack yardage comes off exactly once.
    assert net_yards_from_components(250.0, 3.0, 7.0, 100.0) == pytest.approx(250 - 21 + 100)


def test_pick_six_counts_as_interception_and_touchdown():
    dst = {"position": "D/ST", "components": {"def_int": comp(1.0), "dst_td": comp(0.2)}}
    s = score_subject(dst, preset("espn", "ppr"))
    pts = {c["key"]: c["points"] for c in s["contributions"]}
    assert pts["def_int"] == pytest.approx(2.0) and pts["dst_td"] == pytest.approx(1.2)
