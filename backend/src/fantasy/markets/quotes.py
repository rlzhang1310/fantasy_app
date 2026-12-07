"""Quote parsing.

Kalshi order books return bids only. The YES bid is the best (highest) YES bid;
the YES ask is one dollar minus the best NO bid. Prices are fixed-point dollar
strings with up to four decimals, so they are parsed with ``Decimal`` and never
assumed to sit on a whole-cent grid. A missing side stays ``None``.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal, InvalidOperation
from typing import Any

ONE = Decimal("1")
ZERO = Decimal("0")


def parse_fixed(value: Any) -> Decimal | None:
    """Parse a Kalshi fixed-point string ("0.4200", "13.00") into a Decimal."""
    if value is None or value == "":
        return None
    try:
        d = Decimal(str(value))
    except InvalidOperation:
        return None
    if not d.is_finite():
        return None
    return d


def _best(levels: list[list[str]] | None) -> tuple[Decimal | None, Decimal | None]:
    """Best (highest-priced) bid level with positive size, as (price, size)."""
    best_p: Decimal | None = None
    best_q: Decimal | None = None
    for level in levels or []:
        if len(level) < 2:
            continue
        price, qty = parse_fixed(level[0]), parse_fixed(level[1])
        if price is None or qty is None or qty <= 0 or price <= 0 or price >= 1:
            continue
        if best_p is None or price > best_p:
            best_p, best_q = price, qty
    return best_p, best_q


@dataclass(frozen=True)
class Quote:
    ticker: str
    yes_bid: Decimal | None
    yes_ask: Decimal | None
    no_bid: Decimal | None
    yes_bid_size: Decimal | None
    no_bid_size: Decimal | None
    observed_at: datetime
    source: str  # orderbook | market_listing | candlestick
    source_ts: datetime | None = None

    @property
    def bid(self) -> float | None:
        return float(self.yes_bid) if self.yes_bid is not None else None

    @property
    def ask(self) -> float | None:
        return float(self.yes_ask) if self.yes_ask is not None else None

    @property
    def two_sided(self) -> bool:
        return self.yes_bid is not None and self.yes_ask is not None

    @property
    def spread(self) -> float | None:
        if not self.two_sided:
            return None
        return float(self.yes_ask - self.yes_bid)  # type: ignore[operator]

    @property
    def mid(self) -> float | None:
        if not self.two_sided:
            return None
        return float((self.yes_bid + self.yes_ask) / 2)  # type: ignore[operator]

    @classmethod
    def from_orderbook(cls, ticker: str, book: dict[str, Any], observed_at: datetime) -> "Quote":
        """Build from an ``orderbook_fp`` object: {"yes_dollars": [...], "no_dollars": [...]}."""
        yes_bid, yes_size = _best(book.get("yes_dollars"))
        no_bid, no_size = _best(book.get("no_dollars"))
        yes_ask = (ONE - no_bid) if no_bid is not None else None
        return cls(ticker, yes_bid, yes_ask, no_bid, yes_size, no_size, observed_at, "orderbook")

    @classmethod
    def from_market(cls, market: dict[str, Any], observed_at: datetime) -> "Quote":
        """Fallback from a market listing's top-of-book fields.

        Listings report 0.0000 for a missing YES bid and 1.0000 for a missing
        ask, so those values are treated as missing sides.
        """
        yes_bid = parse_fixed(market.get("yes_bid_dollars"))
        no_bid = parse_fixed(market.get("no_bid_dollars"))
        if yes_bid is not None and yes_bid <= 0:
            yes_bid = None
        if no_bid is not None and no_bid <= 0:
            no_bid = None
        yes_ask = (ONE - no_bid) if no_bid is not None else None
        return cls(market["ticker"], yes_bid, yes_ask, no_bid, None, None, observed_at, "market_listing")

    @classmethod
    def from_candle(cls, ticker: str, candle: dict[str, Any], observed_at: datetime) -> "Quote":
        """Pregame candlestick close: YES bid close and YES ask close."""
        yb = parse_fixed((candle.get("yes_bid") or {}).get("close_dollars"))
        ya = parse_fixed((candle.get("yes_ask") or {}).get("close_dollars"))
        if yb is not None and yb <= 0:
            yb = None
        if ya is not None and ya >= 1:
            ya = None
        no_bid = (ONE - ya) if ya is not None else None
        return cls(ticker, yb, ya, no_bid, None, None, observed_at, "candlestick", observed_at)

    def to_row(self) -> dict[str, Any]:
        f = lambda d: None if d is None else format(d, "f")  # noqa: E731
        return {
            "ticker": self.ticker, "yes_bid": f(self.yes_bid), "yes_ask": f(self.yes_ask),
            "no_bid": f(self.no_bid), "yes_bid_size": f(self.yes_bid_size), "no_bid_size": f(self.no_bid_size),
            "observed_at": self.observed_at.isoformat(), "source": self.source,
            "source_ts": self.source_ts.isoformat() if self.source_ts else None,
        }

    @classmethod
    def from_row(cls, row: dict[str, Any]) -> "Quote":
        def ts(v: str | None) -> datetime | None:
            return datetime.fromisoformat(v) if v else None
        return cls(
            row["ticker"], parse_fixed(row["yes_bid"]), parse_fixed(row["yes_ask"]), parse_fixed(row["no_bid"]),
            parse_fixed(row.get("yes_bid_size")), parse_fixed(row.get("no_bid_size")),
            ts(row["observed_at"]), row["source"], ts(row.get("source_ts")),  # type: ignore[arg-type]
        )
