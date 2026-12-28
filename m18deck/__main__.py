"""Entry point: python -m m18deck [--no-tray] [--background] [--demo]

--background: don't open the editor window (used when starting with Windows).
--demo: try what a new user gets, next to the real app: own data (data-demo/) and port, and it never
        touches the deck. Delete data-demo/ to start over."""
from __future__ import annotations

import ctypes
import logging
import logging.handlers
import os
import sys
import threading

if "--demo" in sys.argv:
    os.environ.setdefault("M18DECK_DEMO", "1")
    os.environ.setdefault("M18DECK_PORT", "5561")
    os.environ.setdefault("M18DECK_DATA", os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data-demo"))

from . import paths  # noqa: E402  (reads the variables above)

PORT_FILE = paths.DATA / "port.txt"


def _single_instance() -> bool:
    ctypes.windll.kernel32.CreateMutexW(None, False, "Global\\M18DeckSingleton" + ("Demo" if os.environ.get("M18DECK_DEMO") else ""))
    return ctypes.windll.kernel32.GetLastError() != 183  # ERROR_ALREADY_EXISTS


def main():
    handlers = [logging.handlers.RotatingFileHandler(paths.LOGS / "m18deck.log", maxBytes=1_000_000,
                                                     backupCount=3, encoding="utf-8")]
    if sys.stdout and sys.stdout.isatty():
        handlers.append(logging.StreamHandler())
    logging.basicConfig(level=logging.INFO, handlers=handlers,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    log = logging.getLogger("m18")
    if not _single_instance():
        log.error("already running")
        if paths.FROZEN:  # clicking the icon again should just show the editor
            if "--background" not in sys.argv:
                from .desktop import open_editor
                open_editor(f"http://127.0.0.1:{PORT_FILE.read_text().strip() if PORT_FILE.exists() else 5560}/")
        elif "--no-tray" not in sys.argv:
            ctypes.windll.user32.MessageBoxW(None, "M18 Deck is already running. Its icon is next to the clock.", "M18 Deck", 0x40)
        return

    from .engine import Engine
    from .store import Store
    from .web import pick_port, serve

    if not any(paths.SCENES.glob("*.json")):
        from .starter import first_run
        log.info("first run: making starter screens")
        first_run(Store())

    engine = Engine()
    engine.start()
    port = pick_port(engine)
    server = serve(engine, port)
    PORT_FILE.write_text(str(port))
    url = f"http://127.0.0.1:{port}/"
    log.info("M18 Deck running; editor at %s", url)

    if paths.FROZEN and "--background" not in sys.argv:
        from .desktop import open_editor
        threading.Timer(1.0, open_editor, [url]).start()

    done = threading.Event()

    def shutdown():
        server.should_exit = True
        engine.stop()
        done.set()

    if "--no-tray" in sys.argv:
        try:
            done.wait()
        except KeyboardInterrupt:
            shutdown()
    else:
        import time

        from .tray import run_tray
        # The tray loop can end on its own if Explorer restarts (e.g. after a GPU driver reset).
        # That is not a Quit: bring the icon back instead of shutting the deck down.
        while not done.is_set():
            try:
                run_tray(engine, url, shutdown)
            except Exception:
                log.exception("tray failed")
            if not done.is_set():
                log.warning("tray loop ended without Quit; recreating the tray icon")
                time.sleep(5)
    os._exit(0)


if __name__ == "__main__":
    main()
