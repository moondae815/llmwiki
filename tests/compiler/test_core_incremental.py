# tests/compiler/test_core_incremental.py
import os
import pytest
from src.compiler.database import WikiDatabase
from src.compiler.core import IncrementalScanner

@pytest.fixture
def temp_workspace(tmp_path):
    raw_dir = tmp_path / "test_raw_sources"
    db_path = tmp_path / "test_incremental.db"
    
    raw_dir.mkdir(parents=True, exist_ok=True)
    db = WikiDatabase(str(db_path))
    
    yield str(raw_dir), db
    
    db.close()

def test_incremental_scanning(temp_workspace):
    raw_dir, db = temp_workspace
    scanner = IncrementalScanner(raw_dir, db)

    # 1. 파일이 없을 때 감지
    changed = scanner.scan()
    assert len(changed) == 0

    # 2. 파일 생성 시 감지
    file1_path = os.path.join(raw_dir, "topic_a.txt")
    with open(file1_path, "w", encoding="utf-8") as f:
        f.write("Some initial knowledge about topic A.")

    changed = scanner.scan()
    assert len(changed) == 1
    assert file1_path in changed

    # 3. 컴파일 반영 처리 (해시 DB 업데이트)
    for path in changed:
        file_hash = scanner.calculate_sha256(path)
        db.upsert_source(path, file_hash)

    # 반영 후 재스캔 시 감지되지 않아야 함
    changed_after = scanner.scan()
    assert len(changed_after) == 0

    # 4. 파일 내용 변경 시 감지
    with open(file1_path, "w", encoding="utf-8") as f:
        f.write("Updated knowledge about topic A.")

    changed_updated = scanner.scan()
    assert len(changed_updated) == 1
    assert file1_path in changed_updated

    # 5. 파일 내용 업데이트 후 다시 반영
    for path in changed_updated:
        file_hash = scanner.calculate_sha256(path)
        db.upsert_source(path, file_hash)

    # 6. 파일 삭제 시 DB에서 자동 정리 감지
    assert db.get_source_hash(file1_path) is not None
    os.remove(file1_path)
    
    changed_after_delete = scanner.scan()
    assert len(changed_after_delete) == 0
    assert db.get_source_hash(file1_path) is None
