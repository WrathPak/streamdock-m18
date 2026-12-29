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
from dataclasses import dataclass

import psutil

from . import paths

log = logging.getLogger("m18.poe2")
ANSWERS = paths.DATA / "poe2_characters.json"

STAMP = r"^(\d{4}/\d\d/\d\d \d\d:\d\d:\d\d) \d+ \w+ \[\w+ Client \d+\] "
AREA_RE = re.compile(STAMP + r'Generating level (\d+) area "([^"]+)"')
NAME_RE = re.compile(STAMP + r"\[SCENE\] Set Source \[(.+)\]\s*$")
LEVEL_RE = re.compile(STAMP + r": (\S+) \(([^)]+)\) is now level (\d+)\s*$")
SLAIN_RE = re.compile(STAMP + r": (\S+) has been slain\.\s*$")
LOGIN_RE = re.compile(STAMP + r"Async connecting to \S+\.login\.pathofexile2?\.com:\d+\s*$")
OUT_RE = re.compile(r"\S+ \S+ (?:\*+ LOG FILE OPENING \*+|.*\] Closing game gracefully)\s*$")
VISITOR_RE = re.compile(STAMP + r": (\S+) has (?:joined|left) the area\.?\s*$")
NOT_A_ZONE = re.compile(r"\(null\)|\(unknown\)|Act \d+$")  # "Act 2" = the world map was opened

PRICE_URL = "https://poe.ninja/poe2/api/economy/"
PRICE_EVERY_S = 1800  # poe.ninja itself refreshes about hourly
PRICE_RETRY_S = 120
IDLE_S = 10  # threads stop when no key has asked for this long


@dataclass
class Character:
    name: str
    cls: str = ""
    level: int = 0
    deaths: int = 0
    area: tuple[str, int] | None = None  # where they were last: (area code, area level)
    seen: str = ""  # log time they were last played


class LogState:
    """Feed it log lines; it keeps the current zone and which character is being played.

    The log never names the character at login, only at a level-up or death, and party members'
    level-ups look the same. So:
    - A login (also a trip to character select) forgets who is playing.
    - The game puts a character back in the area they left. If the first area after a login is where
      exactly one known character was last, it is them. Otherwise `asking` is set and the deck asks.
    - A level-up or death of a known character always wins: names are unique.
    - Unknown names are party members, unless a new character is expected (`_expect_new`). They are
      offered on the select screen but never taken on trust.
    `picks` holds the answers given on the deck by login time, so reading the log again after a restart
    ends in the same place.
    """

    def __init__(self, picks: dict[str, str] | None = None, not_mine: set[str] | None = None):
        self.zone = ""
        self.zone_level = 0
        self.entered = 0.0
        self._need_name = False
        self.picks = picks if picks is not None else {}
        self.not_mine = not_mine if not_mine is not None else set()
        self.chars: dict[str, Character] = {}
        self.character = ""  # "" = not known
        self.login = ""  # log time of the last login
        self.asking = False
        self.likely: list[str] = []  # known characters last seen where this login started
        self.others: dict[str, Character] = {}  # unknown names that levelled up since the login
        self._area: tuple[str, int] | None = None
        self._first_area = False
        self._expect_new = True
        self._visitors: set[str] = set()  # joined or left the area: certainly not the player
        self._stray_deaths: dict[str, int] = {}
        self._areas: dict[str, tuple[str, int] | None] = {}  # where each character was before this login

    @property
    def level(self) -> int:
        c = self.chars.get(self.character)
        return c.level if c else 0

    @property
    def deaths(self) -> int:
        c = self.chars.get(self.character)
        return c.deaths if c else 0

    def options(self) -> list[Character]:
        """Characters for the select screen: likely ones first, then the most recently played."""
        known = sorted(list(self.chars.values()), key=lambda c: c.seen, reverse=True)
        known.sort(key=lambda c: c.name not in self.likely)
        return known + [c for c in list(self.others.values()) if c.name not in self._visitors]

    def _play(self, name: str, when: str = ""):
        c = self.chars.get(name)
        if c is None:
            c = self.chars[name] = self.others.pop(name, None) or Character(name)
            c.deaths += self._stray_deaths.pop(name, 0)
        old = self.chars.get(self.character)
        if old and old is not c:  # wrong guess: put back where that character really was
            old.area = self._areas.get(old.name, old.area)
        self.character, self.asking, self._expect_new = name, False, False
        c.area = self._area or c.area
        c.seen = when or c.seen or self.login

    def pick(self, name: str):
        """The player's answer; "" = a character that isn't listed."""
        if self.login:
            self.picks[self.login] = name
        if name:
            self._play(name, self.login)
        else:
            if old := self.chars.get(self.character):
                old.area = self._areas.get(old.name, old.area)
            self.character, self.asking, self._expect_new = "", False, True

    def forget(self, name: str):
        """Not one of the player's characters: never list it again."""
        self.not_mine.add(name)
        self.chars.pop(name, None)
        self.others.pop(name, None)
        self.likely = [n for n in self.likely if n != name]
        for k in [k for k, v in self.picks.items() if v == name]:
            del self.picks[k]
        if self.character == name:
            self.character = ""
            self.asking = bool(self.chars)
            self._expect_new = not self.chars

    def _left_world(self):
        """Game started, closed or at character select: nobody is playing and there is no zone, so
        nothing from last time may show."""
        self.character, self.asking = "", False
        self.zone, self.zone_level, self.entered, self._need_name = "", 0, 0.0, False

    def _logged_in(self, when: str):
        self._left_world()
        self.login = when
        self.likely, self.others, self._area = [], {}, None
        self._areas = {c.name: c.area for c in self.chars.values()}
        self._first_area, self._expect_new = True, False
        self._visitors.clear()

    def _arrived(self, when: str):
        """First area after a login: work out who it is."""
        self._first_area = False
        self.likely = [c.name for c in self.chars.values() if c.area == self._area]
        new = self._area == ("G1_1", 1)  # where every new character starts
        if when_pick := self.picks.get(self.login):
            self._play(when_pick, when)
        elif self.login in self.picks or not self.chars or (new and not self.likely):
            self._expect_new = True
        elif len(self.likely) == 1 and not new:
            self._play(self.likely[0], when)
        else:
            self.asking = True

    def feed(self, line: str):
        if m := AREA_RE.match(line):
            self.zone, self.zone_level = m[3], int(m[2])
            self.entered = time.mktime(time.strptime(m[1], "%Y/%m/%d %H:%M:%S"))
            self._need_name = True
            self._area = (m[3], int(m[2]))
            if self._first_area:
                self._arrived(m[1])
            elif c := self.chars.get(self.character):
                c.area, c.seen = self._area, m[1]
        elif self._need_name and (m := NAME_RE.match(line)):
            if not NOT_A_ZONE.match(m[2]):
                self.zone, self._need_name = m[2], False
        elif m := LOGIN_RE.match(line):
            self._logged_in(m[1])
        elif m := LEVEL_RE.match(line):
            when, name, cls, level = m[1], m[2], m[3], int(m[4])
            if name in self.not_mine:
                return
            if name in self.chars or (self._expect_new and name not in self._visitors):
                self._play(name, when)
                c = self.chars[name]
            else:
                c = self.others.setdefault(name, Character(name))
            c.cls, c.level = cls, level
        elif m := SLAIN_RE.match(line):
            if m[2] in self.chars:
                self._play(m[2], m[1])
                self.chars[m[2]].deaths += 1
            else:
                self._stray_deaths[m[2]] = self._stray_deaths.get(m[2], 0) + 1
        elif OUT_RE.match(line):
            self._left_world()
        elif m := VISITOR_RE.match(line):
            self._visitors.add(m[2])


class LogTail:
    def __init__(self, path: str, new_state=LogState):
        self.path = path
        self._new_state = new_state
        self.state = new_state()
        self._pos = 0

    def poll(self):
        """Read whatever was appended since last time (everything, on the first call)."""
        size = os.path.getsize(self.path)
        if size < self._pos:  # log was cleared
            self._pos, self.state = 0, self._new_state()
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
        self._xp: dict[str, tuple[int, float]] = {}  # character: level, 0..1 at the last press
        self._picks, self._not_mine = self._load_answers()
        self.xp_failed_until = 0.0

    def _cfg(self, key: str) -> str:
        return (self._settings().get("poe2") or {}).get(key) or ""

    @staticmethod
    def _load_answers() -> tuple[dict, set]:
        try:
            d = json.loads(ANSWERS.read_text("utf-8"))
            return dict(d["picks"]), set(d["not_mine"])
        except Exception:
            return {}, set()

    def answer(self, name: str, mine: bool = True):
        """The select screen: play `name` ("" = not listed), or with mine=False take it off the list."""
        if not self._tail:
            return
        with self._log_lock:
            s = self._tail.state
            s.pick(name) if mine else s.forget(name)
            keep = dict(sorted(self._picks.items())[-200:])
            ANSWERS.write_text(json.dumps({"picks": keep, "not_mine": sorted(self._not_mine)}), "utf-8")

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
                tail = LogTail(path, lambda: LogState(self._picks, self._not_mine))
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
        s = self._tail.state
        if s.character:
            self._xp[s.character] = (s.level, frac)

    def xp(self) -> float | None:
        """Progress at the last press; 0 once the log shows a level-up since; None = not read yet."""
        s = self._tail.state if self._tail else None
        if not s or s.character not in self._xp:
            return None
        level, frac = self._xp[s.character]
        return 0.0 if s.level > level else frac

    def prices(self) -> dict:
        self._want("price")
        return self.rates
