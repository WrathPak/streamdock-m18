"""API behind the simple editor (static/easy.html)."""
from __future__ import annotations

from functools import lru_cache
from pathlib import Path
import base64
import html
import io
import re
import urllib.parse
import urllib.request

from fastapi import APIRouter, Body, HTTPException
from fastapi.responses import Response
from PIL import Image

from . import apps, backup, desktop, games, ha_library, library, mykeys, paths, plugins, render, rules, share, starter, updates, weather, winsys
from .actions import ACTION_SCHEMA
from .engine import Engine
from .store import POSITIONS
from .widgets import WIDGET_SCHEMA

UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) M18Deck/1.0"}


def _fetch(url: str, limit: int) -> tuple[bytes, str]:
    if not url.lower().startswith(("http://", "https://")):
        raise ValueError("not a web address")
    with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=6) as r:
        return r.read(limit), r.geturl()


def _site(url: str) -> dict:
    """A key for a website, with its own name and logo when it has them."""
    url = url.strip()
    if not re.match(r"^https?://", url, re.I):
        url = "https://" + url
    host = (urllib.parse.urlparse(url).hostname or "").removeprefix("www.")
    if "." not in host and host != "localhost":
        raise HTTPException(400, "That doesn't look like a web address.")
    label = host.split(".")[-2].capitalize() if "." in host else host
    key = {"label": label, "icon": "fluent:globe", "icon_color": "sky", "action": {"type": "url", "url": url}}
    page, base = "", url
    try:
        raw, base = _fetch(url, 600_000)
        page = raw.decode("utf-8", "replace")
    except Exception:
        pass
    m = re.search(r'<meta[^>]+property=["\']og:site_name["\'][^>]+content=["\']([^"\']{2,14})["\']', page, re.I)
    if m:
        key["label"] = html.unescape(m[1])
    found = []
    for tag in re.findall(r"<link\b[^>]*>", page, re.I):
        at = {k.lower(): html.unescape(v) for k, v in re.findall(r'([\w-]+)\s*=\s*["\']([^"\']*)["\']', tag)}
        if "icon" in at.get("rel", "").lower() and at.get("href") and "svg" not in at["href"] + at.get("type", ""):
            size = int((re.findall(r"\d+", at.get("sizes", "")) or ["180" if "apple" in at["rel"] else "16"])[0])
            found.append((size, urllib.parse.urljoin(base, at["href"])))
    tries = [u for _, u in sorted(found, reverse=True)[:3]]
    tries += [urllib.parse.urljoin(base, p) for p in ("/apple-touch-icon.png", "/favicon.ico")]
    for u in tries:
        try:
            im = Image.open(io.BytesIO(_fetch(u, 2_000_000)[0])).convert("RGBA")
        except Exception:
            continue
        if im.width < 16:
            continue
        im.thumbnail((256, 256))
        name = "site-" + re.sub(r"[^\w.-]", "_", host) + ".png"
        im.save(paths.IMAGES / name)
        key["icon"] = name
        break
    return key


@lru_cache(256)
def _product(path: str) -> str:
    try:
        return winsys.product_name(path)
    except OSError:
        return ""


def _spec(d: dict) -> dict:
    return {k: {"desc": v["desc"], "params": {p: {"kind": kind, "desc": desc} for p, (kind, desc) in v["params"].items()}}
            for k, v in d.items()}


def router(engine: Engine) -> APIRouter:
    r = APIRouter(prefix="/api/easy")
    store = engine.store

    def png(im: Image.Image, cache="no-store") -> Response:
        return Response(render.to_png(im), media_type="image/png", headers={"Cache-Control": cache})

    def sheet(keys: dict) -> Image.Image:
        gap, n = 8, 64
        im = Image.new("RGB", (5 * n + 6 * gap, 3 * n + 4 * gap), "#101216")
        for pos in POSITIONS:
            im.paste(engine.render_pos(keys.get(pos)), (gap + int(pos[3]) * (n + gap), gap + int(pos[1]) * (n + gap)))
        return im

    @r.get("/status")
    def status():
        s = store.settings
        return {"welcomed": bool(s.get("welcomed")), "autostart": desktop.autostart(),
                "vendor_running": desktop.vendor_running(), "weather": s.get("weather"), "idle": s.get("idle"),
                "home": s.get("home_scene"), "ha": engine.ha.configured, "plugins": plugins.status(), "addons": plugins.DIR.is_dir(),
                "version": updates.VERSION, "update": engine.updates.available, "update_page": updates.PAGE,
                "check_updates": s.get("check_updates", True)}

    @r.post("/check-update")
    def check_update():
        try:
            engine.updates.check()
        except Exception:
            raise HTTPException(502, "Couldn't reach GitHub. Try again later.") from None
        return status()

    @r.post("/autostart/{on}")
    def set_autostart(on: bool):
        desktop.set_autostart(on)
        return status()

    @r.post("/close-vendor")
    def close_vendor():
        desktop.close_vendor()
        return {"ok": True}

    # ---------- backups ----------
    @r.get("/backups")
    def backups():
        return backup.listing()

    @r.post("/backups")
    def save_backup(body: dict = Body(...)):
        """{"name": ...} -> saves every screen, setting, My key, add-on and picture."""
        backup.create(store, str(body.get("name") or ""))
        return backup.listing()

    @r.delete("/backups/{bid}")
    def delete_backup(bid: str):
        try:
            backup.delete(bid)
        except KeyError:
            raise HTTPException(404)
        return backup.listing()

    @r.post("/backups/{bid}/load")
    def load_backup(bid: str):
        """Replace the whole deck with a backup. The deck as it was is saved first."""
        try:
            return backup.restore(engine, bid)
        except KeyError:
            raise HTTPException(404, "That backup is gone.")
        except OSError:
            raise HTTPException(500, "Couldn't load the backup. Your deck wasn't changed.")
        except Exception:
            raise HTTPException(400, "That backup is damaged. Your deck wasn't changed.")

    @r.post("/start-over")
    def start_over():
        """Replace the whole deck with what a new install starts with. It is saved first."""
        try:
            return backup.start_over(engine)
        except OSError:
            raise HTTPException(500, "Couldn't start over. Your deck wasn't changed.")

    @r.post("/pick/{on}")
    def pick(on: bool):
        engine.pick_mode(on)
        return engine.picked

    # ---------- what can go on a key ----------
    @r.get("/library")
    def lib():
        return {"sections": library.basics(), "icons": [{"code": c, "words": w} for c, w in library.ICONS],
                "colors": render.ACCENTS, "actions": _spec(ACTION_SCHEMA), "widgets": _spec(WIDGET_SCHEMA),
                "addons": plugins.keys(),
                "rules": [{"type": t, "name": n, "params": ps} for t, (n, ps) in rules.RULES.items()]}

    @r.post("/plugins/reload")
    def reload_plugins():
        """Load data/plugins again (after adding or editing an add-on)."""
        out = plugins.load()
        engine.refresh_widgets()
        return out

    @r.get("/my-keys")
    def my_keys():
        try:
            return mykeys.load()
        except ValueError as e:
            raise HTTPException(500, f"my_keys.json can't be read: {e}")

    @r.post("/my-keys")
    def add_my_key(body: dict = Body(...)):
        """{"name": ..., "key": {...}}. The same name again replaces it."""
        name = str(body.get("name") or "").strip()[:40]
        if not name or not isinstance(body.get("key"), dict):
            raise HTTPException(400, "Give the button a name.")
        try:
            return mykeys.add(name, body["key"])
        except ValueError as e:
            raise HTTPException(500, f"my_keys.json can't be read: {e}")

    @r.delete("/my-keys/{item_id}")
    def remove_my_key(item_id: str):
        return mykeys.remove(item_id)

    @r.get("/ha")
    def home_assistant():
        try:
            return ha_library.sections(engine.ha)
        except Exception:
            raise HTTPException(502, "Couldn't reach Home Assistant.")

    @r.get("/pc")
    def pc():
        return {"games": library.game_items(), "apps": library.app_items(engine.running_exes()), "app_volume": library.app_volume_items()}

    @r.get("/icon.png")
    def icon(src: str, color: str = ""):
        """Just the picture, on a transparent background (for lists in the editor)."""
        if src.startswith("steam:"):
            im = render._load_image(src)
            im = render._cover(im, 96) if im else None
        else:
            im = render._icon_image(src, render.ACCENTS.get(color, color) or "#ffffff", 128)
        if im is None:
            raise HTTPException(404)
        return png(im, "max-age=600")

    @r.post("/site")
    def site(body: dict = Body(...)):
        return _site(body.get("url") or "")

    @r.get("/outputs")
    def outputs():
        real = set(starter.real_outputs())
        return [{"name": d["name"], "likely": d["name"] in real} for d in winsys.audio_outputs()]

    @r.post("/output-key")
    def output_key(body: dict = Body(...)):
        return starter.output_key(body.get("names") or None)

    @r.get("/places")
    def places(name: str):
        try:
            return weather.find_places(name)
        except Exception:
            raise HTTPException(502, "Couldn't reach the weather service. Check your internet connection.")

    # ---------- screens ----------
    @r.get("/keys/{sid}")
    def keys(sid: str, size: int = 160):
        """All 15 keys of a screen as pictures, in one request."""
        if sid not in store.scenes:
            raise HTTPException(404)
        ks = engine.scene_keys(sid)
        return {p: "data:image/png;base64," + base64.b64encode(
            render.to_png(engine.render_pos(ks.get(p), size=max(64, min(256, size))))).decode() for p in POSITIONS}

    @r.get("/gallery")
    def gallery():
        ready = [{"id": pid, "name": p["name"], "description": p.get("description", ""), "installed": pid in store.scenes}
                 for pid, p in starter.presets().items() if p.get("rotation") is not False]
        ready += [{"id": pid, "name": n, "description": d, "installed": pid in store.scenes} for pid, n, d in (
            ("home", "Home", "Weather, clock, date, volume and play / pause."),
            ("apps", "Apps", "Browser, Steam, files and Discord."),
            ("games", "Games", "Your games, most played first."),
            ("media", "Media", "Music, volume and app mixer."),
            ("desktop", "Desktop", "Copy, paste, screenshots, windows."))]
        by_game = {g: pid for pid, p in starter.presets().items() for g in p.get("games", [])}
        have = {g: s["id"] for s in store.scenes.values() for g in s.get("games", [])}
        return {"ready": ready, "games": [
            {"id": g["id"], "name": g["name"], "store": g["store"], "icon": g.get("image") or g.get("icon"),
             "ready_made": by_game.get(g["id"]), "screen": have.get(g["id"])} for g in games.installed(refresh=True)]}

    @r.get("/gallery/{pid}.png")
    def gallery_png(pid: str):
        try:
            s = starter.make(pid)
        except KeyError:
            raise HTTPException(404)
        d = s.get("defaults", {})
        return png(sheet({p: {**d, **k} for p, k in s["keys"].items()}), "max-age=60")

    @r.get("/thumb/{sid}.png")
    def thumb(sid: str):
        """A small picture of one of the user's screens. The editor adds ?v= to get a fresh one."""
        if sid not in store.scenes:
            raise HTTPException(404)
        return png(sheet(engine.scene_keys(sid)), "max-age=3600")

    @r.get("/open-programs")
    def open_programs():
        """Programs with a window right now, for "show this screen when ... is open"."""
        out = {}
        skip = {*store.settings.get("ignore_apps", []), "systemsettings.exe", "nvidia overlay.exe", "textinputhost.exe"}
        for hwnd in winsys._windows_in_z_order():
            path = winsys.window_path(hwnd)
            exe = Path(path).name.lower()
            if exe and exe not in out and exe not in skip:
                full = "\\" in path
                out[exe] = {"exe": exe, "name": (full and _product(path)) or winsys.window_title(hwnd),
                            "icon": f"exe:{path}" if full else "fluent:E737"}
        return list(out.values())

    @r.post("/home/{sid}")
    def set_home(sid: str):
        """Make this the home screen: where the deck's middle button goes."""
        try:
            engine.set_home(sid)
        except KeyError:
            raise HTTPException(404)
        return {"home": sid}

    @r.post("/screens")
    def add_screen(body: dict = Body(...)):
        """{"kind": "ready"|"game"|"app"|"blank", "id": ..., "name": ...} -> {"id"} of the new screen."""
        kind, i = body.get("kind"), body.get("id") or ""
        if kind == "ready":
            try:
                return {"id": starter.add(store, i)}
            except KeyError:
                raise HTTPException(404)
        if kind == "game":
            g = games.get(i)
            if not g:
                raise HTTPException(404, "That game isn't installed any more.")
            have = next((s["id"] for s in store.scenes.values() if i in s.get("games", [])), None)
            pid = next((p for p, s in starter.presets().items() if i in s.get("games", [])), None)
            if have or pid:
                return {"id": have or starter.add(store, pid)}
            scene = {**starter.game_screen(g["name"], starter.game_key(g)), "games": [i]}
        elif kind == "app":
            a = next((a for a in apps.installed() if a["id"] == i), None)
            if not a:
                raise HTTPException(404)
            scene = {"name": a["name"], "defaults": {"bg": "#000000"}, "apps": [a["exe"]] if a["exe"] else [],
                     "keys": {"r0c0": apps.key_for(a)}}
        else:
            scene = {"name": (body.get("name") or "New screen")[:40], "defaults": {"bg": "#000000"}, "keys": {}}
        sid = store.free_id(re.sub(r"[^a-z0-9]+", "-", scene["name"].lower()).strip("-")[:40] or "screen")
        store.save(sid, scene)
        return {"id": sid}

    @r.get("/export/{sid}")
    def export(sid: str):
        if sid not in store.scenes:
            raise HTTPException(404)
        return share.export(store, sid)

    @r.post("/import")
    def import_(pack: dict = Body(...)):
        try:
            return share.import_pack(store, pack)
        except HTTPException:
            raise
        except ValueError as e:
            raise HTTPException(400, str(e))
        except Exception:
            raise HTTPException(400, "That file is damaged.")

    return r
