# 문서 사이의 모순 감지 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 서로 이어진 위키 문서 쌍을 모델로 비교해 모순을 DB에 기록하는 `check.py` 명령과, 그 결과를 문서 화면에 보여 주는 뷰어 배너를 만든다.

**Architecture:** 컴파일러의 LLM 호출 규칙(한도·재시도·중단·통계)을 `LLMCaller`로 떼어내 컴파일러와 새 `CrossChecker`가 함께 쓴다. 결과는 새 표 `cross_checks`(스키마 v4)에 쌍마다 본문 지문과 함께 저장하고, 지문이 지금 디스크 본문과 같은 행만 "유효"하다고 본다. 위키 파일은 읽기만 한다.

**Tech Stack:** Python 3.11+, SQLite3, Pydantic, FastAPI, Vanilla JS, Pytest.

**Spec:** `docs/superpowers/specs/2026-12-13-cross-document-conflicts-design.md`

## Global Constraints

- 위키 파일(`wiki/*.md`)을 쓰거나 바꾸지 않는다. 이 기능은 읽기만 한다.
- `compile.py`의 동작과 출력은 바뀌지 않는다. 기존 테스트는 스키마 버전 숫자를 확인하는 것 말고는 고치지 않고 통과해야 한다. 기존 테스트를 고쳤으면 어느 것을 왜 고쳤는지 보고한다.
- 모든 public 클래스·함수·메서드에 타입 힌트와 한국어 Docstring(기능, Args, Returns).
- DB 쓰기는 `WikiDatabase.transaction()` 컨텍스트 매니저 안에서 한다.
- `src/compiler/llm_client.py`는 고치지 않는다. 프롬프트와 응답 규격은 `src/compiler/prompts.py`에 둔다.
- 뷰어는 DB를 FastAPI `Depends(get_db)`로 받는다.
- 실패하는 테스트를 먼저 쓰고, 실패를 확인한 뒤 구현한다.
- 사용자에게 보이는 문구(출력, 경고, 화면)는 한국어.
- 임시 파일은 작업 폴더 안의 `trial/`(git 제외)에만 만들고 끝나면 지운다.
- 테스트 실행(저장소 루트에서): `uv run --native-tls --no-project --with-requirements requirements.txt python -m pytest -q`. 이 PC에는 `python` 명령이 없다.
- 브랜치 `feat/cross-document-conflicts`에서 작업한다. 병합과 푸시는 하지 않는다.
- 커밋 메시지 끝: `Co-Authored-By: Claude Fable 5.2 <noreply@anthropic.com>`
- 스키마 이름 `wiki_cross_check`, 통계 분류 이름 `인용이 문서에 없음`, 인용 최소 길이는 `core.MIN_KEY_CHARS`(5), 비교 정규화는 `core._key`.

## Review Focus

1. 모델이 인용에서 위키링크 문법·강조 기호·띄어쓰기를 바꿔 옮긴 경우(본문 `[[청크_크기|청크]]는 **200**자` ↔ 인용 `청크는 200자`): 통과해야 한다. → Task 3
2. 점검 도중 Ctrl+C(`KeyboardInterrupt`): 그 전에 끝난 쌍의 결과는 DB에 남아야 한다. → Task 3
3. 사용자가 파일을 고쳤지만 아직 컴파일하지 않아 디스크와 DB 본문이 다른 문서: 디스크 본문으로 비교하고, 뷰어도 디스크 본문으로 유효성을 판단해야 한다. → Task 3, Task 5
4. 제목·인용·이유에 `<script>`나 따옴표가 든 경우: 뷰어 배너에서 글자 그대로 보여야 한다. → Task 5
5. 점검을 한 번도 돌리지 않은 DB(v3에서 막 올라온 것 포함)로 뷰어를 연 경우: 오류 없이 `cross_conflicts: []`. → Task 5

---

### Task 1: DB 스키마 v4와 본문 지문

**Files:**
- Modify: `src/compiler/database.py`, `src/compiler/wiki_files.py`
- Test: `tests/compiler/test_database.py`, `tests/compiler/test_wiki_files.py`

**Interfaces:**
- Produces (`wiki_files.py`): `body_fingerprint(body: str) -> str` — `WikiFile.body`의 UTF-8 SHA-256 16진수. (`read_wiki_file`이 이미 줄바꿈을 `\n`으로 통일하므로 따로 정규화하지 않는다.)
- Produces (`database.py`):
  - `SCHEMA_VERSION = 4`, 표 `cross_checks`(명세 4절의 SQL 그대로).
  - `list_check_documents() -> list[dict[str, Any]]`: 자리표시가 아닌 문서의 `id, title, filepath`, 제목순.
  - `list_related_pairs() -> list[tuple[int, int]]`: 자리표시가 아닌 두 문서의 `(작은 id, 큰 id)`. 한쪽이 다른 쪽을 링크하거나 같은 원본이 둘 다에 기여한 쌍. 중복 없음, 자기 자신 없음, 정렬됨.
  - `save_cross_check(doc_a_id: int, doc_b_id: int, hash_a: str, hash_b: str, findings: list[dict[str, str]]) -> None`: upsert, `checked_at`은 UTC ISO. `doc_a_id >= doc_b_id`면 `ValueError`.
  - `list_cross_checks(doc_id: int | None = None) -> list[dict[str, Any]]`: 키 `doc_a_id, doc_b_id, title_a, title_b, filepath_a, filepath_b, hash_a, hash_b, findings(list로 해석), checked_at`. `doc_id`를 주면 그 문서가 낀 행만. `title_a, title_b` 순.
  - `delete_cross_check(doc_a_id: int, doc_b_id: int) -> None`, `clear_cross_checks() -> None`.

- [ ] **Step 1: 실패하는 테스트 작성**

`tests/compiler/test_wiki_files.py`:
```python
def test_body_fingerprint_ignores_frontmatter_and_newline_style(tmp_path):
    a, b = tmp_path / "a.md", tmp_path / "b.md"
    a.write_bytes("---\ntitle: A\n---\n\n# A\n\n본문\n".encode())
    b.write_bytes("---\r\ntitle: A\r\nsummary: 다름\r\n---\r\n\r\n# A\r\n\r\n본문\r\n".encode())
    fa, fb = read_wiki_file(str(a)), read_wiki_file(str(b))
    assert body_fingerprint(fa.body) == body_fingerprint(fb.body)
    assert body_fingerprint(fa.body) != body_fingerprint(fa.body + "!")
    assert len(body_fingerprint("")) == 64
```

`tests/compiler/test_database.py` (기존 fixture/도우미 방식에 맞춘다):
```python
def test_new_database_is_v4_with_cross_checks(tmp_path): ...
    # PRAGMA user_version == 4, sqlite_master에 cross_checks 있음
def test_v3_database_is_upgraded_and_keeps_data(tmp_path): ...
    # sqlite3로 v3 스키마(현재 CREATE 문 4개 + user_version=3)와 문서 1행을 직접 만든 뒤
    # WikiDatabase로 열면 version 4, 표가 있고, 문서 행이 그대로
def test_v2_database_is_upgraded_to_v4(tmp_path): ...
    # 기존 v2→v3 테스트의 준비 방식을 따르고 최종 version 4, user_edited == 1 유지
def test_cross_check_round_trip_and_ordering(db): ...
    # 문서 3개. save_cross_check(a, b, "ha", "hb", [{"quote_a": "x", "quote_b": "y", "reason": "r"}])
    # list_cross_checks()[0]["findings"] == 그 목록, title_a/title_b/filepath_a/filepath_b 포함
    # 같은 쌍을 다시 저장하면 행이 1개이고 값이 바뀜
    # list_cross_checks(doc_id=c) == []
    # save_cross_check(b, a, ...) → ValueError
def test_cross_checks_cascade_when_a_document_is_deleted(db): ...
def test_delete_and_clear_cross_checks(db): ...
def test_related_pairs_from_links_and_shared_sources(db): ...
    # A→B 링크, B→A 링크도 있어도 (A,B) 한 번
    # 원본 s가 C, D에 기여 → (C,D)
    # A→B 링크이면서 같은 원본도 공유 → 한 번
    # 자리표시 P로 가는 링크 A→P → 없음
    # 자기 링크 A→A → 없음
    # 이어지지 않은 E → 어느 쌍에도 없음
def test_list_check_documents_excludes_placeholders(db): ...
```

- [ ] **Step 2: 실패 확인** — `... -m pytest -q tests/compiler/test_database.py tests/compiler/test_wiki_files.py`. 새 테스트가 `ImportError`/`AttributeError`/버전 불일치로 실패.

- [ ] **Step 3: 구현**
  - `body_fingerprint`를 `wiki_files.py`에 추가.
  - `_init_db`: 새 DB는 표 5개를 만들고 v4. 버전 2면 `_migrate_v2_to_v3()` 뒤 `_migrate_v3_to_v4()`, 버전 3이면 `_migrate_v3_to_v4()`. `_migrate_v2_to_v3`은 이제 버전을 3으로 기록해야 한다(지금은 `SCHEMA_VERSION`을 쓴다).
  - `_migrate_v3_to_v4`: `_migrate_v2_to_v3`과 같은 틀(`BEGIN IMMEDIATE`, 잠금 뒤 버전 재확인, `CREATE TABLE IF NOT EXISTS`, 버전 기록, 실패 시 롤백).
  - `SchemaVersionError` 문구와 클래스 Docstring의 버전 언급을 맞춘다.

- [ ] **Step 4: 전체 테스트 통과 확인** — 스키마 버전 3을 직접 확인하던 기존 테스트가 있으면 4로 고치고 보고에 적는다.

- [ ] **Step 5: 커밋** — `feat: add cross_checks table (schema v4) and body fingerprint`

---

### Task 2: LLM 호출 규칙을 `LLMCaller`로 떼어내기 (동작 변화 없음)

**Files:**
- Create: `src/compiler/llm_calls.py`
- Modify: `src/compiler/core.py`
- Test: `tests/compiler/test_llm_calls.py`

**Interfaces:**
- Produces (`llm_calls.py`): `JsonLLM`, `SourceCompileError`, `InvalidResponse`(지금의 `_InvalidResponse`), `CompileStats`, `FATAL_STATUS_CODES`를 여기로 옮긴다. 그리고

```python
class LLMCaller:
    def __init__(self, llm: JsonLLM, max_input_chars: int, max_retries: int) -> None: ...
    stats: CompileStats
    aborted: str | None
    def call(self, label: str, system: str, user: str, model: type[_M],
             schema_name: str, check: Callable[[_M], _T]) -> _T: ...
```
  `call`의 본문은 지금의 `KnowledgeCompiler._call_llm`과 `_rejection_kind`를 그대로 옮긴 것이다(문구, 통계, 예외 종류 모두 같음).
- `core.py`는 옮긴 이름을 모두 다시 내보낸다(`from src.compiler.llm_calls import ...`; `_InvalidResponse = InvalidResponse`). `from src.compiler.core import SourceCompileError, CompileStats, JsonLLM, FATAL_STATUS_CODES, _InvalidResponse`가 계속 동작해야 한다.
- `KnowledgeCompiler`: `self._caller = LLMCaller(llm_client, settings.max_input_chars, settings.max_retries)`. `stats`와 `aborted`는 `_caller`의 값을 돌려주는 프로퍼티(`aborted`는 설정도 가능). `_call_llm`은 `self._caller.call(...)`로 넘기는 한 줄로 남긴다. `self.llm`은 그대로 둔다.

- [ ] **Step 1: 실패하는 테스트 작성** (`tests/compiler/test_llm_calls.py`, `conftest.FakeLLM` 사용, 작은 Pydantic 모델 `class _R(BaseModel): value: int`)

```python
def test_call_returns_checked_value_and_counts(): ...
    # 응답 {"value": 1}; check=lambda r: r.value → 1; stats.calls == 1, attempts == 1
def test_call_appends_rejection_reason_to_next_attempt(): ...
    # check가 처음에 InvalidResponse("이유", kind="분류")를 던짐 → 두 번째 호출의 user에 "이전 응답이 거부된 이유"와 "이유"
    # stats.recovered == 1, rejections == {"분류": 1}
def test_call_over_input_limit_is_not_sent(): ...
    # max_input_chars=10 → SourceCompileError, llm.calls == [], rejections["입력 한도 초과"] == 1
def test_fatal_status_aborts_and_later_calls_are_not_sent(): ...
    # status_code=401인 예외 → SourceCompileError, aborted에 "HTTP 401", 시도 1회
    # 다음 call은 llm에 닿지 않고 SourceCompileError
def test_all_attempts_fail(): ...
    # max_retries=2, RuntimeError 3개 → SourceCompileError(errors 3개), stats.failed == 1
def test_core_still_exports_the_moved_names(): ...
    # from src.compiler.core import SourceCompileError, CompileStats, JsonLLM, FATAL_STATUS_CODES, _InvalidResponse
    # KnowledgeCompiler(...).stats 가 CompileStats, .aborted 가 None
```

- [ ] **Step 2: 실패 확인** — `ModuleNotFoundError: src.compiler.llm_calls`.
- [ ] **Step 3: 구현** — 위 Interfaces대로 옮긴다. 로직은 바꾸지 않는다.
- [ ] **Step 4: 전체 테스트 통과 확인** — 기존 테스트는 하나도 고치지 않고 통과해야 한다. 고쳐야 했다면 멈추고 이유를 보고한다.
- [ ] **Step 5: 커밋** — `refactor: move the LLM call rules into LLMCaller (no behaviour change)`

---

### Task 3: 프롬프트와 `CrossChecker`

**Files:**
- Modify: `src/compiler/prompts.py`
- Create: `src/compiler/crosscheck.py`
- Test: `tests/compiler/test_prompts.py`, `tests/compiler/test_crosscheck.py`, `tests/conftest.py`(도우미 추가만)

**Interfaces:**
- Consumes: Task 1의 DB 메서드와 `body_fingerprint`, Task 2의 `LLMCaller`, `InvalidResponse`, `SourceCompileError`, `core.CompilerSettings`, `core._key`, `core.MIN_KEY_CHARS`, `wiki_files.read_wiki_file`.
- Produces (`prompts.py`):
  - `CROSS_CHECK_SCHEMA_NAME = "wiki_cross_check"`
  - `class CrossConflict(BaseModel)`: `quote_a: str`, `quote_b: str`, `reason: str` (`extra="forbid"`)
  - `class CrossCheckResult(BaseModel)`: `conflicts: list[CrossConflict]`
  - `build_cross_check_prompt(title_a: str, body_a: str, title_b: str, body_b: str) -> tuple[str, str]` — system에 명세 5.2의 지시 다섯 가지와 JSON 스키마, user에 `## 문서 A: {title_a}`·본문, `## 문서 B: {title_b}`·본문.
- Produces (`crosscheck.py`):

```python
@dataclass(frozen=True)
class Conflict:
    title_a: str; title_b: str; quote_a: str; quote_b: str; reason: str

@dataclass
class CheckReport:
    compared: int = 0      # 호출해 결과를 저장한 쌍
    skipped: int = 0       # 유효한 결과가 있어 건너뛴 쌍
    failed: int = 0        # 호출·검증·한도·저장 직전 변경으로 저장하지 못한 쌍
    unprocessed: int = 0   # 중단되어 시도하지 않은 쌍
    conflicts: list[Conflict] = field(default_factory=list)  # 지금 유효한 모든 모순

def read_body(wiki_dir: str, filepath: str) -> str | None
    # os.path.join(wiki_dir, filepath)를 read_wiki_file로 읽어 본문을 돌려준다.
    # 파일 없음, WikiFileError, OSError → None.

def valid_conflicts(db: WikiDatabase, wiki_dir: str, doc_id: int | None = None) -> list[Conflict]
    # list_cross_checks(doc_id) 가운데 두 본문 지문이 모두 저장값과 같은 행의 항목. 행 순서, 그 안에서는 저장 순서.

class CrossChecker:
    def __init__(self, wiki_dir: str, db: WikiDatabase, llm_client: JsonLLM,
                 settings: CompilerSettings = CompilerSettings()) -> None: ...
    stats: CompileStats        # LLMCaller의 것
    aborted: str | None
    def run(self, recheck: bool = False,
            report: Callable[[str], None] = print,
            warn: Callable[[str], None] = ...) -> CheckReport: ...
```
  `warn`의 기본값은 stderr로 출력하는 함수.

`run`의 순서(명세 5.1):
1. `list_check_documents()`의 각 문서를 `read_body`로 읽는다. `None`이면 `warn`으로 알리고 비교 대상에서 뺀다.
2. `recheck`면 `clear_cross_checks()`. 아니면 `list_cross_checks()`의 각 행에서, **읽은** 문서의 지문이 저장값과 다르면 `delete_cross_check`. 읽지 못했거나 비교 대상이 아닌 문서가 낀 행은 그대로 둔다.
3. `list_related_pairs()` 가운데 두 문서 모두 읽은 쌍을 `(title_a, title_b)` 순으로 돈다. 남아 있는 행이 있으면(=유효) `skipped`. 없으면 호출.
4. 호출: `LLMCaller.call("비교", system, user, CrossCheckResult, CROSS_CHECK_SCHEMA_NAME, check)`. `SourceCompileError`면 `failed`, `warn`으로 쌍 이름과 이유. `aborted`가 서면 남은 쌍 수를 `unprocessed`에 넣고 멈춘다.
5. 저장 직전에 두 파일을 다시 읽어 지문이 호출 전과 같을 때만 `save_cross_check`. 다르면 `failed`와 경고.
6. 쌍마다 `report(f"비교 {i}/{n}: {title_a} ↔ {title_b} — 모순 {k}건")` (건너뛴 쌍은 `— 건너뜀(변경 없음)`, 실패는 `— 실패`). `n`은 후보 쌍 수.
7. `conflicts = valid_conflicts(db, wiki_dir)`.

`check`(명세 5.3): 각 항목의 `_key(quote_a)`가 `_key(body_a)` 안에, `_key(quote_b)`가 `_key(body_b)` 안에 있어야 하고 길이가 `MIN_KEY_CHARS` 이상, `reason.strip()`이 비지 않아야 한다. 아니면 `InvalidResponse(어느 문서의 어느 인용인지 적은 문구, kind="인용이 문서에 없음")`(빈 이유도 같은 분류). 같은 `(quote_a, quote_b)`는 첫 번째만 남긴다. 저장하는 값은 `strip()`한 원문.

- [ ] **Step 1: 실패하는 테스트 작성**

`tests/conftest.py`에 도우미 추가:
```python
def cross(*items: tuple[str, str, str]) -> dict[str, Any]:
    """문서 비교 응답을 만든다. items는 (quote_a, quote_b, reason)."""
    return {"conflicts": [{"quote_a": a, "quote_b": b, "reason": r} for a, b, r in items]}
```

`tests/compiler/test_prompts.py`:
```python
def test_cross_check_prompt_contains_both_documents_and_rules():
    system, user = build_cross_check_prompt("A", "# A\n\n가", "B", "# B\n\n나")
    assert "## 문서 A: A" in user and "## 문서 B: B" in user and "가" in user and "나" in user
    assert "quote_a" in system and "그대로" in system and "빈" in system
```

`tests/compiler/test_crosscheck.py` — 준비 도우미: `_doc(ws, title, body, links=(), source=None)`가 `write_wiki_file`로 `wiki/{title}.md`를 쓰고 `upsert_document`·`add_link`·`upsert_source`+`set_contribution`으로 DB를 맞춘다. `_checker(ws, llm, **settings)`는 `CrossChecker(ws.wiki_dir, ws.db, llm, CompilerSettings(**settings))`. `_snapshot(ws)`는 위키 폴더의 `{파일명: 바이트}`.

기본 본문: `A = "# A\n\n청크는 200~300 토큰으로 자른다."`, `B = "# B\n\n청크 크기는 800~1000 토큰이 적당하다."`, A가 B를 링크. `HIT = cross(("청크는 200~300 토큰으로 자른다.", "청크 크기는 800~1000 토큰이 적당하다.", "범위가 다르다"))`.

```python
def test_conflict_is_stored_and_reported(ws): ...
    # run() → compared 1, conflicts == [Conflict("A","B",인용a,인용b,"범위가 다르다")], DB 행 1개
def test_no_conflict_still_stores_a_row(ws): ...            # cross() → 행 1개, findings == []
def test_second_run_makes_no_calls(ws): ...                  # 두 번째 FakeLLM([]) → skipped 1, conflicts 유지
def test_changed_body_rechecks_only_pairs_with_that_page(ws): ...
    # A–B, B–C, C–D(링크) 저장 뒤 A 파일 본문을 바꿈 → 호출 1회(A–B), skipped 2
def test_frontmatter_only_change_does_not_recheck(ws): ...   # A의 머리말 summary만 바꿈 → 호출 0
def test_recheck_compares_everything_again(ws): ...          # run(recheck=True) → 호출 수 == 쌍 수
def test_disk_body_is_used_when_it_differs_from_the_db(ws): ...
    # 파일 본문만 고침(DB content는 옛것) → 호출의 user에 고친 문장이 있고 옛 문장은 없음
def test_placeholder_and_unrelated_pages_are_not_compared(ws): ...
def test_missing_file_is_skipped_with_a_warning_and_keeps_its_rows(ws): ...
    # A–B 결과 저장 → B 파일 삭제 → run: 경고에 "B", 호출 0, DB 행은 남음, conflicts == []
def test_non_utf8_file_is_skipped_with_a_warning(ws): ...
def test_quote_not_in_document_is_retried_then_accepted(ws): ...
    # 첫 응답의 quote_a가 문서에 없음 → 두 번째 호출 user에 거부 이유, stats.rejections["인용이 문서에 없음"] == 1
def test_quote_never_valid_stores_nothing_and_moves_on(ws): ...
    # A–B는 3번 모두 틀림, B–C는 정상 → failed 1, compared 1, A–B 행 없음
def test_swapped_quotes_are_rejected(ws): ...                # quote_a에 B의 문장
def test_quote_with_different_spacing_links_and_emphasis_is_accepted(ws): ...
    # 본문 "[[청크_크기|청크]]는 **200**자로 자른다." ↔ 인용 "청크는 200자로  자른다."
def test_empty_reason_and_short_quote_are_rejected(ws): ...
def test_duplicate_findings_are_stored_once(ws): ...
def test_pair_over_input_limit_fails_without_a_call(ws): ... # max_input_chars 작게 → failed 1, llm.calls == []
def test_fatal_status_stops_and_keeps_earlier_results(ws): ...
    # 쌍 3개: 첫째 정상, 둘째 status_code=401 예외 → compared 1, failed 1, unprocessed 1, aborted 설정, 첫째 행 남음
def test_keyboard_interrupt_keeps_earlier_results(ws): ...
    # 둘째 응답이 KeyboardInterrupt를 던지는 함수 → pytest.raises(KeyboardInterrupt), 첫째 행은 DB에 있음
def test_file_changed_during_the_call_is_not_stored(ws): ...
    # 응답을 돌려주는 함수가 A 파일 본문을 바꿈 → failed 1, 행 없음
def test_row_survives_when_the_link_is_removed(ws): ...
    # 저장 뒤 clear_document_links → run: 호출 0, conflicts에 그대로 있음
def test_wiki_files_are_never_modified(ws): ...
    # 모순·실패·건너뜀이 섞인 run 전후로 _snapshot(ws)가 같음
def test_valid_conflicts_for_one_document(ws): ...
    # valid_conflicts(db, wiki_dir, doc_id=B의 id) → B가 낀 것만; B 본문을 바꾸면 []
```

- [ ] **Step 2: 실패 확인** — `ImportError`(`build_cross_check_prompt`, `src.compiler.crosscheck`).
- [ ] **Step 3: 구현** — 위 Interfaces와 순서대로. 프롬프트 문장은 `build_merge_prompt`의 말투를 따른다.
- [ ] **Step 4: 전체 테스트 통과 확인**
- [ ] **Step 5: 커밋** — `feat: compare related pages for contradictions and store valid findings`

---

### Task 4: `check.py` 명령

**Files:**
- Create: `check.py`
- Test: `tests/test_check_cli.py`

**Interfaces:**
- Consumes: `CrossChecker`, `CheckReport`, `Conflict`.
- Produces:
  - `run(wiki_dir: str, db: WikiDatabase, llm_client: JsonLLM, settings: CompilerSettings, recheck: bool = False) -> int`
  - `main() -> None` — 인자 `--wiki-dir`(기본 `wiki`), `--db-path`(`db/llm_wiki.db`), `--config`(`config/settings.yaml`), `--recheck`. `--db-path`가 파일이 아니면 `오류: 데이터베이스 파일이 없습니다: '<경로>'. 먼저 compile.py를 실행하세요.`를 stderr에 쓰고 종료 코드 1(DB 파일을 만들지 않는다). 설정 오류·`SchemaVersionError`는 `compile.py`와 같은 문구 형식, 종료 코드 1.

`run`의 출력(stdout, 명세 5.4):
```
완료: 비교 {compared}쌍, 건너뜀(변경 없음) {skipped}쌍, 실패 {failed}쌍[, 처리 안 함 {unprocessed}쌍]
{stats.lines()의 각 줄}
=== 문서 사이의 모순 {N}건 ===
- {title_a} ↔ {title_b}
  {title_a}: "{quote_a}"
  {title_b}: "{quote_b}"
  이유: {reason}
```
- `처리 안 함` 부분은 `unprocessed > 0`일 때만.
- 모순이 없으면 `=== ... ===` 대신 `문서 사이의 모순이 없습니다.`
- 중단되면 stderr에 `중단: LLM 서버가 요청을 거부했습니다({aborted}). 남은 쌍 {unprocessed}개는 비교하지 않았습니다. 서버 주소, API 키, 모델 이름, 계정의 결제 상태를 확인한 뒤 다시 실행하세요.`
- 반환: `failed == 0 and aborted is None`이면 0, 아니면 1.

- [ ] **Step 1: 실패하는 테스트 작성** (`tests/test_check_cli.py`, `capsys`; Task 3의 준비 도우미를 `conftest.py`로 옮겨 함께 쓴다)

```python
def test_run_prints_summary_and_conflicts_and_returns_zero(ws, capsys): ...
    # out에 "완료: 비교 1쌍, 건너뜀(변경 없음) 0쌍, 실패 0쌍", "=== 문서 사이의 모순 1건 ===",
    # "- A ↔ B", '  A: "청크는 200~300 토큰으로 자른다."', "  이유: 범위가 다르다"; "처리 안 함" 없음
def test_run_without_conflicts_says_so(ws, capsys): ...       # "문서 사이의 모순이 없습니다."
def test_second_run_lists_cached_conflicts(ws, capsys): ...   # 호출 0회인데 목록에 그대로 나옴
def test_run_returns_one_when_a_pair_failed(ws, capsys): ...
def test_run_abort_prints_notice_and_unprocessed_count(ws, capsys): ...
    # err에 "중단:" 과 "남은 쌍 1개", out에 "처리 안 함 1쌍", 목록도 출력됨, 반환 1
def test_main_refuses_a_missing_database(tmp_path, monkeypatch, capsys): ...
    # sys.argv 설정 → SystemExit(1), err에 "데이터베이스 파일이 없습니다", 그 경로에 파일이 생기지 않음
```

- [ ] **Step 2: 실패 확인** — `ModuleNotFoundError: check`.
- [ ] **Step 3: 구현** — `compile.py`의 구조(`sys.path` 추가, `run`/`main` 분리, `finally: db.close()`)를 따른다.
- [ ] **Step 4: 전체 테스트 통과 확인**
- [ ] **Step 5: 커밋** — `feat: add check.py to report contradictions between pages`

---

### Task 5: 뷰어 API와 배너

**Files:**
- Modify: `src/viewer/main.py`, `src/viewer/templates/index.html`
- Test: `tests/viewer/test_main.py`, `tests/viewer/test_static_viewer.py`

**Interfaces:**
- Consumes: `crosscheck.valid_conflicts(db, wiki_dir, doc_id)`.
- Produces: `GET /api/documents/{title}` 응답에 `cross_conflicts: list[{"other_title", "quote_here", "quote_there", "reason"}]`. 열린 문서가 `title_a`면 here=`quote_a`, 아니면 here=`quote_b`. `other_title` 순, 그 안에서는 저장 순서. 없으면 `[]`. 다른 필드와 다른 API는 그대로.
- 화면: `id="cross-conflict-banner"`(기본 `hidden`)과 그 안의 `id="cross-conflict-list"`, 제목 `다른 문서와 내용이 어긋납니다`. 함수 `renderCrossConflicts(items)`가 목록을 비우고 항목마다 상대 제목(누르면 `loadDocument(other_title)`), `이 문서: "…"`, `그 문서: "…"`, 이유를 **`textContent`로** 넣는다. `loadDocument`의 성공 경로에서 호출하고, 오류 경로에서는 배너를 숨긴다. 기존 `conflict-banner`는 건드리지 않는다.

주의: `valid_conflicts`는 `os.path.join(wiki_dir, filepath)`로 읽는다. 뷰어의 `wiki_dir`가 설정되지 않은 경우(`None`)에는 `cross_conflicts`를 `[]`로 한다.

- [ ] **Step 1: 실패하는 테스트 작성**

`tests/viewer/test_main.py` (기존 `setup_api_env`가 만드는 위키 폴더·DB에 문서 A, B 파일과 행을 더하고 `save_cross_check`로 결과를 넣는 도우미를 둔다. 지문은 `body_fingerprint(read_wiki_file(path).body)`):
```python
def test_document_lists_cross_conflicts_on_both_sides(setup_api_env): ...
    # GET A → [{"other_title": "B", "quote_here": 인용a, "quote_there": 인용b, "reason": "r"}]
    # GET B → other_title "A", quote_here 인용b, quote_there 인용a
def test_cross_conflicts_disappear_when_either_body_changes(setup_api_env): ...
    # B 파일 본문을 고침 → GET A, GET B 모두 []
def test_cross_conflicts_survive_a_frontmatter_only_change(setup_api_env): ...
def test_cross_conflicts_use_the_disk_body_not_the_db_content(setup_api_env): ...
    # DB content는 다르지만 지문은 디스크 본문 기준으로 저장 → 보임
def test_cross_conflicts_skip_a_row_whose_other_file_is_missing(setup_api_env): ...
def test_document_without_checks_has_an_empty_list(setup_api_env): ...
def test_cross_conflict_text_is_returned_verbatim(setup_api_env): ...
    # reason '<script>alert(1)</script> "x"' → JSON 값이 그대로(이스케이프·변형 없음)
```

`tests/viewer/test_static_viewer.py`:
```python
def test_cross_conflict_banner_is_in_the_page_and_filled_as_text():
    html = TestClient(app).get("/").text
    assert 'id="cross-conflict-banner"' in html and 'id="cross-conflict-list"' in html
    assert "다른 문서와 내용이 어긋납니다" in html
    body = html[html.index("function renderCrossConflicts"):]
    body = body[:body.index("\n        }\n")]
    assert "textContent" in body and "innerHTML" not in body
    assert "renderCrossConflicts(doc.cross_conflicts" in html
```
(함수 끝을 자르는 기준은 실제 들여쓰기에 맞춘다. 요점은 그 함수 안에 `innerHTML`이 없다는 것이다. 목록을 비울 때는 `replaceChildren()`을 쓴다.)

- [ ] **Step 2: 실패 확인** — `KeyError: 'cross_conflicts'`, 배너 문자열 없음.
- [ ] **Step 3: 구현** — CSS는 `.conflict-banner`의 스타일을 재사용하고, 목록 항목의 간격만 더한다.
- [ ] **Step 4: 전체 테스트 통과 확인**
- [ ] **Step 5: 커밋** — `feat: show contradictions with other pages in the viewer`

---

### Task 6: 문서

**Files:**
- Modify: `README.md`, `AGENTS.md`, `docs/airgap-trial/README.md`, `docs/superpowers/specs/2026-12-11-compiler-1n-redesign-design.md`

- [ ] **Step 1: `README.md`** — "문서 사이의 모순 점검" 절을 추가한다. 넣을 내용: 명령과 옵션(`--recheck` 포함), 비교하는 쌍(서로 링크하거나 같은 원본에서 나온 문서)과 놓치는 것(이어지지 않은 문서), 근거 문장이 문서에 실제로 있을 때만 저장한다는 것, 문서가 바뀌면 그 결과는 보이지 않고 다음 점검에서 그 쌍만 다시 비교한다는 것, 위키 파일을 바꾸지 않는다는 것, 종료 코드(모순이 있어도 0), 컴파일과 동시에 실행하지 말 것, DB 스키마가 4로 오르며 올린 DB는 예전 코드로 열 수 없다는 것, 명세 9절의 한계.
- [ ] **Step 2: `AGENTS.md`** — 2절 명령 목록에 `python check.py`(문서 사이의 모순 점검)를 추가한다. 다른 줄은 건드리지 않는다.
- [ ] **Step 3: `docs/airgap-trial/README.md`** — 시험 절차 끝에 단계를 하나 더한다: `python check.py --wiki-dir trial\airgap\wiki --db-path trial\airgap\db\llm_wiki.db --config <그 문서가 쓰는 설정 경로>` 실행, 적을 것(걸린 시간, 비교·실패 쌍 수, 통계 줄의 `인용이 문서에 없음` 횟수, 찾은 모순 가운데 맞는 것과 틀린 것의 수), 뷰어에서 배너 확인. 경로와 설정 파일 이름은 그 문서의 앞 단계와 똑같이 맞춘다.
- [ ] **Step 4: 1:N 명세서** — 2절 비목표의 "서로 다른 문서에 들어간 주장 사이의 모순 감지" 줄과 11절의 "충돌 감지는 한 문서 안에서만 작동한다" 줄 끝에 `(컴파일 단계에서는 하지 않는다. 별도 점검 명령: 2026-12-13-cross-document-conflicts-design.md)`를 덧붙인다. 11절 개정 이력에 날짜와 한 줄을 추가한다.
- [ ] **Step 5: 전체 테스트 통과 확인** (문서를 읽는 테스트가 있을 수 있다)
- [ ] **Step 6: 커밋** — `docs: describe the cross-document contradiction check`
