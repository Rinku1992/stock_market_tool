"""Checks on stored data, and loading files saved by hand.

    python -m smt.data_cli gaps INE002A01018 [--pct 20]
    python -m smt.data_cli index-list data/ind_nifty100list.csv [--index IDX:NIFTY100]
    python -m smt.data_cli results data/<file>.xml [more files ...] [--broadcast "2025-01-16 20:15:20"]
    python -m smt.data_cli top-holdings [--n 10]
    python -m smt.data_cli eps-check [--symbol TMPV]
    python -m smt.data_cli download-list [--n 21] [--from 2025-09-30] [--to 2026-09-30]

`gaps` lists days where the close moved more than --pct percent from the previous close.
A large one-day drop on a split or bonus date means the prices are NOT adjusted.
"""

import argparse
import os
from datetime import date, datetime

from dotenv import load_dotenv

from smt.data.adapter import ingest, reparse
from smt.data.lake import Lake
from smt.data.members import index_members, symbol_to_isin
from smt.data.holdings import latest_holdings, loaded_quarters, top_holdings
from smt.sources.nse_files import NseIndexListFile
from smt.sources.nse_results import (IST, NseResultsSegmentsFile, NseResultsSegmentValuesFile, NseResultsXbrlFile,
                                     parse_results_xbrl, parse_segment_values, unallocated_bases)


def find_gaps(lake: Lake, instrument_id: str, pct: float = 20.0) -> list[tuple]:
    sql = f"""
        SELECT trade_date, prev_close, close, round((close / prev_close - 1) * 100, 1) AS change_pct
        FROM (SELECT trade_date, close, lag(close) OVER (ORDER BY trade_date) AS prev_close
              FROM {lake.read_sql('prices_daily')} WHERE instrument_id = ?)
        WHERE prev_close IS NOT NULL AND abs(close / prev_close - 1) * 100 > ?
        ORDER BY trade_date"""
    return lake.query(sql, [instrument_id, pct])


def load_results(lake: Lake, paths: list[str], isin: str | None = None, broadcast: str | None = None) -> None:
    if broadcast and len(paths) > 1:
        raise SystemExit("--broadcast works with one file at a time")
    when = datetime.fromisoformat(broadcast).replace(tzinfo=IST) if broadcast else None
    known = None
    for path in paths:
        with open(path, "rb") as f:
            rf = parse_results_xbrl(f.read())
        use = isin or rf.isin
        if not use:
            known = known if known is not None else symbol_to_isin(lake)
            use = known.get(rf.symbol)
        if not use:
            raise SystemExit(f"{path}: no ISIN in the file and {rf.symbol} is not in your holdings or the Nifty 100. Use --isin.")
        ingest(NseResultsXbrlFile(path, isin=use, broadcast_ist=when), lake)
        if rf.segments:
            ingest(NseResultsSegmentsFile(path, isin=use, broadcast_ist=when), lake)
            known = set()
            if lake.has("segment_values"):
                known = {r[0] for r in lake.query(f"SELECT DISTINCT segment_name FROM {lake.read_sql('segment_values')} "
                                                  "WHERE instrument_id = ?", [use])}
            ingest(NseResultsSegmentValuesFile(path, isin=use, broadcast_ist=when,
                                               known_unallocated=unallocated_bases(known)), lake)
        kind = "consolidated" if rf.consolidated else "standalone"
        print(f"{rf.symbol} {kind}, period ended {rf.period_end}: {len(rf.facts)} figures stored")


def rebuild_index_members(lake: Lake) -> int:
    """Re-parse every stored raw index list into the current index_members version. No file needed."""
    import json
    from pathlib import Path

    manifest, n = lake.raw / "manifest.jsonl", 0
    for line in manifest.read_text().splitlines() if manifest.exists() else []:
        m = json.loads(line)
        if m["source"] != "nse_manual_file" or m["dataset"] != "index_members":
            continue
        meta = m["meta"]
        adapter = NseIndexListFile(meta["file"], meta["index_id"], date.fromisoformat(meta["as_of"]))
        reparse(adapter, lake, lake.root / m["path"])
        n += 1
    return n


def rebuild_segment_values(lake: Lake, symbols: set[str] | None = None) -> list[tuple]:
    """Re-parse every stored raw results file into segment_values. No download, no file needed.
    Returns (symbol, period start, period end, reconciled, note) for every period loaded."""
    import json

    manifest, out, files = lake.raw / "manifest.jsonl", [], []
    for line in manifest.read_text().splitlines() if manifest.exists() else []:
        m = json.loads(line)
        if m["source"] != "nse_manual_file" or m["dataset"] != "financials":
            continue
        payload = Lake.load_raw(lake.root / m["path"])
        if symbols and parse_results_xbrl(payload).symbol not in symbols:
            continue
        rf, vals, _ = parse_segment_values(payload)
        if vals:
            files.append((m, payload, rf.symbol, {v.segment for v in vals}))
    # pass 1 above: every segment name each company files; pass 2: the unallocated rule can use the other periods
    names: dict[str, set] = {}
    for _, _, sym, segs in files:
        names.setdefault(sym, set()).update(segs)
    for m, payload, sym, _ in files:
        known = unallocated_bases(names[sym])
        rf, _, recon = parse_segment_values(payload, known)
        meta = m["meta"]
        when = datetime.fromisoformat(meta["broadcast_ist"]) if meta.get("broadcast_ist") else None
        isin = meta.get("isin") or rf.isin
        reparse(NseResultsSegmentValuesFile(meta["file"], isin=isin, broadcast_ist=when, known_unallocated=known), lake,
                lake.root / m["path"])
        out += [(rf.symbol, s, e, ok, note) for (s, e), (ok, note) in recon.items()]
    return sorted(out, key=lambda r: (r[0], r[2], r[1] or r[2]))


def print_top_holdings(lake: Lake, n: int) -> None:
    top = top_holdings(lake, n)
    if not top:
        print("No holdings stored. Run: python -m smt.kite_cli holdings")
        return
    print(f"{'#':>2}  {'symbol':12} {'ISIN':13} {'share':>6}  consolidated quarters loaded")
    for i, (isin, sym, share) in enumerate(top, 1):
        qs = ", ".join(d.strftime("%b %Y") for d in loaded_quarters(lake, isin)) or "none"
        print(f"{i:>2}  {(sym or '?'):12} {isin:13} {share:>6.1%}  {qs}")
    print(f"\nThese {len(top)} hold {sum(s for _, _, s in top):.0%} of the money you invested (by buy price).")


NSE_RESULTS_PAGE = "https://www.nseindia.com/companies-listing/corporate-integrated-filing"


def quarter_ends(start: date, end: date) -> list[date]:
    """Quarter-end dates (Mar, Jun, Sep, Dec) from start to end, both included."""
    out, y = [], start.year
    while True:
        for m, d in ((3, 31), (6, 30), (9, 30), (12, 31)):
            q = date(y, m, d)
            if q > end:
                return out
            if q >= start:
                out.append(q)
        y += 1


def download_list(holdings: list[tuple], loaded: dict[str, list], start: date, end: date) -> list[dict]:
    """Per holding (rank order): quarter ends with no consolidated results loaded. Funds (ISIN starting INF) file no
    company results, so they are listed as not applicable. No rupee values."""
    want = quarter_ends(start, end)
    out = []
    for i, (isin, sym, _share) in enumerate(holdings, 1):
        if isin.startswith("INF"):
            out.append({"rank": i, "symbol": sym, "isin": isin, "missing": [], "note": "fund or ETF: no company results"})
            continue
        have = set(loaded.get(isin, []))
        out.append({"rank": i, "symbol": sym, "isin": isin, "missing": [q for q in want if q not in have], "note": ""})
    return out


def render_download_list(rows: list[dict], start: date, end: date, today: date) -> str:
    lines = [f"# Results files to download ({today})", "",
             f"Holdings by money invested; quarter ends {start} to {end}; consolidated results. No rupee values.", "",
             f"Where: NSE, Integrated Filing - Financials, {NSE_RESULTS_PAGE} (address not checked by code: nseindia.com "
             "is hand-download only). Search the symbol, pick the quarter, download the XBRL file "
             "(INTEGRATED_FILING_..._WEB.xml) into data/results/. A company that files no consolidated results: "
             "download the standalone file. Banks file a banking format that has not been read by our parser yet "
             "(not verified).", "",
             "Load (one or more files at a time):", "",
             "    python -m smt.data_cli results data/results/<file>.xml [more files ...]", "",
             "Then check: python -m smt.data_cli top-holdings --n 21 and python -m smt.data_cli eps-check", "",
             "| # | Symbol | ISIN | Missing quarter ends | Note |", "|---|---|---|---|---|"]
    for r in rows:
        miss = ", ".join(q.strftime("%b %Y") for q in r["missing"]) or ("-" if r["note"] else "none (all loaded)")
        lines.append(f"| {r['rank']} | {r['symbol'] or '?'} | {r['isin']} | {miss} | {r['note']} |")
    n_files = sum(len(r["missing"]) for r in rows)
    lines += ["", f"{n_files} files to download for {sum(1 for r in rows if r['missing'])} holdings."]
    return "\n".join(lines) + "\n"


def print_eps_check(lake: Lake, isins: list[str] | None) -> None:
    from smt.data import eps_check as ec

    res = ec.scan(lake, isins)
    checks = [c for _, _, cs in res for c in cs]
    print(f"EPS hand check (implied EPS = profit / (paid-up capital / face value); passes within 5% or Rs 0.10; closing "
          f"shares, so rough): {len(res)} periods, {len(checks)} EPS lines: {sum(c['ok'] is True for c in checks)} pass, "
          f"{sum(c['ok'] is False for c in checks)} fail, {sum(c['ok'] is None for c in checks)} not checked.")
    disc = sorted({(k[0], k[1], k[2]) for k, d, _ in res if d})
    print("Periods with discontinued operations: " + (", ".join(f"{i} {e} {t}" for i, e, t in disc) or "none"))
    for (iid, pe, pt, cons), _, cs in res:
        for c in cs:
            if c["ok"] is not True:
                print(f"  {'FAIL' if c['ok'] is False else 'NOT CHECKED'} {iid} {pe} {pt} "
                      f"{'consolidated' if cons else 'standalone'} {c['kind']} {c['part']} ({c['eps_item']}): {c['note']}")


def basis_text(lake: Lake, iid: str, ex: date) -> str:
    """corp-actions line for a basis entry (no prices): no factor; warns when a stored close before the ex-date was not
    downloaded after it (India date), since the stored history may then not carry the split or bonus."""
    from smt.data.prices import IST

    text = "basis entry, already in the stored prices: no factor applied"
    first = lake.query(f"SELECT epoch(min(ingested_at)) FROM {lake.read_sql('prices_daily')} WHERE instrument_id = ? "
                       "AND trade_date < ?", [iid, ex])[0][0] if lake.has("prices_daily") else None
    if first is None:
        return text + "; no stored close before it"
    day = datetime.fromtimestamp(first, IST).date()
    text += f" (stored closes before it downloaded from {day} on)"
    return text if day > ex else text + "; WARNING: not all downloaded after the ex-date, so they may not carry it"


JUMP_STOCK, JUMP_INDEX = 0.10, 0.03  # a stock move above 10% on a day the Nifty 50 moved less than 3%
JUMP_EXCESS = 0.10  # rule B, 27 Dec 2026: stock move minus Nifty 50 move above 10 points


def price_jumps(lake: Lake, members: list[tuple[str, str | None]], stock_move: float = JUMP_STOCK,
                index_move: float = JUMP_INDEX, excess_move: float = JUMP_EXCESS) -> list[tuple]:
    """(symbol, isin, date, previous close, close, move, Nifty 50 move, rule) for every stored day where a member
    (A) moved more than stock_move while the Nifty 50 moved less than index_move, or (B) moved more than excess_move
    away from the Nifty 50's move (27 Dec 2026: catches a big stock day on a big index day). Stored closes, no
    adjustment; days that are a registry ex-date for that stock are left out. A check list for a person."""
    from smt.analysts.market_activity import BENCHMARK
    from smt.data.prices import _raw_bars, events

    far = date(2200, 1, 1)
    idx = {b.d: b.close for b in _raw_bars(lake, BENCHMARK, far)}
    days = sorted(idx)
    prev_day = dict(zip(days[1:], days))
    out = []
    for iid, sym in members:
        known = {e.ex_date for e in events(lake, iid)}
        bars = _raw_bars(lake, iid, far)
        for a, b in zip(bars, bars[1:]):
            move = b.close / a.close - 1
            p = prev_day.get(b.d)
            if b.d in known or p is None or p != a.d:
                continue  # also skips days whose previous stored close is not the previous index day
            im = idx[b.d] / idx[p] - 1
            rule = "+".join(r for r, hit in (("A", abs(move) > stock_move and abs(im) < index_move),
                                             ("B", abs(move - im) > excess_move)) if hit)
            if rule:
                out.append((sym or iid, iid, b.d, a.close, b.close, move, im, rule))
    return sorted(out, key=lambda r: (r[2], r[0]))


def render_price_jumps(rows: list[tuple], n_members: int, today: date) -> str:
    lines = [f"# Price jumps to check, {today}", "",
             f"Stored daily closes of the {n_members} stored Nifty 100 members (as stored, no adjustment), with no event "
             f"in the corporate action registry: rule A, the stock moved more than {JUMP_STOCK:.0%} while the Nifty 50 "
             f"moved less than {JUMP_INDEX:.0%}; rule B, the stock's move minus the Nifty 50's move is more than "
             f"{JUMP_EXCESS * 100:.0f} points. A list to check against public sources (split, bonus, demerger, merger, "
             "or real news); nothing is changed.", "",
             f"Found: {len(rows)} day(s) in {len({r[1] for r in rows})} stock(s) (rule A {sum('A' in r[7] for r in rows)}, "
             f"rule B {sum('B' in r[7] for r in rows)}, both {sum(r[7] == 'A+B' for r in rows)}).", "",
             "| Symbol | ISIN | Date | Previous close | Close | Move | Nifty 50 move | Rule |",
             "|---|---|---|---|---|---|---|---|"]
    lines += [f"| {s} | {i} | {d} | {a:,.2f} | {c:,.2f} | {m:+.1%} | {x:+.1%} | {r} |" for s, i, d, a, c, m, x, r in rows]
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> None:
    load_dotenv()
    p = argparse.ArgumentParser(prog="smt.data_cli")
    sub = p.add_subparsers(dest="cmd", required=True)
    g = sub.add_parser("gaps")
    g.add_argument("isin")
    g.add_argument("--pct", type=float, default=20.0)
    il = sub.add_parser("index-list", help="load an index member list CSV you downloaded from NSE")
    il.add_argument("path")
    il.add_argument("--index", default="IDX:NIFTY100")
    il.add_argument("--as-of", type=date.fromisoformat, default=date.today(), help="day you downloaded the file")
    rs = sub.add_parser("results", help="load quarterly results XBRL files you downloaded from NSE")
    rs.add_argument("paths", nargs="+")
    rs.add_argument("--isin", help="needed only for older files that have no ISIN and a symbol we cannot match")
    rs.add_argument("--broadcast", help='NSE broadcast time, IST, e.g. "2025-01-16 20:15:20" (only with one file)')
    rb = sub.add_parser("rebuild", help="re-parse stored raw files into the current schema version")
    rb.add_argument("dataset", choices=["index_members", "segment_values"])
    rb.add_argument("--symbols", help="segment_values only: comma-separated symbols, e.g. TCS,TITAN,M&MFIN")
    th = sub.add_parser("top-holdings", help="your largest holdings by money invested, and which results are loaded")
    th.add_argument("--n", type=int, default=10)
    ep = sub.add_parser("eps-check", help="filed EPS against profit / share count, every stored period")
    ep.add_argument("--symbol", help="one stock (holdings or Nifty 100 symbol)")
    dl = sub.add_parser("download-list", help="results files missing for your holdings; writes reports/download_list_<date>.md")
    dl.add_argument("--n", type=int, default=21)
    dl.add_argument("--from", dest="start", type=date.fromisoformat, default=date(2025, 9, 30))
    dl.add_argument("--to", dest="end", type=date.fromisoformat, default=date(2026, 9, 30))
    sub.add_parser("corp-actions", help="load the corporate action registry (assumptions/corporate_actions.json)")
    sub.add_parser("price-jumps", help="stock moves above 10% on quiet index days with no registry event; "
                                       "writes reports/price_jumps_<date>.md")
    args = p.parse_args(argv)
    lake = Lake(os.environ.get("SMT_LAKE_PATH", "data/lake"))
    if args.cmd == "corp-actions":
        from smt.data.prices import applied, clear_actions, how_text
        from smt.sources.corporate_actions import CorporateActionsRegistry
        ingest(CorporateActionsRegistry(), lake)
        clear_actions(lake)
        rows = lake.query(f"SELECT instrument_id, ex_date, action_type, prev_close, ref_price FROM "
                          f"{lake.read_sql('corporate_actions')} ORDER BY ex_date")
        for iid, ex, kind, prev, ref in rows:
            if prev is None or ref is None:
                print(f"{iid} {ex} {kind}: {basis_text(lake, iid, ex)}")
                continue
            got = applied(lake, iid, date(2200, 1, 1))
            how = next((how_text(e, x, bar, notes) + "".join(f"; WARNING: {w}" for w in notes)
                        for e, x, bar, notes in got if e.ex_date == ex),
                       "no stored close before it: not applied")
            print(f"{iid} {ex} {kind}: previous close {prev:,.2f}, reference price {ref:,.2f}; {how}")
        return
    if args.cmd == "price-jumps":
        members = index_members(lake, "IDX:NIFTY100")
        rows = price_jumps(lake, members)
        today = date.today()
        text = render_price_jumps(rows, len(members), today)
        os.makedirs("reports", exist_ok=True)
        path = f"reports/price_jumps_{today}.md"
        with open(path, "w") as f:
            f.write(text)
        print(text + f"\nSaved {path} (reports/ is not in git).")
        return
    if args.cmd == "rebuild" and args.dataset == "segment_values":
        rows = rebuild_segment_values(lake, set(args.symbols.upper().split(",")) if args.symbols else None)
        print(f"{'symbol':8} {'period':24} {'type':4} result")
        for sym, s_, e, ok, note in rows:
            from smt.sources.nse_results import period_type
            print(f"{sym:8} {str(s_) + ' to ' + str(e):24} {period_type(s_, e):4} {note}")
        return
    if args.cmd == "rebuild":
        n = rebuild_index_members(lake)
        print(f"Re-parsed {n} stored index list file(s). Nifty 100 members now: {len(index_members(lake, 'IDX:NIFTY100'))}")
        return
    if args.cmd == "top-holdings":
        print_top_holdings(lake, args.n)
        return
    if args.cmd == "eps-check":
        isins = None
        if args.symbol:
            iid = symbol_to_isin(lake).get(args.symbol.upper())  # holdings and the Nifty 100 list
            if not iid:
                raise SystemExit(f"{args.symbol}: not in your holdings or the stored index lists")
            isins = [iid]
        print_eps_check(lake, isins)
        return
    if args.cmd == "download-list":
        hold = top_holdings(lake, args.n)
        if not hold:
            raise SystemExit("No holdings stored. Run: python -m smt.kite_cli holdings")
        rows = download_list(hold, {i: loaded_quarters(lake, i) for i, _, _ in hold}, args.start, args.end)
        today = date.today()
        text = render_download_list(rows, args.start, args.end, today)
        os.makedirs("reports", exist_ok=True)
        path = f"reports/download_list_{today}.md"
        with open(path, "w") as f:
            f.write(text)
        print(text + f"\nSaved {path} (reports/ is not in git).")
        return
    if args.cmd == "results":
        load_results(lake, args.paths, args.isin, args.broadcast)
        return
    if args.cmd == "index-list":
        ingest(NseIndexListFile(args.path, args.index, args.as_of), lake)
        print(f"{len(index_members(lake, args.index))} members stored for {args.index} (as of {args.as_of})")
        return
    rows = find_gaps(lake, args.isin.upper(), args.pct)
    if not rows:
        print(f"No one-day move above {args.pct}% found.")
    for d, prev, close, chg in rows:
        print(f"{d}  prev close {prev}  close {close}  change {chg}%")


if __name__ == "__main__":
    main()
