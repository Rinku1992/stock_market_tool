"""Compared to what (verdict support, 25 Dec 2026): the stock's past price record against the Nifty 50 and against an
equal-weight basket of the Nifty 100 members in its sector. Code only, facts only: views neutral, weight 0, no Check
line. Rules in DECISIONS.md (25 Dec 2026)."""

from smt import compare as cp
from smt.analysts.base import AnalystContext
from smt.analysts.market_activity import BENCHMARK, BREADTH_INDEX, UNIT, _evidence, _report, _save, _sector_of
from smt.data.prices import load_bars
from smt.schema import AnalystReport

LABEL = "past prices, not a forecast; dividend basis not verified (stored prices may or may not take dividends out); today's index members (survivorship)"
MIN_BASKET = 5  # members in the sector basket, the stock itself left out
MAX_STALE_DAYS = 10
WINDOWS = (1, 3)


def sector_basket(lake, instrument_id: str, as_of) -> tuple[str | None, list[str], dict]:
    """(sector, basket member ISINs, basket series) for the stock's sector among the stored Nifty 100 members, the
    stock left out; members whose last close is more than 10 days old are left out."""
    from smt.assumptions import load_sector_map
    from smt.data.members import index_members

    members = index_members(lake, BREADTH_INDEX)
    owner_map = load_sector_map()
    sym = next((s for i, s in members if i == instrument_id), None)
    sector = _sector_of(lake, instrument_id, sym, owner_map)
    if sector is None:
        return None, [], {}
    ids, series = [], []
    for iid, s in members:
        if iid == instrument_id or _sector_of(lake, iid, s, owner_map) != sector:
            continue
        bars = load_bars(lake, iid, as_of)
        if bars and (as_of - bars[-1].d).days <= MAX_STALE_DAYS:
            ids.append(iid)
            series.append({b.d: b.close for b in bars})
    return sector, ids, cp.equal_weight_basket(series)


def _pc(x):
    return "n/a" if x is None else f"{x:+.1%}"


def _line(name: str, m: dict, years: int) -> str:
    per = "a year" if years > 1 else ""
    yr = f"{years} year{'s' if years > 1 else ''} ({m['start']} to {m['end']})"
    beta = "n/a" if m["beta"] is None else f"{m['beta']:.2f}"
    vol = lambda x: "n/a" if x is None else f"{x:.1%}"  # noqa: E731
    roll = (f"best rolling 1-year excess {_pc(m['roll_best'])}, worst {_pc(m['roll_worst'])} ({m['roll_n']} end dates)"
            if m["roll_n"] else "rolling 1-year excess: not enough history")
    return (f"Against {name}, {yr}: return {_pc(m['ret'])}{' ' + per if per else ''} against {_pc(m['bench_ret'])}, "
            f"excess {_pc(m['excess'])}; volatility {vol(m['vol'])} against {vol(m['bench_vol'])}; worst fall "
            f"{_pc(m['mdd'])} against {_pc(m['bench_mdd'])}; beta {beta}; {roll}.")


def compared_to_what(ctx: AnalystContext) -> AnalystReport:
    """Price return over 1 and 3 years (annualised), excess return, volatility, worst fall, beta and the best and
    worst rolling 1-year excess return, against the Nifty 50 and the sector basket. Facts only."""
    aid = "compared_to_what"
    bars = load_bars(ctx.lake, ctx.instrument_id, ctx.as_of)
    if not bars:
        return _report(ctx, aid, "Compared to what: no stored prices.", could_not_check=["compared to what: no prices"])
    stock = {b.d: b.close for b in bars}
    benches = [("nifty", "the Nifty 50", {b.d: b.close for b in load_bars(ctx.lake, BENCHMARK, ctx.as_of)})]
    sector, ids, basket = sector_basket(ctx.lake, ctx.instrument_id, ctx.as_of)
    parts, gaps, feats = [f"Compared to what ({LABEL}), as of the last stored close {bars[-1].d}."], [], {}
    if sector is None:
        parts.append("No sector basket: sector not known.")
    elif len(ids) < MIN_BASKET:
        parts.append(f"No sector basket: {sector} has {len(ids)} other Nifty 100 member(s) with current prices "
                     f"(needs {MIN_BASKET}).")
    else:
        benches.append(("sector", f"the {sector} basket ({len(ids)} Nifty 100 members, equal weight, this stock left "
                                  "out)", basket))
    for key, name, series in benches:
        days, s, b = cp.align(stock, series)
        if not days or days[-1] != bars[-1].d:
            parts.append(f"Against {name}: no benchmark close on {bars[-1].d}, not computed.")
            gaps.append(f"compared to what: no {key} close on {bars[-1].d}")
            continue
        for years in WINDOWS:
            m = cp.measures(days, s, b, years)
            if m is None:
                parts.append(f"Against {name}, {years} year{'s' if years > 1 else ''}: not enough history (first "
                             f"shared close {days[0]}).")
                continue
            parts.append(_line(name, m, years))
            w = f"{years}y"
            if key == "nifty":  # the stock's own figures: on the dates it shares with the Nifty 50 only
                feats.update({f"cw_ret_{w}": m["ret"], f"cw_vol_{w}": m["vol"], f"cw_mdd_{w}": m["mdd"]})
            feats.update({f"cw_{key}_ret_{w}": m["bench_ret"], f"cw_{key}_excess_{w}": m["excess"],
                          f"cw_{key}_vol_{w}": m["bench_vol"], f"cw_{key}_mdd_{w}": m["bench_mdd"],
                          f"cw_{key}_beta_{w}": m["beta"], f"cw_{key}_roll_best_{w}": m["roll_best"],
                          f"cw_{key}_roll_worst_{w}": m["roll_worst"]})
            if key == "nifty" and years == 1:
                parts.append(f"1-year closes used: Rs {m['start_close']:,.2f} on {m['start']} and Rs "
                             f"{m['end_close']:,.2f} on {m['end']}.")
    _save(ctx, aid, feats)
    return _report(ctx, aid, " ".join(parts), evidence=_evidence(ctx.instrument_id, bars), could_not_check=gaps)
