"""credit (equity research desk): financial health. Code only, facts and Check lines, views neutral.

Every definition is reused, never written again (DECISIONS.md, 9 Dec 2026):
- debt views as financial_trend and capital_returns: borrowings (current + non-current) before leases; + lease
  liabilities from the annual report (valuation._lease_figures, with its lease interest check); + gold on loan
  (verified rows, exact date rule). The lead view is the most complete one the stock has.
- cash = cash, bank balances and current investments (valuation._cash).
- EBIT = valuation._ebit for the 12 months to the latest quarter (operating: other income taken out; real estate keeps
  it in, as the lead view there); EBITDA = that EBIT + depreciation, as relative_valuation; finance costs, the same 12
  months. EBIT with items excluded by management removed = EBIT - the management_excluded rows inside operating lines
  (one_offs.operating_removed), as capital_returns.
- 12-month cash flow (operating cash, lease payments) = earnings_power's window; used against the 12-month P&L only
  when both end on the same date.
Lenders: not applicable. Real estate: everything, with a note that profit and cash are lumpy.
"""

import json
from datetime import date
from pathlib import Path

from smt.analysts import adjustments as adj
from smt.analysts import one_offs as oo
from smt.analysts.base import AnalystContext
from smt.analysts.forensic_notes import base_value, short_quote, verified
from smt.analysts.base import LimitBook
from smt.analysts.valuation import CASH_LABEL, Base, _base, _cash, _ebit, _lease_figures, _no_data, _report
from smt.router import LENDER, REAL_ESTATE
from smt.schema import AnalystReport

ID = "credit"
CRORE = 1e7
SETTINGS = Path(__file__).resolve().parents[1] / "assumptions" / "credit_limits.json"
LEASE_PAID = "xbrl:PaymentsOfLeaseLiabilitiesClassifiedAsFinancingActivities"
LENDER_TEXT = "Credit: not applicable: debt is a lender's raw material (bank playbook to come)."
REAL_ESTATE_NOTE = ("Real estate: profit and cash are lumpy (revenue is booked at handover; land and construction "
                    "spend come in blocks), so one year's cover and repayment figures say little on their own.")
NOT_DONE = ("Not done yet: credit ratings and rating changes, repayment schedule, loan conditions, foreign currency debt "
            "and hedging, pension deficits, guarantees for group companies beyond the contingent note (they need the "
            "annual report notes or other sources).")
NET_CASH = "not applicable: net cash"
RE_EBIT = (" (real estate: EBIT and EBITDA including other income, the lead view there; other income may include "
           "interest from joint ventures and project partners, not verified)")
STRESS = ((1, 0.20, 0.0), (2, 0.30, 0.02))  # case, fall in EBITDA and EBIT, rise in the rate on total borrowings


def load_limits(path: Path | None = None) -> dict:
    return json.loads((path or SETTINGS).read_text())


def _cr(v: float) -> str:
    return f"Rs {v / CRORE:,.0f} crore"


def _x(v: float) -> str:
    return f"{v:.1f}x"


def below(v: float, limit: float) -> bool:
    return round(v, 9) < limit  # 9 places: float noise cannot fire a Check at exactly the limit


def above(v: float, limit: float) -> bool:
    return round(v, 9) > limit


def debt_views(ctx: AnalystContext, b: Base, d: date, gaps: list) -> tuple[list[tuple[str, float]], float | None, str]:
    """([(view, debt)], cash, why not) on balance sheet date d; views in order before leases, including leases,
    including leases and gold on loan (only those the stock has). Empty list when borrowings or cash are not filed."""
    fin = b.fin
    parts = [fin.get(d, "I", k) for k in ("borrowings_noncurrent", "borrowings_current")]
    cash, cash_missing = _cash(fin, d)
    if None in parts or cash is None:
        return [], cash, f"borrowings or cash not filed on {d}"
    for m in cash_missing:
        gaps.append(f"credit: {m} on {d} not filed; left out of cash")
    views = [("before leases", sum(parts))]
    facts = adj.facts_asof(ctx.lake, ctx.instrument_id, ctx.as_of)
    leases, why = _lease_figures(b, facts, [d])
    if leases:
        views.append(("including leases", views[0][1] + leases[0].value))
        gold, _ = adj.gold_on(adj.gold_series(facts), [d]) if adj.has_gold_rows(facts) else (None, None)
        if gold:
            views.append(("including leases and gold on loan", views[1][1] + gold[0]))
        elif adj.has_gold_rows(facts):
            gaps.append(f"credit: gold on loan has no verified figure for {d} (exact date rule); not added")
    elif adj.lease_totals(facts):
        gaps.append(f"credit, debt including leases on {d}: {why}")
    return views, cash, ""


def views_on_two_dates(ctx: AnalystContext, b: Base, d: date, d0: date) -> tuple[list[tuple[str, float, float]], str]:
    """[(view, debt on d, debt on d0)] with lead_capital's rule for two dates: lease figures for both dates from
    _lease_figures(b, facts, [d, d0]) (the lease interest check on d's fiscal year), gold on loan for both dates
    (exact date rule). Views that do not exist on both dates are left out."""
    fin = b.fin
    borrow = []
    for x in (d, d0):
        parts = [fin.get(x, "I", k) for k in ("borrowings_noncurrent", "borrowings_current")]
        if None in parts:
            return [], f"borrowings not filed on {x}"
        borrow.append(sum(parts))
    out = [("before leases", borrow[0], borrow[1])]
    facts = adj.facts_asof(ctx.lake, ctx.instrument_id, ctx.as_of)
    leases, _ = _lease_figures(b, facts, [d, d0])
    if leases:
        out.append(("including leases", borrow[0] + leases[0].value, borrow[1] + leases[1].value))
        gold = adj.gold_on(adj.gold_series(facts), [d, d0])[0] if adj.has_gold_rows(facts) else None
        if gold:
            out.append(("including leases and gold on loan", out[1][1] + gold[0], out[1][2] + gold[1]))
    return out, ""


def _nd(v: float) -> str:
    return f"net debt {_cr(v)}" if v > 0 else f"net cash {_cr(-v)}"


def credit(ctx: AnalystContext) -> AnalystReport:
    b = _base(ctx)
    if b is None:
        return _no_data(ctx, ID)
    if b.st.label == LENDER:
        return _report(ctx, ID, LENDER_TEXT, b, list(b.gaps))
    settings = load_limits()
    lim, book = settings["limits"], LimitBook(settings, SETTINGS)
    fin, q = b.fin, b.q
    gaps, feats, checks = list(b.gaps), {}, []
    realty = b.st.label == REAL_ESTATE
    parts = [b.st.describe(), f"Financial health ({fin.basis}; balance sheet and 12 months to {q}):"]
    bs = [x for x in fin.bs_dates() if x <= q]
    if not bs:
        gaps.append("credit: balance sheet not loaded")
        return _report(ctx, ID, " ".join(parts + ["not computed (no balance sheet loaded).", NOT_DONE]), b, gaps)
    d = bs[-1]
    if d != q:
        parts.append(f"Balance sheet on {d}, the latest loaded; the 12-month figures end on {q}.")

    # ---- 12-month figures (existing definitions)
    need: list[str] = []
    ebit = _ebit(b, q, need, with_other_income=realty)
    dep, _ = fin.ttm(q, "depreciation")
    ebitda = ebit + dep if ebit is not None and dep is not None else None
    fc, fc_missing = fin.ttm(q, "finance_costs")
    gaps += [f"credit: {n}" for n in need]
    clean, removed = None, []
    rows, any_rows = oo.load_one_offs(ctx.lake, ctx.instrument_id, ctx.as_of)
    if any_rows and ebit is not None:
        removed = oo.operating_removed(rows, q)
        if removed:
            clean = ebit - sum(r["value"] for r in removed)

    # ---- leverage
    views, cash, why = debt_views(ctx, b, d, gaps)
    lead_nd = None
    if not views:
        parts.append(f"Leverage: not computed ({why}).")
        gaps.append(f"credit: leverage not computed ({why})")
    for view, debt in views:
        nd = debt - cash
        eq = fin.get(d, "I", "equity")
        label = view[0].upper() + view[1:]
        if nd > 0:
            s = f"{label}: net debt {_cr(nd)} = debt {_cr(debt)} - {CASH_LABEL} {_cr(cash)}, on {d}"
            if ebitda is None:
                s += "; net debt / EBITDA: not computed (EBITDA not available)"
            elif ebitda <= 0:
                s += f"; net debt / EBITDA: not computed (EBITDA is {_cr(ebitda)}, not positive)"
            else:
                s += f"; net debt / EBITDA {_x(nd / ebitda)}"
            s += f"; net debt / equity {nd / eq:.2f}" if eq else "; net debt / equity not computed (equity not filed)"
        else:
            s = (f"{label}: net cash {_cr(-nd)} = {CASH_LABEL} {_cr(cash)} - debt {_cr(debt)}, on {d}; net debt / "
                 f"EBITDA and net debt / equity: {NET_CASH}")
        parts.append(s + ".")
        lead_view, lead_nd, lead_debt = view, nd, debt
    if views:
        facts = adj.facts_asof(ctx.lake, ctx.instrument_id, ctx.as_of)
        leases, _ = _lease_figures(b, facts, [d])
        if leases:
            parts.append(f"Lease liabilities {_cr(leases[0].value)} as of {leases[0].fiscal_year_end}, from the annual "
                         "report.")
        if len(views) == 3:
            parts.append(f"Gold on loan {_cr(views[2][1] - views[1][1])} on {d}, from the balance sheet; "
                         f"{adj.GOLD_NOTE}.")
        parts.append(f"Lead view: {lead_view}.")
        if ebitda and ebitda > 0 and lead_nd > 0:
            feats["cr_net_debt_ebitda"] = lead_nd / ebitda
            text = f"Check: net debt is {_x(lead_nd / ebitda)} EBITDA ({lead_view}), above {_x(lim['net_debt_ebitda_max'])}."
            if book.check("net_debt_ebitda_max", f"Net debt / EBITDA ({lead_view})", lead_nd / ebitda, "above", "x",
                          above(lead_nd / ebitda, lim["net_debt_ebitda_max"]), text):
                checks.append(text)
    cur, non = fin.get(d, "I", "borrowings_current"), fin.get(d, "I", "borrowings_noncurrent")
    if cur is None or non is None:
        parts.append("Share of borrowings due within a year: not computed (borrowings not filed).")
    elif cur + non <= 0:
        parts.append("Share of borrowings due within a year: not applicable: no borrowings.")
    else:
        feats["cr_short_debt_share"] = cur / (cur + non)
        parts.append(f"Share of borrowings due within a year {cur / (cur + non):.1%} (borrowings due within a year {_cr(cur)} / "
                     f"total borrowings {_cr(cur + non)}, on {d}).")

    # ---- cover
    head, head_name = (clean, "EBIT with items excluded by management removed") if clean is not None else \
        (ebit, "EBIT")
    if ebit is None or fc is None:
        miss = "EBIT" if ebit is None else f"finance costs (quarter(s) {', '.join(map(str, fc_missing))} not loaded)"
        parts.append(f"Interest cover: not computed ({miss} not available for the 12 months to {q}).")
        parts.append(f"Fixed charge cover: not computed ({miss} not available).")
        gaps.append(f"credit: interest cover not computed ({miss})")
    elif fc <= 0:
        parts.append(f"Interest cover: not applicable: no finance costs in the 12 months to {q}.")
        parts.append("Fixed charge cover: not computed (no finance costs; lease payments alone are not a cover base).")
    else:
        s = (f"Interest cover, 12 months to {q}{RE_EBIT if realty else ''}: EBIT {_cr(ebit)} / finance costs {_cr(fc)} = {_x(ebit / fc)}; "
             f"EBITDA {_cr(ebitda)} / finance costs = {_x(ebitda / fc)}") if ebitda is not None else \
            f"Interest cover, 12 months to {q}{RE_EBIT if realty else ''}: EBIT {_cr(ebit)} / finance costs {_cr(fc)} = {_x(ebit / fc)}"
        feats["cr_interest_cover"] = ebit / fc
        parts.append(s + ".")
        if clean is not None:
            ebitda_c = clean + dep if dep is not None else None
            feats["cr_interest_cover_clean"] = clean / fc
            parts.append(f"With items excluded by management removed ({', '.join(r['entry_ref'] for r in removed)}, "
                         f"{oo.signed(sum(r['value'] for r in removed))} before tax): EBIT {_cr(clean)} / finance costs = "
                         f"{_x(clean / fc)}" + (f"; EBITDA {_cr(ebitda_c)} / finance costs = {_x(ebitda_c / fc)}"
                                                 if ebitda_c is not None else "") + ".")
        text = f"Check: interest cover is {_x(head / fc)} ({head_name}), below {_x(lim['interest_cover_min'])}."
        if book.check("interest_cover_min", f"Interest cover ({head_name})", head / fc, "below", "x",
                      below(head / fc, lim["interest_cover_min"]), text):
            checks.append(text)
        # fixed charge cover: lease payments for the same 12 months
        lp, how = fin.cf_ttm(LEASE_PAID)
        if ebitda is None:
            parts.append("Fixed charge cover: not computed (EBITDA not available).")
        elif fin.cf_end() != q or lp is None:
            why_lp = (f"lease payments are filed with the half-year and full-year cash flow only; the latest ends "
                      f"{fin.cf_end()}, not {q}" if fin.cf_end() != q else f"lease payments not filed ({how})")
            parts.append(f"Fixed charge cover: not computed ({why_lp}).")
            gaps.append(f"credit: fixed charge cover not computed ({why_lp})")
        else:
            feats["cr_fixed_charge_cover"] = ebitda / (fc + lp)
            parts.append(f"Fixed charge cover {_x(ebitda / (fc + lp))} (EBITDA / (finance costs + lease payments "
                         f"{_cr(lp)}), {how}).")

    # ---- liquidity
    if cash is None or cur is None:
        parts.append("Cash / borrowings due within a year: not computed (cash or current borrowings not filed).")
    elif cur <= 0:
        parts.append("Cash / borrowings due within a year: not applicable: no borrowings due within a year.")
    else:
        feats["cr_cash_to_short_debt"] = cash / cur
        parts.append(f"Cash / borrowings due within a year {cash / cur:.2f} ({CASH_LABEL} {_cr(cash)} / "
                     f"borrowings due within a year {_cr(cur)}).")
        text = (f"Check: cash is {cash / cur:.2f} times borrowings due within a year, below "
                f"{lim['cash_to_short_debt_min']:.2f}.")
        if book.check("cash_to_short_debt_min", "Cash / borrowings due within a year", cash / cur, "below", "ratio",
                      below(cash / cur, lim["cash_to_short_debt_min"]), text):
            checks.append(text)
    ca, cl = fin.get(d, "I", "current_assets"), fin.get(d, "I", "current_liabilities")
    if ca is None or not cl:
        parts.append("Current ratio: not computed (current assets or current liabilities not filed).")
        gaps.append(f"credit: current ratio not computed (not filed on {d})")
    else:
        feats["cr_current_ratio"] = ca / cl
        parts.append(f"Current ratio {ca / cl:.2f} (current assets {_cr(ca)} / current liabilities {_cr(cl)}).")
    cfo, how_c = fin.cf_ttm("cfo")
    if cfo is None or fin.cf_end() != q:
        why_c = how_c if cfo is None else f"the latest cash flow ends {fin.cf_end()}, not {q}"
        parts.append(f"Years of operating cash to repay net debt: not computed ({why_c}).")
    elif lead_nd is None:
        parts.append("Years of operating cash to repay net debt: not computed (net debt not available).")
    elif lead_nd <= 0:
        parts.append(f"Years of operating cash to repay net debt: {NET_CASH}.")
    elif cfo <= 0:
        parts.append(f"Years of operating cash to repay net debt: cannot repay from operating cash this year (operating "
                     f"cash {_cr(cfo)}, {how_c}).")
    else:
        parts.append(f"Years of operating cash to repay net debt {lead_nd / cfo:.1f} (net debt {lead_view} / operating "
                     f"cash {_cr(cfo)}, {how_c}).")
    if cfo is not None and fin.cf_end() == q and cfo < 0 and lead_nd is not None and lead_nd > 0:
        checks.append(f"Check: operating cash is {_cr(cfo)} over the 12 months to {q} while net debt is "
                      f"{_cr(lead_nd)} ({lead_view}).")

    # ---- jewellers: gold stock is the main asset this debt funds
    facts = adj.facts_asof(ctx.lake, ctx.instrument_id, ctx.as_of)
    if adj.gold_series(facts):
        gold, miss = adj.gold_on(adj.gold_series(facts), [d])
        inv = fin.get(d, "I", "inventories")
        if not gold or cur is None or non is None or not inv:
            why_g = f"no verified gold on loan for {miss}" if not gold else "borrowings or inventories not filed"
            parts.append(f"Jeweller: (borrowings + gold on loan) / inventories: not computed ({why_g}).")
        else:
            parts.append(f"Jeweller: (borrowings + gold on loan) / inventories {(cur + non + gold[0]) / inv:.2f} ((borrowings "
                         f"{_cr(cur + non)} + gold on loan {_cr(gold[0])}) / inventories {_cr(inv)}, on {d}); gold "
                         "stock is the main asset funded by this debt.")

    # ---- stress
    if fc is not None and fc <= 0 and head is not None:
        parts.append("Stress: not applicable: no finance costs.")
    elif head is None or fc is None or ebitda is None or cur is None or non is None:
        parts.append("Stress: not computed (EBIT, EBITDA, finance costs or borrowings not available).")
    else:
        for case, fall, rate in STRESS:
            e_s = head * (1 - fall)
            ebitda_s = (ebitda - (ebit - head)) * (1 - fall)  # EBITDA on the same EBIT as the cover line
            fc_s = fc + rate * (cur + non)
            s = (f"Stress case {case} (EBITDA and EBIT down {fall:.0%}" +
                 (f", finance costs up {rate * 100:.0f} percentage points on total borrowings {_cr(cur + non)}: "
                  f"{_cr(fc_s)}" if rate else ", same finance costs") +
                 f"): interest cover {_x(e_s / fc_s)} ({head_name})")
            if lead_nd is None:
                s += "; net debt / EBITDA not computed"
            elif lead_nd <= 0:
                s += f"; net debt / EBITDA {NET_CASH}"
            elif ebitda_s <= 0:
                s += f"; net debt / EBITDA not meaningful (EBITDA {_cr(ebitda_s)})"
            else:
                s += f"; net debt / EBITDA {_x(lead_nd / ebitda_s)} ({lead_view})"
            parts.append(s + ".")
            feats[f"cr_stress_cover_{int(fall * 100)}"] = e_s / fc_s
            text = f"Check: in stress case 2 interest cover falls to {_x(e_s / fc_s)}, below {_x(lim['stress_cover_min'])}."
            if case == 2 and book.check("stress_cover_min", f"Interest cover in stress case 2 ({head_name})",
                                        e_s / fc_s, "below", "x", below(e_s / fc_s, lim["stress_cover_min"]), text):
                checks.append(text)

    # ---- change against a year ago
    d0 = fin.opening(d)
    if d0 is None or not views:
        parts.append("Change against a year ago: " + ("not loaded (no balance sheet a year earlier)." if d0 is None
                                                      else f"not computed ({why})."))
        gaps.append("credit: change against a year ago not loaded")
    else:
        two, why0 = views_on_two_dates(ctx, b, d, d0)
        cash0, _ = _cash(fin, d0)
        if not two or cash0 is None:
            parts.append(f"Change against a year ago: not computed ({why0 or f'cash not filed on {d0}'}).")
            gaps.append(f"credit: change against a year ago not computed ({why0 or f'cash not filed on {d0}'})")
        else:
            v, debt1, debt0 = two[-1]
            nd0, nd1 = debt0 - cash0, debt1 - cash
            s = (f"Change against a year ago, {v}: {_nd(nd0)} on {d0} and {_nd(nd1)} on {d}, a change of "
                 f"{'+' if nd1 >= nd0 else '-'}Rs {abs(nd1 - nd0) / CRORE:,.0f} crore in net debt")
            if nd0 > 0:
                s += f" ({nd1 / nd0 - 1:+.0%})"
                text = f"Check: net debt rose {nd1 / nd0 - 1:+.0%} in a year ({v}), above {lim['net_debt_rise_max']:.0%}."
                if book.check("net_debt_rise_max", f"Net debt change in a year ({v})", nd1 / nd0 - 1, "above",
                              "pct_signed", above(nd1 / nd0 - 1, lim["net_debt_rise_max"]), text):
                    checks.append(text)
            elif nd1 > 0:
                checks.append(f"Check: net debt went from net cash on {d0} to {_cr(nd1)} on {d} ({v}).")
            parts.append(s + ".")
            q0 = date(q.year - 1, q.month, q.day) if not (q.month == 2 and q.day == 29) else date(q.year - 1, 2, 28)
            e0 = _ebit(b, q0, [], with_other_income=realty)
            dep0, _ = fin.ttm(q0, "depreciation")
            fc0, _ = fin.ttm(q0, "finance_costs")
            if e0 is None or dep0 is None or fc0 is None:
                parts.append(f"Net debt / EBITDA and interest cover a year ago: not loaded (12 months to {q0} not "
                             "loaded).")
                gaps.append(f"credit: 12 months to {q0} not loaded; no change in net debt / EBITDA or interest cover")
            else:
                s = f"A year ago (12 months to {q0}): interest cover {_x(e0 / fc0)}" if fc0 > 0 else \
                    f"A year ago (12 months to {q0}): no finance costs"
                if nd0 > 0 and e0 + dep0 > 0:
                    s += f", net debt / EBITDA {_x(nd0 / (e0 + dep0))}"
                parts.append(s + " (reported EBIT).")

    # ---- from forensic_notes' verified rows
    ff = {k: r for k, r in facts.items() if k[0] in ("contingent_liabilities_total", "contingent_unquantified_matter")}
    if ff:
        fy = max(fy for (_, fy) in ff)
        r = ff.get(("contingent_liabilities_total", fy))
        if verified(r) and r["value"] is not None:
            base, how = base_value(fin, fy, "net worth")
            parts.append(f"Contingent liabilities {_cr(r['value'])} (page {r['page']}, FY{fy.year % 100:02d})" +
                         (f" = {r['value'] / base:.1%} of net worth ({how})." if base and base > 0 else
                          f"; share of net worth not computed ({how})."))
        u = ff.get(("contingent_unquantified_matter", fy))
        if verified(u) and u["value_text"] == "yes":
            parts.append(f"Contingent matter with no amount (page {u['page']}): {short_quote(u['quote'])}.")
    if realty:
        parts.append(REAL_ESTATE_NOTE)
    parts += list(dict.fromkeys(checks))
    parts.append(NOT_DONE)
    return book.attach(_report(ctx, ID, " ".join(parts), b, gaps, feats))
