"""Public Polymarket market data (read-only, no credentials, no orders).

Endpoints used (verified from this runtime on 2026-12-05, all HTTP 200):
  Gamma  GET https://gamma-api.polymarket.com/sports                 NFL metadata (sport "nfl")
  Gamma  GET https://gamma-api.polymarket.com/events/slug/{slug}     one game's player-props event,
         slug ``nfl-{away}-{home}-{YYYY-MM-DD}-player-props``: team codes are nflverse IDs in lower
         case and the date is kickoff's UTC date (night games carry the next day's date)
  CLOB   POST https://clob.polymarket.com/books  body [{"token_id": ...}]   order books, batched
  CLOB   GET  https://clob.polymarket.com/book?token_id=...                  one order book

Gamma's ``bestBid``/``bestAsk`` belong to the first outcome token. The CLOB books are fetched only
to re-check a threshold that crosses Kalshi and, if the cross persists, to measure depth.
"""

from __future__ import annotations

import gzip
import json
import logging
import os
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Protocol

import httpx

from .kalshi import SourceError

log = logging.getLogger(__name__)

GAMMA_URL = os.environ.get("POLYMARKET_GAMMA_URL", "https://gamma-api.polymarket.com")
CLOB_URL = os.environ.get("POLYMARKET_CLOB_URL", "https://clob.polymarket.com")


def props_slug(away: str, home: str, date: str) -> str:
    """``nfl-cin-cle-2026-12-06-player-props`` for CIN @ CLE kicking off 2026-12-06 (UTC date)."""
    return f"nfl-{away.lower()}-{home.lower()}-{date}-player-props"


class PropSource(Protocol):
    name: str

    def sports(self) -> list[dict[str, Any]]: ...

    def event(self, slug: str) -> dict[str, Any] | None: ...

    def books(self, token_ids: list[str]) -> dict[str, dict[str, Any]]: ...


class PolymarketClient:
    name = "polymarket-live"

    def __init__(self, gamma_url: str = GAMMA_URL, clob_url: str = CLOB_URL, min_interval: float = 0.1,
                 timeout: float = 20.0, max_retries: int = 4, recorder: "PolyRecorder | None" = None):
        self.gamma_url, self.clob_url = gamma_url.rstrip("/"), clob_url.rstrip("/")
        self.min_interval, self.max_retries = min_interval, max_retries
        self._last = 0.0
        self._http = httpx.Client(timeout=timeout, headers={"User-Agent": "fantasy-readonly/0.1"})
        self.recorder = recorder
        self.requests = 0

    def _call(self, method: str, url: str, **kw: Any) -> Any:
        delay = 0.5
        for attempt in range(self.max_retries):
            wait = self.min_interval - (time.monotonic() - self._last)
            if wait > 0:
                time.sleep(wait)
            self._last = time.monotonic()
            try:
                resp = self._http.request(method, url, **kw)
                self.requests += 1
            except httpx.HTTPError as exc:
                log.warning("polymarket %s failed (%s), retry %d", url, exc, attempt + 1)
                time.sleep(delay)
                delay = min(delay * 2, 8)
                continue
            if resp.status_code == 429 or resp.status_code >= 500:
                time.sleep(delay)
                delay = min(delay * 2, 8)
                continue
            if resp.status_code == 404:
                return None
            if resp.status_code >= 400:
                raise SourceError(f"Polymarket {url} returned HTTP {resp.status_code}: {resp.text[:160]}")
            return resp.json()
        raise SourceError(f"Polymarket {url} failed after {self.max_retries} attempts")

    def sports(self) -> list[dict[str, Any]]:
        out = self._call("GET", f"{self.gamma_url}/sports") or []
        if self.recorder:
            self.recorder.sports = out
        return out

    def event(self, slug: str) -> dict[str, Any] | None:
        ev = self._call("GET", f"{self.gamma_url}/events/slug/{slug}")
        if self.recorder:
            self.recorder.events[slug] = ev
        return ev

    def books(self, token_ids: list[str]) -> dict[str, dict[str, Any]]:
        out: dict[str, dict[str, Any]] = {}
        for i in range(0, len(token_ids), 100):
            chunk = token_ids[i: i + 100]
            data = self._call("POST", f"{self.clob_url}/books", json=[{"token_id": t} for t in chunk]) or []
            for b in data:
                if b.get("asset_id"):
                    out[str(b["asset_id"])] = b
        if self.recorder:
            self.recorder.books.update(out)
        return out


class PolyRecorder:
    def __init__(self) -> None:
        self.sports: list[dict[str, Any]] = []
        self.events: dict[str, Any] = {}
        self.books: dict[str, Any] = {}

    def save(self, path: Path, recorded_at: datetime) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        with gzip.open(path, "wt", encoding="utf-8") as fh:
            json.dump({"recorded_at": recorded_at.isoformat(), "sports": self.sports, "events": self.events,
                       "books": self.books}, fh, separators=(",", ":"))


class FixturePolymarket:
    """Replays a recorded capture (or an in-memory dict). Never touches the network."""

    name = "polymarket-fixture"

    def __init__(self, data: dict[str, Any] | Path):
        if isinstance(data, Path):
            with gzip.open(data, "rt", encoding="utf-8") as fh:
                data = json.load(fh)
        self.data = data
        self.recorded_at = datetime.fromisoformat(data["recorded_at"]) if data.get("recorded_at") else \
            datetime.now(timezone.utc)

    def sports(self) -> list[dict[str, Any]]:
        return list(self.data.get("sports") or [{"sport": "nfl", "series": "fixture"}])

    def event(self, slug: str) -> dict[str, Any] | None:
        return (self.data.get("events") or {}).get(slug)

    def books(self, token_ids: list[str]) -> dict[str, dict[str, Any]]:
        b = self.data.get("books") or {}
        return {t: b[t] for t in token_ids if t in b}
