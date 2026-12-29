"""The brain: which scene is showing, button handling, app awareness, widget refresh."""
from __future__ import annotations

import json
import logging
import os
import queue
import threading
import time
from collections import OrderedDict

import psutil

from . import actions, games, paths, plugins, render, rules, winsys, widgets
from .device import M18Device
from .ha import HA
from .poe2 import Poe2
from .store import POSITIONS, Store
from .updates import Updates
from .weather import Weather

log = logging.getLogger("m18.engine")
DEMO = bool(os.environ.get("M18DECK_DEMO"))  # try the app without touching the deck
STATE_FILE = paths.DATA / "state.json"


def split_name(name: str) -> str:
    """Long names go on two or three lines, broken at a capital or _ when there is one near the middle."""
    lines = 1 if len(name) <= 8 else 2 if len(name) <= 16 else 3
    out = []
    while lines > 1:
        want = -(-len(name) // lines)
        cuts = [i for i in range(1, len(name)) if name[i - 1] == "_" or name[i].isupper() and not name[i - 1].isupper()]
        cut = min((i for i in cuts if abs(i - want) <= 2), key=lambda i: abs(i - want), default=want)
        out.append(name[:cut])
        name, lines = name[cut:], lines - 1
    return "\n".join([*out, name])


def char_keys(s) -> dict:
    """SELECT / YOUR / CHAR along the top, then one button per character, centered in the two rows below."""
    big = {"bg": "#000000", "fg": "#ffffff", "label_pos": "middle"}
    keys = {f"r0c{i + 1}": {**big, "label": t, "font_size": 15} for i, t in enumerate(("SELECT", "YOUR", "CHAR"))}
    items = []
    for c in s.options()[:9]:
        color = "#4ade80" if c.name == s.character else "#38bdf8" if c.name in s.likely else "#94a3b8"
        items.append({**big, "label": split_name(c.name), "top_label": f"Lv {c.level}" if c.level else "", "top_color": color,
                      "font_size": 13 if len(c.name) <= 16 else 11, "action": {"type": "poe2_char", "name": c.name},
                      "hold_action": {"type": "poe2_char", "name": c.name, "remove": True}})
    items.append({**big, "label": "Not\nlisted", "fg": "#94a3b8", "font_size": 13, "action": {"type": "poe2_char", "name": ""}})
    top = len(items) if len(items) <= 3 else (len(items) + 1) // 2
    for row, part in ((1, items[:top]), (2, items[top:])):
        cols = {0: (), 1: (2,), 2: (1, 3), 3: (1, 2, 3), 4: (0, 1, 3, 4), 5: range(5)}[len(part)]
        keys |= {f"r{row}c{c}": k for c, k in zip(cols, part)}
    return keys


class Engine:
    def __init__(self):
        plugins.load()
        self.store = Store()
        s = self.store.settings
        self.device = M18Device(self._on_button, self._on_connect, self._on_disconnect,
                                brightness=int(s.get("brightness", 60)))
        self.lock = threading.RLock()
        saved = self._load_state()
        self.base: str = saved.get("base") or s.get("home_scene", "windows")
        self.stack: list[str] = []
        self.app_scene: str | None = None
        self.manual = False
        self.auto_switch: bool = bool(s.get("auto_switch", True))
        self.foreground = ""
        self.foreground_title = ""
        self.foreground_path = ""
        self.recent_apps: OrderedDict[str, dict] = OrderedDict()
        self.messages: list[dict] = []
        self.listeners: list = []
        self._down: dict[str, float] = {}
        self._last_input = time.time()
        self._moved = 0.0  # when the screen was last changed, by a button, the editor or the tray
        self._dimmed = False
        self._held_fired: set[str] = set()
        self._cache: OrderedDict[str, object] = OrderedDict()
        self._shown: dict[str, object] = {}  # pos -> PIL image currently on device
        self._store_version = -1
        self._q: queue.Queue = queue.Queue()
        self._stop = threading.Event()
        self._widget_force = threading.Event()
        self.ha = HA(lambda: self.store.settings)
        self.ha._on_update.append(self.refresh_widgets)
        self.poe2 = Poe2(lambda: self.store.settings)
        self.weather = Weather(lambda: self.store.settings, self.refresh_widgets)
        self.updates = Updates(lambda: self.store.settings, self._changed)
        self._game_exes: dict[str, set[str]] = {}  # game id -> its exes, learned when they get focus
        self._pick_until = 0.0  # while in the future, a key press selects that key in the editor
        self.picked = {"seq": 0, "pos": None}
        self._char_menu = False  # the PoE2 character screen, opened by hand
        self._procs: set[str] = set()
        self._procs_t = 0.0
        led = s.get("led", {})
        self.device.set_led_brightness(int(led.get("brightness", 15)))
        self._apply_led()

    # ---------------- lifecycle ----------------
    def start(self):
        games.on_change.append(self._apply_app_scene)
        games.cached()  # warm up the list
        threading.Thread(target=self._action_worker, name="m18-actions", daemon=True).start()
        threading.Thread(target=self._tick, name="m18-tick", daemon=True).start()
        self.updates.start(self._stop)
        if not DEMO:
            self.device.start()

    def stop(self):
        self._stop.set()
        self.device.stop(clear=True)

    def _load_state(self) -> dict:
        try:
            return json.loads(STATE_FILE.read_text("utf-8"))
        except Exception:
            return {}

    def _save_state(self):
        try:
            STATE_FILE.write_text(json.dumps({"base": self.base}), "utf-8")
        except Exception:
            pass

    def after_restore(self):
        """The store now holds a different deck (backup.py): go to its home and use its settings."""
        s = self.store.settings
        led = s.get("led", {})
        self._dimmed = False
        self.auto_switch = bool(s.get("auto_switch", True))
        self.device.set_brightness(int(s.get("brightness", 60)))
        self.device.set_led_brightness(int(led.get("brightness", 15)))
        with self.lock:
            self._cache.clear()  # a picture may have changed under the same name
        self.home()

    def notify(self, text: str, level: str = "info"):
        self.messages = (self.messages + [{"t": time.time(), "level": level, "text": text}])[-50:]
        log.log(logging.WARNING if level != "info" else logging.INFO, text)

    def _changed(self):
        for fn in list(self.listeners):
            try:
                fn()
            except Exception:
                pass

    # ---------------- scene selection ----------------
    @property
    def root(self) -> str:
        if self.auto_switch and self.app_scene and not self.manual:
            return self.app_scene
        return self.base

    @property
    def current(self) -> str:
        return self.stack[-1] if self.stack else self.root

    def base_list(self) -> list[str]:
        return [b for b in self.store.settings.get("base_scenes", []) if b in self.store.scenes]

    def running_exes(self) -> set[str]:
        if time.time() - self._procs_t > 3:
            self._procs = {(p.info["name"] or "").lower() for p in psutil.process_iter(["name"])}
            self._procs_t = time.time()
        return self._procs

    def rotation(self) -> list[str]:
        """Scenes the left/right buttons step through: settings.base_scenes order first, then
        every other scene by name. Skips scenes with "rotation": false, and app scenes whose
        app isn't running."""
        scenes = self.store.scenes
        order = self.base_list() + sorted((s for s in scenes if s not in self.base_list()),
                                          key=lambda s: scenes[s].get("name", s).lower())
        running = self.running_exes()
        out = []
        for sid in order:
            s = scenes[sid]
            if s.get("rotation") is False:
                continue
            if (s.get("apps") or s.get("games")) and not any(a in running for a in self._scene_exes(s)):
                continue
            out.append(sid)
        return out

    def _scene_exes(self, s: dict) -> set[str]:
        out = set(s.get("apps", []))
        for gid in s.get("games", []):
            out |= self._game_exes.get(gid, set())
            out |= {e for g in games.cached() if g["id"] == gid for e in g["exes"]}
        return out

    def _go(self, mutate):
        with self.lock:
            self._char_menu = False
            self._moved = time.time()
            mutate()
            self.draw()
        self._save_state()
        self._changed()

    def push_scene(self, sid: str):
        if sid not in self.store.scenes:
            return self.notify(f"No scene '{sid}'", "warn")

        def m():  # going to a screen we came through returns to it instead of piling up
            if sid == self.root:
                self.stack.clear()
            elif sid in self.stack:
                del self.stack[self.stack.index(sid) + 1:]
            else:
                self.stack.append(sid)
        self._go(m)

    def show_scene(self, sid: str):
        """Show a scene now (API/editor 'preview on device'): replaces the folder stack."""
        if sid not in self.store.scenes:
            raise KeyError(sid)

        def m():
            self.stack = [sid] if sid != self.root else []
        self._go(m)

    def back(self):
        def m():
            if self.stack:
                self.stack.pop()
            elif self.root == self.app_scene and self.app_scene:
                self.manual = True
        self._go(m)

    def home_list(self) -> list[str]:
        st = self.store.settings
        ring = [s for s in st.get("home_scenes") or [] if s in self.store.scenes]
        home = st.get("home_scene", self.base)
        return [home] + [s for s in ring if s != home]

    def set_home(self, sid: str):
        """Make a screen the home screen, in place of the old one. Other extra home screens stay."""
        if sid not in self.store.scenes:
            raise KeyError(sid)
        old = self.store.settings.get("home_scene")
        extra = [s for s in self.store.settings.get("home_scenes") or [] if s not in (old, sid)]
        self.store.update_settings({"home_scene": sid, "home_scenes": [sid, *extra]})
        self._changed()

    def home(self, cycle: bool = False):
        """Go Home. With cycle (the middle button), pressing it again while on a home screen steps
        to the next one in settings.home_scenes."""
        def m():
            ring = self.home_list()
            cur = self.current
            self.base = ring[(ring.index(cur) + 1) % len(ring)] if cycle and cur in ring else ring[0]
            self.stack.clear()
            if self.app_scene:
                self.manual = True
        self._go(m)

    def set_base(self, sid: str):
        if sid not in self.store.scenes:
            return self.notify(f"No scene '{sid}'", "warn")

        def m():
            self.base = sid
            self.stack.clear()
            if self.app_scene:
                self.manual = True
        self._go(m)

    def cycle_base(self, d: int):
        rot = self.rotation()
        if not rot:
            return

        def m():
            cur = self.current
            i = rot.index(cur) if cur in rot else (-1 if d > 0 else 0)
            self.base = rot[(i + d) % len(rot)]
            self.stack.clear()
            # stepping onto the focused app's own scene resumes auto mode; anything else overrides it
            self.manual = bool(self.app_scene) and self.base != self.app_scene
        self._go(m)

    def set_auto(self, on: bool):
        self.auto_switch = on
        self.manual = False
        self.store.update_settings({"auto_switch": on})
        self.notify(f"App auto-switch {'on' if on else 'off'}")
        with self.lock:
            self.draw()
        self._changed()

    # ---------------- LED light strip ----------------
    @staticmethod
    def _rgb(c: str) -> tuple[int, int, int] | None:
        c = (c or "").strip().lstrip("#")
        if c.lower() in ("off", "none", "black"):
            return (0, 0, 0)
        if len(c) == 3:
            c = "".join(ch * 2 for ch in c)
        try:
            return tuple(int(c[i:i + 2], 16) for i in (0, 2, 4))  # type: ignore[return-value]
        except ValueError:
            return None

    def led_color(self) -> str:
        scene = self.store.scenes.get(self.current) or self.store.scenes.get(self.root) or {}
        return scene.get("led_color") or self.store.settings.get("led", {}).get("color", "#38bdf8")

    def _apply_led(self):
        rgb = self._rgb(self.led_color())
        if rgb is not None:
            self.device.set_leds(rgb)

    def set_led_brightness(self, pct: int):
        pct = max(0, min(100, int(pct)))
        self.device.set_led_brightness(pct)
        self.store.update_settings({"led": {"brightness": pct}})
        self._changed()

    def set_led_color(self, color: str):
        if self._rgb(color) is None:
            raise ValueError("colour must be #rrggbb or 'off'")
        self.store.update_settings({"led": {"color": color}})
        self._apply_led()
        self._changed()

    def set_brightness(self, pct: int):
        pct = max(0, min(100, pct))
        self._dimmed = False
        self._last_input = time.time()
        self.device.set_brightness(pct)
        self.store.update_settings({"brightness": pct})
        self._changed()

    # ---------------- idle dim ----------------
    def _wake(self):
        self._last_input = time.time()
        if self._dimmed:
            self._dimmed = False
            self.device.set_brightness(int(self.store.settings.get("brightness", 60)))
            log.info("idle: woke, brightness restored")

    def _idle_check(self, now: float):
        """settings.idle {after_min, brightness}: dim the screens after that long with no presses."""
        idle = self.store.settings.get("idle") or {}
        after = float(idle.get("after_min") or 0) * 60
        if self._dimmed or not after or now - self._last_input < after:
            return
        dim = int(idle.get("brightness", 50))
        if dim < self.device.brightness:
            self._dimmed = True
            self.device.set_brightness(dim)
            log.info("idle: dimmed to %s%% after %s min", dim, idle.get("after_min"))

    def _return_check(self, now: float):
        """settings.app_return_s: Home (or any other screen) was opened over the focused game's screen
        and nothing has been pressed for that long, so go back. The game's own second page stays."""
        after = float(self.store.settings.get("app_return_s") or 0)
        if (not after or not (self.auto_switch and self.app_scene and self.manual) or self._down
                or now - max(self._last_input, self._moved) < after):
            return

        def m():
            self.manual = False
            self.stack.clear()
        self._go(m)

    # ---------------- rendering ----------------
    def scene_keys(self, sid: str) -> dict:
        s = self.store.scenes.get(sid) or {}
        defaults = s.get("defaults", {})
        out = {}
        for pos in POSITIONS:
            k = s.get("keys", {}).get(pos)
            if k is not None:
                out[pos] = {**defaults, **k} if defaults else k
        return out

    # ---------------- PoE2 character screen ----------------
    def _tracks_char(self, key: dict | None) -> bool:
        w = (key or {}).get("widget") or {}
        return w.get("type") == "poe2" and w.get("show") in ("level", "deaths")

    def visible_keys(self) -> dict:
        """The current screen's buttons, or the PoE2 "select your char" ones while the deck can't tell
        who is playing. That screen covers the PoE2 screen, so answering it goes straight back."""
        keys = self.scene_keys(self.current)
        if not any(self._tracks_char(k) for k in keys.values()):
            return keys
        s = self.poe2.log_state()  # also keeps the log being read while the screen is covered
        if s is None:
            return keys
        ask = s.asking and any(p.startswith("pathofexile") for p in self.running_exes())
        return char_keys(s) if ask or self._char_menu else keys

    def show_char_menu(self):
        with self.lock:
            self._char_menu = True
            self.draw()

    def answer_char(self, name: str, mine: bool):
        self.poe2.answer(name, mine)
        with self.lock:
            if mine:
                self._char_menu = False
            self.draw()

    def render_pos(self, key: dict | None, pressed=False, size=render.SIZE):
        label = icon = bg = None
        if key and key.get("widget"):
            v = widgets.widget_value(key["widget"], self)
            label, icon = v[0], v[1]
            bg = v[2] if len(v) > 2 else None
            top = v[3] if len(v) > 3 else None
            if top:
                key = {**key, "top_label": top}
            if len(v) > 4 and v[4]:
                key = {**key, "icon_color": v[4]}
            if len(v) > 5 and v[5] is not None:
                key = {**key, "progress": round(v[5], 3)}
        k = key
        if key and (icon or bg):
            k = {**key, **({"icon": icon} if icon else {}), **({"bg": bg} if bg else {})}
        rule = rules.active(k, self) if k else None
        if rule:
            k = rules.restyle(k, rule)
            label = rule.get("label") or label
        ck = json.dumps([k, label, pressed, size], sort_keys=True, ensure_ascii=False)
        img = self._cache.get(ck)
        if img is None:
            img = render.render_key(k, label, pressed, size)
            self._cache[ck] = img
            if len(self._cache) > 400:
                self._cache.popitem(last=False)
        else:
            self._cache.move_to_end(ck)
        return img

    def draw(self, force=False):
        with self.lock:
            if self.current not in self.store.scenes and self.stack:
                self.stack.clear()
            keys = self.visible_keys()
            self._apply_led()
            for pos in POSITIONS:
                img = self.render_pos(keys.get(pos))
                self._shown[pos] = img
                if self.device.connected:
                    self.device.set_key_jpeg(pos, render.to_jpeg(img), force=force)

    def refresh_widgets(self):
        self._widget_force.set()

    def preview_png(self, sid: str | None = None) -> bytes:
        now = sid is None  # exactly what the deck shows
        sid = sid or self.current
        if (now or sid == self.current and self.visible_keys() == self.scene_keys(sid)) and len(self._shown) == len(POSITIONS):
            imgs = dict(self._shown)
        else:
            keys = self.scene_keys(sid)
            imgs = {p: self.render_pos(keys.get(p)) for p in POSITIONS}
        aux = {n: self._aux_def(n, sid).get("label", "") for n in ("left", "middle", "right")}
        return render.to_png(render.render_grid(imgs, aux))

    # ---------------- input ----------------
    def _aux_def(self, name: str, sid: str | None = None) -> dict:
        scene = self.store.scenes.get(sid or self.current) or {}
        d = (scene.get("aux") or {}).get(name)
        press = (d or {}).get("press") or {}
        if press.get("type") == "scene" and press.get("scene") not in self.store.scenes:
            d = None  # that screen was deleted: the button does its normal job again
        return d or self.store.settings.get("aux", {}).get(name, {})

    def _key_def(self, btn: str) -> tuple[dict | None, dict | None]:
        """(press_action, hold_action) for a button."""
        if btn.startswith("aux:"):
            d = self._aux_def(btn[4:])
            return d.get("press"), d.get("hold")
        k = self.visible_keys().get(btn) or {}
        hold = k.get("hold_action") or ({"type": "poe2_char"} if self._tracks_char(k) else None)
        return k.get("action"), hold

    def press(self, btn: str, hold=False):
        """Simulate a press (API)."""
        press, holdact = self._key_def(btn)
        self._q.put(holdact if hold else press)

    def _on_button(self, btn: str, down: bool):
        if down and time.time() < self._pick_until and not btn.startswith("aux:"):
            self._wake()
            self.picked = {"seq": self.picked["seq"] + 1, "pos": btn}
            return
        press, hold = self._key_def(btn)
        fb = self.store.settings.get("press_feedback", True) and not btn.startswith("aux:")
        if down:
            self._wake()
            self._down[btn] = time.time()
            self._held_fired.discard(btn)
            if fb:
                key = self.visible_keys().get(btn)
                if key:
                    self.device.set_key_jpeg(btn, render.to_jpeg(self.render_pos(key, pressed=True)))
            if not hold:
                self._q.put(press)
            else:
                threading.Timer(self.store.settings.get("hold_ms", 500) / 1000, self._hold_check,
                                args=(btn, self._down[btn], hold)).start()
        else:
            t0 = self._down.pop(btn, None)
            if fb and btn in self._shown:
                self.device.set_key_jpeg(btn, render.to_jpeg(self._shown[btn]))
            if hold and t0 and btn not in self._held_fired:
                self._q.put(press)

    def _hold_check(self, btn, t0, hold):
        if self._down.get(btn) == t0:  # still held
            self._held_fired.add(btn)
            self._q.put(hold)

    def _action_worker(self):
        while not self._stop.is_set():
            a = self._q.get()
            if a:
                widgets.boost_polling()  # status widgets poll fast for a few seconds after a press
                self.refresh_widgets()
                actions.run_action(a, self)

    def _on_connect(self):
        self.notify("M18 connected")
        with self.lock:
            self.device.invalidate()
            self.draw(force=True)
        self._changed()

    def _on_disconnect(self):
        self.notify("M18 disconnected", "warn")
        self._changed()

    # ---------------- background loop ----------------
    def _tick(self):
        last_widget = 0.0
        while not self._stop.is_set():
            try:
                if self.store.reload() or self.store.version != self._store_version:
                    self._store_version = self.store.version
                    with self.lock:
                        if self.base not in self.store.scenes and self.base_list():
                            self.base = self.base_list()[0]
                        self.stack = [s for s in self.stack if s in self.store.scenes]
                        self._apply_app_scene()
                        self.draw()
                    self._changed()
                self._check_foreground()
                now = time.time()
                self._idle_check(now)
                self._return_check(now)
                if now - last_widget >= 1.0 or self._widget_force.is_set():
                    self._widget_force.clear()
                    last_widget = now
                    keys = self.scene_keys(self.current)
                    if any(k.get("widget") or k.get("when") for k in keys.values()):
                        self.draw()
            except Exception:
                log.exception("tick")
            self._stop.wait(0.3)

    def _check_foreground(self):
        exe, path, title = winsys.foreground_app()
        if not exe or exe in self.store.settings.get("ignore_apps", []):
            return
        self.foreground_title = title
        if exe == self.foreground:
            return
        self.foreground = exe
        self.foreground_path = path
        self.recent_apps[exe] = {"exe": exe, "path": path, "title": title, "t": time.time()}
        self.recent_apps.move_to_end(exe)
        while len(self.recent_apps) > 30:
            self.recent_apps.popitem(last=False)
        with self.lock:
            self.manual = False
        self._apply_app_scene()

    def _apply_app_scene(self):
        """Re-evaluate which app scene applies to the focused app (on focus change or scene edits)."""
        gid = games.game_for(self.foreground, self.foreground_path) if self.foreground else None
        if gid:
            self._game_exes.setdefault(gid, set()).add(self.foreground)
        target = self.store.scene_for_app(self.foreground, gid)
        with self.lock:
            if target != self.app_scene:
                prev_root = self.root
                self.app_scene = target
                if self.root != prev_root:
                    self.stack.clear()
                    if target and self.auto_switch:
                        self.notify(f"{self.foreground} → scene '{target}'")
                self.draw()
        self._changed()

    def pick_mode(self, on: bool):
        """While on, pressing a deck key selects it in the editor instead of running it. The editor
        renews this every second or so, so closing it always gives the keys back."""
        self._pick_until = time.time() + 4 if on else 0.0

    # ---------------- status ----------------
    def state(self) -> dict:
        return {
            "demo": DEMO,
            "connected": self.device.connected,
            "device_error": self.device.last_error,
            "current": self.current,
            "root": self.root,
            "base": self.base,
            "stack": list(self.stack),
            "app_scene": self.app_scene,
            "manual_override": self.manual,
            "auto_switch": self.auto_switch,
            "foreground": self.foreground,
            "foreground_title": self.foreground_title,
            "brightness": self.device.brightness,
            "idle_dimmed": self._dimmed,
            "led_brightness": self.device.led_brightness,
            "led_color": self.led_color(),
            "base_scenes": self.base_list(),
            "rotation": self.rotation(),
            "home_assistant": self.ha.status(),
            "home_scene": self.store.settings.get("home_scene"),
            "store_errors": self.store.errors,
            "picked": self.picked,
            "update": self.updates.available,
            "messages": self.messages[-10:],
        }
