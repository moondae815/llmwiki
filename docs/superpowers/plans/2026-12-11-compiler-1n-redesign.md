# 컴파일러 1:N 재설계 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 원본 1개가 위키 문서 0~N개를 만들고 고치며, 원본이 수정·삭제되면 그 기여분을 문서에서 고치거나 걷어내는 컴파일러로 바꾼다.

**Architecture:** 원본마다 "계획 호출 1회 → 문서별 병합 호출"을 메모리에서 수행하고, 전부 성공했을 때만 DB 트랜잭션 하나와 파일 교체로 반영한다. 원본이 각 문서에 기여한 내용을 `contributions` 테이블에 보관해 철회의 근거로 쓴다. `llm_client.py`는 위키를 모르는 `complete_json` 래퍼로 남기고, 프롬프트·규격·제목 정규화·파일 입출력은 각각 별도 모듈로 둔다.

**Tech Stack:** Python 3.11+, SQLite3, Pydantic v2, OpenAI SDK(Ollama OpenAI 호환 API), PyYAML, FastAPI, Pytest

**Spec:** `docs/superpowers/specs/2026-12-11-compiler-1n-redesign-design.md` — 실행자는 이 계획과 함께 명세를 읽는다. 아래에서 "명세 N절"은 이 문서를 가리킨다.

## Global Constraints

- 새로 쓰거나 고치는 모든 Python 코드에 타입 힌트를 달고, public 클래스·함수·메서드에 Docstring(기능, 매개변수, 반환값)을 단다 (AGENTS.md 3절).
- 사용자에게 보이는 출력과 문서는 한국어.
- 테스트는 네트워크를 쓰지 않는다. LLM은 `tests/conftest.py`의 `FakeLLM`으로 대체한다.
- 테스트는 `tmp_path`만 쓴다. AGENTS.md 5절(워크스페이스 밖에 임시 파일 금지)에 맞춰 `pytest.ini`에 `addopts = --basetemp=.pytest_tmp`를 두고 `.gitignore`에 `.pytest_tmp/`를 추가한다(Task 1). 그 밖의 테스트 산출물을 저장소에 남기지 않는다.
- `llm_client.py`에 위키 전용 프롬프트·규격을 넣지 않는다.
- DB 스키마 버전: `PRAGMA user_version = 2`.
- 기본값: `max_input_chars` 80000, `max_documents_per_source` 8, `max_retries` 2, `temperature` 0, `request_timeout_seconds` 600, 요약 최대 200자, 추가 병합 최소 길이 비율 0.5, 제목 최대 100자.
- 원본 키: `raw_dir` 기준 상대 경로, 구분자 `/`. 문서 `filepath`: `"{title}.md"`.
- 파일은 UTF-8, 줄바꿈 `\n`으로 쓴다. 읽을 때는 `utf-8-sig`로 읽어 BOM을 제거한다.
- 테스트 실행: `pytest -v`. 이 저장소의 Windows 개발 PC에는 `python`이 없으므로 `uv run --native-tls --no-project --with-requirements requirements.txt python -m pytest -v`를 쓴다. 아래 단계의 `pytest ...`는 이 접두사를 붙여 실행한다.
- 커밋은 `feature/compiler-1n-redesign` 브랜치에 한다.

## Review Focus

명세가 직접 말하지 않지만 실제 사용에서 걸릴 가능성이 높은 것들. 각 항목의 테스트는 표시된 Task에 들어 있다.

1. **`--raw-dir`를 잘못 주거나 빈 폴더를 가리킴** → DB의 모든 원본이 "삭제됨"으로 잡혀 위키 전체가 지워진다. 기대: DB에 원본이 1개 이상 있는데 전부 사라졌으면 아무것도 하지 않고 중단하며, `--allow-delete-all`을 줘야 진행한다. (Task 9)
2. **로컬 모델이 JSON을 코드 펜스(```` ```json ````)나 `<think>…</think>` 뒤에 붙여 응답** → 기대: 벗겨내고 파싱한다. (Task 6)
3. **`raw_sources/`에 UTF-8이 아닌 파일·빈 파일이 있음** → 기대: UTF-8이 아닌 파일은 그 원본만 명확한 메시지로 실패하고 나머지는 계속 처리한다. 공백뿐인 파일은 LLM 호출 없이 "지식 없음"으로 해시를 기록한다. (Task 7)
4. **계획이 같은 문서를 두 번 반환(제목이 정규화 후 같거나 대소문자만 다름)** → 기대: 내용을 이어 하나의 병합으로 처리한다. 두 번 병합해 서로 덮어쓰지 않는다. (Task 7)
5. **사용자가 위키 파일을 손으로 지웠는데 DB 행은 남아 있음** → 기대: DB의 `content`를 현재 본문으로 삼아 병합한다. 다른 원본이 기여한 내용을 잃지 않는다. (Task 7)

---

## 파일 구조

| 파일 | 책임 |
|---|---|
| `src/compiler/settings.py` (신규) | `settings.yaml` 읽기와 기본값 |
| `src/compiler/database.py` (수정) | 스키마 v2, `transaction()`, 원본·문서·기여분·링크 CRUD |
| `src/compiler/scanner.py` (신규) | 해시 계산, 원본 키, 변경·삭제 감지 (DB를 바꾸지 않음) |
| `src/compiler/titles.py` (신규) | 제목 정규화, 안전한 경로, 본문 링크 추출·재작성 |
| `src/compiler/wiki_files.py` (신규) | 프론트매터 읽기·쓰기, 원자적 파일 교체 |
| `src/compiler/prompts.py` (신규) | Pydantic 응답 규격, 계획·병합 프롬프트 생성 |
| `src/compiler/llm_client.py` (수정) | 범용 `complete_json` |
| `src/compiler/core.py` (재작성) | `KnowledgeCompiler`: 원본 하나의 계획·병합·반영 |
| `compile.py` (수정) | CLI, 실행 순서, 전체 삭제 방지 |
| `src/viewer/main.py`, `templates/index.html` (수정), `static/vendor/d3.v7.min.js` (신규) | `conflict_reason`·`is_placeholder` 응답, D3 로컬 제공 |
| `tests/conftest.py` (신규) | `FakeLLM`, 공용 픽스처 (컴파일러·CLI 테스트 공용) |

`src/compiler/core.py`에 있던 `IncrementalScanner`와 `calculate_sha256`은 `scanner.py`로 옮기고 `core.py`에서 다시 내보내지 않는다.

---

### Task 1: 설정 로더와 의존성

**Files:**
- Create: `src/compiler/settings.py`, `tests/compiler/test_settings.py`
- Modify: `requirements.txt`, `config/settings.yaml`, `pytest.ini`, `.gitignore`

**Interfaces:**
- Produces:
  - `DEFAULT_SETTINGS: dict[str, Any]` — 명세 6.2절의 키와 값 그대로 (`provider: "ollama"`, `model: "llmwiki-qwen"`, `ollama_url: "http://localhost:11434/v1"`, `temperature: 0`, `reasoning_effort: None`, `structured_output: "json_schema"`, `max_input_chars: 80000`, `max_documents_per_source: 8`, `max_retries: 2`, `request_timeout_seconds: 600`)
  - `load_settings(config_path: str) -> dict[str, Any]` — 기본값 위에 파일 값을 덮어쓴 새 dict. 파일이 없으면 기본값. YAML이 깨졌거나 최상위가 매핑이 아니면 `ValueError`(경로 포함).

- [ ] **Step 1: 실패하는 테스트 작성** (`tests/compiler/test_settings.py`)

```python
def test_missing_file_returns_defaults(tmp_path):
    s = load_settings(str(tmp_path / "none.yaml"))
    assert s["provider"] == "ollama" and s["max_input_chars"] == 80000
    assert s["max_documents_per_source"] == 8 and s["max_retries"] == 2
    assert s["reasoning_effort"] is None and s["structured_output"] == "json_schema"

def test_file_overrides_only_given_keys(tmp_path):
    p = tmp_path / "s.yaml"; p.write_text("model: other\nmax_retries: 5\n", encoding="utf-8")
    s = load_settings(str(p))
    assert s["model"] == "other" and s["max_retries"] == 5 and s["temperature"] == 0

def test_broken_yaml_raises_value_error(tmp_path):
    p = tmp_path / "s.yaml"; p.write_text("model: [unclosed", encoding="utf-8")
    with pytest.raises(ValueError, match="s.yaml"):
        load_settings(str(p))

def test_load_does_not_mutate_defaults(tmp_path):
    load_settings(str(tmp_path / "none.yaml"))["model"] = "x"
    assert DEFAULT_SETTINGS["model"] == "llmwiki-qwen"
```

- [ ] **Step 2: 실패 확인** — `pytest tests/compiler/test_settings.py -v` → `ModuleNotFoundError`
- [ ] **Step 3: `settings.py` 구현**
- [ ] **Step 4: `config/settings.yaml`을 명세 6.2절 내용(주석 포함)으로 교체**
- [ ] **Step 5: `requirements.txt` 갱신** — `jinja2` 제거, `pydantic` 추가, 모든 줄을 `패키지==버전`으로 고정. 버전은 `uv pip compile --native-tls requirements.txt`(고정 전 파일 기준)가 고른 값을 쓴다. 직접 의존성 8개(`pytest`, `openai`, `pyyaml`, `fastapi`, `uvicorn`, `markdown`, `httpx`, `pydantic`)만 적는다.
- [ ] **Step 6: `pytest.ini`에 `addopts = --basetemp=.pytest_tmp` 추가, `.gitignore`에 `.pytest_tmp/` 추가**
- [ ] **Step 7: 전체 테스트 통과 확인** — `pytest -v` → 기존 18개 + 신규 4개 PASS, `git status --short`에 `.pytest_tmp`가 보이지 않음
- [ ] **Step 8: 커밋** — `feat: add settings loader, pin dependencies, default to ollama`

---

### Task 2: DB 스키마 v2와 트랜잭션

**Files:**
- Modify: `src/compiler/database.py`, `tests/compiler/test_database.py`

**Interfaces:**
- Produces (모두 `WikiDatabase` 메서드, 타입 힌트 필수):
  - `SCHEMA_VERSION = 2`, `class SchemaVersionError(RuntimeError)`
  - `transaction() -> ContextManager[None]` — 재진입 가능. 가장 바깥 블록이 정상 종료하면 커밋, 어느 깊이에서든 예외가 나면 가장 바깥에서 롤백하고 예외를 다시 올린다.
  - 모든 변경 메서드는 내부에서 `with self.transaction():`을 쓴다. 단독 호출 시 즉시 커밋되고, 바깥 `transaction()` 안에서는 커밋하지 않는다.
  - 원본: `upsert_source(filepath: str, hash_val: str) -> int`(id 반환, `compiled_at` 갱신), `get_source_hash(filepath) -> str | None`, `get_source_id(filepath) -> int | None`, `list_source_paths() -> list[str]`(정렬), `delete_source(filepath) -> None`
  - 문서: `upsert_document(title, filepath, content, mtime, summary=None, has_conflict=0, conflict_reason=None, is_placeholder=0) -> int`, `get_document(title: str) -> dict[str, Any] | None`(전 컬럼), `list_catalog() -> list[dict[str, Any]]`(`title`, `summary`, `is_placeholder`; 제목순), `delete_document(doc_id: int) -> None`, `count_incoming_links(doc_id: int) -> int`(자기 자신에서 오는 링크 제외), `delete_orphan_placeholders() -> int`(들어오는 링크가 없는 자리표시 삭제, 삭제 수 반환)
  - 기여분: `set_contribution(source_id: int, document_id: int, content: str) -> None`(upsert), `delete_contribution(source_id, document_id) -> None`, `get_contributions_for_source(source_id: int) -> dict[str, str]`(문서 제목 → 내용), `count_contributors(document_id: int) -> int`, `list_contributor_paths(document_id: int) -> list[str]`(정렬)
  - 링크: 기존 `add_link`, `clear_document_links`, `get_backlinks` 유지
- 스키마는 명세 4절. `PRAGMA foreign_keys = ON`은 연결 직후 설정.
- 버전 판정: `documents` 테이블이 없으면 새 DB로 보고 생성 후 `user_version = 2`. 테이블이 있는데 `user_version != 2`면 `SchemaVersionError("… DB 파일을 삭제하고 다시 컴파일하세요: {db_path}")`.

- [ ] **Step 1: 실패하는 테스트 추가** (기존 테스트는 유지)

```python
def test_new_db_sets_schema_version(temp_db):
    assert temp_db.conn.execute("PRAGMA user_version").fetchone()[0] == 2

def test_old_schema_db_is_rejected(tmp_path):
    p = tmp_path / "old.db"
    c = sqlite3.connect(p); c.execute("CREATE TABLE documents (id INTEGER PRIMARY KEY)"); c.commit(); c.close()
    with pytest.raises(SchemaVersionError, match="old.db"):
        WikiDatabase(str(p))

def test_nested_transaction_does_not_commit_midway(tmp_path):
    db = WikiDatabase(str(tmp_path / "t.db"))
    with pytest.raises(RuntimeError):
        with db.transaction():
            db.upsert_source("a.txt", "h1")          # 내부에서 transaction() 재진입
            db.upsert_document("A", "A.md", "c", 0)
            raise RuntimeError("boom")
    assert db.get_source_hash("a.txt") is None and db.get_document("A") is None

def test_single_call_commits(tmp_path):
    path = str(tmp_path / "t.db")
    db = WikiDatabase(path); db.upsert_source("a.txt", "h1"); db.close()
    assert WikiDatabase(path).get_source_hash("a.txt") == "h1"

def test_contributions_roundtrip_and_cascade(temp_db):
    sid = temp_db.upsert_source("a.txt", "h")
    d1 = temp_db.upsert_document("A", "A.md", "c", 0); d2 = temp_db.upsert_document("B", "B.md", "c", 0)
    temp_db.set_contribution(sid, d1, "x"); temp_db.set_contribution(sid, d2, "y"); temp_db.set_contribution(sid, d1, "x2")
    assert temp_db.get_contributions_for_source(sid) == {"A": "x2", "B": "y"}
    assert temp_db.count_contributors(d1) == 1 and temp_db.list_contributor_paths(d1) == ["a.txt"]
    temp_db.delete_source("a.txt")
    assert temp_db.count_contributors(d1) == 0

def test_placeholder_helpers(temp_db):
    a = temp_db.upsert_document("A", "A.md", "c", 0)
    p = temp_db.upsert_document("P", "P.md", "", 0, is_placeholder=1)
    q = temp_db.upsert_document("Q", "Q.md", "", 0, is_placeholder=1)
    temp_db.add_link(a, p); temp_db.add_link(q, q)
    assert temp_db.count_incoming_links(p) == 1 and temp_db.count_incoming_links(q) == 0
    assert temp_db.delete_orphan_placeholders() == 1
    assert temp_db.get_document("Q") is None and temp_db.get_document("P")["is_placeholder"] == 1
    assert [r["title"] for r in temp_db.list_catalog()] == ["A", "P"]
```

- [ ] **Step 2: 실패 확인** — `pytest tests/compiler/test_database.py -v` → 신규 6개 FAIL
- [ ] **Step 3: 구현.** `transaction()`은 깊이 카운터로 구현하고, 가장 바깥에서 `conn.commit()` / `conn.rollback()`을 호출한다. `get_backlinks`는 그대로 둔다.
- [ ] **Step 4: 통과 확인** — `pytest tests/compiler/test_database.py tests/viewer -v` → 전부 PASS (뷰어 테스트는 새 스키마에서도 통과해야 한다)
- [ ] **Step 5: 커밋** — `feat: schema v2 with contributions, placeholders and reentrant transactions`

---

### Task 3: 스캐너 분리 (DB를 바꾸지 않는 스캔)

**Files:**
- Create: `src/compiler/scanner.py`
- Modify: `tests/compiler/test_core_incremental.py` (→ `scanner`에서 import)

**Interfaces:**
- Consumes: `WikiDatabase.get_source_hash`, `list_source_paths`, `upsert_source`
- Produces:
  - `calculate_sha256(filepath: str) -> str` (기존 동작 그대로 이동)
  - `to_source_key(raw_dir: str, filepath: str) -> str`
  - `@dataclass(frozen=True) class ScanResult: changed: list[str]; deleted: list[str]` — 둘 다 원본 키, 정렬됨
  - `class IncrementalScanner: __init__(self, raw_dir: str, db: WikiDatabase)`, `scan(self) -> ScanResult`
- `scan()`은 DB를 변경하지 않는다. `deleted`는 DB에 있는데 `raw_dir` 아래에 파일이 없는 키. `raw_dir`가 없으면 `changed=[]`이고 DB의 모든 키가 `deleted`.

- [ ] **Step 1: 기존 테스트를 새 규격으로 고쳐 실패시키기** — `test_incremental_scanning`을 다음 단언으로 바꾼다.

```python
def test_scan_detects_new_modified_deleted_without_touching_db(temp_workspace):
    raw_dir, db = temp_workspace
    scanner = IncrementalScanner(raw_dir, db)
    assert scanner.scan() == ScanResult(changed=[], deleted=[])
    os.makedirs(os.path.join(raw_dir, "sub"))
    f = os.path.join(raw_dir, "sub", "topic_a.txt"); open(f, "w", encoding="utf-8").write("v1")
    assert scanner.scan().changed == ["sub/topic_a.txt"]
    db.upsert_source("sub/topic_a.txt", calculate_sha256(f))
    assert scanner.scan() == ScanResult(changed=[], deleted=[])
    open(f, "w", encoding="utf-8").write("v2")
    assert scanner.scan().changed == ["sub/topic_a.txt"]
    os.remove(f)
    assert scanner.scan() == ScanResult(changed=[], deleted=["sub/topic_a.txt"])
    assert db.get_source_hash("sub/topic_a.txt") is not None     # 스캔은 DB를 지우지 않는다

def test_missing_raw_dir_reports_all_known_sources_deleted(tmp_path):
    db = WikiDatabase(str(tmp_path / "d.db")); db.upsert_source("a.txt", "h")
    assert IncrementalScanner(str(tmp_path / "nope"), db).scan() == ScanResult([], ["a.txt"])

def test_to_source_key_is_relative_posix(tmp_path):
    raw = tmp_path / "raw"
    assert to_source_key(str(raw), str(raw / "x" / "y.txt")) == "x/y.txt"
```

- [ ] **Step 2: 실패 확인** → `ModuleNotFoundError: src.compiler.scanner`
- [ ] **Step 3: `scanner.py` 구현.** 이 단계에서는 `core.py`의 옛 `IncrementalScanner`를 지우지 않는다 (Task 7에서 `core.py`를 통째로 교체).
- [ ] **Step 4: 통과 확인** — `pytest tests/compiler/test_core_incremental.py -v`
- [ ] **Step 5: 커밋** — `feat: side-effect-free scanner with portable source keys`

---

### Task 4: 제목 정규화와 링크 처리

**Files:**
- Create: `src/compiler/titles.py`, `tests/compiler/test_titles.py`

**Interfaces:**
- Produces:
  - `class InvalidTitleError(ValueError)`
  - `normalize_title(raw: str) -> str` — 명세 5.5절 규칙을 이 순서로: NFC → strip → 공백류 연속을 `_` 하나로 → `<>:"/\|?*`와 제어 문자(`\x00-\x1f`, `\x7f`) 제거 → 앞뒤 `.`과 `_` 제거 → 100자로 자름 → 빈 문자열, `INDEX`(대소문자 무시), Windows 예약 이름(`CON, PRN, AUX, NUL, COM1-9, LPT1-9`, 대소문자 무시)이면 `InvalidTitleError`
  - `resolve_title(raw: str, existing_titles: Iterable[str]) -> str` — 정규화 후 `casefold()`가 같은 기존 제목이 있으면 그 표기를, 없으면 정규화 결과를 반환
  - `wiki_path(wiki_dir: str, title: str) -> str` — `wiki_dir/{title}.md`의 절대 경로. `title`은 이미 정규화된 값이어야 하며, 결과가 `wiki_dir` 밖이면 `InvalidTitleError`
  - `rewrite_links(body: str, existing_titles: Iterable[str]) -> tuple[str, list[str]]` — 본문의 `[[대상]]`·`[[대상|표시]]`를 찾아 대상을 `resolve_title`로 맞춘다. 표기가 달라지면 `[[정식제목|원래 표시 또는 원래 대상]]`으로 고쳐 쓴다. 반환값은 (고친 본문, 정식 제목 목록 — 등장 순서, 중복 제거). 정규화에 실패한 대상은 본문을 그대로 두고 목록에서 뺀다.

- [ ] **Step 1: 실패하는 테스트 작성**

```python
@pytest.mark.parametrize("raw,expected", [
    ("AI Agent", "AI_Agent"), ("  a \t b  ", "a_b"), ("../etc/passwd", "etcpasswd"),
    ("a<b>:c", "abc"), ("..hidden..", "hidden"), ("한글 제목", "한글_제목"), ("x" * 150, "x" * 100),
])
def test_normalize_title(raw, expected):
    assert normalize_title(raw) == expected

@pytest.mark.parametrize("raw", ["", "   ", "///", "..", "INDEX", "index", "CON", "nul", "Com1"])
def test_normalize_title_rejects(raw):
    with pytest.raises(InvalidTitleError):
        normalize_title(raw)

def test_nfc_normalization():
    assert normalize_title("\u1100\u1161") == "\uac00"   # 분해형 "가" → 조합형

def test_resolve_title_prefers_existing_spelling():
    assert resolve_title("rag", ["RAG", "Other"]) == "RAG"
    assert resolve_title("New Doc", ["RAG"]) == "New_Doc"

def test_wiki_path_stays_inside(tmp_path):
    p = wiki_path(str(tmp_path), "AI_Agent")
    assert p == os.path.join(os.path.abspath(str(tmp_path)), "AI_Agent.md")
    with pytest.raises(InvalidTitleError):
        wiki_path(str(tmp_path), "../x")

def test_rewrite_links():
    body, targets = rewrite_links("see [[rag]] and [[Tool Use|도구]] and [[rag]] and [[///]]", ["RAG"])
    assert body == "see [[RAG|rag]] and [[Tool_Use|도구]] and [[RAG|rag]] and [[///]]"
    assert targets == ["RAG", "Tool_Use"]

def test_rewrite_links_leaves_matching_links_untouched():
    assert rewrite_links("[[RAG]] [[RAG|표시]]", ["RAG"]) == ("[[RAG]] [[RAG|표시]]", ["RAG"])
```

- [ ] **Step 2: 실패 확인** → `ModuleNotFoundError`
- [ ] **Step 3: 구현.** 링크 정규식은 뷰어와 같은 `\[\[([^\]]+)\]\]`.
- [ ] **Step 4: 통과 확인** — `pytest tests/compiler/test_titles.py -v`
- [ ] **Step 5: 커밋** — `feat: title normalization, safe wiki paths and wikilink rewriting`

---

### Task 5: 위키 파일 읽기·쓰기

**Files:**
- Create: `src/compiler/wiki_files.py`, `tests/compiler/test_wiki_files.py`

**Interfaces:**
- Produces:
  - `@dataclass class WikiFile: frontmatter: dict[str, Any]; body: str`
  - `read_wiki_file(path: str) -> WikiFile | None` — 파일이 없으면 `None`. `utf-8-sig`로 읽는다. 첫 줄이 정확히 `---`이고 이후에 정확히 `---`인 줄이 있을 때만 그 사이를 프론트매터로 본다. 프론트매터가 YAML 매핑이 아니거나 파싱에 실패하면 `frontmatter={}`로 두고 닫는 `---` 뒤를 본문으로 쓴다. `body`는 앞뒤 공백을 제거한 값.
  - `build_frontmatter(existing: dict[str, Any], title: str, summary: str, sources: list[str], conflict: bool, conflict_reason: str) -> dict[str, Any]` — 키 순서 `title, summary, sources`, 충돌이면 `conflict: True, conflict_reason`, 그 뒤에 `existing`의 나머지 키(컴파일러 소유 키 5개 제외)를 원래 순서로. 충돌이 아니면 `conflict`·`conflict_reason` 키를 넣지 않는다.
  - `write_wiki_file(path: str, frontmatter: dict[str, Any], body: str) -> None` — `---\n` + `yaml.safe_dump(frontmatter, allow_unicode=True, sort_keys=False)` + `---\n\n` + 본문 + `\n`. 같은 폴더의 임시 파일에 `newline="\n"`으로 쓴 뒤 `os.replace`. 상위 폴더가 없으면 만든다.

- [ ] **Step 1: 실패하는 테스트 작성**

```python
def test_roundtrip_with_hostile_summary(tmp_path):
    p = str(tmp_path / "A.md")
    summary = 'key: value\n"quoted" --- # not a comment'
    fm = build_frontmatter({}, "A", summary, ["a.txt", "sub/b.txt"], True, "사유: 둘이 다름")
    write_wiki_file(p, fm, "# A\n\n본문\n\n---\n\n구분선 아래")
    f = read_wiki_file(p)
    assert f.frontmatter == {"title": "A", "summary": summary, "sources": ["a.txt", "sub/b.txt"],
                             "conflict": True, "conflict_reason": "사유: 둘이 다름"}
    assert f.body == "# A\n\n본문\n\n---\n\n구분선 아래"

def test_user_keys_preserved_and_conflict_keys_dropped():
    existing = {"title": "old", "tags": ["x"], "conflict": True, "conflict_reason": "r", "aliases": ["에이"]}
    fm = build_frontmatter(existing, "A", "s", [], False, "")
    assert list(fm) == ["title", "summary", "sources", "tags", "aliases"]

def test_read_missing_returns_none(tmp_path):
    assert read_wiki_file(str(tmp_path / "none.md")) is None

def test_read_without_frontmatter_and_with_bom_crlf(tmp_path):
    p = tmp_path / "B.md"; p.write_bytes("﻿# B\r\n\r\n본문\r\n".encode("utf-8"))
    f = read_wiki_file(str(p))
    assert f.frontmatter == {} and f.body == "# B\n\n본문"

def test_read_broken_frontmatter_falls_back(tmp_path):
    p = tmp_path / "C.md"; p.write_text("---\ntitle: [unclosed\n---\n\n# C\n", encoding="utf-8")
    f = read_wiki_file(str(p))
    assert f.frontmatter == {} and f.body == "# C"

def test_write_leaves_no_temp_files(tmp_path):
    write_wiki_file(str(tmp_path / "w" / "D.md"), {"title": "D"}, "# D")
    assert os.listdir(tmp_path / "w") == ["D.md"]
```

- [ ] **Step 2: 실패 확인** → `ModuleNotFoundError`
- [ ] **Step 3: 구현**
- [ ] **Step 4: 통과 확인** — `pytest tests/compiler/test_wiki_files.py -v`
- [ ] **Step 5: 커밋** — `feat: safe frontmatter read/write with atomic replace`

---

### Task 6: 응답 규격·프롬프트와 범용 LLM 래퍼

**Files:**
- Create: `src/compiler/prompts.py`, `tests/compiler/test_prompts.py`, `tests/compiler/test_llm_client.py`
- Modify: `src/compiler/llm_client.py`

**Interfaces:**
- Consumes: `load_settings` (Task 1)
- Produces (`prompts.py`):
  - `class PlannedDocument(BaseModel)`: `title: str`, `content: str`
  - `class PlanResult(BaseModel)`: `documents: list[PlannedDocument]`
  - `class MergeResult(BaseModel)`: `body: str`, `summary: str`, `conflict_detected: bool`, `conflict_reason: str`
  - 세 모델 모두 `model_config = ConfigDict(extra="forbid")`, 기본값 없는 필수 필드만.
  - `PLAN_SCHEMA_NAME = "wiki_plan"`, `MERGE_SCHEMA_NAME = "wiki_merge"`
  - `build_plan_prompt(source_text: str, catalog: list[dict[str, Any]], previous_titles: list[str], max_documents: int) -> tuple[str, str]` — (system, user)
  - `build_merge_prompt(title: str, current_body: str | None, retract: str | None, add: str | None, current_conflict_reason: str | None) -> tuple[str, str]`
- Produces (`llm_client.py`):
  - `class LLMResponseError(RuntimeError)`
  - `class LLMClient: __init__(self, config_path: str = "config/settings.yaml")`, 속성 `config: dict[str, Any]`
  - `complete_json(self, system: str, user: str, schema: dict[str, Any], schema_name: str) -> dict[str, Any]`
  - `generate_compilation`은 삭제한다.

**프롬프트가 반드시 담아야 할 지시** (문구와 언어는 구현자 재량, 명세 5.2절):
- 계획: 원본의 지식을 주제별 위키 문서로 나눈다 / 카탈로그에 맞는 문서가 있으면 그 제목을 정확히 쓴다("미작성" 표시된 제목 포함) / 이전에 기여한 문서 제목을 알려 주고 같은 주제면 그대로 쓰게 한다 / `content`에는 해당 주제의 사실을 빠짐없이 옮긴다 / 문서는 최대 `max_documents`개 / 반영할 지식이 없으면 빈 목록 / 제목은 공백 대신 `_` / 원본의 언어로 쓴다.
- 병합: `body`는 `# 제목`으로 시작하는 문서 전체이고 프론트매터를 넣지 않는다 / 현재 본문의 내용을 잃지 않는다 / "걷어낼 내용"이 주어지면 그 내용에만 근거한 서술을 제거한다 / 걷어낸 뒤 제목 외에 남는 것이 없으면 `body`를 빈 문자열로 / 다른 문서는 `[[제목]]`으로 언급 / 서로 모순되는 주장은 지우지 말고 둘 다 남기고, **문서 전체**에 모순이 남아 있으면 `conflict_detected: true`와 사유 / `summary`는 한두 문장.
- 두 프롬프트 모두 system 끝에 JSON 스키마 문자열을 포함한다(Ollama 문서 권장).

**`complete_json` 동작:**
- `OpenAI(...)` 생성 시 `max_retries=0`, `timeout=request_timeout_seconds` (재시도는 컴파일러가 관리).
- `provider == "ollama"`면 `base_url=ollama_url`, 키가 없으면 `"ollama"`. 그 외에는 `OPENAI_API_KEY`·`OPENAI_BASE_URL` 환경 변수(기존 동작).
- 요청: `model`, `messages`(system, user), `temperature`. `structured_output == "json_schema"`면 `response_format={"type": "json_schema", "json_schema": {"name": schema_name, "schema": schema, "strict": True}}`, `"json_object"`면 `{"type": "json_object"}`. `reasoning_effort`는 설정값이 `None`이 아닐 때만 전달.
- `choices[0].finish_reason == "length"` → `LLMResponseError`(잘림). `content`가 `None`/빈 문자열 → `LLMResponseError`.
- 파싱 전 정리: 앞쪽의 `<think>…</think>` 블록 제거 → strip → 전체가 ```` ``` ```` 코드 펜스로 감싸여 있으면(언어 표시 유무 무관) 펜스 제거. 그 뒤 `json.loads`. 실패하거나 결과가 dict가 아니면 `LLMResponseError`.

- [ ] **Step 1: 실패하는 테스트 작성**

`tests/compiler/test_prompts.py`:
```python
def test_plan_prompt_contains_inputs():
    system, user = build_plan_prompt("SOURCE_TEXT", [{"title": "RAG", "summary": "요약", "is_placeholder": 0},
                                                    {"title": "Tool_Use", "summary": None, "is_placeholder": 1}], ["RAG"], 8)
    assert "SOURCE_TEXT" in user and "RAG" in user and "Tool_Use" in user and "8" in system
    assert '"documents"' in system            # 스키마 문자열 포함

def test_merge_prompt_sections_present_only_when_given():
    _, user = build_merge_prompt("A", "CUR_BODY", "OLD_PART", "NEW_PART", "REASON")
    assert all(s in user for s in ["CUR_BODY", "OLD_PART", "NEW_PART", "REASON"])
    _, user = build_merge_prompt("A", None, None, "NEW_PART", None)
    assert "NEW_PART" in user and "None" not in user

def test_models_forbid_extra_and_require_all_fields():
    with pytest.raises(ValidationError): MergeResult.model_validate({"body": "b", "summary": "s", "conflict_detected": False})
    with pytest.raises(ValidationError): PlanResult.model_validate({"documents": [], "x": 1})
    assert PlanResult.model_json_schema()["additionalProperties"] is False
```

`tests/compiler/test_llm_client.py` — `LLMClient`를 `tmp_path`의 설정 파일로 만들고 `client.client.chat.completions.create`를 `MagicMock`으로 바꾼다. 응답은 `SimpleNamespace(choices=[SimpleNamespace(finish_reason=..., message=SimpleNamespace(content=...))])`.
```python
def test_json_schema_request_shape(client, create):          # 설정: 기본값
    create.return_value = resp('{"a": 1}')
    assert client.complete_json("S", "U", {"type": "object"}, "wiki_plan") == {"a": 1}
    kw = create.call_args.kwargs
    assert kw["response_format"] == {"type": "json_schema", "json_schema": {"name": "wiki_plan", "schema": {"type": "object"}, "strict": True}}
    assert kw["temperature"] == 0 and kw["model"] == "llmwiki-qwen" and "reasoning_effort" not in kw
    assert kw["messages"] == [{"role": "system", "content": "S"}, {"role": "user", "content": "U"}]

def test_json_object_mode_and_reasoning_effort(tmp_path):    # 설정: structured_output: json_object, reasoning_effort: none
    ...
    assert kw["response_format"] == {"type": "json_object"} and kw["reasoning_effort"] == "none"

@pytest.mark.parametrize("content", ['```json\n{"a": 1}\n```', '```\n{"a": 1}\n```', '<think>음…</think>\n{"a": 1}', '  {"a": 1}  '])
def test_strips_fences_and_think(client, create, content):
    create.return_value = resp(content)
    assert client.complete_json("S", "U", {}, "n") == {"a": 1}

@pytest.mark.parametrize("r", [resp('{"a": 1', "stop"), resp('{"a": 1}', "length"), resp(None), resp(""), resp("[1, 2]")])
def test_bad_responses_raise(client, create, r):
    create.return_value = r
    with pytest.raises(LLMResponseError):
        client.complete_json("S", "U", {}, "n")

def test_ollama_provider_uses_ollama_url_without_sdk_retries(client):
    assert str(client.client.base_url).startswith("http://localhost:11434/v1") and client.client.max_retries == 0
```

- [ ] **Step 2: 실패 확인** — `pytest tests/compiler/test_prompts.py tests/compiler/test_llm_client.py -v`
- [ ] **Step 3: `prompts.py` 구현**
- [ ] **Step 4: `llm_client.py` 재작성**
- [ ] **Step 5: 통과 확인** — 위 두 파일 PASS. 이 시점에 `tests/compiler/test_compiler_core.py`는 옛 `core.py`와 `MagicMock`을 쓰므로 계속 통과한다.
- [ ] **Step 6: 커밋** — `feat: wiki prompt schemas and generic complete_json LLM wrapper`

---

### Task 7: 컴파일러 — 신규 원본의 계획·병합·반영

**Files:**
- Create: `tests/conftest.py`
- Rewrite: `src/compiler/core.py`, `tests/compiler/test_compiler_core.py`

**Interfaces:**
- Consumes: Task 2 `WikiDatabase` 전체, Task 3 `calculate_sha256`, Task 4 `resolve_title`·`wiki_path`·`rewrite_links`·`InvalidTitleError`, Task 5 `read_wiki_file`·`write_wiki_file`·`build_frontmatter`, Task 6 `PlanResult`·`MergeResult`·`build_plan_prompt`·`build_merge_prompt`·스키마 이름
- Produces:
  - `@dataclass(frozen=True) class CompilerSettings: max_input_chars: int = 80000; max_documents_per_source: int = 8; max_retries: int = 2`, `@classmethod from_dict(cls, settings: dict[str, Any]) -> CompilerSettings`
  - `class JsonLLM(Protocol): def complete_json(self, system: str, user: str, schema: dict[str, Any], schema_name: str) -> dict[str, Any]`
  - `class SourceCompileError(Exception)`
  - `class KnowledgeCompiler: __init__(self, raw_dir: str, wiki_dir: str, db: WikiDatabase, llm_client: JsonLLM, settings: CompilerSettings = CompilerSettings())`
  - `compile_source(self, source_key: str) -> bool` — 성공 `True`. 실패 시 사유를 `stderr`에 출력하고 `False`. LLM·검증·입출력 오류로 예외를 밖으로 내지 않는다.
  - `update_index_file(self) -> None` — 자리표시 제외, 제목순, 줄 형식 `- [[{title}]] : {summary}`. `compile_source`는 이를 호출하지 않는다(Task 9에서 실행당 한 번 호출).
- 이 Task에서는 이전 기여분이 없는 원본만 다룬다. 이전 기여분이 있는 경우의 분기는 Task 8.

**`conftest.py`가 제공할 것:**
```python
class FakeLLM:
    """미리 정한 응답을 순서대로 돌려주는 가짜 LLM. 응답이 Exception이면 raise한다."""
    def __init__(self, responses: list[dict | Exception]) -> None: ...
    calls: list[dict]          # {"system", "user", "schema_name"}
    def complete_json(self, system, user, schema, schema_name) -> dict: ...   # 응답이 떨어지면 AssertionError
    def count(self, schema_name: str) -> int: ...

def plan(*docs: tuple[str, str]) -> dict       # {"documents": [{"title": t, "content": c}, ...]}
def merged(body: str, summary: str = "요약", conflict: bool = False, reason: str = "") -> dict

@pytest.fixture
def ws(tmp_path) -> SimpleNamespace             # raw_dir, wiki_dir, db, write(key, text), compiler(llm, **settings)
```

**흐름 (명세 5.2·5.3·5.5·5.6절):**
1. 원본을 `utf-8-sig`로 읽는다. 디코딩 실패는 그 원본의 실패. 내용이 공백뿐이면 계획 호출 없이 빈 계획으로 취급한다.
2. 계획 호출 → `PlanResult` 검증. 각 제목을 `resolve_title(제목, 전체 문서 제목)`으로 맞춘다. 제목 정규화 실패는 응답 검증 실패로 보고 재시도 대상이다. 같은 제목이 여러 번 나오면 `content`를 `"\n\n"`으로 이어 하나로 합친다.
3. `max_documents_per_source` 초과분은 버리고 빠진 제목을 경고로 출력한다(이전 기여 문서 우선 규칙은 Task 8).
4. 문서별 작업: 대상 파일이 디스크에 있거나 DB에 자리표시가 아닌 행이 있으면 **추가**, 아니면 **생성**. 현재 본문은 디스크 파일의 본문이고, 파일이 없으면 DB의 `content`를 쓴다.
5. 병합 호출은 계획에 나온 문서 순서대로 한다(테스트의 `FakeLLM` 응답 순서가 이에 의존한다). 응답은 `MergeResult`로 검증. 추가 검증: 본문이 비어 있으면 실패 / **추가**인데 `len(body) < 0.5 * len(현재 본문)`이면 실패.
6. LLM 호출 공통: `len(system) + len(user) > max_input_chars`면 호출하지 않고 `SourceCompileError`(어느 호출이 몇 자인지 포함). 예외나 검증 실패 시 같은 호출을 `max_retries`회까지 다시 시도(총 시도 = 1 + `max_retries`).
7. 모든 병합이 끝난 뒤 반영. `with db.transaction():` 안에서 순서대로: 문서 upsert(`filepath=f"{title}.md"`, `mtime=int(time.time())`, 요약은 200자로 자름, `conflict_reason`은 충돌일 때만) → 기여분 설정 → 문서마다 `rewrite_links`(대상 제목 집합 = 이번에 쓰는 문서 포함 전체 제목) 후 링크 재작성, 자기 자신과 정규화 실패 대상은 제외, 없는 대상은 자리표시 upsert(`filepath=f"{제목}.md"`, `content=""`) → `delete_orphan_placeholders()` → `upsert_source(키, 해시)` → 마지막에 파일 쓰기(`sources`는 `list_contributor_paths`). 파일 쓰기에서 예외가 나면 트랜잭션이 롤백된다.
8. 빈 계획이면 7에서 해시 기록만 한다.

- [ ] **Step 1: `conftest.py` 작성**
- [ ] **Step 2: 실패하는 테스트로 `test_compiler_core.py` 교체**

```python
def test_one_source_creates_three_documents(ws):          # 명세 시나리오 1
    ws.write("note.txt", "원본")
    llm = FakeLLM([plan(("AI Agent", "a"), ("RAG", "r"), ("Tool_Use", "t")),
                   merged("# AI_Agent\n\n[[RAG]] 와 [[Planning]]"), merged("# RAG\n\nr"), merged("# Tool_Use\n\nt")])
    assert ws.compiler(llm).compile_source("note.txt") is True
    assert llm.count("wiki_plan") == 1 and llm.count("wiki_merge") == 3
    assert sorted(os.listdir(ws.wiki_dir)) == ["AI_Agent.md", "RAG.md", "Tool_Use.md"]
    f = read_wiki_file(os.path.join(ws.wiki_dir, "AI_Agent.md"))
    assert f.frontmatter == {"title": "AI_Agent", "summary": "요약", "sources": ["note.txt"]}
    sid = ws.db.get_source_id("note.txt")
    assert ws.db.get_contributions_for_source(sid) == {"AI_Agent": "a", "RAG": "r", "Tool_Use": "t"}
    assert [b["title"] for b in ws.db.get_backlinks(ws.db.get_document("RAG")["id"])] == ["AI_Agent"]
    assert ws.db.get_document("Planning")["is_placeholder"] == 1
    assert not os.path.exists(os.path.join(ws.wiki_dir, "Planning.md"))
    assert ws.db.get_source_hash("note.txt") == calculate_sha256(os.path.join(ws.raw_dir, "note.txt"))

def test_second_source_appends_using_disk_body(ws):
    # a.txt로 RAG 생성 → 사용자가 RAG.md 본문 끝에 "USER_NOTE" 추가 → b.txt가 RAG에 추가
    ...
    merge_call = [c for c in llm2.calls if c["schema_name"] == "wiki_merge"][0]
    assert "USER_NOTE" in merge_call["user"] and "b의 내용" in merge_call["user"]
    assert ws.db.count_contributors(ws.db.get_document("RAG")["id"]) == 2
    assert read_wiki_file(rag_path).frontmatter["sources"] == ["a.txt", "b.txt"]

def test_existing_file_without_db_row_is_appended_not_overwritten(ws):   # 시나리오 4-1
    write_wiki_file(os.path.join(ws.wiki_dir, "RAG.md"), {"title": "RAG", "tags": ["손글"]}, "# RAG\n\nHAND_WRITTEN " + "x" * 200)
    write_wiki_file(os.path.join(ws.wiki_dir, "Untouched.md"), {"title": "Untouched"}, "# Untouched")
    ws.write("a.txt", "원본")
    llm = FakeLLM([plan(("RAG", "r")), merged("# RAG\n\nHAND_WRITTEN " + "x" * 200 + "\n\nr")])
    assert ws.compiler(llm).compile_source("a.txt") is True
    assert "HAND_WRITTEN" in llm.calls[1]["user"]
    assert read_wiki_file(os.path.join(ws.wiki_dir, "RAG.md")).frontmatter["tags"] == ["손글"]
    assert os.path.exists(os.path.join(ws.wiki_dir, "Untouched.md")) and ws.db.get_document("Untouched") is None

def test_missing_file_with_db_row_uses_db_content(ws):                   # Review Focus 5
    # a.txt로 RAG 생성("# RAG\n\nFROM_A") → RAG.md를 os.remove → b.txt가 RAG에 추가
    ...
    assert "FROM_A" in merge_call["user"]

def test_empty_plan_records_hash(ws):                                    # 시나리오 7
    ws.write("a.txt", "잡담"); llm = FakeLLM([plan()])
    assert ws.compiler(llm).compile_source("a.txt") is True
    assert ws.db.get_source_hash("a.txt") is not None and os.listdir(ws.wiki_dir) == []

def test_whitespace_only_source_skips_llm(ws):                           # Review Focus 3
    ws.write("a.txt", "  \n\n"); llm = FakeLLM([])
    assert ws.compiler(llm).compile_source("a.txt") is True
    assert llm.calls == [] and ws.db.get_source_hash("a.txt") is not None

def test_non_utf8_source_fails_cleanly(ws, capsys):                      # Review Focus 3
    open(os.path.join(ws.raw_dir, "bin.dat"), "wb").write(b"\xff\xfe\x00\x81")
    assert ws.compiler(FakeLLM([])).compile_source("bin.dat") is False
    assert "bin.dat" in capsys.readouterr().err and ws.db.get_source_hash("bin.dat") is None

def test_merge_failure_writes_nothing(ws):                               # 시나리오 8
    ws.write("a.txt", "원본")
    llm = FakeLLM([plan(("A", "a"), ("B", "b")), merged("# A\n\na")] + [RuntimeError("down")] * 3)
    assert ws.compiler(llm).compile_source("a.txt") is False
    assert os.listdir(ws.wiki_dir) == [] and ws.db.get_document("A") is None and ws.db.get_source_hash("a.txt") is None

def test_retry_after_invalid_response(ws):                               # 시나리오 9
    ws.write("a.txt", "원본")
    llm = FakeLLM([{"wrong": 1}, plan(("A", "a")), merged("", "s"), merged("# A\n\na")])
    assert ws.compiler(llm).compile_source("a.txt") is True
    assert llm.count("wiki_plan") == 2 and llm.count("wiki_merge") == 2

@pytest.mark.parametrize("title,expected_file", [("../../evil", "evil.md"), ("a/b\\c", "abc.md")])
def test_hostile_titles_stay_inside_wiki_dir(ws, title, expected_file):  # 시나리오 10
    ws.write("a.txt", "원본"); llm = FakeLLM([plan((title, "x")), merged("# t\n\nx")])
    assert ws.compiler(llm).compile_source("a.txt") is True
    assert os.listdir(ws.wiki_dir) == [expected_file]
    assert not os.path.exists(os.path.join(os.path.dirname(ws.wiki_dir), "evil.md"))

@pytest.mark.parametrize("title", ["CON", "", "INDEX"])
def test_invalid_titles_fail_the_source(ws, title):                      # 시나리오 10
    ws.write("a.txt", "원본"); llm = FakeLLM([plan((title, "x"))] * 3)
    assert ws.compiler(llm).compile_source("a.txt") is False and os.listdir(ws.wiki_dir) == []

def test_duplicate_and_case_variant_titles_merge_once(ws):               # Review Focus 4, 시나리오 10
    ws.db.upsert_document("RAG", "RAG.md", "# RAG\n\n기존", 0, "s")
    ws.write("a.txt", "원본"); llm = FakeLLM([plan(("rag", "첫째"), ("RAG", "둘째")), merged("# RAG\n\n기존 첫째 둘째")])
    assert ws.compiler(llm).compile_source("a.txt") is True
    assert llm.count("wiki_merge") == 1 and "첫째" in llm.calls[1]["user"] and "둘째" in llm.calls[1]["user"]
    assert os.listdir(ws.wiki_dir) == ["RAG.md"]

def test_append_shrink_is_rejected(ws):                                  # 시나리오 12
    # 기존 RAG 본문 400자. 추가 병합 응답이 100자 → 3회 모두 실패 → False, 파일 내용 불변
    ...

def test_input_limit_fails_without_calling(ws, capsys):                  # 시나리오 13
    ws.write("a.txt", "가" * 500); llm = FakeLLM([])
    assert ws.compiler(llm, max_input_chars=300).compile_source("a.txt") is False
    assert llm.calls == [] and "300" in capsys.readouterr().err

def test_document_cap_truncates_with_warning(ws, capsys):
    ws.write("a.txt", "원본"); llm = FakeLLM([plan(("A", "a"), ("B", "b"), ("C", "c")), merged("# A\n\na"), merged("# B\n\nb")])
    assert ws.compiler(llm, max_documents_per_source=2).compile_source("a.txt") is True
    assert sorted(os.listdir(ws.wiki_dir)) == ["A.md", "B.md"] and "C" in capsys.readouterr().err

def test_conflict_goes_to_frontmatter_not_body(ws):
    ws.write("a.txt", "원본"); llm = FakeLLM([plan(("A", "a")), merged("# A\n\na", conflict=True, reason="연도가 다름")])
    ws.compiler(llm).compile_source("a.txt")
    f = read_wiki_file(os.path.join(ws.wiki_dir, "A.md"))
    assert f.frontmatter["conflict"] is True and f.frontmatter["conflict_reason"] == "연도가 다름"
    assert "WARNING" not in f.body and "연도가 다름" not in f.body
    d = ws.db.get_document("A"); assert d["has_conflict"] == 1 and d["conflict_reason"] == "연도가 다름"

def test_summary_truncated_to_200(ws): ...       # merged(summary="가" * 300) → DB·프론트매터 모두 200자

def test_index_excludes_placeholders(ws):
    # 시나리오 1과 같은 컴파일 후 update_index_file()
    assert open(index_path, encoding="utf-8").read().splitlines()[-3:] == [
        "- [[AI_Agent]] : 요약", "- [[RAG]] : 요약", "- [[Tool_Use]] : 요약"]
```

- [ ] **Step 3: 실패 확인** — `pytest tests/compiler/test_compiler_core.py -v` → import 오류 또는 전부 FAIL
- [ ] **Step 4: `core.py` 재작성.** 문서별 작업 종류는 `Enum`(`CREATE`, `APPEND`, `REVISE`, `RETRACT`, `DELETE`)으로 두고, 이 Task에서는 `CREATE`·`APPEND`만 만든다. "계획 → 작업 결정 → 병합 → 반영"을 각각 private 메서드로 나눈다.
- [ ] **Step 5: 통과 확인** — `pytest tests/compiler -v`
- [ ] **Step 6: 커밋** — `feat: 1:N compile with plan/merge pipeline and atomic apply`

---

### Task 8: 컴파일러 — 원본 수정·삭제 (개정·철회·삭제)

**Files:**
- Modify: `src/compiler/core.py`
- Create: `tests/compiler/test_compiler_retraction.py`

**Interfaces:**
- Consumes: Task 7의 `KnowledgeCompiler`, `conftest.py`
- Produces:
  - `KnowledgeCompiler.remove_source(self, source_key: str) -> bool` — 삭제된 원본의 기여분을 철회하고 `sources` 행을 지운다. 계획 호출을 하지 않는다. 실패 시 `False`이고 `sources` 행은 남는다. DB에 없는 키면 `True`.
  - `compile_source`가 이전 기여분이 있는 원본을 처리한다.

**규칙 (명세 5.2절 표, 5.4절).** `OLD` = 이 원본의 기존 기여 문서, `NEW` = 새 계획의 문서.

| 조건 | 작업 |
|---|---|
| `NEW`에만 | Task 7의 생성/추가 |
| 양쪽 | **개정**: 현재 본문 + `retract=이전 기여분` + `add=새 내용` |
| `OLD`에만, 다른 기여 원본 있음 | **철회**: 현재 본문 + `retract=이전 기여분` |
| `OLD`에만, 유일한 기여 원본, 디스크 본문 == DB `content`(둘 다 strip 후 비교) 또는 파일 없음 | **삭제** (LLM 호출 없음) |
| `OLD`에만, 유일한 기여 원본, 디스크 본문 ≠ DB `content` | **철회** |

- 문서 수 한도: `OLD`에 있는 계획 문서를 모두 유지하고, 남은 자리(`max(0, 한도 - 유지 수)`)에 새 문서를 계획 순서대로 넣는다.
- 병합 호출 순서: 계획에 나온 문서(한도 적용 후, 계획 순서) → `OLD`에만 있는 문서(제목순).
- 개정·철회에는 50% 축소 검사를 하지 않는다. 철회는 빈 본문이 유효하다. 개정에서 빈 본문은 실패.
- 철회 결과에서 `#`으로 시작하는 줄과 빈 줄을 뺀 내용이 없으면 그 문서는 **삭제**로 처리한다.
- **삭제**의 반영: 파일 삭제(없으면 무시). `count_incoming_links(doc_id) > 0`이면 행을 자리표시로 바꾸고(`content=""`, `summary=None`, `has_conflict=0`, `conflict_reason=None`, `is_placeholder=1`, 나가는 링크 삭제, 기여분 삭제), 아니면 행 삭제.
- 철회 후 유지되는 문서: 본문·요약·충돌 갱신, 이 원본의 기여분 삭제, 프론트매터 `sources` 갱신.
- 반영 순서는 Task 7과 같고, 파일 삭제는 파일 쓰기와 함께 트랜잭션 마지막에 한다. `remove_source`는 `upsert_source` 대신 `delete_source`.

- [ ] **Step 1: 실패하는 테스트 작성** — 각 테스트는 먼저 `FakeLLM`으로 초기 상태를 컴파일한 뒤 두 번째 `FakeLLM`으로 검증 대상 동작을 실행한다.

```python
def test_shared_document_is_retracted_not_deleted(ws):           # 시나리오 2
    # a.txt, b.txt 모두 RAG에 기여. a.txt 삭제 후 remove_source("a.txt")
    llm = FakeLLM([merged("# RAG\n\nb만 남음")])
    assert c.remove_source("a.txt") is True
    assert llm.count("wiki_plan") == 0 and "a의 기여분" in llm.calls[0]["user"]
    assert ws.db.count_contributors(rag_id) == 1 and ws.db.get_source_hash("a.txt") is None
    assert read_wiki_file(rag_path).frontmatter["sources"] == ["b.txt"]

def test_sole_source_removal_deletes_document(ws):               # 시나리오 3
    llm = FakeLLM([])
    assert c.remove_source("a.txt") is True
    assert llm.calls == [] and not os.path.exists(rag_path) and ws.db.get_document("RAG") is None

def test_user_edited_document_survives_with_user_content(ws):    # 시나리오 4
    # RAG.md 본문에 "USER_NOTE" 추가 후 remove_source
    llm = FakeLLM([merged("# RAG\n\nUSER_NOTE")])
    assert c.remove_source("a.txt") is True
    assert read_wiki_file(rag_path).body == "# RAG\n\nUSER_NOTE"
    assert ws.db.count_contributors(rag_id) == 0 and read_wiki_file(rag_path).frontmatter["sources"] == []

def test_user_edited_but_nothing_left_is_deleted(ws):            # 시나리오 4, 빈 본문
    llm = FakeLLM([merged("")])      # 그리고 merged("# RAG\n\n") 로도 같은 결과여야 한다 (parametrize)
    assert c.remove_source("a.txt") is True and not os.path.exists(rag_path)

def test_linked_document_becomes_placeholder(ws):                # 시나리오 5
    # b.txt의 Other 문서가 [[RAG]]를 링크. a.txt(RAG의 유일한 원본) 삭제
    assert c.remove_source("a.txt") is True
    d = ws.db.get_document("RAG")
    assert d["is_placeholder"] == 1 and d["content"] == "" and not os.path.exists(rag_path)
    assert [b["title"] for b in ws.db.get_backlinks(d["id"])] == ["Other"]

def test_modified_source_revises_retracts_and_creates(ws):       # 시나리오 6
    # 초기: a.txt → {A, B}, c.txt → {B}. a.txt 수정 후 계획이 {A, C}를 반환
    llm = FakeLLM([plan(("A", "a2"), ("C", "c1")), merged("# A\n\na2"), merged("# C\n\nc1"), merged("# B\n\nc만")])
    assert c.compile_source("a.txt") is True
    # 병합 호출 3회, 순서: A(retract+add) → C(add만) → B(retract만)
    assert ws.db.get_contributions_for_source(sid_a) == {"A": "a2", "C": "c1"}
    assert ws.db.list_contributor_paths(b_id) == ["c.txt"]

def test_modified_source_with_empty_plan_retracts_everything(ws):
    # a.txt → {A}(유일). a.txt를 수정, 계획이 빈 목록 → A 삭제, 해시는 새 값으로 기록
    ...

def test_cap_keeps_previous_documents_first(ws, capsys):         # 시나리오 4-2
    # 초기: a.txt → {Z}. 수정 후 계획이 (A, B, Z), 한도 2
    llm = FakeLLM([plan(("A", "a"), ("B", "b"), ("Z", "z2")), merged("# A\n\na"), merged("# Z\n\nz2")])
    assert ws.compiler(llm, max_documents_per_source=2).compile_source("a.txt") is True
    assert sorted(ws.db.get_contributions_for_source(sid)) == ["A", "Z"] and "B" in capsys.readouterr().err

def test_failed_retraction_keeps_source_row(ws):
    # 공유 문서 철회 병합이 3회 모두 예외 → remove_source False, sources 행·기여분·파일 불변
    ...

def test_orphan_placeholder_removed_when_last_link_goes(ws):
    # a.txt의 A가 [[Ghost]] 링크(자리표시). a.txt 삭제 → A 삭제 → Ghost 자리표시도 삭제
    ...

def test_remove_unknown_source_is_noop(ws):
    assert ws.compiler(FakeLLM([])).remove_source("never.txt") is True
```

- [ ] **Step 2: 실패 확인** — `pytest tests/compiler/test_compiler_retraction.py -v`
- [ ] **Step 3: 구현**
- [ ] **Step 4: 통과 확인** — `pytest tests/compiler -v`
- [ ] **Step 5: 커밋** — `feat: revise, retract and delete documents when sources change or disappear`

---

### Task 9: CLI 실행 순서와 전체 삭제 방지

**Files:**
- Modify: `compile.py`
- Create: `tests/test_compile_cli.py`

**Interfaces:**
- Consumes: `IncrementalScanner`, `ScanResult`, `KnowledgeCompiler`, `CompilerSettings.from_dict`, `load_settings`, `LLMClient`
- Produces:
  - `run(raw_dir: str, wiki_dir: str, db: WikiDatabase, llm_client: JsonLLM, settings: CompilerSettings, allow_delete_all: bool = False) -> int` — 종료 코드(성공 0, 실패 1, 전체 삭제 차단 2)
  - `main() -> None` — 인자 파싱, 설정 로드, `LLMClient` 생성, `sys.exit(run(...))`. 기존 인자 `--raw-dir`, `--wiki-dir`, `--db-path`, `--config`에 `--allow-delete-all` 추가.

**동작 (명세 5.1절):**
1. 스캔. `changed`와 `deleted`가 모두 비면 "변경 없음"을 출력하고 0.
2. `deleted`가 DB의 원본 전체와 같고(1개 이상) `changed`가 비어 있으며 `allow_delete_all`이 아니면: 아무것도 하지 않고 `stderr`에 원본 폴더 경로와 `--allow-delete-all` 안내를 출력한 뒤 2.
3. `deleted` 순서대로 `remove_source`, 이어서 `changed` 순서대로 `compile_source`. 하나가 실패해도 나머지를 계속한다.
4. `update_index_file()`을 한 번 호출 (실패가 있어도 호출).
5. 실패한 원본이 있으면 목록을 `stderr`에 출력하고 1.
- `main()`은 `raw_dir`를 자동으로 만들지 않는다(잘못된 경로를 빈 폴더로 만들어 2번 방지 장치를 무의미하게 하지 않도록). `wiki_dir`와 DB 폴더는 만든다. `SchemaVersionError`는 메시지를 출력하고 1.

- [ ] **Step 1: 실패하는 테스트 작성** (`tests/conftest.py`의 `FakeLLM`·`plan`·`merged`·`ws`를 쓴다)

```python
def test_run_no_changes_returns_zero(ws):
    assert run(ws.raw_dir, ws.wiki_dir, ws.db, FakeLLM([]), CompilerSettings()) == 0

def test_run_compiles_then_writes_index_once(ws):
    ws.write("a.txt", "A"); ws.write("b.txt", "B")
    llm = FakeLLM([plan(("A", "a")), merged("# A\n\na"), plan(("B", "b")), merged("# B\n\nb")])
    assert run(ws.raw_dir, ws.wiki_dir, ws.db, llm, CompilerSettings()) == 0
    assert "- [[A]] : 요약" in open(os.path.join(ws.wiki_dir, "INDEX.md"), encoding="utf-8").read()
    assert run(ws.raw_dir, ws.wiki_dir, ws.db, FakeLLM([]), CompilerSettings()) == 0      # 재실행: LLM 호출 없음

def test_run_processes_deletions_before_changes(ws):
    # a.txt → {A} 컴파일. a.txt 삭제 + b.txt 추가 후 run → A 파일 없음, B 있음, INDEX에 A 없음
    ...

def test_run_continues_after_failure_and_returns_one(ws, capsys):
    ws.write("a.txt", "A"); ws.write("b.txt", "B")
    llm = FakeLLM([RuntimeError("x")] * 3 + [plan(("B", "b")), merged("# B\n\nb")])
    assert run(ws.raw_dir, ws.wiki_dir, ws.db, llm, CompilerSettings()) == 1
    assert os.path.exists(os.path.join(ws.wiki_dir, "B.md")) and "a.txt" in capsys.readouterr().err

def test_run_refuses_to_delete_everything(ws, tmp_path, capsys):          # Review Focus 1
    # a.txt, b.txt 컴파일 후, 빈 폴더를 raw_dir로 주고 run
    empty = tmp_path / "wrong"; empty.mkdir(); llm = FakeLLM([])
    assert run(str(empty), ws.wiki_dir, ws.db, llm, CompilerSettings()) == 2
    assert "--allow-delete-all" in capsys.readouterr().err
    assert ws.db.list_source_paths() == ["a.txt", "b.txt"] and os.path.exists(os.path.join(ws.wiki_dir, "A.md"))
    assert run(str(tmp_path / "does_not_exist"), ws.wiki_dir, ws.db, llm, CompilerSettings()) == 2
    assert run(str(empty), ws.wiki_dir, ws.db, llm, CompilerSettings(), allow_delete_all=True) == 0
    assert ws.db.list_source_paths() == []

def test_partial_deletion_is_allowed(ws):
    # a.txt, b.txt 중 a.txt만 삭제 → 차단되지 않고 0
    ...
```

- [ ] **Step 2: 실패 확인** — `pytest tests/test_compile_cli.py -v`
- [ ] **Step 3: `compile.py` 구현**
- [ ] **Step 4: 통과 확인** — `pytest -v` 전체 PASS
- [ ] **Step 5: 커밋** — `feat: compile CLI ordering, index-once and delete-all guard`

---

### Task 10: 뷰어 — 충돌 사유, 자리표시, D3 로컬 제공

**Files:**
- Create: `src/viewer/static/vendor/d3.v7.min.js`
- Modify: `src/viewer/main.py`, `src/viewer/templates/index.html`, `tests/viewer/test_main.py`, `tests/viewer/test_static_viewer.py`

**Interfaces:**
- Consumes: `documents.conflict_reason`, `documents.is_placeholder` (Task 2)
- Produces:
  - `GET /api/documents/{title}` 응답에 `conflict_reason: str | None` — `has_conflict`가 0이면 `None`. 아니면 파일 프론트매터의 `conflict_reason`, 없으면 DB 값.
  - `GET /api/documents`, `GET /api/graph`의 `nodes`, `GET /api/search` 항목에 `is_placeholder: int`.
  - `GET /static/vendor/d3.v7.min.js` → 200.

- [ ] **Step 1: 실패하는 테스트 추가**

```python
def test_document_returns_conflict_reason_from_frontmatter_then_db(setup_api_env):
    # FastAPI 문서: DB has_conflict=1, conflict_reason="DB사유", 파일 없음 → "DB사유"
    # 파일을 frontmatter {conflict: true, conflict_reason: "파일사유"}로 쓰면 → "파일사유"
    # Python 문서(has_conflict=0) → None
    ...

def test_lists_include_is_placeholder(setup_api_env):
    db.upsert_document("Ghost", "Ghost.md", "", 0, is_placeholder=1)
    assert {d["title"]: d["is_placeholder"] for d in client.get("/api/documents").json()}["Ghost"] == 1
    assert {n["title"]: n["is_placeholder"] for n in client.get("/api/graph").json()["nodes"]}["Ghost"] == 1

def test_d3_served_locally_and_no_cdn_reference():
    r = client.get("/static/vendor/d3.v7.min.js")
    assert r.status_code == 200 and "d3js.org v7" in r.text[:200]
    html = client.get("/").text
    assert "/static/vendor/d3.v7.min.js" in html and "https://d3js.org" not in html
```

- [ ] **Step 2: 실패 확인** — `pytest tests/viewer -v`
- [ ] **Step 3: D3 파일 받기** — `curl --ssl-no-revoke -L -o src/viewer/static/vendor/d3.v7.min.js https://d3js.org/d3.v7.min.js`. 파일 첫 줄이 `// https://d3js.org v7.`으로 시작하는지 확인한다. 받을 수 없으면 멈추고 보고한다(다른 출처의 파일로 대체하지 않는다). 같은 폴더에 D3의 ISC 라이선스 전문을 `LICENSE-d3.txt`로 둔다.
- [ ] **Step 4: `main.py` 수정** — 위 응답 필드 추가. 손대는 함수에 타입 힌트와 Docstring을 단다.
- [ ] **Step 5: `index.html` 수정** — `<script src>`를 `/static/vendor/d3.v7.min.js`로. 문서 로드 시 `doc.conflict_reason`이 있으면 `#conflict-reason-text`의 `textContent`로 넣고, 없으면 기존 기본 문구를 쓴다(`innerHTML` 금지).
- [ ] **Step 6: 통과 확인** — `pytest tests/viewer -v`
- [ ] **Step 7: 커밋** — `feat: viewer shows conflict reason, exposes placeholders, serves d3 locally`

---

### Task 11: 문서 갱신과 최종 확인

**Files:**
- Modify: `README.md`, `AGENTS.md`

- [ ] **Step 1: `README.md` 갱신**
  - 주요 특징: 1:N 컴파일, 원본 수정·삭제 시 철회, 충돌은 프론트매터 플래그로 표시.
  - 새 절 "폐쇄망 설치": 명세 7절의 `pip download` / `pip install --no-index --find-links` 절차, OS·Python 버전 일치 주의.
  - 새 절 "Ollama 준비": 명세 6.4절의 Modelfile과 `ollama create llmwiki-qwen -f Modelfile`, 컨텍스트를 고정하지 않으면 입력이 오류 없이 잘린다는 경고.
  - 설정 예시를 명세 6.2절로 교체. `--allow-delete-all` 설명. DB 스키마가 바뀌었으므로 기존 `db/llm_wiki.db`는 삭제 후 재컴파일.
  - 디렉토리 구조에 새 모듈 반영. 테스트 수는 `pytest -v` 결과의 실제 수로.
  - 알려진 한계: 입력 한도 초과 원본은 건너뜀, 문서 400~500개 근처에서 카탈로그가 한도에 근접.
- [ ] **Step 2: `AGENTS.md` 갱신** — 4절 "증분 컴파일 무결성"에 "스캔은 DB를 변경하지 않으며 삭제 처리는 컴파일 단계가 한다", "SQLite-마크다운 일관성"에 `contributions` 기반 철회 규칙을 한 줄씩 추가. 1절의 `check_same_thread=False 방지` 문구는 실제 코드와 맞게 고친다. 5절의 워크스페이스 경로는 건드리지 않는다.
- [ ] **Step 3: 전체 테스트** — `pytest -v` → 전부 PASS, 경고 중 새로 생긴 것이 없는지 확인
- [ ] **Step 4: 저장소 청결 확인** — `git status --short`에 테스트 산출물(`tests/test_raw` 등)이나 `*.db`가 없어야 한다.
- [ ] **Step 5: 커밋** — `docs: document 1:N compiler, offline install and ollama setup`

---

## 실행 후 사람이 확인할 것 (자동 테스트 범위 밖)

실제 Ollama와 Qwen 모델로의 동작은 이 계획의 테스트가 검증하지 않는다. 폐쇄망에서 처음 돌릴 때 다음을 확인한다.

1. `ollama show llmwiki-qwen`에서 `num_ctx`가 262144인지.
2. 짧은 원본 2~3개로 `python compile.py`를 실행해 `structured_output: json_schema`가 동작하는지. 실패하면 `json_object`로 바꿔 본다.
3. 병합 응답이 자주 잘리면(`length`) `max_input_chars`를 낮춘다.
