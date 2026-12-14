"""Web app part 1 on the made-up holdings and prices of test_portfolio (symbols AAA, BBB, CCC; never real data)."""

import re
from datetime import timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from test_portfolio import D, make_lake

from smt import report as rp
from smt.llm import DryRunClient, FakeLLM
from smt.web import __main__ as web_main
from smt.web.app import BAR_END, BAR_START, check_host, create_app, today_ist

BASE = "http://127.0.0.1"


@pytest.fixture
def env(tmp_path):
    make_lake(tmp_path)
    made = []

    def real_client(store):  # the "real" client: a fake that counts sends
        made.append(FakeLLM(store, default="{}"))
        return made[-1]

    app = create_app(lake_path=str(tmp_path / "lake"), reports_dir=tmp_path / "reports",
                     db_path=str(tmp_path / "smt.duckdb"), client_factory=real_client,
                     dry_client_factory=lambda store: DryRunClient(store))  # tests never load .env
    return TestClient(app, base_url=BASE, raise_server_exceptions=False), tmp_path, made


def strip_bar(text: str) -> str:
    return re.sub(re.escape(BAR_START) + ".*?" + re.escape(BAR_END), "", text, flags=re.S)


def test_home_lists_matches_and_close_matches(env):
    c, _, _ = env
    r = c.get("/", params={"q": "aa", "as_of": str(D)})
    assert r.status_code == 200 and f"/stock/AAA?as_of={D}" in r.text and "BBB</a>" not in r.text
    r = c.get("/", params={"q": "AAB", "as_of": str(D)})  # no substring hit; difflib close match
    assert "/stock/AAA?" in r.text
    assert "/portfolio?as_of=" in r.text and "type='date'" in r.text
    assert "matching is on the symbol only" in r.text  # no instruments dataset in the fixture lake


def test_stock_page_equals_command_line_page_apart_from_the_header(env, tmp_path):
    c, root, _ = env
    r = c.get("/stock/aaa", params={"as_of": str(D)})
    assert r.status_code == 200
    assert re.search(r"Built \d{4}-\d{2}-\d{2} \d{2}:\d{2} IST, as of " + str(D), r.text)
    _, ph, _ = rp.make_report("AAA", D, str(root / "lake"), tmp_path / "cli")
    assert strip_bar(r.text) == Path(ph).read_text() == rp.to_html(rp.build_report("AAA", D, str(root / "lake")))
    assert "Case against" in r.text and "not asked for on this run" in r.text  # default page: reviewers not run
    rp.check_words(r.text)
    # second visit within 15 minutes: the stored page with "Built at" and a Rebuild button
    r2 = c.get("/stock/AAA", params={"as_of": str(D)})
    assert "Built at " in r2.text and ">Rebuild</button>" in r2.text and strip_bar(r2.text) == strip_bar(r.text)
    r3 = c.post("/stock/AAA/rebuild", data={"as_of": str(D)})
    assert "Built at " not in r3.text and re.search(r"Built \d{4}", r3.text)


def test_old_or_outside_page_is_rebuilt(env, monkeypatch):
    c, root, _ = env
    (root / "reports").mkdir()
    (root / "reports" / f"BBB_{D}.html").write_text("<html><body>a command-line page</body></html>")
    r = c.get("/stock/BBB", params={"as_of": str(D)})  # a page this app did not build is never reused
    assert "Built at " not in r.text and "a command-line page" not in r.text
    c.get("/stock/AAA", params={"as_of": str(D)})
    import smt.web.app as wa

    later = wa.datetime.now(wa.timezone.utc) + timedelta(minutes=16)

    class Later(wa.datetime):
        @classmethod
        def now(cls, tz=None):
            return later

    monkeypatch.setattr(wa, "datetime", Later)
    assert "Built at " not in c.get("/stock/AAA", params={"as_of": str(D)}).text


def test_portfolio_page(env):
    c, _, _ = env
    r = c.get("/portfolio", params={"as_of": str(D)})
    assert r.status_code == 200 and "Portfolio report" in r.text and "Built " in r.text
    rp.check_words(r.text)


def test_future_as_of_refused(env):
    c, _, _ = env
    future = str(today_ist() + timedelta(days=1))
    for path in ("/", "/stock/AAA", "/portfolio"):
        r = c.get(path, params={"as_of": future})
        assert r.status_code == 400 and "is in the future" in r.text and r.headers["content-type"].startswith("text/plain")
    for path in ("/stock/AAA/rebuild", "/portfolio/rebuild", "/stock/AAA/case-against/estimate"):
        r = c.post(path, data={"as_of": future})
        assert r.status_code == 400 and "is in the future" in r.text and r.headers["content-type"].startswith("text/plain")
    r = c.get("/stock/AAA", params={"as_of": "12-12-2026"})
    assert r.status_code == 400 and "is not a date" in r.text


def test_unknown_symbol_plain_message(env):
    c, _, _ = env
    r = c.get("/stock/AAB", params={"as_of": str(D)})
    assert r.status_code == 404 and r.headers["content-type"].startswith("text/plain")
    assert "AAB: unknown symbol" in r.text and "Close matches: AAA" in r.text and "Traceback" not in r.text
    assert c.get("/stock/..%2Fx", params={"as_of": str(D)}).status_code == 404


def test_engine_error_is_plain_text(env, monkeypatch):
    c, _, _ = env

    def boom(*a, **k):
        raise RuntimeError("lake broken")

    monkeypatch.setattr(rp, "make_report", boom)
    r = c.get("/stock/AAA", params={"as_of": str(D)})
    assert r.status_code == 500 and r.text == "Error: RuntimeError: lake broken"


def test_no_holdings_is_plain_text(tmp_path):
    c = TestClient(create_app(lake_path=str(tmp_path / "empty"), reports_dir=tmp_path / "r",
                              db_path=str(tmp_path / "x.duckdb")), base_url=BASE, raise_server_exceptions=False)
    r = c.get("/portfolio", params={"as_of": str(D)})
    assert r.status_code == 404 and "no stored holdings" in r.text and "Traceback" not in r.text


def test_case_against_never_runs_without_confirm(env):
    c, root, made = env
    r = c.post("/stock/AAA/case-against/estimate", data={"as_of": str(D)})  # the confirm page: dry run only
    assert r.status_code == 200 and made == []
    assert ("Estimated tokens" in r.text and ">Confirm</button>" in r.text) or "cannot run" in r.text
    assert not (root / "reports" / f"AAA_{D}.html").exists()  # the dry run writes no page
    # POST without a code, with a wrong code, or with a code for another stock: refused, no client made
    for data in ({"as_of": str(D)}, {"as_of": str(D), "code": "made-up"}):
        r = c.post("/stock/AAA/case-against", data=data)
        assert r.status_code == 403 and "Not run: no valid confirm" in r.text
    assert made == []
    code = re.search(r"name='code' value='([^']+)'", c.post("/stock/AAA/case-against/estimate", data={"as_of": str(D)}).text)
    if code is None:  # the fixture page has a review veto: nothing to confirm, and still no call
        assert made == []
        return
    assert c.post("/stock/BBB/case-against", data={"as_of": str(D), "code": code.group(1)}).status_code == 403
    assert made == []


def test_confirm_runs_once_through_the_guard(env):
    c, _, made = env
    page = c.post("/stock/AAA/case-against/estimate", data={"as_of": str(D)}).text
    code = re.search(r"name='code' value='([^']+)'", page)
    if code is None:
        pytest.skip("fixture page has a review veto")
    r = c.post("/stock/AAA/case-against", data={"as_of": str(D), "code": code.group(1)})
    assert r.status_code == 200 and len(made) == 1 and made[0].sent == 1 and "Case against run: tokens used" in r.text
    rp.check_words(r.text)
    again = c.post("/stock/AAA/case-against", data={"as_of": str(D), "code": code.group(1)})  # a code is used once
    assert again.status_code == 403 and len(made) == 1
    # the case-against page is never reused: the next plain visit is a new default page
    r = c.get("/stock/AAA", params={"as_of": str(D)})
    assert "Built at " not in r.text and "not asked for on this run" in r.text and "Case against run" not in r.text


def test_dry_run_cache_hit_records_nothing_and_says_cache(env, monkeypatch):
    from smt.store import FeatureStore

    c, root, made = env
    store = FeatureStore(str(root / "smt.duckdb"))
    monkeypatch.setattr(FeatureStore, "cached_llm_response", lambda self, **k: '{"a": 1}')
    logged = []
    monkeypatch.setattr(FeatureStore, "log_llm_call", lambda self, **k: logged.append(k))
    r = c.post("/stock/AAA/case-against/estimate", data={"as_of": str(D)})
    assert "already in the cache: 0 tokens" in r.text and logged == [] and made == []
    del store


def test_dry_run_client_never_sends(tmp_path):
    from smt.llm import DryRunClient
    from smt.store import FeatureStore

    d = DryRunClient(FeatureStore())
    assert d.complete(task="t", prompt="x" * 100, max_tokens=10) == "" and d.dry_run_tokens > 0 and d.api_calls == 0


def test_host_other_than_localhost_refused(env, capsys):
    c, _, _ = env
    assert check_host("127.0.0.1") == "127.0.0.1"
    for h in ("0.0.0.0", "localhost", "192.168.1.5", "::"):
        with pytest.raises(ValueError, match="refused"):
            check_host(h)
    with pytest.raises(SystemExit, match="refused"):
        web_main.main(["--host", "0.0.0.0"])
    # a request whose Host header is another name (DNS rebinding) is refused too
    assert c.get("/", headers={"host": "evil.example"}).status_code == 400


def test_app_has_no_kite_and_reads_no_secret_file():
    src = "".join(p.read_text() for p in Path(__file__).resolve().parents[1].joinpath("src/smt/web").glob("*.py"))
    imports = [ln for ln in src.splitlines() if re.match(r"\s*(from|import) ", ln)]
    assert imports and not [ln for ln in imports if "kite" in ln.lower()] and ".kite_token" not in src
    assert src.count('load_dotenv(".env")') == 1  # one helper, used only by the case-against steps


def test_fact_order_is_total():
    a = {"item": "geography_revenue", "fiscal_year_end": "2026-03-31", "page": 200, "value": 5.0, "label": "India"}
    b = {**a, "value": 7.0, "label": "Europe"}
    c = {**a, "page": 199, "value": 9.0}
    for rows in ([a, b, c], [c, b, a], [b, a, c]):
        assert sorted(rows, key=rp.fact_order) == [c, a, b]


def test_sources_list_every_region_row_in_a_fixed_order(monkeypatch):
    """facts_asof keeps one row per (item, year); the page used it and showed one region at random per run."""
    from datetime import date, datetime, timezone

    from smt.sources import owner_review

    class L:
        def has(self, ds):
            return True

    base = {"item": "geography_revenue", "fiscal_year_end": date(2026, 3, 31), "page": 210, "verified": True,
            "published_at": datetime(2026, 5, 1, tzinfo=timezone.utc), "extractor": "t"}
    rows = [{**base, "value": 300.0, "entry_ref": "europe"}, {**base, "value": 100.0, "entry_ref": "india"},
            {**base, "value": None, "entry_ref": "x"}, {**base, "value": 200.0, "entry_ref": "americas"}]
    seen = []
    for order in (rows, rows[::-1]):
        monkeypatch.setattr(owner_review, "current_facts", lambda lake, iid, at, o=order: list(o))
        seen.append(rp.source_facts(L(), "I", D))
    assert [r["value"] for r in seen[0]] == [100.0, 200.0, 300.0] and seen[0] == seen[1]


def test_rebuild_and_estimate_are_post_only_and_same_site(env):
    c, root, made = env
    c.get("/stock/AAA", params={"as_of": str(D)})
    # the old GET forms do nothing any more: rebuild=1 is ignored (the page from memory), the estimate GET is refused
    assert "Built at " in c.get("/stock/AAA", params={"as_of": str(D), "rebuild": "1"}).text
    assert c.get("/stock/AAA/case-against/estimate", params={"as_of": str(D)}).status_code == 405
    assert c.get("/portfolio/rebuild", params={"as_of": str(D)}).status_code == 405
    page = c.get("/stock/AAA", params={"as_of": str(D)}).text
    assert "method='post' action='/stock/AAA/rebuild'" in page and "method='post' action='/stock/AAA/case-against/estimate'" in page
    for site in ("cross-site", "same-site"):
        for path in ("/stock/AAA/rebuild", "/portfolio/rebuild", "/stock/AAA/case-against/estimate",
                     "/stock/AAA/case-against"):
            r = c.post(path, data={"as_of": str(D)}, headers={"sec-fetch-site": site})
            assert r.status_code == 403 and "came from another site" in r.text
    assert made == []
    for site in ("same-origin", "none"):
        r = c.post("/stock/AAA/rebuild", data={"as_of": str(D)}, headers={"sec-fetch-site": site})
        assert r.status_code == 200 and "Built at " not in r.text
