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
Part 2 (9 Dec 2026), from VERIFIED report_facts rows only (annual report, consolidated segment note): revenue by
region for the latest fiscal year whose region rows are all verified (amount, share of the regions' total, change in
share against the year before when that year's rows are all verified too), India and outside India when the note
shows India apart, and the company's own major-customer sentence, quoted. Check lines: a customer at 10% or more of
revenue; one region outside India above its limit; a region whose share moved more than its limit in a year.
Lenders: segments, shares and results are printed; no margin and no concentration Check lines (owner's decision,
7 Dec 2026: a lender earning most of its revenue from lending is normal). A segment with a loss still gives a Check. An unallocated line (a member named "unallocated") is not a
segment: it is printed apart and left out of the shares. Segment names are matched across quarters with footnote marks
removed ("(refer note 4)", "#", "*"); the latest quarter's name is shown.
"""

import json
import re
from datetime import date
from pathlib import Path

from smt.analysts.base import AnalystContext, LimitBook
from smt.analysts.valuation import UNIT, _base, _month_end
from smt.data.financials import market_close_utc
from smt.router import LENDER
from smt.schema import AnalystKind, AnalystReport, Evidence, neutral_views
from smt.sources.nse_results import UNALLOCATED_SUFFIX

AID = "business_model"
SETTINGS = Path(__file__).resolve().parents[1] / "assumptions" / "business_model_limits.json"
NOT_DONE = ("Not done yet (in the annual report, next task): revenue by geography; customers above 10% of revenue; "
            "product and client detail.")
GEO_NOT_FOUND = "not found in the verified annual report facts"
HOME = "india"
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


def not_done(geo_done: bool, customer_done: bool) -> str:
    left = ([] if geo_done else ["revenue by geography"]) + ([] if customer_done else ["customers above 10% of revenue"])
    return f"Not done yet (in the annual report, next task): {'; '.join(left + ['product and client detail'])}."


def load_geography(lake, instrument_id: str | None, as_of: date) -> tuple[list[dict], list[dict]]:
    """(geography_revenue rows, major_customer rows): the latest row per key as known at the market close of as_of,
    verified or not (the caller uses verified rows only)."""
    if lake is None or not instrument_id or not lake.has("report_facts"):
        return [], []
    from smt.sources.owner_review import current_facts
    facts = current_facts(lake, instrument_id, market_close_utc(as_of))
    return ([r for r in facts if r["item"] == "geography_revenue"], [r for r in facts if r["item"] == "major_customer"])


def extraction_of(row: dict) -> str:
    """The raw payload a row came from: a confirmed row points back to it ("confirms raw <sha12> ...")."""
    ref = row.get("source_ref") or ""
    return ref.split()[2] if ref.startswith("confirms raw ") else (row.get("raw_sha256") or "")[:12]


def region_year(rows: list[dict], fy: date) -> list[dict] | None:
    """The year's regions when every stored region row of that year is verified with a value; else None."""
    mine = [r for r in rows if r["fiscal_year_end"] == fy and r.get("entry_ref")]
    if not mine or not all(r["verified"] is True and r["value"] is not None for r in mine):
        return None
    if len({extraction_of(r) for r in mine}) != 1:  # regions from two reports (a renamed or dropped region): never added
        return None
    total = sum(r["value"] for r in mine)
    if total <= 0:
        return None
    return sorted(({"name": r["entry_ref"], "value": r["value"], "share": r["value"] / total, "page": r["page"],
                    "how": r.get("value_text")} for r in mine), key=lambda x: -x["value"])


def year_basis(regs: list[dict]) -> tuple[str, str | None]:
    """(basis, how reconciled) of a year's regions from the stored "basis <basis>; <how>" text. Rows confirmed before
    the owner's basis decision (9 Dec 2026) carry none: revenue from operations, reconciled to filed revenue."""
    text = next((r["how"] for r in regs if r.get("how")), None)
    if not text:
        return "revenue from operations", None
    basis, _, how = text.removeprefix("basis ").partition("; ")
    return basis, how or None


def _fyl(d: date) -> str:
    return f"FY{d.year % 100:02d}"


def geography_view(ctx: AnalystContext, lim: dict, book: LimitBook | None = None) -> dict:
    """Revenue by region and the major-customer line: {"parts", "checks", "features", "gaps", "geo_done",
    "customer_done", "regions", "fy"}."""
    rows, major = load_geography(ctx.lake, ctx.instrument_id, ctx.as_of)
    out = {"parts": [], "checks": [], "features": {}, "gaps": [], "geo_done": False, "customer_done": False,
           "regions": None, "fy": None, "evidence": []}
    years = sorted({r["fiscal_year_end"] for r in rows if r["verified"] is True}, reverse=True)
    fy = next((y for y in years if region_year(rows, y) is not None), None)
    if fy is None:
        held = [r for r in rows if not r["verified"]]
        why = ""
        if held:
            latest = max(r["fiscal_year_end"] for r in held)
            note = next(r["check_note"] for r in held if r["fiscal_year_end"] == latest)
            why = (f" (rows for {_fyl(latest)} held, not verified: "
                   f"{note.removeprefix('not confirmed: ').split(' (FY')[0]})")
        out["parts"].append(f"Revenue by region: {GEO_NOT_FOUND}{why}.")
        out["gaps"].append(f"revenue by region: {GEO_NOT_FOUND}")
    else:
        regs = region_year(rows, fy)
        prev_fy = fy.replace(year=fy.year - 1)
        prev = region_year(rows, prev_fy)
        basis, how = year_basis(regs)
        prev_basis, prev_how = year_basis(prev) if prev else (None, None)
        if prev is not None and prev_basis.lower() != basis.lower():
            out["parts"].append(f"Change in share against {_fyl(prev_fy)}: not computed (the two years' tables have "
                                f"different bases: {basis}; {prev_basis}).")
            out["gaps"].append(f"revenue by region: {_fyl(prev_fy)} on a different basis, no change in share")
            prev = None
            prev_basis = "different"
        before = {r["name"].lower(): r for r in prev} if prev else {}
        total = sum(r["value"] for r in regs)
        entries = []
        for r in regs:
            e = f"{r['name']} {_cr(r['value'])} ({_pct(r['share'])}"
            p = before.get(r["name"].lower())
            if prev is None:
                pass
            elif p is None:
                e += f", not shown in {_fyl(prev_fy)}"
            else:
                r["move"] = r["share"] - p["share"]
                e += f", {r['move'] * 100:+.1f} points against {_fyl(prev_fy)}"
            entries.append(e + ")")
        page = regs[0]["page"]
        out["parts"].append(f"Revenue by region ({_fyl(fy)}, annual report segment note page {page}, consolidated; "
                            f"shares are of the regions' total {_cr(total)}), largest first: " + "; ".join(entries) + ".")
        for y, b_, h_ in ((fy, basis, how), (prev_fy, prev_basis, prev_how) if prev else (None, None, None)):
            plain = b_ is not None and b_.lower() == "revenue from operations"
            if y is not None and not (plain and h_ in (None, "reconciled to filed revenue from operations")):
                out["parts"].append(f"Region table basis ({_fyl(y)}): {b_}{'' if plain else ', as the table heading says'}"
                                    f"; {h_ or 'reconciled to filed revenue from operations'}.")
        if prev is None and prev_basis != "different":
            out["parts"].append(f"Change in share against {_fyl(prev_fy)}: not computed ({_fyl(prev_fy)} region rows "
                                "not all verified).")
            out["gaps"].append(f"revenue by region: {_fyl(prev_fy)} not verified, no change in share")
        home = next((r for r in regs if r["name"].lower() == HOME), None)
        if home:
            out["features"]["bm_home_revenue_share"] = home["share"]
            out["parts"].append(f"India {_pct(home['share'])} of revenue by region; outside India "
                                f"{_pct(1 - home['share'])}.")
        else:
            out["parts"].append("India share: not shown apart in the note.")
        out["features"]["bm_top_region_share"] = regs[0]["share"]
        out["regions"], out["fy"], out["geo_done"] = regs, fy, True
        out["evidence"].append(("geography_revenue", fy, max(r["published_at"] for r in rows
                                                               if r["fiscal_year_end"] == fy).date()))
        lim_out, lim_move = lim["limits"]["region_outside_home_share"], lim["limits"]["region_share_move"]
        for r in regs:
            if r["name"].lower() != HOME:
                text = f"Check: one region outside India ({r['name']}) is {_pct(r['share'])} of revenue, above {_pct(lim_out)}."
                fired = above(round(r["share"], 9), lim_out)
                if book is not None:
                    book.check("region_outside_home_share", f"{r['name']} share of revenue", r["share"], "above", "pct",
                               fired, text)
                if fired:
                    out["checks"].append(text)
            if r.get("move") is not None:
                text = (f"Check: the share of {r['name']} moved {r['move'] * 100:+.1f} points in a year "
                        f"({_fyl(prev_fy)} to {_fyl(fy)}), more than {lim_move * 100:.0f} points.")
                fired = above(round(abs(r["move"]), 9), lim_move)  # 9 places: no float noise
                if book is not None:
                    book.check("region_share_move", f"Move in {r['name']} share of revenue in a year (either way)",
                               abs(r["move"]), "above", "points", fired, text)
                if fired:
                    out["checks"].append(text)
    ver = sorted((r for r in major if r["verified"] is True and r["value_text"] in ("yes", "no")),
                 key=lambda r: r["fiscal_year_end"], reverse=True)
    if not ver:
        out["parts"].append(f"Large customers: {GEO_NOT_FOUND}.")
        out["gaps"].append(f"customers above 10% of revenue: {GEO_NOT_FOUND}")
        return out
    m = ver[0]
    from smt.analysts.forensic_notes import short_quote
    out["parts"].append(f"Large customers ({_fyl(m['fiscal_year_end'])}, page {m['page']}): {m['value_text']}, in the "
                        f"company's words {short_quote(m['quote'])}")
    out["features"]["bm_major_customer"] = 1.0 if m["value_text"] == "yes" else 0.0
    out["customer_done"] = True
    out["evidence"].append(("major_customer", m["fiscal_year_end"], m["published_at"].date()))
    if m["value_text"] == "yes":
        out["checks"].append(f"Check: a customer is at {_pct(lim['limits']['major_customer_share'])} or more of revenue "
                             f"(the company's own sentence, page {m['page']}).")
    return out


def _pct(v: float) -> str:
    return f"{v:.1%}"


def business_model(ctx: AnalystContext) -> AnalystReport:
    b = _base(ctx)
    lender = b is not None and b.st.label == LENDER
    rows = load_segments(ctx.lake, ctx.instrument_id, ctx.as_of)
    lim = load_limits()
    book = LimitBook(lim, SETTINGS)
    geo = geography_view(ctx, lim, book)
    nd = not_done(geo["geo_done"], geo["customer_done"])
    geo_text = " ".join(geo["parts"] + geo["checks"])
    gaps = [nd.rstrip(".")] + geo["gaps"]
    if rows:
        basis = any(r["consolidated"] for r in rows)
        rows = [r for r in rows if r["consolidated"] == basis]
    if not rows:
        return book.attach(_report(ctx, "Business mix: no segment figures in the results filings loaded for this stock; not "
                       f"computed. {geo_text} {nd}", gaps + ["segments: no segment figures filed or loaded"], [],
                       geo["features"], b=b, facts=geo["evidence"]))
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
        return book.attach(_report(ctx, " ".join(parts + [geo_text, nd]), gaps, [], geo["features"], b=b, facts=geo["evidence"]))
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
    feats, checks = {"bm_segment_count": len([r for r in rows if r["period_end"] == used[-1]
                                              and r["line_kind"] == "segment" and r["item"] == "revenue"])}, []
    if c["top"] is not None:
        feats["bm_top_segment_share"] = c["top"]
        s = f"Largest segment: {segs[0]['name']}, {_pct(c['top'])} of segment revenue"
        s += f"; top two {_pct(c['top2'])}." if c["top2"] is not None else "; only one segment."
        parts.append(s)
        if c["top2"] is not None:
            feats["bm_top2_segment_share"] = c["top2"]
        text = (f"Check: the largest segment ({segs[0]['name']}) is {_pct(c['top'])} of segment revenue, "
                f"above {_pct(lim['limits']['top_segment_share'])}.")
        if not lender and book.check("top_segment_share", f"Largest segment ({segs[0]['name']}) / segment revenue",
                                     c["top"], "above", "pct", above(c["top"], lim["limits"]["top_segment_share"]), text):
            checks.append(text)
    if c["top_profit"] is not None:
        feats["bm_top_profit_share"] = c["top_profit"]
        base_txt = (f"the profits of the profit-making segments, {_cr(c['profit_base'])} (a segment has a loss; net "
                    f"segment result {_cr(c['result_total'])})" if c["losses"] else
                    f"total segment result {_cr(c['result_total'])}")
        parts.append(f"Largest profit contributor: {c['lead']['name']}, {_pct(c['top_profit'])} of {base_txt}.")
        text = (f"Check: one segment ({c['lead']['name']}) gives {_pct(c['top_profit'])} of segment profit, "
                f"above {_pct(lim['limits']['top_profit_share'])}.")
        if not lender and book.check("top_profit_share", f"Largest profit contributor ({c['lead']['name']}) / segment "
                                     "profit", c["top_profit"], "above", "pct",
                                     above(c["top_profit"], lim["limits"]["top_profit_share"]), text):
            checks.append(text)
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
    parts.append(geo_text)
    parts.append(nd)
    return book.attach(_report(ctx, " ".join(p for p in parts if p), gaps, used, {**feats, **geo["features"]},
                   facts=geo["evidence"]))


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


def _report(ctx, finding, gaps, used, features=None, b=None, facts=()) -> AnalystReport:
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
    ev += [Evidence(id=f"report_facts:{ctx.instrument_id}:{item}:{fy}", source_type="filing",
                    ref=f"report_facts/{ctx.instrument_id}/{item}/{fy}", as_of=min(known_on, ctx.as_of))
           for item, fy, known_on in facts]
    return AnalystReport(analyst_id=AID, unit=UNIT, kind=AnalystKind.CODE, symbol=ctx.symbol, as_of=ctx.as_of,
                         finding=finding, views=neutral_views(), evidence=ev, could_not_check=gaps)
