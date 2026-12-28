"""Entry point of "M18 Deck Setup.exe" (built by build_app.py): installs or updates, then opens the app."""
import ctypes
import sys
import traceback
from pathlib import Path

from m18deck import setup

try:
    src = Path(sys._MEIPASS) / "app"
    if "--extract-to" in sys.argv:  # for testing the build: only copy the files
        setup.copy_files(src, Path(sys.argv[sys.argv.index("--extract-to") + 1]))
    else:
        setup.install(src)
except Exception as e:
    traceback.print_exc()
    ctypes.windll.user32.MessageBoxW(None, f"M18 Deck couldn't be installed.\n\n{e}", "M18 Deck", 0x10)
    sys.exit(1)
