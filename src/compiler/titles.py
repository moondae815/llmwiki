"""위키 문서 제목 정규화, 안전한 파일 경로 계산, 위키링크 재작성."""
import os
import re
import unicodedata
from typing import Callable, Iterable

MAX_TITLE_LENGTH = 100
_FORBIDDEN_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f\x7f]')
_WHITESPACE = re.compile(r"\s+")
_LINK_PATTERN = re.compile(r"\[\[([^\]]+)\]\]")
# 코드 블록(``` 또는 ~~~, 닫히지 않으면 끝까지)과 인라인 코드. 이 안의 `[[...]]`는 위키링크가 아니다.
_CODE = re.compile(r"(?ms)^[ \t]*(```|~~~).*?(?:^[ \t]*\1[^\n]*$|\Z)|`[^`\n]+`")


def _sub_links(replace: Callable[[re.Match[str]], str], body: str) -> str:
    """코드 블록과 인라인 코드를 뺀 부분에서만 위키링크를 `replace`로 바꾼다."""
    parts: list[str] = []
    pos = 0
    for code in _CODE.finditer(body):
        parts.append(_LINK_PATTERN.sub(replace, body[pos:code.start()]))
        parts.append(code.group(0))
        pos = code.end()
    parts.append(_LINK_PATTERN.sub(replace, body[pos:]))
    return "".join(parts)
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


_HEADING = re.compile(r"^(#{1,6})\s+(.*?)\s*#*\s*$")


def display_title(title: str) -> str:
    """정식 제목(파일 이름용, 공백 대신 `_`)을 사람이 읽는 표시 제목으로 바꾼다.

    Args:
        title: 정식 제목.

    Returns:
        밑줄을 공백으로 바꾼 제목.
    """
    return title.replace("_", " ")


def _heading_key(text: str) -> str:
    """제목 비교용 키: 밑줄·연속 공백·대소문자 차이를 없앤다."""
    return " ".join(text.replace("_", " ").split()).casefold()


def normalize_headings(title: str, body: str) -> str:
    """본문의 첫 줄 제목을 표시 제목으로 고정하고, 제목과 같은 소제목을 지운다.

    모델이 첫 줄 제목을 밑줄로도 공백으로도 쓰고, 문서 제목을 소제목으로 한 번 더 넣는 일이 있어
    결과를 코드로 맞춘다. 코드 블록(``` 또는 ~~~) 안의 줄은 건드리지 않는다.

    Args:
        title: 문서의 정식 제목.
        body: 마크다운 본문(줄바꿈은 `\n`).

    Returns:
        `# 표시 제목`으로 시작하는 본문. 첫 줄에 `#` 제목이 없으면 붙인다. 제목과 같은(밑줄·공백·
        대소문자 차이 무시) 소제목 줄은 바로 뒤의 빈 줄과 함께 지운다. 내용이 없는 본문은 그대로 반환한다.
    """
    if not body.strip():
        return body
    lines = body.split("\n")
    first = next(i for i, line in enumerate(lines) if line.strip())
    head = _HEADING.match(lines[first])
    heading_line = f"# {display_title(title)}"
    if head and head.group(1) == "#":
        rest = lines[first + 1:]
    else:
        rest = ["", *lines[first:]]
    key = _heading_key(title)
    kept: list[str] = []
    fence = ""
    skip_blank = False
    for line in rest:
        marker = line.lstrip()[:3]
        if not fence and marker in ("```", "~~~"):
            fence = marker
        elif fence and marker == fence:
            fence = ""
            kept.append(line)
            skip_blank = False
            continue
        in_fence = bool(fence)
        if skip_blank and not line.strip():
            skip_blank = False
            continue
        skip_blank = False
        match = None if in_fence else _HEADING.match(line)
        if match and _heading_key(match.group(2)) == key:
            skip_blank = True
            continue
        kept.append(line)
    return "\n".join([heading_line, *kept])


def _name_key(text: str) -> str:
    """이름 비교용으로 공백과 밑줄을 없애고 소문자로 바꾼다."""
    return re.sub(r"[\s_]+", "", unicodedata.normalize("NFC", text)).lower()


def label_names_title(title: str, label: str, target_body: str) -> bool:
    """링크의 표시 글자가 대상 문서를 이름으로 가리키는지 판단한다.

    다음 가운데 하나면 참이다: 표시 글자와 제목이 같거나 한쪽이 다른 쪽에 들어 있다
    (공백·밑줄·대소문자 무시, 표시 글자는 두 글자 이상), 또는 대상 문서 본문에서 제목 바로 뒤
    괄호 안에 쉼표로 나열된 별칭 가운데 하나다(예: '검색 증강 생성(RAG, …)'의 'RAG'. 제목이
    `**굵게**` 표시된 경우도 인정한다).

    Args:
        title: 대상 문서의 정식 제목.
        label: 링크의 표시 글자(없으면 대상 글자).
        target_body: 대상 문서의 본문(없으면 빈 문자열).

    Returns:
        표시 글자가 대상 문서의 이름으로 볼 수 있으면 True.
    """
    name, shown = _name_key(title), _name_key(label)
    if name and shown == name:
        return True
    if len(shown) < 2 or not name:
        return False
    if shown in name or name in shown:
        return True
    pattern = re.compile(
        r"[\s_]*".join(re.escape(ch) for ch in name) + r"[\s*_`]*[(（]([^)）]*)[)）]", re.IGNORECASE
    )
    for match in pattern.finditer(unicodedata.normalize("NFC", target_body)):
        if shown in {_name_key(alias) for alias in re.split(r"[,，;、/]", match.group(1))}:
            return True
    return False


def link_pairs(body: str, existing_titles: Iterable[str]) -> set[tuple[str, str]]:
    """본문에 있는 위키링크를 (정식 제목, 표시 글자) 쌍으로 모은다.

    Args:
        body: 마크다운 본문.
        existing_titles: 이미 존재하는 정식 제목들.

    Returns:
        (정식 제목, 표시 글자) 쌍의 집합. 표시 글자가 없는 링크는 대상 글자를 쓴다.
        정규화에 실패한 대상은 뺀다.
    """
    titles = list(existing_titles)
    pairs: set[tuple[str, str]] = set()

    def _collect(match: re.Match[str]) -> str:
        target, sep, label = match.group(1).partition("|")
        try:
            pairs.add((resolve_title(target, titles), label if sep else target))
        except InvalidTitleError:
            pass
        return match.group(0)

    _sub_links(_collect, body)
    return pairs


def rewrite_links(
    body: str,
    existing_titles: Iterable[str],
    allowed: Iterable[str] | None = None,
    keep: Callable[[str, str], bool] | None = None,
) -> tuple[str, list[str]]:
    """본문의 위키링크 대상을 정식 제목으로 맞추고 대상 목록을 수집한다.

    코드 블록과 인라인 코드 안의 `[[...]]`는 링크로 보지 않고 그대로 둔다.

    Args:
        body: 마크다운 본문.
        existing_titles: 이미 존재하는 정식 제목들.
        allowed: 링크를 허용할 정식 제목들. 주어지면 여기에 없는 대상의 링크는 풀어서
            표시 글자(없으면 대상 글자)만 남기고 목록에도 넣지 않는다. None이면 모두 허용한다.
        keep: (정식 제목, 표시 글자)를 받아 링크를 남길지 답하는 함수. 거짓이면 그 링크도
            같은 방식으로 푼다. None이면 모두 남긴다.

    Returns:
        (고친 본문, 정식 제목 목록 - 등장 순서, 중복 제거). 정규화에 실패한
        대상은 본문을 그대로 두고 목록에서 제외한다. 기존 제목에 없는 새 대상이
        대소문자만 다르게 여러 번 나오면 처음 나온 표기로 통일한다.
    """
    titles = list(existing_titles)
    allowed_set = set(allowed) if allowed is not None else None
    targets: list[str] = []

    def _replace(match: re.Match[str]) -> str:
        inner = match.group(1)
        target, sep, label = inner.partition("|")
        try:
            canonical = resolve_title(target, [*titles, *targets])
        except InvalidTitleError:
            return match.group(0)
        if allowed_set is not None and canonical not in allowed_set:
            return label if sep else target
        if keep is not None and not keep(canonical, label if sep else target):
            return label if sep else target
        if canonical not in targets:
            targets.append(canonical)
        if canonical == target:
            return match.group(0)
        return f"[[{canonical}|{label if sep else target}]]"

    return _sub_links(_replace, body), targets
