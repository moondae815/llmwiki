"""프롬프트·응답 규격 테스트."""
import pytest
from pydantic import ValidationError

from src.compiler.prompts import (
    MergeResult,
    PlanResult,
    build_cross_check_prompt,
    build_merge_prompt,
    build_plan_prompt,
)


def test_plan_prompt_contains_inputs():
    system, user = build_plan_prompt(
        "SOURCE_TEXT",
        [{"title": "RAG", "summary": "요약", "is_placeholder": 0},
         {"title": "Tool_Use", "summary": None, "is_placeholder": 1}],
        ["RAG"], 8)
    assert "SOURCE_TEXT" in user and "RAG" in user and "Tool_Use" in user and "8" in system
    assert '"documents"' in system


def test_merge_prompt_sections_present_only_when_given():
    _, user = build_merge_prompt("A", "CUR_BODY", "OLD_PART", "NEW_PART", "REASON")
    assert all(s in user for s in ["CUR_BODY", "OLD_PART", "NEW_PART", "REASON"])
    _, user = build_merge_prompt("A", None, None, "NEW_PART", None)
    assert "NEW_PART" in user and "None" not in user


def test_merge_prompt_has_language_rule():
    system, _ = build_merge_prompt("A", "CUR_BODY", None, "NEW_PART", None)
    assert "언어로 작성합니다" in system


def test_models_forbid_extra_and_require_all_fields():
    with pytest.raises(ValidationError):
        MergeResult.model_validate({"body": "b", "summary": "s", "conflict_detected": False})
    with pytest.raises(ValidationError):
        PlanResult.model_validate({"documents": [], "x": 1})
    assert PlanResult.model_json_schema()["additionalProperties"] is False


def _link_section(user: str) -> str:
    """user 프롬프트에서 링크 대상 제목 섹션만 잘라 낸다(없으면 빈 문자열)."""
    header = "## 링크할 수 있는 다른 문서 제목"
    if header not in user:
        return ""
    return user.split(header, 1)[1].split("\n## ", 1)[0]


def test_merge_prompt_lists_link_titles() -> None:
    _, user = build_merge_prompt("A", "CUR_BODY", None, "NEW_PART", None, ["임베딩", "벡터_데이터베이스"])
    section = _link_section(user)
    assert "- 임베딩" in section and "- 벡터_데이터베이스" in section
    assert user.index("## 링크할 수 있는 다른 문서 제목") < user.index("## 현재 본문")


def test_merge_prompt_omits_link_section_without_titles() -> None:
    for titles in (None, []):
        _, user = build_merge_prompt("A", "CUR_BODY", None, "NEW_PART", None, titles)
        assert "링크할 수 있는 다른 문서 제목" not in user


def test_merge_prompt_rules_cover_links_summary_and_structure() -> None:
    system, _ = build_merge_prompt("A", None, None, "NEW_PART", None, ["B"])
    assert "[[제목]]" in system and "링크할 수 있는 다른 문서 제목" in system
    assert "편집 작업" in system          # 요약은 문서 내용을 설명하고 편집 작업을 설명하지 않는다
    assert "소제목" in system and "목록" in system   # 구조를 문단 하나로 합치지 않는다


def test_merge_prompt_asks_for_labelled_links_that_keep_the_wording() -> None:
    system, _ = build_merge_prompt("A", None, None, "NEW_PART", None, ["B"])
    assert "[[제목|표현]]" in system      # 문장의 표현을 제목으로 바꾸지 않고 표시 글자로 남긴다
    assert "바꾸지 않습니다" in system


def test_plan_prompt_asks_to_keep_source_structure_in_content() -> None:
    system, _ = build_plan_prompt("SRC", [], [], 8)
    assert "소제목" in system and "목록" in system and "줄바꿈" in system


def test_plan_prompt_asks_for_standalone_topics_not_one_document_per_heading() -> None:
    system, _ = build_plan_prompt("SRC", [], [], 8)
    assert "소제목마다 문서를 만들지" in system
    assert "'구성'" in system and "'개요'" in system   # 혼자서는 뜻이 통하지 않는 제목 금지
    assert "문서 제목과 같은 소제목" in system


def test_plan_prompt_gives_existing_catalog_documents_priority_over_keeping_sections_together() -> None:
    # 같은 주제의 주장이 한 문서에 모여야 모순을 찾을 수 있다.
    system, _ = build_plan_prompt("SRC", [], [], 8)
    assert "우선" in system and "하위 소제목이더라도" in system


def test_merge_prompt_says_other_sources_sentences_are_not_rewritten() -> None:
    """다른 원본의 서술은 새 내용과 모순되어도 바꿔 쓰지 않는다는 규칙이 있다."""
    system, _ = build_merge_prompt("A", "CUR", None, "NEW", None, None, ["OTHER"])
    assert "바꿔 쓰지 말고" in system and "그대로 둔 채" in system


def test_merge_prompt_forbids_links_from_merely_related_words() -> None:
    """표현이 그 문서의 주제 자체가 아니면(단지 관련된 낱말이면) 링크하지 않는다는 규칙이 있다."""
    system, _ = build_merge_prompt("A", None, None, "NEW_PART", None, ["B"])
    assert "주제 자체" in system
    assert "관련" in system and "링크하지 않습니다" in system
    assert "[[LLM_위키_패턴|언어 모델]]" in system   # 잘못된 링크의 예


def test_merge_prompt_says_same_subheadings_are_merged() -> None:
    """현재 본문에 이미 있는 소제목은 되풀이하지 않고 그 아래에 내용을 넣는다는 규칙이 있다."""
    system, _ = build_merge_prompt("A", "CUR", None, "NEW", None)
    assert "같은 소제목" in system and "두 번" in system


def test_cross_check_prompt_contains_both_documents_and_rules():
    system, user = build_cross_check_prompt("A", "# A\n\n가", "B", "# B\n\n나")
    assert "## 문서 A: A" in user and "## 문서 B: B" in user and "가" in user and "나" in user
    assert "quote_a" in system and "그대로" in system and "빈" in system
