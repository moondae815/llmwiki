# LLM Wiki: Andrej Karpathy's Compounding Knowledge Base

본 프로젝트는 AI 연구자 안드레이 카파시(Andrej Karpathy)가 제안한 **LLM Wiki** 설계 패턴을 파이썬 환경에서 구현한 지식 관리 및 시각화 시스템입니다.

기존의 단순 검색 기반 RAG(Retrieval-Augmented Generation) 시스템처럼 매 질문마다 원본 문서를 처음부터 훑어 찾아내는 비효율성을 탈피하여, LLM을 "컴파일러"로 활용해 날것의 정보(Raw Sources)를 상호 연결되고 구조화된 마크다운 문서(Compiled Wiki)로 누적 컴파일하고 관리합니다.

---

## 🌟 주요 특징 (Key Features)

1. **로컬 마크다운 중심 아키텍처**
   - 모든 가공된 지식은 표준 Markdown 파일(`wiki/*.md`)로 관리되어, 로컬 Obsidian 등 기존 마크다운 에디터와 완벽하게 호환됩니다.
2. **1:N 컴파일**
   - 원본 하나가 위키 문서 0~N개를 만들고 고칩니다. LLM이 먼저 원본에서 문서별 내용을 계획하고, 문서마다 디스크의 현재 본문과 병합합니다. 원본 하나의 처리는 전부 반영되거나 전혀 반영되지 않으며, 실패한 원본은 다음 실행에서 다시 시도됩니다.
3. **지식 증분 컴파일 (Incremental Compilation)**
   - 원본 문서(`raw_sources/`)의 SHA-256 해시를 감지해, 새롭게 추가되거나 변경된 파일만 LLM에 전달합니다. 반영할 지식이 없다고 판단된 원본도 해시가 기록되어 다시 전달되지 않습니다.
4. **원본 수정·삭제 시 철회**
   - 원본이 각 문서에 기여한 내용을 DB(`contributions`)에 보관합니다. 원본이 수정되거나 삭제되면 그 기여분을 문서에서 고치거나 걷어냅니다. 그 원본만으로 만들어진 문서는 삭제하고, 다른 문서가 링크하는 문서는 "미작성" 자리표시로 남깁니다.
   - 원본을 수정해도 어떤 문서에 반영할 내용이 이전과 같으면 그 문서는 다시 병합하지 않습니다. 다른 원본도 기여한 문서의 병합(추가·개정·철회)에는 다른 원본들의 기여분을 "반드시 유지"할 내용으로 함께 넘깁니다.
   - 한 원본만 기여했고 사용자가 손댄 적 없는 문서는, 그 원본이 수정되면 옛 본문을 병합하지 않고 새 내용만으로 다시 씁니다. 사용자가 한 번이라도 직접 고친 문서는 계속 병합합니다.
   - 다른 원본이 기여한 문장이 병합 전 본문에 있었는데 병합 결과에서 사라지면 잘못된 응답으로 보고 다시 시도합니다(링크가 걸리거나 풀린 것은 같은 문장으로 봅니다). 끝내 실패하면 그 원본은 실패로 끝나고, 개정·철회 중인 직접 고치지 않은 문서는 지운 뒤 기여 원본들을 다시 컴파일합니다.
   - 새로 반영할 내용의 문장 가운데 병합 결과에서 빠진 것이 20%를 넘으면(문장이 3개 이상이면 한 문장까지는 허용) 잘못된 응답으로 보고, 빠진 문장을 알려 다시 시도합니다. 끝내 실패하면 그 원본은 실패로 끝납니다.
   - 모델이 새로 건 링크는 표시 글자가 대상 문서를 이름으로 가리킬 때만 남깁니다: 제목과 같거나 한쪽이 다른 쪽에 들어 있는 경우(`[[청크_크기|청크]]`), 또는 대상 문서에서 제목 바로 뒤 괄호에 적힌 별칭인 경우(`검색 증강 생성(RAG, …)` → `[[검색_증강_생성|RAG]]`). 그 밖의 링크는 일반 글자로 풉니다. 병합 전 본문에 이미 있던 링크(직접 쓴 링크 포함)는 그대로 둡니다.
   - 위 문장 검사들은 링크 문법, 띄어쓰기, 표 칸 구분과 강조 표시의 차이를 무시하고 비교합니다. 코드 블록과 인라인 코드 안의 `[[...]]`는 링크로 다루지 않습니다.
   - 사용자가 손댄 적 있는 문서는 자동으로 지우고 다시 만들지 않습니다. 유일한 기여 원본이 사라지면, 본문의 모든 줄이 그 원본의 내용과 같을 때만 지우고(코드로 확인하며 모델을 부르지 않음), 짧은 메모·소제목·태그 한 줄이라도 다른 글이 있으면 그 원본의 내용만 걷어내며, 다른 원본의 내용이 빠진 병합 결과가 계속 나오면 문서를 지우는 대신 그 원본을 실패로 끝냅니다.
   - 병합 결과에 걷어내야 할 옛 문장이 글자 그대로 남아 있으면 잘못된 응답으로 보고 다시 시도합니다. 재시도할 때는 거부된 이유를 모델에 알려 줍니다.
   - 모델이 지어낸(없는 문서를 가리키는) 링크는 풀어서 글자만 남깁니다. 아직 없는 문서로의 링크는 사용자가 위키 파일에 직접 쓴 것만 "미작성" 자리표시가 됩니다.
   - 사용자가 위키 파일을 직접 고친 경우 병합은 디스크의 본문에서 출발하므로 직접 쓴 내용이 유지되며, 직접 고친 문서는 바로 삭제되지 않습니다.
   - **직접 고친 문서는 지우지 않습니다.** 유일한 기여 원본이 사라진 뒤 철회 결과에 남는 내용이 없다고 모델이 판단해도, 파일은 그대로 두고 DB 기록만 지운 뒤 경고합니다. 다만 본문의 모든 줄이 그 원본의 내용을 조금 고쳐 쓴 것뿐이면(글자 기준 85% 이상 일치) 모델과 코드가 모두 남길 것이 없다고 본 것이므로 파일도 지웁니다. 그 파일은 이후 컴파일러가 추적하지 않으며(INDEX와 뷰어 목록에서 빠짐), 나중에 같은 제목을 다루는 원본이 생기면 그 본문에서 출발해 병합합니다.
   - 다른 원본이 함께 기여한 문서에서 개정·철회 결과가 너무 짧아(다른 원본 기여분 길이 합의 30% 미만) 다른 원본의 내용이 사라지는 응답은 잘못된 응답으로 보고 재시도합니다. 끝내 실패하면, 직접 고치지 않은 문서는 삭제하고 기여 원본들을 다음 실행에서 다시 컴파일해 문서를 다시 만듭니다(경고 출력). 직접 고친 문서는 지우지 않고 그 원본을 실패 처리하며, 오류 메시지에 해결 방법을 안내합니다.
   - **컴파일 중에 고친 파일은 덮어쓰지 않습니다.** 병합(로컬 모델이면 수 분)이 진행되는 동안 사용자가 그 위키 파일을 저장하면, 반영 직전에 이를 감지해 그 원본을 실패 처리합니다. 파일은 사용자가 저장한 그대로 남고, 다음 실행에서 새 본문을 출발점으로 다시 병합합니다.
5. **지식 모순 및 충돌 감지 (Contradiction Flagging)**
   - 병합 결과 문서에 서로 모순되는 주장이 남아 있으면 LLM이 이를 포착해 마크다운 Frontmatter에 `conflict: true`와 `conflict_reason`을 기록하고, 뷰어가 문서 상단에 경고 배너와 사유를 표시합니다. 모순되는 내용이 철회되면 플래그도 내려갑니다. 본문에는 경고를 삽입하지 않습니다.
6. **안전한 파일 쓰기**
   - LLM이 준 제목은 정규화되어 `wiki/` 밖으로 파일을 쓰지 못하며(`../x`, Windows 예약 이름 등 거부), Frontmatter는 YAML로 안전하게 기록됩니다. 사용자가 Frontmatter에 직접 넣은 `tags` 등의 키는 보존됩니다.
7. **SQLite 메타데이터 캐시**
   - 마크다운 파일의 요약본과 문서 간의 역링크(Backlinks) 관계를 SQLite DB(`llm_wiki.db`)에 캐싱하여, 대용량 문서 환경에서도 뷰어가 실시간 연산 지연 없이 쾌적하게 동작합니다.
8. **D3.js 기반 지식 그래프 & 3단 웹 UI**
   - **사이드바(문서 탐색 및 디바운스 실시간 검색)** + **중앙(본문 마크다운 HTML 렌더러 & 충돌 경고 배너)** + **우측(백링크 리스트 & D3.js 기반 인터랙티브 지식 네트워크 포스 그래프)**의 정돈된 다크 모드 UI를 제공합니다.
   - D3.js는 `src/viewer/static/vendor/`에 포함되어 있어 인터넷 없이도 그래프가 표시됩니다.

---

## 🛠️ 기술 스택 (Tech Stack)

- **Language:** Python 3.11+
- **Backend:** FastAPI, Uvicorn, SQLite3 (`check_same_thread=False` 연결을 `Depends`로 요청마다 열고 닫는 생명주기 관리)
- **Frontend:** HTML5, Vanilla CSS (HSL 테마 변수 기반 Dark Mode), Vanilla JS, D3.js (v7, 로컬 제공)
- **Markdown Parsing:** Python-Markdown (WikiLink 확장 플러그인 자체 구현)
- **LLM Client:** OpenAI SDK (OpenAI API, 로컬 Ollama API의 OpenAI 호환 엔드포인트 지원), Pydantic으로 응답 검증
- **Testing:** Pytest (통합/단위 테스트, POSIX 전용 2개는 Windows에서 건너뜀)

---

## 🚀 시작하기 (Getting Started)

### 1. 설치 및 환경 구성

프로젝트 저장소를 로컬에 내려받은 후 의존성 라이브러리를 설치합니다. 패키지 버전은 `requirements.txt`에 고정되어 있습니다.
```bash
pip install -r requirements.txt
```

### 2. 폐쇄망 설치

인터넷이 되지 않는 환경에는 휠(wheel) 파일을 미리 받아 반입합니다.

1. 인터넷이 되는 PC에서 패키지를 내려받습니다.
   ```bash
   pip download -r requirements.txt -d wheelhouse
   ```
2. `wheelhouse/` 폴더를 폐쇄망으로 반입한 뒤 설치합니다.
   ```bash
   pip install --no-index --find-links wheelhouse -r requirements.txt
   ```

주의: 패키지를 받는 PC와 설치할 PC의 **OS와 Python 버전이 같아야** 합니다. 다르면 맞는 휠을 찾지 못하거나 호환되지 않는 휠이 설치됩니다.

### 3. Ollama 준비

로컬 Ollama의 OpenAI 호환 API는 요청마다 컨텍스트 크기를 지정할 수 없습니다. 기본 컨텍스트는 256K 토큰보다 훨씬 작고, **컨텍스트를 고정하지 않으면 넘치는 입력이 오류 없이 잘립니다.** 따라서 반드시 Modelfile로 컨텍스트를 고정한 모델을 만들어 사용합니다.

`Modelfile`:
```text
FROM <반입한 Qwen 모델 태그>
PARAMETER num_ctx 262144
```
```bash
ollama create llmwiki-qwen -f Modelfile
```

`ollama show llmwiki-qwen`에서 `num_ctx`가 262144인지 확인합니다. (출처: Ollama 문서 "OpenAI compatibility > Setting the local context size")

### 4. API 설정

OpenAI API를 사용하려면 환경 변수로 API 키를 등록합니다.
```bash
export OPENAI_API_KEY="your-openai-api-key"
```

LLM 제공자와 컴파일 한도는 `config/settings.yaml` 파일에서 수정할 수 있습니다. 저장소의 기본값은 Ollama입니다.
```yaml
# config/settings.yaml
provider: "ollama"            # "openai" | "ollama"
model: "llmwiki-qwen"         # 3. Ollama 준비에서 만든 모델 이름
ollama_url: "http://localhost:11434/v1"
temperature: 0
reasoning_effort: null        # null이면 모델 기본값, "none"이면 사고 과정 끔
structured_output: "json_schema"   # 서버가 지원하지 않으면 "json_object"
max_input_chars: 80000        # LLM 호출 하나의 입력 글자 수 한도
max_documents_per_source: 8   # 원본 하나가 만들거나 고칠 수 있는 문서 수
max_retries: 2                # 잘못된 응답의 재시도 횟수
request_timeout_seconds: 600
```

---

## 💻 사용 방법 (Usage)

### 1. 지식 소스 컴파일
`raw_sources/` 폴더에 원하는 문서(텍스트 파일, 논문 요약, 노트 등)를 생성해 넣은 뒤 컴파일 스크립트를 구동합니다. 컴파일러는 `raw_sources/` 폴더를 자동으로 만들지 않으므로 폴더가 미리 있어야 합니다.
```bash
python compile.py
```
- 삭제된 원본을 먼저 처리하고, 이어서 변경·신규 원본을 경로 순으로 처리합니다. 결과는 `wiki/` 폴더에 마크다운 문서로 합성되며, 메인 색인 파일인 `wiki/INDEX.md`가 DB에서 다시 생성됩니다.
- 옵션: `--raw-dir`, `--wiki-dir`, `--db-path`, `--config`, `--allow-delete-all`
- **원본 폴더가 없으면 오류**: `--raw-dir` 폴더가 없으면(또는 폴더가 아니면) 오류 메시지를 출력하고 아무것도 변경하지 않은 채 종료 코드 1로 멈춥니다. 이 확인은 `--allow-delete-all`과 상관없이 항상 먼저 수행됩니다.
- **전체 삭제 방지**: DB에 등록된 원본이 있는데 그 원본이 `--raw-dir`에서 **모두** 사라졌다면(새 파일이 있어도) 경로가 잘못된 것으로 보고 아무것도 변경하지 않은 채 종료 코드 2로 멈춥니다. 정말 모두 교체하거나 삭제하려면 `--allow-delete-all`을 붙입니다(폴더는 있어야 합니다).
  ```bash
  python compile.py --allow-delete-all
  ```
- 변경된 원본이 없어도 `wiki/INDEX.md`는 DB에서 다시 씁니다(이전 실행이 중간에 끊긴 경우 대비).
- 원본 폴더의 `.`으로 시작하는 파일과 `Thumbs.db`, `desktop.ini`는 원본으로 취급하지 않고 무시합니다. 읽을 수 없는 원본 파일은 경고를 출력하고 그 실행에서만 건너뜁니다(삭제로 보지 않음).
- 종료 코드: 0 성공, 1 일부 원본 처리 실패(또는 원본 폴더 없음, 설정·DB 스키마 버전 오류), 2 전체 삭제 방지 장치 작동. 실패한 원본은 다음 실행에서 다시 시도됩니다.
- DB 스키마 버전(`PRAGMA user_version`)은 3입니다. 버전 2의 DB는 열 때 자동으로 3으로 올라갑니다(기존 문서는 "사용자가 손댄 적 있음"으로 표시되어 계속 병합 방식으로 처리됩니다). 그보다 이전 버전의 `db/llm_wiki.db`는 열리지 않으므로, 삭제한 뒤 다시 컴파일하십시오. 이미 `wiki/`에 있는 파일은 병합 없이 덮어쓰지 않고 그 본문에서 출발해 병합합니다.
- 원본은 UTF-8 텍스트여야 합니다. UTF-8 텍스트가 아닌 원본(다른 인코딩의 텍스트, PDF·이미지 등)은 오류 메시지와 함께 실패하고 다음 실행에서 다시 시도됩니다. 위키 파일도 마찬가지로, UTF-8이 아니면 그 파일을 다루는 원본이 실패합니다. 파일을 UTF-8로 다시 저장하십시오.

### 2. 웹 뷰어 실행
FastAPI 기반의 인터랙티브 웹 뷰어를 실행합니다.
```bash
python run_viewer.py
```
- 기본 포트인 **`http://127.0.0.1:8000`**으로 접속하면 지식 관계망 그래프와 함께 문서를 읽고 실시간으로 탐색할 수 있습니다.
- 충돌이 감지된 문서에는 경고 배너와 사유가 표시되고, 링크만 있고 아직 작성되지 않은 문서(자리표시)는 목록·그래프 응답에 `is_placeholder`로 구분됩니다.
- 포트나 위키 경로를 변경하려면 CLI 옵션을 활용하십시오:
  ```bash
  python run_viewer.py --port 8080 --wiki-dir ./wiki --db-path ./db/llm_wiki.db
  ```

---

## 📂 디렉토리 구조 (Directory Structure)

```text
llmwiki/
├── raw_sources/            # 원본 지식 소스 폴더 (사용자 입력)
├── wiki/                   # 컴파일된 위키 마크다운 폴더 (에이전트 출력)
│   ├── INDEX.md            # 컴파일된 전체 위키 메인 인덱스 문서
│   └── *.md                # 지식 토픽 개별 문서
├── config/
│   └── settings.yaml       # LLM 제공자, 엔드포인트, 컴파일 한도 설정
├── db/
│   └── llm_wiki.db         # 위키 문서 메타데이터, 기여분, 백링크 SQLite DB
├── src/
│   ├── compiler/           # 컴파일러 모듈
│   │   ├── core.py         # KnowledgeCompiler: 계획 → 문서별 병합 → 반영 흐름
│   │   ├── database.py     # SQLite DB 헬퍼 (transaction() 컨텍스트 매니저, 스키마 버전 검사)
│   │   ├── scanner.py      # IncrementalScanner: 해시 기반 변경·삭제 감지 (DB를 바꾸지 않음)
│   │   ├── titles.py       # 제목 정규화, [[링크]] 추출
│   │   ├── wiki_files.py   # 프론트매터 읽기·쓰기, 위키 파일 원자적 교체
│   │   ├── prompts.py      # 프롬프트와 LLM 응답 규격(Pydantic)
│   │   ├── settings.py     # settings.yaml 로드
│   │   └── llm_client.py   # OpenAI / Ollama 호환 범용 LLM 통신 래퍼 (complete_json)
│   └── viewer/             # FastAPI 웹 뷰어 모듈
│       ├── main.py         # 백엔드 API & Markdown-HTML 변환 & Depends 주입 구조
│       ├── static/vendor/  # d3.v7.min.js 및 라이선스 (로컬 제공)
│       └── templates/      # Vanilla 웹 UI 리소스
│           └── index.html  # 3단 레이아웃 및 D3.js 네트워크 그래프 구현
├── tests/                  # 단위/통합 테스트 스위트 (compiler/, viewer/, test_compile_cli.py)
├── pytest.ini              # Pytest 실행 환경 설정 (pythonpath 자동 매핑)
├── requirements.txt        # 버전을 고정한 의존성 패키지 명세
├── compile.py              # 컴파일러 실행 진입점
└── run_viewer.py           # 웹 뷰어 실행 진입점
```

---

## ⚠️ 알려진 한계 (Known Limitations)

- LLM 호출 하나의 입력이 `max_input_chars`를 넘는 원본은 분할 처리하지 않고 그 원본을 실패 처리하며, 어떤 입력이 얼마나 넘었는지 출력합니다. 긴 원본은 나누어 넣어야 합니다.
- 계획 호출에는 전체 문서 카탈로그(제목·요약)가 들어갑니다. 문서가 400~500개 근처로 늘면 카탈로그만으로 입력 한도에 가까워지며, 카탈로그 사전 필터링은 아직 지원하지 않습니다.
- 사용자가 위키 파일을 직접 고친 내용은 다음에 그 문서가 병합될 때 DB 검색 내용에 반영됩니다.
- 파일 일부가 교체된 뒤 처리가 실패하면 그 파일이 DB보다 새로울 수 있습니다. 해시가 기록되지 않으므로 다음 실행에서 그 원본이 다시 처리되며 디스크 본문에서 출발해 스스로 수렴합니다.

---

## 🧪 테스트 실행 (Testing)
작성된 단위 테스트 및 API 통합 테스트는 `pytest` 명령을 통해 즉시 실행할 수 있습니다. 모든 LLM 호출은 가짜 클라이언트로 대체되어 네트워크를 쓰지 않습니다.
```bash
pytest -v
```
POSIX 권한 비트를 확인하는 테스트 2개는 Windows에서 건너뜁니다.

수행하는 테스트 범위:
- SQLite 스키마, `ON DELETE CASCADE`, `transaction()` 중첩·롤백, 스키마 버전 검사
- `IncrementalScanner` 신규/수정/삭제 감지, DB 불변성, 상대 경로 키
- 제목 정규화와 링크 추출, 프론트매터 읽기·쓰기와 파일 교체
- `KnowledgeCompiler` 1:N 생성, 개정·철회·삭제, 충돌 플래그, 재시도, 입력 한도, 실패 시 무변경
- 컴파일 CLI의 처리 순서, INDEX 1회 생성, 전체 삭제 방지 장치
- FastAPI `/api/documents`, `/api/graph`, `/api/search`, `conflict_reason`, `is_placeholder` 및 `/`와 로컬 D3 정적 리소스 제공
