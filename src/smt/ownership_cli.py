"""Shareholding patterns the owner downloads by hand.

    python -m smt.ownership_cli elements FILE.xml                      # print first: names of every share, %, pledge fact
    python -m smt.ownership_cli add TCS FILE.xml --quarter-end 2026-09-30 --filed-on 2026-10-15
    python -m smt.ownership_cli show TCS [--as-of 2026-12-12]          # every figure with its file and filing date

`add` stores nothing while src/smt/sources/shp_map.json says verified_on_real_filing = false: the element and member
names must first be checked against a real file (`elements`). It prints the parsed groups and the sum check.
"""

import argparse
import os
import sys
from datetime import date
from pathlib import Path

from smt.data.adapter import ingest
from smt.data.lake import Lake
from smt.data.members import symbol_to_isin
from smt.sources import shp_xbrl


def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser(prog="python -m smt.ownership_cli", description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    e = sub.add_parser("elements")
    e.add_argument("file")
    a = sub.add_parser("add")
    a.add_argument("symbol")
    a.add_argument("file")
    a.add_argument("--quarter-end", required=True, type=date.fromisoformat)
    a.add_argument("--filed-on", required=True, type=date.fromisoformat)
    s = sub.add_parser("show")
    s.add_argument("symbol")
    s.add_argument("--as-of", type=date.fromisoformat, default=date.today())
    args = p.parse_args(argv)
    if args.cmd == "elements":
        for line in shp_xbrl.elements(Path(args.file).read_bytes()):
            print(line)
        return
    lake = Lake(os.environ.get("SMT_LAKE_PATH", "data/lake"))
    iid = symbol_to_isin(lake).get(args.symbol.upper())
    if iid is None:
        p.error(f"unknown symbol {args.symbol}")
    if args.cmd == "add":
        m = shp_xbrl.load_map()
        rows = shp_xbrl.parse(Path(args.file).read_bytes(), iid, args.quarter_end, args.filed_on, m)
        for r in rows:
            print(f"{r['holder_category']}: shares {r['shares']:,.0f}, {r['pct']:.2f}%"
                  + (f", pledged {r['pledged_shares']:,.0f}" if r["pledged_shares"] is not None else ""))
        print(f"sum check: {'ok' if rows and rows[0]['quarter_ok'] else 'FAILED'}: {rows[0]['check_note'] if rows else ''}")
        if not m.get("verified_on_real_filing"):
            print("NOT STORED: shp_map.json is not verified on a real filing. Check the names with `elements` first.")
            return
        ingest(shp_xbrl.ShpXbrlFile(args.file, iid, args.quarter_end, args.filed_on, m), lake)
        print(f"stored {args.symbol} shareholding for the quarter to {args.quarter_end}, filed {args.filed_on}")
        return
    from smt.analysts.ownership import load_shareholding

    for r in load_shareholding(lake, iid, args.as_of):
        print(f"{r['period_end']} {r['holder_category']}: shares {r['shares']:,.0f} = {r['pct']:.2f}% (filed % "
              f"{r['filed_pct']}); pledged {r['pledged_shares']}; quarter used: {r['quarter_ok']} ({r['check_note']}); "
              f"file sha256 {r['doc_id'][:12]}, filed {r['filed']}")


if __name__ == "__main__":
    main(sys.argv[1:])
