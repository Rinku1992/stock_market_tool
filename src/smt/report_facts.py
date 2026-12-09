"""Extract clean-up items from an annual report (valuation stage B, step 1).

    SMT_LLM_DRY_RUN=1 python -m smt.report_facts TCS data/annual_reports/TCS_FY26.pdf --fy-end 2026-03-31
    python -m smt.report_facts TCS data/annual_reports/TCS_FY26.pdf --fy-end 2026-03-31 --filed-on YYYY-MM-DD
    SMT_LLM_DRY_RUN=1 python -m smt.report_facts TCS data/annual_reports/TCS_FY26.pdf --fy-end 2026-03-31 --set forensic
    python -m smt.report_facts code TCS data/annual_reports/TCS_FY26.pdf --fy-end 2026-03-31 --filed-on YYYY-MM-DD

    SMT_LLM_DRY_RUN=1 python -m smt.report_facts items TCS data/annual_reports/TCS_FY26.pdf --fy-end 2026-03-31 \
        --pages 225,227,228 --filed-on YYYY-MM-DD

    SMT_LLM_DRY_RUN=1 python -m smt.report_facts geography TCS data/annual_reports/TCS_FY26.pdf --fy-end 2026-03-31
    python -m smt.report_facts geography TCS data/annual_reports/TCS_FY26.pdf --fy-end 2026-03-31 --filed-on 2026-05-15
    python -m smt.report_facts geoconfirm TCS --fy-end 2026-03-31 --item geography_revenue --note "why"

`geography` prints the segment note, the geography table and the major-customer sentence (code), then asks the LLM to
list the region rows (one call, one page); code checks and reconciles them (smt.sources.geography). `geoconfirm`
confirms a year's region rows, or the major-customer row, only when every check passed.
`items` asks for each listed contingent liability item with its quote; code checks and adds them (needs review).
`oneoff` proposes a one-off item from a results filing (stored not verified, with the checks); `confirm --entry` confirms
it only when every check passed.
`notfound` records an owner's decision that an item stays not found, with the reason shown on the page.
`code` stores the items found by code search alone (contingent_unquantified_matter, auditor_other_matter): no LLM.

--filed-on is the date the annual report was filed (it becomes published_at). It is needed to store
anything and is never guessed. A dry run makes no LLM call and stores nothing.

Owner review (appends a new row, never edits one):

    python -m smt.report_facts confirm TITAN:lease_liabilities_current:2026-03-31 --note "why"
    python -m smt.report_facts correct TCS:lease_liabilities_noncurrent:2026-03-31 --value 9453 --note "why"
    python -m smt.report_facts add TITAN data/annual_reports/TITAN_FY26.pdf --item rd_expense_standalone \
        --fy-end 2026-03-31 --value 32.28 --unit crore --page 141 --quote "c) Total 32.28 26.35" \
        --filed-on 2026-07-03 --note "why"
"""

import argparse
import hashlib
import json
import os
import sys
from datetime import date, timedelta
from pathlib import Path

from smt.data.adapter import ingest
from smt.data.lake import Lake
from smt.data.members import symbol_to_isin
from smt.llm import ClaudeClient
from smt.sources.annual_report import (FORENSIC_ITEMS, ITEM_BY_NAME, NOT_FOUND, ReportFactsRecord, candidate_pages,
                                       emphasis_by_code, extract, extract_by_code, extract_forensic, fact_rows, pdf_pages,
                                       plan_forensic)
from smt.sources.owner_review import OwnerConfirmation, OwnerCorrection, OwnerEntry, find_row
from smt.store import FeatureStore


def _lake() -> Lake:
    return Lake(os.environ.get("SMT_LAKE_PATH", "data/lake"))


def _isin(lake: Lake, symbol: str, given: str | None, p: argparse.ArgumentParser) -> str:
    isin = given or symbol_to_isin(lake).get(symbol.upper())
    if not isin:
        p.error(f"{symbol} is not in your holdings or the Nifty 100 list. Add --isin.")
    return isin


def confirm(argv: list[str]) -> None:
    p = argparse.ArgumentParser(prog="smt.report_facts confirm")
    p.add_argument("row", help="SYMBOL:item:fiscal-year-end, e.g. TITAN:lease_liabilities_current:2026-03-31")
    p.add_argument("--note", required=True, help="why the row is confirmed")
    p.add_argument("--entry", help="one_off_item only: the row's entry_ref")
    p.add_argument("--raw", help="one_off_item only: confirm the proposal stored from this raw payload (sha256 "
                                 "prefix), when an earlier confirm of the same row is newer")
    p.add_argument("--isin")
    args = p.parse_args(argv)
    try:
        symbol, item, fy = args.row.split(":")
        fy = date.fromisoformat(fy)
    except ValueError:
        p.error("row must be SYMBOL:item:YYYY-MM-DD")
    lake = _lake()
    if args.raw:
        if item != "one_off_item":
            p.error("--raw is for one_off_item rows")
        from smt.sources.owner_review import find_proposal
        try:
            row = find_proposal(lake, _isin(lake, symbol, args.isin, p), item, fy, args.entry, args.raw)
        except LookupError as e:
            p.error(str(e))
    else:
        row = find_row(lake, _isin(lake, symbol, args.isin, p), item, fy, args.entry)
    if item == "one_off_item" and not (row["check_note"] or "").startswith("proposed one-off, every check passed"):
        p.error(f"this one-off row did not pass every check, so it is not confirmed: {row['check_note']}")
    adapter = OwnerConfirmation(row, args.note)
    ingest(adapter, lake)
    new = adapter.parse(adapter.fetch())[0]
    shown = f"Rs {new['value'] / 1e7:,.2f} crore" if new["value"] is not None else repr(new["value_text"])
    print(f"Confirmed {symbol.upper()} {item} {fy}: {shown}, page {new['page']}. "
          f"New row appended (verified True; was: {row['check_note'] or '-'}).")


def correct(argv: list[str]) -> None:
    p = argparse.ArgumentParser(prog="smt.report_facts correct")
    p.add_argument("row", help="SYMBOL:item:fiscal-year-end")
    p.add_argument("--value", required=True, help="the right number in the row's unit, e.g. 9453 for Rs 9,453 crore")
    p.add_argument("--note", required=True, help="why the value is corrected")
    p.add_argument("--isin")
    args = p.parse_args(argv)
    try:
        symbol, item, fy = args.row.split(":")
        fy = date.fromisoformat(fy)
    except ValueError:
        p.error("row must be SYMBOL:item:YYYY-MM-DD")
    lake = _lake()
    row = find_row(lake, _isin(lake, symbol, args.isin, p), item, fy)
    adapter = OwnerCorrection(row, args.value, args.note)
    ingest(adapter, lake)
    new = adapter.parse(adapter.fetch())[0]
    was = f"Rs {row['value'] / 1e7:,.2f} crore" if row["value"] is not None else "-"
    print(f"Corrected {symbol.upper()} {item} {fy}: {was} -> Rs {new['value'] / 1e7:,.2f} crore ({new['unit']}). "
          f"New row appended (verified True); quote kept: {new['quote']!r}")


def add(argv: list[str]) -> None:
    p = argparse.ArgumentParser(prog="smt.report_facts add")
    p.add_argument("symbol"); p.add_argument("pdf")
    p.add_argument("--item", required=True)
    p.add_argument("--fy-end", type=date.fromisoformat, required=True,
                   help="the date the figure is for: fiscal year end, or the balance sheet date for a balance sheet item "
                        "such as gold_on_loan (may be a half-year end, e.g. 2026-09-30)")
    p.add_argument("--value", required=True, help="as printed, e.g. 32.28"); p.add_argument("--unit", required=True)
    p.add_argument("--page", type=int, required=True, help="PDF page number, from 1 (annual report or results PDF)")
    p.add_argument("--quote", required=True, help="exact text from that page")
    p.add_argument("--filed-on", type=date.fromisoformat, required=True, help="date the PDF was filed (becomes published_at)")
    p.add_argument("--note", required=True); p.add_argument("--isin")
    args = p.parse_args(argv)
    lake = _lake()
    pages = pdf_pages(args.pdf)
    if not 1 <= args.page <= len(pages):
        p.error(f"page {args.page} is not in the PDF (1 to {len(pages)})")
    adapter = OwnerEntry(instrument_id=_isin(lake, args.symbol, args.isin, p), item=args.item, fiscal_year_end=args.fy_end,
                         value=args.value, unit=args.unit, page=args.page, quote=args.quote,
                         page_text=pages[args.page - 1], note=args.note, filed_on=args.filed_on,
                         pdf_file=Path(args.pdf).name, pdf_sha256=hashlib.sha256(Path(args.pdf).read_bytes()).hexdigest())
    ingest(adapter, lake)
    new = adapter.parse(adapter.fetch())[0]
    print(f"Added {args.symbol.upper()} {args.item} {args.fy_end}: Rs {new['value'] / 1e7:,.2f} crore, page {args.page}, "
          f"verified True; check note: {new['check_note']}\n    quote: {new['quote']!r}")


def adapter_sha(adapter) -> str:
    return hashlib.sha256(adapter.fetch()).hexdigest()[:12]


def one_off(argv: list[str]) -> None:
    from smt.data.financials import load_financials
    from smt.sources.owner_review import OwnerOneOff

    p = argparse.ArgumentParser(prog="smt.report_facts oneoff")
    p.add_argument("symbol"); p.add_argument("pdf")
    p.add_argument("--quarter-end", type=date.fromisoformat, required=True)
    p.add_argument("--entry", required=True, help="a short name for this row, e.g. labour-codes")
    p.add_argument("--amount", type=float, required=True, help="crore before tax, + gain, - loss, as in the quote")
    p.add_argument("--after-tax", type=float, help="crore after tax, only if the filing states it")
    p.add_argument("--booked-in", required=True)
    p.add_argument("--page", type=int, required=True); p.add_argument("--quote", required=True)
    p.add_argument("--filed-on", type=date.fromisoformat, required=True)
    p.add_argument("--note", default=""); p.add_argument("--isin")
    p.add_argument("--class", dest="cls", choices=["one_time", "non_operating", "management_excluded"],
                   help="v4: the class (the company's own words decide it; the engine does not judge)")
    p.add_argument("--document", choices=["results_notes", "press_release"], help="v4: where the quote is")
    p.add_argument("--xbrl-line", help="v4: the line the filed XBRL puts it in, when known (e.g. other_income)")
    p.add_argument("--ties", help="JSON file: {'reconcile': {label, line_item, reported: {page, quote, crore}, "
                                  "stated: {...}, items_crore: [...]}, 'after_tax': {reported: {...}, stated: {...}}}")
    args = p.parse_args(argv)
    lake = _lake()
    isin = _isin(lake, args.symbol, args.isin, p)
    pages = pdf_pages(args.pdf)
    if not 1 <= args.page <= len(pages):
        p.error(f"page {args.page} is not in the PDF (1 to {len(pages)})")
    fin = load_financials(lake, isin, args.filed_on + timedelta(days=1), consolidated=True)
    filed = lambda item: next((r["value"] / 1e7 for r in fin if r["period_end"] == args.quarter_end  # noqa: E731
                               and r["period_type"] == "Q" and r["line_item"] == item), None)
    ties = json.loads(Path(args.ties).read_text()) if args.ties else {}
    rec = ties.get("reconcile")
    adapter = OwnerOneOff(instrument_id=isin, quarter_end=args.quarter_end, entry_ref=args.entry, value_crore=args.amount,
                          after_tax_crore=args.after_tax, booked_in=args.booked_in, page=args.page, quote=args.quote,
                          page_text=pages[args.page - 1], other_income_crore=filed("other_income"), filed_on=args.filed_on,
                          pdf_file=Path(args.pdf).name, pdf_sha256=hashlib.sha256(Path(args.pdf).read_bytes()).hexdigest(),
                          note=args.note, one_off_class=args.cls, document=args.document, xbrl_line=args.xbrl_line,
                          pages={i + 1: t for i, t in enumerate(pages)}, reconcile=rec,
                          after_tax_tie=ties.get("after_tax"),
                          filed_reported_crore=filed(rec["line_item"]) if rec and rec.get("line_item") else None)
    ingest(adapter, lake)
    new = adapter.parse(adapter.fetch())[0]
    at = new["after_tax_value"]
    print(f"Proposed {args.symbol.upper()} one_off_item {args.quarter_end} [{args.entry}] ({args.cls or 'no class'}, "
          f"{args.document or '-'}): {args.amount:+,} crore before tax, after tax "
          f"{'not stated' if at is None else f'{at / 1e7:+,.0f} crore'}, booked in {args.booked_in}"
          f"{f' (XBRL: {args.xbrl_line})' if args.xbrl_line else ''}, page {args.page}; verified False; "
          f"check note: {new['check_note']}\n    quote: {args.quote!r}\n    raw: {adapter_sha(adapter)}")


def not_found(argv: list[str]) -> None:
    from smt.sources.owner_review import OwnerNotFound

    p = argparse.ArgumentParser(prog="smt.report_facts notfound")
    p.add_argument("row", help="SYMBOL:item:fiscal-year-end")
    p.add_argument("--reason", required=True, help="shown on the page as 'not found: <reason>'")
    p.add_argument("--note", required=True, help="the owner's decision, for the record")
    p.add_argument("--isin")
    args = p.parse_args(argv)
    try:
        symbol, item, fy = args.row.split(":")
        fy = date.fromisoformat(fy)
    except ValueError:
        p.error("row must be SYMBOL:item:YYYY-MM-DD")
    lake = _lake()
    isin = _isin(lake, symbol, args.isin, p)
    try:
        was = find_row(lake, isin, item, fy)
    except LookupError:
        was = None
    adapter = OwnerNotFound(isin, item, fy, args.reason, args.note, was=was)
    ingest(adapter, lake)
    new = adapter.parse(adapter.fetch())[0]
    print(f"Recorded {symbol.upper()} {item} {fy}: value None, verified {new['verified']}; check note: "
          f"{new['check_note']}")


def items(argv: list[str]) -> None:
    from smt.sources.annual_report import contingent_note, extract_contingent_items, sum_item_rows

    p = argparse.ArgumentParser(prog="smt.report_facts items")
    p.add_argument("symbol"); p.add_argument("pdf")
    p.add_argument("--fy-end", type=date.fromisoformat, required=True)
    p.add_argument("--filed-on", type=date.fromisoformat)
    p.add_argument("--pages", required=True, help="PDF pages to send, e.g. 225,227,228")
    p.add_argument("--isin")
    args = p.parse_args(argv)
    lake = _lake()
    isin = _isin(lake, args.symbol, args.isin, p)
    llm = ClaudeClient(FeatureStore(os.environ.get("SMT_DB_PATH", "data/smt.duckdb")))
    if not llm.dry_run and args.filed_on is None:
        p.error("--filed-on is needed to store facts. It is never guessed.")
    pages = pdf_pages(args.pdf)
    note = contingent_note(pages)
    if note is None:
        p.error("no contingent liabilities note found in the consolidated statements")
    num, text, spans = note
    print(f"{args.symbol.upper()}: contingent liabilities note {num}, pages {spans[0][0]} to {spans[-1][0]}")
    ex = extract_contingent_items(llm, args.pdf, args.symbol.upper(), isin, args.fy_end, args.filed_on,
                                  [int(x) for x in args.pages.split(",")], text, pages=pages)
    if llm.dry_run:
        print(f"Dry run: estimated tokens {llm.dry_run_tokens:,}. Nothing stored.")
        return
    ingest(ReportFactsRecord(ex), lake)
    years = [args.fy_end, args.fy_end.replace(year=args.fy_end.year - 1)]
    rows, checked = sum_item_rows(ex, ex.calls[0], years)
    print(f"Stored. Tokens used this run: {llm.run_tokens:,}. Items returned: {len(checked)}")
    for i in checked:
        v = f"Rs {i['value'] / 1e7:,.2f} crore" if i["value"] is not None else "-"
        print(f"- item {i['label']!r} FY ending {i['fiscal_year_end']}: {v}; page {i['page']}; check: "
              f"{i['why'] or 'passed (quote on the page word for word, number in the quote)'}\n    quote: {i['quote']!r}")
    print_rows(rows)


def print_geography_plan(symbol: str, pages: list[str]) -> tuple[list[int], int | None]:
    """Part A: the segment note, the geography table and the major-customer sentence, found by code (no LLM)."""
    import re as _re

    from smt.sources.geography import (_GEO_HEAD, _YEAR_HEAD, geography_page, major_customer_by_code,
                                       segment_note_pages)
    note = segment_note_pages(pages)
    print(f"{symbol}: consolidated segment note pages {note or 'not found'} (code search, no LLM)")
    for n in note:
        heads = [ln.strip() for ln in pages[n - 1].split("\n")
                 if _re.match(r"^\s*(\(?[a-z]\)|\d{1,2}\)?\s+[A-Z]|Information\s+(regarding|about)|"
                              r"Summarised|[A-Z][a-z]+ (Income|assets|revenues?))", ln) and len(ln.strip()) < 110]
        print(f"  page {n}: headings {heads}")
    geo = geography_page(pages, note)
    if geo is None:
        print("  geography table: not found")
    else:
        t = pages[geo - 1]
        m = _GEO_HEAD.search(t)
        print(f"  geography table: page {geo}; heading line {t[t.rfind(chr(10), 0, m.start()) + 1:t.find(chr(10), m.end())].strip()!r}")
        years = [int(y.group(1) or y.group(2)) for y in _YEAR_HEAD.finditer(t)]
        print(f"    year headings on the page, in printed order: {years}")
    mc = major_customer_by_code(pages, note)
    print(f"  major-customer sentence: {mc['value_text'] or 'not found'}; page {mc['page']}; {mc['check_note']}\n"
          f"    quote: {mc['quote']!r}")
    return note, geo


def geography(argv: list[str]) -> None:
    from smt.analysts.valuation import Fin
    from smt.analysts.forensic_notes import fy_total
    from smt.data.financials import load_financials
    from smt.sources.annual_report import Extraction
    from smt.sources.geography import (GEO_MAX_OUTPUT_TOKENS, GEO_SYSTEM, build_geo_prompt, geo_rows,
                                       major_customer_by_code)

    p = argparse.ArgumentParser(prog="smt.report_facts geography")
    p.add_argument("symbol"); p.add_argument("pdf")
    p.add_argument("--fy-end", type=date.fromisoformat, required=True)
    p.add_argument("--filed-on", type=date.fromisoformat)
    p.add_argument("--isin")
    args = p.parse_args(argv)
    lake = _lake()
    isin = _isin(lake, args.symbol, args.isin, p)
    llm = ClaudeClient(FeatureStore(os.environ.get("SMT_DB_PATH", "data/smt.duckdb")))
    if not llm.dry_run and args.filed_on is None:
        p.error("--filed-on is needed to store facts. It is never guessed.")
    pages = pdf_pages(args.pdf)
    note, geo = print_geography_plan(args.symbol.upper(), pages)
    years = [args.fy_end, args.fy_end.replace(year=args.fy_end.year - 1)]
    known = (args.filed_on + timedelta(days=1)) if args.filed_on else date.today()
    fin = Fin(load_financials(lake, isin, known, consolidated=True), "consolidated")
    filed, other = {}, {}
    for fy in years:
        v, how = fy_total(fin, fy, "revenue")
        filed[str(fy)] = None if v is None else v / 1e7
        print(f"  filed revenue from operations {fy}: {'not loaded' if v is None else f'Rs {v / 1e7:,.0f} crore'} ({how})")
        o, how_o = fy_total(fin, fy, "other_income")  # for a table on the basis "revenue including other income"
        other[str(fy)] = None if o is None else o / 1e7
        print(f"  filed other income {fy}: {'not loaded' if o is None else f'Rs {o / 1e7:,.0f} crore'} ({how_o})")
    pdf = Path(args.pdf)
    ex = Extraction(args.symbol.upper(), isin, pdf.name, hashlib.sha256(pdf.read_bytes()).hexdigest(), args.fy_end,
                    args.filed_on, llm.model_for("report_facts"), code_rows=[major_customer_by_code(pages, note)],
                    refs={"filed_revenue_crore": filed, "filed_other_income_crore": other})
    if geo is not None:
        sent = {geo: pages[geo - 1]}
        text = llm.complete(task="report_facts", system=GEO_SYSTEM, prompt=build_geo_prompt(args.symbol.upper(), years,
                                                                                          sent),
                            max_tokens=GEO_MAX_OUTPUT_TOKENS)
        ex.calls.append({"items": ["geography_revenue"], "pages": {str(k): v for k, v in sent.items()},
                         "response": text, "kind": "geo_items"})
    if llm.dry_run:
        print(f"Dry run: estimated tokens {llm.dry_run_tokens:,}. Nothing stored.")
        return
    ingest(ReportFactsRecord(ex), lake)
    print(f"Stored. Tokens used this run: {llm.run_tokens:,}")
    if ex.calls:
        _, checked, result = geo_rows(ex, ex.calls[0], years)
        for i in checked:
            v = f"Rs {i['value'] / 1e7:,.0f} crore" if i["value"] is not None else f"printed {i['printed']!r}"
            print(f"- region {i['label']!r} FY ending {i['fiscal_year_end']}: {v}; page {i['page']}; check: "
                  f"{i['why'] or 'passed (quote word for word, number in the quote, year column)'}\n"
                  f"    quote: {i['quote']!r}")
        for fy, r in result.items():
            print(f"  {fy}: {'all checks pass' if r['ok'] else 'NOT CONFIRMABLE'}; {r['summary'] or '-'}"
                  + (f"; problems: {'; '.join(r['problems'])}" if r["problems"] else "")
                  + (f"; stored as: {r['value_text']}" if r.get("value_text") else ""))
    print_rows([r for r in fact_rows(ex)])


def geo_confirm(argv: list[str]) -> None:
    """Confirm the region rows of one year (all of them, only when every row passed every check) and the
    major-customer row (only when code found the sentence on the page)."""
    from smt.sources.geography import GEO_ITEM, MAJOR_ITEM, MAJOR_PASS_PREFIX, PASS_PREFIX
    from smt.sources.owner_review import current_facts

    p = argparse.ArgumentParser(prog="smt.report_facts geoconfirm")
    p.add_argument("symbol")
    p.add_argument("--fy-end", type=date.fromisoformat, required=True)
    p.add_argument("--item", choices=[GEO_ITEM, MAJOR_ITEM], required=True)
    p.add_argument("--note", required=True)
    p.add_argument("--isin")
    args = p.parse_args(argv)
    lake = _lake()
    isin = _isin(lake, args.symbol, args.isin, p)
    rows = [r for r in current_facts(lake, isin) if r["item"] == args.item and r["fiscal_year_end"] == args.fy_end]
    if not rows:
        p.error(f"no {args.item} rows for {args.symbol.upper()} {args.fy_end}")
    prefix = PASS_PREFIX if args.item == GEO_ITEM else MAJOR_PASS_PREFIX
    from smt.analysts.business_model import extraction_of
    if len({extraction_of(r) for r in rows}) != 1:
        p.error("not confirmed: this year's rows come from more than one extraction (a region renamed or dropped "
                "between reports); re-run geography on one report and review by hand")
    bad = [r for r in rows if not (r["verified"] or (r["check_note"] or "").startswith(prefix))]
    if bad:
        p.error("not confirmed, a row did not pass every check: " +
                "; ".join(f"{r.get('entry_ref') or r['item']}: {r['check_note']}" for r in bad))
    for r in rows:
        if r["verified"]:
            print(f"Already verified: {r.get('entry_ref') or r['item']}")
            continue
        ingest(OwnerConfirmation(r, args.note), lake)
        shown = f"Rs {r['value'] / 1e7:,.0f} crore" if r["value"] is not None else repr(r["value_text"])
        print(f"Confirmed {args.symbol.upper()} {args.item} {args.fy_end} {r.get('entry_ref') or ''}: {shown}, "
              f"page {r['page']}")


def by_code(argv: list[str]) -> None:
    p = argparse.ArgumentParser(prog="smt.report_facts code")
    p.add_argument("symbol"); p.add_argument("pdf")
    p.add_argument("--fy-end", type=date.fromisoformat, required=True)
    p.add_argument("--filed-on", type=date.fromisoformat, required=True, help="date the annual report was filed")
    p.add_argument("--isin")
    args = p.parse_args(argv)
    lake = _lake()
    ex = extract_by_code(args.pdf, args.symbol.upper(), _isin(lake, args.symbol, args.isin, p), args.fy_end,
                         args.filed_on)
    ingest(ReportFactsRecord(ex), lake)
    print(f"{args.symbol.upper()}: items found by code search (no LLM call), stored in report_facts:")
    print_rows(fact_rows(ex))


def print_rows(rows: list[dict]) -> None:
    for r in sorted(rows, key=lambda r: (r["item"], r["fiscal_year_end"])):
        v = (f"Rs {r['value'] / 1e7:,.2f} crore" if r["value"] is not None else
             repr(r["value_text"]) if r.get("value_text") is not None else "-")
        print(f"- {r['item']} FY ending {r['fiscal_year_end']}: value {v}; page {r['page']}; verified {r['verified']}; "
              f"check note: {r['check_note'] or '-'}\n    quote: {r['quote']!r}")


def print_forensic_plan(symbol: str, pages: list[str]) -> None:
    """Pages chosen per item, before any LLM call (code only)."""
    calls, missing, audit = plan_forensic(pages)
    print(f"{symbol}: pages chosen per item (PDF page numbers, code only, before any LLM call)")
    for it in FORENSIC_ITEMS:
        if it.kind == "number":
            sent = [pg for c in calls if it.name in c.items for pg in c.pages]
            cands = sorted(candidate_pages(pages, it))
            print(f"  {it.name}: sent {sent or 'none'}; keyword candidates {cands or 'none'}")
        elif it.by_code:
            print(f"  {it.name}: found by code search (no LLM); stored with 'python -m smt.report_facts code'")
        elif it.name == "emphasis_of_matter" and emphasis_by_code(pages):
            print(f"  {it.name}: decided by code ('no' held for your review; report pages {audit[0]} onward searched)")
        else:
            print(f"  {it.name}: sent {audit or 'none'} (consolidated auditor's report: first page and signature page)")
    print(f"  calls: {len(calls)} for numbers" + (" + 1 for the auditor items" if audit else ""))


def main(argv: list[str] | None = None) -> None:
    from dotenv import load_dotenv

    load_dotenv(".env")
    argv = sys.argv[1:] if argv is None else argv
    if argv and argv[0] == "confirm":
        return confirm(argv[1:])
    if argv and argv[0] == "correct":
        return correct(argv[1:])
    if argv and argv[0] == "add":
        return add(argv[1:])
    if argv and argv[0] == "code":
        return by_code(argv[1:])
    if argv and argv[0] == "items":
        return items(argv[1:])
    if argv and argv[0] == "oneoff":
        return one_off(argv[1:])
    if argv and argv[0] == "notfound":
        return not_found(argv[1:])
    if argv and argv[0] == "geography":
        return geography(argv[1:])
    if argv and argv[0] == "geoconfirm":
        return geo_confirm(argv[1:])
    p = argparse.ArgumentParser(prog="smt.report_facts")
    p.add_argument("symbol")
    p.add_argument("pdf")
    p.add_argument("--fy-end", type=date.fromisoformat, required=True, help="fiscal year end of the report, e.g. 2026-03-31")
    p.add_argument("--filed-on", type=date.fromisoformat, help="date the annual report was filed (needed to store)")
    p.add_argument("--isin")
    p.add_argument("--set", choices=["cleanup", "forensic"], default="cleanup",
                   help="cleanup: leases, R&D, ESOP (default); forensic: contingent liabilities, related parties, "
                        "borrowing costs capitalised, auditor opinion, emphasis of matter, auditor firm")
    args = p.parse_args(argv)
    lake = _lake()
    isin = _isin(lake, args.symbol, args.isin, p)
    store = FeatureStore(os.environ.get("SMT_DB_PATH", "data/smt.duckdb"))
    llm = ClaudeClient(store)
    if not llm.dry_run and args.filed_on is None:
        p.error("--filed-on (the date the annual report was filed) is needed to store facts. It is never guessed.")
    if args.set == "forensic":
        pages = pdf_pages(args.pdf)
        print_forensic_plan(args.symbol.upper(), pages)
        ex = extract_forensic(llm, args.pdf, args.symbol.upper(), isin, args.fy_end, args.filed_on, pages=pages)
    else:
        ex = extract(llm, args.pdf, args.symbol.upper(), isin, args.fy_end, args.filed_on)
    n = len(ex.calls)
    print(f"\n{args.symbol.upper()}: {n} LLM call(s) planned; items with no candidate page: {', '.join(ex.not_searched) or 'none'}")
    for c in ex.calls:
        print(f"  items {', '.join(c['items'])} on PDF pages {', '.join(c['pages'])} "
              f"({sum(len(t) for t in c['pages'].values()):,} characters)")
    if llm.dry_run:
        print(f"Dry run: estimated tokens {llm.dry_run_tokens:,} (input estimate + full output allowance). Nothing stored.")
        return
    ingest(ReportFactsRecord(ex), lake)
    print(f"\nStored in report_facts. Tokens used this run: {llm.run_tokens:,}; cache hits: {llm.cache_hits}.")
    groups = {"VERIFIED": [], "NEEDS REVIEW (confirm the column)": [], "NOT FOUND (value left empty, never zero)": [],
              "NOT VERIFIED (failed a check; never used)": []}
    for r in sorted(fact_rows(ex), key=lambda r: (r["item"], r["fiscal_year_end"])):
        note = r["check_note"] or ""
        key = ("VERIFIED" if r["verified"] else "NEEDS REVIEW (confirm the column)" if note.startswith("needs review")
               else "NOT FOUND (value left empty, never zero)" if note.startswith(NOT_FOUND)
               else "NOT VERIFIED (failed a check; never used)")
        groups[key].append(r)
    for title, rows in groups.items():
        print(f"\n{title}: {len(rows)}")
        print_rows(rows)


if __name__ == "__main__":
    main()
