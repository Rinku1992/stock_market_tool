"""Depth controller (System unit): decides per stock "quick" or "full". Code only; it never starts an LLM.

- quick: the code-only analysts named in assumptions/depth_rules.json, run on stored data with no LLM, no web and no
  Kite (data office and router first; no desk leads, review or scoring). For the universe screen.
- full: the existing engine run (smt.graph.run, llm=None). For holdings and any stock named on the command line.
  The LLM parts (the case against) still need their own confirm; the controller never starts them.

Rules are starting values (DECISIONS.md, 16 Dec 2026). The plan (stock count per depth, expected time measured on the
first stocks of each depth, tokens 0) is printed before the rest runs.
"""

import json
import time
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

from smt.schema import AnalystReport, DataGrade

RULES = Path(__file__).resolve().parent / "assumptions" / "depth_rules.json"
QUICK, FULL = "quick", "full"
NOT_FOR_QUICK = {"portfolio"}  # units whose analysts need holdings, never quick


class NoLLM:
    """Handed to quick analysts in place of a client: any LLM request is a bug, so it stops the run."""

    calls = 0

    def complete(self, **kw):  # pragma: no cover - reaching it is the failure the tests guard against
        NoLLM.calls += 1
        raise RuntimeError("quick depth: an analyst asked for an LLM call; quick runs are code only")


def known_quick() -> dict:
    """Analyst id -> function for every analyst that may run quick (not the portfolio desk, not a placeholder)."""
    from smt.analysts import DESKS

    out = {}
    for unit, fns in DESKS.items():
        if unit in NOT_FOR_QUICK:
            continue
        for fn in fns:
            aid = getattr(fn, "analyst_id", fn.__name__)
            if aid == fn.__name__:  # placeholders are made by make_dummy and carry another name
                out[aid] = fn
    return out


def load_rules(path: Path | None = None) -> dict:
    r = json.loads((path or RULES).read_text())
    for k in ("version", "full_for", "quick_analysts", "timing_sample"):
        if k not in r:
            raise ValueError(f"depth rules: missing {k}")
    if set(r["full_for"]) - {"holdings", "named"}:
        raise ValueError("depth rules: full_for may only hold 'holdings' and 'named'")
    unknown = sorted(set(r["quick_analysts"]) - set(known_quick()))
    if unknown:
        raise ValueError(f"depth rules: not a code analyst that can run quick: {', '.join(unknown)}")
    if int(r["timing_sample"]) < 1:
        raise ValueError("depth rules: timing_sample must be at least 1")
    return r


def decide(stocks: list[tuple[str, str]], holdings: set[str], named: set[str], rules: dict) -> dict[str, str]:
    """ISIN -> quick or full. stocks: (ISIN, symbol); holdings: ISINs; named: symbols (upper case)."""
    out = {}
    for iid, sym in stocks:
        full = ("holdings" in rules["full_for"] and iid in holdings) or ("named" in rules["full_for"]
                                                                          and sym.upper() in named)
        out[iid] = FULL if full else QUICK
    return out


@dataclass
class StockRun:
    """What one stock's run gives the screen, at either depth."""

    iid: str
    symbol: str
    depth: str
    grade: DataGrade
    grade_reasons: list[str]
    stock_type: str | None
    reports: list[AnalystReport] = field(default_factory=list)
    refused_reason: str | None = None
    price_why: str | None = None  # the scoring engine's price block, if any
    seconds: float = 0.0


def run_quick(lake, iid: str, symbol: str, as_of: date, rules: dict) -> StockRun:
    from smt.analysts.base import AnalystContext
    from smt.data_office import office
    from smt.router import stock_type_router
    from smt.scoring import price_problem
    from smt.store import FeatureStore

    t0 = time.perf_counter()
    g = office(lake, iid, as_of)
    run = StockRun(iid, symbol, QUICK, g.overall, list(g.reasons), None)
    if g.overall == DataGrade.C:
        run.refused_reason = "data grade C: " + "; ".join(g.reasons)
    else:
        ctx = AnalystContext(symbol=symbol, as_of=as_of, store=FeatureStore(), llm=NoLLM(), lake=lake,
                             instrument_id=iid)
        run.stock_type = stock_type_router(ctx)
        ctx = AnalystContext(symbol=symbol, as_of=as_of, store=ctx.store, llm=ctx.llm, stock_type=run.stock_type,
                             lake=lake, instrument_id=iid)
        fns = known_quick()
        run.reports = [fns[a](ctx) for a in rules["quick_analysts"]]
        run.price_why = price_problem(lake, iid, as_of)
    run.seconds = time.perf_counter() - t0
    return run


def run_full(lake, iid: str, symbol: str, as_of: date) -> StockRun:
    """The existing engine run, llm=None: no LLM part is started (the case against needs its own confirm)."""
    from smt.graph import run
    from smt.scoring import price_problem
    from smt.store import FeatureStore

    t0 = time.perf_counter()
    st = run(symbol, as_of, FeatureStore(), llm=None, lake=lake, instrument_id=iid)
    v, g = st["verdict"], st.get("grades")
    out = StockRun(iid, symbol, FULL, v.data_grade, list(g.reasons) if g else list(v.grade_reasons),
                   st.get("stock_type"), list(st.get("reports", [])), v.refused_reason)
    if not v.refused_reason:
        out.price_why = price_problem(lake, iid, as_of)
    out.seconds = time.perf_counter() - t0
    return out


@dataclass
class Plan:
    counts: dict[str, int]
    per_stock: dict[str, float]  # measured seconds per stock, by depth
    sample: dict[str, int]  # how many stocks the measure used
    expected_seconds: float
    tokens: int = 0

    def text(self) -> str:
        parts = []
        for d in (QUICK, FULL):
            n = self.counts.get(d, 0)
            if n:
                parts.append(f"{d}: {n} stock(s), {self.per_stock[d]:.2f} s each (measured on {self.sample[d]} "
                             "scanned stock(s); grade C stocks stop at once and are not counted)")
        return (f"Plan: {'; '.join(parts) or 'no stocks'}. Expected time about {self.expected_seconds:.0f} s. "
                f"Tokens: {self.tokens} (no LLM part is started).")


def run_all(lake, stocks: list[tuple[str, str]], depths: dict[str, str], as_of: date, rules: dict,
            on_plan=print) -> tuple[Plan, list[StockRun]]:
    """Time the first timing_sample scanned stocks of each depth (grade C ones run but are not counted), hand the plan
    to on_plan, then run the rest. Expected = time already spent + seconds each x stocks not yet run."""
    k = int(rules["timing_sample"])
    order = {QUICK: [s for s in stocks if depths[s[0]] == QUICK], FULL: [s for s in stocks if depths[s[0]] == FULL]}
    done: dict[str, StockRun] = {}
    started: dict[str, int] = {}

    def one(iid, sym):
        done[iid] = run_full(lake, iid, sym, as_of) if depths[iid] == FULL else run_quick(lake, iid, sym, as_of, rules)

    per, sample = {}, {}
    for d, items in order.items():
        # time k stocks that were really scanned: a grade C stock stops at once and would make the estimate too low
        timed, n = [], 0
        for iid, sym in items:
            if len(timed) >= k:
                break
            one(iid, sym)
            n += 1
            if done[iid].refused_reason is None:
                timed.append(done[iid].seconds)
        per[d], sample[d] = (sum(timed) / len(timed) if timed else 0.0), len(timed)
        started[d] = n
    left = sum(per[d] * (len(items) - started[d]) for d, items in order.items())
    plan = Plan({d: len(v) for d, v in order.items()}, per, sample, left + sum(done[i].seconds for i in done))
    on_plan(plan.text())
    for d, items in order.items():
        for iid, sym in items[started[d]:]:
            one(iid, sym)
    return plan, [done[iid] for iid, _ in stocks]
