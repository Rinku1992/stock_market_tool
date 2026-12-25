"""Corporate action resolver, part 1 (25 Dec 2026): registry -> corporate_actions, adjustment on read in load_bars.
Round numbers on made-up data only."""

import json
from datetime import date, datetime, timedelta, timezone

import pyarrow as pa
import pytest

from smt.data.adapter import ingest
from smt.data.lake import Lake
from smt.data.prices import Bar, Event, _raw_bars, adjust, clear_actions, extra_factors, load_bars
from smt.sources.corporate_actions import CorporateActionsRegistry

UTC = timezone.utc
D0 = date(2025, 10, 1)
EX = date(2025, 10, 14)


def ev(ex, kind, prev, ref):
    return Event(ex, kind, prev, ref, 0.0, "")


def bars(closes, start=date(2025, 10, 10)):
    return [Bar(start + timedelta(days=i), c, 100) for i, c in enumerate(closes)]


# ---------------------------------------------------------------- the factor, pure

def test_split_factor_on_an_unadjusted_series():
    b = bars([1000.0, 1000.0, 202.0])  # 1:5 split on the third day, previous close 1000, reference 200
    got = adjust(b, [ev(b[2].d, "split", 1000, 200)])
    assert [x.close for x in got] == pytest.approx([200.0, 200.0, 202.0])  # ex-day return +1%, not -79.8%
    assert [x.volume for x in got] == [100, 100, 100]  # volume left as stored


def test_bonus_factor():
    b = bars([500.0, 252.5])  # 1:1 bonus: reference 250
    got = adjust(b, [ev(b[1].d, "bonus", 500, 250)])
    assert got[0].close == pytest.approx(250.0) and got[1].close / got[0].close - 1 == pytest.approx(0.01)


def test_demerger_factor_on_a_partly_adjusted_series():
    # real previous close 660, reference 400; the stored series was only partly adjusted (500 before, 396 on the day)
    b = bars([500.0, 500.0, 396.0])
    got = adjust(b, [ev(b[2].d, "demerger", 660, 400)])
    assert got[0].close == pytest.approx(400.0)  # 500 x 400 / 500
    assert got[2].close / got[1].close - 1 == pytest.approx(-0.01)  # 396 / 400 - 1


def test_a_series_already_fully_adjusted_is_left_alone():
    b = bars([400.0, 396.0])
    assert adjust(b, [ev(b[1].d, "demerger", 660, 400)])[0].close == pytest.approx(400.0)  # factor 1


def _epoch(d):
    return datetime(d.year, d.month, d.day, 12, tzinfo=UTC).timestamp()


def test_later_split_puts_the_reference_price_on_the_stored_basis():
    # demerger on day 3 (real 660 -> reference 400); a 2:1 split on day 5 (800 -> 400); the stored rows were ingested
    # after the split, so the source applied it to all history: the demerger-day closes are halves (230, 198)
    b = bars([230.0, 230.0, 198.0, 400.0, 200.0])
    dem, split = ev(b[2].d, "demerger", 660, 400), ev(b[4].d, "split", 800, 400)
    ingested = {x.d: _epoch(b[4].d + timedelta(days=1)) for x in b}  # ingested the day after the split
    (e, x, bar, notes), = extra_factors(b[:3], [dem], [dem, split], ingested)
    assert x == pytest.approx(200 / 230) and notes == []  # reference 400 x 0.5 on the stored basis
    got = adjust(b[:3], [dem], [dem, split], ingested)
    assert got[2].close / got[1].close - 1 == pytest.approx(-0.01)


# ---------------------------------------------------------------- through the lake: registry, point in time, raw rows

def _lake(tmp_path, closes):
    lake = Lake(tmp_path / "lake")
    days = [D0 + timedelta(days=i) for i in range(len(closes))]
    rows = []
    for iid, cs in (("INETMPV", closes), ("IDX:NIFTY50", [1000.0] * len(closes))):
        for d, c in zip(days, cs):
            rows.append({"instrument_id": iid, "exchange": "NSE", "trade_date": d, "price_basis": "adjusted", "open": c,
                         "high": c, "low": c, "close": c, "volume": 100, "source": "t", "source_ref": None,
                         "published_at": datetime(d.year, d.month, d.day, 12, tzinfo=UTC),
                         "ingested_at": datetime(2025, 11, 1, tzinfo=UTC), "raw_sha256": "p", "schema_version": 2})
    lake.write("prices_daily", pa.Table.from_pylist(rows), "p")
    return lake, days


def _registry(tmp_path, **over):
    entry = {"symbol": "TMPV", "instrument_id": "INETMPV", "ex_date": str(EX), "type": "demerger", "ratio": "1:1",
             "previous_close": 660.0, "reference_price": 400.0, "sources": ["example: test"], "added_on": "2026-12-25",
             **over}
    path = tmp_path / "corporate_actions.json"
    path.write_text(json.dumps({"name": "corporate_actions", "version": "t", "actions": [entry]}))
    return path


def test_registry_loads_and_adjusts_on_read_point_in_time(tmp_path):
    closes = [500.0] * 13 + [396.0, 400.0]  # 1 to 13 Oct at 500 (partly adjusted), 14 Oct 396, 15 Oct 400
    lake, days = _lake(tmp_path, closes)
    ingest(CorporateActionsRegistry(_registry(tmp_path)), lake)
    clear_actions(lake)
    row = lake.query(f"SELECT action_type, prev_close, ref_price, ratio_num, ratio_den, added_on, epoch(published_at) "
                     f"FROM {lake.read_sql('corporate_actions')}")[0]
    assert row[:6] == ("demerger", 660.0, 400.0, 1.0, 1.0, date(2026, 12, 25))
    assert row[6] == datetime(2025, 10, 14, 3, 30, tzinfo=UTC).timestamp()  # 09:00 India time on the ex-date
    after = load_bars(lake, "INETMPV", date(2025, 10, 15))
    assert after[0].close == pytest.approx(400.0) and after[13].close == 396.0
    assert after[13].close / after[12].close - 1 == pytest.approx(-0.01)
    before = load_bars(lake, "INETMPV", date(2025, 10, 13))  # the event is after as_of: not applied
    assert [b.close for b in before] == [500.0] * 13
    raw = [r[0] for r in lake.query(f"SELECT close FROM {lake.read_sql('prices_daily')} WHERE instrument_id = "
                                    "'INETMPV' ORDER BY trade_date")]
    assert raw == closes  # stored rows unchanged
    assert [b.close for b in _raw_bars(lake, "INETMPV", date(2025, 10, 15))] == closes


def test_registry_entry_missing_a_price_is_refused(tmp_path):
    with pytest.raises(ValueError, match="missing reference_price"):
        CorporateActionsRegistry(_registry(tmp_path, reference_price=None)).parse(_registry(tmp_path,
                                                                                            reference_price=None).read_bytes())


def test_page_line_and_jump_check(tmp_path):
    from smt.data_cli import price_jumps, render_price_jumps
    from smt.data_office import adjusted_lines

    closes = [500.0] * 13 + [396.0, 400.0, 460.0]  # 16 Oct: +15% on a flat index day, no registry event
    lake, days = _lake(tmp_path, closes)
    assert [r[2] for r in price_jumps(lake, [("INETMPV", "TMPV")])] == [EX, days[15]]  # before the registry
    ingest(CorporateActionsRegistry(_registry(tmp_path)), lake)
    clear_actions(lake)
    rows = price_jumps(lake, [("INETMPV", "TMPV")])
    assert [(r[0], r[2], round(r[5], 4)) for r in rows] == [("TMPV", days[15], 0.15)]  # the ex-date is left out
    assert "Found: 1 day(s) in 1 stock(s)." in render_price_jumps(rows, 1, date(2026, 12, 25))
    line, = adjusted_lines(lake, "INETMPV", date(2025, 10, 20))
    assert line == ("demerger, ex-date 2025-10-14: closes before it x 0.8000 (reference price 400.00 / stored close "
                    "500.00 on 2025-10-13); source: example: test")
    assert adjusted_lines(lake, "INETMPV", date(2025, 10, 13)) == []


def test_real_registry_file_parses():
    rows = CorporateActionsRegistry().parse(CorporateActionsRegistry().fetch())
    tmpv = next(r for r in rows if r["instrument_id"] == "INE155A01022")
    assert (tmpv["ex_date"], tmpv["action_type"], tmpv["prev_close"], tmpv["ref_price"]) == (EX, "demerger", 660.75, 400.0)


def test_later_split_after_the_rows_were_ingested_is_not_used_and_warns():
    # the stored rows were ingested before a 2:1 split that is already in the registry: no scaling, and a warning
    b = bars([500.0, 500.0, 396.0])
    dem, split = ev(b[2].d, "demerger", 660, 400), ev(b[2].d + timedelta(days=30), "split", 800, 400)
    ingested = {x.d: _epoch(b[2].d) for x in b}
    (e, x, bar, notes), = extra_factors(b, [dem], [dem, split], ingested)
    assert x == pytest.approx(400 / 500)  # not 200 / 500
    assert notes == [f"a later split on {split.ex_date} is not applied to the reference price: the stored rows were "
                     f"ingested {b[2].d}, not after it, so the stored basis may not include it"]
    (_, x, _, notes), = extra_factors(b, [dem], [dem, split], None)  # ingestion unknown: same
    assert x == pytest.approx(0.8) and "ingested at an unknown date" in notes[0]


def test_two_price_events_always_warn():
    b = bars([500.0, 500.0, 396.0, 400.0, 360.0])
    first, second = ev(b[2].d, "demerger", 660, 400), ev(b[4].d, "merger", 400, 360)
    fs = extra_factors(b, [first, second], [first, second])
    assert len(fs) == 2 and all("this stock has 2 demergers or mergers in the registry" in n[0] for _, _, _, n in fs)


def test_later_demerger_gives_a_warning_on_the_page(tmp_path):
    from smt.data_office import adjusted_lines
    closes = [500.0] * 13 + [396.0, 400.0]
    lake, days = _lake(tmp_path, closes)
    path = tmp_path / "corporate_actions.json"
    base = {"symbol": "TMPV", "instrument_id": "INETMPV", "ratio": "1:1", "sources": ["example: test"],
            "added_on": "2026-12-25"}
    path.write_text(json.dumps({"name": "c", "version": "t", "actions": [
        {**base, "ex_date": str(EX), "type": "demerger", "previous_close": 660.0, "reference_price": 400.0},
        {**base, "ex_date": "2026-03-02", "type": "merger", "previous_close": 100.0, "reference_price": 90.0}]}))
    ingest(CorporateActionsRegistry(path), lake)
    clear_actions(lake)
    line, = adjusted_lines(lake, "INETMPV", date(2025, 10, 20))  # the merger is after as_of: one line
    assert line.endswith("warning: this stock has 2 demergers or mergers in the registry (merger on 2026-03-02 besides "
                         "this one); a later one is not put on the stored basis, so this factor may be off")


def test_real_registry_has_urls_and_vedl():
    rows = {r["instrument_id"]: r for r in CorporateActionsRegistry().parse(CorporateActionsRegistry().fetch())}
    v = rows["INE205A01025"]
    assert (v["ex_date"], v["action_type"], v["prev_close"], v["ref_price"], v["ratio_num"]) == \
        (date(2026, 4, 30), "demerger", 773.6, 289.5, None)
    assert rows["INE155A01022"]["source_ref"].startswith("https://www.autocarpro.in/news/")
    assert "https://www.angelone.in/news/stocks/" in v["source_ref"]


def test_guard_reads_ingestion_from_the_lake_and_is_strict(tmp_path):
    # stored rows ingested 1 Nov 2025 (see _lake); a later 2:1 split in the registry
    from smt.data.prices import applied
    closes = [500.0] * 13 + [396.0, 400.0]
    base = {"symbol": "TMPV", "instrument_id": "INETMPV", "ratio": "1:1", "sources": ["example: test"],
            "added_on": "2026-12-25"}

    def load(split_ex):  # a fresh lake per case, so only one later split is in the registry
        lake, _ = _lake(tmp_path / split_ex, closes)
        path = tmp_path / split_ex / "corporate_actions.json"
        path.write_text(json.dumps({"name": "c", "version": "t", "actions": [
            {**base, "ex_date": str(EX), "type": "demerger", "previous_close": 660.0, "reference_price": 400.0},
            {**base, "ex_date": split_ex, "type": "split", "ratio": "2:1", "previous_close": 800.0,
             "reference_price": 400.0}]}))
        ingest(CorporateActionsRegistry(path), lake)
        clear_actions(lake)
        return applied(lake, "INETMPV", date(2025, 10, 20))

    (e, x, bar, notes), = load("2025-10-31")  # rows ingested 1 Nov, after the split: scaled
    assert x == pytest.approx(200 / 500) and notes == []
    (e, x, bar, notes), = load("2025-11-01")  # ingested on the split's ex-date: not after it, so not scaled
    assert x == pytest.approx(400 / 500) and "ingested 2025-11-01, not after it" in notes[0]
