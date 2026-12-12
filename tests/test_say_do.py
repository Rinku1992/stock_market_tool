"""Management say-do, part 1: transcript pre-filter, LLM promises checked by code, matching to filed figures.

Synthetic transcript of Acme's call on 2026-01-12 (mocked LLM). Filed figures (crore, consolidated):
    FY26 (year to 2026-03-31, filed 2026-04-20): revenue 4,000; profit before exceptional items 1,000; finance costs 20;
        other income 20 -> EBIT 1,000 -> EBIT margin 25.0%; capex 450 (PPE) + 0 (intangibles, filed zero) -> capex Rs 450 crore
    Q4 FY26 (quarter to 2026-03-31): revenue 1,080; Q4 FY25 (quarter to 2025-03-31): revenue 1,000 -> growth 8.0%
    Q2 FY27 (quarter to 2026-09-30, filed 2026-10-20): revenue 1,210; Q2 FY26 (filed 2025-10-20): revenue 1,100 -> +10.0%
Promises: EBIT margin 24% to 26% FY26 -> 25.0%: met. Revenue growth at least 10% Q4 FY26 -> 8.0%: missed. Capex up to
Rs 500 crore FY26 -> 450: met. Jewellery margin FY27 -> not due yet. Stores next year -> not checked (not loaded).
EBIT margin standalone -> not checked. Score 2 / 3.
"""

import json
import subprocess
from datetime import date, datetime, timezone
from pathlib import Path

import pytest

from smt.analysts.base import AnalystContext
from smt.analysts.say_do import assess, claim_text, judge, load_promises, resolve_period, say_do
from smt.analysts.valuation import Fin
from smt.data.adapter import ingest
from smt.data.lake import Lake
from smt.llm import FakeLLM, estimate_tokens
from smt.report import BANNED, check_words, say_do_table
from smt.say_do_cli import extract
from smt.sources import transcripts as tr
from smt.store import FeatureStore

ISIN = "INE000T01011"
CR = 1e7
CALL = date(2026, 1, 12)
AS_OF = date(2026, 12, 12)

TRANSCRIPT = """Acme Limited Q3 FY26 Earnings Conference Call
January 12, 2026
Moderator: Good evening and welcome to the call. We expect the call to last an hour.
Ravi Kumar: Thank you. We had a good quarter with steady demand. For FY26 we expect EBIT margin in the range of 24% to
26% on a consolidated basis. Revenue growth in Q4 FY26 should be at least 10%. Our capex will be up to Rs 500 crore in
FY26. We plan to open 100 stores next year. Jewellery margin for FY27 will be 11% to 12%. The weather was fine.
Priya Shah: Thanks. Will the margin hold next year? And what about growth?
Ravi Kumar: On a standalone basis we will keep EBIT margin at about 25% in FY26. Thank you all.
"""

P = {
    "band": {"quote": "For FY26 we expect EBIT margin in the range of 24% to 26% on a consolidated basis.",
             "speaker": "Ravi Kumar", "metric": "ebit_margin", "metric_as_said": "EBIT margin", "kind": "band", "low": 24,
             "high": 26, "unit": "%", "period": "FY26", "basis": "consolidated"},
    "growth": {"quote": "Revenue growth in Q4 FY26 should be at least 10%.", "speaker": "Ravi Kumar",
               "metric": "revenue_growth", "metric_as_said": "Revenue growth", "kind": "at_least", "low": 10,
               "high": None, "unit": "%", "period": "Q4 FY26", "basis": ""},
    "capex": {"quote": "Our capex will be up to Rs 500 crore in FY26.", "speaker": "Ravi Kumar", "metric": "capex",
              "metric_as_said": "capex", "kind": "at_most", "low": None, "high": 500, "unit": "crore", "period": "FY26",
              "basis": ""},
    "stores": {"quote": "We plan to open 100 stores next year.", "speaker": "Ravi Kumar", "metric": "store_count",
               "metric_as_said": "stores", "kind": "about", "low": 100, "high": 100, "unit": "stores",
               "period": "next year", "basis": ""},
    "jewellery": {"quote": "Jewellery margin for FY27 will be 11% to 12%.", "speaker": "Ravi Kumar",
                  "metric": "segment_margin", "metric_as_said": "Jewellery margin", "kind": "band", "low": 11,
                  "high": 12, "unit": "%", "period": "FY27", "basis": "Jewellery"},
    "standalone": {"quote": "On a standalone basis we will keep EBIT margin at about 25% in FY26.",
                   "speaker": "Ravi Kumar", "metric": "ebit_margin", "metric_as_said": "EBIT margin", "kind": "about",
                   "low": 25, "high": 25, "unit": "%", "period": "FY26", "basis": "standalone"},
    "invented": {"quote": "We will grow revenue 30% in FY27.", "speaker": "Ravi Kumar", "metric": "revenue_growth",
                 "metric_as_said": "revenue", "kind": "about", "low": 30, "high": 30, "unit": "%", "period": "FY27",
                 "basis": ""},
}


def _sents():
    return tr.sentences(TRANSCRIPT)


def check(p):
    s = _sents()
    return tr.check_promise(p, TRANSCRIPT, s, tr._speakers_asking(s), set())


# ---------------------------------------------------------------- pre-filter

def test_turns_and_prefilter_keep_cues_and_one_sentence_either_side():
    s = _sents()
    assert {x.speaker for x in s} == {"", "Moderator", "Ravi Kumar", "Priya Shah"}
    keep = tr.prefilter(s)
    kept = [s[i].text for i in keep]
    assert "The weather was fine." in kept  # one sentence after "Jewellery margin for FY27 will be ..."
    assert "We had a good quarter with steady demand." in kept  # one before "For FY26 we expect ..."
    assert "Thank you all." in kept  # after a "will" sentence
    text = tr.kept_text(s, keep)
    assert "Ravi Kumar: For FY26 we expect EBIT margin" in text
    assert len(text) < len(TRANSCRIPT) * 2


def test_cue_words():
    for t in ("We expect growth.", "Guidance is unchanged.", "Our aim is 10%.", "Outlook stays good.", "By FY28 we",
              "in the 24-26% band", "between 10 and 12", "next year looks good", "by 2028 we"):
        assert tr.CUES.search(t), t
    assert not tr.CUES.search("Revenue was Rs 100 crore last quarter.")


# ---------------------------------------------------------------- code checks on the LLM's promises

def test_good_promise_passes():
    c = check(P["band"])
    assert c.ok and c.speaker == "Ravi Kumar"


def test_quote_not_in_the_text_is_dropped():
    c = check(P["invented"])
    assert not c.ok and c.reason == "quote not in the transcript word for word"


def test_whitespace_aside_the_quote_must_match():
    p = dict(P["growth"], quote="Revenue  growth in Q4 FY26\nshould be at least 10%.")
    assert check(p).ok
    assert not check(dict(P["growth"], quote="Revenue growth in Q4 FY26 should be atleast 11%.")).ok


def test_number_not_in_quote_is_dropped():
    c = check(dict(P["band"], high=27))
    assert not c.ok and "27" in c.reason
    c = check(dict(P["growth"], period="Q4 FY2026"))
    assert not c.ok and "2026" in c.reason


def test_speaker_checks():
    assert "speaker does not match" in check(dict(P["band"], speaker="Priya Shah")).reason
    mod = {"quote": "We expect the call to last an hour.", "speaker": "Moderator", "metric": "other", "kind": "about",
           "low": None, "high": None, "unit": "", "period": "", "basis": "", "metric_as_said": ""}
    assert "moderator" in check(mod).reason
    q = {"quote": "Will the margin hold next year?", "speaker": "Priya Shah", "metric": "ebit_margin", "kind": "about",
         "low": None, "high": None, "unit": "%", "period": "next year", "basis": "", "metric_as_said": "margin"}
    assert "Priya Shah" in tr._speakers_asking(_sents())
    assert check(q).reason == "speaker's turns are mostly questions (a participant, not management)"


def test_kind_rules():
    assert "low below high" in check(dict(P["band"], low=26, high=24)).reason
    no_cue = dict(P["capex"], kind="at_least", low=500, high=None)
    assert "at_least needs" in check(no_cue).reason
    assert "metric" in check(dict(P["band"], metric="ebitda")).reason
    assert "kind" in check(dict(P["band"], kind="range")).reason


def test_same_quote_twice_is_dropped():
    s = _sents()
    seen = set()
    assert tr.check_promise(P["band"], TRANSCRIPT, s, set(), seen).ok
    assert tr.check_promise(P["band"], TRANSCRIPT, s, set(), seen).reason == "same quote listed twice"


# ---------------------------------------------------------------- periods and judging

@pytest.mark.parametrize("text,end,pt", [
    ("FY26", date(2026, 3, 31), "A"), ("FY 2027", date(2027, 3, 31), "A"), ("FY2026-27", date(2027, 3, 31), "A"),
    ("Q4 FY26", date(2026, 3, 31), "Q"), ("Q1 FY27", date(2026, 6, 30), "Q"), ("Q3 of FY27", date(2026, 12, 31), "Q"),
    ("H1 FY27", date(2026, 9, 30), "H"), ("this year", date(2026, 3, 31), "A"), ("next year", date(2027, 3, 31), "A"),
    ("this quarter", date(2026, 3, 31), "Q"), ("next quarter", date(2026, 6, 30), "Q"),
    ("medium term", None, ""), ("H2 FY26", None, ""), ("", None, "")])
def test_resolve_period(text, end, pt):
    e, t, _ = resolve_period(text, CALL)
    assert (e, t) == (end, pt)


def test_next_quarter_after_december():
    assert resolve_period("next quarter", date(2026, 11, 5))[0] == date(2027, 3, 31)


def test_judge():
    assert judge("band", 24, 26, 24.0) and judge("band", 24, 26, 26.0) and not judge("band", 24, 26, 26.1)
    assert judge("at_least", 10, None, 10.0) and not judge("at_least", 10, None, 9.9)
    assert judge("at_most", None, 500, 450) and not judge("at_most", None, 500, 501)
    assert judge("about", 25, 25, 25.4) and not judge("about", 25, 25, 25.5)
    assert judge("about", 24.5, 24.5, 24.5) and not judge("about", 24.5, 24.5, 24.6)


# ---------------------------------------------------------------- the lake: filed figures and promises

def _ts(d):
    return datetime(d.year, d.month, d.day, 10, 0, tzinfo=timezone.utc)


class FinRows:
    name, dataset, raw_ext = "test_fin", "financials", "json"

    def __init__(self, rows):
        self.rows = rows

    def fetch(self):
        return json.dumps(self.rows, default=str).encode()

    def parse(self, payload):
        out = []
        for r in json.loads(payload):
            out.append({"instrument_id": ISIN, "period_end": date.fromisoformat(r[0]), "period_type": r[1],
                        "statement": r[2], "consolidated": True, "line_item": r[3], "value": r[4] * CR,
                        "published_at": _ts(date.fromisoformat(r[5]))})
        return out


FY26 = "2026-04-20"
FILED = [
    ("2026-03-31", "A", "pl", "revenue", 4000, FY26), ("2026-03-31", "A", "pl", "pbt_before_exceptional", 1000, FY26),
    ("2026-03-31", "A", "pl", "finance_costs", 20, FY26), ("2026-03-31", "A", "pl", "other_income", 20, FY26),
    ("2026-03-31", "A", "cf", "capex", 450, FY26), ("2026-03-31", "A", "cf", "capex_intangibles", 0, FY26),
    ("2026-03-31", "Q", "pl", "revenue", 1080, FY26), ("2025-03-31", "Q", "pl", "revenue", 1000, "2025-04-20"),
    ("2025-09-30", "Q", "pl", "revenue", 1100, "2025-10-20"), ("2026-09-30", "Q", "pl", "revenue", 1210, "2026-10-20"),
]


def lake_with(tmp_path, promises, filed=FILED, call=CALL):
    lake = Lake(tmp_path / "lake")
    ingest(FinRows(filed), lake)
    llm_answer = json.dumps({"promises": promises})
    ex = tr.Extraction(ISIN, "ACME", call, "d" * 64, "fake", llm_answer, "end_turn", TRANSCRIPT)
    ingest(tr.PromiseRecord(ex), lake)
    return lake


def run(lake, as_of=AS_OF, store=None):
    store = store or FeatureStore()
    ctx = AnalystContext(symbol="ACME", as_of=as_of, store=store, lake=lake, instrument_id=ISIN)
    return say_do(ctx), store


ALL = ["band", "growth", "capex", "stores", "jewellery", "standalone", "invented"]


def test_statuses_counts_and_score(tmp_path):
    lake = lake_with(tmp_path, [P[k] for k in ALL])
    stored = load_promises(lake, ISIN, AS_OF, verified_only=False)
    assert len(stored) == 7 and sum(r["verified"] for r in stored) == 6
    assert [r["check_note"] for r in stored if not r["verified"]] == ["quote not in the transcript word for word"]
    rep, store = run(lake)
    f = rep.finding
    assert "claim: EBIT margin, 24% to 26%" in f and "25.0% = (profit before exceptional items and tax + finance costs - " \
                                                     "other income) / revenue from operations = 1,000 / 4,000 crore" in f
    assert "8.0% = revenue from operations 1,080 / 1,000 crore" in f and "status: missed" in f
    assert "Rs 450 crore = purchase of property, plant and equipment" in f
    assert "the period ends 2027-03-31; status: not due yet" in f
    assert "store count not loaded; status: not checked" in f
    assert "standalone figures not loaded" in f
    assert "Say-do counts: met 2, missed 1, not due yet 1, not checked 2 (6 promises from 1 call)." in f
    assert "Say-do score: met / (met + missed) = 2 / 3 = 66.7%." in f
    assert store.get_feature_asof(ISIN, "md_promises_met_share", AS_OF)["value"] == pytest.approx(2 / 3)
    assert rep.views and all(v.direction.value == "neutral" for v in rep.views)
    check_words(f)  # no banned word outside the company's quoted words


def test_too_few_gives_no_score(tmp_path):
    lake = lake_with(tmp_path, [P[k] for k in ("band", "growth", "stores")])
    rep, store = run(lake)
    assert "Say-do score: too few checkable promises (met + missed = 2, needs 3)." in rep.finding
    assert store.get_feature_asof(ISIN, "md_promises_met_share", AS_OF) is None


def test_no_promises(tmp_path):
    lake = Lake(tmp_path / "lake")
    ingest(FinRows(FILED), lake)
    rep, _ = run(lake)
    assert "No verified promises" in rep.finding and rep.could_not_check


def test_as_of_rule_result_filed_after_today_is_not_used(tmp_path):
    p = dict(P["growth"])
    lake = lake_with(tmp_path, [p])
    filed_late = [r for r in FILED if r[0] != "2026-03-31"] + [("2026-03-31", "Q", "pl", "revenue", 1080, "2026-05-30")]
    lake2 = lake_with(tmp_path / "b", [p], filed=filed_late)
    # filed 2026-04-20: known on 2026-04-21
    assert "status: missed" in run(lake, as_of=date(2026, 4, 21))[0].finding
    # the same quarter filed 2026-05-30: on 2026-04-21 it is not known yet, and the filing window is open
    f = run(lake2, as_of=date(2026, 4, 21))[0].finding
    assert "not filed as of 2026-04-21 (filing window open to 2026-05-30)" in f and "status: not due yet" in f
    # before the period ends
    assert "the period ends 2026-03-31; status: not due yet" in run(lake, as_of=date(2026, 3, 1))[0].finding


def test_promise_not_known_before_the_call(tmp_path):
    lake = lake_with(tmp_path, [P["band"]])
    assert load_promises(lake, ISIN, date(2026, 1, 11)) == []
    assert len(load_promises(lake, ISIN, CALL)) == 1


def test_window_closed_and_not_loaded_is_not_checked(tmp_path):
    filed = [r for r in FILED if not (r[0] == "2026-03-31" and r[1] == "Q")]
    lake = lake_with(tmp_path, [P["growth"]], filed=filed)
    f = run(lake)[0].finding
    assert "revenue from operations for the quarter to 2026-03-31 not loaded; status: not checked" in f


def test_lender_margins_do_not_apply():
    fin = Fin([], "consolidated")
    p = dict(P["band"], figure_low=24, figure_high=26, call_date=CALL, period_text="FY26")
    assert assess(p, fin, [], True, AS_OF)[:2] == ("not checked", "operating margins do not apply to a lender")
    p = dict(p, metric="credit_cost")
    assert assess(p, fin, [], True, AS_OF)[1] == "credit cost not loaded"


def test_constant_currency_not_checked():
    p = dict(P["growth"], figure_low=10, figure_high=None, call_date=CALL, period_text="Q4 FY26",
             basis="constant currency")
    assert assess(p, Fin([], "consolidated"), [], False, AS_OF)[1] == "constant currency figures not loaded"


def test_segment_margin_matches_one_segment():
    from smt.analysts.say_do import compute

    segs = [{"period_end": date(2026, 3, 31), "period_type": "A", "segment_name": "Jewellery (refer note 4)",
             "item": i, "value": v * CR, "published_at": 0} for i, v in (("revenue", 1000), ("result", 115))]
    r = compute("segment_margin", date(2026, 3, 31), "A", Fin([], "consolidated"), segs, "Jewellery", AS_OF)
    assert r.value == pytest.approx(0.115) and "Jewellery" in r.text
    r = compute("segment_margin", date(2026, 3, 31), "A", Fin([], "consolidated"), segs, "Watches", AS_OF)
    assert r.status == "not checked"


def test_claim_text():
    p = dict(P["band"], figure_low=24.0, figure_high=26.0, period_text="FY26")
    assert claim_text(p) == "EBIT margin, 24% to 26%, period as said 'FY26', basis as said 'consolidated'"


# ---------------------------------------------------------------- the LLM call (mocked)

def _job():
    s = tr.sentences(TRANSCRIPT)
    excerpt = tr.kept_text(s, tr.prefilter(s))
    return {"instrument_id": ISIN, "symbol": "ACME", "event_date": CALL, "doc_id": "e" * 64, "text": TRANSCRIPT,
            "excerpt": excerpt, "prompt": tr.prompt_for("ACME", CALL, excerpt)}


def test_extract_one_call_per_transcript_with_thinking_off(tmp_path):
    lake = Lake(tmp_path / "lake")
    store = FeatureStore(str(tmp_path / "f.duckdb"))
    fake = FakeLLM(store, responses={tr.TASK: json.dumps({"promises": [P["band"], P["invented"]]})})
    fake.model = "claude-sonnet-5-5"
    extract(lake, [_job()], fake)
    assert fake.sent == 1 and fake.last_thinking == {"type": "between_tools"}
    rows = load_promises(lake, ISIN, AS_OF, verified_only=False)
    assert [r["verified"] for r in rows] == [True, False]


def test_cut_off_reply_stores_nothing_and_is_not_cached(tmp_path):
    lake = Lake(tmp_path / "lake")
    store = FeatureStore(str(tmp_path / "f.duckdb"))
    fake = FakeLLM(store, responses={tr.TASK: json.dumps({"promises": [P["band"]]})}, output_tokens=tr.MAX_TOKENS)
    extract(lake, [_job()], fake)
    assert not lake.has("promises") or load_promises(lake, ISIN, AS_OF, verified_only=False) == []
    extract(lake, [_job()], fake)
    assert fake.sent == 2 and fake.cache_hits == 0


def test_estimate_uses_2_5_characters_a_token():
    j = _job()
    est_in, est_out = estimate_tokens(j["prompt"], tr.SYSTEM, tr.MAX_TOKENS)
    assert est_in == -(-len(tr.SYSTEM + j["prompt"]) * 2 // 5) + 10 and est_out == 4_000


def test_plan_drops_oldest_first(tmp_path, monkeypatch, capsys):
    from smt import say_do_cli as cli

    docs = [{"doc_id": c, "instrument_id": ISIN, "event_date": d, "url": None, "file_path": "x", "fetched_on": AS_OF,
             "fetched_by": "owner"} for c, d in (("a", date(2026, 1, 12)), ("b", date(2026, 4, 9)), ("c", date(2026, 7, 9)))]
    monkeypatch.setattr(cli, "stored_transcripts", lambda lake: docs)
    monkeypatch.setattr(cli, "doc_bytes", lambda lake, d: b"")
    monkeypatch.setattr(cli, "pdf_text", lambda b: TRANSCRIPT)
    one = estimate_tokens(tr.prompt_for("ACME", CALL, _job()["excerpt"]), tr.SYSTEM, tr.MAX_TOKENS)
    jobs = cli.plan(Lake(tmp_path / "lake"), {"ACME": ISIN}, [], limit=sum(one) * 2 + 5)
    out = capsys.readouterr().out
    assert [j["event_date"] for j in jobs] == [date(2026, 4, 9), date(2026, 7, 9)]
    assert "Dropped (oldest first, over the limit): ACME call 2026-01-12" in out
    assert "kept" in out and "characters" in out


# ---------------------------------------------------------------- the page

def test_page_table_reads_each_promise(tmp_path):
    lake = lake_with(tmp_path, [P[k] for k in ALL])
    f = run(lake)[0].finding
    (head, rows), = say_do_table(f)
    assert head[0] == "Call" and len(rows) == 6
    assert rows[0][:2] == ["2026-01-12", "Ravi Kumar"] and rows[0][-1] == "met"
    assert [r[-1] for r in rows].count("not checked") == 2


def test_quote_with_a_banned_word_stays_inside_quotes(tmp_path):
    q = "Our target is an EBIT margin of 24% to 26% for FY26."
    text = TRANSCRIPT.replace("The weather was fine.", q)
    p = dict(P["band"], quote=q, basis="")
    s = tr.sentences(text)
    assert tr.check_promise(p, text, s).ok
    lake = Lake(tmp_path / "lake")
    ingest(FinRows(FILED), lake)
    ingest(tr.PromiseRecord(tr.Extraction(ISIN, "ACME", CALL, "f" * 64, "fake", json.dumps({"promises": [p]}),
                                          "end_turn", text)), lake)
    f = run(lake)[0].finding
    assert "“Our target is" in f and BANNED.search(f)
    check_words(f)  # passes: the word is inside the company's quoted words


def test_shortened_to_25_words():
    from smt.analysts.say_do import short_quote

    q = " ".join(f"w{i}" for i in range(40))
    assert short_quote(q) == " ".join(f"w{i}" for i in range(25)) + " ..."


# ---------------------------------------------------------------- repo guard (step 0)

def test_no_data_reports_or_pdfs_in_git():
    """No path with a reports/ or data/ folder at any depth, and no PDF, is tracked by git. The code package
    src/smt/data/ (Python files) is the one allowed data/ folder."""
    root = Path(__file__).resolve().parents[1]
    try:
        out = subprocess.run(["git", "ls-files"], cwd=root, capture_output=True, text=True, check=True).stdout
    except (OSError, subprocess.CalledProcessError):
        pytest.skip("not a git checkout")
    if not out.strip():
        pytest.skip("not a git checkout")
    bad = []
    for path in out.splitlines():
        parts = path.split("/")
        if path.lower().endswith(".pdf"):
            bad.append(path)
        elif "reports" in parts[:-1]:
            bad.append(path)
        elif "data" in parts[:-1] and not (path.startswith("src/smt/data/") and path.endswith(".py")):
            bad.append(path)
    assert bad == [], f"tracked files that must stay out of git: {bad}"


# ---------------------------------------------------------------- red team fixes (12 Dec 2026)

def test_split_digits_do_not_pass_the_quote_check():
    text = "Ravi Kumar: We expect revenue growth of 15% in FY27. Thank you."
    p = {"quote": "We expect revenue growth of 1 5% in FY27.", "speaker": "Ravi Kumar", "metric": "revenue_growth",
         "metric_as_said": "revenue growth", "kind": "band", "low": 1, "high": 5, "unit": "%", "period": "FY27",
         "basis": ""}
    s = tr.sentences(text)
    assert tr.check_promise(p, text, s).reason == "quote not in the transcript word for word"


def test_missing_intangibles_is_not_zero(tmp_path):
    filed = [r for r in FILED if r[3] != "capex_intangibles"]
    f = run(lake_with(tmp_path, [P["capex"]], filed=filed))[0].finding
    assert "capex on intangible assets for the year to 2026-03-31 not filed; status: not checked" in f


def test_cue_words_need_a_number_after_the_short_ones():
    assert not tr._AT_MOST.search("Our capex will be Rs 500 crore in FY26.")
    assert not tr._AT_LEAST.search("Growth over the year was 10%.")
    assert tr._AT_LEAST.search("growth above 10%") and tr._AT_LEAST.search("+12% growth")
    assert tr._AT_MOST.search("capex capped at Rs 500 crore") and tr._AT_MOST.search("under 5% attrition")


def test_a_fall_is_not_read_as_growth():
    text = "Ravi Kumar: Revenue will decline about 5% in FY27. Thank you."
    p = {"quote": "Revenue will decline about 5% in FY27.", "speaker": "Ravi Kumar", "metric": "revenue_growth",
         "metric_as_said": "revenue", "kind": "about", "low": 5, "high": 5, "unit": "%", "period": "FY27", "basis": ""}
    assert "fall" in tr.check_promise(p, text, tr.sentences(text)).reason


def test_banned_word_in_a_printed_field_is_dropped():
    c = check(dict(P["band"], basis="target basis"))
    assert c.reason == "period, basis or unit holds a word the page does not print"


def test_period_ended_before_the_call_is_not_a_promise():
    p = dict(P["band"], figure_low=24, figure_high=26, call_date=date(2026, 5, 1), period_text="FY26")
    st, text, _ = assess(p, Fin([], "consolidated"), [], False, AS_OF)
    assert st == "not checked" and "ended before the call" in text


@pytest.mark.parametrize("text,end,pt", [
    ("FY27 Q3", date(2026, 12, 31), "Q"), ("3QFY27", date(2026, 12, 31), "Q"), ("3Q FY27", date(2026, 12, 31), "Q"),
    ("FY27-30", None, ""), ("FY27-FY30", None, ""), ("FY27 to FY28", None, ""), ("FY26-27", date(2027, 3, 31), "A")])
def test_more_period_forms(text, end, pt):
    assert resolve_period(text, CALL)[:2] == (end, pt)


def test_about_rounds_half_up():
    assert judge("about", 25, 25, 24.5) and not judge("about", 25, 25, 25.5)
    assert judge("about", 24, 24, 23.5) and not judge("about", 24, 24, 24.5)


def test_one_question_and_one_thanks_is_a_participant():
    text = "Moderator: Next question.\nAsha Rao: Will margins rise?\nRavi Kumar: Yes.\nAsha Rao: Thank you."
    assert "Asha Rao" in tr._speakers_asking(tr.sentences(text))
