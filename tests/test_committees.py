"""Horizon committees and limit tests, with round numbers. Code only: no LLM, no new maths."""

import copy
import json
import re
from datetime import date

import pytest
from test_cost_of_capital import coc  # noqa: F401  (fixture)
from test_report import page_for

from smt import committees as cm
from smt.analysts.credit import LENDER_TEXT
from smt.review_llm import page_facts
from smt.schema import (AnalystKind, AnalystReport, Call, DataGrade, Direction, Evidence, Horizon, HorizonVerdict,
                        HorizonView, LimitTest, Verdict, neutral_views)

D = date(2026, 6, 30)


def lt(name, value, limit, direction="above", unit="pct", fired=None, check=None):
    fired = (value > limit if direction == "above" else value < limit) if fired is None else fired
    return LimitTest(name=name, label=name.replace("_", " "), value=value, limit=limit, direction=direction, unit=unit,
                     fired=fired, limits_file="x.json", version="v1", check=check if fired else None)


def rep(aid, finding="Figures 1.", tests=(), views=None, gaps=()):
    ev = [Evidence(id="e", source_type="filing", ref="r", as_of=D)] if views else []
    return AnalystReport(analyst_id=aid, unit="equity_research", kind=AnalystKind.CODE, symbol="X", as_of=D,
                         finding=finding, views=views or neutral_views(), evidence=ev, could_not_check=list(gaps),
                         limit_tests=list(tests))


def view(direction, strength, horizon=Horizon.MID):
    return [HorizonView(horizon=h, direction=direction if h == horizon else Direction.NEUTRAL,
                        strength=strength if h == horizon else 0.0, confidence=0.5) for h in Horizon]


def state(reports, reasons=("no desk has a proven edge for this horizon yet",), call=Call.NO_CALL):
    v = Verdict(symbol="X", as_of=D, data_grade=DataGrade.A,
                horizons=[HorizonVerdict(horizon=h, call=call, confidence=0.0, reasons=list(reasons)) for h in Horizon])
    return {"reports": reports, "verdict": v, "desk_reports": []}


def by(cs, h):
    return next(c for c in cs if c.horizon == h)


# ---------------------------------------------------------------- near a limit, both ways; fired is a risk, not "near"

def test_near_limit_both_ways_and_fired_is_a_risk():
    check = "Check: net debt is 3.5x EBITDA, above 3.0x."
    tests = [lt("net_debt_rise_max", 0.46, 0.50, unit="pct_signed"),          # 8% under: near
             lt("acquisitions_to_ocf", 0.44, 0.50),                            # 12% under: not near
             lt("interest_cover_min", 3.2, 3.0, "below", "x"),                 # 6.7% over a floor: near
             lt("stress_cover_min", 3.4, 3.0, "below", "x"),                   # 13.3%: not near
             lt("net_debt_ebitda_max", 3.5, 3.0, unit="x", check=check)]       # fired: a risk, never "near"
    c = by(cm.committees(state([rep("credit", f"Net debt 3.5x. {check}", tests)])), "mid")
    assert c.near == ["interest cover min 3.2x against limit 3x (6.7% above the limit; the Check fires below it)",
                      "net debt rise max +46.0% against limit 50% (8.0% below the limit; the Check fires above it)"]
    assert c.risks == [check]
    assert cm.distance(lt("x", 0.55, 0.50)) is None and cm.distance(lt("x", 0.5, 0.0)) is None


def test_exactly_ten_percent_is_near_and_just_past_is_not():
    # as printed (16 Dec 2026, shared with the sentinel): 0.8999 is 10.01% away, printed 10.0%: near; 0.8994 is
    # 10.06%, printed 10.1%: not near
    c = by(cm.committees(state([rep("credit", "x 1.", [lt("a", 0.9, 1.0), lt("b", 0.8994, 1.0)])])), "mid")
    assert len(c.near) == 1 and c.near[0].startswith("a 90.0% against limit 100%")


def test_committees_and_sentinel_share_one_near_rule():
    """Same label, same number: 1.0 - 0.89995 = 10.005% from the limit, printed 10.0%: near for both."""
    from smt import sentinel as sn

    t = lt("x_max", 0.89995, 1.0)
    assert cm.distance(t) > 0.10 and f"{cm.distance(t):.1%}" == "10.0%"
    assert cm.near_distance(t, 0.10) is not None
    c = by(cm.committees(state([rep("credit", "x 1.", [t])])), "mid")
    assert len(c.near) == 1 and "(10.0% below the limit" in c.near[0]
    assert sn._near({"analyst": "credit", **t.model_dump()}, 0.10) is not None  # the sentinel agrees
    assert cm.near_distance(lt("y", 0.8988, 1.0), 0.10) is None  # 10.12%, printed 10.1%
    # 2.0 points closer, as printed: 2.3% to 0.3% is 1.9999... in floats
    assert cm.points_closer(0.023, 0.003) == 2.0 and cm.points_closer(0.023, 0.0035) == 1.9


def test_short_horizon_keeps_only_the_credit_liquidity_line():
    liq = "Check: cash is 0.11 times borrowings due within a year, below 0.50."
    lev = "Check: net debt is 3.5x EBITDA, above 3.0x."
    tests = [lt("cash_to_short_debt_min", 0.11, 0.5, "below", "ratio", check=liq),
             lt("net_debt_ebitda_max", 3.5, 3.0, unit="x", check=lev), lt("net_debt_rise_max", 0.48, 0.5)]
    cs = cm.committees(state([rep("credit", f"Text 1. {lev} {liq}", tests)]))
    assert by(cs, "short").risks == [liq] and by(cs, "short").near == []
    assert by(cs, "mid").risks == [lev, liq] and len(by(cs, "mid").near) == 1


# ---------------------------------------------------------------- lender, not built, no-call reasons

def test_lender_has_credit_not_available():
    cs = cm.committees(state([rep("credit", LENDER_TEXT)]))
    for h in ("short", "mid"):
        assert "credit (not applicable for this stock type)" in by(cs, h).not_available
    assert "earnings_quality (not built)" in by(cs, "mid").not_available  # no report at all
    # a company with no borrowings says "not applicable: no borrowings" for one line: credit stays available
    tcs = rep("credit", "Stock type: general. Share of borrowings due within a year: not applicable: no borrowings.")
    assert by(cm.committees(state([tcs])), "mid").not_available == ["earnings_quality (not built)",
                                                                     "earnings_power (not built)",
                                                                     "relative_valuation (not built)"]


def test_no_call_reasons_as_scoring_states_them():
    reasons = ["no desk has a proven edge for this horizon yet: every verdict weight is 0 (weights version v), so no "
               "call is made", "price: latest stored close is 2026-06-01, more than 7 days before 2026-06-30"]
    c = by(cm.committees(state([], reasons)), "long")
    assert c.call == "no_call" and cm.call_text(c) == "No call"
    assert c.call_reasons[:2] == reasons
    assert c.call_reasons[2].startswith("desks with weight 0 for this horizon: equity_research, ")
    assert c.missing[0] == "blocks a call: " + reasons[1]


def test_reasons_for_and_against_strongest_first_with_key_figure():
    reports = [rep("price_structure", "Close 100 on 2026-06-30. 3-month return +12.0% (Nifty +3.0%).",
                   views=view(Direction.POSITIVE, 0.3, Horizon.SHORT)),
               rep("liquidity", "Median daily traded value Rs 5 crore.", views=view(Direction.POSITIVE, 0.6, Horizon.SHORT)),
               rep("market_beta", "Beta 1.4.", views=view(Direction.NEGATIVE, 0.2, Horizon.SHORT)),
               rep("financial_trend", "Revenue +5%.")]
    c = by(cm.committees(state(reports)), "short")
    assert c.reasons_for == ["liquidity: positive, strength 0.60: Median daily traded value Rs 5 crore.",
                             "price_structure: positive, strength 0.30: 3-month return +12.0% (Nifty +3.0%)."]
    assert c.reasons_against == ["market_beta: negative, strength 0.20: Beta 1.4."]
    assert c.neutral == ["financial_trend"]


# ---------------------------------------------------------------- order of risks

def test_order_of_risks_review_credit_forensic_rest_and_cap():
    class Rv:
        veto = ["re-check failed: revenue"]
        desk_reports = []

        def lines(self):
            return [type("C", (), {"status": "fail", "text": "P/E does not match"})()]

    reports = [rep("capital_returns", "Check: ROE is low, above 1.0. Check: one more, above 2.0."),
               rep("forensic_notes", "Check: contingent liabilities are 30.0% of net worth, above 20.0%."),
               rep("capital_allocation", "Check: payout 120.0% of free cash flow, above 100%.")]
    st = state(reports)
    st["review"] = Rv()
    c = by(cm.committees(st), "long")
    assert c.risks == ["review veto: re-check failed: revenue", "FAIL: P/E does not match",
                       "Check: contingent liabilities are 30.0% of net worth, above 20.0%.",
                       "Check: ROE is low, above 1.0.", "Check: one more, above 2.0."]
    assert c.more_risks == 1  # the capital allocation line is past the cap of 5 (map order: capital_returns first)
    mid = by(cm.committees(st), "mid")
    assert mid.risks[:2] == ["review veto: re-check failed: revenue", "FAIL: P/E does not match"]


# ---------------------------------------------------------------- the map file

def test_shipped_map_reads_and_names_known_analysts():
    m = cm.load_map()
    assert m["version"] == "2026-12-14" and m["near_share"] == 0.10
    assert [e["analyst"] for e in m["horizons"]["short"]][-1] == "credit"
    assert m["horizons"]["short"][-1]["limits"] == ["cash_to_short_debt_min"]


@pytest.mark.parametrize("change,msg", [
    (lambda m: m["horizons"]["mid"].append({"analyst": "crystal_ball"}), "unknown analyst id 'crystal_ball'"),
    (lambda m: m["horizons"].pop("long"), "exactly short, mid, long"),
    (lambda m: m.update(near_share=1.5), "near_share"),
    (lambda m: m["horizons"]["short"].append({"analyst": "credit", "limits": "cash"}), "must be a list"),
    (lambda m: m.pop("risk_order"), "'risk_order' missing"),
])
def test_bad_map_refused(tmp_path, change, msg):
    m = json.loads(cm.MAP.read_text())
    change(m)
    p = tmp_path / "committee_map.json"
    p.write_text(json.dumps(m))
    with pytest.raises(ValueError, match=re.escape(msg)):
        cm.load_map(p)


# ---------------------------------------------------------------- limit tests match Check lines, analyst by analyst

LIMIT_CHECK = re.compile(r"\b(above|below|beyond|outside)\b [-+]?\d|points faster\.|\(limit \d")


def fire_all(settings):
    out = copy.deepcopy(settings)
    for k in out["limits"]:
        out["limits"][k] = 1e9 if k.endswith("_min") or k == "tax_rate_low" else -1.0
    return out


@pytest.mark.parametrize("forced", [False, True])
def test_every_fired_test_is_a_check_line_and_every_limit_check_has_a_test(tmp_path, coc, monkeypatch, forced):
    import importlib

    if forced:  # every limit set so that it fires, where the fixture has the figure
        for name in ("business_model", "capital_allocation", "credit", "earnings_quality", "forensic_notes"):
            mod = importlib.import_module(f"smt.analysts.{name}")
            real = mod.load_limits
            monkeypatch.setattr(mod, "load_limits", lambda path=None, real=real: fire_all(real(path)))
    from smt.graph import run
    from smt.store import FeatureStore
    from test_valuation import AS_OF, ISIN, _build as build

    ctx = build(tmp_path)
    st = run("X", AS_OF, FeatureStore(), lake=ctx.lake, instrument_id=ISIN)
    fired_total = 0
    for r in st["reports"]:
        lines = [m.group(0) for m in cm.CHECK_LINE.finditer(r.finding)]
        fired = {t.check for t in r.limit_tests if t.fired}
        fired_total += len(fired)
        assert fired <= set(lines), (r.analyst_id, fired - set(lines))
        for t in r.limit_tests:
            assert t.fired == (t.check is not None)
        for line in lines:
            if LIMIT_CHECK.search(line):
                assert line in fired, (r.analyst_id, line)
    if forced:
        assert fired_total >= 8  # credit, capital allocation and earnings quality fire on the fixture
        names = {t.name for r in st["reports"] for t in r.limit_tests}
        assert {"net_debt_ebitda_max", "interest_cover_min", "cash_to_short_debt_min", "stress_cover_min",
                "net_debt_rise_max", "share_count_rise", "tax_rate_high", "tax_rate_low", "exceptional_share"} <= names


# ---------------------------------------------------------------- the page

def test_page_block_before_key_numbers_and_reviewer_input_unchanged(tmp_path, coc):
    from smt.report import to_html, to_markdown

    p, _ = page_for(tmp_path)
    assert [c.horizon for c in p.committees] == ["short", "mid", "long"]
    md, ht = to_markdown(p), to_html(p)
    assert md.index("### Verdict by horizon") < md.index("## 4. Key numbers")
    assert "#### Short (3-5 months): No call" in md and "<h4 class='call'>Long (2 years): No call</h4>" in ht
    with_block = page_facts(p)
    p.committees = []
    assert page_facts(p) == with_block  # the block never enters the AI reviewers' input


@pytest.mark.parametrize("paid, fires", [(100, False), (101, True)])
def test_capital_allocation_payout_test_matches_its_check(paid, fires):
    """Free cash flow 100 crore (operating cash 100, no capex): payout 100 is at the limit, 101 above it."""
    from test_capital_allocation import CR, LIM, window

    from smt.analysts.base import LimitBook
    from smt.analysts.capital_allocation import SETTINGS, load_limits, window_lines

    book, checks = LimitBook(load_limits(), SETTINGS), []
    window_lines(window(dividends=paid), 1000 * CR, LIM, checks, {}, [], book)
    t = next(t for t in book.tests if t.name == "payout_to_fcf")
    assert (t.value, t.limit, t.fired) == (pytest.approx(paid / 100), 1.0, fires)
    assert checks == ([t.check] if fires else [])


# ---------------------------------------------------------------- red team fixes (14 Dec 2026)

def test_say_do_and_ownership_with_no_data_are_not_available():
    from smt.analysts.ownership import LABEL as OWN
    from smt.analysts.say_do import LABEL as SD

    reports = [rep("say_do", f"Management say-do. {SD} No verified promises from earnings call transcripts loaded."),
               rep("ownership", f"{OWN} Quarter to 2026-06-30 not used: sum check failed. No usable shareholding "
                                "pattern loaded as of 2026-12-12; not computed.")]
    cs = cm.committees(state(reports))
    assert "say_do (no data for this stock)" in by(cs, "long").not_available and by(cs, "long").neutral == []
    assert "ownership (no data for this stock)" in by(cs, "short").not_available


def test_a_call_keeps_the_engine_reasons():
    reasons = ["equity_research: positive, strength 0.50, confidence 0.60, weight 1", "score +0.300, confidence 0.60"]
    c = by(cm.committees(state([], reasons, call=Call.CONSIDER)), "mid")
    assert c.call_reasons == reasons and cm.lines(c)[0] == ("The scoring engine's reasons", reasons)


def test_key_figure_never_splits_or_cuts_a_filing_quote():
    from smt.report import check_words

    q = "“Fair value. Gain on the put option liability " + "x" * 200 + "”"
    r = rep("price_structure", f"Close 10 on 2026-06-30. Item {q} booked.", views=view(Direction.POSITIVE, 0.5, Horizon.SHORT))
    k = cm.key_figure(r, "Item")  # the long sentence with the quote
    assert k.count("“") == k.count("”") and k.endswith("...")
    check_words(k)
    assert cm.sentences(f"A 1. Item {q} booked. B 2.")[1] == f"Item {q} booked."


def test_portfolio_page_has_one_line_per_holding_per_horizon(tmp_path):
    from test_portfolio import D as PD
    from test_portfolio import make_lake

    from smt.analysts import portfolio as pf
    from smt.graph import run
    from smt.report import build_portfolio_page, check_words, portfolio_html, portfolio_markdown
    from smt.store import FeatureStore

    lake = make_lake(tmp_path)
    book = pf.get_book(lake, PD)
    runs = []
    for h in book.covered + book.not_covered:
        store = FeatureStore()
        runs.append((h, run(h.symbol, PD, store, lake=lake, instrument_id=h.iid), store))
    v = runs[-1][1]["verdict"]  # make one holding's verdict a refusal
    runs[-1][1]["verdict"] = v.model_copy(update={"horizons": [], "refused_reason": "data grade C: no prices"})
    p = build_portfolio_page(book, runs, "abc")
    assert [r[:3] for r in p.by_horizon[:3]] == [["AAA", "short (3-5 months)", "No call"],
                                                 ["AAA", "mid (6-12 months)", "No call"],
                                                 ["AAA", "long (2 years)", "No call"]]
    assert p.by_horizon[-1] == [runs[-1][0].symbol, "all", "refused: data grade C: no prices", "not checked"]
    assert len(p.by_horizon) == 3 * (len(runs) - 1) + 1
    md, ht = portfolio_markdown(p), portfolio_html(p)
    assert "## 7. Verdict by horizon" in md and "| Holding | Horizon | Call | Top risk |" in md
    assert "<h2>7. Verdict by horizon</h2>" in ht
    check_words(md)
    check_words(ht)
