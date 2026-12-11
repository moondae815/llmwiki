import os
import shutil
from fastapi.testclient import TestClient
import pytest
from src.compiler.database import WikiDatabase
from src.viewer.main import app, set_dependencies

@pytest.fixture
def setup_api_env():
    wiki_dir = "tests/test_viewer_wiki"
    db_path = "tests/test_viewer.db"
    os.makedirs(wiki_dir, exist_ok=True)
    
    db = WikiDatabase(db_path)
    
    # 테스트 데이터 준비
    doc1_id = db.upsert_document("Python", f"{wiki_dir}/Python.md", "파이썬 언어", 0)
    doc2_id = db.upsert_document("FastAPI", f"{wiki_dir}/FastAPI.md", "FastAPI 웹 프레임워크", 1)
    db.add_link(doc2_id, doc1_id) # FastAPI -> Python 링크 설정
    
    # FastAPI 파일 및 DB 의존성 바인딩
    set_dependencies(wiki_dir, db)
    
    # 실제 마크다운 파일 작성
    with open(f"{wiki_dir}/FastAPI.md", "w", encoding="utf-8") as f:
        f.write("---\ntitle: FastAPI\nconflict: 1\n---\n# FastAPI\nFastAPI is a modern web framework that integrates with [[Python]].")

    with open(f"{wiki_dir}/Python.md", "w", encoding="utf-8") as f:
        f.write("---\ntitle: Python\nconflict: 0\n---\n# Python\nPython is a programming language.")

    client = TestClient(app)
    
    yield client, wiki_dir, db
    
    db.close()
    for path in [db_path, wiki_dir]:
        if os.path.exists(path):
            if os.path.isdir(path):
                shutil.rmtree(path)
            else:
                os.remove(path)

def test_get_documents_list(setup_api_env):
    client, _, _ = setup_api_env
    response = client.get("/api/documents")
    assert response.status_code == 200
    data = response.json()
    assert len(data) == 2
    titles = [d["title"] for d in data]
    assert "Python" in titles
    assert "FastAPI" in titles

def test_get_individual_document(setup_api_env):
    client, _, _ = setup_api_env
    response = client.get("/api/documents/FastAPI")
    assert response.status_code == 200
    data = response.json()
    assert data["title"] == "FastAPI"
    assert data["has_conflict"] == 1
    assert "loadDocument('Python')" in data["html_content"] # 위키 링크가 loadDocument 스크립트 호출로 바뀌었는지 검증

def test_get_graph_data(setup_api_env):
    client, _, _ = setup_api_env
    response = client.get("/api/graph")
    assert response.status_code == 200
    data = response.json()
    assert "nodes" in data
    assert "links" in data
    assert len(data["nodes"]) == 2
    assert len(data["links"]) == 1

def test_search_documents(setup_api_env):
    client, _, _ = setup_api_env
    # Search for "Fast" (matching title FastAPI)
    response = client.get("/api/search?q=Fast")
    assert response.status_code == 200
    data = response.json()
    assert len(data) == 1
    assert data[0]["title"] == "FastAPI"
    
    # Search for "언어" (matching content "파이썬 언어" in Python document)
    response = client.get("/api/search?q=언어")
    assert response.status_code == 200
    data = response.json()
    assert len(data) == 1
    assert data[0]["title"] == "Python"

def test_get_root(setup_api_env):
    client, _, _ = setup_api_env
    response = client.get("/")
    assert response.status_code == 200
    assert "LLM Knowledge Wiki" in response.text or "LLM Wiki App Placeholder" in response.text


def test_document_returns_conflict_reason_from_frontmatter_then_db(setup_api_env):
    """충돌 사유는 파일 프론트매터가 우선이고, 없으면 DB 값, 충돌이 없으면 None이어야 한다."""
    client, wiki_dir, db = setup_api_env
    # DB에만 사유가 있는 경우: 파일을 제거해 DB 값으로 폴백
    db.upsert_document("FastAPI", f"{wiki_dir}/FastAPI.md", "FastAPI 웹 프레임워크", 1,
                       has_conflict=1, conflict_reason="DB사유")
    os.remove(f"{wiki_dir}/FastAPI.md")
    assert client.get("/api/documents/FastAPI").json()["conflict_reason"] == "DB사유"

    # 파일 프론트매터가 있으면 파일 값이 우선
    with open(f"{wiki_dir}/FastAPI.md", "w", encoding="utf-8") as f:
        f.write("---\ntitle: FastAPI\nconflict: true\nconflict_reason: 파일사유\n---\n# FastAPI\n본문")
    assert client.get("/api/documents/FastAPI").json()["conflict_reason"] == "파일사유"

    # 충돌이 없는 문서는 None
    assert client.get("/api/documents/Python").json()["conflict_reason"] is None


def test_lists_include_is_placeholder(setup_api_env):
    """문서 목록, 그래프 노드, 검색 결과에 is_placeholder가 포함되어야 한다."""
    client, _, db = setup_api_env
    db.upsert_document("Ghost", "Ghost.md", "", 0, is_placeholder=1)
    assert {d["title"]: d["is_placeholder"] for d in client.get("/api/documents").json()}["Ghost"] == 1
    assert {n["title"]: n["is_placeholder"] for n in client.get("/api/graph").json()["nodes"]}["Ghost"] == 1
    assert {d["title"]: d["is_placeholder"] for d in client.get("/api/search", params={"q": "Ghost"}).json()}["Ghost"] == 1
