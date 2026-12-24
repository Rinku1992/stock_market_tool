"""Data feed evaluation: DalalOS against our verified financials (owner's task, 16 Dec 2026). NOT part of the engine.

    python scripts/eval_feed.py            # uses saved replies in data/feed_eval/dalalos/, fetches only what is missing
    python scripts/eval_feed.py --refetch  # asks DalalOS again (costs REST credits)

For TCS, TITAN, M&MFIN and TMPV it pulls consolidated quarterly and half-year (six months, April to September)
figures from the DalalOS REST API and compares them line by line with the financials rows we stored from the filed
XBRL files (same consolidated basis, same period type). Our side of each line is the value from the filing that first
published it (earliest published_at); a vendor figure that only equals a later restated value is printed as such.

Rules fixed before the run (DECISIONS.md, "Data feed evaluation"):
- an amount matches when |vendor - ours| <= Rs 1 crore (1e7 rupees); EPS matches within Rs 0.01 a share;
- a line is compared only when both sides give it; "not given" lines are counted and printed, never matched;
- vendor fields map one to one; no definition is adjusted to make a line match (a line that would match on another
  definition is still a difference, with a note);
- a filing date matches when the vendor's filed_at and our published_at fall on the same day, India time;
- PASS = at least 99% of compared lines match AND every compared filing date matches.

The key is read from DALALOS_API_KEY (loaded from .env) and never printed. Every request goes through the site
register (smt.sources.site_guard). Raw replies are kept under data/ (not in git); DalalOS's terms allow local storage.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

IST = timezone(timedelta(hours=5, minutes=30))
CRORE = 1e7
EPS_TOL = 0.01
PASS_SHARE = 0.99
BASE = "https://mcp.dalalos.in/v1"
STOCKS = {"TCS": "INE467B01029", "TITAN": "INE280A01028", "M&MFIN": "INE774D01024", "TMPV": "INE155A01022"}
WINDOW = ("2025-07-01", "2026-12-31")  # covers every Q and H period we store for the four (Sep 2025 to Sep 2026)
CALLS = {"Q": "quarterly", "H": "half_yearly"}

# our line -> how to read it from a DalalOS period (None when the vendor does not give it)
PL_LINES = ("revenue", "other_income", "total_expenses", "finance_costs", "depreciation", "pbt", "tax", "net_profit",
            "eps_basic")
CF_LINES = ("cfo", "capex", "dividends_paid")
BS_LINES = ("borrowings", "cash")
GENERAL_BORROWINGS = ("borrowings_current", "borrowings_noncurrent")
LENDER_BORROWINGS = ("debt_securities", "borrowings_other_than_debt_securities", "subordinated_liabilities", "deposits")


def _num(x):
    return float(x) if isinstance(x, (int, float)) and not isinstance(x, bool) else None


def vendor_pl(p: dict, line: str):
    inc, cs = p.get("income") or {}, p.get("cost_structure") or {}
    if line == "tax":
        cur, dfr = _num(cs.get("current_tax")), _num(cs.get("deferred_tax"))
        return None if cur is None or dfr is None else cur + dfr
    field = {"revenue": "revenue_from_operations", "other_income": "other_income", "total_expenses": "total_expenses",
             "finance_costs": "interest_expense", "depreciation": "depreciation", "pbt": "pretax_income",
             "net_profit": "net_income", "eps_basic": "eps"}[line]
    return _num(inc.get(field))


def vendor_cf(p: dict, line: str):
    cf = p.get("cash_flow") or {}
    if line == "dividends_paid":
        hits = [k for k in cf if "dividend" in k.lower()]
        return _num(cf[hits[0]]) if len(hits) == 1 else None
    return _num(cf.get({"cfo": "operating_cash_flow", "capex": "capex"}[line]))


def vendor_bs(p: dict, line: str):
    bs = p.get("balance_sheet") or {}
    return _num(bs.get({"borrowings": "total_debt", "cash": "cash"}[line]))


def six_month_ytd(p: dict) -> bool:
    """Our H is six months to date from 1 April; a half-year period that is not that is not compared."""
    end = date.fromisoformat(p["period_end"])
    return p.get("period_start") == f"{end.year if end.month >= 4 else end.year - 1}-04-01" and p.get("months") == 6


def vendor_lines(replies: dict[str, dict]) -> tuple[dict, dict, dict]:
    """replies: {"Q": data, "H": data}. Returns values {(period_end, ptype, line): v}, filed {(period_end, ptype):
    (filed_at, first_available_at or None)} and notes {(period_end, ptype): text} for periods skipped."""
    values, filed, notes = {}, {}, {}
    for ptype, data in replies.items():
        for p in (data or {}).get("periods") or []:
            pe = p["period_end"]
            if p.get("statement_type") != "consolidated":
                notes[(pe, ptype)] = f"served {p.get('statement_type')}, not consolidated: not compared"
                continue
            if ptype == "H" and not six_month_ytd(p):
                notes[(pe, ptype)] = f"period {p.get('period_start')}..{pe} is not six months from 1 April"
                continue
            if p.get("filed_at"):
                avail = p.get("first_available_at")
                filed[(pe, ptype)] = (datetime.fromisoformat(p["filed_at"]),
                                      datetime.fromisoformat(avail.replace("Z", "+00:00")) if avail else None)
            for line in PL_LINES:
                values[(pe, ptype, line)] = vendor_pl(p, line)
            if ptype == "H":
                for line in CF_LINES:
                    values[(pe, ptype, line)] = vendor_cf(p, line)
            as_of = p.get("balance_sheet_as_of")
            if as_of and p.get("balance_sheet_available"):
                for line in BS_LINES:
                    v = vendor_bs(p, line)
                    key = (as_of, "I", line)
                    if key in values and values[key] is not None and v is not None and values[key] != v:
                        notes[(as_of, "I")] = f"vendor gives two {line} figures for {as_of}: {values[key]} and {v}"
                    if values.get(key) is None:
                        values[key] = v
    return values, filed, notes


def vendor_segments(replies: dict[str, dict]) -> dict:
    """{(period_end, ptype, item, name): v} for named segments; item revenue or result (as our segment_values)."""
    out = {}
    for ptype, data in replies.items():
        for p in (data or {}).get("periods") or []:
            if p.get("statement_type") != "consolidated" or (ptype == "H" and not six_month_ytd(p)):
                continue
            for s in p.get("segments") or []:
                if not s.get("name"):
                    out[(p["period_end"], ptype, "unnamed", s.get("segment_member") or "?")] = None
                    continue
                out[(p["period_end"], ptype, "revenue", s["name"])] = _num(s.get("segment_revenue"))
                out[(p["period_end"], ptype, "result", s["name"])] = _num(s.get("segment_profit_before_tax_and_finance_costs"))
    return out


def our_lines(rows: list[dict], lender: bool) -> tuple[dict, dict, dict]:
    """rows: consolidated financials rows (period_end, period_type, line_item, value, published_at).
    Returns first-filed values, latest values {(period_end iso, ptype, line): v} and first published_at per period."""
    first, latest, pub = {}, {}, {}
    for r in sorted(rows, key=lambda r: r["published_at"]):
        key = (r["period_end"].isoformat(), r["period_type"], r["line_item"])
        first.setdefault(key, r["value"])
        latest[key] = r["value"]
        pkey = key[:2]
        if r["period_type"] in ("Q", "H") and pkey not in pub:
            pub[pkey] = r["published_at"]
    for src in (first, latest):
        parts = LENDER_BORROWINGS if lender else GENERAL_BORROWINGS
        for pe in {k[0] for k in src if k[1] == "I"}:
            got = [src.get((pe, "I", p)) for p in parts]
            if all(v is not None for v in got):  # missing is never zero: no sum from part of the lines
                src[(pe, "I", "borrowings")] = sum(got)
    return first, latest, pub


def tolerance(line: str) -> float:
    return EPS_TOL if line == "eps_basic" else CRORE


def compare(vendor: dict, first: dict, latest: dict, lines: dict[str, tuple[str, ...]]) -> dict:
    """Line by line. lines: {ptype: our lines}. Only keys where we hold a value are looked at."""
    res = {"compared": 0, "matched": 0, "diffs": [], "vendor_missing": [], "restated_match": 0}
    for key, ours in sorted(first.items()):
        pe, ptype, line = key
        if line not in lines.get(ptype, ()) or ours is None:
            continue
        v = vendor.get(key)
        if v is None:
            res["vendor_missing"].append(key)
            continue
        res["compared"] += 1
        tol = tolerance(line)
        if abs(v - ours) <= tol:
            res["matched"] += 1
            continue
        note = ""
        if latest.get(key) is not None and abs(v - latest[key]) <= tol:
            note = f"equals our later restated value {latest[key]:,.0f}"
        res["diffs"].append((key, ours, v, note))
    return res


def compare_segments(vseg: dict, oseg: dict) -> dict:
    res = {"compared": 0, "matched": 0, "diffs": [], "vendor_missing": [], "unnamed": 0}
    periods = {(k[0], k[1]) for k in oseg}
    res["unnamed"] = sum(1 for k in vseg if k[2] == "unnamed" and (k[0], k[1]) in periods)
    for key, ours in sorted(oseg.items()):
        v = vseg.get(key)
        if v is None:
            res["vendor_missing"].append(key)
            continue
        res["compared"] += 1
        if abs(v - ours) <= CRORE:
            res["matched"] += 1
        else:
            res["diffs"].append((key, ours, v, ""))
    return res


def compare_filed(vfiled: dict, ours_pub: dict) -> list[tuple]:
    """[(period_end, ptype, our published_at, vendor filed_at, same IST day, vendor first_available_at)] for every
    period we hold; a period the vendor does not give counts as not matching."""
    out = []
    for key, ours in sorted(ours_pub.items()):
        v, avail = vfiled.get(key, (None, None))
        same = v is not None and ours.astimezone(IST).date() == v.astimezone(IST).date()
        out.append((*key, ours, v, same, avail))
    return out


def verdict(compared: int, matched: int, dates: list[tuple]) -> str:
    if compared == 0 or not dates:
        return "FAIL (nothing compared)"
    share = matched / compared
    dates_ok = all(d[4] for d in dates)
    ok = share >= PASS_SHARE and dates_ok
    return (f"{'PASS' if ok else 'FAIL'}: {matched}/{compared} lines match ({share:.1%}, rule >= {PASS_SHARE:.0%}); "
            f"filing dates {sum(d[4] for d in dates)}/{len(dates)} match")


# ---------------------------------------------------------------- I/O (not unit tested: network and lake)

def fetch(isin: str, ptype: str, raw_dir: Path, refetch: bool) -> dict:
    path = raw_dir / f"{isin}_{CALLS[ptype]}.json"
    if path.exists() and not refetch:
        return json.loads(path.read_text())
    import httpx
    from dotenv import load_dotenv
    from smt.sources.site_guard import before_fetch, check_response

    load_dotenv(Path(__file__).resolve().parents[1] / ".env")
    key = os.environ.get("DALALOS_API_KEY")
    if not key:
        sys.exit("DALALOS_API_KEY is not set in .env")
    url = f"{BASE}/stocks/{isin}/financials"
    params = {"period_type": CALLS[ptype], "statement_type": "consolidated", "from_date": WINDOW[0],
              "to_date": WINDOW[1], "detail": "statements", "limit": 8}
    headers = before_fetch(url) | {"Authorization": f"Bearer {key}"}
    r = httpx.get(url, params=params, headers=headers, timeout=60)
    if r.status_code != 200:
        print(f"DalalOS HTTP {r.status_code} for {isin} {CALLS[ptype]}: {r.text[:800].replace(key, '<key>')}")
        check_response(url, r.status_code, "")  # a login, payment, block or rate-limit status raises SiteBlocked: stop
        sys.exit(1)
    raw_dir.mkdir(parents=True, exist_ok=True)
    path.write_bytes(r.content)
    return r.json()


def load_ours(isin: str):
    from smt.data.lake import Lake

    lake = Lake(os.environ.get("SMT_LAKE_PATH", "data/lake"))
    rows = lake.query(
        f"""SELECT period_end, period_type, line_item, value, epoch(published_at) FROM {lake.read_sql('financials')}
            WHERE instrument_id = ? AND consolidated AND period_type IN ('Q', 'H', 'I')""", [isin])
    fin = [{"period_end": r[0], "period_type": r[1], "line_item": r[2], "value": r[3],
            "published_at": datetime.fromtimestamp(r[4], timezone.utc)} for r in rows]
    seg = {}
    if lake.has("segment_values"):
        for r in lake.query(
                f"""SELECT period_end, period_type, item, segment_name, value FROM (
                        SELECT *, row_number() OVER (PARTITION BY period_end, period_type, item, segment_name
                                                     ORDER BY published_at) rn
                        FROM {lake.read_sql('segment_values')}
                        WHERE instrument_id = ? AND consolidated AND reconciled AND line_kind = 'segment'
                          AND item IN ('revenue', 'result') AND period_type IN ('Q', 'H')) WHERE rn = 1""", [isin]):
            seg[(r[0].isoformat(), r[1], r[2], r[3])] = r[4]
    return fin, seg


def cr(v):
    return f"{v / CRORE:,.2f} cr"


def fmt(line, v):
    return f"{v:.2f}" if line == "eps_basic" else cr(v)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--refetch", action="store_true", help="ask DalalOS again (costs credits)")
    ap.add_argument("--raw-dir", default="data/feed_eval/dalalos")
    a = ap.parse_args(argv)
    from dotenv import load_dotenv

    load_dotenv(Path(__file__).resolve().parents[1] / ".env")  # lake path; the key is read only inside fetch
    raw_dir = Path(a.raw_dir)
    lines = {"Q": PL_LINES, "H": PL_LINES + CF_LINES, "I": BS_LINES}
    total = {"compared": 0, "matched": 0}
    all_dates = []
    for sym, isin in STOCKS.items():
        replies = {pt: fetch(isin, pt, raw_dir, a.refetch)["data"] for pt in CALLS}
        served = replies["Q"].get("nse_symbol")
        fin, oseg = load_ours(isin)
        lender = any(r["line_item"] == "debt_securities" for r in fin)  # our lender taxonomy lines (M&MFIN)
        first, latest, pub = our_lines(fin, lender)
        vals, vfiled, notes = vendor_lines(replies)
        res = compare(vals, first, latest, lines)
        sres = compare_segments(vendor_segments(replies), oseg)
        dates = compare_filed(vfiled, pub)
        print(f"\n=== {sym} ({isin}; DalalOS symbol {served}, company_type {replies['Q'].get('company_type')}) ===")
        print(f"Lines compared {res['compared']}, match within Rs 1 crore (EPS Rs 0.01): {res['matched']}")
        for (pe, pt, line), ours, v, note in res["diffs"]:
            print(f"  DIFF {pe} {pt} {line}: ours {fmt(line, ours)}, DalalOS {fmt(line, v)}, "
                  f"gap {fmt(line, v - ours)}{'  (' + note + ')' if note else ''}")
        if res["vendor_missing"]:
            print(f"  Not given by DalalOS ({len(res['vendor_missing'])}): "
                  + ", ".join(f"{pe} {pt} {ln}" for pe, pt, ln in res["vendor_missing"]))
        print(f"Segments compared {sres['compared']}, match: {sres['matched']}; DalalOS segments with no name: "
              f"{sres['unnamed']}")
        for (pe, pt, item, name), ours, v, _ in sres["diffs"]:
            print(f"  DIFF {pe} {pt} segment {item} '{name}': ours {cr(ours)}, DalalOS {cr(v)}, gap {cr(v - ours)}")
        if sres["vendor_missing"]:
            print(f"  Segment lines not given by DalalOS ({len(sres['vendor_missing'])}): "
                  + ", ".join(f"{pe} {pt} {it} '{nm}'" for pe, pt, it, nm in sres["vendor_missing"]))
        for k, n in sorted(notes.items()):
            print(f"  Note {k[0]} {k[1]}: {n}")
        print("Filing dates (ours published_at vs DalalOS filed_at, India time; first_available_at: meaning not "
              "verified, older periods carry re-parse dates):")
        for pe, pt, ours, v, ok, avail in dates:
            vs = v.astimezone(IST).strftime("%Y-%m-%d %H:%M") if v else "not given"
            lag = f"; DalalOS first_available_at {avail.astimezone(IST):%Y-%m-%d} (+{(avail - v).days} days)" \
                if avail and v else ""
            print(f"  {pe} {pt}: ours {ours.astimezone(IST):%Y-%m-%d %H:%M}, DalalOS {vs}  "
                  f"{'same day' if ok else 'DIFFERENT'}{lag}")
        total["compared"] += res["compared"] + sres["compared"]
        total["matched"] += res["matched"] + sres["matched"]
        all_dates += dates
    print("\n=== DalalOS ===")
    print(verdict(total["compared"], total["matched"], all_dates))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
