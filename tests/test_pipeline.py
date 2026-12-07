"""Refresh, publish, freeze and API consistency.

End-to-end tests replay the clearly-labelled recorded fixture in
tests/fixtures/week13_2026 (real public Kalshi markets captured on the
recording date). They never touch the network.
"""

import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from fantasy import api, storage
from fantasy.markets.quotes import Quote
from fantasy.projections.context import QuoteBook
from fantasy.refresh import RefreshLock, load_fixture_nfl, run_refresh
from fantasy.sources.kalshi import FixtureKalshi, SourceError

FIXTURE = Path(__file__).parent / "fixtures" / "week13_2026"
needs_fixture = pytest.mark.skipif(not (FIXTURE / "kalshi.json.gz").exists(), reason="recorded fixture missing")
T0 = datetime(2026, 12, 6, 18, 0, tzinfo=timezone.utc)


def q(ticker, bid, ask, at):
    from decimal import Decimal
    return Quote(ticker, Decimal(str(bid)), Decimal(str(ask)), Decimal(str(1 - ask)), None, None, at, "orderbook")


def test_quote_book_never_uses_in_game_quotes():
    book = QuoteBook([q("T", 0.5, 0.52, T0 - timedelta(minutes=5)), q("T", 0.9, 0.92, T0),
                      q("T", 0.95, 0.97, T0 + timedelta(minutes=30))], {"T": T0})
    latest = book.latest("T", T0 + timedelta(hours=1))
    assert latest is not None and latest.bid == 0.5


def test_refresh_lock_is_exclusive(tmp_path):
    lock = tmp_path / "x.lock"
    with RefreshLock(lock):
        with pytest.raises(SourceError):
            with RefreshLock(lock):
                pass
    assert not lock.exists()


# -- fixture replay ---------------------------------------------------------------------------

@pytest.fixture(scope="module")
def replay(tmp_path_factory):
    if not (FIXTURE / "kalshi.json.gz").exists():
        pytest.skip("recorded fixture missing")
    db = tmp_path_factory.mktemp("db") / "fixture.db"
    conn = storage.connect(db)
    src = FixtureKalshi(FIXTURE / "kalshi.json.gz")
    nfl, week = load_fixture_nfl(FIXTURE)
    storage.set_meta(conn, "mode", "fixture")
    storage.set_meta(conn, "clock", src.recorded_at.isoformat())
    stats = run_refresh(conn, src, nfl, week, src.now(), "replay")
    assert "error" not in stats, stats
    return conn, src, nfl, week, db, stats


@pytest.fixture()
def client(replay, monkeypatch):
    monkeypatch.setattr(api, "DB_PATH", replay[4])
    monkeypatch.setattr(api, "_local", threading.local())
    api._cache.clear()
    return TestClient(api.app)


@needs_fixture
def test_replay_publishes_every_listed_game(replay):
    conn, src, nfl, week, _, stats = replay
    pubs = storage.published_map(conn)
    assert stats["publish"]["published"] >= 10
    for gid, p in pubs.items():
        payload = storage.snapshot_payload(conn, p["snapshot_id"])
        assert payload["subjects"], gid


@needs_fixture
def test_started_games_are_frozen_with_pregame_quotes_only(replay):
    conn, src, nfl, week, _, stats = replay
    started = [g for g in nfl.games if g["week"] == week and datetime.fromisoformat(g["kickoff_utc"]) <= src.now()]
    pubs = storage.published_map(conn)
    for g in started:
        if g["game_id"] not in pubs:
            continue
        assert pubs[g["game_id"]]["frozen"] == 1
        payload = storage.snapshot_payload(conn, pubs[g["game_id"]]["snapshot_id"])
        assert payload["source"] == "kalshi-candlestick-pregame"
        assert payload["quote_time"] < g["kickoff_utc"]
        assert sum(s["complete"] for s in payload["subjects"]) > len(payload["subjects"]) // 2


@needs_fixture
def test_republish_is_idempotent_and_frozen_games_never_change(replay):
    conn, src, nfl, week, _, _ = replay
    before = storage.published_map(conn)
    stats = run_refresh(conn, src, nfl, week, src.now(), "replay")
    after = storage.published_map(conn)
    assert stats["publish"]["published"] == 0  # same quotes -> unchanged
    assert {g: p["snapshot_id"] for g, p in before.items()} == {g: p["snapshot_id"] for g, p in after.items()}


@needs_fixture
def test_failed_refresh_keeps_last_published_snapshot(replay):
    conn, src, nfl, week, _, _ = replay

    class Broken(FixtureKalshi):
        def __init__(self):  # noqa: D401 - reuse recorded clock only
            self.recorded_at = src.recorded_at

        def open_events(self, series):
            raise SourceError("simulated outage")

        def orderbooks(self, tickers):
            raise SourceError("simulated outage")

    before = storage.published_map(conn)
    stats = run_refresh(conn, Broken(), nfl, week, src.now() - timedelta(seconds=1), "replay", backfill=False)
    assert "error" in stats
    assert storage.published_map(conn) == before
    assert storage.last_runs(conn, 1)[0]["status"] == "failed"


@needs_fixture
def test_publish_is_atomic(replay):
    conn = replay[0]
    before = storage.published_map(conn)
    gids = [g for g, p in before.items() if not p["frozen"]][:2]
    good = storage.snapshot_payload(conn, before[gids[0]]["snapshot_id"])
    good = {**good, "quote_time": "changed"}
    with pytest.raises(KeyError):
        storage.publish(conn, 999, {gids[0]: good, gids[1]: {"snapshot_time": "x"}}, set(), None, T0)
    assert storage.published_map(conn) == before


# -- API consistency ---------------------------------------------------------------------------

@needs_fixture
def test_same_projection_across_views_and_detail(client):
    params = {"platform": "sleeper", "reception": "half"}
    rank = client.get("/api/projections", params=params).json()["rows"]
    r = next(x for x in rank if x["complete"] and x["position"] == "WR")
    by_game = client.get("/api/projections", params={**params, "game_id": r["game_id"]}).json()["rows"]
    by_team = client.get("/api/projections", params={**params, "team": r["team"]}).json()["rows"]
    detail = client.get("/api/subject", params={**params, "game_id": r["game_id"], "subject_id": r["subject_id"]}).json()
    pick = lambda rows: next(x for x in rows if x["subject_id"] == r["subject_id"])["points"]  # noqa: E731
    assert pick(by_game) == pick(by_team) == r["points"] == detail["scoring"]["points"]
    contrib = sum(c["points"] for c in detail["scoring"]["contributions"] if c["points"] is not None)
    assert contrib == pytest.approx(detail["scoring"]["points"])


@needs_fixture
def test_position_filters_and_platform_switch(client):
    flex = client.get("/api/projections", params={"position": "FLEX"}).json()["rows"]
    assert flex and {r["position"] for r in flex} <= {"RB", "WR", "TE"}
    dst = client.get("/api/projections", params={"position": "D/ST"}).json()["rows"]
    assert dst and all(r["position"] == "D/ST" for r in dst)
    espn = {r["subject_id"]: r["points"] for r in client.get("/api/projections", params={"platform": "espn"}).json()["rows"]}
    yahoo = {r["subject_id"]: r["points"] for r in client.get("/api/projections", params={"platform": "yahoo"}).json()["rows"]}
    assert espn.keys() == yahoo.keys() and any(abs(espn[k] - yahoo[k]) > 1e-9 for k in espn)


@needs_fixture
def test_schedule_and_teams_views(client):
    sched = client.get("/api/schedule").json()
    times = {(g["et_date"], g["et_time"]) for g in sched["games"]}
    assert len(sched["games"]) >= 12 and len(times) >= 4
    teams = client.get("/api/teams").json()
    statuses = [t["status"] for c in teams["conferences"] for d in c["divisions"] for t in d["teams"]]
    assert len(statuses) == 32 and "available" in statuses
    assert {c["conference"] for c in teams["conferences"]} == {"AFC", "NFC"}
    meta = client.get("/api/meta").json()
    assert meta["mode"] == "fixture"


@needs_fixture
def test_points_distribution_mean_matches_total(client):
    rows = client.get("/api/projections").json()["rows"]
    seen = set()
    for r in rows:
        if r["position"] in seen:
            continue
        seen.add(r["position"])
        d = client.get("/api/subject", params={"game_id": r["game_id"], "subject_id": r["subject_id"]}).json()
        dist = d["distribution"]
        assert dist["mean"] == pytest.approx(d["scoring"]["points"], abs=1e-6), r["name"]
        assert sum(b["p"] for b in dist["histogram"]) == pytest.approx(1.0, abs=1e-3)
        assert dist["quantiles"]["p10"] <= dist["quantiles"]["p50"] <= dist["quantiles"]["p90"]
    assert {"QB", "K", "D/ST"} <= seen


def test_auto_refresh_runs_until_stopped(tmp_path, monkeypatch):
    import fantasy.refresh as refresh_mod
    calls = []
    stop = threading.Event()

    def fake_refresh(conn, db, mode, **kw):
        calls.append(mode)
        if len(calls) == 3:
            stop.set()
        return {"ok": True} if len(calls) != 2 else {"error": "kalshi down"}  # a failure must not stop the loop

    monkeypatch.setattr(api, "DB_PATH", tmp_path / "live.db")
    monkeypatch.setattr(refresh_mod, "refresh_live", fake_refresh)
    api._refresh_forever(stop, 0)
    assert calls == ["loop", "loop", "loop"]
    assert storage.get_meta(storage.connect(tmp_path / "live.db"), "mode") == "live"


@needs_fixture
def test_auto_refresh_never_touches_a_fixture_database(replay, monkeypatch):
    import fantasy.refresh as refresh_mod
    monkeypatch.setattr(api, "DB_PATH", replay[4])
    monkeypatch.setattr(refresh_mod, "refresh_live", lambda *a, **k: pytest.fail("refreshed a fixture db"))
    api._refresh_forever(threading.Event(), 0)  # returns immediately
    assert storage.get_meta(replay[0], "mode") == "fixture"
