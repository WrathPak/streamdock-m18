"""Installed apps (the same list as the Start menu, Store apps included) and their icons."""
from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import logging
import os
import re
import threading
import time
import uuid

from PIL import Image

from . import winsys

log = logging.getLogger("m18.apps")
JUNK = re.compile(r"uninstall|readme|read me|\bhelp\b|documentation|\bdocs?\b|manual|licen[sc]e|eula|website|"
                  r"web site|release notes|support cent|what'?s new|changelog|reset .*config|\bfaq\b|getting started", re.I)
CACHE_S = 120
_lock = threading.Lock()
_cache: dict = {"t": 0.0, "apps": []}


def installed(refresh: bool = False) -> list[dict]:
    """[{name, id, exe, path}] sorted by name. `id` launches it via shell:AppsFolder\\<id>."""
    with _lock:
        if refresh or time.time() - _cache["t"] > CACHE_S:
            try:
                _cache.update(t=time.time(), apps=_scan())
            except Exception:
                log.exception("app list")
        return _cache["apps"]


def _scan() -> list[dict]:
    import comtypes.client
    winsys._com()
    items = comtypes.client.CreateObject("Shell.Application", dynamic=True).NameSpace("shell:AppsFolder").Items()
    out: dict[str, dict] = {}
    for i in range(items.Count):
        it = items.Item(i)
        name, aid = it.Name or "", it.Path or ""
        target = it.ExtendedProperty("System.Link.TargetParsingPath") or ""
        if not name or JUNK.search(name) or "://" in aid:
            continue
        if target and not target.lower().endswith(".exe"):
            continue
        exe = os.path.basename(target).lower()
        if exe == "update.exe":  # self-updating apps (Slack etc.) start through an updater stub
            exe = name.replace(" ", "").lower() + ".exe"
        app = {"name": name, "id": aid, "exe": exe, "path": target}
        # one entry per program: "REAPER" rather than its four special start modes
        k = target.lower() or aid.lower()
        if k not in out or len(name) < len(out[k]["name"]):
            out[k] = app
    return sorted(out.values(), key=lambda a: a["name"].lower())


def find(*names: str) -> dict | None:
    """First installed app matching any of these names (exact first, then prefix)."""
    apps = installed()
    for n in names:
        n = n.lower()
        for test in (lambda a: a["name"].lower() == n, lambda a: a["name"].lower().startswith(n)):
            hit = next((a for a in apps if test(a)), None)
            if hit:
                return hit
    return None


def key_for(app: dict, label: str | None = None) -> dict:
    """A deck key that opens the app, or switches to it when it's already open."""
    act = {"type": "launch", "path": "shell:AppsFolder\\" + app["id"], "focus_if_running": True}
    if app["exe"]:
        act["exe"] = app["exe"]
    return {"icon": "app:" + app["id"], "label": label or app["name"], "action": act}


# ---------------- icons ----------------
class _SIZE(ctypes.Structure):
    _fields_ = [("cx", ctypes.c_long), ("cy", ctypes.c_long)]


class _BMIH(ctypes.Structure):
    _fields_ = [("biSize", wt.DWORD), ("biWidth", wt.LONG), ("biHeight", wt.LONG), ("biPlanes", wt.WORD),
                ("biBitCount", wt.WORD), ("biCompression", wt.DWORD), ("biSizeImage", wt.DWORD),
                ("biXPelsPerMeter", wt.LONG), ("biYPelsPerMeter", wt.LONG), ("biClrUsed", wt.DWORD),
                ("biClrImportant", wt.DWORD)]


_IID_FACTORY = (ctypes.c_byte * 16).from_buffer_copy(uuid.UUID("bcc18b79-ba16-442f-80c4-8a59c30c463b").bytes_le)
_ICON_ONLY, _BIGGER_OK = 0x4, 0x1
_gdi = ctypes.WinDLL("gdi32")
_gdi.DeleteObject.argtypes = [wt.HANDLE]
_gdi.GetObjectW.argtypes = [wt.HANDLE, ctypes.c_int, ctypes.c_void_p]
_gdi.GetDIBits.argtypes = [wt.HDC, wt.HANDLE, wt.UINT, wt.UINT, ctypes.c_void_p, ctypes.c_void_p, wt.UINT]
_gdi.CreateCompatibleDC.argtypes = [wt.HDC]
_gdi.CreateCompatibleDC.restype = wt.HDC
_gdi.DeleteDC.argtypes = [wt.HDC]
_shell = ctypes.WinDLL("shell32")
_shell.SHCreateItemFromParsingName.argtypes = [wt.LPCWSTR, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p]


def shell_icon(target: str, size: int = 256) -> Image.Image | None:
    """High-resolution icon of a file, or of an app ('shell:AppsFolder\\<id>'), as Explorer shows it."""
    winsys._com()
    ptr = ctypes.c_void_p()
    if _shell.SHCreateItemFromParsingName(target, None, ctypes.byref(_IID_FACTORY), ctypes.byref(ptr)) or not ptr:
        return None
    vt = ctypes.cast(ctypes.cast(ptr, ctypes.POINTER(ctypes.c_void_p))[0], ctypes.POINTER(ctypes.c_void_p))
    get_image = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, _SIZE, ctypes.c_int, ctypes.POINTER(wt.HANDLE))(vt[3])
    release = ctypes.WINFUNCTYPE(ctypes.c_ulong, ctypes.c_void_p)(vt[2])
    hbm = wt.HANDLE()
    try:
        if get_image(ptr, _SIZE(size, size), _ICON_ONLY | _BIGGER_OK, ctypes.byref(hbm)) or not hbm:
            return None
    finally:
        release(ptr)
    dc = _gdi.CreateCompatibleDC(None)
    try:
        bi = _BMIH(biSize=ctypes.sizeof(_BMIH))
        if not _gdi.GetDIBits(dc, hbm, 0, 0, None, ctypes.byref(bi), 0):
            return None
        w, h = bi.biWidth, abs(bi.biHeight)
        bi = _BMIH(biSize=ctypes.sizeof(_BMIH), biWidth=w, biHeight=-h, biPlanes=1, biBitCount=32)
        buf = ctypes.create_string_buffer(w * h * 4)
        if not _gdi.GetDIBits(dc, hbm, 0, h, buf, ctypes.byref(bi), 0):
            return None
    finally:
        _gdi.DeleteDC(dc)
        _gdi.DeleteObject(hbm)
    # the bitmap has premultiplied alpha
    im = Image.frombuffer("RGBa", (w, h), buf.raw, "raw", "BGRa", 0, 1).convert("RGBA")
    if im.getextrema()[3][1] == 0:  # old icons without an alpha channel
        im.putalpha(255)
    return im
