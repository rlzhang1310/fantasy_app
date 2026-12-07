"""Registry of Kalshi NFL series this project ingests, and how each is used.

``usage``:
  projection  feeds our calculated projection
  comparison  direct fantasy-points market, shown separately, zero weight
  diagnostic  normalised and displayed for inspection, not summed (overlaps)
  excluded    ingested only to show why it is not combined (non-equivalent terms)

Series listed in docs/data-sources.md as "known, not ingested" (attempts,
completions, longest plays, quarters/halves, scalar escalators, season and
weekly-leader fantasy markets) are not fetched at all.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class SeriesSpec:
    series: str
    stat: str
    subject: str  # player | team | game   (player series may also carry D/ST subjects)
    usage: str
    settlement: str
    contract: str = "binary"  # binary | scalar
    note: str = ""


PLAYER_PROP = "player_prop_fair_price_if_no_play"
PROTECTED = "protected_player_prop"
TEAM_STAT = "team_official_stat"
GAME_STAT = "game_official_stat"
FF_DNP_ZERO = "sleeper_ppr_dnp_zero"

SERIES: dict[str, SeriesSpec] = {s.series: s for s in [
    SeriesSpec("KXNFLPASSYDS", "pass_yds", "player", "projection", PLAYER_PROP),
    SeriesSpec("KXNFLPASSTDS", "pass_td", "player", "projection", PLAYER_PROP),
    SeriesSpec("KXNFLPASSINT", "pass_int", "player", "projection", PLAYER_PROP),
    SeriesSpec("KXNFLRSHYDS", "rush_yds", "player", "projection", PLAYER_PROP),
    SeriesSpec("KXNFLRECYDS", "rec_yds", "player", "projection", PLAYER_PROP),
    SeriesSpec("KXNFLREC", "rec", "player", "projection", PLAYER_PROP),
    SeriesSpec("KXNFLTD", "td", "player", "projection", PLAYER_PROP,
               note="Non-passing TDs (rush, receiving, return). D/ST subjects settle on actual D/ST TDs."),
    SeriesSpec("KXNFLRRYDS", "rr_yds", "player", "diagnostic", PLAYER_PROP,
               note="Rushing + receiving yards overlaps the separate ladders; never added to them."),
    SeriesSpec("KXNFLFG", "team_fg", "team", "projection", TEAM_STAT),
    SeriesSpec("KXNFLTEAMSACK", "team_sacks", "team", "projection", TEAM_STAT,
               note="Sacks on two-point tries do not count."),
    SeriesSpec("KXNFLTEAMTOTAL", "team_points", "team", "projection", TEAM_STAT),
    SeriesSpec("KXNFLTEAMYDS", "team_net_yds", "team", "projection", TEAM_STAT,
               note="Official total net yards: sack yardage is already subtracted."),
    SeriesSpec("KXNFLSFTY", "game_safety", "game", "projection", GAME_STAT),
    SeriesSpec("KXNFLDSTTD", "game_dst_td", "game", "diagnostic", GAME_STAT,
               note="Either team; the per-team D/ST lines in KXNFLTD are used instead."),
    SeriesSpec("KXNFLFFPTS", "fantasy_points", "player", "comparison", FF_DNP_ZERO),
    SeriesSpec("KXNFLFFPTSLADDER", "fantasy_points", "player", "comparison", FF_DNP_ZERO, contract="scalar"),
    # Protected variants: different settlement when a player leaves after the first half.
    SeriesSpec("KXNFLTDPROT", "td", "player", "excluded", PROTECTED),
    SeriesSpec("KXNFLRECYDSPROT", "rec_yds", "player", "excluded", PROTECTED),
    SeriesSpec("KXNFLRSHYDSPROT", "rush_yds", "player", "excluded", PROTECTED),
    SeriesSpec("KXNFLPASSYDSPROT", "pass_yds", "player", "excluded", PROTECTED),
    SeriesSpec("KXNFLPASSTDSPROT", "pass_td", "player", "excluded", PROTECTED),
    SeriesSpec("KXNFLPASSINTPROT", "pass_int", "player", "excluded", PROTECTED),
    SeriesSpec("KXNFLRECPROT", "rec", "player", "excluded", PROTECTED),
]}

# Never treated as single-game fantasy comparisons even if encountered.
SEASON_OR_LEADER = ("KXNFLFFPTSSEASON", "KXNFLFFWEEKTOP", "KXNFLFFWEEKLEAD", "KXNFLFFLEADER", "KXNFLFFLEADERTOP",
                    "KXNFLFANTASYMOST", "KXNFLFFSEASONTOTAL", "KXNFLFFPLAYERHIGH", "KXNFLFFHIGHSCORE",
                    "KXNFLFF40PTS", "KXNFLFF50PTS", "KXNFLFFH2H", "KXNFLFFH2HSEASON", "KXNFLFFPLAYOFFLEADER")

# Stats whose ladders are integers (sum of P(X >= k)).
COUNT_STATS = {"pass_td", "pass_int", "rec", "td", "team_fg", "team_sacks", "game_safety", "game_dst_td"}


def ingest_series() -> list[str]:
    return list(SERIES)
