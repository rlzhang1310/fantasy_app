"""ProphetX Affiliate Market Data API (read-only, API key, no orders).

Docs: https://docs.prophetx.co/docs/market-data-integration (read 2026-12-05).

  Production  https://cash.api.prophetx.co/partner     (``PROPHETX_BASE_URL`` overrides;
  Sandbox     https://api.sandbox.prophetx.dev/partner   ``PROPHETX_ENV=sandbox`` selects it)

  GET /affiliate/get_tournaments?has_active_events=true            discovery (cached on disk)
  GET /affiliate/get_sport_events?tournament_id={id}                discovery (cached on disk)
  GET /v4/affiliate/get_multiple_markets?event_ids=a,b&get_all_market=true   quotes, <= 65 events per call
  GET /v4/affiliate/get_markets?event_id={id}&get_all_market=true            one game (diagnostics)

Authentication is the raw key in the ``Authorization`` header (no ``Bearer`` prefix). The key is
read from ``PROPHETX_API_KEY`` on the server only. It is never logged, recorded in a capture, written
to the discovery cache or put in an error message. ``market_types`` filters are never sent, because
they would drop player props; props are selected client-side by ``sub_type``.

Every response is wrapped as ``{"data": ...}``. ``get_multiple_markets`` normally returns ``data`` keyed
by event ID; a flat list of markets carrying ``event_id`` is also accepted and grouped here.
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

from ..config import DATA_DIR
from .kalshi import SourceError

log = logging.getLogger(__name__)

PROD_URL = "https://cash.api.prophetx.co/partner"
SANDBOX_URL = "https://api.sandbox.prophetx.dev/partner"
BATCH = 65  # documented event_ids limit of get_multiple_markets
CACHE_DIR = DATA_DIR / "cache" / "prophetx"


def base_url() -> str:
    if os.environ.get("PROPHETX_BASE_URL"):
        return os.environ["PROPHETX_BASE_URL"]
    return SANDBOX_URL if os.environ.get("PROPHETX_ENV", "").lower() == "sandbox" else PROD_URL


def api_key() -> str | None:
    """The server-side key, or ``None`` when ProphetX is not configured."""
    k = (os.environ.get("PROPHETX_API_KEY") or "").strip()
    return k or None


class FeedUnauthorized(SourceError):
    """HTTP 401/403: the key is missing, wrong or not entitled. Never retried."""


class MarketFeed(Protocol):
    name: str

    def tournaments(self) -> list[dict[str, Any]]: ...

    def sport_events(self, tournament_id: Any) -> list[dict[str, Any]]: ...

    def multiple_markets(self, event_ids: list[str]) -> dict[str, list[dict[str, Any]]]: ...


def group_markets(data: Any, requested: list[str]) -> dict[str, list[dict[str, Any]]]:
    """``data`` of get_multiple_markets -> markets by event ID (string). Accepts the keyed and flat forms.

    Requested events missing from a keyed response map to ``[]`` (no listed props). A flat list only
    tells us about events it mentions, so a missing event there stays absent (unknown).
    """
    out: dict[str, list[dict[str, Any]]] = {}
    if isinstance(data, dict):
        for k, v in data.items():
            out[str(k)] = list(v or []) if isinstance(v, list) else []
        for e in requested:
            out.setdefault(str(e), [])
    elif isinstance(data, list):
        for m in data:
            if isinstance(m, dict) and m.get("event_id") is not None:
                out.setdefault(str(m["event_id"]), []).append(m)
    return out


class ProphetXClient:
    name = "prophetx-live"

    def __init__(self, key: str, url: str | None = None, min_interval: float = 0.2, timeout: float = 20.0,
                 max_retries: int = 4, recorder: "PxRecorder | None" = None,
                 transport: httpx.BaseTransport | None = None):
        if not key:
            raise ValueError("ProphetX key required")
        self.url = (url or base_url()).rstrip("/")
        self.min_interval, self.max_retries = min_interval, max_retries
        self._last = 0.0
        # The key lives only in this client's default headers.
        self._http = httpx.Client(timeout=timeout, transport=transport, headers={
            "Authorization": key, "Accept": "application/json", "Accept-Encoding": "gzip",
            "User-Agent": "fantasy-readonly/0.1"})
        self.recorder = recorder
        self.requests = 0

    def _get(self, path: str, params: dict[str, Any]) -> Any:
        delay = 0.5
        url = f"{self.url}{path}"
        for attempt in range(self.max_retries):
            wait = self.min_interval - (time.monotonic() - self._last)
            if wait > 0:
                time.sleep(wait)
            self._last = time.monotonic()
            try:
                resp = self._http.get(url, params=params)
                self.requests += 1
            except httpx.HTTPError as exc:
                log.warning("prophetx %s failed (%s), retry %d", path, type(exc).__name__, attempt + 1)
                time.sleep(delay)
                delay = min(delay * 2, 8)
                continue
            if resp.status_code in (401, 403):
                raise FeedUnauthorized(f"ProphetX {path} returned HTTP {resp.status_code} (check PROPHETX_API_KEY)")
            if resp.status_code == 429 or resp.status_code >= 500:
                log.warning("prophetx %s HTTP %d, backing off %.1fs", path, resp.status_code, delay)
                time.sleep(delay)
                delay = min(delay * 2, 8)
                continue
            if resp.status_code == 404:
                return None
            if resp.status_code >= 400:
                raise SourceError(f"ProphetX {path} returned HTTP {resp.status_code}: {resp.text[:160]}")
            body = resp.json()
            return body.get("data") if isinstance(body, dict) else body
        raise SourceError(f"ProphetX {path} failed after {self.max_retries} attempts")

    def tournaments(self) -> list[dict[str, Any]]:
        data = self._get("/affiliate/get_tournaments", {"has_active_events": "true"}) or {}
        out = list(data.get("tournaments") or []) if isinstance(data, dict) else list(data)
        if self.recorder:
            self.recorder.tournaments = out
        return out

    def sport_events(self, tournament_id: Any) -> list[dict[str, Any]]:
        data = self._get("/affiliate/get_sport_events", {"tournament_id": tournament_id}) or {}
        out = list(data.get("sport_events") or []) if isinstance(data, dict) else list(data)
        if self.recorder:
            self.recorder.sport_events[str(tournament_id)] = out
        return out

    def multiple_markets(self, event_ids: list[str]) -> dict[str, list[dict[str, Any]]]:
        out: dict[str, list[dict[str, Any]]] = {}
        for i in range(0, len(event_ids), BATCH):
            chunk = [str(e) for e in event_ids[i: i + BATCH]]
            data = self._get("/v4/affiliate/get_multiple_markets",
                             {"event_ids": ",".join(chunk), "get_all_market": "true"})
            out.update(group_markets(data, chunk))
        if self.recorder:
            self.recorder.markets.update(out)
        return out

    def markets(self, event_id: str) -> list[dict[str, Any]]:
        """One event's markets (diagnostics only)."""
        data = self._get("/v4/affiliate/get_markets", {"event_id": event_id, "get_all_market": "true"})
        return list(data or []) if isinstance(data, list) else group_markets(data, [event_id]).get(str(event_id), [])


class PxRecorder:
    """Captures responses (never request headers) for replay."""

    def __init__(self) -> None:
        self.tournaments: list[dict[str, Any]] = []
        self.sport_events: dict[str, Any] = {}
        self.markets: dict[str, Any] = {}

    def save(self, path: Path, recorded_at: datetime) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        with gzip.open(path, "wt", encoding="utf-8") as fh:
            json.dump({"recorded_at": recorded_at.isoformat(), "synthetic": False, "tournaments": self.tournaments,
                       "sport_events": self.sport_events, "markets": self.markets}, fh, separators=(",", ":"))


class FixtureProphetX:
    """Replays a capture (``prophetx.json.gz``) or an in-memory dict. Never touches the network.

    ``markets`` maps event ID -> market list; an event absent from the capture behaves like a
    failed fetch for that event (it is not reported as listed with zero props).
    """

    name = "prophetx-fixture"

    def __init__(self, data: dict[str, Any] | Path):
        if isinstance(data, Path):
            with gzip.open(data, "rt", encoding="utf-8") as fh:
                data = json.load(fh)
        self.data = data
        self.requests = 0

    def tournaments(self) -> list[dict[str, Any]]:
        self.requests += 1
        return list(self.data.get("tournaments") or [])

    def sport_events(self, tournament_id: Any) -> list[dict[str, Any]]:
        self.requests += 1
        return list((self.data.get("sport_events") or {}).get(str(tournament_id)) or [])

    def multiple_markets(self, event_ids: list[str]) -> dict[str, list[dict[str, Any]]]:
        self.requests += 1
        m = self.data.get("markets") or {}
        return {str(e): list(m[str(e)]) for e in event_ids if str(e) in m}


def load_discovery(now: datetime, ttl_s: float, cache_dir: Path = CACHE_DIR) -> dict[str, Any] | None:
    """Cached tournaments + sport events if younger than ``ttl_s``. Quotes are never cached."""
    p = cache_dir / "discovery.json"
    try:
        d = json.loads(p.read_text(encoding="utf-8"))
        if (now - datetime.fromisoformat(d["fetched_at"])).total_seconds() <= ttl_s:
            return d
    except (OSError, ValueError, KeyError):
        return None
    return None


def save_discovery(d: dict[str, Any], cache_dir: Path = CACHE_DIR) -> None:
    try:
        cache_dir.mkdir(parents=True, exist_ok=True)
        (cache_dir / "discovery.json").write_text(json.dumps(d, separators=(",", ":")), encoding="utf-8")
    except OSError as exc:  # a cache write failure never stops a refresh
        log.warning("prophetx discovery cache not written: %s", exc)


def utcnow() -> datetime:
    return datetime.now(timezone.utc)
