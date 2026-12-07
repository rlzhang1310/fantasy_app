"""Build one game's snapshot: every subject's expected stat line + provenance.

The snapshot stores expected stats and outcome distributions only. Fantasy
points are applied per platform/reception setting at read time, so the same
stat line feeds every scoring combination.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from ..config import MODEL_VERSION, estimation
from ..markets.identity import RosterIndex
from ..markets.normalize import Contract
from ..sources import teams as T
from .context import GameContext, QuoteBook
from .direct import direct_markets
from .dst import game_safeties, project_dst
from .kicker import project_kicker
from .offense import project_player

INTERESTING_FLAGS = {"tail_material", "conflicting_quotes", "stale_quotes", "sparse",
                     "uses_recent_observation", "bounds_only", "kicker_assignment_uncertain",
                     "backup_passer_not_covered", "derived_from_yards", "no_team_yards_market",
                     "prior_within_bounds", "single_threshold", "insufficient"}


def _coverage(components: dict[str, Any]) -> dict[str, int]:
    out: dict[str, int] = {}
    for c in components.values():
        out[c["status"]] = out.get(c["status"], 0) + 1
    return out


def _flags(components: dict[str, Any]) -> list[str]:
    fl: set[str] = set()
    for c in components.values():
        fl.update(f for f in c["flags"] if f in INTERESTING_FLAGS)
    return sorted(fl)


def build_game_snapshot(game: dict[str, Any], contracts: list[Contract], quotes: QuoteBook, roster: RosterIndex,
                        priors: dict[str, Any], snapshot_time: datetime, source: str,
                        resolutions: dict[Any, Any] | None = None,
                        venue_status: dict[str, Any] | None = None,
                        px_status: dict[str, Any] | None = None) -> dict[str, Any]:
    ctx = GameContext(game, snapshot_time, contracts, quotes, priors, roster, resolutions=resolutions or {})
    away, home = ctx.teams
    subjects: list[dict[str, Any]] = []

    players: dict[str, Contract] = {}
    qb_lookup: dict[str, list[str]] = {away: [], home: []}
    market_kickers: dict[str, set[str]] = {away: set(), home: set()}
    for c in contracts:
        if c.subject_type != "player" or not c.player_id or c.usage not in ("projection", "comparison"):
            continue
        if c.venue != "kalshi":
            continue  # a second venue tightens or fills Kalshi ladders; it never adds a player
        if c.position == "K":
            market_kickers.setdefault(c.team_id or "", set()).add(c.player_id)
            continue
        if c.position not in ("QB", "RB", "WR", "TE"):
            continue
        if c.usage == "projection":
            players.setdefault(c.player_id, c)
        if c.position == "QB" and c.stat in ("pass_yds", "pass_int") and c.player_id not in qb_lookup.get(c.team_id or "", []):
            qb_lookup.setdefault(c.team_id or "", []).append(c.player_id)

    for pid, c in players.items():
        rp = roster.players.get(pid)
        team = c.team_id or (rp.team if rp else "")
        body = project_player(ctx, pid, c.position or "", team)
        subj = {"subject_id": pid, "name": rp.name if rp else c.subject_name, "kalshi_name": c.subject_name,
                "team": team, "opponent": ctx.opponent(team), "position": c.position, "kind": "player",
                "roster_status": rp.status if rp else None, **body}
        if rp and rp.team != team:
            subj.setdefault("notes", []).append(f"nflverse roster lists {rp.team}; Kalshi lists {team}")
        if rp and rp.status != "ACT":
            subj.setdefault("notes", []).append(f"weekly roster status {rp.status}")
        subjects.append(subj)

    safeties = game_safeties(ctx)
    for team in (away, home):
        own = (safeties[0], safeties[1], safeties[2])
        kbody = project_kicker(ctx, team, own, market_kickers.get(team, set()))
        k = kbody["kicker"]
        subjects.append({"subject_id": k["player_id"] or f"K_{team}", "name": k["name"] or f"{team} kicker (unknown)",
                         "kalshi_name": None, "team": team, "opponent": ctx.opponent(team), "position": "K",
                         "kind": "kicker", "roster_status": k.get("status"), "components": kbody["components"],
                         "kicker": k, "extra_flags": kbody["flags"]})
        dbody = project_dst(ctx, team, safeties, qb_lookup)
        tm = T.BY_ID[team]
        subjects.append({"subject_id": tm.dst_id, "name": f"{tm.full_name} D/ST", "kalshi_name": T.dst_label(tm),
                         "team": team, "opponent": ctx.opponent(team), "position": "D/ST", "kind": "dst",
                         "roster_status": None, "components": dbody["components"], "extra_flags": dbody["flags"]})

    required = estimation()["coverage"]["required"]
    for s in subjects:
        s["coverage"] = _coverage(s["components"])
        s["flags"] = sorted(set(_flags(s["components"])) | set(s.pop("extra_flags", [])))
        s["missing_required"] = [k for k in required.get(s["position"], [])
                                 if s["components"].get(k, {}).get("status", "unavailable") == "unavailable"]
        s["complete"] = not s["missing_required"]
        s["direct"] = direct_markets(ctx, s)

    qt = ctx.quote_time()
    used = sorted({t for s in subjects for comp in s["components"].values() for t in comp.get("tickers", [])})
    return {
        "game": game,
        "snapshot_time": snapshot_time.isoformat(),
        "quote_time": qt.isoformat() if qt else None,
        "source": source,
        "model_version": MODEL_VERSION,
        "estimation_version": estimation()["version"],
        "historical_version": priors["version"],
        "historical_league": priors["league"],
        "subjects": subjects,
        "ladders": ctx.ladders,
        "contracts_used": used,
        "contract_counts": {u: sum(1 for c in contracts if c.usage == u and c.venue == "kalshi") for u in
                            ("projection", "comparison", "diagnostic", "excluded")},
        "venues": {"status": venue_status or {}, "thresholds": ctx.venue_summary(),
                   "polymarket_contracts": sum(1 for c in contracts if c.venue == "polymarket"
                                               and c.usage == "projection"),
                   "prophetx": {"status": px_status or {}, "thresholds": ctx.venue_summary("prophetx"),
                                "contracts": sum(1 for c in contracts if c.venue == "prophetx"
                                                 and c.usage == "projection")}},
    }
