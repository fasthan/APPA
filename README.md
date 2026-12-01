# APPA (Audio Production Pipeline Agent)

## 프로젝트 개요

APPA는 방송 멀티트랙 녹음의 반복적인 오디오 프렙을 자동화하는 프로토타입입니다. 전체 녹음은 RMS로 빠르게 정리하고, 활성 구간의 대사는 검색할 수 있게 전사합니다. 누음이나 동시 발화처럼 맥락을 들어야 하는 구간은 AI가 검토를 돕고, 최종 편집 판단은 오디오 작업자가 내립니다.

## 3단계 오디오 프렙

1. **Rough Edit · 무음 구간 1차 정리** — 마이크별 RMS를 상대 활동 점수로 바꾸고, 같은 시점의 트랙 간 점수를 비교해 활성·음소거 구간을 찾습니다. Pro Tools 공식 스크립팅 SDK(PTSL)로 별도 결과 트랙에 클립을 배치하고 음소거를 적용한 뒤 배치 결과를 검증합니다.
2. **STT + RMS · 대사 그룹화와 검색** — 게이트가 열린 구간을 로컬 `whisper.cpp`로 한국어 전사하고, 원본 타임스탬프와 대사·시각이 확인된 어절의 RMS를 저장합니다. 시간과 문구가 겹치는 대사를 묶고, 겹친 구간의 RMS로 대표 후보를 정합니다. 웹에서 인물(마이크 트랙), Kiwi 형태소 기반 검색어, 최소 RMS를 조합해 해당 시점의 오디오를 들을 수 있습니다.
3. **AI Fine Edit · 예외 구간 청취 검토** — 선별한 짧은 구간을 Gemini 4 Hydrogen이 마이크별로 듣고, 직접 발화·누음·동시 발화와 살릴 반응을 구분해 유지 또는 음소거를 제안합니다. 작업자는 웹 리뷰에서 판단 근거를 읽고 기존 게이트와 AI 제안을 A/B로 비교합니다.

## 코드 구성

| 영역 | 주요 코드 | 역할 |
| --- | --- | --- |
| RMS 게이트 | [RMS 추출](scripts/appa_rms_decode.py) · [게이트 계산](scripts/appa_gate_math.py) | 음량 측정, 트랙별 정규화, 활성·음소거 구간 산출 |
| Pro Tools 연동 | [게이트 서버](scripts/serve_ptsl_gate.py) · [PTSL 작업](scripts/appa_ptsl_ops.py) | 세션·트랙 인식, 결과 트랙의 클립 배치·음소거 및 검증 |
| 전사·그룹화·검색 | [STT](scripts/appa_review_stt.py) · [겹치는 대사 그룹화](scripts/appa_review_overlap.py) · [한국어 검색](scripts/appa_review_search.py) | 원본 시각과 RMS 기록, 겹치는 대사 묶기, 검색 조건 처리 |
| Gemini 청취 | [모델 요청](scripts/appa_review_listen.py) · [검토 사례](scripts/appa_review_overlap_demo.py) | 마이크별 청취 요청, 판정 검증, A/B 재생에 쓸 음소거 구간 생성 |
| 검토 화면 | [웹 리뷰](web/review/) · [웹 서버](scripts/serve_web.py) | 멀티트랙 파형·동기 재생, 대사 검색, A/B 재생 및 로컬 공유 |

세부 처리 기준과 데이터 저장 위치는 [개발 문서](docs/development.md)에서 확인할 수 있습니다. 원본 WAV, 프록시 오디오, Pro Tools 세션과 생성된 분석·판정 데이터는 로컬에 보관합니다.

## 실행 환경

- Python 3.12 이상 (개발 및 테스트 환경은 3.13)
- FFmpeg 및 FFprobe
- 최신 Chrome 또는 Chromium 계열 브라우저

macOS에서는 다음과 같이 준비할 수 있습니다.

```bash
brew install ffmpeg
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
```

## 실행

프로젝트 루트에서 서버를 시작합니다.

```bash
python scripts/serve_web.py --host 127.0.0.1 --port 5177
```

브라우저에서 `http://localhost:5177`을 엽니다. 같은 네트워크에 대사 검색과 재생을 공유하는 방법은 아래의 **완료된 리뷰 공유**를 참고하세요.

## 오디오 데이터 준비

브라우저의 **Load Files**에서 복수 오디오 파일을 선택할 수 있습니다. 작은 파일은 브라우저에서 직접 분석합니다.

현재 대용량 WAV의 서버 프록시 생성 흐름은 프로젝트 루트의 `samples/미우새/` 폴더에서 다음 이름을 포함하는 4개 파일을 찾습니다.

```text
서장훈_02.wav
박중훈_02.wav
신동엽_02.wav
희철맘_02.wav
```

원본 WAV는 `.gitignore` 대상입니다. 대용량 파일을 선택하기 전에 로컬에서만 해당 폴더를 준비해야 합니다. 생성되는 MP3 프록시, waveform JSON, RMS/BSS 분석 결과는 `web/assets/`에 저장되며 Git에는 포함되지 않습니다.

## 분석 타임라인과 대사 검색

프로젝트 루트에서 `.venv/bin/python scripts/serve_web.py`를 실행한 뒤 [분석 리뷰](http://127.0.0.1:5177/review/)를 엽니다.

1. 음원과 범위를 선택해 RMS를 분석합니다. 각 트랙의 파형과 기본 게이트 설정의 활성 구간이 표시됩니다.
2. RMS 하한, 활성 임계값, 앞뒤 여유 시간 등의 파라미터를 바꾸고 구간을 다시 계산합니다. 저장한 RMS를 재사용하므로 같은 범위에서는 원본을 다시 디코딩할 필요가 없습니다. 타임라인에서 트랙별 활성 구간을 확인하고 원본 시간으로 이동해 들어 볼 수 있습니다.
3. 원하는 구간이 나오면 STT를 실행합니다. 선택한 설정의 활성 구간만 한국어로 전사합니다. 인물 필터와 검색어로 대사를 찾고, 결과를 누르면 해당 시각보다 0.5초 앞에서 재생됩니다. 설정별로 리뷰 링크와 전사가 저장되어 이전 결과를 다시 열 수 있습니다.

타임라인을 클릭하거나 재생 위치를 옮기면 대사 목록도 해당 시점으로 이동합니다. 검색어와 인물 필터는 유지됩니다. 일치하는 대사가 없는 시점에서는 가장 가까운 검색 결과를 보여주고 강조를 해제합니다.

리뷰 재생은 같은 시각의 트랙들을 8초 단위로 받아 하나의 Web Audio 시계로 재생합니다. 트랙별 **듣기**와 게이트는 브라우저에서 채널별로 적용합니다. 다음 오디오를 기다릴 때는 모든 트랙을 같은 위치에서 멈췄다가 이어 재생합니다.

서로 다른 마이크의 대사가 시간과 문구 겹침 기준을 충족하면 같은 후보 그룹에 넣습니다. 각 대사가 다른 후보와 겹친 구간의 RMS를 비교해 큰 순서로 표시하고, 가장 큰 대사를 맨 위에 둡니다. 각 줄은 별도로 검색하거나 재생할 수 있습니다.

미우새 전체 리뷰의 **Gemini 4 Hydrogen 마이크 누음 검토**는 기존 3곳과 추가 7곳을 다룹니다. 기존 기록은 `analysis_outputs/audio_prep_three_cases/test-results.json`에 있으며, `supplemental-cases.json`에 추가 구간의 판정 시간, 참여 마이크, 겹친 대사와 오디오 해시가 있습니다. **저장된 판정 불러오기**를 누르면 각 카드에 **오디오만 입력** 또는 **오디오 + 구간 RMS 입력**이 표시됩니다. RMS를 함께 보낸 판정에는 대표 마이크를 고르거나 판단을 보류한 이유가 표시됩니다. **Gemini 트랙별 판단 근거**를 열면 각 마이크의 RMS와 유지·음소거 근거를 볼 수 있습니다.

이 Mac에서 서버 환경에 `GEMINI_API_KEY` 또는 `GOOGLE_API_KEY`를 설정하고 루프백 주소로 열면 **이 구간만 새 청취**를 실행할 수 있습니다. 새 청취는 각 마이크의 같은 구간을 잘라 익명으로 보내고, 해당 구간의 원음에서 측정한 RMS(dBFS)를 함께 전달합니다. Hydrogen은 주된 대사가 직접 들리는지와 마이크 간 레벨 차이를 함께 검토합니다. 자체 발화·맞장구·웃음·속삭임이 있거나 불확실하면 해당 마이크를 유지합니다. 모델이 자체 음성이 없다고 판단해 음소거로 표시한 마이크는 B에서 그 판정 구간만 음소거합니다.

완료한 Hydrogen 결과는 같은 Wi-Fi의 공유 리뷰에서도 열 수 있습니다. **A 기존 게이트**와 **B Hydrogen 판정**으로 같은 6초를 비교합니다. 로컬 편집기의 **추가 구간 RMS 포함 새 청취**는 RMS를 함께 보낸 판정이 없는 추가 구간만 분석합니다. 새 청취가 실패한 구간에 이전 판정이 있으면 해당 카드는 이전 판정을 표시하고 재시도할 수 있습니다.

대사 검색에서 **대사 구간** 또는 **세부 구간**을 선택하고 검색어와 **최소 RMS**를 함께 입력할 수 있습니다. dBFS는 0에 가까울수록 큰 소리입니다. 대사 구간은 대사 한 줄 전체의 RMS를, 세부 구간은 시각이 확인된 어절의 RMS를 사용합니다. 한국어 형태소 분석은 서버에서 Kiwi로 처리합니다. 이전 전사는 로컬의 **세부 정보 포함해 다시 전사**로 시각과 RMS를 추가할 수 있습니다.

`samples/<세션 이름>/` 폴더마다 WAV를 넣습니다. `APPA_REVIEW_SOURCES_DIR`로 다른 상위 폴더를 지정할 수도 있습니다. 기본 분석 범위는 녹음의 처음부터 끝까지입니다. 기존 구간 리뷰에서 **전체 분석 열기**를 누르면 같은 녹음의 전체 타임라인으로 이동합니다. 미우새의 27:00–58:00 구간이나 직접 지정한 구간도 따로 열 수 있습니다. 방송 WAV의 시간 참조가 있으면 같은 세션 안의 트랙 정렬에 사용합니다.

전사는 로컬 whisper.cpp로 처리합니다. 인물명은 마이크 트랙에서 가져오므로 다른 출연자의 목소리가 같은 마이크에 녹음되면 그 대사도 해당 트랙에 표시될 수 있습니다. 전사 중에도 완료된 대사를 검색할 수 있습니다. 결과와 재생용 오디오는 `analysis_outputs/review/`에 저장됩니다. 이전 버전의 리뷰에서 처음으로 설정을 바꾸면 원본 WAV로 RMS 캐시를 한 번 준비합니다.

기본 게이트는 활동 임계값 0.20, 우세 차이 0.05, 최소 RMS −48 dBFS이며 RMS 하한은 활동 판정 후 적용합니다. 기존 리뷰 링크는 당시의 설정과 전사를 엽니다. 같은 범위를 새로 분석하거나 게이트의 기본값을 적용하면 저장된 RMS에서 현재 기본 설정의 구간을 엽니다.

새 Mac에서 전사를 설정할 때는 다국어 모델과 `whisper-cli`가 필요합니다.

```bash
brew install ffmpeg whisper-cpp
mkdir -p "$HOME/Library/Caches/APPA/whisper"
curl --fail --location 'https://huggingface.co/ggerganov/whisper.cpp/resolve/main/ggml-small-q5_1.bin' \
  -o "$HOME/Library/Caches/APPA/whisper/ggml-small-q5_1.bin"
```

실행 파일과 모델의 위치는 `APPA_WHISPER_CLI`와 `APPA_WHISPER_MODEL`로 지정할 수 있습니다. [whisper.cpp](https://github.com/ggml-org/whisper.cpp) · [다국어 모델](https://huggingface.co/ggerganov/whisper.cpp)

새 전사는 각 트랙의 활성 구간을 오디오 클립으로 잘라 Whisper에 전달합니다. 사이에 음소거가 있으면 서로 다른 입력으로 처리하고, 검색 결과에는 원래 타임라인 시각을 기록합니다. 무음 수준의 클립은 건너뛰며, whisper.cpp용 Silero VAD 모델이 설치되어 있으면 클립 안의 음성 활동도 검사합니다. 모델 위치는 `APPA_WHISPER_VAD_MODEL`로 지정할 수 있습니다.

이전에 전사한 리뷰는 로컬 화면에서 **활성 구간만 다시 전사**를 누르면 갱신됩니다. 작업 중에는 기존 대사를 계속 검색할 수 있고, 모든 트랙이 완료되면 새 결과가 표시됩니다. 실행 중인 읽기 전용 공유 서버는 재시작하면 새 결과를 엽니다. 기존 전사의 표시 범위만 음성 검출 결과에 맞추려면 같은 VAD 모델과 whisper.cpp의 `vad-speech-segments`를 준비한 뒤 `.venv/bin/python scripts/cache_review_speech_activity.py 리뷰ID`를 실행합니다.

### 완료된 리뷰 공유

프로젝트 루트에서 아래 명령을 실행합니다. `192.168.1.20`은 Mac의 현재 Wi-Fi 또는 이더넷 주소로, `리뷰ID`는 전사가 끝난 리뷰 주소의 `id=` 뒤에 있는 값으로 바꿉니다.

```bash
.venv/bin/python scripts/serve_web.py --host 192.168.1.20 --port 5177 --share-review 리뷰ID
```

같은 네트워크의 휴대폰이나 컴퓨터에서 `http://<Mac의 IP>:5177/`을 열면 해당 리뷰로 이동합니다. 트랙과 검색어로 대사를 좁히고 결과를 누르면 그 시점부터 재생됩니다. IP가 바뀌면 실행 명령과 접속 주소를 함께 바꿉니다. 서버를 종료하려면 실행한 터미널에서 `Ctrl+C`를 누릅니다.

## 단일 WAV RMS 분석

전체 WAV를 8kHz mono 스트림으로 디코딩하면서 200ms window, 100ms hop으로 RMS를 계산할 수 있습니다.

```bash
python scripts/analyze_single_wav_rms.py /absolute/path/to/input.wav \
  --output-dir analysis_outputs/rms/example
```

요약 JSON, 프레임/분 단위 CSV, 압축 NPZ와 RMS 분포 PNG가 생성됩니다. `analysis_outputs/`는 재생성 가능한 산출물이므로 Git에서 제외됩니다.

## Pro Tools RMS 게이트 적용

열린 Pro Tools 세션에서 모노 트랙을 선택하려면 범용 게이트 UI를 실행한 뒤 [Pro Tools RMS Gate](http://127.0.0.1:5178/)를 엽니다.

```bash
python scripts/serve_ptsl_gate.py
```

**Pro Tools 파일 인식 → RMS 추출 → 파라미터 적용 → Pro Tools 적용** 순서로 진행합니다. 마지막 단계는 `_APPA_GATE`가 붙은 결과 트랙을 만들거나 재사용하며, 같은 이름의 결과 트랙이 있으면 기존 클립을 교체합니다.

다음은 초기 4트랙 세션용 CLI입니다. 로컬에 해당 분석 자료를 준비한 후 실행합니다.

```bash
python scripts/build_rms_gate_plan.py
python scripts/apply_rms_gate_plan_to_protools.py
python scripts/apply_rms_gate_plan_to_protools.py --apply
```

두 번째 명령은 계획 JSON을 읽고 트랙별 음소거 구간 수를 출력합니다. 세 번째 명령은 Pro Tools에 연결하여 미리 준비한 `APPA_PTSL_ALL_01`~`04` 대상 트랙의 클립을 계획대로 교체하고 결과를 검증합니다.

## 현재 범위

APPA는 방송 납품용 완성 제품이 아니라 오디오 gate 판단과 에이전트 연동 가능성을 검증하기 위한 실험용 도구입니다. 자동 판단 결과는 원본을 훼손하지 않으며, 실제 편집 및 납품 전에는 오디오 감독의 청취 검수가 필요합니다.
