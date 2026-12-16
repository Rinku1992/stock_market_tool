"""Sentinel (System unit): what changed for each holding since its last stored run. Code only, no LLM.

    python -m smt.sentinel [--as-of DATE]

On demand only: no schedule, no notifications. For every holding in the lake (no Kite call), run the engine as of DATE
and compare with the last stored run of the same stock before DATE (the newer of a sentinel run and a recorded call
day; on the same day the sentinel run, which holds more). Alerts, each with both values and both dates:

- a Check line fired now that was not fired before; a Check that cleared;
- a limit test newly within 10% of its limit (the committees' near_share); a near-limit item 2 points or more closer;
- a call change on any horizon;
- a portfolio limit newly breached or cleared (single stock, sector, top five; position_size's limit tests);
- a stock refused now that was not before (with the reason).

No earlier run: "baseline recorded", never "no change". A different code version between the two runs is said on
every alert line. The holding's latest thesis (smt.thesis) is shown beside its alerts.

Stale prices: if the engine refuses on price age (data office price grade C with a stored close, or a call blocked
because the latest close is too old), the run stops with the reason and the latest close date, and nothing is stored
or written. Otherwise the run is stored in "sentinel_runs" (any time of day) and also in "calls" when record.py's rules
allow it (today after the close, committed code, current prices).
"""

import argparse
import html
import json
import os
import re
import sys
from dataclasses import asdict, dataclass, field
from datetime import date, datetime, timezone
from pathlib import Path

from smt.calls import (IST, CallRecord, RecordRefused, call_rows, check_committed, check_record_time, code_version,
                       recorded_ids, stale_prices)
from smt.committees import CHECK_LINE, distance, fmt, load_map
from smt.data.adapter import ingest
from smt.data.lake import Lake
from smt.schema import AnalystReport, DataGrade, LimitTest

UTC = timezone.utc
CLOSER_POINTS = 2.0  # a near-limit item that moved this many points (of distance to its limit) closer
PORTFOLIO = "position_size"  # its limit tests are the portfolio limits
NO_THESIS = "no thesis written"
_NUM = re.compile(r"[-+]?\d[\d,]*(?:\.\d+)?")


class SentinelStopped(RuntimeError):
    """Prices are too old for the engine: nothing was stored. The message gives the reason and the latest close."""


# ---------------------------------------------------------------- what one run holds

@dataclass
class Snapshot:
    as_of: date
    code_version: str
    source: str  # "sentinel" (a sentinel run) or "calls" (a recorded call day)
    recorded_at: datetime | None = None
    calls: dict[str, str] = field(default_factory=dict)  # horizon -> consider / avoid / no_call
    checks: list[tuple[str, str]] = field(default_factory=list)  # (analyst, Check line)
    tests: list[dict] = field(default_factory=list)  # LimitTest fields + "analyst"
    refused_reason: str | None = None
    committees: list[dict] = field(default_factory=list)
    tests_stored: bool = True  # False for a calls day recorded before limit tests existed (13 Nov 2026)

    def to_json(self) -> str:
        return json.dumps({"calls": self.calls, "checks": [list(c) for c in self.checks], "tests": self.tests,
                           "committees": self.committees}, sort_keys=True, default=str)


def _from_reports(reports: list[AnalystReport]) -> tuple[list[tuple[str, str]], list[dict]]:
    checks, tests = [], []
    for r in reports:
        for line in dict.fromkeys(m.group(0) for m in CHECK_LINE.finditer(r.finding)):
            checks.append((r.analyst_id, line))
        tests += [{"analyst": r.analyst_id, **t.model_dump()} for t in r.limit_tests]
    return checks, tests


def snapshot_of(state: dict, version: str, recorded_at: datetime | None = None) -> Snapshot:
    """What a finished engine run said (state from smt.graph.run)."""
    v = state["verdict"]
    s = Snapshot(state["as_of"], version, "sentinel", recorded_at, refused_reason=v.refused_reason)
    if v.refused_reason:
        return s
    s.calls = {h.horizon.value: h.call.value for h in v.horizons}
    s.checks, s.tests = _from_reports(state.get("reports", []))
    if v.horizons:
        from smt.committees import committees
        s.committees = [asdict(c) for c in committees(state)]
    return s


def _sentinel_prev(lake: Lake, iid: str, as_of: date) -> Snapshot | None:
    if not lake.has("sentinel_runs"):
        return None
    got = lake.query(f"SELECT as_of, code_version, refused_reason, snapshot_json, epoch(published_at) "
                     f"FROM {lake.read_sql('sentinel_runs')} WHERE instrument_id = ? AND as_of < ? "
                     "ORDER BY as_of DESC, published_at DESC LIMIT 1", [iid, as_of])
    if not got:
        return None
    d, ver, refused, js, at = got[0]
    j = json.loads(js)
    return Snapshot(d, ver, "sentinel", datetime.fromtimestamp(at, UTC), j["calls"], [tuple(c) for c in j["checks"]],
                    j["tests"], refused, j.get("committees", []))


def _calls_prev(lake: Lake, iid: str, as_of: date) -> Snapshot | None:
    if not lake.has("calls"):
        return None
    src = lake.read_sql("calls")
    rows = lake.query(f"SELECT as_of, source_kind, source_id, horizon, call, code_version, report_json, "
                      f"epoch(published_at) FROM {src} WHERE instrument_id = ? AND as_of = "
                      f"(SELECT max(as_of) FROM {src} WHERE instrument_id = ? AND as_of < ?) "
                      "ORDER BY source_kind, source_id, horizon", [iid, iid, as_of])
    if not rows:
        return None
    s = Snapshot(rows[0][0], rows[0][5], "calls", datetime.fromtimestamp(max(r[7] for r in rows), UTC))
    reports, stored = {}, False
    for _, kind, sid, h, call, _, js, _ in rows:
        if kind == "verdict":
            s.calls[h] = call
        elif kind == "analyst" and sid not in reports:
            reports[sid] = AnalystReport.model_validate_json(js)
            stored = stored or "limit_tests" in json.loads(js)
    s.checks, s.tests = _from_reports(list(reports.values()))
    s.tests_stored = stored
    return s


def previous(lake: Lake, iid: str, as_of: date) -> Snapshot | None:
    """The last stored run of this stock before as_of: the later date wins; on the same date the sentinel run."""
    a, b = _sentinel_prev(lake, iid, as_of), _calls_prev(lake, iid, as_of)
    if a is None or b is None:
        return a or b
    return a if a.as_of >= b.as_of else b


# ---------------------------------------------------------------- comparing two runs

def _tkey(t: dict) -> tuple:
    return (t["analyst"], t["name"], t["label"])


def _val(t: dict) -> str:
    return fmt(t["value"], t["unit"])


def _lim(t: dict) -> str:
    return fmt(t["limit"], t["unit"], signed=False)


def _dist(t: dict) -> float | None:
    return distance(LimitTest(**{k: v for k, v in t.items() if k != "analyst"}))


def _ckey(analyst: str, line: str, tests: list[dict], by_test: bool) -> tuple:
    """A Check line with a limit test is matched by its test (the figure may move); any other by its words with the
    numbers masked. by_test is False when either run has no stored limit tests: then every line goes by its words, on
    both sides, so the same Check is never both fired and cleared."""
    t = next((t for t in tests if t["analyst"] == analyst and t.get("check") == line), None) if by_test else None
    return ("test",) + _tkey(t) if t else ("line", analyst, _NUM.sub("#", line))


def _tenths(x: float) -> int:
    """A share in tenths of a point, as printed with one decimal (12 Dec 2026 lesson: compare what is printed)."""
    return round(x * 1000)


def _near(t: dict | None, share: float) -> float | None:
    d = _dist(t) if t else None
    return d if d is not None and _tenths(d) <= _tenths(share) else None


def _group(checks: list[tuple[str, str]], tests: list[dict], by_test: bool) -> dict[tuple, list[tuple[str, str]]]:
    out: dict[tuple, list[tuple[str, str]]] = {}
    for a, x in checks:
        out.setdefault(_ckey(a, x, tests, by_test), []).append((a, x))
    return out


def _extra(mine: list[tuple[str, str]], other: list[tuple[str, str]]) -> list[tuple[str, str]]:
    """Lines of one key on one run beyond the count on the other run (exact words matched first)."""
    if len(mine) <= len(other):
        return []
    rest = [m for m in mine if m not in other]
    return (rest + [m for m in mine if m in other])[:len(mine) - len(other)]


def compare(prev: Snapshot, now: Snapshot, share: float) -> list[str]:
    """Alert lines for one holding (the portfolio limits are compared apart, in portfolio_alerts)."""
    d1, d2 = prev.as_of, now.as_of
    if now.refused_reason and not prev.refused_reason:
        return [f"Refused now: {now.refused_reason} ({d2}); before: not refused ({d1})"]
    if prev.refused_reason and not now.refused_reason:  # nothing was checked on that run: nothing to compare
        return [f"No longer refused ({d2}); before: refused: {prev.refused_reason} ({d1}); the earlier run checked "
                "nothing, so Checks, limits and calls are not compared"]
    if now.refused_reason:
        return []
    out = []
    for h, c in now.calls.items():
        p = prev.calls.get(h)
        if p is not None and p != c:
            out.append(f"Call changed, {h}: {c.replace('_', ' ')} ({d2}); before: {p.replace('_', ' ')} ({d1})")
    by_test = prev.tests_stored and now.tests_stored
    nt = [t for t in now.tests if t["analyst"] != PORTFOLIO]
    pt = [t for t in prev.tests if t["analyst"] != PORTFOLIO]
    nk = {_tkey(t): t for t in nt}
    pk = {_tkey(t): t for t in pt}
    nc, pc = _group(now.checks, nt, by_test), _group(prev.checks, pt, by_test)
    for k, lines in nc.items():
        for a, line in _extra(lines, pc.get(k, [])):
            t, b = (nk.get(k[1:]), pk.get(k[1:])) if k[0] == "test" else (None, None)
            now_v = f"{_val(t)} against limit {_lim(t)}" if t else "fired"
            before = f"{_val(b)}, not fired" if b else "not fired"
            out.append(f"Check fired: {a}: {line} Now {now_v} ({d2}); before: {before} ({d1})")
    for k, lines in pc.items():
        for a, line in _extra(lines, nc.get(k, [])):
            b, t = (pk.get(k[1:]), nk.get(k[1:])) if k[0] == "test" else (None, None)
            before = f"{_val(b)} against limit {_lim(b)}" if b else "fired"
            now_v = (f"{_val(t)}, not fired" if t else "not tested on this run") if k[0] == "test" else "no such Check line"
            out.append(f"Check cleared: {a}: {line} Now {now_v} ({d2}); before: {before} ({d1})")
    if by_test:
        out += _near_alerts(nk, pk, d1, d2, share)
    return out


def _near_alerts(nk: dict, pk: dict, d1: date, d2: date, share: float) -> list[str]:
    out = []
    for k, t in nk.items():
        dn = _near(t, share)
        if dn is None:
            continue
        b = pk.get(k)
        db = _dist(b) if b else None
        head = f"{t['analyst']}: {t['label']} {_val(t)} against limit {_lim(t)}, {dn:.1%} from it ({d2})"
        if b is None:
            out.append(f"Near a limit, new: {head}; before: not tested ({d1})")
        elif b["fired"]:
            continue  # the cleared Check says it
        elif db is None or _tenths(db) > _tenths(share):
            out.append(f"Near a limit, new: {head}; before: {_val(b)}, {db:.1%} from it ({d1})" if db is not None
                       else f"Near a limit, new: {head}; before: {_val(b)} ({d1})")
        elif _tenths(db) - _tenths(dn) >= round(CLOSER_POINTS * 10):
            out.append(f"Near a limit, {(_tenths(db) - _tenths(dn)) / 10:.1f} points closer: {head}; before: "
                       f"{_val(b)}, {db:.1%} from it ({d1})")
    return out


def comparable(n: Snapshot, p: Snapshot | None) -> bool:
    """Both runs checked the stock and stored limit tests (else its portfolio limits are not compared)."""
    return p is not None and not n.refused_reason and not p.refused_reason and n.tests_stored and p.tests_stored


def portfolio_alerts(pairs: list[tuple[Snapshot, Snapshot | None]], share: float) -> list[str]:
    """Portfolio limits (position_size's limit tests), once each, from the holdings whose two runs are comparable:
    breached or cleared, and near-limit moves."""
    now, prev = {}, {}
    for n, p in pairs:
        if not comparable(n, p):
            continue
        for t in n.tests:
            if t["analyst"] == PORTFOLIO:
                now.setdefault(_tkey(t), (t, n.as_of))
        for t in p.tests:
            if t["analyst"] == PORTFOLIO:
                prev.setdefault(_tkey(t), (t, p.as_of))
    out = []
    for k, (t, d2) in now.items():
        if k not in prev:
            continue  # a limit first tested on this run (a new holding or a new sector): no earlier value
        b, d1 = prev[k]
        if t["fired"] and not b["fired"]:
            out.append(f"Limit breached: {t['label']} {_val(t)} against limit {_lim(t)} ({d2}); before: {_val(b)} ({d1})")
        elif b["fired"] and not t["fired"]:
            out.append(f"Limit cleared: {t['label']} {_val(t)} against limit {_lim(t)} ({d2}); before: {_val(b)} ({d1})")
        else:
            out += _near_alerts({k: t}, {k: b}, d1, d2, share)
    for k, (b, d1) in prev.items():
        if k not in now and b["fired"]:
            out.append(f"Limit cleared: {b['label']} not tested on this run (no longer held, or its sector changed); "
                       f"before: {_val(b)} against limit {_lim(b)} ({d1})")
    return out


def not_compared(pairs: list[tuple[Snapshot, Snapshot | None]]) -> list[str]:
    """Why some portfolio limits were left out, in words."""
    old = sorted({str(p.as_of) for n, p in pairs if p is not None and not p.tests_stored})
    out = []
    if old:
        out.append(f"limit tests were not stored on the earlier run of {', '.join(old)} (recorded before 14 Dec 2026): "
                   "near-limit items and portfolio limits are not compared for those holdings; Checks are matched by "
                   "their words")
    return out


# ---------------------------------------------------------------- the run

@dataclass
class HoldingResult:
    symbol: str
    iid: str
    now: Snapshot
    prev: Snapshot | None
    alerts: list[str]
    thesis: str
    note: str = ""


@dataclass
class SentinelRun:
    as_of: date
    ran_at: datetime
    version: str
    holdings: list[HoldingResult]
    portfolio: list[str]
    stored: str  # what was stored, in words
    calls_note: str


def _version_note(prev: Snapshot, now: Snapshot) -> str:
    if prev.code_version == now.code_version:
        return ""
    return (f" [code version differs: {prev.code_version[:7]}{'-dirty' if prev.code_version.endswith('-dirty') else ''}"
            f" on {prev.as_of}, {now.code_version[:7]}{'-dirty' if now.code_version.endswith('-dirty') else ''} "
            f"on {now.as_of}]")


def _thesis(lake: Lake, iid: str, as_of: date) -> str:
    from smt.analysts.portfolio import latest_thesis

    got = latest_thesis(lake, iid, as_of)
    if got is None:
        return NO_THESIS
    text, when = got
    # the owner's own words, in curly quotes like a filing quote (check_words leaves them out)
    text = text.replace("“", "'").replace("”", "'")
    return f"recorded {when:%Y-%m-%d}: “{text}”"


def stale_reason(state: dict, lake: Lake, iid: str) -> tuple[str, str, date] | None:
    """(symbol, the engine's reason, latest stored close) when it refused on price age, else None. A stock with no stored price at all is
    not stale: it is an ordinary refusal."""
    from smt.data.prices import load_bars

    v = state["verdict"]
    why = None
    if v.refused_reason and v.price_grade == DataGrade.C:
        why = v.refused_reason
    else:
        why = next((r for h in v.horizons for r in h.reasons if r.startswith("price: latest stored close")), None)
    if why is None:
        return None
    bars = load_bars(lake, iid, state["as_of"]) if iid else []
    if not bars:
        return None
    return state["symbol"], why, bars[-1].d


def _close(lake: Lake, iid: str, as_of: date) -> float:
    from smt.data.prices import load_bars

    return load_bars(lake, iid, as_of)[-1].close


def _store_calls(lake: Lake, states: list[tuple[str, str, dict]], as_of: date, now: datetime, version: str) -> str:
    """calls rows, only as record.py's rules allow. Returns what happened, in words."""
    try:
        check_record_time(as_of, now)
        check_committed(version)
        stale = stale_prices(lake, [iid for iid, _, _ in states], as_of)
        if stale:
            raise RecordRefused(f"prices are not current for {len(stale)} holding(s)")
    except RecordRefused as e:
        return f"not stored in calls (record.py's rules: {e})"
    done, n, rows = recorded_ids(lake, as_of), 0, 0
    for iid, sym, st in states:
        if iid in done or st["verdict"].refused_reason:
            continue
        r = call_rows(st, iid, _close(lake, iid, as_of), version, datetime.now(UTC))
        ingest(CallRecord(r), lake)
        n, rows = n + 1, rows + len(r)
    return f"stored in calls: {n} holding(s), {rows} rows (holdings already recorded today skipped)"


class SentinelRecord:
    """Adapter for one sentinel run of one stock."""

    name, dataset, raw_ext = "sentinel", "sentinel_runs", "json"

    def __init__(self, row: dict) -> None:
        self.row = row

    @property
    def context(self) -> dict:
        return {"as_of": str(self.row["as_of"]), "instrument_id": self.row["instrument_id"]}

    def fetch(self) -> bytes:
        return json.dumps([self.row], default=str, sort_keys=True).encode()

    def parse(self, payload: bytes) -> list[dict]:
        return [{**r, "as_of": date.fromisoformat(r["as_of"]), "published_at": datetime.fromisoformat(r["published_at"])}
                for r in json.loads(payload)]


def run_sentinel(lake: Lake, as_of: date, holdings: list[tuple[str, str]] | None = None, run_fn=None,
                 now: datetime | None = None, version: str | None = None, store: bool = True,
                 share: float | None = None) -> SentinelRun:
    """holdings: (ISIN, symbol); default every holding in the lake as of the date. store=False (the web page) stores
    nothing. Raises SentinelStopped on stale prices, before anything is stored."""
    from smt.store import FeatureStore

    if run_fn is None:
        from smt.graph import run as run_fn
    if holdings is None:
        from smt.analysts.portfolio import get_book
        book = get_book(lake, as_of)
        if book is None:
            raise SentinelStopped("no stored holdings for the account in the settings file")
        holdings = [(h.iid, h.symbol) for h in book.covered + book.not_covered]
    now = now or datetime.now(UTC)
    version = version or code_version()
    share = load_map()["near_share"] if share is None else share
    states = []
    for iid, sym in dict.fromkeys(holdings):
        states.append((iid, sym, run_fn(sym, as_of, FeatureStore(), lake=lake, instrument_id=iid)))
    stale = [w for iid, _, st in states if (w := stale_reason(st, lake, iid))]
    if stale:
        parts = []
        for d in sorted({x[2] for x in stale}):
            got = [x for x in stale if x[2] == d]
            parts.append(f"Latest stored close: {d}, for {len(got)} holding(s) ({', '.join(x[0] for x in got)}); "
                         f"the engine's reason for {got[0][0]}: {got[0][1]}")
        raise SentinelStopped("The engine refuses on price age, so nothing was compared or stored. " + ". ".join(parts)
                              + ". Prices are the owner's step: python -m smt.kite_cli update-prices")
    results, pairs = [], []
    for iid, sym, st in states:
        snap = snapshot_of(st, version, now)
        prev = previous(lake, iid, as_of)
        if prev is None:
            alerts = []
        else:
            note = _version_note(prev, snap)
            alerts = [a + note for a in compare(prev, snap, share)]
        note = ("limit tests not stored on the earlier run: near-limit items not compared, Checks matched by their words"
                if prev is not None and not prev.tests_stored else "")
        results.append(HoldingResult(sym, iid, snap, prev, alerts, _thesis(lake, iid, as_of), note))
        pairs.append((snap, prev))
    pf = portfolio_alerts(pairs, share) + [f"Note: {x}" for x in not_compared(pairs)]
    stored, calls_note = "nothing stored (the web page does not store runs; python -m smt.sentinel does)", ""
    if store:
        for r, (_, _, st) in zip(results, states):
            ingest(SentinelRecord({"as_of": as_of, "instrument_id": r.iid, "symbol": r.symbol,
                                   "code_version": version, "refused_reason": r.now.refused_reason,
                                   "snapshot_json": r.now.to_json(), "published_at": now}), lake)
        stored = f"stored in sentinel_runs: {len(results)} holding(s), run at {now.astimezone(IST):%Y-%m-%d %H:%M} IST"
        calls_note = _store_calls(lake, states, as_of, now, version)
    return SentinelRun(as_of, now, version, results, pf, stored, calls_note)


# ---------------------------------------------------------------- output

def _status(r: HoldingResult, stored: bool) -> str:
    if r.prev is None:
        return "baseline recorded (no earlier run)" if stored else "no earlier run (baseline not recorded from the web page)"
    p = r.prev
    head = f"compared with the {p.source} run of {p.as_of}" + (f" ({r.note})" if r.note else "")
    return head if r.alerts else f"{head}: no alert"


def sections(run: SentinelRun) -> tuple[list[tuple[str, str]], list[str], list[HoldingResult], list[HoldingResult]]:
    header = [("As of", str(run.as_of)), ("Run at", f"{run.ran_at.astimezone(IST):%Y-%m-%d %H:%M} IST"),
              ("Engine commit", run.version), ("Holdings", str(len(run.holdings))),
              ("Stored", run.stored + (f"; {run.calls_note}" if run.calls_note else "")),
              ("Alerts", "a Check fired or cleared; a limit test newly within 10% of its limit or 2 points or more "
                         "closer; a call change; a portfolio limit breached or cleared; a stock newly refused")]
    flagged = [h for h in run.holdings if h.alerts]
    quiet = [h for h in run.holdings if not h.alerts]
    alerts = [x for x in run.portfolio if not x.startswith("Note: ")]
    pf = run.portfolio if alerts else (([PF_QUIET] if any(h.prev for h in run.holdings) else [PF_BASE]) + run.portfolio)
    return header, pf, flagged, quiet


PF_QUIET = "no portfolio limit breached, cleared or moved near its limit since the earlier run"
PF_BASE = "baseline recorded (no earlier run)"
FOOT = "Facts from code, compared run to run. Not investment advice."


def to_markdown(run: SentinelRun) -> str:
    header, pf, flagged, quiet = sections(run)
    stored = not run.stored.startswith("nothing")
    out = [f"# Sentinel, {run.as_of}", "", "## 1. Header", ""] + [f"- **{k}:** {v}" for k, v in header]
    out += ["", "## 2. Portfolio limits", ""] + [f"- {x}" for x in pf]
    out += ["", "## 3. Holdings with alerts", ""]
    if not flagged:
        out.append("- none")
    for h in flagged:
        out += [f"### {h.symbol}", "", f"- **Run:** {_status(h, stored)}", f"- **Thesis:** {h.thesis}"]
        out += [f"- {a}" for a in h.alerts] + [""]
    out += ["", "## 4. Other holdings", ""]
    out += [f"- **{h.symbol}:** {_status(h, stored)}. Thesis: {h.thesis}" for h in quiet] or ["- none"]
    out += ["", "---", "", FOOT, ""]
    return "\n".join(out)


def to_html(run: SentinelRun) -> str:
    from smt.report import CSS

    e = html.escape
    header, pf, flagged, quiet = sections(run)
    stored = not run.stored.startswith("nothing")
    out = ["<!doctype html><html lang='en'><head><meta charset='utf-8'>",
           "<meta name='viewport' content='width=device-width, initial-scale=1'>",
           f"<title>Sentinel {run.as_of}</title><style>{CSS}</style></head><body>",
           f"<h1>Sentinel, {run.as_of}</h1>", "<h2>1. Header</h2><table>"]
    out += [f"<tr><th>{e(k)}</th><td>{e(v)}</td></tr>" for k, v in header] + ["</table>"]
    out += ["<h2>2. Portfolio limits</h2><ul>"] + [f"<li>{e(x)}</li>" for x in pf] + ["</ul>"]
    out += ["<h2>3. Holdings with alerts</h2>"] + ([] if flagged else ["<p>none</p>"])
    for h in flagged:
        out += [f"<h3>{e(h.symbol)}</h3><p>Run: {e(_status(h, stored))}<br>Thesis: {e(h.thesis)}</p><ul>"]
        out += [f"<li>{e(a)}</li>" for a in h.alerts] + ["</ul>"]
    out += ["<h2>4. Other holdings</h2><ul>"]
    out += [f"<li><strong>{e(h.symbol)}</strong>: {e(_status(h, stored))}. Thesis: {e(h.thesis)}</li>"
            for h in quiet] or ["<li>none</li>"]
    out += ["</ul>", f"<hr><p class='muted'>{e(FOOT)}</p></body></html>"]
    return "\n".join(out)


def summary(run: SentinelRun) -> str:
    stored = not run.stored.startswith("nothing")
    out = [f"Sentinel as of {run.as_of} (code {run.version[:7]}): {len(run.holdings)} holding(s), "
           f"{sum(1 for h in run.holdings if h.alerts)} with alerts.", run.stored + (f"; {run.calls_note}"
                                                                                  if run.calls_note else "")]
    if run.portfolio:
        out += ["", "Portfolio limits:"] + [f"  {x}" for x in run.portfolio]
    for h in sorted(run.holdings, key=lambda h: (not h.alerts, h.symbol)):
        out += ["", f"{h.symbol}: {_status(h, stored)}", f"  thesis: {h.thesis}"] + [f"  - {a}" for a in h.alerts]
    return "\n".join(out)


def write(run: SentinelRun, folder: Path | None = None, stem: str | None = None) -> tuple[Path, Path, str]:
    from smt.report import REPORTS_DIR, _atomic, check_words

    folder = Path(folder or REPORTS_DIR)
    md, ht = to_markdown(run), to_html(run)
    check_words(md)
    check_words(ht)
    folder.mkdir(parents=True, exist_ok=True)
    stem = stem or f"sentinel_{run.as_of}"
    pm, ph = folder / f"{stem}.md", folder / f"{stem}.html"
    _atomic(pm, md)
    _atomic(ph, ht)
    return pm, ph, md


def make_sentinel_report(as_of: date, lake_path: str = "data/lake", folder: Path | None = None, store: bool = True,
                         **kw) -> tuple[Path, Path, str]:
    """store=False (the web page): nothing stored, and the page goes to sentinel_<date>_view so it never replaces the
    command line's page of a stored run."""
    run = run_sentinel(Lake(lake_path), as_of, store=store, **kw)
    return write(run, folder, None if store else f"sentinel_{as_of}_view")


def main(argv: list[str] | None = None) -> None:
    from dotenv import load_dotenv

    load_dotenv()  # paths only (SMT_LAKE_PATH); no key is read
    p = argparse.ArgumentParser(prog="smt.sentinel")
    p.add_argument("--as-of", type=date.fromisoformat, help="default today (India time)")
    a = p.parse_args(argv)
    as_of = a.as_of or datetime.now(IST).date()
    lake = Lake(os.environ.get("SMT_LAKE_PATH", "data/lake"))
    try:
        run = run_sentinel(lake, as_of)
    except SentinelStopped as e:
        sys.exit(f"STOPPED: {e}")
    pm, ph, _ = write(run)
    print(summary(run))
    print(f"\nWrote {pm} and {ph}")


if __name__ == "__main__":
    main()
