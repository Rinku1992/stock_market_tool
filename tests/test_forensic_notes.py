"""Forensic notes: the quote checks, the items found by code search, and the forensic_notes analyst.

Analyst figures are the made-up filings of test_valuation with a June 2024 quarter added (test_adjustments' build
fixture), so FY25 (April 2024 to March 2025) has 4 quarters: revenue 4 x 1,000 = 4,000; finance costs 4 x 20 = 80;
total expenses 4 x 800 = 3,200 (added here); owners' equity on 31 Mar 2025 = 2,600 (net worth). No real LLM call.
"""

from datetime import date

import pytest
import test_valuation as tv
from test_adjustments import FY24, FY25, Facts, build, f, feat  # noqa: F401  (build is a fixture)
from test_valuation import ISIN

from smt.analysts.forensic_notes import (LENDER_NOTE, NOT_FOUND, above, forensic_notes, load_limits, same_firm, share,
                                         short_quote)
from smt.data.adapter import ingest
from smt.llm import FakeLLM
from smt.report import CHECK_LINE
from smt.sources.annual_report import (CODE_EXTRACTOR, ReportFactsRecord, check_fact, check_text_fact, extract_by_code,
                                       extract_forensic, fact_rows, first_sentence, has_gap_number, other_matter_by_code,
                                       unquantified_by_code)
from smt.store import FeatureStore

FY = date(2026, 3, 31)

# ---------------------------------------------------------------- quote checks (LLM answers)

OPINION_PAGE = ("Report on the Audit of the Consolidated Financial Statements\nOpinion\nIn our opinion and to the best of "
                "our information, the aforesaid consolidated financial statements give a true and fair view in "
                "conformity with the accounting principles.")
QUOTE = "the aforesaid consolidated financial statements give a true and fair view"


def text_fact(**kw):
    d = {"item": "auditor_opinion", "fiscal_year_end": "2026-03-31", "value_text": "unmodified", "page": 5, "quote": QUOTE}
    d.update(kw)
    return d


def test_exact_quote_passes():
    clean, why = check_text_fact(text_fact(), {5: OPINION_PAGE}, [FY])
    assert why is None and clean["value_text"] == "unmodified"


def test_one_changed_word_fails():
    _, why = check_text_fact(text_fact(quote=QUOTE.replace("aforesaid", "said")), {5: OPINION_PAGE}, [FY])
    assert why == "quote is not on page 5 word for word"


def test_category_outside_the_list_fails():
    _, why = check_text_fact(text_fact(value_text="clean"), {5: OPINION_PAGE}, [FY])
    assert why.startswith("value_text 'clean' is not one of unmodified, qualified, adverse, disclaimer")


def test_emphasis_yes_needs_its_quote_and_no_is_never_taken_from_the_llm():
    page = "Emphasis of Matter\nWe draw attention to Note 45 of the consolidated financial statements."
    ok, why = check_text_fact(text_fact(item="emphasis_of_matter", value_text="yes", quote="We draw attention to Note 45"),
                              {5: page}, [FY])
    assert why is None and ok["value_text"] == "yes"
    _, why = check_text_fact(text_fact(item="emphasis_of_matter", value_text="yes", quote=None), {5: page}, [FY])
    assert why == "no quote"
    _, why = check_text_fact(text_fact(item="emphasis_of_matter", value_text="no", quote="We draw attention"), {5: page},
                             [FY])
    assert "decided by code" in why


def test_number_not_in_the_quote_fails():
    page = "Contingent liabilities not provided for - Rs 179 crore (Previous year: Rs 254 crore)"
    fact = {"item": "contingent_liabilities_total", "fiscal_year_end": "2026-03-31", "value": 197, "unit": "crore",
            "page": 7, "quote": "Contingent liabilities not provided for - Rs 179 crore"}
    _, why = check_fact(fact, {7: page}, [FY, date(2025, 3, 31)])
    assert why is not None and "197" in why
    ok, why = check_fact({**fact, "value": 179}, {7: page}, [FY, date(2025, 3, 31)])
    assert why is None and ok["value"] == 179 * 10_000_000


# ---------------------------------------------------------------- items found by code search

NOTE_PAGE = ("Notes to consolidated financial statements\nfor the year ended 31st March 2026\n"
             "30 Contingent liabilities and commitments\n"
             " Contingent liabilities not provided for - ` 179 crore (Previous year: ` 254 crore) comprising of:\n"
             " a) Goods and Service Tax - ` 11 crore (Previous year: ` 7 crore)\n"
             " b) Others - ` 9 crore (Previous year: ` 5 crore)\n"
             " g.  During Financial Year 2021-22, a subsidiary received a Show Cause Notice (‘SCN’) from the Directorate "
             "of Enforcement under Rule No. 4 of the Act. The subsidiary has replied.\n"
             "31  The Company has entered into various contracts amounting to ` 184 crore.\n")
QUANTIFIED_PAGE = NOTE_PAGE.replace(" g.  During Financial Year 2021-22, a subsidiary received a Show Cause Notice (‘SCN’) "
                                    "from the Directorate of Enforcement under Rule No. 4 of the Act. The subsidiary has "
                                    "replied.\n", "")
AUDIT = ["Independent Auditor’s Report\nReport on the Audit of the Consolidated Financial Statements\nOpinion\nIn our "
         "opinion the statements give a true and fair view.",
         "Other Matter\nThe financial information of five subsidiaries, whose total assets are Rs. 2,684 crores, have not "
         "been audited by us. Our opinion is not modified.\nFor B S R & Co. LLP\nChartered Accountants\nFirm's "
         "Registration No.: 101248W"]


def test_first_sentence_skips_abbreviations_and_keeps_the_page_text():
    t = "x\nThe sum is Rs. 2,684 crores under Rule No. 4 of the\nAct. Next one."
    assert first_sentence(t, 2) == "The sum is Rs. 2,684 crores under Rule No. 4 of the\nAct."
    assert first_sentence("no end here", 0) is None


def test_matter_with_no_amount_is_yes_with_its_first_sentence():
    r = unquantified_by_code(["cover", NOTE_PAGE])
    assert r["value_text"] == "yes" and r["page"] == 2
    assert r["quote"] == ("During Financial Year 2021-22, a subsidiary received a Show Cause Notice (‘SCN’) from the "
                          "Directorate of Enforcement under Rule No. 4 of the Act.")
    assert r["quote"] in NOTE_PAGE and r["check_note"].startswith("needs review")


def test_every_matter_with_an_amount_is_no_and_a_missing_note_is_not_found():
    r = unquantified_by_code(["cover", QUANTIFIED_PAGE])
    assert r["value_text"] == "no" and r["quote"] is None and r["check_note"].startswith("needs review")
    r = unquantified_by_code(["Notes to consolidated financial statements\nnothing here"])
    assert r["value_text"] is None and r["check_note"].startswith("not found")


def test_other_matter_heading_yes_no_and_not_found():
    r = other_matter_by_code(AUDIT)
    assert r["value_text"] == "yes" and r["page"] == 2
    assert r["quote"] == ("The financial information of five subsidiaries, whose total assets are Rs. 2,684 crores, have "
                          "not been audited by us.")
    no = other_matter_by_code([AUDIT[0], AUDIT[1].replace("Other Matter\n", "")])
    assert no["value_text"] == "no" and no["quote"] is None
    assert other_matter_by_code(["no auditor's report"])["value_text"] is None


def test_a_number_with_a_gap_is_never_stored_or_printed():
    assert has_gap_number("net profit of Rs. 1 366 crore") and not has_gap_number("Rs. 1,366 crore in 2011 to 2014")
    gap = [AUDIT[0], AUDIT[1].replace("Rs. 2,684 crores", "Rs. 1 366 crore")]
    r = other_matter_by_code(gap)
    assert r["value_text"] == "yes" and r["quote"] is None and "gap" in r["check_note"]
    assert "1 366" not in short_quote("profit of Rs. 1 366 crore") and "gap" in short_quote("Rs. 1 366 crore")


def test_code_items_are_stored_as_needs_review_without_any_llm(tmp_path):
    ex = extract_by_code(tmp_path / "none.pdf", "TEST", ISIN, FY, date(2026, 7, 3), pages=["cover", NOTE_PAGE] + AUDIT)
    assert ex.calls == [] and ex.extractor == CODE_EXTRACTOR
    rows = {r["item"]: r for r in fact_rows(ex)}
    assert set(rows) == {"contingent_unquantified_matter", "auditor_other_matter"}
    assert all(r["verified"] is False and r["value"] is None for r in rows.values())
    assert rows["auditor_other_matter"]["value_text"] == "yes"
    rows2 = ReportFactsRecord(ex).parse(ReportFactsRecord(ex).fetch())
    assert {r["item"]: r["value_text"] for r in rows2} == {k: v["value_text"] for k, v in rows.items()}


def test_forensic_dry_run_makes_no_call_and_spends_no_tokens(monkeypatch, tmp_path):
    monkeypatch.setenv("SMT_LLM_DRY_RUN", "1")
    llm = FakeLLM(FeatureStore(), {"report_facts": "{}"})
    pages = ["Notes to consolidated financial statements\nContingent liabilities Rs 5 crore"] + AUDIT
    ex = extract_forensic(llm, tmp_path / "none.pdf", "TEST", ISIN, FY, None, pages=pages)
    assert len(ex.calls) >= 1 and llm.sent == 0 and llm.run_tokens == 0 and llm.dry_run_tokens > 0


# ---------------------------------------------------------------- analyst

EXP = {k: {"facts": [("Expenses", 800)]} for k in ("jun24", "sep24", "dec24", "mar25", "jun25", "sep25")}


def t(item, fy, text, page=3, quote="q", verified=True):
    return {**f(item, fy, 0, verified), "value": None, "unit": None, "value_text": text, "page": page, "quote": quote}


AUDIT_ROWS = [t("auditor_opinion", FY25, "unmodified"), t("emphasis_of_matter", FY25, "no"),
              t("auditor_firm", FY25, "B S R & Co. LLP"), t("auditor_firm", FY24, "B S R & Co LLP"),
              t("auditor_other_matter", FY25, "no"), t("contingent_unquantified_matter", FY25, "no")]


def numbers(cont=520, loans=130, purch=320, sales=400, cap=20):
    return [f("contingent_liabilities_total", FY25, cont), f("related_party_loans_outstanding", FY25, loans),
            f("related_party_purchases", FY25, purch), f("related_party_sales", FY25, sales),
            f("borrowing_costs_capitalised", FY25, cap)]


def run(build, rows, sub="a", extra=EXP):
    ctx = build(rows, sub=sub, extra=extra)
    return ctx, forensic_notes(ctx)


def test_limits_file():
    st = load_limits()
    assert st["label"] == "starting values, judgement not measured" and st["version"] == "2026-12-01"
    assert st["limits"] == {"contingent_share": 0.20, "rp_loans_share": 0.05, "rp_purchases_share": 0.10,
                            "rp_sales_share": 0.10, "borrowing_costs_capitalised_share": 0.25}


def test_ratios_by_hand_and_each_limit_just_inside(build):
    ctx, r = run(build, numbers() + AUDIT_ROWS)
    fnd = r.finding
    # 520 / 2,600 = 20.0%; 130 / 2,600 = 5.0%; 320 / 3,200 = 10.0%; 400 / 4,000 = 10.0%; 20 / 80 = 25.0%
    assert feat(ctx, "fn_contingent_share") == pytest.approx(0.20)
    assert feat(ctx, "fn_rp_loans_share") == pytest.approx(0.05)
    assert feat(ctx, "fn_rp_purchases_share") == pytest.approx(0.10)
    assert feat(ctx, "fn_rp_sales_share") == pytest.approx(0.10)
    assert feat(ctx, "fn_borrowing_costs_capitalised_share") == pytest.approx(0.25)
    assert ("Contingent liabilities Rs 520 crore (page 1; FY24: not found in the annual report facts) = 20.0% of net "
            "worth Rs 2,600 crore (owners' equity on 2025-03-31).") in fnd
    assert "= 10.0% of total expenses Rs 3,200 crore (total expenses for FY25, 4 quarters added up)" in fnd
    assert "= 25.0% of finance costs Rs 80 crore" in fnd
    assert "Check:" not in fnd  # every ratio is exactly at its limit: not above
    assert "Auditor's opinion on the consolidated statements: unmodified (page 3)." in fnd
    assert "Audit firm: B S R & Co. LLP (page 3); same firm in FY24." in fnd
    assert all(v.direction.value == "neutral" for v in r.views)


@pytest.mark.parametrize("kw,check", [
    ({"cont": 521}, "Check: contingent liabilities are 20.0% of net worth, above 20.0%."),
    ({"loans": 131}, "Check: related-party loans outstanding are 5.0% of net worth, above 5.0%."),
    ({"purch": 321}, "Check: related-party purchases are 10.0% of total expenses, above 10.0%."),
    ({"sales": 401}, "Check: related-party sales are 10.0% of revenue, above 10.0%."),
    ({"cap": 21}, "Check: borrowing costs capitalised are 26.2% of finance costs, above 25.0%."),
])
def test_each_limit_just_outside(build, kw, check):
    _, r = run(build, numbers(**kw) + AUDIT_ROWS)
    assert check in r.finding and r.finding.count("Check:") == 1
    assert [t.check for t in r.limit_tests if t.fired] == [check]
    assert all(t.direction == "above" and t.limits_file == "forensic_limits.json" for t in r.limit_tests)


def test_lender_prints_contingent_share_without_a_check(build):
    lend = {k: {"facts": [("InterestEarned", 900), ("ImpairmentOnFinancialInstruments", 25), ("Expenses", 800)],
                "bs": [("Loans", 4000)]} for k in EXP}
    ctx, r = run(build, numbers(cont=2600) + AUDIT_ROWS, extra=lend)
    assert f"= 100.0% of net worth Rs 2,600 crore (owners' equity on 2025-03-31); {LENDER_NOTE}." in r.finding
    assert "Check: contingent" not in r.finding and feat(ctx, "fn_contingent_share") == pytest.approx(1.0)


def test_unverified_rows_are_ignored(build):
    rows = [f("contingent_liabilities_total", FY25, 5000, verified=False)] + AUDIT_ROWS
    ctx, r = run(build, rows)
    assert f"Contingent liabilities: {NOT_FOUND}." in r.finding and "Check:" not in r.finding
    assert feat(ctx, "fn_contingent_share") is None
    assert (f"contingent liabilities total: {NOT_FOUND}; a row waits for the owner's review") in r.could_not_check


def test_nothing_found(build):
    ctx, r = run(build, [])
    assert NOT_FOUND in r.finding and "Check:" not in r.finding
    assert len([g for g in r.could_not_check if NOT_FOUND in g]) == 10
    assert feat(ctx, "fn_contingent_share") is None


def test_auditor_items_give_checks_with_the_quote(build):
    long = "The financial information of five subsidiaries. " + "x" * 400
    rows = numbers() + [
        t("auditor_opinion", FY25, "qualified", 9, "Basis for Qualified Opinion. We draw attention."),
        t("emphasis_of_matter", FY25, "yes", 9, "We draw attention to Note 45."),
        t("auditor_firm", FY25, "B S R & Co. LLP"), t("auditor_firm", FY24, "Deloitte Haskins & Sells LLP"),
        t("auditor_other_matter", FY25, "yes", 11, long),
        t("contingent_unquantified_matter", FY25, "yes", 437, "During Financial Year 2021-22, a notice of Rs. 1 366 crore.")]
    _, r = run(build, rows)
    fnd = r.finding
    assert "Check: auditor's opinion is qualified (page 9): “Basis for Qualified Opinion. We draw attention.”." in fnd
    assert "Check: auditor's report has an Emphasis of Matter paragraph (page 9): “We draw attention to Note 45.”." in fnd
    assert "Check: auditor changed: FY24 Deloitte Haskins & Sells LLP, FY25 B S R & Co. LLP." in fnd
    om = next(m.group(0) for m in CHECK_LINE.finditer(fnd) if "Other Matter" in m.group(0))
    assert om.startswith("Check: auditor's report has an Other Matter paragraph (page 11): “The financial information")
    assert om.endswith("x…”.") and len(om.split("“")[1].split("”")[0]) == 301  # 300 characters and the ellipsis
    cm = next(m.group(0) for m in CHECK_LINE.finditer(fnd) if "no amount" in m.group(0))
    assert "(page 437)" in cm and "1 366" not in fnd
    # the page's Check pattern keeps each quote whole (a quote with ". W" inside is not cut)
    assert sum(1 for _ in CHECK_LINE.finditer(fnd)) == 5


def test_one_firm_year_only_is_a_gap_not_a_check(build):
    rows = numbers() + [r for r in AUDIT_ROWS if not (r["item"] == "auditor_firm" and r["fiscal_year_end"] == FY24)]
    _, r = run(build, rows)
    assert "auditor change not checked (FY24 firm not found in the annual report facts)" in r.finding
    assert "Check:" not in r.finding


def test_pure_helpers():
    assert share(1, 0) is None and share(None, 5) is None and share(1, 4) == 0.25
    assert not above(0.2, 0.2) and above(0.2000001, 0.2)
    assert same_firm("B S R & Co. LLP", "B S R & Co LLP") and not same_firm("B S R & Co. LLP", "Deloitte")
    assert short_quote(None) == "(no quote)"


def test_page_block_and_checks(build, monkeypatch):
    from smt.graph import run as graph_run
    from smt.report import build_page

    ctx = build(numbers(cont=600) + AUDIT_ROWS[:-1] + [t("contingent_unquantified_matter", FY25, "yes", 437,
                                                         "A notice was received. Nothing was provided.")], extra=EXP)
    store = ctx.store
    state = graph_run("X", tv.AS_OF, store, lake=ctx.lake, instrument_id=ISIN)
    p = build_page(state, store, "abc1234")
    block = {r.label: (r.value, r.basis) for r in p.rows if r.group == "Governance and forensic"}
    assert block["Contingent liabilities / net worth"][0] == "23.1%"  # 600 / 2,600
    assert block["Related-party sales / revenue"] == ("10.0%", "FY25, annual report")
    assert block["Auditor's opinion (consolidated)"] == ("unmodified", "FY25, annual report, page 3")
    assert block["Contingent matter with no amount"] == ("yes", "FY25, annual report, page 437, quote under Checks")
    assert block["Audit firm"][0] == "B S R & Co. LLP"
    assert block["Emphasis of matter"] == ("no", "FY25, annual report")
    lines = p.checks["analysts"]
    assert "forensic_notes: Check: contingent liabilities are 23.1% of net worth, above 20.0%." in lines
    assert ("forensic_notes: Check: the contingent liabilities note lists a matter with no amount (page 437): "
            "“A notice was received. Nothing was provided.”.") in lines


def test_page_never_reads_not_found_as_no(build):
    from smt.graph import run as graph_run
    from smt.report import NA, build_page

    nf = {**t("auditor_other_matter", FY25, None, None, None, verified=False), "check_note": "not found: x"}
    ctx = build(numbers() + [nf], extra=EXP)
    state = graph_run("X", tv.AS_OF, ctx.store, lake=ctx.lake, instrument_id=ISIN)
    block = {r.label: r.value for r in build_page(state, ctx.store, "abc1234").rows if r.group == "Governance and forensic"}
    for label in ("Emphasis of matter", "Auditor's Other Matter paragraph", "Contingent matter with no amount"):
        assert block[label].startswith(NA), label
    gaps = forensic_notes(ctx).could_not_check
    assert f"auditor other matter: {NOT_FOUND}" in gaps  # nothing to review on a not-found row


# ---------------------------------------------------------------- a total added by code from listed items

from smt.sources.annual_report import Extraction, extract_contingent_items, sum_item_rows  # noqa: E402

ITEM_PAGE = ("Contingencies (H crore)\n Indirect tax matters\n The Company has demands amounting to H1,446 crore and\n"
             "H1,190 crore as at March 31, 2026 and 2025, respectively.\n Other claims\n Claims aggregating H301 crore and "
             "H248 crore as at March 31, 2026 and 2025, respectively, against the Group.\n")


def item(label, fy, value, quote, page=7):
    return {"label": label, "fiscal_year_end": fy, "value": value, "unit": "crore", "page": page, "quote": quote}


def items_ex(items):
    import json
    ex = Extraction("TEST", ISIN, "x.pdf", "ab" * 32, FY, date(2026, 5, 15), "fake")
    ex.calls.append({"items": ["contingent_liabilities_total"], "pages": {"7": ITEM_PAGE}, "kind": "sum_items",
                     "response": json.dumps({"items": items})})
    return ex


GOOD = [item("Indirect tax matters", "2026-03-31", 1446, "demands amounting to H1,446 crore and"),
        item("Other claims", "2026-03-31", 301, "Claims aggregating H301 crore and H248 crore"),
        item("Indirect tax matters", "2025-03-31", 1190, "H1,190 crore as at March 31, 2026 and 2025"),
        item("Other claims", "2025-03-31", 248, "Claims aggregating H301 crore and H248 crore")]


def test_code_adds_the_listed_items_and_keeps_the_list():
    rows = {r["fiscal_year_end"]: r for r in fact_rows(items_ex(GOOD))}
    r26, r25 = rows[FY], rows[date(2025, 3, 31)]
    assert r26["value"] == pytest.approx(1747 * 1e7) and r25["value"] == pytest.approx(1438 * 1e7)  # 1,446 + 301; 1,190 + 248
    assert r26["verified"] is False and r26["quote"] is None
    assert r26["check_note"].startswith("needs review: sum of 2 listed items, added by code: Indirect tax matters 1,446")
    assert "count check" not in r26["check_note"]  # no count rule (owner's decision, 7 Dec 2026)


def test_a_failed_item_gives_no_total():
    bad = [dict(GOOD[0], quote="demands amounting to H1,464 crore and", value=1464)] + GOOD[1:]
    r = next(r for r in fact_rows(items_ex(bad)) if r["fiscal_year_end"] == FY)
    assert r["value"] is None and r["check_note"].startswith("items failed a check, no total")
    assert "quote is not on page 7 word for word" in r["check_note"]


def test_items_dry_run_makes_no_call(monkeypatch, tmp_path):
    monkeypatch.setenv("SMT_LLM_DRY_RUN", "1")
    llm = FakeLLM(FeatureStore(), {"report_facts": "{}"})
    ex = extract_contingent_items(llm, tmp_path / "none.pdf", "TEST", ISIN, FY, None, [1], ITEM_PAGE, pages=[ITEM_PAGE])
    assert llm.sent == 0 and llm.run_tokens == 0 and "amount_lines" not in ex.calls[0]
    rows, items_checked = sum_item_rows(ex, ex.calls[0], [FY])
    assert rows == [] and items_checked == []


def test_a_year_swap_fails_the_year_check():
    swapped = [dict(GOOD[1], fiscal_year_end="2025-03-31"), dict(GOOD[3], fiscal_year_end="2026-03-31")] + \
        [GOOD[0], GOOD[2]]
    rows = {r["fiscal_year_end"]: r for r in fact_rows(items_ex(swapped))}
    assert rows[FY]["value"] is None and "year check failed: the page gives 248 for 2025" in rows[FY]["check_note"]
    assert rows[date(2025, 3, 31)]["value"] is None


def test_analyst_marks_a_code_sum(build):
    row = dict(f("contingent_liabilities_total", FY25, 520), check_note="needs review: sum of 3 listed items, added "
               "by code: a; b; c", verified=True)
    _, r = run(build, [row] + AUDIT_ROWS)
    assert "Contingent liabilities Rs 520 crore (code sum of listed items, no printed total) (page 1" in r.finding


# ---------------------------------------------------------------- owner's decision: an item stays not found

from datetime import datetime, timezone  # noqa: E402

from smt.sources.owner_review import OwnerNotFound  # noqa: E402

NO_TOTAL = "not found: the note prints no total"


def test_owner_not_found_row_keeps_no_value():
    a = OwnerNotFound(ISIN, "related_party_purchases", FY, "the note prints no total", "owner, 7 Dec 2026",
                      was={"check_note": "not found on the pages sent", "value": None, "verified": False},
                      decided_at=datetime(2026, 12, 7, tzinfo=timezone.utc))
    (r,) = a.parse(a.fetch())
    assert r["value"] is None and r["value_text"] is None and r["verified"] is False and r["check_note"] == NO_TOTAL
    assert r["source_ref"] == "owner's decision: owner, 7 Dec 2026 (was: not found on the pages sent)"


def test_owner_not_found_never_overwrites_a_value():
    with pytest.raises(ValueError, match="not overwritten"):
        OwnerNotFound(ISIN, "related_party_purchases", FY, "x", "y", was={"value": 5.0, "verified": True})


def test_analyst_prints_the_not_found_reason(build):
    rows = [dict(f(it, FY25, 0, verified=False), value=None, unit=None, check_note=NO_TOTAL, extractor="owner")
            for it in ("related_party_purchases", "related_party_sales", "related_party_loans_outstanding")]
    _, r = run(build, [f("contingent_liabilities_total", FY25, 520)] + rows + AUDIT_ROWS)
    assert f"Related-party purchases: {NO_TOTAL}." in r.finding
    assert f"related party sales: {NO_TOTAL}" in r.could_not_check
    assert not any("waits for the owner's review" in g for g in r.could_not_check if "related party" in g)
