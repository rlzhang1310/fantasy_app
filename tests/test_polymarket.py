"""Polymarket as a second read-only venue: contract matching, quote combining, conflicts, outages.

The event fixture is a trimmed copy of the real Gamma response for CIN @ CLE (recorded 2026-12-05).
End-to-end cases replay the recorded week-13 Kalshi fixture with a Polymarket capture built from that
event, with prices set per case.
"""

import copy
import json
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

import pytest

from fantasy import storage
from fantasy.markets.combine import (EQUIVALENT, K_BID_OVER_OTHER_ASK, KALSHI, LOWER_BOUND, OTHER_BID_OVER_K_ASK,
                                     POLYMARKET, SEPARATE, VenueQuote, combine, decide, kalshi_depth,
                                     polymarket_depth)
from fantasy.markets.polymarket import normalize_event, over_quote, validate_event
from fantasy.markets.quotes import Quote
from fantasy.projections.context import QuoteBook
from fantasy.refresh import load_fixture_nfl, run_refresh
from fantasy.sources.kalshi import FixtureKalshi, SourceError
from fantasy.sources.polymarket import FixturePolymarket, props_slug

HERE = Path(__file__).parent
EVENT = json.loads((HERE / "fixtures" / "polymarket" / "nfl-cin-cle-2026-12-06-player-props.json").read_text())
KFIX = HERE / "fixtures" / "week13_2026"
SLUG = "nfl-cin-cle-2026-12-06-player-props"
GAME = {"game_id": "2026_13_CIN_CLE", "away_team": "CIN", "home_team": "CLE", "kickoff_utc": "2026-12-06T18:00:00+00:00"}
NOW = datetime(2026, 12, 5, 12, 0, tzinfo=timezone.utc)


def K(bid, ask):
    return VenueQuote(KALSHI, "K", bid, ask, NOW)


def P(bid, ask, relation=EQUIVALENT, stale=False):
    return VenueQuote(POLYMARKET, "PM-1", bid, ask, NOW, stale, relation, "test")


# -- acceptance: combining -------------------------------------------------------------------

def test_comparable_quotes_take_best_bid_and_best_ask():
    c = combine([K(0.59, 0.60), P(0.49, 0.60)])
    assert (c.bid, c.ask) == (0.59, 0.60) and c.outcome == "unchanged"


def test_one_sided_polymarket_bid_tightens_the_lower_bound():
    c = combine([K(0.40, 0.65), P(0.55, None)])
    assert (c.bid, c.ask) == (0.55, 0.65) and c.outcome == "tightened"
    assert {v["venue"]: v["used"] for v in c.venues} == {"kalshi": "ask", "polymarket": "bid"}


def test_equal_endpoints_are_a_valid_interval():
    c = combine([K(0.40, 0.50), P(0.50, None)])
    assert (c.bid, c.ask) == (0.50, 0.50) and not c.is_cross


def cross_case(kd, pd, kalshi_fresh=True):
    """Kalshi 48-49 and a Polymarket ask of 47: a cross; depth decides."""
    quotes = [K(0.48, 0.49), P(None, 0.47)]
    first = combine(quotes)
    assert first.outcome == "unresolved_cross" and first.cross["side"] == K_BID_OVER_OTHER_ASK
    res = decide(first.cross["side"], kd, pd, kalshi_fresh)
    return res, combine(quotes, res)


def test_persistent_cross_goes_to_the_deeper_venue():
    res, c = cross_case(kd=80, pd=500)  # Kalshi bid depth 80 vs Polymarket ask depth 500
    assert res.winner == POLYMARKET and res.basis == "depth"
    assert (c.bid, c.ask) == (None, 0.47)  # the Polymarket ask, alone: its own quote
    res, c = cross_case(kd=500, pd=80)
    assert res.winner == KALSHI and (c.bid, c.ask) == (0.48, 0.49)


def test_missing_or_tied_depth_falls_back_to_fresh_kalshi():
    for kd, pd in ((None, 500), (80, None), (100, 100)):
        res, c = cross_case(kd, pd)
        assert res.winner == KALSHI and res.basis == "fallback" and (c.bid, c.ask) == (0.48, 0.49)
    res, _ = cross_case(None, None, kalshi_fresh=False)
    assert res.winner == POLYMARKET and "stale" in res.reason


def test_depth_counts_contracts_within_a_cent_of_the_competing_price():
    # Kalshi bid side: YES bids at 0.48 (50) and 0.47 (30) count; 0.46 does not.
    kbook = {"yes_dollars": [["0.4800", "50"], ["0.4700", "30"], ["0.4600", "999"]],
             # YES ask 0.49 = 1 - NO bid 0.51; NO bids 0.51 (20) and 0.50 (5) are within a cent.
             "no_dollars": [["0.5100", "20"], ["0.5000", "5"], ["0.4800", "999"]]}
    assert kalshi_depth(kbook, "bid", 0.48, 0.01) == 80
    assert kalshi_depth(kbook, "ask", 0.49, 0.01) == 25
    pbook = {"bids": [{"price": "0.46", "size": "10"}], "asks": [{"price": "0.47", "size": "300"},
                                                                  {"price": "0.48", "size": "200"},
                                                                  {"price": "0.50", "size": "999"}]}
    assert polymarket_depth(pbook, "ask", 0.47, 0.01) == 500
    assert kalshi_depth(None, "bid", 0.5, 0.01) is None and polymarket_depth(None, "ask", 0.5, 0.01) is None


def test_separate_contract_never_used_even_when_deeper():
    # A protected contract / materially different no-play rule: listed with its reason, never used.
    c = combine([K(0.48, 0.49), P(0.20, 0.30, relation=SEPARATE)])
    assert (c.bid, c.ask) == (0.48, 0.49) and not c.is_cross
    assert next(v for v in c.venues if v["venue"] == POLYMARKET)["used"] == "none"


def test_lower_bound_relation_uses_the_bid_only():
    c = combine([K(0.40, 0.65), P(0.45, 0.50, relation=LOWER_BOUND)])
    assert (c.bid, c.ask) == (0.45, 0.65)
    pm = next(v for v in c.venues if v["venue"] == POLYMARKET)
    assert pm["used"] == "bid" and "ask not usable" in pm["reason"]
    # Its bid above Kalshi's ask is a real cross (Kalshi's YES is worth at least the Polymarket YES).
    c = combine([K(0.40, 0.45), P(0.50, 0.60, relation=LOWER_BOUND)])
    assert c.outcome == "unresolved_cross" and c.cross["side"] == OTHER_BID_OVER_K_ASK


def test_stale_second_venue_quote_is_ignored_and_fills_gaps():
    assert combine([K(0.40, 0.65), P(0.55, 0.60, stale=True)]).outcome == "unchanged"
    c = combine([P(0.30, None, relation=LOWER_BOUND)])
    assert c.outcome == "filled" and (c.bid, c.ask) == (0.30, None)


# -- normalising the real event ----------------------------------------------------------------

def test_real_event_normalises_to_comparable_contracts():
    assert validate_event(EVENT, GAME) is None
    assert "do not match" in validate_event(EVENT, {**GAME, "home_team": "PIT"})
    rows = {c.display: (c, q) for c, q, _ in normalize_event(EVENT, GAME, "2026-12-06:CIN@CLE", NOW)}
    c, q = rows["Shedeur Sanders: Passing Yards O/U 149.5"]
    assert (c.stat, c.threshold, c.settlement, c.usage) == ("pass_yds", 149.5, "pm_player_prop_dnp_resolves_no",
                                                            "projection")
    assert q.yes_bid == Decimal("0.58") and q.yes_ask == Decimal("0.7") and c.team_id == "CLE"
    c, q = rows["Shedeur Sanders: Passing Yards O/U 124.5"]
    assert q.yes_bid is None and q.yes_ask == Decimal("0.9")  # a missing side stays missing
    c, _ = rows["Chase Brown: Anytime Touchdown"]
    assert (c.stat, c.threshold, c.settlement) == ("td", 0.5, "pm_rush_rec_td_dnp_resolves_no")
    assert rows["Chase Brown: 2+ Touchdowns"][0].threshold == 1.5
    lr, q = rows["Jerry Jeudy: Longest Reception O/U 14.5"]
    assert lr.usage == "excluded" and q is None
    assert c.venue_ref["over_index"] == 0 and c.venue_ref["over_token"]


def test_over_token_at_index_one_is_converted():
    m = {"bestBid": 0.30, "bestAsk": 0.40}  # quoted for the first token, "Under"
    q = over_quote(m, 1, "PM-x", NOW)
    assert (q.yes_bid, q.yes_ask) == (Decimal("0.60"), Decimal("0.70"))


def test_integer_line_and_missing_overtime_rule():
    ev = copy.deepcopy(EVENT)
    m = next(x for x in ev["markets"] if x["sportsMarketType"] == "rushing_yards")
    m["line"] = 60
    m["description"] = m["description"].replace("Overtime is included if played. ", "")
    c = next(c for c, _, _ in normalize_event(ev, GAME, "gk", NOW) if c.ticker == f"PM-{m['id']}")
    assert c.threshold == 60.5 and c.settlement == "pm_overtime_excluded"


def test_quotes_after_kickoff_never_enter_the_pregame_book():
    ko = datetime(2026, 12, 6, 18, 0, tzinfo=timezone.utc)
    qs = [Quote("PM-1", Decimal("0.5"), Decimal("0.6"), Decimal("0.4"), None, None, ko - timedelta(minutes=1),
                "polymarket_gamma"),
          Quote("PM-1", Decimal("0.9"), Decimal("0.95"), Decimal("0.05"), None, None, ko + timedelta(minutes=1),
                "polymarket_gamma")]
    assert QuoteBook(qs, {"PM-1": ko}).latest("PM-1", ko + timedelta(hours=1)).bid == 0.5


# -- end to end: replay Kalshi with a Polymarket capture --------------------------------------

def _market(question, mtype, line, bid, ask, mid):
    base = next(m for m in EVENT["markets"] if m["sportsMarketType"] == mtype)
    m = copy.deepcopy(base)
    toks = [f"{mid}1", f"{mid}0"]
    m.update(id=str(mid), question=question, line=line, bestBid=bid, bestAsk=ask, clobTokenIds=json.dumps(toks),
             icon="https://x/nfl-player-props/cin-chase-brown.png")
    return m


def _capture(markets, books=None):
    ev = {k: v for k, v in EVENT.items() if k != "markets"}
    ev["markets"] = markets
    return {"recorded_at": NOW.isoformat(), "sports": [{"sport": "nfl"}], "events": {SLUG: ev}, "books": books or {}}


class Down(FixturePolymarket):
    def sports(self):
        raise SourceError("Polymarket unreachable (test)")


def _replay(tmp_path, poly):
    if not (KFIX / "kalshi.json.gz").exists():
        pytest.skip("recorded fixture missing")
    conn = storage.connect(tmp_path / "x.db")
    src = FixtureKalshi(KFIX / "kalshi.json.gz")
    nfl, week = load_fixture_nfl(KFIX)
    stats = run_refresh(conn, src, nfl, week, src.now(), "replay", backfill=False, poly=poly)
    assert "error" not in stats, stats
    pid = storage.published_map(conn)["2026_13_CIN_CLE"]["snapshot_id"]
    return conn, stats, storage.snapshot_payload(conn, pid)


def _point(payload, stat, thr):
    lad = next(v for v in payload["ladders"].values()
               if v["stat"] == stat and any("CINCBROWN" in t for p in v["ladder"]["points"] for t in p["tickers"]))
    return next(p for p in lad["ladder"]["points"] if abs(p["threshold"] - thr) < 1e-9)


def _cook(payload):
    s = next(s for s in payload["subjects"] if s["name"] == "Chase Brown")
    return {k: round(v["mean"], 6) for k, v in s["components"].items() if v.get("mean") is not None}


def test_refresh_combines_fills_and_settles_a_cross(tmp_path):
    markets = [
        # Kalshi rush 50+ is 30-34: a Polymarket bid of 32 tightens it (its ask is never used).
        _market("Chase Brown: Rushing Yards O/U 49.5", "rushing_yards", 49.5, 0.32, 0.36, 101),
        # Kalshi has no 35+: a Polymarket bid fills that threshold as a lower bound.
        _market("Chase Brown: Rushing Yards O/U 34.5", "rushing_yards", 34.5, 0.55, 0.62, 102),
        # Kalshi 4+ receptions ask is 47: a Polymarket bid of 50 crosses it; the recheck keeps it crossed.
        _market("Chase Brown: Receptions O/U 3.5", "receptions", 3.5, 0.50, 0.58, 103),
    ]
    books = {"1031": {"asset_id": "1031", "bids": [{"price": "0.50", "size": "500"}], "asks": []}}
    conn, stats, pay = _replay(tmp_path, FixturePolymarket(_capture(markets, books)))

    p = _point(pay, "rush_yds", 49.5)
    assert (p["bid"], p["ask"]) == (0.32, 0.34) and p["combine"]["outcome"] == "tightened"
    assert {v["venue"]: v["used"] for v in p["venues"]} == {"kalshi": "ask", "polymarket": "bid"}
    p = _point(pay, "rush_yds", 34.5)
    assert (p["bid"], p["ask"]) == (0.55, None) and p["combine"]["outcome"] == "filled"
    p = _point(pay, "rec", 3.5)
    assert p["combine"]["outcome"] == "resolved"
    row = dict(conn.execute("SELECT * FROM quote_conflicts").fetchone())
    assert row["cleared"] == 0 and row["side"] == OTHER_BID_OVER_K_ASK
    assert row["other_depth"] == 500 and row["kalshi_depth"] is not None
    assert row["winner"] == (POLYMARKET if 500 > row["kalshi_depth"] else KALSHI)
    assert p["combine"]["cross"]["resolution"]["winner"] == row["winner"]
    th = stats["polymarket"]["thresholds"]
    assert th["tightened"] == 1 and th["filled"] == 1 and th["resolved"] == 1
    assert stats["polymarket"]["conflicts"]["persistent"] == 1
    assert pay["venues"]["thresholds"]["filled"] == 1


def test_polymarket_outage_leaves_the_kalshi_refresh_unchanged(tmp_path):
    _, _, base = _replay(tmp_path / "a", None)
    conn, stats, down = _replay(tmp_path / "b", Down(_capture([])))
    assert stats["polymarket"]["errors"] and _cook(down) == _cook(base)
    st = dict(conn.execute("SELECT * FROM source_status WHERE source='polymarket'").fetchone())
    assert st["ok"] == 0 and "unreachable" in st["message"]


def test_slug_uses_lowercase_nflverse_codes():
    assert props_slug("CIN", "CLE", "2026-12-06") == SLUG


def test_night_games_use_the_utc_date_in_the_slug():
    from fantasy.markets.polymarket import slug_dates
    snf = {"kickoff_utc": "2026-12-07T01:20:00+00:00"}  # Sunday 8:20 PM ET
    assert slug_dates(snf) == ["2026-12-07", "2026-12-06"]
    assert slug_dates(GAME) == ["2026-12-06"]
