"""Per-game inputs shared by every projection in one snapshot."""

from __future__ import annotations

from bisect import bisect_right
from dataclasses import dataclass, field
from datetime import datetime
from statistics import NormalDist
from typing import Any, Callable, Iterable

from ..config import estimation
from ..markets.combine import BASE, KALSHI, POLYMARKET, PROPHETX, Resolution, VenueQuote, combine_all
from ..markets.identity import RosterIndex
from ..markets.ladder import CurveSpec, RawPoint, StatEstimate, _poisson_sf, estimate_stat, merge_duplicates
from ..markets.normalize import Contract
from ..markets.quotes import Quote
from ..markets.series import COUNT_STATS
from .historical import negative_mean


def _pm_outcome(comb) -> str:
    """Polymarket's own outcome at a threshold (the overall one may also reflect ProphetX)."""
    return comb.outcome if comb.prophetx is None else comb.prophetx["base_outcome"]


class QuoteBook:
    """Quote history per ticker, restricted to pregame observations."""

    def __init__(self, quotes: Iterable[Quote], kickoff_by_ticker: dict[str, datetime] | None = None):
        self._by: dict[str, list[Quote]] = {}
        kick = kickoff_by_ticker or {}
        for q in quotes:
            ko = kick.get(q.ticker)
            if ko is not None and q.observed_at >= ko:
                continue  # never use in-game quotes
            self._by.setdefault(q.ticker, []).append(q)
        for v in self._by.values():
            v.sort(key=lambda q: q.observed_at)

    def latest(self, ticker: str, at: datetime) -> Quote | None:
        lst = self._by.get(ticker) or []
        i = bisect_right([q.observed_at for q in lst], at)
        return lst[i - 1] if i else None

    def last_informative_before(self, ticker: str, before: datetime) -> Quote | None:
        max_spread = float(estimation()["quotes"]["max_informative_spread"])
        for q in reversed(self._by.get(ticker) or []):
            if q.observed_at < before and q.two_sided and q.spread is not None and q.spread <= max_spread:
                return q
        return None

    def __len__(self) -> int:
        return sum(len(v) for v in self._by.values())


def curve_spec(stat: str, position: str | None, priors: dict[str, Any]) -> CurveSpec:
    if stat in COUNT_STATS:
        return CurveSpec("count", "poisson")
    if stat in ("pass_yds", "rush_yds", "rec_yds", "rr_yds"):
        neg = negative_mean(priors, position or "", stat) if position else 0.0
        return CurveSpec(stat, "normal", negative_mean=neg)
    if stat == "team_points":
        return CurveSpec("team_points", "empirical", empirical_pmf=priors["league"]["team_points_pmf"])
    if stat == "team_net_yds":
        return CurveSpec("team_net_yds", "normal")
    if stat == "fantasy_points":
        return CurveSpec("fantasy_points", "normal", discrete=False)
    raise KeyError(stat)


@dataclass
class GameContext:
    game: dict[str, Any]
    snapshot_time: datetime
    contracts: list[Contract]
    quotes: QuoteBook
    priors: dict[str, Any]
    roster: RosterIndex
    ladders: dict[str, dict[str, Any]] = field(default_factory=dict)
    # Persistent cross-venue conflicts decided by the refresh: (stat, subject, threshold) -> Resolution.
    resolutions: dict[tuple[str, str, float], Resolution] = field(default_factory=dict)
    # Outcome of combining venues at each (stat, subject, threshold) that a second venue quoted.
    venue_outcomes: dict[tuple[str, str, float], str] = field(default_factory=dict)
    # ProphetX conflict details (side, baseline venue and both prices) by (stat, subject, threshold, "prophetx").
    venue_cross: dict[tuple, dict[str, Any]] = field(default_factory=dict)
    _memo: dict[str, StatEstimate | None] = field(default_factory=dict)

    @property
    def teams(self) -> tuple[str, str]:
        return self.game["away_team"], self.game["home_team"]

    def opponent(self, team: str) -> str:
        a, h = self.teams
        return h if team == a else a

    def select(self, *, stat: str, subject_type: str, key: str, usage: str = "projection") -> list[Contract]:
        """Kalshi contracts for one ladder, plus other venues' contracts when Kalshi lists that ladder."""
        hits = [c for c in self.contracts if c.stat == stat and c.subject_type == subject_type and c.usage == usage
                and (c.player_id or c.subject_key) == key and c.threshold is not None]
        base = [c for c in hits if c.venue == KALSHI]
        return base + [c for c in hits if c.venue != KALSHI] if base else []

    def raw_points(self, contracts: list[Contract]) -> list[RawPoint]:
        kalshi = [c for c in contracts if c.venue == KALSHI]
        others = [c for c in contracts if c.venue != KALSHI]
        pts = self._kalshi_points(kalshi)
        base_settlement = kalshi[0].settlement if kalshi else None
        return self._combine_venues(pts, others, base_settlement) if others else pts

    @staticmethod
    def _relation(c: Contract, base_settlement: str | None) -> tuple[str, str]:
        if c.venue == PROPHETX:
            from ..markets.prophetx import relation as px_relation
            return px_relation(c.settlement, base_settlement)
        from ..markets.polymarket import relation as pm_relation
        return pm_relation(c.settlement)

    def _combine_venues(self, kalshi_pts: list[RawPoint], others: list[Contract],
                        base_settlement: str | None = None) -> list[RawPoint]:
        """Merge each threshold's Kalshi quote with comparable quotes from other venues."""
        stale_after = float(estimation()["quotes"]["stale_after_seconds"])
        by_t = {p.threshold: p for p in merge_duplicates(kalshi_pts)}
        extra: dict[float, list[tuple[Contract, VenueQuote]]] = {}
        for c in others:
            q = self.quotes.latest(c.ticker, self.snapshot_time)
            if q is None:
                continue
            rel, why = self._relation(c, base_settlement)
            stale = (self.snapshot_time - q.observed_at).total_seconds() > stale_after
            extra.setdefault(c.threshold, []).append((c, VenueQuote(  # type: ignore[arg-type]
                c.venue, c.ticker, q.bid, q.ask, q.observed_at, stale, rel, why,
                (c.venue_ref or {}).get("market_id"))))
        subj = others[0].player_id or others[0].subject_key
        out: list[RawPoint] = []
        for t in sorted(set(by_t) | set(extra)):
            kp, ext = by_t.get(t), extra.get(t, [])
            if not ext:
                out.append(kp)  # type: ignore[arg-type]
                continue
            vq = [VenueQuote(KALSHI, ",".join(kp.tickers), kp.bid, kp.ask, kp.observed_at, kp.stale, BASE)] if kp else []
            key = (others[0].stat, subj, t)
            pkey = (*key, PROPHETX)
            comb = combine_all(vq + [v for _, v in ext], {POLYMARKET: self.resolutions.get(key),  # type: ignore[arg-type]
                                                          PROPHETX: self.resolutions.get(pkey)})  # type: ignore[arg-type]
            venues_here = {v.venue for _, v in ext}
            if POLYMARKET in venues_here:
                self.venue_outcomes[key] = _pm_outcome(comb)
            if PROPHETX in venues_here:
                self.venue_outcomes[pkey] = (comb.prophetx or {}).get("outcome", "unchanged")  # type: ignore[index]
                if (comb.prophetx or {}).get("cross"):
                    self.venue_cross[pkey] = comb.prophetx["cross"]  # type: ignore[index]
            if comb.bid is None and comb.ask is None and kp is None:
                continue  # a second venue alone, with nothing usable: shown nowhere in the ladder
            used = sorted(v.ticker for _, v in ext if any(r["ticker"] == v.ticker and r["used"] != "none"
                                                          for r in comb.venues))
            info = {"outcome": comb.outcome, "cross": comb.cross, "notes": comb.notes}
            if comb.prophetx is not None:
                info["prophetx"] = comb.prophetx
            if kp is not None:
                stale = kp.stale and not used  # a fresh second-venue side makes the point current
                out.append(RawPoint(t, comb.bid, comb.ask, list(kp.tickers) + used, kp.observed_at, kp.fallback_mid,
                                    kp.fallback_observed_at, stale, comb.venues, info))
            else:
                obs = max((v.observed_at for _, v in ext if v.observed_at), default=None)
                out.append(RawPoint(t, comb.bid, comb.ask, used, obs, None, None, False, comb.venues, info))
        return out

    def venue_summary(self, venue: str = POLYMARKET) -> dict[str, int]:
        """Threshold outcomes for one second venue (Polymarket keys are 3-tuples, ProphetX keys end in it)."""
        out: dict[str, int] = {}
        mine = {k: o for k, o in self.venue_outcomes.items() if (len(k) == 4) == (venue == PROPHETX)}
        for o in mine.values():
            out[o] = out.get(o, 0) + 1
        for key, res in self.resolutions.items():
            if venue == PROPHETX and key in mine and mine[key] in ("won_conflict", "lost_conflict", "dropped"):
                k = f"decided_{res.basis}_{res.winner}"
                out[k] = out.get(k, 0) + 1
            elif venue != PROPHETX and key in mine and mine[key] == "resolved":
                k = f"resolved_{res.winner}" if res.basis == "depth" else f"resolved_fallback_{res.winner}"
                out[k] = out.get(k, 0) + 1
        return out

    def _kalshi_points(self, contracts: list[Contract]) -> list[RawPoint]:
        stale_after = float(estimation()["quotes"]["stale_after_seconds"])
        out = []
        for c in contracts:
            q = self.quotes.latest(c.ticker, self.snapshot_time)
            if q is None:
                continue
            stale = (self.snapshot_time - q.observed_at).total_seconds() > stale_after
            fb = self.quotes.last_informative_before(c.ticker, q.observed_at) if not (
                q.two_sided and (q.spread or 1) <= float(estimation()["quotes"]["max_informative_spread"])) else None
            if stale and q.two_sided and fb is None:
                fb = q  # a stale but tight quote can serve as a dated fallback
            out.append(RawPoint(c.threshold, q.bid, q.ask, [c.ticker], q.observed_at,  # type: ignore[arg-type]
                                fallback_mid=fb.mid if fb else None,
                                fallback_observed_at=fb.observed_at if fb else None, stale=stale))
        return out

    def prior_survival(self, stat: str, team: str | None) -> Callable[[float], float] | None:
        """Historical distribution used only when a team ladder has no informative quote."""
        lg = self.priors["league"]
        if stat == "team_net_yds":
            mean = self.priors["teams"].get(team or "", {}).get("net_yards_pg", lg["net_yards_mean"])
            nd = NormalDist(mean, lg["net_yards_sd"])
            return lambda x: 1 - nd.cdf(x)
        if stat == "team_sacks":
            return lambda x: _poisson_sf(x, lg["sacks_pg"])
        if stat == "team_fg" and lg.get("fg_made_pg"):
            return lambda x: _poisson_sf(x, lg["fg_made_pg"])
        return None

    def estimate(self, contracts: list[Contract], stat: str, position: str | None,
                 ladder_key: str) -> StatEstimate | None:
        if not contracts:
            return None
        if ladder_key in self._memo:
            return self._memo[ladder_key]
        prior = self.prior_survival(stat, contracts[0].team_id)
        est = estimate_stat(self.raw_points(contracts), curve_spec(stat, position, self.priors), self.snapshot_time,
                            prior)
        if est is not None:
            d = est.to_dict(include_curve=True)
            d["stat"] = stat
            d["series"] = sorted({c.series for c in contracts})
            d["settlement"] = contracts[0].settlement
            d["display"] = {c.ticker: c.display for c in contracts}
            self.ladders[ladder_key] = d
        self._memo[ladder_key] = est
        return est

    def quote_time(self) -> datetime | None:
        times = [q.observed_at for c in self.contracts
                 if (q := self.quotes.latest(c.ticker, self.snapshot_time)) is not None]
        return max(times) if times else None
