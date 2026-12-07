"""Public Kalshi market data (read-only, no credentials).

Endpoints used (verified against docs.kalshi.com on 2026-12-04):
  GET /events?series_ticker=&status=open&with_nested_markets=true&limit=200&cursor=
  GET /events/{event_ticker}?with_nested_markets=true
  GET /markets/orderbooks?tickers=...      (<= 100 tickers per request)
  GET /markets/candlesticks?market_tickers=a,b&start_ts&end_ts&period_interval=1
       (<= 100 tickers, <= 10,000 candle periods in total per request)
Pagination is cursor based: pass the returned ``cursor`` back until it is empty.
Rate limits are token buckets; a 429 carries no Retry-After, so back off
exponentially.
"""

from __future__ import annotations

import gzip
import json
import logging
import os
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Protocol

import httpx

log = logging.getLogger(__name__)

BASE_URL = os.environ.get("KALSHI_BASE_URL", "https://api.elections.kalshi.com/trade-api/v2")


class SourceError(RuntimeError):
    """A source failed; the message is shown to users as-is."""


class MarketSource(Protocol):
    name: str

    def open_events(self, series: str) -> list[dict[str, Any]]: ...

    def event(self, event_ticker: str) -> dict[str, Any] | None: ...

    def orderbooks(self, tickers: list[str]) -> dict[str, dict[str, Any]]: ...

    def candles(self, tickers: list[str], start: datetime, end: datetime) -> dict[str, list[dict[str, Any]]]: ...

    def now(self) -> datetime: ...


class KalshiClient:
    name = "kalshi-live"

    def __init__(self, base_url: str = BASE_URL, min_interval: float = 0.07, timeout: float = 30.0,
                 max_retries: int = 6, recorder: "Recorder | None" = None):
        self.base_url = base_url.rstrip("/")
        self.min_interval = min_interval
        self.max_retries = max_retries
        self._last = 0.0
        self._http = httpx.Client(timeout=timeout, headers={"User-Agent": "fantasy-kalshi-readonly/0.1"})
        self.recorder = recorder
        self.requests = 0

    def now(self) -> datetime:
        return datetime.now(timezone.utc)

    def _get(self, path: str, params: Any = None) -> dict[str, Any]:
        url = f"{self.base_url}{path}"
        delay = 0.5
        for attempt in range(self.max_retries):
            wait = self.min_interval - (time.monotonic() - self._last)
            if wait > 0:
                time.sleep(wait)
            self._last = time.monotonic()
            try:
                resp = self._http.get(url, params=params)
                self.requests += 1
            except httpx.HTTPError as exc:
                log.warning("kalshi %s failed (%s), retry %d", path, exc, attempt + 1)
                time.sleep(delay)
                delay = min(delay * 2, 16)
                continue
            if resp.status_code == 429 or resp.status_code >= 500:
                log.warning("kalshi %s -> %s, backing off %.1fs", path, resp.status_code, delay)
                time.sleep(delay)
                delay = min(delay * 2, 16)
                continue
            if resp.status_code == 404:
                return {}
            if resp.status_code >= 400:
                raise SourceError(f"Kalshi {path} returned HTTP {resp.status_code}: {resp.text[:200]}")
            return resp.json()
        raise SourceError(f"Kalshi {path} failed after {self.max_retries} attempts (rate limit or network)")

    def open_events(self, series: str) -> list[dict[str, Any]]:
        events: list[dict[str, Any]] = []
        cursor = None
        while True:
            params: dict[str, Any] = {"series_ticker": series, "status": "open", "with_nested_markets": "true",
                                      "limit": 200}
            if cursor:
                params["cursor"] = cursor
            page = self._get("/events", params)
            events.extend(page.get("events") or [])
            cursor = page.get("cursor")
            if not cursor or not page.get("events"):
                break
        if self.recorder:
            self.recorder.events.setdefault(series, []).extend(events)
        return events

    def event(self, event_ticker: str) -> dict[str, Any] | None:
        data = self._get(f"/events/{event_ticker}", {"with_nested_markets": "true"})
        ev = data.get("event")
        if not ev:
            return None
        if "markets" not in ev and data.get("markets") is not None:
            ev = {**ev, "markets": data["markets"]}
        if self.recorder:
            self.recorder.single_events[event_ticker] = ev
        return ev

    def orderbooks(self, tickers: list[str]) -> dict[str, dict[str, Any]]:
        out: dict[str, dict[str, Any]] = {}
        for i in range(0, len(tickers), 100):
            chunk = tickers[i: i + 100]
            data = self._get("/markets/orderbooks", [("tickers", t) for t in chunk])
            for ob in data.get("orderbooks") or []:
                out[ob["ticker"]] = ob.get("orderbook_fp") or {}
        if self.recorder:
            self.recorder.orderbooks.update(out)
        return out

    def candles(self, tickers: list[str], start: datetime, end: datetime) -> dict[str, list[dict[str, Any]]]:
        out: dict[str, list[dict[str, Any]]] = {}
        minutes = max(1, int((end - start).total_seconds() // 60))
        per_req = max(1, min(100, 10000 // minutes))
        for i in range(0, len(tickers), per_req):
            chunk = tickers[i: i + per_req]
            data = self._get("/markets/candlesticks", {
                "market_tickers": ",".join(chunk), "start_ts": int(start.timestamp()),
                "end_ts": int(end.timestamp()), "period_interval": 1, "include_latest_before_start": "true"})
            for m in data.get("markets") or []:
                out[m.get("market_ticker") or m.get("ticker")] = m.get("candlesticks") or []
        if self.recorder:
            self.recorder.candles.update(out)
        return out


class Recorder:
    """Collects raw responses so a refresh can be replayed offline."""

    def __init__(self) -> None:
        self.events: dict[str, list[dict[str, Any]]] = {}
        self.single_events: dict[str, dict[str, Any]] = {}
        self.orderbooks: dict[str, dict[str, Any]] = {}
        self.candles: dict[str, list[dict[str, Any]]] = {}

    def save(self, path: Path, recorded_at: datetime, note: str) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        body = {"recorded_at": recorded_at.isoformat(), "note": note, "events": self.events,
                "single_events": self.single_events, "orderbooks": self.orderbooks, "candles": self.candles}
        with gzip.open(path, "wt", encoding="utf-8") as fh:
            json.dump(body, fh, separators=(",", ":"))


class FixtureKalshi:
    """Replays a recorded Kalshi capture. Never touches the network."""

    name = "kalshi-fixture"

    def __init__(self, path: Path):
        with gzip.open(path, "rt", encoding="utf-8") as fh:
            self.data = json.load(fh)
        self.recorded_at = datetime.fromisoformat(self.data["recorded_at"])
        self.note = self.data.get("note", "")

    def now(self) -> datetime:
        return self.recorded_at

    def open_events(self, series: str) -> list[dict[str, Any]]:
        return list(self.data["events"].get(series, []))

    def event(self, event_ticker: str) -> dict[str, Any] | None:
        return self.data["single_events"].get(event_ticker)

    def orderbooks(self, tickers: list[str]) -> dict[str, dict[str, Any]]:
        return {t: self.data["orderbooks"][t] for t in tickers if t in self.data["orderbooks"]}

    def candles(self, tickers: list[str], start: datetime, end: datetime) -> dict[str, list[dict[str, Any]]]:
        return {t: self.data["candles"][t] for t in tickers if t in self.data["candles"]}


def iter_markets(events: Iterable[dict[str, Any]]) -> Iterable[tuple[dict[str, Any], dict[str, Any]]]:
    for ev in events:
        for m in ev.get("markets") or []:
            yield ev, m
