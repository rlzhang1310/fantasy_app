"""Persist imported leagues per browser session (``owner``).

Lineups are stored per (league, week, team). Once every NFL game of a week is
final the week is *locked*: later imports may update points (stat corrections,
commissioner adjustments) but never the set of starters, so a later trade or
roster move cannot rewrite that week. Every content change bumps ``revision``;
re-applying identical data is a no-op.

The host's schedule lives in ``league_matchups`` (one row per week and stable
matchup key; a multi-week matchup has a row under each of its weeks with the same
key) and ``league_weeks`` (when each week was last fetched, whether the host had
published pairings, and the last error). Rows are upserted by key, so repeated or
overlapping refreshes update the same matchup instead of adding one. A failed
fetch records the error and keeps the last good schedule; a locked week keeps its
pairings.
"""

from __future__ import annotations

import json
import sqlite3
from dataclasses import asdict
from datetime import datetime
from typing import Any

from .. import storage
from ..results.actuals import game_state
from .identity import PlayerMapper
from .model import ImportedLeague, Pairing, Starter
from .scoring import LeagueScoring, TranslatedRules, to_preset


def _map(starters: list[Starter], mapper: PlayerMapper) -> list[dict[str, Any]]:
    out = []
    for s in starters:
        if s.provider_player_id is not None and not s.subject_id:
            s.subject_id, s.mapping = mapper.map(s.name, s.position, s.nfl_team)
        out.append(asdict(s))
    return out


def week_locked(conn: sqlite3.Connection, season: int, week: int, now: datetime) -> bool:
    games = storage.games_for(conn, season, week)
    return bool(games) and all(game_state(g, now) == "final" for g in games)


def save_league(conn: sqlite3.Connection, owner: str, lg: ImportedLeague, mapper: PlayerMapper, now: datetime,
                user_team_id: str | None = None) -> dict[str, Any]:
    stats = {"weeks": 0, "lineups_new": 0, "lineups_revised": 0, "lineups_unchanged": 0, "locked_kept": 0}
    with storage.transaction(conn):
        prev = conn.execute("SELECT user_team_id FROM leagues WHERE owner=? AND league_key=?",
                            (owner, lg.key)).fetchone()
        team = user_team_id or lg.user_team_id or (prev["user_team_id"] if prev else None)
        conn.execute(
            "INSERT INTO leagues(league_key, owner, provider, league_id, season, name, connection, settings, "
            "user_team_id, imported_at, last_sync_at, last_sync_ok, sync_message, current_week) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,1,'ok',?) ON CONFLICT(owner, league_key) DO UPDATE SET "
            "name=excluded.name, connection=excluded.connection, settings=excluded.settings, "
            "user_team_id=excluded.user_team_id, last_sync_at=excluded.last_sync_at, last_sync_ok=1, "
            "sync_message='ok', current_week=excluded.current_week",
            (lg.key, owner, lg.provider, lg.league_id, lg.season, lg.name, lg.connection, lg.settings_json(), team,
             now.isoformat(), now.isoformat(), lg.current_week))
        for t in lg.teams:
            conn.execute(
                "INSERT INTO league_teams(owner, league_key, team_id, name, owner_name, user_ids) VALUES (?,?,?,?,?,?) "
                "ON CONFLICT(owner, league_key, team_id) DO UPDATE SET name=excluded.name, "
                "owner_name=excluded.owner_name, user_ids=excluded.user_ids",
                (owner, lg.key, t.team_id, t.name, t.owner_name, json.dumps(t.user_ids)))
        for wk, rows in lg.weeks.items():
            stats["weeks"] += 1
            locked = week_locked(conn, lg.season, wk, now)
            for tw in rows:
                starters, bench = _map(tw.starters, mapper), _map(tw.bench, mapper)
                old = conn.execute("SELECT * FROM league_lineups WHERE owner=? AND league_key=? AND week=? AND "
                                   "team_id=?", (owner, lg.key, wk, tw.team_id)).fetchone()
                if old is not None and old["locked"]:
                    # Keep the week's starters; refresh only their points (stat corrections).
                    pts = {s["provider_player_id"]: s["points"] for s in starters + bench}
                    kept, kept_bench = json.loads(old["starters"]), json.loads(old["bench"])
                    for s in kept + kept_bench:  # corrections may lower a score: overwrite, never max()
                        if s["provider_player_id"] in pts and pts[s["provider_player_id"]] is not None:
                            s["points"] = pts[s["provider_player_id"]]
                    starters, bench = kept, kept_bench
                    stats["locked_kept"] += 1
                body = {"starters": starters, "bench": bench, "official": tw.official_points,
                        "matchup": tw.matchup_id}
                content = storage.sha(body)
                if old is not None and old["content_sha"] == content:
                    if locked and not old["locked"]:
                        conn.execute("UPDATE league_lineups SET locked=1 WHERE owner=? AND league_key=? AND week=? "
                                     "AND team_id=?", (owner, lg.key, wk, tw.team_id))
                    stats["lineups_unchanged"] += 1
                    continue
                rev = (old["revision"] + 1) if old else 1
                conn.execute(
                    "INSERT INTO league_lineups(owner, league_key, week, team_id, matchup_id, starters, bench, "
                    "official_points, locked, content_sha, revision, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?) "
                    "ON CONFLICT(owner, league_key, week, team_id) DO UPDATE SET matchup_id=excluded.matchup_id, "
                    "starters=excluded.starters, bench=excluded.bench, official_points=excluded.official_points, "
                    "locked=excluded.locked, content_sha=excluded.content_sha, revision=excluded.revision, "
                    "updated_at=excluded.updated_at",
                    (owner, lg.key, wk, tw.team_id, tw.matchup_id, json.dumps(starters), json.dumps(bench),
                     tw.official_points, int(locked or bool(old and old["locked"])), content, rev, now.isoformat()))
                stats["lineups_revised" if old else "lineups_new"] += 1
        for wk, pairs in sorted(lg.schedule.items()):
            res = _save_week_schedule(conn, owner, lg.key, wk, pairs, now, week_locked(conn, lg.season, wk, now))
            for k, v in res.items():
                stats[f"schedule_{k}"] = stats.get(f"schedule_{k}", 0) + v
    return stats


def _save_week_schedule(conn: sqlite3.Connection, owner: str, key: str, week: int, pairs: list[Pairing],
                        now: datetime, locked: bool) -> dict[str, int]:
    """Upsert one week's pairings (inside the caller's transaction)."""
    res = {"new": 0, "revised": 0, "unchanged": 0, "removed": 0, "kept": 0}
    old = {r["matchup_key"]: dict(r) for r in conn.execute(
        "SELECT * FROM league_matchups WHERE owner=? AND league_key=? AND week=?", (owner, key, week))}
    note = None
    if old and (locked or not pairs):
        # A finished week keeps its pairings; an empty answer after a published one is treated as
        # transient (hosts don't unpublish a schedule), so the last good schedule stays.
        res["kept"] = len(old)
        if not pairs and not locked:
            note = "the host returned no pairings; showing the last published schedule"
    else:
        for p in pairs:
            body = {"weeks": p.weeks, "teams": p.teams, "placeholders": p.placeholders, "kind": p.kind,
                    "label": p.label, "order": p.order}
            content = storage.sha(body)
            prev = old.pop(p.key, None)
            if prev is not None and prev["content_sha"] == content:
                res["unchanged"] += 1
                continue
            conn.execute(
                "INSERT INTO league_matchups(owner, league_key, week, matchup_key, ord, kind, label, weeks, teams, "
                "placeholders, content_sha, revision, first_seen, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?) "
                "ON CONFLICT(owner, league_key, week, matchup_key) DO UPDATE SET ord=excluded.ord, kind=excluded.kind, "
                "label=excluded.label, weeks=excluded.weeks, teams=excluded.teams, placeholders=excluded.placeholders, "
                "content_sha=excluded.content_sha, revision=excluded.revision, updated_at=excluded.updated_at",
                (owner, key, week, p.key, p.order, p.kind, p.label, json.dumps(p.weeks), json.dumps(p.teams),
                 json.dumps(p.placeholders), content, (prev["revision"] + 1) if prev else 1,
                 prev["first_seen"] if prev else now.isoformat(), now.isoformat()))
            res["revised" if prev else "new"] += 1
        for gone in old:  # commissioner edits: a pairing the host no longer lists
            conn.execute("DELETE FROM league_matchups WHERE owner=? AND league_key=? AND week=? AND matchup_key=?",
                         (owner, key, week, gone))
            res["removed"] += 1
    published = bool(pairs) or bool(res["kept"])
    conn.execute(
        "INSERT INTO league_weeks(owner, league_key, week, status, fetched_at, error, error_at) VALUES (?,?,?,?,?,?,?) "
        "ON CONFLICT(owner, league_key, week) DO UPDATE SET status=excluded.status, fetched_at=excluded.fetched_at, "
        "error=excluded.error, error_at=excluded.error_at",
        (owner, key, week, "published" if published else "not_published", now.isoformat(), note,
         now.isoformat() if note else None))
    return res


def mark_week_error(conn: sqlite3.Connection, owner: str, key: str, weeks: list[int], message: str,
                    now: datetime) -> None:
    """A failed fetch: remember the error, keep the schedule and its last successful fetch time."""
    for w in weeks:
        conn.execute(
            "INSERT INTO league_weeks(owner, league_key, week, error, error_at) VALUES (?,?,?,?,?) "
            "ON CONFLICT(owner, league_key, week) DO UPDATE SET error=excluded.error, error_at=excluded.error_at",
            (owner, key, w, message, now.isoformat()))


def week_states(conn: sqlite3.Connection, owner: str, key: str) -> dict[int, dict[str, Any]]:
    return {r["week"]: dict(r) for r in conn.execute(
        "SELECT * FROM league_weeks WHERE owner=? AND league_key=?", (owner, key))}


def schedule(conn: sqlite3.Connection, owner: str, key: str, week: int) -> list[Pairing]:
    rows = conn.execute("SELECT * FROM league_matchups WHERE owner=? AND league_key=? AND week=? "
                        "ORDER BY ord, matchup_key", (owner, key, week))
    return [Pairing(r["matchup_key"], json.loads(r["weeks"]), json.loads(r["teams"]), json.loads(r["placeholders"]),
                    r["kind"], r["label"], r["ord"]) for r in rows]


def pairings_from_lineups(lus: dict[str, dict[str, Any]], week: int) -> list[Pairing]:
    """Pairings implied by stored lineups' matchup IDs (leagues imported before schedules were stored)."""
    groups: dict[str, list[str]] = {}
    for tid, lu in sorted(lus.items()):
        if lu.get("matchup_id") is not None:
            groups.setdefault(str(lu["matchup_id"]), []).append(tid)
    out = []
    for i, (mid, tids) in enumerate(sorted(groups.items(), key=lambda kv: (len(kv[0]), kv[0]))):
        out.append(Pairing(f"m{mid}", [week], (tids + [None, None])[:2], order=i))
    return out


def mark_sync(conn: sqlite3.Connection, owner: str, key: str, ok: bool, message: str, now: datetime) -> None:
    conn.execute("UPDATE leagues SET last_sync_ok=?, sync_message=?" + (", last_sync_at=?" if ok else "") +
                 " WHERE owner=? AND league_key=?",
                 (int(ok), message, now.isoformat(), owner, key) if ok else (int(ok), message, owner, key))


def list_leagues(conn: sqlite3.Connection, owner: str) -> list[dict[str, Any]]:
    rows = conn.execute("SELECT league_key, provider, league_id, season, name, connection, user_team_id, imported_at, "
                        "last_sync_at, last_sync_ok, sync_message, current_week FROM leagues WHERE owner=? "
                        "ORDER BY imported_at DESC", (owner,))
    return [dict(r) for r in rows]


def get_league(conn: sqlite3.Connection, owner: str, key: str) -> dict[str, Any] | None:
    row = conn.execute("SELECT * FROM leagues WHERE owner=? AND league_key=?", (owner, key)).fetchone()
    if row is None:
        return None
    d = dict(row)
    d["settings"] = json.loads(d["settings"])
    d["tiebreak"] = d["settings"]["scoring"].get("tiebreak")
    return d


def rules_for(league: dict[str, Any]) -> TranslatedRules:
    sc = league["settings"]["scoring"]
    raw = league["settings"].get("raw_scoring") or {}
    if league["provider"] == "espn" and raw.get("scoringItems"):
        # Re-read ESPN's own rules on every calculation, so parser fixes reach already-imported leagues.
        from .providers.espn import scoring_from_espn
        ls = scoring_from_espn({"scoringSettings": raw})
        return to_preset(ls, "espn", league.get("name") or "League scoring", f"league-{league['league_key']}")
    ls = LeagueScoring(sc["canonical"], sc.get("pa_brackets"), sc.get("ya_brackets"), sc.get("unknown") or {},
                       int(sc.get("precision", 2)), sc.get("tiebreak"))
    return to_preset(ls, league["provider"], league.get("name") or "League scoring", f"league-{league['league_key']}")


def teams(conn: sqlite3.Connection, owner: str, key: str) -> dict[str, dict[str, Any]]:
    return {r["team_id"]: {**dict(r), "user_ids": json.loads(r["user_ids"] or "[]")} for r in conn.execute(
        "SELECT team_id, name, owner_name, user_ids FROM league_teams WHERE owner=? AND league_key=?", (owner, key))}


def lineups(conn: sqlite3.Connection, owner: str, key: str, week: int) -> dict[str, dict[str, Any]]:
    out = {}
    for r in conn.execute("SELECT * FROM league_lineups WHERE owner=? AND league_key=? AND week=?", (owner, key, week)):
        d = dict(r)
        d["starters"], d["bench"] = json.loads(d["starters"]), json.loads(d["bench"])
        out[d["team_id"]] = d
    return out


def weeks(conn: sqlite3.Connection, owner: str, key: str) -> list[int]:
    return [r["week"] for r in conn.execute("SELECT DISTINCT week FROM league_lineups WHERE owner=? AND league_key=? "
                                            "ORDER BY week", (owner, key))]


def set_team(conn: sqlite3.Connection, owner: str, key: str, team_id: str) -> None:
    conn.execute("UPDATE leagues SET user_team_id=? WHERE owner=? AND league_key=?", (team_id, owner, key))


def delete(conn: sqlite3.Connection, owner: str, key: str) -> None:
    with storage.transaction(conn):
        for t in ("leagues", "league_teams", "league_lineups", "league_matchups", "league_weeks"):
            conn.execute(f"DELETE FROM {t} WHERE owner=? AND league_key=?", (owner, key))
