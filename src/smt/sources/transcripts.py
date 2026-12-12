"""Earnings call transcripts -> management promises (management say-do, part 1). The LLM reads, code checks.

Source: the transcript each listed company must put on its website within five working days of the call and keep
there (SEBI LODR regulation 46(2)(oa)). Code may fetch a company site only through the site register
(smt.sources.site_guard); on 12 Dec 2026 tcs.com, titancompany.in and mahindrafinance.com all refused automated access,
so the owner downloads the PDFs by hand and `python -m smt.say_do add` stores them. nseindia.com is never fetched.

    PDF -> text (code, pypdf) -> speaker turns and sentences (code)
        -> pre-filter (code, no LLM): sentences with a forward-looking word (expect, guide, guidance, target, aim,
           outlook, will, plan, next year, FY27, FY28, by <year>, range words) plus one sentence either side
        -> the LLM lists each promise with a number as JSON (through llm.py and its budget guard; one call per
           transcript; thinking off on claude-sonnet-5-5; 4,000 output tokens; a cut-off reply is a failed call)
        -> code checks each promise (check_promise) and stores it with verified = true or false and the reason.

Checks (a promise failing any of them is stored with verified = false and never used):
- the quote is in the transcript text word for word, whitespace aside (curly and straight quote marks are not
  changed: the words must match as printed);
- the quote lies inside one speaker's turn, that speaker is the one the LLM named, and it is not the moderator nor a
  speaker whose turns are mostly questions (a participant);
- every number in the fields (figures, period, basis, unit, metric as said) is a number in the quote;
- the metric is one of METRICS, the kind one of band / at_least / at_most / about, and the figures fit the kind
  (a band needs low < high; at_least and at_most need a matching word in the quote, e.g. "at least", "up to");
- no repeated quote within one call.
"""

import json
import re
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal, InvalidOperation

from smt.data.financials import market_close_utc

TASK = "say_do_extract"
MAX_TOKENS = 4_000
MAX_PROMISES = 30
THINKING_OFF = {"claude-sonnet-5-5": {"type": "between_tools"}}  # as review_llm (DECISIONS.md, 12 Dec 2026)

# metric name -> what it means (sent to the LLM). Code can compare only COMPUTABLE ones; the rest are "not checked".
METRICS = {
    "revenue_growth": "growth in revenue against the same period a year before",
    "ebit_margin": "EBIT or operating margin",
    "ebitda_margin": "EBITDA margin",
    "profit_growth": "growth in net profit (PAT) against the same period a year before",
    "segment_revenue_growth": "growth in one segment's revenue",
    "segment_margin": "one segment's EBIT or profit margin",
    "capex": "capital expenditure amount",
    "store_count": "number of stores, outlets or branches",
    "aum_growth": "growth in assets under management or loan book",
    "disbursement_growth": "growth in loan disbursements",
    "credit_cost": "credit cost",
    "gross_npa": "gross NPA or gross stage 3 share",
    "net_npa": "net NPA or net stage 3 share",
    "nim": "net interest margin",
    "deal_wins": "order book, deal wins or total contract value",
    "headcount": "headcount or hiring",
    "attrition": "employee attrition",
    "other": "any other metric",
}
KINDS = ("band", "at_least", "at_most", "about")
# words that mark a floor or a ceiling; the short ones ("above", "over", "plus", "+", "under", "below") only right before
# a number, so "over the year" or "capex" do not count (red team, 12 Dec 2026)
_AT_LEAST = re.compile(r"\b(at least|more than|upwards of|north of|exceed\w*|a minimum of|or more|or higher|or better)\b|"
                       r"(\b(above|over|plus)\s+|\+\s*|>\s*)(rs\.?\s*)?\d", re.I)
_AT_MOST = re.compile(r"\b(at most|less than|up to|upto|within|a maximum of|or less|or lower|not more than|capped at|"
                      r"a ceiling of)\b|(\b(below|under)\s+|<\s*)(rs\.?\s*)?\d", re.I)
_FALL = re.compile(r"\b(declin\w*|fall\w*|fell|drop\w*|contract\w*|de-?grow\w*|negative|shrink\w*|lower by|down by)\b", re.I)
_UNITS = {"%": "%", "percent": "%", "per cent": "%", "percentage": "%", "crore": "crore", "crores": "crore",
          "cr": "crore", "rs crore": "crore", "bps": "bps", "basis points": "bps", "bp": "bps"}

# ---------------------------------------------------------------- text

# "K. Krithivasan: Thank you." A speaker label: up to six words, letters and dots, at the start of a line.
_SPEAKER = re.compile(r"^\s*([A-Z][A-Za-z.'’\-]*(?: [A-Za-z.'’\-]+){0,5})\s*:\s*(.*)$")
_NOT_SPEAKER = {"note", "notes", "disclaimer", "date", "time", "duration", "management", "participants", "page", "safe harbor",
                "safe harbour", "call", "chairperson", "moderator's note", "source", "email", "website", "cin", "registered office"}
MODERATOR = re.compile(r"^(moderator|operator|coordinator)$", re.I)
_SENT_SPLIT = re.compile(r"(?<=[.?!])\s+(?=[“\"'(A-Z])")
CUES = re.compile(
    r"\b(expect\w*|guid\w*|target\w*|aim\w*|outlook|will|plan\w*|next (?:year|fiscal|financial year|quarter)|"
    r"FY ?'?2[7-9]|FY ?'?3\d|FY ?20(?:2[7-9]|3\d)|by (?:the end of )?(?:FY ?'?\d{2,4}|20\d\d)|range|band|between \d|"
    r"\d+(?:\.\d+)? ?(?:%|percent|per cent)? ?(?:-|–|to) ?\d+(?:\.\d+)? ?(?:%|percent|per cent))", re.I)


@dataclass(frozen=True)
class Sentence:
    idx: int
    turn: int
    speaker: str
    text: str


def turns(text: str) -> list[tuple[str, str]]:
    """(speaker, words) per speaker turn. Lines before the first speaker label go to speaker ''."""
    out: list[list] = [["", []]]
    for line in text.splitlines():
        m = _SPEAKER.match(line)
        if m and m.group(1).strip().lower() not in _NOT_SPEAKER and not re.search(r"\d", m.group(1)):
            out.append([m.group(1).strip(), [m.group(2)]])
        else:
            out[-1][1].append(line)
    return [(s, re.sub(r"\s+", " ", " ".join(w)).strip()) for s, w in out if " ".join(w).strip()]


def sentences(text: str) -> list[Sentence]:
    out = []
    for t, (spk, words) in enumerate(turns(text)):
        for s in _SENT_SPLIT.split(words):
            if s.strip():
                out.append(Sentence(len(out), t, spk, s.strip()))
    return out


def prefilter(sents: list[Sentence]) -> list[int]:
    """Indices kept: every sentence with a forward-looking cue, plus one sentence either side."""
    hit = {s.idx for s in sents if CUES.search(s.text)}
    keep = set()
    for i in hit:
        keep.update(j for j in (i - 1, i, i + 1) if 0 <= j < len(sents))
    return sorted(keep)


def kept_text(sents: list[Sentence], keep: list[int]) -> str:
    """One line per kept sentence: "[n] Speaker: sentence"; "..." where sentences were left out."""
    lines, prev = [], None
    for i in keep:
        if prev is not None and i != prev + 1:
            lines.append("...")
        s = sents[i]
        lines.append(f"[{i}] {s.speaker or '(no speaker)'}: {s.text}")
        prev = i
    return "\n".join(lines)


def squash(s: str) -> str:
    """Whitespace runs read as one space (never removed: "1 5%" must not match "15%")."""
    return re.sub(r"\s+", " ", s or "").strip()


# ---------------------------------------------------------------- LLM

SYSTEM = (
    "You read excerpts of an Indian listed company's earnings call transcript. List management's forward-looking "
    "promises that carry a number: guidance, a band, a floor or a ceiling for a metric. You extract; you never compute, "
    "judge or add words.\n"
    "Rules:\n"
    "- quote: copied word for word from the sentence text (after the speaker name), one sentence or consecutive "
    "sentences of one speaker. No [n] tags, no speaker name, no changes, no ellipsis.\n"
    "- Only company management. Never the moderator, never analysts or participants asking questions.\n"
    "- speaker: the name exactly as written before the colon.\n"
    "- metric: one of " + ", ".join(METRICS) + ". Use segment_margin or segment_revenue_growth when a segment is "
    "named; 'other' if none fits.\n"
    "- metric_as_said: the metric in the speaker's words.\n"
    "- kind: band (two numbers, low and high), at_least, at_most, or about (one number).\n"
    "- low, high: numbers exactly as said in the quote (at_least: low only; at_most: high only; about: both the same).\n"
    "- unit: %, crore, bps, or the word used (stores, ...).\n"
    "- period: the period exactly as said in the quote (e.g. FY27, Q4, next year, medium term); \"\" if none.\n"
    "- basis: as said (consolidated, standalone, a segment name, constant currency); \"\" if not said.\n"
    "Return only JSON: {\"promises\": [{\"quote\": ..., \"speaker\": ..., \"metric\": ..., \"metric_as_said\": ..., "
    "\"kind\": ..., \"low\": ..., \"high\": ..., \"unit\": ..., \"period\": ..., \"basis\": ...}]}. At most "
    f"{MAX_PROMISES} promises. None: {{\"promises\": []}}."
)


def prompt_for(symbol: str, call_date: date, excerpt: str) -> str:
    return (f"Company: {symbol}. Earnings call on {call_date}. Excerpt (sentences with forward-looking words, one "
            f"sentence either side; '...' marks a gap):\n\n{excerpt}")


def parse_answer(text: str) -> list[dict] | None:
    """The promises list, or None when the reply is not the JSON asked for."""
    t = (text or "").strip()
    a, b = t.find("{"), t.rfind("}")
    if a < 0 or b < a:
        return None
    try:
        d = json.loads(t[a:b + 1])
    except json.JSONDecodeError:
        return None
    ps = d.get("promises") if isinstance(d, dict) else None
    return ps if isinstance(ps, list) else None


# ---------------------------------------------------------------- checks

_NUM = re.compile(r"\d[\d,]*(?:\.\d+)?")


def _dec(x) -> Decimal | None:
    try:
        return Decimal(str(x).replace(",", "")).normalize()
    except (InvalidOperation, ValueError):
        return None


def numbers_in(s: str) -> set[Decimal]:
    return {d for d in (_dec(m.group(0)) for m in _NUM.finditer(s or "")) if d is not None}


def _num(x) -> float | None:
    if x is None or x == "":
        return None
    if isinstance(x, bool):
        return None
    if isinstance(x, (int, float)):
        return float(x)
    d = _dec(str(x).strip().rstrip("%").strip())
    return float(d) if d is not None else None


def norm_unit(u: str) -> str:
    u = (u or "").strip().lower()
    return _UNITS.get(u, u)


def _speakers_asking(sents: list[Sentence]) -> set[str]:
    """Speakers whose turns mostly hold a question mark (participants)."""
    by: dict[str, list[bool]] = {}
    seen = set()
    for s in sents:
        if (s.turn, s.speaker) in seen:
            continue
        seen.add((s.turn, s.speaker))
        words = " ".join(x.text for x in sents if x.turn == s.turn)
        by.setdefault(s.speaker, []).append("?" in words)
    return {k for k, v in by.items() if k and sum(v) * 2 >= len(v)}


@dataclass
class Checked:
    promise: dict
    ok: bool
    reason: str = ""
    speaker: str = ""


def check_promise(p: dict, full_text: str, sents: list[Sentence], asking: set[str] | None = None,
                  seen: set[str] | None = None) -> Checked:
    """Code checks for one promise from the LLM (rules in the module docstring)."""
    if not isinstance(p, dict):
        return Checked({}, False, "not a JSON object")
    q = str(p.get("quote") or "").strip()
    if not q:
        return Checked(p, False, "no quote")
    sq = squash(q)
    if sq not in squash(full_text):
        return Checked(p, False, "quote not in the transcript word for word")
    if seen is not None:
        if sq in seen:
            return Checked(p, False, "same quote listed twice")
        seen.add(sq)
    turn_text: dict[int, str] = {}
    turn_spk: dict[int, str] = {}
    for s in sents:
        turn_text[s.turn] = (turn_text.get(s.turn, "") + " " + squash(s.text)).strip()
        turn_spk[s.turn] = s.speaker
    owners = [t for t, x in turn_text.items() if sq in x]
    if not owners:
        return Checked(p, False, "quote not inside one speaker's turn")
    spk = turn_spk[owners[0]]
    said = str(p.get("speaker") or "").strip()
    if not spk:
        return Checked(p, False, "no speaker label before the quote")
    if squash(said).lower() != squash(spk).lower():
        return Checked(p, False, f"speaker does not match the transcript ({spk})", spk)
    if MODERATOR.match(spk):
        return Checked(p, False, "moderator's words, not management", spk)
    if asking is not None and spk in asking:
        return Checked(p, False, "speaker's turns are mostly questions (a participant, not management)", spk)
    metric = p.get("metric")
    if metric not in METRICS:
        return Checked(p, False, f"metric {metric!r} not in the list", spk)
    kind = p.get("kind")
    if kind not in KINDS:
        return Checked(p, False, f"kind {kind!r} not in {', '.join(KINDS)}", spk)
    lo, hi = _num(p.get("low")), _num(p.get("high"))
    if (p.get("low") not in (None, "") and lo is None) or (p.get("high") not in (None, "") and hi is None):
        return Checked(p, False, "a figure is not a number", spk)
    if kind == "band" and (lo is None or hi is None or not lo < hi):
        return Checked(p, False, "a band needs low below high", spk)
    if kind == "at_least" and (lo is None or not _AT_LEAST.search(q)):
        return Checked(p, False, "at_least needs a low figure and a word such as 'at least' in the quote", spk)
    if kind == "at_most" and (hi is None or not _AT_MOST.search(q)):
        return Checked(p, False, "at_most needs a high figure and a word such as 'up to' in the quote", spk)
    if kind == "about" and (lo is None and hi is None or (lo is not None and hi is not None and lo != hi)):
        return Checked(p, False, "about needs one figure", spk)
    if metric.endswith("_growth") and _FALL.search(q):
        return Checked(p, False, "the quote speaks of a fall: the sign is not checked by code", spk)
    from smt.report import BANNED  # the page's own list: these fields are printed outside quote marks

    if any(BANNED.search(str(p.get(k) or "")) for k in ("period", "basis", "unit")):
        return Checked(p, False, "period, basis or unit holds a word the page does not print", spk)
    in_quote = numbers_in(q)
    fields = [str(p.get(k) or "") for k in ("period", "basis", "unit", "metric_as_said")]
    nums = numbers_in(" ".join(fields)) | {d for d in (_dec(x) for x in (lo, hi) if x is not None) if d is not None}
    extra = sorted(str(n) for n in nums - in_quote)
    if extra:
        return Checked(p, False, f"number(s) {', '.join(extra)} not in the quote", spk)
    return Checked(p, True, "", spk)


# ---------------------------------------------------------------- adapters

class TranscriptFile:
    """Adapter (documents): a transcript PDF the owner downloaded by hand. The bytes are kept in the lake's raw layer
    (sha256 = doc_id); published_at = the call date's market close (as-of = call date)."""

    name = "concall_transcript"
    dataset = "documents"
    raw_ext = "pdf"

    def __init__(self, instrument_id: str, path: str, call_date: date, fetched_on: date, url: str | None = None,
                 title: str | None = None, fetched_by: str = "owner") -> None:
        self.instrument_id, self.path, self.call_date = instrument_id, str(path), call_date
        self.fetched_on, self.url, self.title, self.fetched_by = fetched_on, url, title, fetched_by

    @property
    def context(self) -> dict:
        return {"instrument_id": self.instrument_id, "call_date": str(self.call_date), "url": self.url,
                "fetched_on": str(self.fetched_on), "fetched_by": self.fetched_by, "file_path": self.path}

    def fetch(self) -> bytes:
        with open(self.path, "rb") as f:
            data = f.read()
        if not data.startswith(b"%PDF"):
            raise ValueError(f"{self.path} is not a PDF")
        return data

    def parse(self, payload: bytes) -> list[dict]:
        import hashlib

        return [{"doc_id": hashlib.sha256(payload).hexdigest(), "instrument_id": self.instrument_id,
                 "doc_type": "concall_transcript", "title": self.title, "url": self.url, "file_path": self.path,
                 "mime": "application/pdf", "event_date": self.call_date, "fetched_on": self.fetched_on,
                 "fetched_by": self.fetched_by, "source_ref": self.url, "published_at": market_close_utc(self.call_date)}]


@dataclass
class Extraction:
    """One LLM call on one transcript: everything needed to re-run the checks offline."""
    instrument_id: str
    symbol: str
    call_date: date
    doc_id: str
    model: str
    answer: str
    stop_reason: str | None
    full_text: str
    excerpt: str = ""
    results: list = field(default_factory=list)  # filled by check_all


def check_all(ex: Extraction) -> list[Checked]:
    ps = parse_answer(ex.answer)
    if ps is None:
        return []
    sents = sentences(ex.full_text)
    asking, seen = _speakers_asking(sents), set()
    out = [check_promise(p, ex.full_text, sents, asking, seen) for p in ps[:MAX_PROMISES]]
    out += [Checked(p if isinstance(p, dict) else {}, False, f"more than {MAX_PROMISES} promises")
            for p in ps[MAX_PROMISES:]]
    return out


def promise_rows(ex: Extraction) -> list[dict]:
    rows = []
    for i, c in enumerate(check_all(ex), 1):
        p = c.promise
        kind = p.get("kind") if p.get("kind") in KINDS else None
        rows.append({
            "instrument_id": ex.instrument_id, "call_date": ex.call_date, "doc_id": ex.doc_id, "entry_ref": f"p{i:02d}",
            "quote": str(p.get("quote") or ""), "speaker": c.speaker or str(p.get("speaker") or "") or None,
            "metric": p.get("metric") if p.get("metric") in METRICS else None,
            "metric_as_said": str(p.get("metric_as_said") or "") or None, "kind": kind,
            "figure_low": _num(p.get("low")) if c.ok else None, "figure_high": _num(p.get("high")) if c.ok else None,
            "unit": norm_unit(str(p.get("unit") or "")) or None, "period_text": str(p.get("period") or "") or None,
            "basis": str(p.get("basis") or "") or None, "extractor": ex.model, "verified": c.ok,
            "check_note": None if c.ok else c.reason, "published_at": market_close_utc(ex.call_date)})
    return rows


class PromiseRecord:
    """Adapter (promises): fetch() serialises an Extraction; parse() runs the checks on it."""

    name = "concall_llm"
    dataset = "promises"
    raw_ext = "json"

    def __init__(self, ex: Extraction) -> None:
        self.ex = ex

    @property
    def context(self) -> dict:
        return {"instrument_id": self.ex.instrument_id, "call_date": str(self.ex.call_date), "doc_id": self.ex.doc_id}

    def fetch(self) -> bytes:
        d = {k: v for k, v in self.ex.__dict__.items() if k != "results"}
        return json.dumps(d, default=str, sort_keys=True).encode()

    def parse(self, payload: bytes) -> list[dict]:
        d = json.loads(payload)
        d["call_date"] = date.fromisoformat(d["call_date"])
        return promise_rows(Extraction(**d))
