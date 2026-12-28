"""Installed games from every store, wherever they are on disk.

A scene is tied to a game by id ("steam:553850"), never by folder, and the folder is looked up
live from the store's own records. So moving a game to another drive doesn't break anything.
A game counts as running when the focused program is inside its folder (or is a known exe of it).
"""
from __future__ import annotations

import json
import logging
import os
import string
import threading
import time
import winreg
import xml.etree.ElementTree as ET
from pathlib import Path

from . import steam

log = logging.getLogger("m18.games")
CACHE_S = 60
_lock = threading.Lock()
_cache: dict = {"t": 0.0, "games": []}
_refreshing = threading.Event()
on_change: list = []  # called after a background rescan


def _norm(p: str) -> str:
    return os.path.normcase(os.path.normpath(p))


def _steam() -> list[dict]:
    return [{"id": f"steam:{g['appid']}", "name": g["name"], "path": g["install_path"], "exes": [],
             "last_played": g["last_played"], "playtime": g["playtime"], "store": "Steam", "image": f"steam:{g['appid']}",
             "launch": {"type": "url", "url": f"steam://rungameid/{g['appid']}"}} for g in steam.installed_games()]


def _epic() -> list[dict]:
    d = Path(os.environ.get("ProgramData", r"C:\ProgramData")) / "Epic/EpicGamesLauncher/Data/Manifests"
    out = []
    for f in d.glob("*.item"):
        try:
            m = json.loads(f.read_text("utf-8", "ignore"))
        except (OSError, ValueError):
            continue
        path, app = m.get("InstallLocation") or "", m.get("AppName")
        if not app or not os.path.isdir(path) or "games" not in (m.get("AppCategories") or ["games"]):
            continue
        exe = os.path.join(path, m.get("LaunchExecutable") or "")
        out.append({"id": f"epic:{app}", "name": m.get("DisplayName") or app, "path": path,
                    "exes": [os.path.basename(exe).lower()] if exe.lower().endswith(".exe") else [],
                    "store": "Epic", "icon": f"exe:{exe}",
                    "launch": {"type": "url",
                               "url": f"com.epicgames.launcher://apps/{app}?action=launch&silent=true"}})
    return out


def _gog() -> list[dict]:
    out = []
    try:
        base = winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\GOG.com\Games")
    except OSError:
        return out
    with base:
        for i in range(winreg.QueryInfoKey(base)[0]):
            gid = winreg.EnumKey(base, i)
            try:
                with winreg.OpenKey(base, gid) as k:
                    v = {n: winreg.QueryValueEx(k, n)[0] for n in ("gameName", "path", "exe")}
            except OSError:
                continue
            if os.path.isfile(v["exe"]):
                out.append({"id": f"gog:{gid}", "name": v["gameName"], "path": v["path"],
                            "exes": [os.path.basename(v["exe"]).lower()], "store": "GOG", "icon": f"exe:{v['exe']}",
                            "launch": {"type": "launch", "path": v["exe"], "focus_if_running": True}})
    return out


def _xbox() -> list[dict]:
    """Xbox app / Game Pass: each drive with games has a .GamingRoot file naming its games folder."""
    out = []
    for letter in string.ascii_uppercase:
        marker = Path(f"{letter}:/.GamingRoot")
        try:
            raw = marker.read_bytes()
        except OSError:
            continue
        for folder in raw[8:].decode("utf-16-le", "ignore").split("\0"):
            root = Path(f"{letter}:/") / folder.strip("\\/ ")
            if not folder.strip() or not root.is_dir():
                continue
            for cfg in root.glob("*/Content/MicrosoftGame.config"):
                try:
                    x = ET.parse(cfg).getroot()
                    exes = [os.path.basename(e.get("Name", "")).lower() for e in x.iter("Executable") if e.get("Name")]
                    vis = next(x.iter("ShellVisuals"), None)
                    name = (vis.get("DefaultDisplayName") if vis is not None else "") or cfg.parts[-3]
                    if name.startswith("ms-resource"):
                        name = cfg.parts[-3]
                    helper = cfg.parent / "gamelaunchhelper.exe"
                    exe = cfg.parent / (exes[0] if exes else "")
                    out.append({"id": f"xbox:{cfg.parts[-3]}", "name": name, "path": str(cfg.parent), "exes": exes,
                                "store": "Xbox", "icon": f"exe:{exe}",
                                "launch": {"type": "launch", "path": str(helper if helper.exists() else exe)}})
                except (ET.ParseError, OSError):
                    continue
    return out


def installed(refresh: bool = False) -> list[dict]:
    """Every installed game, most recently played first. Cached for a minute."""
    with _lock:
        if refresh or time.time() - _cache["t"] > CACHE_S:
            out = []
            for fn in (_steam, _epic, _gog, _xbox):
                try:
                    out += fn()
                except Exception:  # one broken store must not hide the others
                    log.exception("%s", fn.__name__)
            for g in out:
                # Windows reports a running program's real path, so follow junctions/symlinks too
                g["_dirs"] = {_norm(g["path"]) + os.sep, _norm(os.path.realpath(g["path"])) + os.sep}
            out.sort(key=lambda g: (-g.get("last_played", 0), g["name"].lower()))
            _cache.update(t=time.time(), games=out)
        return _cache["games"]


def cached() -> list[dict]:
    """The last known list, without touching a disk (a sleeping drive can take seconds to answer).
    When that list is old, a rescan runs in the background and `on_change` is called after it."""
    if time.time() - _cache["t"] > CACHE_S and not _refreshing.is_set():
        _refreshing.set()

        def work():
            try:
                installed(refresh=True)
                for fn in list(on_change):
                    fn()
            finally:
                _refreshing.clear()
        threading.Thread(target=work, name="m18-games", daemon=True).start()
    return _cache["games"]


def get(gid: str) -> dict | None:
    return next((g for g in installed() if g["id"] == gid), None)


def game_for(exe: str, path: str) -> str | None:
    """Id of the game that a running program belongs to."""
    p = _norm(path) if path else ""
    games = cached()
    hits = [(max(len(d) for d in g["_dirs"]), g["id"]) for g in games
            if p and any(p.startswith(d) for d in g["_dirs"])]
    if hits:
        return max(hits)[1]
    return next((g["id"] for g in games if exe and exe in g["exes"]), None)


def public(g: dict) -> dict:
    return {k: v for k, v in g.items() if not k.startswith("_")}
