import os
import sqlite3

class WikiDatabase:
    def __init__(self, db_path):
        self.db_path = db_path
        # Ensure parent directory exists to prevent OperationalError
        db_dir = os.path.dirname(db_path)
        if db_dir:
            os.makedirs(db_dir, exist_ok=True)
        self.conn = sqlite3.connect(db_path, check_same_thread=False)
        # Allow row access like dicts
        self.conn.row_factory = sqlite3.Row
        self._init_db()

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        self.close()

    def _init_db(self):
        cursor = self.conn.cursor()
        # Enable Foreign Key support
        cursor.execute("PRAGMA foreign_keys = ON;")
        
        # Sources table: file path and source hash for change detection
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS sources (
                filepath TEXT PRIMARY KEY,
                hash TEXT NOT NULL
            );
        """)
        
        # Documents table: metadata about wiki documents
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS documents (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                title TEXT UNIQUE NOT NULL,
                filepath TEXT NOT NULL,
                content TEXT,
                summary TEXT,
                mtime INTEGER NOT NULL,
                has_conflict INTEGER NOT NULL DEFAULT 0
            );
        """)
        
        # Links table: stores bidirectional relationships (backlinks) between documents
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS links (
                source_id INTEGER,
                target_id INTEGER,
                PRIMARY KEY (source_id, target_id),
                FOREIGN KEY (source_id) REFERENCES documents(id) ON DELETE CASCADE,
                FOREIGN KEY (target_id) REFERENCES documents(id) ON DELETE CASCADE
            );
        """)
        self.conn.commit()

    def upsert_source(self, filepath, hash_val):
        with self.conn:
            cursor = self.conn.cursor()
            cursor.execute("""
                INSERT INTO sources (filepath, hash)
                VALUES (?, ?)
                ON CONFLICT(filepath) DO UPDATE SET hash=excluded.hash
            """, (filepath, hash_val))

    def get_source_hash(self, filepath):
        cursor = self.conn.cursor()
        cursor.execute("SELECT hash FROM sources WHERE filepath = ?", (filepath,))
        row = cursor.fetchone()
        return row["hash"] if row else None

    def upsert_document(self, title, filepath, content, mtime, summary=None, has_conflict=0):
        with self.conn:
            cursor = self.conn.cursor()
            cursor.execute("""
                INSERT INTO documents (title, filepath, content, summary, mtime, has_conflict)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(title) DO UPDATE SET
                    filepath=excluded.filepath,
                    content=excluded.content,
                    summary=excluded.summary,
                    mtime=excluded.mtime,
                    has_conflict=excluded.has_conflict
                RETURNING id
            """, (title, filepath, content, summary, mtime, has_conflict))
            row = cursor.fetchone()
            return row["id"] if row else None

    def add_link(self, source_id, target_id):
        with self.conn:
            cursor = self.conn.cursor()
            cursor.execute("""
                INSERT OR IGNORE INTO links (source_id, target_id)
                VALUES (?, ?)
            """, (source_id, target_id))

    def clear_document_links(self, source_id):
        with self.conn:
            cursor = self.conn.cursor()
            cursor.execute("DELETE FROM links WHERE source_id = ?", (source_id,))

    def get_backlinks(self, target_id):
        cursor = self.conn.cursor()
        cursor.execute("""
            SELECT d.id, d.title, d.filepath, d.content, d.mtime
            FROM documents d
            JOIN links l ON d.id = l.source_id
            WHERE l.target_id = ?
        """, (target_id,))
        rows = cursor.fetchall()
        return [dict(row) for row in rows]

    def close(self):
        if self.conn:
            self.conn.close()
