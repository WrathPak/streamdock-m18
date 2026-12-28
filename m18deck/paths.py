"""Where things live. Program files are read-only; everything the user changes is under DATA.

DATA: $M18DECK_DATA if set, %LOCALAPPDATA%\\M18 Deck for the packaged app, else ./data.
"""
import os
import sys
from pathlib import Path

FROZEN = bool(getattr(sys, "frozen", False))
PKG = Path(__file__).resolve().parent
ROOT = PKG.parent
if os.environ.get("M18DECK_DATA"):
    DATA = Path(os.environ["M18DECK_DATA"]).resolve()
elif FROZEN:
    DATA = Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "M18 Deck"
else:
    DATA = ROOT / "data"
SCENES = DATA / "scenes"
IMAGES = DATA / "images"
CACHE = DATA / "cache"
LOGS = DATA / "logs"
SETTINGS = DATA / "settings.json"
STATIC = PKG / "static"
PRESETS = PKG / "presets"  # ready-made screens shipped with the app
PRESET_IMAGES = PRESETS / "images"

for p in (DATA, SCENES, IMAGES, CACHE, LOGS):
    p.mkdir(parents=True, exist_ok=True)
