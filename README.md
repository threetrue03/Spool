# Spool

Spool은 건국대 e캠퍼스 강의와 내 영상·녹음을 검색할 수 있는 전사문으로 바꾸는 Windows 앱입니다.

- 수업과 차시별로 전사문을 모아 보고, 원하는 부분을 검색할 수 있습니다.
- Markdown, TXT, SRT, VTT로 저장하거나 수업 전체를 ZIP으로 내보낼 수 있습니다.
- 다운로드한 Whisper 모델로 내 PC에서 전사합니다.

## 설치

1. [Spool.exe 다운로드](https://github.com/threetrue03/Spool/raw/refs/heads/main/Spool.exe)
2. Python과 Microsoft Edge WebView2 Runtime을 준비합니다. FFmpeg의 `ffmpeg`와 `ffprobe`를 PATH에 추가합니다. e캠퍼스 연동에만 Google Chrome이 필요합니다.
3. PowerShell에서 Spool이 사용할 Python에 필요한 패키지를 설치합니다.

   ```powershell
   python -m pip install pywebview websocket-client openai-whisper
   ```

4. `Spool.exe`를 실행하고 설정에서 Whisper 모델을 설치합니다. 기본 모델은 `base`입니다.

## 사용 방법

- **건국대 e캠퍼스** — 앱에서 e캠퍼스를 열고 Chrome에서 로그인합니다. 수업 홈의 작은 **1주** 버튼을 눌러 차시를 확인한 후, 앱에서 **강의 목록 불러오기**를 누릅니다. 숭실대 LMS 연동은 구현 예정입니다.
- **로컬 파일** — **로컬 파일 추가**로 영상이나 오디오를 불러옵니다.
- **전사와 내보내기** — 차시를 선택하고 **전사 시작**을 누릅니다. 완료되면 사이드바에서 전사문을 열 수 있습니다. 수업 단위로 저장하려면 수업 옆 **⋯ → ZIP 내보내기**를 선택합니다.

## 소스에서 실행

Windows에서 위 의존성을 설치한 뒤 저장소의 루트에서 실행합니다.

```powershell
python ecampus_gui.pyw
```

앱 설치 전에 화면을 둘러보려면 [랜딩페이지 파일](./index.html)을 브라우저에서 엽니다.
