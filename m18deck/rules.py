"""Change how a button looks while something is true: "when a new version is out, turn green".

Works on any button, live or not. A key has "when": [{"if": {"type": ..., params}, "bg", "color", "label"}],
and the first one that is true right now wins. bg is the background (a border on buttons with a full picture),
color the icon and text, label the text. Rules only change the look. They never press anything.
"""
from __future__ import annotations

import re
import time

import psutil

from . import winsys, widgets

# type: (what the editor calls it, [(param, kind, default)])
APP, PCT = ("app", "app", ""), lambda n: ("value", "percent", n)
RULES = {
    "update": ("A new version of this app is out", []),
    "app_open": ("An app is open", [APP]),
    "app_closed": ("An app is closed", [APP]),
    "app_front": ("An app is in front", [APP]),
    "muted": ("The sound is muted", []),
    "mic_muted": ("The microphone is muted", []),
    "playing": ("Music or a video is playing", []),
    "volume_above": ("The volume is above", [PCT(80)]),
    "volume_below": ("The volume is below", [PCT(20)]),
    "cpu_above": ("CPU use is above", [PCT(80)]),
    "ram_above": ("Memory use is above", [PCT(80)]),
    "temp_above": ("It's warmer outside than", [("value", "degrees", 80)]),
    "temp_below": ("It's colder outside than", [("value", "degrees", 32)]),
    "time": ("The time is between", [("from", "time", "22:00"), ("to", "time", "07:00")]),
    "ha": ("Something in Home Assistant is", [("entity_id", "entity", ""), ("op", "op", "is"), ("value", "text", "on")]),
}
OPS = ("is", "is not", "above", "below")
LOOK = ("bg", "color", "label")


def _temperature(engine) -> float | None:
    src = widgets._weather_source(engine)
    s = src.state("weather.forecast_home") if src else None
    t = ((s or {}).get("attributes") or {}).get("temperature")
    return None if t is None else float(t)


def _minutes(t: str) -> int:
    h, m = str(t).split(":")[:2]
    return int(h) * 60 + int(m)


def _ha(c: dict, engine) -> bool:
    if not c.get("entity_id") or not engine.ha.configured:
        return False
    now = (engine.ha.state(c["entity_id"]) or {}).get("state")
    if now in (None, "unavailable", "unknown"):
        return False
    op, want = c.get("op") or "is", str(c.get("value", "")).strip()
    if op in ("above", "below"):
        return float(now) > float(want) if op == "above" else float(now) < float(want)
    return (str(now).lower() == want.lower()) == (op == "is")


def true_now(c: dict, engine) -> bool:
    """Is this condition true right now? Anything unknown or unreadable counts as not true."""
    t = c.get("type")
    try:
        if t == "always":  # only used to preview a rule in the editor
            return True
        if t == "update":
            return bool(engine.updates.available)
        if t in ("app_open", "app_closed", "app_front"):
            app = (c.get("app") or "").lower()
            if not app:
                return False
            return engine.foreground == app if t == "app_front" else (app in engine.running_exes()) == (t == "app_open")
        if t == "muted":
            return bool(winsys.get_volume()[1])
        if t == "mic_muted":
            return bool(winsys.mic_muted())
        if t == "playing":
            return bool(winsys.media_playing())
        if t == "ha":
            return _ha(c, engine)
        if t == "time":
            a, b, n = _minutes(c["from"]), _minutes(c["to"]), time.localtime()
            now = n.tm_hour * 60 + n.tm_min
            return a <= now < b if a <= b else now >= a or now < b  # past midnight
        if t in RULES:
            what, side = t.split("_")
            v = {"volume": lambda: winsys.get_volume()[0], "cpu": widgets.cpu_percent, "temp": lambda: _temperature(engine),
                 "ram": lambda: psutil.virtual_memory().percent}[what]()
            return v is not None and (v > float(c["value"]) if side == "above" else v < float(c["value"]))
    except Exception:
        pass
    return False


def active(key: dict, engine) -> dict | None:
    when = key.get("when")
    if not isinstance(when, list):
        return None
    return next((r for r in when if isinstance(r, dict) and true_now(r.get("if") or {}, engine)), None)


def restyle(key: dict, rule: dict) -> dict:
    """The key as it looks while the rule is true."""
    k = dict(key)
    if rule.get("bg"):  # a full picture hides the background, so those get a border
        k["border" if k.get("image") else "bg"] = rule["bg"]
    if rule.get("color"):
        k["icon_color"] = k["fg"] = rule["color"]
    if rule.get("label") and k.get("label_pos") == "none":
        k["label_pos"] = "bottom"
    return k


def clean(when) -> list[dict]:
    """Rules from or for someone else: only known ones, no Home Assistant, nothing but plain values."""
    out = []
    for r in when if isinstance(when, list) else []:
        c = r.get("if") if isinstance(r, dict) else None
        t = c.get("type") if isinstance(c, dict) else None
        if not isinstance(t, str) or t not in RULES or t == "ha":
            continue
        cond = {"type": t} | {p: c[p] for p, _, _ in RULES[t][1] if isinstance(c.get(p), (str, int, float))}
        look = {f: r[f][:40] for f in LOOK if isinstance(r.get(f), str)}
        look = {f: v for f, v in look.items() if f == "label" or re.fullmatch(r"#[0-9a-fA-F]{6}", v)}
        out.append({"if": cond, **look})
    return out[:10]
