"""Resolve Kalshi player subjects to stable nflverse ``gsis_id`` player IDs.

Kalshi identifies players by a UUID plus a display name and a team UUID. We
match on normalised name within the contract's team for the target week's
roster, then fall back to first-initial + last name within the team, then to a
unique league-wide name match (flagged as a roster/team mismatch, e.g. after a
trade). Unresolved subjects are exposed through the unmapped-contracts API.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from typing import Any, Iterable

SUFFIXES = {"jr", "sr", "ii", "iii", "iv", "v"}
FANTASY_POSITIONS = {"QB": "QB", "RB": "RB", "FB": "RB", "WR": "WR", "TE": "TE", "K": "K"}


def norm_name(name: str) -> str:
    s = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode().lower()
    s = re.sub(r"[.'`’\-]", "", s)
    toks = [t for t in re.split(r"\s+", s) if t and t not in SUFFIXES]
    return " ".join(toks)


@dataclass
class RosterPlayer:
    player_id: str
    name: str
    team: str
    position: str  # fantasy position after mapping (FB -> RB); raw position if not fantasy
    status: str
    raw_position: str

    @property
    def fantasy(self) -> bool:
        return self.raw_position in FANTASY_POSITIONS


@dataclass
class Match:
    player: RosterPlayer | None
    method: str
    note: str = ""


class RosterIndex:
    def __init__(self, rows: Iterable[dict[str, Any]]):
        self.players: dict[str, RosterPlayer] = {}
        self.by_team_name: dict[tuple[str, str], list[RosterPlayer]] = {}
        self.by_name: dict[str, list[RosterPlayer]] = {}
        self.by_team_initial_last: dict[tuple[str, str], list[RosterPlayer]] = {}
        for r in rows:
            pid = r.get("gsis_id") or ""
            if not pid:
                continue
            raw = r.get("position") or ""
            p = RosterPlayer(pid, r.get("full_name") or "", r.get("team") or "", FANTASY_POSITIONS.get(raw, raw),
                             r.get("status") or "", raw)
            self.players[pid] = p
            n = norm_name(p.name)
            self.by_team_name.setdefault((p.team, n), []).append(p)
            self.by_name.setdefault(n, []).append(p)
            toks = n.split()
            if len(toks) >= 2:
                self.by_team_initial_last.setdefault((p.team, toks[0][0] + " " + toks[-1]), []).append(p)

    @staticmethod
    def _pick(cands: list[RosterPlayer]) -> RosterPlayer | None:
        if not cands:
            return None
        if len(cands) == 1:
            return cands[0]
        active = [c for c in cands if c.status == "ACT"]
        fantasy = [c for c in (active or cands) if c.fantasy]
        pool = fantasy or active
        return pool[0] if len(pool) == 1 else None

    def match(self, name: str, team: str | None) -> Match:
        n = norm_name(name)
        if team:
            p = self._pick(self.by_team_name.get((team, n), []))
            if p:
                return Match(p, "name+team")
            toks = n.split()
            if len(toks) >= 2:
                p = self._pick(self.by_team_initial_last.get((team, toks[0][0] + " " + toks[-1]), []))
                if p:
                    return Match(p, "initial+last+team", f"matched {name!r} to roster name {p.name!r}")
        p = self._pick(self.by_name.get(n, []))
        if p:
            note = f"roster lists {p.name} on {p.team}, market lists {team}" if team and p.team != team else ""
            return Match(p, "name_only", note)
        return Match(None, "unmatched", f"no roster player named {name!r}" + (f" on {team}" if team else ""))

    def kickers(self, team: str) -> list[RosterPlayer]:
        return [p for p in self.players.values() if p.team == team and p.raw_position == "K"]
