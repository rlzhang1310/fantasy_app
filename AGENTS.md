# AGENTS.md

Read-only site: public Kalshi NFL props (plus compatible Polymarket and ProphetX quotes) → pregame expected fantasy points, plus
read-only league import (Sleeper/ESPN/Yahoo) → weekly matchup simulation and actual results.
Python 3.11+/FastAPI/SQLite backend in `backend/src/fantasy`, React/TypeScript
frontend in `frontend/src`. One refresh process writes snapshots, and the API and UI
only read published snapshots.

## Verify before you finish

```bash
pytest                                              # all backend tests (replays tests/fixtures/week13_2026)
cd frontend && npm run typecheck && npm test && npm run build
python research/ladder_eval.py                      # optional: interpolation hold-out report
```

Live smoke test: `uvicorn fantasy.api:app --port 8001` (refreshes on start and every `FANTASY_REFRESH_INTERVAL` s, default 600; `0` disables).

## Task → file

| Task | Files |
|---|---|
| Add or reclassify a Kalshi series | `markets/series.py` (registry), `docs/data-sources.md` |
| Contract parsing (subject, threshold, period, exclusions) | `markets/normalize.py`, `tests/test_quotes_normalize.py` |
| Quote parsing (bid/ask, fixed point, candlesticks) | `markets/quotes.py` |
| Polymarket props (Gamma/CLOB client, normalisation, settlement classes) | `sources/polymarket.py`, `markets/polymarket.py`, `[venues.polymarket_relation]` in `config/estimation.toml`, `docs/data-sources.md` |
| ProphetX feed (auth, discovery cache, batching), odds → bounds, matching, settlement | `sources/prophetx.py`, `markets/prophetx.py`, `[venues.prophetx*]` in `config/estimation.toml`, `tests/test_prophetx.py`, `docs/data-sources.md` |
| Combining venues per threshold, cross recheck, depth tiebreaker | `markets/combine.py` (`combine`, `layer`, `combine_all`, `decide_layer`), `projections/context.py::_combine_venues`, `venues.py`, `tests/test_polymarket.py`, `tests/test_prophetx.py`, `docs/pricing.md` §7 |
| Venue contribution report (baseline vs all venues) | `venue_report.py` (`python -m fantasy.venue_report`) |
| Ladder: bounds, interpolation, fallback, tails, expectation | `markets/ladder.py`, `config/estimation.toml`, `tests/test_ladder.py`, `docs/pricing.md` |
| Player name → nflverse ID | `markets/identity.py`, `refresh.resolve_identities` |
| Which stats feed a position / fallbacks | `projections/offense.py`, `projections/components.py`, `[coverage.required]` in `config/estimation.toml` |
| Kickers | `projections/kicker.py` |
| D/ST (sacks, INTs, points/yards allowed) | `projections/dst.py` |
| Historical priors (pregame-only) | `projections/historical.py`, `sources/nflverse.py` |
| Scoring rules / a new platform preset | `config/scoring/*.toml`, `projections/scoring.py`, `config.py`, `tests/test_scoring.py`, `docs/scoring.md` |
| Fantasy-points distribution (naive, independent components) | `projections/distribution.py`, `Curve.pmf` in `markets/ladder.py`, `components/PointsDistributionChart.tsx`, `tests/test_distribution.py` |
| Direct fantasy-points comparison | `projections/direct.py` |
| Snapshot payload shape | `projections/engine.py` |
| DB schema, publish, freeze | `storage.py` (append a migration, never edit old ones) |
| Refresh loop, backfill, record/replay | `refresh.py` (`refresh_live`), `sources/kalshi.py`; in-server auto-refresh thread in `api.py` |
| API endpoints | `api.py`, then `frontend/src/api.ts` types |
| A new filter or control | `frontend/src/state.ts` (URL + storage), `components/Controls.tsx`, `logic.ts` |
| League providers (import, scoring translation, lineups) | `league/providers/{sleeper,espn,yahoo}.py`, `league/scoring.py` (canonical rules → preset + gaps), `league/model.py`, `tests/test_league.py`, `docs/leagues.md` |
| Provider player → projection ID | `league/identity.py` |
| Stored leagues, lineup locking, revisions, season schedule | `league/store.py` (`league_matchups`, `league_weeks`), `league/service.py` (import/sync, refresh staleness) |
| Weekly scoreboard rows, pairing orientation, opened matchup | `league/scoreboard.py`, `tests/test_scoreboard.py` |
| Matchup simulation, starter states, multi-week legs | `league/matchup.py`, `tests/test_matchup.py` |
| League endpoints (scoreboard, week refresh, background backfill, league-scored player detail), Yahoo OAuth | `league_api.py` (`/api/leagues/{key}/subject` reuses `api.subject_detail`), then `frontend/src/api.ts` |
| Live game clock, pace-based live projection, live polling | `results/live.py` (ESPN scoreboard → `live_games`, `fraction_remaining`, `pace_projection`), `[live]` in `config/estimation.toml`, `league_api._live`, `service.week_freshness`/`_fetch` (shared provider cache), `tests/test_live.py`, `tests/test_league.py::test_live_scoring_*` |
| Actual stat lines, game state, finish percentile | `results/actuals.py`, `results/outcomes.py`, `refresh.refresh_actuals`, `PointsGrid.finish_percentile` |
| Player points cell ("18.4 actual · 12.1 projected · +6.3", range bar, percentile) in every view | `logic.pointsValues` / `rangeText` (accessible sentence: `logic.resultParts`), `components/ResultCell.tsx`, `components/HistogramChart.tsx` |
| My League screen | `frontend/src/views/MyLeagueView.tsx`, `src/__tests__/league.test.tsx` (renders the JSON fixtures in `src/__tests__/fixtures/`, written by the backend tests with `FANTASY_WRITE_UI_FIXTURE=1`) |
| Views | `frontend/src/views/{Games,Teams,Rankings}View.tsx`, shared table `components/ProjectionsTable.tsx`, detail `components/DetailPanel.tsx`, chart `components/ExceedanceChart.tsx` |

## Invariants (do not break)

1. **Read-only.** Public market data only, with no order placement. League providers are read-only. Yahoo OAuth
   (scope `fspt-r`) keeps its secrets and tokens server-side. Never ask users for passwords or cookies; private ESPN
   leagues use an uploaded snapshot.
2. **Never use in-game quotes.** `QuoteBook` drops observations at or after kickoff, and backfill uses only candles that close at or before kickoff. Started games are frozen and never republished.
3. **Atomic publish.** Snapshots are inserted and pointers moved in one transaction. A failed refresh leaves the previous snapshot live and records the failure in `refresh_runs`/`source_status`.
4. **YES ask = 1 − best NO bid.** Missing sides stay missing (never 0 or 1). Prices are `Decimal` parsed from fixed-point strings, with no whole-cent assumption.
5. **Survival convention.** Thresholds are stored as `P(X > t)`. "150+" is `> 149.5`, and `E[X] = Σ_k S(k − 0.5)` minus the historical negative mean.
6. **Missing ≠ zero.** `unavailable` components are excluded from the total, and the subject is `complete=false` if a required stat is missing. Incomplete subjects are never ranked with complete ones.
7. **One stat line per subject per snapshot.** Every view and every platform/reception scores the same stored components. Reception changes only per-catch points.
8. **Our projection ranks, and direct markets have weight 0.** Full precision ranks; the UI rounds only for display.
9. **No double counting.** `KXNFLRRYDS` and `KXNFLDSTTD` are diagnostic, and protected (`*PROT`), partial-game, season and leader series are excluded. A pick-six scores both INT and TD. Sack yardage is subtracted once, and only when starting from gross passing.
10. **Configuration over code** for thresholds, freshness and scoring values. Bump `version` in the TOML when you change values, and update `verified_on` when you re-check a source.
11. **Forecast and actual are separate records.** A final game contributes its actual score to every draw. An
    in-progress game with a game clock and a live score contributes its points so far **once**, plus only the
    remaining production (pregame distribution scaled to the share of regulation left, `results/live.py`); without
    either it draws from the frozen pregame distribution. The frozen pregame forecast is never modified. A
    percentile needs a valid pregame forecast and a final score; post-kickoff data never builds one, and a partial
    score never gets one. No live market repricing.
12. **Locked weeks are immutable.** Once a week's games are final, re-imports may update points but not starters.
    Gaps (unmapped starters, material unsupported rules) withhold the win probability instead of guessing.
13. **The schedule drives the scoreboard.** A pairing the host published is listed whether or not lineups or props
    exist; rows upsert by the provider's stable key (never duplicate), and a failed fetch never clears stored rows.
14. **Kalshi is the base venue.** Other venues only tighten or fill thresholds in a ladder Kalshi
    quotes, and only on sides their `relation` allows (`lower_bound` = bid only). Their no-play rule is
    checked against the ladder's Kalshi settlement. A Polymarket or ProphetX outage, missing key or 401
    must leave the earlier result. Venue merging must not depend on provider order. Direct
    fantasy-points markets stay Kalshi-only. The ProphetX key stays server-side.

## Conventions

* Stable IDs: games `2026_13_CIN_CLE`, players nflverse `gsis_id`, D/ST `DST_<TEAM>`, kicker `K_<TEAM>` (when no roster id).
* Times are stored in UTC and shown as America/New_York with an `ET` label.
* Don't add a series to `projection` usage until its rules have been checked against a live market (see docs/data-sources.md).
