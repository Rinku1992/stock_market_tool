"""Pure maths for "Compared to what" (25 Dec 2026): a stock against a benchmark series on the same dates. No I/O.

Past prices, not a forecast. Closes are adjusted prices; whether the stored prices take dividends out is not verified (27 Dec 2026: stored/public close checks on VEDL, RELIANCE and ITC do not show one rule).
"""

import math
from bisect import bisect_right
from datetime import date

TRADING_DAYS = 252  # to annualise daily volatility


def years_back(d: date, n: int) -> date:
    """The same day n years earlier (29 Feb -> 28 Feb)."""
    try:
        return d.replace(year=d.year - n)
    except ValueError:
        return d.replace(year=d.year - n, day=28)


def align(a: dict[date, float], b: dict[date, float]) -> tuple[list[date], list[float], list[float]]:
    """Dates both series have, in order, with both closes."""
    days = sorted(set(a) & set(b))
    return days, [a[d] for d in days], [b[d] for d in days]


def start_index(days: list[date], target: date) -> int | None:
    """Index of the last date on or before target; None when the series starts after target."""
    k = bisect_right(days, target) - 1
    return k if k >= 0 else None


def total_return(xs: list[float]) -> float:
    return xs[-1] / xs[0] - 1


def annualised(total: float, years: int) -> float:
    return (1 + total) ** (1 / years) - 1


def volatility(xs: list[float]) -> float | None:
    """Annualised standard deviation of daily log returns."""
    r = [math.log(b / a) for a, b in zip(xs, xs[1:])]
    if len(r) < 2:
        return None
    m = sum(r) / len(r)
    return math.sqrt(sum((x - m) ** 2 for x in r) / (len(r) - 1)) * math.sqrt(TRADING_DAYS)


def max_drawdown(xs: list[float]) -> float:
    """Worst fall from a running peak, e.g. -0.25 for a 25% fall (0.0 if it never fell)."""
    peak, worst = xs[0], 0.0
    for x in xs:
        peak = max(peak, x)
        worst = min(worst, x / peak - 1)
    return worst


def beta(stock: list[float], bench: list[float]) -> float | None:
    """Covariance of daily returns over the variance of the benchmark's daily returns (same dates)."""
    rs = [b / a - 1 for a, b in zip(stock, stock[1:])]
    rb = [b / a - 1 for a, b in zip(bench, bench[1:])]
    if len(rb) < 2:
        return None
    ms, mb = sum(rs) / len(rs), sum(rb) / len(rb)
    var = sum((x - mb) ** 2 for x in rb)
    return None if var == 0 else sum((s - ms) * (x - mb) for s, x in zip(rs, rb)) / var


def rolling_excess(days: list[date], stock: list[float], bench: list[float], first_end: int) -> list[float]:
    """1-year excess return (stock minus benchmark, price return) for each end date from index first_end on, each
    measured from the last date on or before the same day a year earlier; ends with no full year behind them are
    left out."""
    out = []
    for e in range(first_end, len(days)):
        s = start_index(days, years_back(days[e], 1))
        if s is not None and s < e and days[0] <= years_back(days[e], 1):
            out.append((stock[e] / stock[s] - 1) - (bench[e] / bench[s] - 1))
    return out


def equal_weight_basket(series: list[dict[date, float]]) -> dict[date, float]:
    """Equal-weight basket rebalanced daily: each day's return is the average daily return of the members with a
    close on that day and the day before (by the union of their dates); level starts at 100."""
    days = sorted(set().union(*series)) if series else []
    level, out = 100.0, {}
    for i, d in enumerate(days):
        if i:
            p = days[i - 1]
            rets = [s[d] / s[p] - 1 for s in series if d in s and p in s]
            if not rets:
                continue  # no member traded on both days: no basket level that day
            level *= 1 + sum(rets) / len(rets)
        out[d] = level
    return out


def measures(days: list[date], stock: list[float], bench: list[float], years: int) -> dict | None:
    """The measures over the last `years` years of the aligned series; None when the history is too short."""
    k = start_index(days, years_back(days[-1], years))
    if k is None or days[0] > years_back(days[-1], years):
        return None
    s, b = stock[k:], bench[k:]
    rs, rb = total_return(s), total_return(b)
    sa, ba = annualised(rs, years), annualised(rb, years)
    roll = rolling_excess(days, stock, bench, k + 1)
    return {"start": days[k], "end": days[-1], "start_close": s[0], "end_close": s[-1],
            "ret": sa, "bench_ret": ba, "excess": sa - ba, "vol": volatility(s), "bench_vol": volatility(b),
            "mdd": max_drawdown(s), "bench_mdd": max_drawdown(b), "beta": beta(s, b),
            "roll_best": max(roll) if roll else None, "roll_worst": min(roll) if roll else None, "roll_n": len(roll)}
