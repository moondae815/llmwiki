"""문서 사이의 모순 점검(CrossChecker) 테스트."""
import os
import sqlite3
from typing import Any

import pytest

from src.compiler.core import CompilerSettings
from src.compiler.crosscheck import CheckReport, Conflict, CrossChecker, read_body, valid_conflicts
from src.compiler.prompts import CROSS_CHECK_SCHEMA_NAME
from src.compiler.wiki_files import body_fingerprint, write_wiki_file
from conftest import FakeLLM, cross

QA = "청크는 200~300 토큰으로 자른다."
QB = "청크 크기는 800~1000 토큰이 적당하다."
A = f"# A\n\n{QA}"
B = f"# B\n\n{QB}"
QC = "임베딩 차원은 768이다."
QD = "임베딩 차원은 1536이다."
C = f"# C\n\n{QC}"
D = f"# D\n\n{QD}"
HIT = cross((QA, QB, "범위가 다르다"))
HIT_CD = cross((QC, QD, "차원이 다르다"))
BAD = cross(("문서 어디에도 없는 문장입니다.", QB, "범위가 다르다"))


class _StatusError(Exception):
    """OpenAI SDK의 APIStatusError처럼 status_code를 가진 오류."""

    def __init__(self, status_code: int) -> None:
        super().__init__(f"Error code: {status_code}")
        self.status_code = status_code


def _path(ws: Any, title: str) -> str:
    return os.path.join(ws.wiki_dir, f"{title}.md")


def _write(ws: Any, title: str, body: str, summary: str = "요약") -> None:
    write_wiki_file(_path(ws, title), {"title": title, "summary": summary}, body)


def _doc(ws: Any, title: str, body: str, links: tuple[str, ...] = (), source: str | None = None) -> int:
    """위키 파일을 쓰고 DB를 맞춘다. links는 이미 있는 문서 제목들(이 문서에서 그쪽으로 링크)."""
    _write(ws, title, body)
    doc_id = ws.db.upsert_document(title, f"{title}.md", body, 0, summary="요약")
    for target in links:
        ws.db.add_link(doc_id, ws.db.get_document(target)["id"])
    if source is not None:
        source_id = ws.db.upsert_source(source, "h")
        ws.db.set_contribution(source_id, doc_id, body)
    return doc_id


def _checker(ws: Any, llm: Any, **settings: Any) -> CrossChecker:
    return CrossChecker(ws.wiki_dir, ws.db, llm, CompilerSettings(**settings))


def _snapshot(ws: Any) -> dict[str, bytes]:
    result: dict[str, bytes] = {}
    for name in sorted(os.listdir(ws.wiki_dir)):
        with open(os.path.join(ws.wiki_dir, name), "rb") as f:
            result[name] = f.read()
    return result


def _ab(ws: Any) -> tuple[int, int]:
    a = _doc(ws, "A", A)
    b = _doc(ws, "B", B, links=("A",))
    return a, b


def _chain(ws: Any) -> tuple[int, int, int, int]:
    """A–B, B–C, C–D가 링크로 이어진 문서 넷."""
    a, b = _ab(ws)
    c = _doc(ws, "C", C, links=("B",))
    d = _doc(ws, "D", D, links=("C",))
    return a, b, c, d


def _run(checker: CrossChecker, **kwargs: Any) -> tuple[CheckReport, list[str], list[str]]:
    lines: list[str] = []
    warns: list[str] = []
    result = checker.run(report=lines.append, warn=warns.append, **kwargs)
    return result, lines, warns


def test_conflict_is_stored_and_reported(ws):
    _ab(ws)
    llm = FakeLLM([HIT])
    result, lines, warns = _run(_checker(ws, llm))
    assert result.compared == 1 and (result.skipped, result.failed, result.unprocessed) == (0, 0, 0)
    assert result.conflicts == [Conflict("A", "B", QA, QB, "범위가 다르다")]
    rows = ws.db.list_cross_checks()
    assert len(rows) == 1
    assert rows[0]["findings"] == [{"quote_a": QA, "quote_b": QB, "reason": "범위가 다르다"}]
    assert rows[0]["hash_a"] == body_fingerprint(A) and rows[0]["hash_b"] == body_fingerprint(B)
    assert lines == ["비교 1/1: A ↔ B — 모순 1건"] and warns == []
    assert llm.calls[0]["schema_name"] == CROSS_CHECK_SCHEMA_NAME == "wiki_cross_check"
    assert "## 문서 A: A" in llm.calls[0]["user"] and "## 문서 B: B" in llm.calls[0]["user"]


def test_no_conflict_still_stores_a_row(ws):
    _ab(ws)
    result, lines, _ = _run(_checker(ws, FakeLLM([cross()])))
    rows = ws.db.list_cross_checks()
    assert result.compared == 1 and result.conflicts == []
    assert len(rows) == 1 and rows[0]["findings"] == []
    assert lines == ["비교 1/1: A ↔ B — 모순 0건"]


def test_second_run_makes_no_calls(ws):
    _ab(ws)
    _run(_checker(ws, FakeLLM([HIT])))
    llm = FakeLLM([])
    result, lines, _ = _run(_checker(ws, llm))
    assert llm.calls == [] and result.skipped == 1 and result.compared == 0
    assert result.conflicts == [Conflict("A", "B", QA, QB, "범위가 다르다")]
    assert lines == ["비교 1/1: A ↔ B — 건너뜀(변경 없음)"]


def test_changed_body_rechecks_only_pairs_with_that_page(ws):
    _chain(ws)
    _run(_checker(ws, FakeLLM([cross(), cross(), cross()])))
    assert len(ws.db.list_cross_checks()) == 3
    _write(ws, "A", "# A\n\n청크는 500 토큰으로 자른다.")
    llm = FakeLLM([cross()])
    result, lines, _ = _run(_checker(ws, llm))
    assert len(llm.calls) == 1 and "## 문서 A: A" in llm.calls[0]["user"] and "## 문서 B: B" in llm.calls[0]["user"]
    assert (result.compared, result.skipped) == (1, 2)
    assert lines[0] == "비교 1/3: A ↔ B — 모순 0건"


def test_frontmatter_only_change_does_not_recheck(ws):
    _ab(ws)
    _run(_checker(ws, FakeLLM([HIT])))
    _write(ws, "A", A, summary="다른 요약")
    llm = FakeLLM([])
    result, _, _ = _run(_checker(ws, llm))
    assert llm.calls == [] and result.skipped == 1
    assert len(result.conflicts) == 1


def test_recheck_compares_everything_again(ws):
    _chain(ws)
    _run(_checker(ws, FakeLLM([cross(), cross(), cross()])))
    pairs = ws.db.list_related_pairs()
    llm = FakeLLM([HIT, cross(), HIT_CD])
    result, _, _ = _run(_checker(ws, llm), recheck=True)
    assert len(llm.calls) == len(pairs) == 3
    assert result.compared == 3 and result.skipped == 0
    assert result.conflicts == [
        Conflict("A", "B", QA, QB, "범위가 다르다"),
        Conflict("C", "D", QC, QD, "차원이 다르다"),
    ]


def test_disk_body_is_used_when_it_differs_from_the_db(ws):
    _ab(ws)
    _write(ws, "A", "# A\n\n청크는 500 토큰으로 자른다.")   # DB content는 옛 본문 그대로
    llm = FakeLLM([cross()])
    _run(_checker(ws, llm))
    user = llm.calls[0]["user"]
    assert "청크는 500 토큰으로 자른다." in user and QA not in user


def test_placeholder_and_unrelated_pages_are_not_compared(ws):
    a, _ = _ab(ws)
    _doc(ws, "C", C)                                        # 아무와도 이어지지 않음
    p = ws.db.upsert_document("P", "P.md", "", 0, is_placeholder=1)
    ws.db.add_link(a, p)
    llm = FakeLLM([cross()])
    result, lines, _ = _run(_checker(ws, llm))
    assert len(llm.calls) == 1 and result.compared == 1
    assert lines == ["비교 1/1: A ↔ B — 모순 0건"]


def test_missing_file_is_skipped_with_a_warning_and_keeps_its_rows(ws):
    _ab(ws)
    _run(_checker(ws, FakeLLM([HIT])))
    os.remove(_path(ws, "B"))
    llm = FakeLLM([])
    result, lines, warns = _run(_checker(ws, llm))
    assert llm.calls == [] and lines == []
    assert len(warns) == 1 and "B" in warns[0]
    assert len(ws.db.list_cross_checks()) == 1
    assert result.conflicts == [] and valid_conflicts(ws.db, ws.wiki_dir) == []


def test_non_utf8_file_is_skipped_with_a_warning(ws):
    _ab(ws)
    with open(_path(ws, "B"), "wb") as f:
        f.write("# B\n\n청크 크기".encode("cp949"))
    llm = FakeLLM([])
    result, _, warns = _run(_checker(ws, llm))
    assert llm.calls == [] and result.compared == 0
    assert len(warns) == 1 and "B" in warns[0]
    assert read_body(ws.wiki_dir, "B.md") is None


def test_quote_not_in_document_is_retried_then_accepted(ws):
    _ab(ws)
    llm = FakeLLM([BAD, HIT])
    checker = _checker(ws, llm)
    result, _, _ = _run(checker)
    assert result.compared == 1 and len(llm.calls) == 2
    assert "이전 응답이 거부된 이유" in llm.calls[1]["user"] and "문서 A" in llm.calls[1]["user"]
    assert checker.stats.rejections == {"인용이 문서에 없음": 1}
    assert result.conflicts == [Conflict("A", "B", QA, QB, "범위가 다르다")]


def test_quote_never_valid_stores_nothing_and_moves_on(ws):
    a, b = _ab(ws)
    c = _doc(ws, "C", C, links=("B",))
    llm = FakeLLM([BAD, BAD, BAD, cross()])
    result, lines, warns = _run(_checker(ws, llm))
    assert (result.failed, result.compared) == (1, 1)
    rows = ws.db.list_cross_checks()
    assert [(r["doc_a_id"], r["doc_b_id"]) for r in rows] == [(b, c)]
    assert lines == ["비교 1/2: A ↔ B — 실패", "비교 2/2: B ↔ C — 모순 0건"]
    assert len(warns) == 1 and "A ↔ B" in warns[0]


def test_swapped_quotes_are_rejected(ws):
    _ab(ws)
    checker = _checker(ws, FakeLLM([cross((QB, QA, "범위가 다르다"))]), max_retries=0)
    result, _, _ = _run(checker)
    assert result.failed == 1 and ws.db.list_cross_checks() == []
    assert checker.stats.rejections == {"인용이 문서에 없음": 1}


def test_quote_with_different_spacing_links_and_emphasis_is_accepted(ws):
    _doc(ws, "A", "# A\n\n[[청크_크기|청크]]는 **200**자로 자른다.")
    _doc(ws, "B", B, links=("A",))
    llm = FakeLLM([cross(("  청크는 200자로  자른다. ", f" {QB}", " 범위가 다르다 "))])
    result, _, _ = _run(_checker(ws, llm, max_retries=0))
    assert result.compared == 1
    assert ws.db.list_cross_checks()[0]["findings"] == [
        {"quote_a": "청크는 200자로  자른다.", "quote_b": QB, "reason": "범위가 다르다"}
    ]


@pytest.mark.parametrize("item", [
    (QA, QB, "   "),             # 빈 이유
    ("청크는", QB, "범위"),       # 문서에 있지만 너무 짧은 인용
    (QA, "**`|`**", "범위"),      # 정규화하면 빈 인용
])
def test_empty_reason_and_short_quote_are_rejected(ws, item):
    _ab(ws)
    checker = _checker(ws, FakeLLM([cross(item)]), max_retries=0)
    result, _, _ = _run(checker)
    assert result.failed == 1 and ws.db.list_cross_checks() == []
    assert checker.stats.rejections == {"인용이 문서에 없음": 1}


def test_duplicate_findings_are_stored_once(ws):
    _ab(ws)
    llm = FakeLLM([cross((QA, QB, "첫째"), (QA, QB, "둘째"))])
    result, lines, _ = _run(_checker(ws, llm))
    assert ws.db.list_cross_checks()[0]["findings"] == [{"quote_a": QA, "quote_b": QB, "reason": "첫째"}]
    assert lines == ["비교 1/1: A ↔ B — 모순 1건"] and len(result.conflicts) == 1


def test_pair_over_input_limit_fails_without_a_call(ws):
    _ab(ws)
    llm = FakeLLM([])
    result, lines, warns = _run(_checker(ws, llm, max_input_chars=10))
    assert result.failed == 1 and llm.calls == [] and ws.db.list_cross_checks() == []
    assert lines == ["비교 1/1: A ↔ B — 실패"] and len(warns) == 1


def test_fatal_status_stops_and_keeps_earlier_results(ws):
    a, b, _, _ = _chain(ws)
    llm = FakeLLM([HIT, _StatusError(401)])
    checker = _checker(ws, llm)
    result, lines, _ = _run(checker)
    assert (result.compared, result.failed, result.unprocessed, result.skipped) == (1, 1, 1, 0)
    assert checker.aborted is not None and "401" in checker.aborted
    assert len(llm.calls) == 2
    assert [(r["doc_a_id"], r["doc_b_id"]) for r in ws.db.list_cross_checks()] == [(a, b)]
    assert lines == ["비교 1/3: A ↔ B — 모순 1건", "비교 2/3: B ↔ C — 실패"]


def test_keyboard_interrupt_keeps_earlier_results(ws):
    _chain(ws)

    def interrupt() -> dict[str, Any]:
        raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        _run(_checker(ws, FakeLLM([HIT, interrupt])))
    other = sqlite3.connect(ws.db.db_path)
    try:
        assert other.execute("SELECT COUNT(*) FROM cross_checks").fetchone()[0] == 1
    finally:
        other.close()


def test_file_changed_during_the_call_is_not_stored(ws):
    _ab(ws)

    def change_then_answer() -> dict[str, Any]:
        _write(ws, "A", "# A\n\n청크는 500 토큰으로 자른다.")
        return HIT

    result, lines, warns = _run(_checker(ws, FakeLLM([change_then_answer])))
    assert result.failed == 1 and result.compared == 0
    assert ws.db.list_cross_checks() == [] and result.conflicts == []
    assert lines == ["비교 1/1: A ↔ B — 실패"] and len(warns) == 1


def test_row_survives_when_the_link_is_removed(ws):
    _, b = _ab(ws)
    _run(_checker(ws, FakeLLM([HIT])))
    ws.db.clear_document_links(b)
    llm = FakeLLM([])
    result, lines, _ = _run(_checker(ws, llm))
    assert llm.calls == [] and lines == []
    assert result.conflicts == [Conflict("A", "B", QA, QB, "범위가 다르다")]


def test_wiki_files_are_never_modified(ws):
    _chain(ws)
    before = _snapshot(ws)
    _run(_checker(ws, FakeLLM([HIT, cross(), cross()])))
    assert _snapshot(ws) == before
    _write(ws, "C", "# C\n\n임베딩 차원은 1024이다.")
    before = _snapshot(ws)
    result, _, _ = _run(_checker(ws, FakeLLM([BAD, cross()]), max_retries=0))
    assert (result.skipped, result.failed, result.compared) == (1, 1, 1)
    assert len(result.conflicts) == 1
    assert _snapshot(ws) == before


def test_valid_conflicts_for_one_document(ws):
    _, b, _, _ = _chain(ws)
    _run(_checker(ws, FakeLLM([HIT, cross(), HIT_CD])))
    assert valid_conflicts(ws.db, ws.wiki_dir, doc_id=b) == [Conflict("A", "B", QA, QB, "범위가 다르다")]
    assert valid_conflicts(ws.db, ws.wiki_dir) == [
        Conflict("A", "B", QA, QB, "범위가 다르다"),
        Conflict("C", "D", QC, QD, "차원이 다르다"),
    ]
    _write(ws, "B", "# B\n\n청크 크기는 400 토큰이다.")
    assert valid_conflicts(ws.db, ws.wiki_dir, doc_id=b) == []
    assert valid_conflicts(ws.db, ws.wiki_dir) == [Conflict("C", "D", QC, QD, "차원이 다르다")]
