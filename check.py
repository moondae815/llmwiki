#!/usr/bin/env python3
"""컴파일된 위키 문서 사이의 모순을 점검해 보여주는 CLI."""
import argparse
import os
import sqlite3
import sys

# Add project root to sys.path to run from any directory
project_root = os.path.dirname(os.path.abspath(__file__))
if project_root not in sys.path:
    sys.path.insert(0, project_root)

from src.compiler.core import CompilerSettings, JsonLLM
from src.compiler.crosscheck import CrossChecker
from src.compiler.database import SchemaVersionError, WikiDatabase
from src.compiler.llm_client import LLMClient
from src.compiler.settings import load_settings


def run(
    wiki_dir: str,
    db: WikiDatabase,
    llm_client: JsonLLM,
    settings: CompilerSettings,
    recheck: bool = False,
) -> int:
    """이어진 문서 쌍을 점검하고 요약과 모순 목록을 출력한다.

    Args:
        wiki_dir: 위키 마크다운 폴더 경로(읽기만 한다).
        db: 이미 열린 위키 데이터베이스(닫지 않는다).
        llm_client: JSON 응답을 돌려주는 LLM 클라이언트.
        settings: 컴파일러 설정.
        recheck: True면 유효한 결과가 있는 쌍도 모두 다시 비교해 결과를 바꾼다.

    Returns:
        종료 코드. 위키 폴더가 있고, 실패한 쌍과 읽지 못한 문서가 없고, 중단되지 않았으면 0, 아니면 1.
    """
    # 잘못된 폴더를 주면 모든 문서를 읽을 수 없어 "모순 없음"으로 보이므로, DB를 건드리기 전에 멈춘다.
    if not _wiki_dir_exists(wiki_dir):
        return 1
    checker = CrossChecker(wiki_dir, db, llm_client, settings)
    report = checker.run(recheck=recheck)

    summary = f"완료: 비교 {report.compared}쌍, 건너뜀(변경 없음) {report.skipped}쌍, 실패 {report.failed}쌍"
    if report.unprocessed > 0:
        summary += f", 처리 안 함 {report.unprocessed}쌍"
    print(summary)
    for line in checker.stats.lines():
        print(line)

    if report.conflicts:
        print(f"=== 문서 사이의 모순 {len(report.conflicts)}건 ===")
        for conflict in report.conflicts:
            print(f"- {conflict.title_a} ↔ {conflict.title_b}")
            print(f'  {conflict.title_a}: "{conflict.quote_a}"')
            print(f'  {conflict.title_b}: "{conflict.quote_b}"')
            print(f"  이유: {conflict.reason}")
    elif report.failed == 0 and report.unprocessed == 0 and report.unreadable == 0:
        print("문서 사이의 모순이 없습니다.")
    else:
        print("확인된 모순은 없지만, 비교하지 못한 문서나 쌍이 있습니다.")

    if checker.aborted is not None:
        print(
            f"중단: LLM 서버가 요청을 거부했습니다({checker.aborted}). "
            f"남은 쌍 {report.unprocessed}개는 비교하지 않았습니다. "
            "서버 주소, API 키, 모델 이름, 계정의 결제 상태를 확인한 뒤 다시 실행하세요.",
            file=sys.stderr,
        )
    return 0 if report.failed == 0 and report.unreadable == 0 and checker.aborted is None else 1


def _wiki_dir_exists(wiki_dir: str) -> bool:
    """위키 폴더가 있는지 확인하고, 없으면 오류를 알린다.

    Args:
        wiki_dir: 위키 마크다운 폴더 경로.

    Returns:
        폴더가 있으면 True. 없으면 표준 오류에 안내를 쓰고 False.
    """
    if os.path.isdir(wiki_dir):
        return True
    print(f"오류: 위키 폴더가 없습니다: '{wiki_dir}'. 아무것도 변경하지 않았습니다.", file=sys.stderr)
    return False


def main() -> None:
    """인자를 해석해 설정·DB·LLM 클라이언트를 준비하고 `run`의 종료 코드로 종료한다."""
    # cp949 같은 콘솔·파이프에서도 문서 본문의 글자 때문에 출력이 멈추지 않게 한다.
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            reconfigure(errors="backslashreplace")
    parser = argparse.ArgumentParser(description="Check compiled wiki pages for contradictions between them")
    parser.add_argument("--wiki-dir", default="wiki", help="Directory containing compiled wiki markdown")
    parser.add_argument("--db-path", default="db/llm_wiki.db", help="Path to SQLite wiki database")
    parser.add_argument("--config", default="config/settings.yaml", help="Path to LLM settings yaml file")
    parser.add_argument(
        "--recheck",
        action="store_true",
        help="Compare every related pair again and replace each stored result",
    )
    args = parser.parse_args()

    # DB 파일은 만들지 않는다: 점검할 위키가 없는데 빈 DB를 새로 만들면 오류가 가려진다.
    # 0바이트 파일은 SQLite가 빈 DB로 열어 버리므로 없는 것과 같이 다룬다.
    if not os.path.isfile(args.db_path) or os.path.getsize(args.db_path) == 0:
        print(
            f"오류: 데이터베이스 파일이 없습니다: '{args.db_path}'. 먼저 compile.py를 실행하세요.",
            file=sys.stderr,
        )
        sys.exit(1)

    # DB를 열면 옛 스키마가 올라가므로, 위키 폴더는 그 전에 확인한다.
    if not _wiki_dir_exists(args.wiki_dir):
        sys.exit(1)

    try:
        settings = CompilerSettings.from_dict(load_settings(args.config))
    except ValueError as e:
        print(f"설정 오류: {e}", file=sys.stderr)
        sys.exit(1)

    try:
        db = WikiDatabase(args.db_path)
    except (SchemaVersionError, sqlite3.DatabaseError) as e:
        print(f"데이터베이스 오류: {e}", file=sys.stderr)
        sys.exit(1)

    try:
        code = run(args.wiki_dir, db, LLMClient(config_path=args.config), settings, args.recheck)
    finally:
        db.close()
    sys.exit(code)


if __name__ == "__main__":
    main()
