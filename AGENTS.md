# LLM Wiki Agent Guidelines (에이전트 규칙 및 프로젝트 지침)

본 문서는 AI 에이전트가 `llmwiki` 프로젝트를 원활하고 안정적으로 개발, 수정, 확장하기 위해 반드시 준수해야 하는 규칙과 가이드라인을 정의합니다.

---

## 1. 프로젝트 개요 및 기술 스택
`llmwiki`는 AI 연구원 안드레이 카파시(Andrej Karpathy)가 제안한 LLM Wiki 설계 패턴을 파이썬 환경에서 구현한 지식 관리 및 시각화 시스템입니다.
- **Language**: Python 3.11+
- **Backend**: FastAPI, Uvicorn, SQLite3 (`check_same_thread=False` 연결을 `Depends`로 요청마다 열고 닫는 생명주기 관리)
- **Frontend**: HTML5, Vanilla CSS (HSL 테마 변수 기반 Dark Mode), Vanilla JS, D3.js (v7)
- **LLM Client**: OpenAI SDK (OpenAI API, Gemini API, 로컬 Ollama API 호환 지원)
- **Testing**: Pytest (통합/단위 테스트 완비)

---

## 2. 개발 환경 및 핵심 명령어 (Commands)
에이전트는 프로젝트 파일 수정, 테스트, 실행 시 다음 명령을 사용해야 합니다.
- **의존성 설치**:
  ```bash
  pip install -r requirements.txt
  ```
- **지식 소스 컴파일 (LLM 증분 컴파일 실행)**:
  ```bash
  python compile.py
  ```
- **웹 뷰어 실행 (기본 포트 8000)**:
  ```bash
  python run_viewer.py
  ```
- **문서 사이의 모순 점검 (컴파일된 위키 문서 쌍을 LLM으로 비교)**:
  ```bash
  python check.py
  ```
- **테스트 전체 실행**:
  ```bash
  pytest -v
  ```

---

## 3. 코드 스타일 및 품질 지침 (Code Style & Quality)
- **Python 타입 힌트 (Type Hints)**: 모든 새로운 Python 코드나 리팩토링 시 엄격한 타입 힌팅을 적용하여 정적 타이핑을 준수해야 합니다.
- **Docstring 작성 의무화**: 모든 public 클래스, 함수, 메소드에는 그 기능과 매개변수, 반환 값을 명시한 명확한 Docstring을 작성해야 합니다.
- **FastAPI 의존성 주입**: 데이터베이스(Session) 등의 리소스는 FastAPI의 `Depends`를 활용하여 주입받는 구조를 유지합니다.
- **SQLite 트랜잭션 안전성**: 데이터베이스 커밋 및 롤백이 필요한 경우, 컨텍스트 매니저를 사용하여 오류 발생 시 롤백 안전성을 확실히 확보해야 합니다.

---

## 4. 아키텍처 정합성 및 안전 장치 (Architectural Integrity)
- **증분 컴파일 무결성**: `raw_sources/` 내 파일들의 SHA-256 해시를 이용한 증분 감지 로직(`IncrementalScanner`)의 무결성을 깨뜨려서는 안 되며, 변경되거나 추가된 파일만 LLM으로 전달되어야 합니다.
  - 스캔(`IncrementalScanner.scan()`)은 DB를 변경하지 않으며, 삭제된 원본의 처리는 컴파일 단계가 한다.
- **SQLite-마크다운 일관성**: 원본 텍스트 파일이 삭제될 경우, 이에 해당되는 SQLite DB 내의 메타데이터와 백링크 정보가 자동으로 제거되는 Cleanup 규칙이 보장되어야 합니다.
  - 원본이 수정·삭제되면 `contributions` 테이블에 저장된 기여분을 근거로 해당 원본의 내용을 문서에서 철회한다. 다른 원본이 기여하지 않은 문서만 삭제하고, 직접 수정된 문서는 삭제하지 않고 철회 병합한다.
- **다중 LLM 추상화**: OpenAI, Gemini, Ollama 등의 제공자가 유연하게 전환될 수 있도록 `llm_client.py` 등의 인터페이스를 오염시키지 않고 일반적인 통신 래퍼 형식을 유지해야 합니다.
- **테스트 코드 작성 의무화**: 컴파일러나 뷰어 모듈에 새로운 기능을 추가하거나 버그를 수정할 때, 반드시 `tests/` 폴더 아래 관련 단위/통합 테스트를 추가하고 `pytest`를 수행하여 성공하는지 확인해야 합니다.

---

## 5. 에이전트 행동 지침 및 대화 수칙
- **언어 규칙**: 사용자와의 모든 의사소통은 반드시 **한국어**로만 진행해야 합니다.
- **파일 관리 규칙**: 워크스페이스 외부(예: `/tmp`, `/home` 등)에 임시 파일이나 빌드 결과물을 임의로 생성하지 말고, 모든 생성물은 반드시 `/home/moondae/git-root/llmwiki` 워크스페이스 경로 내에서 관리해야 합니다.
