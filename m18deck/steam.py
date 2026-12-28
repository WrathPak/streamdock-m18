"""Installed Steam games, in every Steam library on every drive."""
from __future__ import annotations

import re
import winreg
from functools import lru_cache
from pathlib import Path

SKIP = {"228980"}  # Steamworks Common Redistributables
NOT_GAMES = re.compile(r"^(Proton |Steam Linux Runtime|Steamworks |Ubisoft Connect)", re.I)


@lru_cache(maxsize=1)
def root() -> Path:
    """Steam's own folder, wherever it was installed (from the registry)."""
    for hive, key, name in ((winreg.HKEY_CURRENT_USER, r"Software\Valve\Steam", "SteamPath"),
                            (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Valve\Steam", "InstallPath")):
        try:
            with winreg.OpenKey(hive, key) as k:
                p = Path(winreg.QueryValueEx(k, name)[0])
            if p.is_dir():
                return p
        except OSError:
            pass
    return Path(r"C:\Program Files (x86)\Steam")


def _vdf_values(text: str, key: str) -> list[str]:
    return [m.replace("\\\\", "\\") for m in re.findall(rf'"{key}"\s+"([^"]*)"', text)]


def library_paths() -> list[Path]:
    """Every library folder Steam knows about; unplugged drives are skipped."""
    out = [root()]
    f = root() / "steamapps" / "libraryfolders.vdf"
    try:
        out += [Path(p) for p in _vdf_values(f.read_text("utf-8", "ignore"), "path")]
    except OSError:
        pass
    seen, libs = set(), []
    for p in out:
        k = str(p).replace("/", "\\").rstrip("\\").lower()
        try:
            if k not in seen and (p / "steamapps").is_dir():
                libs.append(p)
        except OSError:
            pass
        seen.add(k)
    return libs


def _vdf(text: str) -> dict:
    """Steam's nested "key" "value" / "key" { } format. Keys are lowercased (their case varies)."""
    out: dict = {}
    stack, key = [out], None
    for s, brace in re.findall(r'"((?:[^"\\]|\\.)*)"|([{}])', text):
        if brace == "{":
            stack.append(stack[-1].setdefault(key or "", {}))
            key = None
        elif brace == "}":
            if len(stack) > 1:
                stack.pop()
            key = None
        elif key is None:
            key = s.lower()
        else:
            stack[-1][key], key = s, None
    return out


def playtimes() -> dict[str, int]:
    """Minutes played per appid, for the account used most recently on this PC."""
    try:
        files = sorted((root() / "userdata").glob("*/config/localconfig.vdf"), key=lambda f: -f.stat().st_mtime)
        d = _vdf(files[0].read_text("utf-8", "replace")) if files else {}
        for k in ("userlocalconfigstore", "software", "valve", "steam", "apps"):
            d = d.get(k, {})
        return {a: int(v["playtime"]) for a, v in d.items() if isinstance(v, dict) and str(v.get("playtime", "")).isdigit()}
    except (OSError, AttributeError):
        return {}


def installed_games() -> list[dict]:
    games, played = {}, playtimes()
    for lib in library_paths():
        for acf in (lib / "steamapps").glob("appmanifest_*.acf"):
            try:
                t = acf.read_text("utf-8", "ignore")
            except OSError:
                continue
            appid = (_vdf_values(t, "appid") or [""])[0]
            name = (_vdf_values(t, "name") or [""])[0].strip()
            installdir = (_vdf_values(t, "installdir") or [""])[0]
            last = int((_vdf_values(t, "LastPlayed") or ["0"])[0] or 0)
            path = lib / "steamapps" / "common" / installdir
            if appid in SKIP or not name or NOT_GAMES.match(name) or not path.is_dir():
                continue
            games[appid] = {"appid": appid, "name": name, "last_played": last, "playtime": played.get(appid, 0), "install_path": str(path)}
    return sorted(games.values(), key=lambda g: -g["last_played"])


def guess_exes(install_path: str, limit: int = 3) -> list[str]:
    """Largest .exe files in a game folder (a decent guess for app-scene binding)."""
    p = Path(install_path)
    if not p.exists():
        return []
    skip = re.compile(r"(unins|crash|redist|setup|vc_?redist|dxsetup|launcher_helper|ue4prereq|easyanticheat)", re.I)
    exes = [e for e in p.rglob("*.exe") if not skip.search(e.name)]
    exes.sort(key=lambda e: -e.stat().st_size)
    return [e.name.lower() for e in exes[:limit]]
