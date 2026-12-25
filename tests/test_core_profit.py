"""Core profit, second version (8 Dec 2026): three classes of company-identified items, the reconciliation rule,
exceptional items from the filed line only, EBIT and lead ROIC with items excluded by management removed.

Made-up filings of test_valuation, every quarter: profit before tax 200, tax 50 (25%), owners' profit 140, other income
10, finance costs 20, exceptional items 0. 12 months to Sep 2025: owners' profit 560, profit before tax 800, EBIT
800 + 80 - 40 = 840, invested capital 3,000 (no leases), ROIC 840 x 0.75 / 3,000 = 21.0%; market value 2,800;
average owners' equity 2,600.
"""

from datetime import date, datetime, timezone
from types import SimpleNamespace

import pytest
from test_adjustments import FILED, build, feat  # noqa: F401  (build is a fixture)
from test_valuation import AS_OF, CR, ISIN, QUARTER

from smt.analysts.earnings_quality import earnings_quality
from smt.analysts.reverse_valuation import excluded_item_checks
from smt.analysts.valuation import capital_returns, earnings_power, relative_valuation
from smt.data.adapter import ingest
from smt.sources.owner_review import OwnerOneOff, find_row, one_off_checks, reconciliation

DEC24, MAR25, JUN25, SEP25 = date(2024, 12, 31), date(2025, 3, 31), date(2025, 6, 30), date(2025, 9, 30)


def row(q, crore, cls, booked, after=None, ref="item", xbrl=None, doc="results_notes", verified=True,
        published=FILED, quote="the company's words"):
    return {"instrument_id": ISIN, "fiscal_year_end": q, "item": "one_off_item", "value": crore * CR, "unit": "crore",
            "page": 4, "quote": quote, "extractor": "owner", "verified": verified, "check_note": None,
            "published_at": published, "entry_ref": ref, "booked_in": booked, "one_off_class": cls, "document": doc,
            "xbrl_line": xbrl, "after_tax_value": None if after is None else after * CR}


def run_all(ctx):
    return {a.__name__: a(ctx) for a in (earnings_power, relative_valuation, capital_returns, earnings_quality)}


# ---------------------------------------------------------------- each class in the numbers

def test_one_time_item_removed_after_tax(build):
    ctx = build([row(DEC24, 40, "one_time", "other_income", after=30, ref="land")])
    r = run_all(ctx)
    assert feat(ctx, "ep_core_profit") == pytest.approx(530 * CR)  # 560 - 0 - 30
    assert "land [one-time]: +Rs 40 crore before tax, after tax +Rs 30 crore, booked in other income, quarter to " \
           "2024-12-31 (results notes, page 4: “the company's words”)" in r["earnings_power"].finding
    assert "Direction: reported Rs 560 crore -> core Rs 530 crore: down (-Rs 30 crore)." in r["earnings_power"].finding
    assert feat(ctx, "val_pe_core_low") == feat(ctx, "val_pe_core_high") == pytest.approx(2800 / 530)
    assert feat(ctx, "val_roe_core") == pytest.approx(530 / 2600)
    assert feat(ctx, "val_pe_core") == pytest.approx(5.0)  # old feature: before exceptional items (0), unchanged


def test_non_operating_item_filed_inside_other_income(build):
    ctx = build([row(JUN25, 8, "non_operating", "own_line", after=8, ref="put-option", xbrl="other_income")])
    r = run_all(ctx)
    assert feat(ctx, "ep_core_profit") == pytest.approx(552 * CR)  # 560 - 8
    assert "put-option [non-operating]: +Rs 8 crore before tax, after tax +Rs 8 crore, booked in own line (filed XBRL: " \
           "other income)" in r["earnings_power"].finding
    # other income share: filed 40 / 800 = 5.0% (old feature kept); leaving out the 8: 32 / 800 = 4.0%
    assert feat(ctx, "eq_other_income_share") == pytest.approx(0.05)
    assert feat(ctx, "eq_other_income_share_adj") == pytest.approx(0.04)
    assert "Other income leaving out non-operating items the filed XBRL puts inside it (put-option, +Rs 8 crore): 4.0%" \
        in r["earnings_quality"].finding
    # EBIT already takes other income out: no EBIT-with-items line, ROIC unchanged
    assert feat(ctx, "val_ebit_ex_items") is None and feat(ctx, "val_roic") == pytest.approx(0.21)
    assert "Check:" not in r["earnings_power"].finding.split("Only verified")[1].split("Cash flow")[0]


def test_non_operating_own_line_with_no_xbrl_line_gives_a_check(build):
    ctx = build([row(JUN25, 8, "non_operating", "own_line", after=8, ref="fv")])
    assert ("Check: item 'fv' (+Rs 8 crore) is on its own line; where the filed XBRL puts it is not stated, so EBIT "
            "may include it.") in earnings_power(ctx).finding


def test_management_excluded_item_takes_ebit_and_lead_roic_down(build):
    ctx = build([row(JUN25, 40, "management_excluded", "operating_profit", ref="customs", doc="press_release")])
    r = run_all(ctx)
    # EBIT 840 - 40 = 800; lead ROIC (before leases) 800 x 0.75 / 3,000 = 20.0%; existing features unchanged
    assert feat(ctx, "val_ebit_ex_items") == pytest.approx(800 * CR)
    assert feat(ctx, "val_roic_ex_items") == pytest.approx(0.20)
    assert feat(ctx, "val_ebit_ttm") == pytest.approx(840 * CR) and feat(ctx, "val_roic") == pytest.approx(0.21)
    assert "EBIT Rs 800 crore (reported basis Rs 840 crore), lead ROIC 20.0%" in r["capital_returns"].finding
    # core profit range: 560 - 40 = 520 to 560 - 30 = 530
    assert feat(ctx, "ep_core_profit_low") == pytest.approx(520 * CR)
    assert feat(ctx, "ep_core_profit_high") == pytest.approx(530 * CR)
    assert "(press release, page 4" in r["earnings_power"].finding
    assert ("range from removing the full pre-tax amount to removing it net of the 12-month effective tax rate 25.0%"
            in r["earnings_power"].finding)
    # 2,800 / 530 = 5.3x, 2,800 / 520 = 5.4x; yields 520 / 2,800 = 18.6%, 530 / 2,800 = 18.9%
    assert ("P/E, core, excluding company-identified items and discontinued operations, 5.3x to 5.4x, earnings yield 18.6% to 18.9% (core profit Rs 520 "
            "crore to Rs 530 crore; direction: reported 5.0x -> core 5.3x to 5.4x: up (+0.3x to +0.4x) on P/E)") \
        in r["relative_valuation"].finding
    assert "Check: item 'customs'" not in r["earnings_power"].finding  # adjusted, so no 'EBIT is not adjusted' Check


def test_gain_and_loss_in_the_same_window(build):
    ctx = build([row(DEC24, 40, "one_time", "other_income", after=30, ref="land"),
                 row(JUN25, -20, "management_excluded", "operating_profit", ref="writedown")])
    r = run_all(ctx)
    # 560 - 30 = 530; the loss of 20 put back: full 550, net of 25% tax 545
    assert feat(ctx, "ep_core_profit_low") == pytest.approx(545 * CR)
    assert feat(ctx, "ep_core_profit_high") == pytest.approx(550 * CR)
    assert "Direction: reported Rs 560 crore -> core Rs 545 crore to Rs 550 crore: down (-Rs 15 crore to -Rs 10 crore)." \
        in r["earnings_power"].finding
    # EBIT 840 + 20 = 860; ROIC 860 x 0.75 / 3,000 = 21.5%
    assert feat(ctx, "val_ebit_ex_items") == pytest.approx(860 * CR)
    assert feat(ctx, "val_roic_ex_items") == pytest.approx(0.215)
    # 5% Check uses all three classes: (40 + 20) / 800 = 7.5%
    assert feat(ctx, "eq_one_off_share") == pytest.approx(0.075)
    assert "Check: company-identified items are 7.5% of profit before tax" in r["earnings_quality"].finding


def test_exceptional_rows_are_labels_and_not_removed_twice(build):
    # Jun 2025 files exceptional items -40: profit before tax 160, tax 40, owners' profit 100 -> 12 months 520
    jun = dict(QUARTER)
    jun.update({"ExceptionalItemsBeforeTax": -40, "ProfitBeforeTax": 160, "TaxExpense": 40, "ProfitLossForPeriod": 120,
                "ProfitOrLossAttributableToOwnersOfParent": 100})
    ctx = build([row(JUN25, -40, "one_time", "exceptional_items", ref="labour-codes")], quarter={"jun25": list(jun.items())})
    f = earnings_power(ctx).finding
    # core = 520 - (-40) = 560, once (not 600)
    assert feat(ctx, "ep_core_profit") == pytest.approx(560 * CR)
    assert "label only, the filed exceptional items line is used" in f
    assert "Items booked in exceptional items are labels only" in f
    assert "Check: items labelled as exceptional" not in f  # label -40 = filed -40


def test_label_timing_differs_from_the_filed_line_gives_a_check(build):
    ctx = build([row(JUN25, -40, "one_time", "exceptional_items", ref="labour-codes")])  # filed exceptional items 0
    f = earnings_power(ctx).finding
    assert feat(ctx, "ep_core_profit") == pytest.approx(560 * CR)  # the filed 0 is used, not the label
    assert "Check: items labelled as exceptional (-Rs 40 crore) differ from the exceptional items filed" in f


# ---------------------------------------------------------------- reverse valuation Check

def test_reverse_valuation_check_for_a_management_excluded_item(build):
    ctx = build([row(JUN25, 40, "management_excluded", "operating_profit", ref="customs")])
    lead = SimpleNamespace(end=SEP25, tax_rate=0.25)
    assert excluded_item_checks(ctx, lead) == [
        "Check: NOPAT includes items excluded by management (customs, +Rs 40 crore before tax, about +Rs 30 crore after "
        "tax at 25%); a gain raises today's NOPAT, so the implied growth is understated."]
    assert excluded_item_checks(build([row(JUN25, 8, "non_operating", "own_line", xbrl="other_income")], sub="b"),
                                lead) == []


# ---------------------------------------------------------------- as-of, unverified, missing

def test_a_row_published_after_as_of_is_not_used(build):
    late = row(JUN25, 40, "one_time", "other_income", after=30, published=datetime(2025, 12, 1, tzinfo=timezone.utc))
    ctx = build([late])
    r = earnings_power(ctx)
    assert feat(ctx, "ep_core_profit") is None
    assert "one-off items: no results notes loaded" in r.could_not_check


def test_unverified_rows_are_not_removed(build):
    ctx = build([row(JUN25, 40, "one_time", "other_income", after=30, verified=False)])
    f = earnings_power(ctx).finding
    assert feat(ctx, "ep_core_profit") == pytest.approx(560 * CR)  # nothing verified: reported - filed exceptional 0
    assert "Company-identified items: none verified in the 12 months to 2025-09-30." in f


def test_exceptional_items_missing_means_not_computed(build):
    jun = [(k, v) for k, v in QUARTER if k != "ExceptionalItemsBeforeTax"]
    ctx = build([row(JUN25, 40, "one_time", "other_income", after=30)], quarter={"jun25": jun})
    r = earnings_power(ctx)
    assert feat(ctx, "ep_core_profit") is None
    assert ("Profit, core, excluding company-identified items and discontinued operations: not computed (exceptional items not filed for all 4 "
            "quarters).") in r.finding


def test_page_rows_for_ebit_roic_and_other_income(build):
    from smt.graph import run as graph_run
    from smt.report import build_page
    from smt.schema import DataGrade
    from smt.store import FeatureStore
    ctx = build([row(JUN25, 40, "management_excluded", "operating_profit", ref="customs"),
                 row(JUN25, 8, "non_operating", "own_line", after=8, ref="put-option", xbrl="other_income")])
    store = FeatureStore()
    state = graph_run("X", AS_OF, store, lake=ctx.lake, instrument_id=ISIN, grade_fn=lambda c: DataGrade.B,
                      desks={"equity_research": [earnings_power, relative_valuation, capital_returns, earnings_quality]})
    rows = [(r.group, r.label, r.value) for r in build_page(state, store, "abc").rows]
    labels = [lab for _, lab, _ in rows]
    i = labels.index("ROIC before leases")
    assert labels[i + 1:i + 4] == ["EBIT", "EBIT, items excluded by management removed",
                                   "Lead ROIC, items excluded by management removed"]
    assert ("Returns", "Lead ROIC, items excluded by management removed", "20.0%") in rows
    assert ("Cash", "Other income / profit before tax, non-operating items filed inside it left out", "4.0%") in rows
    # 560 - 8 - (40 or 30) = 512 to 522
    assert ("Cash", "Direction: owners' profit, reported -> core", "Rs 560 crore -> Rs 512 crore to Rs 522 crore: down") \
        in rows
    assert [c for c in state["review"].checks if c.status == "fail"] == []


# ---------------------------------------------------------------- the confirm rules

PAGE = ("9 the NCI put option liability was remeasured, resulting in a decrease in the liability off 671 crore. The gain "
        "has been recognised under \"Fair value change of put option liability over NCI\". The non-operational credit "
        "of 671 crores. India EBIT (adjusted for Custom Duty ('CD') gains of 'f536 crores, EBIT was 1,745 crores). "
        "Exceptional, non-recurring charge of 101 crore.")
P_REP = "X. Profit before tax (VIII - IX) 3,000 2,429 1,522"
P_ST = "Adjusting for the impact of custom duty, the Profit Before Tax was ~1, 793 crores at 8. 7% margin"
PAGES = {4: PAGE, 10: P_REP + " XII. Profit for the period (X - XI) 2,393 1,777", 3: P_ST + " Profit after Tax 1,120 1,722 54%"}
NOTE9 = "remeasured, resulting in a decrease in the liability off 671 crore. The gain has been recognised under " \
        "\"Fair value change of put option liability over NCI\"."
CD = "adjusted for Custom Duty ('CD') gains of 'f536 crores, EBIT was 1,745 crores"


def tie(stated=1793, items=(671, 536), quote=P_ST):
    return {"label": "profit before tax", "reported": {"page": 10, "quote": P_REP, "crore": 3000},
            "stated": {"page": 3, "quote": quote, "crore": stated}, "items_crore": list(items)}


def test_class_words():
    assert one_off_checks(-101, "Exceptional, non-recurring charge of 101 crore.", PAGE, "exceptional_items", None,
                          "one_time") == []
    assert one_off_checks(671, NOTE9, PAGE, "own_line", 816, "non_operating", "other_income") == []
    # a fair value gain counts as non_operating only on its own line
    assert any("non_operating" in w for w in one_off_checks(671, NOTE9, PAGE, "other_expenses", None, "non_operating"))
    assert one_off_checks(671, "The non-operational credit of 671 crores.", PAGE, "revenue", None, "non_operating") == []
    # filed in XBRL inside other income: not above that quarter's other income
    assert any("larger than the quarter's other income" in w
               for w in one_off_checks(671, NOTE9, PAGE, "own_line", 145, "non_operating", "other_income"))
    assert one_off_checks(536, CD, PAGE, "operating_profit", None, "management_excluded") == []
    assert any("not inside an operating line" in w
               for w in one_off_checks(536, CD, PAGE, "own_line", None, "management_excluded"))
    assert any("one_time" in w for w in one_off_checks(671, NOTE9, PAGE, "own_line", 816, "one_time"))


def test_reconciliation_passes_within_2_crore_and_fails_at_3():
    why, text = reconciliation(tie(), PAGES, 536, 3000)
    assert why == []
    assert text == ("profit before tax: reported 3,000 - items 671 - 536 = 1,793; stated excluding figure 1,793; "
                    "difference +0 crore (limit 2 crore)")
    q95, q90 = P_ST.replace("1, 793", "1,795"), P_ST.replace("1, 793", "1,790")
    assert reconciliation(tie(stated=1795, quote=q95), {**PAGES, 3: q95}, 536, None)[0] == []  # difference -2
    why, _ = reconciliation(tie(stated=1790, quote=q90), {**PAGES, 3: q90}, 536, None)  # difference +3
    assert any("does not tie" in w and "difference +3 crore" in w for w in why)
    assert any("not one of the items" in w for w in reconciliation(tie(), PAGES, 500, None)[0])
    assert any("differs from the filed XBRL figure" in w for w in reconciliation(tie(), PAGES, 536, 2990)[0])
    assert any("quote is not on page 3" in w for w in reconciliation(tie(), {**PAGES, 3: "other text"}, 536, None)[0])


def _propose(lake, **kw):
    base = dict(instrument_id=ISIN, quarter_end=SEP25, after_tax_crore=None, page=4, page_text=PAGE,
                other_income_crore=816, filed_on=date(2025, 11, 5), pdf_file="r.pdf", pdf_sha256="ab" * 32, note="",
                pages=PAGES)
    ingest(OwnerOneOff(**{**base, **kw}), lake)


def test_management_excluded_needs_the_reconciliation_and_after_tax_comes_from_the_tie(tmp_path):
    from smt.data.lake import Lake
    lake = Lake(tmp_path / "lake")
    _propose(lake, entry_ref="cd-no-tie", value_crore=536, booked_in="operating_profit", quote=CD,
             one_off_class="management_excluded", document="press_release")
    _propose(lake, entry_ref="cd", value_crore=536, booked_in="operating_profit", quote=CD,
             one_off_class="management_excluded", document="press_release", reconcile=tie(), filed_reported_crore=3000)
    pat = {"reported": {"page": 10, "quote": "XII. Profit for the period (X - XI) 2,393 1,777", "crore": 2393},
           "stated": {"page": 3, "quote": "Profit after Tax 1,120 1,722 54%", "crore": 1722}}
    _propose(lake, entry_ref="put", value_crore=671, booked_in="own_line", quote=NOTE9, one_off_class="non_operating",
             document="results_notes", xbrl_line="other_income", after_tax_tie=pat)
    bad = find_row(lake, ISIN, "one_off_item", SEP25, "cd-no-tie")
    assert bad["check_note"].startswith("proposed one-off, NOT confirmable: management_excluded: no reconciliation")
    good = find_row(lake, ISIN, "one_off_item", SEP25, "cd")
    assert good["check_note"].startswith("proposed one-off, every check passed (management_excluded:")
    assert "reconciliation profit before tax: reported 3,000 - items 671 - 536 = 1,793" in good["check_note"]
    assert good["one_off_class"] == "management_excluded" and good["document"] == "press_release"
    put = find_row(lake, ISIN, "one_off_item", SEP25, "put")
    assert put["after_tax_value"] == pytest.approx(671 * CR)  # 2,393 - 1,722
    assert "after tax = reported profit after tax 2,393 - stated excluding it 1,722 = 671" in put["check_note"]
    assert put["xbrl_line"] == "other_income" and put["verified"] is False


def test_confirm_keeps_the_v4_fields(tmp_path, monkeypatch):
    import smt.report_facts as rf
    from smt.data.lake import Lake
    lake = Lake(tmp_path / "lake")
    _propose(lake, entry_ref="put", value_crore=671, booked_in="own_line", quote=NOTE9, one_off_class="non_operating",
             document="results_notes", xbrl_line="other_income", after_tax_crore=671)
    monkeypatch.setattr(rf, "_lake", lambda: lake)
    monkeypatch.setattr(rf, "_isin", lambda lake, symbol, given, p: ISIN)
    rf.main(["confirm", f"X:one_off_item:{SEP25}", "--entry", "put", "--note", "checks passed"])
    r = find_row(lake, ISIN, "one_off_item", SEP25, "put")
    assert r["verified"] is True and (r["one_off_class"], r["document"], r["xbrl_line"]) == \
        ("non_operating", "results_notes", "other_income")


def test_class_needs_a_document():
    with pytest.raises(ValueError, match="document"):
        OwnerOneOff(instrument_id=ISIN, quarter_end=SEP25, entry_ref="x", value_crore=1, after_tax_crore=None,
                    booked_in="own_line", page=4, quote="q", page_text=PAGE, other_income_crore=None,
                    filed_on=date(2025, 11, 5), pdf_file="r", pdf_sha256="ab" * 32, note="", one_off_class="non_operating")


def test_a_reproposed_row_is_confirmed_by_its_raw_payload(tmp_path, monkeypatch):
    """An old confirm is newer than the re-proposal's filing day, so plain confirm would copy the old row; --raw picks
    the re-proposal."""
    import hashlib

    import smt.report_facts as rf
    from smt.data.lake import Lake
    lake = Lake(tmp_path / "lake")
    monkeypatch.setattr(rf, "_lake", lambda: lake)
    monkeypatch.setattr(rf, "_isin", lambda lake, symbol, given, p: ISIN)
    q = "Exceptional, non-recurring charge of 101 crore."
    kw = dict(entry_ref="labour", value_crore=-101, booked_in="exceptional_items", quote=q)
    _propose(lake, **kw)  # v3-style row, no class
    rf.main(["confirm", f"X:one_off_item:{SEP25}", "--entry", "labour", "--note", "v3"])
    new = OwnerOneOff(instrument_id=ISIN, quarter_end=SEP25, after_tax_crore=None, page=4, page_text=PAGE,
                      other_income_crore=816, filed_on=date(2025, 11, 5), pdf_file="r.pdf", pdf_sha256="ab" * 32,
                      note="", pages=PAGES, one_off_class="one_time", document="results_notes", **kw)
    ingest(new, lake)
    assert find_row(lake, ISIN, "one_off_item", SEP25, "labour")["one_off_class"] is None  # the old confirm is current
    sha = hashlib.sha256(new.fetch()).hexdigest()[:12]
    with pytest.raises(SystemExit):
        rf.main(["confirm", f"X:one_off_item:{SEP25}", "--entry", "labour", "--raw", "abc", "--note", "x"])  # too short
    rf.main(["confirm", f"X:one_off_item:{SEP25}", "--entry", "labour", "--raw", sha, "--note", "v4 class"])
    r = find_row(lake, ISIN, "one_off_item", SEP25, "labour")
    assert r["verified"] is True and r["one_off_class"] == "one_time" and r["document"] == "results_notes"


def test_banned_words_inside_a_filing_quote_are_allowed_but_not_outside():
    from smt.report import check_words
    check_words("put-option (results notes, page 18: “under \"Fair value change of put option liability over NCI\".”)")
    with pytest.raises(ValueError):
        check_words("“a quote” and then our own fair value words")
    with pytest.raises(ValueError):
        check_words("a target price")

