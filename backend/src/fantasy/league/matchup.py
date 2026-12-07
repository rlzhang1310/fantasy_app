"""Weekly head-to-head matchup: two team-total distributions and the margin.

For each simulation draw j (``simulate``):

    team_A[j] = sum over A's occupied starter slots of that starter's score in draw j
    team_B[j] = same for B
    margin[j] = round(team_A[j], p) - round(team_B[j], p)     (p = league scoring precision)

A starter's score in a draw depends on its state (``resolve_starter``):

  upcoming       a draw from the latest pregame distribution (published snapshot)
  in_progress    with a game clock and a live score (pace-based, results/live.py): the
                 points scored so far as a fixed amount plus a draw of the REMAINING
                 production only, f·μ + √f·(X − μ) with X from the frozen pregame
                 distribution and f the share of regulation left, so scored points
                 count exactly once. Without a clock or a live score: a draw from the
                 frozen full-game pregame distribution, live points not added (the
                 live projection is shown as unavailable)
  final          the actual score, identical in every draw (zero and negative included)
  final_pending  game over, official score missing: actual stays missing, the frozen
                 forecast stands in, and the matchup is marked incomplete
  bye / empty    0 in every draw
  unavailable    no forecast and no actual: a coverage gap; win probability withheld

Players are independent (no QB-receiver stacking): the first-version assumption,
stated in the UI. Draws are seeded from a hash of every input, so identical inputs
give identical probabilities, and results are cached on that same key.

A matchup has one or more *legs* (NFL weeks). A multi-week playoff matchup sums
both legs: earlier finished legs contribute their actual scores, later legs their
forecasts, and the result is final only when every leg is. Sides are neutral
(A and B); A is the user's team when the user plays in the matchup. A side whose
lineup for a leg is not published yet is "lineup pending" (a coverage gap).
"""

from __future__ import annotations

import hashlib
import json
import math
import random
import threading
from bisect import bisect_left
from collections import OrderedDict
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Callable

from ..projections.distribution import PointsGrid
from ..results.actuals import game_state, score_line
from ..results.live import GameClock, fraction_remaining, pace_projection
from ..results.outcomes import forecast_grid, valid_pregame
from .identity import team_code
from .model import SLOT_LABEL, slot_rank
from .scoring import TranslatedRules

DRAWS = 20000
NOTE_INDEPENDENCE = ("Players are simulated independently. Real outcomes are correlated (a QB and his receivers "
                     "score together; a D/ST suffers when its opponent's offense booms), so these ranges are "
                     "narrower than reality and stacked lineups are more volatile than shown.")


@dataclass
class StarterResult:
    slot: str
    name: str
    position: str
    nfl_team: str | None
    subject_id: str | None
    mapping: str
    state: str  # upcoming | in_progress | final | final_pending | bye | empty | unavailable
    contribution: str  # forecast | actual | zero | missing
    game_id: str | None = None
    kickoff_utc: str | None = None
    opponent: str | None = None
    forecast: dict[str, Any] | None = None  # mean, p10, p50, p90, basis
    live_points: float | None = None
    actual: float | None = None
    actual_source: str | None = None
    percentile: float | None = None
    gaps: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    leg: int | None = None  # NFL week, set for multi-week matchups (also separates their draws)
    # Projected final = pregame mean (upcoming), scored + expected remaining (in progress, pace-based),
    # or the actual (final). The frozen pregame value stays in ``forecast``.
    projected_final: float | None = None
    projection_basis: str = "pregame"  # pregame | pace | final | zero | unavailable | missing
    remaining: float | None = None  # expected points still to come (pace-based)
    fraction_remaining: float | None = None  # share of regulation left
    clock: dict[str, Any] | None = None  # the game's live clock as last fetched
    grid: PointsGrid | None = field(default=None, repr=False)

    def public(self) -> dict[str, Any]:
        d = {k: v for k, v in self.__dict__.items() if k != "grid"}
        d["slot_label"] = SLOT_LABEL.get(self.slot, self.slot)
        return d


@dataclass
class Context:
    """Everything outside the league needed to resolve starters for one NFL week."""

    now: datetime
    games: list[dict[str, Any]]
    pubs: dict[str, dict[str, Any]]  # game_id -> published pointer row (snapshot_id, snapshot_time)
    payload: Callable[[int], dict[str, Any]]
    actuals: dict[tuple[str, str], dict[str, Any]]
    clocks: dict[str, GameClock] = field(default_factory=dict)  # game_id -> live clock

    def __post_init__(self) -> None:
        self.by_team: dict[str, dict[str, Any]] = {}
        for g in self.games:
            self.by_team[g["away_team"]] = g
            self.by_team[g["home_team"]] = g
        self.subject_game: dict[str, str] = {}
        for gid, pub in self.pubs.items():
            for s in self.payload(pub["snapshot_id"])["subjects"]:
                self.subject_game.setdefault(s["subject_id"], gid)
        for (gid, sid) in self.actuals:
            self.subject_game.setdefault(sid, gid)
        self.games_with_stats = {gid for gid, _ in self.actuals}

    def snapshot_subject(self, game_id: str, subject_id: str, position: str, team: str | None) -> tuple[dict | None, dict | None]:
        pub = self.pubs.get(game_id)
        if pub is None:
            return None, None
        subjects = self.payload(pub["snapshot_id"])["subjects"]
        s = next((x for x in subjects if x["subject_id"] == subject_id), None)
        if s is None and position == "K":  # kicker forecast is team-based
            s = next((x for x in subjects if x["position"] == "K" and x["team"] == team), None)
        return pub, s


def _team_of(st: dict[str, Any], ctx: Context) -> str | None:
    """The starter's NFL team that week: the game the subject appears in, else the provider's team."""
    sid = st.get("subject_id") or ""
    gid = ctx.subject_game.get(sid)
    if gid:
        for s in (ctx.payload(ctx.pubs[gid]["snapshot_id"])["subjects"] if gid in ctx.pubs else []):
            if s["subject_id"] == sid:
                return s["team"]
        act = next((a for (g, x), a in ctx.actuals.items() if g == gid and x == sid), None)
        if act:
            return act["team"]
    if sid.startswith(("DST_", "K_")):
        return sid.split("_", 1)[1]
    return team_code(st.get("nfl_team"))


def resolve_starter(st: dict[str, Any], rules: TranslatedRules, ctx: Context) -> StarterResult:
    """State, contribution, forecast and actual for one occupied (or empty) starter slot."""
    r = StarterResult(st["slot"], st.get("name") or "", st.get("position") or "", st.get("nfl_team"),
                      st.get("subject_id"), st.get("mapping") or "", "upcoming", "forecast")
    if st.get("provider_player_id") is None:
        r.state, r.contribution, r.actual, r.name = "empty", "zero", 0.0, "Empty"
        r.projected_final, r.projection_basis = 0.0, "zero"
        return r
    sid = r.subject_id
    gid = ctx.subject_game.get(sid or "")
    team = _team_of(st, ctx)
    game = next((g for g in ctx.games if g["game_id"] == gid), None) if gid else None
    if game is None and team:
        game = ctx.by_team.get(team)
    if game is None and not ctx.games:
        # No NFL schedule loaded for this week yet: never guess a bye.
        r.contribution, r.projection_basis = "missing", "missing"
        r.gaps.append(f"{r.name}: no pregame forecast yet (no Kalshi markets for this week)")
        return r
    if game is None:
        if team and sid:
            r.state, r.contribution, r.actual = "bye", "zero", 0.0
            r.projected_final, r.projection_basis = 0.0, "zero"
            r.notes.append("no NFL game this week (bye)")
            return r
        r.state, r.contribution, r.projection_basis = "unavailable", "missing", "missing"
        r.gaps.append(f"{r.name}: {r.mapping or 'player not mapped to an NFL player'}")
        return r
    r.game_id, r.kickoff_utc = game["game_id"], game["kickoff_utc"]
    side_team = team if team in (game["home_team"], game["away_team"]) else None
    r.opponent = (game["home_team"] if side_team == game["away_team"] else game["away_team"]) if side_team else None
    state = game_state(game, ctx.now)
    clk = ctx.clocks.get(game["game_id"])
    if clk is not None and state != "upcoming":
        r.clock = clk.public()
        if clk.state == "post":
            state = "final"  # the live feed says final before the schedule's final score lands
        elif clk.state == "in" and state == "final" and game.get("home_score") is None:
            state = "in_progress"  # still playing past the time-based cutoff (long game, overtime)

    # Forecast: the published snapshot is the latest pregame before kickoff and frozen after it.
    pub, subj = ctx.snapshot_subject(game["game_id"], sid or "", r.position, side_team)
    if subj is not None and pub is not None and valid_pregame(pub.get("snapshot_time"), game["kickoff_utc"]):
        grid, sc = forecast_grid(pub["snapshot_id"], subj, rules.preset)
        r.grid = grid
        r.forecast = {"mean": grid.mean(), "p10": grid.quantile(0.1), "p50": grid.quantile(0.5),
                      "p90": grid.quantile(0.9), "complete": subj["complete"],
                      "basis": "latest pregame" if state == "upcoming" else "frozen pregame",
                      "snapshot_time": pub.get("snapshot_time")}
        if r.position == "K" and subj["subject_id"] != sid:
            r.notes.append(f"team kicker forecast ({subj['name']})")
        if not subj["complete"]:
            r.gaps.append(f"{r.name}: forecast incomplete (missing {', '.join(subj['missing_required'])} market)")
    else:
        r.notes.append("pregame forecast unavailable")

    # Actual: provider-reported points first (league scoring), else nflverse scored with league rules.
    prov = st.get("points")
    nfl = ctx.actuals.get((game["game_id"], sid or ""))
    if nfl is None and r.position == "K" and side_team:
        nfl = ctx.actuals.get((game["game_id"], f"K_{side_team}"))
    if state == "in_progress":
        r.state = "in_progress"
        r.live_points = None if prov is None else float(prov)
        frac = fraction_remaining(clk)
        if r.live_points is not None and frac is not None and r.grid is not None:
            r.fraction_remaining = frac
            r.remaining, r.projected_final = pace_projection(r.grid.mean(), r.live_points, frac)
            r.projection_basis = "pace"
        else:
            r.projection_basis = "unavailable"
            r.notes.append("live projection unavailable: " + (
                "no live score from the host" if r.live_points is None else
                "no pregame forecast" if r.grid is None else "no game clock"))
    elif state == "final":
        if prov is not None:
            r.actual, r.actual_source = float(prov), "provider"
        elif nfl is not None:
            r.actual, r.actual_source = score_line(nfl["stats"], nfl["kind"], nfl["position"], rules.preset), "nflverse"
        elif game["game_id"] in ctx.games_with_stats and sid:
            r.actual, r.actual_source = 0.0, "nflverse (no stats recorded)"
        r.state = "final" if r.actual is not None else "final_pending"
    else:
        r.state = "upcoming"

    if r.state == "final":
        r.contribution = "actual"
        r.projected_final, r.projection_basis = r.actual, "final"
        r.gaps = []  # a finished score needs no forecast
        if r.grid is not None:
            r.percentile = r.grid.finish_percentile(r.actual)  # type: ignore[arg-type]
    elif r.grid is None:
        r.contribution = "missing"
        why = "no Kalshi markets for this player yet" if sid else (r.mapping or "player not mapped to an NFL player")
        r.gaps.append(f"{r.name}: no pregame forecast ({why})")
    else:
        r.contribution = "forecast"
        if r.state != "in_progress":  # upcoming (and final_pending): the pregame forecast is the projection
            r.projected_final = r.grid.mean()
        for g in rules.material_gaps(r.position):
            r.gaps.append(f"{r.name}: {g['text']}")
    if r.state in ("bye", "empty"):
        r.projected_final, r.projection_basis = 0.0, "zero"
    elif r.contribution == "missing" and r.projection_basis != "unavailable":
        r.projection_basis = "missing"
    return r


# -- simulation -------------------------------------------------------------------------------

def _seed(key: str, *parts: Any) -> int:
    return int(hashlib.sha256(json.dumps([key, *parts]).encode()).hexdigest()[:16], 16)


def _draws(grid: PointsGrid, n: int, seed: int) -> list[float]:
    cdf = grid.cdf()
    top = len(cdf) - 1
    rng = random.Random(seed)
    off, step = grid.offset, 0.1
    return [(off + min(bisect_left(cdf, rng.random()), top)) * step for _ in range(n)]


def _quantile(sorted_vals: list[float], q: float) -> float:
    if not sorted_vals:
        return 0.0
    return sorted_vals[min(len(sorted_vals) - 1, max(0, math.ceil(q * len(sorted_vals)) - 1))]


def _hist(vals: list[float], align_zero: bool = False) -> dict[str, Any]:
    lo, hi = min(vals), max(vals)
    span = hi - lo
    width = 1.0 if span <= 60 else 2.0 if span <= 120 else 5.0
    counts: dict[int, int] = {}
    for v in vals:
        b = math.floor(v / width) if align_zero else math.floor(v / width + 0.5)
        counts[b] = counts.get(b, 0) + 1
    n = len(vals)
    lo_b, hi_b = min(counts), max(counts)
    bins = [{"x0": b * width if align_zero else (b - 0.5) * width,
             "x1": (b + 1) * width if align_zero else (b + 0.5) * width,
             "p": counts.get(b, 0) / n} for b in range(lo_b, hi_b + 1)]
    return {"width": width, "bins": bins}


def _summary(vals: list[float], exact_mean: float) -> dict[str, Any]:
    s = sorted(vals)
    return {"mean": exact_mean, "median": _quantile(s, 0.5), "p10": _quantile(s, 0.1), "p90": _quantile(s, 0.9),
            "p05": _quantile(s, 0.05), "p95": _quantile(s, 0.95), "collapsed": s[0] == s[-1],
            "histogram": _hist(vals)}


def team_samples(starters: list[StarterResult], key: str, team: str, n: int = DRAWS) -> tuple[list[float], float]:
    """Per-draw team totals and the exact expected total."""
    totals = [0.0] * n
    mean = 0.0
    for i, s in enumerate(starters):
        if s.contribution in ("actual", "zero"):
            v = s.actual or 0.0
            mean += v
            if v:
                totals = [t + v for t in totals]
        elif s.grid is not None:  # forecast (also stands in for final_pending)
            # Seeded by identity (not slot order) so a player's draws don't move when others change.
            parts = (s.subject_id or f"slot{i}", s.name) + ((s.leg,) if s.leg is not None else ())
            mu = s.grid.mean()
            if s.projection_basis == "pace" and s.fraction_remaining is not None and s.live_points is not None:
                # Scored points are fixed; only the remaining share of the game is drawn (results/live.py).
                f, scored = s.fraction_remaining, s.live_points
                mean += scored + f * mu
                if f > 0:
                    rf = math.sqrt(f)
                    d = _draws(s.grid, n, _seed(key, team, *parts))
                    totals = [t + scored + f * mu + rf * (x - mu) for t, x in zip(totals, d)]
                elif scored:
                    totals = [t + scored for t in totals]
                continue
            mean += mu
            d = _draws(s.grid, n, _seed(key, team, *parts))
            totals = [t + x for t, x in zip(totals, d)]
    return totals, mean


def simulate(mine: list[StarterResult], theirs: list[StarterResult] | None, precision: int, key: str,
             n: int = DRAWS) -> dict[str, Any]:
    a, mean_a = team_samples(mine, key, "A", n)
    a = [round(x, precision) for x in a]
    out: dict[str, Any] = {"draws": n, "team": _summary(a, mean_a)}
    if theirs is None:
        return out
    b, mean_b = team_samples(theirs, key, "B", n)
    b = [round(x, precision) for x in b]
    margin = [round(x - y, precision) for x, y in zip(a, b)]
    s = sorted(margin)
    win = sum(1 for m in margin if m > 0) / n
    tie = sum(1 for m in margin if m == 0) / n
    out.update(opponent=_summary(b, mean_b), margin={
        "mean": mean_a - mean_b, "median": _quantile(s, 0.5), "p10": _quantile(s, 0.1), "p90": _quantile(s, 0.9),
        "p05": _quantile(s, 0.05), "p95": _quantile(s, 0.95), "win": win, "tie": tie, "loss": 1 - win - tie,
        "collapsed": s[0] == s[-1], "histogram": _hist(margin, align_zero=True)})
    return out


# -- whole matchup ----------------------------------------------------------------------------

_cache: OrderedDict[str, dict[str, Any]] = OrderedDict()
_lock = threading.Lock()


@dataclass
class Leg:
    """One NFL week of a matchup: the week's context and each side's stored lineup (None = not published)."""

    week: int
    ctx: Context
    a: dict[str, Any] | None
    b: dict[str, Any] | None


def coverage(starters: list[StarterResult]) -> dict[str, int]:
    """'7 of 9 starters projected': starters who play this week (not empty, not on bye) with a forecast or
    a final score."""
    occupied = [s for s in starters if s.state not in ("empty", "bye")]
    return {"projected": sum(1 for s in occupied if s.contribution != "missing"), "starters": len(occupied)}


def _expected(starters: list[StarterResult]) -> float:
    """Projected final team total: actuals for finished starters, scored + expected remaining for pace-based
    live starters, pregame means otherwise (the same expectation the simulation draws around)."""
    total = 0.0
    for s in starters:
        if s.contribution in ("actual", "zero"):
            total += s.actual or 0.0
        elif s.projection_basis == "pace" and s.projected_final is not None:
            total += s.projected_final
        elif s.grid is not None:
            total += s.grid.mean()
    return total


def _leg_block(lu: dict[str, Any] | None, starters: list[StarterResult] | None, week: int) -> dict[str, Any]:
    if lu is None or starters is None:
        return {"week": week, "lineup": False, "points": 0.0, "official": None, "adjustment": None,
                "all_final": False, "started": False, "starters_remaining": 0, "expected": None,
                "coverage": {"projected": 0, "starters": 0}}
    pending = [s for s in starters if s.state not in ("final", "empty", "bye")]
    current = sum((s.actual or 0.0) if s.state == "final" else (s.live_points or 0.0) for s in starters)
    finals = sum(s.actual or 0.0 for s in starters if s.state == "final")
    official = lu.get("official_points")
    # Hosts report a team total of 0 until they tally the week (ESPN's totalPoints stays 0 until the scoring
    # period closes, even after every starter's game is over). A zero total over nonzero finals is "not tallied
    # yet", not a host adjustment, so the starters' own points stand.
    if official is not None and official == 0 and abs(finals) > 0.005:
        official = None
    all_final = not pending
    adjustment = official - finals if all_final and official is not None and abs(official - finals) > 0.005 else None
    cov = coverage(starters)
    return {"week": week, "lineup": True, "points": official if official is not None and all_final else current,
            "official": official, "adjustment": adjustment, "all_final": all_final,
            "started": any(s.state in ("in_progress", "final", "final_pending") for s in starters),
            "starters_remaining": len(pending), "coverage": cov,
            "expected": _expected(starters) if cov["projected"] == cov["starters"] else None}


def _side(team: dict[str, Any], legs: list[tuple[int, dict | None, list[StarterResult] | None]],
          sel_week: int) -> dict[str, Any]:
    blocks = [_leg_block(lu, rs, w) for w, lu, rs in legs]
    sel = next((i for i, (w, _, _) in enumerate(legs) if w == sel_week), 0)
    sel_rs = legs[sel][2] or []
    adj = [b["adjustment"] for b in blocks if b["adjustment"] is not None]
    expected = [b["expected"] for b in blocks]
    return {"team_id": team["team_id"], "name": team.get("name"), "owner_name": team.get("owner_name"),
            "current_points": sum(b["points"] for b in blocks),
            "provider_total": blocks[sel]["official"], "adjustment": sum(adj) if adj else None,
            "all_final": all(b["all_final"] for b in blocks),
            "started": any(b["started"] for b in blocks),
            "starters_remaining": sum(b["starters_remaining"] for b in blocks),
            "expected_points": None if any(e is None for e in expected) else sum(expected),  # type: ignore[misc]
            # In-progress starters without a live projection (no clock or score): drawn from the full pregame forecast.
            "live_using_pregame": [s.name for _, _, rs in legs for s in (rs or [])
                                   if s.state == "in_progress" and s.projection_basis != "pace"],
            "live_pace": [s.name for _, _, rs in legs for s in (rs or []) if s.projection_basis == "pace"],
            "lineup_pending": legs[sel][1] is None, "coverage": blocks[sel]["coverage"],
            "legs": blocks, "starters": [s.public() for s in sorted(sel_rs, key=lambda s: slot_rank(s.slot))]}


def _resolve(legs: list[Leg], side: str, rules: TranslatedRules,
             multi: bool) -> list[tuple[int, dict | None, list[StarterResult] | None]]:
    out = []
    for leg in legs:
        lu = leg.a if side == "a" else leg.b
        rs = None
        if lu is not None:
            rs = [resolve_starter(s, rules, leg.ctx) for s in lu["starters"]]
            if multi:
                for r in rs:
                    r.leg = leg.week
        out.append((leg.week, lu, rs))
    return out


def summarize_pairing(rules: TranslatedRules, sel_week: int, legs: list[Leg], a_team: dict[str, Any] | None,
                      b_team: dict[str, Any] | None) -> dict[str, Any]:
    """Scoreboard row: scores, exact expected totals and coverage per side; no simulation."""
    multi = len(legs) > 1
    sides = [(_side(t, _resolve(legs, k, rules, multi), sel_week) if t else None) for k, t in (("a", a_team),
                                                                                               ("b", b_team))]
    return {"a": sides[0], "b": sides[1]}


def _key(*parts: Any) -> str:
    return hashlib.sha256(json.dumps(parts, sort_keys=True, default=str).encode()).hexdigest()[:24]


def build_pairing(league: dict[str, Any], rules: TranslatedRules, sel_week: int, legs: list[Leg],
                  a_team: dict[str, Any], b_team: dict[str, Any] | None, versions: dict[str, Any]) -> dict[str, Any]:
    """Full matchup for one pairing: both sides over every leg, simulated together."""
    multi = len(legs) > 1
    ra = _resolve(legs, "a", rules, multi)
    rb = _resolve(legs, "b", rules, multi) if b_team else None
    flat_a = [s for _, _, rs in ra for s in rs or []]
    flat_b = [s for _, _, rs in rb or [] for s in rs or []]
    key = _key(league["league_key"], sel_week, rules.preset.rules_fingerprint(),
               sorted((g["rule"], tuple(g["positions"]), g["impact"]) for g in rules.gaps), rules.preset.precision,
               a_team["team_id"], b_team and b_team["team_id"],
               [[leg.week, leg.a and leg.a["content_sha"], leg.b and leg.b["content_sha"]] for leg in legs], versions,
               [[s.state, s.actual, s.leg, s.forecast and round(s.forecast["mean"], 6), s.live_points,
                 s.fraction_remaining] for s in flat_a + flat_b])
    with _lock:
        if key in _cache:
            _cache.move_to_end(key)
            return _cache[key]
    side_a = _side(a_team, ra, sel_week)
    side_b = _side(b_team, rb, sel_week) if b_team and rb is not None else None
    gaps = [g for s in flat_a + flat_b for g in s.gaps]
    for team, res in ((a_team, ra), (b_team, rb)):
        for w, lu, _ in res or []:
            if lu is None:
                gaps.append(f"{team['name'] if team else 'Team'}: week {w} lineup pending")
    has_a, has_b = any(lu is not None for _, lu, _ in ra), bool(rb) and any(lu is not None for _, lu, _ in rb or [])
    precision = rules.preset.precision
    if has_a and has_b:
        sim = simulate(flat_a, flat_b, precision, key)
    elif has_a:
        sim = simulate(flat_a, None, precision, key)
    elif has_b:
        sim = {"draws": DRAWS, "opponent": simulate(flat_b, None, precision, key)["team"]}
    else:
        sim = {"draws": DRAWS}
    pending_scores = [s.name for s in flat_a + flat_b if s.state == "final_pending"]
    complete = side_a["all_final"] and (side_b is None or side_b["all_final"])
    result = None
    if complete and side_b is not None:
        a_pts, b_pts = round(side_a["current_points"], precision), round(side_b["current_points"], precision)
        margin = round(a_pts - b_pts, precision)
        result = {"mine": a_pts, "theirs": b_pts, "margin": margin,
                  "outcome": "Win" if margin > 0 else "Loss" if margin < 0 else "Tie",
                  "winner": a_team["team_id"] if margin > 0 else b_team["team_id"] if margin < 0 else None}
        if sim.get("margin"):  # collapse to the official totals (adjustments included)
            sim["team"].update(mean=a_pts, median=a_pts, p10=a_pts, p90=a_pts, collapsed=True)
            sim["opponent"].update(mean=b_pts, median=b_pts, p10=b_pts, p90=b_pts, collapsed=True)
            w = 1.0 if margin > 0 else 0.0
            t = 1.0 if margin == 0 else 0.0
            sim["margin"].update(mean=margin, median=margin, p10=margin, p90=margin, win=w, tie=t, loss=1 - w - t,
                                 collapsed=True, histogram={"width": 1.0, "bins": [{"x0": margin, "x1": margin + 1,
                                                                                     "p": 1.0}]})
    withheld = bool(gaps)
    out = {
        "key": key, "week": sel_week, "legs": [leg.week for leg in legs],
        "leg_index": next((i for i, leg in enumerate(legs) if leg.week == sel_week), 0),
        "simulation": sim, "mine": side_a, "opponent": side_b,
        "coverage_gaps": gaps, "probability_withheld": withheld, "incomplete": bool(pending_scores),
        "awaiting_scores": pending_scores, "complete": complete, "result": result,
        "scoring_notes": rules.notes, "precision": precision,
        "tiebreak": league.get("tiebreak"), "assumption": NOTE_INDEPENDENCE,
        "starters_remaining": side_a["starters_remaining"] + (side_b["starters_remaining"] if side_b else 0),
        # Any starter projected from live progress: projections and the win probability are pace-based estimates.
        "live_estimate": any(s.projection_basis == "pace" for s in flat_a + flat_b),
    }
    if withheld and sim.get("margin"):
        for k in ("win", "tie", "loss"):
            sim["margin"][k] = None
    with _lock:
        _cache[key] = out
        while len(_cache) > 256:
            _cache.popitem(last=False)
    return out


def build_matchup(league: dict[str, Any], rules: TranslatedRules, week: int, mine: dict[str, Any],
                  theirs: dict[str, Any] | None, teams: dict[str, dict[str, Any]], ctx: Context,
                  versions: dict[str, Any]) -> dict[str, Any]:
    """Single-week matchup between two stored lineups (kept for callers that have lineups in hand)."""
    team = lambda lu: teams.get(lu["team_id"], {"team_id": lu["team_id"]})  # noqa: E731
    return build_pairing(league, rules, week, [Leg(week, ctx, mine, theirs)], team(mine),
                         team(theirs) if theirs else None, versions)
