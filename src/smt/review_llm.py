"""The review's three LLM reviewers: bear advocate, contradiction finder, pre-mortem (DECISIONS.md, 11 Dec 2026).

The LLM writes text only: no maths, no scores, no verdicts. It sees only the stock page's own facts, each with an id
(key-number rows, Check lines, "not computed" / "not applicable" / "not loaded" lines and "not done yet" lists); no raw
filings and no web text. Every call goes through smt.llm (budget guard, dry run). The prompt is a fixed serialisation
of the facts and carries their sha256, so the same page is answered from the cache and never costs twice.

Output is JSON: {"points": [{"text", "fact_ids", "watch" (pre-mortem only)}]}. Code checks every point and drops it
when any check fails:
  1. it cites at least one fact id (a contradiction: two different ones), and every id exists on this page;
  2. every number in the text equals a number printed in a cited fact (same rounding as the page); no other numbers;
  3. no banned word (the page's list) and no call word;
  4. it does not state as fact something a cited line marks "not computed", "not available", "not applicable",
     "not loaded", "not found" or "not verified" (the point must say so in those words);
  and the text has at most 60 words; a pre-mortem point's "watch" is a fact label already on the page; points beyond
  a reviewer's limit are dropped. Views stay neutral: no feature, no weight.
"""

import hashlib
import json
import re
from dataclasses import dataclass, field

from smt.llm import LLMBudgetExceeded

MAX_WORDS = 60
CALL = re.compile(r"\b(consider|avoid|no[ _]call|buy|sell|hold|accumulate|overweight|underweight|outperform|"
                  r"underperform|upgrade|downgrade)\b", re.I)
MARK = re.compile(r"not computed|not available|not applicable|not loaded|not found|not verified|not done yet", re.I)
NUM = re.compile(r"\d{4}-\d{2}-\d{2}|\d[\d,]*(?:\.\d+)?")
# a number with its sign and unit, as printed ("Rs -10,082 crore", "-12.3%", "+3.9 points", "16.9x", "85 days")
NUMU = re.compile(r"(?P<s1>[-−+])?\s?(?:Rs\.?\s?)?(?P<s2>[-−+])?(?P<n>\d{4}-\d{2}-\d{2}|\d[\d,]*(?:\.\d+)?)"
                  r"\s?(?P<u>%|x\b|points?\b|crore\b|lakh\b|days?\b)?", re.I)
# numbers written as words are numbers too (owner's rule: no number that is not printed in a cited fact)
NUMWORD = re.compile(r"\b(half|halve[sd]?|halving|twice|double[sd]?|doubling|triple[sd]?|tripling|thrice|"
                     r"(?:one|two)[- ]thirds?|a third|two|three|four|five|six|seven|eight|nine|ten|dozen)\b", re.I)
CLAUSE = re.compile(r"\.(?=\s|$)|;|\b(?:but|yet|while|whereas|however|although)\b", re.I)  # not "90.1"
STOP = {"with", "from", "that", "this", "share", "items", "over", "year", "months", "before", "after", "into"}
NOTE_KEEP = re.compile(r"not computed|not applicable|not loaded|not verified|not found|cannot|Not done yet", re.I)
TITLE = "The case against (AI-written argument, not a finding)"
TASK = "review_case_against"  # one call per stock (owner's decision, 12 Dec 2026)
# Output allowance for the one call: at most 6 + 5 + 5 = 16 points of up to 60 words (about 80 tokens of text plus
# about 40 of ids and JSON each) is about 1,900 tokens; 4,000 leaves about twice that as room. Thinking is turned off
# (claude-sonnet-5-5: {"type": "between_tools"}), because thinking tokens count against max_tokens and on 12 Dec 2026
# they used whole allowances before any text.
MAX_TOKENS = 4_000
THINKING_OFF = {"claude-sonnet-5-5": {"type": "between_tools"}}

SYSTEM = ("You review a stock research page for a long-term investor. You only use the facts given, each with an id. "
          "You never calculate, never add numbers, never give a score, a rating, a price or any call to act. Every "
          "number you write must be copied exactly as printed in a fact you cite; write no other number, not even in "
          "words for counts or years. If a cited fact says 'not computed', 'not available', 'not applicable', 'not "
          "loaded', 'not found' or 'not verified', say so in those words and do not state it as known. Each point has "
          "at most 60 words. Answer with JSON only.")


@dataclass(frozen=True)
class Reviewer:
    key: str
    json_key: str
    title: str
    task: str
    min_points: int
    max_points: int
    max_tokens: int
    ask: str
    pair: bool = False
    watch: bool = False


REVIEWERS = (
    Reviewer("bear", "bear_advocate", "Bear advocate", "review_bear", 3, 6, 1200,
             "Write the strongest case against owning this stock: 3 to 6 points, strongest first, built only from "
             "these facts. End each point with what on this page would weaken it."),
    Reviewer("contradiction", "contradictions", "Contradiction finder", "review_contradiction", 0, 5, 1200,
             "Find pairs of facts on this page that pull in opposite directions (for example profit up while "
             "operating cash is negative): 0 to 5 pairs. Each point cites both facts of its pair in fact_ids. An "
             "empty list is a valid answer when none is found.", pair=True),
    Reviewer("premortem", "pre_mortem", "Pre-mortem", "review_premortem", 3, 5, 1200,
             "Imagine that, years from now, this holding has lost half its value. Give the most likely reasons: 3 to 5 "
             "paths built only from these facts. For each, put in \"watch\" the label of one fact already on this "
             "page to follow. Do not write the scenario's own numbers.", watch=True),
)


# ---------------------------------------------------------------- the page's facts

def page_facts(page) -> list[dict]:
    """The facts the reviewers may use, each with an id, read from the built page (no analyst internals)."""
    out = []
    for i, r in enumerate(page.rows, 1):
        out.append({"id": f"F{i}", "kind": "figure", "block": r.group, "label": r.label, "value": r.value,
                    "basis": r.basis or ""})
    for i, line in enumerate(page.checks.get("analysts", []), 1):
        analyst, _, text = line.partition(": ")
        out.append({"id": f"C{i}", "kind": "check", "analyst": analyst, "label": f"{analyst} Check",
                    "value": text})
    n = 0
    for group, notes in page.notes.items():
        for x in notes:
            if NOTE_KEEP.search(x):
                n += 1
                out.append({"id": f"N{n}", "kind": "not computed or not done", "block": group,
                            "label": f"{group} note", "value": x})
    return out


DATE = re.compile(r"\d{4}-\d{2}-\d{2}")
STATUS = re.compile(r"not computed|not verified|not applicable|not loaded|not found|not available", re.I)


def status_of(f: dict) -> str:
    """The fact's status when it is not a plain verified figure: Check, not computed, not verified, not applicable,
    not loaded, not found, not done yet (a "not available" figure row is "not computed"). Empty for a plain figure."""
    if f["kind"] == "check":
        return "Check"
    m = STATUS.search(f.get("value", ""))
    if m:
        st = m.group(0).lower()
        return "not computed" if st == "not available" else st
    if f["kind"] != "figure" and "not done yet" in f.get("value", "").lower():
        return "not done yet"
    return ""


def compact_line(f: dict) -> str:
    """One plain line per fact (owner's choice, 11 Dec 2026): id, block, label, value (with its unit, as printed),
    date, basis, status; an empty field is left out of that line only."""
    date_ = (DATE.search(f.get("basis", "")) or DATE.search(f.get("value", "")))
    fields = [("id", f["id"]), ("block", f.get("block") or (f"analyst {f['analyst']}" if f.get("analyst") else "")),
              ("label", f["label"]), ("value", f["value"]), ("date", date_.group(0) if date_ else ""),
              ("basis", f.get("basis", "")), ("status", status_of(f))]
    return " | ".join(f"{k}: {v}" for k, v in fields if v)


def payload(symbol: str, as_of, facts: list[dict]) -> tuple[str, str]:
    """(the facts as fixed text, one plain line each, and its sha256)."""
    body = f"stock: {symbol} | as of: {as_of}\n" + "\n".join(compact_line(f) for f in facts)
    return body, hashlib.sha256(body.encode()).hexdigest()


def payload_json(symbol: str, as_of, facts: list[dict]) -> str:
    """The earlier JSON form (kept for the test that both forms hold the same fact ids)."""
    return json.dumps({"stock": symbol, "as_of": str(as_of), "facts": facts}, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"))


def prompt_for(body: str, digest: str) -> str:
    """One prompt for the three reviewers: the facts once, three tasks, one JSON object with three keys."""
    tasks = "\n".join(f"- \"{rv.json_key}\": {rv.ask}" for rv in REVIEWERS)
    shape = ('{"bear_advocate": [{"text": "...", "fact_ids": ["F1"]}], "contradictions": [{"text": "...", '
             '"fact_ids": ["F1", "C2"]}], "pre_mortem": [{"text": "...", "fact_ids": ["F3"], "watch": "<a fact label>"}]}')
    return (f"Input sha256: {digest}\nFacts (one per line; fields id, block, label, value, date, basis, status; an "
            f"empty field is left out):\n{body}\n\nThree tasks, each a list of points under its own key:\n{tasks}\n"
            f"Answer with one JSON object only, in this shape: {shape}")


# ---------------------------------------------------------------- code checks

def _nums(s: str) -> list[str]:
    return [m.replace(",", "") for m in NUM.findall(s or "")]


def _tokens(s: str) -> list[tuple[str, str, str]]:
    """(number, sign, unit) for every number in s; sign "-" or "+" or "", unit normalised ("%", "x", "points", ...)."""
    out = []
    for m in NUMU.finditer(s or ""):
        sign = (m.group("s1") or m.group("s2") or "").replace("−", "-")
        unit = (m.group("u") or "").lower()
        unit = {"point": "points", "day": "days"}.get(unit, unit)
        out.append((m.group("n").replace(",", ""), sign, unit))
    return out


def _number_problem(text: str, cited: list[dict]) -> str | None:
    """A number in the text that no cited fact prints with the same unit (and the same sign, when one is written)."""
    printed = [t for f in cited for k in ("label", "value", "basis") for t in _tokens(f.get(k, ""))]
    for n, sign, unit in _tokens(text):
        ok = [t for t in printed if t[0] == n and (not unit or t[2] == unit)]
        if sign == "-" or sign == "+":
            ok = [t for t in ok if t[1] == sign or (sign == "+" and t[1] == "")]
        if not ok:
            return f"number {sign}{n}{(' ' + unit) if unit and unit not in ('%', 'x') else unit} is not printed in a " \
                   "cited fact with that sign and unit"
    printed_words = " ".join(f.get(k, "") for f in cited for k in ("label", "value", "basis")).lower()
    for w in NUMWORD.finditer(text):
        if not re.search(r"\b" + re.escape(w.group(0).lower()) + r"\b", printed_words):
            return "a number written as a word is not printed in a cited fact"
    return None


def _mentions(clause: str, f: dict) -> bool:
    """Does the clause name this fact? A figure by its label; a note or Check line (generic labels such as "Business
    mix note") by its own topic, the words before the first colon of its text, marks left out."""
    low = clause.lower()
    if f["id"].lower() in low:
        return True
    if f["kind"] == "figure":
        words = [w for w in re.findall(r"[a-z&/]{4,}", f["label"].lower()) if w not in STOP]
        return bool(words) and sum(w in low for w in words) * 2 >= len(words)
    words = set(re.findall(r"[a-z&/]{4,}", MARK.sub(" ", f.get("value", "").split(":", 1)[0]).lower()))
    return bool(words) and all(w in low for w in words)  # a note's topic: every word of it


def _states_marked_as_fact(text: str, cited: list[dict]) -> str | None:
    """A cited line marked not computed (or the like) must not be stated as known: every clause that names it carries
    the mark; when no clause names it, the point must still carry the mark somewhere."""
    clauses = [c for c in CLAUSE.split(text) if c and c.strip()]
    for f in cited:
        m = MARK.search(f.get("value", "")) or MARK.search(f.get("basis", ""))
        if not m:
            continue
        named = [c for c in clauses if _mentions(c, f)]
        if (named and any(not MARK.search(c) for c in named)) or (not named and not MARK.search(text)):
            return f"states as fact what {f['id']} marks {m.group(0).lower()!r}"
    return None


# Comparison words in a kept point (owner's decision, 12 Dec 2026). Starting values, logged in DECISIONS.md.
CLOSE_TOL = 0.10  # "close to": within 10% of the larger figure
HALF = 0.50  # "most of" / "more than half": smaller / larger > 50%; "less than half": < 50%
NOT_CHECKED = "(comparison not checked by code)"
_NX = r"(?![-\w])"  # not "lower-margin", "near-term"
COMPARE = [  # (kind, pattern); the half-words first, so "more than half" is not read as "more than"
    ("most", re.compile(r"\b(most of|majority|more than half)\b", re.I)),
    ("less_half", re.compile(r"\bless than half\b", re.I)),
    ("close", re.compile(r"\b(close to|near|about the same as)" + _NX, re.I)),
    ("above", re.compile(r"\b(above|higher|more than|exceeds?|exceeding|greater)" + _NX, re.I)),
    ("below", re.compile(r"\b(below|lower|less than)" + _NX, re.I)),
]


@dataclass
class Comparison:
    word: str
    kind: str
    a: tuple | None = None  # (number, unit) in the order the figures appear in the text
    b: tuple | None = None
    holds: bool | None = None  # None: not checked by code
    why: str = ""


NEGATED = re.compile(r"(\b(not|no|never|nor)\s+(\w+\s+)?|n['’]t\s+(\w+\s+)?)$", re.I)  # "not above", "isn't really near"


def _compare_words(clause: str) -> list[tuple[str, str, bool]]:
    """(kind, word, negated) per comparison word; a negated word is never judged (red team, 12 Dec 2026)."""
    found, taken = [], []
    for kind, rx in COMPARE:
        for m in rx.finditer(clause):
            if any(m.start() < e and s < m.end() for s, e in taken):
                continue
            taken.append((m.start(), m.end()))
            found.append((kind, m.group(0), bool(NEGATED.search(clause[:m.start()]))))
    return found


def _figures(clause: str, cited: list[dict]) -> list[tuple[float, str]]:
    """Numbers in the clause, in order, that a cited fact prints in its value (dates left out)."""
    printed: dict[tuple[str, str], set[str]] = {}
    for f in cited:
        for n, sg, u in _tokens(f.get("value", "")):
            printed.setdefault((n, u), set()).add(sg)
    out = []
    for n, sign, unit in _tokens(clause):
        signs = printed.get((n, unit)) or printed.get((n, ""))
        if "-" in n[1:] or not signs:
            continue
        if not sign and signs == {"-"}:
            sign = "-"  # "a loss of Rs 500 crore" citing "Rs -500 crore": the fact's sign counts
        v = float(n) * (-1 if sign == "-" else 1)
        if (v, unit) not in out:
            out.append((v, unit))
    return out


def _holds(kind: str, a: float, b: float) -> tuple[bool | None, str]:
    if kind == "above":
        return a > b, "first > second"
    if kind == "below":
        return a < b, "first < second"
    big = max(abs(a), abs(b))
    if kind == "close":
        return (abs(a - b) <= CLOSE_TOL * big if big else True), f"within {CLOSE_TOL:.0%} of the larger"
    if a <= 0 or b <= 0:
        return None, "a part of a whole needs two positive amounts"
    share = min(a, b) / max(a, b)
    if kind == "most":
        return share > HALF, f"smaller / larger > {HALF:.0%}"
    return share < HALF, f"smaller / larger < {HALF:.0%}"


def comparisons(text: str, cited: list[dict]) -> list[Comparison]:
    """Each comparison word in the point, judged on the two figures of its clause (else of the whole point) when they
    are two cited figures with the same unit. "most of" / "more than half" / "less than half" only on two crore amounts
    (a part of a whole such as payout and free cash flow); anything else is not checked by code."""
    out = []
    whole = _figures(text, cited)
    for clause in [c for c in CLAUSE.split(text) if c and c.strip()]:
        for kind, word, negated in _compare_words(clause):
            figs = _figures(clause, cited)
            figs = figs if len(figs) == 2 else whole
            c = Comparison(word, kind)
            if negated:
                c.why = "negated ('not', 'no', 'never' before the word)"
            elif len(figs) != 2:
                c.why = f"{len(figs)} cited figure(s), not a pair"
            elif figs[0][1] != figs[1][1]:
                c.a, c.b, c.why = figs[0], figs[1], "units differ"
            elif kind in ("most", "less_half") and figs[0][1] != "crore":
                c.a, c.b, c.why = figs[0], figs[1], "not two crore amounts (a part of a whole)"
            else:
                c.a, c.b = figs
                c.holds, c.why = _holds(kind, figs[0][0], figs[1][0])
            out.append(c)
    return out


def check_point(pt: dict, rv: Reviewer, facts: dict[str, dict], labels: set[str], banned) -> str | None:
    """None when the point passes every check, else the reason it is dropped."""
    text = str(pt.get("text") or "").strip()
    ids = pt.get("fact_ids") or []
    if not text:
        return "no text"
    if not isinstance(ids, list) or not ids:
        return "cites no fact id"
    unknown = [str(i) for i in ids if str(i) not in facts]
    if unknown:
        return "cites a fact id that is not on this page"  # the LLM's own text is never echoed on the page
    if rv.pair and len(set(map(str, ids))) < 2:
        return "a contradiction must cite both facts of the pair"
    if len(text.split()) > MAX_WORDS:
        return f"more than {MAX_WORDS} words"
    cited = [facts[str(i)] for i in ids]
    why = _number_problem(text, cited)
    if why:
        return why
    if banned.search(text) or CALL.search(text):
        return "banned or call word"  # the word itself is printed on the command line, never on the page
    why = _states_marked_as_fact(text, cited)
    if why:
        return why
    if any(c.holds is False for c in comparisons(text, cited)):
        return "comparison does not hold"
    if rv.watch:
        w = str(pt.get("watch") or "").strip().lower()
        if not w:
            return "no watch item"
        if w not in labels:
            return "watch item is not a fact label on this page"
    return None


def check_part(rv: Reviewer, points, by_id: dict, labels: set[str]) -> "Part":
    """One part of the answer: missing or malformed -> not run (the other parts are kept); else each point checked."""
    from smt.report import BANNED  # the page's own banned-word list

    part = Part(rv.key, rv.title)
    if not isinstance(points, list):
        part.status = "not run"
        part.why = (f"part \"{rv.json_key}\" " + ("is missing from the answer" if points is None else
                                                  "is not a list of points") + "; the other parts are kept")
        return part
    part.written = len(points)
    for n, pt in enumerate(points):
        pt = pt if isinstance(pt, dict) else {"text": str(pt)}
        why = (f"over the limit of {rv.max_points} points" if n >= rv.max_points else
               check_point(pt, rv, by_id, labels, BANNED))
        if why:
            part.dropped.append((str(pt.get("text") or "")[:300], why))
        else:
            cs = comparisons(pt["text"].strip(), [by_id[str(i)] for i in pt["fact_ids"]])
            part.kept.append({"text": pt["text"].strip(), "labels": [by_id[str(i)]["label"] for i in pt["fact_ids"]],
                              "watch": pt.get("watch"), "compare": cs,
                              "unchecked": any(c.holds is None for c in cs)})
    return part


@dataclass
class Part:
    key: str
    title: str
    status: str = "run"  # run / not run
    why: str = ""
    written: int = 0
    kept: list[dict] = field(default_factory=list)  # {"text", "labels", "watch"}
    dropped: list[tuple[str, str]] = field(default_factory=list)  # (text, reason)
    estimate: int = 0
    cut_off: str = ""  # the cut-off reply, printed by the command (never on the page)


@dataclass
class CaseAgainst:
    status: str  # run / not run
    why: str = ""
    parts: list[Part] = field(default_factory=list)
    digest: str = ""
    facts: int = 0
    checks: int = 0
    estimate: int = 0


def run_case_against(page, llm, veto: list[str] | None = None, not_asked: str = "") -> CaseAgainst:
    """The three reviewers on one built page. Not run when a critical code check failed or no LLM was given."""
    if veto:
        return CaseAgainst("not run", f"a critical code check failed ({veto[0]}), so the reviewers were not run")
    if llm is None:
        return CaseAgainst("not run", not_asked or "not asked for on this run")
    facts = page_facts(page)
    by_id = {f["id"]: f for f in facts}
    labels = {f["label"].strip().lower() for f in facts if f["kind"] == "figure"}
    body, digest = payload(page.symbol, page.as_of, facts)
    out = CaseAgainst("run", digest=digest, facts=sum(f["kind"] == "figure" for f in facts),
                      checks=sum(f["kind"] == "check" for f in facts))

    def all_not_run(why: str, cut: str = "") -> CaseAgainst:
        out.parts = [Part(rv.key, rv.title, status="not run", why=why, cut_off=cut if i == 0 else "")
                     for i, rv in enumerate(REVIEWERS)]
        return out

    model = llm.model_for(TASK) if hasattr(llm, "model_for") else ""
    before = getattr(llm, "dry_run_tokens", 0)
    try:
        text = llm.complete(task=TASK, system=SYSTEM, prompt=prompt_for(body, digest), max_tokens=MAX_TOKENS,
                            thinking=THINKING_OFF.get(model))
    except LLMBudgetExceeded as e:
        all_not_run(f"budget guard: {e}")
    else:
        if getattr(llm, "dry_run", False):
            out.estimate = llm.dry_run_tokens - before
            all_not_run(f"dry run, estimated {out.estimate:,} tokens for the one call")
        elif getattr(llm, "last_stop_reason", None) == "max_tokens":
            all_not_run(f"the reply was cut off at the {MAX_TOKENS:,}-token limit: a failed call, nothing kept, not "
                        "cached, not retried", cut=text)
        else:
            try:
                start_, end_ = text.find("{"), text.rfind("}")
                answer = json.loads(text[start_:end_ + 1]) if start_ >= 0 else None
                if not isinstance(answer, dict):
                    raise ValueError("no JSON object")
            except ValueError as e:
                all_not_run(f"the answer was not valid JSON ({e}); nothing kept")
            else:
                for rv in REVIEWERS:
                    out.parts.append(check_part(rv, answer.get(rv.json_key), by_id, labels))
    if all(p.status == "not run" for p in out.parts):
        whys = list(dict.fromkeys(p.why for p in out.parts))
        out.status = "not run"
        out.why = whys[0] if len(whys) == 1 else "; ".join(f"{p.title}: {p.why}" for p in out.parts)
    report_counts(page.symbol, out)
    return out


def report_counts(symbol: str, ca: CaseAgainst, say=print) -> None:
    """Printed on the command line (not on the page): counts, each dropped point with its reason, cut-off replies."""
    for p in ca.parts:
        if p.status == "not run":
            say(f"[{symbol}] {p.title}: not run ({p.why})")
            if p.cut_off:
                say(f"[{symbol}] {p.title}: the cut-off reply, as it came:\n{p.cut_off}")
            continue
        marked = sum(bool(k.get("unchecked")) for k in p.kept)
        say(f"[{symbol}] {p.title}: {p.written} written, {len(p.kept)} kept ({marked} marked {NOT_CHECKED}), "
            f"{len(p.dropped)} dropped")
        for text, why in p.dropped:
            say(f"[{symbol}]   dropped ({why}): {text}")


def lines(ca: CaseAgainst | None) -> list[str]:
    """The block as plain lines (markdown and HTML both use them)."""
    if ca is None or ca.status == "not run" and not ca.parts:
        return [f"Not run: {ca.why if ca else 'not asked for on this run'}."]
    out = [f"Facts given: {ca.facts} figures and {ca.checks} Check lines from this page (input sha256 "
           f"{ca.digest[:12]}). The LLM wrote text only; code checked every point."]
    for p in ca.parts:
        if p.status == "not run":
            out.append(f"{p.title}: not run ({p.why}).")
            continue
        out.append(f"{p.title}: {p.written} written, {len(p.kept)} kept, {len(p.dropped)} dropped." +
                   (" None found." if p.key == "contradiction" and not p.kept else ""))
        for k in p.kept:
            out.append(f"- {k['text']}" + (f" {NOT_CHECKED}" if k.get("unchecked") else "") +
                       f" [facts: {'; '.join(k['labels'])}]" +
                       (f" Watch: {k['watch']}." if k.get("watch") else ""))
        for _, why in p.dropped:  # the dropped text itself is not printed on the page (it failed a check)
            out.append(f"- dropped: {why}")
    return out
