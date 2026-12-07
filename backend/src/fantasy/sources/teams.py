"""Static NFL team table and the aliases each source uses.

Team IDs are nflverse abbreviations (e.g. ``LA`` for the Rams, ``JAX`` for the
Jaguars). Kalshi event tickers use ``LAR`` and ``JAC``; Kalshi market titles use
city names such as ``Los Angeles R``. Every mapping lives here so a new alias is
a one-line change.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Team:
    team_id: str  # nflverse abbreviation, stable ID used everywhere
    kalshi_code: str  # code inside Kalshi event tickers
    city: str  # Kalshi title name ("Los Angeles R")
    nickname: str
    conference: str
    division: str

    @property
    def full_name(self) -> str:
        city = {"Los Angeles R": "Los Angeles", "Los Angeles C": "Los Angeles",
                "New York G": "New York", "New York J": "New York"}.get(self.city, self.city)
        return f"{city} {self.nickname}"

    @property
    def dst_id(self) -> str:
        return f"DST_{self.team_id}"


TEAMS: tuple[Team, ...] = (
    Team("BUF", "BUF", "Buffalo", "Bills", "AFC", "East"),
    Team("MIA", "MIA", "Miami", "Dolphins", "AFC", "East"),
    Team("NE", "NE", "New England", "Patriots", "AFC", "East"),
    Team("NYJ", "NYJ", "New York J", "Jets", "AFC", "East"),
    Team("BAL", "BAL", "Baltimore", "Ravens", "AFC", "North"),
    Team("CIN", "CIN", "Cincinnati", "Bengals", "AFC", "North"),
    Team("CLE", "CLE", "Cleveland", "Browns", "AFC", "North"),
    Team("PIT", "PIT", "Pittsburgh", "Steelers", "AFC", "North"),
    Team("HOU", "HOU", "Houston", "Texans", "AFC", "South"),
    Team("IND", "IND", "Indianapolis", "Colts", "AFC", "South"),
    Team("JAX", "JAC", "Jacksonville", "Jaguars", "AFC", "South"),
    Team("TEN", "TEN", "Tennessee", "Titans", "AFC", "South"),
    Team("DEN", "DEN", "Denver", "Broncos", "AFC", "West"),
    Team("KC", "KC", "Kansas City", "Chiefs", "AFC", "West"),
    Team("LV", "LV", "Las Vegas", "Raiders", "AFC", "West"),
    Team("LAC", "LAC", "Los Angeles C", "Chargers", "AFC", "West"),
    Team("DAL", "DAL", "Dallas", "Cowboys", "NFC", "East"),
    Team("NYG", "NYG", "New York G", "Giants", "NFC", "East"),
    Team("PHI", "PHI", "Philadelphia", "Eagles", "NFC", "East"),
    Team("WAS", "WAS", "Washington", "Commanders", "NFC", "East"),
    Team("CHI", "CHI", "Chicago", "Bears", "NFC", "North"),
    Team("DET", "DET", "Detroit", "Lions", "NFC", "North"),
    Team("GB", "GB", "Green Bay", "Packers", "NFC", "North"),
    Team("MIN", "MIN", "Minnesota", "Vikings", "NFC", "North"),
    Team("ATL", "ATL", "Atlanta", "Falcons", "NFC", "South"),
    Team("CAR", "CAR", "Carolina", "Panthers", "NFC", "South"),
    Team("NO", "NO", "New Orleans", "Saints", "NFC", "South"),
    Team("TB", "TB", "Tampa Bay", "Buccaneers", "NFC", "South"),
    Team("ARI", "ARI", "Arizona", "Cardinals", "NFC", "West"),
    Team("LA", "LAR", "Los Angeles R", "Rams", "NFC", "West"),
    Team("SF", "SF", "San Francisco", "49ers", "NFC", "West"),
    Team("SEA", "SEA", "Seattle", "Seahawks", "NFC", "West"),
)

BY_ID = {t.team_id: t for t in TEAMS}
BY_KALSHI_CODE = {t.kalshi_code: t for t in TEAMS}
BY_CITY = {t.city.lower(): t for t in TEAMS}

# Historical / alternate abbreviations seen in nflverse and elsewhere.
ALIASES = {
    "LAR": "LA", "JAC": "JAX", "WSH": "WAS", "OAK": "LV", "SD": "LAC", "STL": "LA",
}


def team_id(code: str) -> str | None:
    """Resolve any known abbreviation or Kalshi code to the stable team ID."""
    code = code.strip().upper()
    if code in BY_ID:
        return code
    if code in ALIASES:
        return ALIASES[code]
    if code in BY_KALSHI_CODE:
        return BY_KALSHI_CODE[code].team_id
    return None


def team_by_city(city: str) -> Team | None:
    return BY_CITY.get(city.strip().lower())


def dst_label(team: Team) -> str:
    """Kalshi D/ST subject label, e.g. ``CLE Browns D/ST``."""
    return f"{team.kalshi_code} {team.nickname} D/ST"
