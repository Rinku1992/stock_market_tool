"""The one gate every web fetch goes through (CLAUDE.md hard rule 3, owner's decision 1 Dec 2026).

    headers = before_fetch(url)        # raises SiteBlocked, or waits its turn and returns honest headers
    check_response(url, status, text)  # raises SiteBlocked on a login, paywall, CAPTCHA or block: stop, never get around it

before_fetch refuses a site (host) that has no entry in site_register.json, whose entry says allowed = "no", or
whose check is more than 90 days old (or has no valid date). It keeps at least 5 seconds between two requests to the
same site, and gives a User-Agent that says what the client is. Data fetched this way keeps a lower trust tag and is
cross-checked before it can move a verdict.

EVERY web fetch needs a register entry, official sites included: NSE, BSE, company investor pages and rating
agencies are not exempt (owner's decision, 7 Dec 2026). The only exemptions are paid licensed APIs (Kite) and files
the owner downloads by hand. nseindia.com stays hand-download only: it has no entry, so code may not fetch it.
This module fetches nothing itself.
"""

import json
import time
from datetime import date
from pathlib import Path
from urllib.parse import urlsplit

REGISTER = Path(__file__).with_name("site_register.json")
MAX_AGE_DAYS = 90
MIN_GAP_SECONDS = 5.0
USER_AGENT = "smt-research-tool/0.1 (personal investment research; automated, slow: one request per 5 seconds)"
FIELDS = ("terms_url", "robots_url", "allowed", "what_was_read", "checked_on", "checked_by")
BLOCK_STATUS = {401: "login required", 402: "payment required", 403: "access forbidden", 407: "proxy login required",
                429: "too many requests", 451: "unavailable for legal reasons"}
BLOCK_WORDS = ("captcha", "are you a robot", "verify you are human", "access denied", "please log in", "sign in to continue",
               "subscribe to continue")


class SiteBlocked(RuntimeError):
    """The site may not be read now. Stop; never get around it."""


def host_of(url: str) -> str:
    host = (urlsplit(url).hostname or "").lower()
    if not host:
        raise SiteBlocked(f"{url!r} has no host")
    return host


def load_register(path: Path | None = None) -> dict:
    return json.loads((path or REGISTER).read_text())["sites"]


class SiteGuard:
    def __init__(self, register: dict | None = None, *, today=date.today, clock=time.monotonic, sleep=time.sleep):
        self.sites = load_register() if register is None else register
        self.today, self.clock, self.sleep = today, clock, sleep
        self.last: dict[str, float] = {}

    def entry(self, url: str) -> dict:
        """The register entry for the url's site, or SiteBlocked with the reason."""
        host = host_of(url)
        e = self.sites.get(host)
        if e is None:
            raise SiteBlocked(f"{host}: not in the site register; read its terms and robots.txt and record them first")
        missing = [f for f in FIELDS if not e.get(f)]
        if missing:
            raise SiteBlocked(f"{host}: register entry is missing {', '.join(missing)}")
        if e["allowed"] != "yes":
            raise SiteBlocked(f"{host}: the register says automated access is not allowed ({e['what_was_read']})")
        try:
            checked = date.fromisoformat(e["checked_on"])
        except (TypeError, ValueError):
            raise SiteBlocked(f"{host}: checked_on {e['checked_on']!r} is not a date") from None
        age = (self.today() - checked).days
        if age > MAX_AGE_DAYS:
            raise SiteBlocked(f"{host}: terms and robots.txt were checked {age} days ago (on {checked}); re-check them "
                              f"(every {MAX_AGE_DAYS} days)")
        if age < 0:
            raise SiteBlocked(f"{host}: checked_on {checked} is in the future")
        return e

    def before_fetch(self, url: str) -> dict:
        """Check the register, wait so requests to one site are at least 5 seconds apart, return the headers."""
        self.entry(url)
        host = host_of(url)
        if host in self.last:
            gap = self.clock() - self.last[host]
            if gap < MIN_GAP_SECONDS:
                self.sleep(MIN_GAP_SECONDS - gap)
        self.last[host] = self.clock()
        return {"User-Agent": USER_AGENT}


def check_response(url: str, status: int, text: str = "") -> None:
    """Stop at a login, paywall, CAPTCHA or block (never retry around it)."""
    host = host_of(url)
    if status in BLOCK_STATUS:
        raise SiteBlocked(f"{host}: HTTP {status} ({BLOCK_STATUS[status]}); stop, do not get around it")
    low = (text or "")[:20_000].lower()
    word = next((w for w in BLOCK_WORDS if w in low), None)
    if word:
        raise SiteBlocked(f"{host}: the page shows {word!r}; stop, do not get around it")


_default: SiteGuard | None = None


def before_fetch(url: str) -> dict:
    """The guard every web fetch must call first, official sites included (one shared spacing clock per process)."""
    global _default
    if _default is None:
        _default = SiteGuard()
    return _default.before_fetch(url)
