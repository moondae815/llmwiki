"""LLM 호출 규칙: 입력 한도 확인, 검증 실패 시 거부 이유를 덧붙인 재시도, 치명적 HTTP 상태 중단, 통계."""
from dataclasses import dataclass, field
from typing import Any, Callable, Protocol, TypeVar

from pydantic import BaseModel, ValidationError

from src.compiler.titles import InvalidTitleError

# 다시 시도해도 결과가 같은 HTTP 상태(인증 실패, 결제 필요, 주소·모델 이름 틀림).
# 403은 넣지 않는다: 게이트웨이가 요청 하나만 막을 때(입력 검열 등)도 쓰여, 그 원본 뒤의 원본이 영영 막힐 수 있다.
FATAL_STATUS_CODES = frozenset({401, 402, 404})

_M = TypeVar("_M", bound=BaseModel)
_T = TypeVar("_T")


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


class InvalidResponse(ValueError):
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


class LLMCaller:
    """LLM 호출 규칙(입력 한도, 재시도, 치명적 상태 중단)과 그 통계를 모으는 호출기."""

    def __init__(self, llm: JsonLLM, max_input_chars: int, max_retries: int) -> None:
        """호출기를 만든다.

        Args:
            llm: `complete_json`을 제공하는 LLM.
            max_input_chars: system과 user 프롬프트 길이 합의 한도.
            max_retries: 첫 시도 뒤에 더 시도할 최대 횟수.
        """
        self.llm = llm
        self.max_input_chars = max_input_chars
        self.max_retries = max_retries
        self.stats = CompileStats()
        # LLM 서버가 설정·계정 문제로 요청을 거부했으면 그 이유. 이후의 호출은 보내지 않는다.
        self.aborted: str | None = None

    def call(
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
        if size > self.max_input_chars:
            self.stats.failed += 1
            self.stats.rejections["입력 한도 초과"] = self.stats.rejections.get("입력 한도 초과", 0) + 1
            raise SourceCompileError(
                f"{label} 호출 입력이 {size}자로 한도({self.max_input_chars}자)를 넘습니다."
            )
        attempts = 1 + self.max_retries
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
                if isinstance(e, (InvalidResponse, ValidationError)):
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
        if isinstance(error, InvalidResponse):
            return error.kind
        if isinstance(error, ValidationError):
            return "규격 불일치"
        if isinstance(error, InvalidTitleError):
            return "잘못된 제목"
        return f"호출 오류({type(error).__name__})"
