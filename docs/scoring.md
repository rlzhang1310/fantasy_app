# Scoring

Each subject gets **one expected stat line per snapshot**. A platform preset turns that line
into points at request time, so switching ESPN/Sleeper/Yahoo or Standard/Half-PPR/PPR never
changes the underlying projection. The reception setting changes **only** points per catch
(0, 0.5 or 1). It does not change any other value, including a platform's own default
reception value.

Presets live in `config/scoring/{espn,sleeper,yahoo}.toml`. Each one has a `version`, a
`verified_on` date, `sources` (shown in the detail panel) and `assumptions`.
`projections/scoring.py` applies them.

## Platform comparison (default leagues, verified 2026-12-04)

| Rule | ESPN | Sleeper | Yahoo |
|---|---|---|---|
| Passing yards / TD / INT | 0.04 / 4 / **−2** | 0.04 / 4 / −1 | 0.04 / 4 / −1 |
| Rush & receiving yards, TD | 0.1, 6 | 0.1, 6 | 0.1, 6 |
| 2-pt conversion, fumble lost | 2, −2 | 2, −2 | 2, −2 |
| FG made 0–39 / 40–49 / 50–59 / 60+ | 3 / 4 / 5 / 6 | 3 / 4 / 5 / 6 | 3 / 4 / 5 / 5 |
| FG missed | −1 | −1 | 0 |
| PAT made / missed | 1 / 0 | 1 / −1 | 1 / 0 |
| Sack, INT, fumble recovery | 1, 2, 2 | 1, 2, 2 | 1, 2, 2 |
| Forced fumble | 0 | 1 | 0 |
| D/ST TD, safety, blocked kick | 6, 2, 2 | 6, 2, 2 | 6, 2, 2 |
| Points allowed 0 / 1–6 / 7–13 | 5 / 4 / 3 | 10 / 7 / 4 | 10 / 7 / 4 |
| Points allowed 14–17 / 18–20 / 21–27 | 1 / 0 / 0 | 1 / 1 / 0 | 1 / 1 / 0 |
| Points allowed 28–34 / 35–45 / 46+ | −1 / −3 / −5 | −1 / −4 / −4 | −1 / −4 / −4 |
| Yards allowed | yes (net yards; <100 = 5 … 550+ = −7) | no | no |
| Chargeable points | excludes opponent defensive TDs | excludes opponent defensive TDs | assumed same |

Sources:
* ESPN: [Scoring Formats](https://support.espn.com/hc/en-us/articles/360003914032-Scoring-Formats) and [D/ST Scoring](https://support.espn.com/hc/en-us/articles/115003847231-Defense-and-Special-Teams-D-ST-Scoring).
* Sleeper: [scoring options](https://support.sleeper.com/en/articles/3998131-what-scoring-options-are-available), [points allowed](https://support.sleeper.com/en/articles/4126495-how-are-points-allowed-calculated), [yards allowed](https://support.sleeper.com/en/articles/4126427-how-are-yards-allowed-calculated), and the Sleeper default table printed in Kalshi's `KXNFLFFPTS` contract rules.
* Yahoo: [Default league settings (SLN6489)](https://help.yahoo.com/kb/SLN6489.html).

### Documented assumptions

* **ESPN yards allowed.** ESPN's D/ST page confirms yards allowed is scored and that 0 yards is
  worth 5 points. The other bracket values are not printed on the cited pages and use ESPN's
  long-standing default league settings. Yards are the opponent's total **net** offensive yards.
* **ESPN chargeable points.** Opponent pick-sixes and fumble-return TDs don't count. We assume the
  try after such a TD still counts, as Sleeper documents explicitly.
* **Sleeper** special-teams forced fumbles and fumble recoveries (+1 each) are folded into the
  defensive rates, because nflverse doesn't split them. Opponent safeties aren't charged as points allowed.
* **Yahoo** doesn't define chargeable points on its defaults page. We use the same exclusion as
  ESPN and Sleeper. Set `points_allowed_definition = "scoreboard"` to charge every point.

## How each piece is scored

* **Offense.** `weight × E[stat]` per component. Receptions use the reception setting.
* **Kickers.** Expected made FGs come from the team `KXNFLFG` ladder, tail included. That count is
  already net of accuracy, so each make is valued at the platform's points under the kicker's
  historical **made-distance mix** (kicker history shrunk to league with 30 pseudo-kicks). Accuracy
  is not applied a second time. Expected misses are `E[made] × (1 − acc) / acc` and are scored
  separately. Expected PATs come from team TD opportunities implied by `KXNFLTEAMTOTAL`, minus
  3 × E[FG] and safeties, times the historical PAT choice and success rates. FG and PAT contributions
  are shown separately. The kicker is the team's active rostered K, checked against the most
  recent game and Kalshi's kicker listings. Uncertain assignments are flagged.
* **D/ST.**
  * Sacks come from `KXNFLTEAMSACK`.
  * INTs are the opposing starting passer's `KXNFLPASSINT` mean. Backup passers aren't covered (flagged).
  * D/ST TDs come from the team's `KXNFLTD` D/ST line. A pick-six scores both the INT and the TD.
  * Safeties come from `KXNFLSFTY` (λ = −ln(1 − p), split evenly).
  * Fumble recoveries, forced fumbles and blocked kicks use historical league rates.
  * **Points allowed** uses the opponent `KXNFLTEAMTOTAL` distribution. Under "exclude opponent
    defensive TD", a share q of games has 6 points removed (q = opponent D/ST TD rate × historical
    defensive share of those TDs), and mass below 6 lands on 0. Expected points are each bracket's
    points × probability, shown as a table.
  * **Yards allowed** (ESPN only) uses opponent `KXNFLTEAMYDS`, which is official net yards with sack
    yardage already subtracted. When that market is missing, yards are derived from gross passing
    − sacks × yards per sack + rushing, which subtracts sack yardage exactly once.

## Direct Kalshi fantasy-points markets

`KXNFLFFPTS` (binary "over x") and `KXNFLFFPTSLADDER` (scalar) settle on **Sleeper default
full-PPR**, count overtime, and score a did-not-play as 0. They are shown with zero weight:

* With one threshold, the contract and its probability are shown. There is no model-vs-market
  difference, because the model estimates means, not that probability.
* With several informative binaries, a direct mean is computed with tail disclosure. The scalar
  ladder's implied mean is shown as well.
* Our own components are re-scored under the contract's rules (Sleeper PPR) for comparison, with a
  participation note, since our player props void at fair price if the player doesn't play.

## Tested vs configured

| Behaviour | Where |
|---|---|
| Point values and brackets | config TOML (versioned, sourced) |
| Bracket boundaries for every edge (PA 0/1/6/7/13/14/17/18/20/21/27/28/34/35/45/46, ESPN YA 99/100 … 549/550) | `tests/test_scoring.py` |
| Reception changes only per-catch points, for each platform | `tests/test_scoring.py` |
| Interception penalty differs on platform switch | `tests/test_scoring.py` |
| Kicker distance value; misses not double-discounted | `tests/test_scoring.py` |
| Chargeable-points shift, sack yardage subtracted once, pick-six counted twice | `tests/test_scoring.py` |
| Missing ≠ zero; breakdown sums to total; same number across views | `tests/test_scoring.py`, `tests/test_pipeline.py` |

## Fantasy-points distribution (naive)

`/api/subject` also returns `distribution`, the distribution of total fantasy points
(`projections/distribution.py`). Each scored component becomes a distribution of points:

* market ladders: the stored stat PMF (`detail.stat_pmf`, from the central curve) times points per unit;
  made FGs use the average points per make from the distance mix;
* points / yards allowed: bracket points with their probabilities;
* historical or derived counts with no ladder: Poisson with the component mean;
  historical yardage with no ladder: a point mass at the mean.

Each component is shifted so its mean equals its expected points, then the components are
**treated as independent** and convolved on a 0.1-point grid. The distribution's mean therefore
equals the headline total. Correlation is ignored (receptions and receiving yards, TDs and yards,
sacks and points allowed), so the spread is usually understated. Missing components are left out.
Snapshots published before this change have no `stat_pmf` and fall back to Poisson / point masses.
