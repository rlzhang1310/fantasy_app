"""nflverse stat lines and league rules reproduce platform-official points.

The cases come from a real ESPN league (2026 weeks 1-12), where re-scoring every starter from nflverse under
the imported rules first disagreed with ESPN for most D/ST, ten kickers and two skill players.
"""

from fantasy.league.providers.espn import scoring_from_espn
from fantasy.league.scoring import to_preset
from fantasy.projections.historical import compute_priors
from fantasy.results.actuals import lines_from_nflverse, score_line

GAME = {"game_id": "2026_02_PIT_NE", "season": 2026, "week": 2, "away_team": "PIT", "home_team": "NE",
        "away_score": 3, "home_score": 31}


def team_row(team: str, opp: str, **kw: object) -> dict[str, str]:
    base = {"season": "2026", "week": "2", "season_type": "REG", "game_id": GAME["game_id"], "team": team,
            "opponent_team": opp, "passing_yards": "0", "sack_yards_lost": "0", "rushing_yards": "0"}
    return base | {k: str(v) for k, v in kw.items()}


def player_row(name: str, pos: str, **kw: object) -> dict[str, str]:
    base = {"season": "2026", "week": "2", "season_type": "REG", "game_id": GAME["game_id"], "team": "NE",
            "opponent_team": "PIT", "player_id": name, "player_display_name": name, "position": pos}
    return base | {k: str(v) for k, v in kw.items()}


def espn_rules():
    """ESPN's standard D/ST rules as ESPN serves them: ``points`` 0 with the value in the D/ST override."""
    items = [{"statId": 99, "points": 0, "pointsOverrides": {"16": 1.0}},
             {"statId": 95, "points": 0, "pointsOverrides": {"16": 2.0}},
             {"statId": 96, "points": 0, "pointsOverrides": {"16": 2.0}},
             {"statId": 93, "points": 6, "pointsOverrides": {"16": 6.0}},
             {"statId": 89, "points": 0, "pointsOverrides": {"16": 5.0}},
             {"statId": 90, "points": 0, "pointsOverrides": {"16": 4.0}},
             {"statId": 129, "points": 0, "pointsOverrides": {"16": 3.0}},
             {"statId": 130, "points": 0, "pointsOverrides": {"16": 2.0}},
             {"statId": 133, "points": 0, "pointsOverrides": {"16": -3.0}},
             {"statId": 80, "points": 3}, {"statId": 77, "points": 4}, {"statId": 198, "points": 5},
             {"statId": 85, "points": -1, "isReverseItem": True}, {"statId": 86, "points": 1},
             {"statId": 24, "points": 0.1}, {"statId": 42, "points": 0.1}, {"statId": 53, "points": 0.5},
             {"statId": 25, "points": 6}, {"statId": 43, "points": 6}, {"statId": 72, "points": -2}]
    ls = scoring_from_espn({"scoringSettings": {"scoringItems": items}})
    return ls, to_preset(ls, "espn", "test", "t").preset


def test_espn_dst_rules_come_from_the_dst_override():
    ls, preset = espn_rules()
    assert (ls.canonical["sack"], ls.canonical["int"], ls.canonical["fum_rec"]) == (1.0, 2.0, 2.0)
    assert [0, 0, 5.0] in ls.pa_brackets and [200, 299, 2.0] in ls.ya_brackets
    assert preset.dst["sack"] == 1.0 and preset.dst["interception"] == 2.0


def test_dst_line_uses_net_yards_and_fumble_return_tds():
    # Patriots, week 2: ESPN 20 = 4 sacks + INT 2 + FR 2 + fumble-return TD 6 + PA 3 (4) + 274 net yards (2).
    # nflverse stores sack yards as a negative number; the TD is only in fumble_recovery_tds.
    teams = [team_row("NE", "PIT", def_sacks=4, def_interceptions=1, fumble_recovery_opp=1, fumble_recovery_tds=1),
             team_row("PIT", "NE", passing_yards=187, sack_yards_lost=-43, rushing_yards=91)]
    _, preset = espn_rules()
    dst = next(ln for ln in lines_from_nflverse([], teams, [GAME]) if ln.subject_id == "DST_NE")
    assert dst.stats["yards_allowed"] == 187 - 43 + 91
    assert dst.stats["dst_td"] == 1
    assert score_line(dst.stats, "dst", "D/ST", preset) == 20.0


def test_blocked_kicks_are_misses_and_all_lost_fumbles_count():
    _, preset = espn_rules()
    rows = [player_row("Tyler Loop", "K", fg_made=1, fg_att=2, fg_blocked=1, fg_made_list="49", pat_made=2,
                       pat_att=2),
            # Rachaad White, week 9: the lost fumble was on a kickoff return, so only fumbles_lost_total has it.
            player_row("Rachaad White", "RB", rushing_yards=28, receptions=2, receiving_yards=41,
                       rushing_fumbles=1, fumbles_lost_total=1)]
    lines = {ln.subject_id: ln for ln in lines_from_nflverse(rows, [], [GAME])}
    assert lines["Tyler Loop"].stats["fg_missed"] == 1
    assert score_line(lines["Tyler Loop"].stats, "kicker", "K", preset) == 4 + 2 - 1  # ESPN: 5
    assert lines["Rachaad White"].stats["fumbles_lost"] == 1
    assert round(score_line(lines["Rachaad White"].stats, "player", "RB", preset), 2) == 5.9  # ESPN: 5.9


def test_priors_treat_sack_yards_as_lost_yards():
    rows = [team_row("NE", "PIT", passing_yards=200, sack_yards_lost=-20, rushing_yards=100, sacks_suffered=2,
                     def_tds=1, fumble_recovery_tds=1),
            team_row("PIT", "NE", passing_yards=250, sack_yards_lost=-10, rushing_yards=80, sacks_suffered=1)]
    for r in rows:
        r["week"] = "1"
    league = compute_priors([], rows, [], 2026, 2)["league"]
    assert league["yards_per_sack"] == 10.0
    assert league["net_yards_mean"] == ((200 - 20 + 100) + (250 - 10 + 80)) / 2
    assert league["dst_tds_pg"] == 1.0 and league["def_td_share"] == 1.0  # fumble returns are defensive TDs
