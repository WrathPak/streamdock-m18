"""Scenes (one JSON file each in data/scenes) and settings (data/settings.json).

Files are the source of truth: edit them by hand, via the web UI, or via the API.
The store hot-reloads when a file's mtime changes.
"""
from __future__ import annotations

import copy
import json
import logging
import re
import threading
from pathlib import Path

from . import paths

log = logging.getLogger("m18.store")

POSITIONS = [f"r{r}c{c}" for r in range(3) for c in range(5)]
ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")

DEFAULT_SETTINGS = {
    "brightness": 60,
    "web": {"host": "127.0.0.1", "port": 5560},
    "home_scene": "home",
    "mode": "advanced",  # which editor opens at /: "simple" (static/easy.html) or "advanced"
    "home_scenes": ["home"],  # middle button cycles these while on one of them
    "thresholds_file": "",
    "base_scenes": ["home", "media", "games"],
    "home_assistant": {"url": ""},
    "weather": {"place": "", "lat": None, "lon": None, "unit": "F"},  # used instead of HA once a city is set
    # log "" = find the game's folder automatically; league "" = current softcore league
    "poe2": {"log": "", "league": ""},
    "led": {"brightness": 15, "color": "#38bdf8"},
    "auto_switch": True,
    "ignore_apps": ["explorer.exe", "searchhost.exe", "startmenuexperiencehost.exe",
                    "shellexperiencehost.exe", "lockapp.exe", "textinputhost.exe",
                    "pythonw.exe", "python.exe", "applicationframehost.exe", "m18 deck.exe"],
    "aux": {
        "left": {"label": "« Scene", "press": {"type": "base_prev"}},
        "middle": {"label": "Home", "press": {"type": "home"},
                   "hold": {"type": "toggle_auto"}},
        "right": {"label": "Scene »", "press": {"type": "base_next"}},
    },
    "hold_ms": 500,
    "idle": {"after_min": 30, "brightness": 50},  # dim screens after this long with no presses (0 = never)
    "app_return_s": 20,  # back to the game's (or app's) screen after this long with no presses (0 = never)
    "check_updates": True,  # look on GitHub for a newer version and show a notice
    "press_feedback": True,
}


def _deep_merge(base: dict, over: dict) -> dict:
    out = copy.deepcopy(base)
    for k, v in (over or {}).items():
        out[k] = _deep_merge(out[k], v) if isinstance(v, dict) and isinstance(out.get(k), dict) else v
    return out


def next_screen(s: dict) -> str | None:
    """The screen this one's right button opens, when it has a second screen of its own."""
    press = ((s.get("aux") or {}).get("right") or {}).get("press") or {}
    return press.get("scene") if press.get("type") == "scene" else None


class Store:
    def __init__(self):
        self._lock = threading.RLock()
        self.scenes: dict[str, dict] = {}
        self._mtimes: dict[str, float] = {}
        self.settings: dict = copy.deepcopy(DEFAULT_SETTINGS)
        self._settings_mtime = 0.0
        self.version = 0  # bumps on any change; engine uses it to redraw
        self.errors: dict[str, str] = {}
        self.reload(force=True)

    # ---------- loading ----------
    def reload(self, force: bool = False) -> bool:
        changed = False
        with self._lock:
            sp = paths.SETTINGS
            if sp.exists():
                m = sp.stat().st_mtime
                if force or m != self._settings_mtime:
                    try:
                        self.settings = _deep_merge(DEFAULT_SETTINGS, json.loads(sp.read_text("utf-8")))
                        self.errors.pop("settings", None)
                    except Exception as e:
                        self.errors["settings"] = str(e)
                        log.error("settings.json invalid: %s", e)
                    self._settings_mtime = m
                    changed = True
            else:
                self.save_settings(self.settings)
            seen = set()
            for f in paths.SCENES.glob("*.json"):
                sid = f.stem
                seen.add(sid)
                m = f.stat().st_mtime
                if not force and self._mtimes.get(sid) == m:
                    continue
                try:
                    data = json.loads(f.read_text("utf-8"))
                    self.scenes[sid] = self._normalize(sid, data)
                    self.errors.pop(sid, None)
                except Exception as e:
                    self.errors[sid] = str(e)
                    log.error("scene %s invalid: %s", sid, e)
                self._mtimes[sid] = m
                changed = True
            for sid in list(self.scenes):
                if sid not in seen:
                    del self.scenes[sid]
                    self._mtimes.pop(sid, None)
                    changed = True
            if changed:
                self.version += 1
        return changed

    @staticmethod
    def _normalize(sid: str, data: dict) -> dict:
        if not isinstance(data, dict):
            raise ValueError("scene must be a JSON object")
        data.setdefault("name", sid)
        keys = data.get("keys") or {}
        bad = [k for k in keys if k not in POSITIONS]
        if bad:
            raise ValueError(f"invalid key positions {bad}; use r0c0..r2c4")
        data["keys"] = keys
        data["apps"] = [a.lower() for a in data.get("apps", [])]
        data["games"] = list(data.get("games", []))
        data["id"] = sid
        return data

    # ---------- scenes ----------
    def get(self, sid: str) -> dict | None:
        with self._lock:
            s = self.scenes.get(sid)
            return copy.deepcopy(s) if s else None

    def list(self) -> list[dict]:
        with self._lock:
            return [{"id": s["id"], "name": s.get("name"), "apps": s.get("apps", []), "games": s.get("games", []),
                     "rotation": s.get("rotation") is not False,
                     "opens": [a["scene"] for k in s.get("keys", {}).values()
                               for a in (k.get("action"), k.get("hold_action"))
                               if a and a.get("type") == "scene" and a.get("scene")],
                     "next": next_screen(s), "led": s.get("led_color"), "description": s.get("description", ""), "keys": len(s.get("keys", {}))}
                    for s in sorted(self.scenes.values(), key=lambda s: s["id"])]

    def save(self, sid: str, data: dict):
        if not ID_RE.match(sid):
            raise ValueError("scene id must be lowercase letters/digits/-/_ (max 64)")
        data = copy.deepcopy(data)
        data.pop("id", None)
        self._normalize(sid, copy.deepcopy(data))  # validate
        f = paths.SCENES / f"{sid}.json"
        with self._lock:
            f.write_text(json.dumps(data, indent=2, ensure_ascii=False), "utf-8")
            self.reload()

    def free_id(self, sid: str) -> str:
        n, out = 2, sid
        while out in self.scenes:
            out, n = f"{sid[:58]}-{n}", n + 1
        return out

    def delete(self, sid: str):
        with self._lock:
            (paths.SCENES / f"{sid}.json").unlink(missing_ok=True)
            self.reload()

    def scene_for_app(self, exe: str, game: str | None = None) -> str | None:
        """Scene bound to this exe, else to this game id (see games.py)."""
        exe = (exe or "").lower()
        with self._lock:
            for s in self.scenes.values():
                if exe in s.get("apps", []):
                    return s["id"]
            for s in self.scenes.values():
                if game and game in s.get("games", []):
                    return s["id"]
        return None

    # ---------- settings ----------
    def save_settings(self, settings: dict):
        with self._lock:
            paths.SETTINGS.write_text(json.dumps(settings, indent=2, ensure_ascii=False), "utf-8")
            self.settings = _deep_merge(DEFAULT_SETTINGS, settings)
            self._settings_mtime = paths.SETTINGS.stat().st_mtime
            self.version += 1

    def update_settings(self, patch: dict):
        with self._lock:
            self.save_settings(_deep_merge(self.settings, patch))
