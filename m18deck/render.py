"""Renders key definitions to 64x64 images (JPEG for the device, PNG for the web UI)."""
from __future__ import annotations

import hashlib
import io
import logging
import os
import re
import subprocess
from functools import lru_cache
from pathlib import Path
from typing import Optional

from PIL import Image, ImageDraw, ImageEnhance, ImageFont, ImageOps

from . import paths, steam

log = logging.getLogger("m18.render")

SIZE = 64
SS = 4  # supersample factor for crisp text
DEFAULT_BG = "#000000"
DEFAULT_FG = "#ffffff"
FONT_DIR = Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts"


@lru_cache(maxsize=32)
def _font(size: int, bold: bool = True):
    for name in (["segoeuib.ttf", "arialbd.ttf"] if bold else ["segoeui.ttf", "arial.ttf"]):
        try:
            return ImageFont.truetype(str(FONT_DIR / name), size)
        except OSError:
            continue
    return ImageFont.load_default()


@lru_cache(maxsize=16)
def _emoji_font(size: int):
    try:
        return ImageFont.truetype(str(FONT_DIR / "seguiemj.ttf"), size)
    except OSError:
        return None


def _is_emoji(s: str) -> bool:
    return any(ord(ch) > 0x2100 for ch in s)


# ---------------- icon sources ----------------
def _shell_icon(target: str) -> Optional[Image.Image]:
    """Icon of an installed app or exe, at full resolution (cached as PNG)."""
    from . import apps
    out = paths.CACHE / ("icon_" + hashlib.md5(target.lower().encode()).hexdigest() + ".png")
    if not out.exists():
        im = apps.shell_icon(target)
        if im is None:
            return None
        im.save(out)
    return Image.open(out).convert("RGBA")


def _exe_icon(path: str) -> Optional[Image.Image]:
    """Extract an exe/lnk's associated icon via .NET (cached as PNG)."""
    out = paths.CACHE / ("exe_" + hashlib.md5(path.lower().encode()).hexdigest() + ".png")
    if not out.exists():
        ps = (
            "Add-Type -AssemblyName System.Drawing;"
            f"$i=[System.Drawing.Icon]::ExtractAssociatedIcon('{path.replace(chr(39), chr(39) * 2)}');"
            f"$b=$i.ToBitmap();$b.Save('{out}',[System.Drawing.Imaging.ImageFormat]::Png)"
        )
        try:
            subprocess.run(["powershell", "-NoProfile", "-Command", ps], capture_output=True, timeout=15,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except Exception as e:
            log.warning("icon extract failed for %s: %s", path, e)
    return Image.open(out).convert("RGBA") if out.exists() else None


def steam_art(appid: str) -> Optional[Path]:
    for root in (steam.root(),):
        d = root / "appcache" / "librarycache" / str(appid)
        if d.is_dir():  # newer Steam nests art in hashed subfolders
            for name in ("library_600x900.jpg", "library_capsule.jpg", "header.jpg", "library_header.jpg"):
                hits = sorted(d.rglob(name), key=lambda p: -p.stat().st_mtime)
                if hits:
                    return hits[0]
        for legacy in (root / "appcache" / "librarycache" / f"{appid}_library_600x900.jpg",
                       root / "appcache" / "librarycache" / f"{appid}_header.jpg"):
            if legacy.exists():
                return legacy
    return None


def _steam_find(appid: str, name: str) -> Optional[Path]:
    for root in (steam.root(),):
        d = root / "appcache" / "librarycache" / str(appid)
        if d.is_dir():
            hits = sorted(d.rglob(name), key=lambda p: -p.stat().st_mtime)
            if hits:
                return hits[0]
    return None


@lru_cache(maxsize=64)
def _steam_tile(appid: str) -> Optional[Image.Image]:
    """Square game tile: hero art (darkened) with the transparent title logo on top."""
    hero = _steam_find(appid, "library_hero.jpg")
    logo = _steam_find(appid, "logo.png")
    if not (hero and logo):
        p = steam_art(appid)
        return Image.open(p).convert("RGBA") if p else None
    s = 256
    bg = ImageOps.fit(Image.open(hero).convert("RGB"), (s, s), Image.LANCZOS, centering=(0.5, 0.5))
    bg = ImageEnhance.Brightness(bg).enhance(0.55).convert("RGBA")
    lg = Image.open(logo).convert("RGBA")
    lg.thumbnail((int(s * 0.92), int(s * 0.62)), Image.LANCZOS)
    if lg.width < s * 0.8 and lg.height < s * 0.55:  # small logos: scale up
        k = min(s * 0.92 / lg.width, s * 0.62 / lg.height)
        lg = lg.resize((int(lg.width * k), int(lg.height * k)), Image.LANCZOS)
    bg.alpha_composite(lg, ((s - lg.width) // 2, (s - lg.height) // 2))
    return bg


def _load_image(src: str) -> Optional[Image.Image]:
    try:
        if src.startswith("app:"):
            return _shell_icon("shell:AppsFolder\\" + src[4:])
        if src.startswith("exe:"):
            return (_shell_icon(src[4:]) if os.path.isfile(src[4:]) else None) or _exe_icon(src[4:])
        if src.startswith("steam:"):
            return _steam_tile(src[6:])
        p = Path(src)
        if not p.is_absolute():
            p = paths.IMAGES / src
            if not p.exists():
                p = paths.PRESET_IMAGES / src
        if p.exists():
            return Image.open(p).convert("RGBA")
    except Exception as e:
        log.warning("image load failed %s: %s", src, e)
    return None


def _cover(img: Image.Image, size: int) -> Image.Image:
    return ImageOps.fit(img, (size, size), Image.LANCZOS, centering=(0.5, 0.35))


def _fit_text(draw: ImageDraw.ImageDraw, text: str, max_w: int, start: int, bold=True):
    size = start
    while size > 8 * SS:
        f = _font(size, bold)
        w = max(draw.textlength(line, font=f) for line in text.split("\n"))
        if w <= max_w:
            return f
        size -= SS
    return _font(size, bold)


def _wrap(draw, text: str, max_w: int, start: int, bold=True) -> tuple[str, object]:
    """Fit text; if one line would get too small, break it into two balanced lines."""
    f = _fit_text(draw, text, max_w, start, bold)
    if "\n" in text or " " not in text or f.size >= min(start, 11 * SS):
        return text, f
    words = text.split(" ")
    best = min((" ".join(words[:i]) + "\n" + " ".join(words[i:]) for i in range(1, len(words))),
               key=lambda t: max(draw.textlength(l, font=f) for l in t.split("\n")))
    f2 = _fit_text(draw, best, max_w, start, bold)
    return (best, f2) if f2.size >= f.size else (text, f)


def _color(c: Optional[str], default: str) -> str:
    if not c:
        return default
    return c if re.match(r"^#?[0-9a-fA-F]{3,8}$|^[a-z]+$", c) else default


# ---------------- Segoe Fluent Icons (built into Windows 11) ----------------
FLUENT = {
    "volume": 0xE767, "volume_up": 0xE995, "volume_down": 0xE993, "volume_low": 0xE992, "mute": 0xE74F,
    "play": 0xE768, "pause": 0xE769, "next": 0xE893, "prev": 0xE892, "stop": 0xE71A, "record": 0xE81D, "check": 0xE73E,
    "power": 0xE7E8, "add": 0xE710, "remove": 0xE738, "up": 0xE96D, "down": 0xE96E,
    "chevron_up": 0xE70E, "chevron_down": 0xE70D, "arrow_up": 0xE74A, "arrow_down": 0xE74B,
    "sun": 0xE706, "moon": 0xE708, "cloud": 0xE753, "thermometer": 0xE9CA, "bolt": 0xE945,
    "lock": 0xE72E, "folder": 0xE8B7, "home": 0xE80F, "back": 0xE72B, "music": 0xE8D6, "game": 0xE7FC,
    "settings": 0xE713, "desktop": 0xE7F4, "cut": 0xE8C6, "snip": 0xE924, "calendar": 0xE787,
    "clock": 0xE823, "headphones": 0xE7F6, "speakers": 0xE7F5, "mic": 0xE720, "globe": 0xE774, "open": 0xE8A7,
    "windows": 0xE7C4, "pulse": 0xE9D9, "mixer": 0xE9E9, "gauge": 0xEC4A, "undo": 0xE7A7, "redo": 0xE7A6,
    "save": 0xE74E, "flag": 0xE7C1, "list": 0xE8FD, "chart": 0xE9D2, "layers": 0xE81E, "calc": 0xE8EF,
    "info": 0xE946, "warning": 0xE7BA, "shield": 0xE730, "bell": 0xEA8F, "library": 0xE8F1,
    "split": 0xE8C6, "zoom": 0xE71E, "fx": 0xE9E9, "add_track": 0xE710, "repeat": 0xE8EE,
}
ACCENTS = {"amber": "#fbbf24", "orange": "#fb923c", "red": "#f87171", "blue": "#60a5fa", "sky": "#38bdf8",
           "teal": "#2dd4bf", "green": "#4ade80", "violet": "#a78bfa", "pink": "#f472b6", "slate": "#cbd5e1"}
WEATHER = {  # HA condition -> composition
    "sunny": "sun", "clear-night": "moon", "partlycloudy": "partly", "cloudy": "cloud", "rainy": "rain",
    "pouring": "rain", "snowy": "snow", "snowy-rainy": "snow", "lightning": "storm", "lightning-rainy": "storm",
    "fog": "fog", "windy": "fog", "windy-variant": "fog", "hail": "snow", "exceptional": "warning",
}


@lru_cache(maxsize=8)
def _fluent_font(size: int):
    for name in ("SegoeIcons.ttf", "segmdl2.ttf"):  # Windows 11, then 10 (mostly the same glyphs)
        if (FONT_DIR / name).exists():
            return ImageFont.truetype(str(FONT_DIR / name), size)
    return ImageFont.load_default(size)


def _glyph(ch: str, font, color: str) -> Image.Image:
    """Render one glyph and crop it to its visible pixels (so centering is exact)."""
    s = int(font.size * 1.6)
    im = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    try:
        d.text((s // 2, s // 2), ch, font=font, anchor="mm", fill=color, embedded_color=True)
    except Exception:
        d.text((s // 2, s // 2), ch, font=font, anchor="mm", fill=color)
    bb = im.getbbox()
    return im.crop(bb) if bb else im


def _fluent(name: str, color: str, size: int) -> Optional[Image.Image]:
    cp = FLUENT.get(name)
    if cp is None:
        try:
            cp = int(name, 16)
        except ValueError:
            return None
    return _glyph(chr(cp), _fluent_font(size), color)


def _weather(cond: str, size: int) -> Image.Image:
    kind = WEATHER.get(cond, cond)
    f = _fluent_font(size)
    sun, moon, cloud, white = ACCENTS["amber"], "#c7d2fe", "#e2e8f0", "#ffffff"
    if kind == "sun":
        return _glyph(chr(FLUENT["sun"]), f, sun)
    if kind == "moon":
        return _glyph(chr(FLUENT["moon"]), f, moon)
    if kind == "warning":
        return _glyph(chr(FLUENT["warning"]), f, ACCENTS["amber"])
    c = _glyph(chr(FLUENT["cloud"]), f, cloud)
    W, H = int(c.width * 1.25), int(c.height * 1.75)
    canvas = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    d = ImageDraw.Draw(canvas)
    cx, cy = (W - c.width) // 2, int(H * 0.08)
    if kind == "partly":
        s = _glyph(chr(FLUENT["sun"]), _fluent_font(int(size * 0.7)), sun)
        canvas.alpha_composite(s, (W - s.width, 0))
        cy = int(H * 0.22)
    canvas.alpha_composite(c, (cx, cy))
    base = cy + c.height + int(size * 0.06)
    lw = max(2, size // 14)
    if kind == "rain":
        for i in range(3):
            x = cx + int(c.width * (0.28 + 0.22 * i))
            d.line((x, base, x - size // 10, base + size // 4), fill=ACCENTS["sky"], width=lw)
    elif kind == "snow":
        for i in range(3):
            x = cx + int(c.width * (0.28 + 0.22 * i))
            r = lw
            d.ellipse((x - r, base + r, x + r, base + 3 * r), fill=white)
            d.ellipse((x - r - size // 14, base + size // 6, x + r - size // 14, base + size // 6 + 2 * r), fill=white)
    elif kind == "storm":
        b = _glyph(chr(FLUENT["bolt"]), _fluent_font(int(size * 0.55)), ACCENTS["amber"])
        canvas.alpha_composite(b, ((W - b.width) // 2, min(H - b.height, base - size // 10)))
    elif kind == "fog":
        for i in range(2):
            y = base + i * (size // 7)
            d.line((cx + c.width * 0.15, y, cx + c.width * 0.85, y), fill="#94a3b8", width=lw)
    if canvas.getbbox():
        canvas = canvas.crop(canvas.getbbox())
    return canvas


def _icon_image(icon: str, color: str, box: int) -> Optional[Image.Image]:
    """Any icon spec -> RGBA image cropped to content, scaled to fit `box`."""
    target = int(box * (0.52 if box >= SIZE * SS else 0.62))  # icon-only keys: a little smaller
    im = None
    if icon.startswith("fluent:"):
        im = _fluent(icon[7:], color, target)
    elif icon.startswith("wx:"):
        im = _weather(icon[3:], target)
    elif icon.startswith(("exe:", "app:", "steam:")) or Path(icon).suffix.lower() in (
            ".png", ".jpg", ".jpeg", ".ico", ".gif", ".bmp", ".webp"):
        im = _load_image(icon)
        if im is not None:
            bb = im.getbbox()
            if bb:
                im = im.crop(bb)
            target = int(box * 0.66)
    elif _is_emoji(icon) and _emoji_font(target):
        im = _glyph(icon, _emoji_font(target), color)
    else:
        im = _glyph(icon, _font(target), color)
    if im is None:
        return None
    k = min(target / im.width, target / im.height)
    if abs(k - 1) > 0.02:
        im = im.resize((max(1, int(im.width * k)), max(1, int(im.height * k))), Image.LANCZOS)
    return im


def _gradient_bg(color: str, big: int) -> Image.Image:
    """Flat colour with a soft top highlight -> reads as a lit, slightly raised key."""
    base = Image.new("RGBA", (big, big), color)
    top = ImageEnhance.Brightness(base).enhance(1.25)
    mask = Image.linear_gradient("L").resize((big, big)).point(lambda v: 255 - v)
    return Image.composite(top, base, mask)


def _progress_border(draw, big: int, frac: float, color: str):
    """Border that fills clockwise from the top centre; the unfilled part stays as a dim track."""
    t = 4 * SS
    a, b, mid = t / 2, big - t / 2, big / 2
    path = [(mid, a), (b, a), (b, b), (a, b), (a, a), (mid, a)]
    draw.line(path, fill="#14351f", width=t, joint="curve")
    left = max(0.0, min(1.0, frac)) * 4 * (b - a)
    for (x0, y0), (x1, y1) in zip(path, path[1:]):
        n = abs(x1 - x0) + abs(y1 - y0)
        if left <= 0:
            break
        q = min(1.0, left / n)
        xe, ye = x0 + (x1 - x0) * q, y0 + (y1 - y0) * q
        draw.rectangle((min(x0, xe) - (t / 2 if x0 == xe else 0), min(y0, ye) - (t / 2 if y0 == ye else 0),
                        max(x0, xe) + (t / 2 if x0 == xe else 0), max(y0, ye) + (t / 2 if y0 == ye else 0)), fill=color)
        left -= n


def render_key(key: Optional[dict], text_override: Optional[str] = None, pressed: bool = False,
               size: int = SIZE) -> Image.Image:
    """key fields: label, icon, icon_color, image, bg, fg, font_size, label_pos (bottom|middle|top|none)."""
    key = key or {}
    big = SIZE * SS
    bg = _color(key.get("bg"), DEFAULT_BG)
    fg = _color(key.get("fg"), DEFAULT_FG)
    img = _gradient_bg(bg, big)

    if key.get("image"):  # full-bleed background image
        bi = _load_image(key["image"])
        if bi:
            img.alpha_composite(_cover(bi, big))
        elif key.get("label_pos") == "none":  # art is missing: show the name rather than a blank key
            key = {**key, "label_pos": "middle"}

    label = text_override if text_override is not None else key.get("label", "")
    label_pos = key.get("label_pos", "bottom")
    icon = key.get("icon")
    draw = ImageDraw.Draw(img)
    has_label = bool(label) and label_pos != "none"
    f = None
    if has_label:  # wrap first: a two-line label gets more room and the icon shrinks
        fs = int(key.get("font_size", 12 if icon else 16)) * SS
        label, f = _wrap(draw, label, int(big * 0.9), fs)
    two = has_label and "\n" in label
    icon_box = big if not has_label or label_pos == "middle" else int(big * (0.58 if two else 0.72))
    icon_top = (int(big * (0.42 if two else 0.28)) if (has_label and label_pos == "top")
                else int(big * 0.03) if has_label else 0)
    top_label = key.get("top_label")
    if top_label:  # small caption at the top (e.g. day name); everything else shifts down
        band = int(big * 0.22)
        tf = _fit_text(draw, top_label, int(big * 0.9), int(key.get("top_font_size", 11)) * SS)
        draw.text((big // 2, int(big * (0.05 if key.get("progress") is None else 0.09))), top_label, font=tf, anchor="ma",
                  fill=_color(key.get("top_color"), "#9ca3af"))
        icon_top = max(icon_top, band)
        icon_box = int(icon_box - band * (0.75 if has_label else 1))

    if icon and not (has_label and label_pos == "middle"):
        ic = key.get("icon_color") or fg
        ic = ACCENTS.get(ic, ic)
        im = _icon_image(icon, ic, icon_box)
        if im is not None and icon.startswith("wx:") and key.get("icon_color"):  # weather has its own colors unless one is set
            tint = Image.new("RGBA", im.size, _color(ic, DEFAULT_FG))
            tint.putalpha(im.getchannel("A"))
            im = tint
        if im is not None:
            x = (big - im.width) // 2
            y = icon_top + (icon_box - im.height) // 2
            img.alpha_composite(im, (x, y))

    if has_label:
        if not icon or label_pos == "middle":
            xy, anchor = (big // 2, int(big * (0.58 if top_label else 0.5))), "mm"
        elif label_pos == "top":
            xy, anchor = (big // 2, int(big * 0.05)), "ma"
        else:
            xy, anchor = (big // 2, big - int(big * 0.07)), "md"
        stroke = 2 * SS if key.get("image") and not icon else (SS if key.get("image") else 0)
        draw.multiline_text(xy, label, font=f, anchor=anchor, fill=fg, align="center", spacing=SS,
                            stroke_width=stroke, stroke_fill="#000000")

    if key.get("border"):
        draw.rectangle((0, 0, big - 1, big - 1), outline=_color(key["border"], DEFAULT_FG), width=5 * SS)
    if key.get("progress") is not None:
        _progress_border(draw, big, float(key["progress"]), "#4ade80")

    out = img.resize((size, size), Image.LANCZOS).convert("RGB")
    if pressed:
        out = ImageEnhance.Brightness(out).enhance(0.45)
    return out


def to_jpeg(img: Image.Image) -> bytes:
    buf = io.BytesIO()
    img.convert("RGB").save(buf, "JPEG", quality=92, subsampling=0)
    return buf.getvalue()


def to_png(img: Image.Image) -> bytes:
    buf = io.BytesIO()
    img.save(buf, "PNG")
    return buf.getvalue()


def render_grid(keys: dict[str, Image.Image], aux_labels: dict[str, str]) -> Image.Image:
    """Full-device preview: 5x3 key grid plus the three aux buttons."""
    gap, pad = 10, 14
    w = pad * 2 + 5 * SIZE + 4 * gap
    h = pad * 2 + 3 * SIZE + 2 * gap + 34
    canvas = Image.new("RGB", (w, h), "#0b0c0e")
    d = ImageDraw.Draw(canvas)
    for r in range(3):
        for c in range(5):
            im = keys.get(f"r{r}c{c}") or render_key(None)
            canvas.paste(im, (pad + c * (SIZE + gap), pad + r * (SIZE + gap)))
    y = pad + 3 * SIZE + 2 * gap + 6
    f = _font(11, True)
    for i, name in enumerate(["left", "middle", "right"]):
        cx = w * (i + 1) // 4
        d.rounded_rectangle((cx - 40, y, cx + 40, y + 22), 6, fill="#23262c")
        d.text((cx, y + 11), aux_labels.get(name, "")[:14], font=f, anchor="mm", fill="#cfd3da")
    return canvas
