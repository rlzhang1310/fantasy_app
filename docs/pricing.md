# Pricing: quotes → probabilities → expected stats

Code: `markets/quotes.py`, `markets/ladder.py`. Settings: `config/estimation.toml`
(versioned as `estimation-YYYY.MM.DD.n`, stored in every snapshot).

## 1. Quotes

* **YES bid** is the best YES bid with positive size in `orderbook_fp.yes_dollars`.
* **YES ask** is 1 − the best NO bid in `orderbook_fp.no_dollars`.
* A missing side stays `None`. It is never treated as 0¢ or 100¢. Listing fallbacks
  (`yes_bid_dollars = 0.0000`) are treated as missing.
* Prices are parsed as `Decimal` from Kalshi's fixed-point strings, so sub-cent prices like
  `0.4250` survive storage (`quote_observations` keeps the strings).
* Equivalent contracts at one threshold (same game, subject, stat, period, settlement and type)
  merge to the best bid and the best ask.
* Order-book depth is recorded but not used for estimates: `use_depth_weighting = false`. Its
  only use is the tiebreaker for a cross between venues (section 7).
* Other venues (Polymarket, ProphetX) can tighten or fill a Kalshi threshold before the ladder
  is fit. See section 7.

## 2. One threshold: probability and bounds

Every contract is stored as `P(X > t)` (for example "150+" = `> 149.5`). With `S(t)` nonincreasing:

* **Coherent bounds.** `upper(t) = min ask at thresholds ≤ t` and `lower(t) = max bid at thresholds ≥ t`.
  If lower > upper, the ladder is flagged `conflicting_quotes` and both are set to their average.
* **Informative quote.** If both sides exist and the spread is ≤ `max_informative_spread` (10¢),
  the estimate is the midpoint (label `quote_mid`), clipped to the coherent bounds (`bound_constrained`).
* **Wide or one-sided quote.** The estimate is interpolated from the nearest informative thresholds on
  each side, weighted by actual threshold distance, then clipped to this threshold's own bounds
  (`interpolated`). Regression test: 50+ at 70–72¢, 60+ at 8–97¢, 70+ at 48–50¢ gives 60+ = **60%**
  within bounds **48–72%** (`tests/test_ladder.py::test_wide_interior_quote_interpolated_from_neighbours`).
* **No neighbour on one side.** Use the most recent informative pregame observation if it is younger
  than `fallback_max_age_seconds` (12 h). Its age is exposed (`recent_observation`, flag
  `uses_recent_observation`). Otherwise use the midpoint of the bounds (`bounds_midpoint`,
  flag `bounds_only`).
* **Team ladders with only wide quotes** (yards, sacks, FGs). The historical prior is used,
  clipped into the quote bounds (`historical_prior_within_bounds`, flag `prior_within_bounds`).
* **Insufficient.** Bounds wider than `insufficient_bound_width` with no fallback make the
  threshold `insufficient`. A stale quote (older than `stale_after_seconds`) is flagged `stale_quotes`.
* A weighted isotonic (PAVA) fit makes the anchors nonincreasing. Weights come from `[ladder]`
  in the config and depend on the label.

## 3. Expected value

For integer stats, `E[X] = Σ_{k≥1} P(X ≥ k) = Σ_{k≥1} S(k − 0.5)`. Kalshi strikes are
half-integers, so this is exact between anchors. The survival curve is:

* **Between anchors.** Linear in probability between adjacent anchors. For team points it is
  interpolated in the historical-CDF coordinate, so key numbers like 3, 7 and 10 keep their mass.
* **Below the lowest anchor.** A scaled family CDF: normal for yards (sd fitted from at least two
  quote-based anchors, otherwise `default_sd`), Poisson for counts, and the empirical team-score
  pmf for team points.
* **Above the highest anchor.** Exponential decay fitted from the last two anchors, with the scale
  clamped per stat (`[tails.upper_scale]`). Team points use the empirical tail.
* **Negative yards.** The historical mean of `max(−X, 0)` for that position and stat is subtracted
  (`historical` part).

Each stat records how much of its mean came from each region: `parts = {quoted,
interpolated, extrapolated, historical}`. The chart draws extrapolated and historical
sections dashed.

**Tail sensitivity.** The upper scale is halved and doubled, and the lower sd is multiplied by
0.6 and 1.6 (λ × 0.75 / 1.33 for counts). If the mean moves by more than `material_share`
(10%) of `max(|mean|, 1)`, the stat is flagged `tail_material`. A ladder with a single
threshold is always flagged `single_threshold`.

## 4. Range from quotes vs outcome range

* **Range from quotes** (the table and headline): the ladder is rebuilt with every anchor at its
  lower bound, then at its upper bound. Tail parameters and the interpolation method stay
  fixed. This is uncertainty in the **mean** caused by the bid–ask spread. Fantasy-point ranges
  sum each component's extreme, so they are a conservative envelope.
* **Outcome spread** (detail panel): the 10th–90th percentiles of the fitted distribution, which
  show how widely the stat itself could land. The two are never mixed.

## 5. Missing, zero and incomplete

A component with no usable market and no documented fallback is `unavailable`. It is left
out of the total, it is not counted as zero, and it is listed under missing coverage. If a
required stat (`[coverage.required]`) is missing, the subject is `complete=false`. It is shown
below the ranked table in parentheses and is never ranked. Documented fallbacks
(`derived`, `historical`) are labelled per component.

## 6. Research: interpolation hold-out

`python research/ladder_eval.py` hides each tight interior quote, rebuilds the ladder with the
serving code, and compares the estimate with the hidden midpoint. On the 2026-12-04 live slate
there were 2,776 hold-outs:

| stat | MAE (pp) | bias (pp) | note |
|---|---|---|---|
| rec_yds / rush_yds | 1.0–1.1 | +0.8 | 15–30 yard neighbour gaps |
| pass_yds | 1.3 | +0.6 | 50-yard gaps |
| team_points | 1.5 | 0.0 | historical-CDF coordinate pays off |
| receptions | 2.4 | +2.1 | 2-catch gaps |
| team FGs | 4.0 | +3.7 | |
| pass TDs / INTs / TDs | 6–11 | +6 to +11 | 2-count gaps: linear interpolation overstates a convex survival curve |

The spec prescribes linear interpolation by threshold distance, and it is accurate for yardage
ladders. For sparse count ladders the hold-out shows a consistent upward bias. That situation
is rare in serving, because count ladders usually quote every threshold tightly, but it is the
first place to try a Poisson-coordinate interpolation. This is research only and is not in the
serving path.

## 7. Several venues (Kalshi, Polymarket, ProphetX)

Code: `markets/combine.py` (rules), `markets/polymarket.py` (normalisation, settlement classes),
`projections/context.py::_combine_venues` (per threshold), `venues.py` (ingest, recheck, depth).
Settings: `[venues]` and `[venues.polymarket_relation]` in `config/estimation.toml`.

Kalshi is the base venue. A Polymarket quote joins a Kalshi threshold only when both contracts
match on game, player, stat, period (full game) and threshold. Polymarket "O/U 59.5" is
`P(X > 59.5)`, the same as Kalshi "60+". An integer line `L` is `> L + 0.5`. Anytime TD is
`> 0.5` and 2+ TDs is `> 1.5`. The two venues also have to be comparable on payout rules. Each
Polymarket settlement class (read from the market's rules text) has a **relation** to Kalshi:

| Relation | Meaning | Sides used |
|---|---|---|
| `equivalent` | same payoff in every state | bid and ask |
| `lower_bound` | Polymarket YES never pays more than Kalshi YES | bid only. The ask is shown but never lowers the upper bound |
| `separate` | different random variable or settlement | shown with the reason, never used |

Live Polymarket rules (2026-12-05) resolve Under/No when a player is inactive or doesn't play,
while Kalshi settles at a fair price. Polymarket TD markets also count only rushing and
receiving TDs. Both differences make a Polymarket Over/Yes worth at most a Kalshi YES, so both
classes are `lower_bound`. Rules without overtime, and unrecognised rules, are `separate`.

Per threshold:

1. A stale Polymarket quote (older than `stale_after_seconds`) is left out. Kalshi keeps its
   own stale handling. The threshold is flagged stale only if Kalshi is stale and no Polymarket
   side was used.
2. Usable quotes merge to the **highest bid and the lowest ask**. If bid ≤ ask, that interval
   goes to the estimator unchanged. Equal endpoints are valid, and a one-sided quote improves
   one bound. Outcomes: `unchanged`, `tightened`, or `filled` (a Polymarket-only threshold
   inside a ladder Kalshi already quotes). A Polymarket-only ladder isn't created, because its
   no-play rule makes it a lower bound, not an estimate.
3. If the merged bid is above the merged ask (a **cross**), the refresh fetches the Kalshi
   orderbook and the Polymarket CLOB book again, once (`recheck_crosses`). The rechecked quotes
   are stored and the snapshot is built from them.
4. If the cross persists, displayed **depth within `depth_window` (1¢)** of each competing price
   decides it. Kalshi YES-ask depth is the NO bids at or above `1 − (ask + 1¢)`. Polymarket depth
   is book shares, and one share pays $1, the same as a Kalshi contract. The deeper venue's own
   quote is used (`resolved`, basis `depth`). Tied or unavailable depth falls back to the
   fresh Kalshi quote (basis `fallback`). Each decision is stored in `quote_conflicts`.
5. A replay or backfill without a recorded decision keeps Kalshi (`unresolved_cross`).

Depth is never used for ordinary midpoints. The direct fantasy-points markets (`KXNFLFFPTS`)
stay Kalshi-only and independent.

**What you see.** Each ladder point carries `venues` (every venue's bid, ask, relation, what
was used, the reason, and observation time) and `combine` (outcome, cross and resolution). In
the detail panel the ladder table gains "Bid used" / "Ask used" and a Venues column, for
example "Polymarket 33¢–36¢ (bid; ask not usable as an upper bound)". The refresh summary
(`/api/meta` `venue_summary`, app footer) counts Polymarket events, contracts and mapped
contracts, and thresholds unchanged, tightened, filled, crossed and resolved.

**Measured effect (live refresh, 2026-12-05, 13 games).** 2,305 Polymarket contracts, all mapped.
Of 2,111 thresholds with a Polymarket quote, 2,062 were unchanged, 30 tightened and 19 filled.
None crossed. Compared with Kalshi-only on the same quotes, 28 of 312 subjects changed. The
largest change was 0.034 ESPN PPR points, and the absolute changes summed to 0.55. The number
of complete players was unchanged (224). Most changes are TD ladders, where a 0.1¢ Polymarket
bid turns a 0–1¢ Kalshi point into an informative quote.

### Third venue: ProphetX

Code: `sources/prophetx.py` (feed), `markets/prophetx.py` (odds, matching, settlement),
`markets/combine.py::layer` / `combine_all` / `decide_layer`, `venues.py::collect_prophetx` /
`settle_prophetx`. Settings: `[venues.prophetx]`, `[venues.prophetx_settlement]`,
`[venues.prophetx_relation]` and `[venues.prophetx_compatible_base]`.

**Which lines count.** Full-game `player_total_passing_yards`, `player_total_rushing_yards`,
`player_total_receiving_yards` and `player_total_receptions` only. TDs, kickers and operator
fantasy-point markets are not ingested. A line joins a ladder only if Kalshi lists that ladder and the
line matches on game, player, stat, period and threshold. Its no-play rule must also match the ladder's
Kalshi settlement, and that check applies to new thresholds as well as exact matches.
* **Thresholds.** "Over 62.5" is `P(X > 62.5)`, the same outcome as "63+". A whole-number line
  ("over 50") voids at exactly 50, so it is a different contract. It is excluded with the reason
  "can push".
* **No-play rule.** ProphetX voids a player-stat contract unless the player is active and takes at
  least one snap. Kalshi settles at the pre-game fair price if an active player appears in no live
  play. Both prices are therefore conditional on playing, so the relation is `equivalent` (bid and ask
  both usable). Participation risk is never applied, on either venue. Against any other Kalshi
  settlement the line is `separate` ("no-play rule mismatch").

**Prices.** We use raw `selection.price` (American odds to buy that selection), never the
fee-adjusted fields, so all venues stay on a pre-fee basis. Odds convert as `p = 100/(a+100)` for
`a > 0` and `p = |a|/(|a|+100)` for `a < 0`.
* **Upper bound** = the cheapest price to buy Over.
* **Lower bound** = 1 − the cheapest price to buy Under.
* Example: Over −110 and Under +100 give [0.5000, 0.52381]. Over −110 alone gives only the upper
  bound 0.52381. No midpoint is made from one side, and the two sides are not counted as two
  observations.
* Invalid odds and zero-quantity offers are ignored. A missing quantity is unknown, not zero. A
  snapshot whose lower bound is above its upper bound is rejected.
* Bounds are rounded outward to 6 decimals.

**Merging** (per threshold, after the Kalshi + Polymarket step above):
1. The fresh, usable ProphetX interval is intersected with the baseline: highest lower bound, lowest
   upper bound.
   * A wider quote changes nothing (`unchanged`).
   * A tighter edge is used (`tightened`).
   * A threshold Kalshi doesn't quote becomes one new constraint in the existing monotone fit
     (`added`), using the usual sparse-data and tail handling.
   * Stale ProphetX quotes are left out.
2. If the intervals cross, the conflicting edges are the ProphetX bound and the opposing baseline
   bound, from Kalshi or Polymarket. The refresh fetches all three venues once more. If the conflict
   persists, depth decides:
   * The size within `depth_window` (1¢ of probability) of each competing price is compared as gross
     $1 payout. Kalshi contracts and Polymarket shares already are; ProphetX converts by
     `quantity_unit`.
   * The deeper venue's conflicting bound is kept (`won_conflict` / `lost_conflict`). The loser's
     conflicting bound is discarded and recorded, and compatible bounds are kept.
   * If depth isn't comparable (unknown unit, tied, or not exposed), the fresh baseline is kept. If
     that baseline quote is stale, the threshold gets no quote (`dropped`) and the missing-coverage
     rules apply.
   * Every decision is a `quote_conflicts` row with `other_venue = 'prophetx'`.
3. Quotes are sorted by venue and ticker before merging, so provider order never changes the
   result. Order-book imbalance and volume weighting are not modelled.

**Depth unit.** The API docs don't say what `selection.quantity` measures. The CFTC terms make a
contract pay $1, but the API field isn't confirmed to count contracts. So
`[venues.prophetx] quantity_unit = "unknown"` until a production response or ProphetX support
confirms it, and until then a persistent conflict never goes to ProphetX on depth. Set `contracts`
or `stake_usd` (payout = stake / p) once it is confirmed.

**What you see.**
* Each venue line in the detail panel shows its own bid/ask, what was used and its observation time.
* A "→ ProphetX …" line says whether ProphetX tightened the interval, added the threshold, or won or
  lost a conflict (and against whom, on what basis).
* The footer shows the refresh's ProphetX counts, or why ProphetX is off.
* `python -m fantasy.venue_report` compares Kalshi + Polymarket with all three venues on the same
  stored snapshots (see CLAUDE.md).

**Measured effect.** Not yet measured live. No `PROPHETX_API_KEY` was available on 2026-12-05,
and every ProphetX result so far comes from synthetic fixtures.

