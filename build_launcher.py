from pathlib import Path
import subprocess
import sys
from tkinter import Tcl


ROOT = Path(__file__).resolve().parent
BUILD = ROOT / 'build'
APP_ASSETS = (
    'ecampus_gui.pyw', 'ecampus_gui.html', 'ecampus_audio.py', 'ecampus_courses.py',
    'ecampus_transcript.py', 'ecampus_soongsil.py', 'ecampus_delete.py', 'ecampus_guide.js',
    'spool-logo.ico', 'spool-logo.png', 'konkuk-logo.png', 'soongsil-logo.svg',
)
LAUNCHER_ASSETS = ('spool-launcher-reel.png', 'spool-logo.ico')


if __name__ == '__main__':
    Tcl()  # Fail before packaging if Python's Tcl/Tk installation cannot be bundled.
    output = BUILD / 'launcher'
    args = [sys.executable, '-m', 'PyInstaller', '--onefile', '--windowed', '--noconfirm', '--name', 'Spool',
            '--icon', str(ROOT / 'spool-logo.ico'), '--specpath', str(BUILD), '--workpath', str(BUILD / 'pyinstaller'),
            '--distpath', str(output)]
    for module in ('numpy', 'torch', 'whisper'):
        args.extend(['--exclude-module', module])
    for asset in APP_ASSETS:
        args.extend(['--add-data', f'{ROOT / asset}:app'])
    for asset in LAUNCHER_ASSETS:
        args.extend(['--add-data', f'{ROOT / asset}:.'])
    subprocess.run([*args, str(ROOT / 'ecampus_launcher.pyw')], cwd=ROOT, check=True)
    (output / 'Spool.exe').replace(ROOT / 'Spool.exe')
