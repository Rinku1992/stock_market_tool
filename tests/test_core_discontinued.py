"""Core profit without discontinued operations, core P/E not meaningful on a core loss, and one share count rule for
valuation and the review (24 Dec 2026). Round numbers on the test_valuation filings: every quarter owners' profit
Rs 140 crore, reported profit Rs 150 crore, 10 crore shares at Rs 280 (market value Rs 2,800 crore)."""

from datetime import date

import pytest
from test_cost_of_capital import coc  # noqa: F401  (fixture)
from test_review import clean_run
from test_valuation import AS_OF, ISIN, _build

from smt.analysts import one_offs as oo
from smt.analysts.valuation import Fin, earnings_power, relative_valuation, share_count
from smt.data import shares

CR = 1e7
DISC = "ProfitLossFromDiscontinuedOperationsAfterTax"


def with_discontinued(gain_sep25: float, owners_sep25: float, profit_sep25: float) -> dict:
    """The discontinued line filed in every quarter (0), with a gain in the Sep 2025 quarter."""
    extra = {n: {"facts": [(DISC, 0)]} for n in ("sep24", "dec24", "mar25", "jun25")}
    extra["sep25"] = {"facts": [(DISC, gain_sep25), ("ProfitOrLossAttributableToOwnersOfParent", owners_sep25),
                                ("ProfitLossForPeriod", profit_sep25)]}
    return extra


def test_discontinued_gain_removed_from_core(tmp_path):
    # Sep 2025: continuing owners' profit 140 + discontinued gain 400 = 540 (reported 150 + 400 = 550)
    ctx = _build(tmp_path, extra=with_discontinued(400, 540, 550))
    f = relative_valuation(ctx).finding
    # 12-month owners' profit 140 x 3 + 540 = 960; reported P/E 2,800 / 960 = 2.9x (val_pe unchanged in meaning)
    assert "P/E 2.9x on reported owners' profit Rs 960 crore" in f and "earnings yield 34.3%" in f
    # core = 960 - 0 exceptional - 400 = 560: core P/E 5.0x, earnings yield 20.0%
    assert "core P/E 5.0x, earnings yield 20.0% on core owners' profit Rs 560 crore" in f
    assert ("core excludes profit from discontinued operations: owners' share not filed, so the full figure +Rs 400 "
            "crore is removed (non-controlling part not filed)") in f
    feat = lambda n: (ctx.store.get_feature_asof(ISIN, n, AS_OF) or {}).get("value")  # noqa: E731
    assert feat("val_pe") == pytest.approx(2800 / 960)
    assert feat("val_pe_core") == pytest.approx(2800 / 960)  # old meaning kept: before exceptional items only
    assert feat("val_pe_core_ex_disc") == pytest.approx(5.0)
    assert feat("val_core_owners_profit_ex_disc_ttm") == pytest.approx(560 * CR)
    (tmp_path / "b").mkdir()
    ep = earnings_power(_build(tmp_path / "b", extra=with_discontinued(400, 540, 550))).finding
    # group core: reported 150 x 3 + 550 = 1,000, minus 400 = 600
    assert "Core profit Rs 600 crore (computed by us" in ep and "+Rs 400 crore removed (as filed" in ep


def test_core_loss_gives_not_meaningful_never_a_negative_pe(tmp_path):
    # Sep 2025: continuing owners' loss -600 + discontinued gain 1,000 = 400. 12 months: 420 + 400 = 820 owners' profit
    ctx = _build(tmp_path, extra=with_discontinued(1000, 400, 410))
    f = relative_valuation(ctx).finding
    assert "P/E 3.4x on reported owners' profit Rs 820 crore" in f  # 2,800 / 820
    assert "core P/E not meaningful (core loss: core owners' profit Rs -180 crore" in f  # 820 - 1,000
    assert ctx.store.get_feature_asof(ISIN, "val_pe_core_ex_disc", AS_OF) is None


def test_no_discontinued_operations_core_unchanged(tmp_path):
    ctx = _build(tmp_path, extra={n: {"facts": [(DISC, 0)]} for n in ("sep24", "dec24", "mar25", "jun25", "sep25")})
    f = relative_valuation(ctx).finding
    assert "core P/E 5.0x, earnings yield 20.0% on core owners' profit Rs 560 crore" in f
    assert "core excludes profit from discontinued operations (none filed in these 12 months)" in f


def test_discontinued_line_not_filed_is_not_zero(tmp_path):
    f = relative_valuation(_build(tmp_path)).finding  # the test filings carry no discontinued line at all
    assert "profit from discontinued operations not filed for" in f and "not removed (not checked)" in f


def _fin(owners_disc: float | None) -> Fin:
    rows = []
    for e in (date(2024, 12, 31), date(2025, 3, 31), date(2025, 6, 30), date(2025, 9, 30)):
        gain = 400 * CR if e == date(2025, 9, 30) else 0.0
        rows.append({"period_end": e, "period_type": "Q", "line_item": oo.DISC_LINE, "value": gain})
        if owners_disc is not None:
            rows.append({"period_end": e, "period_type": "Q", "value": owners_disc if gain else 0.0,
                         "line_item": "xbrl:ProfitOrLossFromDiscontinuedOperationsAttributableToOwnersOfParent"})
    return Fin(rows, "consolidated")


def test_owners_share_when_filed_else_full_figure():
    d = oo.discontinued(_fin(300 * CR), date(2025, 9, 30))  # owners 300 of 400: non-controlling 100
    assert d.total == 400 * CR and d.owners_removed == 300 * CR and d.nci == 100 * CR
    assert "owners' share +Rs 300 crore removed (non-controlling part +Rs 100 crore, not in owners' profit)" in d.owners_text()
    d = oo.discontinued(_fin(None), date(2025, 9, 30))
    assert d.owners_removed == 400 * CR and d.nci is None
    assert "owners' share not filed, so the full figure +Rs 400 crore is removed" in d.owners_text()
    assert d.group_text().endswith("+Rs 400 crore removed (as filed, non-controlling part included)")
    c = oo.core(1000 * CR, [], date(2025, 9, 30), 0.25, 0.0, d.owners_removed)  # owners' profit 1,000 - 400
    assert c.exact == 600 * CR and c.discontinued == 400 * CR


def test_share_count_disagreement_same_in_valuation_and_review(tmp_path, coc):  # noqa: F811
    # Sep 2025 files paid-up capital Rs 5 crore against Rs 100 crore on its balance sheet (face value 10)
    bad = {"sep25": {"facts": [("PaidUpValueOfEquityShareCapital", 5)]}}
    state, _, _ = clean_run(tmp_path, extra=bad)
    mv = next(c for c in state["review"].checks if c.name == "market value")
    # before the fix the review used 5 / 10 = 0.5 crore shares (Rs 140 crore) and vetoed
    assert mv.text == "re-check market value: recomputed Rs 2,800.00 crore, stored Rs 2,800.00 crore (within 0.5%)"
    assert state["review"].veto == []
    fin = Fin([{"period_end": date(2025, 9, 30), "period_type": "Q", "line_item": "paid_up_capital", "value": 5 * CR},
               {"period_end": date(2025, 9, 30), "period_type": "Q", "line_item": "face_value", "value": 10.0},
               {"period_end": date(2025, 9, 30), "period_type": "I", "line_item": "share_capital", "value": 100 * CR},
               {"period_end": date(2025, 9, 30), "period_type": "I", "line_item": "equity", "value": 3000 * CR}],
              "consolidated")
    assert share_count(fin)[0] == shares.share_count(fin.by)[0] == pytest.approx(10 * CR)
    assert "the balance-sheet figure is used" in shares.share_count(fin.by)[2][0]


def test_owners_share_ignores_comprehensive_income_lines():
    fin = _fin(300 * CR)
    for e in (date(2024, 12, 31), date(2025, 3, 31), date(2025, 6, 30), date(2025, 9, 30)):
        fin.by[(e, "Q", "xbrl:ComprehensiveIncomeFromDiscontinuedOperationsAttributableToOwnersOfParent")] = 1 * CR
        fin.by[(e, "Q", "xbrl:BasicEarningsLossPerShareFromDiscontinuedOperationsOwnersOfParent")] = 9.0
    assert oo.discontinued(fin, date(2025, 9, 30)).owners == 300 * CR


def test_page_row_falls_back_when_discontinued_line_not_filed(tmp_path, coc):  # noqa: F811
    from smt.report import build_page, to_markdown
    state, store, _ = clean_run(tmp_path)  # the test filings carry no discontinued line
    md = to_markdown(build_page(state, store, "abc"))
    assert "Core profit (before exceptional items; discontinued operations not filed, not removed)" in md


# ------------------------------------------- old core features (company-identified items only) vs the _ex_disc ones

from test_adjustments import build, feat  # noqa: E402,F401  (build is a fixture)
from test_core_profit import DEC24, JUN25, row, run_all  # noqa: E402

LAND = row(DEC24, 40, "one_time", "other_income", after=30, ref="land")  # after-tax 30 comes out of core


def test_one_offs_and_discontinued_operations(build):  # noqa: F811
    # owners' profit 140 x 3 + 540 = 960, of which 400 is a discontinued gain; land sale +30 after tax
    ctx = build([LAND], extra=with_discontinued(400, 540, 550))
    r = run_all(ctx)
    assert feat(ctx, "ep_core_profit") == pytest.approx(930 * CR)  # old meaning: 960 - 30
    assert feat(ctx, "ep_core_profit_ex_disc") == pytest.approx(530 * CR)  # 960 - 30 - 400
    assert feat(ctx, "val_pe_core_low") == pytest.approx(2800 / 930)
    assert feat(ctx, "val_pe_core_ex_disc_low") == feat(ctx, "val_pe_core_ex_disc_high") == pytest.approx(2800 / 530)
    assert feat(ctx, "val_roe_core") == pytest.approx(930 / 2600)
    assert feat(ctx, "val_roe_core_ex_disc") == pytest.approx(530 / 2600)
    n = "core, excluding company-identified items and discontinued operations"
    assert f"Profit, {n}: Rs 530 crore" in r["earnings_power"].finding
    assert f"P/E, {n}, 5.3x" in r["relative_valuation"].finding  # 2,800 / 530
    assert f"ROE, {n}: 20.4%" in r["capital_returns"].finding  # 530 / 2,600


def test_neither_one_offs_nor_discontinued_operations(build):  # noqa: F811
    # an unverified row only, and the discontinued line filed as 0: both versions equal reported owners' profit
    ctx = build([row(JUN25, 40, "one_time", "other_income", after=30, verified=False)],
                extra={n: {"facts": [(DISC, 0)]} for n in ("sep24", "dec24", "mar25", "jun25", "sep25")})
    run_all(ctx)
    for old, new in (("ep_core_profit", "ep_core_profit_ex_disc"), ("val_pe_core_low", "val_pe_core_ex_disc_low"),
                     ("val_pe_core_high", "val_pe_core_ex_disc_high"), ("val_roe_core", "val_roe_core_ex_disc")):
        assert feat(ctx, old) is not None and feat(ctx, old) == pytest.approx(feat(ctx, new))
    assert feat(ctx, "ep_core_profit_ex_disc") == pytest.approx(560 * CR)


def test_missing_discontinued_line_with_one_offs_is_not_filed(build):  # noqa: F811
    ctx = build([LAND])  # the test filings carry no discontinued line
    f = run_all(ctx)["earnings_power"].finding
    assert "profit from discontinued operations not filed for" in f and "not removed (not checked)" in f
    assert feat(ctx, "ep_core_profit") == pytest.approx(530 * CR)  # old meaning, as before


def test_missing_discontinued_line_stores_no_ex_disc_feature(build):  # noqa: F811
    ctx = build([LAND])  # no discontinued line: the _ex_disc features are missing, never the old value counted as 0
    run_all(ctx)
    for n in ("ep_core_profit_ex_disc", "val_pe_core_ex_disc_low", "val_pe_core_ex_disc_high", "val_roe_core_ex_disc",
              "val_pe_core_ex_disc"):
        assert feat(ctx, n) is None
    assert feat(ctx, "val_pe_core_low") == pytest.approx(2800 / 530)  # the old feature is still there
