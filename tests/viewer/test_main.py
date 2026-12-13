import os
from fastapi.testclient import TestClient
import pytest
from src.compiler.database import WikiDatabase
from src.viewer.main import app, set_dependencies

@pytest.fixture
def setup_api_env(tmp_path):
    """tmp_path 안에 위키 폴더와 DB를 만들고 뷰어에 연결한다(저장소 안에 파일을 만들지 않음)."""
    wiki_dir = str(tmp_path / "wiki")
    db_path = str(tmp_path / "viewer.db")
    os.makedirs(wiki_dir, exist_ok=True)

    db = WikiDatabase(db_path)

    # 테스트 데이터 준비
    doc1_id = db.upsert_document("Python", "Python.md", "파이썬 언어", 0)
    doc2_id = db.upsert_document("FastAPI", "FastAPI.md", "FastAPI 웹 프레임워크", 1)
    db.add_link(doc2_id, doc1_id) # FastAPI -> Python 링크 설정

    # FastAPI 파일 및 DB 의존성 바인딩
    set_dependencies(wiki_dir, db)

    # 실제 마크다운 파일 작성
    with open(os.path.join(wiki_dir, "FastAPI.md"), "w", encoding="utf-8") as f:
        f.write("---\ntitle: FastAPI\nconflict: 1\n---\n# FastAPI\nFastAPI is a modern web framework that integrates with [[Python]].")

    with open(os.path.join(wiki_dir, "Python.md"), "w", encoding="utf-8") as f:
        f.write("---\ntitle: Python\nconflict: 0\n---\n# Python\nPython is a programming language.")

    client = TestClient(app)

    yield client, wiki_dir, db

    db.close()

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
    db.upsert_document("FastAPI", "FastAPI.md", "FastAPI 웹 프레임워크", 1,
                       has_conflict=1, conflict_reason="DB사유")
    os.remove(os.path.join(wiki_dir, "FastAPI.md"))
    assert client.get("/api/documents/FastAPI").json()["conflict_reason"] == "DB사유"

    # 파일 프론트매터가 있으면 파일 값이 우선
    with open(os.path.join(wiki_dir, "FastAPI.md"), "w", encoding="utf-8") as f:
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


# ---- 링크 인식을 컴파일러와 맞춤 ----

def test_render_body_links_only_what_the_compiler_treats_as_links() -> None:
    from src.viewer.main import render_body

    html = render_body("본문 [[A|글자]] 와 [[B]]")
    assert "<a href=\"javascript:loadDocument('A')\">글자</a>" in html and "loadDocument('B')\">B</a>" in html
    fenced = render_body("```bash\nif [[ -f x ]]; then\n\nfi [[Y]]\n```\n\n뒤 [[Z]]")
    assert "loadDocument('-f x')" not in fenced and "loadDocument('Y')" not in fenced
    assert "<pre><code" in fenced and "[[ -f x ]]" in fenced and "loadDocument('Z')" in fenced
    assert "loadDocument" not in render_body("~~~\n[[T]]\n~~~")
    assert "loadDocument" not in render_body("값은 `[[X]]` 이다")
    embed = render_body("그림 ![[a.png]] 끝")
    assert "loadDocument" not in embed and "![[a.png]]" in embed
    listed = render_body("- 항목\n\n    ```\n    [[Q]]\n    ```\n\n끝 [[R]]")
    assert "loadDocument('Q')" not in listed and "loadDocument('R')" in listed


def test_render_body_escapes_link_text_and_targets() -> None:
    from src.viewer.main import render_body

    html = render_body("[[it's|<b>x</b>]] \ue0000\ue001")
    assert "<b>x</b>" not in html and "&lt;b&gt;x&lt;/b&gt;" in html
    assert "loadDocument('it's')" not in html and html.count("<a ") == 1


def test_render_body_keeps_inline_markdown_in_labels() -> None:
    from src.viewer.main import render_body

    html = render_body("[[A|**굵게**]] 와 [[B|*기울임*]]")
    assert "loadDocument('A')\"><strong>굵게</strong></a>" in html
    assert "loadDocument('B')\"><em>기울임</em></a>" in html


def test_render_body_does_not_put_a_link_inside_an_attribute() -> None:
    from src.viewer.main import render_body

    html = render_body("[x]([[A]]) 와 ![alt]([[B|b]])")
    assert 'href="<a' not in html and 'src="<a' not in html and html.count("loadDocument") == 0
    assert "\ue000" not in html and "\ue001" not in html and "\ue002" not in html


def test_render_body_escapes_targets_for_script_url_and_html() -> None:
    from src.viewer.main import render_body

    assert "loadDocument('a\\\\\\&#x27;b')" in render_body("[[a\\'b]]")
    percent = render_body("[[%27);alert(1);//]]")
    assert "loadDocument('%2527);alert(1);//')" in percent
    assert "loadDocument" not in render_body("[[ ]] 와 [[|x]]")
    assert "loadDocument('a b')" in render_body("[[a\nb]]")


# ---- 다른 문서와의 모순(cross_conflicts) ----

def _add_page(db, wiki_dir, title, body, content=None):
    """문서 행과 파일을 만들고 (id, 본문 지문)을 돌려준다."""
    from src.compiler.wiki_files import body_fingerprint, read_wiki_file
    doc_id = db.upsert_document(title, f"{title}.md", content if content is not None else body, 0)
    path = os.path.join(wiki_dir, f"{title}.md")
    with open(path, "w", encoding="utf-8") as f:
        f.write(f"---\ntitle: {title}\n---\n{body}")
    return doc_id, body_fingerprint(read_wiki_file(path).body)


def _save_pair(db, first, second, findings):
    """(id, 지문) 두 쌍을 id 순서에 맞춰 cross_checks에 저장한다."""
    (a_id, a_hash), (b_id, b_hash) = sorted([first, second])
    db.save_cross_check(a_id, b_id, a_hash, b_hash, findings)


def _finding(qa="인용a", qb="인용b", reason="r"):
    return {"quote_a": qa, "quote_b": qb, "reason": reason}


def test_document_lists_cross_conflicts_on_both_sides(setup_api_env):
    client, wiki_dir, db = setup_api_env
    a = _add_page(db, wiki_dir, "A", "A 본문 인용a 입니다")
    b = _add_page(db, wiki_dir, "B", "B 본문 인용b 입니다")
    _save_pair(db, a, b, [_finding()])
    assert client.get("/api/documents/A").json()["cross_conflicts"] == [
        {"other_title": "B", "quote_here": "인용a", "quote_there": "인용b", "reason": "r"}]
    assert client.get("/api/documents/B").json()["cross_conflicts"] == [
        {"other_title": "A", "quote_here": "인용b", "quote_there": "인용a", "reason": "r"}]


def test_cross_conflicts_sorted_by_other_title_not_by_id(setup_api_env):
    client, wiki_dir, db = setup_api_env
    bee = _add_page(db, wiki_dir, "Bee", "Bee 본문")      # 가장 작은 id
    opened = _add_page(db, wiki_dir, "Open", "Open 본문")
    ant = _add_page(db, wiki_dir, "Ant", "Ant 본문")      # 가장 큰 id
    _save_pair(db, bee, opened, [_finding("b1", "o1", "r1"), _finding("b2", "o2", "r2")])
    _save_pair(db, opened, ant, [_finding("o3", "a3", "r3")])
    items = client.get("/api/documents/Open").json()["cross_conflicts"]
    assert [i["other_title"] for i in items] == ["Ant", "Bee", "Bee"]
    assert [i["reason"] for i in items] == ["r3", "r1", "r2"]
    assert items[0]["quote_here"] == "o3" and items[0]["quote_there"] == "a3"
    assert items[1]["quote_here"] == "o1" and items[1]["quote_there"] == "b1"


def test_cross_conflicts_disappear_when_either_body_changes(setup_api_env):
    client, wiki_dir, db = setup_api_env
    a = _add_page(db, wiki_dir, "A", "A 본문")
    b = _add_page(db, wiki_dir, "B", "B 본문")
    _save_pair(db, a, b, [_finding()])
    with open(os.path.join(wiki_dir, "B.md"), "w", encoding="utf-8") as f:
        f.write("---\ntitle: B\n---\nB 본문을 고쳤다")
    assert client.get("/api/documents/A").json()["cross_conflicts"] == []
    assert client.get("/api/documents/B").json()["cross_conflicts"] == []


def test_cross_conflicts_survive_a_frontmatter_only_change(setup_api_env):
    client, wiki_dir, db = setup_api_env
    a = _add_page(db, wiki_dir, "A", "A 본문")
    b = _add_page(db, wiki_dir, "B", "B 본문")
    _save_pair(db, a, b, [_finding()])
    with open(os.path.join(wiki_dir, "B.md"), "w", encoding="utf-8") as f:
        f.write("---\ntitle: B\ntags: [x]\nconflict: 0\n---\nB 본문")
    assert len(client.get("/api/documents/A").json()["cross_conflicts"]) == 1


def test_cross_conflicts_use_the_disk_body_not_the_db_content(setup_api_env):
    client, wiki_dir, db = setup_api_env
    a = _add_page(db, wiki_dir, "A", "A 디스크 본문", content="DB에는 다른 내용 A")
    b = _add_page(db, wiki_dir, "B", "B 디스크 본문", content="DB에는 다른 내용 B")
    _save_pair(db, a, b, [_finding()])
    assert len(client.get("/api/documents/A").json()["cross_conflicts"]) == 1


def test_cross_conflicts_skip_a_row_whose_other_file_is_missing(setup_api_env):
    client, wiki_dir, db = setup_api_env
    a = _add_page(db, wiki_dir, "A", "A 본문")
    b = _add_page(db, wiki_dir, "B", "B 본문")
    _save_pair(db, a, b, [_finding()])
    os.remove(os.path.join(wiki_dir, "B.md"))
    assert client.get("/api/documents/A").json()["cross_conflicts"] == []


def test_document_without_checks_has_an_empty_list(setup_api_env):
    client, _, _ = setup_api_env
    assert client.get("/api/documents/Python").json()["cross_conflicts"] == []


def test_cross_conflicts_empty_when_wiki_dir_is_not_set(setup_api_env):
    client, wiki_dir, db = setup_api_env
    a = _add_page(db, wiki_dir, "A", "A 본문")
    b = _add_page(db, wiki_dir, "B", "B 본문")
    _save_pair(db, a, b, [_finding()])
    saved = app.state.wiki_dir
    import src.viewer.main as viewer_main
    old = viewer_main._wiki_dir
    app.state.wiki_dir = None
    viewer_main._wiki_dir = None
    try:
        assert client.get("/api/documents/A").json()["cross_conflicts"] == []
    finally:
        app.state.wiki_dir = saved
        viewer_main._wiki_dir = old


def test_cross_conflict_text_is_returned_verbatim(setup_api_env):
    client, wiki_dir, db = setup_api_env
    a = _add_page(db, wiki_dir, "A", "A 본문")
    b = _add_page(db, wiki_dir, "B", "B 본문")
    reason = '<script>alert(1)</script> "x"'
    _save_pair(db, a, b, [_finding(reason=reason)])
    assert client.get("/api/documents/A").json()["cross_conflicts"][0]["reason"] == reason
