"""The user's own reusable keys (data/my_keys.json), shown first in the simple editor's library."""
from __future__ import annotations

import json
import threading
import uuid

from . import paths

FILE = paths.DATA / "my_keys.json"
_lock = threading.Lock()


def load() -> list[dict]:
    """[{id, name, words, key}]. Hand-written entries may leave out id and words."""
    try:
        items = json.loads(FILE.read_text("utf-8"))
    except FileNotFoundError:
        return []
    if not isinstance(items, list):
        raise ValueError("my_keys.json must be a list")
    return [{"id": i.get("id") or i["name"], "name": i["name"], "words": i.get("words", ""), "key": i["key"]}
            for i in items if isinstance(i, dict) and i.get("name") and isinstance(i.get("key"), dict)]


def _save(items: list[dict]):
    tmp = FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(items, indent=2, ensure_ascii=False), "utf-8")
    tmp.replace(FILE)


def add(name: str, key: dict) -> list[dict]:
    """Save a key; the same name again replaces it."""
    with _lock:
        items = load()  # a damaged file raises here, so it is never overwritten
        new = {"id": uuid.uuid4().hex[:8], "name": name, "words": "", "key": key}
        old = next((n for n, i in enumerate(items) if i["name"].lower() == name.lower()), None)
        if old is None:
            items.append(new)
        else:
            items[old] = {**items[old], "key": key}
        _save(items)
        return items


def remove(item_id: str) -> list[dict]:
    with _lock:
        items = [i for i in load() if i["id"] != item_id]
        _save(items)
        return items
