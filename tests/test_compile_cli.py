"""compile.py CLI: 실행 순서, INDEX 1회 생성, 전체 삭제 방지 테스트."""
import os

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
    assert run(str(tmp_path / "does_not_exist"), ws.wiki_dir, ws.db, llm, CompilerSettings()) == 2
    assert run(str(empty), ws.wiki_dir, ws.db, llm, CompilerSettings(), allow_delete_all=True) == 0
    assert ws.db.list_source_paths() == []
    assert not os.path.exists(os.path.join(ws.wiki_dir, "A.md"))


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
