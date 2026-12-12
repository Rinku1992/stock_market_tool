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
from smt.review_llm import (REVIEWERS, TITLE, check_point, compact_line, page_facts, payload, payload_json,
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


# ---------------------------------------------------------------- the code checks, one drop rule at a time

def test_each_drop_rule_and_a_clean_point(page):
    facts = {f["id"]: f for f in page_facts(page)}
    labels = {f["label"].lower() for f in facts.values() if f["kind"] == "figure"}
    pe = fact(page, "P/E")
    num = re.search(r"[\d.]+", pe["value"]).group(0)
    clean = {"text": f"The P/E of {pe['value']} leaves little room if profit stalls; a lower P/E would weaken this.",
             "fact_ids": [pe["id"]]}
    assert check_point(clean, BEAR, facts, labels, BANNED) is None
    assert check_point({**clean, "fact_ids": ["F999"]}, BEAR, facts, labels, BANNED) == "unknown fact id F999"
    assert check_point({**clean, "text": f"P/E {num} and growth of 17% a year"}, BEAR, facts, labels, BANNED) == \
        "number 17 is not printed in a cited fact"
    assert check_point({**clean, "text": "Investors should sell before profit stalls."}, BEAR, facts, labels,
                       BANNED) == "banned or call word 'sell'"
    assert check_point({**clean, "text": "Better to avoid this stock."}, BEAR, facts, labels, BANNED) == \
        "banned or call word 'avoid'"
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
        "watch item 'Moon phase' is not a fact label on this page"
    assert check_point({**clean, "watch": "P/E"}, PRE, facts, labels, BANNED) is None


# ---------------------------------------------------------------- the run

def test_run_keeps_clean_points_drops_the_rest_and_counts_them(page, capsys):
    pe, mv = fact(page, "P/E"), fact(page, "Market value")
    good = {"text": f"The P/E of {pe['value']} assumes profit keeps up; a lower P/E would weaken this.",
            "fact_ids": [pe["id"]]}
    bad = {"text": "Growth must reach 25% a year.", "fact_ids": [pe["id"]]}
    pair = {"text": f"Market value {mv['value']} against P/E {pe['value']}.", "fact_ids": [pe["id"], mv["id"]]}
    path = {**good, "watch": "P/E"}
    llm = FakeLLM(FeatureStore(), responses={"review_bear": ans(good, bad, good), "review_contradiction": ans(pair),
                                             "review_premortem": ans(path, path, path, path, path, path)})
    ca = run_case_against(page, llm)
    parts = {p.key: p for p in ca.parts}
    assert (parts["bear"].written, len(parts["bear"].kept), len(parts["bear"].dropped)) == (3, 2, 1)
    assert parts["bear"].dropped[0][1] == "number 25 is not printed in a cited fact"
    assert len(parts["contradiction"].kept) == 1
    assert len(parts["premortem"].kept) == 5 and parts["premortem"].dropped == [(good["text"], "over the limit of 5 points")]
    out = capsys.readouterr().out
    assert "Bear advocate: 3 written, 2 kept, 1 dropped" in out and "dropped (number 25 is not printed" in out
    md = to_markdown(page.__class__(**{**page.__dict__, "case_against": ca}))
    assert re.search(r"## \d+\. " + re.escape(TITLE), md)
    assert "Bear advocate: 3 written, 2 kept, 1 dropped." in md and "- dropped: number 25 is not printed" in md
    assert "Growth must reach" not in md  # a dropped point's text is not printed on the page
    assert "[facts: P/E]" in md and "Watch: P/E." in md


def test_none_found_is_valid_for_the_contradiction_finder(page):
    llm = FakeLLM(FeatureStore(), responses={"review_contradiction": ans()}, default=ans())
    ca = run_case_against(page, llm)
    contra = next(p for p in ca.parts if p.key == "contradiction")
    assert contra.written == 0 and contra.status == "run"
    assert "Contradiction finder: 0 written, 0 kept, 0 dropped. None found." in "\n".join(
        __import__("smt.review_llm", fromlist=["lines"]).lines(ca))


def test_cache_same_input_makes_no_second_call(page):
    store = FeatureStore()
    llm = FakeLLM(store, default=ans())
    run_case_against(page, llm)
    assert llm.sent == 3
    llm2 = FakeLLM(store, default=ans())
    a, b = run_case_against(page, llm2), run_case_against(page, llm2)
    assert llm2.sent == 0 and llm2.cache_hits == 6 and a.digest == b.digest


def test_budget_guard_stops_a_run_over_the_limit(page):
    llm = FakeLLM(FeatureStore(), default=ans(), max_run_tokens=500)
    ca = run_case_against(page, llm)
    assert llm.sent == 0 and ca.status == "not run"
    assert all(p.why.startswith("budget guard: LLM budget:") for p in ca.parts)


def test_a_reply_cut_off_at_the_limit_is_a_failed_call(page, capsys):
    llm = FakeLLM(FeatureStore(), default='{"points": [{"text": "The P/E', output_tokens=5000)
    ca = run_case_against(page, llm)
    assert all(p.status == "not run" and not p.kept and "cut off at the" in p.why for p in ca.parts)
    assert next(p for p in ca.parts if p.key == "bear").why.startswith("the reply was cut off at the 1,200-token limit")
    assert '{"points": [{"text": "The P/E' in capsys.readouterr().out  # printed as it came
    assert llm.sent == 3  # not retried


def test_not_run_after_a_critical_check_failure(page):
    llm = FakeLLM(FeatureStore(), default=ans())
    rv = type("R", (), {"veto": ["re-check market value: fail"]})()
    ca = case_against(page, rv, llm)
    assert ca.status == "not run" and llm.sent == 0
    assert ca.why == "a critical code check failed (re-check market value: fail), so the reviewers were not run"


def test_page_block_in_all_three_states(page):
    llm = FakeLLM(FeatureStore(), default=ans())
    states = {"not asked": None, "veto": run_case_against(page, llm, ["re-check: fail"]),
              "run": run_case_against(page, FakeLLM(FeatureStore(), default=ans()))}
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
