import os
import sqlite3
import pytest
from src.compiler.database import SchemaVersionError, WikiDatabase

@pytest.fixture
def temp_db(tmp_path):
    db_path = tmp_path / "test_llm_wiki.db"
    with WikiDatabase(str(db_path)) as db:
        yield db

def test_db_initialization(temp_db):
    # 데이터베이스 테이블들이 정상적으로 생성되었는지 검사
    conn = temp_db.conn
    cursor = conn.cursor()
    cursor.execute("SELECT name FROM sqlite_master WHERE type='table';")
    tables = [row[0] for row in cursor.fetchall()]
    assert "sources" in tables
    assert "documents" in tables
    assert "links" in tables

def test_source_hash_operations(temp_db):
    # 소스 파일 해시값 추가 및 조회 테스트
    temp_db.upsert_source("raw_sources/doc1.txt", "hash123")
    hash_val = temp_db.get_source_hash("raw_sources/doc1.txt")
    assert hash_val == "hash123"

    # 해시값 업데이트 테스트
    temp_db.upsert_source("raw_sources/doc1.txt", "hash456")
    hash_val = temp_db.get_source_hash("raw_sources/doc1.txt")
    assert hash_val == "hash456"

def test_document_and_links(temp_db):
    # 문서 생성 및 문서 간 링크 기록 테스트 (summary 인자 추가)
    doc1_id = temp_db.upsert_document("LLM_Agent", "wiki/LLM_Agent.md", "LLM 에이전트 설명", 0, "LLM Agent Summary", 0)
    doc2_id = temp_db.upsert_document("RAG", "wiki/RAG.md", "RAG 설명", 0, "RAG Summary", 1)
    
    assert doc1_id is not None
    assert doc2_id is not None

    # DB에 summary와 has_conflict가 정상 기록되었는지 단독 검증
    cursor = temp_db.conn.cursor()
    cursor.execute("SELECT summary, has_conflict FROM documents WHERE id = ?", (doc1_id,))
    row1 = cursor.fetchone()
    assert row1["summary"] == "LLM Agent Summary"
    assert row1["has_conflict"] == 0

    cursor.execute("SELECT summary, has_conflict FROM documents WHERE id = ?", (doc2_id,))
    row2 = cursor.fetchone()
    assert row2["summary"] == "RAG Summary"
    assert row2["has_conflict"] == 1

    # 링크 추가
    temp_db.add_link(doc1_id, doc2_id)
    
    # 백링크 조회 테스트
    backlinks = temp_db.get_backlinks(doc2_id)
    assert len(backlinks) == 1
    assert backlinks[0]["title"] == "LLM_Agent"

def test_clear_document_links(temp_db):
    doc1_id = temp_db.upsert_document("Doc1", "wiki/Doc1.md", "Content 1", 0)
    doc2_id = temp_db.upsert_document("Doc2", "wiki/Doc2.md", "Content 2", 0)
    
    # 링크 추가
    temp_db.add_link(doc1_id, doc2_id)
    assert len(temp_db.get_backlinks(doc2_id)) == 1

    # 링크 삭제
    temp_db.clear_document_links(doc1_id)
    assert len(temp_db.get_backlinks(doc2_id)) == 0

def test_document_upsert_on_conflict(temp_db):
    # 최초 삽입
    doc_id = temp_db.upsert_document("Conflict_Test", "wiki/test.md", "Initial Summary", 100)
    assert doc_id is not None

    # 업데이트 (동일 title)
    updated_id = temp_db.upsert_document("Conflict_Test", "wiki/test_updated.md", "Updated Summary", 200)
    assert updated_id == doc_id  # id가 동일해야 함

    # 데이터 확인
    cursor = temp_db.conn.cursor()
    cursor.execute("SELECT filepath, content, mtime FROM documents WHERE id = ?", (doc_id,))
    row = cursor.fetchone()
    assert row["filepath"] == "wiki/test_updated.md"
    assert row["content"] == "Updated Summary"
    assert row["mtime"] == 200

def test_foreign_key_on_delete_cascade(temp_db):
    doc1_id = temp_db.upsert_document("Parent_Doc", "wiki/Parent.md", "Parent", 0)
    doc2_id = temp_db.upsert_document("Child_Doc", "wiki/Child.md", "Child", 0)

    # 링크 추가
    temp_db.add_link(doc1_id, doc2_id)
    
    # 링크가 잘 기록되어 있는지 확인
    cursor = temp_db.conn.cursor()
    cursor.execute("SELECT count(*) FROM links WHERE source_id = ? AND target_id = ?", (doc1_id, doc2_id))
    assert cursor.fetchone()[0] == 1

    # 부모 문서 삭제 (원문 삭제)
    cursor.execute("DELETE FROM documents WHERE id = ?", (doc1_id,))
    temp_db.conn.commit()

    # links 테이블에서 해당 링크가 연쇄 삭제(Cascade) 되었는지 확인
    cursor.execute("SELECT count(*) FROM links WHERE source_id = ? AND target_id = ?", (doc1_id, doc2_id))
    assert cursor.fetchone()[0] == 0

def test_parent_directory_creation_on_init(tmp_path):
    db_dir = tmp_path / "nested" / "deep" / "path"
    db_path = db_dir / "test_llm_wiki.db"
    
    assert not db_dir.exists()
    
    with WikiDatabase(str(db_path)) as db:
        assert db_dir.exists()
        assert db_path.exists()

def test_context_manager(tmp_path):
    db_path = tmp_path / "test_context.db"
    with WikiDatabase(str(db_path)) as db:
        assert db.conn is not None
        db.upsert_source("test.txt", "hash")
        assert db.get_source_hash("test.txt") == "hash"
    # 블록을 나가면 close() 가 수행되므로 이후 접근 시 sqlite3.ProgrammingError 예외 발생
    with pytest.raises(sqlite3.ProgrammingError):
        db.conn.execute("SELECT 1")


def test_new_db_sets_schema_version(temp_db):
    assert temp_db.conn.execute("PRAGMA user_version").fetchone()[0] == 4

def test_old_schema_db_is_rejected(tmp_path):
    p = tmp_path / "old.db"
    c = sqlite3.connect(p); c.execute("CREATE TABLE documents (id INTEGER PRIMARY KEY)"); c.commit(); c.close()
    with pytest.raises(SchemaVersionError, match="old.db"):
        WikiDatabase(str(p))

def test_nested_transaction_does_not_commit_midway(tmp_path):
    db = WikiDatabase(str(tmp_path / "t.db"))
    with pytest.raises(RuntimeError):
        with db.transaction():
            db.upsert_source("a.txt", "h1")          # 내부에서 transaction() 재진입
            db.upsert_document("A", "A.md", "c", 0)
            raise RuntimeError("boom")
    assert db.get_source_hash("a.txt") is None and db.get_document("A") is None
    db.close()

class _FailingCommitConnection:
    """commit()만 실패하고 나머지는 실제 연결에 위임하는 연결 래퍼."""

    def __init__(self, conn: sqlite3.Connection) -> None:
        self._conn = conn

    def commit(self) -> None:
        raise sqlite3.OperationalError("disk I/O error")

    def __getattr__(self, name: str):
        return getattr(self._conn, name)


def test_failed_commit_rolls_back(tmp_path):
    db = WikiDatabase(str(tmp_path / "t.db"))
    real = db.conn
    db.conn = _FailingCommitConnection(real)
    try:
        with pytest.raises(sqlite3.OperationalError):
            db.upsert_source("a.txt", "h1")
    finally:
        db.conn = real
    real.commit()  # 롤백되지 않았다면 여기서 실패한 쓰기가 저장된다
    assert db.get_source_hash("a.txt") is None
    db.close()

def test_single_call_commits(tmp_path):
    path = str(tmp_path / "t.db")
    db = WikiDatabase(path); db.upsert_source("a.txt", "h1"); db.close()
    db2 = WikiDatabase(path)
    assert db2.get_source_hash("a.txt") == "h1"
    db2.close()

def test_contributions_roundtrip_and_cascade(temp_db):
    sid = temp_db.upsert_source("a.txt", "h")
    d1 = temp_db.upsert_document("A", "A.md", "c", 0); d2 = temp_db.upsert_document("B", "B.md", "c", 0)
    temp_db.set_contribution(sid, d1, "x"); temp_db.set_contribution(sid, d2, "y"); temp_db.set_contribution(sid, d1, "x2")
    assert temp_db.get_contributions_for_source(sid) == {"A": "x2", "B": "y"}
    assert temp_db.count_contributors(d1) == 1 and temp_db.list_contributor_paths(d1) == ["a.txt"]
    temp_db.delete_source("a.txt")
    assert temp_db.count_contributors(d1) == 0

def test_list_other_contributions(temp_db):
    sa = temp_db.upsert_source("a.txt", "h"); sb = temp_db.upsert_source("b.txt", "h")
    sc = temp_db.upsert_source("c.txt", "h")
    d = temp_db.upsert_document("A", "A.md", "c", 0); e = temp_db.upsert_document("E", "E.md", "c", 0)
    temp_db.set_contribution(sa, d, "aa"); temp_db.set_contribution(sc, d, "cc"); temp_db.set_contribution(sb, d, "bb")
    temp_db.set_contribution(sb, e, "other doc")
    assert temp_db.list_other_contributions(d, "a.txt") == ["bb", "cc"]
    assert temp_db.list_other_contributions(d, "never.txt") == ["aa", "bb", "cc"]
    assert temp_db.list_other_contributions(e, "b.txt") == []

def test_placeholder_helpers(temp_db):
    a = temp_db.upsert_document("A", "A.md", "c", 0)
    p = temp_db.upsert_document("P", "P.md", "", 0, is_placeholder=1)
    q = temp_db.upsert_document("Q", "Q.md", "", 0, is_placeholder=1)
    temp_db.add_link(a, p); temp_db.add_link(q, q)
    assert temp_db.count_incoming_links(p) == 1 and temp_db.count_incoming_links(q) == 0
    assert temp_db.delete_orphan_placeholders() == 1
    assert temp_db.get_document("Q") is None and temp_db.get_document("P")["is_placeholder"] == 1
    assert [r["title"] for r in temp_db.list_catalog()] == ["A", "P"]


def test_new_database_is_schema_v4_with_user_edited_flag(temp_db):
    assert temp_db.conn.execute("PRAGMA user_version").fetchone()[0] == 4
    doc_id = temp_db.upsert_document("A", "A.md", "c", 1)
    assert temp_db.get_document("A")["user_edited"] == 0
    assert temp_db.upsert_document("A", "A.md", "c2", 2, user_edited=1) == doc_id
    assert temp_db.get_document("A")["user_edited"] == 1


def test_v2_database_is_migrated_and_existing_documents_count_as_user_edited(tmp_path):
    # v2 DB에는 손댄 적이 있는지 기록이 없으므로, 기존 문서는 손댄 것으로 보고 병합 경로를 쓴다.
    import sqlite3
    path = str(tmp_path / "v2.db")
    conn = sqlite3.connect(path)
    conn.executescript("""
        CREATE TABLE sources (id INTEGER PRIMARY KEY AUTOINCREMENT, filepath TEXT UNIQUE NOT NULL,
                              hash TEXT NOT NULL, compiled_at TEXT);
        CREATE TABLE documents (id INTEGER PRIMARY KEY AUTOINCREMENT, title TEXT UNIQUE NOT NULL,
                                filepath TEXT NOT NULL, content TEXT, summary TEXT, mtime INTEGER NOT NULL,
                                has_conflict INTEGER NOT NULL DEFAULT 0, conflict_reason TEXT,
                                is_placeholder INTEGER NOT NULL DEFAULT 0);
        CREATE TABLE contributions (source_id INTEGER NOT NULL, document_id INTEGER NOT NULL,
                                    content TEXT NOT NULL, PRIMARY KEY (source_id, document_id));
        CREATE TABLE links (source_id INTEGER, target_id INTEGER, PRIMARY KEY (source_id, target_id));
        INSERT INTO documents (title, filepath, content, mtime) VALUES ('Old', 'Old.md', 'c', 1);
        PRAGMA user_version = 2;
    """)
    conn.commit()
    conn.close()
    with WikiDatabase(path) as db:
        assert db.conn.execute("PRAGMA user_version").fetchone()[0] == 4
        assert db.get_document("Old")["user_edited"] == 1
        db.upsert_document("New", "New.md", "c", 1)
        assert db.get_document("New")["user_edited"] == 0


def test_interrupted_v2_migration_can_be_resumed(tmp_path):
    # 열은 추가됐지만 버전이 2로 남은 DB(이전 마이그레이션이 중간에 끊긴 상태)도 다시 열 수 있다.
    import sqlite3

    path = str(tmp_path / "half.db")
    db = WikiDatabase(path)
    db.upsert_document("A", "A.md", "# A", 1)
    db.conn.execute("PRAGMA user_version = 2")
    db.conn.commit()
    db.close()
    again = WikiDatabase(path)
    assert again.conn.execute("PRAGMA user_version").fetchone()[0] == 4
    assert again.get_document("A")["user_edited"] == 1
    again.close()
    assert sqlite3.connect(path).execute("PRAGMA user_version").fetchone()[0] == 4


def test_migration_does_not_flag_again_when_another_opener_already_migrated(tmp_path):
    path = str(tmp_path / "raced.db")
    db = WikiDatabase(path)
    db.upsert_document("New", "New.md", "# New", 1)       # 이미 v3에서 만든, 손대지 않은 문서
    db.conn.commit()
    db._migrate_v2_to_v3()                                # 버전을 2로 읽은 뒤 늦게 도착한 두 번째 연결
    assert db.get_document("New")["user_edited"] == 0
    db.close()


def test_late_migration_refuses_a_database_that_is_already_newer(tmp_path):
    db = WikiDatabase(str(tmp_path / "newer.db"))
    db.conn.execute("PRAGMA user_version = 5")
    db.conn.commit()
    with pytest.raises(SchemaVersionError):
        db._migrate_v2_to_v3()
    assert not db.conn.in_transaction
    db.close()


def _versions(db):
    return db.conn.execute("PRAGMA user_version").fetchone()[0]


def _tables(conn):
    return {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}


def test_new_database_is_v4_with_cross_checks(tmp_path):
    with WikiDatabase(str(tmp_path / "n.db")) as db:
        assert _versions(db) == 4
        assert "cross_checks" in _tables(db.conn)


def test_v3_database_is_upgraded_and_keeps_data(tmp_path):
    path = str(tmp_path / "v3.db")
    conn = sqlite3.connect(path)
    conn.executescript("""
        CREATE TABLE sources (id INTEGER PRIMARY KEY AUTOINCREMENT, filepath TEXT UNIQUE NOT NULL,
                              hash TEXT NOT NULL, compiled_at TEXT);
        CREATE TABLE documents (id INTEGER PRIMARY KEY AUTOINCREMENT, title TEXT UNIQUE NOT NULL,
                                filepath TEXT NOT NULL, content TEXT, summary TEXT, mtime INTEGER NOT NULL,
                                has_conflict INTEGER NOT NULL DEFAULT 0, conflict_reason TEXT,
                                is_placeholder INTEGER NOT NULL DEFAULT 0,
                                user_edited INTEGER NOT NULL DEFAULT 0);
        CREATE TABLE contributions (source_id INTEGER NOT NULL, document_id INTEGER NOT NULL,
                                    content TEXT NOT NULL, PRIMARY KEY (source_id, document_id));
        CREATE TABLE links (source_id INTEGER, target_id INTEGER, PRIMARY KEY (source_id, target_id));
        INSERT INTO documents (title, filepath, content, mtime) VALUES ('Old', 'Old.md', 'c', 1);
        PRAGMA user_version = 3;
    """)
    conn.commit()
    conn.close()
    with WikiDatabase(path) as db:
        assert _versions(db) == 4
        assert "cross_checks" in _tables(db.conn)
        doc = db.get_document("Old")
        assert doc["content"] == "c" and doc["user_edited"] == 0
    with WikiDatabase(path) as again:
        assert _versions(again) == 4


def test_v2_database_is_upgraded_to_v4(tmp_path):
    path = str(tmp_path / "v2.db")
    conn = sqlite3.connect(path)
    conn.executescript("""
        CREATE TABLE sources (id INTEGER PRIMARY KEY AUTOINCREMENT, filepath TEXT UNIQUE NOT NULL,
                              hash TEXT NOT NULL, compiled_at TEXT);
        CREATE TABLE documents (id INTEGER PRIMARY KEY AUTOINCREMENT, title TEXT UNIQUE NOT NULL,
                                filepath TEXT NOT NULL, content TEXT, summary TEXT, mtime INTEGER NOT NULL,
                                has_conflict INTEGER NOT NULL DEFAULT 0, conflict_reason TEXT,
                                is_placeholder INTEGER NOT NULL DEFAULT 0);
        CREATE TABLE contributions (source_id INTEGER NOT NULL, document_id INTEGER NOT NULL,
                                    content TEXT NOT NULL, PRIMARY KEY (source_id, document_id));
        CREATE TABLE links (source_id INTEGER, target_id INTEGER, PRIMARY KEY (source_id, target_id));
        INSERT INTO documents (title, filepath, content, mtime) VALUES ('Old', 'Old.md', 'c', 1);
        PRAGMA user_version = 2;
    """)
    conn.commit()
    conn.close()
    with WikiDatabase(path) as db:
        assert _versions(db) == 4
        assert "cross_checks" in _tables(db.conn)
        assert db.get_document("Old")["user_edited"] == 1


def _three_docs(db):
    a = db.upsert_document("Alpha", "Alpha.md", "a", 1)
    b = db.upsert_document("Beta", "Beta.md", "b", 1)
    c = db.upsert_document("Gamma", "Gamma.md", "c", 1)
    return a, b, c


def test_cross_check_round_trip_and_ordering(temp_db):
    db = temp_db
    a, b, c = _three_docs(db)
    findings = [{"quote_a": "x", "quote_b": "y", "reason": "r"}]
    db.save_cross_check(a, b, "ha", "hb", findings)
    rows = db.list_cross_checks()
    assert len(rows) == 1
    row = rows[0]
    assert row["findings"] == findings
    assert (row["doc_a_id"], row["doc_b_id"]) == (a, b)
    assert (row["title_a"], row["title_b"]) == ("Alpha", "Beta")
    assert (row["filepath_a"], row["filepath_b"]) == ("Alpha.md", "Beta.md")
    assert (row["hash_a"], row["hash_b"]) == ("ha", "hb")
    assert row["checked_at"]
    db.save_cross_check(a, b, "ha2", "hb2", [])
    rows = db.list_cross_checks()
    assert len(rows) == 1 and rows[0]["hash_a"] == "ha2" and rows[0]["findings"] == []
    assert db.list_cross_checks(doc_id=c) == []
    assert len(db.list_cross_checks(doc_id=a)) == 1
    assert len(db.list_cross_checks(doc_id=b)) == 1
    with pytest.raises(ValueError):
        db.save_cross_check(b, a, "x", "y", [])
    with pytest.raises(ValueError):
        db.save_cross_check(a, a, "x", "y", [])


def test_list_cross_checks_orders_by_titles_of_a_then_b(temp_db):
    db = temp_db
    z = db.upsert_document("Zed", "Zed.md", "z", 1)
    m = db.upsert_document("Mid", "Mid.md", "m", 1)
    y = db.upsert_document("Yak", "Yak.md", "y", 1)
    db.save_cross_check(z, y, "1", "2", [])
    db.save_cross_check(z, m, "1", "2", [])
    db.save_cross_check(m, y, "1", "2", [])
    rows = db.list_cross_checks()
    assert [(r["title_a"], r["title_b"]) for r in rows] == [
        ("Mid", "Yak"), ("Zed", "Mid"), ("Zed", "Yak"),
    ]


def test_cross_checks_cascade_when_a_document_is_deleted(temp_db):
    db = temp_db
    a, b, c = _three_docs(db)
    db.save_cross_check(a, b, "1", "2", [])
    db.save_cross_check(a, c, "1", "2", [])
    db.delete_document(b)
    assert [(r["doc_a_id"], r["doc_b_id"]) for r in db.list_cross_checks()] == [(a, c)]


def test_delete_and_clear_cross_checks(temp_db):
    db = temp_db
    a, b, c = _three_docs(db)
    db.save_cross_check(a, b, "1", "2", [])
    db.save_cross_check(a, c, "1", "2", [])
    db.save_cross_check(b, c, "1", "2", [])
    db.delete_cross_check(a, b)
    assert len(db.list_cross_checks()) == 2
    db.clear_cross_checks()
    assert db.list_cross_checks() == []


def test_related_pairs_from_links_and_shared_sources(temp_db):
    db = temp_db
    a = db.upsert_document("A", "A.md", "a", 1)
    b = db.upsert_document("B", "B.md", "b", 1)
    c = db.upsert_document("C", "C.md", "c", 1)
    d = db.upsert_document("D", "D.md", "d", 1)
    e = db.upsert_document("E", "E.md", "e", 1)
    p = db.upsert_document("P", "P.md", "", 1, is_placeholder=1)
    db.add_link(a, b)
    db.add_link(b, a)
    db.add_link(a, p)
    db.add_link(a, a)
    s = db.upsert_source("raw/s.txt", "h")
    db.set_contribution(s, c, "x")
    db.set_contribution(s, d, "y")
    db.set_contribution(s, a, "z")  # A, B 링크 + 같은 원본 공유 -> A,B는 한 번, (A,C),(A,D)도 생김
    pairs = db.list_related_pairs()
    assert pairs == sorted(set(pairs))
    expected = {(a, b), (c, d), (a, c), (a, d)}
    assert set(pairs) == expected
    assert len(pairs) == len(expected)
    assert all(x < y for x, y in pairs)
    assert not any(e in pair or p in pair for pair in pairs)


def test_related_pairs_pair_linked_and_sharing_source_counted_once(temp_db):
    db = temp_db
    a = db.upsert_document("A", "A.md", "a", 1)
    b = db.upsert_document("B", "B.md", "b", 1)
    db.add_link(a, b)
    s = db.upsert_source("raw/s.txt", "h")
    db.set_contribution(s, a, "x")
    db.set_contribution(s, b, "y")
    assert db.list_related_pairs() == [(a, b)]


def test_list_check_documents_excludes_placeholders(temp_db):
    db = temp_db
    db.upsert_document("Beta", "Beta.md", "b", 1)
    db.upsert_document("Alpha", "Alpha.md", "a", 1)
    db.upsert_document("P", "P.md", "", 1, is_placeholder=1)
    docs = db.list_check_documents()
    assert [d["title"] for d in docs] == ["Alpha", "Beta"]
    assert set(docs[0]) == {"id", "title", "filepath"}
