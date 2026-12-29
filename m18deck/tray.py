"""System tray icon: status at a glance, quick scene switching, open the editor."""
from __future__ import annotations

import webbrowser

import pystray
from PIL import Image, ImageDraw

from . import desktop, updates
from .engine import Engine


def _icon(connected: bool, auto: bool) -> Image.Image:
    img = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.rounded_rectangle((4, 12, 60, 52), 8, fill="#1f2937", outline="#94a3b8", width=3)
    for r in range(2):
        for c in range(3):
            x, y = 13 + c * 15, 19 + r * 14
            d.rounded_rectangle((x, y, x + 9, y + 9), 2, fill="#38bdf8" if connected else "#475569")
    dot = "#22c55e" if connected and auto else "#f59e0b" if connected else "#ef4444"
    d.ellipse((42, 38, 62, 58), fill=dot, outline="#0b0d10", width=3)
    return img


def run_tray(engine: Engine, url: str, on_quit):
    def open_editor():
        if engine.store.settings.get("mode") == "simple":
            desktop.open_editor(url)
        else:
            webbrowser.open(url)

    def get_update():
        webbrowser.open(updates.PAGE)

    def status_text(_):
        s = engine.state()
        if not s["connected"]:
            return "Deck not connected"
        return "Showing " + engine.store.scenes.get(s["current"], {}).get("name", s["current"])

    def base_items():
        def make(sid):
            return pystray.MenuItem(engine.store.scenes.get(sid, {}).get("name", sid),
                                    lambda: engine.set_base(sid), checked=lambda _: engine.base == sid, radio=True)
        return [make(s) for s in engine.base_list()]

    def bright_items():
        def make(p):
            return pystray.MenuItem(f"{p}%", lambda: engine.set_brightness(p),
                                    checked=lambda _: engine.device.brightness == p, radio=True)
        return [make(p) for p in (10, 25, 40, 60, 80, 100)]

    def led_items():
        def make(p):
            return pystray.MenuItem(f"{p}%" if p else "Off", lambda: engine.set_led_brightness(p),
                                    checked=lambda _: engine.device.led_brightness == p, radio=True)
        return [make(p) for p in (0, 5, 15, 30, 50, 75, 100)]

    def quit_(icon):
        icon.stop()
        on_quit()

    menu = pystray.Menu(
        pystray.MenuItem(status_text, None, enabled=False),
        pystray.MenuItem(lambda _: f"Get version {engine.updates.available}", get_update,
                         visible=lambda _: bool(engine.updates.available)),
        pystray.MenuItem("Open editor", open_editor, default=True),
        pystray.Menu.SEPARATOR,
        pystray.MenuItem("Show screen", pystray.Menu(lambda: base_items())),
        pystray.MenuItem("Switch screens for games and apps", lambda: engine.set_auto(not engine.auto_switch),
                         checked=lambda _: engine.auto_switch),
        pystray.MenuItem("Screen brightness", pystray.Menu(lambda: bright_items())),
        pystray.MenuItem("Light strip brightness", pystray.Menu(lambda: led_items())),
        pystray.MenuItem("Go to home screen", lambda: engine.home()),
        pystray.Menu.SEPARATOR,
        pystray.MenuItem("Quit M18 Deck", quit_),
    )
    icon = pystray.Icon("m18deck", _icon(False, True), "M18 Deck", menu)
    last = [None]

    def update():
        key = (engine.device.connected, engine.auto_switch, engine.current, engine.updates.available)
        if key != last[0]:
            last[0] = key
            icon.icon = _icon(engine.device.connected, engine.auto_switch)
            icon.title = f"M18 Deck: {status_text(None)}"
            try:
                icon.update_menu()
            except Exception:
                pass
        new = engine.updates.available
        if new and new != engine.store.settings.get("update_told"):  # one Windows notification per version
            try:
                icon.notify(f"Version {new} is out. Right-click this icon to get it.", "M18 Deck")
                engine.store.update_settings({"update_told": new})
            except Exception:
                pass

    engine.listeners.append(update)
    try:
        icon.run(setup=lambda i: (setattr(i, "visible", True), update()))
    finally:
        engine.listeners.remove(update)
