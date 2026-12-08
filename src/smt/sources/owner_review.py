"""Owner review of report_facts: confirm a stored row, or add a figure the owner read in the report.

Nothing is edited. Both append a new row through the contract, with the payload kept as raw:

- confirm: a copy of the current row with verified = true and check_note "confirmed by owner review: <note>".
  published_at = the time of confirmation, so it is a new key: a later reparse of the LLM extraction
  (published_at = filing day) cannot overwrite it, and a backtest before the review sees the unconfirmed row.
- correct: like confirm, but with the owner's value (in the row's stated unit) instead of the extracted one.
  The original quote and page are kept; the wrong row stays stored and is never used (an older row).
- add: an owner-entered figure (item, value, unit, page, quote). Code still checks the quote is on that
  page of the PDF word for word, the unit is stated there and the value is a number in the quote.
  published_at = end of the filing day, like any figure from the report.
- notfound: the owner's decision that an item stays not found (value None, verified false), with a reason the page
  prints as "not found: <reason>". published_at = the time of the decision, like confirm.

Readers take the row with the latest published_at per instrument, fiscal year and item (current_facts).
"""

import json
from datetime import date, datetime, timezone

from smt.data.lake import Lake
from decimal import Decimal, InvalidOperation

import re

from smt.data.contract import BOOKED_IN, NON_OPERATING_BOOKED_IN, ONE_OFF_CLASSES, ONE_OFF_DOCUMENTS
from smt.sources.annual_report import UNITS, _squash, check_fact, published_at_for, quote_numbers

OWNER_ITEMS = {"rd_expense_standalone", "rd_and_innovation_total", "gold_on_loan"}
CONFIRM_PREFIX = "confirmed by owner review: "
CORRECT_PREFIX = "corrected by owner review: "


def current_facts(lake: Lake, instrument_id: str | None = None, as_of: datetime | None = None) -> list[dict]:
    """The latest row per (instrument, fiscal year, item, entry_ref), as known at as_of (default: now). entry_ref is
    empty except on one_off_item rows, so other items keep one row per (instrument, fiscal year, item)."""
    where, params = ["1=1"], []
    if instrument_id:
        where.append("instrument_id = ?"); params.append(instrument_id)
    if as_of:
        where.append("published_at <= ?"); params.append(as_of)
    cols = ["instrument_id", "fiscal_year_end", "item", "value", "unit", "page", "quote", "extractor", "verified",
            "check_note", "source", "raw_sha256", "value_text", "source_ref", "entry_ref", "after_tax_value", "booked_in",
            "one_off_class", "document", "xbrl_line", "epoch(published_at)"]
    sql = (f"SELECT {', '.join(cols)} FROM (SELECT *, row_number() OVER (PARTITION BY instrument_id, fiscal_year_end, item, "
           f"entry_ref "
           f"ORDER BY published_at DESC, ingested_at DESC) AS rn FROM {lake.read_sql('report_facts')} "
           f"WHERE {' AND '.join(where)}) WHERE rn = 1 ORDER BY instrument_id, item, fiscal_year_end")
    out = []
    for r in lake.query(sql, params):
        d = dict(zip(cols[:-1] + ["published_at"], r))
        d["published_at"] = datetime.fromtimestamp(d["published_at"], timezone.utc)
        out.append(d)
    return out


def find_row(lake: Lake, instrument_id: str, item: str, fiscal_year_end: date, entry_ref: str | None = None) -> dict:
    for r in current_facts(lake, instrument_id):
        if r["item"] == item and r["fiscal_year_end"] == fiscal_year_end and r.get("entry_ref") == entry_ref:
            return r
    raise LookupError(f"no report_facts row for {instrument_id} {item} {fiscal_year_end}"
                      + (f" entry {entry_ref}" if entry_ref else ""))


def find_proposal(lake: Lake, instrument_id: str, item: str, fiscal_year_end: date, entry_ref: str | None,
                  raw_prefix: str) -> dict:
    """One stored row by its raw payload (sha256 prefix, at least 8 characters), current or not: used to confirm a
    re-proposed row whose filing date is older than an earlier confirm of the same key."""
    if len(raw_prefix) < 8:
        raise LookupError("give at least 8 characters of the raw sha256")
    cols = ["instrument_id", "fiscal_year_end", "item", "value", "unit", "page", "quote", "extractor", "verified",
            "check_note", "source", "raw_sha256", "value_text", "source_ref", "entry_ref", "after_tax_value", "booked_in",
            "one_off_class", "document", "xbrl_line"]
    sql = (f"SELECT DISTINCT {', '.join(cols)} FROM {lake.read_sql('report_facts')} WHERE instrument_id = ? AND item = ? "
           "AND fiscal_year_end = ? AND entry_ref IS NOT DISTINCT FROM ? AND starts_with(raw_sha256, ?)")
    got = [dict(zip(cols, r)) for r in lake.query(sql, [instrument_id, item, fiscal_year_end, entry_ref, raw_prefix])]
    if len(got) != 1:
        raise LookupError(f"{len(got)} stored rows match raw {raw_prefix} for {instrument_id} {item} {fiscal_year_end}")
    return got[0]


class OwnerConfirmation:
    """Adapter: a copy of one current row, confirmed by the owner with a note."""

    name = "owner_review"
    dataset = "report_facts"
    raw_ext = "json"

    def __init__(self, row: dict, note: str, confirmed_at: datetime | None = None) -> None:
        if row.get("value") is None and row.get("value_text") is None:
            raise ValueError("this row has no value (not found or failed a check); there is nothing to confirm")
        if not note.strip():
            raise ValueError("a note saying why is needed to confirm a row")
        self.row, self.note = row, note.strip()
        self.confirmed_at = confirmed_at or datetime.now(timezone.utc)

    @property
    def context(self) -> dict:
        return {"instrument_id": self.row["instrument_id"], "item": self.row["item"],
                "fiscal_year_end": str(self.row["fiscal_year_end"]), "action": "confirm"}

    def fetch(self) -> bytes:
        keep = ("instrument_id", "fiscal_year_end", "item", "value", "unit", "page", "quote", "extractor",
                "check_note", "raw_sha256")
        row = {k: self.row.get(k) for k in keep}
        if self.row.get("value_text") is not None:  # only text rows carry it, so older payloads stay byte for byte
            row["value_text"] = self.row["value_text"]
        for k in ("entry_ref", "after_tax_value", "booked_in", "one_off_class", "document", "xbrl_line"):  # v3/v4,
            # one_off_item rows only (same reason)
            if self.row.get(k) is not None:
                row[k] = self.row[k]
        return json.dumps({"row": row, "note": self.note,
                           "confirmed_at": self.confirmed_at.isoformat()}, default=str, sort_keys=True).encode()

    def parse(self, payload: bytes) -> list[dict]:
        d = json.loads(payload)
        r = d["row"]
        return [{"instrument_id": r["instrument_id"], "fiscal_year_end": date.fromisoformat(r["fiscal_year_end"]),
                 "item": r["item"], "value": r["value"], "unit": r["unit"], "page": r["page"], "quote": r["quote"],
                 "extractor": r["extractor"], "verified": True, "check_note": CONFIRM_PREFIX + d["note"],
                 "value_text": r.get("value_text"), "entry_ref": r.get("entry_ref"),
                 "after_tax_value": r.get("after_tax_value"), "booked_in": r.get("booked_in"),
                 "one_off_class": r.get("one_off_class"), "document": r.get("document"), "xbrl_line": r.get("xbrl_line"),
                 "published_at": datetime.fromisoformat(d["confirmed_at"]),
                 "source_ref": f"confirms raw {(r.get('raw_sha256') or '')[:12]} (was: {r.get('check_note') or '-'})"}]


NOT_FOUND_PREFIX = "not found: "


class OwnerNotFound:
    """Adapter: the owner decides an item stays not found. No value is stored; the reason is kept for the page."""

    name = "owner_not_found"
    dataset = "report_facts"
    raw_ext = "json"

    def __init__(self, instrument_id: str, item: str, fiscal_year_end: date, reason: str, note: str,
                 was: dict | None = None, decided_at: datetime | None = None) -> None:
        if not reason.strip() or not note.strip():
            raise ValueError("a reason (shown on the page) and a note (the owner's decision) are needed")
        if was is not None and (was.get("verified") or was.get("value") is not None or was.get("value_text")):
            raise ValueError(f"{item} {fiscal_year_end} has a value or a verified row; not overwritten with not found")
        self.instrument_id, self.item, self.fiscal_year_end = instrument_id, item, fiscal_year_end
        self.reason, self.note, self.was = reason.strip(), note.strip(), was
        self.decided_at = decided_at or datetime.now(timezone.utc)

    @property
    def context(self) -> dict:
        return {"instrument_id": self.instrument_id, "item": self.item, "fiscal_year_end": str(self.fiscal_year_end),
                "action": "not_found"}

    def fetch(self) -> bytes:
        return json.dumps({"instrument_id": self.instrument_id, "item": self.item,
                           "fiscal_year_end": str(self.fiscal_year_end), "reason": self.reason, "note": self.note,
                           "was": (self.was or {}).get("check_note"), "decided_at": self.decided_at.isoformat()},
                          sort_keys=True).encode()

    def parse(self, payload: bytes) -> list[dict]:
        d = json.loads(payload)
        return [{"instrument_id": d["instrument_id"], "fiscal_year_end": date.fromisoformat(d["fiscal_year_end"]),
                 "item": d["item"], "value": None, "unit": None, "page": None, "quote": None, "extractor": "owner",
                 "verified": False, "check_note": NOT_FOUND_PREFIX + d["reason"], "value_text": None,
                 "published_at": datetime.fromisoformat(d["decided_at"]),
                 "source_ref": f"owner's decision: {d['note']} (was: {d['was'] or '-'})"}]


class OwnerCorrection(OwnerConfirmation):
    """Adapter: a copy of one current row with the owner's value. Quote and page are kept as they were."""

    name = "owner_correction"

    def __init__(self, row: dict, value: str | float, note: str, confirmed_at: datetime | None = None) -> None:
        unit = row.get("unit")
        if unit not in UNITS:
            raise ValueError(f"this row has no usable unit ({unit!r}); it cannot be corrected, add it instead")
        if not note.strip():
            raise ValueError("a note saying why is needed to correct a row")
        try:
            printed = Decimal(str(value).replace(",", ""))
        except InvalidOperation:
            raise ValueError(f"value {value!r} is not a number") from None
        self.row, self.note = row, note.strip()
        self.printed = printed
        self.confirmed_at = confirmed_at or datetime.now(timezone.utc)

    @property
    def context(self) -> dict:
        return {**super().context, "action": "correct"}

    def fetch(self) -> bytes:
        d = json.loads(super().fetch())
        d["new_value_as_printed"] = str(self.printed)
        return json.dumps(d, sort_keys=True).encode()

    def parse(self, payload: bytes) -> list[dict]:
        (row,) = super().parse(payload)
        d = json.loads(payload)
        old = d["row"]["value"]
        row["value"] = float(Decimal(d["new_value_as_printed"]) * UNITS[row["unit"]])
        row["check_note"] = CORRECT_PREFIX + d["note"]
        row["source_ref"] = (f"corrects raw {(d['row'].get('raw_sha256') or '')[:12]} "
                             f"(was {old / 1e7 if old is not None else '-'} crore: {d['row'].get('check_note') or '-'})")
        return [row]


class OwnerEntry:
    """Adapter: a figure the owner read in the report. The quote is checked against the PDF page text."""

    name = "owner_entry"
    dataset = "report_facts"
    raw_ext = "json"

    def __init__(self, *, instrument_id: str, item: str, fiscal_year_end: date, value: float, unit: str, page: int,
                 quote: str, page_text: str, note: str, filed_on: date, pdf_file: str, pdf_sha256: str) -> None:
        if item not in OWNER_ITEMS:
            raise ValueError(f"owner entries are for {sorted(OWNER_ITEMS)}; {item!r} comes from the LLM extraction")
        if filed_on is None:
            raise ValueError("the annual report's filing date is needed (published_at); it is never guessed")
        self.d = {"instrument_id": instrument_id, "item": item, "fiscal_year_end": str(fiscal_year_end), "value": value,
                  "unit": unit, "page": page, "quote": quote, "page_text": page_text, "note": note,
                  "filed_on": str(filed_on), "pdf_file": pdf_file, "pdf_sha256": pdf_sha256}
        self.parse(self.fetch())  # refuse at once if the checks fail

    @property
    def context(self) -> dict:
        return {"instrument_id": self.d["instrument_id"], "item": self.d["item"],
                "fiscal_year_end": self.d["fiscal_year_end"], "action": "add"}

    def fetch(self) -> bytes:
        return json.dumps(self.d, sort_keys=True).encode()

    def parse(self, payload: bytes) -> list[dict]:
        d = json.loads(payload)
        fy = date.fromisoformat(d["fiscal_year_end"])
        fact = {k: d[k] for k in ("item", "value", "unit", "page", "quote")} | {"fiscal_year_end": d["fiscal_year_end"]}
        clean, why = check_fact(fact, {d["page"]: d["page_text"]}, [fy], known=OWNER_ITEMS)
        if why and not why.startswith("needs review"):  # the owner has chosen the column; other checks must pass
            raise ValueError(f"owner entry failed a check: {why}")
        return [{"instrument_id": d["instrument_id"], **clean, "extractor": "owner", "verified": True,
                 "check_note": d["note"], "published_at": published_at_for(date.fromisoformat(d["filed_on"])),
                 "source_ref": f"{d['pdf_file']} sha256:{d['pdf_sha256'][:12]}"}]


# ---------------------------------------------------------------- one-off items (v3 7 Dec, v4 8 Dec 2026)

ONE_OFF_WORDS = re.compile(r"\bone[- ]?time\b|\bnon[- ]?recurring\b", re.I)  # v3 rule (kept for the old rows' notes)
CLASS_WORDS = {
    "one_time": re.compile(r"\bone[- ]?time\b|\bnon[- ]?recurring\b|\bexceptional\b", re.I),
    "non_operating": re.compile(r"\bnon[- ]?operat(?:ional|ing)\b", re.I),
    "management_excluded": re.compile(r"\bexclud|\badjust(?:ed|ing) for\b|\bbefore\b", re.I),
}
FAIR_VALUE_WORDS = re.compile(r"\bfair\s*val\s*ue\b|\bremeasure", re.I)
RECONCILE_TOLERANCE_CRORE = Decimal(2)  # owner's rule, 8 Dec 2026


def _num_in(quote: str, value: Decimal) -> bool:
    """value is a number in the quote, read as printed or with the spaces taken out ("1, 793" -> 1,793)."""
    return abs(value) in quote_numbers(quote) or abs(value) in quote_numbers(_squash(quote))


def tie_checks(tie: dict, pages: dict[int, str], what: str) -> list[str]:
    """A figure the filing prints: its quote is on its page word for word and its number is in the quote."""
    why = []
    for side in ("reported", "stated"):
        f = tie.get(side) or {}
        page, quote, crore = f.get("page"), f.get("quote") or "", f.get("crore")
        if crore is None or page is None or not quote:
            why.append(f"{what}: the {side} figure needs a page, a quote and an amount")
            continue
        if page not in pages:
            why.append(f"{what}: page {page} of the {side} figure is not in the PDF")
            continue
        if _squash(quote) not in _squash(pages[page]):
            why.append(f"{what}: the {side} figure's quote is not on page {page} word for word")
        if not _num_in(quote, Decimal(str(crore))):
            why.append(f"{what}: the {side} figure {crore} is not a number in its quote")
    return why


def reconciliation(tie: dict, pages: dict[int, str], value_crore: float, filed_crore: float | None) -> tuple[list[str], str]:
    """management_excluded: a stated 'excluding' figure equals the reported figure minus the items, within Rs 2 crore.
    -> (reasons it fails, the sum as text). filed_crore = the filed XBRL value of the reported line, when loaded."""
    why = tie_checks(tie, pages, "reconciliation")
    try:
        rep, st = Decimal(str(tie["reported"]["crore"])), Decimal(str(tie["stated"]["crore"]))
        items = [Decimal(str(x)) for x in tie.get("items_crore") or []]
    except (KeyError, TypeError, InvalidOperation):
        return why + ["reconciliation: reported, stated and items must be numbers"], ""
    if abs(Decimal(str(value_crore))) not in [abs(x) for x in items]:
        why.append(f"reconciliation: this row's amount {value_crore} is not one of the items removed")
    diff = rep - sum(items) - st
    label = tie.get("label") or "figure"
    text = (f"{label}: reported {rep:,} - items {' - '.join(f'{x:,}' for x in items)} = {rep - sum(items):,}; stated "
            f"excluding figure {st:,}; difference {diff:+,} crore (limit {RECONCILE_TOLERANCE_CRORE} crore)")
    if abs(diff) > RECONCILE_TOLERANCE_CRORE:
        why.append(f"reconciliation does not tie: {text}")
    if filed_crore is not None and abs(Decimal(str(filed_crore)) - rep) > 1:
        why.append(f"reconciliation: the reported {label} {rep:,} differs from the filed XBRL figure {filed_crore:,}")
    return why, text


def after_tax_from_tie(tie: dict, pages: dict[int, str]) -> tuple[list[str], Decimal | None, str]:
    """After-tax amount = reported profit after tax - the stated profit after tax excluding the item."""
    why = tie_checks(tie, pages, "after-tax amount")
    try:
        rep, st = Decimal(str(tie["reported"]["crore"])), Decimal(str(tie["stated"]["crore"]))
    except (KeyError, TypeError, InvalidOperation):
        return why + ["after-tax amount: reported and stated must be numbers"], None, ""
    return why, rep - st, f"after tax = reported profit after tax {rep:,} - stated excluding it {st:,} = {rep - st:,}"


def one_off_checks(value_crore: float, quote: str, page_text: str, booked_in: str,
                   other_income_crore: float | None, one_off_class: str | None = None,
                   xbrl_line: str | None = None) -> list[str]:
    """Reasons a proposed one-off row may NOT be confirmed on the owner's behalf; [] = every check passed.
    1. the quote is on the page word for word; 2. the amount is a number in the quote; 3. booked (or filed in XBRL) in
    other income: the amount is not larger than that quarter's other income; 4. the class words (v4) - or, with no
    class (v3 rows), the quote calls it one-time or non-recurring. The reconciliation for management_excluded is
    checked separately (reconciliation)."""
    why = []
    if _squash(quote) not in _squash(page_text):
        why.append("quote is not on the page word for word")
    try:
        amount = abs(Decimal(str(value_crore)))
    except InvalidOperation:
        return why + [f"amount {value_crore!r} is not a number"]
    if amount not in quote_numbers(quote):
        why.append(f"amount {amount} is not a number in the quote")
    if "other_income" in (booked_in, xbrl_line):
        where = "booked in" if booked_in == "other_income" else "filed in XBRL inside"
        if other_income_crore is None:
            why.append(f"{where} other income, but that quarter's other income is not loaded")
        elif amount > Decimal(str(other_income_crore)):
            why.append(f"amount {amount} crore is larger than the quarter's other income {other_income_crore} crore")
    if one_off_class is None:
        if not ONE_OFF_WORDS.search(quote):
            why.append("the quote does not call it one-time or non-recurring")
    elif one_off_class == "one_time":
        if not CLASS_WORDS["one_time"].search(quote):
            why.append("one_time: the quote does not call it one-time, non-recurring or exceptional")
    elif one_off_class == "non_operating":
        if not (CLASS_WORDS["non_operating"].search(quote)
                or (FAIR_VALUE_WORDS.search(quote) and booked_in == "own_line")):
            why.append("non_operating: the quote does not call it non-operational, and it is not a fair value or "
                       "remeasurement item on its own line")
    elif one_off_class == "management_excluded":
        if booked_in in NON_OPERATING_BOOKED_IN:
            why.append(f"management_excluded: booked in {booked_in}, not inside an operating line")
        if not CLASS_WORDS["management_excluded"].search(quote):
            why.append("management_excluded: the quote does not show the company removing it (excluding, adjusted "
                       "for, before)")
    return why


PASSED = "proposed one-off, every check passed"


class OwnerOneOff:
    """Adapter: a one-off item the owner proposes from a results filing. Stored as NOT verified, with the result of
    the checks in check_note; it counts only after a confirm. v4: the class, the document and the XBRL line; a
    management_excluded row needs a reconciliation; an after-tax amount may come from a stated profit-after-tax tie."""

    name = "owner_one_off"
    dataset = "report_facts"
    raw_ext = "json"

    def __init__(self, *, instrument_id: str, quarter_end: date, entry_ref: str, value_crore: float,
                 after_tax_crore: float | None, booked_in: str, page: int, quote: str, page_text: str,
                 other_income_crore: float | None, filed_on: date, pdf_file: str, pdf_sha256: str, note: str,
                 one_off_class: str | None = None, document: str | None = None, xbrl_line: str | None = None,
                 pages: dict[int, str] | None = None, reconcile: dict | None = None, after_tax_tie: dict | None = None,
                 filed_reported_crore: float | None = None) -> None:
        if booked_in not in BOOKED_IN:
            raise ValueError(f"booked_in must be one of {sorted(BOOKED_IN)}")
        if xbrl_line is not None and xbrl_line not in BOOKED_IN:
            raise ValueError(f"xbrl_line must be one of {sorted(BOOKED_IN)}")
        if one_off_class is not None and one_off_class not in ONE_OFF_CLASSES:
            raise ValueError(f"class must be one of {sorted(ONE_OFF_CLASSES)}")
        if one_off_class is not None and document not in ONE_OFF_DOCUMENTS:
            raise ValueError(f"document must be one of {sorted(ONE_OFF_DOCUMENTS)}")
        if not entry_ref.strip():
            raise ValueError("entry_ref (a short name for the row) is needed")
        if filed_on is None:
            raise ValueError("the results filing date is needed (published_at); it is never guessed")
        if after_tax_crore is not None and after_tax_tie is not None:
            raise ValueError("give the after-tax amount or the profit-after-tax tie, not both")
        pages = pages or {page: page_text}
        why = one_off_checks(value_crore, quote, page_text, booked_in, other_income_crore, one_off_class, xbrl_line)
        sums = []
        if one_off_class == "management_excluded":
            if reconcile is None:
                why.append("management_excluded: no reconciliation given; the quote alone is not enough")
            else:
                w, text = reconciliation(reconcile, pages, value_crore, filed_reported_crore)
                why += w
                sums.append("reconciliation " + text)
        if after_tax_tie is not None:
            w, at, text = after_tax_from_tie(after_tax_tie, pages)
            why += w
            sums.append(text)
            after_tax_crore = None if at is None else at
        self.d = {"instrument_id": instrument_id, "quarter_end": str(quarter_end), "entry_ref": entry_ref.strip(),
                  "value_crore": str(value_crore), "after_tax_crore": None if after_tax_crore is None else
                  str(after_tax_crore), "booked_in": booked_in, "page": page, "quote": quote, "why": why,
                  "other_income_crore": other_income_crore, "filed_on": str(filed_on), "pdf_file": pdf_file,
                  "pdf_sha256": pdf_sha256, "note": note}
        if one_off_class is not None:  # v4 keys only when given, so v3 payloads stay byte for byte
            self.d.update({"class": one_off_class, "document": document, "xbrl_line": xbrl_line, "sums": sums,
                           "reconcile": reconcile, "after_tax_tie": after_tax_tie,
                           "filed_reported_crore": filed_reported_crore})

    @property
    def context(self) -> dict:
        return {"instrument_id": self.d["instrument_id"], "item": "one_off_item", "fiscal_year_end": self.d["quarter_end"],
                "entry_ref": self.d["entry_ref"], "action": "propose"}

    def fetch(self) -> bytes:
        return json.dumps(self.d, sort_keys=True).encode()

    def parse(self, payload: bytes) -> list[dict]:
        d = json.loads(payload)
        cr = UNITS["crore"]
        why, cls = d["why"], d.get("class")
        if cls is None:  # v3 wording
            passed = (PASSED + " (quote on the page word for word, amount in the quote, called one-time or "
                      "non-recurring" + (", not above the quarter's other income" if d["booked_in"] == "other_income"
                                         else "") + ")")
        else:
            passed = (PASSED + f" ({cls}: quote on the page word for word, amount in the quote, class words found"
                      + (", not above the quarter's other income" if "other_income" in (d["booked_in"], d.get("xbrl_line"))
                         else "") + (", reconciliation ties" if cls == "management_excluded" else "") + ")")
        note = (passed if not why else "proposed one-off, NOT confirmable: " + "; ".join(why))
        note += "".join(f"; {x}" for x in d.get("sums") or [])
        note += f"; {d['note']}" if d.get("note") else ""
        return [{"instrument_id": d["instrument_id"], "fiscal_year_end": date.fromisoformat(d["quarter_end"]),
                 "item": "one_off_item", "value": float(Decimal(d["value_crore"]) * cr), "unit": "crore",
                 "page": d["page"], "quote": d["quote"], "extractor": "owner", "verified": False, "check_note": note,
                 "value_text": None, "entry_ref": d["entry_ref"],
                 "after_tax_value": None if d["after_tax_crore"] is None else float(Decimal(d["after_tax_crore"]) * cr),
                 "booked_in": d["booked_in"], "one_off_class": cls, "document": d.get("document"),
                 "xbrl_line": d.get("xbrl_line"), "published_at": published_at_for(date.fromisoformat(d["filed_on"])),
                 "source_ref": f"{d['pdf_file']} sha256:{d['pdf_sha256'][:12]}"}]
