"""Combine one threshold's quotes from several venues into the interval the ladder estimator uses.

Kalshi is the base venue. Another venue's quote joins only when its contract is comparable
(``relation``):

  equivalent   same payoff in every state: its bid and ask both count
  lower_bound  its YES never pays more than Kalshi's YES (Polymarket resolves Under/No when the
               player does not play, and its TD markets ignore return TDs), so only its bid is a
               valid lower bound; its ask is shown but never lowers the upper bound
  separate     different random variable or settlement: shown with the reason, never used

Rules (docs/pricing.md, "Two venues"):
1. Stale quotes from a second venue are left out (Kalshi keeps its existing stale handling).
2. Comparable quotes merge to the highest bid and the lowest ask. If bid <= ask that interval goes
   to the estimator unchanged; equal endpoints are valid and a one-sided quote improves one bound.
3. If the merged bid exceeds the merged ask across venues, the refresh re-fetches both books once.
   A cross that persists is settled by displayed depth near the competing prices
   (``decide``); the winning venue's own quote is used. Tied or unknown depth falls back to a
   fresh Kalshi quote. Without a recorded decision (replays, backfills) Kalshi is kept.

Depth is used only as this tiebreaker; ordinary midpoints are unchanged.

Third venue (ProphetX, ``layer``): the Kalshi + Polymarket result above is the baseline. A comparable
ProphetX interval is intersected with it: the highest lower bound and lowest upper bound win, so a
redundant (wider) ProphetX quote changes nothing and a new threshold adds one constraint. If the
intervals cross, the conflicting edges are a ProphetX bound and the baseline's opposing bound. After one
recheck, a persistent conflict is decided by gross $1-payout depth within ``depth_window`` of each
price (``decide_layer``). Unknown depth or depth units defer to a fresh baseline; a stale baseline edge
falls back to the missing-coverage policy (the threshold has no quote). The loser's conflicting bound is
discarded and recorded; compatible bounds are kept. ``combine_all`` sorts quotes by venue and ticker, so
the result never depends on provider order.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime
from typing import Any, Iterable

EPS = 1e-9
KALSHI = "kalshi"
POLYMARKET = "polymarket"
PROPHETX = "prophetx"
VENUE_ORDER = (KALSHI, POLYMARKET, PROPHETX)
# Sides of a ProphetX conflict with the baseline.
PX_LOWER_OVER_BASE_UPPER = "prophetx_lower_over_base_upper"
PX_UPPER_UNDER_BASE_LOWER = "prophetx_upper_under_base_lower"
BASE, EQUIVALENT, LOWER_BOUND, SEPARATE = "base", "equivalent", "lower_bound", "separate"
# Which side of a persistent cross the competing prices are on.
K_BID_OVER_OTHER_ASK = "kalshi_bid_over_other_ask"
OTHER_BID_OVER_K_ASK = "other_bid_over_kalshi_ask"


@dataclass
class VenueQuote:
    venue: str
    ticker: str
    bid: float | None
    ask: float | None
    observed_at: datetime | None = None
    stale: bool = False
    relation: str = BASE
    reason: str | None = None
    market_id: str | None = None

    def usable(self) -> tuple[float | None, float | None]:
        """The sides of this quote that may bound Kalshi's YES probability."""
        if self.stale and self.relation != BASE:
            return None, None
        if self.relation in (BASE, EQUIVALENT):
            return self.bid, self.ask
        if self.relation == LOWER_BOUND:
            return self.bid, None
        return None, None


@dataclass
class Resolution:
    """The refresh's decision for a cross that survived the recheck."""

    winner: str  # kalshi | polymarket | prophetx | none (missing-coverage policy)
    basis: str  # depth | fallback | missing_coverage
    side: str  # K_BID_OVER_OTHER_ASK | OTHER_BID_OVER_K_ASK
    kalshi_depth: float | None
    other_depth: float | None
    reason: str
    rechecked: bool = True
    base_venue: str = KALSHI  # the venue whose bound faced the other venue
    other_venue: str = POLYMARKET
    depth_unit: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class Combined:
    bid: float | None
    ask: float | None
    outcome: str  # kalshi_only | unchanged | tightened | filled | resolved | unresolved_cross
    venues: list[dict[str, Any]] = field(default_factory=list)
    cross: dict[str, Any] | None = None
    notes: list[str] = field(default_factory=list)
    prophetx: dict[str, Any] | None = None  # the third-venue layer: outcome, cross, discarded bounds

    @property
    def is_cross(self) -> bool:
        return self.outcome in ("resolved", "unresolved_cross")


def _max(xs: Iterable[float | None]) -> float | None:
    v = [x for x in xs if x is not None]
    return max(v) if v else None


def _min(xs: Iterable[float | None]) -> float | None:
    v = [x for x in xs if x is not None]
    return min(v) if v else None


def _cents(x: float | None) -> str:
    return "–" if x is None else f"{x * 100:.1f}¢".replace(".0¢", "¢")


def combine(quotes: list[VenueQuote], resolution: Resolution | None = None) -> Combined:
    base = [q for q in quotes if q.relation == BASE]
    others = [q for q in quotes if q.relation != BASE]
    k_bid, k_ask = _max(q.bid for q in base), _min(q.ask for q in base)
    usable = [(q, *q.usable()) for q in others]
    o_bid = _max(b for _, b, _ in usable)
    o_ask = _min(a for _, _, a in usable)

    def venues(used_bid: str | None, used_ask: str | None) -> list[dict[str, Any]]:
        out = []
        for q in quotes:
            ub, ua = q.usable()
            role = []
            if used_bid == q.venue and ub is not None and ub == (k_bid if q.relation == BASE else o_bid):
                role.append("bid")
            if used_ask == q.venue and ua is not None and ua == (k_ask if q.relation == BASE else o_ask):
                role.append("ask")
            why = q.reason
            if q.stale and q.relation != BASE:
                why = "stale quote (older than the freshness limit)"
            elif q.relation == LOWER_BOUND and q.ask is not None:
                why = (why + "; " if why else "") + "ask not usable as an upper bound"
            out.append({"venue": q.venue, "ticker": q.ticker, "market_id": q.market_id, "bid": q.bid, "ask": q.ask,
                        "relation": q.relation, "used": "+".join(role) or "none", "reason": why,
                        "observed_at": q.observed_at.isoformat() if q.observed_at else None})
        return out

    if not others:
        return Combined(k_bid, k_ask, "kalshi_only", venues(KALSHI, KALSHI))
    bid, ask = _max([k_bid, o_bid]), _min([k_ask, o_ask])
    bid_from = KALSHI if bid is not None and bid == k_bid else (others[0].venue if bid is not None else None)
    ask_from = KALSHI if ask is not None and ask == k_ask else (others[0].venue if ask is not None else None)

    crossed = bid is not None and ask is not None and bid > ask + EPS
    kalshi_internal = k_bid is not None and k_ask is not None and k_bid > k_ask + EPS
    if crossed and not kalshi_internal:
        other = others[0].venue
        side = OTHER_BID_OVER_K_ASK if (o_bid is not None and k_ask is not None and o_bid > k_ask + EPS) \
            else K_BID_OVER_OTHER_ASK
        cross = {"side": side, "kalshi_bid": k_bid, "kalshi_ask": k_ask, "other_bid": o_bid, "other_ask": o_ask,
                 "other_venue": other}
        if resolution is None:
            return Combined(k_bid, k_ask, "unresolved_cross", venues(KALSHI, KALSHI), cross,
                            [f"{other} and Kalshi crossed; no recheck/depth decision recorded, Kalshi kept"])
        cross["resolution"] = resolution.to_dict()
        if resolution.winner == KALSHI:
            return Combined(k_bid, k_ask, "resolved", venues(KALSHI, KALSHI), cross, [resolution.reason])
        return Combined(o_bid, o_ask, "resolved", venues(other, other), cross, [resolution.reason])

    if k_bid is None and k_ask is None:
        outcome = "filled" if (bid is not None or ask is not None) else "unchanged"
    elif (bid is not None and (k_bid is None or bid > k_bid + EPS)) or (
            ask is not None and (k_ask is None or ask < k_ask - EPS)):
        outcome = "tightened"
    else:
        outcome = "unchanged"
    notes = []
    if outcome == "tightened":
        notes.append(f"combined {_cents(bid)}–{_cents(ask)} (Kalshi {_cents(k_bid)}–{_cents(k_ask)})")
    elif outcome == "filled":
        notes.append(f"threshold filled from {others[0].venue}: {_cents(bid)}–{_cents(ask)}")
    return Combined(bid, ask, outcome, venues(bid_from, ask_from), None, notes)


# -- third venue ------------------------------------------------------------------------------

def _rank(q: VenueQuote) -> tuple[int, str]:
    return (VENUE_ORDER.index(q.venue) if q.venue in VENUE_ORDER else len(VENUE_ORDER), q.ticker)


def combine_all(quotes: list[VenueQuote], resolutions: dict[str, Resolution | None] | None = None) -> Combined:
    """Kalshi + Polymarket (``combine``), then ProphetX (``layer``). Independent of the input order."""
    res = resolutions or {}
    qs = sorted(quotes, key=_rank)
    base_q = [q for q in qs if q.venue != PROPHETX]
    px_q = [q for q in qs if q.venue == PROPHETX]
    base = combine(base_q, res.get(POLYMARKET)) if base_q else Combined(None, None, "none", [])
    return layer(base, base_q, px_q, res.get(PROPHETX)) if px_q else base


def _pools(base: Combined, base_q: list[VenueQuote]) -> tuple[list[tuple[float, VenueQuote]],
                                                               list[tuple[float, VenueQuote]]]:
    """Every usable baseline bound (lower, upper) with its quote, honouring a decided Polymarket cross."""
    winner = (base.cross or {}).get("resolution", {}).get("winner") if base.outcome == "resolved" else None
    lows, highs = [], []
    for q in base_q:
        if winner is not None and q.venue != winner:
            continue
        b, a = q.usable()
        if b is not None:
            lows.append((b, q))
        if a is not None:
            highs.append((a, q))
    return lows, highs


def layer(base: Combined, base_q: list[VenueQuote], px_q: list[VenueQuote],
          resolution: Resolution | None = None) -> Combined:
    lows, highs = _pools(base, base_q)
    if base.outcome == "unresolved_cross":  # Kalshi was kept against Polymarket
        lows = [(v, q) for v, q in lows if q.venue == KALSHI]
        highs = [(v, q) for v, q in highs if q.venue == KALSHI]
    b_lo, b_hi = base.bid, base.ask
    px_lows = [(b, q) for q in px_q if (b := q.usable()[0]) is not None]
    px_highs = [(a, q) for q in px_q if (a := q.usable()[1]) is not None]
    p_lo = _max(v for v, _ in px_lows)
    p_hi = _min(v for v, _ in px_highs)
    info: dict[str, Any] = {"outcome": "unchanged", "cross": None, "discarded": [], "base": [b_lo, b_hi],
                            "quote": [p_lo, p_hi], "base_outcome": base.outcome}
    reasons: dict[str, str] = {}
    lo, hi = b_lo, b_hi
    if p_lo is not None and p_hi is not None and p_lo > p_hi + EPS:
        info["outcome"] = "not_used"
        reasons = {q.ticker: "ProphetX lines at this threshold cross each other" for q in px_q}
        p_lo = p_hi = None
    elif p_lo is None and p_hi is None:
        info["outcome"] = "not_used"
    a_cross = p_lo is not None and b_hi is not None and p_lo > b_hi + EPS
    b_cross = p_hi is not None and b_lo is not None and p_hi < b_lo - EPS
    if a_cross or b_cross:
        side = PX_LOWER_OVER_BASE_UPPER if a_cross else PX_UPPER_UNDER_BASE_LOWER
        opp = [q for v, q in (highs if a_cross else lows) if abs(v - (b_hi if a_cross else b_lo)) < EPS]
        opp_venue = sorted(opp, key=_rank)[0].venue if opp else KALSHI
        info["cross"] = {"side": side, "base_venue": opp_venue, "base_price": b_hi if a_cross else b_lo,
                         "prophetx_price": p_lo if a_cross else p_hi}
        if resolution is not None:
            info["cross"]["resolution"] = resolution.to_dict()
        if resolution is not None and resolution.winner == PROPHETX:
            info["outcome"] = "won_conflict"
            if a_cross:
                keep = [v for v, _ in highs if v >= p_lo - EPS]
                info["discarded"] = [{"venue": q.venue, "ticker": q.ticker, "side": "ask", "value": v,
                                      "why": resolution.reason} for v, q in highs if v < p_lo - EPS]
                lo, hi = p_lo, _min([p_hi, *keep])
            else:
                keep = [v for v, _ in lows if v <= p_hi + EPS]
                info["discarded"] = [{"venue": q.venue, "ticker": q.ticker, "side": "bid", "value": v,
                                      "why": resolution.reason} for v, q in lows if v > p_hi + EPS]
                lo, hi = _max([p_lo, *keep]), p_hi
        elif resolution is not None and resolution.winner == "none":
            info["outcome"] = "dropped"
            lo = hi = None
        else:
            info["outcome"] = "lost_conflict" if resolution is not None else "unresolved_cross"
            why = resolution.reason if resolution is not None else \
                "conflicts with the baseline; no recheck/depth decision recorded, baseline kept"
            info["discarded"] = [{"venue": PROPHETX, "ticker": q.ticker, "side": "bid" if a_cross else "ask",
                                  "value": v, "why": why} for v, q in (px_lows if a_cross else px_highs)
                                 if (v > b_hi + EPS if a_cross else v < b_lo - EPS)]
            # The compatible ProphetX bound cannot tighten here (it lies beyond the baseline edge).
    elif info["outcome"] != "not_used":
        lo, hi = _max([b_lo, p_lo]), _min([b_hi, p_hi])
        if b_lo is None and b_hi is None:
            info["outcome"] = "added"
        elif (lo is not None and (b_lo is None or lo > b_lo + EPS)) or (hi is not None and (b_hi is None or hi < b_hi - EPS)):
            info["outcome"] = "tightened"
    rows = _rows(base, base_q, px_q, lo, hi, lows, highs, info, reasons)
    outcome = base.outcome
    if info["outcome"] in ("tightened", "added", "won_conflict") and outcome in ("kalshi_only", "unchanged", "none"):
        outcome = {"added": "filled", "won_conflict": "resolved"}.get(info["outcome"], "tightened")
    if outcome == "none":
        outcome = "unchanged"
    notes = list(base.notes)
    if info["outcome"] == "tightened":
        notes.append(f"ProphetX {_cents(p_lo)}–{_cents(p_hi)} tightened {_cents(b_lo)}–{_cents(b_hi)} to "
                     f"{_cents(lo)}–{_cents(hi)}")
    elif info["outcome"] == "added":
        notes.append(f"threshold added from ProphetX: {_cents(lo)}–{_cents(hi)}")
    elif info["outcome"] in ("won_conflict", "lost_conflict", "dropped", "unresolved_cross"):
        r = (info["cross"] or {}).get("resolution", {}).get("reason")
        notes.append(f"ProphetX conflict ({info['outcome'].replace('_', ' ')})" + (f": {r}" if r else ""))
    return Combined(lo, hi, outcome, rows, base.cross, notes, info)


def _rows(base: Combined, base_q: list[VenueQuote], px_q: list[VenueQuote], lo: float | None, hi: float | None,
          lows: list, highs: list, info: dict[str, Any], reasons: dict[str, str]) -> list[dict[str, Any]]:
    """Venue rows with the bound each venue actually supplied (ties go to the earlier venue)."""
    allowed = {id(q) for _, q in lows} | {id(q) for _, q in highs}
    gone = {(d["ticker"], d["side"]) for d in info["discarded"]}
    bid_q = ask_q = None
    for q in sorted([*base_q, *px_q], key=_rank):
        if q.venue != PROPHETX and id(q) not in allowed:
            continue
        b, a = q.usable()
        if bid_q is None and b is not None and lo is not None and abs(b - lo) < EPS and (q.ticker, "bid") not in gone:
            bid_q = q
        if ask_q is None and a is not None and hi is not None and abs(a - hi) < EPS and (q.ticker, "ask") not in gone:
            ask_q = q
    by_ticker = {r["ticker"]: r for r in base.venues}
    out = []
    for q in sorted([*base_q, *px_q], key=_rank):
        role = [x for x, w in (("bid", bid_q), ("ask", ask_q)) if w is q]
        why = q.reason
        if q.venue == PROPHETX:
            if q.stale:
                why = "stale quote (older than the freshness limit)"
            elif q.ticker in reasons:
                why = reasons[q.ticker]
            for d in info["discarded"]:
                if d["ticker"] == q.ticker:
                    why = (why + "; " if why else "") + f"{d['side']} discarded: {d['why']}"
        else:
            why = by_ticker.get(q.ticker, {}).get("reason", why)
            for d in info["discarded"]:
                if d["ticker"] == q.ticker:
                    why = (why + "; " if why else "") + f"{d['side']} discarded against ProphetX: {d['why']}"
        out.append({"venue": q.venue, "ticker": q.ticker, "market_id": q.market_id, "bid": q.bid, "ask": q.ask,
                    "relation": q.relation, "used": "+".join(role) or "none", "reason": why,
                    "observed_at": q.observed_at.isoformat() if q.observed_at else None})
    return out


def decide_layer(side: str, base_venue: str, base_depth: float | None, px_depth: float | None, base_fresh: bool,
                 unit: str | None, rechecked: bool = True) -> Resolution:
    """Deeper side wins a persistent ProphetX conflict; unknown depth defers to a fresh baseline."""
    desc = (f"{base_venue} depth {base_depth if base_depth is not None else 'unknown'} vs ProphetX depth "
            f"{px_depth if px_depth is not None else 'unknown'} (gross $1 payout"
            f"{'' if unit in ('contracts', 'stake_usd') else '; ProphetX quantity unit unverified'})")
    if base_depth is not None and px_depth is not None and abs(base_depth - px_depth) > EPS:
        win = PROPHETX if px_depth > base_depth else base_venue
        return Resolution(win, "depth", side, base_depth, px_depth, f"persistent conflict: {win} deeper ({desc})",
                          rechecked, base_venue, PROPHETX, unit)
    why = "depth tied" if base_depth is not None and px_depth is not None else "depth not comparable"
    if base_fresh:
        return Resolution(base_venue, "fallback", side, base_depth, px_depth,
                          f"persistent conflict, {why} ({desc}): fallback to fresh {base_venue} quote", rechecked,
                          base_venue, PROPHETX, unit)
    return Resolution("none", "missing_coverage", side, base_depth, px_depth,
                      f"persistent conflict, {why} and the {base_venue} quote is stale ({desc}): threshold left "
                      f"without a quote", rechecked, base_venue, PROPHETX, unit)


# -- depth tiebreaker -------------------------------------------------------------------------

def _f(x: Any) -> float | None:
    try:
        return None if x is None or x == "" else float(x)
    except (TypeError, ValueError):
        return None


def kalshi_depth(book: dict[str, Any] | None, side: str, price: float, window: float) -> float | None:
    """Contracts within ``window`` of Kalshi's best YES ``side`` price ("bid" or "ask").

    ``book`` is an ``orderbook_fp`` object. YES ask depth comes from the complementary NO bids
    (a NO bid at q is a YES offer at 1 - q). ``None`` when the book is unavailable.
    """
    if book is None:
        return None
    levels = book.get("yes_dollars") if side == "bid" else book.get("no_dollars")
    total = 0.0
    for lvl in levels or []:
        p, q = _f(lvl[0]) if lvl else None, _f(lvl[1]) if len(lvl) > 1 else None
        if p is None or q is None or q <= 0:
            continue
        yes_price = p if side == "bid" else 1 - p
        if (side == "bid" and yes_price >= price - window - EPS) or (side == "ask" and yes_price <= price + window + EPS):
            total += q
    return total


def polymarket_depth(book: dict[str, Any] | None, side: str, price: float, window: float) -> float | None:
    """Shares within ``window`` of the Over/Yes token's best ``side`` price (one share pays $1)."""
    if book is None:
        return None
    total = 0.0
    for lvl in book.get("bids" if side == "bid" else "asks") or []:
        p, q = _f(lvl.get("price")), _f(lvl.get("size"))
        if p is None or q is None or q <= 0:
            continue
        if (side == "bid" and p >= price - window - EPS) or (side == "ask" and p <= price + window + EPS):
            total += q
    return total


def decide(side: str, kalshi_depth_: float | None, other_depth: float | None, kalshi_fresh: bool,
           other_venue: str = POLYMARKET, rechecked: bool = True) -> Resolution:
    """Pick the venue with more displayed depth at the competing prices; else a fresh Kalshi quote."""
    k_side, o_side = ("bid", "ask") if side == K_BID_OVER_OTHER_ASK else ("ask", "bid")
    desc = f"Kalshi {k_side} depth {kalshi_depth_ if kalshi_depth_ is not None else 'unknown'} vs " \
           f"{other_venue} {o_side} depth {other_depth if other_depth is not None else 'unknown'}"
    if kalshi_depth_ is not None and other_depth is not None and abs(kalshi_depth_ - other_depth) > EPS:
        win = KALSHI if kalshi_depth_ > other_depth else other_venue
        return Resolution(win, "depth", side, kalshi_depth_, other_depth,
                          f"persistent cross: {win} deeper ({desc})", rechecked)
    why = "depth tied" if kalshi_depth_ is not None and other_depth is not None else "depth unavailable"
    win = KALSHI if kalshi_fresh else other_venue
    return Resolution(win, "fallback", side, kalshi_depth_, other_depth,
                      f"persistent cross, {why} ({desc}): fallback to "
                      f"{'fresh Kalshi quote' if kalshi_fresh else other_venue + ' (Kalshi quote stale)'}", rechecked)
