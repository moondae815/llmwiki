"""실제 모델 시험에서 드러난 문제에 대한 구조적 안전 장치 테스트:
바뀌지 않은 기여분은 병합하지 않기, 다른 원본의 기여분을 병합 호출에 알려 주기,
목록에 없는 대상의 링크 풀기."""
import os
from typing import Any

import pytest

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
    assert "A_CONTRIB" in _keep_section(_merge_users(llm)[0])   # 추가(APPEND)에도 알려 준다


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
                   merged("# EMB\n\nEMB(임베딩)는 e")])   # 별칭을 밝힌 문서라 '임베딩' 링크는 남는다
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


# ---- 4. 혼자 기여했고 사용자가 손댄 적 없는 문서는 새 내용만으로 다시 쓴다 ----

def _current_body_in(user: str) -> bool:
    return "## 현재 본문" in user


def test_sole_untouched_document_is_rebuilt_from_new_content_only(ws):
    ws.write("a.txt", "v1")
    assert ws.compiler(FakeLLM([plan(("청킹", "겹침은 10~20%")), merged("# 청킹\n\n겹침은 10~20%")])).compile_source("a.txt")
    ws.write("a.txt", "v2")
    llm = FakeLLM([plan(("청킹", "겹침은 30%")), merged("# 청킹\n\n겹침은 30%")])
    assert ws.compiler(llm).compile_source("a.txt")
    user = _merge_users(llm)[0]
    assert not _current_body_in(user) and "걷어낼 내용" not in user and "10~20%" not in user
    assert read_wiki_file(_path(ws, "청킹")).body == "# 청킹\n\n겹침은 30%"
    sid = ws.db.get_source_id("a.txt")
    assert ws.db.get_contributions_for_source(sid) == {"청킹": "겹침은 30%"}


def test_document_the_user_once_edited_is_merged_not_rebuilt_even_after_a_merge(ws):
    # 사용자가 덧붙인 문장은 한 번 병합되면 DB 본문과 같아져 '직접 고친 문서'로 보이지 않는다.
    # 그래도 새 내용만으로 다시 쓰면 그 문장이 사라지므로, 손댄 적 있는 문서는 계속 병합한다.
    ws.write("a.txt", "v1")
    assert ws.compiler(FakeLLM([plan(("EMB", "e1")), merged("# EMB\n\ne1")])).compile_source("a.txt")
    f = read_wiki_file(_path(ws, "EMB"))
    write_wiki_file(_path(ws, "EMB"), f.frontmatter, f.body + "\n\nUSER_LINE")
    ws.write("a.txt", "v2")
    assert ws.compiler(FakeLLM([plan(("EMB", "e2")), merged("# EMB\n\ne2\n\nUSER_LINE")])).compile_source("a.txt")
    assert ws.db.get_document("EMB")["user_edited"] == 1

    ws.write("a.txt", "v3")
    llm = FakeLLM([plan(("EMB", "e3")), merged("# EMB\n\ne3\n\nUSER_LINE")])
    assert ws.compiler(llm).compile_source("a.txt")
    user = _merge_users(llm)[0]
    assert _current_body_in(user) and "USER_LINE" in user and "걷어낼 내용" in user
    assert "USER_LINE" in read_wiki_file(_path(ws, "EMB")).body


def test_shared_document_is_merged_not_rebuilt(ws):
    _shared(ws)
    ws.write("a.txt", "a2")
    llm = FakeLLM([plan(("RAG", "A2_CONTRIB")), merged("# RAG\n\nA2_CONTRIB\n\nB_CONTRIB")])
    assert ws.compiler(llm).compile_source("a.txt")
    assert _current_body_in(_merge_users(llm)[0])


# ---- 5. 걷어낼 문장이 결과에 그대로 남으면 거부하고, 재시도에는 거부 이유를 알려 준다 ----

OLD = "이웃한 청크끼리 10~20% 정도 겹치게 한다."
NEW = "이웃한 청크끼리 30% 정도 겹치게 한다."
SAME = "청킹은 검색 품질을 좌우한다."


def _shared_chunking(ws: Any) -> None:
    ws.write("a.txt", "a")
    assert ws.compiler(FakeLLM([plan(("청킹", f"{SAME} {OLD}")), merged(f"# 청킹\n\n{SAME} {OLD}")])).compile_source("a.txt")
    ws.write("b.txt", "b")
    llm = FakeLLM([plan(("청킹", "B_CONTRIB 문장입니다.")), merged(f"# 청킹\n\n{SAME} {OLD}\n\nB_CONTRIB 문장입니다.")])
    assert ws.compiler(llm).compile_source("b.txt")


def test_leftover_retracted_sentence_is_rejected_and_retry_gets_the_reason(ws):
    _shared_chunking(ws)
    ws.write("a.txt", "a2")
    bad = merged(f"# 청킹\n\n{SAME} {NEW}\n\n{OLD}\n\nB_CONTRIB 문장입니다.", conflict=True, reason="30%와 10~20%")
    good = merged(f"# 청킹\n\n{SAME} {NEW}\n\nB_CONTRIB 문장입니다.")
    llm = FakeLLM([plan(("청킹", f"{SAME} {NEW}")), bad, good])
    assert ws.compiler(llm).compile_source("a.txt")
    users = _merge_users(llm)
    assert len(users) == 2
    assert "이전 응답이 거부된 이유" not in users[0]
    assert "이전 응답이 거부된 이유" in users[1] and OLD in users[1].split("이전 응답이 거부된 이유", 1)[1]
    doc = read_wiki_file(_path(ws, "청킹"))
    assert OLD not in doc.body and NEW in doc.body and SAME in doc.body
    assert ws.db.get_document("청킹")["has_conflict"] == 0


def test_leftover_retracted_sentence_fails_the_source_after_all_attempts(ws, capsys):
    _shared_chunking(ws)
    before = _bytes(_path(ws, "청킹"))
    ws.write("a.txt", "a2")
    bad = merged(f"# 청킹\n\n{SAME} {NEW}\n\n{OLD}\n\nB_CONTRIB 문장입니다.")
    llm = FakeLLM([plan(("청킹", f"{SAME} {NEW}"))] + [bad] * 3)
    capsys.readouterr()
    assert ws.compiler(llm).compile_source("a.txt") is False
    assert _bytes(_path(ws, "청킹")) == before
    assert "그대로 남아" in capsys.readouterr().err


def test_sentence_also_contributed_by_another_source_may_stay(ws):
    # 걷어낼 문장을 다른 원본도 기여했다면 남아 있어야 한다.
    ws.write("a.txt", "a")
    assert ws.compiler(FakeLLM([plan(("청킹", f"{OLD}")), merged(f"# 청킹\n\n{OLD}")])).compile_source("a.txt")
    ws.write("b.txt", "b")
    assert ws.compiler(FakeLLM([plan(("청킹", f"{OLD}")), merged(f"# 청킹\n\n{OLD}")])).compile_source("b.txt")
    os.remove(os.path.join(ws.raw_dir, "a.txt"))
    llm = FakeLLM([merged(f"# 청킹\n\n{OLD}")])
    assert ws.compiler(llm).remove_source("a.txt") is True
    assert llm.count("wiki_merge") == 1


# ---- 6. 다른 원본이 기여한 문장이 병합 결과에서 사라지면 거부한다 ----

A_SENT = "청크는 200~300 토큰 정도로 작게 나누는 것이 좋다."
B_SENT = "청크는 800~1000 토큰 정도로 크게 잡는 것이 좋다."


def _a_only(ws: Any) -> None:
    ws.write("a.txt", "a")
    assert ws.compiler(FakeLLM([plan(("청크_크기", A_SENT)), merged(f"# 청크 크기\n\n{A_SENT}")])).compile_source("a.txt")


def test_append_that_drops_another_sources_sentence_is_rejected_and_retried(ws):
    _a_only(ws)
    ws.write("b.txt", "b")
    bad = merged(f"# 청크 크기\n\n{B_SENT}")
    good = merged(f"# 청크 크기\n\n{A_SENT}\n\n{B_SENT}", conflict=True, reason="크기 주장이 다름")
    llm = FakeLLM([plan(("청크_크기", B_SENT)), bad, good])
    assert ws.compiler(llm).compile_source("b.txt")
    users = _merge_users(llm)
    assert len(users) == 2
    assert A_SENT in users[1].split("이전 응답이 거부된 이유", 1)[1]
    body = read_wiki_file(_path(ws, "청크_크기")).body
    assert A_SENT in body and B_SENT in body
    assert ws.db.get_document("청크_크기")["has_conflict"] == 1


def test_append_that_keeps_dropping_another_sources_sentence_fails_the_source(ws, capsys):
    _a_only(ws)
    before = _bytes(_path(ws, "청크_크기"))
    ws.write("b.txt", "b")
    llm = FakeLLM([plan(("청크_크기", B_SENT))] + [merged(f"# 청크 크기\n\n{B_SENT}")] * 3)
    capsys.readouterr()
    assert ws.compiler(llm).compile_source("b.txt") is False
    assert _bytes(_path(ws, "청크_크기")) == before
    assert ws.db.get_source_hash("b.txt") is None
    assert "사라졌습니다" in capsys.readouterr().err


def test_kept_sentence_may_gain_a_link(ws):
    # 다른 원본의 문장에 링크만 걸린 것은 문장이 사라진 것이 아니다.
    ws.write("t.txt", "t")
    assert ws.compiler(FakeLLM([plan(("토큰", "토큰 설명 문장입니다.")), merged("# 토큰\n\n토큰 설명 문장입니다.")])).compile_source("t.txt")
    _a_only(ws)
    ws.write("b.txt", "b")
    linked = A_SENT.replace("토큰", "[[토큰]]", 1)
    llm = FakeLLM([plan(("청크_크기", B_SENT)), merged(f"# 청크 크기\n\n{linked}\n\n{B_SENT}")])
    assert ws.compiler(llm).compile_source("b.txt")
    assert llm.count("wiki_merge") == 1
    assert linked in read_wiki_file(_path(ws, "청크_크기")).body


def test_sentence_the_user_removed_by_hand_is_not_demanded_back(ws):
    _a_only(ws)
    doc = read_wiki_file(_path(ws, "청크_크기"))
    write_wiki_file(_path(ws, "청크_크기"), doc.frontmatter, "# 청크 크기\n\n사용자가 고쳐 쓴 문장입니다.")
    ws.write("b.txt", "b")
    llm = FakeLLM([plan(("청크_크기", B_SENT)), merged(f"# 청크 크기\n\n사용자가 고쳐 쓴 문장입니다.\n\n{B_SENT}")])
    assert ws.compiler(llm).compile_source("b.txt")
    assert llm.count("wiki_merge") == 1


def test_revise_that_drops_another_sources_sentence_is_rejected(ws):
    _a_only(ws)
    ws.write("b.txt", "b")
    assert ws.compiler(FakeLLM([plan(("청크_크기", B_SENT)), merged(f"# 청크 크기\n\n{A_SENT}\n\n{B_SENT}")])).compile_source("b.txt")
    ws.write("b.txt", "b2")
    b2 = "청크는 500 토큰 정도가 적당하다는 결론이다."
    llm = FakeLLM([plan(("청크_크기", b2)), merged(f"# 청크 크기\n\n{b2}"), merged(f"# 청크 크기\n\n{A_SENT}\n\n{b2}")])
    assert ws.compiler(llm).compile_source("b.txt")
    assert llm.count("wiki_merge") == 2
    body = read_wiki_file(_path(ws, "청크_크기")).body
    assert A_SENT in body and b2 in body and B_SENT not in body


# ---- 7. 새로 반영할 내용이 병합 결과에서 빠지면 거부한다 ----

P1 = "LLM 위키는 원본 자료를 주제별 문서로 정리해 두는 방식이다."
P2 = "원본 폴더는 사람이 넣는 자료를 담는다."
P3 = "위키 폴더는 모델이 쓰고 고치는 문서를 담는다."
P4 = "목차 문서는 모든 문서의 제목과 요약을 담는다."
P5 = "바뀐 원본만 다시 처리하는 것을 증분 컴파일이라 한다."
FULL = f"{P1}\n\n## 구성\n\n- {P2}\n- {P3}\n- {P4}\n\n## 증분 컴파일\n\n{P5}"


def test_create_that_drops_most_of_the_new_content_is_rejected_and_retried(ws):
    ws.write("a.txt", "a")
    llm = FakeLLM([plan(("위키", FULL)), merged(f"# 위키\n\n{P1}"), merged(f"# 위키\n\n{FULL}")])
    assert ws.compiler(llm).compile_source("a.txt")
    users = _merge_users(llm)
    assert len(users) == 2
    assert P2 in users[1].split("이전 응답이 거부된 이유", 1)[1]
    body = read_wiki_file(_path(ws, "위키")).body
    assert all(p in body for p in (P1, P2, P3, P4, P5))


def test_create_that_keeps_dropping_new_content_fails_the_source(ws, capsys):
    ws.write("a.txt", "a")
    llm = FakeLLM([plan(("위키", FULL))] + [merged(f"# 위키\n\n{P1}")] * 3)
    capsys.readouterr()
    assert ws.compiler(llm).compile_source("a.txt") is False
    assert not os.path.exists(_path(ws, "위키")) and ws.db.get_source_hash("a.txt") is None
    assert "빠졌습니다" in capsys.readouterr().err


def test_new_content_may_gain_links_change_list_markers_and_lose_one_sentence_in_five(ws):
    ws.write("t.txt", "t")
    assert ws.compiler(FakeLLM([plan(("목차", "목차 설명 문장입니다.")), merged("# 목차\n\n목차 설명 문장입니다.")])).compile_source("t.txt")
    ws.write("a.txt", "a")
    body = f"# 위키\n\n{P1}\n\n## 구성\n\n* {P2}\n* {P3}\n* {P4.replace('목차', '[[목차]]', 1)}"   # P5 하나만 빠짐
    llm = FakeLLM([plan(("위키", FULL)), merged(body)])
    assert ws.compiler(llm).compile_source("a.txt")
    assert llm.count("wiki_merge") == 1


def test_append_that_drops_the_new_content_is_rejected(ws):
    ws.write("a.txt", "a")
    assert ws.compiler(FakeLLM([plan(("위키", P1)), merged(f"# 위키\n\n{P1}")])).compile_source("a.txt")
    ws.write("b.txt", "b")
    add = f"{P2}\n\n{P3}"
    llm = FakeLLM([plan(("위키", add)), merged(f"# 위키\n\n{P1}\n\n{P2}"), merged(f"# 위키\n\n{P1}\n\n{P2}\n\n{P3}")])
    assert ws.compiler(llm).compile_source("b.txt")
    assert llm.count("wiki_merge") == 2 and P3 in read_wiki_file(_path(ws, "위키")).body


# ---- 8. 표현이 대상 문서의 이름과 이어지지 않는 새 링크는 푼다 ----

def _wiki_and_rag(ws: Any) -> None:
    ws.write("w.txt", "w")
    assert ws.compiler(FakeLLM([plan(("LLM_위키_패턴", "위키 패턴 설명 문장입니다.")),
                                merged("# LLM 위키 패턴\n\n위키 패턴 설명 문장입니다.")])).compile_source("w.txt")
    ws.write("r.txt", "r")
    assert ws.compiler(FakeLLM([plan(("검색_증강_생성", "검색 증강 생성(RAG, Retrieval-Augmented Generation)은 방식이다.")),
                                merged("# 검색 증강 생성\n\n검색 증강 생성(RAG, Retrieval-Augmented Generation)은 방식이다.")])).compile_source("r.txt")


def test_new_link_whose_label_does_not_name_the_target_is_unlinked(ws):
    _wiki_and_rag(ws)
    ws.write("a.txt", "a")
    text = "언어 모델은 RAG와 함께 쓰인다는 문장입니다."
    linked = "[[LLM_위키_패턴|언어 모델]]은 [[검색_증강_생성|RAG]]와 함께 쓰인다는 문장입니다."
    assert ws.compiler(FakeLLM([plan(("메모", text)), merged(f"# 메모\n\n{linked}")])).compile_source("a.txt")
    body = read_wiki_file(_path(ws, "메모")).body
    assert "[[LLM_위키_패턴" not in body and "언어 모델은" in body
    assert "[[검색_증강_생성|RAG]]" in body
    memo = ws.db.get_document("메모")["id"]
    targets = {r["target_id"] for r in ws.db.conn.execute("SELECT target_id FROM links WHERE source_id = ?", (memo,))}
    assert targets == {ws.db.get_document("검색_증강_생성")["id"]}


def test_link_the_user_wrote_is_kept_even_if_its_label_does_not_name_the_target(ws):
    _wiki_and_rag(ws)
    ws.write("a.txt", "a")
    assert ws.compiler(FakeLLM([plan(("메모", "메모 본문 문장입니다.")), merged("# 메모\n\n메모 본문 문장입니다.")])).compile_source("a.txt")
    doc = read_wiki_file(_path(ws, "메모"))
    mine = "[[LLM_위키_패턴|언어 모델]] 참고."
    write_wiki_file(_path(ws, "메모"), doc.frontmatter, f"{doc.body}\n\n{mine}")
    ws.write("a.txt", "a2")
    llm = FakeLLM([plan(("메모", "메모 본문 새 문장입니다.")), merged(f"# 메모\n\n메모 본문 새 문장입니다.\n\n{mine}")])
    assert ws.compiler(llm).compile_source("a.txt")
    assert mine in read_wiki_file(_path(ws, "메모")).body


def test_alias_link_to_a_page_written_in_the_same_run_is_kept(ws):
    ws.write("a.txt", "a")
    llm = FakeLLM([
        plan(("검색_증강_생성", "검색 증강 생성(RAG)은 방식이라는 문장입니다."), ("청킹", "RAG에서 문서를 나누는 일이라는 문장입니다.")),
        merged("# 검색 증강 생성\n\n검색 증강 생성(RAG)은 방식이라는 문장입니다."),
        merged("# 청킹\n\n[[검색_증강_생성|RAG]]에서 문서를 나누는 일이라는 문장입니다."),
    ])
    assert ws.compiler(llm).compile_source("a.txt")
    assert "[[검색_증강_생성|RAG]]" in read_wiki_file(_path(ws, "청킹")).body


# ---- 9. 독립 검토에서 나온 문제 ----

SA = "A 원본이 기여한 문장입니다."
SB = "B 원본이 기여한 문장입니다."
SC = "C 원본이 기여한 문장입니다."
SA2 = "A 원본이 새로 고친 문장입니다."
USER = "사용자가 직접 쓴 문단입니다."


def _shared_with_merged_user_text(ws: Any) -> None:
    """a·b가 기여한 문서에 사용자가 글을 쓰고, c의 추가 병합으로 그 글이 DB 본문에 들어간 상태를 만든다."""
    ws.write("a.txt", "a")
    assert ws.compiler(FakeLLM([plan(("X", SA)), merged(f"# X\n\n{SA}")])).compile_source("a.txt")
    ws.write("b.txt", "b")
    assert ws.compiler(FakeLLM([plan(("X", SB)), merged(f"# X\n\n{SA}\n\n{SB}")])).compile_source("b.txt")
    doc = read_wiki_file(_path(ws, "X"))
    write_wiki_file(_path(ws, "X"), doc.frontmatter, f"{doc.body}\n\n{USER}")
    ws.write("c.txt", "c")
    assert ws.compiler(FakeLLM([plan(("X", SC)), merged(f"# X\n\n{SA}\n\n{SB}\n\n{USER}\n\n{SC}")])).compile_source("c.txt")
    assert ws.db.get_document("X")["user_edited"] == 1


def test_page_with_merged_user_text_is_never_deleted_for_rebuild(ws, capsys):
    _shared_with_merged_user_text(ws)
    before = _bytes(_path(ws, "X"))
    ws.write("a.txt", "a2")
    bad = merged(f"# X\n\n{SA2}\n\n{USER}\n\n{SC}")          # b의 문장이 사라짐
    llm = FakeLLM([plan(("X", SA2))] + [bad] * 3)
    assert ws.compiler(llm).compile_source("a.txt") is False
    assert _bytes(_path(ws, "X")) == before and ws.db.get_document("X") is not None


def test_empty_shared_retract_is_rejected_for_page_with_merged_user_text(ws):
    _shared_with_merged_user_text(ws)
    before = _bytes(_path(ws, "X"))
    os.remove(os.path.join(ws.raw_dir, "a.txt"))
    llm = FakeLLM([merged("# X")] * 3)
    assert ws.compiler(llm).remove_source("a.txt") is False
    assert _bytes(_path(ws, "X")) == before


def test_sole_source_page_with_merged_user_text_is_not_deleted_with_its_source(ws):
    ws.write("a.txt", "a")
    assert ws.compiler(FakeLLM([plan(("X", SA)), merged(f"# X\n\n{SA}")])).compile_source("a.txt")
    doc = read_wiki_file(_path(ws, "X"))
    write_wiki_file(_path(ws, "X"), doc.frontmatter, f"{doc.body}\n\n{USER}")
    ws.write("a.txt", "a2")
    assert ws.compiler(FakeLLM([plan(("X", SA2)), merged(f"# X\n\n{SA2}\n\n{USER}")])).compile_source("a.txt")
    os.remove(os.path.join(ws.raw_dir, "a.txt"))
    llm = FakeLLM([merged(f"# X\n\n{USER}")])
    assert ws.compiler(llm).remove_source("a.txt") is True
    assert llm.count("wiki_merge") == 1
    body = read_wiki_file(_path(ws, "X")).body
    assert USER in body and SA2 not in body


def test_rebuild_needs_every_attempt_to_lose_shared_content(ws):
    # 시도마다 거부 이유가 섞이면 문서를 지우지 않고 원본을 실패시킨다.
    ws.write("a.txt", "a")
    assert ws.compiler(FakeLLM([plan(("X", SA)), merged(f"# X\n\n{SA}")])).compile_source("a.txt")
    ws.write("b.txt", "b")
    assert ws.compiler(FakeLLM([plan(("X", SB)), merged(f"# X\n\n{SA}\n\n{SB}")])).compile_source("b.txt")
    before = _bytes(_path(ws, "X"))
    ws.write("a.txt", "a2")
    leftover = merged(f"# X\n\n{SA}\n\n{SA2}\n\n{SB}")
    lost = merged(f"# X\n\n{SA2}")
    llm = FakeLLM([plan(("X", SA2)), leftover, lost, lost])
    assert ws.compiler(llm).compile_source("a.txt") is False
    assert _bytes(_path(ws, "X")) == before


def test_one_missing_sentence_in_three_is_allowed_but_not_one_in_two(ws):
    ws.write("a.txt", "a")
    assert ws.compiler(FakeLLM([plan(("X", f"{P1}\n\n{P2}\n\n{P3}")), merged(f"# X\n\n{P1}\n\n{P2}")])).compile_source("a.txt")
    ws.write("b.txt", "b")
    llm = FakeLLM([plan(("Y", f"{P1}\n\n{P2}"))] + [merged(f"# Y\n\n{P1}")] * 3)
    assert ws.compiler(llm).compile_source("b.txt") is False


def test_table_rows_and_emphasis_may_be_reformatted(ws):
    ws.write("a.txt", "a")
    add = "| 항목 | 값 |\n|---|---|\n|청크 크기|512 토큰 정도|\n\n핵심은 문맥 보존이라는 점이다."
    body = "# X\n\n| 항목 | 값 |\n| --- | --- |\n| 청크 크기 | 512 토큰 정도 |\n\n**핵심**은 문맥 보존이라는 점이다."
    llm = FakeLLM([plan(("X", add)), merged(body)])
    assert ws.compiler(llm).compile_source("a.txt")
    assert llm.count("wiki_merge") == 1


def test_unchanged_contribution_is_merged_when_the_file_body_is_empty(ws):
    ws.write("a.txt", "v1")
    assert ws.compiler(FakeLLM([plan(("RAG", "r1")), merged("# RAG\n\nr1")])).compile_source("a.txt")
    doc = read_wiki_file(_path(ws, "RAG"))
    write_wiki_file(_path(ws, "RAG"), doc.frontmatter, "")
    ws.write("a.txt", "v2")
    llm = FakeLLM([plan(("RAG", "r1")), merged("# RAG\n\nr1")])
    assert ws.compiler(llm).compile_source("a.txt")
    assert llm.count("wiki_merge") == 1 and "r1" in read_wiki_file(_path(ws, "RAG")).body


# ---- 10. 재검토에서 나온 문제 ----

def test_flagged_page_holding_only_its_sources_text_is_deleted_without_the_model(ws):
    # v2에서 올린 DB처럼 표시만 되어 있고 실제로는 원본 내용뿐인 문서는, 원본이 사라지면 그냥 지운다.
    ws.write("a.txt", "a")
    body = f"# X\n\n{SA}\n\n## 소제목\n\n- [[X|{SB}]]"
    assert ws.compiler(FakeLLM([plan(("X", f"{SA}\n\n## 소제목\n\n- {SB}")), merged(body)])).compile_source("a.txt")
    with ws.db.transaction():
        ws.db.conn.execute("UPDATE documents SET user_edited = 1")
    os.remove(os.path.join(ws.raw_dir, "a.txt"))
    llm = FakeLLM([])
    assert ws.compiler(llm).remove_source("a.txt") is True
    assert llm.count("wiki_merge") == 0
    assert not os.path.exists(_path(ws, "X")) and ws.db.get_document("X") is None


def test_flagged_page_with_a_short_user_note_is_not_deleted_outright(ws):
    ws.write("a.txt", "a")
    assert ws.compiler(FakeLLM([plan(("X", SA)), merged(f"# X\n\n{SA}\n\n확인함")])).compile_source("a.txt")
    with ws.db.transaction():
        ws.db.conn.execute("UPDATE documents SET user_edited = 1")
    os.remove(os.path.join(ws.raw_dir, "a.txt"))
    llm = FakeLLM([merged("# X\n\n확인함")])
    assert ws.compiler(llm).remove_source("a.txt") is True
    assert llm.count("wiki_merge") == 1 and "확인함" in read_wiki_file(_path(ws, "X")).body


def test_table_separator_rows_are_not_compared_as_sentences(ws):
    # 걷어낼 내용의 표 구분선(|---|---|)이 사용자 표의 구분선과 겹친다고 '남아 있다'고 보지 않는다.
    ws.write("a.txt", "a")
    table = "| 항목 이름 | 값 |\n| --- | --- | --- |\n| 청크 크기 설정 | 512 토큰 정도 |"
    assert ws.compiler(FakeLLM([plan(("X", f"{SA}\n\n{table}")), merged(f"# X\n\n{SA}\n\n{table}")])).compile_source("a.txt")
    doc = read_wiki_file(_path(ws, "X"))
    mine = "| 사용자 표 머리 | 둘 | 셋 | 넷 |\n|---|---|---|---|\n| 하나 | 둘 | 셋 | 넷 |"
    write_wiki_file(_path(ws, "X"), doc.frontmatter, f"{doc.body}\n\n{mine}")
    ws.write("a.txt", "a2")
    llm = FakeLLM([plan(("X", SA2)), merged(f"# X\n\n{SA2}\n\n{mine}")])
    assert ws.compiler(llm).compile_source("a.txt")
    assert llm.count("wiki_merge") == 1


# ---- 11. 본문이 원본의 내용뿐인지 판단 (세 번째 검토) ----

CONTRIB = (
    "RAG는 검색 증강 생성(Retrieval-Augmented Generation)이다. 청크 크기는 512 토큰이 중요하다. TODO 목록은 없다.\n\n"
    "## 구성\n\n- 원본 폴더는 사람이 넣는 자료를 담는다.\n- 위키 폴더는 모델이 쓰는 문서를 담는다.\n\n"
    "| 항목 | 값 |\n| --- | --- |\n| 청크 크기 | 512 토큰 |\n\n```bash\n# 주석 줄\nls -la\n```"
)
PAGE = (
    "# 제목\n\n[[검색_증강_생성|RAG]]는 검색 증강 생성(Retrieval-Augmented Generation)이다. "
    "청크 크기는 512 토큰이 **중요**하다. TODO 목록은 없다.\n\n"
    "## 구성\n\n* 원본 폴더는 사람이 넣는 자료를 담는다.\n* 위키 폴더는 모델이 쓰는 문서를 담는다.\n\n"
    "|항목|값|\n| --- | --- |\n|청크 크기|512 토큰|\n\n```bash\n# 주석 줄\nls -la\n```"
)


def test_only_source_text_accepts_a_reformatted_copy_of_the_contribution():
    from src.compiler.core import KnowledgeCompiler

    assert KnowledgeCompiler._only_source_text(PAGE, CONTRIB)
    assert KnowledgeCompiler._only_source_text("# 제목", CONTRIB)
    assert KnowledgeCompiler._only_source_text("", CONTRIB)


@pytest.mark.parametrize("extra", [
    "중요",                               # 기여분 안에 들어 있는 낱말뿐인 메모
    "TODO",
    "512",
    "## 내 생각: 이 문서는 틀렸다",        # 사용자가 넣은 소제목
    "#검토필요 #내메모",                   # 태그 줄
    "```\n# 내가 적은 주석\n```",        # 사용자가 넣은 코드
    "[[내_개인_노트|RAG]]",                # 사용자가 넣은 링크
    "-_- ::",
    "> 청크 크기는 512 토큰이 중요하다.",   # 인용으로 옮겨 적은 줄
    "확인함",
])
def test_only_source_text_rejects_pages_with_anything_else(extra):
    from src.compiler.core import KnowledgeCompiler

    assert not KnowledgeCompiler._only_source_text(f"{PAGE}\n\n{extra}", CONTRIB)


def test_flagged_page_with_a_note_that_occurs_in_the_source_is_not_deleted_outright(ws):
    ws.write("a.txt", "a")
    assert ws.compiler(FakeLLM([plan(("X", SA)), merged(f"# X\n\n{SA}\n\n기여한")])).compile_source("a.txt")
    with ws.db.transaction():
        ws.db.conn.execute("UPDATE documents SET user_edited = 1")
    os.remove(os.path.join(ws.raw_dir, "a.txt"))
    llm = FakeLLM([merged("# X\n\n기여한")])
    assert ws.compiler(llm).remove_source("a.txt") is True
    assert llm.count("wiki_merge") == 1 and "기여한" in read_wiki_file(_path(ws, "X")).body


# ---- 12. 모델도 코드도 '남길 것이 없다'고 할 때만 손댄 문서의 파일을 지운다 ----

P4_REWORDED = "목차 문서는 모든 문서 제목과 요약을 담는다."      # P4에서 조사 하나가 빠진 문장


def _flagged_page_with_a_reworded_sentence(ws: Any, extra: str = "") -> None:
    ws.write("a.txt", "a")
    body = f"# X\n\n{P2}\n\n{P3}\n\n{P4_REWORDED}{extra}"
    assert ws.compiler(FakeLLM([plan(("X", f"{P2}\n\n{P3}\n\n{P4}")), merged(body)])).compile_source("a.txt")
    with ws.db.transaction():
        ws.db.conn.execute("UPDATE documents SET user_edited = 1")
    os.remove(os.path.join(ws.raw_dir, "a.txt"))


def test_empty_retract_deletes_the_file_when_the_page_is_a_near_copy_of_the_source(ws):
    _flagged_page_with_a_reworded_sentence(ws)
    llm = FakeLLM([merged("# X")])
    assert ws.compiler(llm).remove_source("a.txt") is True
    assert llm.count("wiki_merge") == 1                      # 글자가 달라 모델에게 먼저 묻는다
    assert not os.path.exists(_path(ws, "X")) and ws.db.get_document("X") is None


def test_empty_retract_keeps_the_file_when_the_page_has_other_text(ws, capsys):
    _flagged_page_with_a_reworded_sentence(ws, extra="\n\n중요")
    before = _bytes(_path(ws, "X"))
    capsys.readouterr()
    assert ws.compiler(FakeLLM([merged("# X")])).remove_source("a.txt") is True
    after = _bytes(_path(ws, "X"))
    assert after.split(b"\n---\n", 1)[1] == before.split(b"\n---\n", 1)[1] and ws.db.get_document("X") is None
    assert "그대로 두었습니다" in capsys.readouterr().err


@pytest.mark.parametrize("extra, expected", [
    ("", True),
    ("\n\n중요", False),
    ("\n\n## 내 생각", False),
    ("\n\n위키 폴더는 사람이 쓰고 고치는 메모를 담는다.", False),   # 닮았지만 뜻이 다른 사용자 문장
])
def test_only_source_text_in_near_mode_accepts_near_copies_only(extra, expected):
    from src.compiler.core import KnowledgeCompiler

    body = f"# X\n\n{P2}\n\n{P3}\n\n{P4_REWORDED}{extra}"
    contrib = f"{P2}\n\n{P3}\n\n{P4}"
    assert KnowledgeCompiler._only_source_text(body, contrib) is False
    assert KnowledgeCompiler._only_source_text(body, contrib, near=True) is expected


# ---- 13. '거의 같다'는 조사 하나가 빠지거나 붙은 문장까지만 (네 번째 검토) ----

LONG = "백업은 매주 일요일에 전체 백업을 수행하고 평일에는 증분 백업을 수행한다."
NEAR_CONTRIB = (
    f"{LONG}\n\n청크 크기는 512 토큰일 때 가장 좋은 결과가 나왔다.\n\n"
    "서버는 장애가 나면 자동으로 재시작한다.\n\n- [ ] 인증서 갱신 절차를 문서로 남긴다.\n\n"
    "문서끼리는 위키링크로 서로 잇는다."
)


@pytest.mark.parametrize("line", [
    f"{LONG} 실제론 안 함.",                                   # 원본 문장 뒤에 붙인 말
    f"{LONG} 틀림",
    f"{LONG} 거짓말",
    f"주의 {LONG}",
    f"**틀림** {LONG}",
    "서버는 장애가 나면 자동으로 재시작 금지한다.",
    "서버는 장애가 나면 자동으로 재시작이 아니다.",
    "서버는 장애가 나면 반자동으로 재시작한다.",               # 낱말 앞에 붙인 글자
    "서버는 장애가 나면 불자동으로 재시작한다.",
    "서버는 장애가 나면 재시작한다.",                          # 낱말을 뺌
    "서버는 장애가 나면 가끔 자동으로 재시작한다.",
    "서버만 장애가 나면 자동으로 재시작한다.",
    f"{LONG} ← 틀림!",
    f"{LONG[:-1]} (틀림)",
    f"TODO: {LONG}",
    f"> {LONG}",
    f"~~{LONG}~~",
    "서버는 장애가 나면 자동으로 재시작하지 않는다.",           # 부정으로 고침
    "서버는 장애가 나면 자동으로 안 재시작한다.",
    "청크 크기는 256 토큰일 때 가장 좋은 결과가 나왔다.",       # 숫자를 고침
    "청크 크기는 5120 토큰일 때 가장 좋은 결과가 나왔다.",
    "청크 크기는 512 토큰일 때 가장 나쁜 결과가 나왔다.",       # 낱말을 바꿈
    LONG.replace("일요일", "토요일"),
    "- [x] 인증서 갱신 절차를 문서로 남긴다.",                  # 할 일에 표시
])
def test_near_mode_rejects_user_changes_to_a_source_sentence(line):
    from src.compiler.core import KnowledgeCompiler

    assert not KnowledgeCompiler._only_source_text(f"# X\n\n{line}", NEAR_CONTRIB, near=True)


@pytest.mark.parametrize("line", [
    "문서끼리 위키링크로 서로 잇는다.",        # 조사 하나가 빠짐
    "문서끼리는 위키링크로 서로를 잇는다.",    # 조사 하나가 붙음
])
def test_near_mode_accepts_a_dropped_or_added_particle(line):
    from src.compiler.core import KnowledgeCompiler

    assert KnowledgeCompiler._only_source_text(f"# X\n\n{LONG}\n\n{line}", NEAR_CONTRIB, near=True)
    assert not KnowledgeCompiler._only_source_text(f"# X\n\n{LONG}\n\n{line}", NEAR_CONTRIB)


def test_only_the_pages_own_title_line_is_skipped():
    from src.compiler.core import KnowledgeCompiler

    assert KnowledgeCompiler._only_source_text(f"# 내 문서\n\n{LONG}", NEAR_CONTRIB, title="내_문서")
    assert not KnowledgeCompiler._only_source_text(f"# 내 메모: 삭제 금지\n\n{LONG}", NEAR_CONTRIB, title="내_문서")


def test_near_mode_stays_fast_on_a_large_reworded_page():
    import time

    from src.compiler.core import KnowledgeCompiler

    source = [f"원본 폴더에 사람이 넣는 자료를 모두 담아 두는 곳이라고 설명하는 항목 가운데 {i}번째이다." for i in range(3000)]
    body = "\n".join(["# X", *(s.replace("자료를", "자료") for s in source)])
    started = time.perf_counter()
    assert KnowledgeCompiler._only_source_text(body, "\n".join(source), near=True)
    assert time.perf_counter() - started < 5


def test_empty_retract_keeps_a_file_where_the_user_added_a_remark_to_a_source_line(ws, capsys):
    ws.write("a.txt", "a")
    assert ws.compiler(FakeLLM([plan(("X", LONG)), merged(f"# X\n\n{LONG}")])).compile_source("a.txt")
    wiki_file = read_wiki_file(_path(ws, "X"))
    write_wiki_file(_path(ws, "X"), wiki_file.frontmatter, f"# X\n\n{LONG} 틀림")
    before = _bytes(_path(ws, "X"))
    os.remove(os.path.join(ws.raw_dir, "a.txt"))
    capsys.readouterr()
    assert ws.compiler(FakeLLM([merged("# X")])).remove_source("a.txt") is True
    after = _bytes(_path(ws, "X"))
    assert after.split(b"\n---\n", 1)[1] == before.split(b"\n---\n", 1)[1]
    assert "그대로 두었습니다" in capsys.readouterr().err


# ---- 14. 조사처럼 보이지만 조사가 아닌 끝 글자 (여섯 번째 검토) ----

PARTICLE_CONTRIB = "\n\n".join([
    "직원은 모두 십이 명이 근무하고 있다.", "회의실 온도는 항상 30도 이하로 유지한다.",
    "두 버전 사이에 차이 없음이 확인되었다.", "직원들의 피로 문제가 계속 제기되었다.",
    "버전 1과 2를 모두 지원한다고 한다.", "값은 조항 (가) 항목을 따른다고 한다.",
    "서버는 장애가 나면 자동으로 재시작한다.", "자세한 내용은 [[인도]] 문서를 참고한다.",
    "하나 둘 셋 넷은 숫자다.", "서버는 좋다.", "먼저 서버를, 다음에 저장소를 점검한다.",
])


@pytest.mark.parametrize("line", [
    "직원은 모두 십 명이 근무하고 있다.",          # 십이 → 십
    "회의실 온도는 항상 30 이하로 유지한다.",       # 30도 → 30
    "두 버전 사이에 차 없음이 확인되었다.",         # 차이 → 차
    "직원들의 피 문제가 계속 제기되었다.",          # 피로 → 피
    "버전 12를 모두 지원한다고 한다.",              # 1과 2 → 12
    "값은 조항 () 항목을 따른다고 한다.",           # (가) → ()
    "서버는 장애가 나면 자동으로 재시도 작한다.",   # 낱말 가운데에 넣은 글자
    "자세한 내용은 [[인]] 문서를 참고한다.",
    "서버가 장애가 나면 자동으로 재시작한다.",      # 조사를 바꿈
    "서버 장애가 나면 자동 재시작한다.",            # 조사 둘을 뺌
    "하나 둘 셋 넷 숫자다.",                        # 넷은 → 넷 (한 글자 낱말)
    "서버 좋다.",                                   # 8자보다 짧은 문장
])
def test_near_mode_rejects_edits_that_only_look_like_a_particle(line):
    from src.compiler.core import KnowledgeCompiler

    assert not KnowledgeCompiler._only_source_text(f"# X\n\n{line}", PARTICLE_CONTRIB, near=True)


@pytest.mark.parametrize("line", [
    "서버는 장애가 나면 자동 재시작한다.",           # 두 글자 조사(으로)
    "서버는 장애 나면 자동으로 재시작한다.",
    "**서버** 장애가 나면 자동으로 재시작한다.",     # 강조한 낱말에서 조사가 빠짐
    "먼저 서버, 다음에 저장소를 점검한다.",          # 조사 뒤에 쉼표
    "두 버전 사이에 차이 없음 확인되었다.",
])
def test_near_mode_accepts_a_real_particle_difference(line):
    from src.compiler.core import KnowledgeCompiler

    assert KnowledgeCompiler._only_source_text(f"# X\n\n{line}", PARTICLE_CONTRIB, near=True)


def test_near_mode_stays_fast_on_one_very_long_unpunctuated_line():
    import time

    from src.compiler.core import KnowledgeCompiler

    source = " ".join(f"항목{i}값은" for i in range(20000))
    started = time.perf_counter()
    assert not KnowledgeCompiler._only_source_text(f"# X\n\n{source} 틀림", source, near=True)
    assert KnowledgeCompiler._only_source_text(f"# X\n\n{source}", source, near=True)
    assert time.perf_counter() - started < 5


def test_near_mode_applies_only_up_to_the_word_limit():
    from src.compiler.core import NEAR_COPY_MAX_WORDS, KnowledgeCompiler

    def pair(count: int) -> tuple[str, str]:
        words = [f"낱말{i}값" for i in range(count - 1)]
        return " ".join(["서버", *words]) + ".", " ".join(["서버는", *words]) + "."

    body, source = pair(NEAR_COPY_MAX_WORDS)
    assert KnowledgeCompiler._only_source_text(f"# X\n\n{body}", source, near=True)
    body, source = pair(NEAR_COPY_MAX_WORDS + 1)
    assert not KnowledgeCompiler._only_source_text(f"# X\n\n{body}", source, near=True)


# ---- 15. 알려진 한계 묶음: 머리말의 사용자 항목, 근사 비교의 메모리, 추적되지 않는 파일, 재시도 통계 ----

def test_page_with_user_frontmatter_keys_is_not_deleted_with_its_source(ws, capsys):
    ws.write("a.txt", "a")
    assert ws.compiler(FakeLLM([plan(("X", SA)), merged(f"# X\n\n{SA}")])).compile_source("a.txt")
    wiki_file = read_wiki_file(_path(ws, "X"))
    write_wiki_file(_path(ws, "X"), {**wiki_file.frontmatter, "tags": ["내것"]}, wiki_file.body)
    os.remove(os.path.join(ws.raw_dir, "a.txt"))
    capsys.readouterr()
    llm = FakeLLM([merged("# X")])
    assert ws.compiler(llm).remove_source("a.txt") is True
    assert llm.count("wiki_merge") == 1
    assert read_wiki_file(_path(ws, "X")).frontmatter["tags"] == ["내것"]
    assert "그대로 두었습니다" in capsys.readouterr().err


def test_page_with_user_frontmatter_keys_is_merged_not_rewritten(ws):
    ws.write("a.txt", "a")
    assert ws.compiler(FakeLLM([plan(("X", SA)), merged(f"# X\n\n{SA}")])).compile_source("a.txt")
    wiki_file = read_wiki_file(_path(ws, "X"))
    write_wiki_file(_path(ws, "X"), {**wiki_file.frontmatter, "tags": ["내것"]}, wiki_file.body)
    ws.write("a.txt", "a2")
    llm = FakeLLM([plan(("X", SB)), merged(f"# X\n\n{SB}")])
    assert ws.compiler(llm).compile_source("a.txt")
    assert "## 현재 본문" in llm.calls[-1]["user"] or SA in llm.calls[-1]["user"]
    assert ws.db.get_document("X")["user_edited"] == 1
    assert read_wiki_file(_path(ws, "X")).frontmatter["tags"] == ["내것"]


def test_near_mode_memory_stays_small():
    import tracemalloc

    from src.compiler.core import KnowledgeCompiler

    sentences = [" ".join(f"낱말{s}번{i}값은" for i in range(200)) + "." for s in range(60)]
    source = "\n".join(sentences)
    body = "# X\n\n" + "\n".join(s.replace("번0값은", "번0값", 1) for s in sentences)
    tracemalloc.start()
    try:
        assert KnowledgeCompiler._only_source_text(body, source, near=True)
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert peak < 12 * len(source.encode("utf-8"))


def test_untracked_files_lists_wiki_files_the_database_does_not_know(ws):
    ws.write("a.txt", "a")
    compiler = ws.compiler(FakeLLM([plan(("X", SA)), merged(f"# X\n\n{SA}")]))
    assert compiler.compile_source("a.txt")
    compiler.update_index_file()
    assert compiler.untracked_files() == []
    write_wiki_file(_path(ws, "남은_문서"), {"title": "남은_문서"}, "# 남은 문서\n\n글")
    with open(os.path.join(ws.wiki_dir, "메모.txt"), "w", encoding="utf-8") as f:
        f.write("md가 아님")
    assert compiler.untracked_files() == ["남은_문서.md"]


def test_stats_count_calls_retries_and_rejection_reasons(ws):
    ws.write("a.txt", "a")
    compiler = ws.compiler(FakeLLM([
        plan(("X", f"{P1}\n\n{P2}\n\n{P3}")),
        merged("# X"),                                   # 빈 본문 → 거부
        RuntimeError("연결 끊김"),                       # 호출 오류
        merged(f"# X\n\n{P1}\n\n{P2}\n\n{P3}"),
    ]))
    assert compiler.compile_source("a.txt")
    stats = compiler.stats
    assert (stats.calls, stats.attempts, stats.recovered, stats.failed) == (2, 4, 1, 0)
    assert stats.rejections == {"빈 본문": 1, "호출 오류(RuntimeError)": 1}
    text = "\n".join(stats.lines())
    assert "호출 2회" in text and "시도 4회" in text and "빈 본문 1회" in text


def test_stats_count_calls_that_never_succeed(ws):
    ws.write("a.txt", "a")
    compiler = ws.compiler(FakeLLM([{"wrong": 1}] * 3))
    assert not compiler.compile_source("a.txt")
    assert (compiler.stats.calls, compiler.stats.attempts, compiler.stats.failed) == (1, 3, 1)
    assert compiler.stats.rejections == {"규격 불일치": 3}


# ---- 16. 알려진 한계 묶음의 검토 지적 ----

def _page_with_broken_frontmatter(ws: Any) -> bytes:
    ws.write("a.txt", "a")
    assert ws.compiler(FakeLLM([plan(("X", SA)), merged(f"# X\n\n{SA}")])).compile_source("a.txt")
    with open(_path(ws, "X"), encoding="utf-8") as f:
        text = f.read()
    with open(_path(ws, "X"), "w", encoding="utf-8", newline="\n") as f:
        f.write(text.replace("---\n", "---\ntags: [내것, : bad\n", 1))
    return _bytes(_path(ws, "X"))


def test_page_with_unreadable_frontmatter_is_not_deleted_with_its_source(ws):
    before = _page_with_broken_frontmatter(ws)
    os.remove(os.path.join(ws.raw_dir, "a.txt"))
    llm = FakeLLM([merged("# X")])
    assert ws.compiler(llm).remove_source("a.txt") is True
    assert llm.count("wiki_merge") == 1 and _bytes(_path(ws, "X")) == before


def test_page_with_unreadable_frontmatter_is_merged_not_rewritten(ws):
    _page_with_broken_frontmatter(ws)
    ws.write("a.txt", "a2")
    llm = FakeLLM([plan(("X", SB)), merged(f"# X\n\n{SB}")])
    assert ws.compiler(llm).compile_source("a.txt")
    assert SA in llm.calls[-1]["user"] and ws.db.get_document("X")["user_edited"] == 1


def test_shared_page_with_user_keys_is_not_rebuilt_when_the_retraction_is_empty(ws):
    ws.write("a.txt", "a")
    ws.write("b.txt", "b")
    assert ws.compiler(FakeLLM([plan(("X", SA)), merged(f"# X\n\n{SA}")])).compile_source("a.txt")
    assert ws.compiler(FakeLLM([plan(("X", SB)), merged(f"# X\n\n{SA}\n\n{SB}")])).compile_source("b.txt")
    wiki_file = read_wiki_file(_path(ws, "X"))
    write_wiki_file(_path(ws, "X"), {**wiki_file.frontmatter, "tags": ["내것"]}, wiki_file.body)
    before = _bytes(_path(ws, "X"))
    os.remove(os.path.join(ws.raw_dir, "a.txt"))
    assert ws.compiler(FakeLLM([merged("# X")] * 3)).remove_source("a.txt") is False
    assert _bytes(_path(ws, "X")) == before and ws.db.get_document("X") is not None


def test_untracked_files_reports_a_file_whose_row_is_only_a_placeholder(ws):
    ws.write("a.txt", "a")
    compiler = ws.compiler(FakeLLM([plan(("X", SA)), merged(f"# X\n\n{SA}")]))
    assert compiler.compile_source("a.txt")
    with ws.db.transaction():
        ws.db.conn.execute("UPDATE documents SET is_placeholder = 1")
    assert compiler.untracked_files() == ["X.md"]


def test_stats_count_a_call_refused_for_the_input_limit(ws):
    ws.write("a.txt", "가" * 500)
    compiler = ws.compiler(FakeLLM([]), max_input_chars=100)
    assert not compiler.compile_source("a.txt")
    stats = compiler.stats
    assert (stats.calls, stats.attempts, stats.failed) == (1, 0, 1)
    assert stats.rejections == {"입력 한도 초과": 1}


# ---- 17. 끼워 넣기 문법 (재검토) ----

def test_model_invented_embed_is_unwrapped_but_the_users_embed_stays(ws):
    ws.write("a.txt", "a")
    assert ws.compiler(FakeLLM([plan(("X", SA)), merged(f"# X\n\n{SA}")])).compile_source("a.txt")
    wiki_file = read_wiki_file(_path(ws, "X"))
    write_wiki_file(_path(ws, "X"), wiki_file.frontmatter, f"{wiki_file.body}\n\n![[그림.png]]")
    ws.write("a.txt", "a2")
    llm = FakeLLM([plan(("X", SB)), merged(f"# X\n\n{SB}\n\n![[그림.png]]\n\n참고 ![[Ghost]]")])
    assert ws.compiler(llm).compile_source("a.txt")
    body = read_wiki_file(_path(ws, "X")).body
    assert "![[그림.png]]" in body and "[[Ghost]]" not in body and "!Ghost" in body
    assert ws.db.get_document("Ghost") is None and ws.db.get_document("그림.png") is None


# ---- 18. 다시 시도해도 소용없는 오류 (인증·결제·주소) ----

class _StatusError(Exception):
    """OpenAI SDK의 APIStatusError처럼 status_code를 가진 오류."""

    def __init__(self, status_code: int) -> None:
        super().__init__(f"Error code: {status_code}")
        self.status_code = status_code


@pytest.mark.parametrize("status", [401, 402, 404])
def test_setup_or_account_error_is_not_retried_and_aborts(ws, status):
    ws.write("a.txt", "a")
    llm = FakeLLM([_StatusError(status)])
    compiler = ws.compiler(llm)
    assert compiler.aborted is None
    assert not compiler.compile_source("a.txt")
    assert len(llm.calls) == 1 and compiler.aborted is not None and str(status) in compiler.aborted
    stats = compiler.stats
    assert (stats.calls, stats.attempts, stats.failed) == (1, 1, 1)
    assert stats.rejections == {f"설정·계정 오류(HTTP {status})": 1}
    assert not compiler.compile_source("a.txt") and len(llm.calls) == 1   # 중단 뒤에는 호출이 나가지 않는다
    assert (stats.calls, stats.attempts, stats.failed) == (1, 1, 1)


@pytest.mark.parametrize("status", [400, 403, 429, 500])
def test_other_status_errors_are_still_retried(ws, status):
    # 403은 게이트웨이가 요청 하나만 막을 때도 쓰므로(입력 검열 등) 실행 전체를 멈추지 않는다.
    ws.write("a.txt", "a")
    llm = FakeLLM([_StatusError(status), plan(("X", SA)), merged(f"# X\n\n{SA}")])
    compiler = ws.compiler(llm)
    assert compiler.compile_source("a.txt") and compiler.aborted is None


def test_server_side_error_is_still_retried(ws):
    ws.write("a.txt", "a")
    llm = FakeLLM([_StatusError(500), _StatusError(429), plan(("X", SA)), merged(f"# X\n\n{SA}")])
    compiler = ws.compiler(llm)
    assert compiler.compile_source("a.txt") and compiler.aborted is None


# ---- 19. 남겨 둔 파일의 머리말에서 컴파일러 항목을 걷어낸다 ----

def _after_frontmatter(raw: bytes) -> bytes:
    return raw.split(b"\n---\n", 1)[1]


def test_kept_file_loses_the_summary_and_sources_of_the_removed_source(ws, capsys):
    _flagged_page_with_a_reworded_sentence(ws, extra="\n\n중요")
    wiki_file = read_wiki_file(_path(ws, "X"))
    write_wiki_file(_path(ws, "X"), {**wiki_file.frontmatter, "tags": ["내것"]}, wiki_file.body)
    before = _bytes(_path(ws, "X"))
    assert b"summary:" in before and b"a.txt" in before
    assert ws.compiler(FakeLLM([merged("# X")])).remove_source("a.txt") is True
    after = _bytes(_path(ws, "X"))
    assert _after_frontmatter(after) == _after_frontmatter(before)
    assert read_wiki_file(_path(ws, "X")).frontmatter == {"title": "X", "tags": ["내것"]}
    assert ws.db.get_document("X") is None


def test_kept_file_with_unreadable_frontmatter_is_left_exactly_as_it_is(ws):
    before = _page_with_broken_frontmatter(ws)
    os.remove(os.path.join(ws.raw_dir, "a.txt"))
    assert ws.compiler(FakeLLM([merged("# X")])).remove_source("a.txt") is True
    assert _bytes(_path(ws, "X")) == before


# ---- 20. 지워진 문서로 가는 링크: 손댄 적 없는 문서에서는 푼다 ----

def _a_and_a_page_linking_to_it(ws: Any, linking_body: str = f"# B\n\n{SB}\n\n[[A]] 참고. 그리고 [[A|A 문서]]도 본다.") -> None:
    ws.write("a.txt", "a")
    ws.write("b.txt", "b")
    assert ws.compiler(FakeLLM([plan(("A", SA)), merged(f"# A\n\n{SA}")])).compile_source("a.txt")
    assert ws.compiler(FakeLLM([plan(("B", SB)), merged(linking_body)])).compile_source("b.txt")
    assert "[[A]]" in read_wiki_file(_path(ws, "B")).body
    os.remove(os.path.join(ws.raw_dir, "a.txt"))


def _remove_a_and_unlink(ws: Any) -> list[str]:
    compiler = ws.compiler(FakeLLM([]))
    assert compiler.remove_source("a.txt") is True
    return compiler.unlink_removed_pages()


def test_link_to_a_deleted_page_is_unwrapped_in_an_untouched_page(ws):
    _a_and_a_page_linking_to_it(ws)
    llm = FakeLLM([])
    compiler = ws.compiler(llm)
    assert compiler.remove_source("a.txt") is True
    # 원본 하나를 처리한 시점에는 아직 풀지 않는다: 같은 실행의 다른 원본이 문서를 다시 만들 수 있다.
    assert "[[A]]" in read_wiki_file(_path(ws, "B")).body and ws.db.get_document("A")["is_placeholder"] == 1
    assert compiler.unlink_removed_pages() == ["B"]
    assert compiler.unlink_removed_pages() == []
    assert llm.calls == [] and not os.path.exists(_path(ws, "A"))
    body = read_wiki_file(_path(ws, "B")).body
    assert body == f"# B\n\n{SB}\n\nA 참고. 그리고 A 문서도 본다."
    row = ws.db.get_document("B")
    assert row["content"] == body and row["user_edited"] == 0
    assert ws.db.get_document("A") is None                       # 자리표시도 남지 않는다
    assert ws.db.conn.execute("SELECT COUNT(*) FROM links").fetchone()[0] == 0
    assert read_wiki_file(_path(ws, "B")).frontmatter["sources"] == ["b.txt"]


def test_link_inside_code_and_links_to_other_pages_are_left_alone(ws):
    ws.write("c.txt", "c")
    assert ws.compiler(FakeLLM([plan(("C", SC)), merged(f"# C\n\n{SC}")])).compile_source("c.txt")
    _a_and_a_page_linking_to_it(ws, f"# B\n\n{SB}\n\n[[A]] 와 [[C]] 참고.\n\n```\n[[A]]\n```\n\n`[[A]]`")
    assert _remove_a_and_unlink(ws) == ["B"]
    assert read_wiki_file(_path(ws, "B")).body == f"# B\n\n{SB}\n\nA 와 [[C]] 참고.\n\n```\n[[A]]\n```\n\n`[[A]]`"
    assert ws.db.conn.execute("SELECT COUNT(*) FROM links").fetchone()[0] == 1


def test_link_to_a_deleted_page_stays_in_a_page_the_user_edited(ws):
    _a_and_a_page_linking_to_it(ws)
    wiki_file = read_wiki_file(_path(ws, "B"))
    write_wiki_file(_path(ws, "B"), wiki_file.frontmatter, wiki_file.body + "\n\n내 메모")
    before = _bytes(_path(ws, "B"))
    assert _remove_a_and_unlink(ws) == []
    assert _bytes(_path(ws, "B")) == before
    assert ws.db.get_document("A")["is_placeholder"] == 1


@pytest.mark.parametrize("how", ["flag", "key", "broken"])
def test_link_to_a_deleted_page_stays_in_a_page_marked_as_touched(ws, how):
    _a_and_a_page_linking_to_it(ws)
    if how == "flag":
        with ws.db.transaction():
            ws.db.conn.execute("UPDATE documents SET user_edited = 1 WHERE title = 'B'")
    else:
        wiki_file = read_wiki_file(_path(ws, "B"))
        write_wiki_file(_path(ws, "B"), {**wiki_file.frontmatter, "tags": ["내것"]}, wiki_file.body)
        if how == "broken":
            with open(_path(ws, "B"), encoding="utf-8") as f:
                text = f.read()
            with open(_path(ws, "B"), "w", encoding="utf-8", newline="\n") as f:
                f.write(text.replace("---\n", "---\nx: [1, : bad\n", 1))
    before = _bytes(_path(ws, "B"))
    assert _remove_a_and_unlink(ws) == []
    assert _bytes(_path(ws, "B")) == before and ws.db.get_document("A")["is_placeholder"] == 1


def test_link_to_a_page_deleted_in_the_same_run_is_unwrapped_in_the_rewritten_page(ws):
    ws.write("a.txt", "a")
    llm = FakeLLM([plan(("A", SA), ("D", SB)), merged(f"# A\n\n{SA}"), merged(f"# D\n\n{SB} [[A]] 참고.")])
    assert ws.compiler(llm).compile_source("a.txt")
    assert "[[A]]" in read_wiki_file(_path(ws, "D")).body
    ws.write("a.txt", "a2")
    llm = FakeLLM([plan(("D", SC)), merged(f"# D\n\n{SC} [[A]] 참고.")])
    compiler = ws.compiler(llm)
    assert compiler.compile_source("a.txt") and compiler.unlink_removed_pages() == ["D"]
    assert read_wiki_file(_path(ws, "D")).body == f"# D\n\n{SC} A 참고."
    assert ws.db.get_document("A") is None and not os.path.exists(_path(ws, "A"))


def test_link_stays_when_the_page_is_deleted_only_to_be_rebuilt(ws):
    ws.write("a.txt", "a")
    ws.write("b.txt", "b")
    ws.write("c.txt", "c")
    assert ws.compiler(FakeLLM([plan(("X", SA)), merged(f"# X\n\n{SA}")])).compile_source("a.txt")
    assert ws.compiler(FakeLLM([plan(("X", SB)), merged(f"# X\n\n{SA}\n\n{SB}")])).compile_source("b.txt")
    assert ws.compiler(FakeLLM([plan(("C", SC)), merged(f"# C\n\n{SC} [[X]] 참고.")])).compile_source("c.txt")
    os.remove(os.path.join(ws.raw_dir, "a.txt"))
    before = _bytes(_path(ws, "C"))
    compiler = ws.compiler(FakeLLM([merged("# X")] * 3))
    assert compiler.remove_source("a.txt") is True and compiler.unlink_removed_pages() == []
    assert _bytes(_path(ws, "C")) == before                     # b.txt가 X를 다시 만들 것이므로 링크를 둔다


def test_link_survives_when_the_page_comes_back_in_the_same_run(ws):
    from compile import run
    from src.compiler.core import CompilerSettings

    _a_and_a_page_linking_to_it(ws)
    ws.write("a2.txt", "a")                                      # 원본 파일의 이름을 바꾼 경우
    before = _bytes(_path(ws, "B"))
    llm = FakeLLM([plan(("A", SA)), merged(f"# A\n\n{SA}")])
    assert run(ws.raw_dir, ws.wiki_dir, ws.db, llm, CompilerSettings()) == 0
    assert _bytes(_path(ws, "B")) == before and ws.db.get_document("A")["is_placeholder"] == 0
    assert ws.db.conn.execute("SELECT COUNT(*) FROM links").fetchone()[0] == 1


def test_run_unwraps_links_at_the_end_but_not_when_a_source_failed(ws):
    from compile import run
    from src.compiler.core import CompilerSettings

    _a_and_a_page_linking_to_it(ws)
    ws.write("c.txt", "c")
    before = _bytes(_path(ws, "B"))
    assert run(ws.raw_dir, ws.wiki_dir, ws.db, FakeLLM([RuntimeError("x")] * 3), CompilerSettings()) == 1
    assert _bytes(_path(ws, "B")) == before                     # 실패한 원본이 그 문서를 다시 만들 수도 있다
    os.remove(os.path.join(ws.raw_dir, "c.txt"))
    assert run(ws.raw_dir, ws.wiki_dir, ws.db, FakeLLM([]), CompilerSettings()) == 0
    assert _bytes(_path(ws, "B")) == before                     # 다음 실행으로 넘어가면 풀지 않는다(미작성으로 남음)


def test_run_unwraps_links_at_the_end_of_a_clean_run(ws):
    from compile import run
    from src.compiler.core import CompilerSettings

    _a_and_a_page_linking_to_it(ws)
    assert run(ws.raw_dir, ws.wiki_dir, ws.db, FakeLLM([]), CompilerSettings()) == 0
    assert "[[A]]" not in read_wiki_file(_path(ws, "B")).body and ws.db.get_document("A") is None
    with open(os.path.join(ws.wiki_dir, "INDEX.md"), encoding="utf-8") as f:
        assert "[[A]]" not in f.read()


def test_page_edited_while_links_are_being_unwrapped_is_left_alone(ws, monkeypatch, capsys):
    from src.compiler import core

    _a_and_a_page_linking_to_it(ws)
    compiler = ws.compiler(FakeLLM([]))
    assert compiler.remove_source("a.txt") is True
    original = core.rewrite_links

    def edit_then_rewrite(body, *args, **kwargs):
        with open(_path(ws, "B"), "a", encoding="utf-8", newline="\n") as f:
            f.write("\n방금 쓴 메모\n")
        return original(body, *args, **kwargs)

    monkeypatch.setattr(core, "rewrite_links", edit_then_rewrite)
    assert compiler.unlink_removed_pages() == []
    text = _bytes(_path(ws, "B")).decode("utf-8")
    assert "[[A]]" in text and "방금 쓴 메모" in text
    assert "[[A]]" in ws.db.get_document("B")["content"] and ws.db.get_document("A")["is_placeholder"] == 1
    assert "B" in capsys.readouterr().err


def test_kept_file_is_cleaned_before_any_other_file_is_removed(ws, monkeypatch):
    from src.compiler import core

    ws.write("a.txt", "a")
    llm = FakeLLM([plan(("K", SA), ("Z", SB)), merged(f"# K\n\n{SA}"), merged(f"# Z\n\n{SB}")])
    assert ws.compiler(llm).compile_source("a.txt")
    wiki_file = read_wiki_file(_path(ws, "K"))
    write_wiki_file(_path(ws, "K"), wiki_file.frontmatter, wiki_file.body + "\n\n내 메모")
    os.remove(os.path.join(ws.raw_dir, "a.txt"))

    def fail(path):
        raise PermissionError("파일이 열려 있음")

    monkeypatch.setattr(core, "strip_compiler_keys", fail)
    assert ws.compiler(FakeLLM([merged("# K")])).remove_source("a.txt") is False
    assert os.path.exists(_path(ws, "Z")) and ws.db.get_document("Z") is not None   # 아무것도 지워지지 않았다


# ---- 21. 링크 정리의 부분 실패, 다음 실행으로 넘긴 원본 ----

def test_failed_write_while_unwrapping_leaves_that_page_consistent_and_does_the_others(ws, monkeypatch, capsys):
    from src.compiler import core

    ws.write("c.txt", "c")
    _a_and_a_page_linking_to_it(ws)
    assert ws.compiler(FakeLLM([plan(("C", SC)), merged(f"# C\n\n{SC}\n\n[[A]] 도 본다.")])).compile_source("c.txt")
    compiler = ws.compiler(FakeLLM([]))
    assert compiler.remove_source("a.txt") is True
    before_c = _bytes(_path(ws, "C"))
    original = core.write_wiki_file

    def fail_for_c(path, frontmatter, body):
        if os.path.basename(path) == "C.md":
            raise PermissionError("파일이 열려 있음")
        original(path, frontmatter, body)

    monkeypatch.setattr(core, "write_wiki_file", fail_for_c)
    capsys.readouterr()
    assert compiler.unlink_removed_pages() == ["B"]
    assert "[[A]]" not in read_wiki_file(_path(ws, "B")).body
    assert ws.db.get_document("B")["content"] == read_wiki_file(_path(ws, "B")).body
    assert _bytes(_path(ws, "C")) == before_c and "[[A]]" in ws.db.get_document("C")["content"]
    placeholder = ws.db.get_document("A")
    assert placeholder["is_placeholder"] == 1
    assert [b["title"] for b in ws.db.get_backlinks(placeholder["id"])] == ["C"]
    err = capsys.readouterr().err
    assert "C" in err and "미작성" in err


def test_links_are_not_unwrapped_in_a_run_that_requeued_a_source(ws, capsys):
    from compile import run
    from src.compiler.core import CompilerSettings

    for name in ("a.txt", "b.txt", "d.txt"):
        ws.write(name, name)
    assert ws.compiler(FakeLLM([plan(("X", SA), ("Y", SC)), merged(f"# X\n\n{SA}"), merged(f"# Y\n\n{SC}")])).compile_source("a.txt")
    assert ws.compiler(FakeLLM([plan(("X", SB)), merged(f"# X\n\n{SA}\n\n{SB}")])).compile_source("b.txt")
    assert ws.compiler(FakeLLM([plan(("D", LONG)), merged(f"# D\n\n{LONG}\n\n[[Y]] 참고.")])).compile_source("d.txt")
    before = _bytes(_path(ws, "D"))
    ws.write("a.txt", "a2")                 # 이번에는 Y를 계획하지 않고, X 병합은 B의 문장을 계속 잃는다
    llm = FakeLLM([plan(("X", SA2))] + [merged(f"# X\n\n{SA2}")] * 3)
    assert run(ws.raw_dir, ws.wiki_dir, ws.db, llm, CompilerSettings()) == 0
    assert ws.db.get_source_hash("a.txt") == ""                  # 다음 실행에서 다시 컴파일된다(Y를 다시 계획할 수 있다)
    assert _bytes(_path(ws, "D")) == before and ws.db.get_document("Y")["is_placeholder"] == 1


def test_kept_file_is_cleaned_before_merged_files_are_written(ws, monkeypatch):
    from src.compiler import core

    ws.write("a.txt", "a")
    ws.write("b.txt", "b")
    llm = FakeLLM([plan(("K", SA), ("X", SC)), merged(f"# K\n\n{SA}"), merged(f"# X\n\n{SC}")])
    assert ws.compiler(llm).compile_source("a.txt")
    assert ws.compiler(FakeLLM([plan(("X", SB)), merged(f"# X\n\n{SC}\n\n{SB}")])).compile_source("b.txt")
    wiki_file = read_wiki_file(_path(ws, "K"))
    write_wiki_file(_path(ws, "K"), wiki_file.frontmatter, wiki_file.body + "\n\n내 메모")
    os.remove(os.path.join(ws.raw_dir, "a.txt"))
    before_x = _bytes(_path(ws, "X"))

    def fail(path):
        raise PermissionError("파일이 열려 있음")

    monkeypatch.setattr(core, "strip_compiler_keys", fail)
    llm = FakeLLM([merged("# K"), merged(f"# X\n\n{SB}")])
    assert ws.compiler(llm).remove_source("a.txt") is False
    assert llm.count("wiki_merge") == 2 and _bytes(_path(ws, "X")) == before_x
