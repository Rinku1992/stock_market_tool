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

from smt.data.contract import BOOKED_IN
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
            "epoch(published_at)"]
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
        for k in ("entry_ref", "after_tax_value", "booked_in"):  # v3, one_off_item rows only (same reason)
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


# ---------------------------------------------------------------- one-off items (v3, 7 Dec 2026)

ONE_OFF_WORDS = re.compile(r"\bone[- ]?time\b|\bnon[- ]?recurring\b", re.I)


def one_off_checks(value_crore: float, quote: str, page_text: str, booked_in: str,
                   other_income_crore: float | None) -> list[str]:
    """Reasons a proposed one-off row may NOT be confirmed on the owner's behalf; [] = every check passed.
    1. the quote is on the page word for word; 2. the amount is a number in the quote; 3. booked in other income:
    the amount is not larger than that quarter's other income; 4. the quote itself calls it one-time or non-recurring."""
    why = []
    if _squash(quote) not in _squash(page_text):
        why.append("quote is not on the page word for word")
    try:
        amount = abs(Decimal(str(value_crore)))
    except InvalidOperation:
        return why + [f"amount {value_crore!r} is not a number"]
    if amount not in quote_numbers(quote):
        why.append(f"amount {amount} is not a number in the quote")
    if booked_in == "other_income":
        if other_income_crore is None:
            why.append("booked in other income, but that quarter's other income is not loaded")
        elif amount > Decimal(str(other_income_crore)):
            why.append(f"amount {amount} crore is larger than the quarter's other income {other_income_crore} crore")
    if not ONE_OFF_WORDS.search(quote):
        why.append("the quote does not call it one-time or non-recurring")
    return why


class OwnerOneOff:
    """Adapter: a one-off item the owner proposes from a results filing note. Stored as NOT verified, with the
    result of the checks in check_note; it counts only after a confirm."""

    name = "owner_one_off"
    dataset = "report_facts"
    raw_ext = "json"

    def __init__(self, *, instrument_id: str, quarter_end: date, entry_ref: str, value_crore: float,
                 after_tax_crore: float | None, booked_in: str, page: int, quote: str, page_text: str,
                 other_income_crore: float | None, filed_on: date, pdf_file: str, pdf_sha256: str, note: str) -> None:
        if booked_in not in BOOKED_IN:
            raise ValueError(f"booked_in must be one of {sorted(BOOKED_IN)}")
        if not entry_ref.strip():
            raise ValueError("entry_ref (a short name for the row) is needed")
        if filed_on is None:
            raise ValueError("the results filing date is needed (published_at); it is never guessed")
        why = one_off_checks(value_crore, quote, page_text, booked_in, other_income_crore)
        self.d = {"instrument_id": instrument_id, "quarter_end": str(quarter_end), "entry_ref": entry_ref.strip(),
                  "value_crore": str(value_crore), "after_tax_crore": None if after_tax_crore is None else
                  str(after_tax_crore), "booked_in": booked_in, "page": page, "quote": quote, "why": why,
                  "other_income_crore": other_income_crore, "filed_on": str(filed_on), "pdf_file": pdf_file,
                  "pdf_sha256": pdf_sha256, "note": note}

    @property
    def context(self) -> dict:
        return {"instrument_id": self.d["instrument_id"], "item": "one_off_item", "fiscal_year_end": self.d["quarter_end"],
                "entry_ref": self.d["entry_ref"], "action": "propose"}

    def fetch(self) -> bytes:
        return json.dumps(self.d, sort_keys=True).encode()

    def parse(self, payload: bytes) -> list[dict]:
        d = json.loads(payload)
        cr = UNITS["crore"]
        why = d["why"]
        note = ("proposed one-off, every check passed (quote on the page word for word, amount in the quote, called "
                "one-time or non-recurring" + (", not above the quarter's other income" if d["booked_in"] == "other_income"
                                              else "") + ")" if not why else "proposed one-off, NOT confirmable: "
                + "; ".join(why)) + (f"; {d['note']}" if d.get("note") else "")
        return [{"instrument_id": d["instrument_id"], "fiscal_year_end": date.fromisoformat(d["quarter_end"]),
                 "item": "one_off_item", "value": float(Decimal(d["value_crore"]) * cr), "unit": "crore",
                 "page": d["page"], "quote": d["quote"], "extractor": "owner", "verified": False, "check_note": note,
                 "value_text": None, "entry_ref": d["entry_ref"],
                 "after_tax_value": None if d["after_tax_crore"] is None else float(Decimal(d["after_tax_crore"]) * cr),
                 "booked_in": d["booked_in"], "published_at": published_at_for(date.fromisoformat(d["filed_on"])),
                 "source_ref": f"{d['pdf_file']} sha256:{d['pdf_sha256'][:12]}"}]
