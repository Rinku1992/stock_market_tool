"""capital_allocation on small made-up filings (same structure as real NSE integrated filings, round numbers in crore).

Five filings as in test_valuation: Sep 2024 (half-year cash flow + balance sheet), Dec 2024, Mar 2025 (full-year cash
flow), Jun 2025, Sep 2025 (half-year cash flow + balance sheet). Every quarter: owners' profit 140, 10 crore shares
(paid-up 100 / face 10). Cash flow statements (year to date, crore; payments as filed, positive):

                      H1 FY25 (Sep 24)   FY25 (Mar 25)   H1 FY26 (Sep 25)   12 months to Sep 25 (H1 + FY - H1 a year ago)
operating cash              300               700              400             800
capex (PPE)                 100               250              150             300
purchase of investments      50               100               70             120
sale of investments          30                60               40              70
acquisitions                  0                 0              100             100
dividends                    50                80               60              90
buybacks                      0                20               10              30
borrowings raised            40               100               80             140
debt repaid                  20                60               30              70
lease payments               10                20               15              25
interest paid (financing)     5                10                8              13
shares issued                 0                 0                5               5
investing total            -120              -290             -280            -450
financing total             -45               -90              -38             -83
net change in cash          135               320               82             267
"""

from datetime import date
from types import SimpleNamespace

import pytest
from test_results_xbrl import CR, _xbrl
from test_valuation import BS_MAR25, BS_SEP24, BS_SEP25, FACE, QUARTER, _price

from smt.analysts.base import AnalystContext
from smt.analysts.capital_allocation import (NET_CHANGE, NOT_DONE, Window, capital_allocation, load_limits,
                                             share_lines, statement_check, window_lines)
from smt.analysts.valuation import Fin, earnings_power, relative_valuation
from smt.data.adapter import ingest
from smt.data.lake import Lake
from smt.review import consistency
from smt.sources.nse_results import NseResultsSegmentsFile, NseResultsXbrlFile
from smt.store import FeatureStore

ISIN = "INE002A01018"
AS_OF = date(2025, 11, 28)
TAG = {"cfo": "CashFlowsFromUsedInOperatingActivities", "cfi": "CashFlowsFromUsedInInvestingActivities",
       "cff": "CashFlowsFromUsedInFinancingActivities",
       "capex": "PurchaseOfPropertyPlantAndEquipmentClassifiedAsInvestingActivities",
       "buy_inv": "OtherCashPaymentsToAcquireEquityOrDebtInstrumentsOfOtherEntitiesClassifiedAsInvestingActivities",
       "sell_inv": "OtherCashReceiptsFromSalesOfEquityOrDebtInstrumentsOfOtherEntitiesClassifiedAsInvestingActivities",
       "acq": "CashFlowsUsedInObtainingControlOfSubsidiariesOrOtherBusinessesClassifiedAsInvestingActivities",
       "div": "DividendsPaidClassifiedAsFinancingActivities", "bb": "PaymentsToAcquireOrRedeemEntitysShares",
       "raised": "ProceedsFromBorrowingsClassifiedAsFinancingActivities",
       "repaid": "RepaymentsOfBorrowingsClassifiedAsFinancingActivities",
       "lease": "PaymentsOfLeaseLiabilitiesClassifiedAsFinancingActivities",
       "interest": "InterestPaidClassifiedAsFinancingActivities",
       "shares": "ProceedsFromIssuingSharesClassifiedAsFinancingActivities",
       "net": NET_CHANGE.removeprefix("xbrl:")}
CF = {
    "sep24": dict(cfo=300, capex=100, buy_inv=50, sell_inv=30, acq=0, div=50, bb=0, raised=40, repaid=20, lease=10,
                  interest=5, shares=0, cfi=-120, cff=-45, net=135),
    "mar25": dict(cfo=700, capex=250, buy_inv=100, sell_inv=60, acq=0, div=80, bb=20, raised=100, repaid=60, lease=20,
                  interest=10, shares=0, cfi=-290, cff=-90, net=320),
    "sep25": dict(cfo=400, capex=150, buy_inv=70, sell_inv=40, acq=100, div=60, bb=10, raised=80, repaid=30, lease=15,
                  interest=8, shares=5, cfi=-280, cff=-38, net=82),
}
DATES = {"sep24": ("2024-07-01", "2024-09-30", "2024-04-01", "2024-10-25", BS_SEP24),
         "dec24": ("2024-10-01", "2024-12-31", "2024-04-01", "2025-01-25", []),
         "mar25": ("2025-01-01", "2025-03-31", "2024-04-01", "2025-04-25", BS_MAR25),
         "jun25": ("2025-04-01", "2025-06-30", "2025-04-01", "2025-07-25", []),
         "sep25": ("2025-07-01", "2025-09-30", "2025-04-01", "2025-10-25", BS_SEP25)}


def build(tmp_path, cf=None, drop=(), extra=None, segments=None):
    """cf: {filing: {key: value}} replaces cash flow values; drop: cash flow keys not filed at all."""
    lake = Lake(tmp_path / "lake")
    for name, (qs, qe, fy, board, bs) in DATES.items():
        facts = dict(QUARTER)
        facts[FACE[0]] = FACE[1]
        for k, v in (extra or {}).get(name, {}).get("facts", []):
            facts[k] = v
        bsd = dict(bs)
        for k, v in (extra or {}).get(name, {}).get("bs", []):
            bsd[k] = v
        flows = {**CF.get(name, {}), **(cf or {}).get(name, {})}
        cf_ytd = [(TAG[k], v) for k, v in flows.items() if k not in drop]
        x = _xbrl(q=(qs, qe), ytd_dates=(fy, qe), fy=fy, board=(board, "18:00:00"), facts=list(facts.items()),
                  bs=list(bsd.items()), cf_ytd=cf_ytd, ytd=[(FACE[0], FACE[1])])
        if segments:
            x = x.decode().replace("</xbrli:xbrl>", (
                '<xbrli:context id="Seg"><xbrli:entity><xbrli:identifier scheme="x">1</xbrli:identifier>'
                '<xbrli:segment><t:L xmlns:t="t">1</t:L></xbrli:segment></xbrli:entity><xbrli:period>'
                f'<xbrli:startDate>{qs}</xbrli:startDate><xbrli:endDate>{qe}</xbrli:endDate></xbrli:period></xbrli:context>'
                f'<f:DescriptionOfReportableSegment contextRef="Seg">{segments}</f:DescriptionOfReportableSegment>'
                '</xbrli:xbrl>')).encode()
        f = tmp_path / f"{name}.xml"
        f.write_bytes(x)
        ingest(NseResultsXbrlFile(f), lake)
        if segments:
            ingest(NseResultsSegmentsFile(f), lake)
    _price(lake)
    return AnalystContext(symbol="X", as_of=AS_OF, store=FeatureStore(), lake=lake, instrument_id=ISIN)


def feat(ctx, name):
    got = ctx.store.get_feature_asof(ISIN, name, AS_OF)
    return None if got is None else got["value"]


LIM = load_limits()["limits"]


# ---------------------------------------------------------------- sources and uses by hand

def test_sources_and_uses_by_hand(tmp_path):
    ctx = build(tmp_path)
    r = capital_allocation(ctx)
    f = r.finding
    assert ("half year to 2025-09-30: adds up (400 - 280 - 38 = 82 against 82 filed); year to 2025-03-31: adds up "
            "(700 - 290 - 90 = 320 against 320 filed); half year to 2024-09-30: adds up (300 - 120 - 45 = 135 against "
            "135 filed)") in f
    # 12 months: operating cash 800, owners' profit 4 x 140 = 560
    assert ("Sources, 12 months to 2025-09-30: operating cash Rs 800 crore (142.9% of owners' profit); borrowings raised "
            "Rs 140 crore (17.5% of operating cash, 25.0% of owners' profit); shares issued Rs 5 crore (0.6% of "
            "operating cash, 0.9% of owners' profit); sale of investments Rs 70 crore (8.8% of operating cash, 12.5% "
            "of owners' profit).") in f
    assert ("Uses, 12 months to 2025-09-30: capex Rs 300 crore (37.5% of operating cash, 53.6% of owners' profit); "
            "acquisitions Rs 100 crore (12.5% of operating cash, 17.9% of owners' profit); purchase of investments "
            "Rs 120 crore (15.0% of operating cash, 21.4% of owners' profit); dividends Rs 90 crore (11.2% of operating "
            "cash, 16.1% of owners' profit); buybacks Rs 30 crore (3.8% of operating cash, 5.4% of owners' profit); "
            "debt repaid Rs 70 crore (8.8% of operating cash, 12.5% of owners' profit); lease payments Rs 25 crore "
            "(3.1% of operating cash, 4.5% of owners' profit); interest paid Rs 13 crore (1.6% of operating cash, 2.3% "
            "of owners' profit).") in f
    # investing -450 = sale 70 - capex 300 - acquisitions 100 - purchase 120: nothing left; financing -83 likewise
    assert ("Not itemised, 12 months to 2025-09-30: other investing flows +Rs 0 crore, other financing flows +Rs 0 "
            "crore") in f
    # free cash flow 800 - 300 = 500 (earnings_power's figure); after leases 500 - 25 = 475
    assert ("Free cash flow, 12 months to 2025-09-30: free cash flow Rs 500 crore (operating cash - capex, as "
            "earnings_power); free cash flow after lease payments Rs 475 crore (- lease payments Rs 25 crore).") in f
    # payout (90 + 30) / 560 = 21.4%, / 500 = 24.0%
    assert ("Payout, 12 months to 2025-09-30: dividends + buybacks Rs 120 crore: 21.4% of owners' profit Rs 560 "
            "crore; 24.0% of free cash flow.") in f
    assert "Net new borrowing, 12 months to 2025-09-30: +Rs 70 crore (raised Rs 140 crore - repaid Rs 70 crore) = " \
           "+8.8% of operating cash." in f
    assert ("Share count, 12 months to 2025-09-30: 10.00 crore shares from the filing for 2025-09-30 against 10.00 "
            "crore on 2024-09-30, change +0.0%") in f
    # net debt: Sep 24 borrowings 500 - cash 300 = 200; Sep 25 600 - 400 = 200
    assert ("Before leases: net debt Rs 200 crore on 2024-09-30 and net debt Rs 200 crore on 2025-09-30, a change of "
            "+Rs 0 crore.") in f
    # the last full year, printed apart: free cash flow 700 - 250 = 450; payout (80 + 20) / 450 = 22.2%. Owners' profit
    # for the year to Mar 25 needs the Jun 24 quarter, which is not loaded (and no full-year figure): not computed
    assert "Free cash flow, year to 2025-03-31: free cash flow Rs 450 crore" in f
    assert ("Payout, year to 2025-03-31: dividends + buybacks Rs 100 crore: share of owners' profit not computed (not "
            "available); 22.2% of free cash flow.") in f
    assert "Shares, year to 2025-03-31: owners' profit is not available, so no share of it is computed." in f
    assert any(g.startswith("owners' profit, year to 2025-03-31: quarter(s) 2024-06-30") for g in
               capital_allocation(ctx).could_not_check)
    assert "Net debt change, year to 2025-03-31: not computed (balance sheet a year earlier not loaded)." in f
    assert NOT_DONE in f and "Check:" not in f
    assert all(v.direction.value == "neutral" for v in r.views)
    assert feat(ctx, "ca_payout_to_profit") == pytest.approx(120 / 560)
    assert feat(ctx, "ca_payout_to_fcf") == pytest.approx(120 / 500)
    assert feat(ctx, "ca_net_borrowing_to_ocf") == pytest.approx(70 / 800)
    assert feat(ctx, "ca_share_count_change") == pytest.approx(0.0)
    assert feat(ctx, "ca_fcf_after_leases") == pytest.approx(475 * CR)


def test_free_cash_flow_equals_earnings_power_and_consistency_passes(tmp_path):
    ctx = build(tmp_path)
    reports = [earnings_power(ctx), capital_allocation(ctx), relative_valuation(ctx)]
    assert "free cash flow Rs 500 crore" in reports[0].finding
    checks = {c.name: c for c in consistency(reports)}
    fcf = checks["consistency: free cash flow 12 months on 2025-09-30"]
    assert fcf.status == "pass" and "capital_allocation 500" in fcf.text and "earnings_power 500" in fcf.text
    assert all(c.status == "pass" for c in checks.values())


def test_a_statement_that_does_not_add_up_is_not_used(tmp_path):
    # Mar 25: 700 - 290 - 90 = 320, but 322 is filed (2 crore off): the 12 months and the full year are not used
    ctx = build(tmp_path, cf={"mar25": {"net": 322}})
    f = capital_allocation(ctx).finding
    assert ("year to 2025-03-31: does not add up (700 - 290 - 90 = 320 against 322 filed, difference -2.00 crore); "
            "not used") in f
    assert "12 months to 2025-09-30: not computed (year to 2025-03-31: does not add up" in f
    assert "Sources," not in f and "Payout," not in f
    assert feat(ctx, "ca_payout_to_fcf") is None and feat(ctx, "ca_fcf_after_leases") is None


def test_statement_check_tolerance_is_one_crore():
    def fin(net):
        rows = [{"period_end": date(2025, 3, 31), "period_type": "A", "line_item": k, "value": v * CR}
                for k, v in (("cfo", 700), ("cfi", -290), ("cff", -90), (NET_CHANGE, net))]
        return Fin(rows, "consolidated")
    assert statement_check(fin(321), date(2025, 3, 31), "A")[0]  # 1 crore off: inside
    assert not statement_check(fin(321.01), date(2025, 3, 31), "A")[0]
    ok, why = statement_check(Fin([r for r in fin(320).rows if r["line_item"] != NET_CHANGE], "c"), date(2025, 3, 31), "A")
    assert not ok and why == "year to 2025-03-31: net change in cash not filed, so the statement cannot be checked; not used"


# ---------------------------------------------------------------- Check lines, each just inside and just outside

def window(**v):
    base = {"operating cash": 100 * CR, "borrowings raised": 0.0, "shares issued": 0.0, "sale of investments": 0.0,
            "capex": 0.0, "acquisitions": 0.0, "purchase of investments": 0.0, "dividends": 0.0, "buybacks": 0.0,
            "debt repaid": 0.0, "lease payments": 0.0, "interest paid": 0.0, "investing total": 0.0,
            "financing total": 0.0, "interest in operating": 0.0}
    base.update({k.replace("_", " "): (x * CR if x is not None else None) for k, x in v.items()})
    return Window("12 months to 2025-09-30", date(2025, 9, 30), [(date(2025, 9, 30), "H")], [1], base)


def run(w, profit=1000):
    checks, feats, gaps = [], {}, []
    lines = window_lines(w, profit * CR if profit is not None else None, LIM, checks, feats, gaps)
    return " ".join(lines), checks, feats, gaps


@pytest.mark.parametrize("paid, fires", [(100, False), (101, True)])
def test_payout_above_free_cash_flow(paid, fires):
    # free cash flow 150 - 50 = 100; payout 100 = 100% (not above), 101 = 101%
    _, checks, feats, _ = run(window(operating_cash=150, capex=50, dividends=paid))
    assert any("of free cash flow in the 12 months to 2025-09-30, above 100%" in c for c in checks) == fires
    assert feats["ca_payout_to_fcf"] == pytest.approx(paid / 100)


def test_dividend_paid_while_free_cash_flow_is_negative():
    text, checks, feats, _ = run(window(operating_cash=50, capex=100, dividends=10))
    assert ("Check: dividends and buybacks of Rs 10 crore were paid in the 12 months to 2025-09-30 while free cash flow "
            "was Rs -50 crore.") in checks
    assert "share of free cash flow not computed (free cash flow is zero or negative)" in text
    assert "ca_payout_to_fcf" not in feats
    _, checks, _, _ = run(window(operating_cash=50, capex=100, dividends=0))
    assert not checks  # nothing paid: no Check


@pytest.mark.parametrize("raised, fires", [(100, False), (101, True)])
def test_net_new_borrowing_above_operating_cash(raised, fires):
    _, checks, feats, _ = run(window(borrowings_raised=raised))
    assert any("net new borrowing was" in c and "above 100%" in c for c in checks) == fires
    assert feats["ca_net_borrowing_to_ocf"] == pytest.approx(raised / 100)


def test_net_new_borrowing_with_negative_operating_cash():
    _, checks, feats, _ = run(window(operating_cash=-20, borrowings_raised=5))
    assert ("Check: net new borrowing of Rs 5 crore in the 12 months to 2025-09-30 while operating cash was Rs -20 crore "
            "(zero or negative).") in checks
    assert "ca_net_borrowing_to_ocf" not in feats


@pytest.mark.parametrize("acq, fires", [(25, False), (26, True)])
def test_acquisitions_above_a_quarter_of_operating_cash(acq, fires):
    _, checks, _, _ = run(window(acquisitions=acq))
    assert any("acquisitions were" in c and "above 25%" in c for c in checks) == fires


def counts_fin(n0, n1, face1=10):
    """Share counts: paid-up n0 at Sep 24 and n1 at Sep 25 (crore of rupees), face value 10 (face1 at Sep 25)."""
    rows = []
    for d, pu, fv in ((date(2024, 9, 30), n0, 10), (date(2025, 9, 30), n1, face1)):
        rows += [{"period_end": d, "period_type": "Q", "line_item": "paid_up_capital", "value": pu * CR},
                 {"period_end": d, "period_type": "Q", "line_item": "face_value", "value": fv}]
    return SimpleNamespace(fin=Fin(rows, "consolidated"))


@pytest.mark.parametrize("n1, fires", [(102, False), (102.1, True)])
def test_share_count_rise_above_two_percent(n1, fires):
    checks, feats, gaps = [], {}, []
    text = share_lines(counts_fin(100, n1), window(), LIM, checks, feats, gaps)
    assert f"change {n1 / 100 - 1:+.1%}" in text
    assert any("share count rose" in c and "above 2%" in c for c in checks) == fires


def test_share_count_with_a_suspected_split_is_not_computed():
    checks, feats, gaps = [], {}, []
    text = share_lines(counts_fin(100, 100, face1=2), window(), LIM, checks, feats, gaps)  # 10 -> 50 crore shares
    assert text.startswith("Share count, 12 months to 2025-09-30: not computed (share count changed +400% between "
                           "2024-09-30 and 2025-09-30: likely a split or bonus")
    assert not checks and "ca_share_count_change" not in feats


# ---------------------------------------------------------------- missing items, lender, real estate

def test_a_missing_item_is_not_filed_never_zero(tmp_path):
    ctx = build(tmp_path, drop=("lease", "bb"))
    f = capital_allocation(ctx).finding
    assert "lease payments not filed" in f and "buybacks not filed" in f
    assert "after lease payments: not computed (lease payments not filed)" in f
    assert "Payout, 12 months to 2025-09-30: not computed (dividends or buybacks not filed)." in f
    assert "other financing flows not computed (a line is not filed)" in f
    assert feat(ctx, "ca_fcf_after_leases") is None and feat(ctx, "ca_payout_to_profit") is None
    assert feat(ctx, "ca_net_borrowing_to_ocf") == pytest.approx(70 / 800)  # the rest still computed


def test_lender_gets_dividends_buybacks_and_share_count_only(tmp_path):
    lend = {k: {"facts": [("InterestEarned", 900), ("ImpairmentOnFinancialInstruments", 25)], "bs": [("Loans", 4000)]}
            for k in DATES}
    # borrowing far above operating cash: no Check for a lender
    ctx = build(tmp_path, extra=lend, cf={"sep25": {"raised": 5000, "cff": 4882, "net": 5002}})
    f = capital_allocation(ctx).finding
    assert "Lender: dividends, buybacks and share count only." in f
    assert "Dividends and buybacks, 12 months to 2025-09-30: dividends Rs 90 crore; buybacks Rs 30 crore." in f
    assert "Share count, 12 months to 2025-09-30: 10.00 crore shares" in f
    assert "Sources," not in f and "Free cash flow," not in f and "Net new borrowing" not in f and "Check:" not in f
    assert feat(ctx, "ca_share_count_change") == pytest.approx(0.0)
    assert feat(ctx, "ca_payout_to_profit") is None and feat(ctx, "ca_net_borrowing_to_ocf") is None


def test_real_estate_gets_everything_and_a_lumpy_note(tmp_path):
    f = capital_allocation(build(tmp_path, segments="Real Estate")).finding
    assert "Sources, 12 months to 2025-09-30" in f and "Free cash flow, 12 months to 2025-09-30" in f
    assert "Real estate: cash flows are lumpy" in f


def test_odd_negative_gross_line_is_printed_as_it_is(tmp_path):
    # the half year a year ago filed purchase of investments 50, the full year 0 (TCS FY26 pattern): 12 months -50
    ctx = build(tmp_path, cf={"mar25": {"buy_inv": 0, "cfi": -190, "net": 420}})
    r = capital_allocation(ctx)
    assert "purchase of investments Rs 20 crore" in r.finding  # 70 + 0 - 50
    (tmp_path / "b").mkdir()
    ctx2 = build(tmp_path / "b", cf={"mar25": {"buy_inv": 0, "cfi": -190, "net": 420},
                                     "sep25": {"buy_inv": 0, "cfi": -210, "net": 152}})
    r2 = capital_allocation(ctx2)
    assert "purchase of investments Rs -50 crore" in r2.finding
    assert ("Odd numbers, 12 months to 2025-09-30: purchase of investments below zero: the half year a year earlier "
            "filed more than the full year that contains it") in r2.finding and "not verified" in r2.finding


def test_only_filings_known_at_the_close_are_used(tmp_path):
    ctx = build(tmp_path)
    early = AnalystContext(symbol="X", as_of=date(2025, 10, 24), store=FeatureStore(), lake=ctx.lake, instrument_id=ISIN)
    f = capital_allocation(early).finding  # the Sep 25 filing comes out on 25 Oct: the latest is the year to Mar 25
    assert "Sources, year to 2025-03-31" in f and "2025-09-30" not in f


def test_limits_file():
    doc = load_limits()
    assert doc["version"] == "2026-12-09" and doc["label"] == "starting values, judgement not measured"
    assert doc["limits"] == {"payout_to_fcf": 1.0, "net_borrowing_to_ocf": 1.0, "share_count_rise": 0.02,
                             "acquisitions_to_ocf": 0.25}


def test_page_where_the_cash_went_table(tmp_path):
    from smt.report import GROUPS, cash_table
    assert GROUPS.index("Where the cash went") == GROUPS.index("Cash") + 1
    f = capital_allocation(build(tmp_path)).finding
    tables = cash_table(f)
    assert [t[0][0] for t in tables] == ["Where the cash went (12 months to 2025-09-30)",
                                         "Where the cash went (year to 2025-03-31)"]
    head, rows = tables[0]
    assert head[1:] == ["Line", "Amount", "Share of operating cash", "Share of owners' profit"]
    assert rows[0] == ["Sources", "operating cash", "Rs 800 crore", "-", "142.9%"]
    assert ["Uses", "capex", "Rs 300 crore", "37.5%", "53.6%"] in rows and len(rows) == 12
    assert cash_table("Lender: dividends, buybacks and share count only.") == []


def test_consistency_with_a_full_year_and_intangibles_capex(tmp_path):
    # red team (9 Dec 2026): with a full year as the latest statement and intangibles capex, financial_trend's PPE-only
    # figure must not be printed as "free cash flow"
    from smt.analysts.equity_research import financial_trend
    ctx = build(tmp_path, cf={"mar25": {"cfo": 700}})
    early = AnalystContext(symbol="X", as_of=date(2025, 10, 24), store=FeatureStore(), lake=ctx.lake, instrument_id=ISIN)
    reports = [financial_trend(early), earnings_power(early), capital_allocation(early), relative_valuation(early)]
    assert "operating cash less that capex" in reports[0].finding and "free cash flow Rs" not in reports[0].finding
    assert all(c.status == "pass" for c in consistency(reports))


def test_a_part_not_filed_in_every_statement_is_said():
    fin_rows = []
    for (d, pt), (cfo, ppe, intang) in {(date(2025, 9, 30), "H"): (400, 150, 10), (date(2025, 3, 31), "A"): (700, 250, None),
                                        (date(2024, 9, 30), "H"): (300, 100, 5)}.items():
        for k, v in (("cfo", cfo), ("capex", ppe), ("capex_intangibles", intang)):
            if v is not None:
                fin_rows.append({"period_end": d, "period_type": pt, "line_item": k, "value": v * CR})
    from smt.analysts.capital_allocation import window_value
    w = Window("12 months to 2025-09-30", date(2025, 9, 30), [(date(2025, 9, 30), "H"), (date(2025, 3, 31), "A"),
                                                              (date(2024, 9, 30), "H")], [1, 1, -1])
    left = []
    assert window_value(Fin(fin_rows, "c"), w, ["capex", "capex_intangibles"], left) == 300 * CR
    assert left == ["capex_intangibles"]
    w2 = window(); w2.left_out = {"capex": ["capex_intangibles"]}
    text, _, _, gaps = run(w2)
    assert "Part not filed, 12 months to 2025-09-30: capex leaves out capex_intangibles" in text and "not verified" in text
