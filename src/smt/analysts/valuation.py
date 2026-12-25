"""Valuation stage A (equity research desk). Code only, facts only: every view is neutral.

Three analysts, from NSE results filings and stored prices, as known at the as_of market close:
    earnings_power      reported vs core profit, owner earnings, free cash flow, cash conversion, accruals
    capital_returns     ROIC and ROE (lenders: ROE, return on assets, credit cost)
    relative_valuation  market value, EV, P/E, earnings yield, EV/EBITDA, EV/Sales, FCF yield,
                        dividend yield, P/B next to ROE

Framework and stages: docs/VALUATION.md. Rules for the data (see DECISIONS.md):
- 12-month (TTM) P&L = 4 consecutive quarters. Cash flow is filed only for the half year (Sep) and
  full year (March), so TTM cash flow to Sep = half year to Sep + year to March - half year to last Sep.
  When cash flow is set against profit, both cover the same 12 months.
- Balance sheets exist only for Sep and March. "Average" = closing and the one a year earlier.
- Lease liabilities are not in quarterly filings. Stage B adds them from verified annual report facts
  (adjustments.py): EV and invested capital "including leases" lead, the stage A figure follows as
  "before leases". Without verified lease facts, figures are before leases and say so. R&D is
  capitalised (rough) in capital_returns when verified consolidated R&D exists.
- Missing is never zero. A filed zero counts as real only where zero is plausible (dividends,
  minority interest, borrowings, capex); never for shares, face value, equity, revenue, total assets.
- Share count = paid-up capital / face value, cleaned against the balance sheet's share capital.
"""

from calendar import monthrange
from dataclasses import dataclass, field
from datetime import date, timedelta

from smt.analysts import adjustments as adj
from smt.analysts import one_offs as oo
from smt.analysts.base import AnalystContext
from smt.data import shares as shares_mod
from smt.data.financials import load_financials
from smt.data.prices import load_bars
from smt.router import LENDER, REAL_ESTATE, StockType, stock_type_for
from smt.schema import AnalystKind, AnalystReport, Evidence, neutral_views

UNIT = "equity_research"
CRORE = 1e7
SHARE_MISMATCH = shares_mod.SHARE_MISMATCH  # kept for callers; the rule lives in smt.data.shares
SHARE_JUMP = shares_mod.SHARE_JUMP
PRICE_STALE_DAYS = 7
CASH_LABEL = "cash, bank balances and current investments"
MUST_BE_POSITIVE = {"revenue", "total_assets", "equity", "equity_owners", "share_capital", "paid_up_capital", "face_value"}


def _cr(v: float | None) -> str:
    return "n/a" if v is None else f"Rs {v / CRORE:,.0f} crore"


def _pc(v: float | None) -> str:
    return "n/a" if v is None else f"{v:.1%}"


def _x(v: float | None) -> str:
    return "n/a" if v is None else f"{v:.1f}x"


def _month_end(y: int, m: int) -> date:
    while m < 1:
        y, m = y - 1, m + 12
    return date(y, m, monthrange(y, m)[1])


def _ratio(a: float | None, b: float | None) -> float | None:
    return None if a is None or not b else a / b


@dataclass
class Fin:
    """The filed numbers for one stock, one basis, as known on as_of."""
    rows: list[dict]
    basis: str
    by: dict = field(default_factory=dict)

    def __post_init__(self):
        for r in self.rows:
            self.by[(r["period_end"], r["period_type"], r["line_item"])] = r["value"]

    def get(self, end: date, pt: str, item: str) -> float | None:
        v = self.by.get((end, pt, item))
        if v is not None and item in MUST_BE_POSITIVE and v <= 0:
            return None  # a zero here is an unfilled tag, not a real value
        return v

    def quarters(self) -> list[date]:
        return sorted({e for (e, pt, item) in self.by if pt == "Q" and item == "revenue"})

    def bs_dates(self) -> list[date]:
        return sorted({e for (e, pt, item) in self.by if pt == "I" and item in ("equity", "total_assets")})

    def ttm(self, end: date, item: str) -> tuple[float | None, list[date]]:
        """Sum of 4 consecutive quarters ending at `end`; also the quarters that are missing."""
        ends = [_month_end(end.year, end.month - 3 * k) for k in range(4)]
        vals = [self.get(e, "Q", item) for e in ends]
        missing = [e for e, v in zip(ends, vals) if v is None]
        return (None if missing else sum(vals)), missing

    def cf_end(self) -> date | None:
        ends = [e for (e, pt, item) in self.by if item == "cfo" and pt in ("H", "A")]
        return max(ends) if ends else None

    def cf_ttm(self, item: str) -> tuple[float | None, str]:
        """12-month cash flow item ending at the latest cash flow date, and how it was built."""
        c = self.cf_end()
        if c is None:
            return None, "no cash flow statement loaded"
        if (c, "A") in {(e, pt) for (e, pt, i) in self.by if i == "cfo"}:
            return self.get(c, "A", item), f"year to {c}"
        mar, prev = date(c.year, 3, 31), date(c.year - 1, c.month, c.day)
        parts = {"half year to " + str(c): self.get(c, "H", item), "year to " + str(mar): self.get(mar, "A", item),
                 "half year to " + str(prev): self.get(prev, "H", item)}
        missing = [k for k, v in parts.items() if v is None]
        if missing:
            return None, "missing " + ", ".join(missing)
        h, a, hp = parts.values()
        return h + a - hp, f"12 months to {c} (half year + last full year - last half year)"

    def opening(self, end: date) -> date | None:
        for d in self.bs_dates():
            if abs((end - d).days - 365) <= 10:
                return d
        return None

    def avg(self, end: date, item: str) -> tuple[float | None, str]:
        close, op = self.get(end, "I", item), self.opening(end)
        open_ = self.get(op, "I", item) if op else None
        if close is None:
            return None, "not filed"
        if open_ is None:
            return close, f"closing {end} only (no balance sheet a year earlier)"
        return (close + open_) / 2, f"average of {op} and {end}"


def load_fin(ctx: AnalystContext) -> Fin | None:
    """Consolidated if the stock files it, else standalone."""
    rows = load_financials(ctx.lake, ctx.instrument_id, ctx.as_of, consolidated=True)
    if any(r["line_item"] == "revenue" for r in rows):
        return Fin(rows, "consolidated")
    rows = load_financials(ctx.lake, ctx.instrument_id, ctx.as_of, consolidated=False)
    return Fin(rows, "standalone") if any(r["line_item"] == "revenue" for r in rows) else None


def share_count(f: Fin) -> tuple[float | None, date | None, list[str]]:
    """Latest usable share count, its filing date, and flags (rules in smt.data.shares, shared with the review)."""
    return shares_mod.share_count(f.by)


def share_counts(f: Fin) -> tuple[list[tuple[date, float]], list[str]]:
    """Every usable (filing date, share count), oldest first, and flags (smt.data.shares)."""
    return shares_mod.share_counts(f.by)


@dataclass
class Base:
    """What all three analysts start from."""
    fin: Fin
    st: StockType
    q: date  # latest quarter
    gaps: list[str]


def _base(ctx: AnalystContext) -> Base | None:
    fin = load_fin(ctx)
    if fin is None or not fin.quarters():
        return None
    return Base(fin, stock_type_for(ctx.lake, ctx.instrument_id, ctx.as_of), fin.quarters()[-1],
                ["direction rule: facts only (valuation stage A); no rule tested yet"])


def _ttm(b: Base, end: date, item: str, label: str, need: list[str]) -> float | None:
    v, missing = b.fin.ttm(end, item)
    if v is None:
        need.append(f"{label}: quarter(s) {', '.join(map(str, missing))} not loaded or not filed")
    return v


def _report(ctx, analyst_id, finding, b: Base | None, gaps, features=None) -> AnalystReport:
    for name, value in (features or {}).items():
        if value is not None:
            ctx.store.put_feature(symbol=ctx.instrument_id, name=name, value=float(value), known_at=ctx.as_of,
                                  origin="code", source=analyst_id)
    ev = []
    if b is not None:
        known = max(r["published_at"] for r in b.fin.rows).date()
        ev = [Evidence(id=f"financials:{ctx.instrument_id}:{b.q}", source_type="filing",
                       ref=f"financials/{ctx.instrument_id}/{b.q}", as_of=min(known, ctx.as_of))]
    return AnalystReport(analyst_id=analyst_id, unit=UNIT, kind=AnalystKind.CODE, symbol=ctx.symbol, as_of=ctx.as_of,
                         finding=finding, views=neutral_views(), evidence=ev, could_not_check=gaps)


def _crs(v: float) -> str:
    """Signed crore amount, e.g. +Rs 1 crore."""
    return ("+" if v >= 0 else "-") + _cr(abs(v))


def fy_finance_costs(fin: Fin, fy: date) -> tuple[float | None, str]:
    """Finance costs for the fiscal year ending fy: the 4 quarters added up, or, when a quarter is not
    loaded, the full-year figure filed with the March results (the same 12 months)."""
    v, missing = fin.ttm(fy, "finance_costs")
    if v is not None:
        return v, "4 quarters added up"
    full = fin.get(fy, "A", "finance_costs")
    if full is not None:
        return full, f"full-year figure filed for {fy} (quarter {', '.join(map(str, missing))} not loaded)"
    return None, f"quarter(s) {', '.join(map(str, missing))} not loaded and no full-year figure"


def _lease_figures(b: Base, facts: dict, dates: list[date]) -> tuple[list[adj.Lease] | None, str | None]:
    """Lease figure for each balance sheet date, after the lease interest check; or the reason there is none."""
    totals = adj.lease_totals(facts)
    if not totals:
        return None, "no lease liabilities from an annual report"
    leases = [adj.lease_on(totals, d) for d in dates]
    for x in leases:
        if x.value is None:
            return None, x.why
    fy = leases[0].fiscal_year_end
    fc, _ = fy_finance_costs(b.fin, fy)
    why = adj.lease_interest_check(facts, fy, fc)
    return (None, why) if why else (leases, None)


LEASE_FORMULA = ("Including leases, lease liabilities (current + non-current) from the annual report are added; EBIT "
                 "and EBITDA are not changed, because lease interest is inside finance costs, which EBIT already adds "
                 "back, and right-of-use depreciation is inside depreciation")


def _no_data(ctx, analyst_id):
    return _report(ctx, analyst_id, "No quarterly results known for this stock as of this date.", None,
                   ["financials: no results known as of this date"])


OI_NOTE = "other income may include interest from joint ventures and project partners (not verified)"


def _ebit(b: Base, end: date, need: list[str], with_other_income: bool = False) -> float | None:
    """Operating EBIT = profit before tax and exceptional items + finance costs - other income.
    with_other_income=True keeps other income in (used to lead for real estate)."""
    p = _ttm(b, end, "pbt_before_exceptional", "profit before exceptional items", need)
    fc = _ttm(b, end, "finance_costs", "finance costs", need)
    if with_other_income:
        return None if None in (p, fc) else p + fc
    oi = _ttm(b, end, "other_income", "other income", need)
    return None if None in (p, fc, oi) else p + fc - oi


# ---------------------------------------------------------------- earnings power

def earnings_power(ctx: AnalystContext) -> AnalystReport:
    b = _base(ctx)
    if b is None:
        return _no_data(ctx, "earnings_power")
    gaps, need, feats = list(b.gaps), [], {}
    parts = [b.st.describe(), f"12 months to {b.q} ({b.fin.basis}):"]
    np_ = _ttm(b, b.q, "net_profit", "reported profit", need)
    own = _ttm(b, b.q, "net_profit_owners", "owners' profit", need)
    ex, _ = b.fin.ttm(b.q, "exceptional_items")
    core = np_ - ex if np_ is not None and ex is not None else None
    parts.append(f"reported profit {_cr(np_)}, owners' share {_cr(own)}.")
    if core is not None:
        feats["val_core_profit_ttm"] = core  # old meaning kept: before exceptional items only
        d = oo.discontinued(b.fin, b.q)
        if d.total is not None:
            core_x = core - d.total
            feats["val_core_profit_ex_disc_ttm"] = core_x
            parts.append(f"Core profit {_cr(core_x)} (computed by us: reported profit minus exceptional items of "
                         f"{_cr(ex)}, before their tax effect, minus profit from discontinued operations; "
                         f"{d.group_text()}).")
        else:
            parts.append(f"Core profit {_cr(core)} (computed by us: reported profit minus exceptional items of "
                         f"{_cr(ex)}, before their tax effect; {d.group_text()}).")
            gaps.append(f"core profit: {d.group_text()}")
    else:
        gaps.append("core profit: exceptional items not filed for all 4 quarters")
    feats.update({"val_profit_ttm": np_, "val_owners_profit_ttm": own})
    one_off_lines(ctx, b, b.q, own, parts, gaps, feats)

    if b.st.label == LENDER:
        parts.append("Owner earnings, free cash flow, cash conversion and accruals are not used for a lender: "
                     "giving out loans is counted as operating cash outflow, so they say nothing about earnings quality.")
        return _report(ctx, "earnings_power", " ".join(parts), b, gaps + need, feats)

    c = b.fin.cf_end()
    cfo, how = b.fin.cf_ttm("cfo")
    if c is None or cfo is None:
        gaps.append(f"cash flow: {how}")
        return _report(ctx, "earnings_power", " ".join(parts), b, gaps + need, feats)
    capex_ppe, _ = b.fin.cf_ttm("capex")
    capex_int, _ = b.fin.cf_ttm("capex_intangibles")
    capex = None if capex_ppe is None else capex_ppe + (capex_int or 0.0)
    if capex_ppe is not None and capex_int is None:
        gaps.append("capex: purchase of intangible assets not filed; capex is property, plant and equipment only")
    np_c = _ttm(b, c, "net_profit", f"profit for the 12 months to {c}", need)
    own_c = _ttm(b, c, "net_profit_owners", f"owners' profit for the 12 months to {c}", need)
    dep_c = _ttm(b, c, "depreciation", f"depreciation for the 12 months to {c}", need)
    line = f"Cash flow, {how}: operating cash {_cr(cfo)}, capex {_cr(capex)}"
    if capex is not None:
        fcf = cfo - capex
        line += f", free cash flow {_cr(fcf)}"
        feats["val_fcf_ttm"] = fcf
        if own_c is not None and dep_c is not None:
            oe = own_c + dep_c - capex
            line += (f". Owner earnings {_cr(oe)} (computed by us: owners' profit + depreciation - capex; capex is TOTAL "
                     "capex, not maintenance only, so this understates owner earnings for a growing company)")
            feats["val_owner_earnings_ttm"] = oe
    else:
        gaps.append("capex: not filed")
    parts.append(line + ".")
    if np_c:
        conv = cfo / np_c
        parts.append(f"Cash conversion {conv:.2f} (operating cash / reported profit, same 12 months).")
        feats["val_cash_conversion"] = conv
    ta, how_ta = b.fin.avg(c, "total_assets")
    if np_c is not None and ta:
        acc = (np_c - cfo) / ta
        parts.append(f"Accruals {acc:+.1%} of total assets (computed by us: (profit - operating cash) / total assets, "
                     f"{how_ta}). Large positive accruals mean profit is running ahead of cash.")
        feats["val_accruals"] = acc
    return _report(ctx, "earnings_power", " ".join(parts), b, gaps + need, feats)


def one_off_lines(ctx, b: "Base", end: date, own: float | None, parts: list, gaps: list, feats: dict) -> None:
    """earnings_power: core profit (company-identified items removed, v4); the v3 features keep their old values."""
    rows, any_rows = oo.load_one_offs(ctx.lake, ctx.instrument_id, ctx.as_of)
    if not any_rows:
        gaps.append(oo.NO_ROWS)
        return
    t = oo.tax_rate(b.fin, end)
    old = oo.adjust(own, oo.v3_rows(rows), end, t)  # v3 rule, features only (not printed)
    if old.exact is not None:
        feats.update({"ep_one_offs_after_tax": old.after_tax, "ep_profit_ex_one_offs": old.exact})
    elif old.done:
        feats.update({"ep_profit_ex_one_offs_low": old.low, "ep_profit_ex_one_offs_high": old.high})
    exc, _ = b.fin.ttm(end, "exceptional_items")
    d = oo.discontinued(b.fin, end)
    c0 = oo.core(own, rows, end, t, exc)  # company-identified items only: the old features, old meaning (Part D)
    if c0.exact is not None:
        feats["ep_core_profit"] = c0.exact
    elif c0.done:
        feats.update({"ep_core_profit_low": c0.low, "ep_core_profit_high": c0.high})
    filed = d.total is not None  # line not filed: no _ex_disc feature (missing is never zero); the old core is printed
    c = oo.core(own, rows, end, t, exc, d.owners_removed) if filed else c0
    lab, sfx = (oo.CORE_EX_DISC, "_ex_disc") if filed else (oo.CORE, "")
    if c.rows:
        parts.append(f"Company-identified items in the 12 months to {end} (verified): {oo.describe(c.rows)}.")
    else:
        parts.append(f"Company-identified items: none verified in the 12 months to {end}.")
    exc_txt = f"filed exceptional items {oo.signed(exc)} before their tax effect" if exc is not None else ""
    if exc_txt and d.total:  # a filed, non-zero figure is removed: say it inside the formula
        exc_txt += f", profit from discontinued operations {oo.signed(c.discontinued)}"
    if c.exact is not None:
        feats["ep_core_profit" + sfx] = c.exact
        parts.append(f"Profit, {lab}: {_cr(c.exact)} (owners' profit {_cr(own)} minus "
                     f"{exc_txt}" + (f" and the after-tax items {oo.signed(sum(r['after_tax_value'] for r in c.removed))}"
                                     if c.removed else "") + ").")
    elif c.done:
        feats.update({f"ep_core_profit{sfx}_low": c.low, f"ep_core_profit{sfx}_high": c.high})
        stated = [r for r in c.removed if r["after_tax_value"] is not None]
        parts.append(f"Profit, {lab}: {_cr(c.low)} to {_cr(c.high)} (owners' profit "
                     f"{_cr(own)} minus {exc_txt}"
                     + (f", minus the stated after-tax items {oo.signed(sum(r['after_tax_value'] for r in stated))}"
                        if stated else "") + f"; {'; '.join(c.notes)}).")
    else:
        parts.append(f"Profit, {lab}: not computed ({c.why}).")
        gaps.append(f"profit, {lab}: not computed ({c.why})")
    if c.lo_hi and own is not None:
        parts.append(f"Direction: {oo.direction(own, *c.lo_hi)}.")
    parts.append(f"Core profit: {d.owners_text()}.")
    if c.labels:
        parts.append("Items booked in exceptional items are labels only: the filed quarterly exceptional items line "
                     "gives the amount and the timing, so they are not removed twice.")
    parts.append("Only verified company-identified items are removed; anything else in the filings is not checked here.")
    parts.extend(oo.operating_checks(c.rows))
    mine = [r["value"] for r in c.labels]
    if mine and exc is not None and abs(sum(mine) - exc) > 1e7:  # more than Rs 1 crore apart
        parts.append(f"Check: items labelled as exceptional ({oo.signed(sum(mine))}) differ from the exceptional items "
                     f"filed for the 12 months to {end} ({oo.signed(exc)}); a label may cover quarters outside these "
                     "12 months (the filed figure is the one used).")


def one_off_profit(ctx, b: "Base", end: date, own: float | None):
    """v3 rule (old features): (exact, low, high) profit before one-off items; all None when there is none."""
    rows, _ = oo.load_one_offs(ctx.lake, ctx.instrument_id, ctx.as_of)
    a = oo.adjust(own, oo.v3_rows(rows), end, oo.tax_rate(b.fin, end))
    if not a.rows or not a.done:
        return None, None, None
    return a.exact, a.low, a.high


def core_profit(ctx, b: "Base", end: date, own: float | None, ex_disc: bool = False) -> "oo.Core | None":
    """v4 core profit for the 12 months to end, or None when the stock has no one_off_item rows at all.
    ex_disc=False: company-identified items only (the old features); True: also without profit from discontinued
    operations (owners' share, else the full figure; the _ex_disc features and the printed text)."""
    rows, any_rows = oo.load_one_offs(ctx.lake, ctx.instrument_id, ctx.as_of)
    if not any_rows:
        return None
    exc, _ = b.fin.ttm(end, "exceptional_items")
    disc = oo.discontinued(b.fin, end).owners_removed if ex_disc else 0.0
    if disc is None:  # the discontinued line is not filed for all 4 quarters: not computed, never counted as zero
        return None
    return oo.core(own, rows, end, oo.tax_rate(b.fin, end), exc, disc)


def ex_items_lines(ctx, b: "Base", parts: list, feats: dict) -> None:
    """capital_returns: EBIT and lead ROIC with the management_excluded items inside operating lines removed."""
    rows, any_rows = oo.load_one_offs(ctx.lake, ctx.instrument_id, ctx.as_of)
    if not any_rows:
        return
    lead, _ = lead_capital(ctx, b)
    if lead is None:
        return
    items = oo.operating_removed(rows, lead.end)
    if not items:
        return
    total = sum(r["value"] for r in items)
    ebit_ex = lead.ebit - total
    roic_ex = lead.roic * ebit_ex / lead.ebit if lead.ebit else None
    feats["val_ebit_ex_items"] = ebit_ex
    if roic_ex is not None:
        feats["val_roic_ex_items"] = roic_ex
    parts.append(f"With items excluded by management removed ({', '.join(r['entry_ref'] for r in items)}, "
                 f"{oo.signed(total)} before tax, inside operating profit): EBIT {_cr(ebit_ex)} (reported basis "
                 f"{_cr(lead.ebit)}), lead ROIC {_pc(roic_ex)} ({lead.view}; reported basis {_pc(lead.roic)}). "
                 f"Direction: {oo.direction(lead.ebit, ebit_ex, ebit_ex)} on EBIT.")


# ---------------------------------------------------------------- capital returns

def _cash(fin: Fin, d: date) -> tuple[float | None, list[str]]:
    """Cash, bank balances and current investments on a balance-sheet date. Cash itself must be filed."""
    cash = fin.get(d, "I", "cash")
    if cash is None:
        return None, ["cash"]
    other = [fin.get(d, "I", k) for k in ("other_bank_balances", "current_investments")]
    missing = [n for n, v in zip(("other bank balances", "current investments"), other) if v is None]
    return cash + sum(v for v in other if v is not None), missing


def _invested(fin: Fin, d: date) -> tuple[float | None, list[str]]:
    """Total equity + borrowings - cash, bank balances and current investments. Also the parts not filed."""
    eq = fin.get(d, "I", "equity")
    debt = [fin.get(d, "I", k) for k in ("borrowings_noncurrent", "borrowings_current")]
    cash, cash_missing = _cash(fin, d)
    missing = [f"{n} on {d}" for n, bad in (("total equity", eq is None), ("borrowings", None in debt), ("cash", cash is None)) if bad]
    if missing:
        return None, missing
    return eq + sum(debt) - cash, [f"{m} on {d} (left out of cash)" for m in cash_missing]


def capital_returns(ctx: AnalystContext) -> AnalystReport:
    b = _base(ctx)
    if b is None:
        return _no_data(ctx, "capital_returns")
    gaps, need, feats = list(b.gaps), [], {}
    bs = b.fin.bs_dates()
    if not bs:
        return _report(ctx, "capital_returns", b.st.describe() + " No balance sheet loaded.", b, gaps + ["balance sheet: not loaded"])
    end = bs[-1]
    parts = [b.st.describe(), f"12 months to {end} ({b.fin.basis}):"]
    own = _ttm(b, end, "net_profit_owners", "owners' profit", need)
    eq_o, how_eq = b.fin.avg(end, "equity_owners")
    roe = _ratio(own, eq_o) if eq_o and eq_o > 0 else None
    parts.append(f"ROE {_pc(roe)} (owners' profit {_cr(own)} / owners' equity, {how_eq}).")
    feats["val_roe"] = roe
    if eq_o and eq_o > 0:
        ex_, lo_, hi_ = one_off_profit(ctx, b, end, own)  # v3 features, not printed
        if ex_ is not None:
            feats["val_roe_ex_one_offs"] = ex_ / eq_o
        elif lo_ is not None:
            feats.update({"val_roe_ex_one_offs_low": lo_ / eq_o, "val_roe_ex_one_offs_high": hi_ / eq_o})
        c0 = core_profit(ctx, b, end, own)  # old features: company-identified items only
        if c0 is not None and c0.exact is not None:
            feats["val_roe_core"] = c0.exact / eq_o
        elif c0 is not None and c0.done:
            feats.update({"val_roe_core_low": c0.low / eq_o, "val_roe_core_high": c0.high / eq_o})
        c = core_profit(ctx, b, end, own, ex_disc=True)  # printed; None when the discontinued line is not filed
        lab, sfx = (oo.CORE_EX_DISC, "_ex_disc") if c is not None else (oo.CORE, "")
        c = c if c is not None else c0
        if c is not None and c.exact is not None:
            feats["val_roe_core" + sfx] = c.exact / eq_o
            parts.append(f"ROE, {lab}: {_pc(c.exact / eq_o)} (core profit {_cr(c.exact)}).")
        elif c is not None and c.done:
            feats.update({f"val_roe_core{sfx}_low": c.low / eq_o, f"val_roe_core{sfx}_high": c.high / eq_o})
            parts.append(f"ROE, {lab}: {_pc(c.low / eq_o)} to {_pc(c.high / eq_o)} (core profit "
                         f"{_cr(c.low)} to {_cr(c.high)}).")

    if b.st.label == LENDER:
        ta, how_ta = b.fin.avg(end, "total_assets")
        roa = _ratio(own, ta)
        parts.append(f"Return on assets {_pc(roa)} (owners' profit / total assets, {how_ta}).")
        cc = _ttm(b, end, "credit_cost", "credit cost", need)
        loans, how_l = b.fin.avg(end, "loans")
        if cc is not None:
            parts.append(f"Credit cost {_cr(cc)} over 12 months" + (f", {cc / loans:.2%} of loans ({how_l})" if loans else "") + ".")
        parts.append("ROIC is not used for a lender: borrowed money is its raw material, not financing, so "
                     "invested capital has no clean meaning.")
        feats.update({"val_roa": roa, "val_credit_cost_ttm": cc})
        return _report(ctx, "capital_returns", " ".join(parts), b, gaps + need, feats)

    re = b.st.label == REAL_ESTATE
    ebit = _ebit(b, end, need, with_other_income=re)
    ebit_ex = _ebit(b, end, [], with_other_income=False) if re else None
    tax, pbt = _ttm(b, end, "tax", "tax", need), _ttm(b, end, "pbt", "profit before tax", need)
    t = tax / pbt if tax is not None and pbt and pbt > 0 else None
    if t is not None and not 0 <= t <= 1:
        gaps.append(f"tax rate: {t:.0%} is outside 0-100%, so ROIC is not computed")
        t = None
    ic_c, miss_c = _invested(b.fin, end)
    op = b.fin.opening(end)
    ic_o, miss_o = _invested(b.fin, op) if op else (None, [])
    ic = (ic_c + ic_o) / 2 if ic_c is not None and ic_o is not None else ic_c
    how_ic = f"average of {op} and {end}" if ic_o is not None and ic_c is not None else f"closing {end} only"
    for m in sorted(set(miss_c + miss_o)):
        gaps.append(f"invested capital: {m} not filed")
    ebit_def = ("EBIT = profit before tax and exceptional items + finance costs (other income kept in, for real estate)"
                if re else "EBIT = profit before tax and exceptional items + finance costs - other income")
    formula_core = ("ROIC = EBIT x (1 - effective tax rate) / (total equity + borrowings - cash, bank balances and current "
                    f"investments), with {ebit_def}")
    formula = formula_core + ". Lease liabilities are not in quarterly filings, so they are left out of invested capital"
    if ebit is not None and t is not None and ic and ic > 0:
        roic = ebit * (1 - t) / ic
        label = "EBIT including other income" if re else "EBIT"
        line = f"ROIC {_pc(roic)}: {label} {_cr(ebit)}, tax rate {t:.0%}, invested capital {_cr(ic)} ({how_ic})."
        if re:
            line += (f" Excluding other income: EBIT {_cr(ebit_ex)}"
                     + (f", ROIC {_pc(ebit_ex * (1 - t) / ic)}" if ebit_ex is not None else "") + f"; {OI_NOTE}.")
            feats["val_ebit_ex_oi_ttm"] = ebit_ex
        feats.update({"val_roic": roic, "val_ebit_ttm": ebit})
        facts = adj.facts_asof(ctx.lake, ctx.instrument_id, ctx.as_of)
        ic_l = None
        dates = [end] + ([op] if ic_o is not None else [])
        leases, why = _lease_figures(b, facts, dates)
        if leases:
            ic_l = sum(icx + x.value for icx, x in zip([ic_c, ic_o], leases)) / len(leases)
        ic_lead = None
        if ic_l and ic_l > 0:
            roic_l = ebit * (1 - t) / ic_l
            ic_lead = ic_l
            lease_line = (f"ROIC including leases {_pc(roic_l)}: {label} {_cr(ebit)}, tax rate {t:.0%}, invested capital "
                          f"including leases {_cr(ic_l)} ({how_ic}; {adj.lease_text(*leases)}).")
            gold, fact_line = _gold(facts, dates, "ROIC", gaps)
            if gold:
                ic_g = sum(icx + x.value + g for icx, x, g in zip([ic_c, ic_o], leases, gold)) / len(leases)
                if ic_g > 0:
                    roic_g = ebit * (1 - t) / ic_g
                    ic_lead = ic_g
                    parts.append(f"ROIC including leases and gold on loan {_pc(roic_g)}: {label} {_cr(ebit)}, tax rate "
                                 f"{t:.0%}, invested capital including leases and gold on loan {_cr(ic_g)} ({how_ic}; "
                                 f"{adj.gold_text(adj.gold_series(facts), dates)}); {adj.GOLD_NOTE}.")
                    feats.update({"val_gold_on_loan": gold[0], "val_roic_incl_leases_gold": roic_g})
                    lease_line = "Including leases: " + lease_line
                else:
                    gaps.append(f"gold on loan: invested capital including leases and gold on loan is {_cr(ic_g)}, not positive")
            parts.append(lease_line)
            parts.append(f"Before leases: {line} {formula_core}. {LEASE_FORMULA}.")
            if fact_line:
                parts.append(fact_line)
            feats.update({"val_lease_liabilities": leases[0].value, "val_roic_incl_leases": roic_l})
        else:
            if leases:
                why = f"invested capital including leases is {_cr(ic_l)}, not positive"
            gaps.append(f"leases: {why}; ROIC is before leases")
            if adj.has_gold_rows(facts):
                gaps.append("gold on loan: lease figures are not available, so it is not added")
            parts.append(f"{line} {formula}.")
        rev_end, _ = b.fin.ttm(end, "revenue")
        parts += _rd_lines(b, facts, end, ebit, t, ic_lead, gaps, feats, rev_end)
        ex_items_lines(ctx, b, parts, feats)
    elif ic is not None and ic <= 0:
        parts.append(f"ROIC not meaningful: invested capital is {_cr(ic)} (cash exceeds equity plus debt). {formula}.")
    else:
        parts.append(f"ROIC not computed (see notes). {formula}.")
    return _report(ctx, "capital_returns", " ".join(parts), b, gaps + need, feats)


def _gold(facts: dict, dates: list[date], what: str, gaps: list) -> tuple[list[float] | None, str | None]:
    """Gold on loan for every date (exact date rule), or None with a fact line and a reason.
    No gold_on_loan rows at all: (None, None) and nothing is said."""
    if not adj.has_gold_rows(facts):
        return None, None
    series = adj.gold_series(facts)
    if not series:
        gaps.append("gold on loan: no verified figure")
        return None, None
    gold, missing = adj.gold_on(series, dates)
    if gold:
        return gold, None
    latest = max(series)
    gaps.append(f"gold on loan: no verified figure for {missing} (exact date rule: no carry forward); {what} is not "
                "adjusted for it")
    return None, (f"Gold on loan Rs {series[latest] / 1e7:,.0f} crore as of {latest}; not in EV or ROIC: no figure for "
                  f"{missing}.")


WIDE_NOTE = "includes innovation spend, which is not R&D by the accounting definition"


def _rd_lines(b: Base, facts: dict, end: date, ebit: float, t: float, ic_l: float | None, gaps: list, feats: dict,
              revenue: float | None = None) -> list[str]:
    """Rough ROIC with R&D capitalised: narrow (R&D) leads, wide (R&D and innovation) next to it.
    ic_l is the lead invested capital (including leases, and gold on loan when present). Under 1% of the
    12-month revenue to the ROIC date, R&D gets one short "not material" sentence."""
    has_rows = any(i in (adj.RD_NARROW, adj.RD_WIDE) for (i, _) in facts)
    if b.fin.basis != "consolidated":
        if has_rows:
            gaps.append("R&D: valuation basis is standalone; R&D is capitalised only on a consolidated basis")
        return []
    if not adj.rd_series(facts, adj.RD_NARROW) and not adj.rd_series(facts, adj.RD_WIDE):
        gaps.append("R&D: no verified consolidated R&D figures in the annual report facts; not capitalised")
        return []
    out = []
    for item, key, name, what in ((adj.RD_NARROW, "val_roic_rd_rough", "narrow: R&D only", "R&D"),
                                  (adj.RD_WIDE, "val_roic_rd_wide_rough", f"wide: R&D and innovation; {WIDE_NOTE}",
                                   "R&D and innovation spend")):
        rd, why = adj.rd_inputs(facts, item, end)
        if rd is None:
            gaps.append(f"R&D ({name.split(':')[0]}): {why}; not capitalised")
            continue
        if ic_l is None:
            gaps.append(f"R&D ({name.split(':')[0]}): invested capital including leases is not available; not capitalised")
            continue
        got = adj.roic_rd(ebit, t, ic_l, rd)
        if got is None:
            gaps.append(f"R&D ({name.split(':')[0]}): adjusted invested capital is not positive; not computed")
            continue
        roic, nopat, ic = got
        share = rd.r[0] / revenue if revenue and revenue > 0 else None
        if share is not None and share < adj.RD_MATERIAL:
            out.append(f"{what} is {share:.1%} of revenue: not material for this company (rough ROIC with it "
                       f"capitalised: {_pc(roic)}).")
        else:
            s = (f"Rough ROIC with R&D capitalised {_pc(roic)} ({name}): research asset {_cr(rd.asset)} "
                 f"(R0 + 2/3 x R1 + 1/3 x R2, 3-year life, R0 = {rd.fy0}), amortisation {_cr(rd.amortisation)}, "
                 f"EBIT change {_crs(rd.ebit_change)}, adjusted NOPAT {_cr(nopat)}, adjusted invested capital {_cr(ic)}; "
                 f"rough: {adj.rd_caveat(rd)}.")
            if share is None:
                gaps.append(f"R&D ({name.split(':')[0]}): 12-month revenue to {end} not available, so its share of revenue "
                            "is not shown")
            else:
                s += f" {what} is {share:.1%} of revenue (latest fiscal year against 12 months to {end})."
            out.append(s)
        feats[key] = roic
        if item == adj.RD_NARROW:
            feats["val_rd_asset_rough"] = rd.asset
    return out


# ---------------------------------------------------------------- shared with reverse_valuation

@dataclass
class MarketValue:
    value: float | None
    text: str = ""
    gaps: list[str] = field(default_factory=list)  # price staleness and share count flags
    flags: list[str] = field(default_factory=list)
    why: str | None = None


def market_value(ctx: AnalystContext, b: Base) -> MarketValue:
    """Share count from the filings x latest stored close."""
    shares, sh_date, flags = share_count(b.fin)
    bars = load_bars(ctx.lake, ctx.instrument_id, ctx.as_of)
    if shares is None or not bars:
        return MarketValue(None, flags=flags,
                           why="market value: " + ("no usable share count" if shares is None else "no price loaded"))
    px = bars[-1]
    gaps = []
    if (ctx.as_of - px.d).days > PRICE_STALE_DAYS:
        gaps.append(f"price: latest stored close is {px.d}, more than {PRICE_STALE_DAYS} days old")
    gaps += [f"share count: {fl}" for fl in flags]
    mcap = shares * px.close
    text = (f"Market value {_cr(mcap)} ({shares / CRORE:,.2f} crore shares from the filing for {sh_date} "
            f"x close Rs {px.close:,.2f} on {px.d})")
    return MarketValue(mcap, text, gaps, flags)


VIEW_BEFORE, VIEW_LEASES, VIEW_GOLD = "before leases", "including leases", "including leases and gold on loan"


@dataclass
class LeadCapital:
    """The ROIC view that leads in capital_returns, with the debt on the same dates and rules."""
    view: str
    roic: float
    ebit: float
    tax_rate: float
    end: date
    dates: list[date]  # [closing] or [closing, a year earlier]
    debt: list[float]  # per date: borrowings (+ lease liabilities) (+ gold on loan), as the view
    debt_text: str
    views: dict[str, float] = field(default_factory=dict)  # ROIC of every view the stock has, lead first


def lead_capital(ctx: AnalystContext, b: Base) -> tuple[LeadCapital | None, str | None]:
    """Same steps as capital_returns (tested to give the same lead ROIC); or None and the reason."""
    bs = b.fin.bs_dates()
    if not bs:
        return None, "balance sheet not loaded"
    end = bs[-1]
    ebit = _ebit(b, end, [], with_other_income=b.st.label == REAL_ESTATE)
    tax, pbt = b.fin.ttm(end, "tax")[0], b.fin.ttm(end, "pbt")[0]
    t = tax / pbt if tax is not None and pbt and pbt > 0 else None
    if t is not None and not 0 <= t <= 1:
        t = None
    ic_c, _ = _invested(b.fin, end)
    op = b.fin.opening(end)
    ic_o, _ = _invested(b.fin, op) if op else (None, [])
    if ebit is None or t is None or ic_c is None:
        return None, "ROIC not computed (EBIT, tax rate or invested capital missing)"
    dates, ics = ([end, op], [ic_c, ic_o]) if ic_o is not None else ([end], [ic_c])
    borrow = [sum(b.fin.get(d, "I", k) for k in ("borrowings_noncurrent", "borrowings_current")) for d in dates]
    avg = lambda xs: sum(xs) / len(xs)
    view, ic, debt = VIEW_BEFORE, avg(ics), borrow
    nopat = ebit * (1 - t)
    views = {VIEW_BEFORE: nopat / ic} if ic > 0 else {}
    text = "borrowings " + " and ".join(f"{_cr(x)} on {d}" for x, d in zip(borrow, dates))
    facts = adj.facts_asof(ctx.lake, ctx.instrument_id, ctx.as_of)
    leases, _ = _lease_figures(b, facts, dates)
    if leases:
        ic_l = avg([i + x.value for i, x in zip(ics, leases)])
        if ic_l > 0:
            view, ic = VIEW_LEASES, ic_l
            views[VIEW_LEASES] = nopat / ic_l
            debt = [d + x.value for d, x in zip(borrow, leases)]
            text += "; " + adj.lease_text(*leases)
            gold = adj.gold_on(adj.gold_series(facts), dates)[0] if adj.has_gold_rows(facts) else None
            if gold:
                ic_g = avg([i + x.value + g for i, x, g in zip(ics, leases, gold)])
                if ic_g > 0:
                    view, ic = VIEW_GOLD, ic_g
                    views[VIEW_GOLD] = nopat / ic_g
                    debt = [d + g for d, g in zip(debt, gold)]
                    text += "; " + adj.gold_text(adj.gold_series(facts), dates)
    if ic <= 0:
        return None, f"invested capital is {_cr(ic)}, not positive"
    views = {k: views[k] for k in (view, VIEW_GOLD, VIEW_LEASES, VIEW_BEFORE) if k in views}
    return LeadCapital(view, nopat / ic, ebit, t, end, dates, debt, text, views), None


def roe_inputs(b: Base) -> tuple[float | None, date | None]:
    """ROE as capital_returns computes it: owners' profit for 12 months to the latest balance sheet / average
    owners' equity."""
    bs = b.fin.bs_dates()
    if not bs:
        return None, None
    end = bs[-1]
    own, _ = b.fin.ttm(end, "net_profit_owners")
    eq, _ = b.fin.avg(end, "equity_owners")
    return (_ratio(own, eq) if eq and eq > 0 else None), end


# ---------------------------------------------------------------- relative valuation

def relative_valuation(ctx: AnalystContext) -> AnalystReport:
    b = _base(ctx)
    if b is None:
        return _no_data(ctx, "relative_valuation")
    gaps, need, feats = list(b.gaps), [], {}
    mv = market_value(ctx, b)
    if mv.value is None:
        gaps.append(mv.why)
        return _report(ctx, "relative_valuation", b.st.describe() + " Market value not computed.", b, gaps + mv.flags)
    mcap = mv.value
    gaps += mv.gaps
    parts = [b.st.describe(), f"{mv.text}. Basis: {b.fin.basis}."]
    feats["val_market_cap"] = mcap

    own = _ttm(b, b.q, "net_profit_owners", "owners' profit", need)
    np_, _ = b.fin.ttm(b.q, "net_profit")
    ex, _ = b.fin.ttm(b.q, "exceptional_items")
    core_own = own - ex if own is not None and ex is not None else None  # exceptional items before tax effect
    disc = oo.discontinued(b.fin, b.q)
    # core on owners' profit also without discontinued operations (owners' share, else the full figure); new features,
    # val_pe_core keeps its old meaning (before exceptional items only)
    core_x = core_own - disc.owners_removed if core_own is not None and disc.total is not None else None
    bs = b.fin.bs_dates()
    end = bs[-1] if bs else None
    eq_o = b.fin.get(end, "I", "equity_owners") if end else None
    pb = mcap / eq_o if eq_o else None
    own_b = _ttm(b, end, "net_profit_owners", "owners' profit to the balance-sheet date", []) if end else None
    eq_avg, _ = b.fin.avg(end, "equity_owners") if end else (None, "")
    roe = _ratio(own_b, eq_avg) if eq_avg and eq_avg > 0 else None
    pb_line = (f"P/B {_x(pb)} (owners' equity {_cr(eq_o)} on {end}) next to ROE {_pc(roe)}." if pb is not None
               else "P/B not computed: owners' equity not filed.")
    feats["val_pb"] = pb

    def pe_line() -> str:
        if own is None:
            return "P/E not computed: owners' profit missing for the last 4 quarters."
        if own <= 0:
            return f"No P/E: owners' profit over the 12 months to {b.q} is a loss ({_cr(own)})."
        pe = mcap / own
        feats.update({"val_pe": pe, "val_earnings_yield": own / mcap})
        s = f"P/E {_x(pe)} on reported owners' profit {_cr(own)} (12 months to {b.q}), earnings yield {_pc(own / mcap)}"
        if core_own is not None and core_own > 0:
            feats["val_pe_core"] = mcap / core_own  # old meaning: before exceptional items only (not printed)
        if core_x is not None:
            feats["val_core_owners_profit_ex_disc_ttm"] = core_x
            if core_x > 0:
                feats.update({"val_pe_core_ex_disc": mcap / core_x, "val_earnings_yield_core_ex_disc": core_x / mcap})
                s += (f"; core P/E {_x(mcap / core_x)}, earnings yield {_pc(core_x / mcap)} on core owners' profit "
                      f"{_cr(core_x)} (before exceptional items; {disc.owners_text()})")
            else:
                s += (f"; core P/E not meaningful (core loss: core owners' profit {_cr(core_x)}, before exceptional "
                      f"items; {disc.owners_text()})")
        elif core_own is not None:
            s += (f"; core P/E {_x(mcap / core_own)} (before exceptional items; {disc.owners_text()})" if core_own > 0
                  else f"; core P/E not meaningful (core loss: {_cr(core_own)}, before exceptional items)")
        ex_, lo_, hi_ = one_off_profit(ctx, b, b.q, own)  # v3 features, not printed
        if ex_ is not None and ex_ > 0:
            feats.update({"val_pe_ex_one_offs": mcap / ex_, "val_earnings_yield_ex_one_offs": ex_ / mcap})
        elif lo_ is not None and lo_ > 0:
            feats.update({"val_pe_ex_one_offs_low": mcap / hi_, "val_pe_ex_one_offs_high": mcap / lo_,
                          "val_earnings_yield_ex_one_offs_low": lo_ / mcap, "val_earnings_yield_ex_one_offs_high": hi_ / mcap})
        c0 = core_profit(ctx, b, b.q, own)  # old features: company-identified items only
        if c0 is not None and c0.lo_hi and c0.lo_hi[0] > 0:
            lo0, hi0 = c0.lo_hi  # the higher profit gives the lower P/E
            feats.update({"val_pe_core_low": mcap / hi0, "val_pe_core_high": mcap / lo0,
                          "val_earnings_yield_core_low": lo0 / mcap, "val_earnings_yield_core_high": hi0 / mcap})
        c = core_profit(ctx, b, b.q, own, ex_disc=True)  # printed; None when the discontinued line is not filed
        lab = oo.CORE_EX_DISC if c is not None else oo.CORE
        if c is None:
            c = c0  # the old core, printed under its own label; no _ex_disc feature
        if c is not None and c.lo_hi:
            lo, hi = c.lo_hi
            if lo > 0:
                if lab == oo.CORE_EX_DISC:
                    feats.update({"val_pe_core_ex_disc_low": mcap / hi, "val_pe_core_ex_disc_high": mcap / lo,
                                  "val_earnings_yield_core_ex_disc_low": lo / mcap,
                                  "val_earnings_yield_core_ex_disc_high": hi / mcap})
                one = abs(hi - lo) < 0.5e7
                rng = lambda f, a, z: f(a) if f(a) == f(z) else f"{f(a)} to {f(z)}"  # noqa: E731  (as printed)
                s += (f"; P/E, {lab}, " + rng(_x, mcap / hi, mcap / lo)
                      + ", earnings yield " + rng(_pc, lo / mcap, hi / mcap)
                      + f" (core profit {_cr(lo) if one else f'{_cr(lo)} to {_cr(hi)}'}; direction: "
                      + oo.direction(mcap / own, mcap / hi, mcap / lo, unit=_x, tol=0.05, delta=lambda d: f"{d:+.1f}x")
                      + " on P/E)")
            else:
                s += f"; P/E, {lab}: not meaningful (core loss: {_cr(lo)})"
        return s + "."

    if b.st.label == REAL_ESTATE:
        parts.append(pb_line + " P/B leads for real estate.")
        parts.append(pe_line() + " Warning: real estate profit is lumpy (revenue is booked when projects are handed "
                                 "over), so P/E swings with the delivery schedule.")
    elif b.st.label == LENDER:
        parts.append(pb_line + " P/B leads for a lender.")
        parts.append(pe_line())
    else:
        parts.append(pe_line())
        parts.append(pb_line)

    c = b.fin.cf_end()
    divs, how_d = b.fin.cf_ttm("dividends_paid")
    if divs is not None:
        parts.append(f"Dividend yield {_pc(divs / mcap)} (dividends paid {_cr(divs)}, {how_d}"
                     + ("; filed as 0" if divs == 0 else "") + ").")
        feats["val_dividend_yield"] = divs / mcap
    else:
        gaps.append(f"dividend yield: {how_d}")

    if b.st.label == LENDER:
        parts.append("EV, EV/EBITDA, EV/Sales and FCF yield are not used for a lender: its debt is raw material, not "
                     "financing, and lending shows up as operating cash outflow.")
        return _report(ctx, "relative_valuation", " ".join(parts), b, gaps + need, feats)

    if end is not None:
        debt = [b.fin.get(end, "I", k) for k in ("borrowings_noncurrent", "borrowings_current")]
        mi = b.fin.get(end, "I", "minority_interest")
        cash, cash_missing = _cash(b.fin, end)
        if None in debt or cash is None:
            gaps.append("EV: borrowings or cash not filed on " + str(end))
        else:
            ev = mcap + sum(debt) + (mi or 0.0) - cash
            if mi is None:
                gaps.append("EV: minority interest not filed; left out")
            for m in cash_missing:
                gaps.append(f"EV: {m} not filed; left out of cash")
            rev = _ttm(b, b.q, "revenue", "revenue", need)
            re = b.st.label == REAL_ESTATE
            dep = _ttm(b, b.q, "depreciation", "depreciation", need)

            lead_ebitda = {}

            def ev_ebitda(with_oi: bool, label: str, lead: bool) -> str:
                ebit = _ebit(b, b.q, need if lead else [], with_other_income=with_oi)
                ebitda = ebit + dep if ebit is not None and dep is not None else None
                if lead:
                    lead_ebitda["v"] = ebitda
                if ebitda is None:
                    return ""
                if ebitda <= 0:
                    return f", EV/EBITDA {label}not meaningful (EBITDA is {_cr(ebitda)})"
                if lead:
                    feats["val_ev_ebitda"] = ev / ebitda
                return f", EV/EBITDA {label}{_x(ev / ebitda)} (EBITDA {_cr(ebitda)})"

            s = (f"Enterprise value {_cr(ev)} (market value + borrowings {_cr(sum(debt))} + minority interest {_cr(mi)} "
                 f"- {CASH_LABEL} {_cr(cash)} on {end}; lease liabilities are not in quarterly filings and are left out)")
            if re:
                s += ev_ebitda(True, "including other income ", lead=True)
                s += ev_ebitda(False, "excluding other income ", lead=False)
                s += f"; {OI_NOTE}"
            else:
                s += ev_ebitda(False, "", lead=True).replace("(EBITDA", "(operating EBITDA")
            if rev:
                s += f", EV/Sales {_x(ev / rev)}"
                feats["val_ev_sales"] = ev / rev
            feats.update({"val_ev": ev, "val_borrowings": sum(debt), "val_cash": cash, "val_revenue_ttm": rev})
            facts = adj.facts_asof(ctx.lake, ctx.instrument_id, ctx.as_of)
            leases, why = _lease_figures(b, facts, [end])
            if leases:
                ev_l = ev + leases[0].value
                ebitda = lead_ebitda.get("v")
                lead = f"Enterprise value including leases {_cr(ev_l)} (enterprise value + {adj.lease_text(*leases)})"
                if ebitda is not None and ebitda > 0:
                    lead += f", EV/EBITDA including leases {_x(ev_l / ebitda)} (same EBITDA {_cr(ebitda)})"
                    feats["val_ev_ebitda_incl_leases"] = ev_l / ebitda
                elif ebitda is not None:
                    lead += f", EV/EBITDA including leases not meaningful (EBITDA is {_cr(ebitda)})"
                if rev:
                    lead += f", EV/Sales including leases {_x(ev_l / rev)}"
                    feats["val_ev_sales_incl_leases"] = ev_l / rev
                before = s.replace("; lease liabilities are not in quarterly filings and are left out", "")
                gold, fact_line = _gold(facts, [end], "EV", gaps)
                if gold:
                    ev_g = ev_l + gold[0]
                    g = (f"Enterprise value including leases and gold on loan {_cr(ev_g)} (enterprise value including "
                         f"leases + {adj.gold_text(adj.gold_series(facts), [end])})")
                    if ebitda is not None and ebitda > 0:
                        g += f", EV/EBITDA including leases and gold on loan {_x(ev_g / ebitda)} (same EBITDA)"
                        feats["val_ev_ebitda_incl_leases_gold"] = ev_g / ebitda
                    if rev:
                        g += f", EV/Sales including leases and gold on loan {_x(ev_g / rev)}"
                        feats["val_ev_sales_incl_leases_gold"] = ev_g / rev
                    parts.append(f"{g}; {adj.GOLD_NOTE}.")
                    lead = "Including leases: " + lead
                    feats.update({"val_ev_incl_leases_gold": ev_g, "val_gold_on_loan": gold[0]})
                parts.append(f"{lead}. Before leases: {before}. {LEASE_FORMULA}.")
                if fact_line:
                    parts.append(fact_line)
                feats.update({"val_ev_incl_leases": ev_l, "val_lease_liabilities": leases[0].value})
            else:
                gaps.append(f"leases: {why}; EV is before leases")
                if adj.has_gold_rows(facts):
                    gaps.append("gold on loan: lease figures are not available, so it is not added")
                parts.append(s + ".")
    cfo, how_c = b.fin.cf_ttm("cfo")
    capex, _ = b.fin.cf_ttm("capex")
    capex_int, _ = b.fin.cf_ttm("capex_intangibles")
    if cfo is not None and capex is not None:
        fcf = cfo - capex - (capex_int or 0.0)
        parts.append(f"FCF yield {_pc(fcf / mcap)} (free cash flow {_cr(fcf)}, {how_c}).")
        feats["val_fcf_yield"] = fcf / mcap
    else:
        gaps.append(f"FCF yield: {how_c if cfo is None else 'capex not filed'}")
    return _report(ctx, "relative_valuation", " ".join(parts), b, gaps + need, feats)
