# LLM Wiki: Andrej Karpathy's Compounding Knowledge Base

본 프로젝트는 AI 연구자 안드레이 카파시(Andrej Karpathy)가 제안한 **LLM Wiki** 설계 패턴을 파이썬 환경에서 완벽하게 구현한 지식 관리 및 시각화 시스템입니다.

기존의 단순 검색 기반 RAG(Retrieval-Augmented Generation) 시스템처럼 매 질문마다 원본 문서를 처음부터 훑어 찾아내는 비효율성을 탈피하여, LLM을 "컴파일러"로 활용해 날것의 정보(Raw Sources)를 상호 연결되고 구조화된 마크다운 문서(Compiled Wiki)로 누적 컴파일하고 관리합니다.

---

## 🌟 주요 특징 (Key Features)

1. **로컬 마크다운 중심 아키텍처**
   - 모든 가공된 지식은 표준 Markdown 파일(`wiki/*.md`)로 관리되어, 로컬 Obsidian 등 기존 마크다운 에디터와 완벽하게 호환됩니다.
2. **지식 증분 컴파일 (Incremental Compilation)**
   - 원본 문서(`raw_sources/`)의 SHA-256 해시를 감지해, 새롭게 추가되거나 변경된 파일만 효율적으로 LLM에 전달하여 컴파일을 수행합니다. 원본 소스가 삭제된 경우 DB 메타데이터를 정합성에 맞게 자동 청소(Cleanup)합니다.
3. **지식 모순 및 충돌 감지 (Contradiction Flagging)**
   - 새로 입력된 정보가 기존 위키 내용과 논리적으로 상충될 경우, LLM이 이를 자동 포착해 마크다운 Frontmatter에 플래그를 지정하고 문서 상단에 눈에 띄는 Warning 배너를 삽입하여 사용자의 최종 수동 검토를 유도합니다.
4. **SQLite 메타데이터 캐시**
   - 마크다운 파일의 요약본과 문서 간의 역링크(Backlinks) 관계를 SQLite DB(`llm_wiki.db`)에 캐싱하여, 대용량 문서 환경에서도 뷰어가 실시간 연산 지연 없이 쾌적하게 동작합니다.
5. **D3.js 기반 지식 그래프 & 3단 웹 UI**
   - **사이드바(문서 탐색 및 디바운스 실시간 검색)** + **중앙(본문 마크다운 HTML 렌더러 & 충돌 경고 배너)** + **우측(백링크 리스트 & D3.js 기반 인터랙티브 지식 네트워크 포스 그래프)**의 정돈된 다크 모드 UI를 제공합니다.

---

## 🛠️ 기술 스택 (Tech Stack)

- **Language:** Python 3.11+
- **Backend:** FastAPI, Uvicorn, SQLite3 (check_same_thread=False 방지 및 Depends 기반 생명주기 관리)
- **Frontend:** HTML5, Vanilla CSS (HSL 테마 변수 기반 Dark Mode), Vanilla JS, D3.js (v7)
- **Markdown Parsing:** Python-Markdown (WikiLink 확장 플러그인 자체 구현)
- **LLM Client:** OpenAI SDK (OpenAI API, Gemini API, 로컬 Ollama API 호환 지원)
- **Testing:** Pytest (18개 통합/단위 테스트 완비)

---

## 🚀 시작하기 (Getting Started)

### 1. 설치 및 환경 구성

프로젝트 저장소를 로컬에 내려받은 후 의존성 라이브러리를 설치합니다.
```bash
pip install -r requirements.txt
```

### 2. API 설정

상용 API를 사용하려면 환경 변수로 API 키를 등록합니다.
```bash
export OPENAI_API_KEY="your-openai-api-key"
```

LLM 제공자 및 모델 설정은 `config/settings.yaml` 파일에서 수정할 수 있습니다.
```yaml
# config/settings.yaml
provider: "openai" # "openai" 또는 "ollama"
model: "gpt-4o-mini" # 로컬 Ollama 사용 시 "llama3" 등으로 변경 가능
ollama_url: "http://localhost:11434/v1"
```

---

## 💻 사용 방법 (Usage)

### 1. 지식 소스 컴파일
`raw_sources/` 폴더에 원하는 문서(텍스트 파일, 논문 요약, 노트 등)를 생성해 넣은 뒤 컴파일 스크립트를 구동합니다.
```bash
python compile.py
```
- 변경 사항이 있는 파일만 선별 수집되어 `wiki/` 폴더에 마크다운 문서로 합성되며, 메인 색인 파일인 `wiki/INDEX.md`가 자동 갱신됩니다.

### 2. 웹 뷰어 실행
FastAPI 기반의 인터랙티브 웹 뷰어를 실행합니다.
```bash
python run_viewer.py
```
- 기본 포트인 **`http://127.0.0.1:8000`**으로 접속하면 지식 관계망 그래프와 함께 문서를 읽고 실시간으로 탐색할 수 있습니다.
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
│   └── settings.yaml       # LLM API 제공자 및 엔드포인트 설정
├── db/
│   └── llm_wiki.db         # 위키 문서 메타데이터 및 백링크 SQLite DB
├── src/
│   ├── compiler/           # 컴파일러 모듈
│   │   ├── core.py         # 증분 감지Scanner 및 KnowledgeCompiler 핵심 로직
│   │   ├── database.py     # SQLite DB 헬퍼 (트랜잭션 롤백 안정성 확보)
│   │   └── llm_client.py   # OpenAI / Ollama 호환 LLM 통신 래퍼
│   └── viewer/             # FastAPI 웹 뷰어 모듈
│       ├── main.py         # 백엔드 API & Markdown-HTML 변환 & Depends 주입 구조
│       └── templates/      # Vanilla 웹 UI 리소스
│           └── index.html  # 3단 레이아웃 및 D3.js 네트워크 그래프 구현
├── tests/                  # 단위/통합 테스트 스위트
├── pytest.ini              # Pytest 실행 환경 설정 (pythonpath 자동 매핑)
├── requirements.txt        # 의존성 패키지 명세
├── compile.py              # 컴파일러 실행 진입점
└── run_viewer.py           # 웹 뷰어 실행 진입점
```

---

## 🧪 테스트 실행 (Testing)
작성된 단위 테스트 및 API 통합 테스트는 `pytest` 명령을 통해 즉시 실행할 수 있습니다.
```bash
pytest -v
```
수행하는 테스트 범위:
- SQLite 데이터베이스 테이블 스키마, `ON DELETE CASCADE` 무결성 검증, 컨텍스트 매니저 롤백 테스트
- `IncrementalScanner` 신규/수정/삭제 감지 동작
- `KnowledgeCompiler` 마크다운 병합, 충돌 마크다운 생성 및 LLM 예외 안전 처리
- FastAPI `/api/documents`, `/api/graph`, `/api/search` 및 `/` 정적 리소스 로드 검증
