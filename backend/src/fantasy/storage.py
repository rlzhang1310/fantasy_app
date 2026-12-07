"""SQLite storage: raw observations, normalised contracts, published snapshots.

Ownership
---------
* ``refresh.py`` is the only writer. It records raw market metadata and every
  quote observation (append-only, idempotent on ticker/observed_at/source),
  builds snapshots in memory, then publishes them in ONE transaction that
  swaps the ``published`` pointers. A failed refresh rolls back and leaves the
  previous pointers (and their timestamps) in place.
* ``api.py`` only reads published snapshots. It writes only user-owned league
  imports (``leagues``, ``league_teams``, ``league_lineups``, ``league_matchups``,
  ``league_weeks``, ``oauth_*``), never
  snapshots or actuals.
* ``actuals`` are written by the refresh/backfill process and never modify a
  snapshot; each content change is a new revision (stat corrections).
* A game whose kickoff has passed is frozen: its pointer is never moved again,
  so it keeps its final valid pregame snapshot.
"""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import zlib
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Any, Iterable, Iterator

from .config import DATA_DIR
from .markets.normalize import Contract
from .markets.quotes import Quote

# FANTASY_DB selects the database for both the refresh process and the API.
DEFAULT_DB = Path(os.environ.get("FANTASY_DB") or DATA_DIR / "fantasy.db")

MIGRATIONS: list[str] = [
    # 1: initial schema
    """
    CREATE TABLE refresh_runs (
        run_id INTEGER PRIMARY KEY AUTOINCREMENT,
        started_at TEXT NOT NULL, finished_at TEXT, status TEXT NOT NULL, mode TEXT NOT NULL,
        season INTEGER, week INTEGER, message TEXT, stats TEXT
    );
    CREATE TABLE games (
        game_id TEXT PRIMARY KEY, season INTEGER NOT NULL, week INTEGER NOT NULL, game_type TEXT,
        kickoff_utc TEXT NOT NULL, away_team TEXT NOT NULL, home_team TEXT NOT NULL,
        away_score INTEGER, home_score INTEGER, stadium TEXT, updated_at TEXT
    );
    CREATE INDEX games_week ON games(season, week);
    CREATE TABLE markets (
        ticker TEXT PRIMARY KEY, event_ticker TEXT NOT NULL, series TEXT NOT NULL, raw TEXT NOT NULL,
        first_seen TEXT NOT NULL, last_seen TEXT NOT NULL
    );
    CREATE TABLE contracts (
        ticker TEXT PRIMARY KEY, game_id TEXT, game_key TEXT, series TEXT, stat TEXT, subject_type TEXT,
        subject_key TEXT, subject_name TEXT, player_id TEXT, position TEXT, team_id TEXT, period TEXT,
        operator TEXT, threshold REAL, settlement TEXT, usage TEXT, contract_type TEXT,
        excluded_reason TEXT, body TEXT NOT NULL, updated_at TEXT NOT NULL
    );
    CREATE INDEX contracts_game ON contracts(game_id);
    CREATE TABLE quote_observations (
        id INTEGER PRIMARY KEY AUTOINCREMENT, run_id INTEGER, ticker TEXT NOT NULL, observed_at TEXT NOT NULL,
        source TEXT NOT NULL, source_ts TEXT, yes_bid TEXT, yes_ask TEXT, no_bid TEXT,
        yes_bid_size TEXT, no_bid_size TEXT,
        UNIQUE(ticker, observed_at, source)
    );
    CREATE INDEX quotes_ticker ON quote_observations(ticker, observed_at);
    CREATE TABLE player_aliases (
        kalshi_uuid TEXT PRIMARY KEY, kalshi_name TEXT, player_id TEXT, method TEXT, note TEXT, updated_at TEXT
    );
    CREATE TABLE inputs (
        sha TEXT PRIMARY KEY, kind TEXT NOT NULL, created_at TEXT NOT NULL, body BLOB NOT NULL
    );
    CREATE TABLE snapshots (
        snapshot_id INTEGER PRIMARY KEY AUTOINCREMENT, run_id INTEGER NOT NULL, game_id TEXT NOT NULL,
        created_at TEXT NOT NULL, snapshot_time TEXT NOT NULL, quote_time TEXT, source TEXT NOT NULL,
        model_version TEXT, estimation_version TEXT, priors_sha TEXT, payload_sha TEXT NOT NULL,
        payload BLOB NOT NULL
    );
    CREATE INDEX snapshots_game ON snapshots(game_id, snapshot_id);
    CREATE TABLE published (
        game_id TEXT PRIMARY KEY, snapshot_id INTEGER NOT NULL, published_at TEXT NOT NULL,
        frozen INTEGER NOT NULL DEFAULT 0, frozen_at TEXT
    );
    CREATE TABLE source_status (
        source TEXT PRIMARY KEY, ok INTEGER NOT NULL, checked_at TEXT NOT NULL, message TEXT
    );
    CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT);
    """,
    # 2: actual results (separate from frozen forecasts) and imported leagues
    """
    CREATE TABLE actuals (
        game_id TEXT NOT NULL, subject_id TEXT NOT NULL, season INTEGER NOT NULL, week INTEGER NOT NULL,
        team TEXT, opponent TEXT, position TEXT, kind TEXT NOT NULL, name TEXT, stats TEXT NOT NULL,
        source TEXT NOT NULL, content_sha TEXT NOT NULL, revision INTEGER NOT NULL, first_seen TEXT NOT NULL,
        updated_at TEXT NOT NULL, PRIMARY KEY (game_id, subject_id)
    );
    CREATE INDEX actuals_week ON actuals(season, week);
    CREATE TABLE actual_revisions (
        id INTEGER PRIMARY KEY AUTOINCREMENT, game_id TEXT NOT NULL, subject_id TEXT NOT NULL,
        revision INTEGER NOT NULL, content_sha TEXT NOT NULL, stats TEXT NOT NULL, source TEXT NOT NULL,
        recorded_at TEXT NOT NULL, UNIQUE(game_id, subject_id, revision)
    );
    CREATE TABLE leagues (
        league_key TEXT NOT NULL, owner TEXT NOT NULL, provider TEXT NOT NULL, league_id TEXT NOT NULL,
        season INTEGER NOT NULL, name TEXT, connection TEXT NOT NULL, settings TEXT NOT NULL,
        user_team_id TEXT, imported_at TEXT NOT NULL, last_sync_at TEXT, last_sync_ok INTEGER,
        sync_message TEXT, current_week INTEGER, PRIMARY KEY (owner, league_key)
    );
    CREATE TABLE league_teams (
        owner TEXT NOT NULL, league_key TEXT NOT NULL, team_id TEXT NOT NULL, name TEXT, owner_name TEXT,
        user_ids TEXT, PRIMARY KEY (owner, league_key, team_id)
    );
    CREATE TABLE league_lineups (
        owner TEXT NOT NULL, league_key TEXT NOT NULL, week INTEGER NOT NULL, team_id TEXT NOT NULL,
        matchup_id TEXT, starters TEXT NOT NULL, bench TEXT NOT NULL, official_points REAL,
        locked INTEGER NOT NULL DEFAULT 0, content_sha TEXT NOT NULL, revision INTEGER NOT NULL,
        updated_at TEXT NOT NULL, PRIMARY KEY (owner, league_key, week, team_id)
    );
    CREATE TABLE oauth_tokens (
        owner TEXT NOT NULL, provider TEXT NOT NULL, token TEXT NOT NULL, updated_at TEXT NOT NULL,
        PRIMARY KEY (owner, provider)
    );
    CREATE TABLE oauth_states (state TEXT PRIMARY KEY, owner TEXT NOT NULL, created_at TEXT NOT NULL);
    """,
    # 3: the host's fantasy schedule, independent of lineups and projections.
    """
    CREATE TABLE league_matchups (
        owner TEXT NOT NULL, league_key TEXT NOT NULL, week INTEGER NOT NULL, matchup_key TEXT NOT NULL,
        ord INTEGER NOT NULL, kind TEXT NOT NULL, label TEXT, weeks TEXT NOT NULL, teams TEXT NOT NULL,
        placeholders TEXT NOT NULL, content_sha TEXT NOT NULL, revision INTEGER NOT NULL,
        first_seen TEXT NOT NULL, updated_at TEXT NOT NULL,
        PRIMARY KEY (owner, league_key, week, matchup_key)
    );
    CREATE TABLE league_weeks (
        owner TEXT NOT NULL, league_key TEXT NOT NULL, week INTEGER NOT NULL,
        status TEXT, fetched_at TEXT, error TEXT, error_at TEXT,
        PRIMARY KEY (owner, league_key, week)
    );
    """,
    # 4: cross-venue conflicts at one threshold: the recheck and the depth tiebreaker's decision.
    """
    CREATE TABLE quote_conflicts (
        id INTEGER PRIMARY KEY AUTOINCREMENT, run_id INTEGER NOT NULL, game_id TEXT NOT NULL,
        stat TEXT NOT NULL, subject TEXT NOT NULL, threshold REAL NOT NULL,
        kalshi_tickers TEXT NOT NULL, other_ticker TEXT NOT NULL, other_venue TEXT NOT NULL,
        detected_at TEXT NOT NULL, rechecked_at TEXT, cleared INTEGER NOT NULL,
        side TEXT, winner TEXT, basis TEXT, kalshi_depth REAL, other_depth REAL, reason TEXT, body TEXT NOT NULL
    );
    CREATE INDEX quote_conflicts_run ON quote_conflicts(run_id, game_id);
    """,
    # 5: live NFL game clock (period, time left, status), one row per game, shared by every viewer.
    """
    CREATE TABLE live_games (
        game_id TEXT PRIMARY KEY, state TEXT NOT NULL, status TEXT NOT NULL, period INTEGER, clock_seconds REAL,
        display TEXT, home_score INTEGER, away_score INTEGER, source TEXT NOT NULL, fetched_at TEXT NOT NULL
    );
    """,
]


def connect(path: Path | str = DEFAULT_DB) -> sqlite3.Connection:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, timeout=30, isolation_level=None, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    migrate(conn)
    return conn


def migrate(conn: sqlite3.Connection) -> None:
    conn.execute("CREATE TABLE IF NOT EXISTS schema_version (version INTEGER NOT NULL)")
    row = conn.execute("SELECT version FROM schema_version").fetchone()
    current = row["version"] if row else 0
    for i, sql in enumerate(MIGRATIONS[current:], start=current + 1):
        conn.execute("BEGIN IMMEDIATE")
        try:
            for stmt in [s for s in sql.split(";") if s.strip()]:
                conn.execute(stmt)
            if current == 0 and i == 1:
                conn.execute("INSERT INTO schema_version(version) VALUES (?)", (i,))
            else:
                conn.execute("UPDATE schema_version SET version = ?", (i,))
            conn.execute("COMMIT")
        except Exception:
            conn.execute("ROLLBACK")
            raise


@contextmanager
def transaction(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield conn
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    else:
        conn.execute("COMMIT")


def pack(obj: Any) -> bytes:
    return zlib.compress(json.dumps(obj, separators=(",", ":"), default=str).encode(), 6)


def unpack(blob: bytes) -> Any:
    return json.loads(zlib.decompress(blob))


def sha(obj: Any) -> str:
    return hashlib.sha256(json.dumps(obj, sort_keys=True, default=str).encode()).hexdigest()[:20]


# -- runs -------------------------------------------------------------------------------

def start_run(conn: sqlite3.Connection, mode: str, now: datetime, season: int | None, week: int | None) -> int:
    cur = conn.execute("INSERT INTO refresh_runs(started_at, status, mode, season, week) VALUES (?,?,?,?,?)",
                       (now.isoformat(), "running", mode, season, week))
    return int(cur.lastrowid)  # type: ignore[arg-type]


def finish_run(conn: sqlite3.Connection, run_id: int, status: str, now: datetime, message: str = "",
               stats: dict[str, Any] | None = None) -> None:
    conn.execute("UPDATE refresh_runs SET finished_at=?, status=?, message=?, stats=? WHERE run_id=?",
                 (now.isoformat(), status, message, json.dumps(stats or {}), run_id))


def set_source_status(conn: sqlite3.Connection, source: str, ok: bool, now: datetime, message: str = "") -> None:
    conn.execute("INSERT INTO source_status(source, ok, checked_at, message) VALUES (?,?,?,?) "
                 "ON CONFLICT(source) DO UPDATE SET ok=excluded.ok, checked_at=excluded.checked_at, "
                 "message=excluded.message", (source, int(ok), now.isoformat(), message))


def set_meta(conn: sqlite3.Connection, key: str, value: str) -> None:
    conn.execute("INSERT INTO meta(key, value) VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                 (key, value))


def get_meta(conn: sqlite3.Connection, key: str) -> str | None:
    row = conn.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
    return row["value"] if row else None


# -- reference data -----------------------------------------------------------------------

def upsert_games(conn: sqlite3.Connection, games: Iterable[dict[str, Any]], now: datetime) -> None:
    conn.executemany(
        "INSERT INTO games(game_id, season, week, game_type, kickoff_utc, away_team, home_team, away_score, "
        "home_score, stadium, updated_at) VALUES (:game_id,:season,:week,:game_type,:kickoff_utc,:away_team,"
        ":home_team,:away_score,:home_score,:stadium,:now) ON CONFLICT(game_id) DO UPDATE SET "
        "week=excluded.week, game_type=excluded.game_type, kickoff_utc=excluded.kickoff_utc, "
        "away_team=excluded.away_team, home_team=excluded.home_team, away_score=excluded.away_score, "
        "home_score=excluded.home_score, stadium=excluded.stadium, updated_at=excluded.updated_at",
        [{**g, "now": now.isoformat()} for g in games])


def games_for(conn: sqlite3.Connection, season: int, week: int | None = None) -> list[dict[str, Any]]:
    if week is None:
        rows = conn.execute("SELECT * FROM games WHERE season=? ORDER BY kickoff_utc", (season,))
    else:
        rows = conn.execute("SELECT * FROM games WHERE season=? AND week=? ORDER BY kickoff_utc, game_id",
                            (season, week))
    return [dict(r) for r in rows]


def upsert_markets(conn: sqlite3.Connection, items: Iterable[tuple[str, dict[str, Any]]], now: datetime) -> None:
    conn.executemany(
        "INSERT INTO markets(ticker, event_ticker, series, raw, first_seen, last_seen) VALUES (?,?,?,?,?,?) "
        "ON CONFLICT(ticker) DO UPDATE SET raw=excluded.raw, last_seen=excluded.last_seen",
        [(m["ticker"], ev, ev.split("-")[0], json.dumps(m), now.isoformat(), now.isoformat()) for ev, m in items])


def upsert_contracts(conn: sqlite3.Connection, contracts: Iterable[tuple[Contract, str | None]], now: datetime) -> None:
    conn.executemany(
        "INSERT INTO contracts(ticker, game_id, game_key, series, stat, subject_type, subject_key, subject_name, "
        "player_id, position, team_id, period, operator, threshold, settlement, usage, contract_type, "
        "excluded_reason, body, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?) "
        "ON CONFLICT(ticker) DO UPDATE SET game_id=excluded.game_id, player_id=excluded.player_id, "
        "position=excluded.position, team_id=excluded.team_id, usage=excluded.usage, "
        "excluded_reason=excluded.excluded_reason, body=excluded.body, updated_at=excluded.updated_at",
        [(c.ticker, gid, c.game_key, c.series, c.stat, c.subject_type, c.subject_key, c.subject_name, c.player_id,
          c.position, c.team_id, c.period, c.operator, c.threshold, c.settlement, c.usage, c.contract_type,
          c.excluded_reason, json.dumps(c.to_dict()), now.isoformat()) for c, gid in contracts])


def load_contracts(conn: sqlite3.Connection, game_ids: list[str]) -> list[Contract]:
    if not game_ids:
        return []
    q = f"SELECT body FROM contracts WHERE game_id IN ({','.join('?' * len(game_ids))})"
    return [Contract(**json.loads(r["body"])) for r in conn.execute(q, game_ids)]


def unmapped_contracts(conn: sqlite3.Connection, game_ids: list[str] | None = None) -> list[dict[str, Any]]:
    sql = ("SELECT ticker, game_id, series, stat, subject_type, subject_name, team_id, usage, excluded_reason "
           "FROM contracts WHERE (excluded_reason IS NOT NULL OR game_id IS NULL OR "
           "(subject_type='player' AND player_id IS NULL))")
    args: list[Any] = []
    if game_ids:
        sql += f" AND (game_id IN ({','.join('?' * len(game_ids))}) OR game_id IS NULL)"
        args = list(game_ids)
    return [dict(r) for r in conn.execute(sql + " ORDER BY series, ticker", args)]


def upsert_aliases(conn: sqlite3.Connection, rows: Iterable[tuple[str, str, str | None, str, str]], now: datetime) -> None:
    conn.executemany(
        "INSERT INTO player_aliases(kalshi_uuid, kalshi_name, player_id, method, note, updated_at) VALUES "
        "(?,?,?,?,?,?) ON CONFLICT(kalshi_uuid) DO UPDATE SET kalshi_name=excluded.kalshi_name, "
        "player_id=excluded.player_id, method=excluded.method, note=excluded.note, updated_at=excluded.updated_at",
        [(*r, now.isoformat()) for r in rows])


# -- quotes ----------------------------------------------------------------------------------

def insert_quotes(conn: sqlite3.Connection, run_id: int, quotes: Iterable[Quote]) -> int:
    rows = [(run_id, q.ticker, q.observed_at.isoformat(), q.source,
             q.source_ts.isoformat() if q.source_ts else None, *[q.to_row()[k] for k in
             ("yes_bid", "yes_ask", "no_bid", "yes_bid_size", "no_bid_size")]) for q in quotes]
    before = conn.total_changes
    conn.executemany(
        "INSERT OR IGNORE INTO quote_observations(run_id, ticker, observed_at, source, source_ts, yes_bid, yes_ask, "
        "no_bid, yes_bid_size, no_bid_size) VALUES (?,?,?,?,?,?,?,?,?,?)", rows)
    return conn.total_changes - before


def load_quotes(conn: sqlite3.Connection, tickers: list[str], before: datetime) -> list[Quote]:
    out: list[Quote] = []
    for i in range(0, len(tickers), 500):
        chunk = tickers[i: i + 500]
        q = (f"SELECT * FROM quote_observations WHERE ticker IN ({','.join('?' * len(chunk))}) AND observed_at <= ? "
             "ORDER BY observed_at")
        out += [Quote.from_row(dict(r)) for r in conn.execute(q, [*chunk, before.isoformat()])]
    return out


def insert_conflicts(conn: sqlite3.Connection, run_id: int, rows: Iterable[dict[str, Any]]) -> None:
    conn.executemany(
        "INSERT INTO quote_conflicts(run_id, game_id, stat, subject, threshold, kalshi_tickers, other_ticker, "
        "other_venue, detected_at, rechecked_at, cleared, side, winner, basis, kalshi_depth, other_depth, reason, body) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        [(run_id, r["game_id"], r["stat"], r["subject"], r["threshold"], r["kalshi_tickers"], r["other_ticker"],
          r["other_venue"], r["detected_at"], r.get("rechecked_at"), int(bool(r.get("cleared"))), r.get("side"),
          r.get("winner"), r.get("basis"), r.get("kalshi_depth"), r.get("other_depth"), r.get("reason"),
          json.dumps(r, default=str)) for r in rows])


# -- snapshots ------------------------------------------------------------------------------

def load_input(conn: sqlite3.Connection, key: str) -> Any:
    row = conn.execute("SELECT body FROM inputs WHERE sha=?", (key,)).fetchone()
    return unpack(row["body"]) if row else None


def save_input(conn: sqlite3.Connection, kind: str, body: Any, now: datetime) -> str:
    key = sha(body)
    conn.execute("INSERT OR IGNORE INTO inputs(sha, kind, created_at, body) VALUES (?,?,?,?)",
                 (key, kind, now.isoformat(), pack(body)))
    return key


def published_map(conn: sqlite3.Connection) -> dict[str, dict[str, Any]]:
    return {r["game_id"]: dict(r) for r in conn.execute(
        "SELECT p.*, s.payload_sha FROM published p JOIN snapshots s USING(snapshot_id)")}


def publish(conn: sqlite3.Connection, run_id: int, payloads: dict[str, dict[str, Any]], frozen: set[str],
            priors_sha: str | None, now: datetime) -> dict[str, int]:
    """Atomically insert new snapshots and move pointers for non-frozen games."""
    stats = {"published": 0, "unchanged": 0, "skipped_frozen": 0}
    current = published_map(conn)
    with transaction(conn):
        for game_id, payload in payloads.items():
            if game_id in frozen or current.get(game_id, {}).get("frozen"):
                stats["skipped_frozen"] += 1
                continue
            body_sha = sha({k: v for k, v in payload.items() if k not in ("snapshot_time",)})
            if current.get(game_id, {}).get("payload_sha") == body_sha:
                conn.execute("UPDATE published SET published_at=? WHERE game_id=?", (now.isoformat(), game_id))
                stats["unchanged"] += 1
                continue
            cur = conn.execute(
                "INSERT INTO snapshots(run_id, game_id, created_at, snapshot_time, quote_time, source, model_version, "
                "estimation_version, priors_sha, payload_sha, payload) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                (run_id, game_id, now.isoformat(), payload["snapshot_time"], payload.get("quote_time"),
                 payload["source"], payload["model_version"], payload["estimation_version"], priors_sha, body_sha,
                 pack(payload)))
            conn.execute(
                "INSERT INTO published(game_id, snapshot_id, published_at, frozen) VALUES (?,?,?,0) "
                "ON CONFLICT(game_id) DO UPDATE SET snapshot_id=excluded.snapshot_id, "
                "published_at=excluded.published_at", (game_id, cur.lastrowid, now.isoformat()))
            stats["published"] += 1
        set_meta(conn, "last_publish", now.isoformat())
        set_meta(conn, "last_publish_run", str(run_id))
    return stats


def freeze_started_games(conn: sqlite3.Connection, now: datetime) -> list[str]:
    rows = conn.execute(
        "SELECT p.game_id FROM published p JOIN games g USING(game_id) WHERE p.frozen=0 AND g.kickoff_utc <= ?",
        (now.isoformat(),)).fetchall()
    ids = [r["game_id"] for r in rows]
    if ids:
        with transaction(conn):
            conn.executemany("UPDATE published SET frozen=1, frozen_at=? WHERE game_id=?",
                             [(now.isoformat(), g) for g in ids])
    return ids


def published_snapshots(conn: sqlite3.Connection, game_ids: list[str]) -> dict[str, dict[str, Any]]:
    if not game_ids:
        return {}
    q = (f"SELECT p.game_id, p.snapshot_id, p.published_at, p.frozen, p.frozen_at, s.snapshot_time, s.quote_time, "
         f"s.source FROM published p JOIN snapshots s USING(snapshot_id) "
         f"WHERE p.game_id IN ({','.join('?' * len(game_ids))})")
    return {r["game_id"]: dict(r) for r in conn.execute(q, game_ids)}


def snapshot_payload(conn: sqlite3.Connection, snapshot_id: int) -> dict[str, Any] | None:
    row = conn.execute("SELECT payload FROM snapshots WHERE snapshot_id=?", (snapshot_id,)).fetchone()
    return unpack(row["payload"]) if row else None


def last_runs(conn: sqlite3.Connection, n: int = 5) -> list[dict[str, Any]]:
    return [dict(r) for r in conn.execute("SELECT * FROM refresh_runs ORDER BY run_id DESC LIMIT ?", (n,))]


# -- actual results -----------------------------------------------------------------------

def upsert_actuals(conn: sqlite3.Connection, lines: Iterable[Any], now: datetime) -> dict[str, int]:
    """Insert or revise actual stat lines. Re-applying identical content is a no-op."""
    stats = {"new": 0, "revised": 0, "unchanged": 0}
    with transaction(conn):
        for ln in lines:
            body = {"stats": ln.stats, "extra": ln.extra}
            content = sha(body)
            row = conn.execute("SELECT content_sha, revision FROM actuals WHERE game_id=? AND subject_id=?",
                               (ln.game_id, ln.subject_id)).fetchone()
            if row and row["content_sha"] == content:
                stats["unchanged"] += 1
                continue
            rev = (row["revision"] + 1) if row else 1
            conn.execute(
                "INSERT INTO actuals(game_id, subject_id, season, week, team, opponent, position, kind, name, stats, "
                "source, content_sha, revision, first_seen, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?) "
                "ON CONFLICT(game_id, subject_id) DO UPDATE SET stats=excluded.stats, source=excluded.source, "
                "content_sha=excluded.content_sha, revision=excluded.revision, updated_at=excluded.updated_at, "
                "name=excluded.name, team=excluded.team, opponent=excluded.opponent, position=excluded.position",
                (ln.game_id, ln.subject_id, ln.season, ln.week, ln.team, ln.opponent, ln.position, ln.kind, ln.name,
                 json.dumps(body), ln.source, content, rev, now.isoformat(), now.isoformat()))
            conn.execute("INSERT OR IGNORE INTO actual_revisions(game_id, subject_id, revision, content_sha, stats, "
                         "source, recorded_at) VALUES (?,?,?,?,?,?,?)",
                         (ln.game_id, ln.subject_id, rev, content, json.dumps(body), ln.source, now.isoformat()))
            stats["revised" if row else "new"] += 1
    return stats


def actuals_for(conn: sqlite3.Connection, game_ids: list[str]) -> dict[tuple[str, str], dict[str, Any]]:
    if not game_ids:
        return {}
    q = f"SELECT * FROM actuals WHERE game_id IN ({','.join('?' * len(game_ids))})"
    out = {}
    for r in conn.execute(q, game_ids):
        d = dict(r)
        body = json.loads(d.pop("stats"))
        d["stats"], d["extra"] = body["stats"], body.get("extra") or {}
        out[(d["game_id"], d["subject_id"])] = d
    return out


def actual_weeks(conn: sqlite3.Connection, season: int) -> list[int]:
    return [r["week"] for r in conn.execute("SELECT DISTINCT week FROM actuals WHERE season=? ORDER BY week",
                                            (season,))]
