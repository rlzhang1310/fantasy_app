# Architecture

```
Kalshi public API ───────┐
Polymarket Gamma/CLOB ───┤                        ┌─ snapshots (immutable, zlib JSON) ─┐
ProphetX affiliate API ──┼─► refresh.py ─► SQLite ┤                                    ├─► api.py ─► React UI
nflverse CSVs ───────────┤   (one writer)         └─ published (pointer per game) ─────┘   (read-only)
                         └─ record/replay fixture
```

* **`refresh.py`** is the only writer. One run loads the schedule, roster and pregame-only
  historical priors (`sources/nflverse.py`, `projections/historical.py`). It lists open
  events for every registered series, normalises them into contracts, fetches orderbooks,
  stores every quote observation, builds one snapshot per pregame game, and publishes all
  of them in one transaction. Polymarket props are collected in the same run (`venues.py`).
  A failure there is recorded in `source_status` and leaves the Kalshi-only result. Thresholds
  where the venues cross are rechecked and settled by depth before the snapshots are built
  (docs/pricing.md, section 7). ProphetX (only with `PROPHETX_API_KEY`) is collected next, layered
  on top of Kalshi + Polymarket, and its conflicts are rechecked and decided the same way. Games that kicked off are frozen. If a started game was
  never captured, it is reconstructed from candlesticks that close at or before kickoff.
* **`api.py`** reads only published snapshots and scores them on request for the chosen
  platform and reception. Every view calls the same `/api/projections` rows, so a player
  has the same number in Games, Teams and Rankings, and `/api/subject` re-scores the
  same stored components for the detail panel.
* **Frontend** (`frontend/src`): `state.ts` keeps view, week, platform, reception, position,
  game, team and selected subject in the URL (platform and reception are also kept in
  localStorage). All three views render `ProjectionsTable` and open `DetailPanel`.

## Tracing one real contract

This trace uses the 2026-12-04 refresh of `2026_13_CIN_CLE` (Bengals @ Browns, Sunday 1:00 PM ET).

1. **Ingestion.** `KalshiClient.open_events("KXNFLPASSYDS")` lists event
   `KXNFLPASSYDS-26DEC06CINCLE`. One of its markets is
   `KXNFLPASSYDS-26DEC06CINCLE-CLESSANDERS2-150`, which has `strike_type: greater`,
   `floor_strike: 149.5` and `yes_sub_title: "Shedeur Sanders: 150+"`.
2. **Normalisation** (`markets/normalize.py`). It becomes a `Contract` with stat `pass_yds`,
   subject `player`, team `CLE`, operator `>`, threshold `149.5`, settlement
   `player_prop_fair_price_if_no_play` and usage `projection`.
   `refresh.resolve_identities` maps "Shedeur Sanders" + CLE to nflverse ID `00-0040668`
   (row in `player_aliases`). Row: `contracts`.
3. **Quote.** `KalshiClient.orderbooks` returns the `orderbook_fp`. `Quote.from_orderbook`
   takes the best YES bid **0.6700** and the best NO bid 0.3000, so the YES ask is
   **1 − 0.30 = 0.7000**. The quote is stored as a `quote_observations` row with its
   time and source.

   **Second venue** (`venues.py`, `markets/polymarket.py`). The same refresh fetches the Gamma
   event `nfl-cin-cle-2026-12-06-player-props`. Market `7511378` "Shedeur Sanders: Passing Yards
   O/U 149.5" becomes a `Contract` with ticker `PM-7511378`, venue `polymarket`, stat `pass_yds`
   and threshold `149.5` (the same threshold as Kalshi's 150+). Its settlement is
   `pm_player_prop_dnp_resolves_no` (Under if the player doesn't play), so its relation is `lower_bound`.
   In the 2026-12-05 capture (`tests/fixtures/polymarket/`; the Kalshi numbers above are from the
   day before) its Gamma quote is Over 0.58–0.70, stored in `quote_observations` with source
   `polymarket_gamma`.
4. **Ladder** (`projections/context.py` → `markets/ladder.py`). `GameContext._combine_venues`
   first combines each threshold across venues (`markets/combine.py`). Set against the Kalshi quote above,
   the Polymarket bid at 150+ (58¢) is below Kalshi's (67¢), and a `lower_bound` ask is never used, so the outcome is
   `unchanged` and the point stays 67–70¢. Both quotes are kept on the point (`venues`) for the
   detail panel. Then `GameContext.select` gathers
   the nine CLE/Sanders passing-yards thresholds that share an equivalence key, and
   `build_ladder` computes coherent bounds. Every quote is informative (spread ≤ 10¢), so each
   anchor is its midpoint: 150+ = 68.5%, 175+ = 53.5% and so on. `Curve.fit` adds the normal
   lower tail and the exponential upper tail. `expectation()` gives **181.9 yards**, which
   splits into 46.8 from quoted spans and 135.1 from below the lowest strike, which is the
   lower-tail assumption. Ladder key: `CLE:00-0040668:pass_yds`.
5. **Snapshot** (`projections/engine.py`, `offense.project_player`). The subject `00-0040668`
   gets components `pass_yds`, `pass_td`, `pass_int`, `rush_yds` and `td` from markets, plus
   `two_pt` and `fumbles_lost` from history. The snapshot is stored compressed in
   `snapshots` and pointed to by `published`.
6. **API.** `/api/projections?game_id=2026_13_CIN_CLE&platform=espn&reception=ppr` scores
   the components with `projections/scoring.py`. Passing yards contribute 181.9 × 0.04 = **7.28**.
   The total is **13.08** with a range from quotes of 12.68–13.47.
   `/api/subject?...&subject_id=00-0040668` returns the same 13.08, every contribution,
   and the ladder with each threshold's bid, ask, bounds, estimate and label.
7. **UI.** Games → CIN @ CLE shows Shedeur Sanders at 13.1. Clicking the row opens the
   detail panel, and the "Passing yards" chart plots those bid–ask bars, the fitted curve
   (dashed in the tails) and the threshold table.

Run it yourself: see "Trace one real matchup" in the README.

* **League import** (`league/`, `league_api.py`) runs on request, not in the refresh process.
  Provider adapters turn Sleeper/ESPN/Yahoo responses into one `ImportedLeague`.
  `league/scoring.py` translates rules into a `ScoringPreset` plus coverage gaps, and
  `league/store.py` stores leagues, teams, per-week lineups and the season schedule
  (owner = browser session). `league/scoreboard.py` lists a week's pairings and opens one;
  `league/matchup.py` reads published snapshots, stored actuals and lineups, and simulates the
  matchup. It never writes snapshots. After an import, `league_api` fetches the rest of the
  season's schedule in a background thread (one per league at a time).
* **Actual results** (`results/`) are written by the refresh (`refresh_actuals`) and read by
  both the general views (result sentence, percentile) and the matchup.

## Snapshot ownership and freezing

| Table | Owner | Notes |
|---|---|---|
| `refresh_runs`, `source_status`, `meta` | refresh | every run, success or failure |
| `games`, `markets`, `contracts`, `player_aliases` | refresh | upserted, keyed by stable IDs |
| `quote_observations` | refresh | append-only, `UNIQUE(ticker, observed_at, source)` so retries are safe |
| `quote_conflicts` | refresh | one row per cross (Polymarket or ProphetX, `other_venue`): quotes, depths, winner, basis, discarded bound |
| `inputs` | refresh | priors and rosters by content hash, so any snapshot can be reproduced (`venue_report` rebuilds from them) |
| `snapshots` | refresh | immutable, with model, estimation and priors versions |
| `published` | refresh | one row per game. `frozen=1` after kickoff, and frozen rows are never moved |
| `actuals`, `actual_revisions` | refresh | official stat lines by `(game_id, subject_id)`; content hash, revision per correction |
| `leagues`, `league_teams`, `league_lineups` | league import (API) | per browser session; a week's lineup is `locked` once its games are final |
| `league_matchups`, `league_weeks` | league import/sync (API, background backfill) | one row per pairing per week, upserted by the provider's stable key with a revision; a locked week keeps its pairings; per-week fetch status and last error |
| `oauth_tokens`, `oauth_states` | Yahoo OAuth (API) | server-side only |

* A refresh holds a lock file next to the database (`data/fantasy.lock`, stale after 30 min), so two refreshes never interleave.
* `storage.publish` inserts the new snapshots and moves the pointers in one SQLite
  transaction. Unchanged payloads only touch `published_at`.
* `freeze_started_games` runs first in every refresh. Freeze timing is set by
  `[snapshot] freeze_minutes_before_kickoff` (0 = at kickoff).
* The quote guard is in `QuoteBook`, which drops any observation at or after kickoff.
  Backfill stamps a candle's close one second before the candle's end, so the candle
  ending at kickoff is the last pregame state.

## Where to add things

* **A stat or series.** Register it in `markets/series.py` with its usage, settlement and
  subject. If it's a new stat, add a `curve_spec` branch in `projections/context.py`, a
  component in `projections/components.py`, its projection in `offense.py`, `kicker.py` or
  `dst.py`, and a scoring weight in `projections/scoring.py` plus each `config/scoring/*.toml`.
  Then document it in `docs/data-sources.md`.
* **Another venue.** Add a client with the `PropSource` shape (`sources/polymarket.py`) and a
  normaliser that emits `Contract`s with `venue` and `venue_ref` set and quotes for the YES side.
  Map each settlement class to a relation in `config/estimation.toml` (`equivalent`,
  `lower_bound` or `separate`, after checking live rules). Collect it in `venues.py`.
  `markets/combine.py` needs no change. Document it in `docs/data-sources.md`.
* **A scoring preset.** Add `config/scoring/<name>.toml` with sources, `version` and
  `verified_on`. Register the key and label in `config.PLATFORMS`/`PLATFORM_LABELS` and in
  `frontend/src/components/Controls.tsx`, and add boundary tests in `tests/test_scoring.py`.
* **A filter.** Add it to `AppState`/`parseState`/`toSearch` in `frontend/src/state.ts` so it
  survives view changes and reloads. Add the control to `components/Controls.tsx` and
  apply it in each view, or as a query parameter in `api.projections` if it narrows server data.
