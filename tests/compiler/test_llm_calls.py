"""LLMCaller 테스트: 호출 규칙(재시도, 거부 이유 덧붙이기, 입력 한도, 치명적 HTTP 상태)."""
from typing import Any

import pytest
from pydantic import BaseModel

from conftest import FakeLLM
from src.compiler.llm_calls import InvalidResponse, LLMCaller, SourceCompileError


class _R(BaseModel):
    value: int


class _HttpError(Exception):
    """status_code 속성을 가진 통신 오류 흉내."""

    def __init__(self, status_code: int) -> None:
        super().__init__(f"status {status_code}")
        self.status_code = status_code


def _call(caller: LLMCaller, check: Any = lambda r: r.value) -> Any:
    return caller.call("테스트", "sys", "usr", _R, "r_schema", check)


def test_call_returns_checked_value_and_counts() -> None:
    llm = FakeLLM([{"value": 1}])
    caller = LLMCaller(llm, 1000, 2)
    assert _call(caller) == 1
    assert caller.stats.calls == 1
    assert caller.stats.attempts == 1
    assert caller.stats.recovered == 0
    assert caller.aborted is None


def test_call_appends_rejection_reason_to_next_attempt() -> None:
    llm = FakeLLM([{"value": 1}, {"value": 2}])
    caller = LLMCaller(llm, 1000, 2)

    def check(r: _R) -> int:
        if r.value == 1:
            raise InvalidResponse("고유한-거부-사유", kind="분류")
        return r.value

    assert _call(caller, check) == 2
    assert "이전 응답이 거부된 이유" not in llm.calls[0]["user"]
    assert "이전 응답이 거부된 이유" in llm.calls[1]["user"]
    assert "고유한-거부-사유" in llm.calls[1]["user"]
    assert caller.stats.recovered == 1
    assert caller.stats.rejections == {"분류": 1}


def test_call_over_input_limit_is_not_sent() -> None:
    llm = FakeLLM([{"value": 1}])
    caller = LLMCaller(llm, 10, 2)
    with pytest.raises(SourceCompileError):
        caller.call("테스트", "s" * 6, "u" * 6, _R, "r_schema", lambda r: r.value)
    assert llm.calls == []
    assert caller.stats.rejections["입력 한도 초과"] == 1
    assert caller.stats.failed == 1


def test_fatal_status_aborts_and_later_calls_are_not_sent() -> None:
    llm = FakeLLM([_HttpError(401), {"value": 1}])
    caller = LLMCaller(llm, 1000, 2)
    with pytest.raises(SourceCompileError):
        _call(caller)
    assert caller.aborted is not None and "HTTP 401" in caller.aborted
    assert caller.stats.attempts == 1
    with pytest.raises(SourceCompileError):
        _call(caller)
    assert len(llm.calls) == 1


def test_all_attempts_fail() -> None:
    llm = FakeLLM([RuntimeError("a"), RuntimeError("b"), RuntimeError("c")])
    caller = LLMCaller(llm, 1000, 2)
    with pytest.raises(SourceCompileError) as info:
        _call(caller)
    assert len(info.value.errors) == 3
    assert caller.stats.failed == 1
    assert caller.stats.attempts == 3


def test_core_still_exports_the_moved_names(tmp_path: Any) -> None:
    from src.compiler.core import (
        FATAL_STATUS_CODES,
        CompileStats,
        JsonLLM,
        KnowledgeCompiler,
        SourceCompileError as CoreError,
        _InvalidResponse,
    )
    from src.compiler.database import WikiDatabase

    assert CoreError is SourceCompileError
    assert _InvalidResponse is InvalidResponse
    assert JsonLLM is not None and 401 in FATAL_STATUS_CODES
    db = WikiDatabase(str(tmp_path / "w.db"))
    try:
        compiler = KnowledgeCompiler(str(tmp_path / "raw"), str(tmp_path / "wiki"), db, FakeLLM([]))
        assert isinstance(compiler.stats, CompileStats)
        assert compiler.aborted is None
    finally:
        db.close()
