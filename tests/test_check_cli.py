"""check.py CLI: 요약·모순 목록 출력, 종료 코드, DB 파일 없음 처리 테스트."""
import os
import sys

import pytest

import check
from check import run
from conftest import (
    BAD, HIT, QA, FakeLLM, _ab, _chain, cross,
)
from src.compiler.core import CompilerSettings


class _StatusError(Exception):
    def __init__(self, status_code: int) -> None:
        super().__init__(f"Error code: {status_code}")
        self.status_code = status_code


def _run(ws, llm, **kwargs) -> int:
    return run(ws.wiki_dir, ws.db, llm, CompilerSettings(**kwargs))


def test_run_prints_summary_and_conflicts_and_returns_zero(ws, capsys):
    _ab(ws)
    assert _run(ws, FakeLLM([HIT])) == 0
    out = capsys.readouterr().out
    assert "완료: 비교 1쌍, 건너뜀(변경 없음) 0쌍, 실패 0쌍" in out
    assert "=== 문서 사이의 모순 1건 ===" in out
    assert "- A ↔ B" in out
    assert f'  A: "{QA}"' in out
    assert "  이유: 범위가 다르다" in out
    assert "처리 안 함" not in out
    assert "LLM 호출 1회" in out


def test_run_without_conflicts_says_so(ws, capsys):
    _ab(ws)
    assert _run(ws, FakeLLM([cross()])) == 0
    out = capsys.readouterr().out
    assert "문서 사이의 모순이 없습니다." in out and "===" not in out


def test_second_run_lists_cached_conflicts(ws, capsys):
    _ab(ws)
    _run(ws, FakeLLM([HIT]))
    capsys.readouterr()
    llm = FakeLLM([])
    assert _run(ws, llm) == 0
    out = capsys.readouterr().out
    assert llm.calls == []
    assert "건너뜀(변경 없음) 1쌍" in out and "=== 문서 사이의 모순 1건 ===" in out and "- A ↔ B" in out


def test_run_returns_one_when_a_pair_failed(ws, capsys):
    _ab(ws)
    assert _run(ws, FakeLLM([BAD]), max_retries=0) == 1
    captured = capsys.readouterr()
    assert "실패 1쌍" in captured.out and "문서 사이의 모순이 없습니다." in captured.out
    assert "중단" not in captured.err


def test_run_abort_prints_notice_and_unprocessed_count(ws, capsys):
    _chain(ws)
    assert _run(ws, FakeLLM([HIT, _StatusError(401)])) == 1
    captured = capsys.readouterr()
    assert "중단:" in captured.err and "남은 쌍 1개" in captured.err and "401" in captured.err
    assert "처리 안 함 1쌍" in captured.out
    assert "=== 문서 사이의 모순 1건 ===" in captured.out


def test_main_refuses_a_missing_database(tmp_path, monkeypatch, capsys):
    db_path = tmp_path / "no_such_dir" / "wiki.db"
    monkeypatch.setattr(sys, "argv", ["check.py", "--db-path", str(db_path), "--wiki-dir", str(tmp_path)])
    with pytest.raises(SystemExit) as exit_info:
        check.main()
    assert exit_info.value.code == 1
    assert "데이터베이스 파일이 없습니다" in capsys.readouterr().err
    assert not db_path.exists() and not db_path.parent.exists()
