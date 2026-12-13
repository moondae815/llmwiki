"""위키 마크다운 파일의 안전한 프론트매터 읽기·쓰기와 원자적 교체."""
import os
import shutil
import uuid
from dataclasses import dataclass, field
from typing import Any

import yaml

_COMPILER_KEYS = frozenset({"title", "summary", "sources", "conflict", "conflict_reason"})


class WikiFileError(Exception):
    """위키 파일을 읽을 수 없을 때(예: UTF-8이 아님) 발생하는 예외."""


@dataclass
class WikiFile:
    """읽어 들인 위키 파일.

    Attributes:
        frontmatter: 파싱된 YAML 프론트매터(없거나 잘못되면 빈 딕셔너리).
        body: 앞뒤 공백을 제거한 본문.
        frontmatter_error: 프론트매터 블록에 내용이 있는데 매핑으로 해석하지 못했거나,
            첫 줄이 `---`인데 닫는 `---`가 없을 때 True. 빈 블록(`---`/`---`, `{}`)은 오류가 아니다.
    """

    frontmatter: dict[str, Any] = field(default_factory=dict)
    body: str = ""
    frontmatter_error: bool = False


def read_wiki_file(path: str) -> WikiFile | None:
    """위키 파일을 읽는다.

    BOM과 CRLF를 허용한다. 첫 줄이 정확히 `---`이고 이후 정확히 `---`인 줄이
    있을 때만 그 사이를 프론트매터로 보며, 매핑이 아니거나 파싱에 실패하면
    프론트매터는 빈 딕셔너리로 두고 닫는 `---` 뒤를 본문으로 쓴다. 블록에 내용이 있는데
    매핑이 아니거나, 닫는 `---`가 없으면 `frontmatter_error`를 True로 표시한다.

    Args:
        path: 읽을 파일 경로.

    Returns:
        WikiFile, 파일이 없으면 None.

    Raises:
        WikiFileError: 파일이 UTF-8로 디코딩되지 않을 때(원본 보존을 위해 대체 문자로 읽지 않음).
    """
    try:
        with open(path, "r", encoding="utf-8-sig", newline=None) as f:
            text = f.read()
    except FileNotFoundError:
        return None
    except UnicodeDecodeError as exc:
        raise WikiFileError(f"위키 파일이 UTF-8 형식이 아닙니다: {path}") from exc
    lines = text.split("\n")
    if lines and lines[0] == "---":
        for i in range(1, len(lines)):
            if lines[i] == "---":
                block = "\n".join(lines[1:i])
                frontmatter: dict[str, Any] = {}
                try:
                    data = yaml.safe_load(block)
                    if isinstance(data, dict):
                        frontmatter = data
                except yaml.YAMLError:
                    data = None
                error = bool(block.strip()) and not isinstance(data, dict)
                return WikiFile(frontmatter, "\n".join(lines[i + 1:]).strip(), error)
        return WikiFile({}, text.strip(), True)
    return WikiFile({}, text.strip())


def has_user_keys(frontmatter: dict[str, Any]) -> bool:
    """프론트매터에 컴파일러가 관리하지 않는(사용자가 넣은) 키가 있는지 확인한다.

    Args:
        frontmatter: 위키 파일에서 읽은 프론트매터.

    Returns:
        `title`, `summary`, `sources`, `conflict`, `conflict_reason` 밖의 키가 하나라도 있으면 True.
    """
    return any(key not in _COMPILER_KEYS for key in frontmatter)


def build_frontmatter(
    existing: dict[str, Any],
    title: str,
    summary: str,
    sources: list[str],
    conflict: bool,
    conflict_reason: str,
) -> dict[str, Any]:
    """컴파일러 소유 키와 기존 사용자 키를 합쳐 프론트매터를 만든다.

    Args:
        existing: 기존 프론트매터(사용자가 추가한 키 보존용).
        title: 문서 제목.
        summary: 문서 요약.
        sources: 출처 소스 키 목록.
        conflict: 충돌 여부.
        conflict_reason: 충돌 사유(충돌일 때만 기록).

    Returns:
        title, summary, sources, (충돌 시 conflict, conflict_reason), 나머지 기존 키 순서의 딕셔너리.
    """
    fm: dict[str, Any] = {"title": title, "summary": summary, "sources": list(sources)}
    if conflict:
        fm["conflict"] = True
        fm["conflict_reason"] = conflict_reason
    for key, value in existing.items():
        if key not in _COMPILER_KEYS:
            fm[key] = value
    return fm


def write_wiki_file(path: str, frontmatter: dict[str, Any], body: str) -> None:
    """위키 파일을 같은 폴더의 임시 파일을 거쳐 원자적으로 쓴다.

    Args:
        path: 대상 파일 경로(상위 폴더가 없으면 생성).
        frontmatter: 기록할 프론트매터.
        body: 본문.

    Returns:
        None.
    """
    directory = os.path.dirname(os.path.abspath(path))
    os.makedirs(directory, exist_ok=True)
    content = (
        "---\n"
        + yaml.safe_dump(frontmatter, allow_unicode=True, sort_keys=False)
        + "---\n\n"
        + body
        + "\n"
    )
    tmp = os.path.join(directory, f".{os.path.basename(path)}.{uuid.uuid4().hex}.tmp")
    try:
        with open(tmp, "x", encoding="utf-8", newline="\n") as f:
            f.write(content)
        if os.path.exists(path):
            shutil.copymode(path, tmp)
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.remove(tmp)
        raise
