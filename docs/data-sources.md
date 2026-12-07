# Data sources

## Kalshi (public market data)

* Base URL `https://api.elections.kalshi.com/trade-api/v2`, which can be overridden with
  `KALSHI_BASE_URL`. No authentication. Throttled to about 14 requests/s, with exponential
  backoff on 429/5xx.
* Endpoints used: `GET /events?series_ticker=…&status=open&with_nested_markets=true`
  (paginated), `GET /events/{ticker}`, `GET /markets/orderbooks?tickers=…` (batches of 100),
  and `GET /markets/candlesticks` (pregame backfill only).
* One refresh of a full week takes about 97 requests.

### Series used (each checked against live week-13 2026 markets on 2026-12-04)

| Series | Stat | Subject | Usage | Live contracts (wk 13) |
|---|---|---|---|---|
| KXNFLPASSYDS | passing yards | player | projection | 241 |
| KXNFLPASSTDS | passing TDs | player | projection | 110 |
| KXNFLPASSINT | interceptions thrown | player | projection (and opposing D/ST INTs) | 75 |
| KXNFLRSHYDS | rushing yards | player | projection | 616 |
| KXNFLRECYDS | receiving yards | player | projection | 1,527 |
| KXNFLREC | receptions | player | projection | 872 |
| KXNFLTD | non-passing TDs; D/ST TDs for D/ST subjects | player / D/ST | projection | 598 |
| KXNFLFG | team field goals made | team | projection (kickers) | 104 |
| KXNFLTEAMSACK | team sacks | team | projection (D/ST) | 130 |
| KXNFLTEAMTOTAL | team points | team | projection (D/ST points allowed, kicker PATs) | 385 |
| KXNFLTEAMYDS | team total net yards | team | projection (ESPN yards allowed) | 130 |
| KXNFLSFTY | safety in game | game | projection (D/ST safeties) | 13 |
| KXNFLRRYDS | rush + receiving yards | player | diagnostic, never added (overlaps) | 101 |
| KXNFLDSTTD | either team D/ST TD | game | diagnostic (per-team KXNFLTD used) | 13 |
| KXNFLFFPTS | fantasy points over x | player / D/ST | comparison, weight 0 | 130 |
| KXNFLFFPTSLADDER | fantasy points (scalar) | player | comparison, weight 0 | 53 |
| *PROT variants (7 series) | same stats | player | excluded | 3,987 |

The expanded week-13 listing produced no unmapped contracts: every contract was used or
excluded on purpose (`/api/unmapped` lists any that weren't).

**Known by name only (not used):** season-long and weekly-leader fantasy series
(`KXNFLFFPTSSEASON`, `KXNFLFFWEEKTOP`, `KXNFLFFLEADER`, `KXNFLFFH2H` and others in
`markets/series.py::SEASON_OR_LEADER`). They are excluded by design because they are not
single-game comparisons. They are not queried, and their rules were not checked against
live markets.

### Settlement nuances

* **Player props** (`player_prop_fair_price_if_no_play`). If the player doesn't play, the
  market resolves at a fair price, so the quotes are conditional on playing. Our projections
  are therefore "if he plays". Overtime counts.
* **Protected variants** (`*PROT`) settle differently when a player exits after halftime. They
  are a different random variable and are always excluded.
* **Partial-game markets** (quarter or half in the rules) are excluded.
* **Strikes.** `strike_type: greater` with `floor_strike: 149.5` means "150+". A
  `greater_or_equal` strike `v` on an integer stat is stored as `> v − 0.5`. If a title
  disagrees with its strike, a note is recorded and the strike wins.
* **KXNFLTEAMSACK.** Sacks on two-point tries do not count.
* **KXNFLTEAMYDS.** Official total net yards, with sack yardage already subtracted.
* **KXNFLFFPTS / LADDER.** Sleeper default full-PPR, overtime included, did-not-play = 0. The rules
  text is also the source for our Sleeper preset values.

### IDs

* Event `KXNFLFG-26DEC06CINCLE` decodes to series, game date (ET) and away/home Kalshi codes
  (`markets/normalize.py::parse_event`). Kalshi codes like `LAR` and `JAC` map to nflverse
  IDs (`LA`, `JAX`) in `sources/teams.py`.
* Game ID: nflverse `2026_13_CIN_CLE`. Contracts carry `game_key` `2026-12-06:CIN@CLE`.
* Players: Kalshi `custom_strike.football_player` UUID plus display name. These are resolved
  to the nflverse `gsis_id` by exact name + team, then initial + last name + team, then
  unique name. Resolutions are stored in `player_aliases`. Team UUIDs are learned from
  team-level market titles.
* D/ST: `DST_<TEAM>`. Kicker: the kicker's `gsis_id`, or `K_<TEAM>` if unknown.

## Polymarket (public market data, second venue)

* Gamma `https://gamma-api.polymarket.com` (`POLYMARKET_GAMMA_URL`) and CLOB
  `https://clob.polymarket.com` (`POLYMARKET_CLOB_URL`). No authentication and no orders.
  User-Agent `fantasy-readonly/0.1`. Set `FANTASY_POLYMARKET=0` (or
  `[venues] polymarket_enabled = false`) to turn it off.
* Endpoints: `GET /sports` (NFL metadata), `GET /events/slug/{slug}` (one game's props), and
  `POST /books` (CLOB books, batches of 100, fetched only to recheck a cross). All returned
  HTTP 200 from this runtime on 2026-12-05. A refresh of 13 games takes about 14 requests.
* **Slug** `nfl-{away}-{home}-{date}-player-props`. Teams are nflverse codes in lower case, and
  the date is kickoff's **UTC** date, so an 8:20 PM ET Sunday game carries Monday's date. The
  ET date is tried second. Every candidate is validated: teams, start within 12 h of kickoff,
  and not closed.
* **Markets** used, by `sportsMarketType`: `passing_yards`, `passing_touchdowns`,
  `rushing_yards`, `receiving_yards`, `receptions`, `anytime_touchdowns`, `two_plus_touchdowns`.
  Other types (for example `longest_reception`) and partial-game markets are excluded with a
  reason. Outcomes are `["Over","Under"]` or `["Yes","No"]`. Gamma's `bestBid`/`bestAsk`
  belong to the first token and are converted to the Over/Yes side. A missing side (`bestAsk` 1
  or absent, `bestBid` absent) stays missing.
* **Settlement** (live rules, 2026-12-05): full game with overtime included. An inactive or
  non-playing player resolves **Under/No** (Kalshi: fair price). TD markets count only rushing
  and receiving TDs (Kalshi also counts return TDs). Post-game stat corrections don't count.
  These differences make Polymarket a lower bound on Kalshi, so only its bids are used
  (pricing.md, section 7).
* **IDs.** Ticker `PM-{market id}` and series `PM:{sportsMarketType}`. Market ID, slug,
  question, line and the Over token are stored in `contracts.venue_ref`, and quotes are in
  `quote_observations` (source `polymarket_gamma` or `polymarket_clob`). Players resolve to
  nflverse IDs by name plus the team in the market icon (`.../nfl-player-props/cle-…png`).
* **Coverage (2026-12-05).** Props events existed for 13 of 13 games, with 2,305 contracts
  (2,262 with a usable quote, all mapped). Polymarket lists the same players as Kalshi plus a
  few low-volume ones. Polymarket has a market for a missing required stat on 8 of 88
  incomplete players, but a ladder isn't created from Polymarket alone (pricing.md, section 7),
  so the completeness gain is zero.
* Live refreshes record `polymarket.json.gz` next to the Kalshi capture, and replays use it.
  Candlestick backfill is Kalshi-only.

## ProphetX (Affiliate Market Data API, third venue)

Sources (read 2026-12-05):
- [Market data integration](https://docs.prophetx.co/docs/market-data-integration)
- [Direct-link market catalog](https://docs.prophetx.co/docs/direct-link-market-catalog)
- [CFTC filing, NFL Football Player Statistic Contracts, 2026-08-04](https://www.cftc.gov/filings/orgrules/rules08042613795.pdf)
- [Football rules](https://prophethelp.zendesk.com/hc/en-us/articles/45512124637841-Football-Rules): returned HTTP 403 to
  automated reads, so the settlement facts below come from the CFTC filing.

* **Access.** Production `https://cash.api.prophetx.co/partner`; sandbox
  `https://api.sandbox.prophetx.dev/partner` (`PROPHETX_ENV=sandbox`, or set `PROPHETX_BASE_URL`).
  * **Key:** the raw key goes in the `Authorization` header, with no `Bearer` prefix and no login
    flow. Keys come from ProphetX support. Set `PROPHETX_API_KEY` in the server's environment only.
    It is never sent to the browser, logged, recorded in a capture or cached.
  * **Off switches:** without a key, or with `FANTASY_PROPHETX=0` or
    `[venues.prophetx] enabled = false`, ProphetX is skipped and the reason is shown.
* **Endpoints.**
  * Discovery: `GET /affiliate/get_tournaments?has_active_events=true` (NFL tournaments by name,
    NCAA excluded) and `GET /affiliate/get_sport_events?tournament_id=…`. The result is cached in
    `data/cache/prophetx/discovery.json` for `discovery_ttl_seconds` (6 h).
  * Quotes: `GET /v4/affiliate/get_multiple_markets?event_ids=…&get_all_market=true` once per refresh,
    65 events per call, fetched again only to recheck a conflict. Never cached.
  * Diagnostics: `GET /v4/affiliate/get_markets?event_id=…&get_all_market=true`
    (`ProphetXClient.markets`).
  * `market_types` is never sent, because it would drop props.
  * 429 and 5xx back off exponentially. 401/403 is not retried.
* **Response shape.** `{"data": …}`.
  * The batch is keyed by event ID; a flat list carrying `event_id` is also accepted.
  * In v4 `selections` is nested arrays, flattened here. Each selection gives `name` (Over/Under),
    `strike`, `strike_id`, `price` (American odds), `quantity`, and optional
    `adjusted_maker_price` / `adjusted_taker_price`.
  * Events are matched to our games by both clubs (competitor names or abbreviations) and a start
    time within 12 h of kickoff.
  * Props have no documented player field. The player comes from an explicit player field if one
    is present, otherwise from the market title ("Chase Brown Total Rushing Yards"), otherwise from
    the selection names. It is matched to the roster within the game's two teams. A name matching
    both teams, or selection names that disagree, is excluded as ambiguous.
* **IDs.**
  * Ticker `PX-{market id}-{strike}`; series `PX:{sub_type}`.
  * `contracts.venue_ref` keeps the market and event IDs, the strike, the Over and Under `strike_id`s
    and the fee-adjusted prices (display only).
  * Quotes are stored with source `prophetx`, and with `prophetx_withdrawn` when a recheck's
    successful snapshot no longer lists a line.
* **Freshness.**
  * Only the current run's successful snapshot is used. A failed fetch adds nothing and never
    re-stamps an older quote. A line the snapshot no longer lists is not used.
  * The usual staleness limit and kickoff cutoff apply, so started games stay frozen.
* **Settlement** (CFTC filing, Appendix A-1):
  * The player must be active and take at least one snap, otherwise the contract is void (I.1).
  * Overtime counts (A). Official NFL statistics, with corrections within 48 h (I).
  * The contract pays $1.00 per in-the-money contract, with a $0.01 tick.
  * "Passing touchdowns" credit the receiver (I.6), which is one reason TDs are not ingested yet.
  * Whole-number strikes: the player-stat terms say "over N" and the totals rule voids at exactly N.
    We treat them as pushable and exclude them.
* **Not confirmed without a production response.**
  * How player props name the player.
  * Whether alternate lines come as several strikes in one market or as several markets.
  * The unit of `quantity`, so depth comparison is off until it is confirmed (pricing.md, section 7).
* **Live check.** With a key set, run
  `python -m fantasy.refresh record --out data/fixtures/prophetx_check`, then
  `python -m fantasy.venue_report --db data/fantasy.db`. The capture includes `prophetx.json.gz`
  (responses only).

## nflverse (historical and roster inputs)

| Input | URL | Cache |
|---|---|---|
| Schedule (kickoffs, scores) | `github.com/nflverse/nfldata/raw/master/data/games.csv` | 6 h |
| Weekly rosters | `nflverse-data/releases/download/weekly_rosters/roster_weekly_{season}.csv` | 12 h |
| Player weekly stats | `…/stats_player/stats_player_week_{season}.csv` | 24 h |
| Team weekly stats | `…/stats_team/stats_team_week_{season}.csv` | 24 h |

Files are cached in `data/cache/nflverse`. If a download fails, the stale cached copy is used
and the problem is reported in `source_status` and the site banner. Priors use only games
**before** the target week (`projections/historical.py`). They are stored by content hash
in `inputs`, so any snapshot can be recomputed.

Historical inputs used: two-point conversions and lost fumbles per player (shrunk to position
means), negative-yardage means, the made-FG distance mix and accuracy, PAT choice and success,
team TDs per game, D/ST TD rates and the defensive share, fumble recoveries, forced fumbles,
blocked kicks, yards per sack, the net-yards mean and sd, and the empirical team-score pmf
(2021 onward).

### Actual results (nflverse)

The same weekly player and team stat files supply **official stat lines** for finished games
(`results/actuals.py`, `python -m fantasy.refresh actuals`). Offense: yards, receptions, TDs
(rushing + receiving + special-teams + fumble-recovery), two-point conversions and fumbles lost
(`fumbles_lost_total`, which also covers fumbles on returns and after turnovers).
Kickers: made-FG distances from `fg_made_list` plus misses and PATs, where a blocked kick counts
as a miss (nflverse keeps `fg_blocked` and `pat_blocked` apart from `*_missed`); a `K_<TEAM>`
alias line covers kickers projected by team. D/ST: sacks, INTs, recoveries, defensive,
special-teams and fumble-return TDs (`fumble_recovery_tds` is not part of `def_tds`), and
points allowed (scoreboard and chargeable: opponent score minus 6 × opponent defensive and
fumble-return TDs) plus yards allowed (opponent passing − sack yards + rushing).
**nflverse stores `sack_yards_lost` as a negative number**; `sources/nflverse.sack_yards` takes
its magnitude, so sack yardage is subtracted, not added (the same helper feeds the historical
yards-per-sack and net-yards priors). With these definitions, re-scoring every starter of a real
ESPN league (weeks 1–12, 1,073 starters) reproduces ESPN's official points exactly.
Lines are stored by content hash, so a re-run changes nothing and a stat correction adds a revision.

## League providers (read-only)

| Provider | Endpoint | Auth |
|---|---|---|
| Sleeper | `api.sleeper.app/v1` (`/user`, `/user/{id}/leagues/nfl/{season}`, `/league/{id}`, `/rosters`, `/users`, `/matchups/{week}`, `/state/nfl`, `/players/nfl`) | none; players directory cached daily in `data/cache/sleeper` |
| ESPN | `lm-api-reads.fantasy.espn.com/apis/v3/games/ffl/seasons/{season}/segments/0/leagues/{id}` (views mSettings, mTeam, mBoxscore, mMatchupScore) | none for public leagues; private → snapshot upload |
| Yahoo | `fantasysports.yahooapis.com/fantasy/v2` | OAuth 2.0, scope `fspt-r`, server-side tokens |

Sleeper facts checked on the live API (2026-12-05): its players directory has no `gsis_id`
for most players, so mapping uses name + team + position against nflverse rosters. It
reports `0.0` for a starter whose game hasn't started (we treat that as not yet played).
`custom_points` overrides `points`. `starters` align with the non-bench `roster_positions`,
and `"0"` marks an empty slot. ESPN and Yahoo are fixture-tested only. See
[leagues.md](leagues.md).

## NFL game clock (ESPN public scoreboard)

`https://site.api.espn.com/apis/site/v2/sports/football/nfl/scoreboard?seasontype=2&week={week}&dates={season}`
(postseason: `seasontype=3`, week 1 wild card, 2 divisional, 3 conference, 5 Super Bowl). No key. Used only for
live game progress in My League (`results/live.py`), never for prices or stat lines. Fields read per event:
`competitions[0].status.type.state` (`pre`/`in`/`post`), `status.type.name` (`STATUS_IN_PROGRESS`,
`STATUS_HALFTIME`, `STATUS_END_PERIOD`, `STATUS_FINAL`), `status.period`, `status.clock` (seconds left in the
period), `status.displayClock`, and each competitor's `homeAway`, `team.abbreviation` (mapped through
`sources/teams.ALIASES`: WSH→WAS, LAR→LA, JAC→JAX) and `score`. Checked against the live feed on 2026-12-06.
Fetched only while a game of the week may be live, at most every `[live] clock_ttl_seconds`; off for a
recorded-fixture server and with `FANTASY_LIVE_CLOCK=0`. Status in `source_status` as `nfl_clock`.

## Coverage gaps (current)

* **Backup QBs.** Opposing-passer INTs cover only the passer with the most passing-yards markets.
* **Return TDs** for individual players are included only through `KXNFLTD`. Kick and punt return
  yardage isn't scored (not in default presets).
* **Two-point conversions, fumbles lost, fumble recoveries, forced fumbles and blocked kicks** have
  no markets. They come from history and are labelled historical.
* **Team yards and sacks** markets are often very wide early in the week. Those ladders fall back to
  the historical prior clipped into the quote bounds (flag `prior_within_bounds`).
* Players with props in only some stats are shown below the ranked table as incomplete, with their
  missing stats listed.
* **Candlestick backfill** only recovers markets that had a candle in the final pregame hour. Thin
  markets with no candles stay missing for a backfilled game.
