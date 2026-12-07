# My League: import, weekly scoreboard, matchup simulation, actual results

The **My League** tab imports one of your fantasy leagues and shows it as a weekly
scoreboard: every matchup of the selected week, with your own matchup pinned first and
opened by default. Any other matchup opens in one click, with both lineups, the team
distributions, the margin chart and the win probabilities. The pregame forecast and the
actual score stay separate records once games finish. The Games, Teams and Rankings views are
unchanged and keep their own platform/reception controls.

## Fastest path

1. Start the site (README → "Run with live data").
2. Open **My League**, leave **Sleeper** selected, type your Sleeper **username**, press **Import**.
3. If you have one 2026 NFL league it imports straight away and finds your team; with several,
   pick the league. You're asked for your team only when it can't be identified.

The league and team are remembered per browser (an `fsid` cookie on the server side plus
`localStorage`), so the next visit opens the current week's scoreboard on your matchup.

## The weekly scoreboard

* **Header**: league selector (when you've imported more than one), previous/next week
  buttons, week selector, **My matchup** shortcut, **Refresh** (or **Re-import to update** for
  an imported snapshot) and the last successful sync time.
* **Desktop**: the week's matchups on the left, the open matchup on the right. **Mobile**
  (≤ 760 px): the list collapses into a **Week matchups** picker above the detail (★ marks
  yours).
* **Order**: your matchup first, then the host's order. The order doesn't change as scores
  move.
* **Changing weeks while viewing another team** follows that team: the next week opens
  that team's matchup, not yours. **My matchup** returns to yours.
* **Row summary**, by state:

  | State | Row shows |
  |---|---|
  | Before kickoff, projections ready | `Projected 112.4–108.9` |
  | Games in progress | actual points first: `54.2–61.0 · projected 118.1–120.3` |
  | Every game final | the official final: `Final 121.36–117.02` |
  | Lineups set, no Kalshi markets yet | team names + `Projections pending (7 of 18 starters)` |
  | Host hasn't released lineups for the week | team names + `Lineup pending (Team C)` |
  | Playoff slot not decided | the known team vs **Winner of Quarterfinal 2** / **Opponent TBD** |
  | Confirmed bye | `Bye week` (distinct from an unknown opponent) |

* **Detail**: margins are named, e.g. "Team C by 3.2" (never a bare signed number), and the
  chart says which side of zero is which team. Coverage reads "7 of 9 starters projected"
  and the gaps are listed. Whether the win probability is published follows the usual
  coverage rule (below): totals and margin are shown only when every starter on both sides
  has a forecast.

### When matchups become visible

A pairing appears as soon as the **host publishes it**, independent of lineups and
Kalshi props. Lineups, actual scores and projections attach to the same row later, so the
row's identity never changes and missing player data never hides a pairing.

| Provider | Future regular-season weeks | Playoffs |
|---|---|---|
| Sleeper | all remaining weeks, from `/matchups/{week}` (`matchup_id`) | from `/winners_bracket` and `/losers_bracket`. Before the playoffs start the bracket's seeds are provisional, so unknown slots show "Winner of Semifinal 1" / "Opponent TBD"; seeds and first-round byes appear once the playoffs begin |
| ESPN | the full season schedule comes with every response | entries per matchup period; a bye is an entry with no away team. Undecided slots are simply not in the schedule until ESPN creates them |
| Yahoo | `scoreboard;week=N` per week | the week's scoreboard once Yahoo publishes it (`is_playoffs`, `is_consolation`). No placeholders or byes are listed |
| Imported snapshot | whatever the snapshot contains (`matchup_id` groups, plus an optional `schedule` block) | same |

Kalshi props usually appear a few days before each game, so a future week typically shows
**Projections pending** until then.

### How refresh works

* **Import** fetches the current week first and returns. A background job then fetches the
  rest of the season's schedule (one at a time per league; repeated triggers are ignored
  while it runs). Leagues imported before the scoreboard existed get the same backfill on
  their next sync.
* **Opening a week** shows the stored rows immediately and refreshes that week if it is
  stale. A week never fetched is fetched on the spot.
* **Staleness**:
  * current week, next week, or a week the host hadn't published: 10 minutes;
  * a week with an unresolved playoff slot, once the preceding week is final: 10 minutes;
  * other future weeks: 6 hours (catches commissioner schedule edits);
  * past weeks that are final: never refreshed automatically;
  * **while a game of the week may be live: 60 seconds** (`[live] league_live_ttl_seconds`), see
    [Live scoring](#live-scoring).
* **Sync** (the header's **Refresh**) fetches the
  previous, current and next week plus any week never fetched.
* **Updates in place.** Rows are keyed by the provider's stable ID (Sleeper `matchup_id` or
  bracket match, ESPN matchup ID, Yahoo team pair). A refetch updates the row and bumps its
  revision; repeated or overlapping refreshes never duplicate rows. A pairing the host
  removed (commissioner edit) is removed, except in a locked week.
* **Failures**: "**Schedule not published**" means the host answered and has nothing for
  that week yet. "**Sync failed**" means the request failed; the stored schedule stays and
  the error and time are shown. An empty answer for a week that was already published is
  treated as transient and doesn't wipe it.
* **Snapshots** never refresh. The header shows the snapshot's import time and a
  **Re-import to update** action.

### Playoffs and multi-week matchups

* Placeholders resolve in place: the same row goes from "Winner of Quarterfinal 2" to the
  team once the quarterfinal is final.
* A matchup spanning two weeks (Sleeper `playoff_round_type` 1 or 2, ESPN matchup periods
  covering several scoring periods) opens from **both** weeks. The detail shows which leg
  is selected, a per-leg table, and the cumulative score: 110–100 in week 1 plus 20–25 so far
  in week 2 shows 130–125. It's final only when both legs are final.
* Historical weeks keep the starters and scores that were stored when they locked.

## Providers

| Provider | How you connect | What it can read | Status |
|---|---|---|---|
| **Sleeper** | Username, league URL or league ID. No sign-in (Sleeper's API is public and read-only). | League settings and scoring, rosters, every week's matchups and starters, per-player points including commissioner `custom_points` | **Verified against the live API** (2026-12-05) |
| **ESPN (public league)** | League URL (`…?leagueId=…&seasonId=…&teamId=…`) or league ID. | Settings, scoring, teams, weekly lineups and box-score points (`lm-api-reads.fantasy.espn.com`, read-only) | Fixture-tested |
| **ESPN (private league)** | **Imported snapshot**, see below. The app never asks for your ESPN password or cookies. | Whatever the snapshot contains | Fixture-tested |
| **Yahoo** | Read-only OAuth ("Connect Yahoo"), then pick the league. | Leagues you own a team in, scoring, rosters per week, points | Fixture-tested (needs your own Yahoo app keys) |

Pasting a URL selects the provider automatically (`sleeper.com`, `espn.com`,
`fantasysports.yahoo.com`). A bare username or ID uses the selected provider.

### Yahoo setup (server-side)

1. Create an app at <https://developer.yahoo.com/apps/create/>. Choose **API permissions →
   Fantasy Sports → Read**.
2. Redirect URI: `https://<your-host>/api/yahoo/callback` (Yahoo requires https), **or**
   `oob` when running locally. With `oob`, Yahoo shows a code, and you paste it into the
   import panel.
3. Set these where the API runs (never in the frontend):

   ```bash
   YAHOO_CLIENT_ID=...  YAHOO_CLIENT_SECRET=...  YAHOO_REDIRECT_URI=https://<your-host>/api/yahoo/callback   # or omit for oob
   ```

Tokens are kept in the database (`oauth_tokens`), scoped to the browser session, and
refreshed automatically. The only scope requested is `fspt-r` (read).

### ESPN private leagues: imported snapshot

A private league answers 401 to unauthenticated reads. Instead of collecting
credentials, the import panel offers a snapshot. Either option works:

* **Raw ESPN JSON.** While signed in to ESPN in your browser, open the league API URL the panel
  shows. It has the form
  `https://lm-api-reads.fantasy.espn.com/apis/v3/games/ffl/seasons/2026/segments/0/leagues/<id>?view=mSettings&view=mTeam&view=mBoxscore&view=mMatchupScore&scoringPeriodId=<week>`.
  Save the page as a `.json` file and upload it. The file covers one week, so re-import it to
  add or update weeks.
* **Documented format** `fantasy-league-snapshot/1`. Download the example from the panel, or
  from `GET /api/leagues/snapshot-example`
  ([docs/examples/league-snapshot.example.json](examples/league-snapshot.example.json)). Fields:
  * `scoring` uses the canonical keys below, plus `points_allowed`/`yards_allowed` brackets
    given as `[lo, hi, points]`.
  * `roster_slots` and `teams` describe the league.
  * `weeks.{n}[]` lists each team's `starters`, as `{slot, name, position, nfl_team, points}`
    or `{slot, empty: true}`.
  * `my_team_id` and `precision` are optional.

Snapshots are labelled **Imported snapshot** everywhere. They don't refresh by themselves;
the **Re-import snapshot** button replaces them.

## What is imported

Season, scoring rules, roster slots, teams and owners, the user's team, the opponent each
week, and each week's starters with provider points (`league/store.py`, tables `leagues`,
`league_teams`, `league_lineups`), and the season schedule (`league_matchups`, one row per
pairing per week, plus per-week fetch state in `league_weeks`). Refreshes follow the policy
above. Yahoo rosters are read only up to next week during import; later weeks get their
lineups when opened or synced.

**Player identity.** Provider players are mapped to the projection IDs (nflverse `gsis_id`,
`DST_<TEAM>`, `K_<TEAM>`) by gsis ID when the provider has one. Otherwise the mapping uses
name, position and NFL team against the season roster (`league/identity.py`). A starter
that can't be mapped is a coverage gap (below), never a silent zero.

**Locked lineups.** Once every NFL game of a week is final, that week's lineup is locked: later
imports may update points (stat corrections), but never which players started. A trade on
Tuesday can't rewrite last week.

## League scoring

Rules are translated into the same scoring engine as the general views
(`league/scoring.py → ScoringPreset`). That includes:

* per-position reception points (TE premium);
* yardage bonuses (`bonus_rec_yd_100`);
* FG distance buckets;
* points-allowed and yards-allowed brackets;
* the league's decimal precision.

Rules the engine can't project (for example per-completion or per-first-down points, or a
rush TD worth something different from a receiving TD) are listed in the UI.
A rule is **material** when its expected impact for a position is at least 0.5 points a
game: its value times typical volume. If a material rule applies to one of the starters,
the matchup still shows score ranges, but the **win probability is withheld** rather than
shown with a silent bias. IDP and other rules for positions not on the roster are ignored.

Some rules are known rare events with no market and a negligible pregame effect. These add
0 to the forecast and are listed as scoring notes, not gaps. Actual scores still include them
through the provider's points. The list is `KNOWN_RARE` in `league/scoring.py`, matched on
exact weight. Currently it holds ESPN `espn_stat_206 = 2` (two-point conversion return) and
`espn_stat_209 = 1` (one-point safety). The same stat at any other weight is treated as an
unknown rule.

**ESPN D/ST rules.** ESPN usually stores team-defense values (sacks, INTs, fumble recoveries,
points- and yards-allowed tiers) as a D/ST override (`pointsOverrides["16"]`) with `points` 0.
The importer reads the override, and ESPN leagues re-read their stored ESPN rules on every
calculation, so a parser fix reaches already-imported leagues without a re-import.

## Matchup simulation

`league/matchup.py`, 20,000 draws per matchup:

* Each draw samples one fantasy score for every unresolved starter from that player's
  points distribution, using league scoring. The distribution is the naive
  independent-components convolution described in [scoring.md](scoring.md). Team = sum of
  starters; margin = mine − theirs.
* Reported: team means, medians and 10th–90th percentiles; the margin's mean, percentiles
  and histogram (the zero line marks a tie); win, tie and loss probabilities. Scores are
  rounded to the league's precision before the tie comparison.
* Each starter counts once, whichever slot it fills (FLEX, SuperFlex). Bench and IR are
  excluded, and an empty slot scores 0. A starter with no forecast is a coverage gap, which
  withholds the win probability. A bye scores 0.
* **Independence assumption.** Players are drawn independently. Real outcomes are
  correlated: a QB and his receivers score together, and a D/ST suffers when the opposing
  offense booms. The shown ranges are therefore too narrow, and stacked lineups are more
  volatile than shown. The UI says so.
* Deterministic: the seed comes from the inputs (league, week, lineups, snapshot versions,
  actual revisions, game states) and each player's identity. Results are cached under that
  key, so the same inputs always give the same numbers.

### Finalization: forecast and actual are separate records

| Game state | Contribution to every draw | UI |
|---|---|---|
| Upcoming | Draw from the **latest pregame** distribution | Projected + outcome range |
| In progress (clock + live score) | Points so far (fixed) + the **remaining** part of the frozen pregame distribution (see [Live scoring](#live-scoring)) | "9.4 scored · 16.0 pregame · 14.5 proj. final", "pace-based estimate" |
| In progress (no clock or live score) | Draw from the **frozen pregame** distribution; live points are shown, not added | "9.4 scored · 16.0 pregame · – proj. final", "live projection unavailable" |
| Final | The **actual** score (zero variance) | "Final · Projected 14.0 · Actual 22.0 · 86th percentile" |
| Final, stats not published yet | Not counted; matchup marked incomplete | "Awaiting score" |

* **Final**: the game clock or the schedule says final, or 5 hours have passed since kickoff.
* **Actual score**: the provider's points when available (they include league quirks and
  commissioner edits). Otherwise, the nflverse stat line scored with the league's rules.
* **When every starter is final**: the result collapses to the host's official team
  totals. Any difference between the starter sum and the host total (manual adjustments) is
  shown as a separate "Team adjustment" line.
* **Stat corrections**: a correction changes the stored line's content hash and adds a
  revision (`actual_revisions`). Re-importing the same data changes nothing (idempotent).

## Live scoring

While games are on, My League shows each starter's points so far and recalculates projected finals and the win
probability on every load. Live market repricing (Kalshi, Polymarket, ProphetX) is out of scope: the pregame
forecast stays frozen and is shown next to the live numbers for comparison.

**Three numbers per starter.**

| State | Scored | Pregame | Projected final |
|---|---|---|---|
| Not started | – (kickoff shown) | frozen pregame mean | the pregame mean |
| In progress, clock + live score | host's points so far | frozen pregame mean | scored + pregame mean × f (**pace-based estimate**) |
| In progress, no clock or no live score | points so far, or – | frozen pregame mean | **live projection unavailable** |
| Final | official actual (corrections included) | frozen pregame mean | the actual |

Example: 16.0 pregame, 9.4 scored, Q3 4:07.5 left (f = 0.31875) → 5.1 expected remaining → **14.5** projected final.
The 9.4 counts once.

**Game clock.** `results/live.py` reads ESPN's public NFL scoreboard (one request per NFL week for every game, shared
by all viewers and leagues, at most every 30 s, stored in `live_games`). f is the share of the 60 regulation minutes
left: Q3 4:07 → 0.32; halftime → exactly 0.5; "end of Q2" → clock 0:00 of that period. **Overtime: f = 0** — we
assume overtime adds no expected points beyond those already scored (it is short and often scoreless); points scored
in overtime still count (`[live] overtime_remaining_fraction`). A failed clock fetch keeps the last stored clock and
its time, and says so. A game the clock reports final is final even before the 5-hour fallback.

**Scores.** The live points come from the league host (its own scoring, one path per player); the same rows are
overwritten on each fetch, so a stat correction can lower a score and replaying the same response changes nothing.
While the week is live, a host response is shared by every viewer of that league for 30 s
(`provider_cache_seconds`; never for Yahoo, which uses each viewer's token).

**Team totals and win probability.** Projected final team total = sum of starters' projected finals (bench shown,
never counted). The simulation keeps points already scored fixed and draws only what is left for each live
starter: `scored + f·μ + √f·(X − μ)`, X from the frozen pregame distribution (mean scaled by time left, spread by √
time left, as for independent increments). This is an approximation and is labelled "live · pace-based estimate".
Unstarted starters draw their full pregame distribution; finished ones are fixed; a fully final matchup shows the
official result.

**Freshness in the UI.** Every scoreboard response carries a `live` block (`active`, `poll_seconds`, last successful
score update, clock fetch time, errors). While `active`, the open page polls the week refresh every 60 s (paused in
a hidden tab, immediately on return); the header shows "Scores updated 2:31:00 PM ET · updates every 60 s", and a
failed update keeps the last numbers with their time. The player panel keeps the pregame histogram; during play its
marker reads "Scored so far" with no percentile, and the percentile appears only once the game is final.

## Actual results in every view

`python -m fantasy.refresh actuals --season 2026 [--week N]` backfills official stat lines
from nflverse, independent of any league. The live refresh runs it too. Every row then
shows the shared result sentence. On desktop it also shows a strip: the 10th–90th
**outcome** range, the median and an actual dot. The strip is labelled separately from
**Range from quotes**, which is how far the *mean* moves between bid and ask.

* **Finish percentile** = 100 × [P(X < actual) + ½·P(X = actual)] under the frozen
  pregame distribution, on the same 0.1-point grid.
* The detail chart adds an Actual marker. The axis stretches so an extreme actual is
  always visible.
* A player with a final stat line but no pregame forecast shows the actual and "Pregame
  forecast unavailable", **with no percentile**. Post-kickoff data is never used to
  build a pregame forecast.

## Troubleshooting

* **"Probability withheld"**: open the gaps list. Each gap names the rule or starter and the
  affected positions.
* **"Sync failed"**: the last good import and schedule stay in place; the header shows when
  it last succeeded and the provider's message.
* **"Schedule not published"**: the host has no pairings for that week yet. Opening the week
  again rechecks it once the last check is 10 minutes old.
* **A future week shows "Projections pending"**: normal until Kalshi lists the props for
  that week's games.
* **Recording provider responses for tests**: `FANTASY_LEAGUE_RECORD=<dir>` writes every
  provider response to disk. `FANTASY_LEAGUE_FIXTURE=<dir>` replays them with no network.
