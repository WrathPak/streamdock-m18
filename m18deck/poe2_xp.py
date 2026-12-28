"""Reads how full the Path of Exile 2 XP bar is, from the screen.

GGG allows reading the screen only ONCE PER MANUAL KEY PRESS. Call read_window() only from the
poe2_xp key action: never from a widget, a timer or a loop. Only the bar's thin strip is copied, it is
never saved, and nothing is ever sent to the game.
"""
from __future__ import annotations

import ctypes
from ctypes import wintypes as w

from PIL import Image

# Measured at 3440x1440. The HUD scales with window height, and the bar sits a fixed (scaled)
# distance from both sides.
REF_H, SIDE, TOP, BOTTOM = 1440, 770, 1416, 1431
FRAME_ROWS, FILL_ROWS = (1417, 1418), (1427, 1428, 1429)
MAX_GAP = 9  # segment marks interrupt the fill for ~4 px


def region(width: int, height: int) -> tuple[int, int, int, int]:
    k = height / REF_H
    return round(SIDE * k), round(TOP * k), width - round(SIDE * k), round(BOTTOM * k)


def parse(strip: Image.Image, k: float) -> float | None:
    """0..1, or None when this isn't a clean view of the bar (loading screen, covered by a panel)."""
    strip = strip.convert("RGB")
    n, h = strip.size
    px = strip.load()

    def mean(x, rows):
        ys = [min(h - 1, round((r - TOP) * k)) for r in rows]
        return [sum(px[x, y][c] for y in ys) / len(ys) for c in range(3)]

    frame = [mean(x, FRAME_ROWS) for x in range(0, n, 5)]  # thin grey line above the bar
    ok = sum(55 < sum(p) / 3 < 130 and max(p) - min(p) < 30 for p in frame)
    if ok < 0.85 * len(frame):
        return None
    cols = [mean(x, FILL_ROWS) for x in range(n)]
    lit = [p[0] > 110 and p[0] - p[2] > 40 for p in cols]
    end = -1
    for x, on in enumerate(lit):
        if on:
            end = x
        elif x - end > MAX_GAP * max(k, 0.5):
            break
    rest = cols[end + 1:]
    if rest and sum(sum(p) / 3 < 100 for p in rest) < 0.9 * len(rest):
        return None  # the empty part should be dark
    return (end + 1) / n


def _grab(hwnd, box) -> Image.Image:
    """Copy just this rectangle of the window's on-screen pixels."""
    u, g = ctypes.WinDLL("user32"), ctypes.WinDLL("gdi32")
    for f, res, args in (
            (u.GetDC, w.HDC, [w.HWND]), (u.ReleaseDC, ctypes.c_int, [w.HWND, w.HDC]),
            (u.ClientToScreen, w.BOOL, [w.HWND, ctypes.POINTER(w.POINT)]),
            (g.CreateCompatibleDC, w.HDC, [w.HDC]), (g.DeleteDC, w.BOOL, [w.HDC]),
            (g.CreateCompatibleBitmap, w.HBITMAP, [w.HDC, ctypes.c_int, ctypes.c_int]),
            (g.SelectObject, w.HGDIOBJ, [w.HDC, w.HGDIOBJ]), (g.DeleteObject, w.BOOL, [w.HGDIOBJ]),
            (g.BitBlt, w.BOOL, [w.HDC] + [ctypes.c_int] * 4 + [w.HDC, ctypes.c_int, ctypes.c_int, w.DWORD]),
            (g.GetBitmapBits, w.LONG, [w.HBITMAP, w.LONG, ctypes.c_void_p])):
        f.restype, f.argtypes = res, args
    x0, y0, x1, y1 = box
    W, H = x1 - x0, y1 - y0
    o = w.POINT(0, 0)
    u.ClientToScreen(hwnd, ctypes.byref(o))
    screen = u.GetDC(None)
    mem = g.CreateCompatibleDC(screen)
    bmp = g.CreateCompatibleBitmap(screen, W, H)
    old = g.SelectObject(mem, bmp)
    try:
        if not g.BitBlt(mem, 0, 0, W, H, screen, o.x + x0, o.y + y0, 0x00CC0020):  # SRCCOPY
            raise OSError("BitBlt failed")
        buf = ctypes.create_string_buffer(W * H * 4)
        g.GetBitmapBits(bmp, len(buf), buf)
    finally:
        g.SelectObject(mem, old)
        g.DeleteObject(bmp)
        g.DeleteDC(mem)
        u.ReleaseDC(None, screen)
    return Image.frombuffer("RGB", (W, H), buf, "raw", "BGRX", 0, 1)


def read_window() -> float | None:
    """One look at the focused window's XP bar. The caller checks that the game is focused."""
    u = ctypes.WinDLL("user32")
    u.GetForegroundWindow.restype = w.HWND
    u.GetClientRect.argtypes = [w.HWND, ctypes.POINTER(w.RECT)]
    u.SetThreadDpiAwarenessContext.restype = ctypes.c_void_p
    u.SetThreadDpiAwarenessContext.argtypes = [ctypes.c_void_p]
    prev = u.SetThreadDpiAwarenessContext(ctypes.c_void_p(-4))  # real pixels, whatever the scaling
    try:
        hwnd = u.GetForegroundWindow()
        r = w.RECT()
        u.GetClientRect(hwnd, ctypes.byref(r))
        if r.bottom < 600 or r.right < r.bottom:
            return None
        return parse(_grab(hwnd, region(r.right, r.bottom)), r.bottom / REF_H)
    finally:
        if prev:
            u.SetThreadDpiAwarenessContext(ctypes.c_void_p(prev))
