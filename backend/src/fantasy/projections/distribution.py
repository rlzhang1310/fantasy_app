"""Naive fantasy-points distribution: independent components, convolved.

Each scored component becomes a distribution of *fantasy points*:

* market ladders: the stored stat PMF (``detail.stat_pmf``) x points per unit,
  plus any threshold yardage bonus earned at that value (league scoring);
  made FGs use the average points per make from the distance mix;
* points / yards allowed: bracket points with their probabilities;
* historical or derived counts without a ladder: Poisson with the component mean;
* historical yardage without a ladder: a point mass at the mean.

Each component distribution is shifted so its mean equals the component's
expected points exactly (this absorbs the historical negative mean and any
tail truncation), so the distribution's mean always equals the headline total.

The components are then treated as INDEPENDENT and convolved on a 0.1-point
grid. Correlation is ignored on purpose (receptions and receiving yards, TDs
and yards, sacks and points allowed all move together in reality), so the
spread is understated for most players. Missing components are left out, as
in the total.

``points_grid`` is the reusable distribution: the matchup simulator samples
from it and finish percentiles are read from it.
"""

from __future__ import annotations

import math
from bisect import bisect_left
from dataclasses import dataclass
from typing import Any

from ..config import ScoringPreset
from .scoring import bonus_points

STEP = 0.1
_EPS = 1e-10
YARDAGE = {"pass_yds", "rush_yds", "rec_yds"}
QUANTILES = {"p05": 0.05, "p10": 0.10, "p25": 0.25, "p50": 0.50, "p75": 0.75, "p90": 0.90, "p95": 0.95}
NOTE = ("Naive: component distributions are treated as independent and summed. Correlation between "
        "components is ignored, so the true spread is usually wider.")


@dataclass(frozen=True)
class PointsGrid:
    """P(points = (offset + i) * STEP) = pmf[i]."""

    pmf: tuple[float, ...]
    offset: int

    def values(self) -> list[float]:
        return [(self.offset + i) * STEP for i in range(len(self.pmf))]

    def mean(self) -> float:
        return sum(x * p for x, p in zip(self.values(), self.pmf))

    def cdf(self) -> list[float]:
        out, c = [], 0.0
        for p in self.pmf:
            c += p
            out.append(c)
        return out

    def quantile(self, q: float) -> float:
        cdf = self.cdf()
        i = bisect_left(cdf, q - 1e-12)
        return (self.offset + min(i, len(cdf) - 1)) * STEP

    def finish_percentile(self, actual: float) -> float:
        """100 x [P(forecast < actual) + 0.5 x P(forecast = actual)] on the 0.1-point grid."""
        k = round(actual / STEP) - self.offset  # grid cell holding the actual score
        below = sum(self.pmf[: max(0, min(k, len(self.pmf)))])
        at = self.pmf[k] if 0 <= k < len(self.pmf) else 0.0
        return 100.0 * (below + 0.5 * at)


def _poisson_pmf(lam: float, tol: float = 1e-8) -> list[float]:
    lam = max(lam, 0.0)
    if lam == 0:
        return [1.0]
    out, term, cum = [], math.exp(-lam), 0.0
    k = 0
    while True:
        out.append(term)
        cum += term
        if 1 - cum < tol or k > 200:
            out[-1] += max(0.0, 1 - cum)
            return out
        k += 1
        term *= lam / k


def component_values(entry: dict[str, Any], comp: dict[str, Any], preset: ScoringPreset) -> list[tuple[float, float]]:
    """(fantasy points, probability) outcomes for one scored contribution."""
    key = entry["key"]
    detail = comp.get("detail") or {}
    if key == "points_allowed":
        brackets = preset.dst["points_allowed"]
        pmf = detail["pmf"][preset.dst["points_allowed_definition"]]["estimate"]
        out = []
        for k, p in enumerate(pmf):
            pts = next((float(b[2]) for b in brackets if b[0] <= k <= b[1]), 0.0)
            out.append((pts, p))
        return out
    if key == "yards_allowed":
        return [(float(b["points"]), b["probability"]) for b in entry.get("brackets") or []] or [(0.0, 1.0)]
    w = entry.get("weight")
    if w is None:
        return [(entry["points"], 1.0)]
    bonuses = entry.get("bonuses") or []
    pmf = detail.get("stat_pmf")
    if pmf:
        return [(k * w + (bonus_points(k, bonuses) if bonuses else 0.0), p) for k, p in enumerate(pmf)]
    mean = comp.get("mean") or 0.0
    if key in YARDAGE:
        return [(entry["points"], 1.0)]
    return [(k * w, p) for k, p in enumerate(_poisson_pmf(mean))]


def _to_grid(values: list[tuple[float, float]], target_mean: float) -> tuple[list[float], int]:
    """Discretise onto the STEP grid (linear split keeps the mean), shifted to ``target_mean``."""
    total = sum(p for _, p in values)
    if total <= 0:
        values, total = [(target_mean, 1.0)], 1.0
    mean = sum(v * p for v, p in values) / total
    shift = target_mean - mean
    cells: dict[int, float] = {}
    for v, p in values:
        if p <= 0:
            continue
        x = (v + shift) / STEP
        i = math.floor(x + 1e-9)
        f = max(0.0, x - i)
        cells[i] = cells.get(i, 0.0) + p / total * (1 - f)
        if f > 1e-9:
            cells[i + 1] = cells.get(i + 1, 0.0) + p / total * f
    lo, hi = min(cells), max(cells)
    return [cells.get(i, 0.0) for i in range(lo, hi + 1)], lo


def _trim(a: list[float], off: int) -> tuple[list[float], int]:
    i, j = 0, len(a)
    while i < j - 1 and a[i] < _EPS:
        i += 1
    while j > i + 1 and a[j - 1] < _EPS:
        j -= 1
    return a[i:j], off + i


def _convolve(a: list[float], a0: int, b: list[float], b0: int) -> tuple[list[float], int]:
    if len(b) > len(a):
        a, a0, b, b0 = b, b0, a, a0
    out = [0.0] * (len(a) + len(b) - 1)
    for j, y in enumerate(b):  # b is the shorter (often sparse) side
        if y <= _EPS:
            continue
        for i, x in enumerate(a):
            out[i + j] += x * y
    return _trim(out, a0 + b0)


def points_grid(subject: dict[str, Any], scoring: dict[str, Any], preset: ScoringPreset) -> tuple[PointsGrid, list[str]]:
    """Distribution of total fantasy points (independence assumption) and the components used."""
    pmf, off = [1.0], 0
    used: list[str] = []
    for entry in scoring["contributions"]:
        if entry["status"] == "unavailable" or entry.get("points") is None:
            continue
        comp = subject["components"][entry["key"]]
        grid, lo = _to_grid(component_values(entry, comp, preset), entry["points"])
        pmf, off = _convolve(pmf, off, grid, lo)
        used.append(entry["key"])
    total = sum(pmf) or 1.0
    return PointsGrid(tuple(p / total for p in pmf), off), used


def histogram(grid: PointsGrid, width: float = 1.0) -> list[dict[str, float]]:
    """Buckets of ``width`` points centred on multiples of ``width``."""
    hist: dict[int, float] = {}
    for x, p in zip(grid.values(), grid.pmf):
        b = math.floor(x / width + 0.5)
        hist[b] = hist.get(b, 0.0) + p
    return [{"x": round(b * width, 4), "p": round(hist.get(b, 0.0), 6)} for b in range(min(hist), max(hist) + 1)]


def summarize(grid: PointsGrid) -> dict[str, Any]:
    xs = grid.values()
    mean = grid.mean()
    sd = math.sqrt(max(0.0, sum((x - mean) ** 2 * p for x, p in zip(xs, grid.pmf))))
    return {
        "mean": mean, "sd": sd,
        "quantiles": {k: round(grid.quantile(q), 4) for k, q in QUANTILES.items()},
        "prob_below_zero": sum(p for x, p in zip(xs, grid.pmf) if x < -1e-9),
        "histogram": histogram(grid),
    }


def points_distribution(subject: dict[str, Any], scoring: dict[str, Any], preset: ScoringPreset) -> dict[str, Any]:
    """Distribution of total fantasy points under the independence assumption."""
    grid, used = points_grid(subject, scoring, preset)
    return {"method": "independent_convolution", **summarize(grid), "components": used,
            "complete": scoring["complete"], "note": NOTE}
