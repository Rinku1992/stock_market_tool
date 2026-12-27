"""Compared to what (25 Dec 2026): round numbers on made-up series only."""

from datetime import date, datetime, timedelta, timezone

import pyarrow as pa
import pytest

from smt import compare as cp
from smt.analysts.base import AnalystContext
from smt.analysts.compared import compared_to_what, sector_basket
from smt.data.lake import Lake
from smt.store import FeatureStore

UTC = timezone.utc
END = date(2026, 6, 30)


# ---------------------------------------------------------------- the maths, two made-up series

def test_return_drawdown_and_beta_on_two_series():
    bench = [100, 110, 99, 108.9]  # +10%, -10%, +10%
    stock = [100, 120, 96, 115.2]  # +20%, -20%, +20%: twice the index's moves
    assert cp.beta(stock, bench) == pytest.approx(2.0)
    assert cp.total_return(stock) == pytest.approx(0.152)
    assert cp.max_drawdown([100, 120, 90, 130]) == pytest.approx(-0.25)  # 120 -> 90
    assert cp.max_drawdown([100, 101, 102]) == 0.0
    assert cp.annualised(0.331, 3) == pytest.approx(0.10)  # 1.1 x 1.1 x 1.1 = 1.331


def test_one_year_measures_with_round_numbers():
    days = [END - timedelta(days=i) for i in range(365, -1, -1)]  # 30 Jun 2025 to 30 Jun 2026
    stock = [100.0] * 100 + [75.0] * 100 + [100.0] * 165 + [120.0]  # falls 25%, ends +20%
    bench = [100.0] * 365 + [110.0]  # ends +10%
    m = cp.measures(days, stock, bench, 1)
    assert (m["start"], m["end"]) == (date(2025, 6, 30), END)
    assert m["ret"] == pytest.approx(0.20) and m["bench_ret"] == pytest.approx(0.10)
    assert m["excess"] == pytest.approx(0.10)
    assert m["mdd"] == pytest.approx(-0.25) and m["bench_mdd"] == 0.0
    # only the last day has a full year behind it (its start is the first day): one rolling excess, +10%
    assert m["roll_n"] == 1 and m["roll_best"] == m["roll_worst"] == pytest.approx(0.10)
    assert cp.measures(days, stock, bench, 3) is None  # only one year of history


def test_rolling_excess_best_and_worst():
    days = [END - timedelta(days=i) for i in range(730, -1, -1)]  # two years
    stock = [100.0] * 500 + [130.0] * 231  # ends before the jump: 0% vs a flat index; ends after it: +30%
    bench = [100.0] * 731
    m = cp.measures(days, stock, bench, 1)
    assert m["roll_best"] == pytest.approx(0.30) and m["roll_worst"] == pytest.approx(0.0)


def test_equal_weight_basket_rebalanced_daily():
    d0, d1, d2 = date(2026, 1, 1), date(2026, 1, 2), date(2026, 1, 3)
    a = {d0: 100, d1: 110, d2: 121}  # +10%, +10%
    b = {d0: 50, d1: 45, d2: 49.5}  # -10%, +10%
    c = {d1: 10, d2: 12}  # joins on d1: counts from d2 (+20%)
    got = cp.equal_weight_basket([a, b, c])
    assert got[d0] == 100 and got[d1] == pytest.approx(100.0)  # (+10% - 10%) / 2 = 0
    assert got[d2] == pytest.approx(100 * (1 + (0.10 + 0.10 + 0.20) / 3))


def test_years_back_on_29_february():
    assert cp.years_back(date(2028, 2, 29), 1) == date(2027, 2, 28)


# ---------------------------------------------------------------- the analyst on a made-up lake

def _write(lake, series: dict[str, list[float]], n: int, skip_last=()):
    days = [END - timedelta(days=n - 1 - i) for i in range(n)]
    rows = []
    for iid, closes in series.items():
        for d, c in zip(days[-len(closes):], closes):
            if iid in skip_last and d == END:
                continue
            rows.append({"instrument_id": iid, "exchange": "NSE", "trade_date": d, "price_basis": "adjusted", "open": c,
                         "high": c, "low": c, "close": c, "volume": 1000, "source": "t", "source_ref": None,
                         "published_at": datetime(d.year, d.month, d.day, 10, tzinfo=UTC),
                         "ingested_at": datetime(2026, 7, 1, tzinfo=UTC), "raw_sha256": "p", "schema_version": 2})
    lake.write("prices_daily", pa.Table.from_pylist(rows), "p")


def _members(lake, sectors: dict[str, str]):
    rows = [{"index_id": "IDX:NIFTY100", "instrument_id": f"INE{s}", "valid_from": date(2026, 6, 1), "valid_to": None,
             "industry": sec, "source": "t", "source_ref": s, "published_at": datetime(2026, 6, 1, tzinfo=UTC),
             "ingested_at": datetime(2026, 6, 1, tzinfo=UTC), "raw_sha256": "m", "schema_version": 2}
            for s, sec in sectors.items()]
    lake.write("index_members", pa.Table.from_pylist(rows), "m")


def _ctx(lake, sym, store=None):
    return AnalystContext(symbol=sym, as_of=END, store=store or FeatureStore(), lake=lake, instrument_id=f"INE{sym}")


def test_sector_basket_leaves_the_stock_out(tmp_path, monkeypatch):
    monkeypatch.setattr("smt.assumptions.load_sector_map", lambda *a, **k: {})
    lake = Lake(tmp_path / "lake")
    n = 400
    flat, up = [100.0] * n, [100.0] * (n - 1) + [200.0]  # the stock doubles on the last day; the others stay flat
    series = {"IDX:NIFTY50": flat, "INEXXX": up, **{f"INE{s}": flat for s in ("AAA", "BBB", "CCC", "DDD", "EEE", "BNK")}}
    _write(lake, series, n)
    _members(lake, {"XXX": "Tech", "AAA": "Tech", "BBB": "Tech", "CCC": "Tech", "DDD": "Tech", "EEE": "Tech",
                    "BNK": "Banks"})
    sector, ids, basket = sector_basket(lake, "INEXXX", END)
    assert sector == "Tech" and sorted(ids) == ["INEAAA", "INEBBB", "INECCC", "INEDDD", "INEEEE"]
    assert basket[END] == pytest.approx(100.0)  # the stock's doubling is not in its own basket
    store = FeatureStore()
    r = compared_to_what(_ctx(lake, "XXX", store))
    f = lambda k: store.get_feature_asof("INEXXX", k, END)["value"]  # noqa: E731
    assert f("cw_ret_1y") == pytest.approx(1.0) and f("cw_sector_excess_1y") == pytest.approx(1.0)
    assert f("cw_nifty_excess_1y") == pytest.approx(1.0)
    assert "the Tech basket (5 Nifty 100 members, equal weight, this stock left out)" in r.finding
    assert "past prices, not a forecast; dividend basis not verified (stored prices may or may not take dividends out); today's index members (survivorship)" in r.finding
    assert all(v.direction.value == "neutral" for v in r.views) and r.limit_tests == []


def test_fewer_than_five_others_means_no_sector_basket(tmp_path, monkeypatch):
    monkeypatch.setattr("smt.assumptions.load_sector_map", lambda *a, **k: {})
    lake = Lake(tmp_path / "lake")
    flat = [100.0] * 400
    _write(lake, {"IDX:NIFTY50": flat, **{f"INE{s}": flat for s in ("XXX", "AAA", "BBB", "CCC", "DDD")}}, 400)
    _members(lake, {s: "Tech" for s in ("XXX", "AAA", "BBB", "CCC", "DDD")})
    store = FeatureStore()
    r = compared_to_what(_ctx(lake, "XXX", store))
    assert "No sector basket: Tech has 4 other Nifty 100 member(s) with current prices (needs 5)." in r.finding
    assert store.get_feature_asof("INEXXX", "cw_sector_ret_1y", END) is None


def test_short_history_shows_one_year_only(tmp_path, monkeypatch):
    monkeypatch.setattr("smt.assumptions.load_sector_map", lambda *a, **k: {})
    lake = Lake(tmp_path / "lake")
    _write(lake, {"IDX:NIFTY50": [100.0] * 1200, "INEXXX": [100.0] * 399 + [150.0]}, 1200)  # stock listed 400 days ago
    _members(lake, {"XXX": "Tech"})
    store = FeatureStore()
    r = compared_to_what(_ctx(lake, "XXX", store))
    first = END - timedelta(days=399)
    assert f"Against the Nifty 50, 3 years: not enough history (first shared close {first})." in r.finding
    assert store.get_feature_asof("INEXXX", "cw_nifty_excess_1y", END)["value"] == pytest.approx(0.5)
    assert store.get_feature_asof("INEXXX", "cw_ret_3y", END) is None
    assert f"1-year closes used: Rs 100.00 on {END - timedelta(days=365)} and Rs 150.00 on {END}." in r.finding


def test_page_tables_from_features():
    from smt.report import cw_tables
    vals = {"cw_ret_1y": 0.2, "cw_nifty_ret_1y": 0.1, "cw_nifty_excess_1y": 0.1, "cw_nifty_beta_1y": 2.0}
    (head, rows), = cw_tables(vals.get)  # no 3-year features: one table only
    assert head == ["1 year", "Stock (on Nifty 50 dates)", "Nifty 50", "Sector basket"]
    assert rows[0] == ["Price return", "+20.0%", "+10.0%", "not available"]
    assert rows[1] == ["Stock's excess return over it", "-", "+10.0%", "not available"]
    assert rows[4] == ["Stock's beta to it", "-", "2.00", "not available"]


def test_basket_note_reads_only_the_basket_sentence():
    import re
    text = ("Against the Nifty 50, 1 year (2025-11-13 to 2026-11-13): return -1.0%. Against the Information Technology "
            "basket (5 Nifty 100 members, equal weight, this stock left out), 1 year: return -2.0%.")
    m = re.search(r"Against the ((?:(?!Against the ).)+? basket \(\d+ Nifty 100 members)", text)
    assert m.group(1) == "Information Technology basket (5 Nifty 100 members"


def test_portfolio_page_has_the_one_year_excess_column(tmp_path):
    from test_portfolio import D, make_lake

    from smt.analysts import portfolio as pf
    from smt.graph import run
    from smt.report import PF_COLS, build_portfolio_page, portfolio_markdown
    lake = make_lake(tmp_path)
    book = pf.get_book(lake, D)
    runs = []
    for h in book.covered + book.not_covered:
        store = FeatureStore()
        runs.append((h, run(h.symbol, D, store, lake=lake, instrument_id=h.iid,
                            desks={"portfolio": [pf.position_size], "market_activity": [compared_to_what]}), store))
        got = store.get_feature_asof(h.iid, "cw_nifty_excess_1y", D)
        cell = next(r for r in build_portfolio_page(book, runs, "abc").rows if r[0] == h.symbol)[5]
        assert cell == ("not available" if got is None else f"{got['value']:+.1%}")
    # the test holdings have under a year of prices; a stored value shows as a signed share
    h, _, store = runs[0]
    store.put_feature(symbol=h.iid, name="cw_nifty_excess_1y", value=0.123, known_at=D, origin="code", source="t")
    page = build_portfolio_page(book, runs, "abc")
    assert next(r for r in page.rows if r[0] == h.symbol)[5] == "+12.3%"
    md = portfolio_markdown(page)
    assert "| Holding | Weight | Risk share | Sector | Gain | 1-year excess vs Nifty 50 |" in md
    assert PF_COLS[5] == "1-year excess vs Nifty 50"


def test_stock_figures_come_from_the_nifty_dates_only(tmp_path, monkeypatch):
    monkeypatch.setattr("smt.assumptions.load_sector_map", lambda *a, **k: {})
    lake = Lake(tmp_path / "lake")
    n = 400
    flat, up = [100.0] * n, [100.0] * (n - 1) + [200.0]
    series = {"IDX:NIFTY50": flat, "INEXXX": up, **{f"INE{s}": flat for s in ("AAA", "BBB", "CCC", "DDD", "EEE")}}
    _write(lake, series, n, skip_last=("IDX:NIFTY50",))  # the Nifty has no close on the last day
    _members(lake, {s: "Tech" for s in ("XXX", "AAA", "BBB", "CCC", "DDD", "EEE")})
    store = FeatureStore()
    r = compared_to_what(_ctx(lake, "XXX", store))
    f = lambda k: (store.get_feature_asof("INEXXX", k, END) or {}).get("value")  # noqa: E731
    assert f"Against the Nifty 50: no benchmark close on {END}, not computed." in r.finding
    assert f("cw_sector_excess_1y") == pytest.approx(1.0)  # the basket pass still runs
    assert f("cw_ret_1y") is None  # not taken from the sector pass
    from smt.report import cw_tables
    (head, rows), = cw_tables(f)
    assert rows[0][1:] == ["not available", "not available", "+0.0%"]
