"""credit (financial health) on the made-up filings of test_capital_allocation, with a June 2024 quarter added so FY25
finance costs are 4 x 20 = 80 (needed by the lease interest check, as in test_adjustments).

By hand, 12 months to Sep 2025 (every quarter the same): EBIT = 4 x (200 + 20 - 10) = 840; depreciation 4 x 30 = 120;
EBITDA 960; finance costs 80. Balance sheet Sep 2025: borrowings 500 + 100 = 600; cash 200 + 50 + 150 = 400; equity
3,000. Sep 2024: borrowings 500, cash 300. Lease payments over the 12 months 25; operating cash 800.
"""

from datetime import date, datetime, timezone

import pytest
import test_capital_allocation as tca
from test_adjustments import LEASES, Facts, f
from test_capital_allocation import AS_OF, ISIN, build
from test_core_profit import row as one_off

from smt.analysts.capital_allocation import capital_allocation
from smt.analysts.credit import LENDER_TEXT, NOT_DONE, credit, load_limits
from smt.analysts.equity_research import financial_trend
from smt.analysts.valuation import capital_returns, earnings_power, relative_valuation
from smt.data.adapter import ingest
from smt.review import consistency

SEP25, SEP24 = date(2025, 9, 30), date(2025 - 1, 9, 30)
CR = 1e7


@pytest.fixture
def make(tmp_path, monkeypatch):
    monkeypatch.setitem(tca.DATES, "jun24", ("2024-04-01", "2024-06-30", "2024-04-01", "2024-07-25", []))
    n = iter(range(100))

    def go(facts=(), **kw):
        sub = tmp_path / f"s{next(n)}"
        sub.mkdir()
        ctx = build(sub, **kw)
        if facts:
            ingest(Facts(list(facts)), ctx.lake)
        return ctx
    return go


def feat(ctx, name):
    got = ctx.store.get_feature_asof(ISIN, name, AS_OF)
    return None if got is None else got["value"]


def bs25(**v):
    return {"sep25": {"bs": list(v.items())}}


GOLD = [f("gold_on_loan", SEP25, 500)]


# ---------------------------------------------------------------- each ratio by hand, each debt view

def test_ratios_by_hand_in_each_debt_view(make):
    ctx = make(LEASES + GOLD, extra=bs25(Inventories=2000, CurrentAssets=1500, CurrentLiabilities=1000))
    r = credit(ctx)
    t = r.finding
    # before leases: 600 - 400 = 200; / 960 = 0.2x; / 3,000 = 0.07
    assert ("Before leases: net debt Rs 200 crore = debt Rs 600 crore - cash, bank balances and current investments "
            "Rs 400 crore, on 2025-09-30; net debt / EBITDA 0.2x; net debt / equity 0.07.") in t
    # including leases (FY25 lease liabilities 100 + 300 = 400): 1,000 - 400 = 600; 0.6x; 0.20
    assert ("Including leases: net debt Rs 600 crore = debt Rs 1,000 crore - cash, bank balances and current "
            "investments Rs 400 crore, on 2025-09-30; net debt / EBITDA 0.6x; net debt / equity 0.20.") in t
    # + gold on loan 500: 1,500 - 400 = 1,100; 1.1x; 0.37
    assert ("Including leases and gold on loan: net debt Rs 1,100 crore = debt Rs 1,500 crore - cash, bank balances "
            "and current investments Rs 400 crore, on 2025-09-30; net debt / EBITDA 1.1x; net debt / equity 0.37.") in t
    assert "Lead view: including leases and gold on loan." in t
    assert feat(ctx, "cr_net_debt_ebitda") == pytest.approx(1100 / 960)
    # 100 / 600 due within a year
    assert "Share of borrowings due within a year 16.7%" in t and feat(ctx, "cr_short_debt_share") == pytest.approx(1 / 6)
    # cover: 840 / 80 = 10.5x; 960 / 80 = 12.0x; fixed charge 960 / (80 + 25) = 9.1x
    assert ("Interest cover, 12 months to 2025-09-30: EBIT Rs 840 crore / finance costs Rs 80 crore = 10.5x; EBITDA "
            "Rs 960 crore / finance costs = 12.0x.") in t
    assert feat(ctx, "cr_interest_cover") == pytest.approx(10.5)
    assert "Fixed charge cover 9.1x (EBITDA / (finance costs + lease payments Rs 25 crore)" in t
    assert feat(ctx, "cr_fixed_charge_cover") == pytest.approx(960 / 105)
    # liquidity: 400 / 100 = 4.00; 1,500 / 1,000 = 1.50; 1,100 / 800 = 1.4 years
    assert "Cash / borrowings due within a year 4.00" in t and feat(ctx, "cr_cash_to_short_debt") == pytest.approx(4)
    assert "Current ratio 1.50 (current assets Rs 1,500 crore / current liabilities Rs 1,000 crore)." in t
    assert "Years of operating cash to repay net debt 1.4 (net debt including leases and gold on loan / operating " \
           "cash Rs 800 crore" in t
    # jeweller: (600 + 500) / 2,000 = 0.55
    assert ("Jeweller: (borrowings + gold on loan) / inventories 0.55 ((borrowings Rs 600 crore + gold on loan Rs 500 "
            "crore) / inventories Rs 2,000 crore, on 2025-09-30); gold stock is the main asset funded by this debt.") in t
    # stress 1: 672 / 80 = 8.4x; 1,100 / 768 = 1.4x. Stress 2: 588 / (80 + 2% x 600 = 92) = 6.4x; 1,100 / 672 = 1.6x
    assert ("Stress case 1 (EBITDA and EBIT down 20%, same finance costs): interest cover 8.4x (EBIT); net debt / "
            "EBITDA 1.4x (including leases and gold on loan).") in t
    assert ("Stress case 2 (EBITDA and EBIT down 30%, finance costs up 2 percentage points on total borrowings Rs 600 "
            "crore: Rs 92 crore): interest cover 6.4x (EBIT); net debt / EBITDA 1.6x (including leases and gold on "
            "loan).") in t
    assert feat(ctx, "cr_stress_cover_20") == pytest.approx(672 / 80)
    assert feat(ctx, "cr_stress_cover_30") == pytest.approx(588 / 92)
    # a year ago, capital_returns' rule for two dates (lease check on FY25, the latest year): FY24 leases 80 + 220 = 300
    # on Sep 24; gold only on Sep 25, so the view on both dates is "including leases": 500 + 300 - 300 = 500 -> 600, +20%
    assert ("Change against a year ago, including leases: net debt Rs 500 crore on 2024-09-30 and net debt Rs 600 crore "
            "on 2025-09-30, a change of +Rs 100 crore in net debt (+20%).") in t
    assert "Net debt / EBITDA and interest cover a year ago: not loaded (12 months to 2024-09-30 not loaded)." in t
    assert NOT_DONE in t and "Check:" not in t
    assert all(v.direction.value == "neutral" for v in r.views)


def test_net_cash_company(make):
    ctx = make(extra=bs25(CurrentInvestments=1000))  # cash 200 + 50 + 1,000 = 1,250 > borrowings 600
    t = credit(ctx).finding
    assert ("Before leases: net cash Rs 650 crore = cash, bank balances and current investments Rs 1,250 crore - debt "
            "Rs 600 crore, on 2025-09-30; net debt / EBITDA and net debt / equity: not applicable: net cash.") in t
    assert "Years of operating cash to repay net debt: not applicable: net cash." in t
    assert "net debt / EBITDA not applicable: net cash" in t  # stress cases
    assert feat(ctx, "cr_net_debt_ebitda") is None and "Check:" not in t


def test_negative_operating_cash(make):
    # 12 months: -1,000 + 700 - 300 = -600 while net debt is 200
    ctx = make(cf={"sep25": {"cfo": -1000, "net": -1318}})
    t = credit(ctx).finding
    assert "Years of operating cash to repay net debt: cannot repay from operating cash this year (operating cash " \
           "Rs -600 crore" in t
    assert ("Check: operating cash is Rs -600 crore over the 12 months to 2025-09-30 while net debt is Rs 200 crore "
            "(before leases).") in t


def test_cover_on_ebit_with_items_excluded_by_management_removed(make):
    # +40 inside operating profit in the Sep 25 quarter: EBIT 800, cover 800 / 80 = 10.0x, EBITDA 920 / 80 = 11.5x
    ctx = make([one_off(SEP25, 40, "management_excluded", "operating_profit", ref="gain")])
    t = credit(ctx).finding
    assert ("With items excluded by management removed (gain, +Rs 40 crore before tax): EBIT Rs 800 crore / finance "
            "costs = 10.0x; EBITDA Rs 920 crore / finance costs = 11.5x.") in t
    assert feat(ctx, "cr_interest_cover_clean") == pytest.approx(10.0)
    assert feat(ctx, "cr_interest_cover") == pytest.approx(10.5)
    assert "interest cover 8.0x (EBIT with items excluded by management removed)" in t  # stress 1: 640 / 80
    # the same cleaned EBIT as capital_returns
    capital_returns(ctx)
    assert feat(ctx, "val_ebit_ex_items") == pytest.approx(800 * CR)


# ---------------------------------------------------------------- Check lines, just inside and just outside

@pytest.mark.parametrize("fc, fires", [(95, False), (96, True)])
def test_interest_cover_below_three(make, fc, fires):
    # EBIT per quarter = 200 + fc - 10: fc 95 gives 285 / 95 = 3.0x exactly; fc 96 gives 286 / 96 = 2.98x
    ctx = make(extra={k: {"facts": [("FinanceCosts", fc)]} for k in tca.DATES})
    t = credit(ctx).finding
    assert ("Check: interest cover is" in t and "(EBIT), below 3.0x." in t) == fires


@pytest.mark.parametrize("non, fires", [(3180, False), (3181, True)])
def test_net_debt_above_three_times_ebitda(make, non, fires):
    # debt non + 100 - cash 400: 2,880 / 960 = 3.0x exactly; 2,881 is above
    t = credit(make(extra=bs25(BorrowingsNoncurrent=non))).finding
    assert ("Check: net debt is" in t and "EBITDA (before leases), above 3.0x." in t) == fires


@pytest.mark.parametrize("cur, fires", [(800, False), (801, True)])
def test_cash_below_half_of_short_debt(make, cur, fires):
    t = credit(make(extra=bs25(BorrowingsCurrent=cur))).finding  # cash 400
    assert ("Check: cash is" in t and "times borrowings due within a year, below 0.50." in t) == fires


@pytest.mark.parametrize("cur, fires", [(200, False), (201, True)])
def test_net_debt_up_more_than_half(make, cur, fires):
    # Sep 24 net debt 200; Sep 25 500 + cur - 400: 300 is +50% exactly, 301 is above
    t = credit(make(extra=bs25(BorrowingsCurrent=cur))).finding
    assert ("Check: net debt rose" in t and "in a year (before leases), above 50%." in t) == fires


@pytest.mark.parametrize("non, fires", [(15500, False), (15501, True)])
def test_stress_case_two_cover_below_one_and_a_half(make, non, fires):
    # 588 / (80 + 2% x total borrowings): 15,600 gives 588 / 392 = 1.5x exactly
    t = credit(make(extra=bs25(BorrowingsNoncurrent=non))).finding
    assert ("Check: in stress case 2 interest cover falls to" in t) == fires


def test_net_debt_from_net_cash_gives_a_check(make):
    ctx = make(extra={"sep24": {"bs": [("CurrentInvestments", 1000)]}})  # Sep 24: 500 - 1,150 = net cash
    assert "Check: net debt went from net cash on 2024-09-30 to Rs 200 crore on 2025-09-30 (before leases)." in \
        credit(ctx).finding


# ---------------------------------------------------------------- lender, real estate, missing, consistency

def test_lender_path(make):
    lend = {k: {"facts": [("InterestEarned", 900), ("ImpairmentOnFinancialInstruments", 25)], "bs": [("Loans", 4000)]}
            for k in tca.DATES}
    ctx = make(extra=lend)
    r = credit(ctx)
    assert r.finding == LENDER_TEXT
    assert LENDER_TEXT == "Credit: not applicable: debt is a lender's raw material (bank playbook to come)."
    assert feat(ctx, "cr_interest_cover") is None


def test_real_estate_note(make):
    t = credit(make(segments="Real Estate")).finding
    assert "Real estate: profit and cash are lumpy" in t
    assert "(real estate: EBIT and EBITDA including other income, the lead view there; other income may include " \
           "interest from joint ventures and project partners, not verified)" in t
    # real estate keeps other income in EBIT (the lead view there): 840 + 40 = 880 / 80 = 11.0x
    assert "EBIT Rs 880 crore / finance costs Rs 80 crore = 11.0x" in t


def test_a_missing_item_is_not_computed(make):
    ctx = make()  # no current assets or liabilities filed
    r = credit(ctx)
    assert "Current ratio: not computed (current assets or current liabilities not filed)." in r.finding
    assert feat(ctx, "cr_current_ratio") is None
    assert any("current ratio not computed" in g for g in r.could_not_check)


def test_figures_under_existing_labels_equal_the_other_analysts(make):
    ctx = make(LEASES + GOLD, extra=bs25(Inventories=2000))
    reports = [financial_trend(ctx), earnings_power(ctx), capital_allocation(ctx), credit(ctx),
               capital_returns(ctx), relative_valuation(ctx)]
    checks = consistency(reports)
    assert checks and all(c.status == "pass" for c in checks)
    names = {c.name for c in checks}
    assert "consistency: borrowings on 2025-09-30" in names
    assert "consistency: net debt before leases on 2025-09-30" in names
    rv = next(r for r in reports if r.analyst_id == "relative_valuation").finding
    assert "operating EBITDA Rs 960 crore" in rv and "EBITDA Rs 960 crore / finance costs" in reports[3].finding
    assert feat(ctx, "val_ebit_ttm") == pytest.approx(840 * CR) and "EBIT Rs 840 crore / finance costs" in reports[3].finding


def test_only_data_known_at_the_close(make):
    ctx = make(GOLD)
    from smt.analysts.base import AnalystContext
    from smt.store import FeatureStore
    early = AnalystContext(symbol="X", as_of=date(2025, 10, 24), store=FeatureStore(), lake=ctx.lake, instrument_id=ISIN)
    t = credit(early).finding  # the Sep 25 filing comes out on 25 Oct
    assert "2025-09-30" not in t and "12 months to 2025-06-30" in t


def test_limits_file():
    doc = load_limits()
    assert doc["version"] == "2026-12-09" and doc["label"] == "starting values, judgement not measured"
    assert doc["limits"] == {"interest_cover_min": 3.0, "net_debt_ebitda_max": 3.0, "cash_to_short_debt_min": 0.5,
                             "net_debt_rise_max": 0.5, "stress_cover_min": 1.5}


def test_page_financial_health_rows():
    from smt.report import GROUPS
    assert GROUPS.index("Financial health") == GROUPS.index("Where the cash went") + 1


def test_net_cash_a_year_ago_is_printed_as_net_cash(make):
    t = credit(make(extra={"sep24": {"bs": [("CurrentInvestments", 1000)]}})).finding
    assert ("Change against a year ago, before leases: net cash Rs 700 crore on 2024-09-30 and net debt Rs 200 crore on "
            "2025-09-30, a change of +Rs 900 crore in net debt.") in t


def test_no_finance_costs(make):
    ctx = make(extra={k: {"facts": [("FinanceCosts", 0)]} for k in tca.DATES})
    t = credit(ctx).finding
    assert "Interest cover: not applicable: no finance costs in the 12 months to 2025-09-30." in t
    assert "Fixed charge cover: not computed (no finance costs" in t and "Stress: not applicable: no finance costs." in t


def test_page_rows_show_the_analysts_own_reason(make):
    from smt.report import NA, build_page
    ctx = make(extra=bs25(CurrentInvestments=1000))  # net cash
    r = credit(ctx)
    page = build_page({"verdict": _verdict(), "instrument_id": ISIN, "as_of": AS_OF, "symbol": "X", "reports": [r]},
                      ctx.store, "test")
    rows = {x.label: x.value for x in page.rows if x.group == "Financial health"}
    assert rows["Net debt / EBITDA (lead debt view)"] == f"{NA} (not applicable: net cash)"
    assert rows["Interest cover (EBIT / finance costs)"] == "10.5x"
    assert rows["Current ratio"] == f"{NA} (not computed (current assets or current liabilities not filed))"
    assert any(n.startswith("Stress case 2") for n in page.notes["Financial health"])


def _verdict():
    from smt.schema import Verdict
    return Verdict.model_construct(horizons=[], stock_type="general", not_checked=[], weights_version=None,
                                   refused_reason=None, data_grade=type("G", (), {"value": "A"})(), price_grade=None,
                                   fundamentals_grade=None, grade_reasons=[])
