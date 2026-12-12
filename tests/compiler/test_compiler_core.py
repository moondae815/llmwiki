"""KnowledgeCompiler: 계획 → 병합 → 원자적 반영 테스트(이전 기여분이 없는 원본)."""
import os

import pytest

from conftest import FakeLLM, merged, plan
from src.compiler import core
from src.compiler.scanner import calculate_sha256
from src.compiler.wiki_files import read_wiki_file, write_wiki_file


def _scenario_one(ws) -> FakeLLM:
    ws.write("note.txt", "원본")
    llm = FakeLLM([plan(("AI Agent", "a"), ("RAG", "r"), ("Tool_Use", "t")),
                   merged("# AI_Agent\n\n[[RAG]] 와 [[Planning]]"), merged("# RAG\n\nr"), merged("# Tool_Use\n\nt")])
    assert ws.compiler(llm).compile_source("note.txt") is True
    return llm


def test_one_source_creates_three_documents(ws):          # 명세 시나리오 1
    llm = _scenario_one(ws)
    assert llm.count("wiki_plan") == 1 and llm.count("wiki_merge") == 3
    assert sorted(os.listdir(ws.wiki_dir)) == ["AI_Agent.md", "RAG.md", "Tool_Use.md"]
    f = read_wiki_file(os.path.join(ws.wiki_dir, "AI_Agent.md"))
    assert f.frontmatter == {"title": "AI_Agent", "summary": "요약", "sources": ["note.txt"]}
    sid = ws.db.get_source_id("note.txt")
    assert ws.db.get_contributions_for_source(sid) == {"AI_Agent": "a", "RAG": "r", "Tool_Use": "t"}
    assert [b["title"] for b in ws.db.get_backlinks(ws.db.get_document("RAG")["id"])] == ["AI_Agent"]
    # 모델이 지어낸 대상([[Planning]])은 링크를 풀고 글자만 남긴다: 미작성 문서를 만들지 않는다.
    assert f.body == "# AI Agent\n\n[[RAG]] 와 Planning"
    assert ws.db.get_document("Planning") is None
    assert not os.path.exists(os.path.join(ws.wiki_dir, "Planning.md"))
    assert ws.db.get_source_hash("note.txt") == calculate_sha256(os.path.join(ws.raw_dir, "note.txt"))


def test_second_source_appends_using_disk_body(ws):
    # a.txt로 RAG 생성 → 사용자가 RAG.md 본문 끝에 "USER_NOTE" 추가 → b.txt가 RAG에 추가
    ws.write("a.txt", "a의 내용")
    llm1 = FakeLLM([plan(("RAG", "a의 내용")), merged("# RAG\n\nFROM_A")])
    assert ws.compiler(llm1).compile_source("a.txt") is True
    rag_path = os.path.join(ws.wiki_dir, "RAG.md")
    f = read_wiki_file(rag_path)
    write_wiki_file(rag_path, f.frontmatter, f.body + "\n\nUSER_NOTE")

    ws.write("b.txt", "b의 내용")
    llm2 = FakeLLM([plan(("RAG", "b의 내용")), merged("# RAG\n\nFROM_A\n\nUSER_NOTE\n\nb의 내용")])
    assert ws.compiler(llm2).compile_source("b.txt") is True
    merge_call = [c for c in llm2.calls if c["schema_name"] == "wiki_merge"][0]
    assert "USER_NOTE" in merge_call["user"] and "b의 내용" in merge_call["user"]
    assert ws.db.count_contributors(ws.db.get_document("RAG")["id"]) == 2
    assert read_wiki_file(rag_path).frontmatter["sources"] == ["a.txt", "b.txt"]


def test_existing_file_without_db_row_is_appended_not_overwritten(ws):   # 시나리오 4-1
    write_wiki_file(os.path.join(ws.wiki_dir, "RAG.md"), {"title": "RAG", "tags": ["손글"]}, "# RAG\n\nHAND_WRITTEN " + "x" * 200)
    write_wiki_file(os.path.join(ws.wiki_dir, "Untouched.md"), {"title": "Untouched"}, "# Untouched")
    ws.write("a.txt", "원본")
    llm = FakeLLM([plan(("RAG", "r")), merged("# RAG\n\nHAND_WRITTEN " + "x" * 200 + "\n\nr")])
    assert ws.compiler(llm).compile_source("a.txt") is True
    assert "HAND_WRITTEN" in llm.calls[1]["user"]
    assert read_wiki_file(os.path.join(ws.wiki_dir, "RAG.md")).frontmatter["tags"] == ["손글"]
    assert os.path.exists(os.path.join(ws.wiki_dir, "Untouched.md")) and ws.db.get_document("Untouched") is None


def test_missing_file_with_db_row_uses_db_content(ws):                   # Review Focus 5
    # a.txt로 RAG 생성("# RAG\n\nFROM_A") → RAG.md를 os.remove → b.txt가 RAG에 추가
    ws.write("a.txt", "a의 내용")
    assert ws.compiler(FakeLLM([plan(("RAG", "a")), merged("# RAG\n\nFROM_A")])).compile_source("a.txt") is True
    rag_path = os.path.join(ws.wiki_dir, "RAG.md")
    os.remove(rag_path)

    ws.write("b.txt", "b의 내용")
    llm = FakeLLM([plan(("RAG", "b")), merged("# RAG\n\nFROM_A\n\nb")])
    assert ws.compiler(llm).compile_source("b.txt") is True
    merge_call = [c for c in llm.calls if c["schema_name"] == "wiki_merge"][0]
    assert "FROM_A" in merge_call["user"]
    assert read_wiki_file(rag_path).body == "# RAG\n\nFROM_A\n\nb"


def test_empty_plan_records_hash(ws):                                    # 시나리오 7
    ws.write("a.txt", "잡담"); llm = FakeLLM([plan()])
    assert ws.compiler(llm).compile_source("a.txt") is True
    assert ws.db.get_source_hash("a.txt") is not None and os.listdir(ws.wiki_dir) == []


def test_whitespace_only_source_skips_llm(ws):                           # Review Focus 3
    ws.write("a.txt", "  \n\n"); llm = FakeLLM([])
    assert ws.compiler(llm).compile_source("a.txt") is True
    assert llm.calls == [] and ws.db.get_source_hash("a.txt") is not None


def test_non_utf8_source_fails_cleanly(ws, capsys):                      # Review Focus 3
    with open(os.path.join(ws.raw_dir, "bin.dat"), "wb") as f:
        f.write(b"\xff\xfe\x00\x81")
    assert ws.compiler(FakeLLM([])).compile_source("bin.dat") is False
    assert "bin.dat" in capsys.readouterr().err and ws.db.get_source_hash("bin.dat") is None


def test_merge_failure_writes_nothing(ws):                               # 시나리오 8
    ws.write("a.txt", "원본")
    llm = FakeLLM([plan(("A", "a"), ("B", "b")), merged("# A\n\na")] + [RuntimeError("down")] * 3)
    assert ws.compiler(llm).compile_source("a.txt") is False
    assert os.listdir(ws.wiki_dir) == [] and ws.db.get_document("A") is None and ws.db.get_source_hash("a.txt") is None


def test_retry_after_invalid_response(ws):                               # 시나리오 9
    ws.write("a.txt", "원본")
    llm = FakeLLM([{"wrong": 1}, plan(("A", "a")), merged("", "s"), merged("# A\n\na")])
    assert ws.compiler(llm).compile_source("a.txt") is True
    assert llm.count("wiki_plan") == 2 and llm.count("wiki_merge") == 2


@pytest.mark.parametrize("title,expected_file", [("../../evil", "evil.md"), ("a/b\\c", "abc.md")])
def test_hostile_titles_stay_inside_wiki_dir(ws, title, expected_file):  # 시나리오 10
    ws.write("a.txt", "원본"); llm = FakeLLM([plan((title, "x")), merged("# t\n\nx")])
    assert ws.compiler(llm).compile_source("a.txt") is True
    assert os.listdir(ws.wiki_dir) == [expected_file]
    assert not os.path.exists(os.path.join(os.path.dirname(ws.wiki_dir), "evil.md"))


@pytest.mark.parametrize("title", ["CON", "", "INDEX"])
def test_invalid_titles_fail_the_source(ws, title):                      # 시나리오 10
    ws.write("a.txt", "원본"); llm = FakeLLM([plan((title, "x"))] * 3)
    assert ws.compiler(llm).compile_source("a.txt") is False and os.listdir(ws.wiki_dir) == []


def test_duplicate_and_case_variant_titles_merge_once(ws):               # Review Focus 4, 시나리오 10
    ws.db.upsert_document("RAG", "RAG.md", "# RAG\n\n기존", 0, "s")
    ws.write("a.txt", "원본"); llm = FakeLLM([plan(("rag", "첫째"), ("RAG", "둘째")), merged("# RAG\n\n기존 첫째 둘째")])
    assert ws.compiler(llm).compile_source("a.txt") is True
    assert llm.count("wiki_merge") == 1 and "첫째" in llm.calls[1]["user"] and "둘째" in llm.calls[1]["user"]
    assert os.listdir(ws.wiki_dir) == ["RAG.md"]


def test_append_shrink_is_rejected(ws):                                  # 시나리오 12
    # 기존 RAG 본문 400자. 추가 병합 응답이 100자 → 3회 모두 실패 → False, 파일 내용 불변
    rag_path = os.path.join(ws.wiki_dir, "RAG.md")
    body = "# RAG\n\n" + "x" * 393
    assert len(body) == 400
    write_wiki_file(rag_path, {"title": "RAG"}, body)
    ws.write("a.txt", "원본")
    short = "# RAG\n\n" + "y" * 93
    llm = FakeLLM([plan(("RAG", "r"))] + [merged(short)] * 3)
    assert ws.compiler(llm).compile_source("a.txt") is False
    assert llm.count("wiki_merge") == 3
    assert read_wiki_file(rag_path).body == body
    assert ws.db.get_document("RAG") is None and ws.db.get_source_hash("a.txt") is None


def test_input_limit_fails_without_calling(ws, capsys):                  # 시나리오 13
    ws.write("a.txt", "가" * 500); llm = FakeLLM([])
    assert ws.compiler(llm, max_input_chars=300).compile_source("a.txt") is False
    assert llm.calls == [] and "300" in capsys.readouterr().err


def test_document_cap_truncates_with_warning(ws, capsys):
    ws.write("a.txt", "원본"); llm = FakeLLM([plan(("A", "a"), ("B", "b"), ("C", "c")), merged("# A\n\na"), merged("# B\n\nb")])
    assert ws.compiler(llm, max_documents_per_source=2).compile_source("a.txt") is True
    assert sorted(os.listdir(ws.wiki_dir)) == ["A.md", "B.md"] and "C" in capsys.readouterr().err


def test_conflict_goes_to_frontmatter_not_body(ws):
    ws.write("a.txt", "원본"); llm = FakeLLM([plan(("A", "a")), merged("# A\n\na", conflict=True, reason="연도가 다름")])
    ws.compiler(llm).compile_source("a.txt")
    f = read_wiki_file(os.path.join(ws.wiki_dir, "A.md"))
    assert f.frontmatter["conflict"] is True and f.frontmatter["conflict_reason"] == "연도가 다름"
    assert "WARNING" not in f.body and "연도가 다름" not in f.body
    d = ws.db.get_document("A"); assert d["has_conflict"] == 1 and d["conflict_reason"] == "연도가 다름"


def test_summary_truncated_to_200(ws):
    ws.write("a.txt", "원본"); llm = FakeLLM([plan(("A", "a")), merged("# A\n\na", summary="가" * 300)])
    assert ws.compiler(llm).compile_source("a.txt") is True
    assert ws.db.get_document("A")["summary"] == "가" * 200
    assert read_wiki_file(os.path.join(ws.wiki_dir, "A.md")).frontmatter["summary"] == "가" * 200


def test_index_excludes_placeholders(ws):
    # 시나리오 1과 같은 컴파일 후 update_index_file()
    _scenario_one(ws)
    ws.compiler(FakeLLM([])).update_index_file()
    index_path = os.path.join(ws.wiki_dir, "INDEX.md")
    text = open(index_path, encoding="utf-8").read()
    assert "Planning" not in text
    assert text.splitlines()[-3:] == [
        "- [[AI_Agent]] : 요약", "- [[RAG]] : 요약", "- [[Tool_Use]] : 요약"]


def test_broken_frontmatter_warns(ws, capsys):
    rag_path = os.path.join(ws.wiki_dir, "RAG.md")
    with open(rag_path, "w", encoding="utf-8") as f:
        f.write("---\ntags: [손글\n---\n\n# RAG\n\n기존 본문\n")
    ws.write("a.txt", "원본")
    llm = FakeLLM([plan(("RAG", "r")), merged("# RAG\n\n기존 본문\n\nr")])
    assert ws.compiler(llm).compile_source("a.txt") is True
    err = capsys.readouterr().err
    assert "RAG" in err and "프론트매터" in err


@pytest.mark.parametrize("head", ["---\n{}\n---\n", "---\n---\n"])
def test_empty_frontmatter_block_does_not_warn(ws, capsys, head):
    rag_path = os.path.join(ws.wiki_dir, "RAG.md")
    with open(rag_path, "w", encoding="utf-8") as f:
        f.write(head + "\n# RAG\n\n기존 본문\n")
    ws.write("a.txt", "원본")
    llm = FakeLLM([plan(("RAG", "r")), merged("# RAG\n\n기존 본문\n\nr")])
    assert ws.compiler(llm).compile_source("a.txt") is True
    assert "프론트매터" not in capsys.readouterr().err


def test_summary_whitespace_collapsed_to_one_line(ws):
    ws.write("a.txt", "원본")
    llm = FakeLLM([plan(("A", "a")), merged("# A\n\na", summary="  첫 줄\n둘째\t\t줄\r\n\n셋째  ")])
    assert ws.compiler(llm).compile_source("a.txt") is True
    assert ws.db.get_document("A")["summary"] == "첫 줄 둘째 줄 셋째"
    c = ws.compiler(FakeLLM([]))
    c.update_index_file()
    with open(os.path.join(ws.wiki_dir, "INDEX.md"), encoding="utf-8") as f:
        assert f.read().splitlines()[-1] == "- [[A]] : 첫 줄 둘째 줄 셋째"


def test_non_utf8_wiki_file_fails_source(ws, capsys):
    rag_path = os.path.join(ws.wiki_dir, "RAG.md")
    with open(rag_path, "wb") as f:
        f.write(b"# RAG\n\n\xff\xfe")
    ws.write("a.txt", "원본")
    llm = FakeLLM([plan(("RAG", "r"))])
    assert ws.compiler(llm).compile_source("a.txt") is False
    assert "a.txt" in capsys.readouterr().err
    assert ws.db.get_document("RAG") is None and ws.db.get_source_hash("a.txt") is None
    with open(rag_path, "rb") as f:
        assert f.read() == b"# RAG\n\n\xff\xfe"


def test_file_write_failure_rolls_back_db(ws, monkeypatch):
    ws.write("a.txt", "원본")
    llm = FakeLLM([plan(("A", "a")), merged("# A\n\n[[Ghost]]")])

    def boom(path, frontmatter, body):
        raise OSError("disk full")

    monkeypatch.setattr(core, "write_wiki_file", boom)
    assert ws.compiler(llm).compile_source("a.txt") is False
    assert ws.db.get_document("A") is None and ws.db.get_document("Ghost") is None
    assert ws.db.get_source_hash("a.txt") is None and ws.db.get_source_id("a.txt") is None


def test_merge_prompt_gets_catalog_and_sibling_titles_as_link_targets(ws):
    # 병합 호출은 링크할 수 있는 제목(기존 문서 + 같은 원본에서 함께 만드는 문서)을 받는다. 자기 제목은 뺀다.
    ws.write("a.txt", "a 원본")
    assert ws.compiler(FakeLLM([plan(("기존문서", "x")), merged("# 기존문서\n\nx")])).compile_source("a.txt")
    ws.write("b.txt", "b 원본")
    llm = FakeLLM([plan(("RAG", "r"), ("임베딩", "e")),
                   merged("# RAG\n\nr [[임베딩]]"), merged("# 임베딩\n\ne")])
    assert ws.compiler(llm).compile_source("b.txt")
    header = "## 링크할 수 있는 다른 문서 제목"
    sections = [c["user"].split(header, 1)[1].split("\n## ", 1)[0]
                for c in llm.calls if c["schema_name"] == "wiki_merge"]
    assert "- 기존문서" in sections[0] and "- 임베딩" in sections[0] and "- RAG" not in sections[0]
    assert "- 기존문서" in sections[1] and "- RAG" in sections[1] and "- 임베딩" not in sections[1]


def test_first_heading_is_fixed_to_display_title_and_duplicate_heading_removed(ws):
    # 모델이 첫 줄 제목을 어떻게 쓰든 파일·DB에는 표시 제목(밑줄 → 공백)으로 들어가고,
    # 제목과 같은 소제목은 빠진다.
    ws.write("a.txt", "a 원본")
    llm = FakeLLM([plan(("벡터_데이터베이스", "v")),
                   merged("# 벡터_데이터베이스\n\n## 벡터 데이터베이스\n\n저장소다.")])
    assert ws.compiler(llm).compile_source("a.txt")
    expected = "# 벡터 데이터베이스\n\n저장소다."
    assert read_wiki_file(os.path.join(ws.wiki_dir, "벡터_데이터베이스.md")).body == expected
    assert ws.db.get_document("벡터_데이터베이스")["content"] == expected
