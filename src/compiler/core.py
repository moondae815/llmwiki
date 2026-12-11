"""위키 컴파일러: 원본 하나를 계획 → 문서별 작업 결정 → 병합 → 원자적 반영으로 처리한다."""
import hashlib
import os
import sqlite3
import sys
import time
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Callable, Protocol, TypeVar

from pydantic import BaseModel

from src.compiler.database import WikiDatabase
from src.compiler.prompts import (
    MERGE_SCHEMA_NAME,
    PLAN_SCHEMA_NAME,
    MergeResult,
    PlanResult,
    build_merge_prompt,
    build_plan_prompt,
)
from src.compiler.titles import resolve_title, rewrite_links, wiki_path
from src.compiler.wiki_files import (
    WikiFileError,
    build_frontmatter,
    read_wiki_file,
    write_wiki_file,
)

SUMMARY_MAX_CHARS = 200
APPEND_MIN_LENGTH_RATIO = 0.5

_M = TypeVar("_M", bound=BaseModel)
_T = TypeVar("_T")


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
            settings: 설정 dict. 없는 키는 기본값을 쓴다.

        Returns:
            CompilerSettings.
        """
        default = cls()
        return cls(
            max_input_chars=int(settings.get("max_input_chars", default.max_input_chars)),
            max_documents_per_source=int(
                settings.get("max_documents_per_source", default.max_documents_per_source)
            ),
            max_retries=int(settings.get("max_retries", default.max_retries)),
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
    """원본 하나의 컴파일이 실패했을 때 발생한다(아무것도 반영되지 않음)."""


class _InvalidResponse(ValueError):
    """LLM 응답이 규격은 맞지만 추가 검증을 통과하지 못했을 때 발생한다(재시도 대상)."""


class DocOp(Enum):
    """문서별 작업 종류(명세 5.2절)."""

    CREATE = "create"
    APPEND = "append"
    REVISE = "revise"
    RETRACT = "retract"
    DELETE = "delete"


@dataclass
class _DocTask:
    """병합 전에 결정된 문서 하나의 작업."""

    title: str
    op: DocOp
    path: str
    add: str | None
    current_body: str | None
    current_conflict_reason: str | None
    frontmatter: dict[str, Any] = field(default_factory=dict)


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

    # ---- 단계 ----

    def _compile(self, source_key: str) -> None:
        """읽기 → 계획 → 작업 결정 → 병합 → 반영을 수행한다. 실패는 예외로 알린다."""
        text, source_hash = self._read_source(source_key)
        planned = self._plan(source_key, text) if text.strip() else []
        tasks = [self._decide(title, content) for title, content in planned]
        merged = [self._merge(task) for task in tasks]
        self._apply(source_key, source_hash, merged)

    def _read_source(self, source_key: str) -> tuple[str, str]:
        """원본을 읽어 (텍스트, SHA-256 해시)를 반환한다. 해시는 읽은 바이트로 계산한다."""
        path = os.path.join(self.raw_dir, *source_key.split("/"))
        with open(path, "rb") as f:
            data = f.read()
        try:
            text = data.decode("utf-8-sig")
        except UnicodeDecodeError as e:
            raise SourceCompileError(f"원본이 UTF-8 형식이 아닙니다: {e}") from e
        return text, hashlib.sha256(data).hexdigest()

    def _plan(self, source_key: str, text: str) -> list[tuple[str, str]]:
        """계획 호출로 (정식 제목, 내용) 목록을 얻고 문서 수 한도를 적용한다."""
        catalog = self.db.list_catalog()
        existing = [item["title"] for item in catalog]
        limit = self.settings.max_documents_per_source
        system, user = build_plan_prompt(text, catalog, [], limit)
        documents = self._call_llm(
            "계획", system, user, PlanResult, PLAN_SCHEMA_NAME,
            lambda result: self._resolve_plan(result, existing),
        )
        if len(documents) > limit:
            dropped = ", ".join(title for title, _ in documents[limit:])
            print(
                f"경고 ({source_key}): 문서 수 한도({limit}개)를 넘어 다음 문서를 제외했습니다: {dropped}",
                file=sys.stderr,
            )
        return documents[:limit]

    def _resolve_plan(self, result: PlanResult, existing: list[str]) -> list[tuple[str, str]]:
        """계획의 제목을 정식 제목으로 맞추고 같은 제목의 내용을 합친다(InvalidTitleError는 재시도 대상)."""
        contents: dict[str, list[str]] = {}
        for doc in result.documents:
            title = resolve_title(doc.title, [*existing, *contents])
            wiki_path(self.wiki_dir, title)
            contents.setdefault(title, []).append(doc.content)
        return [(title, "\n\n".join(parts)) for title, parts in contents.items()]

    def _decide(self, title: str, content: str) -> _DocTask:
        """문서 하나의 작업 종류와 병합 입력(현재 본문 등)을 정한다."""
        path = wiki_path(self.wiki_dir, title)
        wiki_file = read_wiki_file(path)
        row = self.db.get_document(title)
        conflict_reason = row["conflict_reason"] if row else None
        if wiki_file is not None:
            if not wiki_file.frontmatter and self._has_frontmatter_marker(path):
                print(
                    f"경고: '{title}' 문서의 프론트매터를 해석할 수 없어 사용자 키가 유실될 수 있습니다: {path}",
                    file=sys.stderr,
                )
            return _DocTask(title, DocOp.APPEND, path, content, wiki_file.body,
                            conflict_reason, wiki_file.frontmatter)
        if row is not None and not row["is_placeholder"]:
            return _DocTask(title, DocOp.APPEND, path, content, row["content"] or "", conflict_reason)
        return _DocTask(title, DocOp.CREATE, path, content, None, None)

    @staticmethod
    def _has_frontmatter_marker(path: str) -> bool:
        """파일 첫 줄이 프론트매터 구분자(`---`)인지 확인한다."""
        with open(path, "r", encoding="utf-8-sig") as f:
            return f.readline().rstrip("\r\n") == "---"

    def _merge(self, task: _DocTask) -> _MergedDoc:
        """병합 호출로 문서 하나의 새 본문을 만든다."""
        system, user = build_merge_prompt(
            task.title, task.current_body, None, task.add, task.current_conflict_reason
        )
        result = self._call_llm(
            f"병합({task.title})", system, user, MergeResult, MERGE_SCHEMA_NAME,
            lambda r: self._check_merge(task, r),
        )
        return _MergedDoc(task, result)

    @staticmethod
    def _check_merge(task: _DocTask, result: MergeResult) -> MergeResult:
        """병합 응답의 추가 검증(빈 본문, 추가 작업의 내용 유실)."""
        if not result.body.strip():
            raise _InvalidResponse("병합 결과 본문이 비어 있습니다.")
        current = task.current_body or ""
        if task.op is DocOp.APPEND and len(result.body) < APPEND_MIN_LENGTH_RATIO * len(current):
            raise _InvalidResponse(
                f"병합 결과({len(result.body)}자)가 기존 본문({len(current)}자)의 "
                f"{APPEND_MIN_LENGTH_RATIO:.0%} 미만입니다."
            )
        return result

    def _call_llm(
        self,
        label: str,
        system: str,
        user: str,
        model: type[_M],
        schema_name: str,
        check: Callable[[_M], _T],
    ) -> _T:
        """입력 한도를 확인하고, 검증에 성공할 때까지 같은 호출을 최대 1 + max_retries회 시도한다.

        Raises:
            SourceCompileError: 입력 한도 초과 또는 모든 시도 실패.
        """
        size = len(system) + len(user)
        if size > self.settings.max_input_chars:
            raise SourceCompileError(
                f"{label} 호출 입력이 {size}자로 한도({self.settings.max_input_chars}자)를 넘습니다."
            )
        attempts = 1 + self.settings.max_retries
        last_error: Exception | None = None
        for _ in range(attempts):
            try:
                raw = self.llm.complete_json(system, user, model.model_json_schema(), schema_name)
                return check(model.model_validate(raw))
            except Exception as e:  # LLM 통신 오류와 응답 검증 실패를 모두 재시도한다.
                last_error = e
        raise SourceCompileError(f"{label} 호출이 {attempts}회 모두 실패했습니다: {last_error}")

    def _apply(self, source_key: str, source_hash: str, merged: list[_MergedDoc]) -> None:
        """DB 트랜잭션 하나 안에서 문서·기여분·링크·해시를 반영하고 마지막에 파일을 쓴다.

        파일 쓰기에서 예외가 나면 트랜잭션 전체가 롤백된다. 예외는 잡지 않고 올린다.
        """
        own_titles = [m.task.title for m in merged]
        all_titles = [item["title"] for item in self.db.list_catalog()]
        all_titles += [t for t in own_titles if t not in all_titles]
        bodies: dict[str, tuple[str, list[str]]] = {
            m.task.title: rewrite_links(m.result.body.strip(), all_titles) for m in merged
        }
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
                )
            source_id = self.db.upsert_source(source_key, source_hash)
            for m in merged:
                self.db.set_contribution(source_id, doc_ids[m.task.title], m.task.add or "")
            for title, (_, targets) in bodies.items():
                self._replace_links(doc_ids[title], title, targets, now)
            if merged:
                self.db.delete_orphan_placeholders()
            for m in merged:
                r = m.result
                frontmatter = build_frontmatter(
                    m.task.frontmatter, m.task.title, self._summary(r),
                    self.db.list_contributor_paths(doc_ids[m.task.title]),
                    r.conflict_detected, r.conflict_reason,
                )
                write_wiki_file(m.task.path, frontmatter, bodies[m.task.title][0])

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
        """요약을 앞뒤 공백 제거 후 최대 길이로 자른다."""
        return result.summary.strip()[:SUMMARY_MAX_CHARS]
