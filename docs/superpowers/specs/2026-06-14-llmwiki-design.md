# LLM Wiki 디자인 명세서 (Design Specification)

- **작성일**: 2026-06-14
- **상태**: 승인됨 (Approved)
- **대상**: 안드레이 카파시 스타일의 로컬 마크다운 기반 LLM Wiki 및 웹 뷰어 시스템

---

## 1. 개요 (Overview)

본 프로젝트는 AI 연구자 안드레이 카파시(Andrej Karpathy)가 제안한 **LLM Wiki** 개념을 실제로 구현하는 시스템입니다. 단순한 검색 기반 RAG(Retrieval-Augmented Generation) 시스템과 달리, LLM을 컴파일러로 활용하여 원본 지식 문서(Raw Sources)를 구조화되고 상호 연결된 마크다운 위키 문서(Compiled Wiki)로 지속적으로 변환하고 유지합니다.

본 시스템은 두 가지 핵심 컴포넌트로 구성됩니다:
1. **지식 컴파일러 (Python CLI)**: 신규 소스를 분석하여 기존 위키 문서들과의 관계를 파악하고, 내용을 추가/업데이트하며, 정보 충돌을 감지해 플래그를 지정합니다.
2. **웹 뷰어 (FastAPI & Vanilla UI)**: 컴파일된 로컬 마크다운 위키를 예쁘게 시각화하고, 문서 간의 역링크(Backlinks) 및 전체 관계 그래프를 탐색할 수 있는 반응형 웹 인터페이스를 제공합니다.

---

## 2. 시스템 아키텍처 (System Architecture)

본 시스템은 파일 시스템 기반의 데이터 소유권을 유지하면서도 빠른 조회 속도를 보장하기 위해 **로컬 마크다운 파일과 SQLite 메타데이터 캐시**를 병행하여 사용하는 하이브리드 아키텍처를 채택합니다.

```mermaid
graph TD
    subgraph Input Layer [입력층 - Immutable]
        R[raw_sources/] -->|새 원본 파일 입력| C[compile.py]
    end

    subgraph Compiler Engine [컴파일러 엔진]
        C -->|SHA-256 해시 검사| DB[(db/llm_wiki.db)]
        C -->|신규/변경 감지| LLM[LLM API Client]
        LLM -->|위키 문서 합성 / 인덱싱 / 충돌 감지| W[wiki/]
        LLM -->|링크 및 요약 정보 추출| DB
    end

    subgraph Storage Layer [저장소층 - Local Files]
        W -->|마크다운 문서 읽기| V[run_viewer.py]
        DB -->|메타데이터 및 백링크 조회| V
    end

    subgraph Presentation Layer [표현층 - UI]
        V -->|FastAPI API & Static HTML/CSS/JS| B[Web Browser UI]
    end
```

---

## 3. 디렉토리 구조 (Directory Structure)

```text
llmwiki/
├── raw_sources/            # 사용자가 수집한 원본 문서 폴더 (수정하지 않음)
├── wiki/                   # 컴파일러가 제어하는 최종 위키 마크다운 폴더
│   ├── INDEX.md            # 전체 위키 루트 인덱스 및 카테고리 맵
│   └── *.md                # 개별 엔티티/개념 마크다운 문서들
├── config/
│   └── settings.yaml       # API 키 및 컴파일러 파라미터 설정 파일
├── db/
│   └── llm_wiki.db         # 빠른 쿼리 및 링크 관계를 보관하는 SQLite 데이터베이스
├── src/
│   ├── compiler/           # 컴파일러 핵심 모듈
│   │   ├── __init__.py
│   │   ├── core.py         # 증분 수집 및 LLM 컴파일 연동 로직
│   │   └── database.py     # DB 헬퍼 (해시, 링크 관계 데이터 삽입/수정)
│   └── viewer/             # 웹 뷰어 핵심 모듈
│       ├── __init__.py
│       ├── main.py         # FastAPI 웹 앱 진입점 및 API 라우터
│       ├── templates/      # 웹 UI HTML (index.html)
│       └── static/         # 웹 UI 스타일시트 및 자바스크립트 (Graph 렌더링 포함)
├── .env                    # API Key 및 비밀 값 환경 변수
├── requirements.txt        # 의존성 라이브러리 (FastAPI, PyYAML, OpenAI, Google-GenAI, markdown 등)
├── compile.py              # 컴파일러 실행 파일
└── run_viewer.py           # 웹 뷰어 실행 파일
```

---

## 4. 컴파일러 상세 설계 (Compiler Detail)

### 4.1. 증분 감지 프로세스
1. `raw_sources/` 디렉토리를 재귀적으로 스캔합니다.
2. 각 소스 파일의 SHA-256 해시값을 연산하여 `db/llm_wiki.db` 내 `sources` 테이블의 최종 기록과 비교합니다.
3. 데이터베이스에 해시값이 존재하지 않거나 일치하지 않는 경우, 해당 파일을 **"컴파일 대상"**으로 분류합니다.

### 4.2. LLM 지식 컴파일 워크플로우
각 컴파일 대상 파일에 대하여 다음 과정을 수행합니다:
1. **문서 맥락 읽기**: 대상 파일의 원본 텍스트와 현재 위키 내 전체 문서 정보(제목 및 요약)를 로드합니다.
2. **LLM 컴파일러 프롬프트**:
   - LLM에 원본 소스, 기존 위키 문서 리스트, `INDEX.md`를 전달합니다.
   - LLM은 다음 결정을 수행하여 **JSON 구조**로 응답해야 합니다:
     ```json
     {
       "action": "CREATE_NEW" | "UPDATE_EXISTING",
       "target_document": "문서_제목.md",
       "content_to_insert": "기존 문서에 추가하거나 새 문서로 생성할 마크다운 본문",
       "summary": "해당 지식 요약 (2-3문장)",
       "wiki_links": ["연결할_문서_1", "연결할_문서_2"],
       "conflict_detected": true | false,
       "conflict_reason": "모순이 발생한 구체적인 내용 (충돌 감지 시 필수)"
     }
     ```
3. **충돌 처리 (Conflict Handling)**:
   - `conflict_detected: true`인 경우, 위키 마크다운 파일 최상단 Frontmatter에 `conflict: true` 정보를 넣고, 본문 최상단에 빨간색 아웃라인의 경고 박스(Markdown blockquote 형태)를 추가합니다.
   - 위키 문서는 이전 기록을 덮어쓰지 않고 추가로 덧붙이는 형태 혹은 경고와 함께 병합된 후 사용자가 최종 수동 편집으로 모순을 해결하도록 보존합니다.
4. **위키 마크다운 및 인덱스 쓰기**:
   - `wiki/` 폴더에 마크다운 파일을 쓰거나 업데이트합니다.
   - 업데이트된 내용을 반영하여 `wiki/INDEX.md` 파일도 LLM을 통해 재구성하거나 스크립트로 갱신합니다.

---

## 5. 데이터베이스 설계 (Database Schema)

SQLite DB는 `/db/llm_wiki.db` 경로에 저장되며 다음 테이블을 사용합니다.

### 5.1. `sources` (원본 소스 기록)
- `id` (INTEGER, PK, AutoIncrement)
- `filepath` (TEXT, Unique)
- `sha256` (TEXT)
- `compiled_at` (DATETIME, Default Current_Timestamp)

### 5.2. `documents` (위키 문서 메타데이터)
- `id` (INTEGER, PK, AutoIncrement)
- `title` (TEXT, Unique)
- `filepath` (TEXT)
- `summary` (TEXT)
- `has_conflict` (INTEGER, 0 또는 1)
- `updated_at` (DATETIME)

### 5.3. `links` (문서 간 역링크용 연결선)
- `id` (INTEGER, PK, AutoIncrement)
- `source_doc_id` (INTEGER, FK -> documents.id)
- `target_doc_id` (INTEGER, FK -> documents.id)
- *Constraint*: `(source_doc_id, target_doc_id)` 복합 유니크 제약

---

## 6. 웹 뷰어 및 API 설계 (Web Viewer & API)

웹 뷰어 백엔드는 **FastAPI**로 구현되며, 프론트엔드는 프레임워크 없는 **Vanilla HTML/CSS/JS**를 사용해 초경량 및 빠른 가독성을 지원합니다.

### 6.1. REST API 엔드포인트
- `GET /` : 웹 뷰어 메인 페이지 서빙
- `GET /api/documents` : 좌측 사이드바 문서 목록용 전체 문서 트리 조회
- `GET /api/documents/{title}` : 
  - 특정 마크다운 문서를 읽어 파이썬 `markdown` 라이브러리로 HTML 파싱 후 반환
  - 해당 문서의 역링크(Backlinks)를 DB에서 조회하여 목록 반환
  - Frontmatter 및 충돌 여부 메타데이터 반환
- `GET /api/graph` : 전체 지식망 연결 상태 시각화용 D3.js 포맷 데이터 (`{ nodes, links }`) 반환
- `GET /api/search?q={query}` : 제목 및 본문 통합 전체 텍스트 검색 결과 반환

### 6.2. UI/UX 디자인 가이드
- **레이아웃**: 3단 구조
  - **좌측**: 검색창 및 위키 문서 폴더 트리 구조 (파일 탐색기 스타일)
  - **중앙**: 선택된 문서의 마크다운 렌더링 화면 (최상단 충돌 배너, 제목, 본문)
  - **우측**: 이 문서를 언급하는 역링크(Backlinks) 리스트 및 문서 중심의 로컬 그래프 뷰(D3.js)
- **비주얼 스타일**:
  - **배경**: Sleek Dark Mode (Slate `#0b0f19` 및 Charcoal `#1e293b`)
  - **텍스트/아센트**: 밝은 그레이 `#f8fafc` 텍스트와 네온 민트 `#10b981` / 스카이블루 `#0ea5e9` 포인트 컬러
  - **충돌 경고**: 충돌 감지 문서의 경우 붉은색 그라디언트 배너 `#ef4444`로 사용자 주의 집중

---

## 7. 향후 구현 마일스톤 (Milestones)

1. **1단계**: 로컬 DB 헬퍼 작성 및 CLI 증분 감지 로직 완성 (`src/compiler/database.py`, `compile.py`)
2. **2단계**: OpenAI/Gemini/Ollama 멀티 LLM 클라이언트 래퍼 및 컴파일러 프롬프트 튜닝 (`src/compiler/core.py`)
3. **3단계**: FastAPI 백엔드 구현 및 마크다운-HTML 파서 구축 (`src/viewer/main.py`)
4. **4단계**: Vanilla CSS/JS 기반의 미려한 다크모드 UI 및 D3.js 지식 그래프 뷰어 완성 (`src/viewer/templates/index.html`)
5. **5단계**: 전체 통합 검증 및 문서 충돌 플래그 감지 테스트
