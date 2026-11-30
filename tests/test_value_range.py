"""Value range (valuation question 5): what-if value per share under stated assumptions. Same made-up filings
and inputs as test_implied_growth (cost of equity 9.8% / 11.0% / 12.2%; NOPAT0 630, ROIC 21.0%; debt Sep 2025
600, minority interest 200, cash 400; 10 crore shares; close Rs 280; owners' equity 2,800).

By hand at 0% growth: model EV = NOPAT / WACC; value per share = (EV - 600 - 200 + 400) / 10 crore shares.
"""

import importlib
import json
from datetime import date
from pathlib import Path

import pytest
from test_adjustments import CR, feat
from test_cost_of_capital import ENTERED, FILINGS, coc  # noqa: F401  (coc is a fixture)
from test_valuation import ISIN, _build

from smt import assumptions
from smt.analysts.reverse_valuation import (CELL_NC, GROWTH_CASES, NO_GROWTH_VALUE, NO_POSITIVE, NO_SCENARIOS,
                                            WHATIF_HEAD, implied_growth, lender_value, margin_of_safety, nearest_row,
                                            per_share, reverse_valuation, value_with_growth, whatif_cell,
                                            whatif_tables)
from smt.analysts.valuation import MarketValue

rvmod = importlib.import_module("smt.analysts.reverse_valuation")
SHARES = 10 * CR
BRIDGE = (600 * CR, 200 * CR, 400 * CR)  # debt, minority interest, cash


def wacc(e, ke, d=600, kd=80 / 550, t=0.25):
    return (e * ke + d * kd * (1 - t)) / (e + d)


def set_mcap(monkeypatch, crore, gaps=()):
    mv = MarketValue(crore * CR, f"Market value Rs {crore:,} crore (made up)", list(gaps))
    monkeypatch.setattr(rvmod, "market_value", lambda ctx, b: mv)


def table(f):
    t = whatif_tables(f)
    assert len(t) == 1
    return t[0]


# ---------------------------------------------------------------- pure maths, round numbers

def test_per_share_by_hand():
    # EV 1,000 - debt 300 - minority 50 + cash 150 = 800 equity / 10 shares = 80
    assert per_share(1000, 300, 50, 150, 10) == pytest.approx(80)


def test_zero_growth_is_nopat_over_wacc_per_share():
    # NOPAT 100, WACC 10% -> EV 1,000 -> (1,000 - 300 - 50 + 150) / 10 = 80
    assert whatif_cell(100, 0.0, 0.20, 0.10, 10, (300, 50, 150), 10) == pytest.approx(80)
    # return below WACC: the 0% row is still a value (no growth, nothing reinvested)
    assert whatif_cell(100, 0.0, 0.05, 0.10, 10, (300, 50, 150), 10) == pytest.approx(80)


def test_growth_at_the_implied_rate_gives_back_todays_ev_and_price():
    # market value 20,000 -> lead EV 20,400; price per share 2,000
    ev, nopat, r, w = 20_400 * CR, 630 * CR, 0.21, wacc(20_000, 0.11)
    g = implied_growth(ev, nopat, r, w, 10).g
    assert abs(value_with_growth(nopat, g, r, w, 10) - ev) < 1 * CR
    assert whatif_cell(nopat, g, r, w, 10, BRIDGE, SHARES) == pytest.approx(2000, abs=0.1)


def test_return_not_above_wacc_and_no_positive_value():
    assert whatif_cell(100, 0.05, 0.10, 0.10, 10, (0, 0, 0), 10) == NO_GROWTH_VALUE
    assert whatif_cell(100, 0.30, 0.08, 0.10, 10, (0, 0, 0), 10) == NO_GROWTH_VALUE
    # EV 1,000 against debt 1,500: no positive value
    assert whatif_cell(100, 0.0, 0.20, 0.10, 10, (1500, 0, 0), 10) == NO_POSITIVE


def test_nearest_row_and_margin_of_safety():
    rows = [[50.0, 40.0, 30.0], [90.0, 70.0, 60.0], [NO_GROWTH_VALUE, NO_POSITIVE, 1.0]]
    assert nearest_row(rows, 72) == 1 and nearest_row(rows, 1) == 0
    assert nearest_row([[1.0, NO_POSITIVE, 1.0]], 5) is None
    assert margin_of_safety(100, 80) == pytest.approx(0.20)
    assert margin_of_safety(100, 125) == pytest.approx(-0.25)


def test_lender_value_round_numbers():
    # ROE 14%, cost of equity 11%, g 5%: P/B = 9 / 6 = 1.5; x book value 280 = 420
    assert lender_value(0.14, 0.11, 0.05, 280) == pytest.approx(420)
    assert lender_value(0.20, 0.10, 0.05, 100) == pytest.approx(300)  # 15 / 5 = 3.0
    assert lender_value(0.05, 0.11, 0.05, 280) == CELL_NC  # ROE not above g
    assert lender_value(0.14, 0.05, 0.05, 280) == CELL_NC  # cost of equity not above g


# ---------------------------------------------------------------- analyst, companies

def test_company_table_by_hand(tmp_path, coc):
    ctx = _build(tmp_path)  # market value 2,800, price Rs 280
    r = reverse_valuation(ctx)
    f = r.finding
    w = [wacc(2800, k) for k in (0.098, 0.110, 0.122)]
    v0 = [(630 / x - 600 - 200 + 400) / 10 for x in w]  # Rs per share
    assert f"{WHATIF_HEAD} Value per share if NOPAT grows at each rate a year for 10 years" in f
    assert ("Value per share = (model EV - debt Rs 600 crore (before leases) - minority interest Rs 200 crore + cash, "
            "bank balances and current investments Rs 400 crore on 2025-09-30) / 10.00 crore shares from the filing for "
            "2025-09-30; today's price Rs 280.00") in f
    head, rows = table(f)
    assert head == ["Growth a year, 10 years", f"WACC low {w[0]:.1%}", f"base {w[1]:.1%}", f"high {w[2]:.1%}"]
    assert [x[0].split(" (")[0] for x in rows] == [f"{g:.0%} a year" for g in GROWTH_CASES]
    assert rows[0][1:] == [f"Rs {v:,.0f} (price is {280 / v:.0%})" for v in v0]
    assert feat(ctx, "val_whatif_value_g0") == pytest.approx(v0[1])
    g10 = per_share(value_with_growth(630 * CR, 0.10, 0.21, w[1], 10), *BRIDGE, SHARES)
    assert feat(ctx, "val_whatif_value_g10") == pytest.approx(g10)
    assert feat(ctx, "val_whatif_value_g20") is not None
    # the price is below every value: the 0% row is nearest, and it is the only row marked
    assert rows[0][0] == "0% a year (nearest to today's price)"
    assert sum("nearest" in x[0] for x in rows) == 1
    assert "For comparison, implied growth from above (10 years, lead ROIC, WACC low / base / high): below -10%" in f
    assert f"Owner scenarios: {NO_SCENARIOS}." in f
    assert feat(ctx, "val_scenario_base") is None and feat(ctx, "val_margin_vs_bear") is None
    assert all(v.direction.value == "neutral" for v in r.views)


def test_nearest_row_brackets_the_implied_growth(tmp_path, coc, monkeypatch):
    set_mcap(monkeypatch, 20_000)  # price Rs 2,000, lead EV 20,400
    f = reverse_valuation(_build(tmp_path)).finding
    w = wacc(20_000, 0.11)
    g = implied_growth(20_400 * CR, 630 * CR, 0.21, w, 10).g
    _, rows = table(f)
    near = next(i for i, x in enumerate(rows) if "nearest" in x[0])
    vals = [per_share(value_with_growth(630 * CR, x, 0.21, w, 10), *BRIDGE, SHARES) for x in GROWTH_CASES]
    assert near == min(range(len(vals)), key=lambda i: abs(vals[i] - 2000))
    assert abs(GROWTH_CASES[near] - g) <= 0.10  # the marked case sits next to the implied rate


def test_return_not_above_wacc_column(tmp_path, coc, monkeypatch):
    # force a lead ROIC of 10.5%: above the low WACC, below base and high
    real = rvmod.lead_capital

    def low(ctx, b):
        lead, why = real(ctx, b)
        lead.views = {k: 0.105 for k in lead.views}
        return lead, why
    monkeypatch.setattr(rvmod, "lead_capital", low)
    f = reverse_valuation(_build(tmp_path)).finding
    w = [wacc(2800, k) for k in (0.098, 0.110, 0.122)]
    assert w[0] < 0.105 < w[1]
    _, rows = table(f)
    assert all(x[2] == x[3] == NO_GROWTH_VALUE for x in rows[1:])
    assert all(x[1].startswith("Rs ") for x in rows)
    assert rows[0][2].startswith("Rs ") and rows[0][3].startswith("Rs ")
    assert "Growth adds no value here: in a column where return on new capital 10.5% is not above WACC" in f


def test_no_positive_value_cells(tmp_path, coc):
    # minority interest 9,000 on Sep 2025: at 0% growth model EV about 5,700 < 600 + 9,000 - 400
    f = reverse_valuation(_build(tmp_path, extra={"sep25": {"bs": [("NonControllingInterest", 9000)]}})).finding
    _, rows = table(f)
    assert rows[0][1:] == [NO_POSITIVE] * 3
    assert "No positive value: model EV is not above debt + minority interest - cash in that cell." in f


def test_missing_wacc_and_ebit_not_positive(tmp_path, coc):
    big = {k: {"bs": [("BorrowingsNoncurrent", 2900)]} for k in ("sep24", "sep25")}
    f = reverse_valuation(_build(tmp_path, extra=big)).finding
    assert (f"{WHATIF_HEAD} Value range: not computed (no WACC: finance costs / average debt is 2.7%, outside 4% to "
            "15%).") in f
    assert whatif_tables(f) == []
    loss = {k: {"facts": [("ProfitBeforeExceptionalItemsAndTax", -100)]} for k in FILINGS}
    (tmp_path / "b").mkdir()
    f = reverse_valuation(_build(tmp_path / "b", extra=loss)).finding
    assert "Value range: not computed (12-month EBIT is Rs -360 crore, not positive)." in f


def test_stale_price_and_real_estate_flags(tmp_path, coc, monkeypatch):
    set_mcap(monkeypatch, 2_800, ["price: latest stored close is 2025-11-01, more than 7 days old"])
    f = reverse_valuation(_build(tmp_path, segments="Real Estate")).finding
    assert ("Stale price: latest stored close is 2025-11-01, more than 7 days old, so the 'price is' figures use an old "
            "price.") in f
    assert "Real estate: profit is lumpy (booked on handover), so this value range is not reliable." in f


# ---------------------------------------------------------------- owner scenarios

def enter(folder, cases, symbol="X", today=ENTERED):
    for c, (g, n, r) in cases.items():
        assumptions.set_scenario(symbol, c, g, n, r, today, folder)


def test_all_three_scenarios_and_positive_margin(tmp_path, coc):
    enter(coc, {"bear": (0, 10, "lead"), "base": (10, 10, "lead"), "bull": (20, 15, 30)})
    ctx = _build(tmp_path)
    f = reverse_valuation(ctx).finding
    w = [wacc(2800, k) for k in (0.098, 0.110, 0.122)]
    bear = (630 / w[1] - 400) / 10
    base = per_share(value_with_growth(630 * CR, 0.10, 0.21, w[1], 10), *BRIDGE, SHARES)
    bull = per_share(value_with_growth(630 * CR, 0.20, 0.30, w[1], 15), *BRIDGE, SHARES)
    assert f"Owner's scenarios, entered {ENTERED}: bear: growth 0.0% a year for 10 years, return on new capital lead " \
           f"ROIC 21.0%: Rs {bear:,.0f} (price is {280 / bear:.0%}) at base WACC" in f
    assert "bull: growth 20.0% a year for 15 years, return on new capital 30.0%" in f
    assert feat(ctx, "val_scenario_bear") == pytest.approx(bear)
    assert feat(ctx, "val_scenario_base") == pytest.approx(base)
    assert feat(ctx, "val_scenario_bull") == pytest.approx(bull)
    m = 1 - 280 / bear
    assert m > 0 and feat(ctx, "val_margin_vs_bear") == pytest.approx(m)
    assert f"Margin of safety against the bear case: {m:.1%}" in f
    assert NO_SCENARIOS not in f
    assert len(whatif_tables(f)) == 1  # the what-if table is still printed


def test_negative_margin_when_price_above_bear(tmp_path, coc, monkeypatch):
    enter(coc, {"bear": (0, 10, "lead"), "base": (5, 10, "lead"), "bull": (10, 15, "lead")})
    set_mcap(monkeypatch, 20_000)  # price Rs 2,000
    ctx = _build(tmp_path)
    reverse_valuation(ctx)
    bear = (630 / wacc(20_000, 0.11) - 400) / 10
    assert feat(ctx, "val_margin_vs_bear") == pytest.approx(1 - 2000 / bear) and 1 - 2000 / bear < 0


def test_incomplete_or_later_scenarios_are_not_used(tmp_path, coc):
    enter(coc, {"bear": (0, 10, "lead")})
    f = reverse_valuation(_build(tmp_path)).finding
    assert "Owner scenarios: incomplete (entered: bear; missing: base, bull), so not used." in f
    enter(coc, {"base": (5, 10, "lead"), "bull": (10, 10, "lead")}, today=date(2026, 1, 5))  # after the as-of date
    (tmp_path / "b").mkdir()
    ctx = _build(tmp_path / "b")
    f = reverse_valuation(ctx).finding
    assert "missing: base, bull" in f and feat(ctx, "val_scenario_bear") is None


def test_scenario_store_checks_and_versions(tmp_path):
    folder = tmp_path / "a"
    folder.mkdir()
    d = assumptions.set_scenario("tcs", "bear", 8, 10, "lead", date(2026, 11, 30), folder)
    assert d["symbols"]["TCS"]["bear"] == {"growth": 8, "years": 10, "return": "lead ROIC", "entered_on": "2026-11-30"}
    d = assumptions.set_scenario("TCS", "bull", 15, 15, 25.0, date(2026, 11, 30), folder)
    assert d["version"] == "2026-11-30.2" and set(d["symbols"]["TCS"]) == {"bear", "bull"}
    assert (folder / "history" / "scenarios_2026-11-30.json").exists()
    for bad in (dict(case="worst"), dict(growth=80), dict(years=12), dict(ret="high"), dict(ret=0.2)):
        kw = dict(case="base", growth=8, years=10, ret="lead") | bad
        with pytest.raises(ValueError):
            assumptions.set_scenario("TCS", kw["case"], kw["growth"], kw["years"], kw["ret"], date(2026, 11, 30), folder)


def test_cli_scenario(monkeypatch, capsys):
    cli = importlib.import_module("smt.assumptions.__main__")
    got = {}
    monkeypatch.setattr(cli, "set_scenario", lambda *a: got.setdefault("a", a) and {
        "version": "v", "symbols": {"TCS": {"bear": {"growth": 8.0, "years": 10, "return": "lead ROIC",
                                                       "entered_on": "d"}}}})
    cli.main(["scenario", "TCS", "bear", "--growth", "8", "--years", "10", "--return", "lead"])
    assert got["a"][:5] == ("TCS", "bear", 8.0, 10, "lead")
    assert "TCS bear: growth 8.0% a year for 10 years, return on new capital lead ROIC" in capsys.readouterr().out


def test_shipped_scenario_file_is_empty():
    d = json.loads((Path(assumptions.__file__).parent / "scenarios.json").read_text())
    assert d["symbols"] == {} and d["entered_on"] is None


# ---------------------------------------------------------------- lenders

def test_lender_table(tmp_path, coc, monkeypatch):
    lend = {k: {"facts": [("InterestEarned", 900), ("ImpairmentOnFinancialInstruments", 25)], "bs": [("Loans", 4000)]}
            for k in FILINGS}
    set_mcap(monkeypatch, 5_600)  # price Rs 560; owners' equity 2,800 / 10 crore shares = book value Rs 280
    ctx = _build(tmp_path, extra=lend)
    f = reverse_valuation(ctx).finding
    assert "value per share = P/B x book value per share Rs 280.00 (owners' equity Rs 2,800 crore on 2025-09-30" in f
    head, rows = table(f)
    assert head == ["Lasting ROE", "cost of equity low 9.8%", "base 11.0%", "high 12.2%"]
    # risk-free 5%: ROE 14% -> 9 / 6 x 280 = 420; ROE 18% -> 13 / 6 x 280 = 606.67
    assert rows[2][0].startswith("ROE 14%") and rows[2][2] == "Rs 420 (price is 133%)"
    assert feat(ctx, "val_whatif_value_roe14") == pytest.approx(420)
    assert feat(ctx, "val_whatif_value_roe18") == pytest.approx(13 / 6 * 280)
    # price 560: ROE 22% at base -> 17 / 6 x 280 = 793; ROE 16% -> 11 / 6 x 280 = 513 (nearest)
    assert rows[3][0] == "ROE 16% (nearest to today's price)"
    assert "The last 12 months' ROE was 21.5%." in f
    assert feat(ctx, "val_whatif_value_g0") is None


def test_lender_not_computed_cells(tmp_path, coc, monkeypatch):
    lend = {k: {"facts": [("InterestEarned", 900), ("ImpairmentOnFinancialInstruments", 25)], "bs": [("Loans", 4000)]}
            for k in FILINGS}
    set_mcap(monkeypatch, 5_600)
    # growth = risk-free 10.5%; cost of equity 9% / 10% / 12%: ROE 10% and the 9% and 10% columns are not computed
    monkeypatch.setattr(rvmod.cc, "risk_free", lambda g, d: 0.105)
    monkeypatch.setattr(rvmod.cc, "cost_of_equity_range", lambda *a: (0.09, 0.10, 0.12))
    f = reverse_valuation(_build(tmp_path, extra=lend)).finding
    _, rows = table(f)
    assert rows[0][1:] == [CELL_NC] * 3  # ROE 10% <= g
    assert all(x[1] == x[2] == CELL_NC for x in rows)  # cost of equity 9.8% and 11.0% <= g
    assert rows[1][3].startswith("Rs 280 ")  # ROE 12%, cost of equity 12%: P/B 1.5 / 1.5 = 1 x 280
    assert "Not computed: cost of equity or ROE is not above growth in that cell." in f


# ---------------------------------------------------------------- NIFTYBEES wording fix

def test_niftybees_note_says_owner_to_confirm():
    folder = Path(assumptions.__file__).parent
    d = json.loads((folder / "portfolio_limits.json").read_text())
    assert "owner to confirm" in d["note"] and "confirmed by the owner" not in d["note"]
    assert d["version"] == "2026-11-30" and d["diversified_funds"] == ["NIFTYBEES"]
    old = json.loads((folder / "history" / "portfolio_limits_2026-11-26.2.json").read_text())
    assert "confirmed by the owner" in old["note"]


# ---------------------------------------------------------------- stock page

def test_stock_page_value_range_block(tmp_path, coc):
    from test_report import page_for

    from smt.report import to_html, write
    p, store = page_for(tmp_path)
    _, _, md = write(p, tmp_path / "reports")  # the banned-word check runs inside write
    assert md.index("### What the price assumes") < md.index("### Value range") < md.index("## 5. Desks and analysts")
    block = md[md.index("### Value range"):md.index("## 5. Desks and analysts")]
    assert f"**{WHATIF_HEAD}**" in block
    assert "| Growth a year, 10 years | WACC low" in block and "| 0% a year (nearest to today's price) | Rs " in block
    assert "Owner scenarios: no owner scenarios entered." in block
    assert "For comparison, implied growth from above" in block
    g0 = next(r for r in p.rows if r.features == ("val_whatif_value_g0",))
    assert g0.value == f"Rs {store.get_feature_asof(ISIN, 'val_whatif_value_g0', p.as_of)['value']:,.0f}"
    assert "<th>Growth a year, 10 years</th>" in to_html(p)
    assert not any(r.label.startswith("Owner's") for r in p.rows)  # no scenario rows without scenarios
