# CLAUDE.md

See [AGENTS.md](AGENTS.md) for the task → file map, verification commands and invariants, and
[README.md](README.md) for install and run commands.

## ProphetX (third venue)

- **Configuration.**
  - Set `PROPHETX_API_KEY` in the server environment only. It is sent raw in `Authorization`, with no
    `Bearer` prefix. Never put it in the frontend, logs, fixtures or the discovery cache.
  - `PROPHETX_ENV=sandbox` or `PROPHETX_BASE_URL` picks the base URL. `FANTASY_PROPHETX=0` turns it off.
  - Settings live in `config/estimation.toml` under `[venues.prophetx*]`. Bump `version` when you change
    them.
  - `quantity_unit` stays `"unknown"` until a production response or ProphetX support confirms what
    `selection.quantity` measures.
- **Sources.**
  [market data API](https://docs.prophetx.co/docs/market-data-integration),
  [market catalog](https://docs.prophetx.co/docs/direct-link-market-catalog),
  [CFTC contract terms, 2026-08-04](https://www.cftc.gov/filings/orgrules/rules08042613795.pdf),
  [football rules](https://prophethelp.zendesk.com/hc/en-us/articles/45512124637841-Football-Rules).
  Details: docs/data-sources.md.
- **Pricing conventions** (docs/pricing.md, section 7).
  - Raw American `price` only, never the fee-adjusted fields.
  - Upper bound = cheapest buy-Over. Lower bound = 1 − cheapest buy-Under.
  - x.5 lines only; whole-number lines can push and are excluded.
  - Only full-game yards and receptions. No TDs, kickers or fantasy-point markets.
  - ProphetX voids without a snap and Kalshi settles at fair price, so both are conditional on playing
    (`equivalent`).
  - Kalshi + Polymarket is the baseline. ProphetX only tightens or adds thresholds inside a ladder
    Kalshi lists.
  - A persistent conflict goes to the deeper side only when depth units are known. Otherwise the
    fresh baseline wins.
- **Diagnostic.** `python -m fantasy.venue_report [--db data/fantasy.db] [--run N] [--platform espn
  --reception ppr] [--json]` compares Kalshi + Polymarket with all three venues on the same stored
  snapshots. It says whether ProphetX was unavailable or was reachable with zero usable lines.
- **Tests.** `tests/test_prophetx.py` uses synthetic ProphetX payloads (no production response yet).
