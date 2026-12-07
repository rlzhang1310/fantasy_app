from datetime import datetime, timedelta, timezone

import pytest

from fantasy.markets.ladder import (
    BOUNDS_MID, INTERPOLATED, QUOTE_MID, RECENT, CurveSpec, RawPoint, build_ladder, estimate_stat,
    merge_duplicates,
)

T0 = datetime(2026, 12, 6, 17, 0, tzinfo=timezone.utc)


def rp(t, bid, ask, ticker=None, **kw):
    return RawPoint(t, bid, ask, [ticker or f"T{t}"], T0, **kw)


def test_wide_interior_quote_interpolated_from_neighbours():
    """Spec example: 50+ 70-72c, 60+ 8-97c, 70+ 48-50c -> 60+ estimated at 60%, bounds 48-72%."""
    ladder = build_ladder([rp(49.5, 0.70, 0.72), rp(59.5, 0.08, 0.97), rp(69.5, 0.48, 0.50)], T0)
    p50, p60, p70 = ladder.points
    assert p50.label == QUOTE_MID and p50.estimate == pytest.approx(0.71)
    assert p70.label == QUOTE_MID and p70.estimate == pytest.approx(0.49)
    assert p60.label == INTERPOLATED
    assert p60.estimate == pytest.approx(0.60)
    assert (p60.lower, p60.upper) == (pytest.approx(0.48), pytest.approx(0.72))
    assert not p60.informative


def test_interpolation_uses_actual_threshold_distance():
    ladder = build_ladder([rp(9.5, 0.90, 0.92), rp(14.5, 0.05, 0.99), rp(29.5, 0.40, 0.42)], T0)
    mid = ladder.points[1]
    # 14.5 is a quarter of the way from 9.5 to 29.5: 0.91 + (0.41 - 0.91) * 0.25
    assert mid.estimate == pytest.approx(0.785)


def test_interpolation_clipped_to_own_quote_bounds():
    # Neighbours imply 0.60 but the point's own bid is 0.65.
    ladder = build_ladder([rp(49.5, 0.70, 0.72), rp(59.5, 0.65, 0.97), rp(69.5, 0.48, 0.50)], T0)
    assert ladder.points[1].estimate == pytest.approx(0.65)


def test_nonincreasing_enforced_across_ladder():
    ladder = build_ladder([rp(0.5, 0.50, 0.52), rp(1.5, 0.55, 0.57), rp(2.5, 0.20, 0.22)], T0)
    ests = [p.estimate for p in ladder.points]
    assert all(a >= b - 1e-12 for a, b in zip(ests, ests[1:]))


def test_conflicting_ladder_flagged():
    # 1+ ask 0.40 but 2+ bid 0.50: impossible for a nonincreasing curve.
    ladder = build_ladder([rp(0.5, 0.38, 0.40), rp(1.5, 0.50, 0.52)], T0)
    assert "conflicting_quotes" in ladder.flags
    ests = [p.estimate for p in ladder.points]
    assert ests[0] >= ests[1]


def test_one_sided_quotes_supply_bounds_only():
    ladder = build_ladder([rp(0.5, None, 0.30), rp(1.5, 0.05, None)], T0)
    a, b = ladder.points
    assert not a.informative and not b.informative
    assert a.upper == pytest.approx(0.30) and a.lower == pytest.approx(0.05)
    assert b.lower == pytest.approx(0.05) and b.upper == pytest.approx(0.30)


def test_recent_observation_used_when_no_informative_neighbours():
    obs = T0 - timedelta(minutes=40)
    ladder = build_ladder([rp(0.5, 0.10, 0.90, fallback_mid=0.45, fallback_observed_at=obs)], T0)
    p = ladder.points[0]
    assert p.label == RECENT
    assert p.estimate == pytest.approx(0.45)
    assert p.fallback_age_s == pytest.approx(2400)
    assert "uses_recent_observation" in ladder.flags


def test_too_old_observation_not_used_and_wide_ladder_insufficient():
    obs = T0 - timedelta(days=2)
    ladder = build_ladder([rp(0.5, 0.05, 0.95, fallback_mid=0.45, fallback_observed_at=obs)], T0)
    assert "insufficient" in ladder.flags
    assert not ladder.usable


def test_bounds_midpoint_when_bounds_are_tight_enough():
    ladder = build_ladder([rp(0.5, 0.30, 0.45)], T0)  # 15c wide: not informative but narrow bounds
    assert ladder.points[0].label == BOUNDS_MID
    assert "bounds_only" in ladder.flags


def test_duplicate_equivalent_markets_combined_with_tightest_quotes():
    merged = merge_duplicates([rp(0.5, 0.30, 0.40, "A"), rp(0.5, 0.33, 0.45, "B")])
    assert len(merged) == 1
    assert merged[0].bid == 0.33 and merged[0].ask == 0.40
    assert merged[0].tickers == ["A", "B"]


def test_count_expectation_sums_exceedance_probabilities():
    # Fully quoted ladder 1+..3+ with nothing beyond: E = 0.9 + 0.5 + 0.1 (+ tiny tail)
    spec = CurveSpec("count", "poisson")
    est = estimate_stat([rp(0.5, 0.89, 0.91), rp(1.5, 0.49, 0.51), rp(2.5, 0.09, 0.11)], spec, T0)
    assert est is not None
    assert 1.5 < est.mean < 1.56
    assert est.parts["quoted"] == pytest.approx(1.5, abs=1e-6)
    assert est.low <= est.mean <= est.high


def test_single_threshold_needs_tail_assumption():
    spec = CurveSpec("count", "poisson")
    est = estimate_stat([rp(0.5, 0.39, 0.41)], spec, T0)
    # P(X>=1)=0.4 -> Poisson lambda = -ln(0.6) = 0.51; mean is not identified without that assumption
    assert est.mean == pytest.approx(0.51, abs=0.02)
    assert est.parts["extrapolated"] > 0
    assert "single_threshold" in est.flags
    assert "tail_material" in est.flags  # one threshold cannot pin down the mean


def test_yardage_mean_reasonable_with_tails():
    spec = CurveSpec("pass_yds", "normal")
    pts = [rp(149.5 + 25 * i, b - 0.01, b + 0.01) for i, b in enumerate([0.69, 0.535, 0.39, 0.25, 0.14, 0.07])]
    est = estimate_stat(pts, spec, T0)
    assert 170 < est.mean < 200
    assert est.parts["extrapolated"] > 0
    assert est.low < est.mean < est.high
