"""Forecast-vs-actual outcome for one subject under one set of scoring rules.

Shared by the general views (Games, Teams, Rankings), the detail panel and the
matchup simulator, so every screen reads the same frozen pregame distribution
(``projections.distribution.points_grid``) and the same actual score.

A finish percentile is produced only when the forecast is a valid pregame
snapshot (``snapshot_time`` before kickoff) and the game is final with an
official stat line. Post-kickoff data never manufactures a pregame percentile.
"""

from __future__ import annotations

import threading
from collections import OrderedDict
from datetime import datetime
from typing import Any

from ..config import ScoringPreset
from ..projections.distribution import PointsGrid, points_grid
from ..projections.scoring import score_subject
from .actuals import score_line

_lock = threading.Lock()
_grids: OrderedDict[tuple, tuple[PointsGrid, dict[str, Any]]] = OrderedDict()
_MAX = 1500


def forecast_grid(snapshot_id: int, subject: dict[str, Any], preset: ScoringPreset) -> tuple[PointsGrid, dict[str, Any]]:
    """(points grid, scoring) for a subject in a published snapshot; cached by snapshot, subject and rules."""
    key = (snapshot_id, subject["subject_id"], preset.rules_fingerprint())
    with _lock:
        hit = _grids.get(key)
        if hit is not None:
            _grids.move_to_end(key)
            return hit
    sc = score_subject(subject, preset)
    grid, _ = points_grid(subject, sc, preset)
    with _lock:
        _grids[key] = (grid, sc)
        while len(_grids) > _MAX:
            _grids.popitem(last=False)
    return grid, sc


def valid_pregame(snapshot_time: str | None, kickoff_utc: str) -> bool:
    return bool(snapshot_time) and datetime.fromisoformat(snapshot_time) < datetime.fromisoformat(kickoff_utc)  # type: ignore[arg-type]


def actual_points(actual: dict[str, Any] | None, preset: ScoringPreset) -> float | None:
    if actual is None:
        return None
    return score_line(actual["stats"], actual["kind"], actual["position"], preset)


def result_status(state: str, has_actual: bool) -> str:
    """upcoming | in_progress | final | final_pending (score not published yet)."""
    if state == "final":
        return "final" if has_actual else "final_pending"
    return state


def outcome(grid: PointsGrid | None, status: str, actual: float | None) -> dict[str, Any]:
    out: dict[str, Any] = {"result_status": status, "actual": actual, "percentile": None, "outcome": None}
    if grid is not None:
        out["outcome"] = {"p10": round(grid.quantile(0.10), 4), "p50": round(grid.quantile(0.50), 4),
                          "p90": round(grid.quantile(0.90), 4)}
        if status == "final" and actual is not None:
            out["percentile"] = grid.finish_percentile(actual)
    return out
