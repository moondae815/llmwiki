import os
import re
import yaml
import sqlite3
import xml.etree.ElementTree as ET
from fastapi import FastAPI, HTTPException, Query, Request, Depends
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles
import markdown
from markdown.inlinepatterns import InlineProcessor
from markdown.extensions import Extension

app = FastAPI(title="LLMWiki Viewer API")

# Global dependencies placeholders
_wiki_dir = os.environ.get("WIKI_DIR", None)
_db = None
_db_path = os.environ.get("DB_PATH", "db/llm_wiki.db")

def set_dependencies(wiki_dir: str, db=None, db_path: str = None):
    global _wiki_dir, _db, _db_path
    _wiki_dir = wiki_dir
    app.state.wiki_dir = wiki_dir
    if db:
        _db = db
        app.state.db = db
    if db_path:
        _db_path = db_path
        app.state.db_path = db_path

def get_db(request: Request):
    db = getattr(request.app.state, "db", None) or _db
    if db:
        yield db
    else:
        from src.compiler.database import WikiDatabase
        db_path = getattr(request.app.state, "db_path", _db_path or "db/llm_wiki.db")
        new_db = WikiDatabase(db_path)
        try:
            yield new_db
        finally:
            new_db.close()

class WikiLinkPattern(InlineProcessor):
    def handleMatch(self, m, data):
        content = m.group(1).strip()
        if '|' in content:
            target, label = content.split('|', 1)
            target = target.strip()
            label = label.strip()
        else:
            target = content
            label = content
            
        escaped_target = target.replace("'", "\\'")
        el = ET.Element('a')
        el.set('href', f"javascript:loadDocument('{escaped_target}')")
        el.text = label
        return el, m.start(0), m.end(0)

class WikiLinkExtension(Extension):
    def extendMarkdown(self, md):
        WIKILINK_RE = r'\[\[([^\]]+)\]\]'
        md.inlinePatterns.register(WikiLinkPattern(WIKILINK_RE, md), 'wikilink', 175)

def parse_conflict(val) -> int:
    if val is None:
        return 0
    if isinstance(val, bool):
        return 1 if val else 0
    if isinstance(val, int):
        return 1 if val != 0 else 0
    
    val_str = str(val).strip().lower()
    if val_str in ("true", "1", "yes", "on"):
        return 1
    if val_str in ("false", "0", "no", "off"):
        return 0
        
    try:
        return 1 if int(val_str) != 0 else 0
    except ValueError:
        return 0

def render_markdown_fallback(filepath: str, db_content: str) -> tuple[dict, str]:
    frontmatter = {}
    html = ""
    if filepath and os.path.exists(filepath):
        try:
            with open(filepath, "r", encoding="utf-8") as f:
                content = f.read()
            markdown_content = content
            if content.startswith("---"):
                parts = content.split("---", 2)
                if len(parts) >= 3:
                    try:
                        frontmatter = yaml.safe_load(parts[1]) or {}
                    except Exception:
                        frontmatter = {}
                    markdown_content = parts[2]
            html = markdown.markdown(markdown_content, extensions=[WikiLinkExtension()])
        except Exception:
            html = markdown.markdown(db_content or "", extensions=[WikiLinkExtension()])
    else:
        html = markdown.markdown(db_content or "", extensions=[WikiLinkExtension()])
        
    return frontmatter, html

@app.get("/api/documents")
async def get_documents(request: Request, db=Depends(get_db)) -> list[dict]:
    """전체 문서 목록을 반환한다.

    Args:
        request: 요청 객체.
        db: 주입된 WikiDatabase.

    Returns:
        is_placeholder를 포함한 문서 메타데이터 목록.
    """
    cursor = db.conn.cursor()
    cursor.execute("SELECT id, title, filepath, summary, mtime, has_conflict, is_placeholder FROM documents")
    rows = cursor.fetchall()
    return [dict(row) for row in rows]

@app.get("/api/documents/{title}")
async def get_document(title: str, request: Request, db=Depends(get_db)) -> dict:
    """단일 문서를 렌더링하여 반환한다.

    Args:
        title: 문서 제목.
        request: 요청 객체.
        db: 주입된 WikiDatabase.

    Returns:
        문서 정보. has_conflict가 0이면 conflict_reason은 None이고,
        아니면 파일 프론트매터 값, 없으면 DB 값이다.
    """
    wiki_dir = getattr(request.app.state, "wiki_dir", _wiki_dir)
    cursor = db.conn.cursor()
    cursor.execute("SELECT id, title, filepath, content, summary, mtime, has_conflict, conflict_reason FROM documents WHERE title = ?", (title,))
    row = cursor.fetchone()
    if not row:
        raise HTTPException(status_code=404, detail=f"Document '{title}' not found")
        
    doc = dict(row)
    
    # Resolve relative paths with respect to wiki_dir
    filepath = doc["filepath"]
    if wiki_dir and not os.path.isabs(filepath):
        resolved_path = os.path.join(wiki_dir, os.path.basename(filepath))
        if not os.path.exists(resolved_path):
            resolved_path = os.path.join(wiki_dir, filepath)
    else:
        resolved_path = filepath
        
    frontmatter, html_content = render_markdown_fallback(resolved_path, doc["content"])
    
    conflict_val = frontmatter.get("conflict", doc["has_conflict"])
    has_conflict = parse_conflict(conflict_val)
    conflict_reason: str | None = None
    if has_conflict:
        file_reason = frontmatter.get("conflict_reason")
        conflict_reason = str(file_reason) if file_reason else (doc["conflict_reason"] or None)
        
    backlinks = db.get_backlinks(doc["id"])
    
    return {
        "id": doc["id"],
        "title": doc["title"],
        "filepath": doc["filepath"],
        "summary": doc["summary"],
        "mtime": doc["mtime"],
        "has_conflict": has_conflict,
        "conflict_reason": conflict_reason,
        "html_content": html_content,
        "backlinks": backlinks
    }

@app.get("/api/graph")
async def get_graph(request: Request, db=Depends(get_db)) -> dict:
    """문서 그래프(노드와 링크)를 반환한다.

    Args:
        request: 요청 객체.
        db: 주입된 WikiDatabase.

    Returns:
        is_placeholder를 포함한 nodes와 links.
    """
    cursor = db.conn.cursor()
    cursor.execute("SELECT id, title, has_conflict, is_placeholder FROM documents")
    nodes = [dict(row) for row in cursor.fetchall()]
    
    cursor.execute("SELECT source_id AS source, target_id AS target FROM links")
    links = [dict(row) for row in cursor.fetchall()]
    
    return {
        "nodes": nodes,
        "links": links
    }

@app.get("/api/search")
async def search_documents(request: Request, q: str = Query(..., min_length=1), db=Depends(get_db)) -> list[dict]:
    """제목 또는 본문으로 문서를 검색한다.

    Args:
        request: 요청 객체.
        q: 검색어.
        db: 주입된 WikiDatabase.

    Returns:
        is_placeholder를 포함한 일치 문서 목록.
    """
    cursor = db.conn.cursor()
    cursor.execute(
        "SELECT id, title, filepath, summary, mtime, has_conflict, is_placeholder FROM documents WHERE title LIKE ? OR content LIKE ?",
        (f"%{q}%", f"%{q}%")
    )
    rows = cursor.fetchall()
    return [dict(row) for row in rows]

@app.get("/", response_class=HTMLResponse)
async def read_root(request: Request):
    templates_dir = os.path.join(os.path.dirname(__file__), "templates")
    index_path = os.path.join(templates_dir, "index.html")
    if os.path.exists(index_path):
        with open(index_path, "r", encoding="utf-8") as f:
            html_content = f.read()
        return HTMLResponse(content=html_content, status_code=200)
    else:
        placeholder = """
        <!DOCTYPE html>
        <html>
        <head>
            <title>LLMWiki Viewer</title>
            <style>
                body { font-family: sans-serif; display: flex; justify-content: center; align-items: center; height: 100vh; background: #121212; color: #fff; }
                .container { text-align: center; }
            </style>
        </head>
        <body>
            <div class="container">
                <h1>LLMWiki Viewer Backend is Running!</h1>
                <p>Template index.html is not found. Please implement Frontend.</p>
            </div>
        </body>
        </html>
        """
        return HTMLResponse(content=placeholder, status_code=200)

# Setup static files directory if exists
static_dir = os.path.join(os.path.dirname(__file__), "static")
if os.path.exists(static_dir):
    app.mount("/static", StaticFiles(directory=static_dir), name="static")
