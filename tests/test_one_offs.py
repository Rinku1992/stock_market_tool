"""One-off items (report_facts one_off_item, owner-entered, verified rows only) on the made-up filings of
test_valuation. Every quarter: profit before tax 200, tax 50 (25%), owners' profit 140. So for the 12 months to
Sep 2025 (Dec 2024, Mar 2025, Jun 2025, Sep 2025): owners' profit 560, profit before tax 800, tax rate 25%;
market value 2,800; average owners' equity (2,400 + 2,800) / 2 = 2,600.
"""

from datetime import date

import pytest
from test_adjustments import FILED, Facts, build, feat  # noqa: F401  (build is a fixture)
from test_valuation import AS_OF, CR, ISIN

from smt.analysts.earnings_quality import earnings_quality
from smt.analysts.valuation import capital_returns, earnings_power, relative_valuation
from smt.data.adapter import ingest
from smt.sources.owner_review import OwnerOneOff, one_off_checks

DEC24, MAR25, JUN25, SEP25, SEP24 = (date(2024, 12, 31), date(2025, 3, 31), date(2025, 6, 30), date(2025, 9, 30),
                                     date(2024, 9, 30))
QUOTE = "a one-time gain of Rs 40 crore on the sale of land"


def oo(q, crore, after=None, ref="item", booked="exceptional_items", verified=True, quote=QUOTE):
    return {"instrument_id": ISIN, "fiscal_year_end": q, "item": "one_off_item", "value": crore * CR, "unit": "crore",
            "page": 3, "quote": quote, "extractor": "owner", "verified": verified, "check_note": None,
            "published_at": FILED, "entry_ref": ref, "booked_in": booked,
            "after_tax_value": None if after is None else after * CR}


def run_all(ctx):
    return {a.__name__: a(ctx) for a in (earnings_power, relative_valuation, capital_returns, earnings_quality)}


def test_loss_with_after_tax_stated(build):
    ctx = build([oo(JUN25, -40, after=-30, ref="labour-codes", quote="a non-recurring charge of Rs 40 crore")])
    r = run_all(ctx)
    # profit before one-offs = 560 - (-30) = 590
    assert feat(ctx, "ep_profit_ex_one_offs") == pytest.approx(590 * CR)
    assert feat(ctx, "ep_one_offs_after_tax") == pytest.approx(-30 * CR)
    # v4 (8 Dec 2026): a row booked in exceptional items is a label only; the old v3 features keep their values
    assert "labour-codes [one-time]: -Rs 40 crore before tax, after tax -Rs 30 crore, booked in exceptional items - " \
           "label only, the filed exceptional items line is used, quarter to 2025-06-30 (results filing, page 3: " \
           "“a non-recurring charge of Rs 40 crore”)" in r["earnings_power"].finding
    assert feat(ctx, "ep_core_profit") == pytest.approx(560 * CR)  # filed exceptional items are 0
    assert feat(ctx, "val_pe_ex_one_offs") == pytest.approx(2800 / 590)  # 4.7x next to the reported 5.0x
    assert feat(ctx, "val_roe_ex_one_offs") == pytest.approx(590 / 2600)  # 22.7%
    assert feat(ctx, "val_pe") == pytest.approx(5.0) and feat(ctx, "val_roe") == pytest.approx(560 / 2600)


def test_gain_without_after_tax_gives_a_range_by_hand(build):
    ctx = build([oo(MAR25, 40)])
    r = run_all(ctx)
    # full pre-tax removed: 560 - 40 = 520; net of the 25% tax rate: 560 - 40 x 0.75 = 530
    assert feat(ctx, "ep_profit_ex_one_offs_low") == pytest.approx(520 * CR)
    assert feat(ctx, "ep_profit_ex_one_offs_high") == pytest.approx(530 * CR)
    assert feat(ctx, "ep_profit_ex_one_offs") is None and feat(ctx, "ep_one_offs_after_tax") is None
    assert "Profit before one-off items" not in r["earnings_power"].finding  # v3 wording no longer printed
    # the higher profit gives the lower P/E: 2,800 / 530 = 5.28x, 2,800 / 520 = 5.38x
    assert feat(ctx, "val_pe_ex_one_offs_low") == pytest.approx(2800 / 530)
    assert feat(ctx, "val_pe_ex_one_offs_high") == pytest.approx(2800 / 520)


def test_two_one_offs_in_one_year(build):
    ctx = build([oo(DEC24, 40, after=30, ref="land"), oo(JUN25, -20, after=-15, ref="labour")])
    earnings_power(ctx)
    assert feat(ctx, "ep_profit_ex_one_offs") == pytest.approx(545 * CR)  # 560 - 30 + 15
    assert feat(ctx, "ep_one_offs_after_tax") == pytest.approx(15 * CR)


def test_two_rows_in_one_quarter_are_both_kept(build):
    ctx = build([oo(JUN25, 40, after=30, ref="land"), oo(JUN25, 10, after=8, ref="insurance")])
    earnings_power(ctx)
    assert feat(ctx, "ep_profit_ex_one_offs") == pytest.approx(522 * CR)  # 560 - 30 - 8


def test_one_off_outside_the_12_months_is_ignored(build):
    ctx = build([oo(SEP24, 40, after=30)])  # Sep 2024 quarter: before Dec 2024
    r = earnings_power(ctx)
    assert feat(ctx, "ep_profit_ex_one_offs") is None
    assert "Company-identified items: none verified in the 12 months to 2025-09-30." in r.finding


def test_unverified_rows_are_ignored(build):
    ctx = build([oo(JUN25, 40, after=30, verified=False)])
    r = run_all(ctx)
    assert feat(ctx, "ep_profit_ex_one_offs") is None and feat(ctx, "val_pe_ex_one_offs") is None
    assert "one-off items: no results notes loaded" not in r["earnings_power"].could_not_check  # a row exists


@pytest.mark.parametrize("crore,fires", [(40, False), (41, True)])
def test_five_percent_check_just_inside_and_outside(build, crore, fires):
    ctx = build([oo(JUN25, crore, after=crore * 0.75)])
    f = earnings_quality(ctx).finding
    assert feat(ctx, "eq_one_off_share") == pytest.approx(crore / 800)  # 40 / 800 = 5.0%; 41 / 800 = 5.1%
    assert ("Check: company-identified items are" in f) is fires


def test_operating_line_gives_a_check_and_ebit_is_not_changed(build):
    base = build(sub="base")
    capital_returns(base)
    ctx = build([oo(JUN25, 40, after=30, booked="cost_of_materials")], sub="op")
    r = run_all(ctx)
    assert ("Check: item 'item' (+Rs 40 crore) is booked in cost of materials, an operating line; EBIT is not "
            "adjusted for it.") in r["earnings_power"].finding
    assert feat(ctx, "val_roic") == pytest.approx(feat(base, "val_roic"))  # EBIT and ROIC unchanged


def test_no_rows_leaves_every_feature_unchanged_and_adds_one_line(build, tmp_path):
    from smt.graph import run as graph_run
    from smt.schema import DataGrade
    from smt.store import FeatureStore
    ctx = build()
    store = FeatureStore()
    state = graph_run("X", AS_OF, store, lake=ctx.lake, instrument_id=ISIN, grade_fn=lambda c: DataGrade.B,
                      desks={"equity_research": [earnings_power, relative_valuation, capital_returns, earnings_quality]})
    assert "equity_research: one-off items: no results notes loaded" in state["verdict"].not_checked
    names = {"ep_profit_ex_one_offs", "ep_profit_ex_one_offs_low", "val_pe_ex_one_offs", "eq_one_off_share",
             "val_roe_ex_one_offs", "ep_one_offs_after_tax"}
    assert all(store.get_feature_asof(ISIN, n, AS_OF) is None for n in names)
    assert store.get_feature_asof(ISIN, "val_pe", AS_OF)["value"] == pytest.approx(5.0)
    rv = state["review"]
    assert [c for c in rv.checks if c.status == "fail"] == []


def test_page_rows_sit_under_the_reported_ones(build):
    from smt.graph import run as graph_run
    from smt.report import build_page
    from smt.schema import DataGrade
    from smt.store import FeatureStore
    ctx = build([oo(MAR25, 40, booked="other_income")])
    store = FeatureStore()
    state = graph_run("X", AS_OF, store, lake=ctx.lake, instrument_id=ISIN, grade_fn=lambda c: DataGrade.B,
                      desks={"equity_research": [earnings_power, relative_valuation, capital_returns, earnings_quality]})
    rows = [(r.group, r.label, r.value) for r in build_page(state, store, "abc").rows]
    labels = [lab for _, lab, _ in rows]
    assert labels[labels.index("Reported profit") + 1] == "Owners' profit, core (company-identified items removed; discontinued operations not filed, not removed)"
    assert labels[labels.index("Reported profit") + 2] == "Direction: owners' profit, reported -> core"
    assert labels[labels.index("P/E") + 1] == "P/E, core (company-identified items removed; discontinued operations not filed, not removed)"
    assert labels[labels.index("P/E") + 2] == "Direction: P/E, reported -> core"
    assert labels[labels.index("ROE") + 1] == "ROE, core (company-identified items removed; discontinued operations not filed, not removed)"
    # 560 - 40 = 520 and 560 - 30 = 530: P/E 2,800 / 530 = 5.3x to 2,800 / 520 = 5.4x
    assert ("Price", "P/E, core (company-identified items removed; discontinued operations not filed, not removed)", "5.3x to 5.4x") in rows
    assert ("Price", "Direction: P/E, reported -> core", "5.0x -> 5.3x to 5.4x: up") in rows
    assert ("Cash", "Direction: owners' profit, reported -> core", "Rs 560 crore -> Rs 520 crore to Rs 530 crore: down") \
        in rows
    assert [c for c in state["review"].checks if c.status == "fail"] == []


# ---------------------------------------------------------------- the confirm rule (on the owner's behalf)

PAGE = "Note 6. Considering the non-recurring nature, a charge of Rs 101 crore was shown as an exceptional item."


def test_confirm_checks():
    q = "Considering the non-recurring nature, a charge of Rs 101 crore was shown as an exceptional item."
    assert one_off_checks(-101, q, PAGE, "exceptional_items", None) == []
    assert "quote is not on the page word for word" in one_off_checks(-101, q + " x", PAGE, "exceptional_items", None)
    assert "amount 102 is not a number in the quote" in one_off_checks(-102, q, PAGE, "exceptional_items", None)
    assert any("larger than the quarter's other income" in w for w in one_off_checks(101, q, PAGE, "other_income", 100))
    assert one_off_checks(101, q, PAGE, "other_income", 101) == []  # equal to other income: allowed
    plain = "a charge of Rs 101 crore was shown as an exceptional item."
    assert "the quote does not call it one-time or non-recurring" in one_off_checks(-101, plain, PAGE,
                                                                                    "exceptional_items", None)


def test_proposed_row_is_not_verified_and_a_failed_one_cannot_be_confirmed(tmp_path, monkeypatch):
    import smt.report_facts as rf
    from smt.data.lake import Lake
    lake = Lake(tmp_path / "lake")
    kw = dict(instrument_id=ISIN, quarter_end=JUN25, after_tax_crore=None, booked_in="exceptional_items", page=6,
              page_text=PAGE, other_income_crore=None, filed_on=date(2025, 7, 25), pdf_file="r.pdf", pdf_sha256="ab" * 32,
              note="")
    ingest(OwnerOneOff(entry_ref="good", value_crore=-101, quote="a charge of Rs 101 crore", **kw), lake)  # no words
    ingest(OwnerOneOff(entry_ref="ok", value_crore=-101, quote="Considering the non-recurring nature, a charge of Rs 101 "
                       "crore", **kw), lake)
    monkeypatch.setattr(rf, "_lake", lambda: lake)
    monkeypatch.setattr(rf, "_isin", lambda lake, symbol, given, p: ISIN)
    with pytest.raises(SystemExit):
        rf.main(["confirm", f"X:one_off_item:{JUN25}", "--entry", "good", "--note", "x"])
    rf.main(["confirm", f"X:one_off_item:{JUN25}", "--entry", "ok", "--note", "checks passed"])
    from smt.sources.owner_review import find_row
    assert find_row(lake, ISIN, "one_off_item", JUN25, "ok")["verified"] is True
    bad = find_row(lake, ISIN, "one_off_item", JUN25, "good")
    assert bad["verified"] is False and "does not call it one-time or non-recurring" in bad["check_note"]
    assert find_row(lake, ISIN, "one_off_item", JUN25, "ok")["value"] == -101 * CR


def test_a_row_published_after_as_of_is_not_used(build):
    from datetime import datetime, timezone
    late = dict(oo(JUN25, 40, after=30), published_at=datetime(2025, 12, 1, tzinfo=timezone.utc))  # after 28 Nov
    ctx = build([late])
    earnings_power(ctx)
    assert feat(ctx, "ep_profit_ex_one_offs") is None


def test_profit_missing_is_not_computed(build):
    ctx = build([oo(JUN25, 40, after=30)], skip=("dec24",))  # Dec 2024 quarter not loaded
    r = earnings_power(ctx)
    assert "Profit, core (company-identified items removed): not computed (owners' profit missing for the 12 months)." \
        in r.finding
    assert feat(ctx, "ep_profit_ex_one_offs") is None


def test_tax_rate_not_computed_gives_no_range():
    from smt.analysts.one_offs import adjust
    rows = [{"fiscal_year_end": JUN25, "entry_ref": "x", "value": 40 * CR, "after_tax_value": None}]
    a = adjust(560 * CR, rows, SEP25, None)
    assert not a.done and a.why.startswith("an after-tax amount is not stated and the 12-month effective tax rate")


def test_exceptional_rows_that_do_not_match_the_filed_exceptional_items_give_a_check(build):
    # the made-up filings file exceptional items of 0 every quarter; a -40 row booked there does not match
    ctx = build([oo(JUN25, -40, after=-30)])
    f = earnings_power(ctx).finding
    assert ("Check: items labelled as exceptional (-Rs 40 crore) differ from the exceptional items filed for the 12 "
            "months to 2025-09-30 (+Rs 0 crore)") in f
    assert "Only verified company-identified items are removed" in f
