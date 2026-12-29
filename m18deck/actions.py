"""Key actions. Each action is a dict {"type": ..., ...params}.

ACTION_SCHEMA documents every type; the web UI and the API (/api/schema) are generated from it.
"""
from __future__ import annotations

import json
import logging
import os
import shlex
import subprocess
import threading
import time
import urllib.request
from typing import TYPE_CHECKING

from . import winsys

if TYPE_CHECKING:
    from .engine import Engine

log = logging.getLogger("m18.actions")
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)

# param spec: name -> (kind, description). kind: str|int|bool|choice:a|b|c|scene|action_list|json
ACTION_SCHEMA: dict[str, dict] = {
    "none": {"desc": "Does nothing (label/widget only).", "params": {}},
    "hotkey": {"desc": "Send a key combo. Comma separates sequential combos.",
               "params": {"keys": ("str", "e.g. ctrl+shift+m, win+d, f13, lalt+n, ralt+backspace, numenter"),
                          "hold_ms": ("int", "keep keys down this long (for games' hold-to-activate binds)"),
                          "app": ("str", "optional exe prefix: only send while that app is focused")}},
    "poe2_xp": {"desc": "Path of Exile 2: read the XP bar once and show it as the Level button's border.", "params": {}},
    "poe2_char": {"desc": "Path of Exile 2: open the screen where you select your character.", "params": {}},
    "text": {"desc": "Type text.", "params": {"text": ("str", "Text to type; \\n = Enter")}},
    "launch": {"desc": "Launch an app/file/shortcut. With focus_if_running, switches to it if already open.",
               "params": {"path": ("str", "exe, .lnk, file or folder"),
                          "args": ("str", "optional command-line args"),
                          "focus_if_running": ("bool", "focus existing window instead of relaunching"),
                          "exe": ("str", "exe to look for when focusing, if path isn't the exe itself")}},
    "url": {"desc": "Open a URL or protocol link (https://, steam://rungameid/123, ms-settings:...).",
            "params": {"url": ("str", "")}},
    "media": {"desc": "Music and video control.", "params": {"key": ("choice:play_pause|next|prev|stop", "")}},
    "volume": {"desc": "System master volume. Use one of step/set/mute.",
               "params": {"step": ("int", "+/- percent"), "set": ("int", "absolute percent"),
                          "mute": ("choice:|toggle|on|off", "")}},
    "app_volume": {"desc": "Per-app volume (mixer session) by exe name.",
                   "params": {"app": ("str", "e.g. spotify.exe"), "step": ("int", "+/- percent"),
                              "set": ("int", "absolute percent"), "mute": ("choice:|toggle|on|off", "")}},
    "audio_output": {"desc": "Switch the default playback device. Several matches (| separated) = cycle through them.",
                     "params": {"devices": ("str", "name substrings, e.g. 'High Definition Audio|G325'; blank = every output")}},
    "mic": {"desc": "Mute or unmute the microphone for every app.", "params": {"mute": ("choice:toggle|on|off", "")}},
    "brightness": {"desc": "Deck screen brightness.", "params": {"step": ("int", "+/-"), "set": ("int", "0-100")}},
    "led": {"desc": "LED light strip: brightness (separate from the screens) and/or colour.",
            "params": {"step": ("int", "+/- brightness"), "set": ("int", "brightness 0-100"),
                       "color": ("str", "#rrggbb or off")}},
    "scene": {"desc": "Open a scene on top of the current one (folder). Back returns.",
              "params": {"scene": ("scene", "")}},
    "back": {"desc": "Go back one level (or to the base scene).", "params": {}},
    "home": {"desc": "Go to the home scene. Pressed again on a home screen, cycles settings.home_scenes.", "params": {}},
    "base": {"desc": "Make a scene the active background (base) scene.", "params": {"scene": ("scene", "")}},
    "base_next": {"desc": "Cycle to the next base scene.", "params": {}},
    "base_prev": {"desc": "Cycle to the previous base scene.", "params": {}},
    "toggle_auto": {"desc": "Toggle automatic app-scene switching.", "params": {}},
    "focus": {"desc": "Bring an app's window to the front.", "params": {"app": ("str", "exe name")}},
    "shell": {"desc": "Run a command hidden (no window).",
              "params": {"command": ("str", ""), "shell": ("choice:cmd|powershell", "")}},
    "http": {"desc": "HTTP request (e.g. Home Assistant webhook).",
             "params": {"url": ("str", ""), "method": ("choice:POST|GET|PUT", ""),
                        "body": ("json", "JSON body"), "headers": ("json", "headers object")}},
    "system": {"desc": "System operation.", "params": {"op": ("choice:lock|monitor_off|sleep", "")}},
    "thermostat": {"desc": "Nudge a Home Assistant thermostat setpoint (handles heat/cool and auto ranges).",
                   "params": {"entity_id": ("str", "e.g. climate.living_room"), "step": ("int", "+1 / -1 degrees")}},
    "ha_service": {"desc": "Call any Home Assistant service.",
                   "params": {"domain": ("str", "e.g. light"), "service": ("str", "e.g. toggle"),
                              "entity_id": ("str", ""), "data": ("json", "extra service data")}},
    "multi": {"desc": "Run several actions in order.",
              "params": {"actions": ("action_list", "list of actions"), "delay_ms": ("int", "pause between")}},
    "delay": {"desc": "Wait (inside multi).", "params": {"ms": ("int", "")}},
}

MEDIA = {"play_pause": "media_play_pause", "next": "media_next", "prev": "media_prev", "stop": "media_stop"}


LAUNCHES = {"launch", "url", "shell"}


def _launches(a: dict) -> bool:
    return a.get("type") in LAUNCHES or any(_launches(s) for s in a.get("actions", []))


def _focus_hint(a: dict) -> dict | None:
    """Which existing window to raise if the launch reuses one instead of opening a new one."""
    t = a.get("type")
    if t == "multi":
        hints = [h for h in (_focus_hint(s) for s in a.get("actions", [])) if h]
        return hints[-1] if hints else None
    if t == "launch":
        if a.get("exe"):
            return {"exe": a["exe"].lower()}
        p = os.path.expandvars(a.get("path", ""))
        return {"exe": os.path.basename(p).lower()} if p.lower().endswith(".exe") else None
    if t == "url":
        u = a.get("url", "").lower()
        if u.startswith("ms-settings:"):
            return {"title": "Settings"}
        if u.startswith(("http://", "https://")) or "." in u.split("/")[0]:
            return {"exe": winsys.default_browser_exe()}
        if u.startswith("steam://"):
            return None  # games/Steam open their own windows
    return None


def run_action(action: dict | None, engine: "Engine"):
    if not action:
        return
    t = action.get("type", "none")
    try:
        before = winsys.top_windows() if _launches(action) else None
        start_fg = winsys.user32.GetForegroundWindow() if before is not None else None
        _dispatch(t, action, engine)
        if before is not None:  # background processes can't give focus away; pull the new window forward
            threading.Thread(target=winsys.focus_new_window_after, args=(before, _focus_hint(action), start_fg),
                             daemon=True).start()
    except Exception as e:
        log.exception("action %s failed", t)
        engine.notify(f"Action {t} failed: {e}")


def _dispatch(t: str, a: dict, engine: "Engine"):
    if t == "none":
        return
    if t == "hotkey":
        if a.get("app") and not winsys.foreground_app()[0].lower().startswith(a["app"].lower()):
            return
        winsys.send_hotkey(a["keys"], int(a.get("hold_ms") or 0))
    elif t == "poe2_xp":  # one screen read per manual press, per GGG's rules; sends nothing to the game
        if winsys.foreground_app()[0].lower().startswith("pathofexile"):
            from . import poe2_xp
            engine.poe2.set_xp(poe2_xp.read_window())
            engine.refresh_widgets()
    elif t == "poe2_char":
        if "name" in a:
            engine.answer_char(a["name"] or "", not a.get("remove"))
        else:
            engine.show_char_menu()
    elif t == "text":
        winsys.type_text(a.get("text", ""))
    elif t == "launch":
        path = os.path.expandvars(a["path"])
        exe = a.get("exe") or (os.path.basename(path) if path.lower().endswith(".exe") else "")
        if a.get("focus_if_running") and exe:
            if winsys.focus_process(exe):
                return
        args = a.get("args")
        if args:
            subprocess.Popen([path] + shlex.split(args, posix=False), cwd=os.path.dirname(path) or None)
        elif path.lower().endswith(".exe"):
            os.startfile(path, cwd=os.path.dirname(path))  # some games need their own folder as cwd
        else:
            os.startfile(path)
    elif t == "url":
        os.startfile(a["url"])
    elif t == "media":
        winsys.send_hotkey(MEDIA[a.get("key", "play_pause")])
    elif t == "volume":
        if a.get("mute"):
            vol, muted = winsys.get_volume()
            winsys.set_mute(not muted if a["mute"] == "toggle" else a["mute"] == "on")
        if a.get("set") not in (None, ""):
            winsys.set_volume(float(a["set"]))
        elif a.get("step"):
            vol, _ = winsys.get_volume()
            winsys.set_volume(vol + float(a["step"]))
        engine.refresh_widgets()
    elif t == "app_volume":
        winsys.change_app_volume(a["app"], float(a.get("step") or 0),
                                 None if a.get("set") in (None, "") else float(a["set"]), a.get("mute") or None)
        engine.refresh_widgets()
    elif t == "audio_output":
        opts = [d.strip() for d in a.get("devices", "").split("|") if d.strip()] \
            or [d["name"] for d in winsys.audio_outputs()]
        cur = winsys.default_output().lower()
        i = next((n for n, o in enumerate(opts) if o.lower() in cur), -1)
        log.info("audio output -> %s", winsys.set_default_output(opts[(i + 1) % len(opts)]))
        engine.refresh_widgets()
    elif t == "mic":
        winsys.set_mic_mute({"on": True, "off": False}.get(a.get("mute")))
        engine.refresh_widgets()
    elif t == "brightness":
        if a.get("set") not in (None, ""):
            engine.set_brightness(int(a["set"]))
        else:
            engine.set_brightness(engine.device.brightness + int(a.get("step", 10)))
    elif t == "led":
        if a.get("color"):
            engine.set_led_color(a["color"])
        if a.get("set") not in (None, ""):
            engine.set_led_brightness(int(a["set"]))
        elif a.get("step"):
            engine.set_led_brightness((engine.device.led_brightness or 0) + int(a["step"]))
    elif t == "scene":
        engine.push_scene(a["scene"])
    elif t == "back":
        engine.back()
    elif t == "home":
        engine.home(cycle=True)
    elif t == "base":
        engine.set_base(a["scene"])
    elif t == "base_next":
        engine.cycle_base(+1)
    elif t == "base_prev":
        engine.cycle_base(-1)
    elif t == "toggle_auto":
        engine.set_auto(not engine.auto_switch)
    elif t == "focus":
        winsys.focus_process(a["app"])
    elif t == "shell":
        cmd = a["command"]
        if a.get("shell") == "powershell":
            subprocess.Popen(["powershell", "-NoProfile", "-WindowStyle", "Hidden", "-Command", cmd],
                             creationflags=NO_WINDOW)
        else:
            subprocess.Popen(cmd, shell=True, creationflags=NO_WINDOW)
    elif t == "http":
        body = a.get("body")
        data = json.dumps(body).encode() if body is not None and not isinstance(body, str) else (
            body.encode() if body else None)
        headers = {"Content-Type": "application/json", **(a.get("headers") or {})}
        req = urllib.request.Request(a["url"], data=data, method=a.get("method", "POST"), headers=headers)
        urllib.request.urlopen(req, timeout=8).read()
    elif t == "system":
        op = a.get("op")
        if op == "lock":
            winsys.lock_workstation()
        elif op == "monitor_off":
            winsys.monitor_off()
        elif op == "sleep":
            subprocess.Popen("rundll32.exe powrprof.dll,SetSuspendState 0,1,0", shell=True, creationflags=NO_WINDOW)
    elif t == "thermostat":
        engine.ha.nudge_thermostat(a["entity_id"], float(a.get("step", 1)))
    elif t == "ha_service":
        data = dict(a.get("data") or {})
        if a.get("entity_id"):
            data["entity_id"] = a["entity_id"]
        engine.ha.call(a["domain"], a["service"], data)
    elif t == "multi":
        for i, sub in enumerate(a.get("actions", [])):
            if i and a.get("delay_ms"):
                time.sleep(int(a["delay_ms"]) / 1000)
            _dispatch(sub.get("type", "none"), sub, engine)
    elif t == "delay":
        time.sleep(int(a.get("ms", 100)) / 1000)
    else:
        from . import plugins
        if not plugins.run(t, a, engine):
            raise ValueError(f"unknown action type {t!r}")
