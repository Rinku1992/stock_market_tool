"""Company-identified items from results filings (report_facts item one_off_item, owner-entered, verified rows only).

Shared by earnings_power, relative_valuation, capital_returns, reverse_valuation and earnings_quality. Code only, no LLM.

- A row: quarter end (fiscal_year_end), amount before tax (value: + gain, - loss), after-tax amount only when the
  filing states it (after_tax_value), where it is booked (booked_in), where the filed XBRL puts it (xbrl_line), the
  class (one_time, non_operating, management_excluded), the document (results notes or press release), quote and page.
- Core profit (v4, 8 Dec 2026) = reported owners' profit - the filed exceptional items (before tax effect, as before)
  - the after-tax amounts of the verified rows in the 12 months that are NOT booked in exceptional items. A row booked
  in exceptional items is a label and explanation only: the filed quarterly exceptional items line gives the amount
  and the timing, so it is never removed twice.
- When an after-tax amount is not stated, a range: one case removes the full pre-tax amount (no tax on it), the other
  removes amount x (1 - the 12-month effective tax rate). low and high are the smaller and larger profit.
- EBIT and lead ROIC "with the items removed" take out management_excluded rows booked inside operating lines (pre-tax).
  EBIT, ROIC, EV and the reverse valuation maths themselves are not changed.
- adjust() is the v3 rule (7 Dec 2026), kept so the old features keep their old values: one_time rows only, every row
  removed, filed exceptional items not used.
- Discontinued operations (24 Dec 2026, owner's decision): a class of company-identified item read from the filing
  itself (xbrl:ProfitLossFromDiscontinuedOperationsAfterTax, filed every quarter, 0 when there are none). Core profit
  on owners' profit removes the owners' share of the 12-month figure; when the owners' share is not filed (no stored
  line names both discontinued operations and owners of the parent; none is filed today) the full figure is removed
  and the text says so. Core profit on reported (group) profit removes the full figure. A quarter without the line:
  nothing removed, said as not filed (missing is never zero).
"""

from dataclasses import dataclass, field
from datetime import date

from smt.data.contract import NON_OPERATING_BOOKED_IN

NO_ROWS = "one-off items: no results notes loaded"
QUOTE_CHARS = 300


def _month_end(y: int, m: int) -> date:
    from smt.analysts.valuation import _month_end as me
    return me(y, m)


def load_one_offs(lake, instrument_id: str | None, as_of: date) -> tuple[list[dict], bool]:
    """(verified one-off rows known at the as_of close, whether any one_off_item row exists at all)."""
    from smt.data.financials import market_close_utc
    if lake is None or not instrument_id or not lake.has("report_facts"):
        return [], False
    from smt.sources.owner_review import current_facts
    rows = [r for r in current_facts(lake, instrument_id, market_close_utc(as_of)) if r["item"] == "one_off_item"]
    return [r for r in rows if r["verified"] is True and r["value"] is not None], bool(rows)


def window(end: date) -> list[date]:
    return [_month_end(end.year, end.month - 3 * k) for k in range(4)][::-1]


@dataclass
class Adjusted:
    rows: list[dict]  # the one-offs inside the 12 months
    exact: float | None = None  # profit before one-offs, when every after-tax amount is stated
    low: float | None = None
    high: float | None = None
    after_tax: float | None = None  # sum of after-tax one-offs, when every one is stated
    why: str | None = None  # why it is not computed
    notes: list[str] = field(default_factory=list)

    @property
    def done(self) -> bool:
        return self.exact is not None or (self.low is not None and self.high is not None)


def adjust(profit: float | None, rows: list[dict], end: date, tax_rate: float | None) -> Adjusted:
    """Profit before one-off items for the 12 months to `end` (the rows outside them are ignored)."""
    q = set(window(end))
    mine = sorted((r for r in rows if r["fiscal_year_end"] in q), key=lambda r: (r["fiscal_year_end"], r["entry_ref"] or ""))
    a = Adjusted(mine)
    if not mine:
        return a
    if profit is None:
        a.why = "owners' profit missing for the 12 months"
        return a
    stated = [r for r in mine if r["after_tax_value"] is not None]
    unstated = [r for r in mine if r["after_tax_value"] is None]
    base = profit - sum(r["after_tax_value"] for r in stated)
    if not unstated:
        a.after_tax = sum(r["after_tax_value"] for r in mine)
        a.exact = base
        return a
    if tax_rate is None:
        a.why = "an after-tax amount is not stated and the 12-month effective tax rate is not computed"
        return a
    full = base - sum(r["value"] for r in unstated)  # the full pre-tax amount removed (no tax on it)
    taxed = base - sum(r["value"] * (1 - tax_rate) for r in unstated)  # amount x (1 - tax rate) removed
    a.low, a.high = min(full, taxed), max(full, taxed)
    a.notes.append(f"after-tax amount not stated for {len(unstated)} item(s): range from removing the full pre-tax "
                   f"amount to removing it net of the 12-month effective tax rate {tax_rate:.1%}")
    return a


CLASS_LABEL = {"one_time": "one-time", "non_operating": "non-operating", "management_excluded": "excluded by management",
               "discontinued_operations": "discontinued operations"}
DISC_LINE = "xbrl:ProfitLossFromDiscontinuedOperationsAfterTax"
DISC_NOTE = "core excludes profit from discontinued operations"


@dataclass
class Discontinued:
    """Profit from discontinued operations for the 12 months to an end date, as filed."""
    total: float | None  # group figure; None when a quarter is not filed
    owners: float | None = None  # owners' share, only when filed
    missing: list = field(default_factory=list)

    @property
    def owners_removed(self) -> float | None:
        """What comes out of owners' profit: the owners' share, else the full figure."""
        return self.owners if self.owners is not None else self.total

    @property
    def nci(self) -> float | None:
        return self.total - self.owners if self.total is not None and self.owners is not None else None

    def owners_text(self) -> str:
        """For core profit on owners' profit."""
        if self.total is None:
            return (f"profit from discontinued operations not filed for {', '.join(map(str, self.missing))}: "
                    "not removed (not checked)")
        if self.total == 0:
            return f"{DISC_NOTE} (none filed in these 12 months)"
        if self.owners is not None:
            return (f"{DISC_NOTE}: owners' share {signed(self.owners)} removed (non-controlling part "
                    f"{signed(self.nci)}, not in owners' profit)")
        return (f"{DISC_NOTE}: owners' share not filed, so the full figure {signed(self.total)} is removed "
                "(non-controlling part not filed)")

    def group_text(self) -> str:
        """For core profit on reported (group) profit."""
        if self.total is None:
            return self.owners_text()
        if self.total == 0:
            return f"{DISC_NOTE} (none filed in these 12 months)"
        return f"{DISC_NOTE}: {signed(self.total)} removed (as filed, non-controlling part included)"


def discontinued(fin, end: date) -> Discontinued:
    total, missing = fin.ttm(end, DISC_LINE)
    owners = None
    # a profit line only: not comprehensive income, not EPS, not tax
    names = sorted({i for (_, _, i) in fin.by
                    if "discontinued" in i.lower() and "ownersofparent" in i.lower() and i.startswith("xbrl:Profit")
                    and not any(w in i.lower() for w in ("comprehensive", "earningspershare", "earningslosspershare", "tax"))})
    if names and total is not None:
        owners, m2 = fin.ttm(end, names[0])
        owners = None if m2 else owners
    return Discontinued(total, owners, missing)
DOC_LABEL = {"results_notes": "results notes", "press_release": "press release"}
CORE = "core (company-identified items removed)"
CORE_EX_DISC = "core, excluding company-identified items and discontinued operations"


def cls(r: dict) -> str:
    """A v3 row (no class) was stored only when the filing called it one-time or non-recurring."""
    return r.get("one_off_class") or "one_time"


def v3_rows(rows: list[dict]) -> list[dict]:
    return [r for r in rows if cls(r) == "one_time"]


def is_label(r: dict) -> bool:
    return r["booked_in"] == "exceptional_items"


@dataclass
class Core:
    rows: list[dict]  # every verified row in the 12 months
    removed: list[dict] = field(default_factory=list)  # rows removed here (not booked in exceptional items)
    labels: list[dict] = field(default_factory=list)  # rows booked in exceptional items: label only
    exceptional: float | None = None  # filed exceptional items, 12 months (signed)
    discontinued: float = 0.0  # profit from discontinued operations removed (owners' share, else the full figure)
    exact: float | None = None
    low: float | None = None
    high: float | None = None
    why: str | None = None
    notes: list[str] = field(default_factory=list)

    @property
    def done(self) -> bool:
        return self.exact is not None or (self.low is not None and self.high is not None)

    @property
    def lo_hi(self) -> tuple[float, float] | None:
        if self.exact is not None:
            return self.exact, self.exact
        return (self.low, self.high) if self.done else None


def core(profit: float | None, rows: list[dict], end: date, tax_rate: float | None,
         filed_exceptional: float | None, discontinued: float | None = 0.0) -> Core:
    """Core profit for the 12 months to `end` (owners' profit; the rows outside the 12 months are ignored).
    discontinued: owners' profit from discontinued operations to remove (None: not filed, nothing removed)."""
    q = set(window(end))
    mine = sorted((r for r in rows if r["fiscal_year_end"] in q), key=lambda r: (r["fiscal_year_end"], r["entry_ref"] or ""))
    c = Core(mine, [r for r in mine if not is_label(r)], [r for r in mine if is_label(r)], filed_exceptional,
             discontinued or 0.0)
    if profit is None:
        c.why = "owners' profit missing for the 12 months"
        return c
    if filed_exceptional is None:
        c.why = "exceptional items not filed for all 4 quarters"
        return c
    stated = [r for r in c.removed if r["after_tax_value"] is not None]
    unstated = [r for r in c.removed if r["after_tax_value"] is None]
    base = profit - filed_exceptional - c.discontinued - sum(r["after_tax_value"] for r in stated)
    if not unstated:
        c.exact = base
        return c
    if tax_rate is None:
        c.why = "an after-tax amount is not stated and the 12-month effective tax rate is not computed"
        return c
    full = base - sum(r["value"] for r in unstated)
    taxed = base - sum(r["value"] * (1 - tax_rate) for r in unstated)
    c.low, c.high = min(full, taxed), max(full, taxed)
    c.notes.append(f"after-tax amount not stated for {len(unstated)} item(s): range from removing the full pre-tax "
                   f"amount to removing it net of the 12-month effective tax rate {tax_rate:.1%}")
    return c


def operating_removed(rows: list[dict], end: date) -> list[dict]:
    """management_excluded rows in the 12 months booked inside an operating line: taken out of EBIT (pre-tax)."""
    q = set(window(end))
    return [r for r in rows if r["fiscal_year_end"] in q and cls(r) == "management_excluded"
            and r["booked_in"] not in NON_OPERATING_BOOKED_IN]


def direction(reported: float, lo: float, hi: float, unit=None, tol: float = 0.5e7, delta=None) -> str:
    """Reported and core side by side with the sign of the change (default: Rs crore)."""
    unit, delta = unit or cr, delta or signed

    def sign(x):
        return "up" if x - reported > tol else "down" if x - reported < -tol else "unchanged"
    s_lo, s_hi = sign(lo), sign(hi)
    way = s_lo if s_lo == s_hi else f"{s_lo} to {s_hi}"
    one = abs(hi - lo) <= tol
    return (f"reported {unit(reported)} -> core {unit(lo) if one else f'{unit(lo)} to {unit(hi)}'}: {way} "
            f"({delta(lo - reported)}{'' if one else f' to {delta(hi - reported)}'})")


def cr(v: float) -> str:
    return f"Rs {v / 1e7:,.0f} crore"


def signed(v: float) -> str:
    return ("+" if v >= 0 else "-") + cr(abs(v))


def short_quote(q: str | None) -> str:
    q = " ".join((q or "").split())
    return "“" + (q if len(q) <= QUOTE_CHARS else q[:QUOTE_CHARS] + "…") + "”"


def _line(x: str | None) -> str:
    return (x or "?").replace("_", " ")


def describe(rows: list[dict]) -> str:
    """Each item with its class, quarter, amount, line, document and the company's own words."""
    out = []
    for r in rows:
        at = f", after tax {signed(r['after_tax_value'])}" if r["after_tax_value"] is not None else \
            ", after tax not stated"
        xb = f" (filed XBRL: {_line(r.get('xbrl_line'))})" if r.get("xbrl_line") else ""
        lab = " - label only, the filed exceptional items line is used" if is_label(r) else ""
        doc = DOC_LABEL.get(r.get("document"), "results filing")
        out.append(f"{r['entry_ref']} [{CLASS_LABEL[cls(r)]}]: {signed(r['value'])} before tax{at}, booked in "
                   f"{_line(r['booked_in'])}{xb}{lab}, quarter to {r['fiscal_year_end']} ({doc}, page {r['page']}: "
                   f"{short_quote(r['quote'])})")
    return "; ".join(out)


def operating_checks(rows: list[dict]) -> list[str]:
    """Rows inside EBIT that EBIT is not adjusted for (management_excluded rows are taken out of 'EBIT with the
    items removed' instead), and non-operating rows whose XBRL line is an operating one or not known."""
    out = []
    for r in rows:
        if r["booked_in"] not in NON_OPERATING_BOOKED_IN and cls(r) != "management_excluded":
            out.append(f"Check: item '{r['entry_ref']}' ({signed(r['value'])}) is booked in {_line(r['booked_in'])}, an "
                       "operating line; EBIT is not adjusted for it.")
        elif r["booked_in"] == "own_line":
            if r.get("xbrl_line") is None:
                out.append(f"Check: item '{r['entry_ref']}' ({signed(r['value'])}) is on its own line; where the filed "
                           "XBRL puts it is not stated, so EBIT may include it.")
            elif r["xbrl_line"] not in NON_OPERATING_BOOKED_IN:
                out.append(f"Check: item '{r['entry_ref']}' ({signed(r['value'])}) is filed in XBRL in "
                           f"{_line(r['xbrl_line'])}, an operating line, so EBIT includes it.")
    return out


def tax_rate(fin, end: date) -> float | None:
    tax, _ = fin.ttm(end, "tax")
    pbt, _ = fin.ttm(end, "pbt")
    t = tax / pbt if tax is not None and pbt and pbt > 0 else None
    return t if t is not None and 0 <= t <= 1 else None
