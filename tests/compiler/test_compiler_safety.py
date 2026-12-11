"""KnowledgeCompiler 데이터 안전 테스트: 컴파일 중 수정 감지, 공유 문서 내용 유실 방지,
줄바꿈 정규화, 빈 위키 파일 처리."""
import os
from typing import Any

import pytest

from conftest import FakeLLM, merged, plan
from src.compiler.core import KnowledgeCompiler
from src.compiler.wiki_files import read_wiki_file, write_wiki_file


def _path(ws: Any, title: str) -> str:
    return os.path.join(ws.wiki_dir, f"{title}.md")


def _compile(ws: Any, key: str, text: str, responses: list) -> None:
    ws.write(key, text)
    assert ws.compiler(FakeLLM(responses)).compile_source(key) is True


def _edit_body(path: str, extra: str) -> None:
    f = read_wiki_file(path)
    write_wiki_file(path, f.frontmatter, f.body + extra)


def _db_state(ws: Any) -> dict[str, list[tuple]]:
    """모든 테이블의 행을 비교 가능한 형태로 모은다."""
    state: dict[str, list[tuple]] = {}
    for table in ("sources", "documents", "contributions", "links"):
        rows = ws.db.conn.execute(f"SELECT * FROM {table}").fetchall()
        state[table] = sorted(tuple(r) for r in rows)
    return state


def _wiki_state(ws: Any) -> dict[str, bytes]:
    """위키 폴더의 파일 이름과 바이트를 모은다."""
    state: dict[str, bytes] = {}
    for name in sorted(os.listdir(ws.wiki_dir)):
        with open(os.path.join(ws.wiki_dir, name), "rb") as f:
            state[name] = f.read()
    return state


# ---- A1: 컴파일 중에 위키 파일이 수정되면 반영하지 않는다 ----

def test_file_edited_during_merge_fails_source_and_keeps_user_bytes(ws, capsys):
    _compile(ws, "a.txt", "a 원본", [plan(("RAG", "a의 기여분")), merged("# RAG\n\na의 기여분")])
    rag_path = _path(ws, "RAG")
    ws.write("b.txt", "b 원본")
    db_before = _db_state(ws)
    user_bytes: list[bytes] = []

    def edit_then_respond() -> dict[str, Any]:
        _edit_body(rag_path, "\n\nUSER_DURING_COMPILE")
        with open(rag_path, "rb") as f:
            user_bytes.append(f.read())
        return merged("# RAG\n\na의 기여분\n\nb의 기여분")

    llm = FakeLLM([plan(("RAG", "b의 기여분")), edit_then_respond])
    capsys.readouterr()
    assert ws.compiler(llm).compile_source("b.txt") is False
    with open(rag_path, "rb") as f:
        assert f.read() == user_bytes[0]
    assert _db_state(ws) == db_before and ws.db.get_source_hash("b.txt") is None
    err = capsys.readouterr().err
    assert "RAG" in err and "컴파일 중에 파일이 수정되었습니다" in err

    llm2 = FakeLLM([plan(("RAG", "b의 기여분")),
                    merged("# RAG\n\na의 기여분\n\nUSER_DURING_COMPILE\n\nb의 기여분")])
    assert ws.compiler(llm2).compile_source("b.txt") is True
    assert "USER_DURING_COMPILE" in llm2.calls[1]["user"]
    assert read_wiki_file(rag_path).body == "# RAG\n\na의 기여분\n\nUSER_DURING_COMPILE\n\nb의 기여분"


def test_file_edited_before_delete_is_kept(ws, monkeypatch, capsys):
    _compile(ws, "a.txt", "a 원본", [plan(("RAG", "a의 기여분")), merged("# RAG\n\na의 기여분")])
    rag_path = _path(ws, "RAG")
    os.remove(os.path.join(ws.raw_dir, "a.txt"))
    db_before = _db_state(ws)
    original = KnowledgeCompiler._decide_old_only

    def decide_then_edit(self: KnowledgeCompiler, *args: Any) -> Any:
        task = original(self, *args)
        _edit_body(rag_path, "\n\nUSER_AFTER_DECISION")
        return task

    monkeypatch.setattr(KnowledgeCompiler, "_decide_old_only", decide_then_edit)
    with open(rag_path, "rb") as f:
        assert b"USER_AFTER_DECISION" not in f.read()
    assert ws.compiler(FakeLLM([])).remove_source("a.txt") is False
    with open(rag_path, "rb") as f:
        assert b"USER_AFTER_DECISION" in f.read()
    assert _db_state(ws) == db_before
    assert "컴파일 중에 파일이 수정되었습니다" in capsys.readouterr().err


def test_file_created_during_compile_is_not_overwritten(ws):
    ws.write("a.txt", "a 원본")
    rag_path = _path(ws, "RAG")

    def create_then_respond() -> dict[str, Any]:
        with open(rag_path, "w", encoding="utf-8") as f:
            f.write("# RAG\n\n손으로 쓴 글\n")
        return merged("# RAG\n\na의 기여분")

    llm = FakeLLM([plan(("RAG", "a의 기여분")), create_then_respond])
    assert ws.compiler(llm).compile_source("a.txt") is False
    with open(rag_path, encoding="utf-8") as f:
        assert f.read() == "# RAG\n\n손으로 쓴 글\n"
    assert ws.db.get_document("RAG") is None and ws.db.get_source_hash("a.txt") is None


# ---- A2: 공유 문서의 다른 원본 내용을 버리는 결과는 거부한다 ----

def _shared_big_rag(ws: Any) -> None:
    """a.txt(짧음)와 b.txt(3,600자)가 함께 기여한 RAG를 만든다."""
    big = "b" * 3600
    _compile(ws, "a.txt", "a 원본", [plan(("RAG", "a의 기여분")), merged("# RAG\n\na의 기여분")])
    _compile(ws, "b.txt", "b 원본", [plan(("RAG", big)), merged(f"# RAG\n\na의 기여분\n\n{big}")])


def test_revise_with_heading_only_body_fails(ws):
    _shared_big_rag(ws)
    ws.write("a.txt", "a 원본 수정")
    db_before, wiki_before = _db_state(ws), _wiki_state(ws)
    llm = FakeLLM([plan(("RAG", "a2"))] + [merged("# RAG")] * 3)
    assert ws.compiler(llm).compile_source("a.txt") is False
    assert llm.count("wiki_merge") == 3
    assert _db_state(ws) == db_before and _wiki_state(ws) == wiki_before


def test_revise_dropping_other_sources_content_rebuilds_unedited_document(ws, capsys):
    # 직접 고치지 않은 공유 문서: 재시도 후에도 다른 원본 내용이 빠지면 실패 대신
    # 문서를 지우고 모든 기여 원본(자신 포함)을 다음 실행에서 다시 컴파일한다.
    _shared_big_rag(ws)
    ws.write("a.txt", "a 원본 수정")
    capsys.readouterr()
    llm = FakeLLM([plan(("RAG", "a2"))] + [merged("# RAG\n\na2")] * 3)
    assert ws.compiler(llm).compile_source("a.txt") is True
    assert llm.count("wiki_merge") == 3
    assert not os.path.exists(_path(ws, "RAG")) and ws.db.get_document("RAG") is None
    assert ws.db.get_source_hash("a.txt") == "" and ws.db.get_source_hash("b.txt") == ""
    err = capsys.readouterr().err
    assert "RAG" in err and "a.txt" in err and "b.txt" in err

    big = "b" * 3600
    assert ws.compiler(FakeLLM([plan(("RAG", "a2")), merged("# RAG\n\na2")])).compile_source("a.txt") is True
    llm_b = FakeLLM([plan(("RAG", big)), merged(f"# RAG\n\na2\n\n{big}")])
    assert ws.compiler(llm_b).compile_source("b.txt") is True
    assert read_wiki_file(_path(ws, "RAG")).body == f"# RAG\n\na2\n\n{big}"
    assert ws.db.list_contributor_paths(ws.db.get_document("RAG")["id"]) == ["a.txt", "b.txt"]
    assert ws.db.get_source_hash("a.txt") != "" and ws.db.get_source_hash("b.txt") != ""


def test_shared_retract_dropping_other_sources_content_rebuilds_unedited_document(ws, capsys):
    _shared_big_rag(ws)
    os.remove(os.path.join(ws.raw_dir, "a.txt"))
    capsys.readouterr()
    llm = FakeLLM([merged("# RAG\n\nb")] * 3)
    assert ws.compiler(llm).remove_source("a.txt") is True
    assert llm.count("wiki_merge") == 3
    assert not os.path.exists(_path(ws, "RAG")) and ws.db.get_document("RAG") is None
    assert ws.db.get_source_id("a.txt") is None and ws.db.get_source_hash("b.txt") == ""
    err = capsys.readouterr().err
    assert "RAG" in err and "b.txt" in err


def test_shared_retract_empty_result_deletes_unedited_document_in_one_call(ws):
    # 프롬프트가 지시한 빈 본문은 기여분이 길어도 바로 받아들여 삭제·재컴파일 경로로 간다.
    _shared_big_rag(ws)
    os.remove(os.path.join(ws.raw_dir, "a.txt"))
    llm = FakeLLM([merged("")])
    assert ws.compiler(llm).remove_source("a.txt") is True
    assert llm.count("wiki_merge") == 1
    assert ws.db.get_document("RAG") is None and ws.db.get_source_hash("b.txt") == ""


@pytest.mark.parametrize("removed", [False, True])
def test_dropping_other_sources_content_fails_for_user_edited_document(ws, capsys, removed):
    # 직접 고친 공유 문서는 지우지 않는다: 원본을 실패시키고 해결 방법을 알린다.
    _shared_big_rag(ws)
    _edit_body(_path(ws, "RAG"), "\n\nUSER_NOTE")
    db_before, wiki_before = _db_state(ws), _wiki_state(ws)
    capsys.readouterr()
    if removed:
        os.remove(os.path.join(ws.raw_dir, "a.txt"))
        llm = FakeLLM([merged("# RAG\n\nUSER_NOTE")] * 3)
        assert ws.compiler(llm).remove_source("a.txt") is False
    else:
        ws.write("a.txt", "a 원본 수정")
        llm = FakeLLM([plan(("RAG", "a2"))] + [merged("# RAG\n\na2\n\nUSER_NOTE")] * 3)
        assert ws.compiler(llm).compile_source("a.txt") is False
    assert llm.count("wiki_merge") == 3
    assert _db_state(ws) == db_before and _wiki_state(ws) == wiki_before
    err = capsys.readouterr().err
    assert "직접 고친" in err and "b.txt" in err and "다시 실행" in err


def test_shared_retract_keeping_other_sources_content_passes(ws):
    _shared_big_rag(ws)
    os.remove(os.path.join(ws.raw_dir, "a.txt"))
    kept = "# RAG\n\n" + "b" * 3600
    assert ws.compiler(FakeLLM([merged(kept)])).remove_source("a.txt") is True
    assert read_wiki_file(_path(ws, "RAG")).body == kept
    assert ws.db.list_contributor_paths(ws.db.get_document("RAG")["id"]) == ["b.txt"]


@pytest.mark.parametrize("prior", [False, True])
def test_heading_only_body_is_invalid_for_create_and_append(ws, prior):
    if prior:  # 추가(APPEND): 기존 문서가 있음
        _compile(ws, "a.txt", "a 원본", [plan(("RAG", "a")), merged("# RAG\n\na")])
    wiki_before = _wiki_state(ws)
    ws.write("b.txt", "b 원본")
    llm = FakeLLM([plan(("RAG", "b"))] + [merged("# RAG\n\n## 소제목\n")] * 3)
    assert ws.compiler(llm).compile_source("b.txt") is False
    assert llm.count("wiki_merge") == 3
    assert _wiki_state(ws) == wiki_before and ws.db.get_source_hash("b.txt") is None


# ---- A4: LLM 본문의 CRLF는 \n으로 정규화한다 ----

def test_crlf_body_is_normalized_so_sole_removal_deletes_without_llm(ws):
    _compile(ws, "a.txt", "a 원본", [plan(("RAG", "a")), merged("# RAG\r\n\r\n첫 줄\r\n둘째 줄\r")])
    assert ws.db.get_document("RAG")["content"] == "# RAG\n\n첫 줄\n둘째 줄"
    llm = FakeLLM([])
    assert ws.compiler(llm).remove_source("a.txt") is True
    assert llm.calls == [] and not os.path.exists(_path(ws, "RAG"))
    assert ws.db.get_document("RAG") is None


def test_crlf_source_text_is_normalized(ws):
    with open(os.path.join(ws.raw_dir, "a.txt"), "wb") as f:
        f.write("첫 줄\r\n둘째 줄\r셋째 줄".encode("utf-8"))
    llm = FakeLLM([plan()])
    assert ws.compiler(llm).compile_source("a.txt") is True
    assert "첫 줄\n둘째 줄\n셋째 줄" in llm.calls[0]["user"] and "\r" not in llm.calls[0]["user"]


# ---- A5: 비어 있는 위키 파일은 없는 파일처럼 DB 본문에서 출발한다 ----

@pytest.mark.parametrize("content", ["", "  \n\n", "---\ntags: [손글]\n---\n\n"])
def test_empty_wiki_file_falls_back_to_db_content(ws, content):
    _compile(ws, "a.txt", "a 원본", [plan(("RAG", "a")), merged("# RAG\n\nFROM_A")])
    rag_path = _path(ws, "RAG")
    with open(rag_path, "w", encoding="utf-8") as f:
        f.write(content)
    ws.write("b.txt", "b 원본")
    llm = FakeLLM([plan(("RAG", "b")), merged("# RAG\n\nFROM_A\n\nb")])
    assert ws.compiler(llm).compile_source("b.txt") is True
    assert "## 현재 본문\n# RAG\n\nFROM_A" in llm.calls[1]["user"]
    if "tags" in content:
        assert read_wiki_file(rag_path).frontmatter["tags"] == ["손글"]
