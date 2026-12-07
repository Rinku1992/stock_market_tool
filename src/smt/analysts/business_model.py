"""Business model, part 1 (equity research desk): segments from the results filings. Code only, no LLM.

Reads the segment_values dataset (per reportable segment: revenue and result (profit before tax and finance costs),
from the quarterly results XBRL). Only RECONCILED quarters are used: segment revenue, less the inter-segment line if
filed, within 0.5% of revenue from operations (checked when the file is read). Facts only, views neutral.

For the latest 4 quarters (12 months) with segment figures:
1. each segment: revenue, share of total segment revenue, result, margin (result / revenue), largest first;
2. concentration: share of the largest segment and of the top two;
3. profit concentration: share of total segment result from the largest contributor; any segment with a loss;
4. year on year by segment, only when 8 quarters are loaded;
5. Check lines against src/smt/assumptions/business_model_limits.json ("starting values, judgement not measured").
Lenders: segments, shares and results are printed; no margin and no concentration Check lines (owner's decision,
7 Dec 2026: a lender earning most of its revenue from lending is normal). A segment with a loss still gives a Check. An unallocated line (a member named "unallocated") is not a
segment: it is printed apart and left out of the shares. Segment names are matched across quarters with footnote marks
removed ("(refer note 4)", "#", "*"); the latest quarter's name is shown.
"""

import json
import re
from datetime import date
from pathlib import Path

from smt.analysts.base import AnalystContext
from smt.analysts.valuation import UNIT, _base, _month_end
from smt.data.financials import market_close_utc
from smt.router import LENDER
from smt.schema import AnalystKind, AnalystReport, Evidence, neutral_views
from smt.sources.nse_results import UNALLOCATED_SUFFIX

AID = "business_model"
SETTINGS = Path(__file__).resolve().parents[1] / "assumptions" / "business_model_limits.json"
NOT_DONE = ("Not done yet (in the annual report, next task): revenue by geography; customers above 10% of revenue; "
            "product and client detail.")
_FOOTNOTE = re.compile(r"\s*(\((refer|see)\s+note[^)]*\)|[#*†]+)\s*$", re.I)


def load_limits(path: Path | None = None) -> dict:
    return json.loads((path or SETTINGS).read_text())


def match_key(name: str) -> str:
    """A segment name without footnote marks, for matching the same segment across quarters."""
    prev = None
    while prev != name:
        prev, name = name, _FOOTNOTE.sub("", name)
    return " ".join(name.split()).lower()


def load_segments(lake, instrument_id: str | None, as_of: date) -> list[dict]:
    """Latest known version of every quarterly segment row, as of the market close of as_of."""
    if lake is None or not instrument_id or not lake.has("segment_values"):
        return []
    rows = lake.query(
        f"""SELECT period_end, consolidated, segment_name, line_kind, item, value, reconciled, check_note FROM (
                SELECT *, row_number() OVER (PARTITION BY period_end, period_type, consolidated, segment_name, item
                                             ORDER BY published_at DESC) AS rn
                FROM {lake.read_sql('segment_values')}
                WHERE instrument_id = ? AND period_type = 'Q' AND published_at <= ?)
            WHERE rn = 1 ORDER BY period_end""", [instrument_id, market_close_utc(as_of)])
    cols = ("period_end", "consolidated", "segment_name", "line_kind", "item", "value", "reconciled", "check_note")
    return [dict(zip(cols, r)) for r in rows]


def quarter_ends(last: date, n: int) -> list[date]:
    return [_month_end(last.year, last.month - 3 * k) for k in range(n)][::-1]


def share(x: float | None, total: float | None) -> float | None:
    return None if x is None or not total or total <= 0 else x / total


def above(x: float | None, limit: float) -> bool:
    return x is not None and x > limit


def mix(rows: list[dict], quarters: list[date]) -> list[dict]:
    """Per segment over the given quarters: name (latest), revenue, result (None if any quarter lacks it), shares,
    margin; largest revenue first. Reportable segments only."""
    segs: dict[str, dict] = {}
    for q in quarters:
        for r in (r for r in rows if r["period_end"] == q and r["line_kind"] == "segment"):
            s = segs.setdefault(match_key(r["segment_name"]), {"name": r["segment_name"], "revenue": {}, "result": {}})
            s["name"] = r["segment_name"]  # quarters run oldest first: the latest name wins
            if r["item"] in ("revenue", "result"):
                s[r["item"]][q] = r["value"]
    out = []
    for s in segs.values():
        rev = sum(s["revenue"].values()) if len(s["revenue"]) == len(quarters) else None
        res = sum(s["result"].values()) if len(s["result"]) == len(quarters) else None
        out.append({"name": s["name"], "revenue": rev, "result": res,
                    "missing": [q for q in quarters if q not in s["revenue"] or q not in s["result"]]})
    total = sum(s["revenue"] for s in out if s["revenue"] is not None) if all(s["revenue"] is not None for s in out) else None
    for s in out:
        s["share"] = share(s["revenue"], total)
        s["margin"] = None if s["result"] is None or not s["revenue"] or s["revenue"] <= 0 else s["result"] / s["revenue"]
    return sorted(out, key=lambda s: (s["revenue"] is None, -(s["revenue"] or 0)))


def concentration(segs: list[dict]) -> dict:
    revs = [s["revenue"] for s in segs]
    total = sum(revs) if segs and None not in revs else None
    top = share(segs[0]["revenue"], total) if total else None
    top2 = share(segs[0]["revenue"] + segs[1]["revenue"], total) if total and len(segs) >= 2 else None
    res = [s["result"] for s in segs]
    rtotal = sum(res) if segs and None not in res else None
    lead = max(segs, key=lambda s: s["result"]) if rtotal is not None else None
    losses = [s for s in segs if s["result"] is not None and s["result"] < 0]
    # with a loss-making segment, the net total understates the profit pool (a share could pass 100%): the base is
    # then the profits of the profit-making segments only, and the text says so
    profits = sum(r for r in res if r > 0) if rtotal is not None else None
    base = profits if losses else rtotal
    tps = share(lead["result"], base) if lead and lead["result"] > 0 else None
    return {"total": total, "top": top, "top2": top2, "result_total": rtotal, "profit_base": base, "lead": lead,
            "top_profit": tps, "losses": losses}


def _cr(v: float) -> str:
    return f"Rs {v / 1e7:,.0f} crore"


def _pct(v: float) -> str:
    return f"{v:.1%}"


def business_model(ctx: AnalystContext) -> AnalystReport:
    b = _base(ctx)
    lender = b is not None and b.st.label == LENDER
    rows = load_segments(ctx.lake, ctx.instrument_id, ctx.as_of)
    gaps = [NOT_DONE.rstrip(".")]
    if rows:
        basis = any(r["consolidated"] for r in rows)
        rows = [r for r in rows if r["consolidated"] == basis]
    if not rows:
        return _report(ctx, "Business mix: no segment figures in the results filings loaded for this stock; not "
                       f"computed. {NOT_DONE}", gaps + ["segments: no segment figures filed or loaded"], [], b=b)
    last = max(r["period_end"] for r in rows)
    window = quarter_ends(last, 4)
    loaded = {r["period_end"] for r in rows}
    recon = {q: next((r for r in rows if r["period_end"] == q and r["item"] == "revenue"), None) for q in window}
    used = [q for q in window if recon[q] is not None and recon[q]["reconciled"]]
    skipped = []
    for q in window:
        if recon[q] is None:
            skipped.append(f"{q}: segment figures not loaded")
        elif not recon[q]["reconciled"]:
            skipped.append(f"{q}: {recon[q]['check_note']}")
    kind = "consolidated" if basis else "standalone"
    parts = [f"Business mix from the results filings ({kind}), latest 4 quarters to {last}: {len(used)} of 4 "
             f"reconciled and used" + (f" ({', '.join(map(str, used))})" if used else "") + "."]
    gaps += [f"segments, quarter {s} (not used)" for s in skipped]
    if not used:
        parts.append("Not computed: no reconciled quarter in the latest 4.")
        return _report(ctx, " ".join(parts + [NOT_DONE]), gaps, [], b=b)
    if len(used) < 4:
        parts.append(f"Figures cover {len(used)} quarter(s) only, not 12 months.")
    segs = mix(rows, used)
    c = concentration(segs)
    span = "12 months" if len(used) == 4 else f"{len(used)} reconciled quarter(s)"
    if c["total"] is None:
        parts.append("Not computed: a segment has no revenue in a used quarter.")
    else:
        inter = [r for r in rows if r["period_end"] in used and r["line_kind"] == "inter_segment" and r["value"]]
        parts.append(f"Total segment revenue {_cr(c['total'])} over {span}; shares are of this total" +
                     (f" (before taking off inter-segment revenue of {_cr(sum(r['value'] for r in inter))}, which is not "
                      "split by segment)." if inter else "."))
    entries = []
    for s in segs:
        if s["revenue"] is None:
            entries.append(f"{s['name']}: not filed for {', '.join(map(str, s['missing']))}")
            continue
        e = f"{s['name']} {_cr(s['revenue'])} ({_pct(s['share'])})" if s["share"] is not None else \
            f"{s['name']} {_cr(s['revenue'])}"
        e += f", result {_cr(s['result'])}" if s["result"] is not None else ", result not filed"
        if not lender and s["margin"] is not None:
            e += f", margin {_pct(s['margin'])}"
        entries.append(e)
    parts.append("Segments, largest first: " + "; ".join(entries) + ".")
    if lender:
        parts.append("Lender: no segment margin and no concentration Check lines (a lender earning most of its "
                     "revenue from lending is normal).")
    un = [r for r in rows if r["period_end"] in used and r["line_kind"] == "unallocated"]
    if un:
        def ukey(n):  # "Corporate" and "Corporate (unallocated)" are one line (the unallocated rule, 7 Dec 2026)
            m = UNALLOCATED_SUFFIX.match(n)
            return (m["base"] if m else n).strip().lower()
        for key in dict.fromkeys(ukey(r["segment_name"]) for r in un):
            name = [r["segment_name"] for r in un if ukey(r["segment_name"]) == key][-1]  # the latest name
            shown = []
            for item in ("revenue", "result"):
                got = {r["period_end"]: r["value"] for r in un if ukey(r["segment_name"]) == key and r["item"] == item}
                miss = [q for q in used if q not in got]
                shown.append(f"{item} not filed for {', '.join(map(str, miss))}" if miss else
                             f"{item} {_cr(sum(got.values()))}")  # missing stays missing, never zero
            parts.append(f"Unallocated line '{name}' (left out of the shares): {', '.join(shown)}.")
    lim = load_limits()
    feats, checks = {"bm_segment_count": len([r for r in rows if r["period_end"] == used[-1]
                                              and r["line_kind"] == "segment" and r["item"] == "revenue"])}, []
    if c["top"] is not None:
        feats["bm_top_segment_share"] = c["top"]
        s = f"Largest segment: {segs[0]['name']}, {_pct(c['top'])} of segment revenue"
        s += f"; top two {_pct(c['top2'])}." if c["top2"] is not None else "; only one segment."
        parts.append(s)
        if c["top2"] is not None:
            feats["bm_top2_segment_share"] = c["top2"]
        if not lender and above(c["top"], lim["limits"]["top_segment_share"]):
            checks.append(f"Check: the largest segment ({segs[0]['name']}) is {_pct(c['top'])} of segment revenue, "
                          f"above {_pct(lim['limits']['top_segment_share'])}.")
    if c["top_profit"] is not None:
        feats["bm_top_profit_share"] = c["top_profit"]
        base_txt = (f"the profits of the profit-making segments, {_cr(c['profit_base'])} (a segment has a loss; net "
                    f"segment result {_cr(c['result_total'])})" if c["losses"] else
                    f"total segment result {_cr(c['result_total'])}")
        parts.append(f"Largest profit contributor: {c['lead']['name']}, {_pct(c['top_profit'])} of {base_txt}.")
        if not lender and above(c["top_profit"], lim["limits"]["top_profit_share"]):
            checks.append(f"Check: one segment ({c['lead']['name']}) gives {_pct(c['top_profit'])} of segment profit, "
                          f"above {_pct(lim['limits']['top_profit_share'])}.")
    elif c["result_total"] is not None:
        parts.append(f"Profit concentration not computed: total segment result is {_cr(c['result_total'])} (not positive).")
    else:
        parts.append("Profit concentration not computed: a segment result is not filed for a used quarter.")
    if c["losses"]:
        names = ", ".join(f"{s['name']} ({_cr(s['result'])})" for s in c["losses"])
        parts.append(f"Segments with a loss: {names}.")
        checks.append(f"Check: segment(s) with a loss over {span}: {names}.")
    else:
        parts.append("Segments with a loss: none." if c["result_total"] is not None else "")
    parts.append(yoy(rows, last, loaded))
    parts.append(f"Limits are {lim['label']}.")
    parts += checks
    parts.append(NOT_DONE)
    return _report(ctx, " ".join(p for p in parts if p), gaps, used, feats)


def yoy(rows: list[dict], last: date, loaded: set[date]) -> str:
    eight = quarter_ends(last, 8)
    if not all(q in loaded for q in eight):
        return "Year on year by segment: not loaded (needs 8 quarters)."
    bad = [q for q in eight if not next((r["reconciled"] for r in rows if r["period_end"] == q and r["item"] == "revenue"),
                                        False)]
    if bad:
        return f"Year on year by segment: not computed (quarter(s) {', '.join(map(str, bad))} not reconciled)."
    now, before = {match_key(s["name"]): s for s in mix(rows, eight[4:])}, {match_key(s["name"]): s for s in mix(rows, eight[:4])}
    out = []
    for k, s in now.items():
        p = before.get(k)
        if p is None or not p["revenue"] or s["revenue"] is None:
            out.append(f"{s['name']} not comparable (not filed a year earlier)")
        else:
            out.append(f"{s['name']} {s['revenue'] / p['revenue'] - 1:+.1%}")
    return "Year on year by segment (revenue, 12 months against the 12 months before): " + "; ".join(out) + "."


def _report(ctx, finding, gaps, used, features=None, b=None) -> AnalystReport:
    """Evidence: the reconciled segment quarters used; when none is used, the results filing that was looked in."""
    for name, value in (features or {}).items():
        if value is not None:
            ctx.store.put_feature(symbol=ctx.instrument_id, name=name, value=float(value), known_at=ctx.as_of,
                                  origin="code", source=AID)
    ev = [Evidence(id=f"segment_values:{ctx.instrument_id}:{q}", source_type="filing",
                   ref=f"segment_values/{ctx.instrument_id}/{q}", as_of=ctx.as_of) for q in used]
    if not used and b is not None:
        known = max(r["published_at"] for r in b.fin.rows).date()
        ev = [Evidence(id=f"financials:{ctx.instrument_id}:{b.q}", source_type="filing",
                       ref=f"financials/{ctx.instrument_id}/{b.q}", as_of=min(known, ctx.as_of))]
    return AnalystReport(analyst_id=AID, unit=UNIT, kind=AnalystKind.CODE, symbol=ctx.symbol, as_of=ctx.as_of,
                         finding=finding, views=neutral_views(), evidence=ev, could_not_check=gaps)
