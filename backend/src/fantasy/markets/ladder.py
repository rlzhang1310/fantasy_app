"""Threshold ladders: from bid/ask quotes to a coherent exceedance curve.

Conventions
-----------
Every point is normalised to ``S(t) = P(X > t)``. A Kalshi "150+" yards market
has ``floor_strike = 149.5`` and is ``S(149.5)``; "over 3.5 points" is ``S(3.5)``.
For integer-valued stats ``P(X >= k) = S(k - 0.5)`` and
``E[X] = sum_{k>=1} S(k - 0.5) - E[max(-X, 0)]``.

Algorithm (see docs/pricing.md for worked examples)
1. Merge equivalent duplicate quotes at the same threshold (best bid, best ask).
2. Raw bounds: bid (or 0 if missing) and ask (or 1 if missing).
3. Coherent bounds: S is nonincreasing, so a point's upper bound is the lowest
   ask at or below its threshold and its lower bound is the highest bid at or
   above it. Crossed bounds are flagged as a conflict.
4. A fresh two-sided quote with spread <= max_informative_spread is
   informative and anchored at its arithmetic midpoint.
5. A wide or one-sided point between informative neighbours is interpolated
   by threshold distance from the neighbours' midpoints and clipped into its
   coherent bounds. Outside the informative range a recent informative
   pregame observation of the same ticker may be used (its age is exposed);
   otherwise the tail model is evaluated there and clipped into the bounds.
6. A weighted isotonic fit makes the anchors nonincreasing; anchors are then
   clipped into their coherent bounds (which preserves monotonicity).

Tails are fixed by the central curve and reused unchanged when the anchors are
moved to their lower/upper bounds for the "Range from quotes".
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import datetime
from statistics import NormalDist
from typing import Any, Callable, Iterable, Sequence

from ..config import estimation

_N = NormalDist()

QUOTE_MID = "quote_mid"
INTERPOLATED = "interpolated"
RECENT = "recent_observation"
BOUND_TAIL = "bound_constrained"
TAIL_OK = "curve_within_bounds"
BOUNDS_MID = "bounds_midpoint"
PRIOR = "historical_prior_within_bounds"
INSUFFICIENT = "insufficient"


@dataclass
class RawPoint:
    threshold: float
    bid: float | None
    ask: float | None
    tickers: list[str]
    observed_at: datetime | None = None
    fallback_mid: float | None = None
    fallback_observed_at: datetime | None = None
    stale: bool = False
    venues: list[dict[str, Any]] | None = None  # per-venue quotes when a second venue was consulted
    combine: dict[str, Any] | None = None  # outcome / cross decision (markets/combine.py)


@dataclass
class LadderPoint:
    threshold: float
    bid: float | None
    ask: float | None
    lower: float
    upper: float
    estimate: float | None
    label: str
    informative: bool
    tickers: list[str]
    notes: list[str] = field(default_factory=list)
    conflict: bool = False
    stale: bool = False
    fallback_age_s: float | None = None
    venues: list[dict[str, Any]] | None = None
    combine: dict[str, Any] | None = None

    @property
    def is_anchor(self) -> bool:
        return self.estimate is not None and self.label not in (TAIL_OK, INSUFFICIENT)

    def to_dict(self) -> dict[str, Any]:
        return {
            "threshold": self.threshold, "bid": self.bid, "ask": self.ask,
            "lower": round(self.lower, 6), "upper": round(self.upper, 6),
            "estimate": None if self.estimate is None else round(self.estimate, 6),
            "label": self.label, "informative": self.informative, "anchor": self.is_anchor,
            "tickers": self.tickers, "notes": self.notes, "conflict": self.conflict,
            "stale": self.stale, "fallback_age_s": self.fallback_age_s,
            "venues": self.venues, "combine": self.combine,
        }


@dataclass
class CurveSpec:
    """How to integrate and extrapolate one stat's curve."""

    stat_kind: str  # key into [tails.*] tables: pass_yds, count, team_points, ...
    family: str  # normal | poisson | empirical
    discrete: bool = True
    empirical_pmf: Sequence[float] | None = None  # P(X = k), k = 0..len-1
    negative_mean: float = 0.0  # historical E[max(-X, 0)], subtracted from the mean

    def upper_scale_bounds(self) -> tuple[float, float]:
        lo, hi = estimation()["tails"]["upper_scale"][self.stat_kind]
        return float(lo), float(hi)

    def default_sd(self) -> float:
        return float(estimation()["tails"]["default_sd"].get(self.stat_kind, 10.0))

    def max_value(self) -> int:
        return int(estimation()["tails"]["max_value"][self.stat_kind])


# ---------------------------------------------------------------------------
# Ladder construction
# ---------------------------------------------------------------------------


def merge_duplicates(points: Iterable[RawPoint]) -> list[RawPoint]:
    """Combine equivalent quotes at one threshold: best bid and best ask."""
    by_t: dict[float, RawPoint] = {}
    for p in points:
        cur = by_t.get(p.threshold)
        if cur is None:
            by_t[p.threshold] = RawPoint(p.threshold, p.bid, p.ask, list(p.tickers), p.observed_at,
                                         p.fallback_mid, p.fallback_observed_at, p.stale, p.venues, p.combine)
            continue
        bids = [b for b in (cur.bid, p.bid) if b is not None]
        asks = [a for a in (cur.ask, p.ask) if a is not None]
        cur.bid = max(bids) if bids else None
        cur.ask = min(asks) if asks else None
        cur.tickers.extend(p.tickers)
        cur.stale = cur.stale and p.stale
        if p.fallback_mid is not None and (cur.fallback_observed_at is None or (
                p.fallback_observed_at and p.fallback_observed_at > cur.fallback_observed_at)):
            cur.fallback_mid, cur.fallback_observed_at = p.fallback_mid, p.fallback_observed_at
    return [by_t[t] for t in sorted(by_t)]


def _isotonic_nonincreasing(values: list[float], weights: list[float]) -> list[float]:
    """Weighted pool-adjacent-violators for a nonincreasing fit."""
    blocks: list[list[float]] = []  # [value, weight, count]
    for v, w in zip(values, weights):
        blocks.append([v, w, 1])
        while len(blocks) > 1 and blocks[-2][0] < blocks[-1][0]:
            v2, w2, c2 = blocks.pop()
            v1, w1, c1 = blocks.pop()
            wt = w1 + w2
            blocks.append([(v1 * w1 + v2 * w2) / wt, wt, c1 + c2])
    out: list[float] = []
    for v, _, c in blocks:
        out.extend([v] * int(c))
    return out


@dataclass
class Ladder:
    points: list[LadderPoint]
    flags: list[str]

    @property
    def anchors(self) -> list[LadderPoint]:
        return [p for p in self.points if p.is_anchor]

    @property
    def usable(self) -> bool:
        return bool(self.anchors)

    def to_dict(self) -> dict[str, Any]:
        return {"points": [p.to_dict() for p in self.points], "flags": self.flags}


def build_ladder(raw: Iterable[RawPoint], snapshot_time: datetime | None = None,
                 spec: CurveSpec | None = None, prior: Callable[[float], float] | None = None) -> Ladder:
    cfg = estimation()
    qcfg, lcfg = cfg["quotes"], cfg["ladder"]
    max_spread = float(qcfg["max_informative_spread"])
    fallback_age = float(qcfg["fallback_max_age_seconds"])
    insufficient_width = float(qcfg["insufficient_bound_width"])

    pts = merge_duplicates(raw)
    flags: list[str] = []
    if not pts:
        return Ladder([], ["no_quotes"])

    n = len(pts)
    raw_lo = [p.bid if p.bid is not None else 0.0 for p in pts]
    raw_hi = [p.ask if p.ask is not None else 1.0 for p in pts]
    lower = [max(raw_lo[i:]) for i in range(n)]
    upper = [min(raw_hi[: i + 1]) for i in range(n)]

    out: list[LadderPoint] = []
    for i, p in enumerate(pts):
        lo, hi = lower[i], upper[i]
        conflict = lo > hi + 1e-12
        if conflict:
            lo, hi = hi, lo  # keep the crossed region as the (flagged) band
        two_sided = p.bid is not None and p.ask is not None
        spread = (p.ask - p.bid) if two_sided else None  # type: ignore[operator]
        informative = bool(two_sided and spread is not None and spread <= max_spread + 1e-12 and not p.stale)
        lp = LadderPoint(p.threshold, p.bid, p.ask, lo, hi, None, INSUFFICIENT, informative, p.tickers,
                         conflict=conflict, stale=p.stale, venues=p.venues, combine=p.combine)
        if p.combine and p.combine.get("notes"):
            lp.notes.extend(p.combine["notes"])
        if conflict:
            lp.notes.append("crossed quotes across the ladder; bounds swapped and flagged")
        if p.bid is None or p.ask is None:
            lp.notes.append("one-sided quote: supplies bounds only" if (p.bid is not None or p.ask is not None)
                            else "no resting orders on either side")
        if informative:
            lp.estimate = (p.bid + p.ask) / 2  # type: ignore[operator]
            lp.label = QUOTE_MID
        elif p.stale and two_sided and spread is not None and spread <= max_spread:
            lp.notes.append("quote is stale")
        out.append(lp)

    if any(p.conflict for p in out):
        flags.append("conflicting_quotes")
    if any(p.stale for p in out):
        flags.append("stale_quotes")

    informative_idx = [i for i, p in enumerate(out) if p.informative]
    for i, lp in enumerate(out):
        if lp.informative:
            continue
        below = [j for j in informative_idx if j < i]
        above = [j for j in informative_idx if j > i]
        if below and above:
            a, b = out[below[-1]], out[above[0]]
            frac = (lp.threshold - a.threshold) / (b.threshold - a.threshold)
            est = a.estimate + (b.estimate - a.estimate) * frac  # type: ignore[operator]
            clipped = min(max(est, lp.lower), lp.upper)
            lp.estimate, lp.label = clipped, INTERPOLATED
            lp.notes.append(
                f"interpolated from {a.threshold:g} ({a.estimate:.4f}) and {b.threshold:g} ({b.estimate:.4f})")
            if abs(clipped - est) > 1e-9:
                lp.notes.append("interpolation clipped into the quote's coherent bounds")
            continue
        p = pts[i]
        if p.fallback_mid is not None and p.fallback_observed_at is not None and snapshot_time is not None:
            age = (snapshot_time - p.fallback_observed_at).total_seconds()
            if 0 <= age <= fallback_age:
                lp.estimate = min(max(p.fallback_mid, lp.lower), lp.upper)
                lp.label = RECENT
                lp.fallback_age_s = age
                lp.notes.append(f"recent informative pregame observation, {age / 60:.0f} min old")
                continue
        # Left for the tail pass (or bounds midpoint when nothing is informative).

    if not any(p.is_anchor for p in out) and prior is not None:
        # No informative quote anywhere: use the documented historical
        # distribution, clipped into each point's coherent quote bounds.
        for lp in out:
            if lp.upper - lp.lower < 0.999:
                v = prior(lp.threshold)
                lp.estimate, lp.label = min(max(v, lp.lower), lp.upper), PRIOR
                lp.notes.append(f"no informative quotes: historical prior {v:.3f} clipped into quote bounds")
        if any(p.is_anchor for p in out):
            flags.append("prior_within_bounds")
    if not any(p.is_anchor for p in out):
        for lp in out:
            if lp.upper - lp.lower <= insufficient_width:
                lp.estimate, lp.label = (lp.lower + lp.upper) / 2, BOUNDS_MID
                lp.notes.append("no informative quotes: midpoint of coherent bounds")
        if any(p.is_anchor for p in out):
            flags.append("bounds_only")
        else:
            flags.append("insufficient")
            return Ladder(out, flags)

    # Monotone fit over anchors.
    weight_for = {QUOTE_MID: lcfg["weight_informative"], INTERPOLATED: lcfg["weight_interpolated"],
                  RECENT: lcfg["weight_recent_observation"], BOUNDS_MID: lcfg["weight_bounds_midpoint"],
                  PRIOR: lcfg["weight_bounds_midpoint"]}
    anchors = [p for p in out if p.is_anchor]
    fitted = _isotonic_nonincreasing([p.estimate for p in anchors],  # type: ignore[misc]
                                     [float(weight_for.get(p.label, 1.0)) for p in anchors])
    for p, v in zip(anchors, fitted):
        v2 = min(max(v, p.lower), p.upper)
        if abs(v2 - p.estimate) > 1e-9:  # type: ignore[operator]
            p.notes.append("adjusted to keep the ladder nonincreasing")
        p.estimate = v2

    # Points outside the anchored range: evaluate the tail model, clip into bounds.
    if spec is not None:
        for _ in range(2):
            curve = Curve.fit(Ladder(out, flags), spec)
            changed = False
            for lp in out:
                if lp.is_anchor:
                    continue
                if lp.label == INSUFFICIENT and lp.upper - lp.lower > 0.999:
                    continue
                v = curve.survival(lp.threshold)
                if v < lp.lower - 1e-9 or v > lp.upper + 1e-9:
                    lp.estimate = min(max(v, lp.lower), lp.upper)
                    lp.label = BOUND_TAIL
                    lp.notes.append("tail model disagreed with quote bounds; anchored at the nearest bound")
                    changed = True
                else:
                    lp.estimate, lp.label = v, TAIL_OK
            if not changed:
                break
        # Re-enforce monotonicity if tail anchors were added.
        anchors = [p for p in out if p.is_anchor]
        fitted = _isotonic_nonincreasing([p.estimate for p in anchors], [1.0] * len(anchors))  # type: ignore[misc]
        for p, v in zip(anchors, fitted):
            p.estimate = min(max(v, p.lower), p.upper)

    n_inf = sum(1 for p in out if p.informative)
    if len(out) == 1:
        flags.append("single_threshold")
    elif n_inf < 2:
        flags.append("sparse")
    if any(p.label == RECENT for p in out):
        flags.append("uses_recent_observation")
    return Ladder(out, flags)


# ---------------------------------------------------------------------------
# Curves: interpolation, tails, expectation
# ---------------------------------------------------------------------------


def _poisson_sf(x: float, lam: float) -> float:
    """P(N > x) for N ~ Poisson(lam)."""
    if x < 0:
        return 1.0
    k = int(math.floor(x))
    term = math.exp(-lam)
    cdf = term
    for i in range(1, k + 1):
        term *= lam / i
        cdf += term
    return max(0.0, 1.0 - cdf)


def _fit_poisson(anchors: list[tuple[float, float]]) -> float:
    def loss(lam: float) -> float:
        return sum((_poisson_sf(t, lam) - s) ** 2 for t, s in anchors)
    lo, hi = 1e-4, 60.0
    for _ in range(100):  # golden-section on a unimodal-ish loss
        m1 = lo + (hi - lo) * 0.381966
        m2 = lo + (hi - lo) * 0.618034
        if loss(m1) < loss(m2):
            hi = m2
        else:
            lo = m1
    return (lo + hi) / 2


@dataclass
class Curve:
    spec: CurveSpec
    anchors: list[tuple[float, float]]  # (threshold, S)
    anchor_labels: list[str]
    params: dict[str, float]

    # -- construction -----------------------------------------------------
    @classmethod
    def fit(cls, ladder: Ladder, spec: CurveSpec, which: str = "estimate",
            fixed_params: dict[str, float] | None = None) -> "Curve":
        pts = [p for p in ladder.points if p.is_anchor]
        if which == "estimate":
            anchors = [(p.threshold, float(p.estimate)) for p in pts]  # type: ignore[arg-type]
        elif which == "lower":
            anchors = [(p.threshold, p.lower) for p in pts]
        elif which == "upper":
            anchors = [(p.threshold, p.upper) for p in pts]
        else:
            raise ValueError(which)
        labels = [p.label for p in pts]
        if fixed_params is not None:
            return cls(spec, anchors, labels, dict(fixed_params))
        return cls(spec, anchors, labels, cls._fit_params(anchors, spec, labels))

    @staticmethod
    def _fit_params(anchors: list[tuple[float, float]], spec: CurveSpec,
                    labels: list[str] | None = None) -> dict[str, float]:
        params: dict[str, float] = {}
        if spec.family == "normal":
            usable = [(t, s) for t, s in anchors if 0.01 < s < 0.99]
            if not usable and anchors:
                t, s = anchors[0]
                usable = [(t, min(max(s, 0.01), 0.99))]
            sd0 = spec.default_sd()
            # The spread is only fitted from quote-based anchors; bound midpoints
            # and tail anchors are too imprecise to identify it.
            good = {QUOTE_MID, INTERPOLATED, RECENT}
            labs = labels or [QUOTE_MID] * len(anchors)
            n_good = sum(1 for (t, s), lab in zip(anchors, labs) if lab in good and 0.01 < s < 0.99)
            if len(usable) >= 2 and n_good >= 2:
                zs = [_N.inv_cdf(1 - s) for _, s in usable]
                ts = [t for t, _ in usable]
                zm, tm = sum(zs) / len(zs), sum(ts) / len(ts)
                var = sum((z - zm) ** 2 for z in zs)
                sd = sum((z - zm) * (t - tm) for z, t in zip(zs, ts)) / var if var > 1e-12 else sd0
                sd = min(max(sd, 0.4 * sd0), 2.0 * sd0) if sd > 0 else sd0
                mu = tm - sd * zm
            elif usable:
                sd = sd0  # documented default spread; only the centre is fitted
                mu = sum(t - sd * _N.inv_cdf(1 - s) for t, s in usable) / len(usable)
            else:
                mu, sd = 0.0, sd0
            params.update(mu=mu, sd=sd)
        elif spec.family == "poisson":
            params["lam"] = _fit_poisson(anchors) if anchors else 1.0
        elif spec.family != "empirical":
            raise ValueError(spec.family)
        # Upper-tail scale from the last two anchors (log-linear), else from the family hazard.
        lo, hi = spec.upper_scale_bounds()
        scale = None
        if len(anchors) >= 2:
            (t1, s1), (t2, s2) = anchors[-2], anchors[-1]
            if s2 > 0 and s1 > s2 and t2 > t1:
                scale = (t2 - t1) / math.log(s1 / s2)
        if scale is None:
            scale = Curve._family_scale(anchors[-1][0] if anchors else 0.0, spec, params)
        params["upper_scale"] = min(max(scale, lo), hi)
        return params

    @staticmethod
    def _family_scale(t: float, spec: CurveSpec, params: dict[str, float]) -> float:
        if spec.family == "normal":
            z = (t - params["mu"]) / params["sd"]
            sf, pdf = 1 - _N.cdf(z), _N.pdf(z) / params["sd"]
            return sf / pdf if pdf > 1e-12 else spec.upper_scale_bounds()[1]
        if spec.family == "poisson":
            s_t, s_next = _poisson_sf(t, params["lam"]), _poisson_sf(t + 1, params["lam"])
        else:
            s_t, s_next = _emp_sf(t, spec.empirical_pmf), _emp_sf(t + 1, spec.empirical_pmf)
        if s_t <= 0 or s_next <= 0 or s_next >= s_t:
            return spec.upper_scale_bounds()[0]
        return 1.0 / math.log(s_t / s_next)

    # -- evaluation -------------------------------------------------------
    def _family_cdf(self, x: float) -> float:
        if self.spec.family == "normal":
            return _N.cdf((x - self.params["mu"]) / self.params["sd"])
        if self.spec.family == "poisson":
            return 1 - _poisson_sf(x, self.params["lam"])
        return 1 - _emp_sf(x, self.spec.empirical_pmf)

    def _coord(self, x: float) -> float:
        if self.spec.family == "empirical":
            return 1 - _emp_sf(x, self.spec.empirical_pmf)
        return x

    def survival(self, x: float) -> float:
        if not self.anchors:
            return 0.0
        t1, s1 = self.anchors[0]
        tn, sn = self.anchors[-1]
        if x < t1:
            f1 = self._family_cdf(t1)
            if f1 <= 1e-12:
                return s1
            v = 1 - (1 - s1) * self._family_cdf(x) / f1
            return min(1.0, max(s1, v))
        if x > tn:
            if sn <= 0:
                return 0.0
            if self.spec.family == "empirical":
                ft = _emp_sf(tn, self.spec.empirical_pmf)
                if ft > 1e-12:
                    return sn * _emp_sf(x, self.spec.empirical_pmf) / ft
            return sn * math.exp(-(x - tn) / self.params["upper_scale"])
        for (ta, sa), (tb, sb) in zip(self.anchors, self.anchors[1:]):
            if ta <= x <= tb:
                ua, ub, ux = self._coord(ta), self._coord(tb), self._coord(x)
                if ub - ua <= 1e-12:
                    return sa
                return sa + (sb - sa) * (ux - ua) / (ub - ua)
        return sn

    def region(self, x: float) -> str:
        if not self.anchors:
            return "unavailable"
        if x < self.anchors[0][0] or x > self.anchors[-1][0]:
            return "extrapolated"
        for i in range(len(self.anchors) - 1):
            if self.anchors[i][0] <= x <= self.anchors[i + 1][0]:
                labs = {self.anchor_labels[i], self.anchor_labels[i + 1]}
                if PRIOR in labs:
                    return "historical"
                return "quoted" if labs <= {QUOTE_MID} else "interpolated"
        lab = self.anchor_labels[0]
        return "quoted" if lab == QUOTE_MID else ("historical" if lab == PRIOR else "interpolated")

    def _grid(self) -> list[float]:
        top = self.spec.max_value()
        if self.spec.discrete:
            return [k - 0.5 for k in range(1, top + 1)]
        step = 0.1
        return [step * (i + 0.5) for i in range(int(top / step))]

    def expectation(self) -> dict[str, Any]:
        """Mean and where it came from (quoted / interpolated / extrapolated / historical)."""
        parts = {"quoted": 0.0, "interpolated": 0.0, "extrapolated": 0.0, "historical": 0.0}
        width = 1.0 if self.spec.discrete else 0.1
        total = 0.0
        for x in self._grid():
            s = self.survival(x) * width
            if s < 1e-9 and x > self.anchors[-1][0]:
                break
            total += s
            parts[self.region(x)] += s
        if self.spec.negative_mean:
            total -= self.spec.negative_mean
            parts["historical"] -= self.spec.negative_mean
        return {"mean": total, "parts": parts}

    def quantile(self, q: float) -> float:
        """Smallest grid outcome v with P(X > v) <= 1 - q."""
        if self.spec.discrete:
            for k in range(0, self.spec.max_value() + 1):
                if self.survival(k + 0.5) <= 1 - q:
                    return float(k)
            return float(self.spec.max_value())
        x = 0.0
        while x < self.spec.max_value():
            if self.survival(x) <= 1 - q:
                return x
            x += 0.1
        return float(self.spec.max_value())

    def pmf(self, tol: float = 1e-6) -> list[float]:
        """``P(X = k)`` for k = 0, 1, ... from the survival curve (discrete stats only).

        ``P(X = 0)`` holds all mass at or below zero (the historical negative
        mean is not represented). The list stops once the remaining upper-tail
        mass is below ``tol``; that remainder is added to the last entry.
        """
        if not self.spec.discrete or not self.anchors:
            return []
        top = self.spec.max_value()
        prev, out = 1.0, []
        for k in range(top + 1):
            s = self.survival(k + 0.5) if k < top else 0.0
            out.append(max(0.0, prev - s))
            prev = s
            if s < tol and k + 0.5 > self.anchors[-1][0]:
                out[-1] += s
                break
        return out

    def sample(self, n: int = 60) -> list[dict[str, Any]]:
        """Points for plotting: threshold x, P(reach x), region."""
        if not self.anchors:
            return []
        t1, tn = self.anchors[0][0], self.anchors[-1][0]
        span = max(tn - t1, 1.0)
        lo = max(0.5 if self.spec.discrete else 0.0, t1 - 0.6 * span)
        hi = tn + 0.6 * span
        if self.spec.discrete and hi - lo < 12:
            hi = lo + 12
        xs = sorted(set([lo + (hi - lo) * i / (n - 1) for i in range(n)] + [t for t, _ in self.anchors]))
        return [{"x": round(x, 3), "p": round(self.survival(x), 5), "region": self.region(x)} for x in xs]


def _emp_sf(x: float, pmf: Sequence[float] | None) -> float:
    if not pmf:
        return 0.0
    if x < 0:
        return 1.0
    k = int(math.floor(x))
    if k >= len(pmf) - 1:
        return 0.0
    return max(0.0, 1.0 - sum(pmf[: k + 1]))


@dataclass
class StatEstimate:
    """Mean of one stat from one ladder, with quote range and provenance."""

    mean: float
    low: float
    high: float
    parts: dict[str, float]
    quantiles: dict[str, float]
    ladder: Ladder
    curve: Curve
    flags: list[str]
    tail_sensitivity: float = 0.0

    def share(self, part: str) -> float:
        tot = sum(abs(v) for v in self.parts.values())
        return abs(self.parts.get(part, 0.0)) / tot if tot > 0 else 0.0

    def to_dict(self, include_curve: bool = True) -> dict[str, Any]:
        out: dict[str, Any] = {
            "mean": self.mean, "low": self.low, "high": self.high,
            "parts": {k: round(v, 4) for k, v in self.parts.items()},
            "quantiles": self.quantiles, "flags": self.flags,
            "tail_params": {k: round(v, 4) for k, v in self.curve.params.items()},
            "tail_sensitivity": round(self.tail_sensitivity, 4),
            "family": self.curve.spec.family,
        }
        if include_curve:
            out["ladder"] = self.ladder.to_dict()
            out["curve"] = self.curve.sample()
        return out


def estimate_stat(raw: Iterable[RawPoint], spec: CurveSpec, snapshot_time: datetime | None = None,
                  prior: Callable[[float], float] | None = None) -> StatEstimate | None:
    ladder = build_ladder(raw, snapshot_time, spec, prior)
    if not ladder.usable:
        return None
    curve = Curve.fit(ladder, spec)
    central = curve.expectation()
    lo_c = Curve.fit(ladder, spec, "lower", fixed_params=curve.params)
    hi_c = Curve.fit(ladder, spec, "upper", fixed_params=curve.params)
    low, high = lo_c.expectation()["mean"], hi_c.expectation()["mean"]
    flags = list(ladder.flags)
    material = float(estimation()["tails"]["material_share"])
    sens = tail_sensitivity(ladder, spec, curve, central["mean"])
    est = StatEstimate(central["mean"], min(low, high), max(low, high), central["parts"],
                       {"p10": curve.quantile(0.1), "p50": curve.quantile(0.5), "p90": curve.quantile(0.9)},
                       ladder, curve, flags, sens)
    if sens > material * max(abs(central["mean"]), 1.0):
        flags.append("tail_material")
    return est


def tail_sensitivity(ladder: Ladder, spec: CurveSpec, curve: Curve, mean: float) -> float:
    """Largest change in the mean when one tail parameter is halved/doubled.

    Upper-tail decay scale x0.5 and x2; lower-tail family spread (normal sd
    x0.6 / x1.6, Poisson rate x0.75 / x1.33). Empirical team-points tails come
    from score frequencies and are not perturbed.
    """
    alts: list[dict[str, float]] = []
    p = curve.params
    for f in (0.5, 2.0):
        alts.append({**p, "upper_scale": p["upper_scale"] * f})
    if spec.family == "normal":
        alts += [{**p, "sd": p["sd"] * f} for f in (0.6, 1.6)]
    elif spec.family == "poisson":
        alts += [{**p, "lam": p["lam"] * f} for f in (0.75, 1.33)]
    worst = 0.0
    for a in alts:
        m = Curve.fit(ladder, spec, fixed_params=a).expectation()["mean"]
        worst = max(worst, abs(m - mean))
    return worst


def survival_on_grid(curve: Curve, xs: Iterable[float]) -> list[float]:
    return [curve.survival(x) for x in xs]


SpecFactory = Callable[[str], CurveSpec]
