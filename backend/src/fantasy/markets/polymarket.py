"""Normalise a Polymarket NFL player-props event into the same ``Contract`` and ``Quote`` types as Kalshi.

One Gamma event per game (``nfl-{away}-{home}-{date}-player-props``) holds every prop market. Each
market is binary with outcomes ``["Over", "Under"]`` or ``["Yes", "No"]``; the Over/Yes label is
matched to its CLOB token by index, and Gamma's ``bestBid``/``bestAsk`` (quoted for the first token)
are converted to the Over/Yes side. A missing side stays missing.

Thresholds use the survival convention: "O/U 59.5" is ``P(X > 59.5)``, the same performance threshold
as Kalshi's "60+"; an integer line ``L`` on an integer stat is ``P(X > L + 0.5)``. Anytime TD is
``P(TD > 0.5)`` and 2+ TDs is ``P(TD > 1.5)``.

Settlement classes are read from the market's own rules text (``description``) and mapped to a
relation with Kalshi in ``config/estimation.toml`` ``[venues.polymarket_relation]``. Live rules on
2026-12-05: full game with overtime; an inactive or non-playing player resolves Under/No (Kalshi: fair
price); TD markets count rushing and receiving TDs only (Kalshi also counts returns).
"""

from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime
from decimal import Decimal
from typing import Any

from ..config import estimation
from ..sources import nflverse
from .combine import SEPARATE
from .normalize import Contract
from .quotes import ONE, Quote, parse_fixed

SPORTS_MARKET_STAT: dict[str, tuple[str, float | None]] = {
    "passing_yards": ("pass_yds", None), "passing_touchdowns": ("pass_td", None),
    "rushing_yards": ("rush_yds", None), "receiving_yards": ("rec_yds", None), "receptions": ("rec", None),
    "anytime_touchdowns": ("td", 0.5), "two_plus_touchdowns": ("td", 1.5),
}
TD_TYPES = {"anytime_touchdowns", "two_plus_touchdowns"}
PERIOD_WORDS = re.compile(r"\b(1st|2nd|3rd|4th|first|second|third|fourth)\s+(half|quarter)\b", re.I)
DNP_NO = re.compile(r"inactive or does not play, this market will resolve to \W?(under|no)\b", re.I)
DNP_VOID = re.compile(r"(inactive|does not play)[^.]{0,120}(50-50|fair (market )?price|void|refund)", re.I)

SETTLEMENT_TEXT = {
    "pm_player_prop_dnp_resolves_no": "Polymarket resolves Under/No if the player is inactive or does not play "
                                      "(Kalshi: fair price)",
    "pm_rush_rec_td_dnp_resolves_no": "Polymarket counts only rushing/receiving TDs and resolves No if the player "
                                      "does not play (Kalshi: also return TDs; fair price on no-play)",
    "pm_player_prop_void_if_no_play": "same no-play treatment as Kalshi",
    "pm_overtime_excluded": "Polymarket rules do not include overtime (Kalshi does)",
    "pm_unrecognised_settlement": "Polymarket settlement rules not recognised",
}


def relation(settlement: str) -> tuple[str, str]:
    """(relation to Kalshi player props, human-readable reason) for a Polymarket settlement class."""
    rel = (estimation().get("venues", {}).get("polymarket_relation") or {}).get(settlement, SEPARATE)
    return rel, SETTLEMENT_TEXT.get(settlement, settlement)


def settlement_class(description: str, market_type: str) -> tuple[str, list[str]]:
    notes: list[str] = []
    if not re.search(r"overtime is included", description, re.I):
        return "pm_overtime_excluded", ["rules do not say overtime is included"]
    if "stat corrections issued after the game" in description.lower():
        notes.append("post-game stat corrections do not count on Polymarket")
    if market_type in TD_TYPES:
        if DNP_NO.search(description) and re.search(r"rushing or receiving touchdowns?", description, re.I):
            return "pm_rush_rec_td_dnp_resolves_no", notes + ["defensive and special-teams TDs do not count"]
    elif DNP_NO.search(description):
        return "pm_player_prop_dnp_resolves_no", notes
    if DNP_VOID.search(description):
        return "pm_player_prop_void_if_no_play", notes
    return "pm_unrecognised_settlement", notes


def _json_list(v: Any) -> list[Any]:
    if isinstance(v, list):
        return v
    try:
        return json.loads(v) if v else []
    except (TypeError, ValueError):
        return []


def validate_event(ev: dict[str, Any] | None, game: dict[str, Any]) -> str | None:
    """Why this event is not the game's props event (``None`` when it is)."""
    if not ev:
        return "no player-props event"
    teams = {(t.get("abbreviation") or "").upper() for t in ev.get("teams") or []}
    want = {game["away_team"].upper(), game["home_team"].upper()}
    if teams and teams != want:
        return f"event teams {sorted(teams)} do not match {sorted(want)}"
    start = ev.get("startTime") or ev.get("endDate")
    if start:
        st = datetime.fromisoformat(start.replace("Z", "+00:00"))
        ko = datetime.fromisoformat(game["kickoff_utc"])
        if abs((st - ko).total_seconds()) > 12 * 3600:
            return f"event start {start} is not this game's kickoff {game['kickoff_utc']}"
    if ev.get("closed"):
        return "event is closed"
    return None


def _team_hint(m: dict[str, Any], teams: tuple[str, str]) -> str | None:
    """Team code from the market icon (``.../nfl-player-props/cle-shedeur-sanders.png``)."""
    for key in ("icon", "image"):
        mt = re.search(r"/nfl-player-props/([a-z]{2,3})-", m.get(key) or "")
        if mt and mt.group(1).upper() in teams:
            return mt.group(1).upper()
    return None


def over_quote(m: dict[str, Any], idx: int, ticker: str, now: datetime) -> Quote:
    """Over/Yes bid and ask from Gamma's first-token ``bestBid``/``bestAsk``."""
    b, a = parse_fixed(m.get("bestBid")), parse_fixed(m.get("bestAsk"))
    b = b if b is not None and Decimal(0) < b < ONE else None
    a = a if a is not None and Decimal(0) < a < ONE else None
    if idx == 1:  # the first token is Under/No: its ask is 1 - Over bid
        b, a = (ONE - a if a is not None else None), (ONE - b if b is not None else None)
    return Quote(ticker, b, a, (ONE - a) if a is not None else None, None, None, now, "polymarket_gamma")


def book_quote(ticker: str, book: dict[str, Any], now: datetime) -> Quote:
    """Over/Yes quote from a CLOB order book of the Over/Yes token."""
    bids = [parse_fixed(x.get("price")) for x in book.get("bids") or [] if (parse_fixed(x.get("size")) or 0) > 0]
    asks = [parse_fixed(x.get("price")) for x in book.get("asks") or [] if (parse_fixed(x.get("size")) or 0) > 0]
    b = max((p for p in bids if p is not None and 0 < p < 1), default=None)
    a = min((p for p in asks if p is not None and 0 < p < 1), default=None)
    ts = book.get("timestamp")
    src_ts = datetime.fromtimestamp(int(ts) / 1000, tz=now.tzinfo) if ts and str(ts).isdigit() else None
    return Quote(ticker, b, a, (ONE - a) if a is not None else None, None, None, now, "polymarket_clob", src_ts)


def normalize_event(ev: dict[str, Any], game: dict[str, Any], gk: str,
                    now: datetime) -> list[tuple[Contract, Quote | None, dict[str, Any]]]:
    """Every market of a validated props event -> (contract, Over/Yes quote, raw market)."""
    teams = (game["away_team"], game["home_team"])
    out = []
    for m in ev.get("markets") or []:
        mtype = m.get("sportsMarketType") or ""
        ticker = f"PM-{m['id']}"
        question = m.get("question") or ""
        desc = m.get("description") or ""
        stat, fixed_thr = SPORTS_MARKET_STAT.get(mtype, ("unknown", None))
        outcomes = [str(o).lower() for o in _json_list(m.get("outcomes"))]
        tokens = [str(t) for t in _json_list(m.get("clobTokenIds"))]
        idx = next((i for i, o in enumerate(outcomes) if o in ("over", "yes")), None)
        settlement, notes = settlement_class(desc, mtype)
        c = Contract(
            ticker=ticker, event_ticker=ev.get("slug") or "", series=f"PM:{mtype}", game_key=gk, stat=stat,
            subject_type="player", subject_key=f"pm:{question.split(':')[0].strip().lower()}",
            subject_name=question.split(":")[0].strip(), team_id=_team_hint(m, teams), period="full_game",
            operator=">", threshold=None, display=question, settlement=settlement, usage="projection",
            contract_type="binary", status="closed" if m.get("closed") else ("active" if m.get("active") else ""),
            close_time=m.get("endDate"),
            rules_hash=hashlib.sha1(re.sub(r"\d", "#", desc).encode()).hexdigest()[:10], notes=notes,
            venue="polymarket",
            venue_ref={"market_id": str(m["id"]), "slug": ev.get("slug"), "question": question,
                       "over_index": idx, "over_token": tokens[idx] if idx is not None and idx < len(tokens) else None,
                       "line": m.get("line"), "sports_market_type": mtype})
        if mtype not in SPORTS_MARKET_STAT:
            c.usage, c.excluded_reason = "excluded", f"Polymarket market type {mtype or 'unknown'} is not used"
        elif PERIOD_WORDS.search(question + " " + desc.split(".")[0]):
            c.usage, c.excluded_reason, c.period = "excluded", "partial-game period", "partial"
        elif idx is None or c.venue_ref["over_token"] is None:
            c.usage, c.excluded_reason = "excluded", f"outcome labels {outcomes} have no Over/Yes token"
        elif m.get("closed") or m.get("archived"):
            c.usage, c.excluded_reason = "excluded", "market closed"
        if fixed_thr is not None:
            c.threshold = fixed_thr
        elif m.get("line") is not None:
            line = float(m["line"])
            c.threshold = line if abs(line - round(line)) > 1e-9 else line + 0.5
        elif c.usage == "projection":
            c.usage, c.excluded_reason = "excluded", "no line"
        q = over_quote(m, idx, ticker, now) if c.usage == "projection" and idx is not None else None
        out.append((c, q, m))
    return out


def slug_dates(game: dict[str, Any]) -> list[str]:
    """Candidate slug dates: Polymarket uses the UTC date of kickoff (a 8:20 PM ET game on Dec 6 is
    ``...-2026-12-07-...``); the ET date is tried second. Each candidate is still validated."""
    ko = datetime.fromisoformat(game["kickoff_utc"])
    utc, et = ko.date().isoformat(), ko.astimezone(nflverse.ET).date().isoformat()
    return [utc] if utc == et else [utc, et]
