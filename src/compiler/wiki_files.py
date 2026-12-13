"""위키 마크다운 파일의 안전한 프론트매터 읽기·쓰기와 원자적 교체."""
import codecs
import hashlib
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


def body_fingerprint(body: str) -> str:
    """위키 문서 본문의 지문(UTF-8 SHA-256 16진수)을 계산한다.

    `read_wiki_file`이 이미 줄바꿈을 통일하므로 `WikiFile.body`를 그대로 넣는다.

    Args:
        body: `WikiFile.body`(머리말을 뺀 본문).

    Returns:
        64자 16진수 문자열.
    """
    return hashlib.sha256(body.encode("utf-8")).hexdigest()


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
    content = (
        "---\n"
        + yaml.safe_dump(frontmatter, allow_unicode=True, sort_keys=False)
        + "---\n\n"
        + body
        + "\n"
    )
    _replace_file(path, content.encode("utf-8"))


def strip_compiler_keys(path: str) -> bool:
    """위키 파일의 프론트매터에서 컴파일러가 쓴 항목(제목 제외)만 걷어낸다.

    컴파일러가 더는 추적하지 않게 된 파일에 지워진 내용의 요약·원본 목록·모순 표시가 남지 않게 한다.
    `title`과 사용자가 넣은 키는 남긴다. 닫는 `---` 줄부터 파일 끝까지는 바이트 그대로 둔다
    (BOM과 줄바꿈 방식도 유지). 프론트매터가 없거나 해석할 수 없는 파일, UTF-8이 아닌 파일은 건드리지 않는다.

    Args:
        path: 위키 파일 경로.

    Returns:
        파일을 고쳐 썼으면 True, 걷어낼 것이 없거나 건드리지 않았으면 False.
    """
    try:
        with open(path, "rb") as f:
            raw = f.read()
    except FileNotFoundError:
        return False
    bom = codecs.BOM_UTF8 if raw.startswith(codecs.BOM_UTF8) else b""
    try:
        lines = raw[len(bom):].decode("utf-8").split("\n")
    except UnicodeDecodeError:
        return False
    marker = ("---", "---\r")
    if lines[0] not in marker:
        return False
    close = next((i for i in range(1, len(lines)) if lines[i] in marker), None)
    if close is None:
        return False
    try:
        data = yaml.safe_load("\n".join(line.removesuffix("\r") for line in lines[1:close]))
    except yaml.YAMLError:
        return False
    if not isinstance(data, dict):
        return False
    kept = {key: value for key, value in data.items() if key == "title" or key not in _COMPILER_KEYS}
    if len(kept) == len(data):
        return False
    newline = "\r\n" if lines[0].endswith("\r") else "\n"
    block = yaml.safe_dump(kept, allow_unicode=True, sort_keys=False) if kept else ""
    text = "---" + newline + block.replace("\n", newline) + "\n".join(lines[close:])
    _replace_file(path, bom + text.encode("utf-8"))
    return True


def _replace_file(path: str, data: bytes) -> None:
    """파일을 같은 폴더의 임시 파일을 거쳐 원자적으로 바꾼다(상위 폴더가 없으면 만들고, 파일 모드는 유지)."""
    directory = os.path.dirname(os.path.abspath(path))
    os.makedirs(directory, exist_ok=True)
    tmp = os.path.join(directory, f".{os.path.basename(path)}.{uuid.uuid4().hex}.tmp")
    try:
        with open(tmp, "xb") as f:
            f.write(data)
        if os.path.exists(path):
            shutil.copymode(path, tmp)
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.remove(tmp)
        raise
