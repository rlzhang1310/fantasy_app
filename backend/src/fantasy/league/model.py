"""Provider-neutral imported league, plus the read-only HTTP layer adapters use.

Every adapter (Sleeper, ESPN, Yahoo, ESPN snapshot) returns an
``ImportedLeague``. Lineups are stored per week, so a later trade or roster
move never rewrites an earlier week's starters.

The host's fantasy schedule (``Pairing``) is stored separately from lineups,
so a published pairing is visible before anyone sets a lineup or Kalshi lists
a prop, and a playoff slot is visible before its opponent is known.

Slots are canonical: QB RB WR TE K DEF FLEX (RB/WR/TE) WRRB_FLEX REC_FLEX
(WR/TE) SUPER_FLEX (QB/RB/WR/TE) BN IR. Bench and IR never count.
"""

from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Callable

import httpx

from .scoring import LeagueScoring

STARTER_SLOTS = {"QB", "RB", "WR", "TE", "K", "DEF", "FLEX", "WRRB_FLEX", "REC_FLEX", "SUPER_FLEX", "WRTE_FLEX"}
SLOT_ELIGIBLE = {"QB": {"QB"}, "RB": {"RB"}, "WR": {"WR"}, "TE": {"TE"}, "K": {"K"}, "DEF": {"D/ST"},
                 "FLEX": {"RB", "WR", "TE"}, "WRRB_FLEX": {"RB", "WR"}, "REC_FLEX": {"WR", "TE"},
                 "WRTE_FLEX": {"WR", "TE"}, "SUPER_FLEX": {"QB", "RB", "WR", "TE"}}
SLOT_LABEL = {"FLEX": "FLEX", "WRRB_FLEX": "W/R", "REC_FLEX": "W/T", "WRTE_FLEX": "W/T", "SUPER_FLEX": "SFLEX",
              "DEF": "D/ST"}
# Display order of starters, as ESPN shows them: QB, RB, WR, TE, flex slots, D/ST, K. Within a slot the
# provider's order is kept (RB1 before RB2). Display only: the simulation doesn't depend on it.
SLOT_ORDER = ["QB", "RB", "WR", "TE", "WRRB_FLEX", "WRTE_FLEX", "REC_FLEX", "FLEX", "SUPER_FLEX", "DEF", "K"]


def slot_rank(slot: str) -> float:
    """Sort key for a starter slot; an unknown slot sorts after the flex slots, before D/ST and K."""
    return SLOT_ORDER.index(slot) if slot in SLOT_ORDER else SLOT_ORDER.index("DEF") - 0.5


class ProviderError(RuntimeError):
    """A provider refused or failed; ``kind`` tells the UI what to offer next."""

    def __init__(self, message: str, kind: str = "error", detail: dict[str, Any] | None = None):
        super().__init__(message)
        self.kind = kind  # error | not_found | private | auth_required
        self.detail = detail or {}


@dataclass
class Starter:
    slot: str  # canonical slot, or BN / IR for bench entries
    provider_player_id: str | None  # None = explicitly empty slot
    name: str = ""
    position: str = ""  # QB RB WR TE K D/ST
    nfl_team: str | None = None
    points: float | None = None  # provider-reported fantasy points for this week, if any
    subject_id: str | None = None  # mapped stable ID (gsis / DST_XXX / K_XXX)
    mapping: str = ""  # how subject_id was found, or why not


@dataclass
class TeamWeek:
    team_id: str
    matchup_id: str | None
    starters: list[Starter]
    bench: list[Starter]
    official_points: float | None = None  # provider total incl. commissioner adjustments


@dataclass
class Pairing:
    """One fantasy matchup as the host publishes it.

    ``key`` is stable within the league and shared by every leg of a multi-week
    matchup, so repeated fetches update the same row. A side is ``None`` until the
    host confirms it; ``placeholders`` then says why ("Winner of Quarterfinal 2",
    "Opponent TBD"). A confirmed bye is ``kind="bye"`` with one team.
    """

    key: str
    weeks: list[int]  # NFL weeks (scoring periods) this matchup spans, ascending
    teams: list[str | None]  # exactly two sides
    placeholders: list[str | None] = field(default_factory=lambda: [None, None])
    kind: str = "regular"  # regular | playoff | consolation | bye
    label: str | None = None  # "Quarterfinal 2", "Championship"
    order: int = 0  # host order within the week (stable display order)


@dataclass
class LeagueTeam:
    team_id: str
    name: str
    owner_name: str = ""
    user_ids: list[str] = field(default_factory=list)


@dataclass
class ImportedLeague:
    provider: str  # sleeper | espn | yahoo
    league_id: str
    season: int
    name: str
    connection: str  # live (refreshable) | snapshot (imported file, re-import to update)
    scoring: LeagueScoring
    roster_slots: list[str]
    teams: list[LeagueTeam]
    weeks: dict[int, list[TeamWeek]]
    current_week: int
    user_team_id: str | None = None
    raw_scoring: dict[str, Any] = field(default_factory=dict)
    # Weeks whose schedule this fetch checked: [] = checked, nothing published yet.
    schedule: dict[int, list[Pairing]] = field(default_factory=dict)
    season_weeks: tuple[int, int] | None = None  # first and last fantasy week, when the host says

    @property
    def key(self) -> str:
        return f"{self.provider}:{self.league_id}:{self.season}"

    def settings_json(self) -> str:
        return json.dumps({"scoring": asdict(self.scoring), "roster_slots": self.roster_slots,
                           "raw_scoring": self.raw_scoring,
                           "season_weeks": list(self.season_weeks) if self.season_weeks else None})


# -- HTTP with record / replay -------------------------------------------------------------

Getter = Callable[[str, dict[str, Any] | None, dict[str, str] | None], Any]


class Http:
    """Read-only JSON GETs. ``FANTASY_LEAGUE_FIXTURE=<dir>`` replays recorded responses;
    ``FANTASY_LEAGUE_RECORD=<dir>`` records them (used to build test fixtures)."""

    def __init__(self, replay_dir: str | Path | None = None, record_dir: str | Path | None = None,
                 timeout: float = 30.0):
        self.replay = Path(replay_dir) if replay_dir else (Path(os.environ["FANTASY_LEAGUE_FIXTURE"])
                                                           if os.environ.get("FANTASY_LEAGUE_FIXTURE") else None)
        self.record = Path(record_dir) if record_dir else (Path(os.environ["FANTASY_LEAGUE_RECORD"])
                                                           if os.environ.get("FANTASY_LEAGUE_RECORD") else None)
        self.timeout = timeout
        self.requests = 0

    @staticmethod
    def _name(url: str, params: dict[str, Any] | None) -> str:
        import hashlib
        body = url + json.dumps(params or {}, sort_keys=True)
        tail = url.split("://", 1)[-1].replace("/", "_").replace("?", "_")[:80]
        return f"{tail}_{hashlib.sha1(body.encode()).hexdigest()[:8]}.json"

    def get(self, url: str, params: dict[str, Any] | None = None, headers: dict[str, str] | None = None) -> Any:
        if self.replay is not None:
            path = self.replay / self._name(url, params)
            if not path.exists():
                raise ProviderError(f"no recorded response for {url}", "not_found")
            rec = json.loads(path.read_text(encoding="utf-8"))
            return self._check(rec["status"], rec["body"], url)
        self.requests += 1
        try:
            resp = httpx.get(url, params=params, headers=headers, timeout=self.timeout, follow_redirects=True)
        except httpx.HTTPError as exc:
            raise ProviderError(f"{url}: {exc}") from exc
        try:
            body = resp.json()
        except ValueError:
            body = {"_text": resp.text[:500]}
        if self.record is not None:
            self.record.mkdir(parents=True, exist_ok=True)
            (self.record / self._name(url, params)).write_text(json.dumps({"url": url, "params": params,
                                                                           "status": resp.status_code, "body": body}),
                                                               encoding="utf-8")
        return self._check(resp.status_code, body, url)

    @staticmethod
    def _check(status: int, body: Any, url: str) -> Any:
        if status in (401, 403):
            raise ProviderError(f"{url}: access denied ({status})", "private")
        if status == 404:
            raise ProviderError(f"{url}: not found", "not_found")
        if status >= 400:
            raise ProviderError(f"{url}: HTTP {status}")
        return body
