"""Business model, part 2: revenue by geography and the major-customer statement (annual report segment note).

Made-up pages that copy the layout of the TCS and TITAN FY26 consolidated segment notes (checked 9 Dec 2026). Round
numbers in crore so every share can be checked by hand. No real LLM call: the LLM's answer is written in the test.
"""

import json
from datetime import date, datetime, timezone

import pytest

from smt.analysts.base import AnalystContext
from smt.analysts.business_model import business_model, load_limits
from smt.data.adapter import ingest
from smt.data.lake import Lake
from smt.sources.annual_report import Extraction, ReportFactsRecord, fact_rows
from smt.sources.geography import (PASS_PREFIX, REC_FILED, REC_FILED_OI, REC_PRINTED, column_years, geo_rows,
                                   major_customer_by_code, row_amounts, segment_note_pages)
from smt.sources.owner_review import OwnerConfirmation, current_facts
from smt.store import FeatureStore

ISIN = "INE000T01011"
FY26, FY25 = date(2026, 3, 31), date(2025, 3, 31)
YEARS = [FY26, FY25]
HEAD = "Notes forming part of consolidated financial statements\n(H crore)\nYear ended \nMarch 31, 2026\nYear ended \nMarch 31, 2025\n"


def page(rows: str, total: str | None = "Total  1,000  800", heading: str = "") -> str:
    return HEAD + heading + rows + (f"\n{total}\n" if total else "\n") + \
        " Information regarding geographical revenue is as follows:\n"


TABLE = "Americas (1)  600  500\nIndia  400  300"  # FY26 1,000 (60% / 40%); FY25 800 (62.5% / 37.5%)


def answer(rows: list[tuple]) -> str:
    return json.dumps({"items": [{"label": lab, "fiscal_year_end": str(fy), "value": v, "unit": "crore", "page": 7,
                                  "quote": q} for lab, fy, v, q in rows], "not_found": []})


GOOD = [("Americas (1)", FY26, "600", "Americas (1)  600  500"), ("Americas (1)", FY25, "500", "Americas (1)  600  500"),
        ("India", FY26, "400", "India  400  300"), ("India", FY25, "300", "India  400  300")]


def extraction(text: str, rows: list[tuple], filed=(1000.0, 800.0), code_rows=None, other=None) -> Extraction:
    refs = {"filed_revenue_crore": {str(FY26): filed[0], str(FY25): filed[1]}}
    if other is not None:
        refs["filed_other_income_crore"] = {str(FY26): other[0], str(FY25): other[1]}
    ex = Extraction("TESTCO", ISIN, "t.pdf", "ab" * 32, FY26, date(2026, 5, 15), "model-x", code_rows=code_rows or [],
                    refs=refs)
    ex.calls.append({"items": ["geography_revenue"], "pages": {"7": text}, "response": answer(rows), "kind": "geo_items"})
    return ex


def result(text, rows=GOOD, filed=(1000.0, 800.0), other=None):
    ex = extraction(text, rows, filed, other=other)
    return geo_rows(ex, ex.calls[0], YEARS)


# ---------------------------------------------------------------- code checks on the rows

def test_regions_add_up_and_reconcile():
    rows, items, res = result(page(TABLE))
    assert all(i["why"] is None for i in items)
    assert res[FY26]["ok"] and res[FY25]["ok"]
    assert "FY26: 2 regions add up to Rs 1,000 crore; printed total Rs 1,000 crore (difference +0 crore); filed revenue " \
           "from operations Rs 1,000 crore (difference +0.00%)" == res[FY26]["summary"]
    assert {(r["entry_ref"], r["fiscal_year_end"]): r["value"] / 1e7 for r in rows} == {
        ("Americas", FY26): 600, ("Americas", FY25): 500, ("India", FY26): 400, ("India", FY25): 300}
    assert all(r["check_note"].startswith(PASS_PREFIX) and r["verified"] is False for r in rows)


def test_fails_to_reconcile_with_filed_revenue():
    # regions 1,000 against filed 1,006: 0.6% off, more than 0.5%; 1,005 (0.497%) is inside
    _, _, res = result(page(TABLE), filed=(1006.0, 800.0))
    assert not res[FY26]["ok"] and res[FY25]["ok"]
    assert "regions differ from filed revenue from operations Rs 1,006 crore by -6 crore (-0.60%), more than 0.5%" in \
        res[FY26]["problems"]
    assert result(page(TABLE), filed=(1005.0, 800.0))[2][FY26]["ok"]


def test_printed_total_that_does_not_match():
    rows, _, res = result(page(TABLE, total="Total  1,010  800"))
    assert not res[FY26]["ok"] and res[FY25]["ok"]
    assert "regions do not add up to the printed total Rs 1,010 crore (difference -10 crore)" in res[FY26]["problems"]
    assert all(r["check_note"].startswith("not confirmed: ") for r in rows if r["fiscal_year_end"] == FY26)


def test_no_printed_total_is_said_and_still_reconciles():
    _, _, res = result(page(TABLE, total=None))
    assert res[FY26]["ok"] and "no printed total" in res[FY26]["summary"]


def test_filed_revenue_not_loaded_is_not_reconciled():
    # owner's decision 2 (9 Dec 2026): without filed revenue, only an EXACT match to the printed total confirms
    _, _, res = result(page(TABLE, total=None), filed=(1000.0, None))
    assert res[FY26]["ok"] and not res[FY25]["ok"]
    assert ("revenue from operations for FY25 is not loaded from the filed results, and the regions do not equal a "
            "printed total exactly; not reconciled") in res[FY25]["problems"]
    # 500 + 300 = 800 against a printed 801: inside the rounding allowance, but not exact
    _, _, res = result(page(TABLE, total="Total  1,000  801"), filed=(1000.0, None))
    assert not res[FY25]["ok"] and res[FY25]["value_text"] is None


def test_printed_total_only_when_filed_revenue_is_not_loaded():
    rows, _, res = result(page(TABLE), filed=(1000.0, None))
    assert res[FY26]["ok"] and res[FY25]["ok"]
    assert res[FY25]["value_text"] == f"basis revenue from operations; {REC_PRINTED}"
    assert res[FY26]["value_text"] == f"basis revenue from operations; {REC_FILED}"
    assert "filed revenue from operations for FY25 not loaded: reconciled to the printed total only" in res[FY25]["summary"]
    fy25 = [r for r in rows if r["fiscal_year_end"] == FY25]
    assert all(r["check_note"].startswith(PASS_PREFIX) and r["value_text"].endswith(REC_PRINTED) for r in fy25)


def test_a_different_basis_is_not_confirmed():
    # a basis other than "including other income" still stops the confirmation
    _, _, res = result(page(TABLE, heading="Revenue (net of discounts)\n"), filed=(1000.0, 800.0))
    assert not res[FY26]["ok"] and not res[FY25]["ok"]
    assert "the table states a different basis: 'Revenue (net of discounts)'" in res[FY26]["problems"]
    assert "filed revenue from operations Rs 1,000 crore (difference +0.00%)" in res[FY26]["summary"]


def test_basis_including_other_income():
    # owner's decision 1 (9 Dec 2026), TITAN layout: regions 1,000 = revenue 990 + other income 10
    head = "Revenue (including other income)\n"
    rows, _, res = result(page(TABLE, heading=head), filed=(990.0, 790.0), other=(10.0, 10.0))
    assert res[FY26]["ok"] and res[FY25]["ok"]
    assert res[FY26]["value_text"] == f"basis Revenue (including other income); {REC_FILED_OI}"
    assert ("filed revenue from operations Rs 990 crore + other income Rs 10 crore = Rs 1,000 crore (difference +0.00%)"
            in res[FY26]["summary"])
    assert all(r["value_text"].endswith(REC_FILED_OI) for r in rows)
    # against revenue + other income 1,006 (0.6% off): not confirmed; 1,005 (0.497%) is inside
    _, _, res = result(page(TABLE, heading=head), filed=(996.0, 790.0), other=(10.0, 10.0))
    assert not res[FY26]["ok"]
    assert ("regions differ from filed revenue from operations Rs 996 crore + other income Rs 10 crore = Rs 1,006 crore "
            "by -6 crore (-0.60%), more than 0.5%") in res[FY26]["problems"]
    assert result(page(TABLE, heading=head), filed=(995.0, 790.0), other=(10.0, 10.0))[2][FY26]["ok"]
    # other income not loaded: not reconciled (never zero)
    _, _, res = result(page(TABLE, heading=head), filed=(990.0, 790.0))
    assert not res[FY26]["ok"]
    assert ("the table is 'Revenue (including other income)' and other income for FY26 is not loaded from the filed "
            "results; not reconciled") in res[FY26]["problems"]
    # filed revenue not loaded: the printed-total rule, basis kept
    _, _, res = result(page(TABLE, heading=head), filed=(990.0, None), other=(10.0, None))
    assert res[FY25]["value_text"] == f"basis Revenue (including other income); {REC_PRINTED}"


def test_year_check_on_region_rows():
    # the LLM gives the FY25 number as FY26: the number is in the quote, but in the other year's column
    swapped = [("Americas (1)", FY26, "500", "Americas (1)  600  500")] + GOOD[1:]
    _, items, res = result(page(TABLE), swapped)
    assert items[0]["why"] == "year check failed: the 2026 column holds 600, not 500"
    assert not res[FY26]["ok"] and res[FY25]["ok"]
    # columns printed the other way round (2025 first): the same rows now fail
    flipped = page(TABLE).replace("March 31, 2026\nYear ended \nMarch 31, 2025", "March 31, 2025\nYear ended \nMarch 31, 2026")
    assert column_years(flipped, "India  400  300") == [2025, 2026]
    _, items, _ = result(flipped)
    assert all((i["why"] or "").startswith("year check failed") for i in items)


GAP_ROWS = [("Americas", FY26, "6,000", "Americas  6,000  5,000"), ("Americas", FY25, "5,000", "Americas  6,000  5,000"),
            ("Others", FY26, "4,000", "Others  4,000  3 000"), ("Others", FY25, "3,000", "Others  4,000  3 000")]


def test_number_with_a_gap_is_not_verified():
    # TCS FY26 report, page 226: "Others  28,781  25 907". Read as one number, 3,000 does NOT make the rows equal the
    # printed total 8,001 exactly (inside the rounding allowance, but the gap rule needs exact): not verified
    text = page("Americas  6,000  5,000\nOthers  4,000  3 000", total="Total  10,000  8,001")
    assert row_amounts("Others  28,781  25 907", "Others") == [(28781, False, "28,781"), (25907, True, "25 907")]
    _, items, res = result(text, GAP_ROWS, filed=(10000.0, None))
    assert [i["why"] for i in items][2] is None  # the FY26 number in the same row is fine
    assert items[3]["why"] is None and items[3]["gap"] == "3 000"
    assert res[FY26]["ok"] and not res[FY25]["ok"]
    assert ("a number printed with a gap may be read as one number only when the rows then equal the printed total "
            "exactly") in res[FY25]["problems"]
    # also with filed revenue loaded and inside 0.5%: the gap rule still needs the printed total exactly
    _, _, res = result(text, GAP_ROWS, filed=(10000.0, 8000.0))
    assert not res[FY25]["ok"]
    # the LLM gives another value for the gap number: it fails the number check, nothing is read as one number
    _, items, _ = result(text, GAP_ROWS[:3] + [("Others", FY25, "3,001", "Others  4,000  3 000")], filed=(10000.0, None))
    assert items[3]["why"] == "value 3001 is not a number in the quote" and items[3]["value"] is None


def test_number_with_a_gap_that_makes_the_total_exact():
    # owner's decision 2: read as one number, 3,000 makes 5,000 + 3,000 = 8,000 = printed total exactly
    text = page("Americas  6,000  5,000\nOthers  4,000  3 000", total="Total  10,000  8,000")
    rows, _, res = result(text, GAP_ROWS, filed=(10000.0, None))
    assert res[FY25]["ok"]
    assert "read as one number: Others '3 000'" in res[FY25]["summary"]
    assert res[FY25]["value_text"] == f"basis revenue from operations; {REC_PRINTED}"
    assert {r["entry_ref"]: r["value"] / 1e7 for r in rows if r["fiscal_year_end"] == FY25} == {"Americas": 5000,
                                                                                                  "Others": 3000}


def test_footnote_marks_and_note_references_are_not_amounts():
    assert [v for v, _, _ in row_amounts("Others {refer note (b) below}  4,368  2,574", "Others {refer note (b) below}")] \
        == [4368, 2574]
    assert [v for v, _, _ in row_amounts("Americas (1)  1,34,998  1,27,870", "Americas (1)")] == [134998, 127870]


def test_quote_not_on_the_page_fails():
    bad = [("India", FY26, "400", "India  400  301")] + GOOD[:2]
    _, items, _ = result(page(TABLE), bad)
    assert items[0]["why"] == "quote is not on page 7 word for word"


# ---------------------------------------------------------------- the major-customer sentence (code only)

NOTE = ("Notes forming part of consolidated financial statements\n19) Segment information\n Operating segments are ...\n"
        " Information about major customers\n {sentence}\n20) Commitments and contingencies\n")


def test_major_customer_no():
    pages = ["Cover", NOTE.format(sentence="No single customer represents 10% or more of the Group’s total revenue for "
                                            "the years ended March 31, 2026 and 2025, respectively.")]
    assert segment_note_pages(pages) == [2]
    r = major_customer_by_code(pages)
    assert r["value_text"] == "no" and r["page"] == 2
    assert r["quote"] == ("No single customer represents 10% or more of the Group’s total revenue for the years ended "
                          "March 31, 2026 and 2025, respectively.")
    assert r["check_note"].startswith("proposed by code")


def test_major_customer_yes():
    pages = [NOTE.format(sentence="Revenue from one customer amounted to 12% of the Group’s total revenue, above 10%.")]
    r = major_customer_by_code(pages)
    assert r["value_text"] == "yes" and r["check_note"].startswith("proposed by code")
    # no share or amount named and no denial: held for review with no answer, never confirmable
    pages = [NOTE.format(sentence="Revenue from one customer is 10% or more of the Group’s total revenue.")]
    r = major_customer_by_code(pages)
    assert r["value_text"] is None and r["check_note"].startswith("needs review")


def test_major_customer_not_found_is_never_no():
    # TITAN FY26: the note's 10% sentence is about markets outside India, not customers
    pages = [NOTE.format(sentence="Details of markets outside India are not disclosed as they do not account for more "
                                  "than 10% of the total segment revenues.")]
    r = major_customer_by_code(pages)
    assert r["value_text"] is None and r["check_note"].startswith("not found: no sentence about customers")
    # a receivables sentence (no "revenue") does not count either
    pages = [NOTE.format(sentence="No single customer contributes to more than 10% of outstanding trade receivables.")]
    assert major_customer_by_code(pages)["value_text"] is None
    # standalone notes are not searched
    r = major_customer_by_code([NOTE.replace("consolidated", "standalone").format(
        sentence="No single customer represents 10% or more of the Company’s total revenue.")])
    assert r["value_text"] is None and "no segment note" in r["check_note"]


# ---------------------------------------------------------------- stored rows and the analyst

AS_OF = date(2026, 12, 9)


def stored_lake(tmp_path, text=None, rows=GOOD, confirm=(FY26, FY25), customer="no", confirmed_at=None,
                filed=(1000.0, 800.0), other=None):
    lake = Lake(tmp_path / "lake")
    sentence = {"no": "No single customer represents 10% or more of the Group’s total revenue.",
                "yes": "Revenue from one customer was 12% of the Group’s total revenue, above 10%."}.get(customer)
    code = [major_customer_by_code([NOTE.format(sentence=sentence)])] if sentence else []
    ex = extraction(text or page(TABLE), rows, code_rows=code, filed=filed, other=other)
    ingest(ReportFactsRecord(ex), lake)
    at = confirmed_at or datetime(2026, 12, 8, 6, tzinfo=timezone.utc)
    for r in current_facts(lake, ISIN):
        ok = r["item"] == "major_customer" and r["value_text"] is not None or \
            r["item"] == "geography_revenue" and r["fiscal_year_end"] in confirm and r["check_note"].startswith(PASS_PREFIX)
        if ok:
            ingest(OwnerConfirmation(r, "test", confirmed_at=at), lake)
    return lake


def analyse(lake, as_of=AS_OF):
    store = FeatureStore()
    r = business_model(AnalystContext(symbol="TESTCO", as_of=as_of, store=store, lake=lake, instrument_id=ISIN))
    feats = {k: (store.get_feature_asof(ISIN, k, as_of) or {}).get("value")
             for k in ("bm_home_revenue_share", "bm_top_region_share", "bm_major_customer")}
    return r, feats


def test_analyst_regions_shares_and_change(tmp_path):
    r, feats = analyse(stored_lake(tmp_path))
    assert ("Revenue by region (FY26, annual report segment note page 7, consolidated; shares are of the regions' total "
            "Rs 1,000 crore), largest first: Americas Rs 600 crore (60.0%, -2.5 points against FY25); India Rs 400 crore "
            "(40.0%, +2.5 points against FY25).") in r.finding
    assert "India 40.0% of revenue by region; outside India 60.0%." in r.finding
    assert ("Large customers (FY26, page 1): no, in the company's words “No single customer represents 10% or more of "
            "the Group’s total revenue.”") in r.finding
    assert feats == {"bm_home_revenue_share": pytest.approx(0.40), "bm_top_region_share": pytest.approx(0.60),
                     "bm_major_customer": 0.0}
    assert "Not done yet (in the annual report, next task): product and client detail." in r.finding
    assert "revenue by geography" not in r.finding.split("Not done yet")[1]
    assert r.finding.count("Check:") == 1  # Americas 60% is above 50%; India is home; no share moved more than 5 points
    assert "Check: one region outside India (Americas) is 60.0% of revenue, above 50.0%." in r.finding
    assert any(e.ref == f"report_facts/{ISIN}/geography_revenue/2026-03-31" for e in r.evidence)


def test_analyst_customer_yes_gives_a_check(tmp_path):
    r, feats = analyse(stored_lake(tmp_path, customer="yes"))
    assert "Check: a customer is at 10.0% or more of revenue (the company's own sentence, page 1)." in r.finding
    assert feats["bm_major_customer"] == 1.0


@pytest.mark.parametrize("ame,fires", [(500, False), (501, True)])
def test_region_outside_home_limit_just_inside_and_outside(tmp_path, ame, fires):
    # 500 of 1,000 = 50.0%: not above the limit; 501 of 1,001 = 50.05%: above
    tot = ame + 500
    text = page(f"Americas  {ame}  500\nIndia  500  500", total=f"Total  {tot:,}  1,000")
    rows = [("Americas", FY26, str(ame), f"Americas  {ame}  500"), ("Americas", FY25, "500", f"Americas  {ame}  500"),
            ("India", FY26, "500", "India  500  500"), ("India", FY25, "500", "India  500  500")]
    lake = Lake(tmp_path / "lake")
    ex = extraction(text, rows, filed=(float(tot), 1000.0))
    ingest(ReportFactsRecord(ex), lake)
    for r in current_facts(lake, ISIN):
        ingest(OwnerConfirmation(r, "t", confirmed_at=datetime(2026, 12, 8, tzinfo=timezone.utc)), lake)
    r, _ = analyse(lake)
    assert ("Check: one region outside India (Americas) is" in r.finding) is fires


@pytest.mark.parametrize("ame,fires", [(550, False), (551, True)])
def test_share_move_limit_just_inside_and_outside(tmp_path, ame, fires):
    # FY25 Americas 50.0%; FY26 550 of 1,000 = 55.0% (moved 5.0 points: not above); 551 of 1,000 = 55.1% (above)
    text = page(f"Americas  {ame}  500\nIndia  {1000 - ame}  500")
    rows = [("Americas", FY26, str(ame), f"Americas  {ame}  500"), ("Americas", FY25, "500", f"Americas  {ame}  500"),
            ("India", FY26, str(1000 - ame), f"India  {1000 - ame}  500"),
            ("India", FY25, "500", f"India  {1000 - ame}  500")]
    lake = Lake(tmp_path / "lake")
    ingest(ReportFactsRecord(extraction(text, rows, filed=(1000.0, 1000.0))), lake)
    for r in current_facts(lake, ISIN):
        ingest(OwnerConfirmation(r, "t", confirmed_at=datetime(2026, 12, 8, tzinfo=timezone.utc)), lake)
    r, _ = analyse(lake)
    assert ("Check: the share of Americas moved" in r.finding) is fires
    if fires:
        assert "Check: the share of Americas moved +5.1 points in a year (FY25 to FY26), more than 5 points." in r.finding


def test_unverified_rows_are_ignored(tmp_path):
    # nothing confirmed: the rows are stored but never used; the page says not found and why the rows are held
    r, feats = analyse(stored_lake(tmp_path, confirm=(), customer=None,
                                   text=page(TABLE, total="Total  1,010  800")))
    assert "Revenue by region: not found in the verified annual report facts (rows for FY26 held, not verified: " \
           "regions do not add up to the printed total Rs 1,010 crore (difference -10 crore))." in r.finding
    assert "Large customers: not found in the verified annual report facts." in r.finding
    assert feats == {"bm_home_revenue_share": None, "bm_top_region_share": None, "bm_major_customer": None}
    assert "Not done yet (in the annual report, next task): revenue by geography; customers above 10% of revenue; " \
           "product and client detail." in r.finding


def test_only_the_latest_year_verified_gives_no_change_in_share(tmp_path):
    r, _ = analyse(stored_lake(tmp_path, confirm=(FY26,)))
    assert "Americas Rs 600 crore (60.0%); India Rs 400 crore (40.0%)." in r.finding
    assert "Change in share against FY25: not computed (FY25 region rows not all verified)." in r.finding


def test_as_of_respected(tmp_path):
    # confirmed on 8 Dec 2026 at 06:00 UTC: a run as of 7 Dec sees only the unconfirmed rows
    lake = stored_lake(tmp_path)
    r, feats = analyse(lake, as_of=date(2026, 12, 7))
    assert "Revenue by region: not found" in r.finding and feats["bm_top_region_share"] is None
    r, feats = analyse(lake, as_of=date(2026, 12, 8))
    assert "Revenue by region (FY26" in r.finding


def test_payload_parses_again_and_old_payloads_are_unchanged():
    ex = extraction(page(TABLE), GOOD, code_rows=[major_customer_by_code([NOTE.format(
        sentence="No single customer represents 10% or more of the Group’s total revenue.")])])
    a = ReportFactsRecord(ex)
    assert a.parse(a.fetch()) == fact_rows(ex)
    assert b'"refs"' in a.fetch()
    plain = Extraction("TESTCO", ISIN, "t.pdf", "ab" * 32, FY26, date(2026, 5, 15), "model-x")
    assert b'"refs"' not in ReportFactsRecord(plain).fetch()  # older extractions keep their bytes


def test_limits():
    assert load_limits()["limits"]["region_outside_home_share"] == 0.50


def test_page_region_table_and_customer_line(tmp_path):
    from smt.report import region_table
    r, _ = analyse(stored_lake(tmp_path))
    head, rows = region_table(r.finding)[0]
    assert head == ["Region (FY26)", "Revenue", "Share", "Change in share"]
    assert rows == [["Americas", "Rs 600 crore", "60.0%", "-2.5 points against FY25"],
                    ["India", "Rs 400 crore", "40.0%", "+2.5 points against FY25"]]
    assert region_table("Revenue by region: not found in the verified annual report facts.") == []


def test_geoconfirm_only_when_every_check_passed(tmp_path, monkeypatch, capsys):
    from smt import report_facts
    lake = stored_lake(tmp_path, confirm=(), customer=None, text=page(TABLE, total="Total  1,010  800"))
    monkeypatch.setenv("SMT_LAKE_PATH", str(tmp_path / "lake"))
    with pytest.raises(SystemExit):  # FY26 fails the printed total: refused, nothing stored
        report_facts.main(["geoconfirm", "TESTCO", "--isin", ISIN, "--fy-end", "2026-03-31", "--item",
                           "geography_revenue", "--note", "t"])
    assert "not confirmed, a row did not pass every check" in capsys.readouterr().err
    report_facts.main(["geoconfirm", "TESTCO", "--isin", ISIN, "--fy-end", "2025-03-31", "--item", "geography_revenue",
                       "--note", "t"])  # FY25 passed every check
    got = {(r["fiscal_year_end"], r["entry_ref"]): r["verified"] for r in current_facts(lake, ISIN)
           if r["item"] == "geography_revenue"}
    assert got == {(FY26, "Americas"): False, (FY26, "India"): False, (FY25, "Americas"): True, (FY25, "India"): True}


@pytest.mark.parametrize("sentence,want", [
    ("One customer accounted for 18% of the Group’s revenue; no other customer accounted for 10% or more of revenue.",
     "yes"),
    ("Revenue from one customer, not a related party, was Rs 9,000 crore, more than 10% of total revenue.", "yes"),
    ("None of the customers accounted for 10% or more of the Group’s revenue.", "no"),
    ("Revenue from customers is not split, and the 10% line on total revenue is not applied.", None),
])
def test_major_customer_a_denial_word_alone_is_not_no(sentence, want):
    # red team (9 Dec 2026): "no" was decided by any denial word in the sentence
    r = major_customer_by_code([NOTE.format(sentence=sentence)])
    assert r["value_text"] == want
    if want is None:
        assert r["check_note"].startswith("needs review") and r["quote"] is not None


def test_regions_from_two_extractions_are_never_added(tmp_path):
    # red team (9 Dec 2026): a later report renames "India" to "India and others"; the old verified row stays current
    lake = stored_lake(tmp_path, confirm=(FY26,))
    text2 = page("Americas  600  500\nIndia and others  400  300")
    rows2 = [("Americas", FY26, "600", "Americas  600  500"), ("India and others", FY26, "400", "India and others  400  300")]
    ex = extraction(text2, rows2)
    ex.pdf_sha256 = "cd" * 32
    ingest(ReportFactsRecord(ex), lake)
    for r in current_facts(lake, ISIN):
        if r["item"] == "geography_revenue" and r["fiscal_year_end"] == FY26 and not r["verified"]:
            ingest(OwnerConfirmation(r, "t", confirmed_at=datetime(2026, 12, 8, 7, tzinfo=timezone.utc)), lake)
    r, feats = analyse(lake)
    assert "Revenue by region: not found" in r.finding and feats["bm_top_region_share"] is None


def test_evidence_is_dated_by_the_row_not_the_run(tmp_path):
    r, _ = analyse(stored_lake(tmp_path), as_of=date(2026, 12, 20))
    ev = [e for e in r.evidence if e.ref.startswith("report_facts/")]
    assert {e.as_of for e in ev} == {date(2026, 12, 8)}


# ---------------------------------------------------------------- the owner's two decisions, in the analyst

def test_analyst_change_in_share_with_a_year_reconciled_to_the_printed_total_only(tmp_path):
    # decision 2: FY25 revenue not loaded; 500 + 300 = 800 = printed total exactly, so FY25 is confirmed and the change
    # in share runs
    r, _ = analyse(stored_lake(tmp_path, filed=(1000.0, None)))
    assert "Americas Rs 600 crore (60.0%, -2.5 points against FY25)" in r.finding
    assert "Region table basis (FY25): revenue from operations; reconciled to the printed total only." in r.finding
    assert "Region table basis (FY26)" not in r.finding  # plain basis, reconciled to filed revenue: nothing to add
    assert "Change in share against FY25: not computed" not in r.finding


def test_analyst_basis_including_other_income_is_printed(tmp_path):
    # decision 1: regions 1,000 = revenue 990 + other income 10; FY25 800 = 790 + 10. Shares of the table's own total
    head = "Revenue (including other income)\n"
    r, feats = analyse(stored_lake(tmp_path, text=page(TABLE, heading=head), filed=(990.0, 790.0), other=(10.0, 10.0)))
    assert ("Region table basis (FY26): Revenue (including other income), as the table heading says; reconciled to "
            "filed revenue from operations plus other income.") in r.finding
    assert "shares are of the regions' total Rs 1,000 crore" in r.finding
    assert feats["bm_top_region_share"] == pytest.approx(0.60)
    assert "-2.5 points against FY25" in r.finding


def test_analyst_two_years_on_different_bases_give_no_change_in_share(tmp_path):
    # FY26 from a report whose table includes other income; FY25 from another report on plain revenue
    head = "Revenue (including other income)\n"
    lake = stored_lake(tmp_path, text=page(TABLE, heading=head), filed=(990.0, 790.0), other=(10.0, 10.0),
                       confirm=(FY26,))
    ex = extraction(page(TABLE), GOOD)
    ex.pdf_sha256 = "cd" * 32
    ingest(ReportFactsRecord(ex), lake)
    for r in current_facts(lake, ISIN):
        if r["item"] == "geography_revenue" and r["fiscal_year_end"] == FY25:
            ingest(OwnerConfirmation(r, "t", confirmed_at=datetime(2026, 12, 8, 7, tzinfo=timezone.utc)), lake)
    r, _ = analyse(lake)
    assert ("Change in share against FY25: not computed (the two years' tables have different bases: Revenue "
            "(including other income); revenue from operations).") in r.finding
    assert "points against FY25" not in r.finding and "moved" not in r.finding


def test_page_shows_the_region_basis_note(tmp_path):
    import re as _re
    r, _ = analyse(stored_lake(tmp_path, filed=(1000.0, None)))
    assert _re.findall(r"Region table basis \(FY\d\d\): [^.]*\.", r.finding) == [
        "Region table basis (FY25): revenue from operations; reconciled to the printed total only."]


def test_not_including_other_income_still_blocks():
    _, _, res = result(page(TABLE, heading="Revenue (not including other income)\n"), filed=(990.0, 790.0),
                       other=(10.0, 10.0))
    assert not res[FY26]["ok"]
    assert "the table states a different basis: 'Revenue (not including other income)'" in res[FY26]["problems"]
