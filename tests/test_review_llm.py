"""The review's three LLM reviewers (bear advocate, contradiction finder, pre-mortem). LLM mocked (FakeLLM): no real
call. The page is the made-up one of test_report (test_valuation filings, every quarter the same)."""

import json
import re

import pytest
from test_cost_of_capital import coc  # noqa: F401  (fixture)
from test_report import page_for

from smt.llm import FakeLLM
from smt.report import BANNED, to_html, to_markdown
from smt.review import case_against
from smt.review_llm import (MAX_TOKENS, REVIEWERS, TASK, THINKING_OFF, TITLE, check_point, compact_line, page_facts, payload, payload_json,
                            run_case_against)
from smt.store import FeatureStore

BEAR, CONTRA, PRE = REVIEWERS


@pytest.fixture
def page(tmp_path, coc):  # noqa: F811
    p, _ = page_for(tmp_path)
    return p


def fact(page, label):
    return next(f for f in page_facts(page) if f["label"] == label)


def ans(*points):
    return json.dumps({"points": list(points)})


def combined(bear=(), contra=(), pre=(), drop=None, bad=None):
    """The one answer for the three reviewers; drop leaves a key out, bad replaces it with a malformed value."""
    out = {"bear_advocate": list(bear), "contradictions": list(contra), "pre_mortem": list(pre)}
    if drop:
        out.pop(drop)
    if bad:
        out[bad] = "not a list"
    return json.dumps(out)


# ---------------------------------------------------------------- the code checks, one drop rule at a time

def test_each_drop_rule_and_a_clean_point(page):
    facts = {f["id"]: f for f in page_facts(page)}
    labels = {f["label"].lower() for f in facts.values() if f["kind"] == "figure"}
    pe = fact(page, "P/E")
    num = re.search(r"[\d.]+", pe["value"]).group(0)
    clean = {"text": f"The P/E of {pe['value']} leaves little room if profit stalls; a lower P/E would weaken this.",
             "fact_ids": [pe["id"]]}
    assert check_point(clean, BEAR, facts, labels, BANNED) is None
    assert check_point({**clean, "fact_ids": ["F999"]}, BEAR, facts, labels, BANNED) == \
        "cites a fact id that is not on this page"
    assert check_point({**clean, "text": f"P/E {num} and growth of 17% a year"}, BEAR, facts, labels, BANNED) == \
        "number 17% is not printed in a cited fact with that sign and unit"
    assert check_point({**clean, "text": "Investors should sell before profit stalls."}, BEAR, facts, labels,
                       BANNED) == "banned or call word"
    assert check_point({**clean, "text": "Better to avoid this stock."}, BEAR, facts, labels, BANNED) == \
        "banned or call word"
    nc = next(f for f in facts.values() if f["kind"] == "figure" and f["value"].startswith("not available"))
    stated = {"text": f"{nc['label']} is high, which is a risk.", "fact_ids": [nc["id"]]}
    assert check_point(stated, BEAR, facts, labels, BANNED).startswith(f"states as fact what {nc['id']} marks")
    said = {"text": f"{nc['label']} is not available, so this risk cannot be measured.", "fact_ids": [nc["id"]]}
    assert check_point(said, BEAR, facts, labels, BANNED) is None
    assert check_point({**clean, "text": " ".join(["word"] * 61)}, BEAR, facts, labels, BANNED) == "more than 60 words"
    assert check_point({"text": "x", "fact_ids": []}, BEAR, facts, labels, BANNED) == "cites no fact id"
    # a contradiction cites both facts; a pre-mortem path names a fact label on the page to watch
    assert check_point(clean, CONTRA, facts, labels, BANNED) == "a contradiction must cite both facts of the pair"
    assert check_point(clean, PRE, facts, labels, BANNED) == "no watch item"
    assert check_point({**clean, "watch": "Moon phase"}, PRE, facts, labels, BANNED) == \
        "watch item is not a fact label on this page"
    assert check_point({**clean, "watch": "P/E"}, PRE, facts, labels, BANNED) is None


# ---------------------------------------------------------------- the run

def test_run_keeps_clean_points_drops_the_rest_and_counts_them(page, capsys):
    pe, mv = fact(page, "P/E"), fact(page, "Market value")
    good = {"text": f"The P/E of {pe['value']} assumes profit keeps up; a lower P/E would weaken this.",
            "fact_ids": [pe["id"]]}
    bad = {"text": "Growth must reach 25% a year.", "fact_ids": [pe["id"]]}
    pair = {"text": f"Market value {mv['value']} against P/E {pe['value']}.", "fact_ids": [pe["id"], mv["id"]]}
    path = {**good, "watch": "P/E"}
    llm = FakeLLM(FeatureStore(), responses={TASK: combined([good, bad, good], [pair], [path] * 6)})
    ca = run_case_against(page, llm)
    assert llm.sent == 1  # one call per stock for the three reviewers
    parts = {p.key: p for p in ca.parts}
    assert (parts["bear"].written, len(parts["bear"].kept), len(parts["bear"].dropped)) == (3, 2, 1)
    assert parts["bear"].dropped[0][1] == "number 25% is not printed in a cited fact with that sign and unit"
    assert len(parts["contradiction"].kept) == 1
    assert len(parts["premortem"].kept) == 5 and parts["premortem"].dropped == [(good["text"], "over the limit of 5 points")]
    out = capsys.readouterr().out
    assert "Bear advocate: 3 written, 2 kept (2 marked (comparison not checked by code)), 1 dropped" in out and "dropped (number 25% is not printed" in out
    md = to_markdown(page.__class__(**{**page.__dict__, "case_against": ca}))
    assert re.search(r"## \d+\. " + re.escape(TITLE), md)
    assert "Bear advocate: 3 written, 2 kept, 1 dropped." in md and "- dropped: number 25% is not printed" in md
    assert "Growth must reach" not in md  # a dropped point's text is not printed on the page
    assert "[facts: P/E]" in md and "Watch: P/E." in md


def test_none_found_is_valid_for_the_contradiction_finder(page):
    llm = FakeLLM(FeatureStore(), default=combined())
    ca = run_case_against(page, llm)
    contra = next(p for p in ca.parts if p.key == "contradiction")
    assert contra.written == 0 and contra.status == "run"
    assert "Contradiction finder: 0 written, 0 kept, 0 dropped. None found." in "\n".join(
        __import__("smt.review_llm", fromlist=["lines"]).lines(ca))


def test_cache_same_input_makes_no_second_call(page):
    store = FeatureStore()
    llm = FakeLLM(store, default=combined())
    run_case_against(page, llm)
    assert llm.sent == 1
    llm2 = FakeLLM(store, default=combined())
    a, b = run_case_against(page, llm2), run_case_against(page, llm2)
    assert llm2.sent == 0 and llm2.cache_hits == 2 and a.digest == b.digest


def test_budget_guard_stops_a_run_over_the_limit(page):
    llm = FakeLLM(FeatureStore(), default=ans(), max_run_tokens=500)
    ca = run_case_against(page, llm)
    assert llm.sent == 0 and ca.status == "not run"
    assert all(p.why.startswith("budget guard: LLM budget:") for p in ca.parts)


def test_a_reply_cut_off_at_the_limit_is_a_failed_call(page, capsys):
    store = FeatureStore()
    llm = FakeLLM(store, default='{"bear_advocate": [{"text": "The P/E', output_tokens=5000)
    ca = run_case_against(page, llm)
    assert all(p.status == "not run" and not p.kept and "cut off at the" in p.why for p in ca.parts)
    assert ca.why.startswith("the reply was cut off at the 4,000-token limit: a failed call, nothing kept, not cached")
    assert '{"bear_advocate": [{"text": "The P/E' in capsys.readouterr().out  # printed as it came
    assert llm.sent == 1  # not retried
    assert run_case_against(page, FakeLLM(store, default=combined())).status == "run"  # not served from the cache


def test_not_run_after_a_critical_check_failure(page):
    llm = FakeLLM(FeatureStore(), default=ans())
    rv = type("R", (), {"veto": ["re-check market value: fail"]})()
    ca = case_against(page, rv, llm)
    assert ca.status == "not run" and llm.sent == 0
    assert ca.why == "a critical code check failed (re-check market value: fail), so the reviewers were not run"


def test_page_block_in_all_three_states(page):
    llm = FakeLLM(FeatureStore(), default=combined())
    states = {"not asked": None, "veto": run_case_against(page, llm, ["re-check: fail"]),
              "run": run_case_against(page, FakeLLM(FeatureStore(), default=combined()))}
    for name, ca in states.items():
        p = page.__class__(**{**page.__dict__, "case_against": ca})
        md, ht = to_markdown(p), to_html(p)
        assert TITLE in md and TITLE in ht
        if name == "not asked":
            assert "Not run: not asked for on this run." in md
        elif name == "veto":
            assert "Not run: a critical code check failed (re-check: fail)" in md
        else:
            assert "Bear advocate: 0 written, 0 kept, 0 dropped." in md


def test_compact_input_holds_the_same_fact_ids_as_the_json_form(page):
    facts = page_facts(page)
    body, digest = payload(page.symbol, page.as_of, facts)
    compact_ids = re.findall(r"^id: (\S+?) \|", body, re.M)
    json_ids = [f["id"] for f in json.loads(payload_json(page.symbol, page.as_of, facts))["facts"]]
    assert compact_ids == json_ids and len(set(compact_ids)) == len(compact_ids)
    assert len(body.splitlines()) == len(facts) + 1  # one line per fact, plus the stock line
    na = next(f for f in facts if f["value"].startswith("not available"))
    assert compact_line(na).endswith("| status: not computed")
    plain = fact(page, "P/E")
    assert "status:" not in compact_line(plain) and "| value: " in compact_line(plain)
    assert all(not f["label"] or f["label"] not in f["value"] or f["kind"] == "figure" for f in facts)


def test_reviewers_add_no_feature(page):
    store = FeatureStore()
    before = store._con.execute("select count(*) from features").fetchone()[0]
    run_case_against(page, FakeLLM(store, default=ans()))
    assert store._con.execute("select count(*) from features").fetchone()[0] == before


def test_one_bad_part_does_not_lose_the_good_parts(page):
    pe = fact(page, "P/E")
    good = {"text": f"The P/E of {pe['value']} assumes profit keeps up; a lower P/E would weaken this.",
            "fact_ids": [pe["id"]]}
    ca = run_case_against(page, FakeLLM(FeatureStore(), default=combined([good], drop="contradictions",
                                                                          bad="pre_mortem")))
    parts = {p.key: p for p in ca.parts}
    assert ca.status == "run" and len(parts["bear"].kept) == 1
    assert parts["contradiction"].status == "not run" and parts["contradiction"].why == \
        'part "contradictions" is missing from the answer; the other parts are kept'
    assert parts["premortem"].why == 'part "pre_mortem" is not a list of points; the other parts are kept'


def test_one_call_with_thinking_off_and_the_output_allowance():
    assert MAX_TOKENS == 4000 and THINKING_OFF == {"claude-sonnet-5-5": {"type": "between_tools"}}


def test_thinking_off_is_sent_for_claude_sonnet_5_5(page):
    class Sonnet(FakeLLM):
        model = "claude-sonnet-5-5"
    llm = Sonnet(FeatureStore(), default=combined())
    run_case_against(page, llm)
    assert llm.last_thinking == {"type": "between_tools"}
    other = FakeLLM(FeatureStore(), default=combined())
    run_case_against(page, other)
    assert other.last_thinking is None  # another model: nothing sent it may reject


# ---------------------------------------------------------------- red team (12 Dec 2026)

def _ctx(page):
    facts = {f["id"]: f for f in page_facts(page)}
    return facts, {f["label"].lower() for f in facts.values() if f["kind"] == "figure"}


def test_a_dropped_point_with_a_banned_word_never_stops_the_page_being_written(page, tmp_path):
    from smt.report import write
    pe = fact(page, "P/E")
    bad = [{"text": "Investors should buy less of this.", "fact_ids": [pe["id"]]},
           {"text": "A buy-side target view.", "fact_ids": ["F9999 buy"]},
           {"text": f"The P/E is {pe['value']}.", "fact_ids": [pe["id"]], "watch": "Buy-side target"}]
    ca = run_case_against(page, FakeLLM(FeatureStore(), default=combined(bad[:2], [], bad[2:])))
    _, _, md = write(page.__class__(**{**page.__dict__, "case_against": ca}), tmp_path)  # check_words does not raise
    assert "- dropped: banned or call word" in md and "- dropped: cites a fact id that is not on this page" in md
    assert "- dropped: watch item is not a fact label on this page" in md and "buy" not in md.split(TITLE)[1].lower()


def test_the_number_check_matches_sign_and_unit_and_number_words(page):
    facts, labels = _ctx(page)
    pe = fact(page, "P/E")  # e.g. "5.0x"
    n = re.search(r"[\d.]+", pe["value"]).group(0)
    ok = {"text": f"The P/E of {n}x is the starting point.", "fact_ids": [pe["id"]]}
    assert check_point(ok, BEAR, facts, labels, BANNED) is None
    assert check_point({**ok, "text": f"The P/E rose {n}%."}, BEAR, facts, labels, BANNED).startswith(f"number {n}%")
    assert check_point({**ok, "text": f"The P/E fell to -{n}x."}, BEAR, facts, labels, BANNED).startswith(
        f"number -{n}x")
    for words in ("The P/E could halve.", "Profit would need to double.", "Two segments carry the P/E."):
        assert check_point({**ok, "text": words}, BEAR, facts, labels, BANNED) == \
            "a number written as a word is not printed in a cited fact"
    neg = {"id": "Z1", "kind": "figure", "label": "Free cash flow", "value": "Rs -10,082 crore", "basis": ""}
    f2 = {**facts, "Z1": neg}
    p = {"fact_ids": ["Z1"]}
    assert check_point({**p, "text": "Free cash flow is Rs -10,082 crore."}, BEAR, f2, labels, BANNED) is None
    assert check_point({**p, "text": "Free cash flow is +10,082 crore."}, BEAR, f2, labels, BANNED).startswith(
        "number +10082 crore")
    assert check_point({**p, "text": "Free cash flow is 10,082 lakh."}, BEAR, f2, labels, BANNED).startswith(
        "number 10082 lakh")


def test_the_not_computed_rule_is_checked_clause_by_clause(page):
    facts, labels = _ctx(page)
    roce = {"id": "Z2", "kind": "figure", "label": "ROCE", "value": "not available (not computed)", "basis": ""}
    f2 = {**facts, "Z2": roce}
    p = {"fact_ids": ["Z2"]}
    assert check_point({**p, "text": "ROCE is not computed here, but ROCE is weak and falling."}, BEAR, f2, labels,
                       BANNED) == "states as fact what Z2 marks 'not available'"
    assert check_point({**p, "text": "ROCE is not computed here, so returns cannot be judged."}, BEAR, f2, labels,
                       BANNED) is None
    done = {"id": "Z3", "kind": "not computed or not done", "label": "Credit note",
            "value": "Not done yet: credit ratings and rating changes.", "basis": ""}
    f3 = {**facts, "Z3": done}
    assert check_point({"fact_ids": ["Z3"], "text": "Credit ratings are weak."}, BEAR, f3, labels, BANNED) == \
        "states as fact what Z3 marks 'not done yet'"


def test_the_cache_key_includes_the_thinking_setting():
    store = FeatureStore()
    a = FakeLLM(store, default="with thinking off")
    a.complete(task="t", prompt="same", thinking={"type": "between_tools"})
    b = FakeLLM(store, default="no setting")
    assert b.complete(task="t", prompt="same") == "no setting" and b.sent == 1  # not served the other setting's reply
    c = FakeLLM(store, default="x")
    assert c.complete(task="t", prompt="same", thinking={"type": "between_tools"}) == "with thinking off" and c.sent == 0


def test_clauses_do_not_split_on_decimals_and_note_topics_need_every_word(page):
    facts, labels = _ctx(page)
    note = {"id": "Z4", "kind": "not computed or not done", "label": "Business mix note",
            "value": "Year on year by segment: not loaded (needs 8 quarters).", "basis": ""}
    seg = {"id": "Z5", "kind": "figure", "label": "Largest segment, share of segment revenue", "value": "90.1%",
           "basis": ""}
    f2 = {**facts, "Z4": note, "Z5": seg}
    text = ("Jewellery is 90.1% of segment revenue. Weakens it: year on year by segment is not loaded.")
    assert check_point({"text": text, "fact_ids": ["Z4", "Z5"]}, BEAR, f2, labels, BANNED) is None
    assert check_point({"text": "Year on year by segment is falling.", "fact_ids": ["Z4"]}, BEAR, f2, labels,
                       BANNED) == "states as fact what Z4 marks 'not loaded'"
    # a number word printed in a cited fact's own label is allowed ("Top two segments")
    top2 = {"id": "Z6", "kind": "figure", "label": "Top two segments, share of segment revenue", "value": "54.4%",
            "basis": ""}
    assert check_point({"text": "The top two segments are 54.4% of revenue.", "fact_ids": ["Z6"]}, BEAR,
                       {**facts, "Z6": top2}, labels, BANNED) is None


# ---------------------------------------------------------------- comparison words (owner's decision, 12 Dec 2026)

from smt.review_llm import NOT_CHECKED, comparisons  # noqa: E402

PE = {"id": "F1", "kind": "figure", "label": "P/E", "value": "30.0x", "basis": ""}
PE_HIST = {"id": "F2", "kind": "figure", "label": "P/E, 5-year median", "value": "20.0x", "basis": ""}
PAY = {"id": "F3", "kind": "figure", "label": "Dividends and buybacks", "value": "Rs 80 crore", "basis": ""}
FCF = {"id": "F4", "kind": "figure", "label": "Free cash flow", "value": "Rs 100 crore", "basis": ""}
FCF2 = {"id": "F5", "kind": "figure", "label": "Free cash flow, a year ago", "value": "Rs 300 crore", "basis": ""}
MARGIN = {"id": "F6", "kind": "figure", "label": "EBIT margin", "value": "25.0%", "basis": ""}
ROIC = {"id": "F7", "kind": "figure", "label": "ROIC", "value": "26.0%", "basis": ""}


def verdict(text, cited):
    cs = comparisons(text, cited)
    assert len(cs) == 1, cs
    return cs[0].holds


@pytest.mark.parametrize("text,cited,want", [
    ("P/E of 30.0x is above the median of 20.0x.", [PE, PE_HIST], True),
    ("P/E of 30.0x is higher than 20.0x.", [PE, PE_HIST], True),
    ("P/E of 20.0x exceeds 30.0x.", [PE, PE_HIST], False),
    ("P/E of 20.0x is greater than 30.0x.", [PE, PE_HIST], False),
    ("P/E of 30.0x is more than 20.0x.", [PE, PE_HIST], True),
    ("P/E of 20.0x is below 30.0x.", [PE, PE_HIST], True),
    ("P/E of 30.0x is lower than 20.0x.", [PE, PE_HIST], False),
    ("P/E of 30.0x is less than 20.0x.", [PE, PE_HIST], False),
    ("EBIT margin 25.0% is close to ROIC 26.0%.", [MARGIN, ROIC], True),
    ("P/E of 30.0x is near 20.0x.", [PE, PE_HIST], False),
    ("P/E of 30.0x is about the same as 20.0x.", [PE, PE_HIST], False),
    ("Payouts of Rs 80 crore took most of free cash flow of Rs 100 crore.", [PAY, FCF], True),
    ("Payouts of Rs 80 crore were the majority of Rs 300 crore.", [PAY, FCF2], False),
    ("Payouts of Rs 80 crore were more than half of Rs 100 crore.", [PAY, FCF], True),
    ("Payouts of Rs 80 crore were less than half of Rs 100 crore.", [PAY, FCF], False),
    ("Payouts of Rs 80 crore were less than half of Rs 300 crore.", [PAY, FCF2], True),
])
def test_each_comparison_word_true_and_false(text, cited, want):
    assert verdict(text, cited) is want


@pytest.mark.parametrize("text,cited", [
    ("P/E of 30.0x is above its history.", [PE]),  # one number
    ("P/E of 30.0x is above an EBIT margin of 25.0%.", [PE, MARGIN]),  # units differ
    ("EBIT margin 25.0% is most of ROIC 26.0%.", [MARGIN, ROIC]),  # not two amounts (part of a whole)
    ("Rs 80 crore is close to Rs 100 crore and above Rs 300 crore at P/E 30.0x.", [PAY, FCF, FCF2, PE]),  # no pair
    ("P/E of 30.0x is not above 20.0x.", [PE, PE_HIST]),  # negated
    ("P/E of 30.0x is no higher than 20.0x.", [PE, PE_HIST]),
    ("P/E of 20.0x is not near 30.0x.", [PE, PE_HIST]),
    ("P/E of 20.0x isn't really above 30.0x.", [PE, PE_HIST]),
])
def test_comparison_not_checkable_is_kept_and_marked(text, cited):
    cs = comparisons(text, cited)
    assert cs and all(c.holds is None for c in cs)


def test_no_comparison_word_no_check():
    assert comparisons("P/E is 30.0x; the median is 20.0x.", [PE, PE_HIST]) == []
    assert comparisons("a lower-margin mix and near-term risk at 30.0x", [PE]) == []


def test_false_comparison_drops_and_unchecked_one_is_marked_on_the_page(tmp_path):
    from smt.review_llm import REVIEWERS, check_part, lines, CaseAgainst

    rv = next(r for r in REVIEWERS if r.key == "bear")
    by_id = {f["id"]: f for f in (PE, PE_HIST, PAY, FCF)}
    pts = [{"text": "P/E of 20.0x is above the median of 30.0x.", "fact_ids": ["F1", "F2"]},
           {"text": "P/E of 30.0x is above its own history.", "fact_ids": ["F1"]},
           {"text": "P/E of 30.0x is above the median of 20.0x.", "fact_ids": ["F1", "F2"]}]
    part = check_part(rv, pts, by_id, {"p/e"})
    assert [w for _, w in part.dropped] == ["comparison is false"]
    assert [k["unchecked"] for k in part.kept] == [True, False]
    ca = CaseAgainst("run", digest="0" * 64, parts=[part])
    page = "\n".join(lines(ca))
    assert f"P/E of 30.0x is above its own history. {NOT_CHECKED} [facts:" in page
    assert "above the median of 20.0x. [facts:" in page and "- dropped: comparison is false" in page


def test_the_fact_sign_counts_when_the_text_has_none():
    loss = {"id": "F8", "kind": "figure", "label": "Free cash flow", "value": "Rs -500 crore", "basis": ""}
    assert verdict("A cash outflow of Rs 500 crore is below payouts of Rs 80 crore.", [loss, PAY]) is True


def test_the_comparison_drop_reason_has_no_call_word():
    from smt.report import BANNED
    from smt.review_llm import CALL

    assert not CALL.search("comparison is false") and not BANNED.search("comparison is false")
