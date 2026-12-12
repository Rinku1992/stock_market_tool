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
MARK = re.compile(r"not computed|not available|not applicable|not loaded|not found|not verified", re.I)
NUM = re.compile(r"\d{4}-\d{2}-\d{2}|\d[\d,]*(?:\.\d+)?")
NOTE_KEEP = re.compile(r"not computed|not applicable|not loaded|not verified|not found|cannot|Not done yet", re.I)
TITLE = "The case against (AI-written argument, not a finding)"

SYSTEM = ("You review a stock research page for a long-term investor. You only use the facts given, each with an id. "
          "You never calculate, never add numbers, never give a score, a rating, a price or any call to act. Every "
          "number you write must be copied exactly as printed in a fact you cite; write no other number, not even in "
          "words for counts or years. If a cited fact says 'not computed', 'not available', 'not applicable', 'not "
          "loaded', 'not found' or 'not verified', say so in those words and do not state it as known. Each point has "
          "at most 60 words. Answer with JSON only.")


@dataclass(frozen=True)
class Reviewer:
    key: str
    title: str
    task: str
    min_points: int
    max_points: int
    max_tokens: int
    ask: str
    pair: bool = False
    watch: bool = False


REVIEWERS = (
    Reviewer("bear", "Bear advocate", "review_bear", 3, 6, 1200,
             "Write the strongest case against owning this stock: 3 to 6 points, strongest first, built only from "
             "these facts. End each point with what on this page would weaken it."),
    Reviewer("contradiction", "Contradiction finder", "review_contradiction", 0, 5, 1200,
             "Find pairs of facts on this page that pull in opposite directions (for example profit up while "
             "operating cash is negative): 0 to 5 pairs. Each point cites both facts of its pair in fact_ids. An "
             "empty list is a valid answer when none is found.", pair=True),
    Reviewer("premortem", "Pre-mortem", "review_premortem", 3, 5, 1200,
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


def prompt_for(rv: Reviewer, body: str, digest: str) -> str:
    shape = '{"points": [{"text": "...", "fact_ids": ["F1", "C2"]' + (', "watch": "<a fact label>"' if rv.watch
                                                                         else "") + "}]}"
    return (f"Input sha256: {digest}\nFacts (one per line; fields id, block, label, value, date, basis, status; an "
            f"empty field is left out):\n{body}\n\nTask: {rv.ask}\nAnswer with JSON only, in this shape: "
            f"{shape}")


# ---------------------------------------------------------------- code checks

def _nums(s: str) -> list[str]:
    return [m.replace(",", "") for m in NUM.findall(s or "")]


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
        return f"unknown fact id {', '.join(unknown)}"
    if rv.pair and len(set(map(str, ids))) < 2:
        return "a contradiction must cite both facts of the pair"
    if len(text.split()) > MAX_WORDS:
        return f"more than {MAX_WORDS} words"
    cited = [facts[str(i)] for i in ids]
    allowed = {n for f in cited for k in ("label", "value", "basis") for n in _nums(f.get(k, ""))}
    new = [n for n in _nums(text) if n not in allowed]
    if new:
        return f"number {new[0]} is not printed in a cited fact"
    m = banned.search(text) or CALL.search(text)
    if m:
        return f"banned or call word {m.group(0)!r}"
    marked = [f for f in cited if MARK.search(f.get("value", ""))]
    if marked and not MARK.search(text):
        return f"states as fact what {marked[0]['id']} marks {MARK.search(marked[0]['value']).group(0)!r}"
    if rv.watch:
        w = str(pt.get("watch") or "").strip().lower()
        if not w:
            return "no watch item"
        if w not in labels:
            return f"watch item {pt.get('watch')!r} is not a fact label on this page"
    return None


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


def run_case_against(page, llm, veto: list[str] | None = None, not_asked: str = "") -> CaseAgainst:
    """The three reviewers on one built page. Not run when a critical code check failed or no LLM was given."""
    if veto:
        return CaseAgainst("not run", f"a critical code check failed ({veto[0]}), so the reviewers were not run")
    if llm is None:
        return CaseAgainst("not run", not_asked or "not asked for on this run")
    from smt.report import BANNED  # the page's own banned-word list

    facts = page_facts(page)
    by_id = {f["id"]: f for f in facts}
    labels = {f["label"].strip().lower() for f in facts if f["kind"] == "figure"}
    body, digest = payload(page.symbol, page.as_of, facts)
    out = CaseAgainst("run", digest=digest, facts=sum(f["kind"] == "figure" for f in facts),
                      checks=sum(f["kind"] == "check" for f in facts))
    for rv in REVIEWERS:
        part = Part(rv.key, rv.title)
        before = getattr(llm, "dry_run_tokens", 0)
        try:
            text = llm.complete(task=rv.task, system=SYSTEM, prompt=prompt_for(rv, body, digest),
                                max_tokens=rv.max_tokens)
        except LLMBudgetExceeded as e:
            part.status, part.why = "not run", f"budget guard: {e}"
            out.parts.append(part)
            continue
        if getattr(llm, "last_stop_reason", None) == "max_tokens":
            part.status = "not run"
            part.why = (f"the reply was cut off at the {rv.max_tokens:,}-token limit: treated as a failed call, no "
                        "points kept, not retried")
            part.cut_off = text
            out.parts.append(part)
            continue
        if getattr(llm, "dry_run", False):
            part.status, part.estimate = "not run", llm.dry_run_tokens - before
            part.why = f"dry run, estimated {part.estimate:,} tokens"
            out.parts.append(part)
            continue
        try:
            start, end = text.find("{"), text.rfind("}")
            points = json.loads(text[start:end + 1]).get("points") if start >= 0 else None
            if not isinstance(points, list):
                raise ValueError("no list of points")
        except (ValueError, AttributeError) as e:
            part.status, part.why = "not run", f"the answer was not valid JSON ({e}); nothing kept"
            out.parts.append(part)
            continue
        part.written = len(points)
        for n, pt in enumerate(points):
            pt = pt if isinstance(pt, dict) else {"text": str(pt)}
            why = (f"over the limit of {rv.max_points} points" if n >= rv.max_points else
                   check_point(pt, rv, by_id, labels, BANNED))
            if why:
                part.dropped.append((str(pt.get("text") or "")[:300], why))
            else:
                part.kept.append({"text": pt["text"].strip(), "labels": [by_id[str(i)]["label"] for i in pt["fact_ids"]],
                                  "watch": pt.get("watch")})
        out.parts.append(part)
    if all(p.status == "not run" for p in out.parts):
        out.status, out.why = "not run", "; ".join(f"{p.title}: {p.why}" for p in out.parts)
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
        say(f"[{symbol}] {p.title}: {p.written} written, {len(p.kept)} kept, {len(p.dropped)} dropped")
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
            out.append(f"- {k['text']} [facts: {'; '.join(k['labels'])}]" +
                       (f" Watch: {k['watch']}." if k.get("watch") else ""))
        for _, why in p.dropped:  # the dropped text itself is not printed on the page (it failed a check)
            out.append(f"- dropped: {why}")
    return out
