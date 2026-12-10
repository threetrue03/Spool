# Spool

Spool은 건국대 e캠퍼스 강의와 내 영상·녹음을 검색할 수 있는 전사문으로 바꾸는 Windows 앱입니다. 수업과 차시별로 전사문을 정리하고, 수업 전체를 ZIP으로 내보낼 수 있습니다.

## 설치

1. Windows에서 저장소의 [Spool.exe](./Spool.exe)를 열고 **Download raw file**로 내려받습니다.
2. Python, Microsoft Edge WebView2 Runtime, FFmpeg를 준비합니다. `pythonw.exe`를 사용할 수 있어야 하고 `ffmpeg`와 `ffprobe`는 PATH에 있어야 합니다. 건국대 e캠퍼스 강의를 불러오려면 Google Chrome도 필요합니다.
3. 실행 파일이 사용할 Python 환경에 의존성을 설치합니다.

   ```powershell
   python -m pip install pywebview websocket-client openai-whisper
   ```

4. `Spool.exe`를 실행합니다. 설정에서 Whisper 모델을 선택하고 필요한 모델을 내려받습니다. 기본 모델은 `base`이며 `tiny`, `small`, `medium`도 선택할 수 있습니다.

## 사용 방법

- **건국대 e캠퍼스** — 앱에서 e캠퍼스를 열고 Chrome에서 로그인합니다. 수업 홈의 작은 **1주** 버튼을 눌러 차시를 확인한 후, 앱에서 **강의 목록 불러오기**를 누릅니다. 숭실대 LMS 연동은 구현 예정입니다.
- **로컬 파일** — 영상이나 오디오를 추가한 뒤 전사할 항목을 선택합니다.
- **전사문** — Markdown, TXT, SRT, VTT로 저장할 수 있습니다. 사이드바에서 차시를 열거나 수업의 **⋯ → ZIP 내보내기**를 선택합니다.

Whisper 전사는 PC에서 실행합니다. 수업 목록과 앱 설정은 Windows 사용자 폴더의 `%LOCALAPPDATA%\LectureTranscripts\courses.json`에 저장됩니다.

## 소스에서 실행

Windows에서 위 의존성을 설치한 뒤 저장소의 루트에서 실행합니다.

```powershell
python ecampus_gui.pyw
```

- `ecampus_gui.pyw`와 `ecampus_gui.html`은 데스크톱 앱과 화면입니다.
- `ecampus_audio.py`와 `ecampus_guide.js`는 e캠퍼스 연결과 브라우저 안내를 담당합니다.
- `ecampus_transcript.py`와 `ecampus_courses.py`는 로컬 전사, 수업 목록, 내보내기를 담당합니다.
- `index.html`은 Spool 랜딩페이지입니다. 브라우저에서 직접 열 수 있습니다.

## Cloudflare Pages

Cloudflare Pages 프로젝트를 만들고 GitHub 저장소 `threetrue03/Spool`을 연결합니다. 아래 설정으로 랜딩페이지와 Windows 다운로드 파일을 배포할 수 있습니다.

| 항목 | 값 |
| --- | --- |
| Production branch | `main` |
| Framework preset | None |
| Build command | `python build_landing.py` |
| Build output directory | `dist` |
| Root directory | 저장소 루트 |

로컬에서도 같은 명령으로 `dist/`를 만들 수 있습니다. [Cloudflare Pages 빌드 설정](https://developers.cloudflare.com/pages/configuration/build-configuration/)
