"""Feed evaluation script (scripts/eval_feed.py, not part of the engine): field mapping, the Rs 1 crore and EPS
tolerances, missing never matched, restated note, borrowings sums, filing-day rule and the PASS rule. No network,
no lake: hand-made vendor replies and rows with round numbers."""

import importlib.util
from datetime import date, datetime, timezone, timedelta
from pathlib import Path

import pytest

_spec = importlib.util.spec_from_file_location("eval_feed", Path(__file__).resolve().parents[1] / "scripts" / "eval_feed.py")
ef = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(ef)

IST = timezone(timedelta(hours=5, minutes=30))
CR = 1e7


def period(pe="2026-09-30", start="2026-07-01", months=3, **over):
    p = {"period_end": pe, "period_start": start, "months": months, "statement_type": "consolidated",
         "filed_at": "2026-10-08T22:05:59+05:30", "first_available_at": "2026-10-21T10:32:54.000Z",
         "balance_sheet_as_of": pe, "balance_sheet_available": True,
         "income": {"revenue_from_operations": 1000 * CR, "other_income": 10 * CR, "total_expenses": 700 * CR,
                    "interest_expense": 5 * CR, "depreciation": 20 * CR, "pretax_income": 300 * CR,
                    "net_income": 225 * CR, "eps": 10.0},
         "cost_structure": {"current_tax": 80 * CR, "deferred_tax": -5 * CR},
         "balance_sheet": {"total_debt": 50 * CR, "cash": 40 * CR},
         "cash_flow": {"operating_cash_flow": 400 * CR, "capex": 30 * CR}}
    p.update(over)
    return p


def row(pe, pt, line, v, pub=datetime(2026, 10, 8, 9, 50, tzinfo=timezone.utc)):
    return {"period_end": date.fromisoformat(pe), "period_type": pt, "line_item": line, "value": v, "published_at": pub}


def test_field_map_and_tax_is_current_plus_deferred():
    p = period()
    assert ef.vendor_pl(p, "revenue") == 1000 * CR
    assert ef.vendor_pl(p, "finance_costs") == 5 * CR  # interest_expense
    assert ef.vendor_pl(p, "tax") == 75 * CR  # 80 + (-5)
    assert ef.vendor_pl(period(cost_structure={"current_tax": 80 * CR}), "tax") is None  # half a tax is not a tax
    assert ef.vendor_cf(p, "cfo") == 400 * CR and ef.vendor_cf(p, "dividends_paid") is None
    assert ef.vendor_bs(p, "borrowings") == 50 * CR


def test_half_year_must_be_six_months_from_april():
    assert ef.six_month_ytd(period(start="2026-04-01", months=6))
    assert not ef.six_month_ytd(period(start="2026-07-01", months=3))
    assert not ef.six_month_ytd(period(pe="2026-03-31", start="2025-10-01", months=6))  # second half, not year to date


def test_standalone_period_is_never_compared():
    vals, filed, notes = ef.vendor_lines({"Q": {"periods": [period(statement_type="standalone")]}})
    assert vals == {} and filed == {} and "not consolidated" in notes[("2026-09-30", "Q")]


def test_compare_tolerance_missing_and_restated():
    vendor = {("2026-09-30", "Q", "revenue"): 1000 * CR + 0.99 * CR,  # within 1 crore
              ("2026-09-30", "Q", "pbt"): 300 * CR + 1.01 * CR,  # just over
              ("2026-09-30", "Q", "eps_basic"): 10.01,  # within Rs 0.01
              ("2026-09-30", "Q", "tax"): None,  # not given
              ("2026-09-30", "Q", "net_profit"): 230 * CR}  # equals a later restatement
    first = {("2026-09-30", "Q", "revenue"): 1000 * CR, ("2026-09-30", "Q", "pbt"): 300 * CR,
             ("2026-09-30", "Q", "eps_basic"): 10.0, ("2026-09-30", "Q", "tax"): 75 * CR,
             ("2026-09-30", "Q", "net_profit"): 225 * CR, ("2026-09-30", "Q", "employee_cost"): 1.0}
    latest = dict(first) | {("2026-09-30", "Q", "net_profit"): 230 * CR}
    res = ef.compare(vendor, first, latest, {"Q": ef.PL_LINES})
    assert res["compared"] == 4 and res["matched"] == 2  # tax not compared; employee_cost not in the list
    assert res["vendor_missing"] == [("2026-09-30", "Q", "tax")]
    notes = {d[0][2]: d[3] for d in res["diffs"]}
    assert notes["pbt"] == "" and "restated" in notes["net_profit"]  # restated match is still a difference
    assert ef.compare({("2026-09-30", "Q", "eps_basic"): 10.02}, {("2026-09-30", "Q", "eps_basic"): 10.0}, {},
                      {"Q": ef.PL_LINES})["matched"] == 0


def test_our_lines_first_filed_wins_and_borrowings_need_every_part():
    early, late = datetime(2026, 10, 8, 9, 50, tzinfo=timezone.utc), datetime(2027, 1, 10, 9, 50, tzinfo=timezone.utc)
    rows = [row("2026-09-30", "Q", "revenue", 999 * CR, late), row("2026-09-30", "Q", "revenue", 1000 * CR, early),
            row("2026-09-30", "I", "borrowings_current", 20 * CR), row("2026-09-30", "I", "borrowings_noncurrent", 30 * CR),
            row("2026-03-31", "I", "borrowings_current", 20 * CR)]  # non-current missing: no sum
    first, latest, pub = ef.our_lines(rows, lender=False)
    assert first[("2026-09-30", "Q", "revenue")] == 1000 * CR and latest[("2026-09-30", "Q", "revenue")] == 999 * CR
    assert pub[("2026-09-30", "Q")] == early
    assert first[("2026-09-30", "I", "borrowings")] == 50 * CR
    assert ("2026-03-31", "I", "borrowings") not in first  # missing is never zero
    lender_rows = [row("2026-09-30", "I", p, 10 * CR) for p in ef.LENDER_BORROWINGS]
    assert ef.our_lines(lender_rows, lender=True)[0][("2026-09-30", "I", "borrowings")] == 40 * CR


def test_filing_day_is_india_time():
    ours = {("2026-09-30", "Q"): datetime(2026, 10, 8, 9, 50, tzinfo=timezone.utc),  # 15:20 IST
            ("2026-06-30", "Q"): datetime(2026, 7, 9, 18, 0, tzinfo=timezone.utc),  # 23:30 IST on 9 Jul
            ("2026-03-31", "Q"): datetime(2026, 4, 9, 10, 0, tzinfo=timezone.utc)}
    vendor = {("2026-09-30", "Q"): (datetime(2026, 10, 8, 22, 5, tzinfo=IST), None),
              ("2026-06-30", "Q"): (datetime(2026, 7, 10, 0, 30, tzinfo=IST), None)}  # next IST day
    got = {(d[0], d[1]): d[4] for d in ef.compare_filed(vendor, ours)}
    assert got == {("2026-09-30", "Q"): True, ("2026-06-30", "Q"): False, ("2026-03-31", "Q"): False}


def test_verdict_rule():
    ok_dates = [("p", "Q", None, None, True, None)]
    assert ef.verdict(100, 99, ok_dates).startswith("PASS")
    assert ef.verdict(341, 336, ok_dates).startswith("FAIL")  # 98.5%
    assert ef.verdict(100, 100, ok_dates + [("p", "H", None, None, False, None)]).startswith("FAIL")
    assert ef.verdict(0, 0, ok_dates).startswith("FAIL")


def test_segments_by_name_unnamed_counted_not_compared():
    q = period(segments=[{"name": "Retail", "segment_revenue": 600 * CR,
                          "segment_profit_before_tax_and_finance_costs": 60 * CR},
                         {"name": None, "segment_member": "ReportableSegments2Member", "segment_revenue": 400 * CR}])
    vseg = ef.vendor_segments({"Q": {"periods": [q]}})
    ours = {("2026-09-30", "Q", "revenue", "Retail"): 600 * CR, ("2026-09-30", "Q", "result", "Retail"): 62 * CR,
            ("2026-09-30", "Q", "revenue", "Others"): 400 * CR}
    res = ef.compare_segments(vseg, ours)
    assert res["compared"] == 2 and res["matched"] == 1 and res["unnamed"] == 1
    assert res["vendor_missing"] == [("2026-09-30", "Q", "revenue", "Others")]


def test_balance_sheet_from_two_replies_keeps_a_given_value():
    q = period(balance_sheet={"total_debt": None, "cash": 40 * CR})
    h = period(start="2026-04-01", months=6, balance_sheet={"total_debt": 50 * CR, "cash": 41 * CR})
    vals, _, notes = ef.vendor_lines({"Q": {"periods": [q]}, "H": {"periods": [h]}})
    assert vals[("2026-09-30", "I", "borrowings")] == 50 * CR  # a None first does not hide a later figure
    assert "two cash figures" in notes[("2026-09-30", "I")]
