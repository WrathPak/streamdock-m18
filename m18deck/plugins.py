"""Add-ons: data/plugins/*.py files that add actions and live keys without changing the app.

    # data/plugins/dice.py
    import random

    last = {"n": "?"}

    def roll(action, engine):                 # runs when the key is pressed
        last["n"] = random.randint(1, int(action.get("sides") or 6))

    def shown(widget, engine):                # text, or (text, icon, background, caption, icon colour, 0..1)
        return str(last["n"])

    ACTIONS = {"dice_roll": {"desc": "Roll a dice.", "params": {"sides": ("int", "default 6")}, "run": roll}}
    WIDGETS = {"dice": {"desc": "The last roll.", "params": {}, "value": shown, "every": 1}}
    KEYS = [{"name": "Dice", "words": "random", "key": {"label_pos": "middle", "font_size": 24,
             "widget": {"type": "dice"}, "action": {"type": "dice_roll"}}}]

An add-on is ordinary Python with full access to the PC. The app never downloads one, never puts one
in a shared screen, and never builds one into the installer. A broken add-on is reported and skipped.
`value` runs in the background every `every` seconds, so a slow one can't hold up the deck.
"""
from __future__ import annotations

import importlib.util
import json
import logging
import threading
import time

from . import paths
from .actions import ACTION_SCHEMA
from .widgets import WIDGET_SCHEMA

log = logging.getLogger("m18.plugins")
DIR = paths.DATA / "plugins"
BUILTIN_ACTIONS, BUILTIN_WIDGETS = frozenset(ACTION_SCHEMA), frozenset(WIDGET_SCHEMA)

_actions: dict[str, dict] = {}
_widgets: dict[str, dict] = {}
_keys: list[dict] = []
_status: list[dict] = []
_values: dict[str, dict] = {}
_lock = threading.Lock()


def load() -> list[dict]:
    """(Re)load every add-on. Returns [{file, ok, adds, error}]."""
    acts, wids, keys, status = {}, {}, [], []
    for f in sorted(DIR.glob("*.py")) if DIR.is_dir() else []:
        if f.name.startswith("_"):
            continue
        try:
            spec = importlib.util.spec_from_file_location("m18plugin_" + f.stem, f)
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
            a, w, k = getattr(mod, "ACTIONS", {}), getattr(mod, "WIDGETS", {}), getattr(mod, "KEYS", [])
            taken = (set(a) & (BUILTIN_ACTIONS | set(acts))) | (set(w) & (BUILTIN_WIDGETS | set(wids)))
            if taken:
                raise ValueError(f"name already in use: {', '.join(sorted(taken))}")
            for d, fn in ((a, "run"), (w, "value")):
                for n, x in d.items():
                    if not callable(x.get(fn)):
                        raise ValueError(f"{n} has no '{fn}' function")
                    x.setdefault("desc", n)
                    x["params"] = {p: tuple(v) for p, v in (x.get("params") or {}).items()}
                    if any(len(v) != 2 for v in x["params"].values()):
                        raise ValueError(f"{n}: each param must be (kind, description)")
            for i in k:
                if not isinstance(i.get("key"), dict) or not i.get("name"):
                    raise ValueError("each KEYS entry needs a name and a key")
            acts.update(a)
            wids.update(w)
            keys += [{"name": i["name"], "words": i.get("words", ""), "key": i["key"]} for i in k]
            status.append({"file": f.name, "ok": True, "adds": sorted([*a, *w]), "error": ""})
        except Exception as e:
            log.exception("add-on %s", f.name)
            status.append({"file": f.name, "ok": False, "adds": [], "error": f"{type(e).__name__}: {e}"})
    with _lock:
        for schema, old, new in ((ACTION_SCHEMA, _actions, acts), (WIDGET_SCHEMA, _widgets, wids)):
            for n in old:
                schema.pop(n, None)
            old.clear()
            old.update(new)
            schema.update({n: {"desc": x["desc"], "params": x["params"]} for n, x in new.items()})
        _keys[:], _status[:] = keys, status
        _values.clear()
    return status


def status() -> list[dict]:
    return list(_status)


def keys() -> list[dict]:
    return list(_keys)


def run(t: str, action: dict, engine) -> bool:
    """Run an add-on's action. False if no add-on has it."""
    a = _actions.get(t)
    if not a:
        return False
    a["run"](action, engine)
    engine.refresh_widgets()
    return True


def value(w: dict, engine) -> tuple | None:
    """Latest value of an add-on's live key, refreshed in the background. None if no add-on has it."""
    spec = _widgets.get(w.get("type"))
    if not spec:
        return None
    k = json.dumps(w, sort_keys=True)
    with _lock:
        v = _values.setdefault(k, {"out": ("…", None), "t": 0.0, "busy": False})
        if v["busy"] or time.time() - v["t"] < float(spec.get("every", 1)):
            return v["out"]
        v["busy"] = True

    def work():
        try:
            out = spec["value"](w, engine)
            out = tuple(out) if isinstance(out, (tuple, list)) else (out,)
            out = (str(out[0] if out[0] is not None else ""), *out[1:6])
            out = out if len(out) > 1 else (*out, None)
        except Exception:
            if v["out"][0] != "err":
                log.exception("live key %s", w.get("type"))
            out = ("err", None)
        changed = out != v["out"]
        v.update(out=out, t=time.time(), busy=False)
        if changed:
            engine.refresh_widgets()
    threading.Thread(target=work, name="m18-plugin", daemon=True).start()
    return v["out"]
