# Spool

Spool은 건국대 e캠퍼스·숭실대 LMS 강의와 내 영상·녹음을 검색할 수 있는 전사문으로 바꾸는 Windows 앱입니다.

- 수업과 차시별로 전사문을 모아 보고, 원하는 부분을 검색할 수 있습니다.
- Markdown, TXT, SRT, VTT로 저장하거나 수업 전체를 ZIP으로 내보낼 수 있습니다.
- 다운로드한 Whisper 모델로 내 PC에서 전사합니다.

## 설치

1. [Spool.exe 다운로드](https://github.com/threetrue03/Spool/raw/refs/heads/main/Spool.exe)
2. `Spool.exe`를 실행합니다. 런처에 **필수 구성 설치**가 표시되면 버튼을 눌러 부족한 구성 요소를 설치합니다. Python 패키지는 Spool 전용 환경에 설치됩니다. Python, FFmpeg, WebView2 설치가 필요한 경우 Windows 앱 설치 관리자(winget)를 사용합니다.
3. 첫 전사를 시작하기 전에 런처에서 **모델 받기**로 기본 Whisper `base` 모델을 설치합니다. **Spool 열기**를 먼저 누른 경우 앱 설정에서 모델을 설치할 수 있습니다.

건국대 e캠퍼스에서 가져오려면 Google Chrome이 필요합니다. 설치에 실패하면 런처에서 **다시 시도**하거나 **로그 열기**로 오류를 확인할 수 있습니다.

## 사용 방법

- **건국대 e캠퍼스** — 앱에서 e캠퍼스를 열고 Chrome에서 로그인합니다. 수업 홈의 작은 **1주** 버튼을 눌러 차시를 확인한 후, 앱에서 **강의 목록 불러오기**를 누릅니다.
- **숭실대 LMS** — 앱에서 숭실대학교를 선택하고 **숭실대 LMS 열기**를 누릅니다. Spool이 연 Chrome에서 **통합 로그인 → 마이페이지 → 과목 홈 바로가기 → 주차학습**으로 이동합니다. 앱에서 **주차학습 목록 불러오기 → 저장 및 전사 시작**을 누르면 PDF, PPT, PPTX 원본과 온라인강의 전사문이 각각 과목의 `01주차`, `02주차` 폴더에 저장됩니다. 수업을 ZIP으로 내보낼 때도 주차 폴더가 유지됩니다.
- **로컬 파일** — **로컬 파일 추가**로 영상이나 오디오를 불러옵니다.
- **전사와 내보내기** — 차시를 선택하고 **전사 시작**을 누릅니다. 완료되면 사이드바에서 전사문을 열 수 있습니다. 수업 단위로 저장하려면 수업 옆 **⋯ → ZIP 내보내기**를 선택합니다.
- **삭제** — 작업 대기열에서 **삭제 선택 → 선택 항목 삭제**로 원하는 항목을 지우거나, 수업 옆 **⋯ → 폴더 삭제**에서 수업 전체 또는 숭실대 주차 폴더를 지울 수 있습니다. 저장된 결과는 Windows 휴지통으로 이동합니다.

## 소스에서 실행

Windows에서 런처를 실행하려면 저장소 루트에서 `python ecampus_launcher.pyw`를 실행합니다. 앱을 직접 실행하려면 FFmpeg, WebView2, Python 패키지를 준비합니다.

```powershell
python -m pip install "pywebview>=6" websocket-client openai-whisper
python ecampus_gui.pyw
```

Windows에서 배포용 `Spool.exe`를 다시 빌드하려면 `python -m pip install pyinstaller` 후 `python build_launcher.py`를 실행합니다.

앱 설치 전에 화면을 둘러보려면 [랜딩페이지 파일](./index.html)을 브라우저에서 엽니다.
