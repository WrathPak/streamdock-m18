"""Send a screen to someone else as one file: the screen, the pages it opens, and its pictures.

Keys that run commands, call web services or need an add-on are left out in both directions. They can hold passwords
on the way out, and could do harm on the way in.
"""
from __future__ import annotations

import base64
import copy
import hashlib
import io
import re
from pathlib import Path

from PIL import Image

from . import paths, plugins, rules
from .store import ID_RE, POSITIONS, Store

BLOCKED = {"shell", "http", "ha_service", "thermostat"}
BLOCKED_WIDGETS = {"fastrecord", "ha_select", "ha_sensor", "ha_state", "thermostat"}
LINKS = re.compile(r"^(https?://|steam://(rungameid|run)/|ms-settings:|com\.epicgames\.launcher://)", re.I)


def _acts(a: dict | None) -> list[dict]:
    if not isinstance(a, dict):
        return []
    return [a] + [x for s in a.get("actions") or [] for x in _acts(s)]


def _ok(key: dict) -> bool:
    if key.get("widget") and key["widget"].get("type") not in plugins.BUILTIN_WIDGETS - BLOCKED_WIDGETS:
        return False
    for a in _acts(key.get("action")) + _acts(key.get("hold_action")):
        t = a.get("type", "none")
        if t not in plugins.BUILTIN_ACTIONS - BLOCKED or (t == "url" and not LINKS.match(a.get("url", ""))):
            return False
        if t == "launch":
            p = a.get("path", "")
            local = re.match(r"^([a-z]:\\|%\w+%\\).+\.(exe|lnk)$", p, re.I)
            if a.get("args") or not (p.startswith("shell:AppsFolder\\") or local):
                return False
    return True


def _clean(scene: dict) -> tuple[dict, int]:
    s = copy.deepcopy(scene)
    s.pop("id", None)
    # buttons: only links to another screen
    aux = {}
    for side in ("left", "right"):
        press = ((s.get("aux") or {}).get(side) or {}).get("press") or {}
        if press.get("type") == "scene" and isinstance(press.get("scene"), str):
            aux[side] = {"label": "◀ Back" if side == "left" else "More ▶", "press": {"type": "scene", "scene": press["scene"]}}
    s.pop("aux", None)
    if aux:
        s["aux"] = aux
    keys = {p: k for p, k in (s.get("keys") or {}).items() if p in POSITIONS and isinstance(k, dict) and _ok(k)}
    for k in keys.values():
        if "when" in k:
            k["when"] = rules.clean(k["when"])
    dropped = len(s.get("keys") or {}) - len(keys)
    s["keys"] = keys
    return s, dropped


def _links(scene: dict) -> list[dict]:
    return [a for k in scene["keys"].values() for a in _acts(k.get("action")) + _acts(k.get("hold_action"))
            if a.get("type") in ("scene", "base")] + [b["press"] for b in (scene.get("aux") or {}).values()
                                                      if (b.get("press") or {}).get("type") == "scene"]


def export(store: Store, sid: str) -> dict:
    scenes, images, dropped, todo = {}, {}, 0, [sid]
    while todo:
        cur = todo.pop()
        if cur in scenes or cur not in store.scenes:
            continue
        scenes[cur], n = _clean(store.get(cur))
        dropped += n
        todo += [a["scene"] for a in _links(scenes[cur]) if a.get("scene")]
        for k in scenes[cur]["keys"].values():
            for f in ("icon", "image"):
                name = k.get(f) or ""
                p = paths.IMAGES / name
                if name and Path(name).name == name and ":" not in name and p.is_file():
                    images[name] = base64.b64encode(p.read_bytes()).decode()
    return {"m18deck": 1, "main": sid, "scenes": scenes, "images": images, "left_out": dropped}


def import_pack(store: Store, pack: dict) -> dict:
    """Adds the screens under new ids if theirs are taken. Never overwrites anything."""
    if not isinstance(pack, dict) or pack.get("m18deck") != 1 or not isinstance(pack.get("scenes"), dict):
        raise ValueError("That file isn't an M18 Deck screen.")
    if len(pack["scenes"]) > 30:
        raise ValueError("That file has too many screens in it.")
    renames = {}
    for name, b64 in (pack.get("images") or {}).items():
        raw = base64.b64decode(b64)
        with Image.open(io.BytesIO(raw)) as im:  # must really be a picture
            im.thumbnail((512, 512))
            new = "shared-" + hashlib.md5(raw).hexdigest()[:12] + ".png"
            im.convert("RGBA").save(paths.IMAGES / new)
        renames[name] = new
    ids, dropped, clean = {}, 0, {}
    for sid, scene in pack["scenes"].items():
        if not ID_RE.match(sid):
            raise ValueError("That file is damaged.")
        ids[sid] = store.free_id(sid)
        clean[sid], n = _clean(scene)
        dropped += n
    for sid, scene in clean.items():
        for a in _links(scene):
            a["scene"] = ids.get(a.get("scene"), a.get("scene"))
        for k in scene["keys"].values():
            for f in ("icon", "image"):
                if k.get(f) in renames:
                    k[f] = renames[k[f]]
        store.save(ids[sid], scene)
    return {"id": ids.get(pack.get("main")) or next(iter(ids.values())), "left_out": dropped}

