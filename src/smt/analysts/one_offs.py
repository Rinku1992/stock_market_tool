"""One-off items from results filing notes (report_facts item one_off_item, owner-entered, verified rows only).

Shared by earnings_power, relative_valuation, capital_returns and earnings_quality. Code only, no LLM.

- A row: quarter end (fiscal_year_end), amount before tax (value: + gain, - loss), after-tax amount only when the
  filing states it (after_tax_value), where it is booked (booked_in), quote and page.
- Profit before one-off items = reported owners' profit - the after-tax one-offs in the 12 months.
- When an after-tax amount is not stated, a range: one case removes the full pre-tax amount (no tax on it), the other
  removes amount x (1 - the 12-month effective tax rate). low and high are the smaller and larger profit.
- EBIT, ROIC, EV and the reverse valuation are not changed by one-offs (owner's rule, 7 Dec 2026).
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


def cr(v: float) -> str:
    return f"Rs {v / 1e7:,.0f} crore"


def signed(v: float) -> str:
    return ("+" if v >= 0 else "-") + cr(abs(v))


def short_quote(q: str | None) -> str:
    q = " ".join((q or "").split())
    return "“" + (q if len(q) <= QUOTE_CHARS else q[:QUOTE_CHARS] + "…") + "”"


def describe(rows: list[dict]) -> str:
    """Each one-off with its quarter, amount, line and the filing's own words."""
    out = []
    for r in rows:
        at = f", after tax {signed(r['after_tax_value'])}" if r["after_tax_value"] is not None else \
            ", after tax not stated"
        out.append(f"{r['entry_ref']}: {signed(r['value'])} before tax{at}, booked in "
                   f"{(r['booked_in'] or '?').replace('_', ' ')}, quarter to {r['fiscal_year_end']} (page {r['page']}: "
                   f"{short_quote(r['quote'])})")
    return "; ".join(out)


def operating_checks(rows: list[dict]) -> list[str]:
    return [f"Check: one-off item '{r['entry_ref']}' ({signed(r['value'])}) is booked in "
            f"{(r['booked_in'] or '?').replace('_', ' ')}, an operating line; EBIT is not adjusted for it."
            for r in rows if r["booked_in"] not in NON_OPERATING_BOOKED_IN]


def tax_rate(fin, end: date) -> float | None:
    tax, _ = fin.ttm(end, "tax")
    pbt, _ = fin.ttm(end, "pbt")
    t = tax / pbt if tax is not None and pbt and pbt > 0 else None
    return t if t is not None and 0 <= t <= 1 else None
