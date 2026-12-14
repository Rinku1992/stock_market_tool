"""Ownership desk part 1: shareholding pattern and promoter pledge, on made-up XBRL files with round numbers.

Names come from src/smt/sources/shp_map.json (not verified on a real filing). Quarters (shares, total 1,000 unless
said):
    Sep 2025 (filed 2025-10-15): promoter 530, FPI 180, MF 90, other DII 50, retail 150; pledged 0
    Jun 2026 (filed 2026-07-15): promoter 510, FPI 190, MF 100, other DII 50, retail 150; pledged 30 (5.88%)
    Sep 2026 (filed 2026-10-15): promoter 500, FPI 200, MF 100, other DII 50, retail 150; pledged 60 (12.00%)
Against Jun 2026: promoter -1.0 point, FPI +1.0; pledge 5.88% -> 12.00% = +6.1 points.
Against Sep 2025: promoter 53.0% -> 50.0% = -3.0 points; FPI +2.0; MF +1.0.
"""

from datetime import date

import pytest

from smt.analysts.base import AnalystContext
from smt.analysts.ownership import ownership
from smt.data.adapter import ingest
from smt.data.lake import Lake
from smt.sources import shp_xbrl
from smt.store import FeatureStore

ISIN = "INE000O01011"
AS_OF = date(2026, 12, 12)
M = shp_xbrl.load_map()
EL, MEM = M["elements"], M["members"]


def xbrl(end: date, groups: dict[str, float], total: float = 1000, pledged: float | None = 0, pct=True) -> bytes:
    ctxs, facts = [], []
    def ctx(i, member):
        dim = (f"<xbrldi:explicitMember dimension='in-shp:CategoryOfShareholderAxis'>in-shp:{member}"
               "</xbrldi:explicitMember>") if member else ""
        ctxs.append(f"<xbrli:context id='{i}'><xbrli:entity><xbrli:identifier scheme='x'>X</xbrli:identifier>"
                    f"<xbrli:segment>{dim}</xbrli:segment></xbrli:entity><xbrli:period><xbrli:instant>{end}"
                    "</xbrli:instant></xbrli:period></xbrli:context>")
    ctx("T", MEM["total"][0])
    facts.append(f"<in-shp:{EL['shares'][0]} contextRef='T' unitRef='shares' decimals='0'>{total:.0f}</in-shp:{EL['shares'][0]}>")
    for g, n in groups.items():
        member = MEM[g][0]
        ctx(g, member)
        facts.append(f"<in-shp:{EL['shares'][0]} contextRef='{g}' unitRef='shares' decimals='0'>{n:.0f}"
                     f"</in-shp:{EL['shares'][0]}>")
        if pct:
            facts.append(f"<in-shp:{EL['pct'][0]} contextRef='{g}' unitRef='pure' decimals='4'>{n / total:.4f}"
                         f"</in-shp:{EL['pct'][0]}>")
        if g == "promoter" and pledged is not None:
            facts.append(f"<in-shp:{EL['pledged'][0]} contextRef='{g}' unitRef='shares' decimals='0'>{pledged:.0f}"
                         f"</in-shp:{EL['pledged'][0]}>")
    return ("<?xml version='1.0'?><xbrli:xbrl xmlns:xbrli='http://www.xbrl.org/2003/instance' "
            "xmlns:xbrldi='http://xbrl.org/2006/xbrldi' xmlns:in-shp='http://example.org/shp'>"
            + "".join(ctxs) + "".join(facts) + "</xbrli:xbrl>").encode()


def G(p, f, m, d=50, r=150):
    return {"promoter": p, "fpi": f, "mf": m, "other_dii": d, "retail_other": r}


SEP25 = (date(2025, 9, 30), date(2025, 10, 15), G(530, 180, 90), 0)
JUN26 = (date(2026, 6, 30), date(2026, 7, 15), G(510, 190, 100), 30)
SEP26 = (date(2026, 9, 30), date(2026, 10, 15), G(500, 200, 100), 60)


def store(tmp_path, quarters, totals=None):
    tmp_path.mkdir(parents=True, exist_ok=True)
    lake = Lake(tmp_path / "lake")
    for i, (end, filed, groups, pledged) in enumerate(quarters):
        total = (totals or {}).get(end, 1000)
        path = tmp_path / f"shp_{end}.xml"
        path.write_bytes(xbrl(end, groups, total, pledged))
        ingest(shp_xbrl.ShpXbrlFile(path, ISIN, end, filed, M, allow_unverified=True), lake)
    return lake


def run(lake, as_of=AS_OF):
    st = FeatureStore()
    rep = ownership(AnalystContext(symbol="ACME", as_of=as_of, store=st, lake=lake, instrument_id=ISIN))
    feat = lambda n: (st.get_feature_asof(ISIN, n, as_of) or {}).get("value")  # noqa: E731
    return rep, feat


# ---------------------------------------------------------------- parser

def test_parse_groups_pct_pledge_and_sum_check():
    rows = shp_xbrl.parse(xbrl(*SEP26[:1], SEP26[2], 1000, 60), ISIN, SEP26[0], SEP26[1], M)
    by = {r["holder_category"]: r for r in rows}
    assert set(by) == {"promoter", "fpi", "mf", "other_dii", "retail_other", "total"}
    assert by["promoter"]["pct"] == pytest.approx(50.0) and by["promoter"]["pledged_shares"] == 60
    assert by["fpi"]["filed_pct"] == pytest.approx(0.2)  # as filed; not used
    assert all(r["quarter_ok"] for r in rows) and "100.00%" in rows[0]["check_note"]
    # filed on 2026-10-15: end of that day in India
    assert str(rows[0]["published_at"]) == "2026-10-15 18:29:59+00:00"


def test_sum_check_fail_marks_the_quarter_and_it_is_not_used(tmp_path):
    bad = (date(2026, 9, 30), date(2026, 10, 15), G(500, 200, 100, r=160), 60)  # adds up to 101.0%
    rows = shp_xbrl.parse(xbrl(bad[0], bad[2]), ISIN, bad[0], bad[1], M)
    assert not any(r["quarter_ok"] for r in rows) and "101.00%" in rows[0]["check_note"]
    rep, feat = run(store(tmp_path, [JUN26, bad]))
    assert "Quarter to 2026-09-30 not used: groups add up to 101.00%" in rep.finding
    assert "Quarter to 2026-06-30 (filed 2026-07-15)" in rep.finding and feat("own_promoter_pct") == pytest.approx(0.51)


def test_missing_group_is_never_zero():
    g = G(500, 200, 100)
    del g["mf"]
    rows = shp_xbrl.parse(xbrl(SEP26[0], g), ISIN, SEP26[0], SEP26[1], M)
    assert not rows[0]["quarter_ok"] and "no share count for mf" in rows[0]["check_note"]
    assert "mf" not in {r["holder_category"] for r in rows}


def test_file_for_another_date_is_refused():
    with pytest.raises(ValueError, match="not the quarter end"):
        shp_xbrl.parse(xbrl(date(2026, 6, 30), G(500, 200, 100)), ISIN, date(2026, 9, 30), date(2026, 10, 15), M)


def test_elements_prints_names_for_the_owner():
    lines = shp_xbrl.elements(xbrl(SEP26[0], SEP26[2], 1000, 60))
    assert any(EL["pledged"][0] in x and MEM["promoter"][0] in x for x in lines)
    assert any(EL["shares"][0] in x and MEM["total"][0] in x for x in lines)


def test_add_stores_nothing_while_the_map_is_not_verified(tmp_path, monkeypatch, capsys):
    from smt import ownership_cli

    assert M["verified_on_real_filing"] is False
    f = tmp_path / "shp.xml"
    f.write_bytes(xbrl(SEP26[0], SEP26[2], 1000, 60))
    monkeypatch.setenv("SMT_LAKE_PATH", str(tmp_path / "lake"))
    monkeypatch.setattr(ownership_cli, "symbol_to_isin", lambda lake: {"ACME": ISIN})
    ownership_cli.main(["add", "ACME", str(f), "--quarter-end", "2026-09-30", "--filed-on", "2026-10-15"])
    assert "NOT STORED" in capsys.readouterr().out
    assert not Lake(tmp_path / "lake").has("shareholding")


# ---------------------------------------------------------------- analyst

def test_latest_changes_pledge_and_checks(tmp_path):
    rep, feat = run(store(tmp_path, [SEP25, JUN26, SEP26]))
    f = rep.finding
    assert "promoter and promoter group 50.00%; FPI 20.00%; mutual funds 10.00%" in f
    assert "Pledged or encumbered: 12.00% of promoter holding (pledged shares 60 / promoter shares 500)" in f
    assert "Change against the quarter to 2026-06-30: promoter and promoter group -1.0 points; FPI +1.0 points" in f
    assert "Pledge change against 2026-06-30: +6.1 points of promoter holding." in f
    assert "Change against the quarter to 2025-09-30 (a year earlier): promoter and promoter group -3.0 points" in f
    assert "Check: pledge 12.0% of promoter holding is above the limit of 10%." in f
    assert "Check: pledge rose +6.1 points of promoter holding in a quarter (limit 5 points)." in f
    assert "Check: promoter holding fell -3.0 points in a year (limit 2 points)." in f
    assert feat("own_promoter_pct") == pytest.approx(0.50) and feat("own_pledge_pct") == pytest.approx(0.12)
    assert feat("own_promoter_chg_1y") == pytest.approx(-0.03)
    assert feat("own_fpi_chg_1y") == pytest.approx(0.02) and feat("own_mf_chg_1y") == pytest.approx(0.01)
    assert all(v.direction.value == "neutral" for v in rep.views)


def test_no_check_below_the_limits(tmp_path):
    q1 = (date(2026, 6, 30), date(2026, 7, 15), G(500, 200, 100), 40)
    q2 = (date(2026, 9, 30), date(2026, 10, 15), G(500, 200, 100), 45)  # 9.0%, +1.0 point
    rep, _ = run(store(tmp_path, [q1, q2]))
    assert "Check:" not in rep.finding


def test_widely_held_has_no_promoter_checks(tmp_path):
    g = {"fpi": 600, "mf": 200, "other_dii": 50, "retail_other": 150}
    q1 = (date(2026, 6, 30), date(2026, 7, 15), g, None)
    q2 = (date(2026, 9, 30), date(2026, 10, 15), dict(g, fpi=550, retail_other=200), None)
    rep, feat = run(store(tmp_path, [q1, q2]))
    assert "Widely held: no promoter group in the filing; no promoter or pledge Checks." in rep.finding
    assert "Check:" not in rep.finding and feat("own_promoter_pct") is None and feat("own_pledge_pct") is None


def test_one_quarter_only(tmp_path):
    rep, feat = run(store(tmp_path, [SEP26]))
    assert "Change not available: needs 2 quarters." in rep.finding
    assert feat("own_promoter_pct") == pytest.approx(0.5) and feat("own_promoter_chg_1y") is None


def test_share_count_change_and_bonus_note(tmp_path):
    q1 = (date(2026, 6, 30), date(2026, 7, 15), G(500, 200, 100), 0)
    q2 = (date(2026, 9, 30), date(2026, 10, 15), G(1000, 400, 200, 100, 300), 0)  # 1:1 bonus, total 2,000
    rep, _ = run(store(tmp_path, [q1, q2], totals={date(2026, 9, 30): 2000}))
    assert "Total shares 2,000 on 2026-09-30 against 1,000 on 2026-06-30: +100.00% (likely a bonus or split" in rep.finding
    q3 = (date(2026, 9, 30), date(2026, 10, 15), G(505, 200, 100, 50, 155), 0)  # small issue, total 1,010
    rep, _ = run(store(tmp_path / "b", [q1, q3], totals={date(2026, 9, 30): 1010}))
    assert "+1.00%." in rep.finding and "bonus" not in rep.finding


def test_as_of_a_filing_after_today_is_not_used(tmp_path):
    lake = store(tmp_path, [JUN26, SEP26])
    rep, feat = run(lake, as_of=date(2026, 10, 15))  # Sep 2026 filed that evening: known from 16 Oct
    assert "Quarter to 2026-06-30 (filed 2026-07-15)" in rep.finding and feat("own_promoter_pct") == pytest.approx(0.51)
    rep, feat = run(lake, as_of=date(2026, 10, 16))
    assert "Quarter to 2026-09-30" in rep.finding


def test_no_data(tmp_path):
    rep, _ = run(Lake(tmp_path / "lake"))
    assert "No usable shareholding pattern loaded" in rep.finding and rep.could_not_check


# ---------------------------------------------------------------- red team fixes (12 Dec 2026)

def test_checks_fire_at_exactly_the_limit(tmp_path):
    q1 = (date(2025, 9, 30), date(2025, 10, 15), G(520, 180, 100), 0)
    q2 = (date(2026, 6, 30), date(2026, 7, 15), G(500, 200, 100), 50)  # 10.00%
    q3 = (date(2026, 9, 30), date(2026, 10, 15), G(500, 200, 100), 75)  # 15.00%: +5.0 points; promoter 52 -> 50: -2.0
    r = run(store(tmp_path, [q1, q2, q3]))[0]
    f = r.finding
    assert "Check: pledge rose +5.0 points of promoter holding in a quarter (limit 5 points)." in f
    assert "Check: promoter holding fell -2.0 points in a year (limit 2 points)." in f
    t = {x.name: x for x in r.limit_tests}  # the limit tests carry the same decisions and the same Check lines
    assert t["pledge_rise_quarter_points"].fired and t["pledge_rise_quarter_points"].check in f
    assert t["promoter_fall_year_points"].fired and t["promoter_fall_year_points"].value == pytest.approx(0.02)
    assert t["pledge_share_max"].fired and t["pledge_share_max"].value == pytest.approx(0.15)
    assert {x.limits_file for x in r.limit_tests} == {"ownership_limits.json"}


def test_no_per_quarter_check_across_a_gap(tmp_path):
    q1 = (date(2026, 3, 31), date(2026, 4, 15), G(500, 200, 100), 0)
    q3 = (date(2026, 9, 30), date(2026, 10, 15), G(500, 200, 100), 75)
    f = run(store(tmp_path, [q1, q3]))[0].finding
    assert "2026-03-31 is not the quarter before 2026-09-30: no per-quarter pledge Check." in f
    assert "pledge rose" not in f


def test_two_share_elements_are_never_added():
    raw = xbrl(SEP26[0], SEP26[2], 1000, 60).replace(
        b"</xbrli:xbrl>", f"<in-shp:{EL['shares'][1]} contextRef='promoter'>500</in-shp:{EL['shares'][1]}></xbrli:xbrl>".encode())
    rows = {r["holder_category"]: r for r in shp_xbrl.parse(raw, ISIN, SEP26[0], SEP26[1], M)}
    assert rows["promoter"]["shares"] == 500 and rows["promoter"]["quarter_ok"]


def test_mixed_dates_and_missing_total_are_refused():
    raw = xbrl(SEP26[0], SEP26[2]) + b""
    mixed = raw.replace(b"</xbrli:xbrl>", b"<xbrli:context id='old'><xbrli:entity><xbrli:identifier scheme='x'>X"
                        b"</xbrli:identifier></xbrli:entity><xbrli:period><xbrli:instant>2026-06-30</xbrli:instant>"
                        b"</xbrli:period></xbrli:context><in-shp:" + EL["shares"][0].encode() + b" contextRef='old'>9"
                        b"</in-shp:" + EL["shares"][0].encode() + b"></xbrli:xbrl>")
    with pytest.raises(ValueError, match="dated 2026-06-30"):
        shp_xbrl.parse(mixed, ISIN, SEP26[0], SEP26[1], M)
    no_total = raw.replace(f"contextRef='T' unitRef='shares' decimals='0'>1000".encode(), b"contextRef='nope'>1000")
    with pytest.raises(ValueError, match="total shares not filed"):
        shp_xbrl.parse(no_total, ISIN, SEP26[0], SEP26[1], M)


def test_adapter_refuses_an_unverified_map(tmp_path):
    with pytest.raises(ValueError, match="not verified"):
        shp_xbrl.ShpXbrlFile(tmp_path / "x.xml", ISIN, SEP26[0], SEP26[1], M)


def test_a_revised_filing_is_never_mixed_with_the_old_one(tmp_path):
    lake = store(tmp_path, [JUN26, SEP26])
    revised = G(500, 200, 100)
    del revised["promoter"]  # the re-filing has no promoter row and fails the sum check
    path = tmp_path / "revised.xml"
    path.write_bytes(xbrl(SEP26[0], revised, 1000, None))
    ingest(shp_xbrl.ShpXbrlFile(path, ISIN, SEP26[0], date(2026, 11, 1), M, allow_unverified=True), lake)
    rep, feat = run(lake)
    assert "Quarter to 2026-09-30 not used" in rep.finding and "Quarter to 2026-06-30 (filed" in rep.finding
    assert feat("own_pledge_pct") == pytest.approx(30 / 510)


def test_year_ago_stored_but_failed_is_said(tmp_path):
    bad = (date(2025, 9, 30), date(2025, 10, 15), G(530, 180, 90, r=170), 0)  # 102%
    f = run(store(tmp_path, [bad, JUN26, SEP26]))[0].finding
    assert "the quarter to 2025-09-30 is stored but not used (sum check failed)" in f
