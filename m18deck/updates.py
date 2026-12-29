"""Looks on GitHub for a newer release and says so. It never downloads or installs anything.

Asks for the latest release shortly after start and twice a day (settings.check_updates turns it off).
Nothing about the user or the PC is sent. The page opened is always PAGE, never an address from the reply.
"""
from __future__ import annotations

import json
import logging
import re
import threading
import time
import urllib.error
import urllib.request

log = logging.getLogger("m18.updates")

VERSION = "1.2.0"  # raise this with every release; the GitHub tag is the same with a v in front
REPO = "WrathPak/streamdock-m18"
PAGE = f"https://github.com/{REPO}/releases/latest"
FIRST_S, EVERY_S, RETRY_S = 20, 12 * 3600, 3600


def number(v: str) -> tuple[int, ...] | None:
    """"v1.2.0" -> (1, 2, 0); None for anything else."""
    m = re.fullmatch(r"v?(\d{1,5})\.(\d{1,5})(?:\.(\d{1,5}))?", str(v).strip())
    return tuple(int(x or 0) for x in m.groups()) if m else None


def latest() -> str:
    req = urllib.request.Request(f"https://api.github.com/repos/{REPO}/releases/latest",
                                 headers={"User-Agent": "m18-deck", "Accept": "application/vnd.github+json"})
    with urllib.request.urlopen(req, timeout=8) as r:
        v = number(json.loads(r.read(2_000_000))["tag_name"])
    if not v:
        raise ValueError("unexpected version number")
    return ".".join(map(str, v))


class Updates:
    def __init__(self, settings_fn, on_new=lambda: None):
        self._settings = settings_fn
        self._on_new = on_new
        self.found = ""  # newest version seen on GitHub

    @property
    def available(self) -> str:
        """The newer version, or "" when this one is up to date or checking is off."""
        on = self._settings().get("check_updates", True)
        return self.found if on and self.found and number(self.found) > number(VERSION) else ""

    def check(self) -> str:
        before = self.available
        self.found = latest()
        if self.available != before:
            log.info("version %s is out (this is %s)", self.found, VERSION)
            self._on_new()
        return self.available

    def start(self, stop: threading.Event):
        threading.Thread(target=self._loop, args=(stop,), name="m18-updates", daemon=True).start()

    def _loop(self, stop: threading.Event):
        due = time.time() + FIRST_S
        while not stop.wait(5):
            if time.time() < due or not self._settings().get("check_updates", True):
                continue
            try:
                self.check()
                due = time.time() + EVERY_S
            except Exception as e:  # offline, GitHub down or no release: try again later, quietly
                log.info("update check: %s", e)
                due = time.time() + RETRY_S
