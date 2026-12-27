"""Schema version moves: rebuild a dataset from its stored raw payloads into a lake, then compare row by row.

    python -m smt.data.migrate report_facts --from-version 1 --into /path/to/other/lake    (rebuild into a copy)
    python -m smt.data.migrate report_facts --from-version 1                                (compare only)

Rules:
- Only parse() runs: raw payload in, rows out. No fetch, no network, no LLM. The LLM client is blocked while it
  runs, so a parser that tried to call it fails at once instead of spending tokens.
- Each raw payload's rows keep the ingested_at its latest stored parse had, so "newest ingestion wins" picks the
  same row as before.
- The old version folder is only read, never changed or deleted.
- compare() checks the rows readers see (latest per key) in the old folder against the new one, column by
  column, and that every column added by the new version is empty on all of them.
"""

import argparse
import json
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

import pyarrow.parquet as pq

from smt.data.adapter import _to_table
from smt.data.contract import DATASETS
from smt.data.lake import Lake

COMPARED = ("instrument_id", "fiscal_year_end", "item", "value", "unit", "page", "quote", "verified", "published_at",
            "extractor", "check_note", "source", "source_ref", "raw_sha256", "ingested_at")


COMPARED_BY_DATASET = {
    "corporate_actions": ("instrument_id", "ex_date", "action_type", "ratio_num", "ratio_den", "amount", "details",
                          "prev_close", "ref_price", "added_on", "published_at", "source", "source_ref", "raw_sha256",
                          "ingested_at"),
}


def adapters_for(dataset: str) -> dict:
    """source name -> adapter class, for every source that writes the dataset."""
    if dataset == "corporate_actions":
        from smt.sources.corporate_actions import CorporateActionsRegistry
        return {CorporateActionsRegistry.name: CorporateActionsRegistry}
    if dataset != "report_facts":
        raise ValueError(f"no rebuild list for {dataset!r} yet")
    from smt.sources.annual_report import ReportFactsRecord
    from smt.sources.owner_review import OwnerConfirmation, OwnerCorrection, OwnerEntry, OwnerNotFound, OwnerOneOff
    return {c.name: c for c in (ReportFactsRecord, OwnerConfirmation, OwnerCorrection, OwnerEntry, OwnerNotFound,
                                OwnerOneOff)}


class LLMBlocked(RuntimeError):
    pass


@contextmanager
def no_llm():
    """Any LLM call while rebuilding raises (no tokens can be spent)."""
    from smt import llm

    def refuse(*a, **k):
        raise LLMBlocked("a parser tried to call the LLM during a rebuild")
    saved = llm.GuardedClient.complete
    llm.GuardedClient.complete = refuse
    try:
        yield
    finally:
        llm.GuardedClient.complete = saved


def _folder(lake: Lake, dataset: str, version: int) -> Path:
    return lake.canonical / dataset / f"v{version}"


def _rows(lake: Lake, dataset: str, version: int, latest: bool) -> list[dict]:
    """Every stored row in that version folder, or only the one readers see per key (newest ingestion wins,
    as Lake.read_sql)."""
    rows = [r for f in sorted(_folder(lake, dataset, version).rglob("*.parquet")) for r in pq.read_table(f).to_pylist()]
    if not latest:
        return rows
    keep: dict[tuple, dict] = {}
    for r in rows:
        k = tuple(r.get(c) for c in DATASETS[dataset].key)
        if k not in keep or r["ingested_at"] > keep[k]["ingested_at"]:
            keep[k] = r
    return list(keep.values())


def ingested_by_raw(lake: Lake, dataset: str, version: int) -> dict[str, datetime]:
    """raw_sha256 -> ingested_at of its latest stored parse in that version folder."""
    out: dict[str, datetime] = {}
    for r in _rows(lake, dataset, version, latest=False):
        if r["raw_sha256"] not in out or r["ingested_at"] > out[r["raw_sha256"]]:
            out[r["raw_sha256"]] = r["ingested_at"]
    return out


def rebuild(src: Lake, dst: Lake, dataset: str, from_version: int) -> dict:
    """Parse every stored raw payload of the dataset (src) and write rows under the current version (dst)."""
    classes = adapters_for(dataset)
    when = ingested_by_raw(src, dataset, from_version)
    manifest = [json.loads(x) for x in (src.raw / "manifest.jsonl").read_text().splitlines() if x.strip()]
    entries = {e["sha256"]: e for e in manifest if e["dataset"] == dataset}  # same payload saved twice: one file
    stats = {"raw files": len(entries), "rows written": 0, "raw with no stored rows": []}
    with no_llm():
        for sha, e in sorted(entries.items(), key=lambda kv: kv[1]["fetched_at"]):
            if sha not in when:
                stats["raw with no stored rows"].append(e["path"])
                continue
            cls = classes[e["source"]]
            adapter = cls.__new__(cls)  # parse() uses only the payload
            rows = adapter.parse(Lake.load_raw(src.root / e["path"]))
            dst.write(dataset, _to_table(adapter, rows, sha, when[sha]), json.dumps(e.get("meta", {}), sort_keys=True))
            stats["rows written"] += len(rows)
    return stats


def _same(a, b) -> bool:
    if isinstance(a, float) and isinstance(b, float):
        return a == b or (a != a and b != b)
    return a == b


def compare(old: Lake, new: Lake, dataset: str, from_version: int) -> dict:
    """Rows readers see in the old version folder vs the current one, column by column."""
    ds = DATASETS[dataset]
    key = lambda r: tuple(r.get(k) for k in ds.key)  # a key column added later is empty on old rows
    a = {key(r): r for r in _rows(old, dataset, from_version, latest=True)}
    b = {key(r): r for r in _rows(new, dataset, ds.version, latest=True)}
    diffs = []
    for k in sorted(set(a) | set(b), key=str):
        if k not in b:
            diffs.append((k, "missing in the new version", None, None))
        elif k not in a:
            diffs.append((k, "extra in the new version", None, None))
        else:
            # columns the old version already had are compared; columns added since must be empty
            for c in COMPARED_BY_DATASET.get(dataset, COMPARED) + tuple(c for c in ds.added_nullable if c in a[k]
                                                                         and c not in COMPARED_BY_DATASET.get(dataset, ())):
                if not _same(a[k].get(c), b[k].get(c)):
                    diffs.append((k, c, a[k].get(c), b[k].get(c)))
            for c in ds.added_nullable:
                if c not in a[k] and b[k].get(c) is not None:
                    diffs.append((k, f"{c} not empty", None, b[k].get(c)))
    return {"rows before": len(a), "rows after": len(b), "stored rows before (all parses)":
            len(_rows(old, dataset, from_version, latest=False)), "differences": diffs}


def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser(prog="smt.data.migrate")
    p.add_argument("dataset")
    p.add_argument("--from-version", type=int, required=True)
    p.add_argument("--lake", default="data/lake")
    p.add_argument("--into", help="lake to rebuild into; default: compare only, nothing written")
    a = p.parse_args(argv)
    src = Lake(a.lake)
    dst = Lake(a.into) if a.into else src
    if a.into:
        if _folder(dst, a.dataset, DATASETS[a.dataset].version).exists():
            raise SystemExit(f"{_folder(dst, a.dataset, DATASETS[a.dataset].version)} already exists; not written twice")
        print(json.dumps(rebuild(src, dst, a.dataset, a.from_version), indent=1, default=str))
    res = compare(src, dst, a.dataset, a.from_version)
    print(f"rows before {res['rows before']} (stored, all parses: {res['stored rows before (all parses)']}), rows after "
          f"{res['rows after']}, differences {len(res['differences'])}")
    for k, what, x, y in res["differences"]:
        print(f"  DIFF {k}: {what}: {x!r} -> {y!r}")


if __name__ == "__main__":
    main()
