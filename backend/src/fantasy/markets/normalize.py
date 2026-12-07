"""Normalise raw Kalshi markets into comparable contracts.

Each contract records: game, subject (player / D/ST / team / game), stat,
period, comparison operator and threshold (always as ``P(X > threshold)``),
settlement class, usage, and why it was excluded if it was. Two contracts are
combined in a ladder only when their ``equivalence_key`` matches.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import asdict, dataclass, field
from typing import Any, Iterable

from ..sources import teams as T
from .series import COUNT_STATS, PROTECTED, SEASON_OR_LEADER, SERIES

EVENT_RE = re.compile(r"^(?P<series>[A-Z0-9]+)-(?P<yy>\d{2})(?P<mon>[A-Z]{3})(?P<dd>\d{2})(?P<teams>[A-Z]+)$")
MONTHS = {m: i for i, m in enumerate(["JAN", "FEB", "MAR", "APR", "MAY", "JUN", "JUL", "AUG", "SEP", "OCT", "NOV",
                                       "DEC"], start=1)}
PERIOD_WORDS = re.compile(r"\b(1st|2nd|3rd|4th|first|second|third|fourth)\s+(half|quarter)\b", re.I)


@dataclass
class Contract:
    ticker: str
    event_ticker: str
    series: str
    game_key: str | None  # "2026-12-06:CIN@CLE"
    stat: str
    subject_type: str  # player | dst | team | game | unknown
    subject_key: str  # kalshi player uuid, team id, or game key
    subject_name: str
    team_id: str | None
    period: str
    operator: str
    threshold: float | None
    display: str
    settlement: str
    usage: str
    contract_type: str
    status: str
    close_time: str | None
    rules_hash: str
    excluded_reason: str | None = None
    notes: list[str] = field(default_factory=list)
    scalar: dict[str, Any] | None = None
    team_uuid: str | None = None
    player_id: str | None = None  # stable nflverse gsis id once identity is resolved
    position: str | None = None
    venue: str = "kalshi"  # kalshi | polymarket (markets/polymarket.py)
    venue_ref: dict[str, Any] | None = None  # venue-specific IDs (Polymarket market id, Over/Yes token)

    def equivalence_key(self) -> tuple:
        return (self.game_key, self.subject_type, self.player_id or self.subject_key, self.stat, self.period,
                self.settlement, self.contract_type)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def parse_event(event_ticker: str) -> tuple[str, str, str, str] | None:
    """``KXNFLFG-26DEC06CINCLE`` -> (series, '2026-12-06', away_id, home_id)."""
    m = EVENT_RE.match(event_ticker)
    if not m:
        return None
    codes = m["teams"]
    date = f"20{m['yy']}-{MONTHS.get(m['mon'], 0):02d}-{m['dd']}"
    for i in range(2, len(codes) - 1):
        a, b = codes[:i], codes[i:]
        if a in T.BY_KALSHI_CODE and b in T.BY_KALSHI_CODE:
            return m["series"], date, T.BY_KALSHI_CODE[a].team_id, T.BY_KALSHI_CODE[b].team_id
    return None


def game_key(date: str, away: str, home: str) -> str:
    return f"{date}:{away}@{home}"


def learn_team_uuids(markets: Iterable[dict[str, Any]]) -> dict[str, str]:
    """Map Kalshi ``football_team`` UUIDs to team IDs using team-level titles."""
    out: dict[str, str] = {}
    for m in markets:
        cs = m.get("custom_strike") or {}
        uuid = cs.get("football_team")
        if not uuid or cs.get("football_player"):
            continue
        title = (m.get("title") or "").lower()
        for team in T.TEAMS:
            if title.startswith(team.city.lower() + ":") or title.startswith(team.city.lower() + " over"):
                out[uuid] = team.team_id
                break
    return out


def _subject_name(m: dict[str, Any]) -> str:
    sub = m.get("yes_sub_title") or m.get("title") or ""
    return sub.split(":")[0].strip()


def _team_from_ticker(ticker: str, event_ticker: str, teams: tuple[str, str]) -> str | None:
    rest = ticker[len(event_ticker) + 1:] if ticker.startswith(event_ticker + "-") else ""
    best = None
    for tid in teams:
        code = T.BY_ID[tid].kalshi_code
        if rest.startswith(code) and (best is None or len(code) > len(T.BY_ID[best].kalshi_code)):
            best = tid
    return best


def _dst_team(name: str, teams: tuple[str, str]) -> str | None:
    low = name.lower()
    for tid in teams:
        t = T.BY_ID[tid]
        if t.nickname.lower() in low or low.startswith(t.kalshi_code.lower() + " ") or low.startswith(tid.lower() + " "):
            return tid
    return None


def _team_from_title(title: str, teams: tuple[str, str]) -> str | None:
    low = title.lower()
    for tid in teams:
        if low.startswith(T.BY_ID[tid].city.lower()):
            return tid
    return None


def normalize_market(m: dict[str, Any], event_ticker: str, team_uuids: dict[str, str]) -> Contract:
    ev = parse_event(event_ticker)
    series = ev[0] if ev else event_ticker.split("-")[0]
    spec = SERIES.get(series)
    rules = (m.get("rules_primary") or "") + "\n" + (m.get("rules_secondary") or "")
    rules_hash = hashlib.sha1(re.sub(r"\d", "#", m.get("rules_secondary") or "").encode()).hexdigest()[:10]
    gk = game_key(ev[1], ev[2], ev[3]) if ev else None
    teams = (ev[2], ev[3]) if ev else ()
    cs = m.get("custom_strike") or {}
    c = Contract(
        ticker=m["ticker"], event_ticker=event_ticker, series=series, game_key=gk,
        stat=spec.stat if spec else "unknown", subject_type="unknown", subject_key="", subject_name=_subject_name(m),
        team_id=None, period="full_game", operator=">", threshold=None, display=m.get("yes_sub_title") or "",
        settlement=spec.settlement if spec else "unknown", usage=spec.usage if spec else "excluded",
        contract_type=spec.contract if spec else "binary", status=m.get("status") or "", close_time=m.get("close_time"),
        rules_hash=rules_hash, team_uuid=cs.get("football_team"),
    )
    if series in SEASON_OR_LEADER:
        c.usage, c.excluded_reason = "excluded", "season-long or weekly-leader market: not a single-game comparison"
        return c
    if spec is None:
        c.excluded_reason = f"series {series} is not in the registry"
        return c
    if ev is None:
        c.usage, c.excluded_reason = "excluded", "event ticker did not parse to a matchup"
        return c
    if PERIOD_WORDS.search(m.get("rules_primary") or ""):
        c.usage, c.excluded_reason = "excluded", "partial-game period"
        c.period = "partial"
        return c
    if "overtime" in rules.lower():
        c.notes.append("rules state overtime counts" if re.search(r"overtime (count|period)|including overtime",
                                                                  rules, re.I) else "rules mention overtime")
    if spec.settlement == PROTECTED or "designated as protected" in rules:
        c.settlement = PROTECTED
        c.usage = "excluded"
        c.excluded_reason = "protected variant settles differently when a player exits after halftime"

    # Subject.
    player_uuid = cs.get("football_player")
    name = c.subject_name
    if spec.subject == "game" or (not player_uuid and not cs.get("football_team") and spec.subject != "player"):
        c.subject_type, c.subject_key, c.subject_name = "game", gk or "", "Game"
    elif player_uuid:
        if name.upper().endswith("D/ST"):
            c.subject_type = "dst"
            c.team_id = _dst_team(name, teams)  # type: ignore[arg-type]
            c.subject_key = f"DST_{c.team_id}" if c.team_id else player_uuid
            c.player_id = c.subject_key if c.team_id else None
            c.position = "D/ST"
        else:
            c.subject_type, c.subject_key = "player", player_uuid
            c.team_id = team_uuids.get(cs.get("football_team") or "") or _team_from_ticker(
                m["ticker"], event_ticker, teams)  # type: ignore[arg-type]
    else:
        c.subject_type = "team"
        c.team_id = team_uuids.get(cs.get("football_team") or "") or _team_from_title(m.get("title") or "", teams)
        c.subject_key = c.team_id or ""
        c.subject_name = T.BY_ID[c.team_id].full_name if c.team_id else name
    if c.subject_type in ("player", "dst", "team") and not c.team_id:
        c.usage, c.excluded_reason = "excluded", "could not resolve the team"

    # Threshold and operator.
    st = m.get("strike_type")
    if c.contract_type == "scalar":
        c.operator, c.threshold = "scalar", None
        c.scalar = {k: cs.get(k) for k in ("scalar_floor", "scalar_cap", "scalar_payout_type", "statistic",
                                             "Payout Per Unit")}
    elif st == "greater" and m.get("floor_strike") is not None:
        c.operator, c.threshold = ">", float(m["floor_strike"])
    elif st == "greater_or_equal" and m.get("floor_strike") is not None:
        v = float(m["floor_strike"])
        # P(X >= v) == P(X > v - 0.5) for integer-valued stats.
        is_int = c.stat in COUNT_STATS or c.stat.endswith("_yds") or c.stat == "team_points"
        c.operator, c.threshold = ">=", (v - 0.5 if is_int else v)
        if not is_int:
            c.notes.append("at-least threshold on a non-integer stat treated as strict")
    else:
        c.usage = "excluded"
        c.excluded_reason = c.excluded_reason or f"unsupported strike type {st!r}"
    # Guard against title/strike disagreement ("150+" must be > 149.5).
    m_plus = re.search(r"(\d+(?:\.\d+)?)\+", m.get("yes_sub_title") or "")
    if c.threshold is not None and m_plus and c.operator == ">":
        v = float(m_plus.group(1))
        if abs((v - 0.5) - c.threshold) > 1e-9:
            c.notes.append(f"title says {v:g}+ but strike is > {c.threshold:g}; strike used")
    if c.status not in ("active", "open", "initialized", "") and c.usage in ("projection", "comparison"):
        c.notes.append(f"market status {c.status}")
    return c


def normalize_events(events_by_series: dict[str, list[dict[str, Any]]]) -> list[Contract]:
    all_markets = [m for evs in events_by_series.values() for ev in evs for m in ev.get("markets") or []]
    uuids = learn_team_uuids(all_markets)
    out = []
    for evs in events_by_series.values():
        for ev in evs:
            for m in ev.get("markets") or []:
                out.append(normalize_market(m, ev["event_ticker"], uuids))
    return out
