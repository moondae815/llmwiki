#!/usr/bin/env python3
"""원본 문서를 LLM 지식 위키로 컴파일하는 CLI."""
import argparse
import os
import sys

# Add project root to sys.path to run from any directory
project_root = os.path.dirname(os.path.abspath(__file__))
if project_root not in sys.path:
    sys.path.insert(0, project_root)

from src.compiler.core import CompilerSettings, JsonLLM, KnowledgeCompiler
from src.compiler.database import SchemaVersionError, WikiDatabase
from src.compiler.llm_client import LLMClient
from src.compiler.scanner import IncrementalScanner
from src.compiler.settings import load_settings


def run(
    raw_dir: str,
    wiki_dir: str,
    db: WikiDatabase,
    llm_client: JsonLLM,
    settings: CompilerSettings,
    allow_delete_all: bool = False,
) -> int:
    """스캔 → 삭제 처리 → 변경 처리 → INDEX 생성 순서로 컴파일을 한 번 실행한다.

    Args:
        raw_dir: 원본 폴더 경로.
        wiki_dir: 위키 마크다운 출력 폴더 경로.
        db: 이미 열린 위키 데이터베이스(닫지 않는다).
        llm_client: JSON 응답을 돌려주는 LLM 클라이언트.
        settings: 컴파일러 설정.
        allow_delete_all: True면 DB의 모든 원본이 사라진 경우(새 파일이 있어도)에도 진행한다.

    Returns:
        종료 코드. 성공 0, 실패한 원본이 있거나 원본 폴더가 없으면 1,
        등록된 원본이 전부 사라져 전체 삭제 방지 장치가 작동하면 2.
    """
    if not os.path.isdir(raw_dir):
        # 스캔(따라서 전체 삭제 방지 장치)보다 먼저 확인한다: 없는 폴더는 항상 잘못된 경로다.
        print(f"오류: 원본 폴더가 없습니다: '{raw_dir}'. 아무것도 변경하지 않았습니다.", file=sys.stderr)
        return 1

    compiler = KnowledgeCompiler(raw_dir, wiki_dir, db, llm_client, settings)
    scan = IncrementalScanner(raw_dir, db).scan()
    if not scan.changed and not scan.deleted:
        # 이전 실행이 중간에 끊겼으면 INDEX.md가 DB와 다를 수 있으므로 항상 다시 쓴다.
        compiler.update_index_file()
        print("변경 없음: 컴파일할 원본이 없습니다.")
        _report_untracked(compiler)
        return 0

    known = db.list_source_paths()
    if not allow_delete_all and known and set(known) <= set(scan.deleted):
        # 등록된 원본이 전부 사라졌다면 새 파일이 있어도 잘못된 폴더일 가능성이 크다.
        new_note = f" (이 폴더에서 새 파일 {len(scan.changed)}개가 발견되었습니다)" if scan.changed else ""
        print(
            f"오류: 원본 폴더 '{raw_dir}'에서 등록된 원본 {len(known)}개가 모두 사라졌습니다{new_note}. "
            "경로가 잘못되었을 수 있어 아무것도 변경하지 않았습니다. "
            "정말 모두 교체/삭제하려면 --allow-delete-all 옵션을 사용하세요.",
            file=sys.stderr,
        )
        return 2

    failed: list[str] = []
    jobs = [("삭제 처리", key, compiler.remove_source) for key in scan.deleted]
    jobs += [("컴파일", key, compiler.compile_source) for key in scan.changed]
    for position, (label, key, process) in enumerate(jobs):
        print(f"{label}: {key}")
        if not process(key):
            failed.append(key)
        if compiler.aborted is not None:
            # 인증·결제·주소 문제는 다음 원본에서도 똑같이 실패하므로 남은 원본은 시도하지 않는다.
            skipped = [k for _, k, _ in jobs[position + 1:]]
            failed.extend(skipped)
            print(
                f"중단: LLM 서버가 요청을 거부했습니다({compiler.aborted}). "
                f"남은 원본 {len(skipped)}개는 처리하지 않았습니다. "
                "서버 주소, API 키, 모델 이름, 계정의 결제 상태를 확인한 뒤 다시 실행하세요.",
                file=sys.stderr,
            )
            break

    if not failed:
        # 지워진 문서로 가는 링크는 실행 끝에, 그 문서가 끝내 돌아오지 않았을 때만 푼다. 실패한 원본이
        # 있으면 그 원본이 다음 실행에서 문서를 다시 만들 수 있으므로 풀지 않는다(미작성으로 남는다).
        compiler.unlink_removed_pages()
    compiler.update_index_file()
    print(f"완료: 삭제 {len(scan.deleted)}개, 변경·신규 {len(scan.changed)}개 처리, 실패 {len(failed)}개")
    for line in compiler.stats.lines():
        print(line)
    _report_untracked(compiler)

    if failed:
        print("\n=== 처리에 실패한 원본 (다음 실행에서 다시 시도됩니다) ===", file=sys.stderr)
        for key in failed:
            print(f"- {key}", file=sys.stderr)
        return 1
    return 0


def _report_untracked(compiler: KnowledgeCompiler) -> None:
    """위키 폴더에 있지만 컴파일러가 추적하지 않는 파일을 경고로 알린다.

    Args:
        compiler: 이번 실행의 컴파일러.

    Returns:
        None.
    """
    names = compiler.untracked_files()
    if names:
        print(
            f"경고: 위키 폴더에 컴파일러가 추적하지 않는 파일이 {len(names)}개 있습니다 "
            f"(목차와 뷰어에 나타나지 않습니다): {', '.join(names)}",
            file=sys.stderr,
        )


def main() -> None:
    """인자를 해석해 설정·DB·LLM 클라이언트를 준비하고 `run`의 종료 코드로 종료한다."""
    parser = argparse.ArgumentParser(description="Compile raw sources into LLM Knowledge Wiki")
    parser.add_argument("--raw-dir", default="raw_sources", help="Directory containing raw markdown sources")
    parser.add_argument("--wiki-dir", default="wiki", help="Directory where compiled wiki markdown is saved")
    parser.add_argument("--db-path", default="db/llm_wiki.db", help="Path to SQLite wiki database")
    parser.add_argument("--config", default="config/settings.yaml", help="Path to LLM settings yaml file")
    parser.add_argument(
        "--allow-delete-all",
        action="store_true",
        help="Allow deleting every known source when none of them remain in the raw directory "
        "(a missing raw directory is always an error)",
    )
    args = parser.parse_args()

    # raw_dir는 만들지 않는다: 잘못된 경로가 빈 폴더로 생성되면 전체 삭제 방지 장치가 무력해진다.
    os.makedirs(args.wiki_dir, exist_ok=True)
    os.makedirs(os.path.dirname(args.db_path) or ".", exist_ok=True)

    try:
        settings = CompilerSettings.from_dict(load_settings(args.config))
    except ValueError as e:
        print(f"설정 오류: {e}", file=sys.stderr)
        sys.exit(1)

    try:
        db = WikiDatabase(args.db_path)
    except SchemaVersionError as e:
        print(f"데이터베이스 오류: {e}", file=sys.stderr)
        sys.exit(1)

    try:
        code = run(
            args.raw_dir, args.wiki_dir, db, LLMClient(config_path=args.config), settings, args.allow_delete_all
        )
    finally:
        db.close()
    sys.exit(code)


if __name__ == "__main__":
    main()
