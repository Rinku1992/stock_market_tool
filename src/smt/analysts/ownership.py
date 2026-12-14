"""ownership (market activity and ownership desk): shareholding pattern and promoter pledge. Code only, facts, not
signals: views neutral, weight 0.

Input: the shareholding dataset (v2; SEBI LODR Reg 31 pattern, one row per group and quarter; smt.sources.shp_xbrl),
as known on as_of (published_at <= as_of's market close; published_at = end of the filing day). Only quarters whose
groups add up to 100% +/- 0.1 point are used. Rules (DECISIONS.md, 12 Dec 2026):
- Latest % by group: promoter and promoter group, FPI, mutual funds, other domestic institutions, retail and others.
- Change in points against the previous stored quarter and against the quarter a year earlier (the same quarter end a
  year before; when it is not stored: "not available"). Fewer than 2 quarters: "change not available: needs 2
  quarters".
- Pledge = pledged or encumbered promoter shares / promoter shares; its change in points against the previous quarter.
- Total shares and their change between quarters; a change above 20% is noted as a likely bonus or split, and then
  the changes in % are still shown (a % is not changed by a bonus) but marked.
- Check lines (starting values in assumptions/ownership_limits.json): pledge above 10% of promoter holding; pledge up
  5 points or more in a quarter; promoter holding down 2 points or more in a year.
- No promoter group (widely held): said, and no promoter or pledge Check.
- Features: own_promoter_pct, own_promoter_chg_1y, own_pledge_pct, own_fpi_chg_1y, own_mf_chg_1y (fractions; changes in
  points as fractions). No weight.
"""

import json
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from smt.analysts.base import AnalystContext, LimitBook
from smt.data.financials import market_close_utc
from smt.schema import AnalystKind, AnalystReport, Evidence, neutral_views

ID = "ownership"
UNIT = "market_activity"
SETTINGS = Path(__file__).resolve().parents[1] / "assumptions" / "ownership_limits.json"
GROUPS = ("promoter", "fpi", "mf", "other_dii", "retail_other")
NAMES = {"promoter": "promoter and promoter group", "fpi": "FPI", "mf": "mutual funds",
         "other_dii": "other domestic institutions", "retail_other": "retail and others"}
LABEL = "Ownership: facts, not signals (shareholding pattern, SEBI LODR Reg 31; no weight)."


def load_limits() -> dict:
    return json.loads(SETTINGS.read_text())


def load_shareholding(lake, instrument_id: str | None, as_of: date) -> list[dict]:
    """Latest version of each (quarter, group) row known at as_of's market close."""
    if lake is None or not instrument_id or not lake.has("shareholding"):
        return []
    cols = ["period_end", "holder_category", "shares", "pct", "filed_pct", "pledged_shares", "quarter_ok", "check_note",
            "doc_id", "source"]
    # one file per quarter: the latest filing known at as_of, all its rows and no row from an older filing (a revised
    # pattern that drops a group must not be mixed with the old one)
    rows = lake.query(
        f"""WITH known AS (SELECT * FROM {lake.read_sql('shareholding')} WHERE instrument_id = ? AND published_at <= ?),
                 latest AS (SELECT period_end, arg_max(doc_id, epoch(published_at) * 1e6 + epoch(ingested_at)) AS doc
                            FROM known GROUP BY period_end)
            SELECT {', '.join('k.' + c for c in cols)}, epoch(k.published_at) FROM known k
            JOIN latest l ON k.period_end = l.period_end AND k.doc_id = l.doc
            QUALIFY row_number() OVER (PARTITION BY k.period_end, k.holder_category
                                       ORDER BY k.published_at DESC, k.ingested_at DESC) = 1
            ORDER BY k.period_end""", [instrument_id, market_close_utc(as_of)])
    out = []
    for r in rows:
        d = dict(zip(cols, r[:-1]))
        d["filed"] = datetime.fromtimestamp(r[-1], timezone(timedelta(hours=5, minutes=30))).date()  # filing day, IST
        out.append(d)
    return out


def quarters(rows: list[dict]) -> tuple[dict[date, dict[str, dict]], list[str]]:
    """{quarter end: {group: row}} for usable quarters, and lines for quarters not used."""
    by: dict[date, dict[str, dict]] = {}
    for r in rows:
        by.setdefault(r["period_end"], {})[r["holder_category"]] = r
    good, skipped = {}, []
    for q, g in sorted(by.items()):
        any_row = next(iter(g.values()))
        if all(r["quarter_ok"] for r in g.values()) and "total" in g:
            good[q] = g
        else:
            skipped.append(f"Quarter to {q} not used: {any_row['check_note'] or 'sum check failed'}.")
    return good, skipped, set(by)


def _pct(g: dict, k: str) -> float | None:
    r = g.get(k)
    return None if r is None else r["pct"] / 100


def _pledge(g: dict) -> float | None:
    r = g.get("promoter")
    if r is None or not r["shares"] or r["pledged_shares"] is None:
        return None
    return r["pledged_shares"] / r["shares"]


def _prev_quarter(q: date) -> date:
    from smt.analysts.valuation import _month_end

    return _month_end(q.year, q.month - 3)


def _pts(x: float) -> str:
    return f"{x * 100:+.1f} points"


def ownership(ctx: AnalystContext) -> AnalystReport:
    settings = load_limits()
    lim, book = settings["limits"], LimitBook(settings, SETTINGS)
    good, skipped, stored = quarters(load_shareholding(ctx.lake, ctx.instrument_id, ctx.as_of))
    parts, gaps, feats, checks = [LABEL], [], {}, []
    parts += skipped
    if not good:
        gaps.append("shareholding: no shareholding pattern loaded as of this date")
        parts.append(f"No usable shareholding pattern loaded as of {ctx.as_of}; not computed.")
        return _report(ctx, parts, gaps, feats, [])
    qs = sorted(good)
    q = qs[-1]
    cur = good[q]
    held = "promoter" in cur and cur["promoter"]["shares"] > 0
    parts.append(f"Quarter to {q} (filed {cur['total']['filed']}): " + "; ".join(
        f"{NAMES[k]} {cur[k]['pct']:.2f}%" for k in GROUPS if k in cur) + f". Total shares {cur['total']['shares']:,.0f}.")
    if not held:
        parts.append("Widely held: no promoter group in the filing; no promoter or pledge Checks.")
    else:
        feats["own_promoter_pct"] = _pct(cur, "promoter")
    pl = _pledge(cur) if held else None
    if held:
        if pl is None:
            parts.append("Pledged or encumbered promoter shares: not filed.")
            gaps.append("ownership: pledged promoter shares not filed")
        else:
            feats["own_pledge_pct"] = pl
            parts.append(f"Pledged or encumbered: {pl:.2%} of promoter holding (pledged shares "
                         f"{cur['promoter']['pledged_shares']:,.0f} / promoter shares {cur['promoter']['shares']:,.0f}).")
            text = f"Check: pledge {pl:.1%} of promoter holding is above the limit of {lim['pledge_share_max']:.0%}."
            if book.check("pledge_share_max", "Pledge / promoter holding", pl, "above", "pct",
                          pl > lim["pledge_share_max"], text):
                checks.append(text)
    if len(qs) < 2:
        parts.append("Change not available: needs 2 quarters.")
        gaps.append("ownership: change not available, needs 2 quarters")
    else:
        p = qs[-2]
        prev = good[p]
        jump = cur["total"]["shares"] / prev["total"]["shares"] - 1
        note = (" (likely a bonus or split: the % changes compare holdings before and after it)"
                if abs(jump) > lim["share_jump"] else "")
        parts.append(f"Total shares {cur['total']['shares']:,.0f} on {q} against {prev['total']['shares']:,.0f} on {p}: "
                     f"{jump:+.2%}{note}.")
        parts.append(f"Change against the quarter to {p}: " + "; ".join(
            f"{NAMES[k]} {_pts(_pct(cur, k) - _pct(prev, k))}" for k in GROUPS if k in cur and k in prev) + ".")
        if held and pl is not None:
            pp = _pledge(prev)
            if pp is None:
                parts.append(f"Pledge change: not available (pledge not filed for {p}).")
            else:
                rise = round((pl - pp) * 100, 1)  # in points, rounded as printed (0.15 - 0.10 is 4.999... in floats)
                parts.append(f"Pledge change against {p}: {_pts(pl - pp)} of promoter holding.")
                if p != _prev_quarter(q):
                    parts.append(f"{p} is not the quarter before {q}: no per-quarter pledge Check.")
                else:
                    text = (f"Check: pledge rose {_pts(pl - pp)} of promoter holding in a quarter (limit "
                            f"{lim['pledge_rise_quarter_points'] * 100:.0f} points).")
                    # fires at or above the limit, on points rounded as printed
                    if book.check("pledge_rise_quarter_points", f"Pledge change against {p}", pl - pp, "above",
                                  "points", rise >= round(lim["pledge_rise_quarter_points"] * 100, 1), text):
                        checks.append(text)
    ya = date(q.year - 1, q.month, q.day)
    if len(qs) >= 2:
        if ya not in good:
            why = "is stored but not used (sum check failed)" if ya in stored else "is not loaded"
            parts.append(f"Change against a year earlier: not available (the quarter to {ya} {why}).")
            gaps.append(f"ownership: shareholding for {ya} not loaded")
        else:
            old = good[ya]
            parts.append(f"Change against the quarter to {ya} (a year earlier): " + "; ".join(
                f"{NAMES[k]} {_pts(_pct(cur, k) - _pct(old, k))}" for k in GROUPS if k in cur and k in old) + ".")
            for k, f in (("fpi", "own_fpi_chg_1y"), ("mf", "own_mf_chg_1y")):
                if k in cur and k in old:
                    feats[f] = _pct(cur, k) - _pct(old, k)
            if held and "promoter" in old:
                ch = _pct(cur, "promoter") - _pct(old, "promoter")
                feats["own_promoter_chg_1y"] = ch
                text = (f"Check: promoter holding fell {_pts(ch)} in a year (limit "
                        f"{lim['promoter_fall_year_points'] * 100:.0f} points).")
                if book.check("promoter_fall_year_points", f"Promoter holding fall since {ya}", -ch, "above", "points",
                              round(-ch * 100, 1) >= round(lim["promoter_fall_year_points"] * 100, 1), text):
                    checks.append(text)
    parts += checks
    return book.attach(_report(ctx, parts, gaps, feats, [(q, cur["total"]["filed"])]))


def _report(ctx, parts, gaps, feats, used) -> AnalystReport:
    for name, value in feats.items():
        if value is not None:
            ctx.store.put_feature(symbol=ctx.instrument_id, name=name, value=float(value), known_at=ctx.as_of,
                                  origin="code", source=ID)
    ev = [Evidence(id=f"shareholding:{ctx.instrument_id}:{q}", source_type="filing",
                   ref=f"shareholding/{ctx.instrument_id}/{q}", as_of=min(filed, ctx.as_of)) for q, filed in used]
    return AnalystReport(analyst_id=ID, unit=UNIT, kind=AnalystKind.CODE, symbol=ctx.symbol, as_of=ctx.as_of,
                         finding=" ".join(parts), views=neutral_views(), evidence=ev, could_not_check=gaps)
