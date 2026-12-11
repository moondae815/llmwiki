"""프롬프트·응답 규격 테스트."""
import pytest
from pydantic import ValidationError

from src.compiler.prompts import MergeResult, PlanResult, build_merge_prompt, build_plan_prompt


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
