"""KnowledgeCompiler: 이전 기여분이 있는 원본의 개정·철회·삭제와 remove_source 테스트."""
import os

import pytest

from conftest import FakeLLM, merged, plan
from src.compiler.scanner import IncrementalScanner, calculate_sha256
from src.compiler.wiki_files import read_wiki_file, write_wiki_file


def _path(ws, title: str) -> str:
    return os.path.join(ws.wiki_dir, f"{title}.md")


def _compile(ws, key: str, text: str, responses: list) -> None:
    ws.write(key, text)
    assert ws.compiler(FakeLLM(responses)).compile_source(key) is True


def _shared_rag(ws) -> None:
    """a.txt, b.txt 모두 RAG에 기여한 상태를 만든다."""
    _compile(ws, "a.txt", "a 원본", [plan(("RAG", "a의 기여분")), merged("# RAG\n\na의 기여분")])
    _compile(ws, "b.txt", "b 원본",
             [plan(("RAG", "b의 기여분")), merged("# RAG\n\na의 기여분\n\nb의 기여분")])


def _sole_rag(ws) -> None:
    """a.txt만 RAG에 기여한 상태를 만든다."""
    _compile(ws, "a.txt", "a 원본", [plan(("RAG", "a의 기여분")), merged("# RAG\n\na의 기여분")])


def _edit_body(path: str, extra: str) -> None:
    f = read_wiki_file(path)
    write_wiki_file(path, f.frontmatter, f.body + extra)


def test_shared_document_is_retracted_not_deleted(ws):           # 시나리오 2
    _shared_rag(ws)
    rag_id = ws.db.get_document("RAG")["id"]
    rag_path = _path(ws, "RAG")
    os.remove(os.path.join(ws.raw_dir, "a.txt"))
    llm = FakeLLM([merged("# RAG\n\nb만 남음")])
    c = ws.compiler(llm)
    assert c.remove_source("a.txt") is True
    assert llm.count("wiki_plan") == 0 and "a의 기여분" in llm.calls[0]["user"]
    assert "## 걷어낼 내용\na의 기여분" in llm.calls[0]["user"]
    assert "## 새로 반영할 내용" not in llm.calls[0]["user"]
    assert ws.db.count_contributors(rag_id) == 1 and ws.db.get_source_hash("a.txt") is None
    assert read_wiki_file(rag_path).frontmatter["sources"] == ["b.txt"]
    assert read_wiki_file(rag_path).body == "# RAG\n\nb만 남음"
    assert ws.db.get_document("RAG")["content"] == "# RAG\n\nb만 남음"


def _remove_a_with_empty_shared_retraction(ws, capsys) -> str:
    """공유 RAG(직접 고치지 않음)에서 a.txt를 지우고 철회 결과가 비게 한다. stderr를 반환한다."""
    _shared_rag(ws)
    os.remove(os.path.join(ws.raw_dir, "a.txt"))
    capsys.readouterr()
    assert ws.compiler(FakeLLM([merged("# RAG")])).remove_source("a.txt") is True
    return capsys.readouterr().err


def test_shared_document_with_nothing_left_is_deleted_and_others_requeued(ws, capsys):
    # 명세 5.4절 개정: 직접 고치지 않은 공유 문서의 철회 결과가 비면 삭제하되,
    # 남은 기여 원본의 해시를 비워 다음 실행에서 다시 컴파일되게 하고 경고한다.
    err = _remove_a_with_empty_shared_retraction(ws, capsys)
    assert not os.path.exists(_path(ws, "RAG")) and ws.db.get_document("RAG") is None
    assert ws.db.get_source_hash("b.txt") == ""
    assert "RAG" in err and "b.txt" in err
    assert IncrementalScanner(ws.raw_dir, ws.db).scan().changed == ["b.txt"]


def test_requeued_source_recreates_document(ws, capsys):
    _remove_a_with_empty_shared_retraction(ws, capsys)
    llm = FakeLLM([plan(("RAG", "b의 기여분")), merged("# RAG\n\nb의 기여분")])
    assert ws.compiler(llm).compile_source("b.txt") is True
    assert read_wiki_file(_path(ws, "RAG")).body == "# RAG\n\nb의 기여분"
    assert ws.db.list_contributor_paths(ws.db.get_document("RAG")["id"]) == ["b.txt"]
    assert ws.db.get_source_hash("b.txt") == calculate_sha256(os.path.join(ws.raw_dir, "b.txt"))


def test_user_edited_shared_document_empty_retraction_fails(ws, capsys):
    # 직접 고친 공유 문서의 철회 결과가 비면 잘못된 응답 → 재시도 후 원본 실패, 아무것도 바뀌지 않음
    _shared_rag(ws)
    rag_path = _path(ws, "RAG")
    _edit_body(rag_path, "\n\nUSER_NOTE")
    with open(rag_path, "rb") as f:
        before = f.read()
    old_hash = ws.db.get_source_hash("a.txt")
    rag_id = ws.db.get_document("RAG")["id"]
    llm = FakeLLM([merged("")] * 3)
    assert ws.compiler(llm).remove_source("a.txt") is False
    assert llm.count("wiki_merge") == 3
    with open(rag_path, "rb") as f:
        assert f.read() == before
    assert ws.db.get_source_hash("a.txt") == old_hash
    assert ws.db.list_contributor_paths(rag_id) == ["a.txt", "b.txt"]
    err = capsys.readouterr().err
    assert "a.txt" in err and "RAG" in err and "직접 고친" in err


def test_sole_source_removal_deletes_document(ws):               # 시나리오 3
    _sole_rag(ws)
    rag_path = _path(ws, "RAG")
    llm = FakeLLM([])
    c = ws.compiler(llm)
    assert c.remove_source("a.txt") is True
    assert llm.calls == [] and not os.path.exists(rag_path) and ws.db.get_document("RAG") is None
    assert ws.db.get_source_id("a.txt") is None


def test_sole_source_removal_with_missing_file_deletes_document(ws):
    _sole_rag(ws)
    os.remove(_path(ws, "RAG"))
    llm = FakeLLM([])
    assert ws.compiler(llm).remove_source("a.txt") is True
    assert llm.calls == [] and ws.db.get_document("RAG") is None


def test_user_edited_document_survives_with_user_content(ws):    # 시나리오 4
    _sole_rag(ws)
    rag_path = _path(ws, "RAG")
    rag_id = ws.db.get_document("RAG")["id"]
    _edit_body(rag_path, "\n\nUSER_NOTE")
    llm = FakeLLM([merged("# RAG\n\nUSER_NOTE")])
    c = ws.compiler(llm)
    assert c.remove_source("a.txt") is True
    assert "USER_NOTE" in llm.calls[0]["user"] and "## 걷어낼 내용" in llm.calls[0]["user"]
    assert read_wiki_file(rag_path).body == "# RAG\n\nUSER_NOTE"
    assert ws.db.count_contributors(rag_id) == 0 and read_wiki_file(rag_path).frontmatter["sources"] == []
    assert ws.db.get_document("RAG")["content"] == "# RAG\n\nUSER_NOTE"


@pytest.mark.parametrize("response", [merged(""), merged("# RAG\n\n")])
def test_user_edited_but_nothing_left_is_kept_untracked(ws, response, capsys):  # 시나리오 4, 빈 본문
    # 명세 5.4절 개정: 직접 고친 문서는 모델의 판단으로 지우지 않는다. 파일은 그대로, DB 기록만 제거.
    _sole_rag(ws)
    rag_path = _path(ws, "RAG")
    _edit_body(rag_path, "\n\n오타 수정")
    with open(rag_path, "rb") as f:
        before = f.read()
    llm = FakeLLM([response])
    c = ws.compiler(llm)
    capsys.readouterr()
    assert c.remove_source("a.txt") is True
    with open(rag_path, "rb") as f:
        after = f.read()
    assert after.split(b"\n---\n", 1)[1] == before.split(b"\n---\n", 1)[1]   # 본문은 그대로
    assert read_wiki_file(rag_path).frontmatter == {"title": "RAG"}             # 옛 요약·원본 목록은 걷어냄
    assert llm.count("wiki_merge") == 1 and ws.db.get_document("RAG") is None
    assert ws.db.get_source_id("a.txt") is None
    err = capsys.readouterr().err
    assert "RAG" in err and rag_path in err and "추적하지 않습니다" in err


def test_user_edited_linked_document_with_nothing_left_becomes_placeholder_file_kept(ws, capsys):
    _sole_rag(ws)
    _compile(ws, "b.txt", "b 원본", [plan(("Other", "o")), merged("# Other\n\n[[RAG]] 참고")])
    _edit_body(_path(ws, "Other"), "\n\n내 메모")   # 손댄 문서의 링크는 풀지 않으므로 대상이 자리표시로 남는다
    rag_path = _path(ws, "RAG")
    _edit_body(rag_path, "\n\n오타 수정")
    with open(rag_path, "rb") as f:
        before = f.read()
    assert ws.compiler(FakeLLM([merged("")])).remove_source("a.txt") is True
    with open(rag_path, "rb") as f:
        after = f.read()
    assert after.split(b"\n---\n", 1)[1] == before.split(b"\n---\n", 1)[1]
    assert read_wiki_file(rag_path).frontmatter == {"title": "RAG"}
    d = ws.db.get_document("RAG")
    assert d["is_placeholder"] == 1 and ws.db.count_contributors(d["id"]) == 0
    assert ws.db.get_source_id("a.txt") is None
    assert "추적하지 않습니다" in capsys.readouterr().err


def test_linked_document_becomes_placeholder(ws):                # 시나리오 5
    _sole_rag(ws)
    _compile(ws, "b.txt", "b 원본", [plan(("Other", "o")), merged("# Other\n\n[[RAG]] 참고")])
    _edit_body(_path(ws, "Other"), "\n\n내 메모")   # 손댄 문서의 링크는 풀지 않으므로 대상이 자리표시로 남는다
    rag_path = _path(ws, "RAG")
    c = ws.compiler(FakeLLM([]))
    assert c.remove_source("a.txt") is True
    d = ws.db.get_document("RAG")
    assert d["is_placeholder"] == 1 and d["content"] == "" and not os.path.exists(rag_path)
    assert d["summary"] is None and d["has_conflict"] == 0 and d["conflict_reason"] is None
    assert ws.db.count_contributors(d["id"]) == 0
    assert [b["title"] for b in ws.db.get_backlinks(d["id"])] == ["Other"]


def test_mutually_linked_documents_of_removed_source_are_both_deleted(ws):
    _compile(ws, "a.txt", "a 원본", [plan(("A", "a"), ("B", "b")),
                                     merged("# A\n\n[[B]]"), merged("# B\n\n[[A]]")])
    llm = FakeLLM([])
    assert ws.compiler(llm).remove_source("a.txt") is True
    assert llm.calls == [] and os.listdir(ws.wiki_dir) == []
    assert ws.db.get_document("A") is None and ws.db.get_document("B") is None


def test_modified_source_revises_retracts_and_creates(ws):       # 시나리오 6
    # 초기: a.txt → {A, B}, c.txt → {B}. a.txt 수정 후 계획이 {A, C}를 반환
    _compile(ws, "a.txt", "a 원본", [plan(("A", "a1"), ("B", "b1")), merged("# A\n\na1"), merged("# B\n\nb1")])
    _compile(ws, "c.txt", "c 원본", [plan(("B", "c의 B")), merged("# B\n\nb1\n\nc의 B")])
    sid_a = ws.db.get_source_id("a.txt")
    b_id = ws.db.get_document("B")["id"]
    ws.write("a.txt", "a 원본 수정")
    llm = FakeLLM([plan(("A", "a2"), ("C", "c1")), merged("# A\n\na2"), merged("# C\n\nc1"), merged("# B\n\nc만")])
    c = ws.compiler(llm)
    assert c.compile_source("a.txt") is True
    # 병합 호출 3회, 순서: A(새 내용만으로 다시 씀) → C(add만) → B(retract만)
    # A는 a.txt만 기여했고 사용자가 손댄 적이 없으므로 옛 본문·걷어낼 내용을 모델에 보여 주지 않는다.
    assert llm.count("wiki_plan") == 1 and llm.count("wiki_merge") == 3
    assert "- A\n- B" in llm.calls[0]["user"]  # 이전 기여 제목이 계획 입력에 들어간다
    a_call, c_call, b_call = (call["user"] for call in llm.calls[1:])
    assert "## 문서 제목\nA" in a_call and "## 새로 반영할 내용\na2" in a_call
    assert "## 걷어낼 내용" not in a_call and "## 현재 본문" not in a_call and "a1" not in a_call
    assert "## 문서 제목\nC" in c_call and "## 걷어낼 내용" not in c_call and "## 새로 반영할 내용\nc1" in c_call
    assert "## 문서 제목\nB" in b_call and "## 걷어낼 내용\nb1" in b_call and "## 새로 반영할 내용" not in b_call
    assert ws.db.get_contributions_for_source(sid_a) == {"A": "a2", "C": "c1"}
    assert ws.db.list_contributor_paths(b_id) == ["c.txt"]
    assert read_wiki_file(_path(ws, "B")).frontmatter["sources"] == ["c.txt"]
    assert read_wiki_file(_path(ws, "B")).body == "# B\n\nc만"
    assert ws.db.get_source_hash("a.txt") == calculate_sha256(os.path.join(ws.raw_dir, "a.txt"))


def test_revise_with_empty_body_fails(ws):
    _compile(ws, "a.txt", "a 원본", [plan(("A", "a1")), merged("# A\n\na1")])
    old_hash = ws.db.get_source_hash("a.txt")
    ws.write("a.txt", "a 원본 수정")
    llm = FakeLLM([plan(("A", "a2"))] + [merged("")] * 3)
    assert ws.compiler(llm).compile_source("a.txt") is False
    assert llm.count("wiki_merge") == 3
    assert ws.db.get_source_hash("a.txt") == old_hash
    assert read_wiki_file(_path(ws, "A")).body == "# A\n\na1"


def test_modified_source_with_empty_plan_retracts_everything(ws):
    # a.txt → {A}(유일). a.txt를 수정, 계획이 빈 목록 → A 삭제, 해시는 새 값으로 기록
    _compile(ws, "a.txt", "a 원본", [plan(("A", "a1")), merged("# A\n\na1")])
    sid = ws.db.get_source_id("a.txt")
    ws.write("a.txt", "이제 잡담뿐")
    llm = FakeLLM([plan()])
    assert ws.compiler(llm).compile_source("a.txt") is True
    assert llm.count("wiki_merge") == 0
    assert not os.path.exists(_path(ws, "A")) and ws.db.get_document("A") is None
    assert ws.db.get_contributions_for_source(sid) == {}
    assert ws.db.get_source_hash("a.txt") == calculate_sha256(os.path.join(ws.raw_dir, "a.txt"))


def test_cap_keeps_previous_documents_first(ws, capsys):         # 시나리오 4-2
    # 초기: a.txt → {Z}. 수정 후 계획이 (A, B, Z), 한도 2
    _compile(ws, "a.txt", "a 원본", [plan(("Z", "z")), merged("# Z\n\nz")])
    sid = ws.db.get_source_id("a.txt")
    capsys.readouterr()
    ws.write("a.txt", "a 원본 수정")
    llm = FakeLLM([plan(("A", "a"), ("B", "b"), ("Z", "z2")), merged("# A\n\na"), merged("# Z\n\nz2")])
    assert ws.compiler(llm, max_documents_per_source=2).compile_source("a.txt") is True
    assert sorted(ws.db.get_contributions_for_source(sid)) == ["A", "Z"] and "B" in capsys.readouterr().err
    z_call = llm.calls[2]["user"]   # Z도 혼자 기여한 문서라 새 내용만으로 다시 쓴다
    assert "## 문서 제목\nZ" in z_call and "## 새로 반영할 내용\nz2" in z_call and "## 걷어낼 내용" not in z_call
    assert ws.db.get_contributions_for_source(sid)["Z"] == "z2"


def test_failed_retraction_keeps_source_row(ws, capsys):
    # 공유 문서 철회 병합이 3회 모두 예외 → remove_source False, sources 행·기여분·파일 불변
    _shared_rag(ws)
    sid = ws.db.get_source_id("a.txt")
    old_hash = ws.db.get_source_hash("a.txt")
    rag_path = _path(ws, "RAG")
    with open(rag_path, "rb") as f:
        before = f.read()
    llm = FakeLLM([RuntimeError("down")] * 3)
    assert ws.compiler(llm).remove_source("a.txt") is False
    assert "a.txt" in capsys.readouterr().err
    assert ws.db.get_source_hash("a.txt") == old_hash
    assert ws.db.get_contributions_for_source(sid) == {"RAG": "a의 기여분"}
    assert ws.db.list_contributor_paths(ws.db.get_document("RAG")["id"]) == ["a.txt", "b.txt"]
    with open(rag_path, "rb") as f:
        assert f.read() == before


def test_orphan_placeholder_removed_when_last_link_goes(ws):
    # 사용자가 A에 직접 쓴 [[Ghost]] 링크가 다음 병합에서 자리표시가 된다.
    # a.txt 삭제 → 사용자가 손댄 A는 파일을 남기고 추적만 그만둔다 → Ghost 자리표시는 삭제
    _compile(ws, "a.txt", "a 원본", [plan(("A", "a")), merged("# A\n\na")])
    _edit_body(_path(ws, "A"), "\n\n[[Ghost]]")
    _compile(ws, "a.txt", "a 원본 수정", [plan(("A", "a2")), merged("# A\n\na2\n\n[[Ghost]]")])
    assert ws.db.get_document("Ghost")["is_placeholder"] == 1
    assert ws.compiler(FakeLLM([merged("# A")])).remove_source("a.txt") is True
    assert ws.db.get_document("A") is None and ws.db.get_document("Ghost") is None
    assert os.path.exists(_path(ws, "A"))


def test_remove_unknown_source_is_noop(ws):
    assert ws.compiler(FakeLLM([])).remove_source("never.txt") is True
