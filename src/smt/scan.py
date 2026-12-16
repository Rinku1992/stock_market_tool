"""Universe quick scan (screening part 1). Code only: no LLM, no web, no Kite.

    python -m smt.scan [--index NIFTY100] [--as-of DATE] [--full SYMBOL ...]

For each member of the index on the date (holdings and named stocks get the full engine run, the rest the quick depth;
smt.depth decides): the data office grade (grade C: listed with the reason, not scanned), stock type, fired Check
lines, near-limit items (the committees' rule, as printed), and the missing data that limits a full run. Sorted by
grade, then fired Checks (most first), then near-limit items. No score and no ranking by quality: a screen, not a
recommendation. Writes reports/scan_<date>.md and .html (not in git). Stores nothing in the lake.
"""

import argparse
import html
import os
import sys
import time
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from smt.committees import CHECK_LINE, load_map, near_distance, near_text
from smt.data.lake import Lake
from smt.depth import FULL, Plan, StockRun, decide, load_rules, run_all
from smt.schema import DataGrade

IST = timezone(timedelta(hours=5, minutes=30))
HEADER = "Screen, not a recommendation. Weights are 0."
FOOT = "Facts from code. Not investment advice."


@dataclass
class Row:
    symbol: str
    iid: str
    depth: str
    grade: str
    stock_type: str
    checks: list[str] = field(default_factory=list)
    near: list[str] = field(default_factory=list)
    missing: list[str] = field(default_factory=list)
    refused: str | None = None


@dataclass
class Scan:
    index_id: str
    as_of: date
    plan: Plan
    seconds: float
    rows: list[Row]  # scanned, sorted
    not_scanned: list[Row]  # grade C, with the reason
    rules_version: str
    weights_zero: bool
    note: str = ""
    near_share: float = 0.10


def weights_zero() -> bool:
    """True when every desk and verdict weight in desks/weights is 0 (the header says so only then)."""
    import json

    from smt.desks.lead import WEIGHTS_DIR

    for f in WEIGHTS_DIR.glob("*.json"):
        for cells in json.loads(f.read_text()).get("weights", {}).values():
            if any(float(v) for v in cells.values()):
                return False
    return True


def row_of(r: StockRun, share: float) -> Row:
    row = Row(r.symbol, r.iid, r.depth, r.grade.value, r.stock_type or "not known")
    if r.refused_reason:
        row.refused = r.refused_reason
        return row
    near = []
    for rep in r.reports:
        row.checks += [f"{rep.analyst_id}: {m}" for m in dict.fromkeys(x.group(0) for x in CHECK_LINE.finditer(rep.finding))]
        for t in rep.limit_tests:
            d = near_distance(t, share)
            if d is not None:
                near.append((d, f"{rep.analyst_id}: {near_text(t, d)}"))
    row.near = [x for _, x in sorted(near, key=lambda p: p[0])]
    row.missing = [x for x in r.grade_reasons if ": grade A" not in x]
    if r.price_why:
        row.missing.append(f"price: {r.price_why}")
    return row


def sort_rows(rows: list[Row]) -> list[Row]:
    """Grade (A, then B), then fired Checks (most first), then near-limit items (most first), then symbol."""
    return sorted(rows, key=lambda r: (r.grade, -len(r.checks), -len(r.near), r.symbol))


def universe(lake: Lake, index_id: str, as_of: date, named: list[str]) -> tuple[list[tuple[str, str]], set[str], str]:
    """Members on the date plus named stocks; the holdings' ISINs on the date (for the depth rule)."""
    from smt.analysts.portfolio import _read_holdings, load_settings
    from smt.data.members import members_asof, symbol_to_isin

    stocks = [(i, s or i) for i, s in members_asof(lake, index_id, as_of)]
    note = "" if stocks else f"no member list of {index_id} known on {as_of} (stored lists only; never today's list for the past)"
    have = {s.upper() for _, s in stocks}
    known = symbol_to_isin(lake)
    for sym in named:
        if sym.upper() not in have:
            if sym.upper() not in known:
                raise SystemExit(f"{sym}: not in the loaded member lists, so no instrument id")
            stocks.append((known[sym.upper()], sym.upper()))
    _, held = _read_holdings(lake, load_settings()["account_alias"], as_of)
    return stocks, {h[0] for h in held}, note


def run_scan(lake: Lake, as_of: date, index_id: str = "IDX:NIFTY100", named: list[str] | None = None,
             on_plan=print, rules: dict | None = None) -> Scan:
    rules = rules or load_rules()
    named = [s.upper() for s in (named or [])]
    stocks, held, note = universe(lake, index_id, as_of, named)
    depths = decide(stocks, held, set(named), rules)
    t0 = time.perf_counter()
    plan, runs = run_all(lake, stocks, depths, as_of, rules, on_plan)
    secs = time.perf_counter() - t0
    share = load_map()["near_share"]
    rows = [row_of(r, share) for r in runs]
    scanned = sort_rows([r for r in rows if r.refused is None])
    refused = sorted((r for r in rows if r.refused is not None), key=lambda r: r.symbol)
    return Scan(index_id, as_of, plan, secs, scanned, refused, rules["version"], weights_zero(), note, share)


# ---------------------------------------------------------------- output

def head_lines(s: Scan) -> list[tuple[str, str]]:
    n_full = sum(1 for r in s.rows + s.not_scanned if r.depth == FULL)
    return [("Index", s.index_id), ("As of", str(s.as_of)),
            ("Stocks", f"{len(s.rows) + len(s.not_scanned)} ({len(s.rows)} scanned, {len(s.not_scanned)} grade C not "
                       f"scanned; {n_full} full engine runs for holdings and named stocks)"),
            ("Plan", s.plan.text()), ("Run time", f"{s.seconds:.1f} s"),
            ("Order", ORDER.format(s.near_share)),
            ("Depth rules", f"assumptions/depth_rules.json v{s.rules_version} (starting values)")] + (
        [("Note", s.note)] if s.note else [])


def header_text(s: Scan) -> str:
    return HEADER if s.weights_zero else "Screen, not a recommendation. Some weights are not 0: see desks/weights."


ORDER = ("by data grade, then fired Checks (most first), then items near a limit (within {:.1%} of it, as printed), "
         "then symbol. Not a ranking: no score, and a stock with more Checks is not worse or better by this table")
COLS = ["Stock", "Depth", "Grade", "Type", "Checks", "Near", "Missing data"]


def table_rows(s: Scan) -> list[list[str]]:
    return [[r.symbol, r.depth, r.grade, r.stock_type, str(len(r.checks)), str(len(r.near)), str(len(r.missing))]
            for r in s.rows]


def _link(r: Row, as_of: date) -> str:
    from urllib.parse import quote

    return f"/stock/{quote(r.symbol, safe='')}?as_of={as_of}"


def to_markdown(s: Scan) -> str:
    out = [f"# Screen: {s.index_id}, {s.as_of}", "", f"**{header_text(s)}**", ""]
    out += [f"- **{k}:** {v}" for k, v in head_lines(s)]
    out += ["", "## 1. Scanned", "", f"_Order: {ORDER.format(s.near_share)}._", "", "| " + " | ".join(COLS) + " |",
            "|" + "---|" * len(COLS)]
    for r in s.rows:
        out.append(f"| [{r.symbol}]({_link(r, s.as_of)}) | {r.depth} | {r.grade} | {r.stock_type} | "
                   f"{len(r.checks)} | {len(r.near)} | {len(r.missing)} |")
    out += ["", "## 2. Details", ""]
    for r in s.rows:
        out += [f"### {r.symbol}", ""] + [f"- Check: {x}" for x in r.checks] + [f"- Near a limit: {x}" for x in r.near]
        out += [f"- Missing: {x}" for x in r.missing] + (["- nothing fired, near or missing"] if not (
            r.checks or r.near or r.missing) else []) + [""]
    out += ["## 3. Not scanned (data grade C)", ""] + ([f"- [{r.symbol}]({_link(r, s.as_of)}): {r.refused}"
                                                       for r in s.not_scanned] or ["- none"])
    out += ["", "---", "", FOOT, ""]
    return "\n".join(out)


def to_html(s: Scan) -> str:
    from smt.report import CSS

    e = html.escape
    out = ["<!doctype html><html lang='en'><head><meta charset='utf-8'>",
           "<meta name='viewport' content='width=device-width, initial-scale=1'>",
           f"<title>Screen {e(s.index_id)} {s.as_of}</title><style>{CSS}</style></head><body>",
           f"<h1>Screen: {e(s.index_id)}, {s.as_of}</h1>", f"<p><strong>{e(header_text(s))}</strong></p><table>"]
    out += [f"<tr><th>{e(k)}</th><td>{e(v)}</td></tr>" for k, v in head_lines(s)] + ["</table>"]
    out += [f"<h2>1. Scanned</h2><p class='muted'><em>Order: {e(ORDER.format(s.near_share))}.</em></p><table><tr>"
            + "".join(f"<th>{e(c)}</th>" for c in COLS) + "</tr>"]
    for r in s.rows:
        cells = [f"<a href='{e(_link(r, s.as_of))}'>{e(r.symbol)}</a>", e(r.depth), e(r.grade),
                 e(r.stock_type), str(len(r.checks)), str(len(r.near)), str(len(r.missing))]
        out.append("<tr>" + "".join(f"<td>{c}</td>" for c in cells) + "</tr>")
    out += ["</table><h2>2. Details</h2>"]
    for r in s.rows:
        items = ([f"Check: {x}" for x in r.checks] + [f"Near a limit: {x}" for x in r.near]
                 + [f"Missing: {x}" for x in r.missing]) or ["nothing fired, near or missing"]
        out += [f"<h3>{e(r.symbol)}</h3><ul>"] + [f"<li>{e(x)}</li>" for x in items] + ["</ul>"]
    out += ["<h2>3. Not scanned (data grade C)</h2><ul>"]
    out += [f"<li><a href='{e(_link(r, s.as_of))}'>{e(r.symbol)}</a>: {e(r.refused)}</li>" for r in s.not_scanned] or [
        "<li>none</li>"]
    out += ["</ul>", f"<hr><p class='muted'>{e(FOOT)}</p></body></html>"]
    return "\n".join(out)


def terminal(s: Scan, limit: int | None = None) -> str:
    rows = table_rows(s)[:limit] if limit else table_rows(s)
    widths = [max(len(c), *(len(r[i]) for r in rows)) if rows else len(c) for i, c in enumerate(COLS)]
    line = lambda cells: "  ".join(x.ljust(w) for x, w in zip(cells, widths))  # noqa: E731
    out = [header_text(s), f"{s.index_id} as of {s.as_of}: {len(s.rows)} scanned, {len(s.not_scanned)} grade C not "
           f"scanned, run time {s.seconds:.1f} s", f"Order: {ORDER.format(s.near_share)}.", line(COLS)] + [line(r) for r in rows]
    if limit and len(s.rows) > limit:
        out.append(f"... {len(s.rows) - limit} more in the report")
    out += [f"not scanned {r.symbol}: {r.refused}" for r in s.not_scanned[:5]]
    if len(s.not_scanned) > 5:
        out.append(f"... {len(s.not_scanned) - 5} more not scanned in the report")
    return "\n".join(out)


def write(s: Scan, folder: Path | None = None) -> tuple[Path, Path, str]:
    from smt.report import REPORTS_DIR, _atomic, check_words

    folder = Path(folder or REPORTS_DIR)
    md, ht = to_markdown(s), to_html(s)
    check_words(md)
    check_words(ht)
    folder.mkdir(parents=True, exist_ok=True)
    pm, ph = folder / f"scan_{s.as_of}.md", folder / f"scan_{s.as_of}.html"
    _atomic(pm, md)
    _atomic(ph, ht)
    return pm, ph, md


def make_scan_report(as_of: date, lake_path: str = "data/lake", folder: Path | None = None,
                     index_id: str = "IDX:NIFTY100", named: list[str] | None = None, on_plan=print):
    s = run_scan(Lake(lake_path), as_of, index_id, named, on_plan)
    return (*write(s, folder), s)


def index_id_of(name: str) -> str:
    return name if name.upper().startswith("IDX:") else "IDX:" + name.upper()


def main(argv: list[str] | None = None) -> None:
    from dotenv import load_dotenv

    load_dotenv()  # paths only (SMT_LAKE_PATH); no key is read
    p = argparse.ArgumentParser(prog="smt.scan")
    p.add_argument("--index", default="NIFTY100")
    p.add_argument("--as-of", type=date.fromisoformat, help="default today (India time)")
    p.add_argument("--full", nargs="*", default=[], metavar="SYMBOL", help="also run these stocks at full depth")
    a = p.parse_args(argv)
    as_of = a.as_of or datetime.now(IST).date()
    pm, ph, _, s = make_scan_report(as_of, os.environ.get("SMT_LAKE_PATH", "data/lake"), None, index_id_of(a.index),
                                    a.full, on_plan=lambda t: print(t, flush=True))
    print()
    print(terminal(s, 15 if len(s.rows) > 15 else None))
    print(f"\nWrote {pm} and {ph}")


if __name__ == "__main__":
    sys.exit(main())
