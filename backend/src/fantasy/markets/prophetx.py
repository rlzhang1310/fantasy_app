"""Normalise ProphetX player-prop markets into the shared ``Contract`` and ``Quote`` types.

Scope (first implementation): full-game ``player_total_passing_yards``, ``player_total_rushing_yards``,
``player_total_receiving_yards`` and ``player_total_receptions``. TDs, kicker props and operator
fantasy-point markets are not used (TD contracts carry receiver-credit language that needs its own
review).

Prices. ``selection.price`` is American odds for buying that selection. It is converted with
``p = 100 / (a + 100)`` for ``a > 0`` and ``p = |a| / (|a| + 100)`` for ``a < 0``. The fee-adjusted
fields are kept only for display, so every venue stays on a pre-fee basis. At one strike:

  upper bound of P(over) = cheapest price to buy Over
  lower bound of P(over) = 1 - cheapest price to buy Under

Invalid odds (|a| < 100, non-numeric) and zero-quantity offers are ignored. A missing quantity is
unknown, not zero. A snapshot whose lower bound exceeds its upper bound is rejected. A one-sided line
gives one bound. Bounds are rounded outward to 6 decimals.

Thresholds use the survival convention: "over 62.5" is ``P(X > 62.5)``, the same outcome as "63+".
A whole-number strike can push (void at exactly N), so it is not equivalent to N+ or (N+1)+ and is
excluded.

Settlement (ProphetX CFTC filing 2026-08-04, Appendix A-1, section I.1): "require all referenced
players to be active ... must participate in at least one (1) snap in the event for contracts to be
valid"; overtime counts (section A); official NFL statistics, corrections within 48 hours. Kalshi
(``player_prop_fair_price_if_no_play``) settles at the pre-game fair price if an active player
appears in no live play. Both prices are therefore conditional on playing; the relation is set in
``config/estimation.toml`` ``[venues.prophetx_relation]``.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from datetime import datetime
from decimal import ROUND_CEILING, ROUND_FLOOR, Decimal, InvalidOperation
from typing import Any

from ..config import estimation
from ..sources import teams as team_table
from .combine import SEPARATE
from .identity import RosterIndex
from .normalize import Contract
from .quotes import ONE, Quote

SUB_TYPE_STAT: dict[str, str] = {
    "player_total_passing_yards": "pass_yds",
    "player_total_rushing_yards": "rush_yds",
    "player_total_receiving_yards": "rec_yds",
    "player_total_receptions": "rec",
}
STAT_LABEL = {"pass_yds": "passing yards", "rush_yds": "rushing yards", "rec_yds": "receiving yards",
              "rec": "receptions"}
STAT_WORDS = re.compile(
    r"\s*[-–:|(]?\s*\b(player\s+)?(total\s+)?(passing\s+yards|rushing\s+yards|receiving\s+yards|receptions|"
    r"pass(ing)?\s+yds|rush(ing)?\s+yds|rec(eiving)?\s+yds)\b.*$", re.I)
PARTIAL = re.compile(r"\b(1st|2nd|3rd|4th|first|second|third|fourth)\s+(half|quarter)\b|\b[1-4][hq]\b", re.I)
SIDE = re.compile(r"\b(over|under)\b", re.I)
Q6 = Decimal("0.000001")

SETTLEMENT_TEXT = {
    "px_player_stat_void_without_snap": "ProphetX voids unless the player is active and takes at least one snap "
                                        "(Kalshi: fair price if the player appears in no live play)",
}


def american_to_prob(a: Any) -> Decimal | None:
    """Implied probability of American odds, or ``None`` for invalid odds."""
    try:
        d = Decimal(str(a))
    except (InvalidOperation, TypeError, ValueError):
        return None
    if not d.is_finite() or abs(d) < 100:
        return None
    return Decimal(100) / (d + 100) if d > 0 else abs(d) / (abs(d) + 100)


def settlement_class(sub_type: str) -> str:
    return (estimation().get("venues", {}).get("prophetx_settlement") or {}).get(sub_type, "px_unverified")


def relation(px_settlement: str, base_settlement: str | None) -> tuple[str, str]:
    """(relation to the ladder's Kalshi contracts, reason). Checked for exact matches and new thresholds."""
    v = estimation().get("venues", {})
    rel = (v.get("prophetx_relation") or {}).get(px_settlement, SEPARATE)
    text = SETTLEMENT_TEXT.get(px_settlement, f"ProphetX settlement {px_settlement} not verified")
    if rel == SEPARATE:
        return SEPARATE, text
    compatible = (v.get("prophetx_compatible_base") or {}).get(px_settlement) or []
    if base_settlement not in compatible:
        return SEPARATE, (f"no-play rule mismatch: {text}; this ladder's Kalshi settlement is "
                          f"{base_settlement or 'unknown'}")
    return rel, text


def team_of_competitor(comp: dict[str, Any]) -> str | None:
    """nflverse team ID for a ProphetX competitor (abbreviation, full name or nickname)."""
    ab = (comp.get("abbreviation") or "").upper()
    names = [(comp.get(k) or "").lower().strip() for k in ("name", "display_name")]
    for t in team_table.TEAMS:
        if ab and ab in (t.team_id, t.kalshi_code):
            return t.team_id
        for n in names:
            if n and (n == t.full_name.lower() or n == t.nickname.lower() or n.endswith(" " + t.nickname.lower())):
                return t.team_id
    return None


def match_event(events: list[dict[str, Any]], game: dict[str, Any]) -> tuple[dict[str, Any] | None, str]:
    """The ProphetX sport event for one of our games: same two clubs, start within 12 h of kickoff."""
    want = {game["away_team"], game["home_team"]}
    ko = datetime.fromisoformat(game["kickoff_utc"])
    hits, why = [], "no ProphetX event for this game"
    for ev in events:
        teams = {team_of_competitor(c) for c in ev.get("competitors") or []}
        if teams != want:
            continue
        try:
            st = datetime.fromisoformat(str(ev.get("scheduled")).replace("Z", "+00:00"))
        except ValueError:
            why = f"event {ev.get('event_id')} has no start time"
            continue
        if abs((st - ko).total_seconds()) > 12 * 3600:
            why = f"event {ev.get('event_id')} starts {ev.get('scheduled')}, not at this kickoff"
            continue
        if (ev.get("status") or "scheduled").lower() not in ("scheduled", "not_started", "open", ""):
            why = f"event {ev.get('event_id')} status {ev.get('status')}"
            continue
        hits.append(ev)
    if len(hits) > 1:
        return None, f"{len(hits)} ProphetX events match this game"
    return (hits[0], "ok") if hits else (None, why)


def _flat(sel: Any) -> list[dict[str, Any]]:
    if isinstance(sel, dict):
        return [sel]
    if isinstance(sel, list):
        return [s for x in sel for s in _flat(x)]
    return []


def _clean(name: str) -> str:
    return re.sub(r"\s+", " ", name).strip(" -–:|")


def player_name(m: dict[str, Any], sels: list[dict[str, Any]]) -> tuple[str | None, str | None]:
    """(player name, why ambiguous). Explicit player fields first, then the market title, then selections."""
    for k in ("player_name", "participant_name", "player"):
        v = m.get(k)
        if isinstance(v, dict):
            v = v.get("name") or v.get("display_name")
        if isinstance(v, str) and v.strip():
            return _clean(v), None
    for k in ("display_name", "name"):
        v = m.get(k)
        if isinstance(v, str) and STAT_WORDS.search(v):
            n = _clean(STAT_WORDS.sub("", v))
            if n:
                return n, None
    names = {_clean(SIDE.split(s.get("name") or "")[0]) for s in sels}
    names.discard("")
    if len(names) == 1:
        return names.pop(), None
    return None, ("selection names disagree on the player" if names else "market carries no player name")


@dataclass
class PxLine:
    """One strike of one ProphetX market, both sides, best levels and depth inputs."""

    contract: Contract
    quote: Quote | None
    over: list[tuple[Decimal, Decimal | None]] = field(default_factory=list)  # (p_buy_over, quantity)
    under: list[tuple[Decimal, Decimal | None]] = field(default_factory=list)


def _levels(sels: list[dict[str, Any]]) -> list[tuple[Decimal, Decimal | None]]:
    out = []
    for s in sels:
        p = american_to_prob(s.get("price"))
        if p is None or not (0 < p < 1):
            continue
        q = s.get("quantity")
        try:
            qd = Decimal(str(q)) if q is not None else None
        except InvalidOperation:
            qd = None
        if qd is not None and qd <= 0:
            continue  # zero-size offer
        out.append((p, qd))
    return out


def line_quote(ticker: str, over: list, under: list, now: datetime) -> tuple[Quote | None, str | None]:
    """Quote (YES = Over) from both sides' levels, or (None, reason)."""
    best_o = min((p for p, _ in over), default=None)
    best_u = min((p for p, _ in under), default=None)
    if best_o is None and best_u is None:
        return None, "no executable price on either side"
    upper = best_o.quantize(Q6, rounding=ROUND_CEILING) if best_o is not None else None
    lower = (ONE - best_u).quantize(Q6, rounding=ROUND_FLOOR) if best_u is not None else None
    if lower is not None and upper is not None and lower > upper:
        return None, f"internally crossed snapshot (buy Over {upper}, buy Under {best_u})"
    o_q = next((q for p, q in over if p == best_o), None)
    u_q = next((q for p, q in under if p == best_u), None)
    no_bid = (ONE - upper) if upper is not None else None
    return Quote(ticker, lower, upper, no_bid, u_q, o_q, now, "prophetx"), None


def depth(levels: list[tuple[Decimal, Decimal | None]], window: float, unit: str) -> float | None:
    """Gross $1-payout size within ``window`` of the best price on one side; ``None`` if not comparable.

    ``unit`` is ``[venues] prophetx_quantity_unit``: ``contracts`` ($1-payout contracts, counted as is),
    ``stake_usd`` (taker stake in dollars, payout = stake / p) or ``unknown`` (never compared).
    """
    if unit not in ("contracts", "stake_usd") or not levels:
        return None
    best = min(p for p, _ in levels)
    total = 0.0
    for p, q in levels:
        if float(p) <= float(best) + window + 1e-9:
            if q is None:
                return None  # depth not exposed for a level we would count
            total += float(q) if unit == "contracts" else float(q) / float(p)
    return total


def normalize_markets(markets: list[dict[str, Any]], game: dict[str, Any], gk: str, event_id: str,
                      roster: RosterIndex, now: datetime) -> list[PxLine]:
    """Every strike of every relevant market -> ``PxLine``. Unused or unmatchable lines carry a reason."""
    teams = (game["away_team"], game["home_team"])
    out: list[PxLine] = []
    for m in markets:
        sub = m.get("sub_type") or ""
        if sub not in SUB_TYPE_STAT:
            continue  # other markets (game lines, TDs, kicker, fantasy points) are not ingested
        stat = SUB_TYPE_STAT[sub]
        sels = _flat(m.get("selections"))
        name, why_name = player_name(m, sels)
        title = " ".join(str(m.get(k) or "") for k in ("name", "display_name"))
        by_strike: dict[str, dict[str, list[dict[str, Any]]]] = {}
        side_problem = None
        for s in sels:
            side = {x.lower() for x in SIDE.findall(s.get("name") or "")}
            if len(side) != 1:
                side_problem = f"selection {s.get('name')!r} has no single Over/Under side"
                continue
            strike = s.get("strike") if s.get("strike") is not None else m.get("strike")
            if strike is None:
                side_problem = "selection without a strike"
                continue
            try:
                key = format(Decimal(str(strike)).normalize(), "f")
            except InvalidOperation:
                continue
            by_strike.setdefault(key, {"over": [], "under": []})[side.pop()].append(s)
        team_id, team_note = None, None
        if name:
            hits = [t for t in teams if (mm := roster.match(name, t)).player is not None
                    and mm.method in ("name+team", "initial+last+team")]
            if len(hits) == 1:
                team_id = hits[0]
            elif len(hits) > 1:
                team_note = f"{name!r} matches a player on both teams"
        settlement = settlement_class(sub)
        for strike, sides in sorted(by_strike.items(), key=lambda kv: Decimal(kv[0])):
            thr = float(Decimal(strike))
            ticker = f"PX-{m.get('id')}-{strike}"
            c = Contract(
                ticker=ticker, event_ticker=f"PX:{event_id}", series=f"PX:{sub}", game_key=gk, stat=stat,
                subject_type="player", subject_key=f"px:{(name or '').lower()}", subject_name=name or "",
                team_id=team_id, period="full_game", operator=">", threshold=thr,
                display=f"{name or '?'}: {STAT_LABEL[stat]} over {strike}", settlement=settlement,
                usage="projection", contract_type="binary", status="active", close_time=None,
                rules_hash=hashlib.sha1(f"{sub}|{settlement}".encode()).hexdigest()[:10], venue="prophetx",
                venue_ref={"market_id": str(m.get("id")), "event_id": str(event_id), "sub_type": sub,
                           "strike": strike, "market_name": m.get("display_name") or m.get("name"),
                           "over_strike_ids": sorted({str(s["strike_id"]) for s in sides["over"] if s.get("strike_id")}),
                           "under_strike_ids": sorted({str(s["strike_id"]) for s in sides["under"]
                                                       if s.get("strike_id")}),
                           "adjusted_taker_over": [s.get("adjusted_taker_price") for s in sides["over"]],
                           "adjusted_taker_under": [s.get("adjusted_taker_price") for s in sides["under"]]})
            over, under = _levels(sides["over"]), _levels(sides["under"])
            q, why_q = line_quote(ticker, over, under, now)
            if why_name:
                c.usage, c.excluded_reason = "excluded", f"ambiguous player: {why_name}"
            elif team_note:
                c.usage, c.excluded_reason = "excluded", f"ambiguous player: {team_note}"
            elif PARTIAL.search(title):
                c.usage, c.excluded_reason, c.period = "excluded", "partial-game period", "partial"
            elif thr == int(thr):
                c.usage, c.excluded_reason = "excluded", (f"whole-number line {strike} can push (void at exactly "
                                                          f"{strike}); not the same outcome as {int(thr)}+ or "
                                                          f"{int(thr) + 1}+")
            elif why_q:
                c.usage, c.excluded_reason = "excluded", why_q
            elif side_problem:
                c.notes.append(side_problem)
            out.append(PxLine(c, q if c.usage == "projection" else None, over, under))
    return out
