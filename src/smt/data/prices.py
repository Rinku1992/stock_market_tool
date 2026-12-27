"""Point-in-time price reads for analysts."""

from bisect import bisect_right
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone

from smt.data.lake import Lake


@dataclass(frozen=True)
class Bar:
    d: date
    close: float
    volume: int


IST = timezone(timedelta(hours=5, minutes=30))

# Corporate actions on read (25 Dec 2026): the one place every price reader goes through. Stored rows never change.
PRICE_ACTIONS = ("split", "bonus", "demerger", "merger")  # we add no dividend adjustment (whether the stored prices already carry one is not verified)
BASIS_ACTIONS = ("split", "bonus")  # Kite rewrites the whole stored history for these (checked on RELIANCE)


@dataclass(frozen=True)
class Event:
    ex_date: date
    action_type: str
    prev_close: float  # last close before the event, as traded
    ref_price: float  # discovered or reference price on the ex-date, same basis
    published: float  # epoch seconds
    details: str
    event_close: float | None = None  # real close on the ex-date, as traded (optional)


def events(lake: Lake | None, instrument_id: str | None) -> list[Event]:
    """Registry events for one instrument (all dates), loaded once per lake. Missing prices: the event is skipped."""
    if lake is None or not instrument_id:
        return []
    memo = lake.__dict__.get("_ca_cache")
    if memo is None:
        memo = {}
        _check_migrated(lake)
        if lake.has("corporate_actions"):
            rows = lake.query(
                f"""SELECT instrument_id, ex_date, action_type, prev_close, ref_price, epoch(published_at), details,
                    event_close FROM {lake.read_sql('corporate_actions')} ORDER BY ex_date""")
            for iid, ex, kind, prev, ref, pub, det, ec in rows:
                if kind in PRICE_ACTIONS and prev and ref and prev > 0 and ref > 0:
                    memo.setdefault(iid, []).append(Event(ex, kind, prev, ref, pub, det or "",
                                                          ec if ec and ec > 0 else None))
        lake.__dict__["_ca_cache"] = memo
    return memo.get(instrument_id, [])


def _check_migrated(lake: Lake) -> None:
    """Stop the run when the current corporate_actions version folder is empty but an older one has rows: the contract
    was bumped and the dataset not migrated, so prices would silently go unadjusted (27 Dec 2026)."""
    from smt.data.contract import DATASETS

    if lake.has("corporate_actions"):
        return
    cur = DATASETS["corporate_actions"].version
    old = [v for v in range(1, cur) if any((lake.canonical / "corporate_actions" / f"v{v}").rglob("*.parquet"))]
    if old:
        raise RuntimeError(f"corporate_actions v{cur} is empty but v{old[-1]} has rows: run python -m smt.data.migrate "
                           f"corporate_actions --from-version {old[-1]} (copy first) before any run; prices would "
                           "otherwise be read unadjusted")


def clear_actions(lake: Lake) -> None:
    """Forget the loaded registry (after loading new entries into the same lake object)."""
    lake.__dict__.pop("_ca_cache", None)


def later_unhandled(e: Event, all_evs: list[Event]) -> list[Event]:
    """Later demergers or mergers of the same stock: not put on the stored basis (the factor of e may be off)."""
    return [x for x in all_evs if x.ex_date > e.ex_date and x.action_type not in BASIS_ACTIONS]


def notes_for(e: Event, all_evs: list[Event], ingested: float | None) -> tuple[float, list[str]]:
    """(scale for the reference price, warnings) for event e. A later split or bonus scales the reference by its
    reference / previous close only when the stored row used for e was ingested after that split's ex-date
    (India date, strictly later: on the ex-date itself the source may not have rewritten history yet); otherwise it warns and does not scale. Two or more
    demergers or mergers for one stock always warn (a later one is not put on the stored basis)."""
    scale, warns = 1.0, []
    for later in all_evs:
        if later.ex_date > e.ex_date and later.action_type in BASIS_ACTIONS:
            day = None if ingested is None else datetime.fromtimestamp(ingested, IST).date()
            if day is not None and day > later.ex_date:
                scale *= later.ref_price / later.prev_close
            else:
                warns.append(f"a later {later.action_type} on {later.ex_date} is not applied to the reference price: "
                             f"the stored rows were ingested {day or 'at an unknown date'}, not after it, so the "
                             "stored basis may not include it")
    price_events = [x for x in all_evs if x.action_type not in BASIS_ACTIONS]
    if len(price_events) > 1:
        others = ", ".join(f"{x.action_type} on {x.ex_date}" for x in price_events if x is not e)
        warns.append(f"this stock has {len(price_events)} demergers or mergers in the registry ({others} besides this "
                     "one); a later one is not put on the stored basis, so this factor may be off")
    return scale, warns


def ratio_notes(e: Event, all_evs: list[Event], ing_prev: float | None, ing_day: float | None) -> list[str]:
    """Warnings for the event-day close method: the stored close before the ex-date and the one on it were downloaded
    on different sides of a later event's ex-date (India dates), so they may be on different bases; and, as for every
    method, two or more demergers or mergers for one stock."""
    warns = []
    days = [None if t is None else datetime.fromtimestamp(t, IST).date() for t in (ing_prev, ing_day)]
    for later in all_evs:
        if later.ex_date > e.ex_date:
            if None in days:
                warns.append(f"a later {later.action_type} on {later.ex_date}: download dates of the two stored closes "
                             "unknown, so they may be on different bases")
            elif (days[0] > later.ex_date) != (days[1] > later.ex_date):
                warns.append(f"a later {later.action_type} on {later.ex_date}: the stored closes before and on the "
                             f"ex-date were downloaded {days[0]} and {days[1]}, on different sides of it, so they may "
                             "be on different bases")
    price_events = [x for x in all_evs if x.action_type not in BASIS_ACTIONS]
    if len(price_events) > 1:
        others = ", ".join(f"{x.action_type} on {x.ex_date}" for x in price_events if x is not e)
        warns.append(f"this stock has {len(price_events)} demergers or mergers in the registry ({others} besides this "
                     "one); check each factor")
    return warns


def extra_factors(bars: list[Bar], evs: list[Event], all_evs: list[Event],
                  ingested: dict[date, float] | None = None) -> list[tuple[Event, float, Bar, list[str]]]:
    """(event, extra factor, the stored bar before it, warnings) for each event in evs: the factor that makes the
    ex-date's return equal close / reference price - 1 (reference put on the stored basis by notes_for). ingested:
    epoch of the stored row's ingestion, by trade date (needed only when a later split or bonus exists). An event with
    no stored bar before it is skipped."""
    out = []
    for e in evs:
        before = [b for b in bars if b.d < e.ex_date]
        if not before:
            continue
        on_day = next((b for b in bars if b.d == e.ex_date), None)
        if e.event_close and on_day is not None:
            # stored event-day return set to event_close / reference - 1, whatever else the stored series carries
            # (a ratio of two stored closes on the same basis: later adjustments cancel out if both rows were
            # downloaded on the same side of them, which is checked)
            out.append((e, on_day.close / (e.event_close / e.ref_price * before[-1].close), before[-1],
                        ratio_notes(e, all_evs, (ingested or {}).get(before[-1].d), (ingested or {}).get(on_day.d))))
            continue
        scale, warns = notes_for(e, all_evs, (ingested or {}).get(before[-1].d))
        why = ("no stored close on the ex-date" if e.event_close else "no event-day close in the registry")
        warns = [f"{why}: factor = reference price / stored close before the ex-date, which assumes the stored series "
                 "carries no other adjustment between the two days"] + warns
        out.append((e, e.ref_price * scale / before[-1].close, before[-1], warns))
    return out


def how_text(e: Event, x: float, bar: Bar, notes: list[str]) -> str:
    """How the factor was worked out, in words (page line and corp-actions output)."""
    if e.event_close and not any(n.startswith("no stored close on the ex-date") for n in notes):
        return (f"closes before it x {x:.4f} (ex-date return set to event-day close {e.event_close:,.2f} / reference "
                f"price {e.ref_price:,.2f} - 1 = {e.event_close / e.ref_price - 1:+.2%}; stored close before it "
                f"{bar.close:,.2f} on {bar.d})")
    return (f"closes before it x {x:.4f} (reference price {e.ref_price:,.2f} / stored close {bar.close:,.2f} on "
            f"{bar.d})")


def _ingested_if_needed(lake, instrument_id, evs: list[Event], all_evs: list[Event]) -> dict[date, float] | None:
    """Ingestion time of the stored rows (newest ingestion per day), only when a later split or bonus exists."""
    if lake is None or not any(x.ex_date > e.ex_date and (x.action_type in BASIS_ACTIONS or e.event_close)
                               for e in evs for x in all_evs):
        return None
    return dict(lake.query(f"SELECT trade_date, epoch(ingested_at) FROM {lake.read_sql('prices_daily')} "
                           "WHERE instrument_id = ?", [instrument_id]))


def adjust(bars: list[Bar], evs: list[Event], all_evs: list[Event] | None = None,
           ingested: dict[date, float] | None = None) -> list[Bar]:
    """Closes before each event's ex-date times its extra factor. Volume is left as stored."""
    fs = extra_factors(bars, evs, all_evs if all_evs is not None else evs, ingested)
    if not fs:
        return bars
    out = []
    for b in bars:
        f = 1.0
        for e, x, _, _ in fs:
            if b.d < e.ex_date:
                f *= x
        out.append(b if f == 1.0 else Bar(b.d, b.close * f, b.volume))
    return out


def applied(lake: Lake | None, instrument_id: str | None, as_of: date) -> list[tuple[Event, float, Bar, list[str]]]:
    """The events applied to this instrument's prices as of as_of, with their extra factors (for the page)."""
    all_evs = events(lake, instrument_id)
    evs = _known(all_evs, as_of)
    if not evs:
        return []
    return extra_factors(_raw_bars(lake, instrument_id, as_of), evs, all_evs,
                         _ingested_if_needed(lake, instrument_id, evs, all_evs))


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
    return adjust(bars, evs, all_evs, _ingested_if_needed(lake, instrument_id, evs, all_evs)) if evs else bars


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
