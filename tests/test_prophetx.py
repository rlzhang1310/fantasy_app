"""ProphetX as a third read-only venue: odds conversion, matching, the merge layer, conflicts, outages.

No production ProphetX response was available, so every ProphetX payload here is SYNTHETIC
(``tests/fixtures/prophetx/synthetic_slate.json`` plus per-case markets), shaped like the documented
Affiliate API v4. Kalshi data is the recorded week-13 fixture.
"""

import copy
import itertools
import json
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

import httpx
import pytest

from fantasy import storage
from fantasy.markets.combine import (BASE, EQUIVALENT, KALSHI, LOWER_BOUND, POLYMARKET, PROPHETX,
                                     PX_LOWER_OVER_BASE_UPPER, SEPARATE, VenueQuote, combine_all, decide_layer)
from fantasy.markets.identity import RosterIndex
from fantasy.markets.ladder import CurveSpec, estimate_stat
from fantasy.markets.normalize import Contract
from fantasy.markets.prophetx import american_to_prob, line_quote, normalize_markets, relation
from fantasy.markets.quotes import Quote
from fantasy.projections.context import GameContext, QuoteBook
from fantasy.refresh import load_fixture_nfl, run_refresh
from fantasy.sources.kalshi import FixtureKalshi, SourceError
from fantasy.sources.prophetx import FeedUnauthorized, FixtureProphetX, ProphetXClient, group_markets

HERE = Path(__file__).parent
KFIX = HERE / "fixtures" / "week13_2026"
SLATE = json.loads((HERE / "fixtures" / "prophetx" / "synthetic_slate.json").read_text())
GAME = {"game_id": "2026_13_CIN_CLE", "away_team": "CIN", "home_team": "CLE", "kickoff_utc": "2026-12-06T18:00:00+00:00"}
NOW = datetime(2026, 12, 5, 12, 0, tzinfo=timezone.utc)
SUB = {"rush_yds": "player_total_rushing_yards", "rec_yds": "player_total_receiving_yards",
       "rec": "player_total_receptions", "pass_yds": "player_total_passing_yards"}
TITLE = {"rush_yds": "Total Rushing Yards", "rec_yds": "Total Receiving Yards", "rec": "Total Receptions",
         "pass_yds": "Total Passing Yards"}


def K(bid, ask, ticker="K"):
    return VenueQuote(KALSHI, ticker, bid, ask, NOW)


def PM(bid, ask=None):
    return VenueQuote(POLYMARKET, "PM-1", bid, ask, NOW, False, LOWER_BOUND, "pm")


def X(lo, hi, stale=False, relation_=EQUIVALENT, ticker="PX-1-62.5"):
    return VenueQuote(PROPHETX, ticker, lo, hi, NOW, stale, relation_, "px")


def _sel(mid, side, strike, price, qty):
    return {"outcome_id": hash((mid, side)) % 1000, "name": side.title(), "competitor_id": None, "strike": strike,
            "strike_id": f"{mid}-{side[0]}-{strike}", "price": price, "quantity": qty,
            "adjusted_maker_price": price, "adjusted_taker_price": price}


def px_market(mid, player, stat, lines):
    """lines: (strike, over_price | None, over_qty, under_price | None, under_qty)."""
    over = [_sel(mid, "over", s, o, oq) for s, o, oq, _, _ in lines if o is not None]
    under = [_sel(mid, "under", s, u, uq) for s, _, _, u, uq in lines if u is not None]
    return {"id": mid, "name": f"{player} {TITLE[stat]}", "display_name": f"{player} {TITLE[stat]}",
            "type": "total", "category_name": "Player Props", "sub_type": SUB[stat], "strike": None,
            "selections": [over, under]}


def slate(markets):
    d = copy.deepcopy(SLATE)
    d["markets"] = {"9001": markets}
    return d


# -- prices ------------------------------------------------------------------------------------

def test_american_odds_and_the_documented_example():
    assert american_to_prob(-110) == Decimal(110) / Decimal(210)
    assert american_to_prob(150) == Decimal("0.4")
    assert american_to_prob(-99) is None and american_to_prob("x") is None and american_to_prob(None) is None
    q, why = line_quote("t", [(american_to_prob(-110), Decimal(10))], [(american_to_prob(100), Decimal(10))], NOW)
    assert why is None and (q.yes_bid, q.yes_ask) == (Decimal("0.500000"), Decimal("0.523810"))
    q, _ = line_quote("t", [(american_to_prob(-110), None)], [], NOW)  # Over only: an upper bound, no midpoint
    assert q.yes_bid is None and q.yes_ask == Decimal("0.523810") and q.mid is None


def test_zero_size_and_crossed_snapshots_are_rejected():
    m = px_market(1, "Chase Brown", "rush_yds", [(49.5, -110, 0, 100, 10)])  # zero-size Over offer
    (ln,) = normalize_markets([m], GAME, "gk", "9001", _roster(), NOW)
    assert ln.quote.yes_ask is None and ln.quote.yes_bid == Decimal("0.5")
    m = px_market(2, "Chase Brown", "rush_yds", [(49.5, 150, 10, 150, 10)])  # buy Over 0.40, buy Under 0.40
    (ln,) = normalize_markets([m], GAME, "gk", "9001", _roster(), NOW)
    assert ln.contract.usage == "excluded" and "internally crossed" in ln.contract.excluded_reason


# -- matching ----------------------------------------------------------------------------------

def _roster():
    return RosterIndex(json.loads((KFIX / "roster.json").read_text()))


def test_markets_map_to_game_player_stat_and_half_point_threshold():
    m = px_market(11, "Chase Brown", "rush_yds", [(62.5, 200, 50, -250, 40), (72.5, 300, 5, -400, 5)])
    lines = normalize_markets([m, {"id": 12, "sub_type": "player_total_passing_touchdowns", "selections": []}],
                              GAME, "gk", "9001", _roster(), NOW)
    assert [ln.contract.threshold for ln in lines] == [62.5, 72.5]  # TD market not ingested
    c = lines[0].contract
    assert (c.stat, c.team_id, c.period, c.venue, c.usage) == ("rush_yds", "CIN", "full_game", "prophetx", "projection")
    assert c.venue_ref["over_strike_ids"] == ["11-o-62.5"] and c.venue_ref["under_strike_ids"] == ["11-u-62.5"]


def test_whole_number_line_is_excluded_with_a_reason():
    m = px_market(13, "Chase Brown", "rush_yds", [(50, -110, 10, -110, 10)])
    (ln,) = normalize_markets([m], GAME, "gk", "9001", _roster(), NOW)
    assert ln.contract.usage == "excluded" and "can push" in ln.contract.excluded_reason and ln.quote is None


def test_no_play_rule_mismatch_is_separate_with_a_reason():
    assert relation("px_player_stat_void_without_snap", "player_prop_fair_price_if_no_play")[0] == EQUIVALENT
    rel, why = relation("px_player_stat_void_without_snap", "pm_player_prop_dnp_resolves_no")
    assert rel == SEPARATE and "no-play rule mismatch" in why
    assert relation("px_unverified", "player_prop_fair_price_if_no_play")[0] == SEPARATE


def test_ambiguous_player_is_excluded():
    m = px_market(14, "Chase Brown", "rush_yds", [(49.5, -110, 10, -110, 10)])
    m["name"] = m["display_name"] = "Rushing specials"
    m["selections"][0][0]["name"] = "Chase Brown Over"
    m["selections"][1][0]["name"] = "Joe Burrow Under"
    (ln,) = normalize_markets([m], GAME, "gk", "9001", _roster(), NOW)
    assert ln.contract.usage == "excluded" and "ambiguous player" in ln.contract.excluded_reason


def test_batch_response_keyed_or_flat():
    assert group_markets({"9001": [{"id": 1}], "9002": None}, ["9001", "9002", "9003"]) == \
        {"9001": [{"id": 1}], "9002": [], "9003": []}
    assert group_markets([{"id": 1, "event_id": 9001}, {"id": 2, "event_id": "9002"}], ["9001", "9002"]) == \
        {"9001": [{"id": 1, "event_id": 9001}], "9002": [{"id": 2, "event_id": "9002"}]}


def test_client_sends_the_raw_key_batches_65_and_never_echoes_the_key():
    seen = []

    def handler(req: httpx.Request) -> httpx.Response:
        seen.append(req)
        ids = req.url.params.get("event_ids", "").split(",")
        if "get_all_market" in req.url.params and req.url.params["get_all_market"] != "true":
            return httpx.Response(400)
        return httpx.Response(200, json={"data": {i: [] for i in ids}})

    c = ProphetXClient("secret-key-123", url="https://px.test/partner", min_interval=0,
                       transport=httpx.MockTransport(handler))
    out = c.multiple_markets([str(i) for i in range(130)])
    assert len(seen) == 2 and len(out) == 130
    assert seen[0].headers["Authorization"] == "secret-key-123"  # raw key, no Bearer prefix
    assert "market_types" not in seen[0].url.params

    c401 = ProphetXClient("secret-key-123", url="https://px.test/partner", min_interval=0,
                          transport=httpx.MockTransport(lambda r: httpx.Response(401, text="bad key secret-key-123")))
    with pytest.raises(FeedUnauthorized) as e:
        c401.tournaments()
    assert "secret-key-123" not in str(e.value)


# -- the merge layer -----------------------------------------------------------------------------

def test_existing_interval_intersects_with_prophetx():
    c = combine_all([K(0.44, 0.58), X(0.49, 0.53)])
    assert (c.bid, c.ask) == (0.49, 0.53) and c.prophetx["outcome"] == "tightened"
    assert {r["venue"]: r["used"] for r in c.venues} == {"kalshi": "none", "prophetx": "bid+ask"}


def test_wider_redundant_quote_changes_nothing():
    base = combine_all([K(0.44, 0.58)])
    c = combine_all([K(0.44, 0.58), X(0.40, 0.60)])
    assert (c.bid, c.ask) == (base.bid, base.ask) and c.prophetx["outcome"] == "unchanged"


def test_one_sided_quote_tightens_only_its_edge():
    c = combine_all([K(0.40, 0.65), X(None, 0.60)])
    assert (c.bid, c.ask) == (0.40, 0.60)
    c = combine_all([K(0.40, 0.65), X(0.45, None)])
    assert (c.bid, c.ask) == (0.45, 0.65)


def test_stale_quote_is_left_out_with_a_reason():
    c = combine_all([K(0.40, 0.65), X(0.50, 0.55, stale=True)])
    assert (c.bid, c.ask) == (0.40, 0.65) and c.prophetx["outcome"] == "not_used"
    assert "stale" in next(r for r in c.venues if r["venue"] == PROPHETX)["reason"]


def test_new_threshold_is_one_constraint_between_neighbours():
    """Over 62.5 adds exactly one 63+ point between Kalshi 50+ and 75+."""
    ks = [_contract(f"KX-{t}", "kalshi", t) for t in (49.5, 74.5)]
    px = _contract("PX-7-62.5", "prophetx", 62.5, settlement="px_player_stat_void_without_snap")
    quotes = [Quote("KX-49.5", Decimal("0.60"), Decimal("0.62"), None, None, None, NOW, "orderbook"),
              Quote("KX-74.5", Decimal("0.20"), Decimal("0.22"), None, None, None, NOW, "orderbook"),
              Quote("PX-7-62.5", Decimal("0.38"), Decimal("0.41"), None, None, None, NOW, "prophetx")]
    ctx = _ctx(ks + [px], quotes)
    pts = ctx.raw_points(ctx.select(stat="rush_yds", subject_type="player", key="P1"))
    assert [p.threshold for p in pts] == [49.5, 62.5, 74.5]
    assert (pts[1].bid, pts[1].ask) == (0.38, 0.41) and pts[1].combine["prophetx"]["outcome"] == "added"
    base = estimate_stat(_ctx(ks, quotes[:2]).raw_points(ks), CurveSpec("rush_yds", "normal"), NOW, None)
    est = estimate_stat(pts, CurveSpec("rush_yds", "normal"), NOW, None)
    assert len(est.ladder.points) == len(base.ladder.points) + 1


def test_prophetx_alone_never_creates_a_ladder():
    px = _contract("PX-7-62.5", "prophetx", 62.5, settlement="px_player_stat_void_without_snap")
    ctx = _ctx([px], [Quote("PX-7-62.5", Decimal("0.38"), Decimal("0.41"), None, None, None, NOW, "prophetx")])
    assert ctx.select(stat="rush_yds", subject_type="player", key="P1") == []


def _three_way(px_res=None):
    k, pm, px = K(0.40, 0.45), PM(0.47), X(0.50, 0.55)
    pm_res = __import__("fantasy.markets.combine", fromlist=["decide"]).decide(
        "other_bid_over_kalshi_ask", None, None, True)  # depth unknown: fresh Kalshi kept against Polymarket
    out = set()
    for perm in itertools.permutations([k, pm, px]):
        c = combine_all(list(perm), {POLYMARKET: pm_res, PROPHETX: px_res})
        out.add(json.dumps([c.bid, c.ask, c.outcome, c.venues, c.prophetx], sort_keys=True, default=str))
    return out


def test_three_venue_conflict_is_independent_of_provider_order():
    unknown = decide_layer(PX_LOWER_OVER_BASE_UPPER, KALSHI, 300.0, None, True, "unknown")
    assert unknown.winner == KALSHI and unknown.basis == "fallback"
    results = _three_way(unknown)
    assert len(results) == 1
    bid, ask, outcome, rows, info = json.loads(results.pop())
    assert (bid, ask) == (0.40, 0.45) and info["outcome"] == "lost_conflict"
    assert info["discarded"][0]["venue"] == PROPHETX and info["discarded"][0]["side"] == "bid"

    deeper = decide_layer(PX_LOWER_OVER_BASE_UPPER, KALSHI, 300.0, 900.0, True, "contracts")
    results = _three_way(deeper)
    assert len(results) == 1
    bid, ask, _, rows, info = json.loads(results.pop())
    assert (bid, ask) == (0.50, 0.55) and info["outcome"] == "won_conflict"
    assert info["discarded"] == [{"venue": KALSHI, "ticker": "K", "side": "ask", "value": 0.45,
                                  "why": deeper.reason}]
    assert len(_three_way(None)) == 1  # unresolved: baseline kept, same in every order


def test_stale_baseline_with_unknown_depth_leaves_the_threshold_unquoted():
    r = decide_layer(PX_LOWER_OVER_BASE_UPPER, KALSHI, None, None, False, "unknown")
    assert r.winner == "none" and r.basis == "missing_coverage"
    c = combine_all([K(0.40, 0.45), X(0.50, 0.55)], {PROPHETX: r})
    assert (c.bid, c.ask) == (None, None) and c.prophetx["outcome"] == "dropped"


def test_post_kickoff_prophetx_quotes_are_ignored():
    ko = datetime.fromisoformat(GAME["kickoff_utc"])
    qs = [Quote("PX-1", Decimal("0.5"), Decimal("0.6"), None, None, None, ko - timedelta(minutes=1), "prophetx"),
          Quote("PX-1", Decimal("0.9"), Decimal("0.95"), None, None, None, ko + timedelta(minutes=1), "prophetx")]
    assert QuoteBook(qs, {"PX-1": ko}).latest("PX-1", ko + timedelta(hours=1)).bid == 0.5


def _contract(ticker, venue, thr, settlement="player_prop_fair_price_if_no_play"):
    c = Contract(ticker=ticker, event_ticker="E", series="S", game_key="gk", stat="rush_yds", subject_type="player",
                 subject_key="u", subject_name="P One", team_id="CIN", period="full_game", operator=">",
                 threshold=thr, display=ticker, settlement=settlement, usage="projection", contract_type="binary",
                 status="active", close_time=None, rules_hash="h", venue=venue)
    c.player_id, c.position = "P1", "RB"
    return c


def _ctx(contracts, quotes):
    return GameContext(GAME, NOW, contracts, QuoteBook(quotes), {}, _roster())


def test_context_merge_is_independent_of_contract_order():
    ks = [_contract(f"KX-{t}", "kalshi", t) for t in (49.5, 74.5)]
    xs = [_contract("PX-7-62.5", "prophetx", 62.5, "px_player_stat_void_without_snap"),
          _contract("PX-8-49.5", "prophetx", 49.5, "px_player_stat_void_without_snap")]
    quotes = [Quote("KX-49.5", Decimal("0.60"), Decimal("0.62"), None, None, None, NOW, "orderbook"),
              Quote("KX-74.5", Decimal("0.20"), Decimal("0.22"), None, None, None, NOW, "orderbook"),
              Quote("PX-7-62.5", Decimal("0.38"), Decimal("0.41"), None, None, None, NOW, "prophetx"),
              Quote("PX-8-49.5", Decimal("0.70"), Decimal("0.75"), None, None, None, NOW, "prophetx")]
    seen = set()
    for perm in itertools.permutations(ks + xs):
        ctx = _ctx(list(perm), quotes)
        pts = ctx.raw_points(ctx.select(stat="rush_yds", subject_type="player", key="P1"))
        seen.add(json.dumps([p.to_dict() if hasattr(p, "to_dict") else vars(p) for p in pts], default=str,
                            sort_keys=True))
    assert len(seen) == 1


# -- end to end: the recorded Kalshi week with a synthetic ProphetX slate -----------------------

class Down(FixtureProphetX):
    def tournaments(self):
        raise SourceError("ProphetX unreachable (test)")


class Unauthorized(FixtureProphetX):
    def tournaments(self):
        raise FeedUnauthorized("ProphetX /affiliate/get_tournaments returned HTTP 401 (check PROPHETX_API_KEY)")


def _replay(tmp_path, px, poly=None):
    if not (KFIX / "kalshi.json.gz").exists():
        pytest.skip("recorded fixture missing")
    conn = storage.connect(tmp_path / "x.db")
    src = FixtureKalshi(KFIX / "kalshi.json.gz")
    nfl, week = load_fixture_nfl(KFIX)
    stats = run_refresh(conn, src, nfl, week, src.now(), "replay", backfill=False, poly=poly, px=px)
    assert "error" not in stats, stats
    pid = storage.published_map(conn)["2026_13_CIN_CLE"]["snapshot_id"]
    return conn, stats, storage.snapshot_payload(conn, pid)


def _ladder(payload, stat):
    return next(v for v in payload["ladders"].values()
                if v["stat"] == stat and any("CINCBROWN" in t for p in v["ladder"]["points"] for t in p["tickers"]))


def _point(payload, stat, thr):
    return next(p for p in _ladder(payload, stat)["ladder"]["points"] if abs(p["threshold"] - thr) < 1e-9)


def _brown(payload):
    s = next(s for s in payload["subjects"] if s["name"] == "Chase Brown")
    return {k: round(v["mean"], 9) for k, v in s["components"].items() if v.get("mean") is not None}


CASES = [
    # Kalshi rush 60+ is 18-22: Over +375 / Under -400 gives 20.0-21.1, a tighter interval.
    px_market(101, "Chase Brown", "rush_yds", [(59.5, 375, 40, -400, 40),
                                               # No Kalshi 65+: Over +550 / Under -700 adds 12.5-15.4.
                                               (64.5, 550, 30, -700, 30),
                                               # Whole-number line: excluded, can push.
                                               (50, -110, 10, -110, 10)]),
    # Kalshi 5+ receptions is 26-29: an Over-only +270 (27.03) tightens only the ask.
    px_market(102, "Chase Brown", "rec", [(4.5, 270, 25, None, None)]),
    # Kalshi rec 20+ is 44-45: 40-50 is wider and changes nothing.
    px_market(103, "Chase Brown", "rec_yds", [(19.5, 100, 20, -150, 20),
                                              # Kalshi rec 30+ ask is 27: Under -250 puts the lower bound at 28.6.
                                              (29.5, 200, 15, -250, 5000)]),
]


def test_refresh_tightens_adds_and_records_a_conflict(tmp_path):
    conn, stats, pay = _replay(tmp_path, FixtureProphetX(slate(CASES)))
    p = _point(pay, "rush_yds", 59.5)
    assert (p["bid"], p["ask"]) == (0.2, 0.210527) and p["combine"]["prophetx"]["outcome"] == "tightened"
    p = _point(pay, "rush_yds", 64.5)
    assert (p["bid"], p["ask"]) == (0.125, 0.153847) and p["combine"]["prophetx"]["outcome"] == "added"
    assert [q["threshold"] for q in _ladder(pay, "rush_yds")["ladder"]["points"]].count(64.5) == 1
    p = _point(pay, "rec", 4.5)
    assert (p["bid"], p["ask"]) == (0.26, 0.270271) and {v["venue"]: v["used"] for v in p["venues"]} == \
        {"kalshi": "bid", "prophetx": "ask"}
    p = _point(pay, "rec_yds", 19.5)
    assert (p["bid"], p["ask"]) == (0.44, 0.45) and p["combine"]["prophetx"]["outcome"] == "unchanged"
    p = _point(pay, "rec_yds", 29.5)
    assert (p["bid"], p["ask"]) == (0.26, 0.27) and p["combine"]["prophetx"]["outcome"] == "lost_conflict"
    row = dict(conn.execute("SELECT * FROM quote_conflicts WHERE other_venue='prophetx'").fetchone())
    assert (row["cleared"], row["winner"], row["basis"]) == (0, KALSHI, "fallback") and row["other_depth"] is None
    body = json.loads(row["body"])
    assert body["depth_unit"] == "unknown" and body["base_venue"] == KALSHI
    px = stats["prophetx"]
    assert px["events"] == 1 and px["by_stat"] == {"rush_yds": 2, "rec": 1, "rec_yds": 2}
    assert any("whole-number" in k for k in px["excluded"])
    assert px["thresholds"]["tightened"] == 2 and px["thresholds"]["added"] == 1
    assert px["thresholds"]["lost_conflict"] == 1 and px["conflicts"]["persistent"] == 1
    assert pay["venues"]["prophetx"]["thresholds"]["added"] == 1


def test_known_depth_unit_lets_the_deeper_venue_win(tmp_path, monkeypatch):
    import fantasy.venues as venues
    monkeypatch.setattr(venues, "_px_cfg", lambda: {"enabled": True, "quantity_unit": "contracts"})
    conn, _, pay = _replay(tmp_path, FixtureProphetX(slate(CASES)))
    row = dict(conn.execute("SELECT * FROM quote_conflicts WHERE other_venue='prophetx'").fetchone())
    # Recorded Kalshi book: 467 contracts within 1c of the 27c ask, against 5,000 on the ProphetX Under.
    assert (row["kalshi_depth"], row["other_depth"], row["winner"], row["basis"]) == (467, 5000, PROPHETX, "depth")
    p = _point(pay, "rec_yds", 29.5)
    assert (p["bid"], p["ask"]) == (0.285714, 0.333334) and p["combine"]["prophetx"]["outcome"] == "won_conflict"
    assert p["combine"]["prophetx"]["discarded"][0] | {"why": None} ==         {"venue": KALSHI, "ticker": p["combine"]["prophetx"]["discarded"][0]["ticker"], "side": "ask", "value": 0.27,
         "why": None}


def test_redundant_slate_reproduces_the_baseline_projection(tmp_path):
    _, _, base = _replay(tmp_path / "a", None)
    wider = px_market(103, "Chase Brown", "rec_yds", [(19.5, 100, 20, -150, 20)])  # 40-50 vs Kalshi 44-45
    _, _, red = _replay(tmp_path / "b", FixtureProphetX(slate([wider])))
    assert _brown(red) == _brown(base)


@pytest.mark.parametrize("feed", [None, Down(slate(CASES)), Unauthorized(slate(CASES)),
                                  FixtureProphetX(slate([]))])
def test_disabled_unavailable_or_empty_prophetx_reproduces_the_baseline(tmp_path, feed):
    _, _, base = _replay(tmp_path / "a", None)
    conn, stats, pay = _replay(tmp_path / "b", feed)
    assert _brown(pay) == _brown(base)
    if isinstance(feed, Unauthorized):
        assert stats["prophetx"]["unauthorized"] and stats["prophetx"]["errors"]
    if isinstance(feed, Down):
        st = dict(conn.execute("SELECT * FROM source_status WHERE source='prophetx'").fetchone())
        assert st["ok"] == 0 and "unreachable" in st["message"]


def test_post_kickoff_refresh_cannot_revise_a_frozen_forecast(tmp_path):
    conn, _, before = _replay(tmp_path, None)
    sid = storage.published_map(conn)["2026_13_CIN_CLE"]["snapshot_id"]
    src = FixtureKalshi(KFIX / "kalshi.json.gz")
    nfl, week = load_fixture_nfl(KFIX)
    later = datetime.fromisoformat(GAME["kickoff_utc"]) + timedelta(minutes=30)
    run_refresh(conn, src, nfl, week, later, "replay", backfill=False, px=FixtureProphetX(slate(CASES)))
    pub = storage.published_map(conn)["2026_13_CIN_CLE"]
    assert pub["snapshot_id"] == sid and pub["frozen"] == 1
    assert storage.snapshot_payload(conn, sid) == before


# -- diagnostic report ------------------------------------------------------------------------------

def test_report_compares_baseline_and_three_venues_on_the_same_snapshots(tmp_path):
    from fantasy.venue_report import report
    conn, _, _ = _replay(tmp_path, FixtureProphetX(slate(CASES)))
    r = report(conn)
    assert r["prophetx"].startswith("configured") and r["games_scanned"] == 13
    assert r["rebuild_matches_published"] == 13
    assert r["usable_lines_by_stat"] == {"rush_yds": 2, "rec": 1, "rec_yds": 2}
    assert r["thresholds"]["added"] == 1 and r["thresholds"]["tightened"] == 2
    assert any("whole-number" in k for k in r["exclusions"]) and len(r["conflicts"]) == 1
    brown = next(d for d in r["largest_changes"] if d["name"] == "Chase Brown")
    assert brown["delta"] != 0 and r["players_changed"] == 1
    ex = {e["outcome"]: e for e in r["examples"]}
    assert ex["added"]["baseline"] == [None, None] and ex["added"]["merged"] == [0.125, 0.153847]


@pytest.mark.parametrize("feed, expect", [(None, "unavailable"), (FixtureProphetX(slate([])), "configured")])
def test_report_tells_missing_credentials_from_zero_coverage(tmp_path, feed, expect):
    from fantasy.venue_report import report
    conn, _, _ = _replay(tmp_path, feed)
    r = report(conn)
    assert r["prophetx"].startswith(expect) and r["players_changed"] == 0
    assert ("note" in r) == (expect == "configured")
