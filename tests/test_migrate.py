"""Schema move for report_facts (v1 -> v2, value_text added): rebuild from raw, no LLM, row-by-row compare."""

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


def test_report_facts_is_version_2_with_an_empty_value_text():
    ds = DATASETS["report_facts"]
    assert ds.version == 2 and ds.added_nullable == ("value_text",)
    assert ds.schema.field("value_text").nullable


def test_old_adapters_store_value_text_empty(tmp_path):
    lake = _with_confirmation(tmp_path)
    rows = migrate._rows(lake, "report_facts", 2, latest=False)
    assert rows and all(r["value_text"] is None for r in rows)


def test_rebuild_into_a_copy_is_identical_and_keeps_ingested_at(tmp_path):
    src = _with_confirmation(tmp_path / "a")
    dst = Lake(tmp_path / "b")
    stats = migrate.rebuild(src, dst, "report_facts", 2)
    assert stats["raw files"] == 2 and stats["raw with no stored rows"] == []
    res = migrate.compare(src, dst, "report_facts", 2)
    assert res["rows before"] == res["rows after"] > 0 and res["differences"] == []
    before = {r["raw_sha256"]: r["ingested_at"] for r in migrate._rows(src, "report_facts", 2, False)}
    after = {r["raw_sha256"]: r["ingested_at"] for r in migrate._rows(dst, "report_facts", 2, False)}
    assert before == after
    assert all(not p.is_relative_to(src.root) for p in dst.canonical.rglob("*.parquet"))  # nothing written in src


def test_a_changed_or_missing_row_is_reported(tmp_path):
    src = _with_confirmation(tmp_path / "a")
    dst = Lake(tmp_path / "b")
    migrate.rebuild(src, dst, "report_facts", 2)
    f = next(dst.canonical.rglob("*.parquet"))
    t = pq.read_table(f)
    rows = t.to_pylist()
    rows[0]["quote"] = (rows[0]["quote"] or "") + " changed"
    pq.write_table(t.from_pylist(rows, schema=t.schema), f)
    res = migrate.compare(src, dst, "report_facts", 2)
    assert any(d[1] == "quote" for d in res["differences"])
    f.unlink()
    assert any(d[1] == "missing in the new version" for d in migrate.compare(src, dst, "report_facts", 2)["differences"])


def test_rebuild_cannot_call_the_llm(tmp_path):
    llm = FakeLLM(FeatureStore(), {"report_facts": "{}"})
    with migrate.no_llm():
        with pytest.raises(migrate.LLMBlocked):
            llm.complete(task="report_facts", prompt="x")
    assert llm.complete(task="report_facts", prompt="x") == "{}"  # restored afterwards


def test_cli_refuses_to_write_a_version_folder_twice(tmp_path):
    src = _with_confirmation(tmp_path / "a")
    with pytest.raises(SystemExit):
        migrate.main(["report_facts", "--from-version", "2", "--lake", str(src.root), "--into", str(src.root)])
