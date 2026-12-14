"""Forensic notes (equity research desk): the annual report notes part of "Forensic accounts". Code only, no LLM.

Reads VERIFIED report_facts rows only (LLM rows that passed every code check, or rows the owner confirmed). A row
that is missing, failed a check or still waits for the owner's review is "not found in the annual report facts":
never zero, never guessed. Limits come from src/smt/assumptions/forensic_limits.json ("starting values, judgement not
measured"); a ratio strictly above its limit gives a "Check:" line. Views are neutral.

For the latest fiscal year with any forensic row:
1. contingent liabilities / net worth (owners' equity at the year end); Check above the limit. Lenders: printed, no
   check, because guarantees and similar commitments are part of a lender's business;
2. related-party loans outstanding / net worth;
3. related-party purchases / total expenses (the year's 4 quarters, or the full-year figure filed in March);
4. related-party sales / revenue (same);
5. borrowing costs capitalised / finance costs;
6. auditor's opinion: Check when not "unmodified"; emphasis of matter "yes": Check with the quote;
7. auditor's Other Matter paragraph and a contingent matter with no amount: "yes" gives a Check with the quote (first
   300 characters) and the page; no amount is computed from them;
8. audit firm: printed; when both years are verified and the firm differs, Check "auditor changed".
"""

import json
import re
from datetime import date
from pathlib import Path

from smt.analysts import adjustments as adj
from smt.analysts.base import AnalystContext, LimitBook
from smt.analysts.valuation import _base, _report
from smt.router import LENDER
from smt.schema import AnalystReport
from smt.sources.annual_report import has_gap_number

AID = "forensic_notes"
SETTINGS = Path(__file__).resolve().parents[1] / "assumptions" / "forensic_limits.json"
NOT_FOUND = "not found in the annual report facts"
LENDER_NOTE = "no check for lenders: guarantees and similar commitments are part of a lender's business"
QUOTE_CHARS = 300
FORENSIC = ("contingent_liabilities_total", "related_party_loans_outstanding", "related_party_purchases",
            "related_party_sales", "borrowing_costs_capitalised", "auditor_opinion", "emphasis_of_matter",
            "auditor_firm", "contingent_unquantified_matter", "auditor_other_matter")
# (item, label, feature, limit key, base name, how the base is found)
RATIOS = (
    ("contingent_liabilities_total", "Contingent liabilities", "fn_contingent_share", "contingent_share", "net worth"),
    ("related_party_loans_outstanding", "Related-party loans outstanding", "fn_rp_loans_share", "rp_loans_share",
     "net worth"),
    ("related_party_purchases", "Related-party purchases", "fn_rp_purchases_share", "rp_purchases_share",
     "total expenses"),
    ("related_party_sales", "Related-party sales", "fn_rp_sales_share", "rp_sales_share", "revenue"),
    ("borrowing_costs_capitalised", "Borrowing costs capitalised", "fn_borrowing_costs_capitalised_share",
     "borrowing_costs_capitalised_share", "finance costs"),
)


# ---------------------------------------------------------------- pure functions

def load_limits(path: Path | None = None) -> dict:
    return json.loads((path or SETTINGS).read_text())


def share(x: float | None, base: float | None) -> float | None:
    return None if x is None or base is None or base <= 0 else x / base


def above(x: float, limit: float) -> bool:
    return x > limit


def verified(row: dict | None) -> bool:
    return bool(row) and row["verified"] is True


def short_quote(quote: str | None) -> str:
    """The quote as printed (spaces joined), at most 300 characters, in curly quotes; never one with a broken number."""
    if not quote:
        return "(no quote)"
    if has_gap_number(quote):
        return "(quote not printed: a number in it shows a gap in the PDF text)"
    q = re.sub(r"\s+", " ", quote).strip().replace("“", '"').replace("”", '"')
    return "“" + (q if len(q) <= QUOTE_CHARS else q[:QUOTE_CHARS].rstrip() + "…") + "”"


def same_firm(a: str, b: str) -> bool:
    norm = lambda s: re.sub(r"[^a-z0-9]", "", s.lower())  # noqa: E731
    return norm(a) == norm(b)


def _fy(d: date) -> str:
    return f"FY{d.year % 100:02d}"


def _cr(v: float) -> str:
    return f"Rs {v / 1e7:,.0f} crore"


def _pct(x: float) -> str:
    return f"{x:.1%}"


def fy_total(fin, fy: date, item: str) -> tuple[float | None, str]:
    """The fiscal year's figure: 4 quarters added up, else the full-year figure filed with the March results."""
    v, missing = fin.ttm(fy, item)
    if v is not None:
        return v, "4 quarters added up"
    full = fin.get(fy, "A", item)
    if full is not None:
        return full, "full-year figure filed"
    return None, f"quarter(s) {', '.join(map(str, missing))} not loaded and no full-year figure"


def base_value(fin, fy: date, name: str) -> tuple[float | None, str]:
    if fin is None:
        return None, "no results loaded"
    if name == "net worth":
        v = fin.get(fy, "I", "equity_owners")
        return (v, f"owners' equity on {fy}") if v is not None else (None, f"owners' equity on {fy} not loaded")
    item = {"total expenses": "total_expenses", "revenue": "revenue", "finance costs": "finance_costs"}[name]
    v, how = fy_total(fin, fy, item)
    return (v, f"{name} for {_fy(fy)}, {how}") if v is not None else (None, f"{name} for {_fy(fy)}: {how}")


# ---------------------------------------------------------------- analyst

def forensic_notes(ctx: AnalystContext) -> AnalystReport:
    b = _base(ctx)
    st = load_limits()
    lim, label = st["limits"], st["label"]
    book = LimitBook(st, SETTINGS)
    facts = {k: r for k, r in adj.facts_asof(ctx.lake, ctx.instrument_id, ctx.as_of).items() if k[0] in FORENSIC}
    gaps = list(b.gaps) if b else []
    if not facts:
        for it in FORENSIC:
            gaps.append(f"{it.replace('_', ' ')}: {NOT_FOUND}")
        return _report(ctx, AID, "Forensic notes: no annual report notes loaded for this stock; every item is "
                       f"{NOT_FOUND}.", b, gaps)
    fy = max(fy for (_, fy) in facts)
    fy0 = fy.replace(year=fy.year - 1)
    lender = b is not None and b.st.label == LENDER
    parts = [f"Annual report notes for {_fy(fy)} (year to {fy}), verified rows only; limits are {label}."]
    feats, checks = {}, []

    def row(item, year=fy):
        r = facts.get((item, year))
        return r if verified(r) else None

    def not_found(item, name):
        pending = facts.get((item, fy))
        note = (pending or {}).get("check_note") or ""
        if (pending and pending["extractor"] == "owner" and pending["value"] is None and not pending["value_text"]
                and note.startswith("not found: ")):
            parts.append(f"{name}: {note}.")  # the owner's decision with its reason, e.g. "the note prints no total"
            gaps.append(f"{item.replace('_', ' ')}: {note}")
            return
        parts.append(f"{name}: {NOT_FOUND}.")
        waiting = pending and not verified(pending) and (pending["value"] is not None or pending["value_text"])
        gaps.append(f"{item.replace('_', ' ')}: {NOT_FOUND}" + ("; a row waits for the owner's review" if waiting else ""))

    for item, name, key, limit_key, base_name in RATIOS:
        r = row(item)
        if r is None or r["value"] is None:
            not_found(item, name)
            continue
        summed = "added by code" in f"{r.get('check_note') or ''} {r.get('source_ref') or ''}"
        s = f"{name} {_cr(r['value'])}" + (" (code sum of listed items, no printed total)" if summed else "") + \
            f" (page {r['page']}"
        r0 = row(item, fy0)
        s += f"; {_fy(fy0)} {_cr(r0['value'])})" if r0 and r0["value"] is not None else f"; {_fy(fy0)}: {NOT_FOUND})"
        base, how = base_value(b.fin if b else None, fy, base_name)
        x = share(r["value"], base)
        if x is None:
            why = how if base is None else f"{base_name} is not positive"
            parts.append(f"{s}; share of {base_name} not computed ({why}).")
            gaps.append(f"{name.lower()} / {base_name}: not computed ({why})")
            continue
        feats[key] = x
        s += f" = {_pct(x)} of {base_name} {_cr(base)} ({how})"
        if item == "contingent_liabilities_total" and lender:
            parts.append(f"{s}; {LENDER_NOTE}.")
            continue
        parts.append(s + ".")
        text = f"Check: {name.lower()} are {_pct(x)} of {base_name}, above {_pct(lim[limit_key])}."
        if book.check(limit_key, f"{name} / {base_name}", x, "above", "pct", above(x, lim[limit_key]), text):
            checks.append(text)

    op = row("auditor_opinion")
    if op is None:
        not_found("auditor_opinion", "Auditor's opinion")
    else:
        parts.append(f"Auditor's opinion on the consolidated statements: {op['value_text']} (page {op['page']}).")
        if op["value_text"] != "unmodified":
            checks.append(f"Check: auditor's opinion is {op['value_text']} (page {op['page']}): "
                          f"{short_quote(op['quote'])}.")
    for item, name, check_text in (
            ("emphasis_of_matter", "Emphasis of matter", "auditor's report has an Emphasis of Matter paragraph"),
            ("auditor_other_matter", "Auditor's Other Matter paragraph", "auditor's report has an Other Matter paragraph"),
            ("contingent_unquantified_matter", "Contingent matter with no amount",
             "the contingent liabilities note lists a matter with no amount")):
        r = row(item)
        if r is None or r["value_text"] is None:
            not_found(item, name)
            continue
        parts.append(f"{name}: {r['value_text']}" + (f" (page {r['page']})." if r["value_text"] == "yes" else "."))
        if r["value_text"] == "yes":
            checks.append(f"Check: {check_text} (page {r['page']}): {short_quote(r['quote'])}.")
    firm, firm0 = row("auditor_firm"), row("auditor_firm", fy0)
    if firm is None:
        not_found("auditor_firm", "Audit firm")
    else:
        s = f"Audit firm: {firm['value_text']} (page {firm['page']})"
        if firm0 is None:
            parts.append(s + f"; auditor change not checked ({_fy(fy0)} firm {NOT_FOUND}).")
            gaps.append(f"auditor change: {_fy(fy0)} audit firm {NOT_FOUND}")
        elif same_firm(firm["value_text"], firm0["value_text"]):
            parts.append(s + f"; same firm in {_fy(fy0)}.")
        else:
            parts.append(s + ".")
            checks.append(f"Check: auditor changed: {_fy(fy0)} {firm0['value_text']}, {_fy(fy)} {firm['value_text']}.")
    parts += checks
    return book.attach(_report(ctx, AID, " ".join(parts), b, gaps, feats))
