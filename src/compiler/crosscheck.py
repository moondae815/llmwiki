"""문서 사이의 모순 점검: 이어진 위키 문서 쌍을 모델에게 비교시키고, 검증한 결과를 DB에 저장한다.

위키 파일은 읽기만 한다. 결과는 두 문서의 본문 지문과 함께 저장되며, 지문이 지금 디스크 본문과
모두 같은 행만 유효하다.
"""
import os
import sys
from dataclasses import dataclass, field
from typing import Callable

from src.compiler.core import MIN_KEY_CHARS, CompilerSettings, _key
from src.compiler.database import WikiDatabase
from src.compiler.llm_calls import CompileStats, InvalidResponse, JsonLLM, LLMCaller, SourceCompileError
from src.compiler.prompts import (
    CROSS_CHECK_SCHEMA_NAME,
    CrossCheckResult,
    build_cross_check_prompt,
)
from src.compiler.wiki_files import WikiFileError, body_fingerprint, read_wiki_file

QUOTE_REJECTION_KIND = "인용이 문서에 없음"


@dataclass(frozen=True)
class Conflict:
    """두 문서 사이의 유효한 모순 하나.

    Attributes:
        title_a: 문서 A(id가 작은 쪽)의 제목.
        title_b: 문서 B의 제목.
        quote_a: 문서 A에서 옮긴 문장.
        quote_b: 문서 B에서 옮긴 문장.
        reason: 두 서술이 양립할 수 없는 이유.
    """

    title_a: str
    title_b: str
    quote_a: str
    quote_b: str
    reason: str


@dataclass
class CheckReport:
    """점검 실행 한 번의 결과.

    Attributes:
        compared: 호출해 결과를 저장한 쌍 수.
        skipped: 유효한 결과가 있어 건너뛴 쌍 수.
        failed: 호출·검증·입력 한도 실패, 또는 저장 직전 문서 변경으로 저장하지 못한 쌍 수.
        unprocessed: 호출이 중단되어 시도하지 않은 쌍 수.
        conflicts: 실행이 끝난 뒤 유효한 모든 모순.
    """

    compared: int = 0
    skipped: int = 0
    failed: int = 0
    unprocessed: int = 0
    conflicts: list[Conflict] = field(default_factory=list)


def _print_stderr(message: str) -> None:
    """경고를 표준 오류로 출력한다.

    Args:
        message: 출력할 문구.
    """
    print(message, file=sys.stderr)


def read_body(wiki_dir: str, filepath: str) -> str | None:
    """위키 파일의 본문(머리말 제외)을 읽는다.

    Args:
        wiki_dir: 위키 폴더.
        filepath: wiki_dir 기준 파일 경로.

    Returns:
        `read_wiki_file`이 돌려준 본문. 파일이 없거나 읽을 수 없으면(UTF-8 아님, 입출력 오류) None.
    """
    try:
        wiki_file = read_wiki_file(os.path.join(wiki_dir, filepath))
    except (WikiFileError, OSError):
        return None
    return wiki_file.body if wiki_file is not None else None


def valid_conflicts(db: WikiDatabase, wiki_dir: str, doc_id: int | None = None) -> list[Conflict]:
    """지금 유효한(두 문서의 디스크 본문 지문이 저장값과 같은) 점검 결과의 모순을 모은다.

    Args:
        db: 위키 DB.
        wiki_dir: 위키 폴더.
        doc_id: 주면 이 문서가 낀 결과만 본다.

    Returns:
        `list_cross_checks` 행 순서, 그 안에서는 저장 순서의 모순 목록.
    """
    fingerprints: dict[str, str | None] = {}

    def fingerprint(filepath: str) -> str | None:
        if filepath not in fingerprints:
            body = read_body(wiki_dir, filepath)
            fingerprints[filepath] = body_fingerprint(body) if body is not None else None
        return fingerprints[filepath]

    result: list[Conflict] = []
    for row in db.list_cross_checks(doc_id):
        if fingerprint(row["filepath_a"]) != row["hash_a"] or fingerprint(row["filepath_b"]) != row["hash_b"]:
            continue
        for item in row["findings"]:
            result.append(Conflict(
                row["title_a"], row["title_b"], item["quote_a"], item["quote_b"], item["reason"]
            ))
    return result


def _check_findings(result: CrossCheckResult, body_a: str, body_b: str) -> list[dict[str, str]]:
    """비교 응답의 인용과 이유를 검증하고 저장할 항목으로 만든다.

    Args:
        result: 모델의 비교 응답.
        body_a: 문서 A의 본문.
        body_b: 문서 B의 본문.

    Returns:
        앞뒤 공백을 뗀 `quote_a`, `quote_b`, `reason` 항목 목록. 같은 (quote_a, quote_b)는 첫 번째만 남긴다.

    Raises:
        InvalidResponse: 인용이 해당 문서에 없거나 너무 짧을 때, 또는 이유가 비었을 때.
    """
    keys = {"A": _key(body_a), "B": _key(body_b)}
    findings: list[dict[str, str]] = []
    seen: set[tuple[str, str]] = set()
    for number, conflict in enumerate(result.conflicts, 1):
        for side, field_name, quote in (("A", "quote_a", conflict.quote_a), ("B", "quote_b", conflict.quote_b)):
            quote_key = _key(quote)
            if len(quote_key) < MIN_KEY_CHARS:
                raise InvalidResponse(
                    f"{number}번째 모순의 `{field_name}`가 비었거나 너무 짧습니다({quote!r}). "
                    f"문서 {side}에서 문장 하나를 그대로 옮기세요.",
                    kind=QUOTE_REJECTION_KIND,
                )
            if quote_key not in keys[side]:
                raise InvalidResponse(
                    f"{number}번째 모순의 `{field_name}`가 문서 {side}의 본문에 없습니다: {quote!r}. "
                    f"`{field_name}`에는 문서 {side}의 문장을 고치지 말고 그대로 옮기세요.",
                    kind=QUOTE_REJECTION_KIND,
                )
        reason = conflict.reason.strip()
        if not reason:
            raise InvalidResponse(
                f"{number}번째 모순의 `reason`이 비었습니다. 두 서술이 왜 동시에 참일 수 없는지 적으세요.",
                kind=QUOTE_REJECTION_KIND,
            )
        pair = (conflict.quote_a.strip(), conflict.quote_b.strip())
        if pair in seen:
            continue
        seen.add(pair)
        findings.append({"quote_a": pair[0], "quote_b": pair[1], "reason": reason})
    return findings


class CrossChecker:
    """이어진 위키 문서 쌍을 비교해 모순을 찾고 결과를 DB에 저장하는 점검기(위키 파일은 쓰지 않는다)."""

    def __init__(
        self,
        wiki_dir: str,
        db: WikiDatabase,
        llm_client: JsonLLM,
        settings: CompilerSettings = CompilerSettings(),
    ) -> None:
        """점검기를 만든다.

        Args:
            wiki_dir: 위키 폴더.
            db: 위키 DB.
            llm_client: `complete_json`을 제공하는 LLM.
            settings: 입력 한도와 재시도 횟수(컴파일러와 같은 설정).
        """
        self.wiki_dir = wiki_dir
        self.db = db
        self._caller = LLMCaller(llm_client, settings.max_input_chars, settings.max_retries)
        self.stats: CompileStats = self._caller.stats

    @property
    def aborted(self) -> str | None:
        """LLM 서버가 설정·계정 문제로 요청을 거부했으면 그 이유, 아니면 None."""
        return self._caller.aborted

    def run(
        self,
        recheck: bool = False,
        report: Callable[[str], None] = print,
        warn: Callable[[str], None] = _print_stderr,
    ) -> CheckReport:
        """후보 쌍을 비교하고 결과를 쌍마다 바로 저장한다.

        Args:
            recheck: True면 저장된 결과를 모두 지우고 모든 후보 쌍을 다시 비교한다.
            report: 쌍마다의 진행 줄을 받는 함수.
            warn: 경고 문구를 받는 함수.

        Returns:
            쌍별 처리 수와 실행 뒤 유효한 모든 모순을 담은 CheckReport.
        """
        outcome = CheckReport()
        titles: dict[int, str] = {}
        filepaths: dict[int, str] = {}
        bodies: dict[int, str] = {}
        fingerprints: dict[int, str] = {}
        for doc in self.db.list_check_documents():
            body = read_body(self.wiki_dir, doc["filepath"])
            if body is None:
                warn(f"경고: 문서 '{doc['title']}'의 위키 파일({doc['filepath']})을 읽을 수 없어 비교에서 뺍니다.")
                continue
            doc_id = int(doc["id"])
            titles[doc_id] = doc["title"]
            filepaths[doc_id] = doc["filepath"]
            bodies[doc_id] = body
            fingerprints[doc_id] = body_fingerprint(body)

        stored: set[tuple[int, int]] = set()
        if recheck:
            self.db.clear_cross_checks()
        else:
            for row in self.db.list_cross_checks():
                a, b = int(row["doc_a_id"]), int(row["doc_b_id"])
                if (a in fingerprints and fingerprints[a] != row["hash_a"]) or (
                    b in fingerprints and fingerprints[b] != row["hash_b"]
                ):
                    self.db.delete_cross_check(a, b)
                else:
                    stored.add((a, b))

        pairs = sorted(
            (pair for pair in self.db.list_related_pairs() if pair[0] in bodies and pair[1] in bodies),
            key=lambda pair: (titles[pair[0]], titles[pair[1]]),
        )
        total = len(pairs)
        for index, (a, b) in enumerate(pairs, 1):
            prefix = f"비교 {index}/{total}: {titles[a]} ↔ {titles[b]} — "
            if (a, b) in stored:
                outcome.skipped += 1
                report(prefix + "건너뜀(변경 없음)")
                continue
            if self.aborted is not None:
                # 중단 뒤에도 유효한 결과가 있는 쌍은 건너뜀으로 센다. 호출이 필요했을 쌍만 처리 안 함이다.
                outcome.unprocessed += 1
                continue
            findings = self._compare(a, b, titles, bodies, warn)
            if findings is None:
                outcome.failed += 1
                report(prefix + "실패")
                continue
            if not self._unchanged(a, filepaths, fingerprints) or not self._unchanged(b, filepaths, fingerprints):
                outcome.failed += 1
                warn(f"경고: {titles[a]} ↔ {titles[b]} — 비교하는 사이 문서가 바뀌어 결과를 저장하지 않았습니다"
                     "(다음 실행에서 다시 비교합니다).")
                report(prefix + "실패")
                continue
            self.db.save_cross_check(a, b, fingerprints[a], fingerprints[b], findings)
            outcome.compared += 1
            report(prefix + f"모순 {len(findings)}건")

        outcome.conflicts = valid_conflicts(self.db, self.wiki_dir)
        return outcome

    def _compare(
        self,
        a: int,
        b: int,
        titles: dict[int, str],
        bodies: dict[int, str],
        warn: Callable[[str], None],
    ) -> list[dict[str, str]] | None:
        """한 쌍을 모델에게 비교시키고 검증한 모순 항목을 돌려준다.

        Args:
            a: 문서 A(작은 id).
            b: 문서 B.
            titles: 문서 id별 제목.
            bodies: 문서 id별 본문.
            warn: 실패 경고를 받는 함수.

        Returns:
            저장할 모순 항목 목록. 호출이 실패하면 경고를 낸 뒤 None.
        """
        system, user = build_cross_check_prompt(titles[a], bodies[a], titles[b], bodies[b])
        try:
            return self._caller.call(
                "비교", system, user, CrossCheckResult, CROSS_CHECK_SCHEMA_NAME,
                lambda result: _check_findings(result, bodies[a], bodies[b]),
            )
        except SourceCompileError as e:
            warn(f"경고: {titles[a]} ↔ {titles[b]} 비교 실패: {e}")
            return None

    def _unchanged(self, doc_id: int, filepaths: dict[int, str], fingerprints: dict[int, str]) -> bool:
        """문서 파일의 본문이 실행 처음에 읽은 것과 같은지 다시 읽어 확인한다.

        Args:
            doc_id: 문서 id.
            filepaths: 문서 id별 파일 경로.
            fingerprints: 문서 id별 처음 읽은 본문 지문.

        Returns:
            지금 읽은 본문의 지문이 같으면 True. 읽을 수 없거나 다르면 False.
        """
        body = read_body(self.wiki_dir, filepaths[doc_id])
        return body is not None and body_fingerprint(body) == fingerprints[doc_id]
