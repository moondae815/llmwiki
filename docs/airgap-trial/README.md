# 폐쇄망 시험 절차 (Windows, Ollama)

폐쇄망 PC에서 로컬 Ollama 모델로 컴파일러를 돌려 보고, 재시도가 얼마나 생기는지와 결과 문서의 품질을 확인하는 절차다. 예시 원본 세 개(`raw/`)는 공개해도 되는 글이다.

명령은 모두 저장소 루트의 PowerShell에서 실행한다.

## 0. 반입할 것

| 준비물 | 만드는 곳 | 비고 |
|---|---|---|
| 이 저장소 | 인터넷 되는 PC | `docs/airgap-trial/` 포함 |
| `wheelhouse/` 폴더 | 인터넷 되는 PC | 아래 명령으로 만든다 |
| Python 설치 파일 | python.org | 폐쇄망 PC에 Python 3.11~3.14가 없을 때만 |
| Ollama와 모델 | 이미 폐쇄망에 있다면 생략 | |

`wheelhouse/`는 폐쇄망 PC의 파이썬 버전을 몰라도 되도록 3.11, 3.12, 3.13, 3.14용을 한 폴더에 받는다(약 16MB).

```powershell
foreach ($v in "3.11", "3.12", "3.13", "3.14") {
    python -m pip download -r requirements.txt -d wheelhouse `
        --only-binary=:all: --platform win_amd64 --python-version $v --implementation cp
}
```

시험할 폐쇄망 PC의 파이썬은 3.14.4다. 그 PC에만 설치한다면 목록을 `"3.14"` 하나로 줄여도 된다(약 9MB).

## 1. 설치 확인

```powershell
python --version        # 3.11~3.14 가운데 하나여야 한다(시험할 PC는 3.14.4). 명령이 없으면 py --version 을 써 본다
python -m pip install --no-index --find-links wheelhouse -r requirements.txt
python -m pytest -q     # 460개쯤 통과, 2개 건너뜀
```

- `python`이 없고 `py`만 있으면 아래 명령의 `python`을 모두 `py`로 바꾼다.
- 버전이 3.11~3.14가 아니면 `wheelhouse/`에 맞는 휠이 없어 설치가 실패한다. 반입한 설치 파일로 3.11~3.14를 설치한다.

## 2. 모델 준비

Ollama는 요청마다 컨텍스트 크기를 받지 않으므로, 컨텍스트를 고정한 모델을 따로 만든다.

```powershell
ollama list                                  # 반입한 Qwen 모델의 태그를 확인한다
Set-Content Modelfile "FROM <위에서 확인한 태그>`nPARAMETER num_ctx 262144"
ollama create llmwiki-qwen -f Modelfile
ollama show llmwiki-qwen                     # num_ctx가 262144인지 확인한다
```

`config/settings.yaml`은 이미 이 이름(`llmwiki-qwen`)과 주소(`http://localhost:11434/v1`)로 되어 있다.

## 3. 시험 폴더

`trial\` 폴더는 git이 추적하지 않는다.

```powershell
New-Item -ItemType Directory -Force trial\airgap\raw, trial\airgap\wiki, trial\airgap\db | Out-Null
Copy-Item docs\airgap-trial\raw\*.md trial\airgap\raw\
```

실행 명령(아래에서 "실행"이라고 부른다):

```powershell
$env:PYTHONUTF8 = "1"
python compile.py --raw-dir trial\airgap\raw --wiki-dir trial\airgap\wiki --db-path trial\airgap\db\wiki.db
```

## 4. 단계

단계마다 "실행"한 뒤, 화면 출력의 `완료:` 줄부터 끝까지를 기록해 둔다.

| 단계 | 하는 일 | 기대하는 결과 |
|---|---|---|
| 1 | 그대로 실행 | 문서 2~3개 생성. 1번·2번 원본이 같은 문서에 모이고, 청크 크기 모순(200~300 토큰과 800~1000 토큰)이 양쪽 다 남으며 머리말에 `conflict: true` |
| 2 | 바로 다시 실행 | `변경 없음`. LLM 호출 없음 |
| 3 | 만들어진 문서 하나의 본문 끝에 `중요` 한 줄을 넣고, 그 문서에 기여한 원본의 문장 하나를 고친 뒤 실행 | `중요`가 남고 고친 문장이 반영됨 |
| 4 | 3번 원본 파일의 이름을 `03-renamed.md`로 바꾸고 실행 | 3번 원본의 문서가 그대로 있고, 다른 문서에서 그 문서로 가는 링크도 그대로 |
| 5 | `03-renamed.md`를 지우고 실행 | 그 문서가 삭제됨. 다른 문서(손대지 않은 것)에 있던 링크는 글자만 남음 |
| 6 | 3단계에서 `중요`를 넣은 문서에 기여한 원본을 모두 지우고 `--allow-delete-all`을 붙여 실행(남은 원본이 없을 때만 필요) | 파일은 남고 본문에 `중요`가 있음. 머리말의 요약·원본 목록은 사라짐. "추적하지 않습니다" 경고 |
| 7 | 문서가 둘 이상 남아 있을 때 문서 사이의 모순 점검(아래)을 실행 | `완료:` 줄에 비교·실패 쌍 수, 통계 줄, 찾은 모순 목록 |

7단계의 점검 명령(비교할 문서 쌍마다 LLM을 한 번 호출한다):

```powershell
python check.py --wiki-dir trial\airgap\wiki --db-path trial\airgap\db\wiki.db --config config\settings.yaml
```

뷰어로 결과를 볼 때:

```powershell
python run_viewer.py --port 8010 --wiki-dir trial\airgap\wiki --db-path trial\airgap\db\wiki.db
```

7단계 뒤에는 모순이 있는 문서를 열어, 기존 모순 배너 아래에 "다른 문서와 내용이 어긋납니다" 배너가 상대 문서 링크와 두 문장, 이유와 함께 보이는지 확인한다.

## 5. 기록할 것

- 단계마다의 통계 줄: `LLM 호출 N회(시도 M회): 재시도 끝에 성공 …, 끝내 실패 …`와 `거부·오류 이유: …`
- 단계마다 걸린 시간(대략)
- 7단계: 걸린 시간, `완료:` 줄의 비교한 쌍 수와 실패한 쌍 수, 통계 줄의 `인용이 문서에 없음` 횟수, 찾은 모순 가운데 맞는 것과 틀린 것의 수
- 오류 메시지가 있으면 그대로
- 결과 문서에서 원본과 글자가 달라진 곳이 있는지(예: 오픈라우터 시험에서는 "잰다"가 "잤다"로 바뀐 일이 있었다)
- `trial\airgap\wiki\` 폴더와 `trial\airgap\db\wiki.db`를 그대로 보관하면 나중에 자세히 볼 수 있다

## 6. 문제가 생기면

| 증상 | 조치 |
|---|---|
| `중단: LLM 서버가 요청을 거부했습니다 (HTTP 404 …)` | 모델 이름이 틀렸거나 모델을 만들지 않았다. `ollama list`로 `llmwiki-qwen`을 확인한다 |
| 연결 오류가 세 번씩 반복 | Ollama가 떠 있는지(`ollama ps`), 주소가 `http://localhost:11434`인지 확인한다 |
| 응답 형식(`response_format`, `json_schema`) 관련 오류 | `config/settings.yaml`의 `structured_output`을 `"json_object"`로 바꾼다 |
| 호출이 매우 느리거나 시간 초과 | `reasoning_effort`를 `"none"`으로 바꿔 사고 과정을 끈다. 그래도 넘으면 `request_timeout_seconds`를 늘린다 |
| `규격 불일치`나 `호출 오류(LLMResponseError)`가 많음 | 통계 줄을 기록해 둔다. 4비트 모델의 한계를 재는 자료다 |
| `입력이 … 한도를 넘습니다` | 예시 원본에서는 나오지 않아야 한다. 나오면 메시지를 기록한다 |

설정을 바꾼 경우에는 무엇을 바꿨는지도 함께 기록한다.
