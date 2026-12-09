"""Business model part 2: revenue by geography and the major-customer statement, from the consolidated segment note of
an annual report.

- geography_revenue: the LLM lists the rows of the geography revenue table (region, value, year, page, quote) and adds
  nothing. Code checks each row: quote on the page word for word, the number in the quote, and the year (the row's
  amounts are read in the order of the two year headings above the table). Code then adds the regions up per year and
  compares them with the table's printed total (found by code on the line after the last region) and with consolidated
  revenue from operations from the filed results (within 0.5%). Code also reads the table heading: a stated basis
  other than plain revenue stops the confirmation, with two exceptions (owner's decisions, 9 Dec 2026):
  1. basis "revenue including other income": confirmable when the heading says so and the rows add up, within 0.5%, to
     filed revenue from operations plus filed other income for that year. The basis is stored (value_text) and printed;
     shares are of the table's own total.
  2. printed total only: when filed revenue for a year is not loaded, the year is confirmable when its rows add up
     EXACTLY to the total printed in the same table and the total line reads as one amount per year column (read by
     code from the page, so it is on the page word for word). Labelled "reconciled to the printed total only". A number
     printed with a gap ("25 907") is read as one number and confirmable only when it makes the rows equal the printed
     total exactly.
  Rows are stored with verified = false and a check note. A year whose rows all pass every check carries
  "proposed region row, every check passed: ..."; only those rows can be confirmed (report_facts geoconfirm).
- major_customer: found by code, no LLM. The sentence in the consolidated segment note that mentions a customer, 10%
  (or ten per cent) and revenue. "no" when the sentence says no customer reaches 10%; "yes" when it does not deny it.
  No sentence: "not found", never "no".
"""

import re
from datetime import date
from decimal import Decimal, InvalidOperation

from smt.sources.annual_report import (_ABBR, UNITS, Item, _squash, check_fact, is_consolidated_page, parse_response,
                                       published_at_for)

GEO_ITEM = "geography_revenue"
MAJOR_ITEM = "major_customer"
GEO_DEF = Item(GEO_ITEM, "Revenue by geography (one row per region)", ())
GEO_MAX_OUTPUT_TOKENS = 1_500
RECONCILE_TOLERANCE = 0.005  # 0.5% of filed revenue from operations
PASS_PREFIX = "proposed region row, every check passed"
MAJOR_PASS_PREFIX = "proposed by code"
SEGMENT_NOTE_MAX_PAGES = 5
# how a year's regions were reconciled; stored with the basis in value_text ("basis <basis>; <how>")
REC_FILED = "reconciled to filed revenue from operations"
REC_FILED_OI = "reconciled to filed revenue from operations plus other income"
REC_PRINTED = "reconciled to the printed total only"
PLAIN_BASIS = "revenue from operations"
_INCL_OI = re.compile(r"(?<!\bnot\s)(?<!\bwithout\s)including\s+other\s+income", re.I)  # "not including": no
NOT_FOUND = "not found"

_SEG_HEAD = re.compile(r"^\s*(\d{1,2})\s*[).]?\s+segment\s+(information|reporting)\b", re.I | re.M)
_GEO_HEAD = re.compile(r"geograph\w*\s+(revenue|information)", re.I)
_YEAR_HEAD = re.compile(r"March\s+31,?\s+(\d{4})|31(?:st)?\s+March,?\s+(\d{4})", re.I)
_FOOTMARK = re.compile(r"\(\d{1,2}\)|\{[^}]*\}|\[[^\]]*\]|[*#†]+")
_AMT = re.compile(r"(?<![\d,.])\d{1,3}(?: \d{3})+(?![\d,])|\d[\d,]*(?:\.\d+)?")
_BASIS = re.compile(r"other\s+income|\bbefore\b|\bexcluding\b|\bnet\s+of\b|\bgross\b|\bincluding\b", re.I)
_TOTAL = re.compile(r"^[ \t]*Total\b[^\n]*", re.I | re.M)
_CUSTOMER = re.compile(r"customer|client", re.I)
_TEN = re.compile(r"\b10\s?%|ten\s+per\s*cent", re.I)
_REVENUE = re.compile(r"revenue", re.I)
# "no" only when the sentence denies it for every customer ("No single customer", "None of the customers"); a denial
# word elsewhere ("no other customer") is not enough
_DENIES_ALL = re.compile(r"\b(no|none\s+of\s+(the|its|our))\s+(single\s+|one\s+|individual\s+|external\s+)?"
                         r"(customers?|clients?)\b", re.I)
_MAJOR_HEADING = re.compile(r"^\s*information\s+about\s+major\s+customers?\s*$", re.I)


# ---------------------------------------------------------------- finding the note (code only)

def segment_note_pages(pages: list[str]) -> list[int]:
    """Consolidated pages of the segment note: from its heading page, up to 5 pages. The first heading whose range has
    a geography table wins, else the first heading."""
    ranges = []
    for i, t in enumerate(pages, 1):
        if is_consolidated_page(t) and _SEG_HEAD.search(t):
            ranges.append([n for n in range(i, min(i + SEGMENT_NOTE_MAX_PAGES, len(pages) + 1))
                           if is_consolidated_page(pages[n - 1])])
    for r in ranges:
        if geography_page(pages, r):
            return r
    return ranges[0] if ranges else []


def geography_page(pages: list[str], note_pages: list[int]) -> int | None:
    for n in note_pages:
        t = pages[n - 1]
        if _GEO_HEAD.search(t) and _REVENUE.search(t):
            return n
    return None


def _position(page_text: str, quote: str) -> tuple[int, int] | None:
    """(start, end) of the quote in the page text, whitespace ignored; None when it is not there."""
    idx = [i for i, c in enumerate(page_text) if not c.isspace()]
    sq = "".join(page_text[i] for i in idx)
    q = _squash(quote)
    p = sq.find(q) if q else -1
    return None if p < 0 else (idx[p], idx[p + len(q) - 1] + 1)


def column_years(page_text: str, quote: str) -> list[int] | None:
    """The years of the table's two amount columns, in printed order: the last two year headings above the row."""
    pos = _position(page_text, quote)
    if pos is None:
        return None
    years = [int(m.group(1) or m.group(2)) for m in _YEAR_HEAD.finditer(page_text[:pos[0]])]
    if len(years) < 2 or years[-2] == years[-1]:
        return None
    return years[-2:]


def row_amounts(quote: str, label: str = "") -> list[tuple[Decimal, bool, str]]:
    """The amounts in a table row, in order: (value, has a gap inside it, as printed). Footnote marks such as "(1)" or
    "{refer note (b) below}" and the label are left out."""
    q = _FOOTMARK.sub(" ", quote)
    lab = _FOOTMARK.sub(" ", label).strip()
    if lab:
        m = re.search(re.escape(lab).replace(r"\ ", r"\s+"), q, re.I)
        if m:
            q = q[m.end():]
    out = []
    for m in _AMT.finditer(q):
        s = m.group(0)
        try:
            out.append((Decimal(s.replace(",", "").replace(" ", "")), " " in s, s))
        except InvalidOperation:
            pass
    return out


def region_key(label: str) -> str:
    """The region name without footnote marks: stored as entry_ref."""
    return " ".join(_FOOTMARK.sub(" ", label).split())


def printed_total(page_text: str, last_quote: str, cols: list[int] | None) -> dict | None:
    """The table's printed total: the first line starting with "Total" after the last region row, within 300 characters.
    {"line", "values": {year: Decimal} or None, "why"} or None when no such line."""
    pos = _position(page_text, last_quote)
    if pos is None:
        return None
    m = _TOTAL.search(page_text, pos[1], pos[1] + 300)
    if m is None:
        return None
    line = m.group(0).strip()
    amts = row_amounts(line, "Total")
    if cols is None or len(amts) != 2 or any(g for _, g, _ in amts):
        return {"line": line, "values": None, "why": "the total line could not be read as one amount per year"}
    return {"line": line, "values": {cols[0]: amts[0][0], cols[1]: amts[1][0]}, "why": None}


def stated_basis(page_text: str, first_quote: str) -> str | None:
    """Words between the year headings and the first region row, and the geography heading sentence, that name a basis
    other than plain revenue (e.g. "Revenue (including other income)"). None when no such words."""
    pos = _position(page_text, first_quote)
    heads = list(_YEAR_HEAD.finditer(page_text[:pos[0]])) if pos else []
    texts = []
    if heads:
        texts.append(page_text[heads[-1].end():pos[0]])
    for m in _GEO_HEAD.finditer(page_text):
        line_start = page_text.rfind("\n", 0, m.start()) + 1
        line_end = page_text.find("\n", m.end())
        texts.append(page_text[line_start:line_end if line_end >= 0 else len(page_text)])
    for t in texts:
        if _BASIS.search(t):
            return " ".join(t.split())
    return None


# ---------------------------------------------------------------- LLM prompt (lists rows; adds nothing)

GEO_SYSTEM = ("You copy figures from annual report pages with exact quotes. You never calculate, add up or convert "
              "numbers, and you never give a total. Answer with JSON only.")


def build_geo_prompt(company: str, years: list[date], pages: dict[int, str]) -> str:
    yrs = ", ".join(str(y) for y in years)
    body = "\n\n".join(f"=== PAGE {n} ===\n{t}" for n, t in sorted(pages.items()))
    return f"""Company: {company}. Annual report pages are below, each starting with "=== PAGE n ===".

Find the table of REVENUE BY GEOGRAPHY (geographical information) in the consolidated segment note. List every region
row of that revenue table, one fact per region and fiscal year ending {yrs}. Leave out the Total row, and leave out
tables of assets or non-current assets.

Rules:
- Never add figures up and never give a total.
- "label": the region as printed (for example "Americas" or "India").
- "value": the number exactly as printed; "unit": "crore", "lakh" or "million" as the page states it.
- "page": the page number from the "=== PAGE n ===" line.
- "quote": the region's whole table row copied exactly from that page (label and both years' numbers).

Answer with this JSON only:
{{"items": [{{"label": "...", "fiscal_year_end": "YYYY-MM-DD", "value": 0, "unit": "crore", "page": 0, "quote": "..."}}],
 "not_found": []}}

{body}"""


# ---------------------------------------------------------------- code checks

def check_region(fact: dict, sent: dict[int, str], years: list[date]) -> tuple[dict, str | None]:
    """One region row -> (clean fields with "label" and "entry_ref", failure reason or None). Checks: quote on the page
    word for word, unit stated, number in the quote (check_fact), the region label in the quote, and the year: the
    row's amounts read in the order of the year headings above the table, one per year, the value in its year's
    column. A number with a gap inside it ("25 907") equal to the LLM's value is read as one number and marked "gap":
    year_checks lets the year pass only when the rows then equal the printed total exactly."""
    label = str(fact.get("label") or "").strip()
    clean, why = check_fact({**fact, "item": GEO_ITEM}, sent, years, {GEO_ITEM: GEO_DEF})
    clean.update(label=label, entry_ref=region_key(label) or None)
    if why is not None and not why.startswith("needs review"):
        quote = clean.get("quote") or ""
        try:
            printed = Decimal(str(fact.get("value")).replace(",", "").replace(" ", "").strip("() "))
        except InvalidOperation:
            printed = None
        gap = next((s for v, g, s in row_amounts(quote, label) if g and v == printed), None)
        if not (gap and why.startswith("value")):
            return clean, why
        # every check before the number passed (quote, page, unit); the number is printed with a gap: read it as one
        # number and go on to the label and year checks (owner's decision, 9 Dec 2026: confirmable only when it makes
        # the rows equal the printed total exactly, checked in year_checks)
        clean["value"] = float(printed * UNITS[clean["unit"]])
    if not clean["entry_ref"]:
        return clean, "no region label"
    if _squash(region_key(label)).lower() not in _squash(_FOOTMARK.sub(" ", clean["quote"])).lower():
        return clean, f"region label {label!r} is not in the quote"
    page = sent[clean["page"]]
    cols = column_years(page, clean["quote"])
    if cols is None:
        return clean, "year check failed: two different year headings were not found above the row"
    fy = clean["fiscal_year_end"].year
    if fy not in cols:
        return clean, f"year check failed: the table's columns are {cols[0]} and {cols[1]}, not {fy}"
    amts = row_amounts(clean["quote"], label)
    if len(amts) != 2:
        return clean, f"year check failed: the row has {len(amts)} amounts, expected one per year column (2)"
    v, gap, s = amts[cols.index(fy)]
    if abs(clean["value"] - float(v * UNITS[clean["unit"]])) > 0.5:
        if gap:
            clean["value"] = None
            return clean, f"the number shows a gap in the PDF text ('{s}'); not verified"
        return clean, f"year check failed: the {fy} column holds {s}, not {fact.get('value')}"
    if gap:  # read as one number; the year passes only if it makes the rows equal the printed total exactly
        clean["gap"] = s
    return clean, None


def _cr(v: float) -> str:
    return f"Rs {v / 1e7:,.0f} crore"


def _fy(d: date) -> str:
    return f"FY{d.year % 100:02d}"


def year_checks(rows: list[dict], fy: date, total: dict | None, filed_crore: float | None, basis: str | None,
                other_income_crore: float | None = None) -> tuple[list[str], str, str | None]:
    """(problems for the year, summary, value_text "basis <basis>; <how reconciled>" or None when not confirmable).
    rows: the year's checked region rows, all passed. A row with "gap" holds a number printed with a gap, read as one."""
    problems, n = [], len(rows)
    s = sum(r["value"] for r in rows)
    summary = [f"{_fy(fy)}: {n} regions add up to {_cr(s)}"]
    gaps = [r for r in rows if r.get("gap")]
    if gaps:
        summary.append("read as one number: " + ", ".join(f"{r['label']} '{r['gap']}'" for r in gaps))
    t = None
    if total is None:
        summary.append("no printed total")
    elif total["values"] is None:
        problems.append(f"printed total not read ({total['why']}: {total['line']!r})")
    else:
        t = float(total["values"][fy.year]) * 1e7 if fy.year in total["values"] else None
        if t is None:
            problems.append("printed total has no column for this year")
        else:
            d = s - t
            summary.append(f"printed total {_cr(t)} (difference {d / 1e7:+,.0f} crore)")
            if abs(d) > 0.5e7 * n:  # rounding: up to half a crore per printed row
                problems.append(f"regions do not add up to the printed total {_cr(t)} (difference {d / 1e7:+,.0f} crore)")
    exact = t is not None and abs(s - t) < 1  # the same to the rupee (the table prints whole crore)
    if gaps and not exact:
        problems.append("a number printed with a gap may be read as one number only when the rows then equal the "
                        "printed total exactly" + ("" if t is not None else " (no printed total read)"))
    incl_oi = bool(basis) and bool(_INCL_OI.search(basis))
    if basis and not incl_oi:
        problems.append(f"the table states a different basis: {basis!r}")
    how = None
    if filed_crore is None:
        if exact:
            how = REC_PRINTED
            summary.append(f"filed revenue from operations for {_fy(fy)} not loaded: {REC_PRINTED}")
        else:
            problems.append(f"revenue from operations for {_fy(fy)} is not loaded from the filed results, and the "
                            "regions do not equal a printed total exactly; not reconciled")
    else:
        f = filed_crore * 1e7
        what = "filed revenue from operations"
        if incl_oi:
            if other_income_crore is None:
                problems.append(f"the table is {basis!r} and other income for {_fy(fy)} is not loaded from the filed "
                                "results; not reconciled")
                f = None
            else:
                f += other_income_crore * 1e7
                what = (f"filed revenue from operations {_cr(filed_crore * 1e7)} + other income "
                        f"{_cr(other_income_crore * 1e7)}")
        if f is not None:
            d = (s - f) / f
            summary.append(f"{what} = {_cr(f)} (difference {d:+.2%})" if incl_oi else
                           f"{what} {_cr(f)} (difference {d:+.2%})")
            if abs(d) > RECONCILE_TOLERANCE:
                problems.append(f"regions differ from {what}{' = ' + _cr(f) if incl_oi else ' ' + _cr(f)} by "
                                f"{(s - f) / 1e7:+,.0f} crore ({d:+.2%}), more than 0.5%")
            else:
                how = REC_FILED_OI if incl_oi else REC_FILED
    if problems:
        how = None
    text = f"basis {basis if incl_oi else PLAIN_BASIS}; {how}" if how else None
    return problems, "; ".join(summary), text


def geo_rows(ex, call: dict, years: list[date]) -> tuple[list[dict], list[dict], dict]:
    """(rows to store, checked items, per-year result). Every row is stored with verified = false. The rows of a year
    whose regions all pass and reconcile carry PASS_PREFIX in the check note; any other row says why not."""
    sent = {int(k): v for k, v in call["pages"].items()}
    try:
        raw = parse_response(call["response"]).get("items") or []
        err = None
    except ValueError as e:
        raw, err = [], f"answer was not valid JSON ({e})"
    filed = (getattr(ex, "refs", None) or {}).get("filed_revenue_crore", {})
    other_income = (getattr(ex, "refs", None) or {}).get("filed_other_income_crore", {})
    items = []
    for it in raw:
        clean, why = check_region(it, sent, years)
        items.append({**clean, "why": why, "printed": it.get("value")})
    seen: dict[tuple, int] = {}
    for i in items:
        k = (i["fiscal_year_end"], i["entry_ref"])
        seen[k] = seen.get(k, 0) + 1
    for i in items:
        if i["why"] is None and seen[(i["fiscal_year_end"], i["entry_ref"])] > 1:
            i["why"] = "region listed twice for this year"
    rows, result = [], {}
    base = {"instrument_id": ex.instrument_id, "extractor": ex.extractor,
            "published_at": published_at_for(ex.filed_on) if ex.filed_on else None,
            "source_ref": f"{ex.pdf_file} sha256:{ex.pdf_sha256[:12]}", "item": GEO_ITEM, "value_text": None,
            "verified": False}
    for fy in years:
        mine = [i for i in items if i["fiscal_year_end"] == fy]
        if err or not mine:
            result[fy] = {"ok": False, "problems": [err or "no region rows given for this year"], "summary": ""}
            continue
        bad = [i for i in mine if i["why"]]
        ok_rows = [i for i in mine if not i["why"]]
        page = sent[mine[0]["page"]] if mine[0]["page"] in sent else ""
        first = next((i for i in mine if i["quote"] and i["page"] in sent), None)
        last = next((i for i in reversed(mine) if i["quote"] and i["page"] in sent), None)
        cols = column_years(page, first["quote"]) if first else None
        total = printed_total(sent[last["page"]], last["quote"], cols) if last else None
        basis = stated_basis(sent[first["page"]], first["quote"]) if first else None
        problems = [f"{i['label'] or '?'}: {i['why']}" for i in bad]
        text = None
        if not bad:
            more, summary, text = year_checks(ok_rows, fy, total, filed.get(str(fy)), basis, other_income.get(str(fy)))
            problems += more
        else:
            summary = ""
        result[fy] = {"ok": not problems, "problems": problems, "summary": summary, "total": total, "basis": basis,
                      "value_text": text}
        for i in mine:
            if not i["entry_ref"] or (i["fiscal_year_end"], i["entry_ref"]) in {(r["fiscal_year_end"], r["entry_ref"])
                                                                               for r in rows}:
                continue  # no label to store it under, or a repeat: counted in the checks only
            note = (f"{PASS_PREFIX}: quote, number and year; {summary}" if not problems else
                    f"not confirmed: {'; '.join(problems)}" + (f" ({summary})" if summary else ""))
            rows.append({**base, "fiscal_year_end": fy, "entry_ref": i["entry_ref"], "value": i["value"],
                         "value_text": text,
                         "unit": i["unit"] if i["value"] is not None else None, "page": i["page"],
                         "quote": i["quote"], "check_note": note})
    return rows, items, result


# ---------------------------------------------------------------- the major-customer statement (code only)

def _first_sentence(text: str, start: int) -> str | None:
    """Like annual_report.first_sentence, but a sentence also ends before a numbered note heading ("20) Commitments")."""
    while start < len(text) and text[start] in " \t\n•":
        start += 1
    for m in re.finditer(r"\.(?=\s+[A-Z(“\"‘]|\s*\n\s*\d{1,2}\s*[).]?\s+[A-Z]|\s*$)", text[start:]):
        end = start + m.start()
        word = re.search(r"([A-Za-z.]+)$", text[start:end])
        w = word.group(1).lower() if word else ""
        if w in _ABBR or len(w) == 1:
            continue
        return text[start:end + 1]
    return None


def _sentence_at(text: str, pos: int) -> tuple[int, str] | None:
    """The sentence of the page that holds position pos: (start, sentence exactly as printed)."""
    start = 0
    for m in re.finditer(r"\.(?=\s+[A-Z(“\"‘])|:\s*\n", text[:pos]):
        start = m.end()
    s = _first_sentence(text, start)
    if s is None:
        return None
    off = text.find(s, start)
    lines = s.split("\n")
    while len(lines) > 1 and _MAJOR_HEADING.match(lines[0]):  # the "Information about major customers" heading
        off += len(lines[0]) + 1
        lines = lines[1:]
    s = "\n".join(lines).strip()
    return text.find(s, off), s


def major_customer_by_code(pages: list[str], note_pages: list[int] | None = None) -> dict:
    """A code row for report_facts: value_text "yes" | "no" | None (not found), page, quote, check note."""
    note_pages = note_pages if note_pages is not None else segment_note_pages(pages)
    if not note_pages:
        return {"item": MAJOR_ITEM, "value_text": None, "page": None, "quote": None,
                "check_note": f"{NOT_FOUND}: no segment note found in the consolidated statements"}
    for n in note_pages:
        text = pages[n - 1]
        for m in _TEN.finditer(text):
            got = _sentence_at(text, m.start())
            if got is None:
                continue
            _, s = got
            flat = " ".join(s.split())
            if not (_CUSTOMER.search(flat) and _REVENUE.search(flat)):
                continue
            if _squash(s) not in _squash(text):
                continue
            # a share other than the 10% line, or an amount, names a customer at 10% or more: "yes", even when a
            # denial word is also there ("one customer 18%; no other customer above 10%")
            named = re.search(r"\d+(\.\d+)?\s?%", _TEN.sub("", flat)) or re.search(r"\d[\d,]*\s*crore", flat, re.I)
            if named:
                return {"item": MAJOR_ITEM, "value_text": "yes", "page": n, "quote": s,
                        "check_note": f"{MAJOR_PASS_PREFIX}: the sentence on page {n} (word for word) names a customer's "
                                      f"share or amount at 10% or more of revenue ({named.group(0)!r})"}
            if _DENIES_ALL.search(flat):
                return {"item": MAJOR_ITEM, "value_text": "no", "page": n, "quote": s,
                        "check_note": f"{MAJOR_PASS_PREFIX}: the sentence on page {n} (word for word) says no customer "
                                      f"is 10% or more of revenue"}
            return {"item": MAJOR_ITEM, "value_text": None, "page": n, "quote": s,
                    "check_note": f"needs review: a sentence on page {n} mentions customers and 10% of revenue, but code "
                                  "cannot tell yes or no from it"}
    return {"item": MAJOR_ITEM, "value_text": None, "page": None, "quote": None,
            "check_note": f"{NOT_FOUND}: no sentence about customers at 10% of revenue in the consolidated segment note "
                          f"(pages {note_pages[0]} to {note_pages[-1]})"}
