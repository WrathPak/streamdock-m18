"""Builds dist/M18 Deck Setup.exe, the one file to give someone who isn't technical.

    python tools/build_app.py

Uses its own Python environment in build/venv. Only m18deck/ and run.pyw go in, never data/
(your screens, settings and tokens), and the result is searched for personal text to be sure.
"""
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BUILD, DIST = ROOT / "build", ROOT / "dist"
VENV = BUILD / "venv"
PY = VENV / "Scripts" / "python.exe"
NAME = "M18 Deck"


def run(*a):
    subprocess.run([str(x) for x in a], check=True, cwd=ROOT)


def art():
    sys.path.insert(0, str(ROOT))
    from PIL import Image, ImageDraw, ImageFont
    big = Image.new("RGBA", (1024, 1024), (0, 0, 0, 0))
    d = ImageDraw.Draw(big)
    d.rounded_rectangle((32, 112, 992, 912), 190, fill="#0d0e10", outline="#4b515c", width=22)
    for r in range(2):
        for c in range(3):
            x, y = 152 + c * 252, 242 + r * 280
            d.rounded_rectangle((x, y, x + 216, y + 250), 52, fill="#4ade80" if (r, c) == (1, 2) else "#f2f3f5")
    big.save(BUILD / "icon.ico", sizes=[(s, s) for s in (16, 24, 32, 48, 64, 128, 256)])
    sp = Image.new("RGB", (440, 150), "#17191d")
    sp.paste(im := big.resize((96, 96), Image.LANCZOS), (24, 27), im)
    d = ImageDraw.Draw(sp)
    fonts = os.path.join(os.environ["WINDIR"], "Fonts")
    d.text((144, 44), "Setting up M18 Deck", font=ImageFont.truetype(fonts + "/segoeuib.ttf", 24), fill="#f2f3f5")
    d.text((144, 80), "This takes a few seconds.", font=ImageFont.truetype(fonts + "/segoeui.ttf", 17), fill="#a3a9b4")
    sp.save(BUILD / "splash.png")


def check_private(folder: Path):
    user = re.escape(Path.home().name.encode())
    words = ROOT / "tools" / "private_words.txt"  # optional, one per line, git-ignored
    bad = [re.compile(rb"Users[\\/]+" + user, re.I)]
    bad += [re.compile(re.escape(w.encode()), re.I) for w in (words.read_text("utf-8").split() if words.exists() else [])]
    hits = [f"{f.relative_to(folder)}: {p.pattern!r}" for f in folder.rglob("*") if f.is_file()
            for p in bad if p.search(f.read_bytes())]
    hits += [str(f) for f in folder.rglob("*") if f.name in ("ha_token.txt", "secrets")]
    if hits:
        sys.exit("Personal text found in the build, stopping:\n  " + "\n  ".join(hits))


def main():
    BUILD.mkdir(exist_ok=True)
    if not PY.exists():
        run(sys.executable, "-m", "venv", VENV)
    run(PY, "-m", "pip", "install", "-q", "--disable-pip-version-check", "-r", "requirements.txt", "pyinstaller")
    art()
    shutil.rmtree(DIST, ignore_errors=True)
    common = [PY, "-m", "PyInstaller", "--noconfirm", "--log-level", "WARN", "--windowed", "--paths", ROOT,
              "--specpath", BUILD, "--workpath", BUILD / "work", "--icon", BUILD / "icon.ico"]
    run(*common, "--onedir", "--name", NAME, "--distpath", BUILD / "app",
        "--add-data", f"{ROOT / 'm18deck/static'}{os.pathsep}m18deck/static",
        "--add-data", f"{ROOT / 'm18deck/presets'}{os.pathsep}m18deck/presets",
        "--collect-submodules", "winrt", "--collect-submodules", "m18deck", "--collect-submodules", "uvicorn",
        "--hidden-import", "pystray._win32", ROOT / "run.pyw")
    check_private(BUILD / "app" / NAME)
    run(*common, "--onefile", "--name", f"{NAME} Setup", "--distpath", DIST, "--splash", BUILD / "splash.png",
        "--add-data", f"{BUILD / 'app' / NAME}{os.pathsep}app", ROOT / "tools/installer.py")
    f = DIST / f"{NAME} Setup.exe"
    print(f"\nBuilt {f} ({f.stat().st_size / 1e6:.0f} MB)")


if __name__ == "__main__":
    main()
