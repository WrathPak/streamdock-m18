"""Builds screens for a new user from what's actually on their PC, and installs the ready-made ones.

presets/*.json are complete scenes plus two extra fields: `cover` (picture for the gallery) and
`with` (other presets it opens). They must never contain anything personal: tests check that.
"""
from __future__ import annotations

import json
import logging
import re

from . import apps, games, paths, winsys
from .store import Store

log = logging.getLogger("m18.starter")
SLATE = "slate"
BROWSERS = ("Google Chrome", "Microsoft Edge", "Firefox", "Brave", "Opera")
MUSIC = ("Spotify", "Deezer", "YouTube Music", "Apple Music", "TIDAL", "iTunes")
VIRTUAL = re.compile(r"steam streaming|virtual|cable (in|out)|s/pdif|voicemeeter", re.I)


# ---------------- keys ----------------
def vol(direction: str, app: str | None = None) -> dict:
    up = direction == "up"
    a = {"type": "app_volume", "app": app} if app else {"type": "volume"}
    w = {"type": "volume_button", "dir": direction, **({"app": app, "bare": True} if app else {})}
    k = {"widget": w, "icon": f"fluent:volume_{direction}", "icon_color": SLATE, "action": {**a, "step": 5 if up else -5}}
    if not up:
        k["hold_action"] = {**a, "mute": "toggle"}
    return k


def media(key: str, label: str = "") -> dict:
    if key == "play_pause":
        return {"widget": {"type": "play_pause"}, "icon": "fluent:play", "icon_color": "green",
                "action": {"type": "media", "key": key}}
    return {"icon": f"fluent:{key}", "label": label or key.title(), "icon_color": SLATE,
            "action": {"type": "media", "key": key}}


CLOCK = {"widget": {"type": "clock", "format": "%#I:%M\n%p"}, "label_pos": "middle", "font_size": 19}
DATE = {"widget": {"type": "date", "format": "%m/%d\n%a"}, "label_pos": "middle", "font_size": 17}
WEATHER = {"widget": {"type": "weather"}, "font_size": 14, "action": {"type": "scene", "scene": "forecast"}}
MIC = {"widget": {"type": "mic"}, "icon": "fluent:mic", "icon_color": "green", "action": {"type": "mic", "mute": "toggle"}}
SNIP = {"icon": "fluent:snip", "icon_color": "sky", "label": "Snip", "action": {"type": "hotkey", "keys": "win+shift+s"}}
BACK = {"icon": "fluent:back", "icon_color": SLATE, "label": "Back", "action": {"type": "back"}}


def real_outputs() -> list[str]:
    return [d["name"] for d in winsys.audio_outputs() if not VIRTUAL.search(d["name"])]


def output_key(names: list[str] | None = None) -> dict:
    names = names or real_outputs()
    used, devs = set(), []
    for n in names:
        kind, _, inside = n.partition(" (")
        inside = re.sub(r"^\d+- ", "", inside.rstrip(")"))
        head = re.search(r"headphone|headset|earphone|buds|airpods|arctis", n, re.I)
        label = "Headset" if head else "Speakers" if kind == "Speakers" else kind[:12]
        if label in used:
            label = inside.split(" ")[0][:12] or label
        used.add(label)
        devs.append({"match": n, "label": label, "icon": "fluent:headphones" if head else "fluent:speakers"})
    return {"widget": {"type": "audio_output", "devices": devs}, "icon": "fluent:speakers", "icon_color": "sky",
            "action": {"type": "audio_output", "devices": "|".join(names)}}


def game_key(g: dict) -> dict:
    k = {"label": g["name"], "action": g["launch"]}
    return {**k, "image": g["image"], "label_pos": "none", "font_size": 11} if g.get("image") else {**k, "icon": g["icon"]}


def _browser() -> dict | None:
    exe = winsys.default_browser_exe()
    return next((a for a in apps.installed() if a["exe"] == exe), None) or apps.find(*BROWSERS)


def _scene(name: str, keys: dict, **extra) -> dict:
    return {"name": name, "defaults": {"bg": "#000000"}, "keys": {p: k for p, k in keys.items() if k}, **extra}


# ---------------- screens ----------------
def home() -> dict:
    """Only the basics, the same on every PC. Apps are for the user to add."""
    return _scene("Home", {"r0c0": WEATHER, "r0c1": CLOCK, "r0c2": DATE,
                           "r1c0": vol("down"), "r1c1": media("play_pause"), "r1c2": vol("up")},
                  description="Weather, clock, date, volume and play / pause.")


def media_screen() -> dict:
    m = apps.find(*MUSIC)
    keys = {"r0c0": media("prev"), "r0c1": media("play_pause"), "r0c2": media("next"), "r0c3": media("stop"),
            "r0c4": CLOCK, "r1c0": vol("down"), "r1c1": {"widget": {"type": "volume"}, "icon": "fluent:volume",
            "icon_color": SLATE, "action": {"type": "volume", "mute": "toggle"}}, "r1c2": vol("up"),
            "r1c3": output_key(), "r1c4": {"icon": "fluent:mixer", "icon_color": "teal", "label": "Mixer",
                                           "action": {"type": "scene", "scene": "mixer"}},
            "r2c1": {"icon": "fluent:music", "icon_color": "red", "label": "YT Music",
                     "action": {"type": "url", "url": "https://music.youtube.com/"}},
            "r2c4": {"icon": "fluent:headphones", "icon_color": "violet", "label": "Sound",
                     "action": {"type": "url", "url": "ms-settings:sound"}}}
    if m:
        keys["r2c0"] = apps.key_for(m)
    d = apps.find("Discord")
    if d:
        keys["r2c2"] = apps.key_for(d)
    return _scene("Media", keys, description="Music and sound.")


def mixer() -> dict:
    keys = {"r0c0": {**vol("up"), "widget": {"type": "volume_button", "dir": "up", "bare": True}},
            "r1c0": {"widget": {"type": "volume"}, "icon": "fluent:volume", "icon_color": SLATE,
                     "action": {"type": "volume", "mute": "toggle"}},
            "r2c0": {**vol("down"), "widget": {"type": "volume_button", "dir": "down", "bare": True}}}
    cols = [a for a in (_browser(), apps.find("Discord"), apps.find(*MUSIC)) if a and a["exe"]]
    for c, a in enumerate(cols, 1):
        keys.update({f"r0c{c}": vol("up", a["exe"]), f"r2c{c}": vol("down", a["exe"]), f"r1c{c}": app_level(a)})
    keys["r1c4"] = {"icon": "fluent:mixer", "icon_color": "teal", "label": "Win mixer",
                    "action": {"type": "url", "url": "ms-settings:apps-volume"}}
    keys["r2c4"] = BACK
    return _scene("App Mixer", keys, description="A volume column for each app.", rotation=False)


def app_level(a: dict) -> dict:
    return {"widget": {"type": "app_volume", "app": a["exe"]}, "icon": "app:" + a["id"], "label": a["name"],
            "action": {"type": "app_volume", "app": a["exe"], "mute": "toggle"}}


def apps_screen() -> dict:
    """The default browser, Steam, File Explorer and Discord. Ones that aren't installed are left out."""
    b, st, d = _browser(), apps.find("Steam"), apps.find("Discord")
    short = {"Google Chrome": "Chrome", "Microsoft Edge": "Edge"}
    explorer = "Microsoft.Windows.Explorer"
    keys = [b and apps.key_for(b, short.get(b["name"])), st and apps.key_for(st),
            {"icon": "app:" + explorer, "label": "Files", "action": {"type": "launch", "path": "shell:AppsFolder\\" + explorer}},
            d and apps.key_for(d)]
    return _scene("Apps", {f"r0c{i}": k for i, k in enumerate(k for k in keys if k)}, description="Browser, Steam, files and Discord.")


def games_screen() -> dict:
    """Installed games, most played first. Only Steam records play time, so other games come after."""
    keys = [game_key(g) for g in sorted(games.installed(), key=lambda g: (-g.get("playtime", 0), -g.get("last_played", 0)))]
    rsi = apps.find("RSI Launcher")
    if rsi:
        keys.append(apps.key_for(rsi, "Star Citizen"))
    return _scene("Games", {f"r{i // 5}c{i % 5}": k for i, k in enumerate(keys[:15])}, description="Your games, most played first.")


def desktop() -> dict:
    def hk(icon, color, label, keys):
        return {"icon": icon, "icon_color": color, "label": label, "action": {"type": "hotkey", "keys": keys}}
    return _scene("Desktop", {
        "r0c0": hk("fluent:E8C8", "sky", "Copy", "ctrl+c"), "r0c1": hk("fluent:E77F", "sky", "Paste", "ctrl+v"),
        "r0c2": hk("fluent:undo", SLATE, "Undo", "ctrl+z"), "r0c3": hk("fluent:save", "green", "Save", "ctrl+s"),
        "r0c4": SNIP,
        "r1c0": hk("fluent:desktop", "teal", "Desktop", "win+d"), "r1c1": hk("fluent:E7C4", "teal", "Windows", "win+tab"),
        "r1c2": hk("fluent:folder", "amber", "Files", "win+e"), "r1c3": hk("fluent:E8BB", "red", "Close", "alt+f4"),
        "r1c4": hk("fluent:settings", SLATE, "Settings", "win+i"),
        "r2c0": {"widget": {"type": "cpu"}, "label_pos": "middle"}, "r2c1": {"widget": {"type": "ram"}, "label_pos": "middle"},
        "r2c3": {"icon": "fluent:E7F4", "icon_color": "violet", "label": "Screen off",
                 "action": {"type": "system", "op": "monitor_off"}},
        "r2c4": {"icon": "fluent:lock", "icon_color": "amber", "label": "Lock", "action": {"type": "system", "op": "lock"}},
    }, description="Copy, paste, screenshots and windows.")


def game_screen(name: str, tile: dict | None = None) -> dict:
    """A useful start for any game: sound, mic and clips around a middle row left free for its keys."""
    d = apps.find("Discord")
    return _scene(name, {
        "r0c0": tile, "r0c1": MIC,
        "r0c2": {"icon": "fluent:E722", "icon_color": "sky", "label": "Photo", "action": {"type": "hotkey", "keys": "win+printscreen"}},
        "r0c3": {"icon": "fluent:record", "icon_color": "red", "label": "Clip", "action": {"type": "hotkey", "keys": "win+alt+g"}},
        "r0c4": CLOCK,
        "r2c0": vol("down"), "r2c1": media("play_pause"), "r2c2": vol("up"), "r2c3": media("next"),
        "r2c4": apps.key_for(d) if d else output_key()}, description="The middle row is free for your own buttons.")


# ---------------- presets & installing ----------------
def presets() -> dict[str, dict]:
    return {f.stem: json.loads(f.read_text("utf-8")) for f in sorted(paths.PRESETS.glob("*.json"))}


GENERATED = {"home": home, "apps": apps_screen, "media": media_screen, "games": games_screen, "desktop": desktop, "mixer": mixer}


def make(pid: str) -> dict:
    if pid in GENERATED:
        return GENERATED[pid]()
    p = presets()[pid]
    p.pop("with", None)
    return p


def add(store: Store, pid: str) -> str:
    """Install one ready-made screen (and the pages it opens). An existing one is left alone."""
    needs = [*presets().get(pid, {}).get("with", []), *(["mixer"] if pid == "media" else []),
             *(["forecast"] if pid == "home" else [])]
    for sid in [*needs, pid]:
        if sid not in store.scenes:
            store.save(sid, make(sid))
    return pid


def _has_poe2() -> bool:
    ids = presets()["path-of-exile-2"].get("games", [])
    return any(g["id"] in ids for g in games.installed()) or bool(apps.find("Path of Exile 2"))


def basic() -> tuple[dict[str, dict], dict]:
    """What a new install starts with: (screens, settings). Everything else is under Add a screen."""
    scenes = {}
    # the weather key on Home opens the forecast
    for pid in ("home", "forecast", "apps", "games", *(["path-of-exile-2"] if _has_poe2() else [])):
        try:
            s = make(pid)
        except Exception:
            log.exception("first-run screen %s", pid)
            continue
        if s["keys"]:
            scenes[pid] = s
    if "home" not in scenes:
        scenes["home"] = _scene("Home", {"r0c0": CLOCK, "r1c0": vol("down"), "r1c1": media("play_pause"), "r1c2": vol("up")})
    return scenes, {"mode": "simple", "brightness": 80, "home_scene": "home", "home_scenes": ["home"],
                    "base_scenes": [s for s in ("home", "apps", "games") if s in scenes],
                    "aux": {"left": {"label": "◀ Prev"}, "right": {"label": "Next ▶"}}}


def first_run(store: Store):
    winsys._com()
    scenes, settings = basic()
    for sid, s in scenes.items():
        store.save(sid, s)
    store.update_settings(settings)
