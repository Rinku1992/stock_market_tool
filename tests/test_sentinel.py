"""Sentinel on made-up runs with round numbers (never real holdings).

Run 1 (1 Dec) and run 2 (8 Dec) for AAA, BBB, CCC:
- AAA credit: interest cover 1.5x below its 2.0x floor fires on run 1 and is 2.5x on run 2 (cleared); net debt / EBITDA
  2.0x against 3.0x (33% from it) on run 1, 3.5x on run 2 (new Check); cash / short debt 0.60 against floor 0.50
  ((0.60 - 0.50) / 0.50 = 20% from it) then 0.54 (8%): newly near.
- AAA earnings quality: other income share 23% then 24% against 25%: (25 - 23) / 25 = 8% then 4%, 4 points closer;
  tax rate 23% then 23.5%: 8% then 6%, exactly 2 points closer (counts); a third 23.4% then 23.75%: 6.4% then 5.0%,
  1.4 points (does not count).
- Portfolio: top five 48% then 52% against 50% (breached); AAA weight 12% then 9% against 10% (cleared).
- AAA mid call: no call then avoid. BBB refused on run 2 (fundamentals). CCC: nothing moves.
"""

import subprocess
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pytest
from test_portfolio import A_, B_, C_, D as PD, _prices, make_lake

from smt import sentinel as sn
from smt.calls import CallRecord, call_rows
from smt.data.adapter import ingest
from smt.data.lake import Lake
from smt.report import check_words
from smt.schema import (AnalystKind, AnalystReport, Call, DataGrade, Horizon, HorizonVerdict, LimitTest, Verdict,
                        neutral_views)
from smt.thesis import ThesisEntry

UTC = timezone.utc
IST = timezone(timedelta(hours=5, minutes=30))
D1, D2 = date(2026, 12, 1), date(2026, 12, 8)
V1, V2 = "a" * 40, "b" * 40
HOLD = [(A_, "AAA"), (B_, "BBB"), (C_, "CCC")]


def lt(name, label, value, limit, direction, unit, fired, check=None):
    return LimitTest(name=name, label=label, value=value, limit=limit, direction=direction, unit=unit, fired=fired,
                     limits_file="t.json", version="v", check=check)


def rep(aid, sym, d, finding, tests=(), unit="equity_research"):
    return AnalystReport(analyst_id=aid, unit=unit, kind=AnalystKind.CODE, symbol=sym, as_of=d, finding=finding,
                         views=neutral_views(), limit_tests=list(tests))


def state(sym, d, reports=(), mid=Call.NO_CALL, refused=None, price_grade=DataGrade.A, reasons=()):
    hs = [] if refused else [HorizonVerdict(horizon=h, call=mid if h == Horizon.MID else Call.NO_CALL, confidence=0.0,
                                            reasons=list(reasons)) for h in Horizon]
    v = Verdict(symbol=sym, as_of=d, data_grade=DataGrade.C if refused else DataGrade.A, horizons=hs,
                refused_reason=refused, price_grade=price_grade)
    return {"symbol": sym, "as_of": d, "reports": list(reports), "desk_reports": [], "verdict": v}


NC1 = "Check: net debt 3.5x EBITDA is above the limit 3.0x."
IC1 = "Check: interest cover 1.5x is below the limit 2.0x."


def aaa(d):
    first = d == D1
    credit = rep("credit", "AAA", d, "Net debt shown. " + (IC1 if first else NC1), [
        lt("interest_cover_min", "Interest cover (EBIT)", 1.5 if first else 2.5, 2.0, "below", "x", first,
           IC1 if first else None),
        lt("net_debt_ebitda_max", "Net debt / EBITDA", 2.0 if first else 3.5, 3.0, "above", "x", not first,
           None if first else NC1),
        lt("cash_to_short_debt_min", "Cash / short debt", 0.60 if first else 0.54, 0.50, "below", "ratio", False)])
    eq = rep("earnings_quality", "AAA", d, "Shares shown.", [
        lt("other_income_max", "Other income share", 0.23 if first else 0.24, 0.25, "above", "pct", False),
        lt("tax_high", "Tax rate", 0.23 if first else 0.235, 0.25, "above", "pct", False),
        lt("tax_other", "Other tax share", 0.234 if first else 0.2375, 0.25, "above", "pct", False)])
    pos = rep("position_size", "AAA", d, "Weights.", [
        lt("single_stock", "AAA weight", 0.12 if first else 0.09, 0.10, "above", "pct", first),
        lt("top_five", "Top five holdings' weight", 0.48 if first else 0.52, 0.50, "above", "pct", not first)],
        unit="portfolio")
    return state("AAA", d, [credit, eq, pos], mid=Call.NO_CALL if first else Call.AVOID)


def scripted(d, bbb_refused=False):
    states = {"AAA": aaa(d),
              "BBB": state("BBB", d, refused="data grade C: fundamentals: grade C, no results loaded")
              if bbb_refused else state("BBB", d),
              "CCC": state("CCC", d, [rep("credit", "CCC", d, "No borrowings.")])}
    return lambda sym, as_of, store, lake=None, instrument_id=None: states[sym]


def two_runs(tmp_path):
    lake = Lake(tmp_path / "lake")
    ingest(ThesisEntry(A_, "AAA", "Steady compounder; I hold for the brand.", datetime(2026, 11, 20, tzinfo=UTC)), lake)
    r1 = sn.run_sentinel(lake, D1, HOLD, scripted(D1), datetime(2026, 12, 1, 12, tzinfo=UTC), V1, share=0.10)
    r2 = sn.run_sentinel(lake, D2, HOLD, scripted(D2, bbb_refused=True), datetime(2026, 12, 8, 12, tzinfo=UTC), V2,
                         share=0.10)
    return lake, r1, r2


def alerts(run, sym):
    return next(h for h in run.holdings if h.symbol == sym).alerts


def test_first_run_is_a_baseline_never_no_change(tmp_path):
    _, r1, _ = two_runs(tmp_path)
    assert all(h.prev is None and h.alerts == [] for h in r1.holdings) and r1.portfolio == []
    md = sn.to_markdown(r1)
    assert md.count("baseline recorded (no earlier run)") == 4  # three holdings and the portfolio limits
    assert "no change" not in md.lower() and "no alert" not in md and "no portfolio limit" not in md
    assert "baseline recorded" in sn.summary(r1)


def test_check_fired_and_cleared_with_both_values_and_dates(tmp_path):
    _, _, r2 = two_runs(tmp_path)
    a = alerts(r2, "AAA")
    fired = [x for x in a if x.startswith("Check fired")]
    cleared = [x for x in a if x.startswith("Check cleared")]
    assert len(fired) == 1 and NC1 in fired[0] and "Now 3.5x against limit 3.0x (2026-12-08)" in fired[0]
    assert "before: 2.0x, not fired (2026-12-01)" in fired[0]
    assert len(cleared) == 1 and IC1 in cleared[0] and "Now 2.5x, not fired (2026-12-08)" in cleared[0]
    assert "before: 1.5x against limit 2.0x (2026-12-01)" in cleared[0]


def test_near_limit_new_and_closer_by_two_points_or_more(tmp_path):
    _, _, r2 = two_runs(tmp_path)
    near = [x for x in alerts(r2, "AAA") if x.startswith("Near a limit")]
    new = [x for x in near if "new" in x.split(":")[0]]
    assert len(new) == 1 and "Cash / short debt 0.54 against limit 0.50, 8.0% from it (2026-12-08)" in new[0]
    assert "before: 0.60, 20.0% from it (2026-12-01)" in new[0]
    closer = [x for x in near if "closer" in x]
    assert any("4.0 points closer" in x and "Other income share 24.0%" in x and "8.0% from it (2026-12-01)" in x
               for x in closer)
    assert any("2.0 points closer" in x and "Tax rate 23.5%" in x for x in closer)  # exactly 2 points counts
    assert not any("Other tax share" in x for x in near)  # 6.4% to 5.0%: 1.4 points, not enough
    assert len(closer) == 2


def test_call_change_and_code_version_note(tmp_path):
    _, _, r2 = two_runs(tmp_path)
    a = alerts(r2, "AAA")
    assert "Call changed, mid: avoid (2026-12-08); before: no call (2026-12-01)" in " ".join(a)
    assert not any("Call changed, short" in x or "Call changed, long" in x for x in a)
    note = "[code version differs: aaaaaaa on 2026-12-01, bbbbbbb on 2026-12-08]"
    assert a and all(x.endswith(note) for x in a)


def test_same_code_version_has_no_note(tmp_path):
    lake = Lake(tmp_path / "lake")
    sn.run_sentinel(lake, D1, HOLD, scripted(D1), datetime(2026, 12, 1, 12, tzinfo=UTC), V1, share=0.10)
    r2 = sn.run_sentinel(lake, D2, HOLD, scripted(D2), datetime(2026, 12, 8, 12, tzinfo=UTC), V1, share=0.10)
    assert alerts(r2, "AAA") and not any("code version" in x for x in alerts(r2, "AAA"))


def test_portfolio_limit_breached_and_cleared(tmp_path):
    _, _, r2 = two_runs(tmp_path)
    pf = r2.portfolio
    assert ("Limit breached: Top five holdings' weight 52.0% against limit 50.0% (2026-12-08); before: 48.0% "
            "(2026-12-01)") in pf
    assert "Limit cleared: AAA weight 9.0% against limit 10.0% (2026-12-08); before: 12.0% (2026-12-01)" in pf
    assert not any("position_size" in x for x in alerts(r2, "AAA"))  # portfolio limits are listed once, apart


def test_refused_now_with_reason_and_quiet_holding(tmp_path):
    _, _, r2 = two_runs(tmp_path)
    b = alerts(r2, "BBB")
    assert len(b) == 1 and b[0].startswith("Refused now: data grade C: fundamentals: grade C, no results loaded "
                                          "(2026-12-08); before: not refused (2026-12-01)")
    c = next(h for h in r2.holdings if h.symbol == "CCC")
    assert c.alerts == [] and sn._status(c, True) == "compared with the sentinel run of 2026-12-01: no alert"


def test_thesis_shown_beside_alerts_and_none_written(tmp_path):
    _, _, r2 = two_runs(tmp_path)
    a = next(h for h in r2.holdings if h.symbol == "AAA")
    assert a.thesis == "recorded 2026-11-20: “Steady compounder; I hold for the brand.”"
    assert next(h for h in r2.holdings if h.symbol == "BBB").thesis == "no thesis written"
    md, ht = sn.to_markdown(r2), sn.to_html(r2)
    i = md.index("### AAA")
    assert "Thesis:** recorded 2026-11-20" in md[i:i + 300]
    check_words(md)
    check_words(ht)
    s = sn.summary(r2)
    assert s.index("AAA:") < s.index("CCC:") and s.index("BBB:") < s.index("CCC:")  # holdings with alerts first


def test_thesis_with_a_banned_word_passes_check_words(tmp_path):
    lake = Lake(tmp_path / "lake")
    ingest(ThesisEntry(A_, "AAA", "I buy for the dividend", datetime(2026, 11, 20, tzinfo=UTC)), lake)
    r = sn.run_sentinel(lake, D1, HOLD, scripted(D1), datetime(2026, 12, 1, 12, tzinfo=UTC), V1, share=0.10)
    check_words(sn.to_markdown(r))  # the owner's words are quoted, like a filing quote


def test_stored_run_round_trips_and_previous_is_strictly_before(tmp_path):
    lake, _, _ = two_runs(tmp_path)
    p = sn.previous(lake, A_, D2)
    assert p.as_of == D1 and p.source == "sentinel" and p.calls["mid"] == "no_call" and (("credit", IC1) in p.checks)
    assert sn.previous(lake, A_, D1) is None
    assert sn.previous(lake, B_, date(2026, 12, 9)).refused_reason.startswith("data grade C")


def test_previous_from_recorded_calls(tmp_path):
    lake = Lake(tmp_path / "lake")
    st = aaa(D1)
    ingest(CallRecord(call_rows(st, A_, 100.0, V1, datetime(2026, 12, 1, 11, tzinfo=UTC))), lake)
    p = sn.previous(lake, A_, D2)
    assert p.source == "calls" and p.calls == {"short": "no_call", "mid": "no_call", "long": "no_call"}
    assert ("credit", IC1) in p.checks and any(t["name"] == "top_five" for t in p.tests)
    r2 = sn.run_sentinel(lake, D2, [(A_, "AAA")], scripted(D2), datetime(2026, 12, 8, 12, tzinfo=UTC), V2, share=0.10)
    a = alerts(r2, "AAA")
    assert any(x.startswith("Check fired") for x in a) and any("Call changed, mid" in x for x in a)
    assert sn._status(r2.holdings[0], True) == "compared with the calls run of 2026-12-01"


def test_stale_price_stops_and_stores_nothing(tmp_path):
    lake = Lake(tmp_path / "lake")
    _prices(lake, A_, [100.0] * 5, end=date(2026, 6, 20))  # ingested 1 Jul in the helper
    old = state("AAA", D2, refused="data grade C: prices: grade C, latest close 2026-11-13 is 25 days old",
                price_grade=DataGrade.C)
    with pytest.raises(sn.SentinelStopped) as e:
        sn.run_sentinel(lake, D2, [(A_, "AAA")], lambda *a, **k: old, datetime(2026, 12, 8, 12, tzinfo=UTC), V1)
    assert "Latest stored close: 2026-06-20" in str(e.value) and "price age" in str(e.value)
    assert not lake.has("sentinel_runs") and not lake.has("calls")
    blocked = state("AAA", D2, reasons=["price: latest stored close is 2026-11-13, more than 7 days before 2026-12-08"])
    with pytest.raises(sn.SentinelStopped):
        sn.run_sentinel(lake, D2, [(A_, "AAA")], lambda *a, **k: blocked, datetime(2026, 12, 8, 12, tzinfo=UTC), V1)
    assert not lake.has("sentinel_runs")


def test_no_stored_price_is_a_refusal_not_a_stop(tmp_path):
    lake = Lake(tmp_path / "lake")
    st = state("AAA", D1, refused="data grade C: prices: grade C, no price", price_grade=DataGrade.C)
    r = sn.run_sentinel(lake, D1, [(A_, "AAA")], lambda *a, **k: st, datetime(2026, 12, 1, 12, tzinfo=UTC), V1)
    assert r.holdings[0].now.refused_reason and lake.has("sentinel_runs")


def test_calls_written_only_when_record_rules_allow(tmp_path, monkeypatch):
    lake = Lake(tmp_path / "lake")
    before_close = datetime(2026, 12, 8, 14, 0, tzinfo=IST)
    r = sn.run_sentinel(lake, D2, HOLD, scripted(D2), before_close, V1, share=0.10)
    assert r.calls_note.startswith("not stored in calls (record.py's rules: It is 14:00 India time")
    assert lake.has("sentinel_runs") and not lake.has("calls")
    r = sn.run_sentinel(lake, D2, HOLD, scripted(D2), datetime(2026, 12, 8, 16, 0, tzinfo=IST), V1 + "-dirty")
    assert "uncommitted changes" in r.calls_note and not lake.has("calls")
    monkeypatch.setattr(sn, "stale_prices", lambda lake, ids, as_of: [])
    monkeypatch.setattr(sn, "_close", lambda lake, iid, as_of: 100.0)
    r = sn.run_sentinel(lake, D2, HOLD, scripted(D2, bbb_refused=True), datetime(2026, 12, 8, 16, 0, tzinfo=IST), V1)
    assert r.calls_note.startswith("stored in calls: 2 holding(s)")  # BBB refused: not a call
    n = lake.query(f"SELECT count(DISTINCT instrument_id) FROM {lake.read_sql('calls')} WHERE as_of = ?", [D2])
    assert n == [(2,)]


def test_web_page_and_command_line_on_the_test_lake(tmp_path):
    from fastapi.testclient import TestClient

    from smt.web.app import BAR_END, BAR_START, create_app

    make_lake(tmp_path)
    app = create_app(lake_path=str(tmp_path / "lake"), reports_dir=tmp_path / "reports",
                     db_path=str(tmp_path / "smt.duckdb"))
    c = TestClient(app, base_url="http://127.0.0.1", raise_server_exceptions=False)
    r = c.get("/sentinel", params={"as_of": str(PD)})
    assert r.status_code == 200, r.text
    assert "Sentinel, 2026-06-30" in r.text and "Other holdings" in r.text
    assert "nothing stored (the web page does not store runs" in r.text
    assert not Lake(tmp_path / "lake").has("sentinel_runs")  # a page view writes nothing to the lake
    assert BAR_START in r.text and BAR_END in r.text and ">Rebuild</button>" in r.text
    assert (tmp_path / "reports" / "sentinel_2026-06-30_view.md").exists()  # never the command line's page name
    assert not (tmp_path / "reports" / "sentinel_2026-06-30.md").exists()
    pm, ph, md = sn.make_sentinel_report(PD, str(tmp_path / "lake"), tmp_path / "cli", version=V1)
    assert "baseline recorded" in md and Lake(tmp_path / "lake").has("sentinel_runs")
    check_words(Path(ph).read_text())


def test_web_stale_prices_is_a_plain_message(tmp_path):
    from fastapi.testclient import TestClient

    from smt.web.app import create_app

    make_lake(tmp_path)  # prices end 30 Jun 2026: on 15 Aug they are 46 days old
    app = create_app(lake_path=str(tmp_path / "lake"), reports_dir=tmp_path / "reports")
    c = TestClient(app, base_url="http://127.0.0.1", raise_server_exceptions=False)
    r = c.get("/sentinel", params={"as_of": "2026-08-15"})
    assert r.status_code == 409 and "price age" in r.text and "Latest stored close: 2026-06-30" in r.text
    assert "Traceback" not in r.text and not Lake(tmp_path / "lake").has("sentinel_runs")


def test_nothing_tracked_under_data_or_reports():
    root = Path(__file__).resolve().parents[1]
    out = subprocess.run(["git", "ls-files", "data", "reports"], cwd=root, capture_output=True, text=True, check=True)
    assert out.stdout.strip() == ""


# ---------------------------------------------------------------- red team, 16 Dec 2026


def test_calls_day_without_limit_tests_gives_no_false_fired_or_cleared(tmp_path):
    """13 Nov 2026 calls rows have no limit_tests in report_json: the same Check is matched by its words, not fired and
    cleared at once; near-limit items and portfolio limits are not compared, and the page says so."""
    import json as _json

    lake = Lake(tmp_path / "lake")
    st = aaa(D2)  # the same Checks as now
    rows = call_rows(st, A_, 100.0, V1, datetime(2026, 12, 1, 11, tzinfo=UTC))
    for r in rows:
        j = _json.loads(r["report_json"])
        j.pop("limit_tests", None)
        r["report_json"], r["as_of"] = _json.dumps(j), D1
    ingest(CallRecord(rows), lake)
    assert sn.previous(lake, A_, D2).tests_stored is False
    r2 = sn.run_sentinel(lake, D2, [(A_, "AAA")], scripted(D2), datetime(2026, 12, 8, 12, tzinfo=UTC), V1, share=0.10)
    a = alerts(r2, "AAA")
    assert not any(x.startswith(("Check fired", "Check cleared", "Near a limit")) for x in a)
    assert not any(x.startswith("Limit") for x in r2.portfolio)
    assert any("limit tests were not stored on the earlier run of 2026-12-01" in x for x in r2.portfolio)
    assert "near-limit items not compared" in sn._status(r2.holdings[0], True)
    check_words(sn.to_markdown(r2))


def test_refused_before_is_not_compared_line_by_line(tmp_path):
    lake = Lake(tmp_path / "lake")
    ref = state("AAA", D1, refused="data grade C: fundamentals: grade C, no results loaded")
    sn.run_sentinel(lake, D1, [(A_, "AAA")], lambda *a, **k: ref, datetime(2026, 12, 1, 12, tzinfo=UTC), V1)
    r2 = sn.run_sentinel(lake, D2, [(A_, "AAA")], scripted(D2), datetime(2026, 12, 8, 12, tzinfo=UTC), V1, share=0.10)
    a = alerts(r2, "AAA")
    assert len(a) == 1 and a[0].startswith("No longer refused (2026-12-08); before: refused: data grade C")
    assert r2.portfolio == []


def test_holding_refused_now_does_not_clear_its_portfolio_limit(tmp_path):
    lake = Lake(tmp_path / "lake")
    sn.run_sentinel(lake, D1, [(A_, "AAA")], scripted(D1), datetime(2026, 12, 1, 12, tzinfo=UTC), V1, share=0.10)
    ref = state("AAA", D2, refused="data grade C: fundamentals: grade C, no results loaded")
    r2 = sn.run_sentinel(lake, D2, [(A_, "AAA")], lambda *a, **k: ref, datetime(2026, 12, 8, 12, tzinfo=UTC), V1)
    assert r2.portfolio == [] and alerts(r2, "AAA")[0].startswith("Refused now")


def test_boundaries_compare_as_printed():
    def near_snap(d, value):
        return sn.Snapshot(d, V1, "sentinel", tests=[{"analyst": "credit", **lt(
            "x_max", "X share", value, 0.25, "above", "pct", False).model_dump()}])
    # (0.25 - 0.24425) / 0.25 = 2.3%, (0.25 - 0.24925) / 0.25 = 0.3%: 2.3 - 0.3 = 2.0 points (1.9999... in floats)
    a = sn.compare(near_snap(D1, 0.24425), near_snap(D2, 0.24925), 0.10)
    assert len(a) == 1 and "2.0 points closer" in a[0]
    # (0.25 - 0.225) / 0.25 = 0.10000000000000009 in floats, printed 10.0%: near
    a = sn.compare(near_snap(D1, 0.20), near_snap(D2, 0.225), 0.10)
    assert len(a) == 1 and a[0].startswith("Near a limit, new") and "10.0% from it" in a[0]


def test_two_check_lines_with_the_same_words_are_both_counted():
    l1 = "Check: loss segment 5% of revenue."
    l2 = "Check: loss segment 7% of revenue."
    one = sn.Snapshot(D1, V1, "sentinel", checks=[("business_model", l1)])
    two = sn.Snapshot(D2, V1, "sentinel", checks=[("business_model", l1), ("business_model", l2)])
    a = sn.compare(one, two, 0.10)
    assert len(a) == 1 and a[0].startswith("Check fired: business_model: " + l2)
    a = sn.compare(two, one, 0.10)
    assert len(a) == 1 and a[0].startswith("Check cleared: business_model: " + l2)
