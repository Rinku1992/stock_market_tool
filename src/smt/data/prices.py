"""Point-in-time price reads for analysts."""

from bisect import bisect_right
from dataclasses import dataclass
from datetime import date, datetime, timezone

from smt.data.lake import Lake


@dataclass(frozen=True)
class Bar:
    d: date
    close: float
    volume: int


# Corporate actions on read (25 Dec 2026): the one place every price reader goes through. Stored rows never change.
PRICE_ACTIONS = ("split", "bonus", "demerger", "merger")  # dividends are not adjusted (price return only)
BASIS_ACTIONS = ("split", "bonus")  # Kite rewrites the whole stored history for these (checked on RELIANCE)


@dataclass(frozen=True)
class Event:
    ex_date: date
    action_type: str
    prev_close: float  # last close before the event, as traded
    ref_price: float  # discovered or reference price on the ex-date, same basis
    published: float  # epoch seconds
    details: str


def events(lake: Lake | None, instrument_id: str | None) -> list[Event]:
    """Registry events for one instrument (all dates), loaded once per lake. Missing prices: the event is skipped."""
    if lake is None or not instrument_id:
        return []
    memo = lake.__dict__.get("_ca_cache")
    if memo is None:
        memo = {}
        if lake.has("corporate_actions"):
            rows = lake.query(
                f"""SELECT instrument_id, ex_date, action_type, prev_close, ref_price, epoch(published_at), details
                    FROM {lake.read_sql('corporate_actions')} ORDER BY ex_date""")
            for iid, ex, kind, prev, ref, pub, det in rows:
                if kind in PRICE_ACTIONS and prev and ref and prev > 0 and ref > 0:
                    memo.setdefault(iid, []).append(Event(ex, kind, prev, ref, pub, det or ""))
        lake.__dict__["_ca_cache"] = memo
    return memo.get(instrument_id, [])


def clear_actions(lake: Lake) -> None:
    """Forget the loaded registry (after loading new entries into the same lake object)."""
    lake.__dict__.pop("_ca_cache", None)


def basis_applied(later: Event, full: list[Bar]) -> bool:
    """True when the stored closes already carry a later split or bonus: the stored close before its ex-date is nearer
    (in log terms) to the previous close x the event's factor than to the previous close as traded. No stored close
    before it: False (not scaled)."""
    import math

    before = [b for b in full if b.d < later.ex_date]
    if not before:
        return False
    f = later.ref_price / later.prev_close
    x = before[-1].close
    return abs(math.log(x / (later.prev_close * f))) < abs(math.log(x / later.prev_close))


def later_unhandled(e: Event, all_evs: list[Event]) -> list[Event]:
    """Later demergers or mergers of the same stock: not put on the stored basis (the factor of e may be off)."""
    return [x for x in all_evs if x.ex_date > e.ex_date and x.action_type not in BASIS_ACTIONS]


def extra_factors(bars: list[Bar], evs: list[Event], all_evs: list[Event],
                  full: list[Bar] | None = None) -> list[tuple[Event, float, Bar]]:
    """(event, extra factor, the stored bar before it) for each event in evs: the factor that makes the ex-date's
    return equal close / reference price - 1. The reference price is put on the stored basis first: a later split or
    bonus scales it by reference / previous close, only when the stored closes (full: all stored rows, any date) show
    that split already applied (basis_applied). An event with no stored bar before it is skipped."""
    full = full if full is not None else bars
    out = []
    for e in evs:
        before = [b for b in bars if b.d < e.ex_date]
        if not before:
            continue
        ref = e.ref_price
        for later in all_evs:
            if later.ex_date > e.ex_date and later.action_type in BASIS_ACTIONS and basis_applied(later, full):
                ref *= later.ref_price / later.prev_close
        out.append((e, ref / before[-1].close, before[-1]))
    return out


def _full_if_needed(lake, instrument_id, evs: list[Event], all_evs: list[Event]) -> list[Bar] | None:
    """All stored rows (any date), only when a later split or bonus must be checked against them."""
    if any(x.ex_date > e.ex_date and x.action_type in BASIS_ACTIONS for e in evs for x in all_evs):
        return _raw_bars(lake, instrument_id, date(2200, 1, 1))
    return None


def adjust(bars: list[Bar], evs: list[Event], all_evs: list[Event] | None = None,
           full: list[Bar] | None = None) -> list[Bar]:
    """Closes before each event's ex-date times its extra factor. Volume is left as stored."""
    fs = extra_factors(bars, evs, all_evs if all_evs is not None else evs, full)
    if not fs:
        return bars
    out = []
    for b in bars:
        f = 1.0
        for e, x, _ in fs:
            if b.d < e.ex_date:
                f *= x
        out.append(b if f == 1.0 else Bar(b.d, b.close * f, b.volume))
    return out


def applied(lake: Lake | None, instrument_id: str | None, as_of: date) -> list[tuple[Event, float, Bar]]:
    """The events applied to this instrument's prices as of as_of, with their extra factors (for the page)."""
    all_evs = events(lake, instrument_id)
    evs = _known(all_evs, as_of)
    if not evs:
        return []
    return extra_factors(_raw_bars(lake, instrument_id, as_of), evs, all_evs,
                         _full_if_needed(lake, instrument_id, evs, all_evs))


def _known(all_evs: list[Event], as_of: date) -> list[Event]:
    """Point in time: an event counts only when its ex-date is on or before as_of."""
    cutoff = datetime(as_of.year, as_of.month, as_of.day, 23, 59, 59, tzinfo=timezone.utc).timestamp()
    return [e for e in all_evs if e.ex_date <= as_of and e.published <= cutoff]


def load_bars(lake: Lake | None, instrument_id: str | None, as_of: date) -> list[Bar]:
    """Daily bars up to as_of, using only rows that were already published on that date, adjusted on read for the
    registry's corporate actions with ex-date on or before as_of."""
    bars = _raw_bars(lake, instrument_id, as_of)
    all_evs = events(lake, instrument_id) if bars else []
    evs = _known(all_evs, as_of) if all_evs else []
    return adjust(bars, evs, all_evs, _full_if_needed(lake, instrument_id, evs, all_evs)) if evs else bars


def _raw_bars(lake: Lake | None, instrument_id: str | None, as_of: date) -> list[Bar]:
    """Stored daily bars up to as_of, as stored (no corporate action adjustment)."""
    if lake is None or not instrument_id:
        return []
    cutoff = datetime(as_of.year, as_of.month, as_of.day, 23, 59, 59, tzinfo=timezone.utc)
    cache = getattr(lake, "_bar_cache", None)
    if cache is not None and instrument_id in cache:
        dates, bars, pubs = cache[instrument_id]
        k, limit = bisect_right(dates, as_of), cutoff.timestamp()
        return [b for b, p in zip(bars[:k], pubs[:k]) if p <= limit]
    if not lake.has("prices_daily"):
        return []
    rows = lake.query(
        f"""SELECT trade_date, close, volume FROM {lake.read_sql('prices_daily')}
            WHERE instrument_id = ? AND trade_date <= ? AND published_at <= ? ORDER BY trade_date""",
        [instrument_id, as_of, cutoff],
    )
    return [Bar(*r) for r in rows]


def cache_bars(lake: Lake, instrument_ids: list[str]) -> None:
    """Load all bars for these instruments into memory once. load_bars still filters point-in-time.

    The cached instruments (minus indices) also become the universe that factors rank against.
    """
    cache: dict[str, tuple[list[date], list[Bar], list[float]]] = {i: ([], [], []) for i in instrument_ids}
    if lake.has("prices_daily") and instrument_ids:
        marks = ", ".join("?" for _ in instrument_ids)
        rows = lake.query(
            f"""SELECT instrument_id, trade_date, close, volume, epoch(published_at)
                FROM {lake.read_sql('prices_daily')} WHERE instrument_id IN ({marks})
                ORDER BY instrument_id, trade_date""",
            list(instrument_ids),
        )
        for iid, d, close, volume, published in rows:
            dates, bars, pubs = cache[iid]
            dates.append(d)
            bars.append(Bar(d, close, volume))
            pubs.append(published)
    lake._bar_cache = cache
    lake._factor_memo = {}
    lake.__dict__.pop("_breadth_memo", None)
    clear_actions(lake)


def universe_ids(lake: Lake) -> list[str]:
    """Equities to rank against: the cached ones, or else every equity with stored prices."""
    if getattr(lake, "_bar_cache", None) is None:
        ids = []
        if lake.has("prices_daily"):
            ids = [r[0] for r in lake.query(
                f"SELECT DISTINCT instrument_id FROM {lake.read_sql('prices_daily')} "
                "WHERE instrument_id NOT LIKE 'IDX:%' ORDER BY 1")]
        cache_bars(lake, ids)
    return sorted(k for k in lake._bar_cache if not k.startswith("IDX:"))
