"""Management say-do: transcripts in, promises out, the owner's hand check.

    python -m smt.say_do_cli add TCS data/transcripts/TCS_2026-01-12.pdf --call-date 2026-01-12 \
        --url https://... --fetched-on 2026-12-13
    python -m smt.say_do_cli plan [TCS TITAN M&MFIN] [--limit 60000]       # dry run: no LLM call, nothing stored
    python -m smt.say_do_cli extract [TCS TITAN M&MFIN] [--limit 60000]    # one LLM call per transcript
    python -m smt.say_do_cli show TCS [--as-of 2026-12-12]                 # every promise with its status and source

`add` stores a transcript PDF the owner downloaded by hand (tcs.com, titancompany.in and mahindrafinance.com refuse
automated access; site register, 12 Dec 2026). `plan` pre-filters every stored transcript that has no promises yet,
prints the characters kept against the total and the token estimate (2.5 characters a token, + 4,000 output), and
the total. When the total passes --limit, the oldest calls are dropped first and named. `extract` does the same, then
makes the calls (the guard's run cap is the limit) and stores the checked promises. A reply cut off at the output
limit is a failed call: nothing stored, never cached, no retry.
"""

import argparse
import json
import os
import sys
from datetime import date
from pathlib import Path

from smt.data.adapter import ingest
from smt.data.lake import Lake
from smt.data.members import symbol_to_isin
from smt.llm import estimate_tokens
from smt.sources import transcripts as tr

DEFAULT_LIMIT = 60_000


def _lake() -> Lake:
    return Lake(os.environ.get("SMT_LAKE_PATH", "data/lake"))


def stored_transcripts(lake: Lake) -> list[dict]:
    if not lake.has("documents"):
        return []
    cols = ["doc_id", "instrument_id", "event_date", "url", "file_path", "fetched_on", "fetched_by"]
    rows = lake.query(f"SELECT DISTINCT {', '.join(cols)} FROM {lake.read_sql('documents')} "
                      "WHERE doc_type = 'concall_transcript' ORDER BY event_date", [])
    return [dict(zip(cols, r)) for r in rows]


def done_calls(lake: Lake) -> set[tuple[str, date]]:
    if not lake.has("promises"):
        return set()
    return {(a, b) for a, b in lake.query(f"SELECT DISTINCT instrument_id, call_date FROM {lake.read_sql('promises')}", [])}


def doc_bytes(lake: Lake, doc_id: str) -> bytes:
    """The stored PDF, from the lake's raw layer (the manifest gives its path)."""
    man = lake.raw / "manifest.jsonl"
    for line in man.read_text().splitlines() if man.exists() else []:
        d = json.loads(line)
        if d["sha256"] == doc_id:
            return Lake.load_raw(lake.root / d["path"])
    raise LookupError(f"raw file for document {doc_id[:12]} not found in the lake manifest")


def pdf_text(data: bytes) -> str:
    import io

    from pypdf import PdfReader

    return "\n".join((p.extract_text() or "") for p in PdfReader(io.BytesIO(data)).pages)


def plan(lake: Lake, isins: dict[str, str], symbols: list[str], limit: int) -> list[dict]:
    """Transcripts to read, oldest dropped first while the estimate passes the limit. Prints the table."""
    by_iid = {v: k for k, v in isins.items()}
    want = {isins[s.upper()] for s in symbols} if symbols else None
    done = done_calls(lake)
    jobs = []
    for d in stored_transcripts(lake):
        if (want is not None and d["instrument_id"] not in want) or (d["instrument_id"], d["event_date"]) in done:
            continue
        text = pdf_text(doc_bytes(lake, d["doc_id"]))
        sents = tr.sentences(text)
        keep = tr.prefilter(sents)
        excerpt = tr.kept_text(sents, keep)
        sym = by_iid.get(d["instrument_id"], d["instrument_id"])
        prompt = tr.prompt_for(sym, d["event_date"], excerpt)
        est_in, est_out = estimate_tokens(prompt, tr.SYSTEM, tr.MAX_TOKENS)
        jobs.append({**d, "symbol": sym, "text": text, "excerpt": excerpt, "prompt": prompt, "est": est_in + est_out,
                     "chars_total": len(text), "chars_kept": len(excerpt)})
    for j in jobs:
        print(f"{j['symbol']} call {j['event_date']}: kept {j['chars_kept']:,} of {j['chars_total']:,} characters "
              f"({j['chars_kept'] / j['chars_total'] if j['chars_total'] else 0:.0%}); estimate {j['est']:,} tokens")
    total = sum(j["est"] for j in jobs)
    print(f"Total estimate: {total:,} tokens (limit {limit:,}).")
    dropped = []
    while jobs and total > limit:
        old = min(jobs, key=lambda j: j["event_date"])
        jobs.remove(old)
        dropped.append(old)
        total -= old["est"]
    for j in dropped:
        print(f"Dropped (oldest first, over the limit): {j['symbol']} call {j['event_date']} ({j['est']:,} tokens).")
    if dropped:
        print(f"Total after dropping: {total:,} tokens.")
    return jobs


def extract(lake: Lake, jobs: list[dict], llm) -> None:
    for j in jobs:
        model = llm.model_for(tr.TASK)
        answer = llm.complete(task=tr.TASK, prompt=j["prompt"], system=tr.SYSTEM, max_tokens=tr.MAX_TOKENS,
                              thinking=tr.THINKING_OFF.get(model))
        stop = llm.last_stop_reason
        if stop == "max_tokens":
            print(f"{j['symbol']} call {j['event_date']}: reply CUT OFF at {tr.MAX_TOKENS:,} output tokens: a failed "
                  "call; nothing stored, not cached, no retry.")
            continue
        ex = tr.Extraction(j["instrument_id"], j["symbol"], j["event_date"], j["doc_id"], model, answer, stop, j["text"],
                           j["excerpt"])
        if tr.parse_answer(answer) is None:
            print(f"{j['symbol']} call {j['event_date']}: the reply is not the JSON asked for; nothing stored.")
            continue
        ingest(tr.PromiseRecord(ex), lake)
        checked = tr.check_all(ex)
        print(f"{j['symbol']} call {j['event_date']}: {len(checked)} written, {sum(c.ok for c in checked)} kept, "
              f"{sum(not c.ok for c in checked)} dropped.")


def show(lake: Lake, symbol: str, iid: str, as_of: date) -> None:
    """Every promise, kept and dropped, with the status, the result used and its source row."""
    from smt.analysts.base import AnalystContext
    from smt.analysts.say_do import assess_all, claim_text, load_promises
    from smt.store import FeatureStore

    ctx = AnalystContext(symbol=symbol, as_of=as_of, store=FeatureStore(":memory:"), lake=lake, instrument_id=iid)
    done, fin = assess_all(ctx)
    print(f"{symbol}: kept promises as of {as_of} ({fin.basis if fin else 'no'} figures)")
    for i, (p, status, text, src) in enumerate(done, 1):
        print(f"\n{i}. call {p['call_date']} ({p['entry_ref']}), {p['speaker']}\n   quote: \"{p['quote']}\"\n"
              f"   metric: {p['metric']} (as said: {p['metric_as_said']}); claim: {claim_text(p)}\n"
              f"   status: {status}\n   result: {text}\n   source row: {src or '-'}")
    bad = [r for r in load_promises(lake, iid, as_of, verified_only=False) if not r["verified"]]
    print(f"\n{symbol}: dropped promises ({len(bad)})")
    for r in bad:
        print(f"- call {r['call_date']} ({r['entry_ref']}), {r['speaker']}: \"{r['quote']}\"\n  reason: {r['check_note']}")


def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser(prog="python -m smt.say_do_cli", description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    a = sub.add_parser("add")
    a.add_argument("symbol")
    a.add_argument("pdf")
    a.add_argument("--call-date", required=True, type=date.fromisoformat)
    a.add_argument("--fetched-on", required=True, type=date.fromisoformat)
    a.add_argument("--url")
    a.add_argument("--title")
    for name in ("plan", "extract"):
        s = sub.add_parser(name)
        s.add_argument("symbols", nargs="*")
        s.add_argument("--limit", type=int, default=DEFAULT_LIMIT)
    s = sub.add_parser("show")
    s.add_argument("symbol")
    s.add_argument("--as-of", type=date.fromisoformat, default=date.today())
    args = p.parse_args(argv)
    lake = _lake()
    isins = symbol_to_isin(lake)
    if args.cmd == "add":
        iid = isins.get(args.symbol.upper())
        if iid is None:
            p.error(f"unknown symbol {args.symbol}")
        if not Path(args.pdf).is_file():
            p.error(f"no file {args.pdf}")
        ingest(tr.TranscriptFile(iid, args.pdf, args.call_date, args.fetched_on, args.url, args.title), lake)
        print(f"stored {args.symbol} transcript of the call on {args.call_date} (as-of = call date)")
        return
    if args.cmd == "show":
        show(lake, args.symbol.upper(), isins[args.symbol.upper()], args.as_of)
        return
    jobs = plan(lake, isins, args.symbols, args.limit)
    if args.cmd == "plan" or not jobs:
        return
    from dotenv import load_dotenv

    from smt.llm import ClaudeClient
    from smt.store import FeatureStore

    load_dotenv()
    llm = ClaudeClient(FeatureStore(os.environ.get("SMT_DB_PATH", "data/smt.duckdb")), max_run_tokens=args.limit)
    extract(lake, jobs, llm)
    print(f"Tokens this run: {llm.run_tokens:,} (cache hits {llm.cache_hits}).")


if __name__ == "__main__":
    main(sys.argv[1:])
