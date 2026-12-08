"""Schema moves for report_facts (v1 -> v2, value_text; v2 -> v3, entry_ref, after_tax_value, booked_in): rebuild from
raw, no LLM, row-by-row compare."""

from datetime import datetime, timezone

import pyarrow.parquet as pq
import pytest
from test_report_facts import FY, ISIN, _stored_extraction

from smt.data import migrate
from smt.data.contract import DATASETS
from smt.data.lake import Lake
from smt.llm import FakeLLM
from smt.store import FeatureStore


def _with_confirmation(tmp_path):
    from smt.data.adapter import ingest
    from smt.sources.owner_review import OwnerConfirmation, find_row
    lake, _ = _stored_extraction(tmp_path)
    row = find_row(lake, ISIN, "interest_on_lease_liabilities", FY)
    ingest(OwnerConfirmation(row, "FY26 column checked", confirmed_at=datetime(2026, 11, 15, tzinfo=timezone.utc)), lake)
    return lake


V = DATASETS["report_facts"].version


def test_report_facts_is_version_4_with_nullable_one_off_columns():
    ds = DATASETS["report_facts"]
    assert ds.version == 4 and ds.added_nullable == ("value_text", "entry_ref", "after_tax_value", "booked_in",
                                                     "one_off_class", "document", "xbrl_line")
    assert all(ds.schema.field(c).nullable for c in ds.added_nullable)
    assert "entry_ref" in ds.key


def test_old_adapters_store_value_text_empty(tmp_path):
    lake = _with_confirmation(tmp_path)
    rows = migrate._rows(lake, "report_facts", V, latest=False)
    assert rows and all(r[c] is None for r in rows for c in DATASETS["report_facts"].added_nullable)


def test_rebuild_into_a_copy_is_identical_and_keeps_ingested_at(tmp_path):
    src = _with_confirmation(tmp_path / "a")
    dst = Lake(tmp_path / "b")
    stats = migrate.rebuild(src, dst, "report_facts", V)
    assert stats["raw files"] == 2 and stats["raw with no stored rows"] == []
    res = migrate.compare(src, dst, "report_facts", V)
    assert res["rows before"] == res["rows after"] > 0 and res["differences"] == []
    before = {r["raw_sha256"]: r["ingested_at"] for r in migrate._rows(src, "report_facts", V, False)}
    after = {r["raw_sha256"]: r["ingested_at"] for r in migrate._rows(dst, "report_facts", V, False)}
    assert before == after
    assert all(not p.is_relative_to(src.root) for p in dst.canonical.rglob("*.parquet"))  # nothing written in src


def test_a_changed_or_missing_row_is_reported(tmp_path):
    src = _with_confirmation(tmp_path / "a")
    dst = Lake(tmp_path / "b")
    migrate.rebuild(src, dst, "report_facts", V)
    f = next(dst.canonical.rglob("*.parquet"))
    t = pq.read_table(f)
    rows = t.to_pylist()
    rows[0]["quote"] = (rows[0]["quote"] or "") + " changed"
    pq.write_table(t.from_pylist(rows, schema=t.schema), f)
    res = migrate.compare(src, dst, "report_facts", V)
    assert any(d[1] == "quote" for d in res["differences"])
    f.unlink()
    assert any(d[1] == "missing in the new version" for d in migrate.compare(src, dst, "report_facts", V)["differences"])


def test_rebuild_cannot_call_the_llm(tmp_path):
    llm = FakeLLM(FeatureStore(), {"report_facts": "{}"})
    with migrate.no_llm():
        with pytest.raises(migrate.LLMBlocked):
            llm.complete(task="report_facts", prompt="x")
    assert llm.complete(task="report_facts", prompt="x") == "{}"  # restored afterwards


def test_cli_refuses_to_write_a_version_folder_twice(tmp_path):
    src = _with_confirmation(tmp_path / "a")
    with pytest.raises(SystemExit):
        migrate.main(["report_facts", "--from-version", str(V), "--lake", str(src.root), "--into", str(src.root)])


def test_v2_rows_move_to_v3_unchanged(tmp_path):
    """A v2 folder (rows without the v3 columns) rebuilt into v3: same rows, value_text compared, new columns empty."""
    src = _with_confirmation(tmp_path / "a")
    v3 = migrate._folder(src, "report_facts", V)
    v2 = migrate._folder(src, "report_facts", 2)
    for f in v3.rglob("*.parquet"):  # make the stored rows look like v2 ones: drop the v3 columns
        t = pq.read_table(f)
        t = t.drop([c for c in ("entry_ref", "after_tax_value", "booked_in") if c in t.column_names])
        out = v2 / f.relative_to(v3)
        out.parent.mkdir(parents=True, exist_ok=True)
        pq.write_table(t, out)
        f.unlink()
    dst = Lake(tmp_path / "b")
    migrate.rebuild(src, dst, "report_facts", 2)
    res = migrate.compare(src, dst, "report_facts", 2)
    assert res["rows before"] == res["rows after"] > 0 and res["differences"] == []


def test_v3_rows_move_to_v4_unchanged(tmp_path):
    """A v3 folder (rows without the v4 columns) rebuilt into v4: same rows, v3 columns compared, new columns empty."""
    src = _with_confirmation(tmp_path / "a")
    v4 = migrate._folder(src, "report_facts", V)
    v3 = migrate._folder(src, "report_facts", 3)
    for f in v4.rglob("*.parquet"):
        t = pq.read_table(f)
        t = t.drop([c for c in ("one_off_class", "document", "xbrl_line") if c in t.column_names])
        out = v3 / f.relative_to(v4)
        out.parent.mkdir(parents=True, exist_ok=True)
        pq.write_table(t, out)
        f.unlink()
    dst = Lake(tmp_path / "b")
    migrate.rebuild(src, dst, "report_facts", 3)
    res = migrate.compare(src, dst, "report_facts", 3)
    assert res["rows before"] == res["rows after"] > 0 and res["differences"] == []


def test_a_v3_one_off_payload_parses_byte_for_byte_as_before():
    """The v3 one-off adapter payload (no class keys) gives the same row as before, with the v4 columns empty."""
    import json

    from smt.sources.owner_review import OwnerOneOff
    d = {"instrument_id": "I", "quarter_end": "2026-03-31", "entry_ref": "labour-codes", "value_crore": "-101.0",
         "after_tax_crore": None, "booked_in": "exceptional_items", "page": 17, "quote": "q", "why": [],
         "other_income_crore": None, "filed_on": "2026-11-05", "pdf_file": "r.pdf", "pdf_sha256": "ab" * 32, "note": "n"}
    r = OwnerOneOff.__new__(OwnerOneOff).parse(json.dumps(d).encode())[0]
    assert r["check_note"] == ("proposed one-off, every check passed (quote on the page word for word, amount in the "
                               "quote, called one-time or non-recurring); n")
    assert (r["one_off_class"], r["document"], r["xbrl_line"]) == (None, None, None)
