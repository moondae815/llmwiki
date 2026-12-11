# tests/compiler/test_core_incremental.py
import os
import pytest
from src.compiler.database import WikiDatabase
from src.compiler.scanner import (
    IncrementalScanner,
    ScanResult,
    calculate_sha256,
    to_source_key,
)

@pytest.fixture
def temp_workspace(tmp_path):
    raw_dir = tmp_path / "test_raw_sources"
    db_path = tmp_path / "test_incremental.db"

    raw_dir.mkdir(parents=True, exist_ok=True)
    db = WikiDatabase(str(db_path))

    yield str(raw_dir), db

    db.close()


def _write(path: str, text: str) -> None:
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)


def test_scan_detects_new_modified_deleted_without_touching_db(temp_workspace):
    raw_dir, db = temp_workspace
    scanner = IncrementalScanner(raw_dir, db)
    assert scanner.scan() == ScanResult(changed=[], deleted=[])
    os.makedirs(os.path.join(raw_dir, "sub"))
    f = os.path.join(raw_dir, "sub", "topic_a.txt")
    _write(f, "v1")
    assert scanner.scan().changed == ["sub/topic_a.txt"]
    db.upsert_source("sub/topic_a.txt", calculate_sha256(f))
    assert scanner.scan() == ScanResult(changed=[], deleted=[])
    _write(f, "v2")
    assert scanner.scan().changed == ["sub/topic_a.txt"]
    os.remove(f)
    assert scanner.scan() == ScanResult(changed=[], deleted=["sub/topic_a.txt"])
    assert db.get_source_hash("sub/topic_a.txt") is not None     # 스캔은 DB를 지우지 않는다


def test_missing_raw_dir_reports_all_known_sources_deleted(tmp_path):
    db = WikiDatabase(str(tmp_path / "d.db"))
    try:
        db.upsert_source("a.txt", "h")
        assert IncrementalScanner(str(tmp_path / "nope"), db).scan() == ScanResult([], ["a.txt"])
    finally:
        db.close()


def test_to_source_key_is_relative_posix(tmp_path):
    raw = tmp_path / "raw"
    assert to_source_key(str(raw), str(raw / "x" / "y.txt")) == "x/y.txt"
