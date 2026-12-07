"""Generate sleeper.json: a reproducible Thursday-through-Monday matchup fixture.

The league is synthetic (anonymous users/teams) but every response has the exact
shape of the public Sleeper API (recorded from api.sleeper.app on 2026-12-05),
and the starters are real players from the recorded Kalshi fixture
tests/fixtures/week13_2026, so their pregame forecasts are real.

Stages (``matchups["13"][stage]`` with ``clocks[stage]``):
  thu_pre      before Thursday kickoff: everyone upcoming
  thu_final    Thursday game final: Stafford 15.2, Kyren Williams 22.0 (projected ~14)
  sun_live     Sunday 1 pm games in progress: live points shown, not added to forecasts
  mon_pending  all games over; Hunter Henry's official score missing (awaiting score)
  mon_final    every score in; opponent has a +1.5 commissioner adjustment (custom_points)
  correction   stat correction: Kyren Williams 22.0 -> 23.5
Week 12 is a completed week; ``rosters_after_trade`` / ``week12_rewritten`` simulate a
later trade (and a provider that would rewrite history) to prove week 12 stays put.

Run:  python tests/fixtures/league_week13/build.py
"""

from __future__ import annotations

import json
from pathlib import Path

LEAGUE_ID = "900000000000000100"
ME, RIVAL, OTHER = "900000000000000001", "900000000000000002", "900000000000000003"

PLAYERS = {
    # id: (full_name, position, team)
    "f01": ("Matthew Stafford", "QB", "LAR"), "f02": ("Kyren Williams", "RB", "LAR"),
    "f03": ("Jahmyr Gibbs", "RB", "DET"), "f04": ("Drake London", "WR", "ATL"), "f05": ("Chris Olave", "WR", "NO"),
    "f06": ("Hunter Henry", "TE", "NE"), "f07": ("Christian McCaffrey", "RB", "SF"),
    "f08": ("Jake Bates", "K", "DET"), "DEN": (None, "DEF", "DEN"), "f09": ("Bucky Irving", "RB", "TB"),
    "f10": ("Davante Adams", "WR", "LAR"),
    "f21": ("Josh Allen", "QB", "BUF"), "f22": ("Bijan Robinson", "RB", "ATL"), "f23": ("James Cook", "RB", "BUF"),
    "f24": ("Courtland Sutton", "WR", "DEN"), "f25": ("Emeka Egbuka", "WR", "TB"), "f26": ("Travis Kelce", "TE", "KC"),
    "f27": ("Saquon Barkley", "RB", "PHI"), "f28": ("Tyler Bass", "K", "BUF"), "PIT": (None, "DEF", "PIT"),
    "f29": ("Puka Nacua", "WR", "LAR"),
}
SLOTS = ["QB", "RB", "RB", "WR", "WR", "TE", "FLEX", "K", "DEF", "BN", "BN", "BN"]
MY_STARTERS = ["f01", "f02", "f03", "f04", "f05", "f06", "f07", "f08", "DEN"]
MY_BENCH = ["f09", "f10"]
OPP_STARTERS = ["f21", "f22", "f23", "f24", "f25", "f26", "f27", "f28", "PIT"]
OPP_BENCH = ["f29"]

SCORING = {  # Sleeper defaults (half of a real league's scoring_settings), plus TE premium
    "blk_kick": 2.0, "bonus_rec_te": 0.5, "def_st_ff": 1.0, "def_st_fum_rec": 1.0, "def_st_td": 6.0, "def_td": 6.0,
    "ff": 1.0, "fgm_0_19": 3.0, "fgm_20_29": 3.0, "fgm_30_39": 3.0, "fgm_40_49": 4.0, "fgm_50_59": 5.0,
    "fgm_60p": 6.0, "fgmiss": -1.0, "fum": 0.0, "fum_lost": -2.0, "fum_rec": 2.0, "fum_rec_td": 6.0, "int": 2.0,
    "pass_2pt": 2.0, "pass_int": -1.0, "pass_td": 4.0, "pass_yd": 0.04, "pts_allow_0": 10.0, "pts_allow_1_6": 7.0,
    "pts_allow_7_13": 4.0, "pts_allow_14_20": 1.0, "pts_allow_21_27": 0.0, "pts_allow_28_34": -1.0,
    "pts_allow_35p": -4.0, "rec": 1.0, "rec_2pt": 2.0, "rec_td": 6.0, "rec_yd": 0.1, "rush_2pt": 2.0,
    "rush_td": 6.0, "rush_yd": 0.1, "sack": 1.0, "safe": 2.0, "st_ff": 1.0, "st_fum_rec": 1.0, "st_td": 6.0,
    "xpm": 1.0, "xpmiss": -1.0,
}


def matchup(roster_id: int, matchup_id: int, starters: list[str], bench: list[str], pts: dict[str, float],
            custom: float | None = None) -> dict:
    players = starters + bench
    sp = [round(pts.get(p, 0.0), 2) for p in starters]
    return {"roster_id": roster_id, "matchup_id": matchup_id, "starters": starters, "starters_points": sp,
            "players": players, "players_points": {p: pts[p] for p in players if p in pts},
            "points": round(sum(sp), 2), "custom_points": custom}


def zeros(ids: list[str]) -> dict[str, float]:
    return {p: 0.0 for p in ids}  # Sleeper reports 0.0 before a player's game starts


def week13() -> dict[str, list[dict]]:
    mine_all, opp_all = MY_STARTERS + MY_BENCH, OPP_STARTERS + OPP_BENCH
    thu = {"f01": 15.2, "f02": 22.0, "f10": 6.1, "f29": 11.4}
    sun_live = {**thu, "f03": 9.4, "f04": 4.2, "f05": 0.0, "f07": 7.7, "f08": 3.0,
                "f22": 12.3, "f25": 6.0, "f09": 31.5}
    final_mine = {**thu, "f03": 24.6, "f04": 13.9, "f05": 0.0, "f07": 18.3, "f08": 9.0, "DEN": -3.0, "f09": 31.5}
    final_opp = {"f21": 27.44, "f22": 21.1, "f23": 15.6, "f24": 9.8, "f25": 11.2, "f26": 7.5, "f27": 16.9,
                 "f28": 8.0, "PIT": 6.0, "f29": 11.4}
    pending_mine = dict(final_mine)  # f06 Hunter Henry: official score missing
    final_mine_all = {**final_mine, "f06": 8.4}
    corrected = {**final_mine_all, "f02": 23.5}
    opp_official = round(sum(final_opp[p] for p in OPP_STARTERS) + 1.5, 2)
    return {
        "thu_pre": [matchup(1, 1, MY_STARTERS, MY_BENCH, zeros(mine_all)),
                    matchup(2, 1, OPP_STARTERS, OPP_BENCH, zeros(opp_all))],
        "thu_final": [matchup(1, 1, MY_STARTERS, MY_BENCH, {**zeros(mine_all), **thu}),
                      matchup(2, 1, OPP_STARTERS, OPP_BENCH, {**zeros(opp_all), "f26": 7.5, "f29": 11.4})],
        "sun_live": [matchup(1, 1, MY_STARTERS, MY_BENCH, {**zeros(mine_all), **sun_live}),
                     matchup(2, 1, OPP_STARTERS, OPP_BENCH, {**zeros(opp_all), **{k: v for k, v in sun_live.items()
                                                                                    if k in opp_all}, "f26": 7.5,
                                                                      "f29": 11.4})],
        "mon_pending": [
            matchup(1, 1, MY_STARTERS, MY_BENCH, pending_mine),
            matchup(2, 1, OPP_STARTERS, OPP_BENCH, final_opp, opp_official)],
        "mon_final": [matchup(1, 1, MY_STARTERS, MY_BENCH, final_mine_all),
                      matchup(2, 1, OPP_STARTERS, OPP_BENCH, final_opp, opp_official)],
        "correction": [matchup(1, 1, MY_STARTERS, MY_BENCH, corrected),
                       matchup(2, 1, OPP_STARTERS, OPP_BENCH, final_opp, opp_official)],
    }


def week12() -> list[dict]:
    # Davante Adams started at WR in week 12 and outscored nobody; Bucky Irving (bench) scored more than a starter.
    starters = ["f01", "f02", "f03", "f04", "f10", "f06", "f07", "f08", "DEN"]
    pts = {"f01": 18.1, "f02": 12.4, "f03": 20.0, "f04": 9.5, "f10": 4.4, "f06": 6.0, "f07": 15.0, "f08": 7.0,
           "DEN": 5.0, "f09": 25.0, "f05": 11.0}
    opp = {"f21": 22.0, "f22": 18.0, "f23": 11.0, "f24": 10.0, "f25": 8.0, "f26": 9.0, "f27": 14.0, "f28": 6.0,
           "PIT": 3.0, "f29": 2.0}
    return [matchup(1, 1, starters, ["f09", "f05"], pts), matchup(2, 1, OPP_STARTERS, OPP_BENCH, opp)]


def main() -> None:
    w12 = week12()
    rewritten = json.loads(json.dumps(w12))
    rewritten[0]["starters"][4] = "f05"  # a provider rewriting history after the trade must not change week 12
    data = {
        "note": __doc__,
        "clocks": {"thu_pre": "2026-12-03T23:00:00+00:00", "thu_final": "2026-12-04T22:40:00+00:00",
                   "sun_live": "2026-12-06T19:30:00+00:00", "mon_pending": "2026-12-08T08:00:00+00:00",
                   "mon_final": "2026-12-08T09:00:00+00:00", "correction": "2026-12-09T15:00:00+00:00"},
        "state": {"week": 13, "leg": 13, "season": "2026", "season_type": "regular", "display_week": 13},
        "user": {"user_id": ME, "username": "fixture_me", "display_name": "fixture_me"},
        "user_leagues": [{"league_id": LEAGUE_ID, "name": "Fixture League", "season": "2026", "total_rosters": 3,
                          "status": "in_season"}],
        "league": {"league_id": LEAGUE_ID, "name": "Fixture League", "season": "2026", "sport": "nfl",
                   "status": "in_season", "total_rosters": 3, "roster_positions": SLOTS,
                   "scoring_settings": SCORING, "settings": {"start_week": 12, "type": 0, "playoff_week_start": 15}},
        "users": [{"user_id": ME, "display_name": "fixture_me", "metadata": {"team_name": "Thursday Heroes"}},
                  {"user_id": RIVAL, "display_name": "fixture_rival", "metadata": {"team_name": "Sunday Scaries"}},
                  {"user_id": OTHER, "display_name": "fixture_other", "metadata": {}}],
        "rosters": [
            {"roster_id": 1, "owner_id": ME, "co_owners": None, "players": MY_STARTERS + MY_BENCH,
             "starters": MY_STARTERS, "reserve": None},
            {"roster_id": 2, "owner_id": RIVAL, "co_owners": None, "players": OPP_STARTERS + OPP_BENCH,
             "starters": OPP_STARTERS, "reserve": None},
            {"roster_id": 3, "owner_id": OTHER, "co_owners": None, "players": [], "starters": [], "reserve": None}],
        "rosters_after_trade": [
            {"roster_id": 1, "owner_id": ME, "co_owners": None, "players": [p for p in MY_STARTERS + MY_BENCH
                                                                            if p != "f10"] + ["f29"],
             "starters": MY_STARTERS, "reserve": None},
            {"roster_id": 2, "owner_id": RIVAL, "co_owners": None, "players": OPP_STARTERS + ["f10"],
             "starters": OPP_STARTERS, "reserve": None},
            {"roster_id": 3, "owner_id": OTHER, "co_owners": None, "players": [], "starters": [], "reserve": None}],
        "players": {pid: {"full_name": n, "position": pos, "team": t} for pid, (n, pos, t) in PLAYERS.items()},
        "matchups": {"12": w12, "12_rewritten": rewritten, "13": week13()},
    }
    out = Path(__file__).with_name("sleeper.json")
    out.write_text(json.dumps(data, indent=1), encoding="utf-8")
    print(f"wrote {out}")


if __name__ == "__main__":
    main()
