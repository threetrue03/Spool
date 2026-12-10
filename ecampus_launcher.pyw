import ctypes
import os
from pathlib import Path
import shutil
import subprocess
import sys


def main():
    directory = Path(__file__).resolve().parent
    interpreter = shutil.which('pythonw.exe')
    if not interpreter:
        installs = Path(os.environ['LOCALAPPDATA']) / 'Programs' / 'Python'
        interpreter = next((path for path in sorted(installs.glob('Python*/pythonw.exe'), reverse=True)), None)
    if not interpreter:
        raise RuntimeError('전사에 사용하는 Windows Python 환경을 찾을 수 없습니다.')
    environment = os.environ.copy()
    if getattr(sys, 'frozen', False):
        # An external Python must use its own Windows libraries.
        ctypes.windll.kernel32.SetDllDirectoryW(None)
        environment.pop('_PYI_APPLICATION_HOME_DIR', None)
    with subprocess.Popen([str(interpreter), '-B', str(directory / 'ecampus_gui.pyw')], env=environment) as app:
        return app.wait()


if __name__ == '__main__':
    try:
        sys.exit(main())
    except (OSError, RuntimeError) as error:
        ctypes.windll.user32.MessageBoxW(None, str(error), 'Spool', 0x10)
        sys.exit(1)
