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
    assert x == pytest.approx(200 / 230) and notes[1:] == []  # reference 400 x 0.5 on the stored basis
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
    assert [(r[0], r[2], round(r[5], 4), r[7]) for r in rows] == [("TMPV", days[15], 0.15, "A+B")]  # the ex-date is left out
    assert "Found: 1 day(s) in 1 stock(s) (rule A 1, rule B 1, both 1)." in render_price_jumps(rows, 1, date(2026, 12, 25))
    line, = adjusted_lines(lake, "INETMPV", date(2025, 10, 20))
    assert line == ("demerger, ex-date 2025-10-14: closes before it x 0.8000 (reference price 400.00 / stored close "
                    "500.00 on 2025-10-13); source: example: test; warning: no event-day close in the registry: factor "
                    "= reference price / stored close before the ex-date, which assumes the stored series carries no "
                    "other adjustment between the two days")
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
    assert notes[1:] == [f"a later split on {split.ex_date} is not applied to the reference price: the stored rows were "
                     f"ingested {b[2].d}, not after it, so the stored basis may not include it"]
    (_, x, _, notes), = extra_factors(b, [dem], [dem, split], None)  # ingestion unknown: same
    assert x == pytest.approx(0.8) and "ingested at an unknown date" in notes[1]


def test_two_price_events_always_warn():
    b = bars([500.0, 500.0, 396.0, 400.0, 360.0])
    first, second = ev(b[2].d, "demerger", 660, 400), ev(b[4].d, "merger", 400, 360)
    fs = extra_factors(b, [first, second], [first, second])
    assert len(fs) == 2 and all("this stock has 2 demergers or mergers in the registry" in n[1] for _, _, _, n in fs)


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
    assert x == pytest.approx(200 / 500) and notes[1:] == []
    (e, x, bar, notes), = load("2025-11-01")  # ingested on the split's ex-date: not after it, so not scaled
    assert x == pytest.approx(400 / 500) and "ingested 2025-11-01, not after it" in notes[1]


# ---------------------------------------------------------------- part 3 (27 Dec 2026): event-day close

def evc(ex, prev, ref, close):
    return Event(ex, "demerger", prev, ref, 0.0, "", close)


def test_event_close_factor_below_one():
    # real: previous 1000, discovered 500, event-day close 510 (+2%). Stored (partly adjusted): 600 then 510
    b = bars([600.0, 600.0, 510.0])
    (e, x, bar, notes), = extra_factors(b, [evc(b[2].d, 1000, 500, 510)], [])
    assert x == pytest.approx(510 / (1.02 * 600)) and notes == []  # 0.8333
    got = adjust(b, [evc(b[2].d, 1000, 500, 510)])
    assert got[2].close / got[1].close - 1 == pytest.approx(0.02)


def test_event_close_factor_above_one_when_the_source_over_adjusted():
    # real: discovered 500, event-day close 490 (-2%). Stored over-adjusted: 400 then 490 (+22.5%)
    b = bars([400.0, 400.0, 490.0])
    (e, x, bar, notes), = extra_factors(b, [evc(b[2].d, 1000, 500, 490)], [])
    assert x == pytest.approx(490 / (0.98 * 400)) and x > 1 and notes == []  # 1.25
    got = adjust(b, [evc(b[2].d, 1000, 500, 490)])
    assert got[2].close / got[1].close - 1 == pytest.approx(-0.02)


def test_event_close_factor_ignores_other_adjustments_in_the_stored_series():
    # the same stored day after a later 1:1 bonus halved everything: the factor does not change
    b, half = bars([600.0, 600.0, 510.0]), bars([300.0, 300.0, 255.0])
    e, bonus = evc(b[2].d, 1000, 500, 510), ev(b[2].d + timedelta(days=90), "bonus", 1000, 500)
    assert extra_factors(half, [e], [e, bonus])[0][1] == pytest.approx(extra_factors(b, [e], [e])[0][1])
    day = {x.d: _epoch(x.d + timedelta(days=200)) for x in half}  # both rows downloaded after the bonus
    assert extra_factors(half, [e], [e, bonus], day)[0][3] == []  # same side of it: no warning


def test_no_event_close_keeps_the_old_method_with_a_warning():
    b = bars([500.0, 396.0])
    (e, x, bar, notes), = extra_factors(b, [ev(b[1].d, "demerger", 660, 400)], [])
    assert x == pytest.approx(0.8)
    assert notes == ["no event-day close in the registry: factor = reference price / stored close before the ex-date, "
                     "which assumes the stored series carries no other adjustment between the two days"]


def test_event_close_but_no_stored_ex_date_close_falls_back_with_a_warning():
    b = [Bar(date(2025, 10, 10), 500.0, 1), Bar(date(2025, 10, 15), 400.0, 1)]  # the ex-date 14 Oct is not stored
    (e, x, bar, notes), = extra_factors(b, [evc(date(2025, 10, 14), 660, 400, 396)], [])
    assert x == pytest.approx(0.8) and notes[0].startswith("no stored close on the ex-date:")


def test_event_day_close_must_be_positive(tmp_path):
    path = _registry(tmp_path, event_day_close=0)
    with pytest.raises(ValueError, match="event_day_close must be above 0"):
        CorporateActionsRegistry(path).parse(path.read_bytes())


def test_event_close_through_the_lake_and_page_line(tmp_path):
    from smt.data_office import adjusted_lines
    closes = [500.0] * 13 + [396.0, 400.0]  # stored 13 Oct 500, 14 Oct 396
    lake, days = _lake(tmp_path, closes)
    ingest(CorporateActionsRegistry(_registry(tmp_path, event_day_close=404.0)), lake)  # real day: 404 / 400 = +1%
    clear_actions(lake)
    got = load_bars(lake, "INETMPV", date(2025, 10, 15))
    assert got[13].close / got[12].close - 1 == pytest.approx(0.01)
    assert got[0].close == pytest.approx(500 * 396 / (1.01 * 500))
    line, = adjusted_lines(lake, "INETMPV", date(2025, 10, 15))
    assert line.startswith("demerger, ex-date 2025-10-14: closes before it x 0.7842 (ex-date return set to event-day "
                           "close 404.00 / reference price 400.00 - 1 = +1.00%; stored close before it 500.00 on "
                           "2025-10-13); source: example: test")
    assert "warning" not in line


def test_jump_rule_b_catches_a_big_day_on_a_big_index_day(tmp_path):
    from smt.data_cli import price_jumps
    lake = Lake(tmp_path / "lake")
    days = [D0 + timedelta(days=i) for i in range(3)]
    rows = []
    for iid, cs in (("INEX", [100.0, 100.0, 75.0]), ("IDX:NIFTY50", [1000.0, 1000.0, 968.0])):  # -25% vs -3.2%
        for d, c in zip(days, cs):
            rows.append({"instrument_id": iid, "exchange": "NSE", "trade_date": d, "price_basis": "adjusted", "open": c,
                         "high": c, "low": c, "close": c, "volume": 1, "source": "t", "source_ref": None,
                         "published_at": datetime(d.year, d.month, d.day, 12, tzinfo=UTC),
                         "ingested_at": datetime(2025, 11, 1, tzinfo=UTC), "raw_sha256": "p", "schema_version": 2})
    lake.write("prices_daily", pa.Table.from_pylist(rows), "p")
    (row,) = price_jumps(lake, [("INEX", "X")])
    assert row[2] == days[2] and row[7] == "B"  # rule A misses it (index moved 3.2%)


def test_migrate_corporate_actions_v2_to_v3(tmp_path):
    from smt.data import migrate
    from smt.data.contract import DATASETS
    src = Lake(tmp_path / "old")
    ingest(CorporateActionsRegistry(_registry(tmp_path)), src)
    v3 = src.canonical / "corporate_actions" / "v3"
    v3.rename(src.canonical / "corporate_actions" / "v2")  # pretend it was written under version 2
    dst = Lake(tmp_path / "new")
    (dst.root / "raw").mkdir(parents=True, exist_ok=True)
    stats = migrate.rebuild(src, dst, "corporate_actions", 2)
    assert stats["rows written"] == 1
    res = migrate.compare(src, dst, "corporate_actions", 2)
    assert (res["rows before"], res["rows after"], res["differences"]) == (1, 1, [])
    assert DATASETS["corporate_actions"].version == 3


def test_event_close_warns_when_the_two_stored_closes_straddle_a_later_event():
    b = bars([300.0, 300.0, 510.0])  # T-1 downloaded after a later bonus (halved), T before it (not halved)
    e, bonus = evc(b[2].d, 1000, 500, 510), ev(b[2].d + timedelta(days=90), "bonus", 1000, 500)
    ing = {b[1].d: _epoch(b[2].d + timedelta(days=200)), b[2].d: _epoch(b[2].d)}
    (_, x, _, notes), = extra_factors(b, [e], [e, bonus], ing)
    assert "on different sides of it, so they may be on different bases" in notes[0]
    (_, _, _, notes), = extra_factors(b, [e], [e, bonus], None)
    assert "download dates of the two stored closes unknown" in notes[0]


def test_event_close_keeps_the_two_price_events_warning():
    b = bars([600.0, 600.0, 510.0, 500.0, 450.0])
    first, second = evc(b[2].d, 1000, 500, 510), ev(b[4].d, "merger", 500, 450)
    ing = {x.d: _epoch(x.d) for x in b}
    (_, _, _, notes), = extra_factors(b, [first], [first, second], ing)
    assert any("this stock has 2 demergers or mergers" in n for n in notes)


def test_unmigrated_corporate_actions_stop_the_run(tmp_path):
    lake, _ = _lake(tmp_path, [500.0, 400.0])
    ingest(CorporateActionsRegistry(_registry(tmp_path)), lake)
    (lake.canonical / "corporate_actions" / "v3").rename(lake.canonical / "corporate_actions" / "v2")
    clear_actions(lake)
    with pytest.raises(RuntimeError, match="corporate_actions v3 is empty but v2 has rows"):
        load_bars(lake, "INETMPV", date(2025, 10, 20))


# ---------------------------------------------------------------- part 4 (30 Dec 2026): basis entries

def _basis(**over):
    return {"symbol": "TMPV", "instrument_id": "INETMPV", "ex_date": "2025-10-20", "type": "bonus", "ratio": "1:1",
            "already_in_stored_prices": True, "source_urls": ["https://example.com/bonus"], "added_on": "2026-12-30",
            **over}


def _write(path, *entries):
    path.write_text(json.dumps({"name": "c", "version": "t", "actions": list(entries)}))
    return path


def test_basis_entry_changes_no_price_no_factor_and_gives_no_warning(tmp_path):
    from smt.data_office import adjusted_lines
    closes = [500.0] * 13 + [396.0] + [400.0] * 5 + [404.0]  # demerger 14 Oct; bonus ex-date 20 Oct, already carried
    dem = json.loads(_registry(tmp_path, event_day_close=404.0).read_text())["actions"][0]
    got = {}
    for name, entries in (("without", [dem]), ("with", [dem, _basis()])):
        lake, _ = _lake(tmp_path / name, closes)
        ingest(CorporateActionsRegistry(_write(tmp_path / f"{name}.json", *entries)), lake)
        clear_actions(lake)
        got[name] = (load_bars(lake, "INETMPV", date(2025, 10, 20)), adjusted_lines(lake, "INETMPV", date(2025, 10, 20)))
    assert got["with"] == got["without"]
    assert got["with"][0][0].close == pytest.approx(500 * 396 / (1.01 * 500))  # only the demerger's factor
    assert len(got["with"][1]) == 1 and "warning" not in got["with"][1][0]
    row, = lake.query(f"SELECT prev_close, ref_price, event_close, ratio_num, ratio_den FROM "
                      f"{lake.read_sql('corporate_actions')} WHERE action_type = 'bonus'")
    assert row == (None, None, None, 1.0, 1.0)  # stored as a record, prices missing (not zero)


@pytest.mark.parametrize("over, match", [
    ({"type": "demerger"}, "only for a split or bonus"),
    ({"previous_close": 800.0, "reference_price": 400.0}, "without prices"),
    ({"event_day_close": 404.0}, "without prices"),
    ({"ratio": None}, "missing ratio"),
    ({"source_urls": []}, "missing source_urls"),
    ({"already_in_stored_prices": False}, "missing previous_close, reference_price"),
])
def test_bad_basis_entries_are_refused(tmp_path, over, match):
    path = _write(tmp_path / "r.json", _basis(**over))
    with pytest.raises(ValueError, match=match):
        CorporateActionsRegistry(path).parse(path.read_bytes())


def test_basis_text_warns_when_the_rows_were_not_downloaded_after_the_ex_date(tmp_path):
    from smt.data_cli import basis_text
    lake, _ = _lake(tmp_path, [500.0] * 5)  # stored rows 1 to 5 Oct 2025, downloaded 1 Nov 2025 (see _lake)
    assert basis_text(lake, "INETMPV", date(2025, 10, 5)) == (
        "basis entry, already in the stored prices: no factor applied (stored closes before it downloaded from "
        "2025-11-01 on)")
    assert "WARNING: not all downloaded after the ex-date" in basis_text(lake, "INETMPV", date(2025, 11, 1))
    assert basis_text(lake, "INETMPV", date(2025, 10, 1)).endswith("no stored close before it")


def test_real_registry_reliance_bonus_is_a_basis_entry():
    rows = CorporateActionsRegistry().parse(CorporateActionsRegistry().fetch())
    b, = [r for r in rows if r["instrument_id"] == "INE002A01018" and r["action_type"] == "bonus"]
    assert (b["ex_date"], b["ratio_num"], b["ratio_den"], b["prev_close"], b["ref_price"], b["event_close"]) == \
        (date(2024, 10, 28), 1.0, 1.0, None, None, None)
    assert "https://zerodha.com/z-connect/updates/reliance-industries-bonus-issue" in b["source_ref"]


def test_reliance_demerger_keeps_its_event_day_close():
    # events() skips the bonus basis entry, so without this field the factor would be 2,580 / 1,354.40 = 1.905
    raw = json.loads(CorporateActionsRegistry().fetch())["actions"]
    dem, = [a for a in raw if a["symbol"] == "RELIANCE" and a["type"] == "demerger"]
    assert dem["event_day_close"] == 2624.0
    b = [Bar(date(2023, 7, 19), 1354.40, 1), Bar(date(2023, 7, 20), 1309.90, 1)]  # stored closes
    e = Event(date(2023, 7, 20), "demerger", dem["previous_close"], dem["reference_price"], 0.0, "", dem["event_day_close"])
    assert extra_factors(b, [e], [e])[0][1] == pytest.approx(0.9509, abs=5e-5)


def test_agent_tree_has_no_literal_newline_between_entries():
    from pathlib import Path
    text = (Path(__file__).resolve().parent.parent / "docs" / "agent_tree.html").read_text()
    assert "],\\n" not in text  # a typed backslash-n there is a script error: the whole page stays empty
