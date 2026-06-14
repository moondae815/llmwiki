import os
import hashlib
from src.compiler.database import WikiDatabase

class IncrementalScanner:
    def __init__(self, raw_dir: str, db: WikiDatabase):
        self.raw_dir = raw_dir
        self.db = db

    def calculate_sha256(self, filepath: str) -> str:
        try:
            with open(filepath, "rb") as f:
                return hashlib.file_digest(f, "sha256").hexdigest()
        except FileNotFoundError as e:
            raise FileNotFoundError(f"Source file not found: {filepath}") from e
        except OSError as e:
            raise OSError(f"Error reading file {filepath}: {e}") from e

    def scan(self) -> list[str]:
        # 1. Cleanup deleted source files from DB (restricted to raw_dir)
        cursor = self.db.conn.cursor()
        cursor.execute("SELECT filepath FROM sources")
        db_sources = [row["filepath"] for row in cursor.fetchall()]
        
        abs_raw_dir = os.path.abspath(self.raw_dir)
        raw_dir_prefix = abs_raw_dir if abs_raw_dir.endswith(os.sep) else abs_raw_dir + os.sep

        for db_src in db_sources:
            abs_db_src = os.path.abspath(db_src)
            if abs_db_src.startswith(raw_dir_prefix) and not os.path.exists(db_src):
                with self.db.conn:
                    self.db.conn.execute("DELETE FROM sources WHERE filepath=?", (db_src,))

        # 2. Scan for new or modified files
        changed_files = []
        if not os.path.exists(self.raw_dir):
            return changed_files

        for root, _, files in os.walk(self.raw_dir):
            for file in files:
                filepath = os.path.join(root, file)
                try:
                    current_hash = self.calculate_sha256(filepath)
                except (FileNotFoundError, OSError):
                    continue
                db_hash = self.db.get_source_hash(filepath)

                if db_hash is None or db_hash != current_hash:
                    changed_files.append(filepath)

        return sorted(changed_files)
