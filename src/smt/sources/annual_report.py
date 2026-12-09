"""Annual report clean-up items (valuation stage B, step 1). The LLM reads, code checks.

    PDF -> text per page (code, pypdf)
        -> candidate pages per item by keywords (code; at most 3 pages and 12,000 characters per call;
           items whose pages overlap share one call, to save tokens)
        -> the LLM returns item, value as printed, unit, page and an exact quote as JSON (through llm.py
           and its budget guard)
        -> code checks each fact: the quote is on that page word for word (spaces and line breaks
           ignored), the printed value is one of the numbers in the quote, a unit (crore, lakh, million)
           is stated on that page, the page was one of those sent, the year is one asked for.
        -> value in absolute INR = printed value x unit (code). Failures are stored with verified = false
           and the reason, and are never used.
        -> needs review (verified = false, value kept for the owner to confirm the column): the quote holds
           more than one number (year or standalone/consolidated columns), or a lease liability quote names
           both current and non-current.
        -> items with no figure get a "not found" row (value null, never zero), with a code-found quote when
           the report says the item does not exist (for example "does not have any employee stock option
           scheme"), else the PDF pages that mention the item.

The raw payload kept in the lake holds the page texts sent and the LLM's answers, so the checks can be
re-run offline (reparse) without another LLM call.
"""

import hashlib
import json
import re
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path

IST = timezone(timedelta(hours=5, minutes=30))
MAX_PAGES_PER_CALL = 3
MAX_CHARS_PER_CALL = 12_000
MAX_OUTPUT_TOKENS = 4_000
TASK = "report_facts"

UNITS = {"crore": Decimal(10_000_000), "lakh": Decimal(100_000), "million": Decimal(1_000_000)}
_UNIT_ALIASES = {"crore": "crore", "crores": "crore", "cr": "crore", "lakh": "lakh", "lakhs": "lakh", "lac": "lakh",
                 "lacs": "lakh", "million": "million", "millions": "million", "mn": "million"}
_UNIT_ON_PAGE = {"crore": re.compile(r"\bcrores?\b", re.I), "lakh": re.compile(r"\bla(kh|c)s?\b", re.I),
                 "million": re.compile(r"\bmillions?\b", re.I)}

# Headers that open a page of the consolidated statements (checked on TCS and TITAN FY26 reports).
_CONSOLIDATED_PAGE = re.compile(
    r"consolidated (balance sheet|statement of)|notes (forming part of|to) (the )?consolidated financial statements", re.I)
_STANDALONE = re.compile(r"standalone", re.I)
_BALANCE_SHEET = r"consolidated balance sheet"
PREFER_BONUS = 100


@dataclass(frozen=True)
class Item:
    name: str
    label: str  # what the LLM is asked for
    patterns: tuple[str, ...]  # all must match a page for it to be a candidate
    consolidated_section_only: bool = True
    prefer: str | None = None  # a page whose header matches this is picked first
    absent: str | None = None  # a sentence saying the item does not exist (searched on every page when not found)
    kind: str = "number"  # "number" (value + unit), "category" (value_text from allowed), "name" (value_text as printed)
    allowed: tuple[str, ...] = ()  # the fixed list for a category
    latest_year_only: bool = False  # the auditor's report covers only the report's own year
    by_code: bool = False  # found by code search on the PDF text; never sent to the LLM


ITEMS = (
    Item("lease_liabilities_current", "Lease liabilities, current (balance sheet, current liabilities)", (r"lease liabilit",),
         prefer=_BALANCE_SHEET),
    Item("lease_liabilities_noncurrent", "Lease liabilities, non-current (balance sheet, non-current liabilities)",
         (r"lease liabilit",), prefer=_BALANCE_SHEET),
    Item("lease_liabilities_total", "Total lease liabilities at the year end, from the lease note (for example 'Balance at "
         "the end of the year' in the movement of lease liabilities, or 'Total lease liabilities')",
         (r"lease liabilit", r"balance at the end|closing balance|total lease liabilit")),
    Item("interest_on_lease_liabilities", "Interest expense on lease liabilities for the year", (r"interest (expense )?on lease",)),
    Item("depreciation_right_of_use", "Depreciation on right-of-use assets for the year", (r"right[- ]of[- ]use", r"depreciation")),
    Item("share_based_payment_expense", "Share-based payment (employee stock option) expense charged to profit for the year",
         (r"share[- ]based payment|employee stock option|\bESOP\b|stock compensation",),
         absent=r"(does not have|has not (granted|issued))[^.]{0,60}\b(employee stock option|ESOP|share[- ]based)[^.]*\."),
    # R&D is usually disclosed in the Board's report, not in the statements; such a page must show the
    # consolidated figure (a "Consolidated" column), and the LLM is told to use that column.
    Item("rnd_expenditure", "Total research and development (R&D) expenditure for the year, consolidated",
         (r"research and development|\bR\s*&\s*D\b", r"consolidated"), consolidated_section_only=False),
)

# Forensic notes (valuation question 1 / forensic accounts). Numbers: only a total PRINTED on the page; the LLM never
# adds. Auditor items are found by code (consolidated auditor's report pages), not by keywords alone.
_NO_SUM = " Only a total printed on the page; never add figures up. If no total is printed, put the item in not_found."
FORENSIC_ITEMS = (
    Item("contingent_liabilities_total", "Total contingent liabilities at the year end (the note's printed total)." + _NO_SUM,
         (r"contingent\s+liabilit",)),
    Item("related_party_loans_outstanding", "Loans and advances given to related parties, outstanding at the year end "
         "(the printed total)." + _NO_SUM, (r"related\s+part", r"\bloans?\b")),
    Item("related_party_purchases", "Purchases of goods and services from related parties during the year (the printed "
         "total)." + _NO_SUM, (r"related\s+part", r"purchase")),
    Item("related_party_sales", "Sales of goods and services (revenue) to related parties during the year (the printed "
         "total)." + _NO_SUM, (r"related\s+part", r"\bsales?\b|revenue|rendering of services")),
    Item("borrowing_costs_capitalised", "Borrowing costs capitalised during the year", (r"borrowing\s+costs?", r"capitali[sz]")),
    Item("auditor_opinion", "The auditor's opinion on the CONSOLIDATED financial statements", (), kind="category",
         allowed=("unmodified", "qualified", "adverse", "disclaimer"), latest_year_only=True),
    Item("emphasis_of_matter", "Whether the auditor's report on the CONSOLIDATED financial statements has an Emphasis of "
         "Matter paragraph", (), kind="category", allowed=("yes", "no"), latest_year_only=True),
    Item("auditor_firm", "The name of the audit firm that signed the report on the CONSOLIDATED financial statements, as "
         "printed", (), kind="name", latest_year_only=True),
    Item("contingent_unquantified_matter", "Whether the CONSOLIDATED contingent liabilities note lists a matter with no "
         "amount", (), kind="category", allowed=("yes", "no"), latest_year_only=True, by_code=True),
    Item("auditor_other_matter", "Whether the auditor's report on the CONSOLIDATED financial statements has an 'Other "
         "Matter' heading", (), kind="category", allowed=("yes", "no"), latest_year_only=True, by_code=True),
)
FORENSIC_NUMBERS = tuple(i for i in FORENSIC_ITEMS if i.kind == "number")
FORENSIC_TEXT = tuple(i for i in FORENSIC_ITEMS if i.kind != "number" and not i.by_code)
FORENSIC_CODE = tuple(i for i in FORENSIC_ITEMS if i.by_code)
ITEM_BY_NAME = {i.name: i for i in ITEMS + FORENSIC_ITEMS}


def pdf_pages(path: str | Path) -> list[str]:
    """Text of each page; index 0 is PDF page 1."""
    from pypdf import PdfReader

    return [(p.extract_text() or "") for p in PdfReader(str(path)).pages]


def is_consolidated_page(text: str) -> bool:
    head = text[:250]
    return bool(_CONSOLIDATED_PAGE.search(head)) and not _STANDALONE.search(head)


def candidate_pages(pages: list[str], item: Item) -> dict[int, int]:
    """PDF page number -> score (keyword hits, +100 for a preferred page), for pages matching all patterns."""
    out = {}
    for i, text in enumerate(pages, start=1):
        if item.consolidated_section_only and not is_consolidated_page(text):
            continue
        hits = [len(re.findall(p, text, re.I)) for p in item.patterns]
        if all(hits):
            bonus = PREFER_BONUS if item.prefer and re.search(item.prefer, text[:250], re.I) else 0
            out[i] = sum(hits) + bonus
    return out


@dataclass
class PlannedCall:
    items: list[str]
    pages: list[int]


def plan_calls(pages: list[str], items=ITEMS) -> tuple[list[PlannedCall], list[str]]:
    """Group items into calls by shared pages. Returns (calls, items with no candidate page).

    Each call: first pages that cover the most items still uncovered, then (while there is room, at most
    3 pages and 12,000 characters) the next best pages for the same items, so each item gets more than one
    place to be found. Items left over get their own call.
    """
    cands = {it.name: candidate_pages(pages, it) for it in items}
    missing = [n for n, c in cands.items() if not c]
    remaining = {n for n, c in cands.items() if c}
    calls = []
    while remaining:
        chosen, covered, chars = [], set(), 0
        while len(chosen) < MAX_PAGES_PER_CALL:
            best = None
            for pg in sorted({p for n in remaining for p in cands[n]}):
                if pg in chosen or chars + len(pages[pg - 1]) > MAX_CHARS_PER_CALL:
                    continue
                new = {n for n in remaining - covered if pg in cands[n]}
                if not covered or new:  # cover first
                    key = (len(new), sum(cands[n].get(pg, 0) for n in remaining - covered))
                else:  # then fill for the items this call already asks for
                    key = (0, sum(cands[n].get(pg, 0) for n in covered))
                if key[1] > 0 and (best is None or key > best[0]):
                    best = (key, pg, new)
            if best is None:
                break
            chosen.append(best[1])
            covered |= best[2]
            chars += len(pages[best[1] - 1])
        if not chosen:  # every candidate page alone is too long
            missing += sorted(remaining)
            break
        calls.append(PlannedCall(sorted(covered), sorted(chosen)))
        remaining -= covered
    return calls, missing


SYSTEM = ("You copy figures from annual report pages. You never calculate, add up or convert numbers. "
          "Answer with JSON only.")


def build_prompt(company: str, years: list[date], items: list[str], pages: dict[int, str]) -> str:
    wanted = "\n".join(f'- "{n}": {ITEM_BY_NAME[n].label}' for n in items)
    yrs = ", ".join(str(y) for y in years)
    body = "\n\n".join(f"=== PAGE {n} ===\n{t}" for n, t in sorted(pages.items()))
    return f"""Company: {company}. Annual report pages are below, each starting with "=== PAGE n ===".

Find these items, CONSOLIDATED figures only, for the fiscal years ending {yrs} (where the pages show them):
{wanted}

Rules:
- If a table has Standalone and Consolidated columns, use the Consolidated column. Never use standalone figures.
- "value": the number exactly as printed (no conversion; a number in brackets is written without the brackets).
- "unit": the unit the page states for that number: "crore", "lakh" or "million".
- "page": the page number from the "=== PAGE n ===" line.
- "quote": one continuous piece of text copied exactly from that page, containing the item's label and the number.
- One fact per item and fiscal year. If an item is not on these pages, put it in "not_found". Do not guess.

Answer with this JSON only:
{{"facts": [{{"item": "...", "fiscal_year_end": "YYYY-MM-DD", "value": 0, "unit": "crore", "page": 0, "quote": "..."}}], "not_found": ["..."]}}

{body}"""


_AUDIT_START = re.compile(r"report\s+on\s+the\s+audit\s+of\s+the\s+consolidated\s+financial\s+statements", re.I)
_SIGNED = re.compile(r"firm.{0,5}s?\s+registration\s+n", re.I)
_MODIFIED = re.compile(r"basis\s+for\s+(qualified|adverse)\s+opinion|disclaimer\s+of\s+opinion|"
                       r"do\s+not\s+express\s+an\s+opinion", re.I)
_EOM = re.compile(r"emphasis\s+of\s+matter", re.I)
AUDIT_REPORT_MAX_PAGES = 12


def audit_report_pages(pages: list[str]) -> list[int]:
    """The main report on the CONSOLIDATED financial statements: from the page with "Report on the Audit of the
    Consolidated Financial Statements" to the first page after it with the firm's registration number (the
    signature). Annexures after the signature are not part of it. [] when not found."""
    for i, t in enumerate(pages, 1):
        if _AUDIT_START.search(t):
            for j in range(i, min(i + AUDIT_REPORT_MAX_PAGES, len(pages) + 1)):
                if _SIGNED.search(pages[j - 1]):
                    return list(range(i, j + 1))
            return []
    return []


def auditor_call_pages(pages: list[str]) -> list[int]:
    """Pages sent for opinion, emphasis of matter and firm: the first page (opinion paragraph), the signature page,
    and any page in the report naming a modified opinion or an Emphasis of Matter."""
    rng = audit_report_pages(pages)
    if not rng:
        return []
    extra = [n for n in rng if _MODIFIED.search(pages[n - 1]) or _EOM.search(pages[n - 1])]
    return sorted({rng[0], rng[-1], *extra})


def emphasis_by_code(pages: list[str]) -> dict | None:
    """"no" when the words "Emphasis of Matter" are on no page of the consolidated auditor's report (a code finding,
    held for the owner to confirm). None when the report is not found or the words are there (the LLM is asked)."""
    rng = audit_report_pages(pages)
    if not rng or any(_EOM.search(pages[n - 1]) for n in rng):
        return None
    return {"item": "emphasis_of_matter", "value_text": "no", "page": rng[0], "quote": None,
            "check_note": f"needs review: code found no 'Emphasis of Matter' on the consolidated auditor's report pages "
                          f"{rng[0]} to {rng[-1]}"}


# ---------------------------------------------------------------- items found by code search (no LLM)

_CL_HEADING = re.compile(r"^\s*(\d{1,2})\s*[).]?\s+(commitments\s+and\s+contingenc\w*|contingent\s+liabilit\w*"
                         r"(\s+and\s+commitments)?)\s*$", re.I | re.M)
_LABEL = re.compile(r"^[ \t•]*(\(?[a-z]\)|[a-z]\.)\s+", re.M)  # a) (b) g.
_SUBHEAD = re.compile(r"^[ ]*[\t•][ \t•]*([A-Z][^.\n]{2,60})[ ]*$", re.M)  # tab-led title
_BULLET = re.compile(r"^[ ]*[•][ \t]*", re.M)
_AMOUNT = re.compile(r"(?:`|₹|\bRs\.?|\bINR|US\s?\$|\$|(?<![A-Za-z])H)\s?\d|\d[\d,.]*\s*(?:crores?|lakhs?|millions?|billions?)\b",
                     re.I)
_REFER_ONLY = re.compile(r"^\s*refer\s+note\s+\d+\w*\s*\.?\s*$", re.I)
_OTHER_MATTER = re.compile(r"^\s*Other\s+Matters?\s*$", re.M)
_ABBR = {"rs", "no", "nos", "ltd", "pvt", "co", "inc", "mr", "mrs", "ms", "dr", "st", "vs", "viz", "etc", "corp", "sr",
         "jr", "i.e", "e.g", "u.s", "u.k", "w.e.f", "approx", "govt", "dept"}
_GAP_NUMBER = re.compile(r"(?<![\d,.])\d{1,3} \d{3}(?![\d,])")  # "1 366": a number broken by the PDF text layer
CL_NOTE_MAX_PAGES = 4


def first_sentence(text: str, start: int) -> str | None:
    """The first sentence of text from start, exactly as printed (a slice of the page text, line breaks kept).
    None when no sentence end is found on the page."""
    while start < len(text) and text[start] in " \t\n•":
        start += 1
    for m in re.finditer(r"\.(?=\s+[A-Z(“\"‘]|\s*$)", text[start:]):
        end = start + m.start()
        word = re.search(r"([A-Za-z.]+)$", text[start:end])
        w = word.group(1).lower() if word else ""
        if w in _ABBR or len(w) == 1:
            continue
        return text[start:end + 1]
    return None


def has_gap_number(quote: str | None) -> bool:
    return bool(quote) and bool(_GAP_NUMBER.search(quote))


def contingent_note(pages: list[str]) -> tuple[int, str, list[tuple[int, int]]] | None:
    """(note number, text, [(page, offset in text where the page starts)]) of the contingent liabilities note in the
    consolidated statements: from its heading to the heading of the next note (at most 4 pages). None if not found."""
    for i, t in enumerate(pages, 1):
        if not is_consolidated_page(t):
            continue
        m = _CL_HEADING.search(t)
        if not m:
            continue
        num = int(m.group(1))
        nxt = re.compile(rf"^\s*{num + 1}\s*[).]?\s+\S", re.M)
        text, spans = "", []
        for j in range(i, min(i + CL_NOTE_MAX_PAGES, len(pages) + 1)):
            body = pages[j - 1][m.end():] if j == i else pages[j - 1]
            base = m.end() if j == i else 0
            spans.append((j, len(text) - base))
            e = nxt.search(body)
            text += (body[:e.start()] if e else body) + "\n"
            if e:
                break
        return num, text, spans
    return None


def _page_at(spans: list[tuple[int, int]], pos: int) -> tuple[int, int]:
    """(page, offset on that page) of position pos in the joined note text."""
    page, base = spans[0]
    for p, b in spans:
        if b <= pos:
            page, base = p, b
    return page, pos - base


def note_matters(text: str) -> list[tuple[int, int, int]]:
    """(start of the matter's body, end, start of its label) for each labelled matter in the note: lettered items
    (a), b), g.), bullet points and tab-led sub-headings. The whole note when nothing is labelled."""
    marks = sorted({(m.start(), m.end()) for r in (_LABEL, _SUBHEAD, _BULLET) for m in r.finditer(text)})
    if not marks:
        return [(0, len(text), 0)]
    out = []
    for k, (s, e) in enumerate(marks):
        body_start = e if not _SUBHEAD.match(text, s) else text.find("\n", s) + 1
        end = marks[k + 1][0] if k + 1 < len(marks) else len(text)
        if body_start < end:
            out.append((body_start, end, s))
    return out


def unquantified_by_code(pages: list[str]) -> dict:
    """contingent_unquantified_matter: "yes" when a labelled matter in the consolidated contingent liabilities note
    has no amount anywhere in its text (a matter that only says "Refer note N" is a cross-reference, not a matter).
    Quote = its first sentence, word for word. "not found" when the note is not found; never "no" then."""
    note = contingent_note(pages)
    if note is None:
        return {"item": "contingent_unquantified_matter", "value_text": None, "page": None, "quote": None,
                "check_note": f"{NOT_FOUND}: no contingent liabilities note found in the consolidated statements"}
    num, text, spans = note
    first, last = spans[0][0], spans[-1][0]
    found = [(s, e) for s, e, _ in note_matters(text)
             if not _AMOUNT.search(text[s:e]) and not _REFER_ONLY.match(text[s:e]) and text[s:e].strip()]
    if not found:
        return {"item": "contingent_unquantified_matter", "value_text": "no", "page": first, "quote": None,
                "check_note": f"needs review: code found an amount in every matter of note {num} (pages {first} to {last})"}
    s, _ = found[0]
    page, off = _page_at(spans, s)
    quote = first_sentence(pages[page - 1], off)
    note_text = (f"needs review: code found {len(found)} matter(s) with no amount in note {num} (pages {first} to "
                 f"{last}); first one quoted")
    if quote is None:
        note_text += "; its first sentence does not end on this page, quote not stored"
    elif has_gap_number(quote):
        quote, note_text = None, note_text + "; its first sentence has a number with a gap inside it, quote not stored"
    return {"item": "contingent_unquantified_matter", "value_text": "yes", "page": page, "quote": quote,
            "check_note": note_text}


def other_matter_by_code(pages: list[str]) -> dict:
    """auditor_other_matter: "yes" when the consolidated auditor's report has an "Other Matter" heading (a line of
    its own); quote = the first sentence after it. "no" when the report is found without one; "not found" when the
    report is not found."""
    rng = audit_report_pages(pages)
    if not rng:
        return {"item": "auditor_other_matter", "value_text": None, "page": None, "quote": None,
                "check_note": f"{NOT_FOUND}: consolidated auditor's report not found"}
    for n in rng:
        m = _OTHER_MATTER.search(pages[n - 1])
        if m:
            quote = first_sentence(pages[n - 1], m.end())
            note_text = f"needs review: code found an 'Other Matter' heading on page {n}"
            if quote is None:
                note_text += "; its first sentence does not end on this page, quote not stored"
            elif has_gap_number(quote):
                quote, note_text = None, note_text + "; its first sentence has a number with a gap inside it, quote not stored"
            return {"item": "auditor_other_matter", "value_text": "yes", "page": n, "quote": quote,
                    "check_note": note_text}
    return {"item": "auditor_other_matter", "value_text": "no", "page": rng[0], "quote": None,
            "check_note": f"needs review: code found no 'Other Matter' heading on the consolidated auditor's report "
                          f"pages {rng[0]} to {rng[-1]}"}


def code_items(pages: list[str]) -> list[dict]:
    return [unquantified_by_code(pages), other_matter_by_code(pages)]


def extract_by_code(pdf_path: str | Path, symbol: str, instrument_id: str, fiscal_year_end: date,
                    filed_on: date | None, pages: list[str] | None = None) -> "Extraction":
    """The by-code items only: no LLM call, nothing sent anywhere."""
    pdf_path = Path(pdf_path)
    pages = pages if pages is not None else pdf_pages(pdf_path)
    return Extraction(symbol, instrument_id, pdf_path.name, hashlib.sha256(pdf_path.read_bytes()).hexdigest()
                      if pdf_path.exists() else "", fiscal_year_end, filed_on, CODE_EXTRACTOR, code_rows=code_items(pages))


CODE_EXTRACTOR = "code: forensic text search"

TEXT_SYSTEM = ("You copy facts from annual report pages with exact quotes. You give no opinion, no summary and no "
               "maths. Answer with JSON only.")


def build_text_prompt(company: str, year: date, items: list[str], pages: dict[int, str]) -> str:
    wanted = []
    for n in items:
        it = ITEM_BY_NAME[n]
        if it.kind == "category":
            wanted.append(f'- "{n}": {it.label}. "value_text" must be one of: {", ".join(it.allowed)}.')
        else:
            wanted.append(f'- "{n}": {it.label}. "value_text": the name exactly as printed.')
    body = "\n\n".join(f"=== PAGE {n} ===\n{t}" for n, t in sorted(pages.items()))
    return f"""Company: {company}. Pages of the Independent Auditor's Report on the CONSOLIDATED financial statements are
below, each starting with "=== PAGE n ===".

For the fiscal year ending {year}, find:
{chr(10).join(wanted)}

Rules:
- "quote": one continuous piece of text copied exactly from that page that shows the answer: for auditor_opinion the
  opinion sentence or the heading of the basis for a modified opinion; for emphasis_of_matter "yes" its heading or
  first sentence; for auditor_firm the signature block with the firm's name and "Chartered Accountants".
- "page": the page number from the "=== PAGE n ===" line.
- If an item is not on these pages, put it in "not_found". Do not guess.

Answer with this JSON only:
{{"facts": [{{"item": "...", "fiscal_year_end": "YYYY-MM-DD", "value_text": "...", "page": 0, "quote": "..."}}], "not_found": ["..."]}}

{body}"""


# what a quote must show for each category (code check against the LLM's answer)
_OPINION_SHOWS = {
    "qualified": re.compile(r"qualified\s+opinion", re.I),
    "adverse": re.compile(r"adverse\s+opinion", re.I),
    "disclaimer": re.compile(r"disclaimer\s+of\s+opinion|do\s+not\s+express\s+an\s+opinion", re.I),
    "unmodified": re.compile(r"true\s+and\s+fair\s+view", re.I),
}
_MODIFIED_WORDS = re.compile(r"qualified\s+opinion|adverse\s+opinion|disclaimer\s+of\s+opinion|except\s+for", re.I)


def check_text_fact(fact: dict, pages_sent: dict[int, str], years: list[date], known=ITEM_BY_NAME) -> tuple[dict, str | None]:
    """A category or name fact -> (clean fields, failure reason or None). Never raises on bad LLM output."""
    item = fact.get("item")
    out = {"item": item, "value": None, "unit": None, "page": None, "quote": fact.get("quote") or None,
           "fiscal_year_end": None, "value_text": None}
    it = known.get(item)
    if it is None or it.kind == "number":
        return out, f"unknown item {item!r}"
    try:
        fy = date.fromisoformat(str(fact.get("fiscal_year_end")))
    except ValueError:
        return out, f"fiscal year end {fact.get('fiscal_year_end')!r} is not a date"
    out["fiscal_year_end"] = fy
    if fy not in years:
        return out, f"fiscal year end {fy} was not asked for"
    try:
        page = int(fact.get("page"))
    except (TypeError, ValueError):
        return out, f"page {fact.get('page')!r} is not a number"
    out["page"] = page
    if page not in pages_sent:
        return out, f"page {page} was not one of the pages sent ({', '.join(map(str, sorted(pages_sent)))})"
    raw = str(fact.get("value_text") or "").strip()
    quote = out["quote"]
    if not raw:
        return out, "no value_text"
    if not quote:
        return out, "no quote"
    if _squash(quote) not in _squash(pages_sent[page]):
        return out, f"quote is not on page {page} word for word"
    if it.kind == "category":
        v = raw.lower()
        out["value_text"] = v
        if v not in it.allowed:
            return out, f"value_text {raw!r} is not one of {', '.join(it.allowed)}"
        if item == "auditor_opinion":
            if not _OPINION_SHOWS[v].search(quote):
                return out, f"quote does not show a {v} opinion"
            if v == "unmodified" and _MODIFIED_WORDS.search(quote):
                return out, "quote names a modified opinion but the answer is unmodified"
        if item == "emphasis_of_matter":
            if v == "no":
                return out, "'no' is decided by code (no Emphasis of Matter on the report pages), not by the LLM"
            if not (_EOM.search(quote) or re.search(r"we\s+draw\s+attention", quote, re.I)):
                return out, "quote does not show an Emphasis of Matter"
        return out, None
    out["value_text"] = re.sub(r"\s+", " ", raw)
    if _squash(raw).lower() not in _squash(quote).lower():
        return out, "the name is not inside the quote"
    if not re.search(r"chartered\s+accountants", quote, re.I):
        return out, "quote is not a signature block (no 'Chartered Accountants')"
    return out, None


def _squash(s: str) -> str:
    return re.sub(r"\s+", "", s)


_NUM = re.compile(r"\d[\d,]*(?:\.\d+)?")


def quote_numbers(quote: str) -> list[Decimal]:
    out = []
    for m in _NUM.finditer(quote):
        try:
            out.append(Decimal(m.group(0).replace(",", "")))
        except InvalidOperation:
            pass
    return out


def check_fact(fact: dict, pages_sent: dict[int, str], years: list[date], known=ITEM_BY_NAME) -> tuple[dict, str | None]:
    """-> (clean fields, failure reason or None). Never raises on bad LLM output."""
    item = fact.get("item")
    out = {"item": item, "value": None, "unit": None, "page": None, "quote": fact.get("quote") or None,
           "fiscal_year_end": None}
    if item not in known:
        return out, f"unknown item {item!r}"
    try:
        fy = date.fromisoformat(str(fact.get("fiscal_year_end")))
    except ValueError:
        return out, f"fiscal year end {fact.get('fiscal_year_end')!r} is not a date"
    out["fiscal_year_end"] = fy
    if fy not in years:
        return out, f"fiscal year end {fy} was not asked for"
    try:
        page = int(fact.get("page"))
    except (TypeError, ValueError):
        return out, f"page {fact.get('page')!r} is not a number"
    out["page"] = page
    if page not in pages_sent:
        return out, f"page {page} was not one of the pages sent ({', '.join(map(str, sorted(pages_sent)))})"
    unit_raw = str(fact.get("unit") or "").strip().lower()
    unit = _UNIT_ALIASES.get(unit_raw)
    out["unit"] = unit or (unit_raw or None)
    if not unit_raw:
        return out, "no unit stated"
    if unit is None:
        return out, f"unit {unit_raw!r} is not crore, lakh or million"
    quote = out["quote"]
    if not quote:
        return out, "no quote"
    if _squash(quote) not in _squash(pages_sent[page]):
        return out, f"quote is not on page {page} word for word"
    if not _UNIT_ON_PAGE[unit].search(pages_sent[page]):
        return out, f"page {page} does not state the unit '{unit}'"
    try:
        printed = abs(Decimal(str(fact.get("value")).replace(",", "").strip("() ")))  # "1,820" or "(77)" as printed
    except InvalidOperation:
        return out, f"value {fact.get('value')!r} is not a number"
    if printed not in quote_numbers(quote):
        return out, f"value {printed} is not a number in the quote"
    out["value"] = float(printed * UNITS[unit])
    return out, needs_review(item, quote)


NEEDS_REVIEW_NUMBERS = "needs review: several numbers in quote"
NEEDS_REVIEW_LEASE = "needs review: current and non-current both in quote"
NOT_FOUND = "not found"
_NONCURRENT = re.compile(r"non[\s-]*current", re.I)
_CURRENT = re.compile(r"\bcurrent\b", re.I)


def needs_review(item: str, quote: str) -> str | None:
    """A passed fact whose column or line code cannot pin down: kept for the owner, never used as verified."""
    if len(quote_numbers(quote)) > 1:
        return NEEDS_REVIEW_NUMBERS
    if item.startswith("lease_liabilities_") and _NONCURRENT.search(quote) and _CURRENT.search(_NONCURRENT.sub("", quote)):
        return NEEDS_REVIEW_LEASE
    return None


def _flat(text: str) -> str:
    return re.sub(r"\s+", " ", text)


def find_absence(pages: list[str], item: Item) -> dict:
    """For an item with no figure: a sentence saying it does not exist (page, quote), and the pages that mention it."""
    mention = re.compile(item.patterns[0].replace(" ", r"\s+"), re.I)
    found = {"item": item.name, "page": None, "quote": None,
             "mentions": [i for i, t in enumerate(pages, 1) if mention.search(t)]}
    if item.absent:
        for i, t in enumerate(pages, 1):
            m = re.search(item.absent, _flat(t), re.I)
            if m:
                flat = _flat(t)
                stops = [x.end() for x in re.finditer(r"[.:;?!]\s", flat[:m.start()])]  # start of the sentence
                found["page"] = i
                found["quote"] = re.sub(r"^\W+", "", flat[(stops[-1] if stops else 0):m.end()]).strip()
                break
    return found


def absence_note(a: dict) -> str:
    if a.get("quote"):
        return f"{NOT_FOUND}: the report states the item does not exist (PDF page {a['page']})"
    where = a.get("mentions") or []
    if not where:
        return f"{NOT_FOUND}: not mentioned in the report"
    more = f" and {len(where) - 8} more" if len(where) > 8 else ""
    return (f"{NOT_FOUND}: no consolidated figure; mentioned on PDF pages {', '.join(map(str, where[:8]))}{more} "
            "(not consolidated statement pages)")


LEASE_RATE_MIN, LEASE_RATE_MAX = 0.03, 0.15
LEASE_ITEMS = ("interest_on_lease_liabilities", "lease_liabilities_current", "lease_liabilities_noncurrent")


def lease_rate_check(rows: dict[tuple, dict], years: list[date]) -> None:
    """Implied lease interest rate = interest on lease liabilities (latest year) / average total lease
    liabilities (current + non-current, both years). Outside 3% to 15%: every lease row with a value is
    flagged (verified = false). Uses values that passed the checks, verified or held for review."""
    fy, prev = years
    val = {k: r["value"] for k, r in rows.items() if r.get("value") is not None}
    need = [("interest_on_lease_liabilities", fy)] + [(i, y) for i in LEASE_ITEMS[1:] for y in (fy, prev)]
    if any(k not in val for k in need):
        return
    avg = (val[("lease_liabilities_current", fy)] + val[("lease_liabilities_noncurrent", fy)]
           + val[("lease_liabilities_current", prev)] + val[("lease_liabilities_noncurrent", prev)]) / 2
    rate = val[("interest_on_lease_liabilities", fy)] / avg if avg else float("inf")
    if LEASE_RATE_MIN <= rate <= LEASE_RATE_MAX:
        return
    flag = (f"needs review: implied lease interest rate {rate:.1%} is outside "
            f"{LEASE_RATE_MIN:.0%} to {LEASE_RATE_MAX:.0%}")
    for (item, _), r in rows.items():
        if item in LEASE_ITEMS and r.get("value") is not None:
            r["verified"] = False
            r["check_note"] = flag if not r["check_note"] else f"{r['check_note']}; {flag}"


LEASE_SUM_TOLERANCE = 1e7  # 1 crore, in rupees
LEASE_SUM_FLAG = "needs review: lease sum mismatch"


def lease_sum_check(rows: dict[tuple, dict], years: list[date]) -> None:
    """Current + non-current lease liabilities must equal the lease note's year-end total (within 1 crore),
    for each year where the note gives a total. Otherwise both rows are flagged (verified = false)."""
    for y in years:
        tot, cur, non = (rows.get((i, y)) for i in ("lease_liabilities_total", "lease_liabilities_current",
                                                    "lease_liabilities_noncurrent"))
        if not (tot and cur and non) or None in (tot["value"], cur["value"], non["value"]):
            continue
        gap = cur["value"] + non["value"] - tot["value"]
        if abs(gap) <= LEASE_SUM_TOLERANCE:
            continue
        flag = (f"{LEASE_SUM_FLAG} (current {cur['value'] / 1e7:,.2f} + non-current {non['value'] / 1e7:,.2f} "
                f"vs note total {tot['value'] / 1e7:,.2f} crore)")
        for r in (cur, non):
            r["verified"] = False
            r["check_note"] = flag if not r["check_note"] else f"{r['check_note']}; {flag}"


def parse_response(text: str) -> dict:
    """The LLM's JSON, also when wrapped in ``` fences. Raises ValueError if there is none."""
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end < start:
        raise ValueError("no JSON object in the answer")
    return json.loads(text[start:end + 1])


def published_at_for(filed_on: date) -> datetime:
    """A filing date has no time: treat the report as known from the end of that day (India time)."""
    return datetime.combine(filed_on + timedelta(days=1), time(0), IST).astimezone(timezone.utc)


@dataclass
class Extraction:
    """Everything needed to check the facts again later: the pages sent and the LLM's answers."""
    symbol: str
    instrument_id: str
    pdf_file: str
    pdf_sha256: str
    fiscal_year_end: date
    filed_on: date | None
    extractor: str
    calls: list[dict] = field(default_factory=list)  # {"items", "pages": {n: text}, "response"}
    not_searched: list[str] = field(default_factory=list)  # items with no candidate page
    absent: list[dict] = field(default_factory=list)  # find_absence() for each not_searched item
    code_rows: list[dict] = field(default_factory=list)  # findings by code (emphasis of matter "no"), held for review
    refs: dict = field(default_factory=dict)  # figures from other filings the checks use (geography: filed revenue)


def extract(llm, pdf_path: str | Path, symbol: str, instrument_id: str, fiscal_year_end: date,
            filed_on: date | None, pages: list[str] | None = None) -> Extraction:
    pdf_path = Path(pdf_path)
    pages = pages if pages is not None else pdf_pages(pdf_path)
    years = [fiscal_year_end, fiscal_year_end.replace(year=fiscal_year_end.year - 1)]
    planned, missing = plan_calls(pages)
    ex = Extraction(symbol, instrument_id, pdf_path.name, hashlib.sha256(pdf_path.read_bytes()).hexdigest()
                    if pdf_path.exists() else "", fiscal_year_end, filed_on, llm.model_for(TASK), not_searched=missing,
                    absent=[find_absence(pages, ITEM_BY_NAME[n]) for n in missing])
    for pc in planned:
        sent = {n: pages[n - 1] for n in pc.pages}
        text = llm.complete(task=TASK, system=SYSTEM, prompt=build_prompt(symbol, years, pc.items, sent),
                            max_tokens=MAX_OUTPUT_TOKENS)
        ex.calls.append({"items": pc.items, "pages": {str(k): v for k, v in sent.items()}, "response": text})
    return ex


FORENSIC_MAX_OUTPUT_TOKENS = 2_500
FORENSIC_GROUPS = (("contingent_liabilities_total",),
                   ("related_party_loans_outstanding", "related_party_purchases", "related_party_sales"),
                   ("borrowing_costs_capitalised",))


def plan_forensic(pages: list[str]) -> tuple[list[PlannedCall], list[str], list[int]]:
    """(number calls, number items with no candidate page, auditor pages to send). Code only, no LLM."""
    calls, missing = [], []
    for group in FORENSIC_GROUPS:  # one group per note, so each item gets up to 3 pages of its own note
        c, m = plan_calls(pages, tuple(ITEM_BY_NAME[n] for n in group))
        calls += c
        missing += m
    return calls, missing, auditor_call_pages(pages)


def extract_forensic(llm, pdf_path: str | Path, symbol: str, instrument_id: str, fiscal_year_end: date,
                     filed_on: date | None, pages: list[str] | None = None) -> Extraction:
    """Forensic note items: number calls on keyword pages, one call on the consolidated auditor's report pages."""
    pdf_path = Path(pdf_path)
    pages = pages if pages is not None else pdf_pages(pdf_path)
    years = [fiscal_year_end, fiscal_year_end.replace(year=fiscal_year_end.year - 1)]
    planned, missing, audit = plan_forensic(pages)
    eom = emphasis_by_code(pages)
    text_items = [i.name for i in FORENSIC_TEXT if not (eom and i.name == "emphasis_of_matter")]
    if not audit:
        missing += [i.name for i in FORENSIC_TEXT]
        text_items = []
    ex = Extraction(symbol, instrument_id, pdf_path.name, hashlib.sha256(pdf_path.read_bytes()).hexdigest()
                    if pdf_path.exists() else "", fiscal_year_end, filed_on, llm.model_for(TASK), not_searched=missing,
                    absent=[find_absence(pages, ITEM_BY_NAME[n]) if ITEM_BY_NAME[n].patterns else
                            {"item": n, "page": None, "quote": None, "mentions": []} for n in missing],
                    code_rows=[eom] if eom else [])
    for pc in planned:
        sent = {n: pages[n - 1] for n in pc.pages}
        text = llm.complete(task=TASK, system=SYSTEM, prompt=build_prompt(symbol, years, pc.items, sent),
                            max_tokens=FORENSIC_MAX_OUTPUT_TOKENS)
        ex.calls.append({"items": pc.items, "pages": {str(k): v for k, v in sent.items()}, "response": text})
    if text_items:
        sent = {n: pages[n - 1] for n in audit}
        text = llm.complete(task=TASK, system=TEXT_SYSTEM, prompt=build_text_prompt(symbol, years[0], text_items, sent),
                            max_tokens=FORENSIC_MAX_OUTPUT_TOKENS)
        ex.calls.append({"items": text_items, "pages": {str(k): v for k, v in sent.items()}, "response": text,
                         "kind": "text"})
    return ex


# ---------------------------------------------------------------- a total added by code from listed items

ITEMS_SYSTEM = ("You copy figures from annual report pages with exact quotes. You never calculate, add up or convert "
                "numbers, and you never give a total. Answer with JSON only.")


def build_items_prompt(company: str, years: list[date], pages: dict[int, str]) -> str:
    yrs = ", ".join(str(y) for y in years)
    body = "\n\n".join(f"=== PAGE {n} ===\n{t}" for n, t in sorted(pages.items()))
    return f"""Company: {company}. Annual report pages are below, each starting with "=== PAGE n ===".

List every CONTINGENT LIABILITY item (consolidated) that these pages give an amount for, one fact per item and fiscal
year ending {yrs}. Contingent liabilities are claims or demands not provided for in the accounts (for example tax
demands being contested, claims not acknowledged as debts, guarantees). Leave out capital commitments, amounts the
pages say are already provided for, and amounts the pages say are not included in contingent liabilities.

Rules:
- Never add figures up and never give a total.
- "label": the item's heading or label as printed (for example "Indirect tax matters").
- "value": the number exactly as printed; "unit": "crore", "lakh" or "million" as the page states it.
- "page": the page number from the "=== PAGE n ===" line.
- "quote": one continuous piece of text copied exactly from that page, containing the number.

Answer with this JSON only:
{{"items": [{{"label": "...", "fiscal_year_end": "YYYY-MM-DD", "value": 0, "unit": "crore", "page": 0, "quote": "..."}}],
 "not_found": []}}

{body}"""


def extract_contingent_items(llm, pdf_path: str | Path, symbol: str, instrument_id: str, fiscal_year_end: date,
                             filed_on: date | None, page_numbers: list[int], note_text: str,
                             pages: list[str] | None = None) -> Extraction:
    """One call: the listed contingent liability items with quotes. Code checks each one and adds them later
    (fact_rows). note_text is kept for the caller's signature; no count rule is applied (owner's decision, 7 Dec 2026:
    items can sit in two notes, so an item count cannot match a note's amount lines)."""
    pdf_path = Path(pdf_path)
    pages = pages if pages is not None else pdf_pages(pdf_path)
    years = [fiscal_year_end, fiscal_year_end.replace(year=fiscal_year_end.year - 1)]
    ex = Extraction(symbol, instrument_id, pdf_path.name, hashlib.sha256(pdf_path.read_bytes()).hexdigest()
                    if pdf_path.exists() else "", fiscal_year_end, filed_on, llm.model_for(TASK))
    sent = {n: pages[n - 1] for n in page_numbers}
    text = llm.complete(task=TASK, system=ITEMS_SYSTEM, prompt=build_items_prompt(symbol, years, sent),
                        max_tokens=FORENSIC_MAX_OUTPUT_TOKENS)
    ex.calls.append({"items": ["contingent_liabilities_total"], "pages": {str(k): v for k, v in sent.items()},
                     "response": text, "kind": "sum_items"})
    return ex


SUM_NOTE = "sum of {n} listed items, added by code"
_PAIR_YEARS = re.compile(r"(\d[\d,]*(?:\.\d+)?)\s*crores?\s+and\s+[^\d\s]{0,2}\s*(\d[\d,]*(?:\.\d+)?)\s*crores?\s+as\s+at\s+"
                         r"[A-Za-z]+\s+\d{1,2},?\s+(\d{4})\s+and\s+(\d{4})", re.I)


def item_year_check(clean: dict, page_text: str, printed) -> str | None:
    """For "X crore and Y crore as at March 31, 2026 and 2025" on the page: X belongs to the first year, Y to the
    second. A failure reason when the item's year does not match its number; None when it matches or no such
    statement holds the number (then the year is not checked by code and the item is held for review anyway)."""
    try:
        v = Decimal(str(printed).replace(",", "").strip("() "))
    except InvalidOperation:
        return None
    for m in _PAIR_YEARS.finditer(re.sub(r"\s+", " ", page_text)):
        a, b = (Decimal(x.replace(",", "")) for x in m.group(1, 2))
        ya, yb = int(m.group(3)), int(m.group(4))
        if v in (a, b) and a != b:
            want = ya if v == a else yb
            if clean["fiscal_year_end"].year != want:
                return (f"year check failed: the page gives {v:,} for {want} (\"{m.group(0)[:60]}...\"), not for "
                        f"{clean['fiscal_year_end'].year}")
            return None
    return None


def sum_item_rows(ex: Extraction, call: dict, years: list[date]) -> tuple[list[dict], list[dict]]:
    """(total rows per year, checked items). A total is only given for a year whose items all pass the checks; it
    stays "needs review" until the owner confirms it. Checks per item: quote on the page word for word, number in the
    quote, and the year (item_year_check). No count rule (owner's decision, 7 Dec 2026)."""
    sent = {int(k): v for k, v in call["pages"].items()}
    try:
        raw = parse_response(call["response"]).get("items") or []
    except (ValueError, json.JSONDecodeError) as e:
        raw, err = [], f"answer was not valid JSON ({e})"
    else:
        err = None
    known = {"contingent_liabilities_total": ITEM_BY_NAME["contingent_liabilities_total"]}
    items = []
    for it in raw:
        clean, why = check_fact({**it, "item": "contingent_liabilities_total"}, sent, years, known)
        if (why is None or why.startswith("needs review")) and clean["value"] is not None:
            year_why = item_year_check(clean, sent[clean["page"]], it.get("value"))
            why = year_why if year_why else why
        items.append({"label": str(it.get("label") or "").strip(), **clean, "why": why})
    rows = []
    for fy in years:
        mine = [i for i in items if i["fiscal_year_end"] == fy]
        failed = [i for i in mine if i["why"] and not i["why"].startswith("needs review")]
        if err or not mine:
            continue
        n = len(mine)
        listing = "; ".join(f"{i['label'] or '?'} {i['value'] / 1e7:,.0f} crore (page {i['page']})" if i["value"]
                            is not None and not (i["why"] or "").startswith("year check") else f"{i['label'] or '?'}: {i['why']}" for i in mine)
        if failed:
            note = f"items failed a check, no total: {listing}"
            value = None
        else:
            note = f"needs review: {SUM_NOTE.format(n=n)}: {listing}"
            value = sum(i["value"] for i in mine)
        rows.append({"instrument_id": ex.instrument_id, "extractor": ex.extractor,
                     "published_at": published_at_for(ex.filed_on) if ex.filed_on else None,
                     "source_ref": f"{ex.pdf_file} sha256:{ex.pdf_sha256[:12]}", "item": "contingent_liabilities_total",
                     "fiscal_year_end": fy, "value": value, "unit": "crore" if value is not None else None,
                     "page": min(i["page"] for i in mine if i["page"]) if any(i["page"] for i in mine) else None,
                     "quote": None, "value_text": None, "verified": False, "check_note": note})
    return rows, items


def fact_rows(ex: Extraction) -> list[dict]:
    """Check every fact the LLM gave. One row per item and year; failures kept with verified = false."""
    years = [ex.fiscal_year_end, ex.fiscal_year_end.replace(year=ex.fiscal_year_end.year - 1)]
    published = published_at_for(ex.filed_on) if ex.filed_on else None
    rows: dict[tuple, dict] = {}
    unplaced = 0
    for call in ex.calls:
        if call.get("kind") == "sum_items":  # listed items added by code, below
            for r in sum_item_rows(ex, call, years)[0]:
                rows[(r["item"], r["fiscal_year_end"])] = r
            continue
        if call.get("kind") == "geo_items":  # region rows, checked and reconciled by code (smt.sources.geography)
            from smt.sources.geography import geo_rows
            for r in geo_rows(ex, call, years)[0]:
                rows[(r["item"], r["fiscal_year_end"], r["entry_ref"])] = r
            continue
        sent = {int(k): v for k, v in call["pages"].items()}
        try:
            facts = parse_response(call["response"]).get("facts") or []
        except (ValueError, json.JSONDecodeError) as e:
            facts = [{"item": n, "fiscal_year_end": str(years[0]), "_error": f"answer was not valid JSON ({e})"}
                     for n in call["items"]]
        text = call.get("kind") == "text"
        checker, asked = (check_text_fact, years[:1]) if text else (check_fact, years)  # auditor items: own year only
        for f in facts:
            clean, why = checker(f, sent, asked) if "_error" not in f else (
                {"item": f["item"], "value": None, "unit": None, "page": None, "quote": None,
                 "fiscal_year_end": years[0]}, f["_error"])
            clean.setdefault("value_text", None)
            if clean["item"] not in ITEM_BY_NAME or clean["fiscal_year_end"] not in years:
                unplaced += 1  # cannot be stored under the contract (unknown item or year); counted only
                continue
            row = {"instrument_id": ex.instrument_id, "extractor": ex.extractor, "published_at": published,
                   "source_ref": f"{ex.pdf_file} sha256:{ex.pdf_sha256[:12]}", **clean,
                   "verified": why is None, "check_note": why}
            key = (clean["item"], clean["fiscal_year_end"])
            old = rows.get(key)
            if old is None or (row["verified"] and not old["verified"]):
                rows[key] = row
            elif row["verified"] and old["verified"] and (row["value"], row["value_text"]) != (old["value"],
                                                                                         old["value_text"]):
                for r in (old, row):
                    r["verified"], r["check_note"] = False, "two different values were given for this item and year"
    lease_rate_check(rows, years)
    lease_sum_check(rows, years)
    base = {"instrument_id": ex.instrument_id, "extractor": ex.extractor, "published_at": published,
            "source_ref": f"{ex.pdf_file} sha256:{ex.pdf_sha256[:12]}", "fiscal_year_end": years[0], "value": None,
            "unit": None, "verified": False, "value_text": None}
    for c in ex.code_rows:  # a code finding: kept for the owner to confirm, never verified by itself
        rows.setdefault((c["item"], years[0]), {**base, "item": c["item"], "page": c["page"], "quote": c["quote"],
                                                "value_text": c["value_text"], "check_note": c["check_note"]})
    for a in ex.absent:  # no candidate page: never asked, never zero
        rows.setdefault((a["item"], years[0]), {**base, "item": a["item"], "page": a.get("page"), "quote": a.get("quote"),
                                                "check_note": absence_note(a)})
    for call in ex.calls:  # asked, but no fact came back for the latest year
        if call.get("kind") == "geo_items":
            if not any(k[0] == "geography_revenue" for k in rows):
                rows[("geography_revenue", years[0], None)] = {**base, "item": "geography_revenue", "page": None,
                                                              "quote": None, "entry_ref": None,
                                                              "check_note": f"{NOT_FOUND} on the pages sent"}
            continue
        for n in call["items"]:
            rows.setdefault((n, years[0]), {**base, "item": n, "page": None, "quote": None,
                                            "check_note": f"{NOT_FOUND} on the pages sent"})
    return list(rows.values())


class ReportFactsRecord:
    """Adapter: fetch() serialises an Extraction; parse() runs the checks on it."""

    name = "annual_report_llm"
    dataset = "report_facts"
    raw_ext = "json"

    def __init__(self, ex: Extraction) -> None:
        if ex.filed_on is None:
            raise ValueError("the annual report's filing date is needed (published_at); it is never guessed")
        self.ex = ex

    @property
    def context(self) -> dict:
        return {"instrument_id": self.ex.instrument_id, "fiscal_year_end": str(self.ex.fiscal_year_end),
                "pdf_sha256": self.ex.pdf_sha256}

    def fetch(self) -> bytes:
        d = dict(self.ex.__dict__)
        if not d.get("refs"):  # only geography extractions carry refs, so older payloads stay byte for byte
            d.pop("refs", None)
        return json.dumps(d, default=str, sort_keys=True).encode()

    def parse(self, payload: bytes) -> list[dict]:
        d = json.loads(payload)
        d["fiscal_year_end"] = date.fromisoformat(d["fiscal_year_end"])
        d["filed_on"] = date.fromisoformat(d["filed_on"]) if d.get("filed_on") else None
        return fact_rows(Extraction(**d))
