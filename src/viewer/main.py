import html
import os
import re
import sqlite3
from typing import Any
from fastapi import FastAPI, HTTPException, Query, Request, Depends
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles
import markdown

from src.compiler.crosscheck import valid_conflicts
from src.compiler.titles import replace_wikilinks
from src.compiler.wiki_files import WikiFile, WikiFileError, read_wiki_file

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

# 위키링크의 앞뒤에 잠시 넣어 두는 표시(사용자 영역 글자). 마크다운 변환이 끝난 뒤 `<a>` 태그로 바꾼다.
_TOKEN_OPEN, _TOKEN_END, _TOKEN_CLOSE = "\ue000", "\ue001", "\ue002"
_TOKEN = re.compile(f"{_TOKEN_OPEN}(\\d+){_TOKEN_END}|{_TOKEN_CLOSE}")
_TAG = re.compile(r"(<[^>]*>)")


def _link_open(target: str) -> str:
    """문서를 여는 `<a>` 여는 태그를 만든다.

    대상은 자바스크립트 문자열, `javascript:` 주소(브라우저가 `%XX`를 풀어 읽는다), HTML 속성의 순서로
    이스케이프한다.
    """
    script_target = target.replace("\\", "\\\\").replace("'", "\\'").replace("\r", " ").replace("\n", " ")
    href = "javascript:loadDocument('" + html.escape(script_target.replace("%", "%25"), quote=True) + "')"
    return f'<a href="{href}">'


def render_body(body: str) -> str:
    """위키 문서 본문을 HTML로 바꾼다.

    링크는 컴파일러와 같은 기준으로 인식한다: 코드 블록·인라인 코드 안의 `[[...]]`와 끼워 넣기
    (`![[...]]`)는 링크로 그리지 않는다. 울타리 코드 블록은 `<pre><code>`로 그린다. 표시 글자는 HTML을
    이스케이프한 뒤 마크다운(굵게 등)으로 그린다. 마크다운 링크의 주소 자리처럼 태그 안에 들어간
    위키링크는 링크로 만들지 않고 대상 글자만 남긴다.

    Args:
        body: 마크다운 본문.

    Returns:
        본문 HTML.
    """
    targets: list[str] = []

    def _hold(target: str, label: str) -> str:
        targets.append(target)
        return f"{_TOKEN_OPEN}{len(targets) - 1}{_TOKEN_END}{html.escape(label, quote=False)}{_TOKEN_CLOSE}"

    text = body.replace(_TOKEN_OPEN, "").replace(_TOKEN_END, "").replace(_TOKEN_CLOSE, "")
    rendered = markdown.markdown(replace_wikilinks(text, _hold), extensions=["fenced_code"])
    parts = _TAG.split(rendered)
    for index, part in enumerate(parts):
        if index % 2:   # 태그 안: 속성값에 태그를 넣으면 HTML이 깨진다.
            parts[index] = _TOKEN.sub("", part)
        else:
            parts[index] = _TOKEN.sub(
                lambda m: "</a>" if m.group(1) is None else _link_open(targets[int(m.group(1))]), part
            )
    return "".join(parts)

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

def render_markdown_fallback(filepath: str, db_content: str) -> tuple[dict[str, Any], str]:
    """위키 파일을 읽어 (프론트매터, 본문 HTML)을 반환한다.

    파일은 컴파일러와 같은 `read_wiki_file`로 해석한다(BOM, CRLF, 요약 속 `---` 처리).
    파일이 없거나 읽을 수 없으면(UTF-8이 아님 등) DB 본문을 렌더링하고 프론트매터는 빈 dict다.

    Args:
        filepath: 위키 파일 경로.
        db_content: 파일을 쓸 수 없을 때 렌더링할 DB 본문.

    Returns:
        (프론트매터 dict, 본문 HTML).
    """
    wiki_file: WikiFile | None = None
    if filepath:
        try:
            wiki_file = read_wiki_file(filepath)
        except (WikiFileError, OSError):
            wiki_file = None
    if wiki_file is None:
        return {}, render_body(db_content or "")
    return wiki_file.frontmatter, render_body(wiki_file.body)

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
        cross_conflicts는 지금 유효한 다른 문서와의 모순 목록
        (other_title, quote_here, quote_there, reason)이며 상대 제목순,
        같은 상대 안에서는 저장 순서다. wiki_dir가 없으면 빈 목록이다.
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

    cross_conflicts: list[dict[str, str]] = []
    if wiki_dir:
        for c in valid_conflicts(db, wiki_dir, doc["id"]):
            here_is_a = c.title_a == doc["title"]
            cross_conflicts.append({
                "other_title": c.title_b if here_is_a else c.title_a,
                "quote_here": c.quote_a if here_is_a else c.quote_b,
                "quote_there": c.quote_b if here_is_a else c.quote_a,
                "reason": c.reason,
            })
        cross_conflicts.sort(key=lambda item: item["other_title"])

    return {
        "id": doc["id"],
        "title": doc["title"],
        "filepath": doc["filepath"],
        "summary": doc["summary"],
        "mtime": doc["mtime"],
        "has_conflict": has_conflict,
        "conflict_reason": conflict_reason,
        "html_content": html_content,
        "backlinks": backlinks,
        "cross_conflicts": cross_conflicts,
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
