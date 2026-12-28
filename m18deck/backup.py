"""Backups of the whole deck: screens, settings, My keys, add-ons and pictures.

Each one is a zip in data/backups. The Home Assistant token (data/secrets) is never put in a backup;
it stays where it is, so a restored deck still connects. Loading a backup or starting over saves the
deck as it is first (the last few of those are kept).
"""
from __future__ import annotations

import io
import json
import logging
import re
import threading
import time
import zipfile

from . import paths, plugins, starter, winsys
from .store import DEFAULT_SETTINGS, ID_RE

log = logging.getLogger("m18.backup")
DIR = paths.DATA / "backups"
FOLDERS = ("scenes", "images", "plugins")
FILES = ("settings.json", "my_keys.json")
AUTO = "Before "  # names of the backups made automatically
KEEP_AUTO = 5
_lock = threading.RLock()


def _files():
    for d in FOLDERS:
        yield from (f for f in (paths.DATA / d).rglob("*") if f.is_file() and "__pycache__" not in f.parts)
    yield from (f for n in FILES if (f := paths.DATA / n).is_file())


def _path(bid: str):
    f = DIR / f"{bid}.zip"
    if not re.fullmatch(r"\d{8}-\d{6}(-\d+)?", bid) or not f.is_file():
        raise KeyError(bid)
    return f


def _read(f) -> dict[str, bytes]:
    """Everything in a backup, checked before anything on the deck is touched."""
    out = {}
    with zipfile.ZipFile(f) as z:
        for n in z.namelist():
            parts = n.split("/")
            if n == "backup.json":
                continue
            if any(p in ("", ".", "..") or re.search(r'[\\:]', p) for p in parts) or not (n in FILES or parts[0] in FOLDERS):
                raise ValueError(f"unexpected file {n}")
            out[n] = z.read(n)
    scenes = [n for n in out if re.fullmatch(r"scenes/[^/]+\.json", n)]
    if not scenes or "settings.json" not in out:
        raise ValueError("no screens or settings")
    for n in [*scenes, "settings.json"]:
        if not isinstance(json.loads(out[n].decode("utf-8")), dict):
            raise ValueError(f"{n} is damaged")
    return out


def listing() -> list[dict]:
    out = []
    for f in sorted(DIR.glob("*.zip"), reverse=True):
        try:
            with zipfile.ZipFile(f) as z:
                m = json.loads(z.read("backup.json"))
            out.append({"id": f.stem, "name": m["name"], "time": m["time"], "screens": m["screens"], "auto": m["auto"]})
        except Exception:
            log.warning("unreadable backup %s", f.name)
    return out


def create(store, name: str = "", auto: bool = False) -> dict:
    with _lock, store._lock:
        DIR.mkdir(exist_ok=True)
        now = time.time()
        base = bid = time.strftime("%Y%m%d-%H%M%S", time.localtime(now))
        n = 2
        while (DIR / f"{bid}.zip").exists():
            bid, n = f"{base}-{n}", n + 1
        meta = {"name": name.strip()[:60] or "My deck", "time": now, "screens": len(store.scenes), "auto": auto}
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
            z.writestr("backup.json", json.dumps(meta))
            for f in _files():
                z.write(f, f.relative_to(paths.DATA).as_posix())
        tmp = DIR / f"{bid}.tmp"
        tmp.write_bytes(buf.getvalue())
        _read(tmp)  # never keep one that couldn't be loaded again
        tmp.replace(DIR / f"{bid}.zip")
        if auto:
            for b in [b for b in listing() if b["auto"]][KEEP_AUTO:]:
                delete(b["id"])
        return {"id": bid, **meta}


def delete(bid: str):
    _path(bid).unlink()


def _write(files: dict[str, bytes]):
    for f in list(_files()):
        if f.relative_to(paths.DATA).as_posix() not in files:
            f.unlink()
    for n, data in files.items():
        f = paths.DATA / n
        if not f.is_file() or f.read_bytes() != data:
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_bytes(data)


def _swap(engine, files: dict[str, bytes], why: str) -> dict:
    store = engine.store
    s = json.loads(files["settings.json"].decode("utf-8"))
    web = store.settings.get("web", DEFAULT_SETTINGS["web"])
    if s.get("web", DEFAULT_SETTINGS["web"]) != web:  # the page is open on this port
        files["settings.json"] = json.dumps({**s, "web": web}, indent=2, ensure_ascii=False).encode("utf-8")
    with _lock, engine.lock, store._lock:
        saved = create(store, why, auto=True)
        try:
            _write(files)
        except OSError:
            log.exception("couldn't finish; putting the deck back")
            _write(_read(_path(saved["id"])))
            raise
        finally:
            store.reload(force=True)
    plugins.load()
    engine.after_restore()
    return saved


def restore(engine, bid: str) -> dict:
    return _swap(engine, _read(_path(bid)), AUTO + "loading a backup")


def start_over(engine) -> dict:
    """The deck a new user gets: basic screens and default settings, with no My keys or add-ons."""
    winsys._com()
    scenes, settings = starter.basic()
    assert all(ID_RE.match(i) for i in scenes)
    files = {f"scenes/{i}.json": json.dumps(s, indent=2, ensure_ascii=False).encode("utf-8") for i, s in scenes.items()}
    files["settings.json"] = json.dumps(settings, indent=2, ensure_ascii=False).encode("utf-8")
    return _swap(engine, files, AUTO + "starting over")
