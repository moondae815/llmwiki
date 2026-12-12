"""컴파일러가 실제로 쓴 위키 파일을 뷰어가 올바르게 읽는지 확인하는 통합 테스트."""
from fastapi.testclient import TestClient

from conftest import FakeLLM, merged, plan
from src.viewer.main import app, set_dependencies


def test_viewer_renders_compiled_document(ws):
    """요약에 `---`와 콜론이 있어도 프론트매터가 본문에 섞이지 않고, 충돌 사유·백링크가 나와야 한다."""
    ws.write("a.txt", "원본")
    llm = FakeLLM([
        plan(("A", "a"), ("B", "b")),
        merged("# A\n\nA 본문은 [[B]] 를 참고", summary="요약 --- 구분: 콜론 포함",
               conflict=True, reason="연도가 다름"),
        merged("# B\n\nB 본문은 [[A]] 를 참고"),
    ])
    assert ws.compiler(llm).compile_source("a.txt") is True
    set_dependencies(ws.wiki_dir, ws.db)

    data = TestClient(app).get("/api/documents/A").json()
    html = data["html_content"]
    assert "A 본문은" in html and "loadDocument('B')" in html
    assert "summary" not in html and "sources" not in html and "콜론 포함" not in html
    assert data["has_conflict"] == 1 and data["conflict_reason"] == "연도가 다름"
    assert [b["title"] for b in data["backlinks"]] == ["B"]


def test_labelled_wikilink_keeps_wording_and_links_to_target(ws):
    """`[[제목|표현]]` 링크는 DB 링크와 백링크로 기록되고, 화면에는 표현만 보이며 대상 문서를 연다."""
    ws.write("a.txt", "원본")
    llm = FakeLLM([
        plan(("청크_크기", "c"), ("겹침", "o")),
        merged("# 청크_크기\n\n청크 설명"),
        merged("# 겹침\n\n이웃한 [[청크_크기|청크]]끼리 겹친다"),
    ])
    assert ws.compiler(llm).compile_source("a.txt") is True
    set_dependencies(ws.wiki_dir, ws.db)

    client = TestClient(app)
    html = client.get("/api/documents/겹침").json()["html_content"]
    assert "loadDocument('청크_크기')\">청크</a>끼리" in html and "청크_크기|" not in html
    assert [b["title"] for b in client.get("/api/documents/청크_크기").json()["backlinks"]] == ["겹침"]
