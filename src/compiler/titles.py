"""위키 문서 제목 정규화, 안전한 파일 경로 계산, 위키링크 재작성."""
import os
import re
import unicodedata
from typing import Callable, Iterable

MAX_TITLE_LENGTH = 100
_FORBIDDEN_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f\x7f]')
_WHITESPACE = re.compile(r"\s+")
_LINK_PATTERN = re.compile(r"\[\[([^\]]+)\]\]")
# 목록 항목 안의 블록은 네 칸 넘게 들여 쓰므로 들여쓰기 깊이는 제한하지 않는다.
_FENCE_OPEN = re.compile(r"^[ \t]*(`{3,}|~{3,})(.*)$")
# 인라인 코드: 같은 개수의 백틱으로 열고 닫는다. 줄을 넘지 않는다(떨어진 백틱 둘 사이를 코드로 보지 않도록).
_INLINE_CODE = re.compile(r"(?<!`)(`+)(?!`)([^\n]+?)(?<!`)\1(?!`)")


def fence_open(line: str) -> tuple[str, int] | None:
    """한 줄이 코드 블록을 여는 울타리인지 확인한다.

    Args:
        line: 본문의 한 줄.

    Returns:
        울타리이면 (울타리 글자, 길이), 아니면 None. 들여쓰기 깊이는 따지지 않는다. 백틱 울타리의
        같은 줄에 백틱이 더 있으면 인라인 코드이므로 울타리가 아니다.
    """
    match = _FENCE_OPEN.match(line)
    if match is None:
        return None
    run = match.group(1)
    if run[0] == "`" and "`" in match.group(2):
        return None
    return run[0], len(run)


def fence_close(line: str, char: str, length: int) -> bool:
    """한 줄이 열린 코드 블록을 닫는 울타리인지 확인한다.

    Args:
        line: 본문의 한 줄.
        char: 여는 울타리의 글자(백틱 또는 `~`).
        length: 여는 울타리의 길이.

    Returns:
        같은 글자만으로 된, 여는 울타리 이상 길이의 줄이면 True(들여쓰기는 따지지 않는다).
    """
    stripped = line.strip()
    return len(stripped) >= length and set(stripped) == {char}


def _code_spans(body: str) -> list[tuple[int, int]]:
    """본문에서 코드 블록과 인라인 코드가 차지하는 구간을 찾는다(닫히지 않은 블록은 끝까지)."""
    spans: list[tuple[int, int]] = []
    fences: list[tuple[int, int]] = []
    fence: tuple[str, int] | None = None
    start = offset = 0
    for line in body.split("\n"):
        if fence is None:
            fence = fence_open(line)
            start = offset
        elif fence_close(line, *fence):
            fences.append((start, offset + len(line)))
            fence = None
        offset += len(line) + 1
    if fence is not None:
        fences.append((start, len(body)))
    pos = 0
    for begin, end in [*fences, (len(body), len(body))]:
        spans.extend((pos + m.start(), pos + m.end()) for m in _INLINE_CODE.finditer(body[pos:begin]))
        if begin < end:
            spans.append((begin, end))
        pos = end
    return spans


def _links_outside_code(body: str) -> Iterable[tuple[re.Match[str], bool]]:
    """코드 블록과 인라인 코드 밖의 `[[...]]`를 (일치 결과, 끼워 넣기 여부)로 차례로 돌려준다.

    줄 맨 앞이나 공백 뒤의 `!`가 붙은 `![[그림.png]]`가 끼워 넣기(이미지 등)다. 글자나 코드 바로 뒤의
    느낌표("중요하다![[문서]]")는 끼워 넣기가 아니다.
    """
    # 코드가 아닌 구간마다 따로 찾는다: 글의 `[[`가 뒤따르는 코드 안의 `]]`와 짝지어지면 안 된다.
    pos = 0
    for begin, end in [*_code_spans(body), (len(body), len(body))]:
        for match in _LINK_PATTERN.finditer(body, pos, begin):
            start = match.start()
            embed = start >= 1 and body[start - 1] == "!" and (start == 1 or body[start - 2].isspace())
            yield match, embed
        pos = end


def embed_targets(body: str) -> set[str]:
    """본문에 있는 끼워 넣기(`![[...]]`)의 안쪽 글자를 모은다.

    Args:
        body: 마크다운 본문.

    Returns:
        코드 밖에 있는 끼워 넣기의 `[[`와 `]]` 사이 글자 집합.
    """
    return {match.group(1) for match, embed in _links_outside_code(body) if embed}


def _sub_links(
    replace: Callable[[re.Match[str]], str], body: str, embeds: Iterable[str] | None = None
) -> str:
    """코드 밖의 위키링크를 `replace`로 바꾼다. 끼워 넣기는 `embeds`에 있는 것만(None이면 모두) 그대로 둔다."""
    known = set(embeds) if embeds is not None else None
    parts: list[str] = []
    pos = 0
    for match, embed in _links_outside_code(body):
        if embed and (known is None or match.group(1) in known):
            continue
        parts.append(body[pos:match.start()])
        parts.append(replace(match))
        pos = match.end()
    parts.append(body[pos:])
    return "".join(parts)
def replace_wikilinks(body: str, render: Callable[[str, str], str]) -> str:
    """컴파일러가 링크로 다루는 `[[대상]]`·`[[대상|표시]]`만 `render`의 결과로 바꾼다.

    코드 블록과 인라인 코드 안의 것, 끼워 넣기(`![[...]]`)는 그대로 둔다. 뷰어가 컴파일러와 같은
    기준으로 링크를 그리는 데 쓴다. 대상이 빈 것(`[[ ]]`, `[[|표시]]`)은 그대로 둔다.

    Args:
        body: 마크다운 본문.
        render: (대상, 표시 글자)를 받아 바꿔 넣을 글자를 돌려주는 함수. 표시 글자가 없으면 대상과 같다.

    Returns:
        링크가 바뀐 본문.
    """
    def _replace(match: re.Match[str]) -> str:
        target, sep, label = match.group(1).partition("|")
        if not target.strip():
            return match.group(0)
        return render(target.strip(), label.strip() if sep else target.strip())

    return _sub_links(_replace, body)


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
    fence: tuple[str, int] | None = None
    skip_blank = False
    for line in rest:
        if fence is None:
            fence = fence_open(line)
        elif fence_close(line, *fence):
            fence = None
            kept.append(line)
            skip_blank = False
            continue
        in_fence = fence is not None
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


# 표시 글자의 낱말 끝에 붙어도 같은 낱말로 보는 말: 조사와 흔한 어미(둘까지 겹칠 수 있다), 영어 복수형.
_KOREAN_ENDINGS = frozenset({
    "은", "는", "이", "가", "을", "를", "의", "에", "도", "로", "와", "과", "만", "란", "들", "인",
    "으로", "에서", "에는", "에도", "에서는", "으로는", "이란", "처럼", "와의", "과의", "이다", "이며", "입니다",
})
_KOREAN_LABEL_ENDINGS = frozenset(
    _KOREAN_ENDINGS | {a + b for a in _KOREAN_ENDINGS for b in _KOREAN_ENDINGS}
)
_LABEL_ENDINGS = frozenset(_KOREAN_LABEL_ENDINGS | {"s", "es"})
_HANGUL = re.compile(r"[가-힣]")


def _name_words(text: str) -> list[str]:
    """이름 비교용 소문자 낱말 목록을 만든다.

    공백·밑줄·괄호·쉼표·붙임표·빗금·가운뎃점에서 나누고, 낱말 앞뒤의 문장 부호와 강조 표시를 뗀다.
    """
    words = re.split(r"[\s_()（）\[\],，\-/·]+", unicodedata.normalize("NFC", text).lower())
    return [w for w in (word.strip(".:;!?\"'“”‘’*`<>「」『』《》〈〉…~") for word in words) if w]


def _same_word(title_word: str, label_word: str) -> bool:
    """표시 글자의 낱말이 제목의 낱말과 같거나, 거기에 조사·어미가 붙은 것인지 확인한다.

    한글 한 글자 낱말은 같을 때만 인정한다('사'와 '사과'를 같은 낱말로 보지 않도록).
    """
    if label_word == title_word:
        return True
    if len(title_word) < 2 and _HANGUL.fullmatch(title_word):
        return False
    return label_word.startswith(title_word) and label_word[len(title_word):] in _LABEL_ENDINGS


def _words_within(inner: list[str], outer: list[str], label_is_inner: bool) -> bool:
    """`inner`의 낱말들이 `outer` 안에 순서대로 이어서 들어 있는지 확인한다.

    Args:
        inner: 짧은 쪽 낱말 목록.
        outer: 긴 쪽 낱말 목록.
        label_is_inner: `inner`가 표시 글자 쪽이면 True(조사가 붙을 수 있는 쪽을 알기 위해).

    Returns:
        `outer`의 어느 자리에서든 `inner`가 낱말 단위로 맞으면 True.
    """
    if not inner or len(inner) > len(outer):
        return False
    for start in range(len(outer) - len(inner) + 1):
        window = outer[start:start + len(inner)]
        pairs = zip(window, inner) if label_is_inner else zip(inner, window)
        if all(_same_word(title_word, label_word) for title_word, label_word in pairs):
            return True
    return False


def label_names_title(title: str, label: str, target_body: str) -> bool:
    """링크의 표시 글자가 대상 문서를 이름으로 가리키는지 판단한다.

    다음 가운데 하나면 참이다: 표시 글자와 제목이 같다(공백·밑줄·대소문자 무시). 표시 글자가 두 글자
    이상이고, 낱말 단위(`_name_words`)로 한쪽이 다른 쪽에 이어서 들어 있다(표시 글자의 낱말에 조사나
    흔한 어미가 붙은 것은 같은 낱말로 본다. 낱말의 일부일 뿐인 'AI'와 'RAID_구성'은 해당하지 않는다).
    또는 대상 문서 본문에서 제목 바로 뒤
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
    title_words, label_words = _name_words(title), _name_words(label)
    if len(name) < 2:
        # 한 글자 제목은 우연히 맞기 쉽다. 한글은 같을 때만 인정하고('이' 문서와 '이 문서'), 그 밖의 글자는
        # 띄어 쓴 낱말로 따로 나오거나 거기에 한국어 조사·어미가 붙은 경우만 인정한다
        # ('C 언어', 'C의'. 'C-3PO', 'Cs', 'A/B 테스트'는 아니다).
        if _HANGUL.fullmatch(name):
            return False
        spaced = [w.strip(".:;!?\"'“”‘’*`<>「」『』《》〈〉…~()（）[],，") for w in re.split(r"[\s_]+", unicodedata.normalize("NFC", label).lower())]
        if any(w == name or (w.startswith(name) and w[len(name):] in _KOREAN_LABEL_ENDINGS) for w in spaced):
            return True
    elif _words_within(label_words, title_words, label_is_inner=True) or _words_within(
        title_words, label_words, label_is_inner=False
    ):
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
    embeds: Iterable[str] | None = None,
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
        embeds: 그대로 둘 끼워 넣기(`![[...]]`)의 안쪽 글자들. 여기에 없는 끼워 넣기는 보통 링크처럼
            검사한다(모델이 새로 넣은 것). None이면 끼워 넣기를 모두 그대로 두고 목록에도 넣지 않는다.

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

    return _sub_links(_replace, body, embeds), targets
