"""Second venue (Polymarket) inside a refresh: collect props, then re-check and settle crossed thresholds.

Called from ``refresh.run_refresh`` after the Kalshi quotes are stored. Any Polymarket failure is
recorded in ``source_status`` and the counts, and the Kalshi refresh carries on unchanged.

Persistent crosses (docs/pricing.md "Two venues"):
1. Build each pregame game's ladders once with the stored quotes and list thresholds where a
   comparable Polymarket quote crosses Kalshi.
2. Re-fetch both books once, back to back: Kalshi ``/markets/orderbooks`` for those tickers and
   Polymarket ``POST /books`` for the Over/Yes tokens (Gamma event again if the CLOB is unreachable).
   The new observations are stored like any other quote.
3. Still crossed: compare displayed depth within ``depth_window`` of the competing prices and record
   the decision in ``quote_conflicts``; the snapshot uses it.
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta
from typing import Any

from . import storage
from .config import estimation
from .markets.combine import K_BID_OVER_OTHER_ASK, KALSHI, POLYMARKET, Resolution, decide, kalshi_depth, \
    polymarket_depth
from .markets.identity import RosterIndex
from .markets.normalize import Contract
from .markets.polymarket import book_quote, normalize_event, over_quote, slug_dates, validate_event
from .markets.quotes import Quote
from .projections.context import GameContext, QuoteBook
from .sources.kalshi import MarketSource, SourceError
from .sources.polymarket import PropSource, props_slug

log = logging.getLogger("fantasy.venues")


def enabled() -> bool:
    return bool(estimation().get("venues", {}).get("polymarket_enabled", False))


def collect_polymarket(conn, poly: PropSource, games: list[dict[str, Any]], keys: dict[str, str],
                       roster: RosterIndex, run_id: int, now: datetime,
                       resolve: Any) -> tuple[list[tuple[Contract, str]], dict[str, Any]]:
    """Fetch each game's props event once, store contracts and Over/Yes quotes. Never raises."""
    status: dict[str, Any] = {"events": 0, "contracts": 0, "mapped": 0, "quotes": 0, "games": {}, "errors": []}
    out: list[tuple[Contract, str]] = []
    try:
        sports = poly.sports()
        if not any((s.get("sport") or "").lower() == "nfl" for s in sports or []):
            raise SourceError("Polymarket /sports lists no NFL entry")
    except Exception as exc:  # noqa: BLE001 - an outage must never stop the Kalshi refresh
        status["errors"].append(str(exc))
        storage.set_source_status(conn, "polymarket", False, now, str(exc))
        return out, status
    gk_of = {gid: gk for gk, gid in keys.items()}
    markets, quotes = [], []
    for g in games:
        ev, why = find_event(poly, g)
        if ev is None:
            status["games"][g["game_id"]] = why
            if why.startswith("failed"):
                status["errors"].append(f"{g['game_id']}: {why}")
            continue
        status["events"] += 1
        rows = normalize_event(ev, g, gk_of[g["game_id"]], now)  # type: ignore[arg-type]
        contracts = [c for c, _, _ in rows]
        resolve(contracts)
        for c, q, m in rows:
            out.append((c, g["game_id"]))
            markets.append((c.event_ticker, {**m, "ticker": c.ticker}))
            if q is not None and c.usage == "projection" and c.player_id:
                quotes.append(q)
        status["games"][g["game_id"]] = f"{sum(1 for c in contracts if c.usage == 'projection')} usable markets"
    used = [c for c, _ in out if c.usage == "projection"]
    status.update(contracts=len(out), usable=len(used), mapped=sum(1 for c in used if c.player_id))
    with storage.transaction(conn):
        storage.upsert_markets(conn, markets, now)
        storage.upsert_contracts(conn, out, now)
        status["quotes"] = storage.insert_quotes(conn, run_id, quotes)
    ok = not status["errors"] and status["events"] > 0
    storage.set_source_status(conn, "polymarket", ok, now,
                              "; ".join(status["errors"][:3]) or f"{status['events']} props events, "
                                                                  f"{status['mapped']} mapped markets")
    return out, status


def find_event(poly: PropSource, g: dict[str, Any]) -> tuple[dict[str, Any] | None, str]:
    """The game's validated props event (fetched once per candidate slug date), or why there is none."""
    why = "no player-props event"
    for date in slug_dates(g):
        slug = props_slug(g["away_team"], g["home_team"], date)
        try:
            ev = poly.event(slug)
        except Exception as exc:  # noqa: BLE001
            return None, f"failed: {slug}: {exc}"
        if ev is None:
            continue
        bad = validate_event(ev, g)
        if bad is None:
            return ev, "ok"
        why = f"{slug}: {bad}"
    return None, why


def _contexts(conn, games: list[dict[str, Any]], contracts: dict[str, list[Contract]], roster: RosterIndex,
              priors: dict[str, Any], at: datetime,
              resolutions: dict[str, dict[Any, Resolution]] | None = None) -> dict[str, GameContext]:
    out = {}
    for g in games:
        gcs = contracts.get(g["game_id"]) or []
        if not any(c.venue != KALSHI for c in gcs):
            continue
        ko = datetime.fromisoformat(g["kickoff_utc"])
        tick = [c.ticker for c in gcs]
        ctx = GameContext(g, at, gcs, QuoteBook(storage.load_quotes(conn, tick, at), {t: ko for t in tick}), priors,
                          roster, resolutions=(resolutions or {}).get(g["game_id"], {}))
        for c in gcs:
            if c.venue != KALSHI and c.usage == "projection" and c.player_id and c.threshold is not None:
                sel = ctx.select(stat=c.stat, subject_type="player", key=c.player_id)
                if sel:
                    ctx.raw_points(sel)
        out[g["game_id"]] = ctx
    return out


def _crosses(ctxs: dict[str, GameContext]) -> list[tuple[str, tuple[str, str, float]]]:
    """Polymarket crosses only (ProphetX keys carry a fourth element and are settled by ``settle_prophetx``)."""
    return [(gid, k) for gid, ctx in ctxs.items() for k, o in ctx.venue_outcomes.items()
            if len(k) == 3 and o == "unresolved_cross"]


def _at(contracts: list[Contract], key: tuple[str, str, float],
        venue: str = POLYMARKET) -> tuple[list[Contract], list[Contract]]:
    """(Kalshi contracts, ``venue`` contracts) at one threshold."""
    stat, subj, thr = key
    hit = [c for c in contracts if c.stat == stat and (c.player_id or c.subject_key) == subj
           and c.threshold is not None and abs(c.threshold - thr) < 1e-9 and c.usage == "projection"]
    return [c for c in hit if c.venue == KALSHI], [c for c in hit if c.venue == venue]


def settle_crosses(conn, source: MarketSource, poly: PropSource | None, games: list[dict[str, Any]],
                   contracts: dict[str, list[Contract]], roster: RosterIndex, priors: dict[str, Any], run_id: int,
                   now: datetime) -> tuple[dict[str, dict[Any, Resolution]], datetime, dict[str, int]]:
    """Re-check crossed thresholds once and decide persistent ones by depth.

    Returns (resolutions by game, the snapshot time to build at, counts)."""
    cfg = estimation()["venues"]
    window = float(cfg.get("depth_window", 0.01))
    counts = {"crossed": 0, "cleared_on_recheck": 0, "persistent": 0}
    ctxs = _contexts(conn, games, contracts, roster, priors, now)
    crosses = _crosses(ctxs)
    counts["crossed"] = len(crosses)
    if not crosses or poly is None or not cfg.get("recheck_crosses", True):
        return {}, now, counts
    k_tickers = sorted({c.ticker for gid, k in crosses for c in _at(contracts[gid], k)[0]})
    p_contracts = {c.ticker: c for gid, k in crosses for c in _at(contracts[gid], k)[1]}
    tokens = {c.venue_ref["over_token"]: c for c in p_contracts.values() if c.venue_ref}
    # Stamp the recheck just after the refresh instant so it is the latest observation of each ticker.
    at = max(now + timedelta(milliseconds=1), source.now() if hasattr(source, "now") else now)
    k_books: dict[str, Any] = {}
    p_books: dict[str, Any] = {}
    errors: list[str] = []
    try:
        k_books = source.orderbooks(k_tickers)
    except SourceError as exc:
        errors.append(f"Kalshi recheck: {exc}")
    try:
        p_books = poly.books(list(tokens))
    except Exception as exc:  # noqa: BLE001 - depth failure affects only the tiebreaker
        errors.append(f"Polymarket books: {exc}")
    quotes: list[Quote] = [Quote.from_orderbook(t, b, at) for t, b in k_books.items()]
    for tok, c in tokens.items():
        if tok in p_books:
            quotes.append(book_quote(c.ticker, p_books[tok], at))
    if not p_books and tokens:  # CLOB unreachable: one more Gamma read of the affected events
        for gid in sorted({gid for gid, _ in crosses}):
            g = next(x for x in games if x["game_id"] == gid)
            ev, why = find_event(poly, g)
            if ev is None:
                errors.append(f"Gamma recheck {gid}: {why}")
                continue
            for m in (ev or {}).get("markets") or []:
                c = p_contracts.get(f"PM-{m.get('id')}")
                if c is not None and c.venue_ref and c.venue_ref.get("over_index") is not None:
                    quotes.append(over_quote(m, c.venue_ref["over_index"], c.ticker, at))
    with storage.transaction(conn):
        storage.insert_quotes(conn, run_id, quotes)

    after = _contexts(conn, games, contracts, roster, priors, at)
    still = set(_crosses(after))
    stale_after = float(estimation()["quotes"]["stale_after_seconds"])
    resolutions: dict[str, dict[Any, Resolution]] = {}
    rows = []
    for gid, key in crosses:
        ks, ps = _at(contracts[gid], key)
        row: dict[str, Any] = {"game_id": gid, "stat": key[0], "subject": key[1], "threshold": key[2],
                               "kalshi_tickers": ",".join(c.ticker for c in ks),
                               "other_ticker": ",".join(c.ticker for c in ps), "other_venue": POLYMARKET,
                               "detected_at": now.isoformat(), "rechecked_at": at.isoformat(), "errors": errors}
        if (gid, key) not in still:
            row["cleared"] = True
            counts["cleared_on_recheck"] += 1
            rows.append(row)
            continue
        counts["persistent"] += 1
        ctx = after[gid]
        # Recover the crossed prices from the recheck's combine pass.
        comb_cross = _cross_prices(ctx, ks, ps, key)
        side = comb_cross["side"]
        k_side, o_side = ("bid", "ask") if side == K_BID_OVER_OTHER_ASK else ("ask", "bid")
        k_price = comb_cross["kalshi_bid"] if k_side == "bid" else comb_cross["kalshi_ask"]
        o_price = comb_cross["other_bid"] if o_side == "bid" else comb_cross["other_ask"]
        kd_parts = [kalshi_depth(k_books.get(c.ticker), k_side, k_price, window) for c in ks]
        kd = None if any(d is None for d in kd_parts) or not kd_parts else sum(kd_parts)  # type: ignore[arg-type]
        od_parts = [polymarket_depth(p_books.get((c.venue_ref or {}).get("over_token")), o_side, o_price, window)
                    for c in ps]
        od = None if any(d is None for d in od_parts) or not od_parts else sum(od_parts)  # type: ignore[arg-type]
        kq = [ctx.quotes.latest(c.ticker, at) for c in ks]
        k_fresh = any(q is not None and (at - q.observed_at).total_seconds() <= stale_after for q in kq)
        res = decide(side, kd, od, k_fresh, POLYMARKET)
        resolutions.setdefault(gid, {})[key] = res
        row.update(cleared=False, side=side, winner=res.winner, basis=res.basis, kalshi_depth=kd, other_depth=od,
                   reason=res.reason, prices=comb_cross)
        rows.append(row)
        counts[f"resolved_{res.basis}_{res.winner}"] = counts.get(f"resolved_{res.basis}_{res.winner}", 0) + 1
    with storage.transaction(conn):
        storage.insert_conflicts(conn, run_id, rows)
    if errors:
        counts["recheck_errors"] = len(errors)
        log.warning("venue recheck: %s", "; ".join(errors))
    return resolutions, at, counts


def _cross_prices(ctx: GameContext, ks: list[Contract], ps: list[Contract], key: tuple[str, str, float]) -> dict:
    """Re-run the combine step for one threshold and return its cross description."""
    from .markets.combine import BASE, VenueQuote, combine
    from .markets.polymarket import relation
    vq = []
    for c in ks:  # the recheck's fresh quotes
        q = ctx.quotes.latest(c.ticker, ctx.snapshot_time)
        if q is not None:
            vq.append(VenueQuote(KALSHI, c.ticker, q.bid, q.ask, q.observed_at, False, BASE))
    for c in ps:
        q = ctx.quotes.latest(c.ticker, ctx.snapshot_time)
        if q is not None:
            rel, why = relation(c.settlement)
            vq.append(VenueQuote(c.venue, c.ticker, q.bid, q.ask, q.observed_at, False, rel, why))
    comb = combine(vq)
    return comb.cross or {"side": K_BID_OVER_OTHER_ASK, "kalshi_bid": None, "kalshi_ask": None,
                          "other_bid": None, "other_ask": None}



# -- third venue: ProphetX ----------------------------------------------------------------------
# Kalshi + Polymarket (above) is the baseline. ProphetX contracts come only from this run's successful
# market snapshot: a line it no longer lists is simply absent, and a failed fetch adds nothing (no
# older ProphetX quote is reused or re-stamped).

def px_enabled() -> bool:
    return bool((estimation().get("venues", {}).get("prophetx") or {}).get("enabled", False))


def _px_cfg() -> dict[str, Any]:
    return estimation().get("venues", {}).get("prophetx") or {}


def _nfl_tournaments(ts: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out = []
    for t in ts or []:
        name = (t.get("name") or "").lower()
        if "nfl" in name.split() or name == "nfl" or name.startswith("nfl"):
            if not any(w in name for w in ("ncaa", "college")):
                out.append(t)
    return out


def px_discover(px: Any, now: datetime, cache_dir: Any = None) -> list[dict[str, Any]]:
    """NFL sport events, from the discovery cache when it is fresh. Raises on fetch failure."""
    from .sources.prophetx import load_discovery, save_discovery
    ttl = float(_px_cfg().get("discovery_ttl_seconds", 21600))
    if cache_dir is not None:
        d = load_discovery(now, ttl, cache_dir)
        if d is not None:
            return d["events"]
    ts = _nfl_tournaments(px.tournaments())
    events = []
    for t in ts:
        events += [{**e, "tournament_id": e.get("tournament_id", t.get("id"))} for e in px.sport_events(t.get("id"))]
    if cache_dir is not None:
        save_discovery({"fetched_at": now.isoformat(), "tournaments": [t.get("id") for t in ts], "events": events},
                       cache_dir)
    return events


def collect_prophetx(conn, px: Any, games: list[dict[str, Any]], keys: dict[str, str], roster: RosterIndex,
                     run_id: int, now: datetime, resolve: Any, cache_dir: Any = None
                     ) -> tuple[list[tuple[Contract, str]], dict[str, Any], dict[str, Any]]:
    """Discover the slate, batch-fetch markets once, store contracts and quotes. Never raises.

    Returns (contracts with game IDs, lines by ticker for the depth tiebreaker, status)."""
    from .markets.prophetx import normalize_markets, match_event
    from .sources.prophetx import FeedUnauthorized
    status: dict[str, Any] = {"enabled": True, "events": 0, "contracts": 0, "usable": 0, "mapped": 0, "quotes": 0,
                              "by_stat": {}, "excluded": {}, "games": {}, "errors": []}
    out: list[tuple[Contract, str]] = []
    lines: dict[str, Any] = {}
    try:
        events = px_discover(px, now, cache_dir)
    except FeedUnauthorized as exc:
        status.update(errors=[str(exc)], unauthorized=True)
        storage.set_source_status(conn, "prophetx", False, now, str(exc))
        return out, lines, status
    except Exception as exc:  # noqa: BLE001 - an outage must never stop the refresh
        status["errors"].append(f"discovery: {exc}")
        storage.set_source_status(conn, "prophetx", False, now, f"discovery: {exc}")
        return out, lines, status
    gk_of = {gid: gk for gk, gid in keys.items()}
    ev_of: dict[str, dict[str, Any]] = {}
    for g in games:
        ev, why = match_event(events, g)
        if ev is None:
            status["games"][g["game_id"]] = why
        else:
            ev_of[g["game_id"]] = ev
    if not ev_of:
        storage.set_source_status(conn, "prophetx", True, now, f"0 of {len(games)} games listed on ProphetX")
        return out, lines, status
    try:
        mk = px.multiple_markets(sorted({str(e["event_id"]) for e in ev_of.values()}))
    except FeedUnauthorized as exc:
        status.update(errors=[str(exc)], unauthorized=True)
        storage.set_source_status(conn, "prophetx", False, now, str(exc))
        return out, lines, status
    except Exception as exc:  # noqa: BLE001
        status["errors"].append(f"markets: {exc}")
        storage.set_source_status(conn, "prophetx", False, now, f"markets: {exc}")
        return out, lines, status
    quotes, markets = [], []
    for gid, ev in sorted(ev_of.items()):
        eid = str(ev["event_id"])
        if eid not in mk:
            status["games"][gid] = f"event {eid} missing from the markets response"
            continue
        status["events"] += 1
        g = next(x for x in games if x["game_id"] == gid)
        got = normalize_markets(mk[eid], g, gk_of[gid], eid, roster, now)
        resolve([ln.contract for ln in got])
        for ln in got:
            c = ln.contract
            out.append((c, gid))
            lines[c.ticker] = ln
            markets.append((c.event_ticker, {"ticker": c.ticker, **(c.venue_ref or {})}))
            if c.usage == "projection" and c.player_id and ln.quote is not None:
                quotes.append(ln.quote)
                status["by_stat"][c.stat] = status["by_stat"].get(c.stat, 0) + 1
            elif c.usage != "projection":
                kind = (c.excluded_reason or "excluded").split(":")[0].split(" (")[0][:60]
                status["excluded"][kind] = status["excluded"].get(kind, 0) + 1
        status["games"][gid] = f"{sum(1 for ln in got if ln.contract.usage == 'projection')} usable lines"
    used = [c for c, _ in out if c.usage == "projection"]
    status.update(contracts=len(out), usable=len(used), mapped=sum(1 for c in used if c.player_id))
    with storage.transaction(conn):
        storage.upsert_markets(conn, markets, now)
        storage.upsert_contracts(conn, out, now)
        status["quotes"] = storage.insert_quotes(conn, run_id, quotes)
    storage.set_source_status(conn, "prophetx", not status["errors"], now,
                              f"{status['events']} events, {status['mapped']} mapped lines")
    return out, lines, status


def settle_prophetx(conn, source: MarketSource, poly: PropSource | None, px: Any, games: list[dict[str, Any]],
                    contracts: dict[str, list[Contract]], roster: RosterIndex, priors: dict[str, Any], run_id: int,
                    at: datetime, resolutions: dict[str, dict[Any, Resolution]], lines: dict[str, Any]
                    ) -> tuple[dict[str, dict[Any, Resolution]], datetime, dict[str, int]]:
    """Re-check ProphetX conflicts once, then decide persistent ones (``combine.decide_layer``)."""
    from .markets.combine import PROPHETX, PX_LOWER_OVER_BASE_UPPER, decide_layer
    from .markets.prophetx import depth as px_depth, normalize_markets
    cfg = estimation()["venues"]
    window = float(cfg.get("depth_window", 0.01))
    unit = str(_px_cfg().get("quantity_unit", "unknown"))
    counts = {"crossed": 0, "cleared_on_recheck": 0, "persistent": 0}
    ctxs = _contexts(conn, games, contracts, roster, priors, at, resolutions)
    crosses = [(gid, k) for gid, ctx in ctxs.items() for k, o in ctx.venue_outcomes.items()
               if len(k) == 4 and o == "unresolved_cross"]
    counts["crossed"] = len(crosses)
    if not crosses or px is None or not cfg.get("recheck_crosses", True):
        return resolutions, at, counts

    def at_key(gid: str, key: tuple) -> tuple[list[Contract], list[Contract], list[Contract]]:
        ks, pms = _at(contracts[gid], key[:3])  # type: ignore[arg-type]
        return ks, pms, _at(contracts[gid], key[:3], PROPHETX)[1]  # type: ignore[arg-type]

    at2 = at + timedelta(milliseconds=1)
    errors: list[str] = []
    k_tickers = sorted({c.ticker for gid, k in crosses for c in at_key(gid, k)[0]})
    pm_cs = {c.venue_ref["over_token"]: c for gid, k in crosses for c in at_key(gid, k)[1] if c.venue_ref}
    px_cs = {c.ticker: c for gid, k in crosses for c in at_key(gid, k)[2]}
    k_books: dict[str, Any] = {}
    p_books: dict[str, Any] = {}
    try:
        k_books = source.orderbooks(k_tickers) if k_tickers else {}
    except SourceError as exc:
        errors.append(f"Kalshi recheck: {exc}")
    if poly is not None and pm_cs:
        try:
            p_books = poly.books(list(pm_cs))
        except Exception as exc:  # noqa: BLE001
            errors.append(f"Polymarket books: {exc}")
    quotes: list[Quote] = [Quote.from_orderbook(t, b, at2) for t, b in k_books.items()]
    quotes += [book_quote(c.ticker, p_books[tok], at2) for tok, c in pm_cs.items() if tok in p_books]
    fresh: dict[str, Any] = {}
    eids = sorted({(c.venue_ref or {}).get("event_id") for c in px_cs.values()} - {None})
    try:
        mk = px.multiple_markets(eids)
        gk_of = {c.ticker: (gid, c.game_key) for gid, k in crosses for c in at_key(gid, k)[2]}
        for t, c in px_cs.items():
            eid = (c.venue_ref or {}).get("event_id")
            if eid not in mk:
                continue  # that event failed: keep the earlier observation, never re-stamp it
            gid, gk = gk_of[t]
            g = next(x for x in games if x["game_id"] == gid)
            new = {ln.contract.ticker: ln for ln in normalize_markets(mk[eid], g, gk or "", eid, roster, at2)}
            ln = new.get(t)
            if ln is not None and ln.quote is not None and ln.contract.usage == "projection":
                quotes.append(ln.quote)
                fresh[t] = ln
            else:  # the successful snapshot no longer quotes this line
                quotes.append(Quote(t, None, None, None, None, None, at2, "prophetx_withdrawn"))
    except Exception as exc:  # noqa: BLE001
        errors.append(f"ProphetX recheck: {exc}")
    with storage.transaction(conn):
        storage.insert_quotes(conn, run_id, quotes)

    after = _contexts(conn, games, contracts, roster, priors, at2, resolutions)
    still = {(gid, k) for gid, ctx in after.items() for k, o in ctx.venue_outcomes.items()
             if len(k) == 4 and o == "unresolved_cross"}
    stale_after = float(estimation()["quotes"]["stale_after_seconds"])
    out = {gid: dict(v) for gid, v in resolutions.items()}
    rows = []
    for gid, key in crosses:
        ks, ps, xs = at_key(gid, key)
        row: dict[str, Any] = {"game_id": gid, "stat": key[0], "subject": key[1], "threshold": key[2],
                               "kalshi_tickers": ",".join(c.ticker for c in ks + ps),
                               "other_ticker": ",".join(c.ticker for c in xs), "other_venue": PROPHETX,
                               "detected_at": at.isoformat(), "rechecked_at": at2.isoformat(), "errors": errors}
        if (gid, key) not in still:
            row["cleared"] = True
            counts["cleared_on_recheck"] += 1
            rows.append(row)
            continue
        counts["persistent"] += 1
        cross = after[gid].venue_cross.get(key) or {}
        side, base_venue = cross.get("side"), cross.get("base_venue", KALSHI)
        a_side = side == PX_LOWER_OVER_BASE_UPPER
        price = cross.get("base_price")
        if base_venue == KALSHI:
            parts = [kalshi_depth(k_books.get(c.ticker), "ask" if a_side else "bid", price, window) for c in ks]
            base_tickers = [c.ticker for c in ks]
        else:
            parts = [polymarket_depth(p_books.get((c.venue_ref or {}).get("over_token")), "bid", price, window)
                     for c in ps]
            base_tickers = [c.ticker for c in ps]
        bd = None if not parts or any(d is None for d in parts) else sum(parts)  # type: ignore[arg-type]
        xparts = [px_depth((fresh.get(c.ticker) or lines.get(c.ticker)).under if a_side else  # type: ignore[union-attr]
                           (fresh.get(c.ticker) or lines.get(c.ticker)).over, window, unit)  # type: ignore[union-attr]
                  for c in xs if (fresh.get(c.ticker) or lines.get(c.ticker)) is not None]
        xd = None if not xparts or any(d is None for d in xparts) else sum(xparts)  # type: ignore[arg-type]
        bq = [after[gid].quotes.latest(t, at2) for t in base_tickers]
        b_fresh = any(q is not None and (at2 - q.observed_at).total_seconds() <= stale_after for q in bq)
        res = decide_layer(side, base_venue, bd, xd, b_fresh, unit)
        out.setdefault(gid, {})[key] = res
        row.update(cleared=False, side=side, winner=res.winner, basis=res.basis, kalshi_depth=bd, other_depth=xd,
                   reason=res.reason, base_venue=base_venue, depth_unit=unit, prices=cross)
        rows.append(row)
        k = f"decided_{res.basis}_{res.winner}"
        counts[k] = counts.get(k, 0) + 1
    with storage.transaction(conn):
        storage.insert_conflicts(conn, run_id, rows)
    if errors:
        counts["recheck_errors"] = len(errors)
        log.warning("prophetx recheck: %s", "; ".join(errors))
    return out, at2, counts
