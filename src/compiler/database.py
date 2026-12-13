import json
import os
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Any, Iterator, Optional

SCHEMA_VERSION = 4


class SchemaVersionError(RuntimeError):
    """DB 파일의 스키마 버전이 현재 코드가 기대하는 버전과 다를 때 발생한다."""


class WikiDatabase:
    """위키 메타데이터(원본, 문서, 기여분, 링크, 문서 간 모순 점검 결과)를 저장하는 SQLite 래퍼."""

    def __init__(self, db_path: str) -> None:
        """DB를 열고 현재 스키마를 보장한다(v2·v3 DB는 v4로 올린다).

        Args:
            db_path: SQLite 파일 경로. 상위 디렉터리는 필요하면 생성한다.

        Raises:
            SchemaVersionError: 기존 DB의 user_version이 SCHEMA_VERSION과 다를 때.
        """
        self.db_path = db_path
        db_dir = os.path.dirname(db_path)
        if db_dir:
            os.makedirs(db_dir, exist_ok=True)
        self.conn = sqlite3.connect(db_path, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA foreign_keys = ON;")
        self._depth = 0
        try:
            self._init_db()
        except Exception:
            self.conn.close()
            raise

    def __enter__(self) -> "WikiDatabase":
        """컨텍스트 매니저 진입. 자기 자신을 반환한다."""
        return self

    def __exit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> None:
        """컨텍스트 매니저 종료 시 연결을 닫는다."""
        self.close()

    @contextmanager
    def transaction(self) -> Iterator[None]:
        """재진입 가능한 트랜잭션 블록.

        가장 바깥 블록이 정상 종료하면 커밋하고, 어느 깊이에서든 예외가 나면
        가장 바깥에서 롤백한 뒤 예외를 다시 올린다. 커밋 자체가 실패해도 롤백한 뒤
        예외를 올린다(열린 채 남은 트랜잭션이 이후 커밋에 섞이지 않게).
        """
        self._depth += 1
        try:
            yield
        except BaseException:
            if self._depth == 1:
                self.conn.rollback()
            raise
        else:
            if self._depth == 1:
                try:
                    self.conn.commit()
                except BaseException:
                    self.conn.rollback()
                    raise
        finally:
            self._depth -= 1

    def _init_db(self) -> None:
        """테이블 존재 여부로 새 DB/기존 DB를 판정하고 스키마를 준비한다."""
        has_documents = self.conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='documents'"
        ).fetchone()
        version = self.conn.execute("PRAGMA user_version").fetchone()[0]
        if has_documents and version == 2:
            self._migrate_v2_to_v3()
            self._migrate_v3_to_v4()
            return
        if has_documents and version == 3:
            self._migrate_v3_to_v4()
            return
        if has_documents and version != SCHEMA_VERSION:
            raise SchemaVersionError(
                f"DB 스키마 버전({version})이 현재 버전({SCHEMA_VERSION})과 다릅니다. "
                f"DB 파일을 삭제하고 다시 컴파일하세요: {self.db_path}"
            )
        if has_documents:
            return
        statements = [
            """CREATE TABLE IF NOT EXISTS sources (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                filepath TEXT UNIQUE NOT NULL,
                hash TEXT NOT NULL,
                compiled_at TEXT
            )""",
            """CREATE TABLE IF NOT EXISTS documents (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                title TEXT UNIQUE NOT NULL,
                filepath TEXT NOT NULL,
                content TEXT,
                summary TEXT,
                mtime INTEGER NOT NULL,
                has_conflict INTEGER NOT NULL DEFAULT 0,
                conflict_reason TEXT,
                is_placeholder INTEGER NOT NULL DEFAULT 0,
                user_edited INTEGER NOT NULL DEFAULT 0
            )""",
            """CREATE TABLE IF NOT EXISTS contributions (
                source_id INTEGER NOT NULL,
                document_id INTEGER NOT NULL,
                content TEXT NOT NULL,
                PRIMARY KEY (source_id, document_id),
                FOREIGN KEY (source_id) REFERENCES sources(id) ON DELETE CASCADE,
                FOREIGN KEY (document_id) REFERENCES documents(id) ON DELETE CASCADE
            )""",
            """CREATE TABLE IF NOT EXISTS links (
                source_id INTEGER,
                target_id INTEGER,
                PRIMARY KEY (source_id, target_id),
                FOREIGN KEY (source_id) REFERENCES documents(id) ON DELETE CASCADE,
                FOREIGN KEY (target_id) REFERENCES documents(id) ON DELETE CASCADE
            )""",
            """CREATE TABLE IF NOT EXISTS cross_checks (
                doc_a_id INTEGER NOT NULL,
                doc_b_id INTEGER NOT NULL,
                hash_a TEXT NOT NULL,
                hash_b TEXT NOT NULL,
                findings TEXT NOT NULL,
                checked_at TEXT NOT NULL,
                PRIMARY KEY (doc_a_id, doc_b_id),
                CHECK (doc_a_id < doc_b_id),
                FOREIGN KEY (doc_a_id) REFERENCES documents(id) ON DELETE CASCADE,
                FOREIGN KEY (doc_b_id) REFERENCES documents(id) ON DELETE CASCADE
            )""",
        ]
        for stmt in statements:
            self.conn.execute(stmt)
        self.conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
        self.conn.commit()

    def _migrate_v2_to_v3(self) -> None:
        """v2 DB에 `documents.user_edited` 열을 추가한다.

        v2에는 사용자가 문서에 손댄 적이 있는지 기록이 없으므로, 기존 문서는 모두 손댄 것으로
        표시한다(새 내용만으로 다시 쓰지 않고 병합하게 되어 사용자 글을 잃지 않는다).

        열 추가·표시·버전 기록을 트랜잭션 하나로 묶는다. 열이 이미 있는데 버전만 2인 DB(중간에
        끊긴 경우)도 다시 실행하면 마저 올라간다.
        """
        self.conn.commit()
        self.conn.execute("BEGIN IMMEDIATE")
        try:
            # 잠금을 기다리는 사이 다른 연결이 이미 올렸다면 다시 표시하지 않는다.
            version = self.conn.execute("PRAGMA user_version").fetchone()[0]
            if version != 2:
                self.conn.commit()
                if version not in (3, SCHEMA_VERSION):
                    raise SchemaVersionError(
                        f"DB 스키마 버전({version})이 현재 버전({SCHEMA_VERSION})과 다릅니다."
                    )
                return
            columns = [row[1] for row in self.conn.execute("PRAGMA table_info(documents)")]
            if "user_edited" not in columns:
                self.conn.execute(
                    "ALTER TABLE documents ADD COLUMN user_edited INTEGER NOT NULL DEFAULT 0"
                )
            self.conn.execute("UPDATE documents SET user_edited = 1")
            self.conn.execute("PRAGMA user_version = 3")
            self.conn.commit()
        except BaseException:
            self.conn.rollback()
            raise

    def _migrate_v3_to_v4(self) -> None:
        """v3 DB에 `cross_checks` 표를 만들고 버전을 4로 기록한다.

        표 생성과 버전 기록을 트랜잭션 하나로 묶는다. 표가 이미 있는데 버전만 3인 DB도 다시
        실행하면 마저 올라간다. 잠금을 기다리는 사이 다른 연결이 이미 올렸다면 아무것도 하지 않는다.

        Raises:
            SchemaVersionError: 잠금 뒤 읽은 버전이 3도 4도 아닐 때.
        """
        self.conn.commit()
        self.conn.execute("BEGIN IMMEDIATE")
        try:
            version = self.conn.execute("PRAGMA user_version").fetchone()[0]
            if version != 3:
                self.conn.commit()
                if version != SCHEMA_VERSION:
                    raise SchemaVersionError(
                        f"DB 스키마 버전({version})이 현재 버전({SCHEMA_VERSION})과 다릅니다."
                    )
                return
            self.conn.execute(
                """CREATE TABLE IF NOT EXISTS cross_checks (
                doc_a_id INTEGER NOT NULL,
                doc_b_id INTEGER NOT NULL,
                hash_a TEXT NOT NULL,
                hash_b TEXT NOT NULL,
                findings TEXT NOT NULL,
                checked_at TEXT NOT NULL,
                PRIMARY KEY (doc_a_id, doc_b_id),
                CHECK (doc_a_id < doc_b_id),
                FOREIGN KEY (doc_a_id) REFERENCES documents(id) ON DELETE CASCADE,
                FOREIGN KEY (doc_b_id) REFERENCES documents(id) ON DELETE CASCADE
            )"""
            )
            self.conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
            self.conn.commit()
        except BaseException:
            self.conn.rollback()
            raise

    # ---- 원본 ----

    def upsert_source(self, filepath: str, hash_val: str) -> int:
        """원본 행을 추가하거나 해시와 compiled_at을 갱신한다.

        Args:
            filepath: raw_dir 기준 상대 경로.
            hash_val: 파일 내용의 SHA-256 해시.

        Returns:
            원본 행의 id.
        """
        now = datetime.now(timezone.utc).isoformat()
        with self.transaction():
            rows = self.conn.execute(
                """
                INSERT INTO sources (filepath, hash, compiled_at)
                VALUES (?, ?, ?)
                ON CONFLICT(filepath) DO UPDATE SET
                    hash=excluded.hash, compiled_at=excluded.compiled_at
                RETURNING id
                """,
                (filepath, hash_val, now),
            ).fetchall()
            return int(rows[0]["id"])

    def get_source_hash(self, filepath: str) -> Optional[str]:
        """원본의 저장된 해시를 반환한다. 없으면 None."""
        row = self.conn.execute(
            "SELECT hash FROM sources WHERE filepath = ?", (filepath,)
        ).fetchone()
        return row["hash"] if row else None

    def get_source_id(self, filepath: str) -> Optional[int]:
        """원본의 id를 반환한다. 없으면 None."""
        row = self.conn.execute(
            "SELECT id FROM sources WHERE filepath = ?", (filepath,)
        ).fetchone()
        return int(row["id"]) if row else None

    def list_source_paths(self) -> list[str]:
        """등록된 모든 원본 경로를 정렬하여 반환한다."""
        rows = self.conn.execute(
            "SELECT filepath FROM sources ORDER BY filepath"
        ).fetchall()
        return [r["filepath"] for r in rows]

    def delete_source(self, filepath: str) -> None:
        """원본 행을 삭제한다(해당 기여분은 연쇄 삭제)."""
        with self.transaction():
            self.conn.execute("DELETE FROM sources WHERE filepath = ?", (filepath,))

    # ---- 문서 ----

    def upsert_document(
        self,
        title: str,
        filepath: str,
        content: str,
        mtime: int,
        summary: Optional[str] = None,
        has_conflict: int = 0,
        conflict_reason: Optional[str] = None,
        is_placeholder: int = 0,
        user_edited: int = 0,
    ) -> int:
        """문서를 제목 기준으로 추가하거나 갱신한다.

        Args:
            title: 문서 제목(고유).
            filepath: wiki_dir 기준 파일명.
            content: 프론트매터를 뺀 본문.
            mtime: 수정 시각(정수).
            summary: 요약.
            has_conflict: 모순 플래그(0/1).
            conflict_reason: 모순 사유.
            is_placeholder: 자리표시 문서 여부(0/1).
            user_edited: 사용자가 이 문서에 손댄 적이 있는지(0/1). 한 번이라도 직접 고친 본문에서
                병합된 문서는 1로 두어, 이후에도 새 내용만으로 다시 쓰지 않고 병합하게 한다.

        Returns:
            문서 id.
        """
        with self.transaction():
            rows = self.conn.execute(
                """
                INSERT INTO documents
                    (title, filepath, content, summary, mtime,
                     has_conflict, conflict_reason, is_placeholder, user_edited)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(title) DO UPDATE SET
                    filepath=excluded.filepath,
                    content=excluded.content,
                    summary=excluded.summary,
                    mtime=excluded.mtime,
                    has_conflict=excluded.has_conflict,
                    conflict_reason=excluded.conflict_reason,
                    is_placeholder=excluded.is_placeholder,
                    user_edited=excluded.user_edited
                RETURNING id
                """,
                (title, filepath, content, summary, mtime,
                 has_conflict, conflict_reason, is_placeholder, user_edited),
            ).fetchall()
            return int(rows[0]["id"])

    def update_document_content(self, doc_id: int, content: str, mtime: int) -> None:
        """문서의 본문과 수정 시각만 바꾼다(요약·충돌·사용자 수정 표시는 그대로).

        Args:
            doc_id: 문서 id.
            content: 새 본문.
            mtime: 수정 시각(초).

        Returns:
            None.
        """
        with self.transaction():
            self.conn.execute(
                "UPDATE documents SET content = ?, mtime = ? WHERE id = ?", (content, mtime, doc_id)
            )

    def get_document(self, title: str) -> Optional[dict[str, Any]]:
        """제목으로 문서의 전 컬럼을 조회한다. 없으면 None."""
        row = self.conn.execute(
            "SELECT * FROM documents WHERE title = ?", (title,)
        ).fetchone()
        return dict(row) if row else None

    def list_catalog(self) -> list[dict[str, Any]]:
        """제목순으로 title, summary, is_placeholder 목록을 반환한다."""
        rows = self.conn.execute(
            "SELECT title, summary, is_placeholder FROM documents ORDER BY title"
        ).fetchall()
        return [dict(r) for r in rows]

    def delete_document(self, doc_id: int) -> None:
        """문서를 삭제한다(링크와 기여분은 연쇄 삭제)."""
        with self.transaction():
            self.conn.execute("DELETE FROM documents WHERE id = ?", (doc_id,))

    def count_incoming_links(self, doc_id: int) -> int:
        """문서로 들어오는 링크 수를 반환한다(자기 자신에서 오는 링크 제외)."""
        row = self.conn.execute(
            "SELECT COUNT(*) FROM links WHERE target_id = ? AND source_id != ?",
            (doc_id, doc_id),
        ).fetchone()
        return int(row[0])

    def delete_orphan_placeholders(self) -> int:
        """들어오는 링크가 없는 자리표시 문서를 삭제하고 삭제 수를 반환한다."""
        with self.transaction():
            cur = self.conn.execute(
                """
                DELETE FROM documents
                WHERE is_placeholder = 1
                  AND NOT EXISTS (
                      SELECT 1 FROM links
                      WHERE links.target_id = documents.id
                        AND links.source_id != documents.id
                  )
                """
            )
            return cur.rowcount

    # ---- 기여분 ----

    def set_contribution(self, source_id: int, document_id: int, content: str) -> None:
        """원본이 문서에 기여한 내용을 저장(upsert)한다."""
        with self.transaction():
            self.conn.execute(
                """
                INSERT INTO contributions (source_id, document_id, content)
                VALUES (?, ?, ?)
                ON CONFLICT(source_id, document_id) DO UPDATE SET content=excluded.content
                """,
                (source_id, document_id, content),
            )

    def delete_contribution(self, source_id: int, document_id: int) -> None:
        """원본-문서 기여분 한 건을 삭제한다."""
        with self.transaction():
            self.conn.execute(
                "DELETE FROM contributions WHERE source_id = ? AND document_id = ?",
                (source_id, document_id),
            )

    def get_contributions_for_source(self, source_id: int) -> dict[str, str]:
        """원본의 기여분을 {문서 제목: 내용} 형태로 반환한다."""
        rows = self.conn.execute(
            """
            SELECT d.title AS title, c.content AS content
            FROM contributions c JOIN documents d ON d.id = c.document_id
            WHERE c.source_id = ?
            """,
            (source_id,),
        ).fetchall()
        return {r["title"]: r["content"] for r in rows}

    def list_other_contributions(self, document_id: int, exclude_source: str) -> list[str]:
        """한 원본을 뺀 나머지 원본들이 문서에 기여한 내용을 원본 경로순으로 반환한다.

        Args:
            document_id: 문서 id.
            exclude_source: 제외할 원본 경로(raw_dir 기준 키).

        Returns:
            다른 원본들의 기여분 텍스트 목록(없으면 빈 목록).
        """
        rows = self.conn.execute(
            """
            SELECT c.content AS content
            FROM contributions c JOIN sources s ON s.id = c.source_id
            WHERE c.document_id = ? AND s.filepath != ?
            ORDER BY s.filepath
            """,
            (document_id, exclude_source),
        ).fetchall()
        return [r["content"] for r in rows]

    def count_contributors(self, document_id: int) -> int:
        """문서에 기여한 원본 수를 반환한다."""
        row = self.conn.execute(
            "SELECT COUNT(*) FROM contributions WHERE document_id = ?", (document_id,)
        ).fetchone()
        return int(row[0])

    def list_contributor_paths(self, document_id: int) -> list[str]:
        """문서에 기여한 원본 경로를 정렬하여 반환한다."""
        rows = self.conn.execute(
            """
            SELECT s.filepath AS filepath
            FROM contributions c JOIN sources s ON s.id = c.source_id
            WHERE c.document_id = ?
            ORDER BY s.filepath
            """,
            (document_id,),
        ).fetchall()
        return [r["filepath"] for r in rows]

    # ---- 링크 ----

    def add_link(self, source_id: int, target_id: int) -> None:
        """문서 간 링크를 추가한다(중복은 무시)."""
        with self.transaction():
            self.conn.execute(
                "INSERT OR IGNORE INTO links (source_id, target_id) VALUES (?, ?)",
                (source_id, target_id),
            )

    def clear_document_links(self, source_id: int) -> None:
        """문서에서 나가는 모든 링크를 삭제한다."""
        with self.transaction():
            self.conn.execute("DELETE FROM links WHERE source_id = ?", (source_id,))

    def get_backlinks(self, target_id: int) -> list[dict[str, Any]]:
        """대상 문서를 링크하는 문서들(id, title, filepath, content, mtime)을 반환한다."""
        rows = self.conn.execute(
            """
            SELECT d.id, d.title, d.filepath, d.content, d.mtime
            FROM documents d
            JOIN links l ON d.id = l.source_id
            WHERE l.target_id = ?
            """,
            (target_id,),
        ).fetchall()
        return [dict(row) for row in rows]

    # ---- 문서 간 모순 점검 ----

    def list_check_documents(self) -> list[dict[str, Any]]:
        """점검 대상(자리표시가 아닌) 문서의 id, title, filepath를 제목순으로 반환한다."""
        rows = self.conn.execute(
            "SELECT id, title, filepath FROM documents WHERE is_placeholder = 0 ORDER BY title"
        ).fetchall()
        return [dict(r) for r in rows]

    def list_related_pairs(self) -> list[tuple[int, int]]:
        """서로 이어진 문서 쌍(작은 id, 큰 id)을 정렬하여 반환한다.

        한쪽이 다른 쪽을 링크하거나, 같은 원본이 두 문서 모두에 기여한 쌍이다. 자리표시 문서가
        낀 쌍, 자기 자신과의 쌍, 중복은 없다.

        Returns:
            (작은 id, 큰 id) 튜플 목록.
        """
        rows = self.conn.execute(
            """
            SELECT MIN(l.source_id, l.target_id) AS a, MAX(l.source_id, l.target_id) AS b
            FROM links l
            JOIN documents ds ON ds.id = l.source_id AND ds.is_placeholder = 0
            JOIN documents dt ON dt.id = l.target_id AND dt.is_placeholder = 0
            WHERE l.source_id != l.target_id
            UNION
            SELECT c1.document_id AS a, c2.document_id AS b
            FROM contributions c1
            JOIN contributions c2
              ON c1.source_id = c2.source_id AND c1.document_id < c2.document_id
            JOIN documents d1 ON d1.id = c1.document_id AND d1.is_placeholder = 0
            JOIN documents d2 ON d2.id = c2.document_id AND d2.is_placeholder = 0
            ORDER BY a, b
            """
        ).fetchall()
        return [(int(r["a"]), int(r["b"])) for r in rows]

    def save_cross_check(
        self,
        doc_a_id: int,
        doc_b_id: int,
        hash_a: str,
        hash_b: str,
        findings: list[dict[str, str]],
    ) -> None:
        """문서 쌍의 가장 최근 비교 결과를 저장(upsert)한다.

        Args:
            doc_a_id: 두 문서 중 작은 id.
            doc_b_id: 두 문서 중 큰 id.
            hash_a: 비교 당시 a 문서 본문의 지문.
            hash_b: 비교 당시 b 문서 본문의 지문.
            findings: 모순 항목(`quote_a`, `quote_b`, `reason`) 목록. 없으면 빈 목록.

        Raises:
            ValueError: doc_a_id가 doc_b_id보다 작지 않을 때.
        """
        if doc_a_id >= doc_b_id:
            raise ValueError("doc_a_id는 doc_b_id보다 작아야 합니다.")
        now = datetime.now(timezone.utc).isoformat()
        with self.transaction():
            self.conn.execute(
                """
                INSERT INTO cross_checks
                    (doc_a_id, doc_b_id, hash_a, hash_b, findings, checked_at)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(doc_a_id, doc_b_id) DO UPDATE SET
                    hash_a=excluded.hash_a,
                    hash_b=excluded.hash_b,
                    findings=excluded.findings,
                    checked_at=excluded.checked_at
                """,
                (doc_a_id, doc_b_id, hash_a, hash_b,
                 json.dumps(findings, ensure_ascii=False), now),
            )

    def list_cross_checks(self, doc_id: Optional[int] = None) -> list[dict[str, Any]]:
        """저장된 점검 결과를 (title_a, title_b) 순으로 반환한다.

        Args:
            doc_id: 주면 이 문서가 낀 행만 반환한다.

        Returns:
            doc_a_id, doc_b_id, title_a, title_b, filepath_a, filepath_b, hash_a, hash_b,
            findings(목록으로 해석), checked_at 키를 가진 딕셔너리 목록.
        """
        sql = """
            SELECT c.doc_a_id, c.doc_b_id,
                   da.title AS title_a, db.title AS title_b,
                   da.filepath AS filepath_a, db.filepath AS filepath_b,
                   c.hash_a, c.hash_b, c.findings, c.checked_at
            FROM cross_checks c
            JOIN documents da ON da.id = c.doc_a_id
            JOIN documents db ON db.id = c.doc_b_id
        """
        params: tuple[Any, ...] = ()
        if doc_id is not None:
            sql += " WHERE c.doc_a_id = ? OR c.doc_b_id = ?"
            params = (doc_id, doc_id)
        sql += " ORDER BY da.title, db.title"
        result: list[dict[str, Any]] = []
        for row in self.conn.execute(sql, params).fetchall():
            item = dict(row)
            item["findings"] = json.loads(item["findings"])
            result.append(item)
        return result

    def delete_cross_check(self, doc_a_id: int, doc_b_id: int) -> None:
        """문서 쌍 한 건의 점검 결과를 삭제한다."""
        with self.transaction():
            self.conn.execute(
                "DELETE FROM cross_checks WHERE doc_a_id = ? AND doc_b_id = ?",
                (doc_a_id, doc_b_id),
            )

    def clear_cross_checks(self) -> None:
        """모든 점검 결과를 삭제한다."""
        with self.transaction():
            self.conn.execute("DELETE FROM cross_checks")

    def close(self) -> None:
        """DB 연결을 닫는다."""
        if self.conn:
            self.conn.close()
