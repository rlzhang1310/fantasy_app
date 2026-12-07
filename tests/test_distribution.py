"""Naive fantasy-points distribution (independent components, convolved)."""

import math

import pytest

from fantasy.config import preset
from fantasy.projections.distribution import _poisson_pmf, points_distribution
from fantasy.projections.scoring import score_subject


def comp(mean, status="market", **detail):
    return {"label": "x", "status": status, "mean": mean, "low": mean, "high": mean, "source": "test",
            "flags": [], "detail": detail}


def test_independent_sum_matches_mean_and_variance():
    # td ~ Bernoulli(0.4) at 6 pts, rec ~ Poisson(5) at 1 pt (PPR), others zero.
    subject = {"position": "WR", "components": {
        "td": comp(0.4, stat_pmf=[0.6, 0.4]),
        "rec": comp(5.0, "derived"),
        "rec_yds": comp(0.0, stat_pmf=[1.0]),
    }}
    pr = preset("espn", "ppr")
    sc = score_subject(subject, pr)
    d = points_distribution(subject, sc, pr)
    assert d["mean"] == pytest.approx(sc["points"], abs=1e-6)
    assert d["sd"] == pytest.approx(math.sqrt(36 * 0.24 + 5.0), rel=1e-3)
    assert sum(b["p"] for b in d["histogram"]) == pytest.approx(1.0, abs=1e-4)
    qs = [d["quantiles"][k] for k in ("p05", "p10", "p25", "p50", "p75", "p90", "p95")]
    assert qs == sorted(qs)


def test_missing_components_are_left_out():
    subject = {"position": "WR", "components": {"td": comp(None, "unavailable"), "rec": comp(4.0, "derived")}}
    pr = preset("espn", "ppr")
    sc = score_subject(subject, pr)
    d = points_distribution(subject, sc, pr)
    assert d["components"] == ["rec"] and not d["complete"]
    assert d["mean"] == pytest.approx(4.0, abs=1e-6)


def test_poisson_pmf_sums_to_one():
    assert sum(_poisson_pmf(3.2)) == pytest.approx(1.0)
    assert _poisson_pmf(0.0) == [1.0]
