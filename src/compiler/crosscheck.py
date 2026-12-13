"""문서 사이의 모순 점검: 이어진 위키 문서 쌍을 모델에게 비교시키고, 검증한 결과를 DB에 저장한다.

위키 파일은 읽기만 한다. 결과는 두 문서의 본문 지문과 함께 저장되며, 지문이 지금 디스크 본문과
모두 같은 행만 유효하다.
"""
import os
import re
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
# 표 구분선(|---|:--:|)이나 가로줄(---, ===)은 `_key`로 정규화해도 이 기호들만 남는다.
_RULE_CHARS = re.compile(r"[-:=]")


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
        failed: 호출·검증·입력 한도 실패, 비교 직전 문서를 읽을 수 없었거나 저장 직전 문서가 바뀌어
            저장하지 못한 쌍 수.
        unprocessed: 호출이 중단되어 시도하지 않은 쌍 수.
        unreadable: 실행 처음에 위키 파일을 읽을 수 없었던(자리표시가 아닌) 문서 수.
        conflicts: 실행이 끝난 뒤 유효한 모든 모순.
    """

    compared: int = 0
    skipped: int = 0
    failed: int = 0
    unprocessed: int = 0
    unreadable: int = 0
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
        앞뒤 공백을 뗀 `quote_a`, `quote_b`, `reason` 항목 목록. `_key`로 정규화해 같은
        (quote_a, quote_b)는 첫 번째만 남긴다.

    Raises:
        InvalidResponse: 인용이 해당 문서에 없거나 너무 짧거나 표 구분선·가로줄뿐일 때, 두 인용이 같은
            문장일 때, 또는 이유가 정규화하면 빌 때.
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
            if not _RULE_CHARS.sub("", quote_key):
                raise InvalidResponse(
                    f"{number}번째 모순의 `{field_name}`가 표 구분선이나 가로줄뿐입니다({quote!r}). "
                    f"문서 {side}에서 내용이 있는 문장 하나를 그대로 옮기세요.",
                    kind=QUOTE_REJECTION_KIND,
                )
            if quote_key not in keys[side]:
                raise InvalidResponse(
                    f"{number}번째 모순의 `{field_name}`가 문서 {side}의 본문에 없습니다: {quote!r}. "
                    f"`{field_name}`에는 문서 {side}의 문장을 고치지 말고 그대로 옮기세요.",
                    kind=QUOTE_REJECTION_KIND,
                )
        pair_key = (_key(conflict.quote_a), _key(conflict.quote_b))
        if pair_key[0] == pair_key[1]:
            raise InvalidResponse(
                f"{number}번째 모순의 `quote_a`와 `quote_b`가 같은 문장입니다({conflict.quote_a!r}). "
                "같은 문장은 모순이 아닙니다. 서로 양립할 수 없는 두 문장을 각 문서에서 옮기세요.",
                kind=QUOTE_REJECTION_KIND,
            )
        reason = conflict.reason.strip()
        if not _key(reason):
            raise InvalidResponse(
                f"{number}번째 모순의 `reason`이 비었습니다. 두 서술이 왜 동시에 참일 수 없는지 적으세요.",
                kind=QUOTE_REJECTION_KIND,
            )
        if pair_key in seen:
            continue
        seen.add(pair_key)
        findings.append({"quote_a": conflict.quote_a.strip(), "quote_b": conflict.quote_b.strip(), "reason": reason})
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

        실행 처음에 모든 문서를 읽어 읽을 수 없는 문서를 알리고, 지금 본문과 지문이 다른 행을 지운다.
        쌍마다 건너뛸지 호출할지는 그 쌍 차례에 두 파일을 새로 읽어 정한다(실행 중 고친 문서도 새 본문으로
        비교한다). 읽을 수 없는 문서가 낀 행은 남긴다.

        Args:
            recheck: True면 유효한 결과가 있는 쌍도 모두 다시 호출하고, 저장할 때 새 결과로 바꾼다
                (실패·중단된 쌍은 옛 행이 남는다). 또 두 문서를 모두 읽었는데 후보가 아닌 쌍의 행은 지운다.
            report: 쌍마다의 진행 줄을 받는 함수.
            warn: 경고 문구를 받는 함수.

        Returns:
            쌍별 처리 수, 읽지 못한 문서 수와 실행 뒤 유효한 모든 모순을 담은 CheckReport.
        """
        outcome = CheckReport()
        titles: dict[int, str] = {}
        filepaths: dict[int, str] = {}
        fingerprints: dict[int, str] = {}
        for doc in self.db.list_check_documents():
            body = read_body(self.wiki_dir, doc["filepath"])
            if body is None:
                outcome.unreadable += 1
                warn(f"경고: 문서 '{doc['title']}'의 위키 파일({doc['filepath']})을 읽을 수 없어 비교에서 뺍니다.")
                continue
            doc_id = int(doc["id"])
            titles[doc_id] = doc["title"]
            filepaths[doc_id] = doc["filepath"]
            fingerprints[doc_id] = body_fingerprint(body)

        pairs = sorted(
            (pair for pair in self.db.list_related_pairs() if pair[0] in titles and pair[1] in titles),
            key=lambda pair: (titles[pair[0]], titles[pair[1]]),
        )
        candidates = set(pairs)

        stored: dict[tuple[int, int], tuple[str, str]] = {}
        for row in self.db.list_cross_checks():
            a, b = int(row["doc_a_id"]), int(row["doc_b_id"])
            stale = (a in fingerprints and fingerprints[a] != row["hash_a"]) or (
                b in fingerprints and fingerprints[b] != row["hash_b"]
            )
            # 다시 점검할 때, 두 문서를 읽었는데 이어지지 않은 쌍의 행은 다시 비교할 수 없으므로 지운다.
            orphan = recheck and (a, b) not in candidates and a in fingerprints and b in fingerprints
            if stale or orphan:
                self.db.delete_cross_check(a, b)
            else:
                stored[(a, b)] = (row["hash_a"], row["hash_b"])

        total = len(pairs)
        for index, (a, b) in enumerate(pairs, 1):
            prefix = f"비교 {index}/{total}: {titles[a]} ↔ {titles[b]}: "
            body_a = read_body(self.wiki_dir, filepaths[a])
            body_b = read_body(self.wiki_dir, filepaths[b])
            fresh: tuple[str, str] | None = None
            if body_a is not None and body_b is not None:
                fresh = (body_fingerprint(body_a), body_fingerprint(body_b))
                if not recheck and stored.get((a, b)) == fresh:
                    outcome.skipped += 1
                    report(prefix + "건너뜀(변경 없음)")
                    continue
            if self.aborted is not None:
                # 중단 뒤에도 유효한 결과가 있는 쌍은 건너뜀으로 센다. 호출이 필요했을 쌍만 처리 안 함이다.
                outcome.unprocessed += 1
                continue
            if body_a is None or body_b is None or fresh is None:
                outcome.failed += 1
                missing = [titles[d] for d, body in ((a, body_a), (b, body_b)) if body is None]
                warn(f"경고: {titles[a]} ↔ {titles[b]}: 문서 {', '.join(repr(t) for t in missing)}의 위키 파일을 "
                     "다시 읽을 수 없어 비교하지 않았습니다.")
                report(prefix + "실패")
                continue
            findings = self._compare(titles[a], body_a, titles[b], body_b, warn)
            if findings is None:
                outcome.failed += 1
                report(prefix + "실패")
                continue
            if not self._unchanged(filepaths[a], fresh[0]) or not self._unchanged(filepaths[b], fresh[1]):
                outcome.failed += 1
                warn(f"경고: {titles[a]} ↔ {titles[b]}: 비교하는 사이 문서가 바뀌어 결과를 저장하지 않았습니다"
                     "(다음 실행에서 다시 비교합니다).")
                report(prefix + "실패")
                continue
            self.db.save_cross_check(a, b, fresh[0], fresh[1], findings)
            outcome.compared += 1
            report(prefix + f"모순 {len(findings)}건")

        outcome.conflicts = valid_conflicts(self.db, self.wiki_dir)
        return outcome

    def _compare(
        self,
        title_a: str,
        body_a: str,
        title_b: str,
        body_b: str,
        warn: Callable[[str], None],
    ) -> list[dict[str, str]] | None:
        """한 쌍을 모델에게 비교시키고 검증한 모순 항목을 돌려준다.

        Args:
            title_a: 문서 A(작은 id)의 제목.
            body_a: 문서 A의 본문(이 쌍 차례에 새로 읽은 것).
            title_b: 문서 B의 제목.
            body_b: 문서 B의 본문.
            warn: 실패 경고를 받는 함수.

        Returns:
            저장할 모순 항목 목록. 호출이 실패하면 경고를 낸 뒤 None.
        """
        system, user = build_cross_check_prompt(title_a, body_a, title_b, body_b)
        try:
            return self._caller.call(
                "비교", system, user, CrossCheckResult, CROSS_CHECK_SCHEMA_NAME,
                lambda result: _check_findings(result, body_a, body_b),
            )
        except SourceCompileError as e:
            warn(f"경고: {title_a} ↔ {title_b} 비교 실패: {e}")
            return None

    def _unchanged(self, filepath: str, fingerprint: str) -> bool:
        """문서 파일의 본문이 비교에 쓴 것과 같은지 다시 읽어 확인한다.

        Args:
            filepath: wiki_dir 기준 파일 경로.
            fingerprint: 비교에 쓴 본문의 지문.

        Returns:
            지금 읽은 본문의 지문이 같으면 True. 읽을 수 없거나 다르면 False.
        """
        body = read_body(self.wiki_dir, filepath)
        return body is not None and body_fingerprint(body) == fingerprint
