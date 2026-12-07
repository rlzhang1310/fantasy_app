"""Refresh entry points. The only writer of published data.

  python -m fantasy.refresh once                 # live: current week
  python -m fantasy.refresh once --week 13
  python -m fantasy.refresh loop --interval 600  # recurring (the API server also does this by
                                                 # default; see FANTASY_REFRESH_INTERVAL in api.py)
  python -m fantasy.refresh record --out tests/fixtures/week13_2026   # live capture -> fixture
  python -m fantasy.refresh replay --fixture tests/fixtures/week13_2026 --db data/fixture.db
  python -m fantasy.refresh actuals --season 2026   # backfill actual results for every finished game

Every run is idempotent: quote rows are unique on (ticker, observed_at,
source), snapshots are published in one transaction, and a failed run leaves
the previous published snapshots (with their timestamps) untouched. Games that
have kicked off are frozen; if a game started before any snapshot was taken,
its final pregame quotes are reconstructed from Kalshi candlesticks that close
at or before scheduled kickoff (never from in-game quotes).
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import sys
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from . import storage
from .config import DATA_DIR, estimation
from .markets.identity import RosterIndex
from .markets.normalize import Contract, game_key, normalize_events
from .markets.quotes import Quote
from .markets.series import SERIES
from .projections.context import QuoteBook
from .projections.engine import build_game_snapshot
from .projections.historical import HIST_VERSION, compute_priors
from .results.actuals import lines_from_nflverse
from .sources import nflverse
from .sources import teams as T
from .sources.kalshi import FixtureKalshi, KalshiClient, MarketSource, Recorder, SourceError
from .sources.polymarket import FixturePolymarket, PolymarketClient, PolyRecorder, PropSource
from .sources import prophetx as px_source
from . import venues

log = logging.getLogger("fantasy.refresh")
ET = nflverse.ET


@dataclass
class NflInputs:
    season: int
    games: list[dict[str, Any]]
    roster_rows: list[dict[str, Any]]
    priors: dict[str, Any]
    report: nflverse.SourceReport = field(default_factory=nflverse.SourceReport)
    source: str = "nflverse-live"


def season_for(now: datetime) -> int:
    et = now.astimezone(ET)
    return et.year if et.month >= 3 else et.year - 1


def current_week(games: list[dict[str, Any]], now: datetime) -> int:
    """First week with a game not yet ~4h past kickoff; else the last week."""
    weeks = sorted({g["week"] for g in games})
    for w in weeks:
        if any(datetime.fromisoformat(g["kickoff_utc"]) + timedelta(hours=4) > now for g in games if g["week"] == w):
            return w
    return weeks[-1] if weeks else 1


ROSTER_COLS = ("gsis_id", "full_name", "team", "position", "status", "week")


def load_live_nfl(now: datetime, season: int | None, week: int | None) -> tuple[NflInputs, int]:
    report = nflverse.SourceReport()
    season = season or season_for(now)
    sched_rows = nflverse.fetch_csv("schedule", report=report)
    games = nflverse.parse_schedule(sched_rows, season)
    if not games:
        raise SourceError(f"nflverse schedule has no games for {season}")
    week = week or current_week(games, now)
    cfg = estimation()["fallback"]
    roster_rows = nflverse.roster_for_week(nflverse.fetch_csv("roster_weekly", season, report), week)
    cache = DATA_DIR / "cache" / f"priors_{season}_w{week}.json"
    priors = json.loads(cache.read_text()) if cache.exists() and time.time() - cache.stat().st_mtime < 24 * 3600 else None
    if priors is None or priors.get("version") != HIST_VERSION:  # a code change to the priors invalidates the cache
        prow: list[dict[str, str]] = []
        trow: list[dict[str, str]] = []
        for s in cfg["seasons"]:
            if s > season:
                continue
            try:
                prow += nflverse.fetch_csv("player_week", s, report)
                trow += nflverse.fetch_csv("team_week", s, report)
            except SourceError as exc:
                report.warn(str(exc))
        scores = nflverse.team_scores(sched_rows, [s for s in cfg["score_seasons"] if s <= season])
        priors = compute_priors(prow, trow, scores, season, week)
        cache.parent.mkdir(parents=True, exist_ok=True)
        cache.write_text(json.dumps(priors))
    roster_rows = [{k: r.get(k, "") for k in ROSTER_COLS} for r in roster_rows]
    return NflInputs(season, games, roster_rows, priors, report), week


def load_fixture_nfl(fixture: Path) -> tuple[NflInputs, int]:
    meta = json.loads((fixture / "meta.json").read_text())
    return NflInputs(meta["season"], json.loads((fixture / "schedule.json").read_text()),
                     json.loads((fixture / "roster.json").read_text()),
                     json.loads((fixture / "priors.json").read_text()), source="nflverse-fixture"), meta["week"]


def event_ticker(series: str, game: dict[str, Any]) -> str:
    ko = datetime.fromisoformat(game["kickoff_utc"]).astimezone(ET)
    return (f"{series}-{ko:%y}{ko.strftime('%b').upper()}{ko:%d}"
            f"{T.BY_ID[game['away_team']].kalshi_code}{T.BY_ID[game['home_team']].kalshi_code}")


def game_keys(games: list[dict[str, Any]]) -> dict[str, str]:
    out = {}
    for g in games:
        ko = datetime.fromisoformat(g["kickoff_utc"]).astimezone(ET)
        out[game_key(ko.date().isoformat(), g["away_team"], g["home_team"])] = g["game_id"]
    return out


def resolve_identities(contracts: list[Contract], roster: RosterIndex) -> list[tuple[str, str, str | None, str, str]]:
    aliases = []
    cache: dict[tuple[str, str | None], Any] = {}
    for c in contracts:
        if c.subject_type != "player":
            continue
        key = (c.subject_name, c.team_id)
        if key not in cache:
            cache[key] = roster.match(c.subject_name, c.team_id)
        m = cache[key]
        if m.player is None:
            if c.usage in ("projection", "comparison"):
                c.usage, c.excluded_reason = "excluded", f"unmapped player: {m.note}"
            aliases.append((c.subject_key, c.subject_name, None, m.method, m.note))
            continue
        c.player_id, c.position = m.player.player_id, m.player.position
        if m.note:
            c.notes.append(m.note)
        if m.player.position not in ("QB", "RB", "WR", "TE", "K") and c.usage in ("projection", "comparison"):
            c.usage, c.excluded_reason = "excluded", f"non-fantasy position {m.player.raw_position}"
        aliases.append((c.subject_key, c.subject_name, m.player.player_id, m.method, m.note))
    return aliases


class RefreshLock:
    def __init__(self, path: Path, stale_s: int = 1800):
        self.path, self.stale_s = path, stale_s

    def __enter__(self) -> "RefreshLock":
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if self.path.exists() and time.time() - self.path.stat().st_mtime > self.stale_s:
            self.path.unlink(missing_ok=True)
        try:
            fd = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError as exc:
            raise SourceError("another refresh is running (lock file present)") from exc
        os.write(fd, str(os.getpid()).encode())
        os.close(fd)
        return self

    def __exit__(self, *exc: Any) -> None:
        self.path.unlink(missing_ok=True)


def collect_markets(source: MarketSource, games: list[dict[str, Any]]) -> tuple[dict[str, list[dict[str, Any]]], list[str]]:
    keys = game_keys(games)
    events: dict[str, list[dict[str, Any]]] = {}
    errors: list[str] = []
    for series in SERIES:
        try:
            evs = source.open_events(series)
        except SourceError as exc:
            errors.append(f"{series}: {exc}")
            continue
        from .markets.normalize import parse_event
        keep = []
        for ev in evs:
            p = parse_event(ev["event_ticker"])
            if p and game_key(p[1], p[2], p[3]) in keys:
                keep.append(ev)
        events[series] = keep
    return events, errors


def run_refresh(conn, source: MarketSource, nfl: NflInputs, week: int, now: datetime, mode: str,
                backfill: bool = True, poly: PropSource | None = None, px: Any = None,
                px_note: str | None = None) -> dict[str, Any]:
    run_id = storage.start_run(conn, mode, now, nfl.season, week)
    stats: dict[str, Any] = {"week": week, "season": nfl.season, "source": source.name}
    try:
        storage.upsert_games(conn, nfl.games, now)
        storage.set_source_status(conn, nfl.source, nfl.report.ok, now, "; ".join(nfl.report.messages) or "ok")
        frozen_now = storage.freeze_started_games(conn, now)
        stats["frozen_now"] = frozen_now
        week_games = [g for g in nfl.games if g["week"] == week]
        freeze_min = float(estimation()["snapshot"]["freeze_minutes_before_kickoff"])
        pregame = [g for g in week_games
                   if datetime.fromisoformat(g["kickoff_utc"]) - timedelta(minutes=freeze_min) > now]
        started = [g for g in week_games if g not in pregame]
        roster = RosterIndex(nfl.roster_rows)
        keys = game_keys(week_games)
        priors_sha = storage.save_input(conn, "priors", nfl.priors, now)
        stats["roster_sha"] = storage.save_input(conn, "roster", nfl.roster_rows, now)  # lets venue_report rebuild

        payloads: dict[str, dict[str, Any]] = {}
        if pregame:
            events, errors = collect_markets(source, pregame)
            stats["market_errors"] = errors
            n_events = sum(len(v) for v in events.values())
            storage.set_source_status(conn, source.name, not errors and n_events > 0, now,
                                      "; ".join(errors[:5]) or f"{n_events} events")
            if n_events == 0:
                raise SourceError("Kalshi returned no NFL events for the week's pregame games")
            contracts = normalize_events(events)
            aliases = resolve_identities(contracts, roster)
            gid_of = {c.ticker: keys.get(c.game_key or "") for c in contracts}
            with storage.transaction(conn):
                storage.upsert_markets(conn, [(ev["event_ticker"], m) for evs in events.values() for ev in evs
                                              for m in ev.get("markets") or []], now)
                storage.upsert_contracts(conn, [(c, gid_of[c.ticker]) for c in contracts], now)
                storage.upsert_aliases(conn, aliases, now)
            wanted = [c.ticker for c in contracts if c.usage in ("projection", "comparison") and gid_of[c.ticker]]
            books = source.orderbooks(wanted)
            market_by_ticker = {m["ticker"]: m for evs in events.values() for ev in evs for m in ev.get("markets") or []}
            quotes = []
            for t in wanted:
                if t in books:
                    quotes.append(Quote.from_orderbook(t, books[t], now))
                elif t in market_by_ticker:
                    quotes.append(Quote.from_market(market_by_ticker[t], now))
            with storage.transaction(conn):
                stats["quotes_inserted"] = storage.insert_quotes(conn, run_id, quotes)
            stats["contracts"] = len(contracts)
            stats["orderbooks"] = len(books)
            by_game: dict[str, list[Contract]] = {}
            for c in contracts:
                if gid_of[c.ticker]:
                    by_game.setdefault(gid_of[c.ticker], []).append(c)
            pm_status: dict[str, Any] = {"enabled": poly is not None and venues.enabled()}
            resolutions: dict[str, dict[Any, Any]] = {}
            snap_at = now
            if pm_status["enabled"]:
                pm, pm_status = venues.collect_polymarket(
                    conn, poly, [g for g in pregame if g["game_id"] in by_game], keys, roster, run_id, now,  # type: ignore[arg-type]
                    lambda cs: resolve_identities(cs, roster))
                pm_status["enabled"] = True
                for c, gid in pm:
                    by_game[gid].append(c)
                resolutions, snap_at, pm_status["conflicts"] = venues.settle_crosses(
                    conn, source, poly, pregame, by_game, roster, nfl.priors, run_id, now)
            px_status: dict[str, Any] = {"enabled": px is not None and venues.px_enabled()}
            if px is None and px_note:
                px_status["reason"] = px_note
            if px_status["enabled"]:
                live = getattr(px, "name", "").endswith("-live")
                pxc, px_lines, px_status = venues.collect_prophetx(
                    conn, px, [g for g in pregame if g["game_id"] in by_game], keys, roster, run_id, now,
                    lambda cs: resolve_identities(cs, roster), px_source.CACHE_DIR if live else None)
                for c, gid in pxc:
                    by_game[gid].append(c)
                resolutions, snap_at, px_status["conflicts"] = venues.settle_prophetx(
                    conn, source, poly, px, pregame, by_game, roster, nfl.priors, run_id, snap_at, resolutions,
                    px_lines)
            for g in pregame:
                gcs = by_game.get(g["game_id"]) or []
                if not gcs:
                    continue
                ko = datetime.fromisoformat(g["kickoff_utc"])
                tick = [c.ticker for c in gcs]
                book = QuoteBook(storage.load_quotes(conn, tick, snap_at), {t: ko for t in tick})
                payloads[g["game_id"]] = build_game_snapshot(
                    g, gcs, book, roster, nfl.priors, snap_at, source.name, resolutions.get(g["game_id"]),
                    {k: v for k, v in pm_status.items() if k in ("enabled", "events", "errors")},
                    {k: v for k, v in px_status.items() if k in ("enabled", "events", "errors", "reason")})
            pm_status["thresholds"] = _sum_counts(p.get("venues", {}).get("thresholds", {}) for p in payloads.values())
            stats["polymarket"] = pm_status
            px_status["thresholds"] = _sum_counts(p.get("venues", {}).get("prophetx", {}).get("thresholds", {})
                                                  for p in payloads.values())
            stats["prophetx"] = px_status
        stats["publish"] = storage.publish(conn, run_id, payloads, set(), priors_sha, now)
        if backfill and started:
            stats["backfill"] = backfill_pregame(conn, source, nfl, started, roster, run_id, priors_sha, now)
        storage.finish_run(conn, run_id, "ok", datetime.now(timezone.utc) if mode != "replay" else now, "", stats)
        return stats
    except Exception as exc:  # noqa: BLE001 - recorded, previous snapshot stays published
        log.exception("refresh failed")
        storage.set_source_status(conn, "refresh", False, now, str(exc))
        storage.finish_run(conn, run_id, "failed", now, str(exc), stats)
        stats["error"] = str(exc)
        return stats


def _sum_counts(dicts: Any) -> dict[str, int]:
    out: dict[str, int] = {}
    for d in dicts:
        for k, v in d.items():
            out[k] = out.get(k, 0) + v
    return out


def backfill_pregame(conn, source: MarketSource, nfl: NflInputs, started: list[dict[str, Any]], roster: RosterIndex,
                     run_id: int, priors_sha: str, now: datetime) -> dict[str, Any]:
    """Reconstruct the final pregame snapshot from candlesticks closing at/before kickoff."""
    done = storage.published_map(conn)
    out: dict[str, Any] = {}
    for g in started:
        if g["game_id"] in done:
            continue
        ko = datetime.fromisoformat(g["kickoff_utc"])
        events: dict[str, list[dict[str, Any]]] = {}
        try:
            for series in SERIES:
                ev = source.event(event_ticker(series, g))
                if ev:
                    ev.setdefault("event_ticker", event_ticker(series, g))
                    events[series] = [ev]
        except SourceError as exc:
            out[g["game_id"]] = f"failed: {exc}"
            continue
        if not events:
            out[g["game_id"]] = "no Kalshi events found"
            continue
        contracts = normalize_events(events)
        resolve_identities(contracts, roster)
        wanted = [c.ticker for c in contracts if c.usage in ("projection", "comparison")]
        try:
            candles = source.candles(wanted, ko - timedelta(minutes=60), ko)
        except SourceError as exc:
            out[g["game_id"]] = f"candlesticks failed: {exc}"
            continue
        quotes = []
        for t, cl in candles.items():
            for c in sorted(cl, key=lambda x: x.get("end_period_ts", 0), reverse=True):
                end = datetime.fromtimestamp(int(c["end_period_ts"]), tz=timezone.utc)
                if end > ko:
                    continue  # never use a candle that closes after kickoff
                # The close of a candle ending at kickoff is the last pregame state; stamp it
                # just inside the candle so the in-game guard (observed_at >= kickoff) keeps it.
                q = Quote.from_candle(t, c, end - timedelta(seconds=1))
                if q.yes_bid is not None or q.yes_ask is not None:
                    quotes.append(q)
                    break
        if not quotes:
            out[g["game_id"]] = "no pregame candlesticks"
            continue
        with storage.transaction(conn):
            storage.upsert_contracts(conn, [(c, g["game_id"]) for c in contracts], now)
            storage.insert_quotes(conn, run_id, quotes)
        snap_t = ko - timedelta(seconds=1)
        book = QuoteBook(storage.load_quotes(conn, wanted, snap_t), {t: ko for t in wanted})
        payload = build_game_snapshot(g, contracts, book, roster, nfl.priors, snap_t, "kalshi-candlestick-pregame")
        payload["backfilled_at"] = now.isoformat()
        with storage.transaction(conn):
            cur = conn.execute(
                "INSERT INTO snapshots(run_id, game_id, created_at, snapshot_time, quote_time, source, model_version, "
                "estimation_version, priors_sha, payload_sha, payload) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                (run_id, g["game_id"], now.isoformat(), payload["snapshot_time"], payload.get("quote_time"),
                 payload["source"], payload["model_version"], payload["estimation_version"], priors_sha,
                 storage.sha(payload), storage.pack(payload)))
            conn.execute("INSERT OR IGNORE INTO published(game_id, snapshot_id, published_at, frozen, frozen_at) "
                         "VALUES (?,?,?,1,?)", (g["game_id"], cur.lastrowid, now.isoformat(), now.isoformat()))
        out[g["game_id"]] = f"backfilled from {len(quotes)} pregame candlesticks"
    return out


def write_fixture(out: Path, recorder: Recorder, nfl: NflInputs, week: int, now: datetime) -> None:
    out.mkdir(parents=True, exist_ok=True)
    # Keep only this week's games so the fixture stays small and self-describing.
    keep = {event_ticker(series, g) for g in nfl.games if g["week"] == week for series in SERIES}
    recorder.events = {s: [ev for ev in evs if ev.get("event_ticker") in keep] for s, evs in recorder.events.items()}
    recorder.single_events = {k: v for k, v in recorder.single_events.items() if k in keep}
    owned = lambda t: t.rsplit("-", 1)[0] in keep or "-".join(t.split("-")[:2]) in keep  # noqa: E731
    recorder.orderbooks = {t: v for t, v in recorder.orderbooks.items() if owned(t)}
    recorder.candles = {t: v for t, v in recorder.candles.items() if owned(t)}
    recorder.save(out / "kalshi.json.gz", now, f"Recorded live from the public Kalshi API at {now.isoformat()}")
    teams_in_week = {t for g in nfl.games if g["week"] == week for t in (g["away_team"], g["home_team"])}
    roster = [r for r in nfl.roster_rows if r["team"] in teams_in_week
              and r["position"] in ("QB", "RB", "FB", "WR", "TE", "K")]
    (out / "roster.json").write_text(json.dumps(roster))
    (out / "schedule.json").write_text(json.dumps(nfl.games))
    (out / "priors.json").write_text(json.dumps(nfl.priors))
    (out / "meta.json").write_text(json.dumps({
        "season": nfl.season, "week": week, "recorded_at": now.isoformat(),
        "label": "RECORDED FIXTURE - not live data",
        "note": "Public Kalshi markets + nflverse inputs captured for reproducible offline development."}, indent=1))


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m fantasy.refresh")
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("once", "loop", "record", "replay", "actuals"):
        p = sub.add_parser(name)
        p.add_argument("--db", default=None)
        p.add_argument("--season", type=int)
        p.add_argument("--week", type=int)
        p.add_argument("--no-backfill", action="store_true")
        if name == "loop":
            p.add_argument("--interval", type=int, default=600)
        if name == "record":
            p.add_argument("--out", required=True)
        if name == "replay":
            p.add_argument("--fixture", required=True)
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)

    if args.cmd == "actuals":
        conn = storage.connect(Path(args.db or storage.DEFAULT_DB))
        season = args.season or season_for(datetime.now(timezone.utc))
        stats = refresh_actuals(conn, season, datetime.now(timezone.utc), weeks=[args.week] if args.week else None,
                                max_age_h=0)
        print(json.dumps(stats, indent=1, default=str))
        return 0 if "error" not in stats else 1

    if args.cmd == "replay":
        fixture = Path(args.fixture)
        src = FixtureKalshi(fixture / "kalshi.json.gz")
        pm_file = fixture / "polymarket.json.gz"
        poly = FixturePolymarket(pm_file) if pm_file.exists() else None
        px_file = fixture / "prophetx.json.gz"
        px = px_source.FixtureProphetX(px_file) if px_file.exists() else None
        nfl, week = load_fixture_nfl(fixture)
        db = Path(args.db or DATA_DIR / "fixture.db")
        conn = storage.connect(db)
        storage.set_meta(conn, "mode", "fixture")
        storage.set_meta(conn, "fixture_note", f"Recorded fixture from {src.recorded_at.isoformat()}")
        storage.set_meta(conn, "clock", src.recorded_at.isoformat())  # the API serves it as of recording time
        stats = run_refresh(conn, src, nfl, args.week or week, src.now(), "replay", not args.no_backfill, poly, px,
                            None if px else "no prophetx.json.gz in the fixture")
        print(json.dumps(stats, indent=1, default=str))
        return 0 if "error" not in stats else 1

    db = Path(args.db or storage.DEFAULT_DB)
    conn = storage.connect(db)
    storage.set_meta(conn, "mode", "live")
    while True:
        stats = refresh_live(conn, db, args.cmd, season=args.season, week=args.week, backfill=not args.no_backfill,
                             record_to=Path(args.out) if args.cmd == "record" else None)
        print(json.dumps(stats, indent=1, default=str), flush=True)
        if args.cmd != "loop":
            return 0 if "error" not in stats else 1
        time.sleep(args.interval)


def refresh_live(conn, db: Path, mode: str = "loop", *, season: int | None = None, week: int | None = None,
                 backfill: bool = True, record_to: Path | None = None) -> dict[str, Any]:
    """One live refresh under the database's lock file. Never raises for source failures."""
    now = datetime.now(timezone.utc)
    recorder = Recorder() if record_to is not None else None
    client = KalshiClient(recorder=recorder)
    pm_recorder = PolyRecorder() if record_to is not None else None
    # FANTASY_POLYMARKET=0 turns the second venue off for this process (config: [venues]).
    poly = PolymarketClient(recorder=pm_recorder) if os.environ.get("FANTASY_POLYMARKET", "1") != "0" else None
    # ProphetX needs PROPHETX_API_KEY on the server; FANTASY_PROPHETX=0 turns it off (config: [venues.prophetx]).
    px_recorder = px_source.PxRecorder() if record_to is not None else None
    px, px_note = None, None
    if os.environ.get("FANTASY_PROPHETX", "1") == "0":
        px_note = "turned off (FANTASY_PROPHETX=0)"
    elif px_source.api_key() is None:
        px_note = "not configured (PROPHETX_API_KEY not set)"
    else:
        px = px_source.ProphetXClient(px_source.api_key() or "", recorder=px_recorder)
    if px_note:
        storage.set_source_status(conn, "prophetx", True, now, px_note)
    try:
        with RefreshLock(db.with_suffix(".lock")):
            nfl, wk = load_live_nfl(now, season, week)
            stats = run_refresh(conn, client, nfl, wk, now, mode, backfill, poly, px, px_note)
            if recorder is not None and record_to is not None and "error" not in stats:
                write_fixture(record_to, recorder, nfl, wk, now)
                if pm_recorder is not None:
                    pm_recorder.save(record_to / "polymarket.json.gz", now)
                if px_recorder is not None and px is not None:
                    px_recorder.save(record_to / "prophetx.json.gz", now)
                stats["fixture"] = str(record_to)
    except SourceError as exc:
        storage.set_source_status(conn, "refresh", False, now, str(exc))
        stats = {"error": str(exc)}
    stats["kalshi_requests"] = client.requests
    stats["polymarket_requests"] = poly.requests if poly is not None else 0
    stats["prophetx_requests"] = px.requests if px is not None else 0
    if record_to is None:
        stats["actuals"] = refresh_actuals(conn, season or season_for(now), now)
    return stats


def refresh_actuals(conn, season: int, now: datetime, weeks: list[int] | None = None,
                    max_age_h: float = 1.0) -> dict[str, Any]:
    """Load nflverse weekly results for finished games and store them as revisions.

    Independent of Kalshi and of any league import. Forecasts are never touched.
    """
    report = nflverse.SourceReport()
    try:
        sched = nflverse.fetch_csv("schedule", report=report, max_age_h=max_age_h)
        games = nflverse.parse_schedule(sched, season)
        storage.upsert_games(conn, games, now)
        prow = nflverse.fetch_csv("player_week", season, report, max_age_h=max_age_h)
        trow = nflverse.fetch_csv("team_week", season, report, max_age_h=max_age_h)
    except SourceError as exc:
        storage.set_source_status(conn, "nflverse-actuals", False, now, str(exc))
        return {"error": str(exc)}
    if weeks:
        games = [g for g in games if g["week"] in weeks]
    lines = lines_from_nflverse(prow, trow, games)
    stats = storage.upsert_actuals(conn, lines, now)
    storage.set_source_status(conn, "nflverse-actuals", report.ok, now,
                              "; ".join(report.messages) or f"{len(lines)} stat lines")
    stats["games_with_actuals"] = len({ln.game_id for ln in lines})
    return stats


if __name__ == "__main__":
    sys.exit(main())
