"""Path of Exile 2 info for widgets: the game's own log file, and poe.ninja prices.

Display only. GGG's policy bans automation that reacts to the log, a timer or the screen, so nothing
here may ever trigger a key press or any other input to the game.
Only system lines are parsed ("[INFO Client 123] : ..."); chat is never matched, stored or logged.
"""
from __future__ import annotations

import json
import logging
import os
import re
import threading
import time
import urllib.parse
import urllib.request

import psutil

log = logging.getLogger("m18.poe2")

STAMP = r"^(\d{4}/\d\d/\d\d \d\d:\d\d:\d\d) \d+ \w+ \[\w+ Client \d+\] "
AREA_RE = re.compile(STAMP + r'Generating level (\d+) area "([^"]+)"')
NAME_RE = re.compile(STAMP + r"\[SCENE\] Set Source \[(.+)\]\s*$")
LEVEL_RE = re.compile(STAMP + r": (\S+) \([^)]+\) is now level (\d+)\s*$")
SLAIN_RE = re.compile(STAMP + r": (\S+) has been slain\.\s*$")
NOT_A_ZONE = re.compile(r"\(null\)|\(unknown\)|Act \d+$")  # "Act 2" = the world map was opened

PRICE_URL = "https://poe.ninja/poe2/api/economy/"
PRICE_EVERY_S = 1800  # poe.ninja itself refreshes about hourly
PRICE_RETRY_S = 120
IDLE_S = 10  # threads stop when no key has asked for this long


class LogState:
    """Feed it log lines; it keeps the current zone, character level and deaths."""

    def __init__(self):
        self.zone = ""
        self.zone_level = 0
        self.entered = 0.0
        self._need_name = False
        self.character = ""  # whoever levelled last; a party member's level-up can fool this briefly
        self.levels: dict[str, int] = {}
        self.deaths_by: dict[str, int] = {}

    @property
    def level(self) -> int:
        return self.levels.get(self.character, 0)

    @property
    def deaths(self) -> int:
        return self.deaths_by.get(self.character, 0)

    def feed(self, line: str):
        if m := AREA_RE.match(line):
            self.zone, self.zone_level = m[3], int(m[2])
            self.entered = time.mktime(time.strptime(m[1], "%Y/%m/%d %H:%M:%S"))
            self._need_name = True
        elif self._need_name and (m := NAME_RE.match(line)):
            if not NOT_A_ZONE.match(m[2]):
                self.zone, self._need_name = m[2], False
        elif m := LEVEL_RE.match(line):
            self.character = m[2]
            self.levels[m[2]] = int(m[3])
        elif m := SLAIN_RE.match(line):
            self.deaths_by[m[2]] = self.deaths_by.get(m[2], 0) + 1


class LogTail:
    def __init__(self, path: str):
        self.path = path
        self.state = LogState()
        self._pos = 0

    def poll(self):
        """Read whatever was appended since last time (everything, on the first call)."""
        size = os.path.getsize(self.path)
        if size < self._pos:  # log was cleared
            self._pos, self.state = 0, LogState()
        if size == self._pos:
            return
        with open(self.path, "rb") as f:
            f.seek(self._pos)
            for raw in f:
                if not raw.endswith(b"\n"):
                    break  # half-written line: pick it up next time
                self._pos += len(raw)
                self.state.feed(raw.decode("utf-8", "replace"))


def _get(path: str, **params):
    url = PRICE_URL + path + ("?" + urllib.parse.urlencode(params) if params else "")
    req = urllib.request.Request(url, headers={"User-Agent": "m18-deck/1.0"})
    with urllib.request.urlopen(req, timeout=10) as r:
        return json.loads(r.read())


def fetch_rates(league: str = "") -> dict:
    """{'exalted': per divine, 'chaos': per divine}. Blank league = the current softcore league."""
    league = league or _get("leagues")[0]["id"]
    core = _get("exchange/current/overview", league=league, type="Currency")["core"]
    if core.get("primary") != "divine":
        raise ValueError(f"prices are no longer quoted in divines: {core.get('primary')}")
    return {k: float(v) for k, v in core["rates"].items()}


def find_log() -> str:
    """The game's log, wherever it is installed (any Steam library, or GGG's own client)."""
    from . import games
    tries = [os.path.join(g["path"], "logs", "Client.txt") for g in games.cached() if g["id"] == "steam:2694490"]
    for var in ("ProgramFiles(x86)", "ProgramFiles"):
        tries.append(os.path.join(os.environ.get(var, ""), "Grinding Gear Games", "Path of Exile 2", "logs", "Client.txt"))
    for p in psutil.process_iter(["name", "exe"]):  # GGG's client in a custom folder, while it runs
        if (p.info["name"] or "").lower().startswith("pathofexile") and p.info["exe"]:
            tries.append(os.path.join(os.path.dirname(p.info["exe"]), "logs", "Client.txt"))
    found = [t for t in tries if os.path.isfile(t)]
    if not found:
        raise FileNotFoundError("Path of Exile 2 log not found")
    return max(found, key=os.path.getmtime)


class Poe2:
    """Background polling that runs only while a PoE2 key is on screen."""

    def __init__(self, settings_fn):
        self._settings = settings_fn
        self._lock = threading.Lock()
        self._seen = {"log": 0.0, "price": 0.0}
        self._threads: dict[str, threading.Thread | None] = {"log": None, "price": None}
        self._tail: LogTail | None = None
        self._next_price = 0.0
        self.rates: dict = {}
        self._warned: set[str] = set()
        self._log_lock = threading.Lock()
        self._xp: tuple[str, int, float] | None = None  # character, level, 0..1 at the last press
        self.xp_failed_until = 0.0

    def _cfg(self, key: str) -> str:
        return (self._settings().get("poe2") or {}).get(key) or ""

    def _want(self, what: str):
        with self._lock:
            self._seen[what] = time.time()
            if self._threads[what] is None:
                t = threading.Thread(target=self._loop, args=(what,), name=f"m18-poe2-{what}", daemon=True)
                self._threads[what] = t
                t.start()

    def _loop(self, what: str):
        step = self._log_step if what == "log" else self._price_step
        while True:
            try:
                step()
                self._warned.discard(what)
            except Exception as e:
                if what not in self._warned:
                    self._warned.add(what)
                    log.warning("poe2 %s: %s", what, e)
            time.sleep(1)
            with self._lock:
                if time.time() - self._seen[what] > IDLE_S:
                    self._threads[what] = None
                    return

    def _log_step(self):
        path = self._cfg("log") or (self._tail.path if self._tail and os.path.isfile(self._tail.path) else find_log())
        with self._log_lock:
            if self._tail is None or self._tail.path != path:
                tail = LogTail(path)
                tail.poll()  # publish only once the backlog is parsed
                self._tail = tail
            else:
                self._tail.poll()

    def _price_step(self):
        if time.time() < self._next_price:
            return
        self._next_price = time.time() + PRICE_RETRY_S
        self.rates = fetch_rates(self._cfg("league"))
        self._next_price = time.time() + PRICE_EVERY_S

    def log_state(self) -> LogState | None:
        self._want("log")
        return self._tail.state if self._tail else None

    def set_xp(self, frac: float | None):
        """Store what one press of the Level key read off the XP bar (None = couldn't see it)."""
        self._log_step()  # so the reading is filed under the right level
        if frac is None:
            self.xp_failed_until = time.time() + 2.5
            return
        self.xp_failed_until = 0.0
        self._xp = (self._tail.state.character, self._tail.state.level, frac)

    def xp(self) -> float | None:
        """Progress at the last press; 0 once the log shows a level-up since; None = not read yet."""
        s = self._tail.state if self._tail else None
        if not s or not self._xp or self._xp[0] != s.character:
            return None
        return 0.0 if s.level > self._xp[1] else self._xp[2]

    def prices(self) -> dict:
        self._want("price")
        return self.rates
