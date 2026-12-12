"""실제 모델 시험에서 드러난 문제에 대한 구조적 안전 장치 테스트:
바뀌지 않은 기여분은 병합하지 않기, 다른 원본의 기여분을 병합 호출에 알려 주기,
목록에 없는 대상의 링크 풀기."""
import os
from typing import Any

from conftest import FakeLLM, merged, plan
from src.compiler.prompts import build_merge_prompt
from src.compiler.titles import rewrite_links
from src.compiler.wiki_files import read_wiki_file, write_wiki_file

KEEP_HEADER = "## 다른 원본이 기여한 내용"


def _path(ws: Any, title: str) -> str:
    return os.path.join(ws.wiki_dir, f"{title}.md")


def _bytes(path: str) -> bytes:
    with open(path, "rb") as f:
        return f.read()


def _merge_users(llm: FakeLLM) -> list[str]:
    return [c["user"] for c in llm.calls if c["schema_name"] == "wiki_merge"]


def _keep_section(user: str) -> str:
    return user.split(KEEP_HEADER, 1)[1].split("\n## ", 1)[0] if KEEP_HEADER in user else ""


# ---- 1. 기여분이 바뀌지 않은 문서는 병합하지 않는다 ----

def test_unchanged_contribution_is_not_merged_again(ws):
    ws.write("a.txt", "v1")
    llm = FakeLLM([plan(("RAG", "r1"), ("EMB", "e1")), merged("# RAG\n\nr1"), merged("# EMB\n\ne1")])
    assert ws.compiler(llm).compile_source("a.txt")
    rag_before = _bytes(_path(ws, "RAG"))

    ws.write("a.txt", "v2")
    llm2 = FakeLLM([plan(("RAG", " r1\n"), ("EMB", "e2")), merged("# EMB\n\ne2")])
    assert ws.compiler(llm2).compile_source("a.txt")
    assert llm2.count("wiki_merge") == 1 and "e2" in _merge_users(llm2)[0]
    assert _bytes(_path(ws, "RAG")) == rag_before
    assert read_wiki_file(_path(ws, "EMB")).body == "# EMB\n\ne2"
    assert ws.db.list_contributor_paths(ws.db.get_document("RAG")["id"]) == ["a.txt"]
    assert ws.db.get_source_hash("a.txt") not in (None, "")


def test_unchanged_contribution_is_merged_when_the_file_is_missing(ws):
    ws.write("a.txt", "v1")
    assert ws.compiler(FakeLLM([plan(("RAG", "r1")), merged("# RAG\n\nr1")])).compile_source("a.txt")
    os.remove(_path(ws, "RAG"))
    ws.write("a.txt", "v2")
    llm = FakeLLM([plan(("RAG", "r1")), merged("# RAG\n\nr1")])
    assert ws.compiler(llm).compile_source("a.txt")
    assert llm.count("wiki_merge") == 1 and os.path.exists(_path(ws, "RAG"))


# ---- 2. 개정·철회 병합에는 다른 원본의 기여분을 '반드시 유지'로 알려 준다 ----

def _shared(ws: Any) -> None:
    ws.write("a.txt", "a")
    assert ws.compiler(FakeLLM([plan(("RAG", "A_CONTRIB")), merged("# RAG\n\nA_CONTRIB")])).compile_source("a.txt")
    ws.write("b.txt", "b")
    llm = FakeLLM([plan(("RAG", "B_CONTRIB")), merged("# RAG\n\nA_CONTRIB\n\nB_CONTRIB")])
    assert ws.compiler(llm).compile_source("b.txt")
    assert KEEP_HEADER not in _merge_users(llm)[0]          # 추가(APPEND)에는 넣지 않는다


def test_revise_prompt_lists_other_sources_contributions(ws):
    _shared(ws)
    ws.write("a.txt", "a2")
    llm = FakeLLM([plan(("RAG", "A2_CONTRIB")), merged("# RAG\n\nA2_CONTRIB\n\nB_CONTRIB")])
    assert ws.compiler(llm).compile_source("a.txt")
    section = _keep_section(_merge_users(llm)[0])
    assert "B_CONTRIB" in section and "A_CONTRIB" not in section and "A2_CONTRIB" not in section


def test_retract_prompt_lists_other_sources_contributions(ws):
    _shared(ws)
    os.remove(os.path.join(ws.raw_dir, "a.txt"))
    llm = FakeLLM([merged("# RAG\n\nB_CONTRIB")])
    assert ws.compiler(llm).remove_source("a.txt")
    assert "B_CONTRIB" in _keep_section(_merge_users(llm)[0])


def test_merge_prompt_keep_section_and_rule():
    system, user = build_merge_prompt("A", "CUR", "OLD", "NEW", None, None, ["K1", "K2"])
    assert "K1" in _keep_section(user) and "K2" in _keep_section(user)
    assert "다른 원본이 기여한 내용" in system and "겹치더라도" in system
    _, user = build_merge_prompt("A", "CUR", "OLD", "NEW", None, None, [])
    assert KEEP_HEADER not in user


# ---- 3. 목록에 없는 대상의 링크는 풀고 글자만 남긴다 ----

def test_rewrite_links_unlinks_targets_outside_allowed():
    body, targets = rewrite_links(
        "[[청_chunk_크기|청 chunk]] 와 [[없는문서]] 와 [[rag|RAG 방식]] 와 [[RAG]]", ["RAG"], allowed=["RAG"])
    assert body == "청 chunk 와 없는문서 와 [[RAG|RAG 방식]] 와 [[RAG]]"
    assert targets == ["RAG"]


def test_model_invented_link_target_is_unlinked_and_creates_no_placeholder(ws):
    ws.write("a.txt", "a")
    llm = FakeLLM([plan(("RAG", "r"), ("EMB", "e")),
                   merged("# RAG\n\n조각([[청_chunk_크기|청 chunk]])과 [[EMB|임베딩]]과 [[없는문서]]"),
                   merged("# EMB\n\ne")])
    assert ws.compiler(llm).compile_source("a.txt")
    assert read_wiki_file(_path(ws, "RAG")).body == "# RAG\n\n조각(청 chunk)과 [[EMB|임베딩]]과 없는문서"
    assert sorted(i["title"] for i in ws.db.list_catalog()) == ["EMB", "RAG"]
    rag_id = ws.db.get_document("RAG")["id"]
    assert [b["title"] for b in ws.db.get_backlinks(ws.db.get_document("EMB")["id"])] == ["RAG"]
    assert rag_id is not None


def test_link_already_in_the_page_is_kept_even_if_its_target_does_not_exist(ws):
    # 사용자가 직접 써 둔 링크(아직 없는 문서)는 다음 병합에서 풀리지 않고 미작성 문서로 남는다.
    ws.write("a.txt", "a")
    assert ws.compiler(FakeLLM([plan(("RAG", "r")), merged("# RAG\n\nr")])).compile_source("a.txt")
    f = read_wiki_file(_path(ws, "RAG"))
    write_wiki_file(_path(ws, "RAG"), f.frontmatter, f.body + "\n\n나중에 [[내가_쓸_문서]] 참고")
    ws.write("b.txt", "b")
    llm = FakeLLM([plan(("RAG", "b")), merged("# RAG\n\nr\n\n나중에 [[내가_쓸_문서]] 참고\n\nb")])
    assert ws.compiler(llm).compile_source("b.txt")
    assert "[[내가_쓸_문서]]" in read_wiki_file(_path(ws, "RAG")).body
    assert ws.db.get_document("내가_쓸_문서")["is_placeholder"] == 1
