import ctypes
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import monotonic, sleep
import winreg


ROOT = Path(__file__).resolve().parent
# External Python searches the script directory or working directory before its own modules.
APP_ROOT = ROOT / 'app' if getattr(sys, 'frozen', False) else ROOT
LOCAL = Path(os.environ.get('LOCALAPPDATA') or Path.home())
SETUP_DIR = LOCAL / 'Spool'
RUNTIME = SETUP_DIR / 'runtime'
PYTHON = RUNTIME / 'Scripts' / 'python.exe'
LOG = SETUP_DIR / 'launcher.log'
PACKAGES = ('pywebview>=6', 'websocket-client', 'openai-whisper')
COMPONENTS = ('Python', '앱 구성 요소', 'FFmpeg', 'WebView2')
WEBVIEW_KEY = r'SOFTWARE\Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}'
MODEL_PROGRAM = '''
import json
import sys
from ecampus_transcript import download_model

download_model(sys.argv[1], lambda received, total: print(json.dumps([received, total])))
'''


def registry_value(hive, path, name, access=0):
    try:
        with winreg.OpenKey(hive, path, access=winreg.KEY_READ | access) as key:
            return winreg.QueryValueEx(key, name)[0]
    except OSError:
        return ''


def environment():
    env = os.environ.copy()
    for key in ('PYTHONHOME', 'PYTHONPATH', '_PYI_APPLICATION_HOME_DIR'):
        env.pop(key, None)
    paths = [env.get('PATH', ''),
             registry_value(winreg.HKEY_LOCAL_MACHINE,
                            r'SYSTEM\CurrentControlSet\Control\Session Manager\Environment', 'Path'),
             registry_value(winreg.HKEY_CURRENT_USER, 'Environment', 'Path'),
             str(LOCAL / 'Microsoft/WinGet/Links'),
             str(Path(os.environ.get('ProgramFiles', r'C:\Program Files')) / 'WinGet/Links'),
             str(LOCAL / 'Microsoft/WindowsApps')]
    env['PATH'] = os.pathsep.join(dict.fromkeys(os.path.expandvars(path) for path in paths if path))
    return env


def start(args, **kwargs):
    frozen_dir = getattr(sys, '_MEIPASS', None)
    if frozen_dir:
        # External Python and Winget need their own Windows DLLs.
        ctypes.windll.kernel32.SetDllDirectoryW(None)
    try:
        return subprocess.Popen([str(arg) for arg in args], cwd=APP_ROOT, env=environment(),
                                stdin=subprocess.DEVNULL, creationflags=subprocess.CREATE_NO_WINDOW, **kwargs)
    finally:
        if frozen_dir:
            ctypes.windll.kernel32.SetDllDirectoryW(frozen_dir)


def check_python(python, code):
    try:
        with start([python, '-I', '-c', code], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) as child:
            try:
                return child.wait(timeout=6) == 0
            except subprocess.TimeoutExpired:
                child.kill()
    except OSError:
        pass
    return False


def find_python():
    path_python = shutil.which('python.exe', path=environment()['PATH'])
    candidates = []
    if not getattr(sys, 'frozen', False):
        candidates.append(Path(sys.executable).with_name('python.exe'))
    if path_python and Path(path_python).parent.name.casefold() != 'windowsapps':
        candidates.append(Path(path_python))
    for directory, pattern in ((LOCAL / 'Python', 'pythoncore-*/python.exe'),
                               (LOCAL / 'Programs/Python', 'Python*/python.exe')):
        candidates.extend(sorted(directory.glob(pattern), reverse=True))
    for version in ('3.14', '3.13', '3.12', '3.11'):
        key = fr'SOFTWARE\Python\PythonCore\{version}\InstallPath'
        for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
            path = registry_value(hive, key, 'ExecutablePath', winreg.KEY_WOW64_64KEY)
            if path:
                candidates.append(Path(path))
    code = 'import sys, venv; sys.exit(not ((3, 11) <= sys.version_info[:2] <= (3, 14)))'
    return next((path for path in dict.fromkeys(candidates) if check_python(path, code)), None)


def inspect():
    ready = check_python(PYTHON, 'import websocket, webview, importlib.util; '
                         'assert importlib.util.find_spec("whisper")')
    python = PYTHON if ready else find_python()
    path = environment()['PATH']
    ffmpeg = all(shutil.which(name, path=path) for name in ('ffmpeg.exe', 'ffprobe.exe'))
    webview = any(registry_value(hive, WEBVIEW_KEY, 'pv', view) not in ('', '0.0.0.0')
                  for hive, view in ((winreg.HKEY_LOCAL_MACHINE, winreg.KEY_WOW64_32KEY),
                                     (winreg.HKEY_CURRENT_USER, 0)))
    return python, dict(zip(COMPONENTS, (bool(python), ready, ffmpeg, webview)))


def logged(args, name):
    with LOG.open('ab') as log:
        log.write(f'\n[{name}]\n'.encode('utf-8'))
        log.flush()
        with start(args, stdout=log, stderr=subprocess.STDOUT) as child:
            if child.wait():
                raise RuntimeError(f'{name}에 실패했습니다. 로그에서 원인을 확인하고 다시 시도하세요.')


def winget(package, name):
    executable = shutil.which('winget.exe', path=environment()['PATH'])
    if not executable:
        raise RuntimeError(f'{name}에 필요한 Windows 앱 설치 관리자(winget)를 찾을 수 없습니다.')
    logged([executable, 'install', '--id', package, '--exact', '--source', 'winget', '--silent',
            '--accept-source-agreements', '--accept-package-agreements', '--disable-interactivity'], name)


def install(report):
    SETUP_DIR.mkdir(parents=True, exist_ok=True)
    python, status = inspect()
    if not python:
        report('Python 설치 중')
        winget('Python.Python.3.13', 'Python 설치')
        python = find_python()
        if not python:
            raise RuntimeError('설치한 Python을 찾을 수 없습니다. 런처를 다시 열어 주세요.')
    if not status['FFmpeg']:
        report('FFmpeg 설치 중')
        winget('Gyan.FFmpeg', 'FFmpeg 설치')
    if not status['WebView2']:
        report('Microsoft Edge WebView2 설치 중')
        winget('Microsoft.EdgeWebView2Runtime', 'WebView2 설치')
    if not status['앱 구성 요소']:
        report('앱 구성 요소 다운로드 및 설치 중')
        if not check_python(PYTHON, 'import pip'):
            logged([python, '-I', '-m', 'venv', RUNTIME], 'Spool 전용 Python 환경 만들기')
        logged([PYTHON, '-I', '-m', 'pip', 'install', '--disable-pip-version-check', *PACKAGES], '앱 구성 요소 설치')
    _, status = inspect()
    if missing := [name for name, ready in status.items() if not ready]:
        raise RuntimeError(f'{", ".join(missing)} 설치를 확인할 수 없습니다. 다시 확인해 주세요.')
    return status


def download(name, report):
    with LOG.open('ab') as log:
        with start([PYTHON, '-B', '-u', '-c', MODEL_PROGRAM, name], stdout=subprocess.PIPE,
                   stderr=log, text=True, encoding='utf-8') as child:
            for line in child.stdout:
                received, total = json.loads(line)
                report(received, total)
            if child.wait():
                raise RuntimeError('모델을 받지 못했습니다. 네트워크 연결을 확인하고 다시 시도하세요.')


def open_app(on_ready):
    with TemporaryDirectory(prefix='spool-start-') as directory, LOG.open('ab') as log:
        ready = Path(directory) / 'ready'
        with start([PYTHON, '-B', APP_ROOT / 'ecampus_gui.pyw', '--launcher-ready', ready],
                   stdout=log, stderr=subprocess.STDOUT) as child:
            deadline = monotonic() + 45
            while not ready.is_file():
                if child.poll() is not None:
                    raise RuntimeError('Spool 창을 열지 못했습니다. 실행 로그를 확인해 주세요.')
                if monotonic() >= deadline:
                    child.terminate()
                    raise RuntimeError('Spool 창을 여는 시간이 초과되었습니다. 다시 시도해 주세요.')
                sleep(.15)
            on_ready()
            # One-file bundles keep the app's assets in their extraction directory until exit.
            child.wait()
