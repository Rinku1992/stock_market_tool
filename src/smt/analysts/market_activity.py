"""Market activity desk: price structure, liquidity, market beta. Code only, no LLM.

The direction rules below are simple and written out in full. They have NOT been
backtested yet, so confidence is capped at UNTESTED_CONFIDENCE and every report says so.
"""

from smt import indicators as ind
from smt.analysts.base import AnalystContext
from smt.data.prices import Bar, load_bars
from smt.factors import percentile, universe_scores
from smt.schema import AnalystKind, AnalystReport, Direction, Evidence, Horizon, HorizonView, neutral_views

UNIT = "market_activity"
BENCHMARK = "IDX:NIFTY50"
MIN_BARS = 200
UNTESTED_CONFIDENCE = 0.3
UNTESTED_NOTE = "direction rule is not backtested yet"
CRORE = 1e7
MIN_UNIVERSE = 10


def _report(ctx: AnalystContext, analyst_id: str, finding: str, views=None, evidence=None, could_not_check=None) -> AnalystReport:
    return AnalystReport(
        analyst_id=analyst_id, unit=UNIT, kind=AnalystKind.CODE, symbol=ctx.symbol, as_of=ctx.as_of,
        finding=finding, views=views or neutral_views(), evidence=evidence or [], could_not_check=could_not_check or [],
    )


def _evidence(instrument_id: str, bars: list[Bar]) -> list[Evidence]:
    return [Evidence(id=f"prices:{instrument_id}:{bars[-1].d}", source_type="price",
                     ref=f"prices_daily/{instrument_id}", as_of=bars[-1].d)]


def _save(ctx: AnalystContext, analyst_id: str, features: dict[str, float | None]) -> None:
    for name, value in features.items():
        if value is not None:
            ctx.store.put_feature(symbol=ctx.instrument_id, name=name, value=float(value), known_at=ctx.as_of,
                                  origin="code", source=analyst_id)


def _view(h: Horizon, up: bool, down: bool, size: float | None) -> HorizonView:
    direction = Direction.POSITIVE if up else Direction.NEGATIVE if down else Direction.NEUTRAL
    neutral = direction == Direction.NEUTRAL
    return HorizonView(horizon=h, direction=direction,
                       strength=0.0 if neutral else min(1.0, abs(size or 0.0) / 0.20),
                       confidence=0.0 if neutral else UNTESTED_CONFIDENCE)


def price_structure(ctx: AnalystContext) -> AnalystReport:
    """Trend and strength versus the Nifty 50.

    Short (3-5m): positive if close > 50-day avg > 200-day avg AND 3-month return beats the index.
                  negative if close < 50-day avg < 200-day avg AND 3-month return lags the index.
    Mid (6-12m):  positive if close > 200-day avg AND 6-month return > 0 and beats the index.
                  negative if close < 200-day avg AND 6-month return < 0 and lags the index.
    Long (2y):    always neutral. Price trend alone says little about a 2-year outcome.
    Without index data, the "beats / lags the index" part is skipped and noted.
    """
    aid = "price_structure"
    bars = load_bars(ctx.lake, ctx.instrument_id, ctx.as_of)
    if len(bars) < MIN_BARS:
        return _report(ctx, aid, f"Only {len(bars)} daily prices available. Need {MIN_BARS}.",
                       could_not_check=["trend: not enough price history"])
    closes = [b.close for b in bars]
    last, s50, s200 = closes[-1], ind.sma(closes, 50), ind.sma(closes, 200)
    r3, r6 = ind.pct_change(closes, ind.DAYS_3M), ind.pct_change(closes, ind.DAYS_6M)
    high, vol = ind.dist_from_high(closes), ind.annual_vol(closes)

    idx = [b.close for b in load_bars(ctx.lake, BENCHMARK, ctx.as_of)]
    i3, i6 = ind.pct_change(idx, ind.DAYS_3M), ind.pct_change(idx, ind.DAYS_6M)
    rel3 = r3 - i3 if r3 is not None and i3 is not None else None
    rel6 = r6 - i6 if r6 is not None and i6 is not None else None
    notes = [UNTESTED_NOTE]
    if rel3 is None or rel6 is None:
        notes.append("strength versus Nifty 50: no index prices loaded")

    def beats(rel):  # with no index data, do not block the signal
        return rel is None or rel > 0

    def lags(rel):
        return rel is None or rel < 0

    views = [
        _view(Horizon.SHORT, last > s50 > s200 and beats(rel3), last < s50 < s200 and lags(rel3), rel3 if rel3 is not None else r3),
        _view(Horizon.MID, r6 is not None and last > s200 and r6 > 0 and beats(rel6),
              r6 is not None and last < s200 and r6 < 0 and lags(rel6), rel6 if rel6 is not None else r6),
        _view(Horizon.LONG, False, False, None),
    ]
    _save(ctx, aid, {"sma_50": s50, "sma_200": s200, "ret_3m": r3, "ret_6m": r6, "rel_ret_3m": rel3,
                     "rel_ret_6m": rel6, "dist_52w_high": high, "vol_1y": vol})

    def pct(x):
        return "n/a" if x is None else f"{x:+.1%}"

    finding = (f"Close {last:.2f} on {bars[-1].d}. 50-day avg {s50:.2f}, 200-day avg {s200:.2f}. "
               f"3-month return {pct(r3)} (Nifty {pct(i3)}), 6-month {pct(r6)} (Nifty {pct(i6)}). "
               f"{pct(high)} from 52-week high. 1-year volatility {pct(vol).lstrip('+')}.")
    return _report(ctx, aid, finding, views, _evidence(ctx.instrument_id, bars), notes)


def liquidity(ctx: AnalystContext) -> AnalystReport:
    """How much trades per day. A constraint, not a signal, so the views stay neutral."""
    aid = "liquidity"
    bars = load_bars(ctx.lake, ctx.instrument_id, ctx.as_of)
    value = ind.median_traded_value([b.close for b in bars], [b.volume for b in bars], 60)
    if value is None:
        return _report(ctx, aid, f"Only {len(bars)} daily prices available. Need 60.",
                       could_not_check=["liquidity: not enough price history"])
    _save(ctx, aid, {"median_traded_value_60d": value})
    return _report(ctx, aid, f"Median daily traded value over the last 60 days: Rs {value / CRORE:,.0f} crore.",
                   evidence=_evidence(ctx.instrument_id, bars))


def beta_1y(lake, instrument_id: str, as_of) -> tuple[tuple[float, float] | None, str | None, list[Bar]]:
    """1-year beta and R2 to the Nifty 50 from daily closes known on as_of; or None and the reason.
    Shared by market_beta and reverse_valuation so both use the same number."""
    bars = load_bars(lake, instrument_id, as_of)
    idx = load_bars(lake, BENCHMARK, as_of)
    out = ind.beta_r2({b.d: b.close for b in bars}, {b.d: b.close for b in idx})
    if out is None:
        return None, ("no index prices loaded" if not idx else "not enough overlapping history"), bars
    return out, None, bars


def market_beta(ctx: AnalystContext) -> AnalystReport:
    """How much of the stock's daily movement is just the market. Context, not a signal."""
    aid = "market_beta"
    out, why, bars = beta_1y(ctx.lake, ctx.instrument_id, ctx.as_of)
    if out is None:
        return _report(ctx, aid, f"Beta not computed: {why}.", could_not_check=[f"market beta: {why}"])
    beta, r2 = out
    _save(ctx, aid, {"beta_1y": beta, "r2_1y": r2})
    return _report(ctx, aid, f"1-year beta to Nifty 50: {beta:.2f}. The index explains {r2:.0%} of the stock's daily moves.",
                   evidence=_evidence(ctx.instrument_id, bars))


def momentum(ctx: AnalystContext) -> AnalystReport:
    """Risk-adjusted 12-1 momentum, ranked against every loaded stock on the same date.

    Short and mid: top third of the ranking -> positive, bottom third -> negative, else neutral.
    Long: neutral. Needs at least MIN_UNIVERSE stocks with enough history to rank against.
    """
    aid = "momentum"
    scores = universe_scores(ctx.lake, ctx.as_of) if ctx.lake else {}
    me = scores.get(ctx.instrument_id) if ctx.instrument_id else None
    if me is None:
        return _report(ctx, aid, "Momentum not computed: needs about 13 months of recent daily prices.",
                       could_not_check=["momentum: not enough recent price history"])
    pct, rank, n = percentile(scores, ctx.instrument_id)
    _save(ctx, aid, {"mom_12_1": me["mom_12_1"], "mom_score": me["score"], "mom_percentile": pct})
    evidence = [Evidence(id=f"prices:{ctx.instrument_id}:{me['last_date']}", source_type="price",
                         ref=f"prices_daily/{ctx.instrument_id}", as_of=me["last_date"])]
    finding = (f"12-month return, skipping the last month: {me['mom_12_1']:+.1%}. "
               f"1-year volatility {me['vol_1y']:.1%}. Risk-adjusted score {me['score']:.2f}.")
    if n < MIN_UNIVERSE:
        return _report(ctx, aid, f"{finding} Only {n} stocks loaded to rank against.", evidence=evidence,
                       could_not_check=[f"momentum rank: only {n} stocks loaded, need {MIN_UNIVERSE}"])
    finding += f" Rank {rank} of {n} loaded stocks (percentile {pct:.0%})."
    up, down, size = pct >= 2 / 3, pct <= 1 / 3, (pct - 0.5) * 2 * 0.20
    views = [_view(Horizon.SHORT, up, down, size), _view(Horizon.MID, up, down, size), _view(Horizon.LONG, False, False, None)]
    notes = [UNTESTED_NOTE, "rank is against the stocks loaded, not the whole market"]
    return _report(ctx, aid, finding, views, evidence, notes)


# ---------------------------------------------------------------- market breadth and price zones (25 Dec 2026)

BREADTH_INDEX = "IDX:NIFTY100"
MIN_SECTOR = 5


def _sector_of(lake, iid: str, sym: str | None, owner_map: dict[str, str]) -> str | None:
    from smt.router import _industry

    return owner_map.get((sym or "").upper()) or _industry(lake, iid)


def market_breadth(lake, as_of) -> dict | None:
    """Breadth of the stored Nifty 100 members on as_of (point in time), once per date. None when too few members.
    Rules in DECISIONS.md (25 Dec 2026). Members are today's stored list (survivorship: see DECISIONS)."""
    from bisect import bisect_right

    from smt.assumptions import load_sector_map
    from smt.data.members import index_members
    from smt.factors import MAX_STALE_DAYS
    from smt import levels as lv

    if lake is None:
        return None
    memo = lake.__dict__.setdefault("_breadth_memo", {})
    if as_of in memo:
        return memo[as_of]
    idx = load_bars(lake, BENCHMARK, as_of)
    out = None
    if len(idx) > lv.BREADTH_LOOKBACK:
        before = idx[-1 - lv.BREADTH_LOOKBACK].d
        days = [b.d for b in idx[-1 - lv.BREADTH_LOOKBACK:]]
        owner_map = load_sector_map()
        now, then, ad, highs, lows, n_hl, sectors = [], [], 0, 0, 0, 0, {}
        members = index_members(lake, BREADTH_INDEX)
        sector_of = {}
        for iid, sym in members:
            bars = load_bars(lake, iid, as_of)
            if not bars or (as_of - bars[-1].d).days > MAX_STALE_DAYS:
                continue
            closes = [b.close for b in bars]
            dates = [b.d for b in bars]
            now.append(closes)
            then.append(closes[:bisect_right(dates, before)])
            by = dict(zip(dates, closes))
            for a, b in zip(days, days[1:]):
                if a in by and b in by:
                    ad += (by[b] > by[a]) - (by[b] < by[a])
            if len(closes) >= lv.HIGH_LOW_DAYS:
                n_hl += 1
                w = closes[-lv.HIGH_LOW_DAYS:]
                highs += closes[-1] == max(w)
                lows += closes[-1] == min(w)
            sec = _sector_of(lake, iid, sym, owner_map)
            sector_of[iid] = sec
            if sec and len(closes) >= 200:
                sectors.setdefault(sec, []).append(closes)
        p200, n200 = lv.share_above(now, 200)
        p50, n50 = lv.share_above(now, 50)
        b200, nb = lv.share_above(then, 200)
        if nb < MIN_UNIVERSE:
            b200 = None  # too few members with 200 days on the earlier date: not available, view neutral
        if n200 >= MIN_UNIVERSE:
            sec = {s: lv.share_above(c, 200) for s, c in sectors.items() if len(c) >= MIN_SECTOR}
            out = {"date": idx[-1].d, "before": before, "n": len(now), "n200": n200, "n50": n50, "pct200": p200,
                   "pct50": p50, "pct200_before": b200, "ad_20d": ad, "highs": highs, "lows": lows, "n_hl": n_hl,
                   "sectors": sec, "sector_of": sector_of, "view": lv.breadth_view(p200, b200)}
    memo[as_of] = out
    return out


def breadth(ctx: AnalystContext) -> AnalystReport:
    """Market breadth (market context, the same for every stock on the date). Short and mid: positive when more than
    60% of members are above their 200-day average and the share is higher than 20 trading days earlier; negative
    below 40% and lower; else neutral. Long: neutral."""
    aid = "breadth"
    b = market_breadth(ctx.lake, ctx.as_of)
    if b is None:
        return _report(ctx, aid, f"Market breadth not computed: needs {MIN_UNIVERSE}+ stored {BREADTH_INDEX} members "
                                 "with 200 days of prices and 21 days of Nifty 50 prices.",
                       could_not_check=["market breadth: not enough stored member prices"])
    up, down = b["view"] == "positive", b["view"] == "negative"
    size = b["pct200"] - 0.5
    views = [_view(Horizon.SHORT, up, down, size), _view(Horizon.MID, up, down, size), _view(Horizon.LONG, False, False, None)]
    mine = b["sector_of"].get(ctx.instrument_id)
    own = b["sectors"].get(mine) if mine else None
    _save(ctx, aid, {"br_pct_above_200d": b["pct200"], "br_pct_above_50d": b["pct50"],
                     "br_pct_above_200d_20d_ago": b["pct200_before"], "br_ad_change_20d": b["ad_20d"],
                     "br_new_highs_minus_lows": b["highs"] - b["lows"], "br_sector_pct_above_200d": own[0] if own else None})
    secs = "; ".join(f"{s} {p:.0%} (n={n})" for s, (p, n) in sorted(b["sectors"].items(), key=lambda x: -x[1][0]))
    finding = (f"Market breadth on {b['date']} ({BREADTH_INDEX} members, today's stored list; {b['n200']} with 200 days): "
               f"{b['pct200']:.0%} above their 200-day average ("
               + (f"{b['pct200_before']:.0%}" if b["pct200_before"] is not None else "not available: under 10 members had "
                  "200 days") + f" on {b['before']}), "
               f"{b['pct50']:.0%} above their 50-day average. Advance-decline over the last 20 trading days "
               f"{b['ad_20d']:+d}. New 52-week highs minus lows {b['highs'] - b['lows']:+d} ({b['highs']} highs, "
               f"{b['lows']} lows, of {b['n_hl']}).")
    if own:
        finding += f" This stock's sector ({mine}, {own[1]} members): {own[0]:.0%} above the 200-day average."
    if secs:
        finding += f" Sectors with {MIN_SECTOR}+ members, % above the 200-day average: {secs}."
    notes = [UNTESTED_NOTE, "members are today's stored list, so past breadth leaves out stocks that left the index"]
    evidence = [Evidence(id=f"prices:{BENCHMARK}:{b['date']}", source_type="price", ref=f"prices_daily/{BENCHMARK}",
                         as_of=b["date"])]
    return _report(ctx, aid, finding, views, evidence, notes)


def price_zones(ctx: AnalystContext) -> AnalystReport:
    """Support and resistance from swing closes (price levels, not a forecast). Short: positive when the close is 0%
    to 3% above a support with 3+ touches, negative when up to 3% below a resistance with 3+ touches. Mid, long:
    neutral."""
    from smt import levels as lv

    aid = "price_zones"
    bars = load_bars(ctx.lake, ctx.instrument_id, ctx.as_of)
    if len(bars) < MIN_BARS:
        return _report(ctx, aid, f"Only {len(bars)} daily prices available. Need {MIN_BARS}.",
                       could_not_check=["price zones: not enough price history"])
    closes = [b.close for b in bars][-lv.ZONE_LOOKBACK:]
    zs = lv.zones([c for _, c, _ in lv.swings(closes)])
    last = closes[-1]
    sup, res = lv.nearest(zs, last)
    v = lv.zone_view(last, zs)
    views = [_view(Horizon.SHORT, v == "positive", v == "negative", 0.10 if v != "neutral" else None),
             _view(Horizon.MID, False, False, None), _view(Horizon.LONG, False, False, None)]
    _save(ctx, aid, {"pz_support": sup.price if sup else None, "pz_support_touches": sup.touches if sup else None,
                     "pz_support_dist": last / sup.price - 1 if sup else None,
                     "pz_resistance": res.price if res else None, "pz_resistance_touches": res.touches if res else None,
                     "pz_resistance_dist": res.price / last - 1 if res else None})

    def z(name, zn, dist):
        if zn is None:
            return f"no {name} zone in these closes"
        span = f"Rs {zn.low:,.2f}" if zn.low == zn.high else f"Rs {zn.low:,.2f} to {zn.high:,.2f}"
        return f"nearest {name} Rs {zn.price:,.2f} ({span}, {zn.touches} touch{'es' if zn.touches != 1 else ''}, {dist:.1%} away)"

    finding = (f"Price zones (price levels, not a forecast) from swing closes of the last {len(closes)} trading days to "
               f"{bars[-1].d}: close Rs {last:,.2f}; " + z("support", sup, last / sup.price - 1 if sup else 0) + "; "
               + z("resistance", res, res.price / last - 1 if res else 0) + ".")
    value = ind.median_traded_value([b.close for b in bars], [b.volume for b in bars], 60)
    if value is not None:
        finding += f" Liquidity: median daily traded value over 60 days Rs {value / CRORE:,.0f} crore."
    return _report(ctx, aid, finding, views, _evidence(ctx.instrument_id, bars), [UNTESTED_NOTE])
