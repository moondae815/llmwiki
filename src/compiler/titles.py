"""위키 문서 제목 정규화, 안전한 파일 경로 계산, 위키링크 재작성."""
import os
import re
import unicodedata
from typing import Iterable

MAX_TITLE_LENGTH = 100
_FORBIDDEN_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f\x7f]')
_WHITESPACE = re.compile(r"\s+")
_LINK_PATTERN = re.compile(r"\[\[([^\]]+)\]\]")
_RESERVED_NAMES = frozenset(
    {"CON", "PRN", "AUX", "NUL"}
    | {f"COM{i}" for i in range(1, 10)}
    | {f"LPT{i}" for i in range(1, 10)}
)


class InvalidTitleError(ValueError):
    """제목이 정규화 후 사용할 수 없거나 위키 디렉터리 밖을 가리킬 때 발생한다."""


def normalize_title(raw: str) -> str:
    """LLM이 제공한 제목을 안전한 파일명 형태로 정규화한다.

    Args:
        raw: 원본 제목.

    Returns:
        정규화된 제목.

    Raises:
        InvalidTitleError: 결과가 비었거나 예약 이름(INDEX, Windows 예약어)인 경우.
    """
    title = unicodedata.normalize("NFC", raw).strip()
    title = _WHITESPACE.sub("_", title)
    title = _FORBIDDEN_CHARS.sub("", title)
    title = title.strip("._")
    title = title[:MAX_TITLE_LENGTH]
    device = title.split(".", 1)[0].rstrip(" ").upper()
    if not title or title.upper() == "INDEX" or device in _RESERVED_NAMES:
        raise InvalidTitleError(f"사용할 수 없는 제목입니다: {raw!r}")
    return title


def resolve_title(raw: str, existing_titles: Iterable[str]) -> str:
    """정규화한 제목을 기존 제목의 표기(대소문자 무시)에 맞춘다.

    Args:
        raw: 원본 제목.
        existing_titles: 이미 존재하는 정식 제목들.

    Returns:
        같은 제목이 있으면 기존 표기, 없으면 정규화 결과.

    Raises:
        InvalidTitleError: 정규화에 실패한 경우.
    """
    normalized = normalize_title(raw)
    folded = normalized.casefold()
    for existing in existing_titles:
        if existing.casefold() == folded:
            return existing
    return normalized


def wiki_path(wiki_dir: str, title: str) -> str:
    """정규화된 제목의 위키 문서 절대 경로를 반환한다.

    Args:
        wiki_dir: 위키 디렉터리.
        title: 이미 정규화된 제목.

    Returns:
        `wiki_dir/{title}.md`의 절대 경로.

    Raises:
        InvalidTitleError: 결과 경로가 wiki_dir 밖이거나 직계 파일이 아닌 경우.
    """
    base = os.path.abspath(wiki_dir)
    path = os.path.abspath(os.path.join(base, f"{title}.md"))
    if os.path.dirname(path) != base:
        raise InvalidTitleError(f"위키 디렉터리 밖을 가리키는 제목입니다: {title!r}")
    return path


def rewrite_links(body: str, existing_titles: Iterable[str]) -> tuple[str, list[str]]:
    """본문의 위키링크 대상을 정식 제목으로 맞추고 대상 목록을 수집한다.

    Args:
        body: 마크다운 본문.
        existing_titles: 이미 존재하는 정식 제목들.

    Returns:
        (고친 본문, 정식 제목 목록 - 등장 순서, 중복 제거). 정규화에 실패한
        대상은 본문을 그대로 두고 목록에서 제외한다. 기존 제목에 없는 새 대상이
        대소문자만 다르게 여러 번 나오면 처음 나온 표기로 통일한다.
    """
    titles = list(existing_titles)
    targets: list[str] = []

    def _replace(match: re.Match[str]) -> str:
        inner = match.group(1)
        target, sep, label = inner.partition("|")
        try:
            canonical = resolve_title(target, [*titles, *targets])
        except InvalidTitleError:
            return match.group(0)
        if canonical not in targets:
            targets.append(canonical)
        if canonical == target:
            return match.group(0)
        return f"[[{canonical}|{label if sep else target}]]"

    return _LINK_PATTERN.sub(_replace, body), targets
