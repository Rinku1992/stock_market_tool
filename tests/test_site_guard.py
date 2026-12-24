"""Site guard (hard rule 3, owner's decision 1 Dec 2026): no entry, forbidden, stale, allowed, spacing. Nothing is
fetched; the clock and sleep are fakes."""

import re
from datetime import date
from pathlib import Path

import pytest

from smt.sources import site_guard as sg
from smt.sources.site_guard import SiteBlocked, SiteGuard, check_response, load_register

TODAY = date(2026, 12, 4)
URL = "https://example.org/data/page1"


def entry(**kw):
    e = {"terms_url": "https://example.org/terms", "robots_url": "https://example.org/robots.txt", "allowed": "yes",
         "what_was_read": "terms allow automated reading; robots.txt allows /data/", "checked_on": "2026-12-01",
         "checked_by": "owner"}
    e.update(kw)
    return {"example.org": e}


class Clock:
    def __init__(self):
        self.t, self.slept = 100.0, []

    def __call__(self):
        return self.t

    def sleep(self, s):
        self.slept.append(s)
        self.t += s


def guard(register, clock=None):
    c = clock or Clock()
    return SiteGuard(register, today=lambda: TODAY, clock=c, sleep=c.sleep)


def test_register_entries_and_only_dalalos_allowed():
    """12 Dec 2026: the three company sites (transcripts) refuse automated access; bseindia.com is unclear (no readable
    robots.txt or terms). 16 Dec 2026 (feed evaluation): dalalos.in and its API host mcp.dalalos.in allowed (terms
    permit internal use and local storage); financialfilings.com not (terms require deleting the data on cancellation)."""
    reg = load_register()
    allowed = {"dalalos.in", "mcp.dalalos.in"}
    assert set(reg) == {"www.tcs.com", "www.titancompany.in", "www.mahindrafinance.com", "www.bseindia.com",
                        "financialfilings.com"} | allowed
    assert all(all(e.get(f) for f in sg.FIELDS) for e in reg.values())
    assert {h for h, e in reg.items() if e["allowed"] == "yes"} == allowed
    assert "www.nseindia.com" not in reg
    with pytest.raises(SiteBlocked, match="not in the site register"):
        SiteGuard(today=lambda: TODAY).before_fetch(URL)
    for host in set(reg) - allowed:
        with pytest.raises(SiteBlocked, match="not allowed"):
            SiteGuard(today=lambda: date(2026, 12, 17)).before_fetch(f"https://{host}/investors")
    SiteGuard(today=lambda: date(2026, 12, 17), sleep=lambda s: None).before_fetch("https://mcp.dalalos.in/v1/x")


@pytest.mark.parametrize("url", ["https://www.nseindia.com/api/corporate-announcements",
                                 "https://www.bseindia.com/corporates/ann.html",
                                 "https://www.tcs.com/investor-relations", "https://www.crisil.com/ratings"])
def test_official_sites_need_an_entry_too(url):
    """Owner's decision, 7 Dec 2026: official sites are not exempt; nseindia.com stays hand-download only."""
    with pytest.raises(SiteBlocked, match="not in the site register|not allowed"):
        SiteGuard(today=lambda: TODAY).before_fetch(url)


def test_only_kite_is_exempt_and_the_docs_say_so():
    doc = sg.__doc__
    assert "official sites included" in doc and "nseindia.com stays hand-download only" in doc
    assert "Kite" in doc and "downloads by hand" in doc


def test_no_entry_is_refused():
    with pytest.raises(SiteBlocked, match="other.org: not in the site register"):
        guard(entry()).before_fetch("https://other.org/x")


def test_forbidden_is_refused():
    with pytest.raises(SiteBlocked, match="not allowed"):
        guard(entry(allowed="no")).before_fetch(URL)


def test_incomplete_entry_is_refused():
    with pytest.raises(SiteBlocked, match="missing robots_url"):
        guard(entry(robots_url="")).before_fetch(URL)


@pytest.mark.parametrize("checked,ok", [("2026-09-05", True), ("2026-09-04", False), ("not a date", False),
                                        ("2026-12-05", False)])
def test_stale_check_is_refused(checked, ok):  # 4 Dec 2026 minus 90 days = 5 Sep 2026
    g = guard(entry(checked_on=checked))
    if ok:
        g.before_fetch(URL)
    else:
        with pytest.raises(SiteBlocked):
            g.before_fetch(URL)


def test_allowed_returns_honest_headers():
    h = guard(entry()).before_fetch(URL)
    assert h == {"User-Agent": sg.USER_AGENT} and "automated" in sg.USER_AGENT


def test_spacing_is_five_seconds_per_site():
    c = Clock()
    reg = {**entry(), **{"b.org": entry()["example.org"]}}
    g = guard(reg, c)
    g.before_fetch(URL)
    assert c.slept == []
    c.t += 2.0
    g.before_fetch(URL)  # 2 s after the first: waits 3 s
    assert c.slept == [pytest.approx(3.0)]
    g.before_fetch("https://b.org/x")  # another site: no wait
    assert len(c.slept) == 1
    c.t += 6.0
    g.before_fetch(URL)  # 6 s later: no wait
    assert len(c.slept) == 1


@pytest.mark.parametrize("status,text", [(403, ""), (429, ""), (401, ""), (200, "Please complete the CAPTCHA"),
                                         (200, "Subscribe to continue reading")])
def test_login_paywall_captcha_or_block_stops(status, text):
    with pytest.raises(SiteBlocked, match="stop"):
        check_response(URL, status, text)
    check_response(URL, 200, "a normal page")


def _calls(tree) -> set[str]:
    import ast
    out = set()
    for n in ast.walk(tree):
        if isinstance(n, ast.Call):
            f = n.func
            out.add(f.attr if isinstance(f, ast.Attribute) else getattr(f, "id", ""))
    return out


def test_every_http_client_goes_through_the_guard():
    """A module that fetches over HTTP must really CALL before_fetch and check_response (a comment does not count),
    official sites included, unless it is a paid licensed API (Kite). curl or wget through a shell are refused outright."""
    import ast
    src = Path(sg.__file__).resolve().parents[1]
    # The ONLY exemptions (owner's decision, 7 Dec 2026): paid licensed APIs and hand-downloaded files. Official sites
    # (NSE, BSE, company sites, rating agencies) are NOT exempt: never add one here.
    exempt = {"sources/kite.py": "paid licensed API (rule 3), not web scraping", "sources/site_guard.py": "the guard"}
    http = re.compile(r"^\s*(import|from)\s+(httpx|requests|aiohttp|urllib3|http\.client|urllib\.request|urllib\s+import\s+"
                      r"request|pycurl|scrapy|selenium|playwright)\b", re.M)
    shell = re.compile(r"[\"'\[ ](curl|wget)[\"' ]")
    bad = []
    for f in src.rglob("*.py"):
        rel = f.relative_to(src).as_posix()
        if rel in exempt:
            continue
        text = f.read_text()
        if shell.search(text):
            bad.append(f"{rel}: curl or wget")
        if http.search(text):
            calls = _calls(ast.parse(text))
            missing = {"before_fetch", "check_response"} - calls
            if missing:
                bad.append(f"{rel}: does not call {', '.join(sorted(missing))}")
    assert bad == []


def test_the_scan_catches_a_comment_only_module(tmp_path):
    import ast
    text = "import httpx\n# before_fetch(url) and check_response(url, s) are called elsewhere\n"
    assert {"before_fetch", "check_response"} - _calls(ast.parse(text)) == {"before_fetch", "check_response"}
