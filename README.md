# Kalshi NFL expected fantasy points

A standalone, read-only website that turns current public Kalshi NFL player and
team prop markets into **pregame expected fantasy points** for every player,
kicker and D/ST on the week's slate, under ESPN, Sleeper or Yahoo default
scoring with Standard, Half-PPR or PPR receptions.

* Our calculated projection is the headline number and sets every ranking.
  Kalshi's own fantasy-points markets are shown separately for comparison and
  carry zero weight.
* Each number comes with a **Range from quotes** (how far the mean moves between
  bid and ask), its coverage (market / derived / historical / missing), the
  quote time, and whether the game is still updating or frozen at its final
  pregame snapshot.
* It uses only public market data. No Kalshi account, API key or trading
  credentials are needed, and nothing places orders.
* **My League** imports your Sleeper, ESPN or Yahoo league (read-only) and shows a weekly
  scoreboard: every matchup of the week (yours first), any future week the host has
  published, and for the open matchup the projected totals, margin distribution and win
  probability under your league's scoring, updating as games go final.
* Once a game is final, every player row shows **Final · Projected 14.0 · Actual 22.0 ·
  86th percentile**: the actual score against the frozen pregame forecast.

## Prerequisites

* Python 3.11+ (developed on 3.14)
* Node.js 20+ and npm (developed on Node 26)
* Internet access to `api.elections.kalshi.com` and `github.com` (nflverse) for
  live refreshes. The recorded fixture works offline.

## Install

```bash
python -m venv .venv
# Windows: .venv\Scripts\activate      macOS/Linux: source .venv/bin/activate
pip install -e "backend[test]"
cd frontend && npm install && cd ..
```

## Run with live data

```bash
# 1. Pull the current week's markets and publish snapshots (about 1-3 minutes)
python -m fantasy.refresh once

# 2. Build the site and serve site + API together
cd frontend && npm run build && cd ..
uvicorn fantasy.api:app --port 8001
```

Open <http://127.0.0.1:8001>.

The server keeps itself current: it refreshes quotes when it starts and then
every 10 minutes in a background thread. Set `FANTASY_REFRESH_INTERVAL` (seconds)
to change that, or `FANTASY_REFRESH_INTERVAL=0` to turn it off and run
`python -m fantasy.refresh loop --interval 600` separately instead. Each run
republishes games that haven't kicked off, freezes games that have, and leaves
the last good snapshot in place if a source fails. A fixture database is never
auto-refreshed. Run a single uvicorn worker; extra workers would each refresh.

Each refresh also reads public Polymarket player props to tighten Kalshi quotes
(docs/pricing.md, section 7). Set `FANTASY_POLYMARKET=0` to turn that off. With a ProphetX
affiliate key in the server's environment (`PROPHETX_API_KEY`), ProphetX yards and receptions lines
are used the same way. `FANTASY_PROPHETX=0` turns that off. `python -m fantasy.venue_report`
shows what each venue changed.

During games, My League reads ESPN's public NFL scoreboard for the game clock (pace-based live
projections, docs/leagues.md "Live scoring"). `FANTASY_LIVE_CLOCK=0` turns that off.

Keys and local settings go in `.env` at the repo root, which is gitignored. Fill in the values you
need and restart the server. Blank values are ignored, a variable set in your shell takes
precedence, and the tests never read the file.

For frontend development with hot reload, run `uvicorn fantasy.api:app --port 8001`
and `cd frontend && npm run dev`, then open <http://127.0.0.1:5173> (it proxies
`/api` to port 8001).

The database is `data/fantasy.db`. Set `FANTASY_DB=path/to.db` to use another
one; both the refresh process and the API read it.

## Import your league

Open **My League**, leave **Sleeper** selected, enter your Sleeper username and press
**Import**. You get a league picker if you have several leagues and a team picker only when
your team can't be identified. ESPN works the same way with a public league's URL; private ESPN
leagues use a snapshot file (no password or cookies). Yahoo needs app keys on the server:

```bash
YAHOO_CLIENT_ID=... YAHOO_CLIENT_SECRET=... uvicorn fantasy.api:app --port 8001
# optional: YAHOO_REDIRECT_URI=https://<host>/api/yahoo/callback (default: oob, paste the code)
```

[docs/leagues.md](docs/leagues.md) covers providers, Yahoo app registration, the snapshot
format, simulation assumptions (players independent) and finalization.

## Actual results

Official stat lines come from nflverse. The live refresh fetches them automatically; to
backfill a season or a week by hand:

```bash
python -m fantasy.refresh actuals --season 2026            # every week with final games
python -m fantasy.refresh actuals --season 2026 --week 13
```

Re-running is idempotent; a stat correction is stored as a new revision.

## Offline: recorded fixture

`tests/fixtures/week13_2026` is a **recorded fixture**: real public Kalshi
markets and nflverse inputs captured on 2026-12-04 for week 13. The site labels
it "Recorded fixture replay — not live data".

```bash
python -m fantasy.refresh replay --fixture tests/fixtures/week13_2026 --db data/fixture.db
FANTASY_DB=data/fixture.db uvicorn fantasy.api:app --port 8001
# PowerShell: $env:FANTASY_DB="data/fixture.db"; uvicorn fantasy.api:app --port 8001
```

To record a new fixture, use a fresh DB so pregame backfill candlesticks are captured too:

```bash
python -m fantasy.refresh record --out tests/fixtures/<name> --db data/record.db
```

## Trace one real matchup

```bash
python -m fantasy.refresh once
curl "http://127.0.0.1:8001/api/projections?game_id=2026_13_CIN_CLE&platform=espn&reception=ppr"
curl "http://127.0.0.1:8001/api/subject?game_id=2026_13_CIN_CLE&subject_id=00-0040668&platform=espn&reception=ppr"
```

The second call returns every contribution, the ladders behind it, and the raw
bid/ask per threshold. [docs/architecture.md](docs/architecture.md) walks through
one contract end to end.

## Test

```bash
pytest                          # backend: pricing, scoring, refresh/publish, API, league import + matchup timeline (fixtures)
cd frontend
npm run typecheck
npm test
npm run build
```

`tests/fixtures/league_week13` is a synthetic Sleeper-format league over the recorded
week-13 forecasts, replayed Thursday → Monday (`tests/test_league.py`).
`tests/test_scoreboard.py` runs a 12-team Sleeper-shaped league through the scoreboard:
future weeks without props, playoff placeholders, a two-week playoff, failed and overlapping
refreshes. Both write the frontend's JSON fixtures; after changing the matchup or scoreboard
response, regenerate them with
`FANTASY_WRITE_UI_FIXTURE=1 pytest tests/test_league.py tests/test_scoreboard.py`.

## Research

```bash
python research/ladder_eval.py   # hides tight interior quotes, re-estimates them, reports error by stat and spacing
```

## Docs

* [docs/architecture.md](docs/architecture.md): data flow, snapshot ownership, where to add things
* [docs/pricing.md](docs/pricing.md): quotes → probabilities → expected stats
* [docs/scoring.md](docs/scoring.md): platform presets, sources, assumptions
* [docs/data-sources.md](docs/data-sources.md): verified Kalshi series, settlement nuances, IDs, gaps
* [docs/leagues.md](docs/leagues.md): league import, matchup simulation, actuals and finalization
* [AGENTS.md](AGENTS.md): task → file map and invariants for contributors and coding agents
