"""Business model, part 1: segment values from results filings and the business_model analyst.

Made-up filings that copy the structure of real NSE results XBRL (segment members on ReportableSegmentsAxis, result on
ReportableSegmentsFinanceCostsAxis, assets and liabilities as instants, InterSegmentRevenue with no member; checked on
TCS, TITAN and M&MFIN files, 7 Dec 2026). Round numbers in crore so every share can be checked by hand.
"""

import json
from datetime import date
from pathlib import Path

import pytest

from smt.analysts.base import AnalystContext
from smt.analysts.business_model import business_model, load_limits, match_key
from smt.data.adapter import ingest
from smt.data.lake import Lake
from smt.sources.nse_results import (NseResultsSegmentValuesFile, NseResultsXbrlFile, ResultsFileError,
                                     parse_results_xbrl, parse_segment_values, reconcile)
from smt.store import FeatureStore

CR = 10_000_000
ISIN = "INE000T01011"
NS = "http://www.sebi.gov.in/xbrl/2025-05-31/in-capmkt"
QUARTERS = {  # quarter end -> (quarter start, financial year start, board meeting day)
    "2025-09-30": ("2025-07-01", "2025-04-01", "2025-10-15"), "2025-12-31": ("2025-10-01", "2025-04-01", "2026-01-15"),
    "2026-03-31": ("2026-01-01", "2025-04-01", "2026-04-15"), "2026-06-30": ("2026-04-01", "2026-04-01", "2026-07-15"),
    "2026-09-30": ("2026-07-01", "2026-04-01", "2026-10-15"), "2024-09-30": ("2024-07-01", "2024-04-01", "2024-10-15"),
    "2024-12-31": ("2024-10-01", "2024-04-01", "2025-01-15"), "2025-03-31": ("2025-01-01", "2024-04-01", "2025-04-15"),
    "2025-06-30": ("2025-04-01", "2025-04-01", "2025-07-15"),
}
AS_OF = date(2026, 11, 2)


def _ctx(cid, start, end, axis=None, member=None, instant=False):
    seg = (f'<xbrli:segment><xbrldi:explicitMember dimension="in-capmkt:{axis}">in-capmkt:{member}'
           f'</xbrldi:explicitMember></xbrli:segment>') if axis else ""
    per = f"<xbrli:instant>{end}</xbrli:instant>" if instant else \
        f"<xbrli:startDate>{start}</xbrli:startDate><xbrli:endDate>{end}</xbrli:endDate>"
    return (f'<xbrli:context id="{cid}"><xbrli:entity><xbrli:identifier scheme="x">1</xbrli:identifier>{seg}'
            f'</xbrli:entity><xbrli:period>{per}</xbrli:period></xbrli:context>')


def filing(end, revenue, segments, *, inter=None, assets=None, liabilities=None, extra_pl=(), ytd=None,
           consolidated=True):
    """segments: [(name, revenue, result)] in crore. assets / liabilities: [value per segment] or None.
    ytd: (revenue, [(revenue, result) per segment]) for a year-to-date context ("Four..." ids)."""
    start, fy, board = QUARTERS[end]
    n = lambda tag, cid, v: f'<f:{tag} contextRef="{cid}" unitRef="INR" decimals="-7">{v * CR:.0f}</f:{tag}>'  # noqa
    t = lambda tag, v, cid="OneD": f'<f:{tag} contextRef="{cid}">{v}</f:{tag}>'  # noqa
    body = [_ctx("OneD", start, end), _ctx("OneI", None, end, instant=True), _ctx("FourD", fy, end),
            t("Symbol", "TESTCO"), t("ISIN", ISIN), t("NatureOfReportStandaloneConsolidated",
                                                      "Consolidated" if consolidated else "Standalone"),
            t("DateOfStartOfFinancialYear", fy), t("DateOfEndOfReportingPeriod", end),
            t("DateOfEndOfBoardMeeting", board), t("EndTimeOfBoardMeeting", "18:00:00"),
            n("RevenueFromOperations", "OneD", revenue), n("ProfitLossForPeriod", "OneD", revenue / 10)]
    body += [n(tag, "OneD", v) for tag, v in extra_pl]
    for i, (name, rev, res) in enumerate(segments, 1):
        m = f"ReportableSegments{i}Member"
        body += [_ctx(f"OneReportable{i}D", start, end, "ReportableSegmentsAxis", m),
                 _ctx(f"OneReportableFinance{i}D", start, end, "ReportableSegmentsFinanceCostsAxis", m),
                 t("DescriptionOfReportableSegment", name, f"OneReportable{i}D"),
                 n("SegmentRevenue", f"OneReportable{i}D", rev), n("SegmentProfitLossBeforeTaxAndFinanceCosts",
                                                                   f"OneReportableFinance{i}D", res)]
        for item, vals, axis in (("SegmentAssets", assets, "ReportableSegmentAssetsAxis"),
                                 ("SegmentLiabilities", liabilities, "ReportableSegmentLiabilitiesAxis")):
            if vals is not None:
                body += [_ctx(f"I{item}{i}", None, end, axis, m, instant=True), n(item, f"I{item}{i}", vals[i - 1])]
    if inter is not None:
        body.append(n("InterSegmentRevenue", "OneD", inter))
    body.append(n("SegmentRevenue", "OneD", sum(s[1] for s in segments)))  # the filed total (not stored)
    if ytd:
        body.append(n("RevenueFromOperations", "FourD", ytd[0]))
        for i, (rev, res) in enumerate(ytd[1], 1):
            m = f"ReportableSegments{i}Member"
            body += [_ctx(f"FourReportable{i}D", fy, end, "ReportableSegmentsAxis", m),
                     n("SegmentRevenue", f"FourReportable{i}D", rev)]
    return (f'<?xml version="1.0"?><xbrli:xbrl xmlns:xbrli="http://www.xbrl.org/2003/instance" '
            f'xmlns:xbrldi="http://xbrl.org/2006/xbrldi" xmlns:f="{NS}">' + "".join(body) + "</xbrli:xbrl>").encode()


def load(tmp_path, files, lake=None):
    lake = lake or Lake(tmp_path / "lake")
    for k, x in enumerate(files):
        f = tmp_path / f"f{k}.xml"
        f.write_bytes(x)
        ingest(NseResultsXbrlFile(f), lake)
        ingest(NseResultsSegmentValuesFile(f), lake)
    return lake


def run(tmp_path, files, as_of=AS_OF):
    lake = load(tmp_path, files)
    store = FeatureStore()
    ctx = AnalystContext(symbol="TESTCO", as_of=as_of, store=store, lake=lake, instrument_id=ISIN)
    r = business_model(ctx)
    feats = {k: (store.get_feature_asof(ISIN, k, as_of) or {}).get("value") for k in
             ("bm_top_segment_share", "bm_top2_segment_share", "bm_top_profit_share", "bm_segment_count")}
    return r, feats


SEGS = [("Alpha", 600, 120), ("Beta", 300, 30), ("Gamma", 100, -10)]  # 1,000 in all; results 140
FOUR = ["2025-12-31", "2026-03-31", "2026-06-30", "2026-09-30"]


# ---------------------------------------------------------------- reader and reconciliation

def test_reconciles_and_stores_each_segment():
    rf, vals, recon = parse_segment_values(filing("2026-09-30", 1000, SEGS))
    got = sorted((v.segment, v.item, v.value / CR) for v in vals)
    assert got == [("Alpha", "result", 120), ("Alpha", "revenue", 600), ("Beta", "result", 30), ("Beta", "revenue", 300),
                   ("Gamma", "result", -10), ("Gamma", "revenue", 100)]
    ok, note = recon[(date(2026, 7, 1), date(2026, 9, 30))]
    assert ok and note.startswith("reconciled: segments Rs 1,000.00 crore, no inter-segment line filed")


def test_fails_to_reconcile_and_is_not_used(tmp_path):
    ok, note = parse_segment_values(filing("2026-09-30", 990, SEGS))[2][(date(2026, 7, 1), date(2026, 9, 30))]
    assert not ok and "gap +1.01%" in note  # 1,000 / 990 - 1 = 1.01%, above 0.5%
    r, feats = run(tmp_path, [filing("2026-09-30", 990, SEGS)])
    assert "0 of 4 reconciled and used" in r.finding and "Not computed: no reconciled quarter" in r.finding
    assert feats["bm_top_segment_share"] is None
    assert any("2026-09-30: not reconciled" in g for g in r.could_not_check)


def test_tolerance_edges():
    assert reconcile(1005 * CR, None, 1000 * CR)[0]  # +0.50%: inside
    assert not reconcile(1006 * CR, None, 1000 * CR)[0]  # +0.60%: outside
    assert not reconcile(1000 * CR, None, None)[0] and not reconcile(None, None, 1000 * CR)[0]


def test_inter_segment_line_is_taken_off():
    segs = [("Alpha", 700, 70), ("Beta", 350, 35)]  # 1,050 gross; inter-segment 50; revenue 1,000
    ok, note = parse_segment_values(filing("2026-09-30", 1000, segs, inter=50))[2][(date(2026, 7, 1), date(2026, 9, 30))]
    assert ok and "less inter-segment Rs 50.00 crore = Rs 1,000.00 crore" in note
    assert not parse_segment_values(filing("2026-09-30", 1000, segs))[2][(date(2026, 7, 1), date(2026, 9, 30))][0]


def test_unallocated_member_is_not_a_segment():
    segs = SEGS + [("Corporate (unallocated)", 40, 35)]
    _, vals, recon = parse_segment_values(filing("2026-09-30", 1000, segs))
    assert {v.line_kind for v in vals if v.segment == "Corporate (unallocated)"} == {"unallocated"}
    ok, note = recon[(date(2026, 7, 1), date(2026, 9, 30))]
    assert ok and note.endswith("unallocated line Rs 40.00 crore left out")


def test_assets_filed_as_all_zero_are_not_stored_and_real_ones_are():
    _, vals, _ = parse_segment_values(filing("2026-09-30", 1000, SEGS, assets=[0, 0, 0], liabilities=[50, 20, 0]))
    assert not [v for v in vals if v.item == "assets"]  # all zero: not reported, never stored as zero
    assert sorted(v.value / CR for v in vals if v.item == "liabilities") == [0, 20, 50]  # one real zero kept


def test_year_to_date_context_is_stored_as_year_to_date():
    x = filing("2026-09-30", 1000, SEGS, ytd=(1900, [(1150, 0), (560, 0), (190, 0)]))
    rows = NseResultsSegmentValuesFile("x").parse(x)
    ytd = sorted((r["segment_name"], r["value"] / CR) for r in rows if r["period_type"] == "H" and r["item"] == "revenue")
    assert ytd == [("Alpha", 1150), ("Beta", 560), ("Gamma", 190)]
    assert all(r["reconciled"] for r in rows if r["period_type"] == "H")  # 1,900 = 1,900


def test_two_members_with_one_name_are_kept_apart():
    _, vals, _ = parse_segment_values(filing("2026-09-30", 1000, [("Others", 500, 50), ("Others", 500, 40)]))
    assert sorted({v.segment for v in vals}) == ["Others (ReportableSegments1Member)", "Others (ReportableSegments2Member)"]


def _fin(lake):
    return lake.query("SELECT instrument_id, period_end, period_type, statement, consolidated, line_item, value, "
                      f"epoch(published_at), raw_sha256, source FROM {lake.read_sql('financials')} ORDER BY ALL")


def test_plain_financials_are_unchanged_by_the_segment_reader(tmp_path):
    """Same file, loaded the old way (plain facts only) and the new way (plus segment values): financials match."""
    x = filing("2026-09-30", 1000, SEGS, inter=0, assets=[10, 5, 1])
    old, new = Lake(tmp_path / "old"), Lake(tmp_path / "new")
    f = tmp_path / "a.xml"
    f.write_bytes(x)
    ingest(NseResultsXbrlFile(f), old)
    ingest(NseResultsXbrlFile(f), new)
    ingest(NseResultsSegmentValuesFile(f), new)
    assert _fin(old) == _fin(new) and len(_fin(new)) == 4  # revenue, profit, the filed segment total, inter-segment
    # no single segment's value ever reaches the plain facts (only the filed total, which has no member)
    assert not any(f.value in (600 * CR, 300 * CR, 120 * CR) for f in parse_results_xbrl(x).facts)


def test_rebuild_reads_stored_raw_files_only(tmp_path):
    from smt.data_cli import rebuild_segment_values
    lake = Lake(tmp_path / "lake")
    f = tmp_path / "a.xml"
    f.write_bytes(filing("2026-09-30", 1000, SEGS))
    ingest(NseResultsXbrlFile(f), lake)  # loaded before segment values existed
    f.unlink()  # the original file is gone: only the stored raw copy remains
    before = _fin(lake)
    out = rebuild_segment_values(lake)
    assert [(s, ok) for s, _, _, ok, _ in out] == [("TESTCO", True)]
    assert lake.query(f"SELECT count(*) FROM {lake.read_sql('segment_values')}")[0][0] == 6
    assert _fin(lake) == before


def test_member_with_two_names_fails_loudly():
    x = filing("2026-09-30", 1000, SEGS).replace(b"</xbrli:xbrl>", (
        '<f:DescriptionOfReportableSegment contextRef="OneReportableFinance1D">Alpha 2</f:DescriptionOfReportableSegment>'
        "</xbrli:xbrl>").encode())
    with pytest.raises(ResultsFileError, match="two names"):
        parse_segment_values(x)


def test_footnote_marks_do_not_split_a_segment():
    assert match_key("Jewellery (refer note 4)") == match_key("Jewellery") == match_key("Jewellery #")
    assert match_key("Corporate") != match_key("Corporate (unallocated)")


# ---------------------------------------------------------------- analyst

def test_shares_and_margins_by_hand(tmp_path):
    r, feats = run(tmp_path, [filing(q, 1000, SEGS) for q in FOUR])
    # 4 quarters: Alpha 2,400 of 4,000 = 60.0%; Beta 1,200 = 30.0%; Gamma 400 = 10.0%
    # results: Alpha 480 (margin 480 / 2,400 = 20.0%), Beta 120 (10.0%), Gamma -40 (-10.0%); net 560
    # profit share: Gamma has a loss, so the base is the profit-making segments, 480 + 120 = 600: 480 / 600 = 80.0%
    assert ("Segments, largest first: Alpha Rs 2,400 crore (60.0%), result Rs 480 crore, margin 20.0%; Beta Rs 1,200 "
            "crore (30.0%), result Rs 120 crore, margin 10.0%; Gamma Rs 400 crore (10.0%), result Rs -40 crore, margin "
            "-10.0%.") in r.finding
    assert feats["bm_top_segment_share"] == pytest.approx(0.60) and feats["bm_top2_segment_share"] == pytest.approx(0.90)
    assert feats["bm_top_profit_share"] == pytest.approx(0.80) and feats["bm_segment_count"] == 3
    assert ("Largest profit contributor: Alpha, 80.0% of the profits of the profit-making segments, Rs 600 crore (a "
            "segment has a loss; net segment result Rs 560 crore).") in r.finding
    assert "4 of 4 reconciled and used" in r.finding and "Total segment revenue Rs 4,000 crore over 12 months" in r.finding
    assert "Year on year by segment: not loaded (needs 8 quarters)." in r.finding
    assert "Check: segment(s) with a loss over 12 months: Gamma (Rs -40 crore)." in r.finding
    assert "Not done yet (in the annual report, next task): revenue by geography" in r.finding


def test_limits_file():
    st = load_limits()
    assert st["label"] == "starting values, judgement not measured" and st["version"] == "2026-12-09"
    assert st["limits"] == {"top_segment_share": 0.70, "top_profit_share": 0.80, "major_customer_share": 0.10,
                            "region_outside_home_share": 0.50, "region_share_move": 0.05}
    old = json.loads((Path(__file__).resolve().parents[1] / "src/smt/assumptions/history/"
                      "business_model_limits_2026-12-07.json").read_text())
    assert old["limits"] == {"top_segment_share": 0.70, "top_profit_share": 0.80}  # kept, unchanged


@pytest.mark.parametrize("big,fires", [(700, False), (701, True)])
def test_top_segment_limit_just_inside_and_outside(tmp_path, big, fires):
    # 700 of 1,000 = 70.0%: not above the limit; 701 of 1,001 = 70.03%: above
    segs = [("Alpha", big, 50), ("Beta", 300, 50)]
    r, feats = run(tmp_path, [filing(q, big + 300, segs) for q in FOUR])
    assert feats["bm_top_segment_share"] == pytest.approx(big / (big + 300))
    assert ("Check: the largest segment (Alpha)" in r.finding) is fires
    t = next(x for x in r.limit_tests if x.name == "top_segment_share")
    assert t.fired is fires and t.limit == 0.7 and (t.check in r.finding if fires else t.check is None)


@pytest.mark.parametrize("lead,fires", [(80, False), (81, True)])
def test_top_profit_limit_just_inside_and_outside(tmp_path, lead, fires):
    # results 80 and 20: 80 / 100 = 80.0%, not above; 81 / 101 = 80.2%, above
    segs = [("Alpha", 500, lead), ("Beta", 500, 20)]
    r, feats = run(tmp_path, [filing(q, 1000, segs) for q in FOUR])
    assert feats["bm_top_profit_share"] == pytest.approx(lead / (lead + 20))
    assert ("Check: one segment (Alpha) gives" in r.finding) is fires
    assert "Segments with a loss: none." in r.finding


def test_fewer_than_four_quarters(tmp_path):
    r, feats = run(tmp_path, [filing(q, 1000, SEGS) for q in FOUR[2:]])
    assert "2 of 4 reconciled and used (2026-06-30, 2026-09-30)" in r.finding
    assert "Figures cover 2 quarter(s) only, not 12 months." in r.finding
    assert "Total segment revenue Rs 2,000 crore over 2 reconciled quarter(s)" in r.finding
    assert feats["bm_top_segment_share"] == pytest.approx(0.60)
    assert any("2025-12-31: segment figures not loaded" in g for g in r.could_not_check)


def test_one_unreconciled_quarter_is_left_out(tmp_path):
    files = [filing(q, 1000, SEGS) for q in FOUR[:3]] + [filing("2026-09-30", 900, SEGS)]
    r, feats = run(tmp_path, files)
    assert "3 of 4 reconciled and used (2025-12-31, 2026-03-31, 2026-06-30)" in r.finding
    assert "Alpha Rs 1,800 crore (60.0%)" in r.finding  # 3 x 600; the unreconciled quarter's 600 is not added


def test_no_segment_facts(tmp_path):
    r, feats = run(tmp_path, [filing(q, 1000, []) for q in FOUR])
    assert r.finding.startswith("Business mix: no segment figures in the results filings loaded for this stock; not "
                                "computed.")
    assert all(v is None for v in feats.values())


def test_unallocated_line_printed_apart(tmp_path):
    segs = SEGS + [("Corporate (unallocated)", 40, 35)]
    r, feats = run(tmp_path, [filing(q, 1000, segs) for q in FOUR])
    assert "Unallocated line 'Corporate (unallocated)' (left out of the shares): revenue Rs 160 crore, result Rs 140 " \
           "crore." in r.finding
    assert feats["bm_top_segment_share"] == pytest.approx(0.60) and feats["bm_segment_count"] == 3


LENDER = [("InterestEarned", 900), ("ImpairmentOnFinancialInstruments", 50)]


def test_lender_path_has_no_margin(tmp_path):
    segs = [("Financing", 900, 200), ("Others", 100, 20)]
    r, feats = run(tmp_path, [filing(q, 1000, segs, extra_pl=LENDER) for q in FOUR])
    assert "Financing Rs 3,600 crore (90.0%), result Rs 800 crore; Others Rs 400 crore (10.0%), result Rs 80 crore." \
        in r.finding
    assert "margin" not in r.finding.split("Segments, largest first:")[1].split(".")[0]
    assert "Lender: no segment margin and no concentration Check lines" in r.finding
    assert "Check: the largest segment" not in r.finding and "Check: one segment" not in r.finding  # 90% share, no Check
    assert feats["bm_top_segment_share"] == pytest.approx(0.90)


def test_year_on_year_with_eight_quarters(tmp_path):
    early = ["2024-12-31", "2025-03-31", "2025-06-30", "2025-09-30"]
    files = [filing(q, 800, [("Alpha", 500, 50), ("Beta", 300, 30)]) for q in early] + \
        [filing(q, 1000, [("Alpha", 600, 60), ("Beta", 400, 40)]) for q in FOUR]
    r, _ = run(tmp_path, files)
    # Alpha 2,400 against 2,000 = +20.0%; Beta 1,600 against 1,200 = +33.3%
    assert "Year on year by segment (revenue, 12 months against the 12 months before): Alpha +20.0%; Beta +33.3%." \
        in r.finding


def test_known_only_after_the_filing(tmp_path):
    r, _ = run(tmp_path, [filing(q, 1000, SEGS) for q in FOUR], as_of=date(2026, 10, 15))  # board ends 18:00 IST
    assert "latest 4 quarters to 2026-06-30" in r.finding


def test_page_business_mix_block_is_first_and_reads_the_table(tmp_path):
    from smt.graph import run as graph_run
    from smt.report import GROUPS, build_page, segment_table
    from smt.schema import DataGrade
    assert GROUPS[0] == "Business mix"
    lake = load(tmp_path, [filing(q, 1000, SEGS) for q in FOUR])
    store = FeatureStore()
    state = graph_run("TESTCO", AS_OF, store, lake=lake, instrument_id=ISIN, grade_fn=lambda c: DataGrade.B,
                      desks={"equity_research": [business_model]})
    page = build_page(state, store, "abc1234")
    block = {r.label: (r.value, r.basis) for r in page.rows if r.group == "Business mix"}
    assert block["Largest segment, share of segment revenue"] == ("60.0%", "4 of 4 quarters to 2026-09-30, reconciled")
    assert block["Top two segments, share of segment revenue"][0] == "90.0%"
    assert block["Largest profit contributor, share of segment result"][0] == "80.0%"  # 480 / (480 + 120)
    assert block["Reportable segments"][0] == "3"
    head, rows = page.tables["Business mix"][0]
    assert head == ["Segment", "Revenue", "Share", "Result", "Margin"]
    assert rows[2] == ["Gamma", "Rs 400 crore", "10.0%", "Rs -40 crore", "-10.0%"]
    assert any("business_model: Check: segment(s) with a loss" in c for c in page.checks["analysts"])
    assert segment_table("Segments, largest first: Banking, Financial Services and Insurance Rs 10 crore (50.0%), "
                         "result Rs 2 crore, margin 20.0%; B Rs 10 crore (50.0%), result not filed.")[0][1] == [
        ["Banking, Financial Services and Insurance", "Rs 10 crore", "50.0%", "Rs 2 crore", "20.0%"],
        ["B", "Rs 10 crore", "50.0%", "not filed", "-"]]


def test_profit_share_never_passes_100_with_a_loss(tmp_path):
    # results 100 and -50: net 50 would give 200%; the base is the profits, 100: one segment gives 100.0%
    r, feats = run(tmp_path, [filing(q, 1000, [("Alpha", 600, 100), ("Beta", 400, -50)]) for q in FOUR])
    assert feats["bm_top_profit_share"] == pytest.approx(1.0)
    assert "Check: one segment (Alpha) gives 100.0% of segment profit, above 80.0%." in r.finding
    assert "Check: segment(s) with a loss over 12 months: Beta (Rs -200 crore)." in r.finding


def test_missing_unallocated_item_is_not_shown_as_zero(tmp_path):
    files = [filing(q, 1000, SEGS + [("Corporate (unallocated)", 40, 35)]) for q in FOUR[:3]]
    last = filing("2026-09-30", 1000, SEGS + [("Corporate (unallocated)", 40, 35)]).replace(
        b'<f:SegmentProfitLossBeforeTaxAndFinanceCosts contextRef="OneReportableFinance4D" unitRef="INR" '
        b'decimals="-7">350000000</f:SegmentProfitLossBeforeTaxAndFinanceCosts>', b"")
    r, _ = run(tmp_path, files + [last])
    assert ("Unallocated line 'Corporate (unallocated)' (left out of the shares): revenue Rs 160 crore, result not "
            "filed for 2026-09-30.") in r.finding


def test_inter_segment_noted_on_the_shares(tmp_path):
    segs = [("Alpha", 700, 70), ("Beta", 350, 35)]
    r, feats = run(tmp_path, [filing(q, 1000, segs, inter=50) for q in FOUR])
    assert ("Total segment revenue Rs 4,200 crore over 12 months; shares are of this total (before taking off "
            "inter-segment revenue of Rs 200 crore, which is not split by segment).") in r.finding
    assert feats["bm_top_segment_share"] == pytest.approx(2800 / 4200)


# ---------------------------------------------------------------- unallocated rule across periods (7 Dec 2026)

from smt.sources.nse_results import unallocated_bases  # noqa: E402


def test_name_filed_as_unallocated_elsewhere_is_unallocated_when_it_fixes_the_sum():
    segs = SEGS + [("Corporate", 40, 35)]  # 1,040 with it, 1,000 without; revenue 1,000
    known = unallocated_bases(["Corporate (unallocated)", "Alpha"])
    assert known == {"corporate"}
    _, vals, recon = parse_segment_values(filing("2026-09-30", 1000, segs, assets=[10, 5, 1, 7]), known)
    ok, note = recon[(date(2026, 7, 1), date(2026, 9, 30))]
    assert ok and "'Corporate' read as the unallocated line" in note
    assert {v.line_kind for v in vals if v.segment == "Corporate"} == {"unallocated"}  # revenue, result and assets
    # without the other periods' name, the same file does not reconcile (+4.0%)
    assert not parse_segment_values(filing("2026-09-30", 1000, segs))[2][(date(2026, 7, 1), date(2026, 9, 30))][0]


def test_corporate_stays_a_segment_when_leaving_it_out_does_not_fix_the_sum():
    known = frozenset({"corporate"})
    # reconciles with it (revenue 1,040): leaving it out is not needed, so it stays a segment
    _, vals, recon = parse_segment_values(filing("2026-09-30", 1040, SEGS + [("Corporate", 40, 35)]), known)
    assert recon[(date(2026, 7, 1), date(2026, 9, 30))][0]
    assert {v.line_kind for v in vals if v.segment == "Corporate"} == {"segment"}
    # fails both ways (revenue 900: 1,040 is +15.6%, 1,000 is +11.1%): stays a segment, period not reconciled
    _, vals, recon = parse_segment_values(filing("2026-09-30", 900, SEGS + [("Corporate", 40, 35)]), known)
    assert not recon[(date(2026, 7, 1), date(2026, 9, 30))][0]
    assert {v.line_kind for v in vals if v.segment == "Corporate"} == {"segment"}


def test_rebuild_uses_names_from_the_other_periods(tmp_path):
    from smt.data_cli import rebuild_segment_values
    lake = Lake(tmp_path / "lake")
    for k, x in enumerate([filing("2026-06-30", 1000, SEGS + [("Corporate (unallocated)", 40, 35)]),
                           filing("2026-09-30", 1000, SEGS + [("Corporate", 40, 35)])]):
        f = tmp_path / f"r{k}.xml"
        f.write_bytes(x)
        ingest(NseResultsXbrlFile(f), lake)
    out = rebuild_segment_values(lake)
    assert [ok for *_, ok, _ in out] == [True, True]
    kinds = lake.query(f"SELECT DISTINCT line_kind FROM {lake.read_sql('segment_values')} WHERE segment_name = 'Corporate'")
    assert kinds == [("unallocated",)]


def test_unallocated_line_under_two_names_is_one_line(tmp_path):
    files = [filing(q, 1000, SEGS + [("Corporate (unallocated)", 40, 35)]) for q in FOUR[:3]] + \
        [filing("2026-09-30", 1000, SEGS + [("Corporate", 40, 35)])]
    lake = Lake(tmp_path / "lake")
    for k, x in enumerate(files):
        f = tmp_path / f"u{k}.xml"
        f.write_bytes(x)
        ingest(NseResultsXbrlFile(f), lake)
    from smt.data_cli import rebuild_segment_values
    rebuild_segment_values(lake)
    store = FeatureStore()
    r = business_model(AnalystContext(symbol="TESTCO", as_of=AS_OF, store=store, lake=lake, instrument_id=ISIN))
    assert "4 of 4 reconciled and used" in r.finding
    assert "Unallocated line 'Corporate' (left out of the shares): revenue Rs 160 crore, result Rs 140 crore." in r.finding
    assert r.finding.count("Unallocated line") == 1
