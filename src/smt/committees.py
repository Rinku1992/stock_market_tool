"""Horizon committees: short (3-5 months), mid (6-12 months), long (2 years). Code only, no LLM, no new maths.

Each committee reads the analysts named for its horizon in assumptions/committee_map.json (starting values) and sorts
what they already said (DECISIONS.md, 14 Dec 2026):
- Call: the scoring engine's call for the horizon, unchanged. With "no call": the engine's reasons as it states them,
  and the desks with weight 0 or not built.
- Reasons for / against: mapped analysts whose view for the horizon is positive / negative, strongest first by the
  analyst's own strength, up to max_reasons each, each with its key figure as printed. Neutral analysts in one line.
- Main risks: review Checks (veto, then fails), then the mapped analysts' Check lines (fired limit tests included, as
  their Check line), credit first, then forensic notes, then the rest in map order; up to max_risks.
- What would change the view: limit tests not fired but within near_share of their limit (relative), closest first,
  as "<label> <value> against limit <limit> (<distance>)"; then the inputs that block a call (the engine's block
  reasons) and the mapped analysts' missing inputs (could_not_check).
- Not available: mapped analysts with no report (not built) or whose finding says they have nothing for this stock.
"""

import json
import re
from dataclasses import dataclass, field
from pathlib import Path

from smt.schema import AnalystReport, Call, Horizon, LimitTest

MAP = Path(__file__).resolve().parent / "assumptions" / "committee_map.json"
SPAN = {"short": "3-5 months", "mid": "6-12 months", "long": "2 years"}
CHECK_LINE = re.compile(r"Check: (?:“[^”]*”|[^“])*?\.(?= [A-Z]|$)")  # the page's rule (report.CHECK_LINE)
BLOCK = re.compile(r"^(price: |desk \S+ \(weight [^)]*\) (needs|is missing|has no built))")
_SENTENCE = re.compile(r"(?<=[.;])\s+(?=[A-Z0-9])")  # "Close 100. 3-month return ..." is two sentences


@dataclass
class Committee:
    horizon: str
    span: str
    call: str  # consider / avoid / no_call
    confidence: float
    call_reasons: list[str] = field(default_factory=list)
    reasons_for: list[str] = field(default_factory=list)
    reasons_against: list[str] = field(default_factory=list)
    neutral: list[str] = field(default_factory=list)
    risks: list[str] = field(default_factory=list)
    more_risks: int = 0
    near: list[str] = field(default_factory=list)
    missing: list[str] = field(default_factory=list)
    more_missing: int = 0
    not_available: list[str] = field(default_factory=list)


# ---------------------------------------------------------------- the map file

def known_analysts() -> set[str]:
    """Analyst ids the engine can produce: the functions in the desk registry (their names are their ids)."""
    from smt.analysts import DESKS

    return {getattr(fn, "analyst_id", fn.__name__) for fns in DESKS.values() for fn in fns}


def load_map(path: Path | None = None, known: set[str] | None = None) -> dict:
    """Read and check the map: three horizons, known analyst ids only, limits a list of names."""
    m = json.loads((path or MAP).read_text())
    known = known if known is not None else known_analysts()
    for k in ("version", "near_share", "max_reasons", "max_risks", "risk_order", "unavailable", "horizons"):
        if k not in m:
            raise ValueError(f"committee map: '{k}' missing")
    if set(m["horizons"]) != {h.value for h in Horizon}:
        raise ValueError(f"committee map: horizons must be exactly short, mid, long (got {sorted(m['horizons'])})")
    if not 0 < float(m["near_share"]) < 1:
        raise ValueError("committee map: near_share must be between 0 and 1")
    for h, entries in m["horizons"].items():
        for e in entries:
            a = e.get("analyst")
            if a not in known:
                raise ValueError(f"committee map: unknown analyst id {a!r} in horizon {h}")
            if "limits" in e and not (isinstance(e["limits"], list) and all(isinstance(x, str) for x in e["limits"])):
                raise ValueError(f"committee map: 'limits' of {a} in {h} must be a list of limit names")
    return m


# ---------------------------------------------------------------- formats (display only)

def _num(s: str) -> str:
    return re.sub(r"\.0(?=[x%]|$| )", "", s)


def fmt(value: float, unit: str, signed: bool = True) -> str:
    if unit == "x":
        return f"{value:.1f}x"
    if unit == "ratio":
        return f"{value:.2f}"
    if unit == "points":
        return _num(f"{value * 100:.1f}") + " points"
    if unit == "pct_signed" and signed:
        return f"{value:+.1%}"
    return f"{value:.1%}"


def distance(t: LimitTest) -> float | None:
    """How far a test that did not fire is from its limit, as a share of the limit (None for a zero limit)."""
    if t.fired or not t.limit:
        return None
    gap = (t.limit - t.value) if t.direction == "above" else (t.value - t.limit)
    return gap / abs(t.limit) if gap >= 0 else None


def tenths(x: float) -> int:
    """A share in tenths of a point, as printed with one decimal ("10.0%"): every near-limit rule compares these, so
    the committees, the sentinel and the scan always agree with what the page prints (12 Dec 2026 float lesson)."""
    return round(x * 1000)


def is_near(d: float | None, share: float) -> bool:
    """Within share of the limit, as printed: 10.0% counts, 10.1% does not."""
    return d is not None and tenths(d) <= tenths(share)


def near_distance(t: LimitTest, share: float) -> float | None:
    """The distance of a test that did not fire, when it is near its limit (as printed); else None."""
    d = distance(t)
    return d if is_near(d, share) else None


def points_closer(before: float, now: float) -> float:
    """How many points (one decimal, as printed) a near item moved towards its limit."""
    return (tenths(before) - tenths(now)) / 10


def near_text(t: LimitTest, d: float) -> str:
    side = "below" if t.direction == "above" else "above"
    return (f"{t.label} {fmt(t.value, t.unit)} against limit {_num(fmt(t.limit, t.unit, signed=False))} "
            f"({d:.1%} {side} the limit; the Check fires {'above' if t.direction == 'above' else 'below'} it)")


_QUOTE = re.compile(r"“[^”]*”")


def sentences(text: str) -> list[str]:
    """Sentences of a finding; a filing quote in curly quotes is never split (it may hold ". A")."""
    quotes = _QUOTE.findall(text)
    masked = _QUOTE.sub(lambda m, n=iter(range(len(quotes))): f"\x00{next(n)}\x00", text)
    parts = [x.strip() for x in _SENTENCE.split(masked) if x.strip()]
    return [re.sub(r"\x00(\d+)\x00", lambda m: quotes[int(m.group(1))], x) for x in parts]


def key_figure(r: AnalystReport, key: str | None) -> str:
    sentences_ = sentences(r.finding)
    pick = next((s for s in sentences_ if key and key in s), None) or next(
        (s for s in sentences_ if re.search(r"\d", s)), sentences_[0] if sentences_ else "")
    if len(pick) <= 220:
        return pick
    cut = pick[:217]
    if cut.count("“") > cut.count("”"):  # never leave a filing quote open (check_words masks closed quotes only)
        cut = cut[:cut.rindex("“")].rstrip()
    return cut + "..."


# ---------------------------------------------------------------- committees

def _unavailable(r: AnalystReport | None, phrases: list[str]) -> str | None:
    if r is None or r.finding == "not built yet":
        return "not built"
    hit = next((p for p in phrases if p in r.finding), None)  # phrases are exact analyst texts, so the whole finding
    if hit is None:
        return None
    return "not applicable for this stock type" if "not applicable" in hit else "no data for this stock"


def _checks(r: AnalystReport, limits: list[str] | None) -> list[str]:
    lines = list(dict.fromkeys(m.group(0) for m in CHECK_LINE.finditer(r.finding)))
    if limits is None:
        return lines
    allowed = {t.check for t in r.limit_tests if t.fired and t.name in limits}
    return [c for c in lines if c in allowed]


def committees(state: dict, m: dict | None = None) -> list[Committee]:
    """One committee per horizon from a finished engine run (state: reports, verdict, review, desk_reports)."""
    from smt.desks.lead import load_weights
    from smt.scoring import UNIT, desk_built

    m = m or load_map()
    verdict = state["verdict"]
    reports = {r.analyst_id: r for r in state.get("reports", [])}
    review = state.get("review")
    desks = {d.unit: d for d in (review.desk_reports if review is not None else state.get("desk_reports", []))}
    weights = load_weights(UNIT)
    review_lines = [f"review veto: {v}" for v in (review.veto if review is not None else [])]
    review_lines += [f"FAIL: {c.text}" for c in (review.lines() if review is not None else []) if c.status == "fail"]
    order = m["risk_order"]
    out = []
    for hv in verdict.horizons:
        h = hv.horizon.value
        c = Committee(h, SPAN[h], hv.call.value, hv.confidence)
        c.call_reasons = list(hv.reasons)  # the engine's reasons, for a call too
        if hv.call == Call.NO_CALL:
            zero = sorted(u for u, cells in weights.get("weights", {}).items() if float(cells.get(h, 0.0)) == 0)
            unbuilt = sorted(u for u, d in desks.items() if not desk_built(d))
            c.call_reasons.append("desks with weight 0 for this horizon: " + (", ".join(zero) or "none")
                                  + "; desks not built: " + (", ".join(unbuilt) or "none"))
        pos, neg, risks, near, missing = [], [], [], [], []
        for e in m["horizons"][h]:
            aid, limits = e["analyst"], e.get("limits")
            r = reports.get(aid)
            why = _unavailable(r, m["unavailable"])
            if why:
                c.not_available.append(f"{aid} ({why})")
                continue
            label = aid + (" (" + ", ".join(limits) + " only)" if limits else "")
            v = next(x for x in r.views if x.horizon == hv.horizon)
            if v.direction.value == "neutral":
                c.neutral.append(label)
            else:
                line = f"{label}: {v.direction.value}, strength {v.strength:.2f}: {key_figure(r, e.get('key'))}"
                (pos if v.direction.value == "positive" else neg).append((v.strength, line))
            rank = order.index(aid) + 1 if aid in order else len(order) + 1
            risks += [(rank, x) for x in _checks(r, limits)]
            for t in r.limit_tests:
                if limits is not None and t.name not in limits:
                    continue
                d = near_distance(t, m["near_share"])
                if d is not None:
                    near.append((d, near_text(t, d)))
            if limits is None:  # missing inputs; "direction rule" lines are about rules, not inputs
                missing += [g if g.startswith(aid + ":") else f"{aid}: {g}" for g in r.could_not_check
                            if not g.startswith("direction rule")]
        k = m["max_reasons"]
        c.reasons_for = [x for _, x in sorted(pos, key=lambda p: -p[0])[:k]]
        c.reasons_against = [x for _, x in sorted(neg, key=lambda p: -p[0])[:k]]
        ranked = [x for x in review_lines] + [x for _, x in sorted(risks, key=lambda p: p[0])]  # stable within a rank
        ranked = list(dict.fromkeys(ranked))
        c.risks, c.more_risks = ranked[:m["max_risks"]], max(0, len(ranked) - m["max_risks"])
        c.near = [x for _, x in sorted(near, key=lambda p: p[0])]
        blocks = [f"blocks a call: {x}" for x in hv.reasons if BLOCK.match(x)]
        missing = list(dict.fromkeys(missing))
        c.missing = blocks + missing[:m["max_risks"]]
        c.more_missing = max(0, len(missing) - m["max_risks"])
        out.append(c)
    return out


def call_text(c: Committee) -> str:
    return "No call" if c.call == Call.NO_CALL.value else f"Call: {c.call}, confidence {c.confidence:.2f}"


def lines(c: Committee) -> list[tuple[str, list[str]]]:
    """(heading, items) for the page, in page order."""
    out = []
    if c.call_reasons:
        out.append(("Why no call (the scoring engine's reasons)" if c.call == Call.NO_CALL.value
                    else "The scoring engine's reasons", c.call_reasons))
    out.append(("Reasons for", c.reasons_for or ["none: no mapped analyst has a positive view for this horizon"]))
    out.append(("Reasons against", c.reasons_against or ["none: no mapped analyst has a negative view for this horizon"]))
    if c.neutral:
        out.append(("Neutral", [", ".join(c.neutral)]))
    out.append(("Main risks", (c.risks + ([f"and {c.more_risks} more in the Checks section"] if c.more_risks else []))
                or ["none: no Check line from the review or the mapped analysts"]))
    more = [f"and {c.more_missing} more missing inputs in the analysts' findings"] if c.more_missing else []
    out.append(("What would change the view", c.near + c.missing + more or ["nothing near a limit and no missing input"]))
    if c.not_available:
        out.append(("Not available for this stock", [", ".join(c.not_available)]))
    return out
