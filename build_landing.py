from pathlib import Path
from shutil import copyfile


root = Path(__file__).resolve().parent
output = root / "dist"
assets = (
    "index.html",
    "spool-logo.ico",
    "spool-logo.png",
    "spool-reel.webp",
    "konkuk-logo.png",
    "soongsil-logo.svg",
    "Spool.exe",
)

if __name__ == "__main__":
    output.mkdir(exist_ok=True)
    for asset in assets:
        copyfile(root / asset, output / asset)
