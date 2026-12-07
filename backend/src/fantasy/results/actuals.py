"""Actual player-game results, kept apart from the frozen pregame forecasts.

Stat lines come from the nflverse weekly player and team stats (published
after games finish; see docs/data-sources.md) and are scored with the same
scoring rules as the forecasts, so the general views compare like with like.

Two records exist for each player-game and never touch each other:

* the frozen pregame snapshot (``snapshots``/``published``), and
* the latest actual stat line (``actuals``), revised idempotently when nflverse
  publishes a stat correction (``actual_revisions`` keeps the history).

Game state, used everywhere a result is shown:

  upcoming       kickoff in the future
  in_progress    kicked off, not final
  final          final score present in the schedule, or kickoff + FINAL_AFTER
                 hours have passed (nflverse schedule updates lag the game)
  final_pending  final, but the subject's official stat line is not available yet
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta
from typing import Any, Iterable

from ..config import ScoringPreset
from ..projections.scoring import DST_WEIGHT, OFFENSE_WEIGHT, _bracket_points, _weight, bonus_points
from ..sources import teams as T
from ..sources.nflverse import fumbles_lost, net_offense_yards, to_float

FINAL_AFTER = timedelta(hours=5)
OFFENSE_POS = {"QB": "QB", "RB": "RB", "FB": "RB", "WR": "WR", "TE": "TE"}


@dataclass
class ActualLine:
    game_id: str
    subject_id: str
    season: int
    week: int
    team: str
    opponent: str
    position: str
    kind: str  # player | kicker | dst
    name: str
    stats: dict[str, Any]
    source: str = "nflverse"
    extra: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def game_state(game: dict[str, Any], now: datetime) -> str:
    ko = datetime.fromisoformat(game["kickoff_utc"])
    if now < ko:
        return "upcoming"
    if game.get("home_score") is not None or now >= ko + FINAL_AFTER:
        return "final"
    return "in_progress"


def _team(code: str) -> str:
    return T.team_id(code) or code


def _offense_stats(r: dict[str, str]) -> dict[str, float]:
    f = lambda k: to_float(r.get(k))  # noqa: E731
    return {
        "pass_yds": f("passing_yards"), "pass_td": f("passing_tds"), "pass_int": f("passing_interceptions"),
        "rush_yds": f("rushing_yards"), "rec": f("receptions"), "rec_yds": f("receiving_yards"),
        "td": f("rushing_tds") + f("receiving_tds") + f("special_teams_tds") + f("fumble_recovery_tds"),
        "two_pt": f("passing_2pt_conversions") + f("rushing_2pt_conversions") + f("receiving_2pt_conversions"),
        "fumbles_lost": fumbles_lost(r),
        # Detail kept for display and for league rules that split these.
        "rush_td": f("rushing_tds"), "rec_td": f("receiving_tds"),
        "ret_td": f("special_teams_tds") + f("fumble_recovery_tds"),
        "pass_cmp": f("completions"), "pass_att": f("attempts"), "rush_att": f("carries"), "rec_tgt": f("targets"),
    }


def _kicker_stats(r: dict[str, str]) -> dict[str, Any]:
    dists = [int(float(x)) for x in (r.get("fg_made_list") or "").split(";") if x.strip() not in ("", "NA")]
    return {"fg_made": len(dists) or to_float(r.get("fg_made")), "fg_made_distances": dists,
            # nflverse counts blocked kicks apart from misses (att = made + missed + blocked); every supported
            # platform scores a blocked kick as a miss.
            "fg_missed": to_float(r.get("fg_missed")) + to_float(r.get("fg_blocked")),
            "pat_made": to_float(r.get("pat_made")),
            "pat_missed": to_float(r.get("pat_missed")) + to_float(r.get("pat_blocked"))}


def lines_from_nflverse(player_rows: Iterable[dict[str, str]], team_rows: Iterable[dict[str, str]],
                        games: list[dict[str, Any]]) -> list[ActualLine]:
    """Stat lines for every fantasy-relevant player, kicker and D/ST in finished games."""
    by_game = {g["game_id"]: g for g in games}
    out: list[ActualLine] = []
    kickers: dict[tuple[str, str], ActualLine] = {}
    for r in player_rows:
        gid = r.get("game_id") or ""
        g = by_game.get(gid)
        if g is None or r.get("season_type", "REG") not in ("REG", "POST"):
            continue
        pos = r.get("position") or ""
        team, opp = _team(r.get("team") or ""), _team(r.get("opponent_team") or "")
        name = r.get("player_display_name") or r.get("player_name") or r["player_id"]
        if pos in OFFENSE_POS:
            out.append(ActualLine(gid, r["player_id"], g["season"], g["week"], team, opp, OFFENSE_POS[pos], "player",
                                  name, _offense_stats(r)))
        elif pos == "K":
            line = ActualLine(gid, r["player_id"], g["season"], g["week"], team, opp, "K", "kicker", name,
                              _kicker_stats(r))
            out.append(line)
            prev = kickers.get((gid, team))
            kicks = lambda x: x.stats["fg_made"] + x.stats["fg_missed"] + x.stats["pat_made"] + x.stats["pat_missed"]  # noqa: E731
            if prev is None or kicks(line) > kicks(prev):
                kickers[(gid, team)] = line
    # Team kicker alias (K_<TEAM>) for snapshots whose kicker could not be named.
    for (gid, team), line in kickers.items():
        out.append(ActualLine(gid, f"K_{team}", line.season, line.week, team, line.opponent, "K", "kicker",
                              line.name, dict(line.stats), extra={"kicker_id": line.subject_id}))
    tr: dict[tuple[str, str], dict[str, str]] = {}
    for r in team_rows:
        if r.get("game_id") in by_game:
            tr[(r["game_id"], _team(r["team"]))] = r
    for (gid, team), r in tr.items():
        g = by_game[gid]
        opp = g["home_team"] if team == g["away_team"] else g["away_team"]
        o = tr.get((gid, opp))
        opp_score = g["home_score"] if opp == g["home_team"] else g["away_score"]
        if o is None or opp_score is None:
            continue  # need the opponent's line and the final score for points/yards allowed
        f = lambda k, row=r: to_float(row.get(k))  # noqa: E731
        stats = {
            "sacks": f("def_sacks"), "def_int": f("def_interceptions"), "fumble_recoveries": f("fumble_recovery_opp"),
            "forced_fumbles": f("def_fumbles_forced"),
            # Fumble-return TDs are a separate nflverse column, not part of def_tds.
            "dst_td": f("def_tds") + f("special_teams_tds") + f("fumble_recovery_tds"),
            "safeties": f("def_safeties"),
            "blocked_kicks": f("def_fg_blocks") + f("def_punt_blocks") + f("def_pat_blocks"),
            "points_allowed_scoreboard": float(opp_score),
            # Opponent defensive TDs are not charged on any supported preset (the try still is).
            "points_allowed_chargeable": max(0.0, float(opp_score) - 6 * (to_float(o.get("def_tds"))
                                                                          + to_float(o.get("fumble_recovery_tds")))),
            "yards_allowed": net_offense_yards(o),
        }
        tm = T.BY_ID.get(team)
        out.append(ActualLine(gid, f"DST_{team}", g["season"], g["week"], team, opp, "D/ST", "dst",
                              f"{tm.full_name} D/ST" if tm else f"{team} D/ST", stats))
    return out


def score_line(stats: dict[str, Any], kind: str, position: str, preset: ScoringPreset) -> float:
    """Fantasy points for an actual stat line under a scoring preset (same rules as the forecast)."""
    total = 0.0
    if kind == "player":
        for key in list(OFFENSE_WEIGHT) + ["rec"]:
            w = _weight(key, preset, position)
            total += (w or 0.0) * float(stats.get(key, 0.0))
        for key, bonuses in preset.yard_bonuses.items():
            total += bonus_points(float(stats.get(key, 0.0)), bonuses)
        return total
    if kind == "kicker":
        for d in stats.get("fg_made_distances") or []:
            total += _bracket_points(preset.kicking["fg_made"], d, d)
        if not stats.get("fg_made_distances") and stats.get("fg_made"):
            total += float(stats["fg_made"]) * 3.0  # distances unknown: base value
        total += float(preset.kicking["fg_missed"]) * float(stats.get("fg_missed", 0))
        total += float(preset.kicking["pat_made"]) * float(stats.get("pat_made", 0))
        total += float(preset.kicking["pat_missed"]) * float(stats.get("pat_missed", 0))
        return total
    for key, wkey in DST_WEIGHT.items():
        total += float(preset.dst[wkey]) * float(stats.get(key, 0.0))
    pa_key = ("points_allowed_scoreboard" if preset.dst["points_allowed_definition"] == "scoreboard"
              else "points_allowed_chargeable")
    pa = float(stats.get(pa_key, 0.0))
    total += next((float(b[2]) for b in preset.dst["points_allowed"] if b[0] <= pa <= b[1]), 0.0)
    ya = float(stats.get("yards_allowed", 0.0))
    total += next((float(b[2]) for b in preset.dst.get("yards_allowed") or [] if b[0] <= ya <= b[1]), 0.0)
    return total
