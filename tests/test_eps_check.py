"""EPS hand check (smt.data.eps_check) and the download list (smt.data_cli), with round numbers. 24 Dec 2026."""

from datetime import date

import pytest

from smt.data import eps_check as ec
from smt.data_cli import download_list, quarter_ends, render_download_list

CR = 1e7
DISC = "xbrl:ProfitLossFromDiscontinuedOperationsAfterTax"
B_CONT = "xbrl:BasicEarningsLossPerShareFromContinuingOperations"
B_DISC = "xbrl:BasicEarningsLossPerShareFromDiscontinuedOperations"


def by(results):
    return {(r["kind"], r["part"]): r for r in results}


def base(**kw):
    # 100 crore shares: paid-up capital Rs 200 crore / face value Rs 2
    lines = {"paid_up_capital": 200 * CR, "face_value": 2.0}
    lines.update(kw)
    return lines


def test_continuing_loss_with_discontinued_gain_filed_consistently():
    # continuing loss -100 crore, discontinued gain +1,000 crore, owners' profit 900 crore; 100 crore shares
    lines = base(net_profit_owners=900 * CR, **{DISC: 1000 * CR, "eps_basic": 9.0, B_CONT: -1.0, B_DISC: 10.0})
    r = by(ec.check_period(lines))
    assert ec.has_discontinued(lines)
    assert r[("basic", "total")]["implied"] == pytest.approx(9.0) and r[("basic", "total")]["ok"]
    assert r[("basic", "continuing")]["implied"] == pytest.approx(-1.0) and r[("basic", "continuing")]["ok"]
    assert r[("basic", "discontinued")]["implied"] == pytest.approx(10.0) and r[("basic", "discontinued")]["ok"]


def test_gain_left_out_of_eps_fails_as_tmpv_q2_fy26():
    # the TMPV pattern: total EPS filed equal to continuing EPS, discontinued EPS filed 0, though the gain is filed
    lines = base(net_profit_owners=900 * CR, **{DISC: 1000 * CR, "eps_basic": -1.0, B_CONT: -1.0, B_DISC: 0.0})
    r = by(ec.check_period(lines))
    assert r[("basic", "continuing")]["ok"] is True
    assert r[("basic", "total")]["ok"] is False and r[("basic", "discontinued")]["ok"] is False
    assert "-1.00 filed against 9.00 implied" in r[("basic", "total")]["note"]


def test_no_discontinued_operations():
    # profit 500 crore, 100 crore shares, EPS 5.00 (continuing = total)
    lines = base(net_profit_owners=500 * CR, eps_basic=5.0, eps_diluted=4.98, **{B_CONT: 5.0})
    r = by(ec.check_period(lines))
    assert not ec.has_discontinued(lines)
    assert all(x["ok"] for x in r.values())
    assert r[("basic", "continuing")]["implied"] == pytest.approx(5.0)
    assert r[("diluted", "total")]["ok"]  # 4.98 against 5.00: within 5%


def test_tolerance_edges():
    # implied 5.00: 5% is 0.25. Small implied 0.50: the Rs 0.10 floor applies.
    assert by(ec.check_period(base(net_profit_owners=500 * CR, eps_basic=5.25)))[("basic", "total")]["ok"]
    assert not by(ec.check_period(base(net_profit_owners=500 * CR, eps_basic=5.26)))[("basic", "total")]["ok"]
    assert by(ec.check_period(base(net_profit_owners=50 * CR, eps_basic=0.60)))[("basic", "total")]["ok"]
    assert not by(ec.check_period(base(net_profit_owners=50 * CR, eps_basic=0.61)))[("basic", "total")]["ok"]


def test_missing_is_not_checked_never_zero():
    r = by(ec.check_period({"eps_basic": 5.0, "net_profit_owners": 500 * CR}))  # no capital, no face value
    assert r[("basic", "total")]["ok"] is None and "no capital" in r[("basic", "total")]["note"]
    r = by(ec.check_period(base(eps_basic=5.0)))  # no profit
    assert r[("basic", "total")]["ok"] is None and "profit not filed" in r[("basic", "total")]["note"]
    assert ec.check_period(base(net_profit_owners=500 * CR)) == []  # no EPS filed: nothing to check


def test_standalone_uses_profit_for_the_period():
    lines = base(net_profit=500 * CR, eps_basic=5.0)
    assert by(ec.check_period(lines, consolidated=False))[("basic", "total")]["ok"] is True
    assert by(ec.check_period(lines, consolidated=True))[("basic", "total")]["ok"] is None  # no owners' line


def test_share_count_uses_balance_sheet_when_paid_up_disagrees():
    # GODREJPROP Sep 2026 pattern: paid-up Rs 5 crore filed, balance sheet Rs 150 crore; face value 5 -> 30 crore shares
    assert ec.shares({"paid_up_capital": 5 * CR, "face_value": 5.0, "share_capital": 150 * CR}) == pytest.approx(30 * CR)
    assert ec.shares({"paid_up_capital": 150.1 * CR, "face_value": 5.0, "share_capital": 150 * CR}) == pytest.approx(30.02 * CR)
    assert ec.shares({"paid_up_capital": 150 * CR, "face_value": 0}) is None


def test_quarter_ends_and_download_list():
    assert quarter_ends(date(2025, 9, 30), date(2026, 9, 30)) == [
        date(2025, 9, 30), date(2025, 12, 31), date(2026, 3, 31), date(2026, 6, 30), date(2026, 9, 30)]
    hold = [("INE000A01011", "AAA", 0.5), ("INF000K01011", "FUNDBEES", 0.3), ("INE000B01011", "BBB", 0.2)]
    loaded = {"INE000A01011": [date(2025, 9, 30), date(2025, 12, 31), date(2026, 3, 31), date(2026, 6, 30)]}
    rows = download_list(hold, loaded, date(2025, 9, 30), date(2026, 9, 30))
    assert rows[0]["missing"] == [date(2026, 9, 30)]
    assert rows[1]["missing"] == [] and "fund" in rows[1]["note"]
    assert len(rows[2]["missing"]) == 5
    text = render_download_list(rows, date(2025, 9, 30), date(2026, 9, 30), date(2026, 12, 24))
    assert "| 1 | AAA | INE000A01011 | Sep 2026 |" in text and "6 files to download for 2 holdings." in text
    assert "python -m smt.data_cli results data/results/<file>.xml" in text
    assert "Rs " not in text and "%" not in text  # no rupee values, no holding shares
