import os
import hashlib
from src.compiler.database import WikiDatabase

def calculate_sha256(filepath: str) -> str:
    try:
        with open(filepath, "rb") as f:
            return hashlib.file_digest(f, "sha256").hexdigest()
    except FileNotFoundError as e:
        raise FileNotFoundError(f"Source file not found: {filepath}") from e
    except OSError as e:
        raise OSError(f"Error reading file {filepath}: {e}") from e


class IncrementalScanner:
    def __init__(self, raw_dir: str, db: WikiDatabase):
        self.raw_dir = raw_dir
        self.db = db

    def calculate_sha256(self, filepath: str) -> str:
        # Wrapper to maintain backward compatibility in tests
        return calculate_sha256(filepath)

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


class KnowledgeCompiler:
    def __init__(self, raw_dir: str, wiki_dir: str, db: WikiDatabase, llm_client):
        self.raw_dir = raw_dir
        self.wiki_dir = wiki_dir
        self.db = db
        self.llm_client = llm_client

    def calculate_sha256(self, filepath: str) -> str:
        # Wrapper to maintain backward compatibility
        return calculate_sha256(filepath)

    def compile_file(self, filepath: str) -> bool:
        if not os.path.exists(filepath):
            return False

        try:
            with open(filepath, "r", encoding="utf-8") as f:
                content = f.read()
        except Exception as e:
            print(f"Error reading file {filepath}: {e}")
            return False

        # 1. Gather existing knowledge (excluding temporary knowledge)
        cursor = self.db.conn.cursor()
        cursor.execute("SELECT title, summary FROM documents WHERE summary IS NOT NULL AND summary != '임시 지식'")
        existing_knowledge = [{"title": row["title"], "summary": row["summary"]} for row in cursor.fetchall()]

        # Generate compilation output via LLM client with exception handling for API/Parsing issues
        try:
            result = self.llm_client.generate_compilation(content, existing_knowledge)
        except Exception as e:
            print(f"Error generating compilation for {filepath}: {e}")
            return False
        
        action = result.get("action", "NO_ACTION")
        target_document = result.get("target_document")
        content_to_insert = result.get("content_to_insert", "")
        summary = result.get("summary", "")
        wiki_links = result.get("wiki_links", [])
        conflict_detected = result.get("conflict_detected", False)
        conflict_reason = result.get("conflict_reason", "")
        
        if action in ("CREATE_NEW", "UPDATE") and target_document:
            # Prepare target path
            target_wiki_path = os.path.join(self.wiki_dir, f"{target_document}.md")
            
            # 2. Integrate with existing file content if updating
            integrated_content = ""
            if os.path.exists(target_wiki_path) and action == "UPDATE":
                try:
                    with open(target_wiki_path, "r", encoding="utf-8") as f:
                        orig_wiki_content = f.read()
                    body_content = orig_wiki_content
                    if orig_wiki_content.startswith("---"):
                        parts = orig_wiki_content.split("---", 2)
                        if len(parts) >= 3:
                            body_content = parts[2].strip()
                    integrated_content = body_content + "\n\n" + content_to_insert.strip()
                except Exception as e:
                    print(f"Error merging markdown for {target_document}: {e}")
                    integrated_content = content_to_insert.strip()
            else:
                integrated_content = content_to_insert.strip()

            # 3. Format frontmatter (include conflict status)
            fm_lines = [
                "---",
                f"title: {target_document}",
                f"summary: {summary}"
            ]
            if conflict_detected:
                fm_lines.append("conflict: true")
            fm_lines.append("---")
            frontmatter = "\n".join(fm_lines) + "\n\n"
            
            # 4. Body prefix for conflict banner
            body_prefix = ""
            if conflict_detected:
                body_prefix = f"> [!WARNING]\n> 지식 충돌이 감지되었습니다. 사유: {conflict_reason}\n\n"
            
            full_markdown = frontmatter + body_prefix + integrated_content
            
            # Write compiled wiki file
            try:
                os.makedirs(os.path.dirname(target_wiki_path), exist_ok=True)
                with open(target_wiki_path, "w", encoding="utf-8") as f:
                    f.write(full_markdown)
            except Exception as e:
                print(f"Error writing compiled wiki file for {target_document}: {e}")
                return False
                
            # Upsert into DB
            try:
                mtime = int(os.path.getmtime(filepath))
                has_conflict = 1 if conflict_detected else 0
                doc_id = self.db.upsert_document(
                    title=target_document,
                    filepath=target_wiki_path,
                    content=integrated_content,
                    mtime=mtime,
                    summary=summary,
                    has_conflict=has_conflict
                )
                
                # Update source file state in DB
                source_hash = self.calculate_sha256(filepath)
                self.db.upsert_source(filepath, source_hash)
                
                # Process links
                if doc_id is not None:
                    self.process_extracted_links(doc_id, wiki_links)
                    
                # Update the index file
                self.update_index_file()
            except Exception as e:
                print(f"Error updating DB or links for {target_document}: {e}")
                return False
        
        return True

    def process_extracted_links(self, doc_id: int, wiki_links: list[str]):
        # SQLite transaction을 보장하여 삭제 및 추가 작업의 원자성을 확보합니다.
        with self.db.conn:
            self.db.clear_document_links(doc_id)
            cursor = self.db.conn.cursor()
            for link_title in wiki_links:
                cursor.execute("SELECT id FROM documents WHERE title=?", (link_title,))
                row = cursor.fetchone()
                if row:
                    target_id = row["id"]
                else:
                    # 아직 파일로 존재하지 않는 임시 지식의 경우 DB에만 요약 "임시 지식"으로 플레이스홀더를 등록하고 물리 파일은 생성하지 않습니다.
                    # 나중에 실제 지식 문서가 작성되어 컴파일될 때 정상 내용으로 덮어써지게 됩니다.
                    tmp_filepath = os.path.join(self.wiki_dir, f"{link_title}.md")
                    target_id = self.db.upsert_document(
                        title=link_title,
                        filepath=tmp_filepath,
                        content="",
                        summary="임시 지식",
                        mtime=0,
                        has_conflict=0
                    )
                self.db.add_link(doc_id, target_id)

    def update_index_file(self):
        index_path = os.path.join(self.wiki_dir, "INDEX.md")
        cursor = self.db.conn.cursor()
        # Filter out 'INDEX' title and '임시 지식' summaries
        cursor.execute("""
            SELECT title, summary FROM documents 
            WHERE title != 'INDEX' AND (summary IS NULL OR summary != '임시 지식')
            ORDER BY title ASC
        """)
        rows = cursor.fetchall()
        
        lines = [
            "# Wiki Index\n",
            "Welcome to the Knowledge Wiki.\n",
            "## Documents\n"
        ]
        for row in rows:
            title = row["title"]
            summary = row["summary"] or ""
            lines.append(f"- [[{title}]] : {summary}")
            
        # Write file
        os.makedirs(os.path.dirname(index_path), exist_ok=True)
        with open(index_path, "w", encoding="utf-8") as f:
            f.write("\n".join(lines) + "\n")
