"""Web app, part 1: the same pages as the command line, in a browser on this computer only.

    python -m smt.web                  (http://127.0.0.1:8000; any other host is refused)

Pages are built on the server by the same functions as `python -m smt.report` (make_report, make_portfolio_report)
and `python -m smt.sentinel` (make_sentinel_report, which stores no run when called from the app) and `python -m smt.scan`
(make_scan_report, the universe screen; stores nothing)
and written to reports/ as today; the app shows the written HTML file with one bar added after <body>: the header
line "Built <time IST>, as of <date>", links, and buttons. Nothing else on the page differs from the command line.

Rules (DECISIONS.md, 12 Dec 2026):
- No Kite call: holdings come from the lake only. No secret is read, except that the case-against steps (estimate and
  Confirm) load .env into the process, exactly as `python -m smt.report --case-against` does; it is never shown.
- A default page (case against not run) this app built for the same stock (or the portfolio) and as-of date in the
  last 15 minutes is shown again, with "Built at <time>" and a Rebuild button. Command-line pages and case-against
  pages are never reused.
- Rebuild and the case-against estimate are POST only; a POST whose Sec-Fetch-Site header says another site is refused.
- Case against: the estimate (POST) shows a confirm page with the token estimate from the guard's dry run (DryRunClient: no API
  client, nothing sent). Only a POST with the one-time code from that confirm page runs the reviewers, through
  llm.py and the budget guard. Codes are single use and expire after 10 minutes.
- Errors are plain text with the reason, never a stack trace.
- Only the Host 127.0.0.1 or localhost is served (a web page from another site cannot drive this app through DNS
  tricks); every page passes check_words.
"""

import difflib
import html
import os
import re
import secrets
import threading
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import quote

from fastapi import FastAPI, Form, Request
from fastapi.responses import HTMLResponse, PlainTextResponse
from starlette.middleware.trustedhost import TrustedHostMiddleware

from smt import report as rp
from smt.review_llm import TASK

IST = timezone(timedelta(hours=5, minutes=30))
HOST = "127.0.0.1"
PORT = 8000
FRESH = timedelta(minutes=15)
CODE_TTL = 600  # seconds a confirm code stays valid
SYMBOL_RE = re.compile(r"^[A-Za-z0-9&._-]{1,30}$")
BAR_START, BAR_END = "<!-- app bar -->", "<!-- /app bar -->"
APP_CSS = (".appbar{border:1px solid #ccc;padding:.5em 1em;margin-bottom:1em;background:#f6f6f6}"
           ".appbar form{display:inline;margin-right:1em}.appbar .built{font-weight:bold}")


class AppError(Exception):
    """A plain-text answer with a reason and an HTTP status."""

    def __init__(self, msg: str, status: int = 400):
        super().__init__(msg)
        self.status = status


def check_host(host: str) -> str:
    if host != HOST:
        raise ValueError(f"host {host!r} refused: the app serves this computer only (host {HOST}). Nothing was started.")
    return host


def today_ist() -> date:
    return datetime.now(IST).date()


def parse_as_of(raw: str | None) -> date:
    if not raw:
        return today_ist()
    try:
        d = date.fromisoformat(raw)
    except ValueError:
        raise AppError(f"as_of {raw!r} is not a date (use YYYY-MM-DD).")
    if d > today_ist():
        raise AppError(f"as_of {d} is in the future (today in India is {today_ist()}); refused.")
    return d


def _fmt_time(t: datetime) -> str:
    return t.astimezone(IST).strftime("%Y-%m-%d %H:%M IST")


def _wrap(title: str, body: str) -> str:
    e = html.escape
    return (f"<!doctype html><html lang='en'><head><meta charset='utf-8'><meta name='viewport' "
            f"content='width=device-width, initial-scale=1'><title>{e(title)}</title><style>{rp.CSS}{APP_CSS}</style>"
            f"</head><body>{body}</body></html>")


def _page(text: str) -> HTMLResponse:
    rp.check_words(text)
    return HTMLResponse(text)


def create_app(lake_path: str | None = None, reports_dir: Path | None = None, db_path: str | None = None,
               client_factory=None, dry_client_factory=None) -> FastAPI:
    """lake_path, reports_dir and db_path default to data/lake, reports/ and data/smt.duckdb (env SMT_LAKE_PATH,
    SMT_DB_PATH). client_factory(store) makes the real LLM client (default ClaudeClient after loading .env);
    dry_client_factory(store) the dry-run one (default DryRunClient). Tests pass fakes."""
    lake_path = lake_path or os.environ.get("SMT_LAKE_PATH", "data/lake")
    reports_dir = Path(reports_dir or rp.REPORTS_DIR)
    db_path = db_path or os.environ.get("SMT_DB_PATH", "data/smt.duckdb")
    lock = threading.Lock()  # one engine run at a time (one lake, one store)
    codes: dict[str, tuple[str, date, float]] = {}

    app = FastAPI(title="smt", docs_url=None, redoc_url=None, openapi_url=None)
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=[HOST, "localhost"])

    @app.middleware("http")
    async def _same_site_posts_only(request: Request, call_next):
        """A POST (Rebuild, estimate, Confirm) is refused when the browser says it came from another site. Browsers set
        Sec-Fetch-Site; "same-origin" is this app, "none" is the owner typing or a bookmark. No header (an old browser or
        a script on this computer) is let through: the Host check and the one-time code still apply."""
        site = request.headers.get("sec-fetch-site")
        if request.method == "POST" and site is not None and site not in ("same-origin", "none"):
            return PlainTextResponse(f"Refused: this request came from another site (Sec-Fetch-Site: {site}).", 403)
        return await call_next(request)

    @app.exception_handler(AppError)
    async def _app_error(request: Request, exc: AppError):
        return PlainTextResponse(str(exc), status_code=exc.status)

    @app.exception_handler(Exception)
    async def _any_error(request: Request, exc: Exception):  # the reason in one line, never a stack trace
        return PlainTextResponse(f"Error: {type(exc).__name__}: {exc}", status_code=500)

    # ------------------------------------------------------------ helpers

    def known() -> dict[str, str]:
        from smt.data.lake import Lake
        from smt.data.members import symbol_to_isin

        return symbol_to_isin(Lake(lake_path))

    def names() -> dict[str, str]:
        """symbol -> stored company name, when the instruments dataset holds one (empty otherwise)."""
        from smt.data.lake import Lake

        lake = Lake(lake_path)
        if not lake.has("instruments"):
            return {}
        rows = lake.query(f"SELECT symbol, name FROM {lake.read_sql('instruments')} WHERE valid_to IS NULL")
        return {s.upper(): n for s, n in rows if s and n}

    def matches(q: str, symbols: list[str], nm: dict[str, str]) -> list[str]:
        qu = q.strip().upper()
        if not qu:
            return []
        hits = [s for s in symbols if qu in s or qu in nm.get(s, "").upper()]
        hits += [s for s in difflib.get_close_matches(qu, symbols, n=8, cutoff=0.6) if s not in hits]
        hits.sort(key=lambda s: (s != qu, not s.startswith(qu), s))
        return hits[:20]

    def symbol_ok(symbol: str) -> str:
        sym = symbol.upper()
        if not SYMBOL_RE.match(sym):
            raise AppError(f"{symbol!r} is not a symbol.", 404)
        syms = known()
        if sym not in syms:
            close = difflib.get_close_matches(sym, list(syms), n=5, cutoff=0.6)
            raise AppError(f"{sym}: unknown symbol (not in your stored holdings or the stored Nifty 100 list)."
                           + (f" Close matches: {', '.join(close)}." if close else ""), 404)
        return sym

    built: dict[tuple, tuple[datetime, str]] = {}  # default pages this app built: (kind, symbol, date) -> (time, html)

    def recent(key: tuple) -> tuple[datetime, str] | None:
        """A default page (case against not run) built by this app, on its own lake, in the last 15 minutes. Pages
        from the command line or another lake, and case-against pages, are never reused."""
        got = built.get(key)
        return got if got and datetime.now(timezone.utc) - got[0] <= FRESH else None

    def build(key: tuple, fn) -> tuple[datetime, str]:
        with lock:
            _, ph, _ = _run(fn)
            built[key] = (datetime.now(timezone.utc), Path(ph).read_text())  # read under the lock: never half written
        return built[key]

    def bar(header: str, as_of: date, rebuild: str | None = None, extra: str = "") -> str:
        e = html.escape
        parts = [BAR_START, "<div class='appbar'>", f"<p class='built'>{e(header)}</p>",
                 f"<p><a href='/?as_of={as_of}'>Home</a> &middot; <a href='/portfolio?as_of={as_of}'>Portfolio</a> &middot; "
                 f"<a href='/sentinel?as_of={as_of}'>Sentinel</a> &middot; <a href='/scan?as_of={as_of}'>Screen</a></p>"]
        if rebuild:
            parts.append(f"<form method='post' action='{e(rebuild)}/rebuild'><input type='hidden' name='as_of' "
                         f"value='{as_of}'><button type='submit'>Rebuild</button></form>")
        parts += [extra, "</div>", BAR_END]
        return "".join(parts)

    def show(text: str, header: str, as_of: date, rebuild: str, extra: str = "") -> HTMLResponse:
        return _page(text.replace("<body>", "<body>" + bar(header, as_of, rebuild, extra), 1))

    def ca_button(sym: str, as_of: date) -> str:
        return (f"<form method='post' action='/stock/{quote(sym, safe='')}/case-against/estimate'>"
                f"<input type='hidden' name='as_of' value='{as_of}'><button type='submit'>Case against</button></form>")

    # ------------------------------------------------------------ pages

    @app.get("/", response_class=HTMLResponse)
    def home(q: str = "", as_of: str | None = None):
        d = parse_as_of(as_of)
        e = html.escape
        syms = sorted(known())
        nm = names()
        body = [f"<h1>Stock reports</h1><form method='get' action='/'>",
                f"<label>Symbol or name <input name='q' value='{e(q)}' autofocus></label> ",
                f"<label>As of <input type='date' name='as_of' value='{d}' max='{today_ist()}'></label> ",
                "<button type='submit'>Find</button></form>",
                f"<p><a href='/portfolio?as_of={d}'>Portfolio page</a> &middot; "
                f"<a href='/sentinel?as_of={d}'>Sentinel</a> &middot; <a href='/scan?as_of={d}'>Screen</a></p>"]
        if q.strip():
            hits = matches(q, syms, nm)
            if hits:
                body.append("<h2>Matches</h2><ul>" + "".join(
                    f"<li><a href='/stock/{quote(s, safe='')}?as_of={d}'>{e(s)}</a>"
                    + (f" ({e(nm[s])})" if s in nm else "") + "</li>" for s in hits) + "</ul>")
            else:
                body.append(f"<p>No stored instrument matches {e(q)!s}.</p>")
        body.append(f"<p class='muted'>{len(syms)} stored symbols (your holdings and the stored Nifty 100 list)."
                    + ("" if nm else " Company names are not stored, so matching is on the symbol only.") + "</p>")
        return _page(_wrap("Stock reports", "".join(body)))

    @app.get("/stock/{symbol}", response_class=HTMLResponse)
    def stock(symbol: str, as_of: str | None = None):
        return _stock(symbol, as_of, False)

    @app.post("/stock/{symbol}/rebuild", response_class=HTMLResponse)
    def stock_rebuild(symbol: str, as_of: str = Form("")):
        return _stock(symbol, as_of, True)

    def _stock(symbol: str, as_of: str | None, rebuild: bool):
        d = parse_as_of(as_of)
        sym = symbol_ok(symbol)
        here, key = f"/stock/{quote(sym, safe='')}", ("stock", sym, d)
        got = None if rebuild else recent(key)
        if got is not None:
            return show(got[1], f"Built at {_fmt_time(got[0])}, as of {d}", d, here, ca_button(sym, d))
        t, text = build(key, lambda: rp.make_report(sym, d, lake_path, reports_dir))
        return show(text, f"Built {_fmt_time(t)}, as of {d}", d, here, ca_button(sym, d))

    @app.get("/portfolio", response_class=HTMLResponse)
    def portfolio(as_of: str | None = None):
        return _portfolio(as_of, False)

    @app.post("/portfolio/rebuild", response_class=HTMLResponse)
    def portfolio_rebuild(as_of: str = Form("")):
        return _portfolio(as_of, True)

    def _portfolio(as_of: str | None, rebuild: bool):
        d = parse_as_of(as_of)
        key = ("portfolio", "", d)
        got = None if rebuild else recent(key)
        if got is not None:
            return show(got[1], f"Built at {_fmt_time(got[0])}, as of {d}", d, "/portfolio")
        t, text = build(key, lambda: rp.make_portfolio_report(d, lake_path, reports_dir))
        return show(text, f"Built {_fmt_time(t)}, as of {d}", d, "/portfolio")

    @app.get("/scan", response_class=HTMLResponse)
    def scan(as_of: str | None = None, index: str = "NIFTY100"):
        return _scan(as_of, index, False)

    @app.post("/scan/rebuild", response_class=HTMLResponse)
    def scan_rebuild(as_of: str = Form(""), index: str = Form("NIFTY100")):
        return _scan(as_of, index, True)

    def _scan(as_of: str | None, index: str, rebuild: bool):
        """The same page as python -m smt.scan (code only, stores nothing in the lake), built on a GET as the other
        pages are."""
        from smt.scan import index_id_of, make_scan_report

        d = parse_as_of(as_of)
        if not re.match(r"^(IDX:)?[A-Za-z0-9_]{1,30}$", index):
            raise AppError(f"{index!r} is not an index name.", 404)
        idx = index_id_of(index)
        key = ("scan", idx, d)
        got = None if rebuild else recent(key)
        if got is not None:
            return show(got[1], f"Built at {_fmt_time(got[0])}, as of {d}", d, "/scan")
        t, text = build(key, lambda: make_scan_report(d, lake_path, reports_dir, idx, on_plan=lambda _: None)[:3])
        return show(text, f"Built {_fmt_time(t)}, as of {d}", d, "/scan")

    @app.get("/sentinel", response_class=HTMLResponse)
    def sentinel(as_of: str | None = None):
        return _sentinel(as_of, False)

    @app.post("/sentinel/rebuild", response_class=HTMLResponse)
    def sentinel_rebuild(as_of: str = Form("")):
        return _sentinel(as_of, True)

    def _sentinel(as_of: str | None, rebuild: bool):
        """The same page as python -m smt.sentinel, built on a GET as the other pages are; it stores no run (a page
        view never writes to the lake), so the comparison is with the last run stored by the command line."""
        from smt.sentinel import make_sentinel_report

        d = parse_as_of(as_of)
        key = ("sentinel", "", d)
        got = None if rebuild else recent(key)
        if got is not None:
            return show(got[1], f"Built at {_fmt_time(got[0])}, as of {d}", d, "/sentinel")
        t, text = build(key, lambda: make_sentinel_report(d, lake_path, reports_dir, store=False))
        return show(text, f"Built {_fmt_time(t)}, as of {d}", d, "/sentinel")

    @app.post("/stock/{symbol}/case-against/estimate", response_class=HTMLResponse)
    def case_against_confirm(symbol: str, as_of: str = Form("")):
        """The confirm page: the guard's dry run only. Nothing is sent from here."""
        d = parse_as_of(as_of)
        sym = symbol_ok(symbol)
        from smt.store import FeatureStore

        e = html.escape
        with lock:
            store = FeatureStore(db_path)
            dry = (dry_client_factory or _dry_client)(store)
            page = _run(lambda: rp.build_report(sym, d, lake_path, llm=dry))
        ca = page.case_against
        back = f"/stock/{quote(sym, safe='')}?as_of={d}"
        body = [f"<h1>{e(sym)}: case against, as of {d}</h1>"]
        if ca.status == "not run" and "dry run" not in ca.why:
            body.append(f"<p>The reviewers cannot run: {e(ca.why)}.</p><p><a href='{back}'>Back to the page</a></p>")
            return _page(_wrap(f"{sym} case against", "".join(body)))
        est = ca.estimate
        caps = (f"Caps: {dry.max_run_tokens:,} tokens a run, {dry.max_day_tokens:,} a day (India time); the guard "
                "checks again before the call and refuses if a cap would be passed.")
        if dry.cache_hits:
            body.append("<p>The answer for this exact page is already in the cache: 0 tokens.</p>")
        else:
            body.append(f"<p>Estimated tokens (guard dry run, no call made): <strong>{est:,}</strong> for one call "
                        f"(model {e(dry.model_for(TASK))}).</p>")
        code = secrets.token_urlsafe(24)
        now = time.time()
        for k in [k for k, v in codes.items() if now - v[2] > CODE_TTL]:
            del codes[k]
        codes[code] = (sym, d, now)
        body += [f"<p class='muted'>{e(caps)}</p>",
                 f"<form method='post' action='/stock/{quote(sym, safe='')}/case-against'>",
                 f"<input type='hidden' name='as_of' value='{d}'><input type='hidden' name='code' value='{code}'>",
                 "<button type='submit'>Confirm</button></form> ",
                 f"<p><a href='{back}'>Cancel</a></p>"]
        return _page(_wrap(f"{sym} case against", "".join(body)))

    @app.post("/stock/{symbol}/case-against", response_class=HTMLResponse)
    def case_against_run(symbol: str, as_of: str = Form(""), code: str = Form("")):
        d = parse_as_of(as_of)
        sym = symbol_ok(symbol)
        got = codes.pop(code, None) if code else None
        if got is None or got[0] != sym or got[1] != d or time.time() - got[2] > CODE_TTL:
            raise AppError("Not run: no valid confirm. Open the Case against button on the stock page and press "
                           "Confirm on the estimate page (a confirm is used once and lasts 10 minutes).", 403)
        from smt.store import FeatureStore

        with lock:
            llm = (client_factory or _claude_client)(FeatureStore(db_path))
            built.pop(("stock", sym, d), None)  # the next plain visit builds the default page again
            _, ph, _ = _run(lambda: rp.make_report(sym, d, lake_path, reports_dir, llm=llm))
            text = Path(ph).read_text()
        used = (f"Case against run: tokens used {getattr(llm, 'run_tokens', 0):,}; cache hits "
                f"{getattr(llm, 'cache_hits', 0)}.")
        return show(text, f"Built {_fmt_time(datetime.now(timezone.utc))}, as of {d}", d,
                     f"/stock/{quote(sym, safe='')}", f"<p>{html.escape(used)}</p>")

    return app


def _load_env() -> None:
    """.env into the process, as `python -m smt.report --case-against` does: the API key, the model and the caps. Done
    before the dry run too, so the estimate uses the same model, cache key and caps as the real call. Never shown."""
    from dotenv import load_dotenv

    load_dotenv(".env")


def _dry_client(store):
    from smt.llm import DryRunClient

    _load_env()
    return DryRunClient(store)


def _claude_client(store):
    """The real client, made only after Confirm."""
    from smt.llm import ClaudeClient

    _load_env()
    return ClaudeClient(store)


def _run(fn):
    """Engine errors become plain-text answers (make_report and make_portfolio_report stop with SystemExit; the sentinel
    stops with SentinelStopped on stale prices)."""
    from smt.sentinel import SentinelStopped

    try:
        return fn()
    except SentinelStopped as e:
        raise AppError(f"Not built: {e}", 409)
    except SystemExit as e:
        raise AppError(f"Not built: {e.code if e.code is not None else 'stopped'}", 404)
