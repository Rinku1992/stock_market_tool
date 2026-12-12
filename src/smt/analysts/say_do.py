"""say_do (equity research desk): management say-do, part 1. Code only, facts and counts, views neutral.

Inputs: verified promises from earnings call transcripts (dataset promises, known as of the call date's market close;
smt.sources.transcripts) and the filed figures (financials and segment_values, as known on as_of: a result filed after
as_of is never used). Rules (DECISIONS.md, 12 Dec 2026):
- Period: code reads the period as said: FY27 / FY2027 / FY2026-27 (year to 31 March), Q3 FY27 (quarter), H1 FY27
  (half year to 30 September), this year / this fiscal (the fiscal year of the call date), next year (the one after),
  this quarter / next quarter. Anything else (medium term, H2, a calendar year) is "not checked".
- Status: met / missed / not due yet (the period has not ended, or its results are not filed yet as of today and the
  filing window, SEBI LODR regulation 33, 60 days at most, is still open) / not checked (metric, basis or period not
  loaded: the reason is said).
- A band is met when the result is inside it (ends included); at_least when the result is at or above the figure;
  at_most when at or below; about when the result rounded to the figure's decimals equals it. The result is rounded as
  the page rounds (one decimal for %, whole crore) before the comparison.
- Basis: the figures used are the stock's lead basis (consolidated when filed). A promise said on another basis
  (standalone when consolidated is used, constant currency) is "not checked".
- Formulas (written in the text): revenue growth = revenue from operations / the same period a year before - 1;
  EBIT margin = (profit before exceptional items and tax + finance costs - other income) / revenue from operations;
  EBITDA margin = (that + depreciation) / revenue; profit growth = net profit / a year before - 1; segment margin =
  segment result / segment revenue (reconciled filings only); capex = purchase of property, plant and equipment +
  intangible assets (cash flow, half years and full years only).
- Score: met / (met + missed), only when met + missed >= 3 (feature md_promises_met_share). No weight.
- Lenders: the same rules; margins on EBIT do not apply; lender metrics (AUM, disbursement, credit cost, NPA, NIM) are
  not loaded and show "not checked".
"""

import re
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal

from smt.analysts.base import AnalystContext
from smt.analysts.valuation import _month_end as _me_back, load_fin
from smt.data.financials import market_close_utc
from smt.router import LENDER, stock_type_for
from smt.schema import AnalystKind, AnalystReport, Evidence, neutral_views

ID = "say_do"
UNIT = "equity_research"
MIN_SCORED = 3
FILING_DAYS = 60  # SEBI LODR reg 33: 45 days after a quarter, 60 after the year (the longer one is used)
STATUSES = ("met", "missed", "not due yet", "not checked")
LABEL = ("Promises are management's words (earnings call transcripts); results are filed figures. Code matches each "
         "promise to a filed figure on the same basis and period.")
PCT = {"revenue_growth", "ebit_margin", "ebitda_margin", "profit_growth", "segment_revenue_growth", "segment_margin"}
COMPUTABLE = PCT | {"capex"}
MARGINS = {"ebit_margin", "ebitda_margin", "segment_margin"}
NAMES = {"revenue_growth": "revenue growth", "ebit_margin": "EBIT margin", "ebitda_margin": "EBITDA margin",
         "profit_growth": "net profit growth", "segment_revenue_growth": "segment revenue growth",
         "segment_margin": "segment margin", "capex": "capex", "store_count": "store count", "aum_growth": "AUM growth",
         "disbursement_growth": "disbursement growth", "credit_cost": "credit cost", "gross_npa": "gross NPA",
         "net_npa": "net NPA", "nim": "net interest margin", "deal_wins": "deal wins", "headcount": "headcount",
         "attrition": "attrition", "other": "other metric"}
PT_WORD = {"Q": "quarter", "H": "half year", "A": "year"}


# ---------------------------------------------------------------- periods

def _month_end(y: int, m: int) -> date:
    """Last day of month m of year y; m may run past 12 or below 1."""
    while m > 12:
        y, m = y + 1, m - 12
    return _me_back(y, m)


def fy_of(d: date) -> int:
    """Indian fiscal year (ends 31 March), named by its end year."""
    return d.year + 1 if d.month >= 4 else d.year


def _yr(s: str) -> int:
    y = int(s)
    return 2000 + y if y < 100 else y


def quarter_end(fy: int, q: int) -> date:
    return {1: date(fy - 1, 6, 30), 2: date(fy - 1, 9, 30), 3: date(fy - 1, 12, 31), 4: date(fy, 3, 31)}[q]


def resolve_period(text: str | None, call_date: date) -> tuple[date | None, str, str]:
    """(period end, period type Q/H/A, how it was read) or (None, "", why not)."""
    t = re.sub(r"\s+", " ", (text or "").strip())
    if not t:
        return None, "", "no period said"
    fy = r"(?:FY|F\.Y\.|fiscal(?: year)?) ?'?(\d{4}|\d{2})"
    m = re.search(r"(?:\bQ([1-4])|\b([1-4]) ?Q) ?(?:of )?" + fy + r"\b", t, re.I)
    if m:
        q, y = int(m.group(1) or m.group(2)), _yr(m.group(3))
        return quarter_end(y, q), "Q", f"Q{q} FY{y % 100:02d}"
    m = re.search(r"\b" + fy + r" ?Q([1-4])\b", t, re.I)
    if m:
        q, y = int(m.group(2)), _yr(m.group(1))
        return quarter_end(y, q), "Q", f"Q{q} FY{y % 100:02d}"
    if re.search(r"\bH2\b|second half", t, re.I):
        return None, "", "a second half is not filed as its own period"
    m = re.search(r"\bH1 ?(?:of )?" + fy + r"\b", t, re.I)
    if m:
        y = _yr(m.group(1))
        return date(y - 1, 9, 30), "H", f"H1 FY{y % 100:02d}"
    if re.search(r"\bFY ?'?\d{2,4} ?(?:[-–/]|to) ?FY|\bFY ?'?\d{2,4} to \d", t, re.I):
        return None, "", f"period '{t}' spans several years"
    m = re.search(r"\bFY ?'?(\d{4}|\d{2}) ?[-–/] ?(\d{4}|\d{2})\b", t, re.I)  # FY2026-27: one fiscal year
    if m:
        y0, y1 = _yr(m.group(1)), _yr(m.group(2))
        if y1 != y0 + 1:
            return None, "", f"period '{t}' spans several years"
        return date(y1, 3, 31), "A", f"FY{y1 % 100:02d} (year to {date(y1, 3, 31)})"
    m = re.search(r"\b" + fy + r"\b", t, re.I)
    if m:
        y = _yr(m.groups()[-1])
        return date(y, 3, 31), "A", f"FY{y % 100:02d} (year to {date(y, 3, 31)})"
    cy = fy_of(call_date)
    if re.search(r"\b(this|current) (fiscal|financial year|year)\b", t, re.I):
        return date(cy, 3, 31), "A", f"'{t}' read as the fiscal year of the call, FY{cy % 100:02d}"
    if re.search(r"\bnext (fiscal|financial year|year)\b", t, re.I):
        return date(cy + 1, 3, 31), "A", f"'{t}' read as the fiscal year after the call, FY{(cy + 1) % 100:02d}"
    qe = _month_end(call_date.year, ((call_date.month - 1) // 3 + 1) * 3)  # the quarter the call falls in
    if re.search(r"\b(this|current) quarter\b", t, re.I):
        return qe, "Q", f"'{t}' read as the quarter of the call (to {qe})"
    if re.search(r"\bnext quarter\b", t, re.I):
        nq = _month_end(qe.year, qe.month + 3)
        return nq, "Q", f"'{t}' read as the quarter after the call (to {nq})"
    return None, "", f"period '{t}' is not a fiscal year, half year or quarter"


# ---------------------------------------------------------------- figures

def _year_before(d: date) -> date:
    return _month_end(d.year - 1, d.month)


def _seg_norm(s: str) -> str:
    s = re.sub(r"\(.*?\)|#|\*", "", s or "").lower()
    return re.sub(r"[^a-z]+", " ", s).strip()


def load_segment_rows(lake, instrument_id: str | None, as_of: date, consolidated: bool) -> list[dict]:
    """Segment revenue and result of every period type, latest version known as of as_of, reconciled rows only."""
    if lake is None or not instrument_id or not lake.has("segment_values"):
        return []
    rows = lake.query(
        f"""SELECT period_end, period_type, segment_name, item, value, epoch(published_at) FROM (
                SELECT *, row_number() OVER (PARTITION BY period_end, period_type, consolidated, segment_name, item
                                             ORDER BY published_at DESC) AS rn
                FROM {lake.read_sql('segment_values')}
                WHERE instrument_id = ? AND consolidated = ? AND line_kind = 'segment' AND reconciled
                  AND published_at <= ?)
            WHERE rn = 1""", [instrument_id, consolidated, market_close_utc(as_of)])
    return [dict(zip(("period_end", "period_type", "segment_name", "item", "value", "published_at"), r)) for r in rows]


@dataclass
class Result:
    value: float | None  # a fraction for %, INR for capex
    text: str  # formula and source, or why not
    status: str = ""  # "not due yet" / "not checked" when value is None
    source: str = ""  # the rows used (for the owner's hand check)


def _filed(fin, end: date, pt: str, items: list[str]) -> dict | None:
    vals = {i: fin.get(end, pt, i) for i in items}
    return None if any(v is None for v in vals.values()) else vals


def _missing(as_of: date, end: date, pt: str, what: str) -> Result:
    due = end + timedelta(days=FILING_DAYS)
    if as_of <= due:
        return Result(None, f"{what} for the {PT_WORD[pt]} to {end} not filed as of {as_of} (filing window open to "
                            f"{due})", "not due yet")
    return Result(None, f"{what} for the {PT_WORD[pt]} to {end} not loaded", "not checked")


def _pub(fin, end: date, pt: str) -> str:
    ds = [r["published_at"].date() for r in fin.rows if r["period_end"] == end and r["period_type"] == pt]
    return f"filed {max(ds)}" if ds else "filing date not known"


def compute(metric: str, end: date, pt: str, fin, segs: list[dict], segment: str | None, as_of: date) -> Result:
    """The filed figure for one promise, with its formula, or why not."""
    win = f"{PT_WORD[pt]} to {end}, {fin.basis}"
    if metric in ("revenue_growth", "profit_growth"):
        item, word = ("revenue", "revenue from operations") if metric == "revenue_growth" else ("net_profit", "net profit")
        cur = _filed(fin, end, pt, [item])
        if cur is None:
            return _missing(as_of, end, pt, word)
        prev_end = _year_before(end)
        prev = _filed(fin, prev_end, pt, [item])
        if prev is None or prev[item] <= 0:
            return Result(None, f"{word} for the {PT_WORD[pt]} to {prev_end} not loaded", "not checked")
        v = cur[item] / prev[item] - 1
        return Result(v, f"{word} {cur[item] / 1e7:,.0f} / {prev[item] / 1e7:,.0f} crore (same {PT_WORD[pt]} a year "
                         f"before) - 1, {win}, {_pub(fin, end, pt)}",
                      source=f"financials {item} {end} {pt} and {prev_end} {pt} ({fin.basis})")
    if metric in ("ebit_margin", "ebitda_margin"):
        items = ["revenue", "pbt_before_exceptional", "finance_costs", "other_income"]
        items += ["depreciation"] if metric == "ebitda_margin" else []
        x = _filed(fin, end, pt, items)
        if x is None:
            return _missing(as_of, end, pt, "revenue and profit lines")
        ebit = x["pbt_before_exceptional"] + x["finance_costs"] - x["other_income"]
        top = ebit + x.get("depreciation", 0.0)
        if x["revenue"] <= 0:
            return Result(None, f"revenue for the {PT_WORD[pt]} to {end} is not positive", "not checked")
        f = ("(profit before exceptional items and tax + finance costs - other income" +
             (" + depreciation" if metric == "ebitda_margin" else "") + ") / revenue from operations")
        return Result(top / x["revenue"], f"{f} = {top / 1e7:,.0f} / {x['revenue'] / 1e7:,.0f} crore, {win}, "
                                          f"{_pub(fin, end, pt)}",
                      source=f"financials {', '.join(items)} {end} {pt} ({fin.basis})")
    if metric == "capex":
        if pt == "Q":
            return Result(None, "cash flow is filed for half years and full years only", "not checked")
        x = _filed(fin, end, pt, ["capex"])
        if x is None:
            return _missing(as_of, end, pt, "capex (cash flow)")
        intang = fin.get(end, pt, "capex_intangibles")
        if intang is None:  # missing is never zero
            return Result(None, f"capex on intangible assets for the {PT_WORD[pt]} to {end} not filed", "not checked")
        v = x["capex"] + intang
        return Result(v, f"purchase of property, plant and equipment + intangible assets = {v / 1e7:,.0f} crore, {win}, "
                         f"{_pub(fin, end, pt)}", source=f"financials capex, capex_intangibles {end} {pt} ({fin.basis})")
    if metric in ("segment_margin", "segment_revenue_growth"):
        if not segment:
            return Result(None, "no segment named", "not checked")
        names = {r["segment_name"] for r in segs}
        want = _seg_norm(segment)
        hits = sorted(n for n in names if want and (_seg_norm(n).startswith(want) or want.startswith(_seg_norm(n))))
        if len({_seg_norm(n) for n in hits}) != 1:
            return Result(None, f"segment '{segment}' not matched to one loaded segment", "not checked")

        def seg(e, item):
            vs = [r for r in segs if r["segment_name"] in hits and r["period_end"] == e and r["period_type"] == pt
                  and r["item"] == item]
            return vs[0]["value"] if vs else None

        rev, res = seg(end, "revenue"), seg(end, "result")
        name = _seg_norm(hits[0]).capitalize()
        if rev is None or (metric == "segment_margin" and res is None):
            return _missing(as_of, end, pt, f"{name} segment figures (reconciled)")
        if rev <= 0:
            return Result(None, f"{name} segment revenue is not positive", "not checked")
        if metric == "segment_margin":
            return Result(res / rev, f"segment result / segment revenue = {res / 1e7:,.0f} / {rev / 1e7:,.0f} crore, "
                                     f"{name}, {win}", source=f"segment_values {hits[0]} result, revenue {end} {pt}")
        prev = seg(_year_before(end), "revenue")
        if prev is None or prev <= 0:
            return Result(None, f"{name} segment revenue for the {PT_WORD[pt]} to {_year_before(end)} not loaded",
                          "not checked")
        return Result(rev / prev - 1, f"segment revenue {rev / 1e7:,.0f} / {prev / 1e7:,.0f} crore (a year before) - 1, "
                                      f"{name}, {win}",
                      source=f"segment_values {hits[0]} revenue {end} and {_year_before(end)} {pt}")
    return Result(None, f"{NAMES.get(metric, metric)} not loaded", "not checked")


# ---------------------------------------------------------------- judging

def decimals(x: float) -> int:
    e = Decimal(str(x)).normalize().as_tuple().exponent
    return max(0, -e)


def _round_half_up(x: float, d: int) -> float:
    return float(Decimal(str(x)).quantize(Decimal(1).scaleb(-d), rounding=ROUND_HALF_UP))


def judge(kind: str, lo: float | None, hi: float | None, r: float) -> bool:
    """r is already rounded as the page rounds. 'about': r rounded half up to the figure's decimals equals it."""
    if kind == "band":
        return lo <= r <= hi
    if kind == "at_least":
        return r >= lo
    if kind == "at_most":
        return r <= hi
    fig = lo if lo is not None else hi
    return _round_half_up(r, decimals(fig)) == fig


def claim_text(p: dict) -> str:
    lo, hi, u = p.get("figure_low"), p.get("figure_high"), p.get("unit") or ""
    f = lambda v: f"{v:g}{'%' if u == '%' else ' ' + u if u else ''}"  # noqa: E731
    k = p.get("kind")
    fig = (f"{f(lo)} to {f(hi)}" if k == "band" else f"at least {f(lo)}" if k == "at_least" else
           f"at most {f(hi)}" if k == "at_most" else f"about {f(lo if lo is not None else hi)}")
    bits = [NAMES.get(p.get("metric"), "other metric"), fig]
    if p.get("period_text"):
        bits.append(f"period as said '{p['period_text']}'")
    if p.get("basis"):
        bits.append(f"basis as said '{p['basis']}'")
    return ", ".join(bits).replace(";", ",")


def assess(p: dict, fin, segs: list[dict], lender: bool, as_of: date) -> tuple[str, str, str]:
    """(status, result text, source rows) for one verified promise."""
    metric, basis = p.get("metric"), (p.get("basis") or "").strip()
    b = basis.lower()
    segment = None
    if metric not in COMPUTABLE:
        return "not checked", f"{NAMES.get(metric, metric)} not loaded", ""
    if lender and metric in MARGINS:
        return "not checked", "operating margins do not apply to a lender", ""
    if re.search(r"constant currency|\bcc\b", b):
        return "not checked", "constant currency figures not loaded", ""
    if fin is None:
        return "not checked", "no filed results loaded", ""
    if "standalone" in b and fin.basis != "standalone":
        return "not checked", f"standalone figures not loaded (the page uses {fin.basis})", ""
    if "consolidated" in b and fin.basis != "consolidated":
        return "not checked", f"consolidated figures not loaded (the page uses {fin.basis})", ""
    if b and not re.search(r"consolidated|standalone|company|group|overall|total", b):
        segment = basis
        metric = {"ebit_margin": "segment_margin", "revenue_growth": "segment_revenue_growth"}.get(metric, metric)
        if metric not in ("segment_margin", "segment_revenue_growth"):
            return "not checked", f"basis '{basis}' not matched to a loaded figure", ""
    elif metric in ("segment_margin", "segment_revenue_growth"):
        segment = p.get("metric_as_said") or ""
    end, pt, how = resolve_period(p.get("period_text"), p["call_date"])
    if end is None:
        return "not checked", how, ""
    if end <= p["call_date"]:
        return "not checked", f"{how}: the period ended before the call (a past result, not a promise)", ""
    if end > as_of:
        return "not due yet", f"{how}: the period ends {end}", ""
    unit = p.get("unit") or ""
    if metric in PCT and unit != "%":
        return "not checked", f"unit '{unit}' not compared (a % figure is needed)", ""
    if metric == "capex" and unit != "crore":
        return "not checked", f"unit '{unit}' not compared (crore needed)", ""
    r = compute(metric, end, pt, fin, segs, segment, as_of)
    if r.value is None:
        return r.status, f"{how}: {r.text}", r.source
    shown = round(r.value * 100, 1) if metric in PCT else round(r.value / 1e7)
    ok = judge(p.get("kind"), p.get("figure_low"), p.get("figure_high"), shown)
    s = f"{shown:.1f}%" if metric in PCT else f"Rs {shown:,.0f} crore"
    return ("met" if ok else "missed"), f"{s} = {r.text} ({how})", r.source


# ---------------------------------------------------------------- loading and the report

def load_promises(lake, instrument_id: str | None, as_of: date, verified_only: bool = True) -> list[dict]:
    """Latest row per (call, promise), known as of as_of's market close (published_at = the call date's close)."""
    if lake is None or not instrument_id or not lake.has("promises"):
        return []
    cols = ["call_date", "doc_id", "entry_ref", "quote", "speaker", "metric", "metric_as_said", "kind", "figure_low",
            "figure_high", "unit", "period_text", "basis", "extractor", "verified", "check_note"]
    rows = lake.query(
        f"""SELECT {', '.join(cols)} FROM (
                SELECT *, row_number() OVER (PARTITION BY instrument_id, call_date, entry_ref
                                             ORDER BY published_at DESC, ingested_at DESC) AS rn
                FROM {lake.read_sql('promises')} WHERE instrument_id = ? AND published_at <= ?)
            WHERE rn = 1 ORDER BY call_date, entry_ref""", [instrument_id, market_close_utc(as_of)])
    out = [dict(zip(cols, r)) for r in rows]
    return [r for r in out if r["verified"]] if verified_only else out


def short_quote(q: str, n: int = 25) -> str:
    w = re.sub(r"[“”]", '"', q).split()
    return " ".join(w[:n]) + (" ..." if len(w) > n else "")


def _speaker(s: str | None) -> str:
    return re.sub(r"[:;“”]", "", s or "speaker not known").strip()


def assess_all(ctx: AnalystContext) -> tuple[list[tuple[dict, str, str, str]], object]:
    fin = load_fin(ctx)
    st = stock_type_for(ctx.lake, ctx.instrument_id, ctx.as_of)
    segs = load_segment_rows(ctx.lake, ctx.instrument_id, ctx.as_of, (fin.basis == "consolidated") if fin else True)
    out = []
    for p in load_promises(ctx.lake, ctx.instrument_id, ctx.as_of):
        status, text, src = assess(p, fin, segs, st.label == LENDER, ctx.as_of)
        out.append((p, status, text, src))
    return out, fin


def say_do(ctx: AnalystContext) -> AnalystReport:
    done, fin = assess_all(ctx)
    gaps = []
    parts = [f"Management say-do. {LABEL}"]
    if not done:
        gaps.append("earnings call transcripts: no verified promises loaded as of this date")
        parts.append(f"No verified promises from earnings call transcripts loaded as of {ctx.as_of}; not computed.")
        return _report(ctx, " ".join(parts), gaps, {}, [])
    counts = {s: 0 for s in STATUSES}
    for i, (p, status, text, _) in enumerate(done, 1):
        counts[status] += 1
        parts.append(f"Promise {i}, call {p['call_date']}, {_speaker(p['speaker'])}: “{short_quote(p['quote'])}”; claim: "
                     f"{claim_text(p)}; result: {text.replace(';', ',')}; status: {status}.")
    calls = len({p["call_date"] for p, *_ in done})
    parts.append(f"Say-do counts: met {counts['met']}, missed {counts['missed']}, not due yet {counts['not due yet']}, "
                 f"not checked {counts['not checked']} ({len(done)} promises from {calls} call"
                 f"{'s' if calls != 1 else ''}).")
    scored = counts["met"] + counts["missed"]
    feats = {}
    if scored >= MIN_SCORED:
        share = counts["met"] / scored
        feats["md_promises_met_share"] = share
        parts.append(f"Say-do score: met / (met + missed) = {counts['met']} / {scored} = {share:.1%}.")
    else:
        parts.append(f"Say-do score: too few checkable promises (met + missed = {scored}, needs {MIN_SCORED}).")
    nc = sorted({t for _, s, t, _ in done if s == "not checked"})
    if nc:
        gaps.append(f"say-do: {counts['not checked']} promise(s) not checked (metric, basis or period not loaded)")
    return _report(ctx, " ".join(parts), gaps, feats, sorted({p["call_date"] for p, *_ in done}))


def _report(ctx, finding, gaps, feats, call_dates) -> AnalystReport:
    for name, value in feats.items():
        ctx.store.put_feature(symbol=ctx.instrument_id, name=name, value=float(value), known_at=ctx.as_of,
                              origin="code", source=ID)
    ev = [Evidence(id=f"promises:{ctx.instrument_id}:{d}", source_type="filing", ref=f"promises/{ctx.instrument_id}/{d}",
                   as_of=d) for d in call_dates]
    return AnalystReport(analyst_id=ID, unit=UNIT, kind=AnalystKind.CODE, symbol=ctx.symbol, as_of=ctx.as_of,
                         finding=finding, views=neutral_views(), evidence=ev, could_not_check=gaps)
