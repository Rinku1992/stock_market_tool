# stock_market_tool

A stock research engine. An orchestrator sends a stock through research units, each with
its own analysts and tools, and returns a verdict for three horizons: 3-5 months,
6-12 months and 2 years.

This is decision support, not investment advice.

- Build progress, live: [agent tree page](https://claude.ai/artifact/PmV5vUQ4cDGounwPxr3jeV) (source: docs/agent_tree.html)
- Design: [docs/BLUEPRINT.md](docs/BLUEPRINT.md)
- Data formats and schemas: [docs/DATA_CONTRACT.md](docs/DATA_CONTRACT.md)
- Why things are the way they are: [DECISIONS.md](DECISIONS.md)

## Status

Kite prices load on live data. Three real analysts run (price structure, liquidity, market
beta). All other analysts are placeholders, and the verdict is always "no call" until the
scoring engine and backtest are built. See the status table in the blueprint.

## Setup

    python -m venv .venv && source .venv/bin/activate
    pip install -e ".[dev]"
    cp .env.example .env      # add your ANTHROPIC_API_KEY, never commit .env

## Run

    pytest                    # all tests
    python -m smt.cli RELIANCE

## Web app (this computer only)

    python -m smt.web                 # then open http://127.0.0.1:8000/
    python -m smt.web --port 8001     # if port 8000 is taken by another program

Type a symbol, pick the as-of date, open the stock page, the portfolio page, the sentinel page or the screen. These are the same pages as
`python -m smt.report` (also written to reports/). A page built in the last 15 minutes is shown again with a
Rebuild button. "Case against" first shows the token estimate; the LLM reviewers run only after Confirm.
Only host 127.0.0.1 is allowed. The app never calls Kite: holdings come from the stored data.

## Sentinel (on demand)

    python -m smt.sentinel                    # as of today (India time)
    python -m smt.sentinel --as-of 2026-12-12

For every stored holding: what changed since its last stored run (Checks fired or cleared, limits newly near or
closer, call changes, portfolio limits breached or cleared, newly refused stocks), with both values and both dates
and your latest thesis. The first run records a baseline. Writes reports/sentinel_<date>.md and .html; the web app
shows the same page at /sentinel (the page stores no run). If prices are too old, it stops and stores nothing:
update prices first.

## Universe screen (on demand)

    python -m smt.scan --as-of 2026-11-13               # every Nifty 100 member on stored data, no LLM
    python -m smt.scan --index NIFTY100 --full TCS      # also give TCS the full engine run

For each member: data grade (grade C is listed with its reason, not scanned), stock type, fired Check lines, items
near a limit, missing data. Sorted by grade, then Checks, then near items. A screen, not a recommendation: no score.
Holdings get the full engine run, the rest a quick code-only run; the plan (count, measured time, 0 tokens) is
printed first. Writes reports/scan_<date>.md and .html; the web app shows it at /scan.

## Kite data (run on your own machine)

Put `KITE_API_KEY` and `KITE_API_SECRET` in `.env`. Never commit them.

    python -m smt.kite_cli login                          # once each day, opens the Zerodha login
    python -m smt.kite_cli prices RELIANCE INE002A01018   # 5 years of daily prices
    python -m smt.kite_cli prices "NIFTY 50" IDX:NIFTY50  # the index, for strength versus market
    python -m smt.kite_cli holdings                       # your holdings as of today
    python -m smt.kite_cli prices-holdings                # 5 years of prices for every holding
    python -m smt.data_cli index-list data/<file>.csv     # Nifty 100 list you downloaded from NSE
    python -m smt.kite_cli prices-index                   # 5 years of prices for every Nifty 100 member
    python -m smt.data_cli results data/<file>.xml        # quarterly results XBRL files you downloaded from NSE

The Kite app's redirect URL must be `http://127.0.0.1:8000/kite/callback`.
The Kite adapter is tested against sample payloads only. It has not yet been run on live data.

## Backtest

    python -m smt.backtest_cli price_structure INE002A01018 [more ISINs ...]
    python -m smt.backtest_cli price_structure --holdings
    python -m smt.backtest_cli momentum --holdings

Replays history month by month. Results on one stock are too few to trust.

## Layout

    src/smt/sources/      one module per data vendor (kite.py)

    src/smt/schema.py     report form every analyst returns
    src/smt/store.py      point-in-time feature store (DuckDB) + LLM call recorder
    src/smt/llm.py        the one door for LLM calls
    src/smt/data/         data contract, validation gate, raw + Parquet storage, source adapters
    src/smt/analysts/     analysts: plain functions, one per role
    src/smt/graph.py      orchestrator (the only file that imports LangGraph)
    src/smt/cli.py        command line entry
