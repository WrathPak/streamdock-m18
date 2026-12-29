"""Local web server: editor UI at / and a JSON API at /api (docs at /docs).

Bound to 127.0.0.1 only. Requests with a foreign Origin or Host are refused, because
actions can launch programs and run commands.
"""
from __future__ import annotations

import base64
import copy
import re
import threading
from pathlib import Path

import uvicorn
from fastapi import Body, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles

from . import easy_api, paths, render, rules, steam, updates, winsys
from .actions import ACTION_SCHEMA
from .engine import Engine
from .store import POSITIONS
from .widgets import WIDGET_SCHEMA

KEY_FIELDS = {
    "label": "Text on the button (\\n for a 2nd line).",
    "icon": "Emoji/glyph (🔊, ▶), image file in data/images, absolute path, 'exe:C:\\\\path\\\\app.exe' (app icon) or 'steam:<appid>'.",
    "image": "Full-bleed background image (same sources as icon).",
    "bg": "Background colour #rrggbb.", "fg": "Text colour #rrggbb.",
    "font_size": "Label size in px at 64x64 (default 13 with icon, 16 without).",
    "label_pos": "bottom | middle | top | none",
    "action": "Action run on press (see actions).",
    "hold_action": "Optional action run on long-press (then 'action' runs on short release).",
    "widget": "Optional live content {type, ...} that overrides the label (see widgets).",
    "when": "Optional list of looks used while something is true: [{if: {type, ...}, bg, color, label}]. "
            "The first true one wins (see rules).",
}
SCENE_FIELDS = {
    "name": "Display name.", "description": "What it's for.",
    "apps": "List of exe names (lowercase). When one of these is focused, this scene shows automatically.",
    "keys": "Map of position r{row}c{col} (r0c0 top-left .. r2c4 bottom-right) -> key.",
    "defaults": "Key fields applied to every key in the scene (e.g. bg).",
    "aux": "Optional per-scene override of the 3 bottom buttons: {left|middle|right: {label, press, hold}}.",
    "led_color": "Optional LED strip colour while this scene shows (#rrggbb or 'off').",
    "rotation": "false = hidden from left/right cycling (only reachable from a button's scene action).",
}


def create_app(engine: Engine) -> FastAPI:
    app = FastAPI(title="M18 Deck", version=updates.VERSION,
                  description="Control and design scenes for the Mirabox M18. See /api/schema for the scene format.")
    store = engine.store

    @app.middleware("http")
    async def local_only(request: Request, call_next):
        host = (request.headers.get("host") or "").split(":")[0]
        origin = request.headers.get("origin")
        if host not in ("127.0.0.1", "localhost"):
            return JSONResponse({"detail": "bad host"}, 403)
        if origin and not re.match(r"^https?://(127\.0\.0\.1|localhost)(:\d+)?$", origin):
            return JSONResponse({"detail": "cross-origin requests refused"}, 403)
        return await call_next(request)

    # ---------- UI ----------
    @app.get("/", include_in_schema=False)
    def index():
        return easy() if store.settings.get("mode") == "simple" else advanced()

    @app.get("/easy", include_in_schema=False)
    def easy():
        return FileResponse(paths.STATIC / "easy.html", headers={"Cache-Control": "no-store"})

    @app.get("/advanced", include_in_schema=False)
    def advanced():
        return FileResponse(paths.STATIC / "index.html", headers={"Cache-Control": "no-store"})

    app.include_router(easy_api.router(engine))

    app.mount("/static", StaticFiles(directory=paths.STATIC), name="static")

    # ---------- state & control ----------
    @app.get("/api/state")
    def state():
        return engine.state()

    @app.get("/api/schema")
    def schema():
        def spec(d):
            return {k: {"desc": v["desc"], "params": {p: {"kind": kind, "desc": desc}
                                                     for p, (kind, desc) in v["params"].items()}}
                    for k, v in d.items()}
        return {"positions": POSITIONS, "aux_buttons": ["left", "middle", "right"],
                "key_size_px": 64, "scene_fields": SCENE_FIELDS, "key_fields": KEY_FIELDS,
                "actions": spec(ACTION_SCHEMA), "widgets": spec(WIDGET_SCHEMA),
                "rules": {t: {"desc": n, "params": {p: {"kind": k, "default": d} for p, k, d in ps}}
                          for t, (n, ps) in rules.RULES.items()}}

    @app.post("/api/show/{sid}")
    def show(sid: str):
        """Show a scene on the device right now (until Back / app switch)."""
        try:
            engine.show_scene(sid)
        except KeyError:
            raise HTTPException(404, f"no scene {sid}")
        return engine.state()

    @app.post("/api/base/{sid}")
    def set_base(sid: str):
        engine.set_base(sid)
        return engine.state()

    @app.post("/api/back")
    def back():
        engine.back()
        return engine.state()

    @app.post("/api/home")
    def home():
        engine.home()
        return engine.state()

    @app.post("/api/auto/{on}")
    def auto(on: bool):
        engine.set_auto(on)
        return engine.state()

    @app.post("/api/brightness/{pct}")
    def brightness(pct: int):
        engine.set_brightness(pct)
        return engine.state()

    @app.post("/api/led/brightness/{pct}")
    def led_brightness(pct: int):
        """LED light strip brightness (independent of the button screens)."""
        engine.set_led_brightness(pct)
        return engine.state()

    @app.post("/api/led/color")
    def led_color(body: dict = Body(...)):
        """{"color": "#rrggbb" | "off"}: global strip colour (scenes can override with led_color)."""
        try:
            engine.set_led_color(body.get("color", ""))
        except ValueError as e:
            raise HTTPException(400, str(e))
        return engine.state()

    @app.post("/api/press/{button}")
    def press(button: str, hold: bool = False):
        """Simulate pressing r0c0..r2c4 or aux:left|middle|right on the current scene."""
        if button not in POSITIONS and button not in ("aux:left", "aux:middle", "aux:right"):
            raise HTTPException(400, "bad button")
        engine.press(button, hold)
        return {"ok": True}

    @app.post("/api/run")
    def run(action: dict = Body(...)):
        """Run an action immediately (for testing)."""
        if action.get("type") not in ACTION_SCHEMA:
            raise HTTPException(400, "unknown action type")
        engine._q.put(action)
        return {"ok": True}

    @app.get("/api/preview.png")
    def preview_current():
        return Response(engine.preview_png(), media_type="image/png", headers={"Cache-Control": "no-store"})

    # ---------- scenes ----------
    @app.get("/api/scenes")
    def scenes():
        return {"scenes": store.list(), "errors": store.errors}

    @app.get("/api/scenes/{sid}")
    def get_scene(sid: str):
        s = store.get(sid)
        if not s:
            raise HTTPException(404)
        return s

    @app.put("/api/scenes/{sid}")
    def put_scene(sid: str, scene: dict = Body(...)):
        """Create or replace a whole scene."""
        try:
            store.save(sid, scene)
        except ValueError as e:
            raise HTTPException(400, str(e))
        return store.get(sid)

    @app.delete("/api/scenes/{sid}")
    def delete_scene(sid: str):
        store.delete(sid)
        return {"ok": True}

    @app.put("/api/scenes/{sid}/keys/{pos}")
    def put_key(sid: str, pos: str, key: dict = Body(...)):
        s = store.get(sid)
        if not s:
            raise HTTPException(404)
        if pos not in POSITIONS:
            raise HTTPException(400, "bad position")
        s["keys"][pos] = key
        store.save(sid, s)
        return store.get(sid)

    @app.delete("/api/scenes/{sid}/keys/{pos}")
    def delete_key(sid: str, pos: str):
        s = store.get(sid)
        if not s:
            raise HTTPException(404)
        s["keys"].pop(pos, None)
        store.save(sid, s)
        return store.get(sid)

    @app.post("/api/scenes/{sid}/swap")
    def swap_keys(sid: str, a: str, b: str):
        s = store.get(sid)
        if not s or a not in POSITIONS or b not in POSITIONS:
            raise HTTPException(400)
        ka, kb = s["keys"].pop(a, None), s["keys"].pop(b, None)
        if ka:
            s["keys"][b] = ka
        if kb:
            s["keys"][a] = kb
        store.save(sid, s)
        return store.get(sid)

    @app.get("/api/scenes/{sid}/preview.png")
    def scene_preview(sid: str):
        if sid not in store.scenes:
            raise HTTPException(404)
        return Response(engine.preview_png(sid), media_type="image/png", headers={"Cache-Control": "no-store"})

    @app.get("/api/scenes/{sid}/keys/{pos}.png")
    def key_png(sid: str, pos: str):
        k = engine.scene_keys(sid).get(pos)
        return Response(render.to_png(engine.render_pos(k)), media_type="image/png",
                        headers={"Cache-Control": "no-store"})

    @app.post("/api/render.png")
    def render_draft(key: dict = Body(...)):
        """Render an unsaved key definition (for previews while editing)."""
        return Response(render.to_png(engine.render_pos(key)), media_type="image/png")

    # ---------- settings ----------
    @app.get("/api/settings")
    def get_settings():
        return store.settings

    @app.patch("/api/settings")
    def patch_settings(patch: dict = Body(...)):
        store.update_settings(patch)
        if "brightness" in patch:
            engine.device.set_brightness(int(patch["brightness"]))
        if "auto_switch" in patch:
            engine.auto_switch = bool(patch["auto_switch"])
        if "led" in patch:
            if "brightness" in patch["led"]:
                engine.device.set_led_brightness(int(patch["led"]["brightness"]))
            engine._apply_led()
        engine.refresh_widgets()
        return store.settings

    # ---------- system awareness ----------
    @app.get("/api/apps/recent")
    def recent_apps():
        return {"foreground": engine.foreground,
                "recent": list(reversed(list(engine.recent_apps.values())))}

    @app.get("/api/apps/running")
    def running_apps():
        import psutil
        seen = {}
        for p in psutil.process_iter(["name", "exe"]):
            n = (p.info["name"] or "").lower()
            if n.endswith(".exe") and n not in seen and p.info.get("exe") and "\\windows\\" not in p.info["exe"].lower():
                seen[n] = p.info["exe"]
        return {"apps": [{"exe": k, "path": v} for k, v in sorted(seen.items())]}

    @app.get("/api/apps/audio")
    def audio_apps():
        return {"apps": winsys.audio_apps()}

    @app.get("/api/steam/games")
    def steam_games(exes: bool = False):
        games = steam.installed_games()
        if exes:
            for g in games:
                g["exes"] = steam.guess_exes(g["install_path"])
        return {"games": games}

    # ---------- images ----------
    @app.get("/api/images")
    def images():
        return {"images": sorted(p.name for p in paths.IMAGES.iterdir() if p.is_file())}

    @app.get("/api/images/{name}")
    def image(name: str):
        p = paths.IMAGES / Path(name).name
        if not p.exists():
            raise HTTPException(404)
        return FileResponse(p)

    @app.post("/api/images")
    def upload_image(payload: dict = Body(...)):
        """{"name": "foo.png", "data_base64": "..."} -> saved to data/images/."""
        name = Path(payload["name"]).name
        if not re.match(r"^[\w.-]+\.(png|jpe?g|gif|webp|bmp|ico)$", name, re.I):
            raise HTTPException(400, "bad file name")
        data = payload["data_base64"]
        data = data.split(",", 1)[1] if data.startswith("data:") else data
        (paths.IMAGES / name).write_bytes(base64.b64decode(data))
        engine.refresh_widgets()
        return {"name": name}

    return app


def pick_port(engine: Engine) -> int:
    """The usual port, or the next free one if another program has it."""
    import os
    import socket
    first = int(os.environ.get("M18DECK_PORT") or engine.store.settings.get("web", {}).get("port", 5560))
    for port in range(first, first + 20):
        with socket.socket() as s:
            try:
                s.bind(("127.0.0.1", port))
                return port
            except OSError:
                continue
    return first


def serve(engine: Engine, port: int) -> uvicorn.Server:
    config = uvicorn.Config(create_app(engine), host="127.0.0.1", port=port,
                            log_level="warning", access_log=False, log_config=None)  # None: pythonw has no stdout
    server = uvicorn.Server(config)
    threading.Thread(target=server.run, name="m18-web", daemon=True).start()
    return server
