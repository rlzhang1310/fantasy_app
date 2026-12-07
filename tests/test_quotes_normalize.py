"""Quote parsing (fixed-point, missing sides) and contract normalisation."""

from datetime import datetime, timezone
from decimal import Decimal

from fantasy.markets.ladder import RawPoint, merge_duplicates
from fantasy.markets.normalize import normalize_events, normalize_market, parse_event
from fantasy.markets.quotes import Quote, parse_fixed

T0 = datetime(2026, 12, 6, 15, 0, tzinfo=timezone.utc)


def test_fixed_point_without_whole_cent_assumption():
    assert parse_fixed("0.4250") == Decimal("0.4250")
    assert parse_fixed("0.0010") == Decimal("0.001")
    assert parse_fixed("") is None and parse_fixed(None) is None and parse_fixed("nan") is None


def test_orderbook_ask_is_one_minus_best_no_bid():
    q = Quote.from_orderbook("T", {"yes_dollars": [["0.4100", "10.00"], ["0.4250", "3.00"]],
                                   "no_dollars": [["0.5500", "2.00"], ["0.5650", "0"]]}, T0)
    assert q.yes_bid == Decimal("0.4250")      # best YES bid, sub-cent kept
    assert q.yes_ask == Decimal("0.4500")      # 1 - best NO bid with size (0.5650 has zero size)
    assert q.mid == float((Decimal("0.4250") + Decimal("0.45")) / 2)


def test_missing_sides_preserved():
    only_yes = Quote.from_orderbook("T", {"yes_dollars": [["0.0300", "5"]], "no_dollars": []}, T0)
    assert only_yes.yes_bid == Decimal("0.03") and only_yes.yes_ask is None and not only_yes.two_sided
    listing = Quote.from_market({"ticker": "T", "yes_bid_dollars": "0.0000", "no_bid_dollars": "0.9000"}, T0)
    assert listing.yes_bid is None and listing.yes_ask == Decimal("0.1000")


def test_row_round_trip_keeps_precision():
    q = Quote.from_orderbook("T", {"yes_dollars": [["0.1234", "1"]], "no_dollars": [["0.8000", "1"]]}, T0)
    assert Quote.from_row(q.to_row()) == q


def test_duplicate_equivalent_markets_merge_to_best_bid_and_ask():
    raw = [RawPoint(149.5, 0.60, 0.70, ["A"], T0), RawPoint(149.5, 0.62, 0.75, ["B"], T0)]
    merged = merge_duplicates(raw)
    assert len(merged) == 1
    assert (merged[0].bid, merged[0].ask) == (0.62, 0.70)
    assert set(merged[0].tickers) == {"A", "B"}


def market(**over):
    m = {"ticker": "KXNFLPASSYDS-26DEC06CINCLE-CLESSANDERS2-150", "title": "Shedeur Sanders: 150+ passing yards",
         "yes_sub_title": "Shedeur Sanders: 150+", "strike_type": "greater", "floor_strike": 149.5,
         "status": "active", "rules_primary": "If Shedeur Sanders records more than 149.5 passing yards...",
         "rules_secondary": "", "custom_strike": {"football_player": "p-uuid", "football_team": "cle-uuid"}}
    m.update(over)
    return m


def test_event_ticker_parses_matchup():
    assert parse_event("KXNFLFG-26DEC06CINCLE") == ("KXNFLFG", "2026-12-06", "CIN", "CLE")
    assert parse_event("KXNFLFG-26DEC03KCLAR") == ("KXNFLFG", "2026-12-03", "KC", "LA")


def test_player_threshold_is_strict_floor_strike():
    c = normalize_market(market(), "KXNFLPASSYDS-26DEC06CINCLE", {"cle-uuid": "CLE"})
    assert (c.stat, c.subject_type, c.team_id, c.operator, c.threshold) == ("pass_yds", "player", "CLE", ">", 149.5)
    assert c.usage == "projection" and c.game_key == "2026-12-06:CIN@CLE"


def test_at_least_strike_converted_for_integer_stats():
    c = normalize_market(market(strike_type="greater_or_equal", floor_strike=150), "KXNFLPASSYDS-26DEC06CINCLE",
                         {"cle-uuid": "CLE"})
    assert (c.operator, c.threshold) == (">=", 149.5)


def test_title_strike_disagreement_is_noted():
    c = normalize_market(market(floor_strike=174.5), "KXNFLPASSYDS-26DEC06CINCLE", {"cle-uuid": "CLE"})
    assert any("strike used" in n for n in c.notes)


def test_partial_game_and_leader_markets_excluded():
    half = normalize_market(market(rules_primary="If X records more than 49.5 passing yards in the 1st half"),
                            "KXNFLPASSYDS-26DEC06CINCLE", {"cle-uuid": "CLE"})
    assert half.usage == "excluded" and half.period == "partial"


def test_dst_subject_and_team_markets():
    dst = normalize_market(market(ticker="KXNFLFFPTS-26DEC06MIADEN-DENDENDST-12P5", yes_sub_title="DEN Broncos D/ST: Over 12.5",
                                  title="DEN Broncos D/ST fantasy points", floor_strike=12.5),
                           "KXNFLFFPTS-26DEC06MIADEN", {})
    assert dst.subject_type == "dst" and dst.team_id == "DEN" and dst.subject_key == "DST_DEN"
    events = {"KXNFLTEAMSACK": [{"event_ticker": "KXNFLTEAMSACK-26DEC03KCLAR", "markets": [
        {"ticker": "KXNFLTEAMSACK-26DEC03KCLAR-KC3", "title": "Kansas City: 3+ sacks", "yes_sub_title": "3+",
         "strike_type": "greater", "floor_strike": 2.5, "status": "active", "rules_primary": "", "rules_secondary": "",
         "custom_strike": {"football_team": "kc-uuid"}}]}]}
    [team] = normalize_events(events)
    assert team.subject_type == "team" and team.team_id == "KC" and team.threshold == 2.5
