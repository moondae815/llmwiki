"""위키 컴파일러: 원본 하나를 계획 → 문서별 작업 결정 → 병합 → 원자적 반영으로 처리한다."""
import hashlib
import os
import re
import sqlite3
import sys
import time
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Callable, Protocol, TypeVar

from pydantic import BaseModel, ValidationError

from src.compiler.database import WikiDatabase
from src.compiler.prompts import (
    MERGE_SCHEMA_NAME,
    PLAN_SCHEMA_NAME,
    MergeResult,
    PlanResult,
    build_merge_prompt,
    build_plan_prompt,
)
from src.compiler.titles import (
    InvalidTitleError,
    display_title,
    embed_targets,
    label_names_title,
    link_pairs,
    normalize_headings,
    resolve_title,
    rewrite_links,
    wiki_path,
)
from src.compiler.wiki_files import (
    WikiFile,
    WikiFileError,
    build_frontmatter,
    has_user_keys,
    strip_compiler_keys,
    read_wiki_file,
    write_wiki_file,
)

SUMMARY_MAX_CHARS = 200
APPEND_MIN_LENGTH_RATIO = 0.5
# 다른 기여 원본이 있는 문서의 개정·철회 결과가 지켜야 할 최소 길이(다른 원본 기여분 길이 합 대비).
SHARED_MIN_LENGTH_RATIO = 0.3
# 다시 시도해도 결과가 같은 HTTP 상태(인증 실패, 결제 필요, 주소·모델 이름 틀림).
# 403은 넣지 않는다: 게이트웨이가 요청 하나만 막을 때(입력 검열 등)도 쓰여, 그 원본 뒤의 원본이 영영 막힐 수 있다.
FATAL_STATUS_CODES = frozenset({401, 402, 404})
MIN_LEFTOVER_CHARS = 10  # 걷어낼 문장이 남았는지 검사할 때, 이보다 짧은 문장은 우연히 겹칠 수 있어 건너뛴다.
_SENTENCE_END = re.compile(r"(?<=[.!?。])\s+")
NEAR_COPY_MIN_CHARS = 8  # 이보다 짧은 문장은 완전히 같아야 한다.
NEAR_COPY_MAX_WORDS = 200  # 낱말이 이보다 많은 문장은 완전히 같아야 한다(변형을 낱말 수만큼 만들기 때문).
# 낱말 끝에서 하나가 빠지거나 붙어도 '조금 고쳐 쓴 것'으로 보는 조사. 뜻을 좁히거나 뒤집는 말(만, 안, 못 등)은 넣지 않는다.
# 조사를 뗀 나머지는 한글·영문·숫자로 된 두 글자 이상이고 숫자로 끝나지 않아야 한다(십이→십, 30도→30, (가)→()를 막는다).
_PARTICLE_AT_WORD_END = re.compile(
    r"^([가-힣A-Za-z0-9]+?[가-힣A-Za-z])(으로|에서|은|는|이|가|을|를|의|에|도|로|와|과)([.,!?:;)\]\"']*)$"
)
_EMPHASIS_MARKS = re.compile(r"[|*`]")
MIN_KEY_CHARS = 5  # 공백과 표·강조 기호를 뗀 뒤 이보다 짧은 문장도 비교하지 않는다.
ADD_MAX_MISSING_RATIO = 0.2  # 새로 반영할 내용의 문장 가운데 병합 결과에서 빠져도 되는 최대 비율.
ADD_MIN_SENTENCES_FOR_SLACK = 3  # 문장이 이 수 이상이면 비율과 상관없이 한 문장까지는 빠져도 된다.
_LIST_MARKER = re.compile(r"^\s*(?:[-*+]|\d+[.)])\s+")
_WIKILINK = re.compile(r"\[\[([^\]|]+)(?:\|([^\]]*))?\]\]")


def _plain(text: str) -> str:
    """문장 비교용으로 글을 정규화한다: 위키링크는 표시 글자만 남기고, 밑줄과 공백 차이를 없앤다.

    Args:
        text: 정규화할 글.

    Returns:
        링크 문법·밑줄·연속 공백을 없앤 한 줄짜리 글.
    """
    text = _WIKILINK.sub(lambda m: m.group(2) or m.group(1), text)
    return " ".join(text.replace("_", " ").split())


def _key(text: str) -> str:
    """문장이 본문에 있는지 비교할 때 쓰는 열쇠: `_plain`에 더해 모든 공백과 표·강조 기호(세로줄, 별표, 백틱)를 없앤다.

    Args:
        text: 정규화할 글.

    Returns:
        띄어쓰기와 표 칸 구분·강조 표시의 차이가 사라진 글.
    """
    return re.sub(r"[\s|*`]+", "", _plain(text))


def _sentences(text: str) -> list[str]:
    """글에서 비교할 문장들을 뽑는다(제목 줄과 `MIN_LEFTOVER_CHARS`보다 짧은 문장은 빼고, 목록 기호는 뗀다).

    Args:
        text: 문장을 뽑을 글.

    Returns:
        `_plain`으로 정규화한 문장 목록.
    """
    found: list[str] = []
    for line in text.split("\n"):
        if line.lstrip().startswith("#"):
            continue
        for sentence in _SENTENCE_END.split(_LIST_MARKER.sub("", line)):
            sentence = _plain(sentence)
            key = _key(sentence)
            # 표 구분선(|---|---|)이나 가로줄처럼 글자가 없는 줄, 기호를 떼면 너무 짧은 줄은 우연히 겹친다.
            if (len(sentence) >= MIN_LEFTOVER_CHARS and len(key) >= MIN_KEY_CHARS
                    and re.sub(r"[-:=]", "", key)):
                found.append(sentence)
    return found
# 파일이 없을 때의 지문 값(SHA-256 16진수와 겹치지 않는다).
MISSING_FINGERPRINT = "missing"

_M = TypeVar("_M", bound=BaseModel)
_T = TypeVar("_T")


def normalize_newlines(text: str) -> str:
    """줄바꿈 `\\r\\n`과 단독 `\\r`을 `\\n`으로 바꾼다.

    Args:
        text: 원본 텍스트 또는 병합 본문.

    Returns:
        줄바꿈이 `\\n`으로 통일된 텍스트.
    """
    return text.replace("\r\n", "\n").replace("\r", "\n")


def file_fingerprint(path: str) -> str:
    """파일의 현재 상태를 나타내는 지문(원시 바이트의 SHA-256)을 계산한다.

    Args:
        path: 파일 경로.

    Returns:
        SHA-256 16진수 문자열. 파일이 없으면 `MISSING_FINGERPRINT`.

    Raises:
        OSError: 파일은 있지만 읽을 수 없을 때.
    """
    try:
        with open(path, "rb") as f:
            return hashlib.sha256(f.read()).hexdigest()
    except FileNotFoundError:
        return MISSING_FINGERPRINT


@dataclass(frozen=True)
class CompilerSettings:
    """컴파일러 동작 한도.

    Attributes:
        max_input_chars: LLM 호출 한 번의 system+user 최대 글자 수.
        max_documents_per_source: 원본 하나가 기여할 수 있는 최대 문서 수.
        max_retries: 실패한 LLM 호출의 재시도 횟수(총 시도 = 1 + max_retries).
    """

    max_input_chars: int = 80000
    max_documents_per_source: int = 8
    max_retries: int = 2

    @classmethod
    def from_dict(cls, settings: dict[str, Any]) -> "CompilerSettings":
        """설정 dict(`load_settings` 결과)에서 컴파일러 설정을 만든다.

        Args:
            settings: 설정 dict. 없는 키나 값이 비어 있는(None) 키는 기본값을 쓴다.

        Returns:
            CompilerSettings.

        Raises:
            ValueError: 값을 정수로 바꿀 수 없을 때(메시지에 키 이름 포함).
        """
        default = cls()

        def _int(key: str, fallback: int) -> int:
            value = settings.get(key)
            if value is None:
                return fallback
            try:
                return int(value)
            except (TypeError, ValueError) as e:
                raise ValueError(f"설정 '{key}'의 값은 정수여야 합니다: {value!r}") from e

        return cls(
            max_input_chars=_int("max_input_chars", default.max_input_chars),
            max_documents_per_source=_int("max_documents_per_source", default.max_documents_per_source),
            max_retries=_int("max_retries", default.max_retries),
        )


class JsonLLM(Protocol):
    """컴파일러가 의존하는 JSON 응답 LLM 인터페이스."""

    def complete_json(
        self, system: str, user: str, schema: dict[str, Any], schema_name: str
    ) -> dict[str, Any]:
        """프롬프트를 보내 JSON 객체 응답을 받는다.

        Args:
            system: system 프롬프트.
            user: user 프롬프트.
            schema: 응답 JSON 스키마.
            schema_name: 스키마 이름.

        Returns:
            파싱된 JSON 객체.
        """
        ...


class SourceCompileError(Exception):
    """원본 하나의 컴파일이 실패했을 때 발생한다(아무것도 반영되지 않음).

    Attributes:
        errors: 호출을 여러 번 시도했다면 시도마다의 실패 원인(시도 순서).
    """

    def __init__(self, message: str, errors: list[Exception] | None = None) -> None:
        """실패 메시지와 시도별 실패 원인을 담는다.

        Args:
            message: 실패 메시지.
            errors: 시도마다의 실패 원인(없으면 빈 목록).
        """
        super().__init__(message)
        self.errors: list[Exception] = list(errors or [])


class _InvalidResponse(ValueError):
    """LLM 응답이 규격은 맞지만 추가 검증을 통과하지 못했을 때 발생한다(재시도 대상)."""

    def __init__(self, message: str, kind: str = "응답 검증") -> None:
        """거부 이유와 통계용 분류를 담는다.

        Args:
            message: 거부 이유(다음 시도의 프롬프트에 덧붙인다).
            kind: 통계에 쓸 짧은 분류 이름.
        """
        super().__init__(message)
        self.kind = kind


@dataclass
class CompileStats:
    """LLM 호출과 재시도의 누적 통계(실행 한 번 동안 컴파일러 하나가 모은다).

    Attributes:
        calls: 호출 수(계획·병합 호출 하나가 1, 재시도는 세지 않는다).
        attempts: 실제로 보낸 요청 수(재시도 포함).
        recovered: 한 번 이상 실패한 뒤 재시도로 성공한 호출 수.
        failed: 모든 시도가 실패했거나 입력 한도를 넘어 보내지 못한 호출 수. 공유 문서를 지우고 다시 만들게 된
            병합 호출도 여기에 든다(그 원본의 처리는 성공한다).
        rejections: 실패한 시도와 입력 한도를 넘어 보내지 못한 호출의 이유별 횟수.
    """

    calls: int = 0
    attempts: int = 0
    recovered: int = 0
    failed: int = 0
    rejections: dict[str, int] = field(default_factory=dict)

    def lines(self) -> list[str]:
        """통계를 사람이 읽는 줄로 만든다.

        Returns:
            호출이 없었으면 빈 목록. 있었으면 호출·시도 수 한 줄과, 실패한 시도가 있을 때 이유별 횟수 한 줄.
        """
        if not self.calls:
            return []
        lines = [
            f"LLM 호출 {self.calls}회(시도 {self.attempts}회): "
            f"재시도 끝에 성공 {self.recovered}회, 끝내 실패 {self.failed}회"
        ]
        if self.rejections:
            reasons = ", ".join(
                f"{kind} {count}회" for kind, count in sorted(self.rejections.items(), key=lambda kv: (-kv[1], kv[0]))
            )
            lines.append(f"거부·오류 이유: {reasons}")
        return lines


class _SharedContentLost(_InvalidResponse):
    """직접 고치지 않은 공유 문서의 병합 결과에서 다른 기여 원본의 내용이 빠졌을 때 발생한다.

    재시도 대상이며, 끝내 실패하면 원본을 실패시키는 대신 문서를 지우고
    기여 원본들을 다시 컴파일한다(명세 5.4절).
    """


class DocOp(Enum):
    """문서별 작업 종류(명세 5.2절)."""

    CREATE = "create"
    APPEND = "append"
    REVISE = "revise"
    RETRACT = "retract"
    DELETE = "delete"


@dataclass
class _DocTask:
    """병합 전에 결정된 문서 하나의 작업.

    Attributes:
        fingerprint: 작업을 결정할 때 읽은 위키 파일의 지문(`file_fingerprint`). 반영 직전에 다시 비교한다.
        other_chars: 이 원본을 뺀 다른 기여 원본들의 저장된 기여분 길이 합.
        other_contents: 이 원본을 뺀 다른 기여 원본들의 저장된 기여분(병합 호출에 '반드시 유지'로 알린다).
        user_edited: 사용자가 이 문서에 손댄 적이 있는지(이번에 직접 고친 본문에서 출발했거나 DB에 기록됨).
        keep_file: True면 DB 기록만 지우고 파일의 본문은 그대로 둔다(직접 고친 문서의 빈 철회 결과).
            프론트매터에서는 컴파일러가 쓴 요약·원본 목록·모순 표시만 걷어낸다.
        rebuild: True면 다른 원본의 내용을 지킬 수 없어 문서를 지우고 기여 원본들을 다시 컴파일한다.
    """

    title: str
    op: DocOp
    path: str
    add: str | None
    current_body: str | None
    current_conflict_reason: str | None
    frontmatter: dict[str, Any] = field(default_factory=dict)
    retract: str | None = None
    others: list[str] = field(default_factory=list)
    edited: bool = False
    fingerprint: str = MISSING_FINGERPRINT
    other_chars: int = 0
    keep_file: bool = False
    rebuild: bool = False
    other_contents: list[str] = field(default_factory=list)
    user_edited: bool = False
    user_keys: bool = False


@dataclass
class _Unlinked:
    """지워지는 문서로 가는 링크를 풀어 다시 쓸, 손댄 적 없는 문서.

    Attributes:
        doc_id: 문서 id.
        title: 문서 제목.
        path: 위키 파일 경로.
        frontmatter: 그대로 다시 쓸 프론트매터.
        body: 링크를 푼 본문.
        targets: 남은 링크 대상들.
        fingerprint: 읽을 때의 파일 지문.
    """

    doc_id: int
    title: str
    path: str
    frontmatter: dict[str, Any]
    body: str
    targets: list[str]
    fingerprint: str


@dataclass
class _MergedDoc:
    """병합이 끝나 반영을 기다리는 문서 하나."""

    task: _DocTask
    result: MergeResult


class KnowledgeCompiler:
    """원본 파일을 1:N 위키 문서로 컴파일한다."""

    def __init__(
        self,
        raw_dir: str,
        wiki_dir: str,
        db: WikiDatabase,
        llm_client: JsonLLM,
        settings: CompilerSettings = CompilerSettings(),
    ) -> None:
        """컴파일러를 만든다.

        Args:
            raw_dir: 원본 디렉터리.
            wiki_dir: 위키 문서 디렉터리.
            db: 위키 메타데이터 DB.
            llm_client: `complete_json`을 제공하는 LLM.
            settings: 컴파일러 한도 설정.
        """
        self.raw_dir = raw_dir
        self.wiki_dir = wiki_dir
        self.db = db
        self.llm = llm_client
        self.settings = settings
        self.stats = CompileStats()
        # LLM 서버가 설정·계정 문제로 요청을 거부했으면 그 이유. 이후의 호출은 보내지 않는다.
        self.aborted: str | None = None
        # 이번 실행에서 아주 사라진 문서 제목들. 실행 끝에 `unlink_removed_pages`가 처리한다.
        self._removed_titles: set[str] = set()
        # 이번 실행에서 다음 실행으로 넘긴(해시를 비운) 원본이 있는지. 있으면 링크를 정리하지 않는다.
        self._requeued = False

    # ---- 공개 API ----

    def compile_source(self, source_key: str) -> bool:
        """원본 하나를 컴파일해 위키와 DB에 반영한다(전부 반영하거나 아무것도 반영하지 않음).

        Args:
            source_key: raw_dir 기준 원본 키('/' 구분).

        Returns:
            성공하면 True. 실패하면 사유를 stderr에 출력하고 False.
        """
        try:
            self._compile(source_key)
        except (SourceCompileError, WikiFileError, OSError, sqlite3.Error) as e:
            print(f"원본 컴파일 실패 ({source_key}): {e}", file=sys.stderr)
            return False
        return True

    def remove_source(self, source_key: str) -> bool:
        """삭제된 원본의 기여분을 철회하고 `sources` 행을 지운다(계획 호출은 없고, 철회 병합 호출은 있을 수 있다).

        Args:
            source_key: raw_dir 기준 원본 키('/' 구분).

        Returns:
            성공하거나 DB에 없는 키면 True. 실패하면 사유를 stderr에 출력하고 False
            (이때 `sources` 행과 기여분, 파일은 그대로 남는다).
        """
        try:
            source_id = self.db.get_source_id(source_key)
            if source_id is None:
                return True
            old = self.db.get_contributions_for_source(source_id)
            self._process(source_key, None, [], old)
        except (SourceCompileError, WikiFileError, OSError, sqlite3.Error) as e:
            print(f"원본 삭제 반영 실패 ({source_key}): {e}", file=sys.stderr)
            return False
        return True

    def update_index_file(self) -> None:
        """자리표시를 뺀 전체 문서를 제목순으로 나열한 INDEX.md를 쓴다.

        Returns:
            None.
        """
        lines = ["# Wiki Index", "", "Welcome to the Knowledge Wiki.", "", "## Documents", ""]
        for item in self.db.list_catalog():
            if not item["is_placeholder"]:
                lines.append(f"- [[{item['title']}]] : {item['summary'] or ''}")
        os.makedirs(self.wiki_dir, exist_ok=True)
        with open(os.path.join(self.wiki_dir, "INDEX.md"), "w", encoding="utf-8", newline="\n") as f:
            f.write("\n".join(lines) + "\n")

    def untracked_files(self) -> list[str]:
        """위키 폴더에 있지만 DB가 모르는 마크다운 파일을 찾는다.

        사용자가 손으로 만든 파일이거나, 원본이 사라진 뒤 지우지 않고 남겨 둔 파일이다(명세 5.4절).
        이런 파일은 목차와 뷰어에 나타나지 않는다.

        Returns:
            파일 이름 목록(이름순). `INDEX.md`와 DB에 문서로 등록된 파일은 뺀다.
        """
        if not os.path.isdir(self.wiki_dir):
            return []
        # 파일 이름의 대소문자는 운영체제의 규칙대로 견준다(Windows에서는 무시).
        tracked = {
            os.path.normcase(f"{item['title']}.md")
            for item in self.db.list_catalog() if not item["is_placeholder"]
        }
        tracked.add(os.path.normcase("INDEX.md"))
        return sorted(
            name for name in os.listdir(self.wiki_dir)
            if name.lower().endswith(".md") and os.path.normcase(name) not in tracked
            and os.path.isfile(os.path.join(self.wiki_dir, name))
        )

    # ---- 단계 ----

    def _compile(self, source_key: str) -> None:
        """읽기 → 계획 → 작업 결정 → 병합 → 반영을 수행한다. 실패는 예외로 알린다."""
        text, source_hash = self._read_source(source_key)
        source_id = self.db.get_source_id(source_key)
        old = self.db.get_contributions_for_source(source_id) if source_id is not None else {}
        planned = self._plan(source_key, text, old) if text.strip() else []
        self._process(source_key, source_hash, planned, old)

    def _process(
        self,
        source_key: str,
        source_hash: str | None,
        planned: list[tuple[str, str]],
        old: dict[str, str],
    ) -> None:
        """작업 결정 → 병합 → 반영. `source_hash`가 None이면 삭제된 원본으로 처리한다.

        병합 순서: 계획 문서(계획 순서) → OLD에만 있는 문서(제목순).
        직접 고치지 않은 공유 문서에서 다른 원본의 내용을 지킬 수 없으면(빈 철회 결과, 또는
        재시도 후에도 너무 짧은 결과) 문서를 지우고 다른 기여 원본들을 다시 컴파일되게 한다.
        개정 중이었다면 이 원본도 해시를 비워 다음 실행에서 다시 컴파일한다(명세 5.4절).
        """
        # 이 원본의 기여분이 이전과 같은 문서는 건드리지 않는다: 병합 호출이 없으면 그 문서의 내용을
        # 잃을 일도 없다. 파일이 사라졌으면 다시 만들어야 하므로 병합한다.
        tasks = [self._decide(source_key, title, content, old.get(title))
                 for title, content in planned if not self._is_unchanged(title, content, old.get(title))]
        new_titles = {title for title, _ in planned}
        tasks += [self._decide_old_only(source_key, title, old[title])
                  for title in sorted(old) if title not in new_titles]
        # 병합 호출에 알려 줄 링크 대상: 기존 문서 + 이 원본이 함께 다루는 문서(지울 문서는 제외).
        deleting = {task.title for task in tasks if task.op is DocOp.DELETE}
        linkable = sorted(
            ({item["title"] for item in self.db.list_catalog()}
             | {task.title for task in tasks}) - deleting
        )
        merged: list[_MergedDoc] = []
        deletions: list[_DocTask] = []
        for task in tasks:
            if task.op is DocOp.DELETE:
                deletions.append(task)
                continue
            task.other_contents = self._other_contents(task, source_key)
            m = self._merge(task, [t for t in linkable if t != task.title])
            if m is None:
                task.rebuild = True
                deletions.append(task)
            elif task.op is DocOp.RETRACT and self._is_empty_body(m.result.body):
                # 다른 기여 원본이 없는 철회는 사용자가 손댄 적 있는 문서뿐이다(명세 5.4절 개정):
                # 모델의 판단으로 사용자 글을 지우지 않도록 파일은 남기고 DB 기록만 지운다.
                # 단, 본문의 모든 줄이 이 원본의 기여분을 조금 고쳐 쓴 것뿐이면(코드도 남길 것이 없다고 보면) 지운다.
                # 프론트매터에 사용자가 넣은 키가 있으면 본문이 원본의 내용뿐이어도 파일을 남긴다.
                task.keep_file = not task.others and (
                    task.user_keys
                    or not self._only_source_text(
                        task.current_body or "", task.retract or "", near=True, title=task.title
                    )
                )
                deletions.append(task)
            else:
                merged.append(m)
        requeue = sorted({p for task in deletions for p in task.others})
        if source_hash is not None and any(t.rebuild and t.op is DocOp.REVISE for t in deletions):
            source_hash = ""  # 지운 문서에 이 원본의 내용도 다시 넣어야 하므로 다음 실행에서 다시 컴파일한다.
        self._apply(source_key, source_hash, merged, deletions, requeue)
        # 아주 사라진 문서(다시 만들려고 지운 공유 문서는 제외)는 실행 끝에 링크를 정리할 후보로 적어 둔다.
        self._removed_titles |= {task.title for task in deletions if not task.others}
        self._requeued = self._requeued or bool(requeue) or source_hash == ""
        for task in deletions:
            if task.keep_file:
                print(
                    f"경고 ({source_key}): 사용자가 직접 고친 문서 '{task.title}'에서 이 원본의 내용을 걷어내자 "
                    f"남는 내용이 없지만, 파일은 지우지 않고 본문을 그대로 두었습니다"
                    f"(머리말의 요약·원본 목록·모순 표시는 걷어냈습니다). "
                    f"이 파일은 이제 컴파일러가 추적하지 않습니다: {task.path}",
                    file=sys.stderr,
                )
            elif task.others:
                again = sorted({*task.others, source_key}) if source_hash == "" else task.others
                print(
                    f"경고 ({source_key}): 공유 문서 '{task.title}'의 병합 결과에 다른 원본의 내용이 "
                    f"남지 않아 문서를 삭제했습니다. "
                    f"다음 원본은 다음 실행에서 다시 컴파일되어 문서를 다시 만듭니다: {', '.join(again)}",
                    file=sys.stderr,
                )

    def _read_source(self, source_key: str) -> tuple[str, str]:
        """원본을 읽어 (텍스트, SHA-256 해시)를 반환한다.

        해시는 읽은 바이트로 계산하고, 텍스트는 줄바꿈을 `\\n`으로 정규화한다.
        """
        path = os.path.join(self.raw_dir, *source_key.split("/"))
        with open(path, "rb") as f:
            data = f.read()
        try:
            text = data.decode("utf-8-sig")
        except UnicodeDecodeError as e:
            raise SourceCompileError(f"원본이 UTF-8 형식이 아닙니다: {e}") from e
        return normalize_newlines(text), hashlib.sha256(data).hexdigest()

    def _plan(self, source_key: str, text: str, old: dict[str, str]) -> list[tuple[str, str]]:
        """계획 호출로 (정식 제목, 내용) 목록을 얻고 문서 수 한도를 적용한다.

        한도: 이전 기여 문서(`old`)는 모두 유지하고, 남은 자리에 새 문서를 계획 순서대로 넣는다.
        결과는 계획 순서를 따른다.
        """
        catalog = self.db.list_catalog()
        existing = [item["title"] for item in catalog]
        limit = self.settings.max_documents_per_source
        system, user = build_plan_prompt(text, catalog, sorted(old), limit)
        documents = self._call_llm(
            "계획", system, user, PlanResult, PLAN_SCHEMA_NAME,
            lambda result: self._resolve_plan(result, existing),
        )
        new_titles = [title for title, _ in documents if title not in old]
        room = max(0, limit - (len(documents) - len(new_titles)))
        dropped = new_titles[room:]
        if dropped:
            print(
                f"경고 ({source_key}): 문서 수 한도({limit}개)를 넘어 다음 문서를 제외했습니다: "
                f"{', '.join(dropped)}",
                file=sys.stderr,
            )
        return [(title, content) for title, content in documents if title not in dropped]

    def _resolve_plan(self, result: PlanResult, existing: list[str]) -> list[tuple[str, str]]:
        """계획의 제목을 정식 제목으로 맞추고 같은 제목의 내용을 합친다(InvalidTitleError는 재시도 대상)."""
        contents: dict[str, list[str]] = {}
        for doc in result.documents:
            title = resolve_title(doc.title, [*existing, *contents])
            wiki_path(self.wiki_dir, title)
            contents.setdefault(title, []).append(doc.content)
        return [(title, "\n\n".join(parts)) for title, parts in contents.items()]

    def _decide(
        self, source_key: str, title: str, content: str, retract: str | None = None
    ) -> _DocTask:
        """계획에 나온 문서 하나의 작업 종류와 병합 입력(현재 본문 등)을 정한다.

        `retract`(이 원본의 이전 기여분)가 있으면 개정, 아니면 생성/추가다. 본문이 비어 있는
        위키 파일은 없는 파일처럼 보고 DB `content`에서 출발한다(프론트매터는 보존).

        Args:
            source_key: 처리 중인 원본 키.
            title: 정식 제목.
            content: 이 원본이 그 문서에 새로 반영할 내용.
            retract: 이 원본의 이전 기여분(없으면 None).

        Returns:
            파일 지문, 다른 기여 원본 목록(`others`)과 그 기여분 길이, 사용자 수정 여부(`edited`)를
            담은 작업.
        """
        path = wiki_path(self.wiki_dir, title)
        wiki_file, fingerprint = self._read_existing(title, path)
        frontmatter = wiki_file.frontmatter if wiki_file is not None else {}
        row = self.db.get_document(title)
        conflict_reason = row["conflict_reason"] if row else None
        other_chars = self._other_chars(row, source_key)
        op = DocOp.REVISE if retract is not None else DocOp.APPEND
        others = ([p for p in self.db.list_contributor_paths(row["id"]) if p != source_key]
                  if row is not None else [])
        # 사용자가 프론트매터에 넣은 키가 있는 문서도 손댄 문서로 본다(지우고 다시 만들지 않는다).
        user_keys = self._user_keys(wiki_file)
        touched = bool(row and row["user_edited"]) or user_keys
        has_disk_body = wiki_file is not None and bool(wiki_file.body.strip())
        # DB 행이 없는 파일은 사용자가 만든 문서이므로 직접 고친 문서로 본다.
        edited = has_disk_body and (
            row is None or wiki_file.body.strip() != (row["content"] or "").strip()
        )
        exists = has_disk_body or (row is not None and not row["is_placeholder"])
        if exists and retract is not None and not others and not edited and not touched:
            # 이 원본만 기여했고 사용자가 손댄 적 없는 문서: 옛 본문을 모델에 보여 줄 이유가 없다.
            # 새 내용만으로 다시 써서 옛 내용이 남을 수 없게 한다.
            return _DocTask(title, DocOp.CREATE, path, content, None, None, frontmatter,
                            fingerprint=fingerprint, user_keys=user_keys)
        if has_disk_body:
            return _DocTask(title, op, path, content, wiki_file.body, conflict_reason, frontmatter,
                            retract, others, edited, fingerprint=fingerprint, user_keys=user_keys, other_chars=other_chars,
                            user_edited=edited or touched)
        if row is not None and not row["is_placeholder"]:
            return _DocTask(title, op, path, content, row["content"] or "", conflict_reason,
                            frontmatter, retract, others, fingerprint=fingerprint, user_keys=user_keys,
                            other_chars=other_chars, user_edited=touched)
        return _DocTask(title, DocOp.CREATE, path, content, None, None, frontmatter,
                        fingerprint=fingerprint, user_keys=user_keys)

    def _decide_old_only(self, source_key: str, title: str, retract: str) -> _DocTask:
        """이 원본이 이전에만 기여한 문서의 작업(철회 또는 삭제)을 정한다(명세 5.2절 표, 5.4절).

        다른 기여 원본이 있으면 철회. 유일한 기여 원본이면 디스크 본문과 DB `content`를
        strip 후 비교해 같거나 파일이 없으면(본문이 빈 파일 포함) 삭제, 다르면(사용자가 고침) 철회한다.
        사용자가 손댄 적 있는 문서(`user_edited`)는 본문이 같아도 삭제하지 않고 철회한다. 다만 본문의
        모든 줄이 이 원본의 기여분에 있어 걷어내면 남을 것이 없으면(`_only_source_text`) 삭제한다.
        철회 작업에는 다른 기여 원본 목록(`others`)과 사용자 수정 여부(`edited`)를 담는다.

        Args:
            source_key: 처리 중인(또는 삭제된) 원본 키.
            title: 문서 제목.
            retract: 이 원본의 이전 기여분.

        Returns:
            DELETE 또는 RETRACT 작업.

        Raises:
            SourceCompileError: 기여분이 가리키는 문서 행이 없을 때.
        """
        path = wiki_path(self.wiki_dir, title)
        row = self.db.get_document(title)
        if row is None:
            raise SourceCompileError(f"기여분이 가리키는 문서 '{title}'이(가) DB에 없습니다.")
        wiki_file, fingerprint = self._read_existing(title, path)
        frontmatter = wiki_file.frontmatter if wiki_file is not None else {}
        disk_body = wiki_file.body if wiki_file is not None and wiki_file.body.strip() else None
        db_body = row["content"] or ""
        edited = disk_body is not None and disk_body.strip() != db_body.strip()
        others = [p for p in self.db.list_contributor_paths(row["id"]) if p != source_key]
        user_keys = self._user_keys(wiki_file)
        if not others and not edited and not user_keys and (
            not row["user_edited"] or self._only_source_text(db_body, retract, title=title)
        ):
            return _DocTask(title, DocOp.DELETE, path, None, None, None, fingerprint=fingerprint, user_keys=user_keys)
        return _DocTask(title, DocOp.RETRACT, path, None,
                        disk_body if disk_body is not None else db_body, row["conflict_reason"],
                        frontmatter, retract, others, edited, fingerprint=fingerprint, user_keys=user_keys,
                        other_chars=self._other_chars(row, source_key),
                        user_edited=edited or user_keys or bool(row["user_edited"]))

    @staticmethod
    def _only_source_text(body: str, retract: str, near: bool = False, title: str | None = None) -> bool:
        """문서 본문이 한 원본의 기여분만으로 이루어져 있는지 코드로 확인한다.

        첫 줄의 문서 제목을 뺀 본문의 모든 줄이 기여분의 줄 또는 문장과 **같아야** 참이다(링크 문법,
        띄어쓰기, 목록·표·강조 기호의 차이는 무시). 기여분 어딘가에 들어 있는 낱말이라는 것만으로는
        같다고 보지 않으므로, 사용자가 쓴 짧은 메모·소제목·태그·코드도 남는 글로 센다. 모델이 문장을
        조금이라도 고쳐 쓴 문서는 거짓이 되어 철회 병합으로 넘어간다(안전한 쪽).

        `near`가 참이면 '같다' 대신 '거의 같다'로 본다: `NEAR_COPY_MIN_CHARS`자 이상인 문장은 기여분의 어떤
        문장과 낱말 하나의 끝에 붙은 조사 하나(`_PARTICLE_AT_WORD_END`)만 다르고 나머지 낱말과 띄어쓰기 자리가
        모두 같으면 통과한다. 모델이 조사
        하나를 빼거나 붙여 고쳐 쓴 문장을 받아들이기 위한 것으로, 모델이 '남는 내용이 없다'고 답한 뒤에만
        쓴다(명세 5.4절). 그 밖의 차이(낱말을 넣거나 빼거나 바꿈, 아라비아 숫자·기호, 앞뒤에 붙인 말)는 다른 글로 본다.
        낱말의 끝 글자만 보므로 조사와 글자가 같은 끝 글자(경기도→경기, 이십이→이십)는 구별하지 못한다.

        Args:
            body: 문서 본문.
            retract: 그 원본의 기여분.
            near: 조사 하나 정도가 다른 문장도 기여분의 문장으로 볼지.
            title: 문서 제목. 주면 첫 줄이 이 제목일 때만 제목 줄로 보고 건너뛴다.

        Returns:
            기여분을 걷어내면 제목 외에 남는 글이 없으면 True.
        """
        known_text: set[str] = set()
        known_symbols: set[str] = set()
        source_sentences: list[str] = []
        for line in retract.split("\n"):
            symbols, whole, sentences = KnowledgeCompiler._line_keys(line)
            known_symbols.add(symbols)
            known_text.update([whole, *(key for key, _ in sentences)])
            source_sentences.extend(text for _, text in sentences)

        spaced_known: set[str] = set()  # 기여분의 문장을 낱말 사이 한 칸으로 적은 모양.
        # 기여분의 문장에서 조사 하나를 뺀 모양. 처음 필요할 때 만들고, 문장마다 낱말 수만큼 생기므로 해시만 보관한다.
        reduced: set[int] = set()

        def known(key: str, text: str) -> bool:
            if key in known_text:
                return True
            if not near or len(key) < NEAR_COPY_MIN_CHARS:
                return False
            if not spaced_known:
                for source in source_sentences:
                    spaced_known.add(" ".join(KnowledgeCompiler._words(source)))
                    reduced.update(map(hash, KnowledgeCompiler._without_one_particle(source)))
            return hash(" ".join(KnowledgeCompiler._words(text))) in reduced or any(
                variant in spaced_known for variant in KnowledgeCompiler._without_one_particle(text)
            )

        title_seen = False
        for line in body.split("\n"):
            if not line.strip():
                continue
            if not title_seen:
                title_seen = True
                if line.startswith("# ") and (
                    title is None or _key(line[2:]) == _key(display_title(title))
                ):
                    continue
            symbols, whole, sentences = KnowledgeCompiler._line_keys(line)
            if symbols:
                if symbols not in known_symbols:
                    return False
            elif whole not in known_text and not all(known(k, s) for k, s in sentences):
                return False
        return True

    @staticmethod
    def _words(sentence: str) -> list[str]:
        """한 문장을 강조·표 기호를 뗀 낱말 목록으로 나눈다.

        Args:
            sentence: 본문 또는 기여분의 한 문장.

        Returns:
            공백으로 나눈 낱말들(링크는 라벨로 바꾸고, 기호만 있던 낱말은 뺀다).
        """
        return [w for w in (_EMPHASIS_MARKS.sub("", word) for word in _plain(sentence).split()) if w]

    @staticmethod
    def _without_one_particle(sentence: str) -> set[str]:
        """한 문장에서 낱말 끝의 조사 하나를 뺀 모양들을 돌려준다.

        Args:
            sentence: 본문 또는 기여분의 한 문장.

        Returns:
            조사로 끝나는 낱말마다 그 조사 하나만 뺀 문장(낱말 사이 한 칸). 조사를 뗀 나머지가 낱말답지 않거나
            (`_PARTICLE_AT_WORD_END`) 문장의 낱말이 `NEAR_COPY_MAX_WORDS`개를 넘으면 만들지 않는다.
        """
        words = KnowledgeCompiler._words(sentence)
        variants: set[str] = set()
        if len(words) > NEAR_COPY_MAX_WORDS:
            return variants
        for index, word in enumerate(words):
            match = _PARTICLE_AT_WORD_END.match(word)
            if match is None:
                continue
            shorter = [*words[:index], match.group(1) + match.group(3), *words[index + 1:]]
            variants.add(" ".join(shorter))
        return variants

    @staticmethod
    def _line_keys(line: str) -> tuple[str, str, list[tuple[str, str]]]:
        """한 줄을 `_only_source_text`가 비교할 열쇠로 바꾼다.

        Args:
            line: 본문 또는 기여분의 한 줄.

        Returns:
            (기호만 있는 줄이면 공백을 뺀 줄 그대로이고 아니면 빈 문자열, 줄 전체의 열쇠, 문장별 (열쇠, 문장) 목록).
            소제목 표시(`#`)와 목록 기호는 떼고 비교한다.
        """
        core = re.sub(r"^\s*#{1,6}\s+", "", _LIST_MARKER.sub("", line))
        whole = _key(core)
        if not re.sub(r"[-:=]", "", whole):
            return re.sub(r"\s+", "", line), "", []
        return "", whole, [(_key(s), s) for s in _SENTENCE_END.split(core) if _key(s)]

    def _is_unchanged(self, title: str, content: str, previous: str | None) -> bool:
        """이 원본이 문서에 반영할 내용이 이전 기여분과 같아 병합할 필요가 없는지 확인한다.

        Args:
            title: 문서 제목.
            content: 이번에 반영할 내용.
            previous: 이 원본의 이전 기여분(없으면 None).

        Returns:
            공백 차이를 빼고 같고, 본문이 있는 위키 파일이 디스크에 있으면 True.
        """
        if previous is None or " ".join(previous.split()) != " ".join(content.split()):
            return False
        wiki_file = read_wiki_file(wiki_path(self.wiki_dir, title))
        return wiki_file is not None and bool(wiki_file.body.strip())

    def _other_contents(self, task: _DocTask, source_key: str) -> list[str]:
        """병합 호출에 '반드시 유지'로 알려 줄 다른 원본들의 기여분을 구한다(추가·개정·철회 모두).

        Args:
            task: 문서 작업.
            source_key: 제외할 원본 키.

        Returns:
            다른 원본들의 기여분 목록. 문서 행이 없으면 빈 목록.
        """
        row = self.db.get_document(task.title)
        return self.db.list_other_contributions(row["id"], source_key) if row else []

    def _other_chars(self, row: dict[str, Any] | None, source_key: str) -> int:
        """문서에 대한 다른 원본들의 저장된 기여분 길이 합을 구한다.

        Args:
            row: 문서 행(없으면 None).
            source_key: 제외할 원본 키.

        Returns:
            길이 합. 문서 행이 없으면 0.
        """
        if row is None:
            return 0
        return sum(len(c) for c in self.db.list_other_contributions(row["id"], source_key))

    def _read_existing(self, title: str, path: str) -> tuple[WikiFile | None, str]:
        """위키 파일의 지문을 구한 뒤 파일을 읽고, 프론트매터를 해석할 수 없으면 경고한다.

        지문을 먼저 구하므로, 그 사이에 파일이 바뀌면 반영 직전 비교에서 반드시 불일치가 난다.

        Args:
            title: 문서 제목(경고용).
            path: 위키 파일 경로.

        Returns:
            (WikiFile 또는 파일이 없으면 None, 읽기 시점의 지문).
        """
        fingerprint = file_fingerprint(path)
        wiki_file = read_wiki_file(path)
        if wiki_file is not None and wiki_file.frontmatter_error:
            print(
                f"경고: '{title}' 문서의 프론트매터를 해석할 수 없어 사용자 키가 유실될 수 있습니다: {path}",
                file=sys.stderr,
            )
        return wiki_file, fingerprint

    @staticmethod
    def _user_keys(wiki_file: WikiFile | None) -> bool:
        """위키 파일의 프론트매터에 사용자가 손댄 흔적이 있는지 확인한다.

        Args:
            wiki_file: 읽은 위키 파일(없으면 None).

        Returns:
            컴파일러가 관리하지 않는 키가 있거나, 프론트매터 블록을 해석할 수 없으면 True.
            컴파일러는 해석할 수 없는 블록을 쓰지 않으므로 그런 블록은 사용자가 고친 것이다.
        """
        return wiki_file is not None and (
            wiki_file.frontmatter_error or has_user_keys(wiki_file.frontmatter)
        )

    @staticmethod
    def _is_empty_body(body: str) -> bool:
        """`#`으로 시작하는 줄과 빈 줄을 빼면 남는 내용이 없는지 확인한다."""
        return all(not line.strip() or line.strip().startswith("#") for line in body.splitlines())

    def _merge(self, task: _DocTask, link_titles: list[str]) -> _MergedDoc | None:
        """병합 호출로 문서 하나의 새 본문을 만든다.

        Args:
            task: 병합 작업.
            link_titles: 본문에서 링크할 수 있는 다른 문서 제목들.

        Returns:
            병합 결과. 직접 고치지 않은 공유 문서에서 모든 시도가 다른 원본의 내용을
            지키지 못했으면 None(호출한 쪽이 문서를 지우고 기여 원본들을 다시 컴파일한다).
            실패 이유가 시도마다 섞여 있으면 문서를 지우지 않고 예외를 올린다.

        Raises:
            SourceCompileError: 그 밖의 이유로 모든 시도가 실패했을 때.
        """
        system, user = build_merge_prompt(
            task.title, task.current_body, task.retract, task.add, task.current_conflict_reason,
            link_titles, task.other_contents,
        )
        try:
            result = self._call_llm(
                f"병합({task.title})", system, user, MergeResult, MERGE_SCHEMA_NAME,
                lambda r: self._check_merge(task, r),
            )
        except SourceCompileError as e:
            # 문서를 지우고 다시 만드는 것은 모든 시도가 같은 이유(다른 원본의 내용 유실)로 실패했을 때뿐이다.
            if e.errors and all(isinstance(err, _SharedContentLost) for err in e.errors):
                return None
            raise
        return _MergedDoc(task, result)

    @staticmethod
    def _check_merge(task: _DocTask, result: MergeResult) -> MergeResult:
        """병합 응답의 줄바꿈과 제목 줄을 정규화하고 추가 검증을 한다(명세 5.3절).

        본문 첫 줄은 `# 표시 제목`(밑줄 → 공백)으로 고정하고, 제목과 같은 소제목은 지운다.

        - 생성·추가·개정: 제목 줄 외에 내용이 없는 본문은 잘못된 응답이다.
        - 철회: 빈 본문이 유효하다. 단, 다른 기여 원본이 남은 문서를 사용자가 직접 고쳤다면
          빈 결과는 잘못된 응답이다(명세 5.4절 개정).
        - 추가: 결과가 기존 본문 길이의 `APPEND_MIN_LENGTH_RATIO` 미만이면 잘못된 응답이다.
        - 생성·추가·개정: 새로 반영할 내용의 문장 가운데 결과에서 빠진 것이 `ADD_MAX_MISSING_RATIO`를
          넘으면 잘못된 응답이다(문장이 `ADD_MIN_SENTENCES_FOR_SLACK`개 이상이면 한 문장은 허용).
        - 사용자가 손댄 적 있는 문서(`user_edited`)는 어떤 경우에도 지우고 다시 만들지 않는다.
        - 모든 병합: 다른 원본이 기여한 문장이 병합 전 본문에 있었는데 결과에서 사라지면 잘못된 응답이다.
          개정·철회에서 직접 고치지 않은 문서라면 이것도 `_SharedContentLost`로 알린다.
        - 개정·철회: 다른 기여 원본이 있으면 결과가 그 기여분 길이 합의
          `SHARED_MIN_LENGTH_RATIO` 미만일 때 잘못된 응답이다. 직접 고치지 않은 문서라면
          `_SharedContentLost`로 알려, 끝내 실패했을 때 문서를 다시 만들 수 있게 한다.
          단, 직접 고치지 않은 문서의 빈 철회 결과는 바로 받아들인다(삭제 후 재컴파일, 명세 5.4절).

        Args:
            task: 병합 작업.
            result: 검증할 병합 응답.

        Returns:
            본문 줄바꿈과 제목 줄을 정규화한 병합 응답.

        Raises:
            _InvalidResponse: 검증에 실패했을 때(재시도 대상).
        """
        result = result.model_copy(
            update={"body": normalize_headings(task.title, normalize_newlines(result.body))}
        )
        body = result.body
        empty = KnowledgeCompiler._is_empty_body(body)
        if task.op is DocOp.RETRACT:
            if task.others and task.user_edited and empty:
                raise _InvalidResponse(
                    f"철회 결과가 사용자가 직접 고친 공유 문서 '{task.title}'의 내용을 모두 지웁니다.",
                    "빈 본문",
                )
            if task.others and empty:
                return result
        elif empty:
            raise _InvalidResponse("병합 결과 본문에 제목 외의 내용이 없습니다.", "빈 본문")
        leftover = KnowledgeCompiler._leftover_retracted(task, body)
        if leftover:
            raise _InvalidResponse(
                f"걷어낼 내용의 다음 문장이 결과에 그대로 남아 있습니다: '{leftover}'. "
                "이 문장은 같은 원본의 옛 내용이므로 문서에서 제거해야 합니다.",
                "걷어낼 문장이 남음",
            )
        current = task.current_body or ""
        if task.op is DocOp.APPEND and len(body) < APPEND_MIN_LENGTH_RATIO * len(current):
            raise _InvalidResponse(
                f"병합 결과({len(body)}자)가 기존 본문({len(current)}자)의 "
                f"{APPEND_MIN_LENGTH_RATIO:.0%} 미만입니다.",
                "추가 결과가 너무 짧음",
            )
        if (task.op in (DocOp.REVISE, DocOp.RETRACT) and task.other_chars
                and len(body.strip()) < SHARED_MIN_LENGTH_RATIO * task.other_chars):
            detail = (
                f"병합 결과({len(body.strip())}자)가 다른 기여 원본들의 기여분({task.other_chars}자)의 "
                f"{SHARED_MIN_LENGTH_RATIO:.0%} 미만입니다(다른 원본의 내용 유실)."
            )
            if not task.user_edited:
                raise _SharedContentLost(detail, "공유 문서 결과가 너무 짧음")
            raise _InvalidResponse(
                f"{detail} 사용자가 직접 고친 문서 '{task.title}'는 자동으로 다시 만들지 않습니다. "
                f"문서에 다른 원본({', '.join(task.others)})의 내용을 직접 보충하거나, "
                f"그 원본 파일을 수정해 다시 컴파일되게 한 뒤 다시 실행하세요.",
                "공유 문서 결과가 너무 짧음",
            )
        lost = KnowledgeCompiler._lost_kept(task, body)
        if lost:
            detail = (
                f"다른 원본이 기여한 다음 문장이 결과에서 사라졌습니다: '{lost}'. "
                "이 문장은 다른 원본의 내용이므로 고치거나 지우지 말고 그대로 남겨야 합니다. "
                "새 내용과 모순되면 둘 다 남기고 모순으로 표시하세요."
            )
            if task.op in (DocOp.REVISE, DocOp.RETRACT) and not task.user_edited:
                raise _SharedContentLost(detail, "다른 원본의 문장이 사라짐")
            raise _InvalidResponse(detail, "다른 원본의 문장이 사라짐")
        missing, total = KnowledgeCompiler._missing_added(task, body)
        allowed = max(int(ADD_MAX_MISSING_RATIO * total), 1 if total >= ADD_MIN_SENTENCES_FOR_SLACK else 0)
        if len(missing) > allowed:
            raise _InvalidResponse(
                f"새로 반영할 내용의 문장 {total}개 가운데 {len(missing)}개가 결과에서 빠졌습니다. "
                f"빠진 문장: {' / '.join(repr(s) for s in missing)}. "
                "새로 반영할 내용은 소제목과 목록을 포함해 빠짐없이 문서에 넣어야 합니다.",
                "새 내용이 빠짐",
            )
        return result

    @staticmethod
    def _leftover_retracted(task: _DocTask, body: str) -> str | None:
        """걷어내야 할 문장이 병합 결과에 글자 그대로 남아 있는지 찾는다.

        '걷어낼 내용'의 문장 가운데 새로 반영할 내용에도, 다른 원본의 기여분에도 없는 것이
        결과 본문에 그대로 있으면 걷어내기가 이루어지지 않은 것이다. 공백 차이는 무시하고,
        링크 문법의 차이도 무시한다. 제목 줄과 `MIN_LEFTOVER_CHARS`보다 짧은 문장은 검사하지 않는다.
        다른 말로 바꿔 남긴 것은 잡지 못한다.

        Args:
            task: 병합 작업(개정·철회일 때만 검사한다).
            body: 정규화된 병합 결과 본문.

        Returns:
            남아 있는 첫 문장. 없으면 None.
        """
        if task.op not in (DocOp.REVISE, DocOp.RETRACT) or not task.retract:
            return None
        keep = _key("\n".join([task.add or "", *task.other_contents]))
        result = _key(body)
        for sentence in _sentences(task.retract):
            if _key(sentence) not in keep and _key(sentence) in result:
                return sentence
        return None

    @staticmethod
    def _missing_added(task: _DocTask, body: str) -> tuple[list[str], int]:
        """새로 반영할 내용의 문장 가운데 병합 결과에 글자 그대로 없는 것을 찾는다.

        링크 문법·밑줄·공백·목록 기호의 차이는 무시한다. 제목 줄과 짧은 문장은 세지 않는다.

        Args:
            task: 병합 작업.
            body: 정규화된 병합 결과 본문.

        Returns:
            (결과에 없는 문장 목록, 검사한 문장 수). 새로 반영할 내용이 없으면 ([], 0).
        """
        sentences = _sentences(task.add or "")
        result = _key(body)
        return [s for s in sentences if _key(s) not in result], len(sentences)

    @staticmethod
    def _lost_kept(task: _DocTask, body: str) -> str | None:
        """다른 원본이 기여한 문장이 병합 결과에서 사라졌는지 찾는다.

        다른 원본들의 기여분 문장 가운데 병합 전 본문에 글자 그대로 있던 것은 결과에도
        그대로 있어야 한다. 링크가 걸리거나 풀린 것, 공백 차이는 같은 문장으로 본다.
        병합 전 본문에 없던 문장(사용자가 직접 지웠거나 고쳐 쓴 것)은 요구하지 않는다.

        Args:
            task: 병합 작업.
            body: 정규화된 병합 결과 본문.

        Returns:
            사라진 첫 문장. 없으면 None.
        """
        if not task.other_contents or not task.current_body:
            return None
        before = _key(task.current_body)
        result = _key(body)
        for content in task.other_contents:
            for sentence in _sentences(content):
                if _key(sentence) in before and _key(sentence) not in result:
                    return sentence
        return None

    def _call_llm(
        self,
        label: str,
        system: str,
        user: str,
        model: type[_M],
        schema_name: str,
        check: Callable[[_M], _T],
    ) -> _T:
        """입력 한도를 확인하고, 검증에 성공할 때까지 호출을 최대 1 + max_retries회 시도한다.

        응답이 검증에서 거부되면(규격 불일치 포함) 다음 시도의 user 프롬프트 끝에 거부 이유를 덧붙인다.
        같은 요청을 그대로 다시 보내면 같은 답이 나오기 쉽기 때문이다. 통신 오류는 덧붙이지 않는다.

        서버가 설정·계정 문제(`FATAL_STATUS_CODES`)로 거부하면 다시 시도하지 않고 `aborted`에 이유를
        남긴다. 그 뒤의 호출은 서버로 보내지 않고 바로 실패한다.

        Raises:
            SourceCompileError: 입력 한도 초과, 모든 시도 실패, 또는 설정·계정 문제로 중단됨.
        """
        if self.aborted is not None:
            raise SourceCompileError(f"앞선 호출이 거부되어 중단했습니다: {self.aborted}")
        size = len(system) + len(user)
        self.stats.calls += 1
        if size > self.settings.max_input_chars:
            self.stats.failed += 1
            self.stats.rejections["입력 한도 초과"] = self.stats.rejections.get("입력 한도 초과", 0) + 1
            raise SourceCompileError(
                f"{label} 호출 입력이 {size}자로 한도({self.settings.max_input_chars}자)를 넘습니다."
            )
        attempts = 1 + self.settings.max_retries
        last_error: Exception | None = None
        errors: list[Exception] = []
        feedback = ""
        for _ in range(attempts):
            self.stats.attempts += 1
            try:
                raw = self.llm.complete_json(
                    system, user + feedback, model.model_json_schema(), schema_name
                )
                checked = check(model.model_validate(raw))
                if errors:
                    self.stats.recovered += 1
                return checked
            except Exception as e:  # LLM 통신 오류와 응답 검증 실패를 모두 재시도한다.
                status = getattr(e, "status_code", None)
                if status in FATAL_STATUS_CODES:
                    kind = f"설정·계정 오류(HTTP {status})"
                    self.stats.rejections[kind] = self.stats.rejections.get(kind, 0) + 1
                    self.stats.failed += 1
                    self.aborted = f"HTTP {status}: {e}"
                    raise SourceCompileError(
                        f"{label} 호출을 LLM 서버가 거부했습니다(다시 시도하지 않음): {e}", [e]
                    ) from e
                last_error = e
                errors.append(e)
                kind = self._rejection_kind(e)
                self.stats.rejections[kind] = self.stats.rejections.get(kind, 0) + 1
                if isinstance(e, (_InvalidResponse, ValidationError)):
                    feedback = (
                        f"\n\n## 이전 응답이 거부된 이유\n{e}\n"
                        "이 문제를 고쳐서 다시 응답하세요."
                    )
        self.stats.failed += 1
        raise SourceCompileError(
            f"{label} 호출이 {attempts}회 모두 실패했습니다: {last_error}", errors
        ) from last_error

    @staticmethod
    def _rejection_kind(error: Exception) -> str:
        """실패한 시도를 통계용 이유로 분류한다.

        Args:
            error: 시도에서 난 예외.

        Returns:
            검증 거부는 그 분류, 규격 불일치·잘못된 제목은 고정된 이름, 그 밖(통신 오류, 잘리거나
            JSON이 아닌 응답)은 예외 종류를 붙인 '호출 오류'.
        """
        if isinstance(error, _InvalidResponse):
            return error.kind
        if isinstance(error, ValidationError):
            return "규격 불일치"
        if isinstance(error, InvalidTitleError):
            return "잘못된 제목"
        return f"호출 오류({type(error).__name__})"

    def _apply(
        self,
        source_key: str,
        source_hash: str | None,
        merged: list[_MergedDoc],
        deletions: list[_DocTask],
        requeue: list[str],
    ) -> None:
        """DB 트랜잭션 하나 안에서 문서·기여분·링크·삭제·해시를 반영하고 마지막에 파일을 쓰고 지운다.

        `source_hash`가 None이면 원본 해시를 기록하는 대신 `sources` 행을 지운다.
        `requeue`의 원본들은 저장된 해시를 비워 다음 실행에서 다시 컴파일되게 한다.
        `keep_file`인 삭제 작업은 DB 기록만 지우고 파일의 본문은 그대로 둔다(프론트매터의 컴파일러 항목만 걷어낸다).
        파일 작업에서 예외가 나면 트랜잭션 전체가 롤백된다. 예외는 잡지 않고 올린다.

        Raises:
            SourceCompileError: 작업을 결정한 뒤 위키 파일이 바뀌었을 때(아무것도 반영하지 않음).
        """
        self._verify_unchanged([m.task for m in merged] + deletions)
        own_titles = [m.task.title for m in merged]
        all_titles = [item["title"] for item in self.db.list_catalog()]
        all_titles += [t for t in own_titles if t not in all_titles]
        # 링크는 이미 있는 제목(이번에 쓰는 문서 포함)과, 병합 전 본문에 이미 있던 대상(사용자가 직접
        # 써 둔 링크 등)으로만 허용한다. 모델이 지어낸 대상은 링크를 풀어 미작성 문서가 쌓이지 않게 한다.
        # 모델이 새로 건 링크는 표시 글자가 대상 문서를 이름으로 가리킬 때만 남긴다(제목과 같거나 포함
        # 관계이거나, 대상 본문에서 제목 뒤 괄호에 적힌 별칭). 병합 전 본문에 있던 링크는 그대로 둔다.
        new_bodies = {m.task.title: m.result.body for m in merged}
        target_bodies: dict[str, str] = {}

        def target_body(title: str) -> str:
            if title not in target_bodies:
                row = self.db.get_document(title)
                target_bodies[title] = new_bodies.get(title) or (row["content"] if row else "") or ""
            return target_bodies[title]

        bodies: dict[str, tuple[str, list[str]]] = {}
        for m in merged:
            before = m.task.current_body or ""
            already = rewrite_links(before, all_titles)[1]
            had = link_pairs(before, all_titles)
            bodies[m.task.title] = rewrite_links(
                m.result.body.strip(), all_titles, allowed={*all_titles, *already},
                keep=lambda title, label, had=had: (
                    (title, label) in had or label_names_title(title, label, target_body(title))
                ),
                # 병합 전 본문에 있던 끼워 넣기만 그대로 둔다. 모델이 새로 넣은 `![[...]]`는 링크처럼 검사한다.
                embeds=embed_targets(before),
            )
        now = int(time.time())

        with self.db.transaction():
            doc_ids: dict[str, int] = {}
            for m in merged:
                r = m.result
                doc_ids[m.task.title] = self.db.upsert_document(
                    m.task.title, f"{m.task.title}.md", bodies[m.task.title][0], now,
                    summary=self._summary(r),
                    has_conflict=1 if r.conflict_detected else 0,
                    conflict_reason=r.conflict_reason if r.conflict_detected else None,
                    user_edited=1 if m.task.user_edited else 0,
                )
            if source_hash is not None:
                source_id = self.db.upsert_source(source_key, source_hash)
            else:
                source_id = self.db.get_source_id(source_key)
                if source_id is None:
                    raise SourceCompileError("DB에 원본 행이 없습니다.")
            for m in merged:
                if m.task.op is DocOp.RETRACT:
                    self.db.delete_contribution(source_id, doc_ids[m.task.title])
                else:
                    self.db.set_contribution(source_id, doc_ids[m.task.title], m.task.add or "")
            for title, (_, targets) in bodies.items():
                self._replace_links(doc_ids[title], title, targets, now)
            self._delete_documents(deletions, now)
            for path in requeue:
                self.db.upsert_source(path, "")
            if source_hash is None:
                self.db.delete_source(source_key)
            if merged or deletions:
                self.db.delete_orphan_placeholders()
            for task in deletions:
                if task.keep_file:
                    # 본문은 그대로 두고, 지워진 내용을 설명하는 요약·원본 목록·모순 표시만 걷어낸다.
                    # 실패할 수 있는 쓰기이므로 다른 파일을 쓰거나 지우기 전에 한다.
                    strip_compiler_keys(task.path)
            for m in merged:
                r = m.result
                frontmatter = build_frontmatter(
                    m.task.frontmatter, m.task.title, self._summary(r),
                    self.db.list_contributor_paths(doc_ids[m.task.title]),
                    r.conflict_detected, r.conflict_reason,
                )
                write_wiki_file(m.task.path, frontmatter, bodies[m.task.title][0])
            for task in deletions:
                if task.keep_file:
                    continue
                try:
                    os.remove(task.path)
                except FileNotFoundError:
                    pass

    def unlink_removed_pages(self) -> list[str]:
        """이번 실행에서 사라진 뒤 돌아오지 않은 문서로 가는 링크를, 손댄 적 없는 문서에서 푼다.

        모든 원본을 처리한 뒤에 한 번 부른다. 원본 하나를 처리할 때 바로 풀면, 같은 실행의 다른 원본이
        그 문서를 다시 만드는 경우(원본 파일의 이름을 바꾼 경우 등) 링크를 영영 잃는다. 사라진 문서가
        다시 생겼거나(자리표시가 아님) 아무도 링크하지 않으면 할 일이 없다. 손댄 문서의 링크는 그대로 두며,
        그 대상은 자리표시("미작성")로 남는다. 모델 호출은 없다.

        문서마다 따로 반영한다. 고쳐 쓸 파일이 읽은 뒤에 바뀌었거나 쓰기가 실패한 문서는 사유를 stderr에
        출력하고 그 문서의 DB 기록만 되돌린다(그 문서의 링크는 미작성으로 남고, 나머지 문서는 계속 처리한다).
        이번 실행에서 다음 실행으로 넘긴 원본이 있으면(공유 문서를 다시 만드는 경우) 아무것도 풀지 않는다.
        그 원본이 사라진 문서를 다시 만들 수 있기 때문이다.

        Returns:
            링크를 풀어 다시 쓴 문서의 제목들(제목순).
        """
        removed, self._removed_titles = self._removed_titles, set()
        if self._requeued:
            return []
        gone = set()
        for title in removed:
            row = self.db.get_document(title)
            if row is not None and row["is_placeholder"]:
                gone.add(title)
        if not gone:
            return []
        done: list[str] = []
        try:
            all_titles = [item["title"] for item in self.db.list_catalog()]
            unlinked = self._unlink_gone(gone, all_titles, set())
        except (WikiFileError, OSError, sqlite3.Error) as e:
            print(f"경고: 지워진 문서로 가는 링크를 정리하지 못했습니다(미작성으로 남습니다): {e}", file=sys.stderr)
            return []
        now = int(time.time())
        for u in unlinked:
            # 문서마다 따로 반영한다: 한 문서의 쓰기가 실패해도 그 문서의 DB 기록만 되돌아가므로
            # 파일과 DB가 어긋나지 않는다.
            try:
                with self.db.transaction():
                    self.db.update_document_content(u.doc_id, u.body, now)
                    self._replace_links(u.doc_id, u.title, u.targets, now)
                    if file_fingerprint(u.path) != u.fingerprint:
                        raise SourceCompileError("링크를 정리하는 중에 파일이 수정되었습니다.")
                    write_wiki_file(u.path, u.frontmatter, u.body)
                done.append(u.title)
            except (SourceCompileError, WikiFileError, OSError, sqlite3.Error) as e:
                print(
                    f"경고: 문서 '{u.title}'에서 지워진 문서로 가는 링크를 정리하지 못했습니다"
                    f"(그 링크는 미작성으로 남습니다): {e} ({u.path})",
                    file=sys.stderr,
                )
        try:
            with self.db.transaction():
                self.db.delete_orphan_placeholders()
        except sqlite3.Error as e:
            print(f"경고: 쓰이지 않는 미작성 문서를 정리하지 못했습니다: {e}", file=sys.stderr)
        return sorted(done)

    def _unlink_gone(self, gone: set[str], all_titles: list[str], skip: set[str]) -> list[_Unlinked]:
        """사라진 문서를 링크하는, 손댄 적 없는 다른 문서들에서 그 링크를 푼 결과를 만든다(쓰지는 않는다).

        손댄 적 없는 문서란 `user_edited`가 0이고, 디스크 본문이 DB 본문과 같고, 프론트매터에 사용자 키가
        없는(해석할 수 있는) 문서다. 그런 문서의 링크는 모두 모델이 건 것이다. 코드 안의 `[[...]]`와
        끼워 넣기는 그대로 둔다.

        Args:
            gone: 이번에 아주 사라지는 문서 제목들.
            all_titles: 현재의 전체 제목(링크 대상의 정식 표기를 찾는 데 쓴다).
            skip: 이번 작업에서 따로 쓰거나 지우는 문서 제목들.

        Returns:
            링크를 풀어 다시 쓸 문서들.
        """
        result: list[_Unlinked] = []
        seen: set[str] = set(skip)
        allowed = set(all_titles) - gone
        for gone_title in sorted(gone):
            target = self.db.get_document(gone_title)
            if target is None:
                continue
            for linking in self.db.get_backlinks(target["id"]):
                title = linking["title"]
                if title in seen:
                    continue
                seen.add(title)
                row = self.db.get_document(title)
                if row is None or row["is_placeholder"] or row["user_edited"]:
                    continue
                path = wiki_path(self.wiki_dir, title)
                fingerprint = file_fingerprint(path)
                try:
                    wiki_file = read_wiki_file(path)
                except WikiFileError:
                    continue
                if (wiki_file is None or self._user_keys(wiki_file)
                        or wiki_file.body.strip() != (row["content"] or "").strip()):
                    continue
                body, targets = rewrite_links(wiki_file.body, all_titles, allowed=allowed)
                if body != wiki_file.body:
                    result.append(_Unlinked(
                        int(row["id"]), title, path, wiki_file.frontmatter, body, targets, fingerprint
                    ))
        return result

    @staticmethod
    def _verify_unchanged(tasks: list[_DocTask]) -> None:
        """작업을 결정할 때 읽은 위키 파일이 그 뒤로 바뀌지 않았는지 확인한다(명세 5.6절).

        Args:
            tasks: 반영할(쓰거나 지우거나 기록을 지울) 문서 작업들.

        Raises:
            SourceCompileError: 지문이 달라진 파일이 하나라도 있을 때.
        """
        for task in tasks:
            if file_fingerprint(task.path) != task.fingerprint:
                raise SourceCompileError(
                    f"컴파일 중에 파일이 수정되었습니다: 문서 '{task.title}' ({task.path}). "
                    "이 원본은 반영하지 않았으며 다음 실행에서 다시 처리합니다."
                )

    def _delete_documents(self, deletions: list[_DocTask], now: int) -> None:
        """삭제 대상 문서를 지우거나, 다른 문서가 링크하면 자리표시로 바꾼다(명세 5.4절).

        들어오는 링크를 셀 때 자기 자신과 같은 작업에서 삭제되는 문서에서 오는 링크는 무시한다.
        자리표시로 바꿀 때는 본문·요약·충돌을 비우고, 나가는 링크와 모든 기여분을 지운다.
        """
        ids = {task.title: self._document_id(task.title) for task in deletions}
        deleting = set(ids.values())
        for task in deletions:
            doc_id = ids[task.title]
            linked = any(b["id"] not in deleting for b in self.db.get_backlinks(doc_id))
            if not linked:
                self.db.delete_document(doc_id)
                continue
            self.db.upsert_document(task.title, f"{task.title}.md", "", now, summary=None,
                                    has_conflict=0, conflict_reason=None, is_placeholder=1)
            self.db.clear_document_links(doc_id)
            for path in self.db.list_contributor_paths(doc_id):
                source_id = self.db.get_source_id(path)
                if source_id is not None:
                    self.db.delete_contribution(source_id, doc_id)

    def _document_id(self, title: str) -> int:
        """문서 id를 반환한다. 행이 없으면 SourceCompileError."""
        row = self.db.get_document(title)
        if row is None:
            raise SourceCompileError(f"문서 '{title}'이(가) DB에 없습니다.")
        return int(row["id"])

    def _replace_links(self, doc_id: int, title: str, targets: list[str], now: int) -> None:
        """문서의 나가는 링크를 교체하고, 없는 대상은 자리표시로 만든다(자기 링크 제외)."""
        self.db.clear_document_links(doc_id)
        for target in targets:
            if target == title:
                continue
            row = self.db.get_document(target)
            target_id = row["id"] if row else self.db.upsert_document(
                target, f"{target}.md", "", now, is_placeholder=1
            )
            self.db.add_link(doc_id, target_id)

    @staticmethod
    def _summary(result: MergeResult) -> str:
        """요약의 공백류(줄바꿈 포함)를 공백 하나로 합쳐 한 줄로 만든 뒤 최대 길이로 자른다.

        Args:
            result: 병합 응답.

        Returns:
            한 줄짜리 요약(최대 `SUMMARY_MAX_CHARS`자).
        """
        return " ".join(result.summary.split())[:SUMMARY_MAX_CHARS]
