"""Direct Kalshi fantasy-points markets, shown beside (never inside) our projection.

Verified terms (KXNFLFFPTS / KXNFLFFPTSLADDER rules, 2026-12-04):
* Settle on Sleeper's default full-PPR fantasy total for the full game
  including overtime; corrections after expiration ignored.
* A player who does not play scores 0 (unlike player props, which void to
  the pregame fair price). Our projection is conditional on playing, so the
  comparison is flagged when participation could matter.
* KXNFLFFPTS: binary, strictly "above" the strike (e.g. above 11.5).
* KXNFLFFPTSLADDER: scalar, pays $0.01 per point, capped at $1.00 (100 points)
  and rounded to the cent, so its mid x 100 is a direct market mean.

Season-long and weekly-leader fantasy markets are excluded upstream.
We do not estimate P(points > threshold), so no model-vs-market probability
difference is shown; we rescore our components under the contract's rules to
compare means.
"""

from __future__ import annotations

from typing import Any

from ..config import estimation, kalshi_contract_preset
from ..markets.ladder import estimate_stat
from .context import GameContext, curve_spec
from .scoring import score_subject


def direct_markets(ctx: GameContext, subject: dict[str, Any]) -> dict[str, Any] | None:
    sid = subject["subject_id"]
    stype = "dst" if subject["position"] == "D/ST" else "player"
    cs = [c for c in ctx.contracts if c.usage == "comparison" and c.subject_type == stype
          and (c.player_id or c.subject_key) == sid]
    if not cs:
        return None
    max_spread = float(estimation()["quotes"]["max_informative_spread"])
    contracts = []
    for c in cs:
        q = ctx.quotes.latest(c.ticker, ctx.snapshot_time)
        bid, ask = (q.bid, q.ask) if q else (None, None)
        mid = (bid + ask) / 2 if bid is not None and ask is not None else None
        informative = mid is not None and (ask - bid) <= max_spread  # type: ignore[operator]
        entry = {"ticker": c.ticker, "series": c.series, "type": c.contract_type, "display": c.display,
                 "threshold": c.threshold, "bid": bid, "ask": ask, "mid": mid, "informative": informative,
                 "observed_at": q.observed_at.isoformat() if q else None}
        if c.contract_type == "scalar":
            cap = float((c.scalar or {}).get("scalar_cap") or 100)
            entry.update(market_mean=None if mid is None else mid * cap,
                         market_mean_low=None if bid is None else bid * cap,
                         market_mean_high=None if ask is None else ask * cap,
                         note=f"$0.01 per point capped at {cap:g} points: mid x {cap:g} is the market's mean "
                              "(cap and cent rounding ignored)")
        else:
            entry["note"] = (f"P(points > {c.threshold:g}) quoted {bid if bid is not None else '-'}"
                             f"-{ask if ask is not None else '-'}; our model estimates means, not this probability")
        contracts.append(entry)

    ladder_mean = None
    binary = [c for c in cs if c.contract_type == "binary" and c.threshold is not None]
    informative_bin = [e for e in contracts if e["type"] == "binary" and e["informative"]]
    if len(informative_bin) >= 2:
        est = estimate_stat(ctx.raw_points(binary), curve_spec("fantasy_points", None, ctx.priors), ctx.snapshot_time)
        if est is not None:
            ladder_mean = {"mean": est.mean, "low": est.low, "high": est.high, "parts": est.parts,
                           "note": "direct-market mean from several thresholds; tails use a fitted normal"}

    ours = score_subject(subject, kalshi_contract_preset())
    return {
        "rules": "Sleeper default full-PPR, full game incl. OT; did-not-play scores 0",
        "contracts": contracts,
        "market_mean": ladder_mean or next(({"mean": e["market_mean"], "low": e["market_mean_low"],
                                             "high": e["market_mean_high"], "note": e["note"]}
                                            for e in contracts if e["type"] == "scalar" and e["market_mean"] is not None),
                                           None),
        "ours_under_contract_rules": {"points": ours["points"], "low": ours["low"], "high": ours["high"],
                                      "complete": ours["complete"]},
        "participation_note": ("Our projection assumes the player plays (player props void to fair price); "
                               "these contracts count a did-not-play as 0."),
        "probability_comparison": None,
        "weight_in_projection": 0,
    }
