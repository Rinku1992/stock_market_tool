"""capital_allocation (equity research desk): where the cash went. Code only, facts and Check lines, views neutral.

Inputs: the cash flow statements filed with the quarterly results (NSE XBRL, financials dataset; consolidated when
filed), the filed share counts and the balance sheets. Rules (DECISIONS.md, 9 Dec 2026):
- Windows: the latest 12 months, built as earnings_power builds them (cash flow is filed for the half year and the
  full year: half year + last full year - last half year), and the last full year. When the latest cash flow is a
  full year, the two are the same and are printed once.
- Statement check: operating + investing + financing = net change in cash before exchange differences, within Rs 1
  crore, for every statement a window uses. A statement that does not add up (or whose net change is not filed) is
  not used, and nothing is computed for that window.
- Amounts are as filed (payments are filed as positive amounts). A line whose tag is not filed is "not filed"; never
  zero. A filed zero is read as zero (the filing template lists every line; these are flows where zero is plausible).
- Sources: operating cash, borrowings raised, shares issued, sale of investments. Uses: capex, acquisitions, purchase
  of investments, dividends, buybacks, debt repaid, lease payments, interest paid (financing section). Borrowings
  raised and debt repaid are shown gross on both sides; net new borrowing (raised - repaid) is its own line, so
  nothing is netted twice. What the filing does not itemise is shown as "not itemised" (section total minus the lines
  listed), never dropped.
- Free cash flow = operating cash - capex (property, plant and equipment + intangible assets), the same figure and
  label as earnings_power; free cash flow after lease payments = that - lease payments (Ind AS 116 puts the principal
  of lease payments in financing; a lease-heavy business looks better before it).
- Payout = (dividends + buybacks) / owners' profit for the same window, and / free cash flow.
- Share count: paid-up capital / face value (valuation.share_counts, the existing corporate action rule); change over
  a year; "not computed" when a split or bonus is suspected or a count a year earlier is missing.
- Net debt change: financial_trend's definitions (borrowings - cash, bank balances and current investments; including
  leases and gold on loan when those verified rows exist for both dates), from the balance sheet a year before the
  window's end to the one at its end.
- Lenders: dividends, buybacks and share count only. Real estate: everything, with a note that cash flows are lumpy.
"""

import json
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

from smt.analysts import adjustments as adj
from smt.analysts.base import AnalystContext, LimitBook
from smt.analysts.valuation import (SHARE_JUMP, Base, Fin, _base, _cash, _lease_figures, _no_data, _report,
                                    share_counts)
from smt.router import LENDER, REAL_ESTATE
from smt.schema import AnalystReport

ID = "capital_allocation"
CRORE = 1e7
STATEMENT_TOL = 1e7  # Rs 1 crore
SETTINGS = Path(__file__).resolve().parents[1] / "assumptions" / "capital_allocation_limits.json"
NET_CHANGE = "xbrl:IncreaseDecreaseInCashAndCashEquivalentsBeforeEffectOfExchangeRateChanges"
X = "xbrl:"
# (label, tags added up when filed); payments as filed (positive)
SOURCES = [
    ("operating cash", ["cfo"]),
    ("borrowings raised", [X + "ProceedsFromBorrowingsClassifiedAsFinancingActivities",
                           X + "ProceedsFromIssuingDebenturesNotesBondsEtc"]),
    ("shares issued", [X + "ProceedsFromIssuingSharesClassifiedAsFinancingActivities",
                       X + "ProceedsFromExerciseOfStockOptions"]),
    ("sale of investments", [X + "OtherCashReceiptsFromSalesOfEquityOrDebtInstrumentsOfOtherEntitiesClassifiedAsInvestingActivities",
                             X + "OtherCashReceiptsFromSalesOfInterestsInJointVenturesClassifiedAsInvestingActivities"]),
]
USES = [
    ("capex", ["capex", "capex_intangibles"]),
    ("acquisitions", [X + "CashFlowsUsedInObtainingControlOfSubsidiariesOrOtherBusinessesClassifiedAsInvestingActivities"]),
    ("purchase of investments", [X + "OtherCashPaymentsToAcquireEquityOrDebtInstrumentsOfOtherEntitiesClassifiedAsInvestingActivities",
                                 X + "OtherCashPaymentsToAcquireInterestsInJointVenturesClassifiedAsInvestingActivities"]),
    ("dividends", ["dividends_paid"]),
    ("buybacks", [X + "PaymentsToAcquireOrRedeemEntitysShares"]),
    ("debt repaid", [X + "RepaymentsOfBorrowingsClassifiedAsFinancingActivities"]),
    ("lease payments", [X + "PaymentsOfLeaseLiabilitiesClassifiedAsFinancingActivities"]),
    ("interest paid", ["interest_paid"]),
]
TAGS = dict(SOURCES + USES)
INVESTING = {"sale of investments": +1, "capex": -1, "acquisitions": -1, "purchase of investments": -1}
FINANCING = {"borrowings raised": +1, "shares issued": +1, "dividends": -1, "buybacks": -1, "debt repaid": -1,
             "lease payments": -1, "interest paid": -1}
INTEREST_IN_OPERATING = X + "InterestPaidClassifiedAsOperatingActivities"
NOT_DONE = ("Not done yet: return earned on past acquisitions, buyback price against value, a multi-year record "
            "(they need more years of filings and other documents).")
REAL_ESTATE_NOTE = ("Real estate: cash flows are lumpy (land, construction spend and customer advances come in "
                    "blocks), so one window says little on its own.")


def load_limits(path: Path | None = None) -> dict:
    return json.loads((path or SETTINGS).read_text())


def _cr(v: float | None) -> str:
    return "not filed" if v is None else f"Rs {v / CRORE:,.0f} crore"


def _pc(v: float) -> str:
    return f"{v:.1%}"


def above(v: float, limit: float) -> bool:
    return round(v, 9) > limit  # 9 places: float noise cannot fire a Check at exactly the limit


@dataclass
class Window:
    label: str  # "12 months to 2026-09-30" or "year to 2026-03-31"
    end: date
    parts: list[tuple[date, str]]  # statements used: (end, "H" or "A")
    signs: list[int]  # +1 / -1 per statement
    values: dict = field(default_factory=dict)  # label -> amount or None
    ok: bool = True
    why: str = ""
    left_out: dict = field(default_factory=dict)  # line -> tags not filed in every statement, left out


def windows(fin: Fin) -> list[Window]:
    """The latest 12 months and the last full year (one window when they are the same)."""
    c = fin.cf_end()
    if c is None:
        return []
    have = {(e, pt) for (e, pt, i) in fin.by if i == "cfo" and pt in ("H", "A")}
    out = []
    if (c, "A") in have:
        out.append(Window(f"year to {c}", c, [(c, "A")], [1]))
    else:
        mar, prev = date(c.year, 3, 31), date(c.year - 1, c.month, c.day)
        out.append(Window(f"12 months to {c}", c, [(c, "H"), (mar, "A"), (prev, "H")], [1, 1, -1]))
        fy = max((e for e, pt in have if pt == "A" and e <= c), default=None)
        if fy is not None:
            out.append(Window(f"year to {fy}", fy, [(fy, "A")], [1]))
    return out


def statement_check(fin: Fin, end: date, pt: str) -> tuple[bool, str]:
    """operating + investing + financing = net change in cash (before exchange differences), within Rs 1 crore."""
    name = f"{'half year' if pt == 'H' else 'year'} to {end}"
    vals = [fin.get(end, pt, i) for i in ("cfo", "cfi", "cff", NET_CHANGE)]
    if None in vals:
        missing = [n for n, v in zip(("operating", "investing", "financing", "net change in cash"), vals) if v is None]
        return False, f"{name}: {', '.join(missing)} not filed, so the statement cannot be checked; not used"
    o, i, f, n = vals
    d = o + i + f - n
    how = (f"{o / CRORE:,.0f} {'+' if i >= 0 else '-'} {abs(i) / CRORE:,.0f} {'+' if f >= 0 else '-'} "
           f"{abs(f) / CRORE:,.0f} = {(o + i + f) / CRORE:,.0f} against {n / CRORE:,.0f} filed")
    if abs(d) > STATEMENT_TOL:
        return False, f"{name}: does not add up ({how}, difference {d / CRORE:+,.2f} crore); not used"
    return True, f"{name}: adds up ({how})"


def window_value(fin: Fin, w: Window, tags: list[str], left_out: list | None = None) -> float | None:
    """Sum of the filed tags over the window's statements; None when no tag is filed in every statement. A tag of a
    line built from several tags that is not filed in every statement is left out and named in left_out."""
    total, any_tag, missing = 0.0, False, []
    for tag in tags:
        vals = [fin.get(e, pt, tag) for e, pt in w.parts]
        if None in vals:
            missing.append(tag.removeprefix("xbrl:"))
            continue
        any_tag = True
        total += sum(s * v for s, v in zip(w.signs, vals))
    if any_tag and missing and left_out is not None:
        left_out.extend(missing)
    return total if any_tag else None


def fill(fin: Fin, w: Window, checked: dict) -> None:
    for e, pt in w.parts:
        if (e, pt) not in checked:
            checked[(e, pt)] = statement_check(fin, e, pt)
    bad = [checked[k][1] for k in w.parts if not checked[k][0]]
    if bad:
        w.ok, w.why = False, "; ".join(bad)
        return
    w.left_out = {}
    for label, tags in TAGS.items():
        out: list = []
        w.values[label] = window_value(fin, w, tags, out)
        if out:
            w.left_out[label] = out
    w.values["investing total"] = window_value(fin, w, ["cfi"])
    w.values["financing total"] = window_value(fin, w, ["cff"])
    w.values["interest in operating"] = window_value(fin, w, [INTEREST_IN_OPERATING])


def owners_profit(fin: Fin, w: Window) -> tuple[float | None, str]:
    """Owners' profit for the same 12 months: 4 quarters added up, or for a full year the filed full-year figure."""
    v, missing = fin.ttm(w.end, "net_profit_owners")
    if v is not None:
        return v, "4 quarters added up"
    if w.label.startswith("year"):
        full = fin.get(w.end, "A", "net_profit_owners")
        if full is not None:
            return full, "full-year figure filed"
    return None, f"quarter(s) {', '.join(map(str, missing))} not loaded"


def share_change(fin: Fin, end: date) -> tuple[float | None, str, tuple | None]:
    """(change in share count over the year to `end`, text, (d0, n0, d1, n1)) with the existing share count rule."""
    counts, flags = share_counts(fin)
    by = dict(counts)
    d1 = max((d for d in by if d <= end), default=None)
    if d1 is None:
        return None, "not computed (no usable share count" + (f": {flags[-1]}" if flags else "") + ")", None
    d0 = next((d for d in sorted(by) if abs((d1 - d).days - 365) <= 10), None)
    jump = [f for f in flags if "likely a split or bonus" in f]
    if d0 is None:
        why = jump[-1] if jump else f"no usable share count a year before {d1}"
        return None, f"not computed ({why})", None
    n0, n1 = by[d0], by[d1]
    if abs(n1 / n0 - 1) > SHARE_JUMP:  # cannot happen after share_counts' rule, kept as a guard
        return None, "not computed (likely a split or bonus)", None
    ch = n1 / n0 - 1
    return ch, (f"{n1 / CRORE:,.2f} crore shares from the filing for {d1} against {n0 / CRORE:,.2f} crore on {d0}, "
                f"change {ch:+.1%} (paid-up capital / face value, the existing share count rule)"), (d0, n0, d1, n1)


def net_debt_lines(ctx: AnalystContext, b: Base, w: Window, gaps: list) -> list[str]:
    """Net debt at the balance sheet a year before the window's end and at its end, financial_trend's definitions."""
    fin = b.fin
    d1 = w.end if w.end in fin.bs_dates() else None
    d0 = fin.opening(d1) if d1 else None
    if d1 is None or d0 is None:
        miss = w.end if d1 is None else "a year earlier"
        gaps.append(f"net debt change, {w.label}: balance sheet {miss} not loaded")
        return [f"Net debt change, {w.label}: not computed (balance sheet {'on ' + str(miss) if d1 is None else miss} "
                "not loaded)."]
    debt, cash = [], []
    for d in (d0, d1):
        parts = [fin.get(d, "I", k) for k in ("borrowings_noncurrent", "borrowings_current")]
        c, _ = _cash(fin, d)
        if None in parts or c is None:
            gaps.append(f"net debt change, {w.label}: borrowings or cash not filed on {d}")
            return [f"Net debt change, {w.label}: not computed (borrowings or cash not filed on {d})."]
        debt.append(sum(parts))
        cash.append(c)
    nd = [x - y for x, y in zip(debt, cash)]

    def line(view: str, vals: list[float], detail: str = "") -> str:
        ch = vals[1] - vals[0]
        return (f"{view}: net debt Rs {vals[0] / CRORE:,.0f} crore on {d0} and net debt Rs {vals[1] / CRORE:,.0f} crore "
                f"on {d1}, a change of {'+' if ch >= 0 else '-'}Rs {abs(ch) / CRORE:,.0f} crore{detail}.")

    out = [f"Net debt change, {w.label} (balance sheets {d0} and {d1}; borrowings - cash, bank balances and current "
           "investments, as financial_trend).", line("Before leases", nd)]
    facts = adj.facts_asof(ctx.lake, ctx.instrument_id, ctx.as_of)
    leases, why = _lease_figures(b, facts, [d0, d1])
    if not leases:
        if adj.lease_totals(facts):
            gaps.append(f"net debt change including leases, {w.label}: {why}")
        return out
    incl = [x + lz.value for x, lz in zip(nd, leases)]
    view, detail = "Including leases", " (" + adj.lease_text(*leases) + ")"
    gold, _ = adj.gold_on(adj.gold_series(facts), [d0, d1]) if adj.has_gold_rows(facts) else (None, None)
    if gold:
        incl = [x + g for x, g in zip(incl, gold)]
        view, detail = "Including leases and gold on loan", (" (" + adj.lease_text(*leases) + "; "
                                                              + adj.gold_text(adj.gold_series(facts), [d0, d1]) + ")")
    elif adj.has_gold_rows(facts):
        gaps.append(f"net debt change including gold on loan, {w.label}: no verified figure for both dates")
    return out + [line(view, incl, detail)]


def _entry(label: str, v: float | None, ocf: float | None, profit: float | None) -> str:
    if v is None:
        return f"{label} not filed"
    shares = [f"{_pc(v / ocf)} of operating cash" if ocf and ocf > 0 else None,
              f"{_pc(v / profit)} of owners' profit" if profit and profit > 0 else None]
    shares = [s for s in shares if s]
    return f"{label} {_cr(v)}" + (f" ({', '.join(shares)})" if shares else "")


def _test(book, name: str, label: str, value: float, unit: str, fired: bool, text: str, checks: list) -> None:
    """Record the limit test (when a LimitBook is given) and add the Check line when it fired."""
    if book is not None:
        book.check(name, label, value, "above", unit, fired, text)
    if fired:
        checks.append(text)


def window_lines(w: Window, profit: float | None, lim: dict, checks: list, feats: dict | None, gaps: list,
                 book=None) -> list[str]:
    v = w.values
    ocf = v["operating cash"]
    out = []
    if ocf is None:
        gaps.append(f"cash flow, {w.label}: operating cash not filed")
        return [f"{w.label[0].upper() + w.label[1:]}: operating cash not filed; not computed."]
    note = []
    if ocf <= 0:
        note.append("operating cash is zero or negative, so no share of it is computed")
    if profit is None or profit <= 0:
        note.append("owners' profit is " + ("not available" if profit is None else "zero or negative") +
                    ", so no share of it is computed")
    out.append(f"Sources, {w.label}: " + "; ".join(_entry(lab, v[lab], None if lab == "operating cash" else ocf, profit)
                                                   for lab, _ in SOURCES) + ".")
    out.append(f"Uses, {w.label}: " + "; ".join(_entry(lab, v[lab], ocf, profit) for lab, _ in USES) + ".")
    if note:
        out.append(f"Shares, {w.label}: {'; '.join(note)}.")
    for lab, tags in w.left_out.items():
        out.append(f"Part not filed, {w.label}: {lab} leaves out {', '.join(tags)} (not filed in every statement), so "
                   "it may be understated; not verified.")
        gaps.append(f"cash flow, {w.label}: {lab} leaves out {', '.join(tags)} (not filed); not verified")
    odd = [lab for lab, _ in SOURCES + USES if lab != "operating cash" and v[lab] is not None and v[lab] < 0]
    if odd:
        why = ("the half year a year earlier filed more than the full year that contains it (12 months = half year + "
               "full year - half year a year earlier)" if len(w.parts) > 1 else "filed as a negative amount")
        out.append(f"Odd numbers, {w.label}: {', '.join(odd)} below zero: {why}; printed as it is, not verified.")
        gaps.append(f"cash flow, {w.label}: {', '.join(odd)} below zero; not verified")
    rest = []
    for name, total, section in (("other investing flows", v["investing total"], INVESTING),
                                 ("other financing flows", v["financing total"], FINANCING)):
        listed = [v[k] for k in section]
        if total is None or None in listed:
            rest.append(f"{name} not computed (a line is not filed)")
        else:
            r = total - sum(s * v[k] for k, s in section.items())
            rest.append(f"{name} {'+' if r >= 0 else '-'}Rs {abs(r) / CRORE:,.0f} crore")
    out.append(f"Not itemised, {w.label}: " + ", ".join(rest) + " (section total as filed minus the lines above; + is "
               "cash in).")
    if v["interest in operating"]:
        out.append(f"Interest paid inside operating cash, {w.label}: Rs {v['interest in operating'] / CRORE:,.0f} crore "
                   "(already in operating cash, not a separate use).")
    # free cash flow, the earnings_power figure
    capex = v["capex"]
    fcf = None if capex is None else ocf - capex
    if fcf is None:
        out.append(f"Free cash flow, {w.label}: not computed (capex not filed).")
    else:
        line = (f"Free cash flow, {w.label}: free cash flow Rs {fcf / CRORE:,.0f} crore (operating cash - capex, as "
                "earnings_power)")
        lease = v["lease payments"]
        after = None if lease is None else fcf - lease
        line += ("; after lease payments: not computed (lease payments not filed)" if after is None else
                 f"; free cash flow after lease payments Rs {after / CRORE:,.0f} crore (- lease payments "
                 f"Rs {lease / CRORE:,.0f} crore)")
        out.append(line + ".")
        if feats is not None and after is not None:
            feats["ca_fcf_after_leases"] = after
    # payout
    div, bb = v["dividends"], v["buybacks"]
    paid = None if div is None or bb is None else div + bb
    if paid is None:
        out.append(f"Payout, {w.label}: not computed (dividends or buybacks not filed).")
    else:
        bits = []
        if profit is not None and profit > 0:
            bits.append(f"{_pc(paid / profit)} of owners' profit Rs {profit / CRORE:,.0f} crore")
            if feats is not None:
                feats["ca_payout_to_profit"] = paid / profit
        else:
            bits.append("share of owners' profit not computed (" + ("not available" if profit is None else
                                                                      "profit is zero or negative") + ")")
        if fcf is not None and fcf > 0:
            bits.append(f"{_pc(paid / fcf)} of free cash flow")
            if feats is not None:
                feats["ca_payout_to_fcf"] = paid / fcf
            _test(book, "payout_to_fcf", f"Dividends and buybacks / free cash flow ({w.label})", paid / fcf, "pct",
                  above(paid / fcf, lim["payout_to_fcf"]),
                  f"Check: dividends and buybacks were {_pc(paid / fcf)} of free cash flow in the {w.label}, above "
                  f"{lim['payout_to_fcf']:.0%}.", checks)
        elif fcf is not None:
            bits.append("share of free cash flow not computed (free cash flow is zero or negative)")
        out.append(f"Payout, {w.label}: dividends + buybacks Rs {paid / CRORE:,.0f} crore: " + "; ".join(bits) + ".")
        if fcf is not None and fcf < 0 and paid > 0:
            checks.append(f"Check: dividends and buybacks of Rs {paid / CRORE:,.0f} crore were paid in the {w.label} "
                          f"while free cash flow was Rs {fcf / CRORE:,.0f} crore.")
    # net new borrowing
    raised, repaid = v["borrowings raised"], v["debt repaid"]
    if raised is None or repaid is None:
        out.append(f"Net new borrowing, {w.label}: not computed (borrowings raised or repaid not filed).")
    else:
        nb = raised - repaid
        line = (f"Net new borrowing, {w.label}: {'+' if nb >= 0 else '-'}Rs {abs(nb) / CRORE:,.0f} crore (raised "
                f"Rs {raised / CRORE:,.0f} crore - repaid Rs {repaid / CRORE:,.0f} crore)")
        if ocf > 0:
            line += f" = {nb / ocf:+.1%} of operating cash"
            if feats is not None:
                feats["ca_net_borrowing_to_ocf"] = nb / ocf
            _test(book, "net_borrowing_to_ocf", f"Net new borrowing / operating cash ({w.label})", nb / ocf, "pct",
                  above(nb / ocf, lim["net_borrowing_to_ocf"]),
                  f"Check: net new borrowing was {_pc(nb / ocf)} of operating cash in the {w.label}, above "
                  f"{lim['net_borrowing_to_ocf']:.0%}.", checks)
        elif nb > 0:
            checks.append(f"Check: net new borrowing of Rs {nb / CRORE:,.0f} crore in the {w.label} while operating "
                          f"cash was Rs {ocf / CRORE:,.0f} crore (zero or negative).")
        out.append(line + ".")
    # acquisitions
    acq = v["acquisitions"]
    if acq is not None and acq > 0:
        if ocf > 0:
            _test(book, "acquisitions_to_ocf", f"Acquisitions / operating cash ({w.label})", acq / ocf, "pct",
                  above(acq / ocf, lim["acquisitions_to_ocf"]),
                  f"Check: acquisitions were {_pc(acq / ocf)} of operating cash in the {w.label}, above "
                  f"{lim['acquisitions_to_ocf']:.0%}.", checks)
        else:
            checks.append(f"Check: acquisitions of Rs {acq / CRORE:,.0f} crore in the {w.label} while operating cash "
                          f"was Rs {ocf / CRORE:,.0f} crore (zero or negative).")
    return out


def share_lines(b: Base, w: Window, lim: dict, checks: list, feats: dict | None, gaps: list, book=None) -> str:
    ch, text, _ = share_change(b.fin, w.end)
    if ch is None:
        gaps.append(f"share count change, {w.label}: {text}")
        return f"Share count, {w.label}: {text}."
    if feats is not None:
        feats["ca_share_count_change"] = ch
    _test(book, "share_count_rise", f"Share count change in the year to {w.end}", ch, "pct_signed",
          above(ch, lim["share_count_rise"]),
          f"Check: the share count rose {ch:+.1%} in the year to {w.end}, above {lim['share_count_rise']:.0%}.", checks)
    return f"Share count, {w.label}: {text}."


def capital_allocation(ctx: AnalystContext) -> AnalystReport:
    b = _base(ctx)
    if b is None:
        return _no_data(ctx, ID)
    settings = load_limits()
    lim, book = settings["limits"], LimitBook(settings, SETTINGS)
    gaps, feats, checks = list(b.gaps), {}, []
    lender, realty = b.st.label == LENDER, b.st.label == REAL_ESTATE
    parts = [b.st.describe(), f"Where the cash went ({b.fin.basis}; cash flow statements filed with the results, "
                              "amounts as filed):"]
    ws = windows(b.fin)
    if not ws:
        gaps.append("cash flow: no cash flow statement loaded")
        parts.append("no cash flow statement loaded; not computed.")
        return _report(ctx, ID, " ".join(parts + [NOT_DONE]), b, gaps, feats)
    checked: dict = {}
    for w in ws:
        fill(b.fin, w, checked)
    parts.append("Statement check (operating + investing + financing = net change in cash before exchange "
                 "differences, within Rs 1 crore): " + "; ".join(t for _, t in checked.values()) + ".")
    if lender:
        parts.append("Lender: dividends, buybacks and share count only. Sources and uses, free cash flow and borrowing "
                     "are not shown: lending is operating cash and borrowing is the raw material of the business.")
    for i, w in enumerate(ws):
        lead = i == 0
        f = feats if lead else None
        if not w.ok:
            gaps.append(f"cash flow, {w.label}: {w.why}")
            parts.append(f"{w.label[0].upper() + w.label[1:]}: not computed ({w.why}).")
            parts.append(share_lines(b, w, lim, checks, f, gaps, book))
            continue
        if lender:
            v = w.values
            parts.append(f"Dividends and buybacks, {w.label}: dividends {_cr(v['dividends'])}; buybacks "
                         f"{_cr(v['buybacks'])}.")
            parts.append(share_lines(b, w, lim, checks, f, gaps, book))
            continue
        profit, how = owners_profit(b.fin, w)
        if profit is None:
            gaps.append(f"owners' profit, {w.label}: {how}")
        parts += window_lines(w, profit, lim, checks, f, gaps, book)
        parts.append(share_lines(b, w, lim, checks, f, gaps, book))
        parts += net_debt_lines(ctx, b, w, gaps)
    if realty:
        parts.append(REAL_ESTATE_NOTE)
    parts += list(dict.fromkeys(checks))
    parts.append(NOT_DONE)
    return book.attach(_report(ctx, ID, " ".join(parts), b, gaps, feats))
