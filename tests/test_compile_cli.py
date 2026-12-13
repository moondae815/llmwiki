"""compile.py CLI: 실행 순서, INDEX 1회 생성, 전체 삭제 방지 테스트."""
import os

import pytest

from compile import run
from conftest import FakeLLM, merged, plan
from src.compiler.core import CompilerSettings


def _index(ws) -> str:
    with open(os.path.join(ws.wiki_dir, "INDEX.md"), encoding="utf-8") as f:
        return f.read()


def _compile_ab(ws) -> None:
    ws.write("a.txt", "A")
    ws.write("b.txt", "B")
    llm = FakeLLM([plan(("A", "a")), merged("# A\n\na"), plan(("B", "b")), merged("# B\n\nb")])
    assert run(ws.raw_dir, ws.wiki_dir, ws.db, llm, CompilerSettings()) == 0


def test_run_no_changes_returns_zero(ws):
    assert run(ws.raw_dir, ws.wiki_dir, ws.db, FakeLLM([]), CompilerSettings()) == 0


def test_run_compiles_then_writes_index_once(ws):
    _compile_ab(ws)
    assert "- [[A]] : 요약" in _index(ws)
    assert run(ws.raw_dir, ws.wiki_dir, ws.db, FakeLLM([]), CompilerSettings()) == 0  # 재실행: LLM 호출 없음


def test_run_processes_deletions_before_changes(ws):
    ws.write("a.txt", "A")
    ws.write("c.txt", "C")  # 남아 있는 원본이 있어야 전체 삭제 방지 장치가 작동하지 않는다
    llm0 = FakeLLM([plan(("A", "a")), merged("# A\n\na"), plan(("C", "c")), merged("# C\n\nc")])
    assert run(ws.raw_dir, ws.wiki_dir, ws.db, llm0, CompilerSettings()) == 0
    assert os.path.exists(os.path.join(ws.wiki_dir, "A.md"))
    os.remove(os.path.join(ws.raw_dir, "a.txt"))
    ws.write("b.txt", "B")
    llm = FakeLLM([plan(("B", "b")), merged("# B\n\nb")])
    assert run(ws.raw_dir, ws.wiki_dir, ws.db, llm, CompilerSettings()) == 0
    assert not os.path.exists(os.path.join(ws.wiki_dir, "A.md"))
    assert os.path.exists(os.path.join(ws.wiki_dir, "B.md"))
    index = _index(ws)
    assert "[[A]]" not in index and "[[B]]" in index


def test_run_continues_after_failure_and_returns_one(ws, capsys):
    ws.write("a.txt", "A")
    ws.write("b.txt", "B")
    llm = FakeLLM([RuntimeError("x")] * 3 + [plan(("B", "b")), merged("# B\n\nb")])
    assert run(ws.raw_dir, ws.wiki_dir, ws.db, llm, CompilerSettings()) == 1
    assert os.path.exists(os.path.join(ws.wiki_dir, "B.md")) and "a.txt" in capsys.readouterr().err
    assert "[[B]]" in _index(ws)  # 실패가 있어도 INDEX는 갱신된다


def test_run_refuses_to_delete_everything(ws, tmp_path, capsys):
    _compile_ab(ws)
    empty = tmp_path / "wrong"
    empty.mkdir()
    llm = FakeLLM([])
    assert run(str(empty), ws.wiki_dir, ws.db, llm, CompilerSettings()) == 2
    assert "--allow-delete-all" in capsys.readouterr().err
    assert ws.db.list_source_paths() == ["a.txt", "b.txt"] and os.path.exists(os.path.join(ws.wiki_dir, "A.md"))
    # 없는 폴더는 전체 삭제 방지 장치보다 먼저 오류(1)로 중단된다
    assert run(str(tmp_path / "does_not_exist"), ws.wiki_dir, ws.db, llm, CompilerSettings()) == 1
    assert run(str(empty), ws.wiki_dir, ws.db, llm, CompilerSettings(), allow_delete_all=True) == 0
    assert ws.db.list_source_paths() == []
    assert not os.path.exists(os.path.join(ws.wiki_dir, "A.md"))


@pytest.mark.parametrize("allow_delete_all", [False, True])
def test_missing_raw_dir_is_an_error(ws, tmp_path, capsys, allow_delete_all):
    _compile_ab(ws)
    paths = [os.path.join(ws.wiki_dir, name) for name in ("A.md", "B.md", "INDEX.md")]
    before = [open(p, "rb").read() for p in paths]
    missing = str(tmp_path / "no_such_dir")
    capsys.readouterr()
    llm = FakeLLM([])
    assert run(missing, ws.wiki_dir, ws.db, llm, CompilerSettings(), allow_delete_all) == 1
    err = capsys.readouterr().err
    assert missing in err and "없습니다" in err
    assert ws.db.list_source_paths() == ["a.txt", "b.txt"] and llm.calls == []
    assert [open(p, "rb").read() for p in paths] == before


def test_raw_path_that_is_a_file_is_an_error(ws, tmp_path):
    not_dir = tmp_path / "file.txt"
    not_dir.write_text("x", encoding="utf-8")
    assert run(str(not_dir), ws.wiki_dir, ws.db, FakeLLM([]), CompilerSettings()) == 1


def test_no_changes_still_rewrites_index(ws):
    _compile_ab(ws)
    index_path = os.path.join(ws.wiki_dir, "INDEX.md")
    with open(index_path, "w", encoding="utf-8") as f:
        f.write("stale\n")
    assert run(ws.raw_dir, ws.wiki_dir, ws.db, FakeLLM([]), CompilerSettings()) == 0
    assert "- [[A]] : 요약" in _index(ws) and "stale" not in _index(ws)


def test_partial_deletion_is_allowed(ws):
    _compile_ab(ws)
    os.remove(os.path.join(ws.raw_dir, "a.txt"))
    assert run(ws.raw_dir, ws.wiki_dir, ws.db, FakeLLM([]), CompilerSettings()) == 0
    assert ws.db.list_source_paths() == ["b.txt"]
    assert not os.path.exists(os.path.join(ws.wiki_dir, "A.md"))


def _foreign_dir(tmp_path) -> str:
    other = tmp_path / "other_dir"
    other.mkdir()
    (other / "other.txt").write_text("X", encoding="utf-8")
    return str(other)


def test_run_refuses_delete_all_even_with_new_files(ws, tmp_path, capsys):
    _compile_ab(ws)
    paths = [os.path.join(ws.wiki_dir, f"{t}.md") for t in ("A", "B")]
    before = [open(p, "rb").read() for p in paths]
    llm = FakeLLM([])
    capsys.readouterr()
    assert run(_foreign_dir(tmp_path), ws.wiki_dir, ws.db, llm, CompilerSettings()) == 2
    err = capsys.readouterr().err
    assert "--allow-delete-all" in err and "1개" in err
    assert ws.db.list_source_paths() == ["a.txt", "b.txt"]
    assert [open(p, "rb").read() for p in paths] == before
    assert llm.calls == []


def test_run_allow_delete_all_replaces_with_new_files(ws, tmp_path):
    _compile_ab(ws)
    llm = FakeLLM([plan(("X", "x")), merged("# X\n\nx")])
    assert run(_foreign_dir(tmp_path), ws.wiki_dir, ws.db, llm, CompilerSettings(), allow_delete_all=True) == 0
    assert ws.db.list_source_paths() == ["other.txt"]
    assert not os.path.exists(os.path.join(ws.wiki_dir, "A.md"))
    assert not os.path.exists(os.path.join(ws.wiki_dir, "B.md"))
    assert os.path.exists(os.path.join(ws.wiki_dir, "X.md"))


def test_run_prints_llm_statistics_and_untracked_files(ws, capsys):
    with open(os.path.join(ws.wiki_dir, "남은_문서.md"), "w", encoding="utf-8") as f:
        f.write("# 남은 문서\n\n글")
    ws.write("a.txt", "A")
    llm = FakeLLM([plan(("A", "a")), {"wrong": 1}, merged("# A\n\na")])
    assert run(ws.raw_dir, ws.wiki_dir, ws.db, llm, CompilerSettings()) == 0
    out = capsys.readouterr()
    assert "LLM 호출 2회" in out.out and "규격 불일치 1회" in out.out
    assert "남은_문서.md" in out.err and "추적하지 않는" in out.err


def test_run_without_changes_still_reports_untracked_files(ws, capsys):
    with open(os.path.join(ws.wiki_dir, "남은_문서.md"), "w", encoding="utf-8") as f:
        f.write("# 남은 문서\n\n글")
    assert run(ws.raw_dir, ws.wiki_dir, ws.db, FakeLLM([]), CompilerSettings()) == 0
    assert "남은_문서.md" in capsys.readouterr().err


class _StatusError(Exception):
    def __init__(self, status_code: int) -> None:
        super().__init__(f"Error code: {status_code}")
        self.status_code = status_code


def test_run_stops_at_an_account_error_and_skips_the_rest(ws, capsys):
    for name in ("a.txt", "b.txt", "c.txt"):
        ws.write(name, name)
    llm = FakeLLM([_StatusError(402)])
    assert run(ws.raw_dir, ws.wiki_dir, ws.db, llm, CompilerSettings()) == 1
    captured = capsys.readouterr()
    assert len(llm.calls) == 1
    assert "중단" in captured.err and "남은 원본 2개" in captured.err
    assert all(name in captured.err for name in ("a.txt", "b.txt", "c.txt"))
    assert "컴파일: b.txt" not in captured.out
    assert os.path.exists(os.path.join(ws.wiki_dir, "INDEX.md"))


def test_run_stops_at_an_account_error_while_handling_a_deleted_source(ws, capsys):
    ws.write("a.txt", "A")
    ws.write("b.txt", "B")
    llm0 = FakeLLM([plan(("X", "가나다라 마바사아.")), merged("# X\n\n가나다라 마바사아."),
                    plan(("X", "자차카타 파하.")), merged("# X\n\n가나다라 마바사아.\n\n자차카타 파하.")])
    assert run(ws.raw_dir, ws.wiki_dir, ws.db, llm0, CompilerSettings()) == 0
    os.remove(os.path.join(ws.raw_dir, "a.txt"))
    ws.write("c.txt", "C")
    llm = FakeLLM([_StatusError(401)])
    assert run(ws.raw_dir, ws.wiki_dir, ws.db, llm, CompilerSettings()) == 1
    captured = capsys.readouterr()
    assert len(llm.calls) == 1 and "컴파일: c.txt" not in captured.out and "c.txt" in captured.err
