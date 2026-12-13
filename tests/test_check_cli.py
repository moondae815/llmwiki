"""check.py CLI: 요약·모순 목록 출력, 종료 코드, DB 파일 없음 처리 테스트."""
import io
import os
import sys

import pytest

import check
from check import run
from conftest import (
    BAD, HIT, QA, FakeLLM, _ab, _chain, _doc, _path, cross,
)
from src.compiler.core import CompilerSettings
from src.compiler.wiki_files import body_fingerprint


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
    assert "실패 1쌍" in captured.out
    assert "확인된 모순은 없지만, 비교하지 못한 문서나 쌍이 있습니다." in captured.out
    assert "문서 사이의 모순이 없습니다." not in captured.out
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


def _main(monkeypatch, db_path, wiki_dir, llm=None) -> int:
    monkeypatch.setattr(sys, "argv", [
        "check.py", "--db-path", str(db_path), "--wiki-dir", str(wiki_dir),
        "--config", os.path.join(str(wiki_dir), "no_such_settings.yaml"),
    ])
    monkeypatch.setattr(check, "LLMClient", lambda config_path: llm if llm is not None else FakeLLM([]))
    with pytest.raises(SystemExit) as exit_info:
        check.main()
    return exit_info.value.code


def test_run_returns_one_and_says_so_when_a_page_is_unreadable(ws, capsys):
    _ab(ws)
    os.remove(_path(ws, "B"))
    assert _run(ws, FakeLLM([])) == 1
    captured = capsys.readouterr()
    assert "확인된 모순은 없지만, 비교하지 못한 문서나 쌍이 있습니다." in captured.out
    assert "문서 사이의 모순이 없습니다." not in captured.out


def test_run_refuses_a_missing_wiki_folder_and_keeps_results(ws, tmp_path, capsys):
    _ab(ws)
    _run(ws, FakeLLM([HIT]))
    capsys.readouterr()
    missing = str(tmp_path / "wrong_wiki")
    llm = FakeLLM([])
    assert run(missing, ws.db, llm, CompilerSettings()) == 1
    captured = capsys.readouterr()
    assert captured.err.strip() == f"오류: 위키 폴더가 없습니다: '{missing}'. 아무것도 변경하지 않았습니다."
    assert captured.out == "" and llm.calls == []
    assert len(ws.db.list_cross_checks()) == 1


def test_run_recheck_reaches_the_checker(ws, capsys):
    _ab(ws)
    _run(ws, FakeLLM([HIT]))
    llm = FakeLLM([cross()])
    assert run(ws.wiki_dir, ws.db, llm, CompilerSettings(), recheck=True) == 0
    assert len(llm.calls) == 1
    assert "비교 1쌍" in capsys.readouterr().out


def test_all_printed_text_is_cp949_safe(ws, tmp_path, capsys):
    _chain(ws)
    _run(ws, FakeLLM([HIT, BAD, BAD, BAD, _StatusError(401)]))      # 모순, 실패, 중단
    _run(ws, FakeLLM([]))                                          # 건너뜀 1쌍, 나머지는 응답이 없어 실패
    os.remove(_path(ws, "D"))
    _run(ws, FakeLLM([cross()]), max_input_chars=10)               # 읽을 수 없는 문서, 입력 한도
    run(str(tmp_path / "wrong_wiki"), ws.db, FakeLLM([]), CompilerSettings())
    captured = capsys.readouterr()
    text = captured.out + captured.err
    assert "비교 1/3" in text and "중단:" in text and "위키 폴더가 없습니다" in text
    text.encode("cp949")


def test_main_writes_unencodable_text_to_a_cp949_stream(ws, tmp_path, monkeypatch):
    qa, qb = "청크는 200 토큰 — 확인 ✓", "청크는 900 토큰 — 확인 ✓"
    a = _doc(ws, "A", f"# A\n\n{qa}")
    b = _doc(ws, "B", f"# B\n\n{qb}", links=("A",))
    ws.db.save_cross_check(a, b, body_fingerprint(f"# A\n\n{qa}"), body_fingerprint(f"# B\n\n{qb}"),
                           [{"quote_a": qa, "quote_b": qb, "reason": "값이 다르다 — ✓"}])
    out_bytes, err_bytes = io.BytesIO(), io.BytesIO()
    out = io.TextIOWrapper(out_bytes, encoding="cp949")
    err = io.TextIOWrapper(err_bytes, encoding="cp949")
    monkeypatch.setattr(sys, "stdout", out)
    monkeypatch.setattr(sys, "stderr", err)
    code = _main(monkeypatch, ws.db.db_path, ws.wiki_dir)
    out.flush()
    assert code == 0
    data = out_bytes.getvalue()
    assert b"\\u2014" in data and b"\\u2713" in data
    assert "문서 사이의 모순 1건".encode("cp949") in data


def test_main_refuses_a_missing_wiki_folder_without_creating_it(ws, tmp_path, monkeypatch, capsys):
    missing = tmp_path / "wrong_wiki"
    assert _main(monkeypatch, ws.db.db_path, missing) == 1
    assert "위키 폴더가 없습니다" in capsys.readouterr().err
    assert not missing.exists()


def test_main_with_a_missing_wiki_folder_does_not_upgrade_the_database(tmp_path, monkeypatch, capsys):
    import sqlite3

    from src.compiler.database import WikiDatabase

    db_path = tmp_path / "wiki.db"
    WikiDatabase(str(db_path)).close()
    conn = sqlite3.connect(db_path)  # 스키마 v3 모양으로 되돌린다
    conn.execute("DROP TABLE cross_checks")
    conn.execute("PRAGMA user_version = 3")
    conn.commit()
    conn.close()
    before = db_path.read_bytes()
    assert _main(monkeypatch, db_path, tmp_path / "wrong_wiki") == 1
    assert "아무것도 변경하지 않았습니다" in capsys.readouterr().err
    assert db_path.read_bytes() == before


def test_main_treats_an_empty_file_as_a_missing_database(tmp_path, monkeypatch, capsys):
    db_path = tmp_path / "empty.db"
    db_path.write_bytes(b"")
    assert _main(monkeypatch, db_path, tmp_path) == 1
    assert "데이터베이스 파일이 없습니다" in capsys.readouterr().err
    assert db_path.read_bytes() == b""


def test_main_reports_a_file_that_is_not_a_database(tmp_path, monkeypatch, capsys):
    db_path = tmp_path / "not.db"
    db_path.write_bytes(b"this is not an sqlite database, just some text " * 20)
    assert _main(monkeypatch, db_path, tmp_path) == 1
    err = capsys.readouterr().err
    assert err.startswith("데이터베이스 오류: ") and "Traceback" not in err
