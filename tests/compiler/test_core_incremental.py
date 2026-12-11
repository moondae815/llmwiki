# tests/compiler/test_core_incremental.py
import os
import pytest
from src.compiler import scanner as scanner_module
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


def test_scan_ignores_dot_files_and_os_metadata(temp_workspace):
    raw_dir, db = temp_workspace
    os.makedirs(os.path.join(raw_dir, "sub"))
    for name in (".DS_Store", ".hidden.txt", "Thumbs.db", "DESKTOP.INI", "sub/thumbs.DB", "sub/.x", "real.txt"):
        _write(os.path.join(raw_dir, *name.split("/")), "x")
    assert IncrementalScanner(raw_dir, db).scan() == ScanResult(changed=["real.txt"], deleted=[])


def test_scan_warns_on_unreadable_file_and_keeps_it_present(temp_workspace, monkeypatch, capsys):
    raw_dir, db = temp_workspace
    path = os.path.join(raw_dir, "locked.txt")
    _write(path, "v1")
    db.upsert_source("locked.txt", calculate_sha256(path))
    _write(os.path.join(raw_dir, "ok.txt"), "ok")
    original = scanner_module.calculate_sha256

    def fail_for_locked(p: str) -> str:
        if os.path.basename(p) == "locked.txt":
            raise OSError("permission denied")
        return original(p)

    monkeypatch.setattr(scanner_module, "calculate_sha256", fail_for_locked)
    assert IncrementalScanner(raw_dir, db).scan() == ScanResult(changed=["ok.txt"], deleted=[])
    err = capsys.readouterr().err
    assert "locked.txt" in err and "경고" in err


def test_to_source_key_is_relative_posix(tmp_path):
    raw = tmp_path / "raw"
    assert to_source_key(str(raw), str(raw / "x" / "y.txt")) == "x/y.txt"
