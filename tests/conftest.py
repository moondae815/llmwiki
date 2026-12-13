"""테스트 공용 도우미: 가짜 LLM, 응답 생성기, 작업 공간 fixture."""
import copy
import os
from types import SimpleNamespace
from typing import Any, Callable, Iterator

import pytest

from src.compiler.core import CompilerSettings, KnowledgeCompiler
from src.compiler.crosscheck import CrossChecker
from src.compiler.database import WikiDatabase
from src.compiler.wiki_files import write_wiki_file


class FakeLLM:
    """미리 정한 응답을 순서대로 돌려주는 가짜 LLM.

    응답이 Exception이면 raise하고, 인자 없는 호출 가능 객체이면 호출해 그 반환값(dict)을
    응답으로 쓴다. 호출 가능 응답은 "병합 도중"에 디스크를 바꾸는 시나리오를 흉내 낼 때 쓴다.
    """

    def __init__(
        self, responses: list[dict[str, Any] | Exception | Callable[[], dict[str, Any]]]
    ) -> None:
        """가짜 LLM을 만든다.

        Args:
            responses: 호출 순서대로 돌려줄 응답(dict), 던질 예외, 또는 호출해 응답을 얻을 함수.
        """
        self._responses = list(responses)
        self.calls: list[dict[str, Any]] = []

    def complete_json(
        self, system: str, user: str, schema: dict[str, Any], schema_name: str
    ) -> dict[str, Any]:
        """호출을 기록하고 다음 응답을 돌려준다.

        Args:
            system: system 프롬프트.
            user: user 프롬프트.
            schema: 응답 JSON 스키마(기록하지 않음).
            schema_name: 스키마 이름.

        Returns:
            미리 정한 응답의 깊은 복사본.

        Raises:
            AssertionError: 준비한 응답이 모두 소진되었을 때.
            Exception: 다음 응답이 예외 객체일 때 그 예외.
        """
        self.calls.append({"system": system, "user": user, "schema_name": schema_name})
        if not self._responses:
            raise AssertionError(f"FakeLLM 응답이 소진되었습니다 (호출 {len(self.calls)}번째, {schema_name})")
        response = self._responses.pop(0)
        if isinstance(response, Exception):
            raise response
        if callable(response):
            response = response()
        return copy.deepcopy(response)

    def count(self, schema_name: str) -> int:
        """주어진 스키마 이름으로 호출된 횟수를 반환한다.

        Args:
            schema_name: 세려는 스키마 이름.

        Returns:
            호출 횟수.
        """
        return sum(1 for c in self.calls if c["schema_name"] == schema_name)


def plan(*docs: tuple[str, str]) -> dict[str, Any]:
    """계획 응답을 만든다.

    Args:
        docs: (제목, 내용) 튜플들.

    Returns:
        `{"documents": [{"title": t, "content": c}, ...]}`.
    """
    return {"documents": [{"title": t, "content": c} for t, c in docs]}


def merged(body: str, summary: str = "요약", conflict: bool = False, reason: str = "") -> dict[str, Any]:
    """병합 응답을 만든다.

    Args:
        body: 병합된 본문.
        summary: 요약.
        conflict: 모순 여부.
        reason: 모순 사유.

    Returns:
        MergeResult 형식의 dict.
    """
    return {"body": body, "summary": summary, "conflict_detected": conflict, "conflict_reason": reason}


def cross(*items: tuple[str, str, str]) -> dict[str, Any]:
    """문서 비교 응답을 만든다. items는 (quote_a, quote_b, reason)."""
    return {"conflicts": [{"quote_a": a, "quote_b": b, "reason": r} for a, b, r in items]}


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


@pytest.fixture
def ws(tmp_path: Any) -> Iterator[SimpleNamespace]:
    """원본·위키 디렉터리와 DB를 갖춘 작업 공간을 제공한다(종료 시 DB를 닫는다).

    Args:
        tmp_path: pytest 임시 디렉터리.

    Returns:
        raw_dir, wiki_dir, db, write(key, text), compiler(llm, **settings)를 가진 네임스페이스.
    """
    raw_dir = str(tmp_path / "raw")
    wiki_dir = str(tmp_path / "wiki")
    os.makedirs(raw_dir)
    os.makedirs(wiki_dir)
    db = WikiDatabase(str(tmp_path / "db" / "wiki.db"))

    def write(key: str, text: str) -> str:
        path = os.path.join(raw_dir, *key.split("/"))
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8", newline="\n") as f:
            f.write(text)
        return path

    def compiler(llm: Any, **settings: Any) -> KnowledgeCompiler:
        return KnowledgeCompiler(raw_dir, wiki_dir, db, llm, CompilerSettings(**settings))

    try:
        yield SimpleNamespace(raw_dir=raw_dir, wiki_dir=wiki_dir, db=db, write=write, compiler=compiler)
    finally:
        db.close()
