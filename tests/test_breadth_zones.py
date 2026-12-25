"""Market breadth and price zones (rules in DECISIONS.md, 25 Dec 2026), with round numbers on made-up data only."""

from datetime import date, datetime, timedelta, timezone

import pyarrow as pa
import pytest

from smt import levels as lv
from smt.analysts import market_activity as ma
from smt.analysts.base import AnalystContext
from smt.data.lake import Lake
from smt.levels import Zone
from smt.store import FeatureStore

UTC = timezone.utc
AS_OF = date(2026, 6, 30)


# ---------------------------------------------------------------- swings and zones

def test_swing_detection_first_equal_close_counts_and_no_look_ahead():
    closes = [0, 1, 3, 3, 1, 0, 0, 1, 2, 3, 4]
    # index 2: highest of indices 0-4, and the first 3; index 3 is the second 3, so not a swing
    # index 5: lowest of 3-7, the first 0; the last 2 days (indices 9, 10) have no full window
    assert lv.swings(closes, half=2) == [(2, 3, "high"), (5, 0, "low")]


def test_swing_with_the_21_day_window():
    closes = list(range(21)) + list(range(19, -1, -1))  # up to 20 at index 20, then down to 0
    assert lv.swings(closes) == [(20, 20, "high")]  # ends have no full 10-day window on both sides


def test_zone_merge_within_two_percent_of_the_lowest_level():
    zs = lv.zones([111, 100, 102, 102.5, 110])
    # 100: 102 is exactly 2% above, joins; 102.5 is above 102 (2% of 100), starts a zone; 110 and 111 (110 x 1.02 = 112.2)
    assert zs == [Zone(101, 100, 102, 2), Zone(102.5, 102.5, 102.5, 1), Zone(110.5, 110, 111, 2)]


def test_nearest_support_and_resistance():
    zs = [Zone(90, 90, 90, 3), Zone(100, 100, 100, 4), Zone(120, 120, 120, 3)]
    assert lv.nearest(zs, 100) == (zs[1], zs[2])  # a zone at the close is support
    assert lv.nearest(zs, 80) == (None, zs[0])


def test_zone_view_at_its_edges():
    sup = [Zone(100, 100, 100, 3)]
    assert lv.zone_view(103, sup) == "positive"  # exactly 3% above
    assert lv.zone_view(100, sup) == "positive"  # at the zone
    assert lv.zone_view(103.01, sup) == "neutral"  # just over 3%
    assert lv.zone_view(101, [Zone(100, 100, 100, 2)]) == "neutral"  # only 2 touches
    res = [Zone(206, 206, 206, 3)]
    assert lv.zone_view(200, res) == "negative"  # exactly 3% below
    assert lv.zone_view(199.9, res) == "neutral"  # just over 3%
    assert lv.zone_view(206, res) == "positive"  # a zone at the close is support, not resistance
    assert lv.zone_view(101, sup + [Zone(103, 103, 103, 3)]) == "neutral"  # both at once


def test_breadth_view_at_its_edges():
    assert lv.breadth_view(0.61, 0.50) == "positive"
    assert lv.breadth_view(0.60, 0.50) == "neutral"  # exactly 60%
    assert lv.breadth_view(0.61, 0.61) == "neutral"  # not rising
    assert lv.breadth_view(0.39, 0.50) == "negative"
    assert lv.breadth_view(0.40, 0.50) == "neutral"  # exactly 40%
    assert lv.breadth_view(0.39, 0.39) == "neutral"  # not falling
    assert lv.breadth_view(None, 0.5) == "neutral"


# ---------------------------------------------------------------- breadth on a 5-stock fake universe

N = 260  # days of prices per stock: enough for the 200-day average and 52-week highs and lows
SERIES = {  # last close vs earlier ones
    "AAA": [100.0] * (N - 1) + [110.0],  # flat, then up on the last day: above both averages, a 52-week high
    "BBB": [100.0] * (N - 1) + [90.0],  # flat, then down: below, a 52-week low
    "CCC": [float(i + 1) for i in range(N)],  # rising every day
    "DDD": [float(N - i) for i in range(N)],  # falling every day
    "EEE": [100.0] * (N - 1) + [120.0],  # flat, then up: above, a 52-week high
}


def _lake(tmp_path):
    lake = Lake(tmp_path / "lake")
    n = N
    days = [AS_OF - timedelta(days=n - 1 - i) for i in range(n)]
    rows = []
    for iid, closes in [("IDX:NIFTY50", [1000.0] * n)] + [(f"INE{s}", c[-n:]) for s, c in SERIES.items()]:
        for d, c in zip(days, closes):
            rows.append({"instrument_id": iid, "exchange": "NSE", "trade_date": d, "price_basis": "adjusted",
                         "open": c, "high": c, "low": c, "close": c, "volume": 1_000_000, "source": "t",
                         "source_ref": None, "published_at": datetime(d.year, d.month, d.day, 10, tzinfo=UTC),
                         "ingested_at": datetime(2026, 7, 1, tzinfo=UTC), "raw_sha256": "p", "schema_version": 2})
    lake.write("prices_daily", pa.Table.from_pylist(rows), "p")
    members = [{"index_id": "IDX:NIFTY100", "instrument_id": f"INE{s}", "valid_from": date(2026, 6, 1),
                "valid_to": None, "industry": "Testing", "source": "t", "source_ref": s,
                "published_at": datetime(2026, 6, 1, tzinfo=UTC), "ingested_at": datetime(2026, 6, 1, tzinfo=UTC),
                "raw_sha256": "m", "schema_version": 2} for s in SERIES]
    lake.write("index_members", pa.Table.from_pylist(members), "m")
    return lake


def test_breadth_percentages_on_five_stocks(tmp_path, monkeypatch):
    monkeypatch.setattr(ma, "MIN_UNIVERSE", 5)
    monkeypatch.setattr("smt.assumptions.load_sector_map", lambda *a, **k: {})
    lake = _lake(tmp_path)
    b = ma.market_breadth(lake, AS_OF)
    assert b["pct200"] == pytest.approx(0.6)  # AAA, CCC, EEE of 5
    assert b["pct50"] == pytest.approx(0.6)
    assert b["pct200_before"] == pytest.approx(0.2)  # 20 days earlier only CCC (flat closes equal their average)
    assert b["ad_20d"] == 1  # AAA +1, BBB -1, CCC +20, DDD -20, EEE +1
    assert (b["highs"], b["lows"], b["n_hl"]) == (3, 2, 5)
    assert b["sectors"] == {"Testing": (pytest.approx(0.6), 5)}
    assert b["view"] == "neutral"  # exactly 60% is not above 60%

    store = FeatureStore()
    r = ma.breadth(AnalystContext(symbol="AAA", as_of=AS_OF, store=store, lake=lake, instrument_id="INEAAA"))
    assert ("60% above their 200-day average (20% on 2026-06-10), 60% above their 50-day average. Advance-decline "
            "over the last 20 trading days +1. New 52-week highs minus lows +1 (3 highs, 2 lows, of 5).") in r.finding
    assert "This stock's sector (Testing, 5 members): 60% above the 200-day average." in r.finding
    assert all(v.direction.value == "neutral" for v in r.views)
    assert [e.ref for e in r.evidence] == ["prices_daily/IDX:NIFTY50"]  # a stored price the review can check
    assert store.get_feature_asof("INEAAA", "br_pct_above_200d", AS_OF)["value"] == pytest.approx(0.6)


def test_breadth_not_computed_below_the_minimum(tmp_path, monkeypatch):
    monkeypatch.setattr("smt.assumptions.load_sector_map", lambda *a, **k: {})
    lake = _lake(tmp_path)  # 5 members, the real minimum is 10
    r = ma.breadth(AnalystContext(symbol="AAA", as_of=AS_OF, store=FeatureStore(), lake=lake, instrument_id="INEAAA"))
    assert r.finding.startswith("Market breadth not computed") and not r.evidence


def test_price_zones_analyst_round_numbers(tmp_path):
    # a stock that swings between 100 and 120 every 40 days, last close 102: three swing lows at 100 (3% band)
    lake2 = Lake(tmp_path / "lake2")
    wave = ([100 + i for i in range(21)] + [120 - i for i in range(1, 20)]) * 6  # 240 days: lows at 100, highs at 120
    closes = [100.0] * 20 + [float(x) for x in wave] + [101.0, 102.0]
    days = [AS_OF - timedelta(days=len(closes) - 1 - i) for i in range(len(closes))]
    rows = [{"instrument_id": "INEZZZ", "exchange": "NSE", "trade_date": d, "price_basis": "adjusted", "open": c,
             "high": c, "low": c, "close": c, "volume": 100_000, "source": "t", "source_ref": None,
             "published_at": datetime(d.year, d.month, d.day, 10, tzinfo=UTC),
             "ingested_at": datetime(2026, 7, 1, tzinfo=UTC), "raw_sha256": "z", "schema_version": 2}
            for d, c in zip(days, closes)]
    lake2.write("prices_daily", pa.Table.from_pylist(rows), "z")
    store = FeatureStore()
    r = ma.price_zones(AnalystContext(symbol="ZZZ", as_of=AS_OF, store=store, lake=lake2, instrument_id="INEZZZ"))
    f = lambda n: store.get_feature_asof("INEZZZ", n, AS_OF)["value"]  # noqa: E731
    assert f("pz_support") == pytest.approx(100) and f("pz_support_touches") >= 3
    assert f("pz_support_dist") == pytest.approx(0.02)  # 102 / 100 - 1
    assert f("pz_resistance") == pytest.approx(120) and f("pz_resistance_dist") == pytest.approx(120 / 102 - 1)
    assert r.views[0].direction.value == "positive"  # 2% above a support with 3+ touches
    assert "price levels, not a forecast" in r.finding and "Liquidity: median daily traded value over 60 days" in r.finding
    assert [v.direction.value for v in r.views[1:]] == ["neutral", "neutral"]


def test_calibrate_only_refuses_write_and_unknown_names(capsys):
    from smt.calibrate import main
    with pytest.raises(SystemExit):
        main(["market_activity", "--index", "IDX:NIFTY100", "--only", "breadth", "--write"])
    assert "--only cannot be used with --write" in capsys.readouterr().err
    with pytest.raises(SystemExit):
        main(["market_activity", "--index", "IDX:NIFTY100", "--only", "breadth,nope"])
    assert "not in market_activity: nope" in capsys.readouterr().err


def test_breadth_earlier_value_missing_is_not_available_and_neutral(tmp_path, monkeypatch):
    # 210 days per stock: 200-day averages today, but not 20 trading days earlier (only 190 closes then)
    monkeypatch.setattr(ma, "MIN_UNIVERSE", 5)
    monkeypatch.setattr("smt.assumptions.load_sector_map", lambda *a, **k: {})
    monkeypatch.setattr(__import__(__name__), "N", 210)
    lake = _lake(tmp_path)
    store = FeatureStore()
    r = ma.breadth(AnalystContext(symbol="AAA", as_of=AS_OF, store=store, lake=lake, instrument_id="INEAAA"))
    assert "(not available: under 10 members had 200 days on 2026-06-10)" in r.finding
    assert all(v.direction.value == "neutral" for v in r.views)
    assert store.get_feature_asof("INEAAA", "br_pct_above_200d_20d_ago", AS_OF) is None


def test_index_forward_by_view_round_numbers():
    from smt.calibrate import index_forward_by_view
    from smt.data.prices import Bar
    bars = [Bar(date(2020, 1, 1) + timedelta(days=i), 100.0 + i, 1) for i in range(600)]
    got = index_forward_by_view(bars, {bars[0].d: "positive", bars[100].d: "negative"})
    assert got[("short", "positive")] == [pytest.approx(184 / 100 - 1)]  # 84 days later: 184
    assert got[("mid", "negative")] == [pytest.approx(389 / 200 - 1)]  # 189 days after 200
    assert got[("long", "positive")] == [pytest.approx(600 / 100 - 1)]  # 500 days later: 599 + 1
    assert ("long", "negative") not in got  # 100 + 500 is past the last bar


def test_calibrate_only_message_never_suggests_write():
    import inspect
    from smt import calibrate
    assert "A test of some analysts (--only) is never saved" in inspect.getsource(calibrate.main)
