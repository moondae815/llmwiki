"""SHA-256 기반 증분 스캐너. DB를 변경하지 않고 변경/삭제된 원본 키만 보고한다."""
import hashlib
import os
import sys
from dataclasses import dataclass

from src.compiler.database import WikiDatabase

# 운영체제가 만드는 메타데이터 파일(대소문자 무시). 원본으로 취급하지 않는다.
_IGNORED_NAMES = frozenset({"thumbs.db", "desktop.ini"})


def is_ignored_name(name: str) -> bool:
    """원본으로 취급하지 않을 파일 이름인지 확인한다.

    Args:
        name: 경로를 뺀 파일 이름.

    Returns:
        `.`으로 시작하거나 `Thumbs.db`·`desktop.ini`(대소문자 무시)이면 True.
    """
    return name.startswith(".") or name.casefold() in _IGNORED_NAMES


def calculate_sha256(filepath: str) -> str:
    """파일의 SHA-256 해시를 계산한다.

    Args:
        filepath: 해시를 계산할 파일 경로.

    Returns:
        16진수 SHA-256 문자열.

    Raises:
        FileNotFoundError: 파일이 없을 때.
        OSError: 파일을 읽을 수 없을 때.
    """
    try:
        with open(filepath, "rb") as f:
            return hashlib.file_digest(f, "sha256").hexdigest()
    except FileNotFoundError as e:
        raise FileNotFoundError(f"Source file not found: {filepath}") from e
    except OSError as e:
        raise OSError(f"Error reading file {filepath}: {e}") from e


def to_source_key(raw_dir: str, filepath: str) -> str:
    """파일 경로를 raw_dir 기준 상대 경로('/' 구분자)인 원본 키로 변환한다.

    Args:
        raw_dir: 원본 디렉터리 경로.
        filepath: 변환할 파일 경로.

    Returns:
        '/'로 구분된 상대 경로 키.
    """
    return os.path.relpath(filepath, raw_dir).replace(os.sep, "/")


@dataclass(frozen=True)
class ScanResult:
    """스캔 결과. 두 목록 모두 정렬된 원본 키를 담는다.

    Attributes:
        changed: 새로 생겼거나 내용이 바뀐 원본 키.
        deleted: DB에는 있으나 raw_dir 아래에 더는 없는 원본 키.
    """

    changed: list[str]
    deleted: list[str]


class IncrementalScanner:
    """raw_dir과 DB에 기록된 해시를 비교하는, 부작용 없는 스캐너."""

    def __init__(self, raw_dir: str, db: WikiDatabase) -> None:
        """스캐너를 초기화한다.

        Args:
            raw_dir: 원본 파일 디렉터리.
            db: 소스 해시를 조회할 WikiDatabase.
        """
        self.raw_dir = raw_dir
        self.db = db

    def scan(self) -> ScanResult:
        """원본 디렉터리를 훑어 변경/삭제된 원본 키를 찾는다. DB는 변경하지 않는다.

        Returns:
            changed와 deleted를 담은 ScanResult.
        """
        known = self.db.list_source_paths()
        if not os.path.isdir(self.raw_dir):
            return ScanResult(changed=[], deleted=sorted(known))

        present: set[str] = set()
        changed: list[str] = []
        for root, _, files in os.walk(self.raw_dir):
            for name in files:
                if is_ignored_name(name):
                    continue
                path = os.path.join(root, name)
                key = to_source_key(self.raw_dir, path)
                present.add(key)
                try:
                    current_hash = calculate_sha256(path)
                except OSError as e:
                    # 읽을 수 없는 파일은 삭제로 보지 않고(present 유지) 이번 실행에서만 건너뛴다.
                    print(f"경고: 원본 파일을 읽을 수 없어 이번 실행에서 건너뜁니다: {key} ({e})", file=sys.stderr)
                    continue
                if self.db.get_source_hash(key) != current_hash:
                    changed.append(key)

        deleted = [key for key in known if key not in present]
        return ScanResult(changed=sorted(changed), deleted=sorted(deleted))
