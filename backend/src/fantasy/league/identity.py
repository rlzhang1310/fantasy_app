"""Map provider players to the app's stable subject IDs.

* Players: provider gsis ID when given, else nflverse roster match on name +
  team (``markets.identity.RosterIndex``), then initial + last name, then a
  unique league-wide name (after a trade the provider's team may be newer than
  the roster week).
* D/ST: ``DST_<TEAM>``.
* Kickers: the gsis ID when matched; the kicker forecast is team-based, so the
  matchup falls back to the team's kicker subject (``K_<TEAM>`` or whoever the
  snapshot assigned) and notes the name difference.
"""

from __future__ import annotations

from typing import Any, Iterable

from ..markets.identity import RosterIndex
from ..sources import teams as T


def team_code(code: str | None) -> str | None:
    if not code:
        return None
    return T.team_id(code) or None


class PlayerMapper:
    def __init__(self, roster_rows: Iterable[dict[str, Any]]):
        self.index = RosterIndex(roster_rows)

    def map(self, name: str, position: str, nfl_team: str | None, gsis_id: str | None = None) -> tuple[str | None, str]:
        team = team_code(nfl_team)
        if position == "D/ST":
            return (f"DST_{team}", "team defense") if team else (None, f"unknown D/ST team {nfl_team!r}")
        if gsis_id and gsis_id.strip() in self.index.players:
            return gsis_id.strip(), "provider gsis id"
        if not name:
            return None, "no player name from provider"
        m = self.index.match(name, team)
        if m.player is not None:
            return m.player.player_id, m.method + (f" ({m.note})" if m.note else "")
        if position == "K" and team:
            return f"K_{team}", f"kicker {name} not on the roster; using the {team} kicker forecast"
        return None, m.note or f"could not map {name}"
