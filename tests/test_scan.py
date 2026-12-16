"""Depth controller and universe quick scan on a made-up 5-stock universe (never real data).

Universe IDX:TEST5 from 1 Jun 2026: AAA, BBB, CCC (held; test_portfolio's lake), DDD, EEE (not held).
Prices: AAA, BBB, DDD to 30 Jun 2026; CCC and EEE none, so grade C (listed, not scanned).
"""

from datetime import date, datetime, timezone
from pathlib import Path

import pyarrow as pa
import pytest
from test_portfolio import A_, B_, C_, D, _prices, _series, make_lake

from smt import depth as dp
from smt import scan as sc
from smt.data.lake import Lake
from smt.report import check_words

UTC = timezone.utc
D_, E_ = "INE000000D01", "INE000000E01"
IDX = "IDX:TEST5"


def members(lake, start=date(2026, 6, 1), ended=()):
    rows = []
    for iid, sym in ((A_, "AAA"), (B_, "BBB"), (C_, "CCC"), (D_, "DDD"), (E_, "EEE")):
        rows.append({"index_id": IDX, "instrument_id": iid, "valid_from": start,
                     "valid_to": date(2026, 6, 15) if sym in ended else None, "industry": None, "source": "t",
                     "source_ref": sym, "published_at": datetime(2026, 6, 1, tzinfo=UTC),
                     "ingested_at": datetime(2026, 6, 1, tzinfo=UTC), "raw_sha256": "t5", "schema_version": 2})
    lake.write("index_members", pa.Table.from_pylist(rows), "t5")


def universe_lake(tmp_path, **kw):
    lake = make_lake(tmp_path)
    _prices(lake, D_, _series(260, 0.015, 1.1))
    members(lake, **kw)
    return lake


def rules(**kw):
    r = dp.load_rules()
    return {**r, **kw}


def scan(lake, **kw):
    kw.setdefault("on_plan", lambda t: None)
    return sc.run_scan(lake, D, IDX, **kw)


def test_grade_c_is_listed_with_its_reason_and_not_scanned(tmp_path):
    s = scan(universe_lake(tmp_path))
    assert [r.symbol for r in s.not_scanned] == ["CCC", "EEE"]
    assert all("data grade C" in r.refused and "no price loaded" in r.refused for r in s.not_scanned)
    assert sorted(r.symbol for r in s.rows) == ["AAA", "BBB", "DDD"]
    md = sc.to_markdown(s)
    assert "## 3. Not scanned (data grade C)" in md and "[EEE](/stock/EEE?as_of=2026-06-30): data grade C" in md


def test_full_for_holdings_and_named_quick_for_the_rest(tmp_path):
    lake = universe_lake(tmp_path)
    s = scan(lake)
    depth = {r.symbol: r.depth for r in s.rows + s.not_scanned}
    assert depth == {"AAA": "full", "BBB": "full", "CCC": "full", "DDD": "quick", "EEE": "quick"}
    s = scan(lake, named=["DDD"])
    assert {r.symbol: r.depth for r in s.rows}["DDD"] == "full"
    assert dp.decide([(D_, "DDD")], set(), {"DDD"}, rules(full_for=["holdings"])) == {D_: "quick"}


def test_quick_never_calls_an_llm(tmp_path, monkeypatch):
    from smt import llm

    calls = []
    for cls in (llm.GuardedClient, llm.FakeLLM, llm.ClaudeClient, llm.DryRunClient):
        monkeypatch.setattr(cls, "complete", lambda self, **kw: calls.append(kw) or "")
    lake = universe_lake(tmp_path)
    s = scan(lake)
    assert calls == [] and dp.NoLLM.calls == 0 and s.plan.tokens == 0
    assert any(r.depth == "quick" for r in s.rows)
    # an analyst that asks for an LLM at quick depth stops the run
    from smt.analysts.market_activity import liquidity

    def asks(ctx):
        ctx.llm.complete(task="x", prompt="y")

    monkeypatch.setattr(dp, "known_quick", lambda: {"liquidity": liquidity, "asks": asks})
    with pytest.raises(RuntimeError, match="quick runs are code only"):
        dp.run_quick(lake, D_, "DDD", D, {"quick_analysts": ["asks"]})


def test_plan_is_printed_before_the_rest_runs(tmp_path, monkeypatch):
    lake = universe_lake(tmp_path)
    events = []
    real_q, real_f = dp.run_quick, dp.run_full
    monkeypatch.setattr(dp, "run_quick", lambda *a, **k: events.append("quick " + a[2]) or real_q(*a, **k))
    monkeypatch.setattr(dp, "run_full", lambda *a, **k: events.append("full " + a[2]) or real_f(*a, **k))
    s = sc.run_scan(lake, D, IDX, on_plan=lambda t: events.append(t), rules=rules(timing_sample=1))
    i = next(k for k, e in enumerate(events) if e.startswith("Plan:"))
    assert events[:i] == ["quick DDD", "full AAA"]  # one measured stock per depth
    assert sorted(events[i + 1:]) == ["full BBB", "full CCC", "quick EEE"]
    t = events[i]
    assert "quick: 2 stock(s)" in t and "full: 3 stock(s)" in t and "(measured on 1 scanned stock(s)" in t and "Tokens: 0" in t
    assert s.plan.counts == {"quick": 2, "full": 3}


def r_(sym, grade="B", checks=0, near=0):
    return sc.Row(sym, sym, "quick", grade, "general", [f"c{i}" for i in range(checks)], [f"n{i}" for i in range(near)])


def test_sort_grade_then_checks_then_near_never_a_score():
    rows = [r_("Z", "B", 3, 0), r_("Y", "A", 0, 0), r_("X", "B", 3, 2), r_("W", "B", 1, 5), r_("V", "A", 1, 0)]
    assert [r.symbol for r in sc.sort_rows(rows)] == ["V", "Y", "X", "Z", "W"]


def test_as_of_rule_members_known_on_the_date(tmp_path):
    lake = universe_lake(tmp_path, ended=("DDD",))
    s = sc.run_scan(lake, D, IDX, on_plan=lambda t: None)  # DDD left on 15 Jun: not a member on 30 Jun
    assert "DDD" not in [r.symbol for r in s.rows + s.not_scanned]
    s = sc.run_scan(lake, date(2026, 5, 31), IDX, on_plan=lambda t: None)  # before the first stored list
    assert s.rows == [] and s.not_scanned == [] and "no member list of IDX:TEST5 known on 2026-05-31" in s.note
    from smt.data.members import members_asof
    assert {i for i, _ in members_asof(lake, IDX, date(2026, 6, 10))} == {A_, B_, C_, D_, E_}


def test_header_page_and_no_banned_words(tmp_path):
    s = scan(universe_lake(tmp_path))
    md, ht = sc.to_markdown(s), sc.to_html(s)
    assert "**Screen, not a recommendation. Weights are 0.**" in md and s.weights_zero
    assert "/stock/AAA?as_of=2026-06-30" in ht and "Tokens: 0" in md
    check_words(md)
    check_words(ht)
    with pytest.raises(ValueError):
        check_words("We recommend this.")  # only the exact disclaimer is let through


def test_bad_rules_refused(tmp_path):
    import json

    p = tmp_path / "r.json"
    good = json.loads(dp.RULES.read_text())
    for change, msg in (({"quick_analysts": ["position_size"]}, "not a code analyst"),
                        ({"full_for": ["everyone"]}, "full_for"), ({"timing_sample": 0}, "timing_sample")):
        p.write_text(json.dumps({**good, **change}))
        with pytest.raises(ValueError, match=msg):
            dp.load_rules(p)


def test_web_scan_page_builds_and_stores_nothing(tmp_path):
    from fastapi.testclient import TestClient

    from smt.web.app import create_app

    lake = universe_lake(tmp_path)
    before = sorted(p.name for p in (tmp_path / "lake" / "canonical").iterdir())
    app = create_app(lake_path=str(tmp_path / "lake"), reports_dir=tmp_path / "reports")
    c = TestClient(app, base_url="http://127.0.0.1", raise_server_exceptions=False)
    r = c.get("/scan", params={"as_of": str(D), "index": "TEST5"})
    assert r.status_code == 200, r.text
    assert "Screen, not a recommendation. Weights are 0." in r.text and "href='/stock/AAA?as_of=2026-06-30'" in r.text
    assert sorted(p.name for p in (tmp_path / "lake" / "canonical").iterdir()) == before
    assert (tmp_path / "reports" / "scan_2026-06-30.md").exists() and lake.has("index_members")
    assert c.get("/scan", params={"as_of": str(D), "index": "bad index!"}).status_code == 404


# ---------------------------------------------------------------- red team, 16 Dec 2026


def test_members_take_the_latest_list_on_the_date(tmp_path):
    """Production writes valid_to = None on every list: a stock dropped from a later list must not stay a member."""
    from smt.data.members import members_asof

    lake = universe_lake(tmp_path)  # list of 1 Jun: 5 members
    rows = [{"index_id": IDX, "instrument_id": iid, "valid_from": date(2026, 6, 20), "valid_to": None,
             "industry": None, "source": "t", "source_ref": sym, "published_at": datetime(2026, 6, 20, tzinfo=UTC),
             "ingested_at": datetime(2026, 6, 20, tzinfo=UTC), "raw_sha256": "t6", "schema_version": 2}
            for iid, sym in ((A_, "AAA"), (B_, "BBB"), (C_, "CCC"), (D_, "DDD"))]  # EEE dropped on 20 Jun
    lake.write("index_members", pa.Table.from_pylist(rows), "t6")
    assert {i for i, _ in members_asof(lake, IDX, date(2026, 6, 30))} == {A_, B_, C_, D_}
    assert {i for i, _ in members_asof(lake, IDX, date(2026, 6, 19))} == {A_, B_, C_, D_, E_}


def test_plan_times_only_scanned_stocks_by_hand(monkeypatch):
    """Quick: Q1 grade C (0 s, not counted), Q2 and Q3 scanned at 2 s and 4 s: 3 s each; Q4..Q6 left: 3 x 3 = 9 s.
    Full: F1 and F2 timed at 5 s each. Expected = spent (0 + 2 + 4 + 5 + 5 = 16) + 9 left = 25 s."""
    secs = {"Q1": 0.0, "Q2": 2.0, "Q3": 4.0, "Q4": 1.0, "Q5": 1.0, "Q6": 1.0, "F1": 5.0, "F2": 5.0}

    def fake(depth):
        def run(lake, iid, sym, as_of, *rest):
            r = dp.StockRun(iid, sym, depth, dp.DataGrade.B, [], "general", seconds=secs[sym])
            r.refused_reason = "data grade C: no price" if sym == "Q1" else None
            return r
        return run

    monkeypatch.setattr(dp, "run_quick", fake("quick"))
    monkeypatch.setattr(dp, "run_full", fake("full"))
    stocks = [(s, s) for s in secs]
    depths = {s: ("full" if s.startswith("F") else "quick") for s in secs}
    seen = []
    plan, runs = dp.run_all(None, stocks, depths, D, {"timing_sample": 2}, seen.append)
    assert plan.per_stock == {"quick": 3.0, "full": 5.0} and plan.sample == {"quick": 2, "full": 2}
    assert plan.expected_seconds == 25.0 and "about 25 s" in seen[0] and len(runs) == 8


def test_no_rank_column_and_the_order_is_labelled(tmp_path):
    s = scan(universe_lake(tmp_path))
    md, ht = sc.to_markdown(s), sc.to_html(s)
    assert "| Stock | Depth |" in md and "| # |" not in md and "<th>#</th>" not in ht
    assert "Not a ranking" in md and "within 10.0% of it, as printed" in md and "Not a ranking" in sc.terminal(s)
    s.near_share = 0.15  # the text follows the map's near_share
    assert "within 15.0% of it" in sc.to_markdown(s)
