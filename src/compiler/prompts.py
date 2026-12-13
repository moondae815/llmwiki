"""위키 컴파일용 응답 규격(Pydantic)과 프롬프트 빌더."""
import json
from typing import Any

from pydantic import BaseModel, ConfigDict

PLAN_SCHEMA_NAME = "wiki_plan"
MERGE_SCHEMA_NAME = "wiki_merge"
CROSS_CHECK_SCHEMA_NAME = "wiki_cross_check"


class PlannedDocument(BaseModel):
    """계획 단계에서 LLM이 제안하는 문서 하나.

    Attributes:
        title: 문서 제목(공백 대신 `_`).
        content: 해당 주제에 대해 원본에서 옮긴 사실들.
    """

    model_config = ConfigDict(extra="forbid")

    title: str
    content: str


class PlanResult(BaseModel):
    """계획 단계의 응답 규격.

    Attributes:
        documents: 원본이 기여할 문서 목록(반영할 지식이 없으면 빈 목록).
    """

    model_config = ConfigDict(extra="forbid")

    documents: list[PlannedDocument]


class MergeResult(BaseModel):
    """병합 단계의 응답 규격.

    Attributes:
        body: `# 제목`으로 시작하는 문서 전체(프론트매터 제외). 비면 문서가 비었다는 뜻.
        summary: 한두 문장 요약.
        conflict_detected: 문서 전체에 모순이 남아 있는지 여부.
        conflict_reason: 모순 사유(없으면 빈 문자열).
    """

    model_config = ConfigDict(extra="forbid")

    body: str
    summary: str
    conflict_detected: bool
    conflict_reason: str


class CrossConflict(BaseModel):
    """두 문서 사이의 모순 하나.

    Attributes:
        quote_a: 문서 A에서 그대로 옮긴 문장(또는 줄).
        quote_b: 문서 B에서 그대로 옮긴 문장(또는 줄).
        reason: 두 서술이 동시에 참일 수 없는 이유.
    """

    model_config = ConfigDict(extra="forbid")

    quote_a: str
    quote_b: str
    reason: str


class CrossCheckResult(BaseModel):
    """문서 비교 단계의 응답 규격.

    Attributes:
        conflicts: 두 문서 사이의 모순 목록(없으면 빈 목록).
    """

    model_config = ConfigDict(extra="forbid")

    conflicts: list[CrossConflict]


def _schema_text(model: type[BaseModel]) -> str:
    """모델의 JSON 스키마를 프롬프트에 넣을 문자열로 만든다.

    Args:
        model: Pydantic 모델 클래스.

    Returns:
        들여쓰기된 JSON 스키마 문자열.
    """
    return json.dumps(model.model_json_schema(), ensure_ascii=False, indent=2)


def build_plan_prompt(
    source_text: str,
    catalog: list[dict[str, Any]],
    previous_titles: list[str],
    max_documents: int,
) -> tuple[str, str]:
    """계획 단계의 (system, user) 프롬프트를 만든다.

    Args:
        source_text: 원본 텍스트.
        catalog: 기존 문서 목록(title, summary, is_placeholder 키).
        previous_titles: 이 원본이 이전에 기여했던 문서 제목들.
        max_documents: 한 원본에서 만들 수 있는 최대 문서 수.

    Returns:
        (system, user) 문자열 튜플. system 끝에 JSON 스키마를 포함한다.
    """
    system = (
        "당신은 위키 편집자입니다. 주어진 원본의 지식을 주제별 위키 문서로 나눕니다.\n"
        "규칙:\n"
        "- 원본의 지식을 주제별 문서로 나누고, 각 문서의 `content`에는 해당 주제의 사실을 빠짐없이 옮깁니다.\n"
        "- 문서 하나는 이름으로 찾아볼 만한 독립된 주제 하나입니다. 원본의 소제목마다 문서를 만들지 않습니다. "
        "어떤 주제의 하위 내용(구성, 비교, 장단점, 절차 등)은 따로 문서로 떼지 말고 그 주제 문서의 `content` 안에 "
        "소제목으로 둡니다.\n"
        "- 단, 카탈로그에 이미 문서가 있는 주제가 우선입니다. 그 주제에 관한 내용은 원본에서 다른 주제의 "
        "하위 소제목이더라도 떼어 내 그 기존 문서의 `content`에 넣고, 다른 문서에 중복해서 넣지 않습니다. "
        "같은 주제의 서술이 한 문서에 모여야 서로 모순되는지 확인할 수 있기 때문입니다.\n"
        "- 제목은 그것만 보고도 무엇에 관한 문서인지 알 수 있어야 합니다. '구성', '개요', '비교', '정리'처럼 "
        "혼자서는 뜻이 통하지 않는 제목은 쓰지 않습니다.\n"
        "- `content`에 문서 제목과 같은 소제목은 넣지 않습니다.\n"
        "- `content`는 마크다운으로 쓰고, 원본의 소제목(`##`), 번호·글머리 목록, 문단 사이의 줄바꿈을 그대로 유지합니다. "
        "여러 문단이나 목록을 한 문단으로 합치지 않습니다.\n"
        "- 카탈로그에 같은 주제의 문서가 있으면 그 제목을 정확히 그대로 사용합니다. "
        "'미작성'으로 표시된 제목도 마찬가지입니다.\n"
        "- 이 원본이 이전에 기여한 문서 제목이 주어지면, 같은 주제일 때 그 제목을 그대로 사용합니다.\n"
        f"- 문서는 최대 {max_documents}개까지만 만듭니다.\n"
        "- 반영할 지식이 없으면 `documents`를 빈 목록으로 응답합니다.\n"
        "- 제목에는 공백 대신 `_`를 사용합니다.\n"
        "- 원본이 쓰인 언어로 작성합니다.\n"
        "- 반드시 아래 JSON 스키마를 따르는 JSON 객체 하나만 출력합니다.\n\n"
        f"JSON 스키마:\n{_schema_text(PlanResult)}"
    )
    lines: list[str] = []
    for item in catalog:
        title = item.get("title", "")
        if item.get("is_placeholder"):
            lines.append(f"- {title} (미작성)")
        else:
            summary = item.get("summary")
            lines.append(f"- {title}: {summary}" if summary else f"- {title}")
    catalog_text = "\n".join(lines) if lines else "(없음)"
    previous_text = "\n".join(f"- {t}" for t in previous_titles) if previous_titles else "(없음)"
    user = (
        f"## 기존 문서 카탈로그\n{catalog_text}\n\n"
        f"## 이 원본이 이전에 기여한 문서 제목\n{previous_text}\n\n"
        f"## 원본\n{source_text}"
    )
    return system, user


def build_merge_prompt(
    title: str,
    current_body: str | None,
    retract: str | None,
    add: str | None,
    current_conflict_reason: str | None,
    link_titles: list[str] | None = None,
    keep_contents: list[str] | None = None,
) -> tuple[str, str]:
    """병합 단계의 (system, user) 프롬프트를 만든다.

    Args:
        title: 문서 제목.
        current_body: 현재 문서 본문(없으면 None).
        retract: 걷어낼 내용(없으면 None).
        add: 새로 반영할 내용(없으면 None).
        current_conflict_reason: 현재 기록된 모순 사유(없으면 None).
        link_titles: 본문에서 `[[제목]]`으로 링크할 수 있는 다른 문서 제목들(없으면 None 또는 빈 목록).
        keep_contents: 다른 원본들이 이 문서에 기여한 내용(없으면 None 또는 빈 목록). 걷어내는
            과정에서 함께 사라지지 않도록 '반드시 유지'할 내용으로 알려 준다.

    Returns:
        (system, user) 문자열 튜플. 주어지지 않은 섹션은 user에 나타나지 않는다.
    """
    system = (
        "당신은 위키 편집자입니다. 한 문서의 현재 본문에 변경 사항을 반영해 문서 전체를 다시 씁니다.\n"
        "규칙:\n"
        "- `body`는 `# 제목`으로 시작하는 문서 전체이며, 프론트매터는 넣지 않습니다. "
        "문서 제목과 같은 소제목은 넣지 않습니다.\n"
        "- 현재 본문의 내용을 잃지 않습니다.\n"
        "- '걷어낼 내용'이 주어지면, 그 내용에만 근거한 서술을 문서에서 제거합니다.\n"
        "- '걷어낼 내용'과 '새로 반영할 내용'이 함께 주어지면 같은 원본의 옛 판과 새 판입니다. "
        "옛 판의 서술은 새 판의 서술로 바꾸고, 둘을 모순으로 함께 남기지 않습니다.\n"
        "- '다른 원본이 기여한 내용'이 주어지면, 그 내용에 해당하는 서술은 '걷어낼 내용'과 겹치더라도 "
        "문서에 반드시 남깁니다. 걷어내는 것은 '걷어낼 내용'에만 근거한 서술뿐입니다. 새로 반영할 내용이 그 서술과 다르거나 모순되어도 그 문장을 고치거나 새 내용으로 바꿔 쓰지 말고, 문장을 그대로 둔 채 새 내용을 덧붙입니다.\n"
        "- 걷어낸 뒤 제목 외에 남는 내용이 없으면 `body`를 빈 문자열로 응답합니다.\n"
        "- 본문에서 '링크할 수 있는 다른 문서 제목'에 있는 주제를 언급하면, 그 문서에서 처음 언급하는 곳을 "
        "링크로 씁니다. 문장에 쓰인 표현이 제목과 같으면 `[[제목]]`, 다르면 `[[제목|표현]]` 형식을 써서 "
        "문장의 표현은 바꾸지 않습니다(예: '이웃한 청크끼리' → '이웃한 [[청크_크기|청크]]끼리'). "
        "제목은 목록에 적힌 그대로(밑줄 포함) 쓰고, 이 문서 자신의 제목은 링크하지 않습니다.\n"
        "- 링크는 문장의 표현이 그 문서의 주제 자체를 가리킬 때만 겁니다. 표현을 그 문서의 제목으로 "
        "바꿔 읽어도 뜻이 같아야 합니다. 그 문서와 관련이 있을 뿐이거나 그 문서에 등장하는 낱말일 뿐이면 "
        "링크하지 않습니다(잘못된 예: 'LLM_위키_패턴' 문서가 있다고 일반적인 '언어 모델'을 "
        "`[[LLM_위키_패턴|언어 모델]]`로 쓰는 것). 확실하지 않으면 링크하지 않습니다.\n"
        "- 현재 본문과 새로 반영할 내용의 소제목(`##`), 목록, 문단 사이의 줄바꿈을 유지하고, "
        "문단 하나로 합치지 않습니다.\n"
        "- 새로 반영할 내용은 소제목과 목록을 포함해 빠짐없이 문서에 넣습니다. 일부만 골라 넣지 않습니다.\n"
        "- 새로 반영할 내용의 소제목이 현재 본문에 이미 있는 소제목과 같으면, 같은 소제목을 두 번 쓰지 말고 "
        "그 소제목 아래에 내용을 넣습니다.\n"
        "- 서로 모순되는 주장은 지우지 말고 둘 다 남깁니다. "
        "문서 전체에 모순이 남아 있으면 `conflict_detected`를 true로 하고 `conflict_reason`에 사유를 적습니다. "
        "모순이 없으면 false와 빈 문자열을 씁니다.\n"
        "- `summary`는 이 문서가 다루는 내용을 한두 문장으로 요약합니다. "
        "'반영했습니다'처럼 편집 작업을 설명하는 문장은 쓰지 않습니다.\n"
        "- 현재 본문(없으면 새로 반영할 내용)이 쓰인 언어로 작성합니다.\n"
        "- 반드시 아래 JSON 스키마를 따르는 JSON 객체 하나만 출력합니다.\n\n"
        f"JSON 스키마:\n{_schema_text(MergeResult)}"
    )
    parts = [f"## 문서 제목\n{title}"]
    if link_titles:
        parts.append("## 링크할 수 있는 다른 문서 제목\n" + "\n".join(f"- {t}" for t in link_titles))
    if current_body:
        parts.append(f"## 현재 본문\n{current_body}")
    if current_conflict_reason:
        parts.append(f"## 현재 기록된 모순 사유\n{current_conflict_reason}")
    if keep_contents:
        parts.append("## 다른 원본이 기여한 내용 (반드시 유지)\n" + "\n\n---\n\n".join(keep_contents))
    if retract:
        parts.append(f"## 걷어낼 내용\n{retract}")
    if add:
        parts.append(f"## 새로 반영할 내용\n{add}")
    return system, "\n\n".join(parts)


def build_cross_check_prompt(title_a: str, body_a: str, title_b: str, body_b: str) -> tuple[str, str]:
    """두 문서가 서로 모순되는지 묻는 비교 단계의 (system, user) 프롬프트를 만든다.

    Args:
        title_a: 문서 A(id가 작은 쪽)의 제목.
        body_a: 문서 A의 본문(머리말 제외).
        title_b: 문서 B의 제목.
        body_b: 문서 B의 본문(머리말 제외).

    Returns:
        (system, user) 문자열 튜플. system 끝에 JSON 스키마를 포함한다.
    """
    system = (
        "당신은 위키 검토자입니다. 두 위키 문서를 읽고 서로 모순되는 서술을 찾습니다.\n"
        "규칙:\n"
        "- 두 문서가 같은 대상에 대해 동시에 참일 수 없는 사실을 말할 때만 모순입니다.\n"
        "- 다음은 모순이 아닙니다: 한쪽 문서에만 있는 정보, 자세함의 차이, 표현의 차이, "
        "조건·버전·상황이 다르다고 문서가 밝힌 서술, 의견이나 권장 사항의 차이.\n"
        "- `quote_a`에는 문서 A에서, `quote_b`에는 문서 B에서 모순되는 한 문장(또는 한 줄)을 "
        "그대로 옮깁니다. 고쳐 쓰거나 줄이지 않고, 두 문서를 바꿔 넣지 않습니다.\n"
        "- `reason`에는 두 서술이 왜 동시에 참일 수 없는지 적습니다.\n"
        "- 모순이 없으면 `conflicts`를 빈 목록으로 응답합니다.\n"
        "- 답(`reason`)은 한국어로 씁니다. 인용은 문서에 쓰인 언어 그대로 둡니다.\n"
        "- 반드시 아래 JSON 스키마를 따르는 JSON 객체 하나만 출력합니다.\n\n"
        f"JSON 스키마:\n{_schema_text(CrossCheckResult)}"
    )
    user = f"## 문서 A: {title_a}\n{body_a}\n\n## 문서 B: {title_b}\n{body_b}"
    return system, user
