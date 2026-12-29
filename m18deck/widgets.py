"""Live key content. A key with "widget": {"type": ...} gets its label (and optionally icon) refreshed ~1/s."""
from __future__ import annotations

import threading
import time

import psutil

from . import winsys

WIDGET_SCHEMA = {
    "clock": {"desc": "Current time.", "params": {"format": ("str", "strftime, default %#I:%M\\n%p (12-hour)")}},
    "date": {"desc": "Current date.", "params": {"format": ("str", "strftime, default %a %d")}},
    "volume": {"desc": "Master volume %; icon shows mute state.", "params": {}},
    "app_volume": {"desc": "An app's mixer volume.", "params": {"app": ("str", "exe name")}},
    "cpu": {"desc": "CPU load %.", "params": {}},
    "ram": {"desc": "Memory used %.", "params": {}},
    "foreground": {"desc": "Name of the focused app.", "params": {}},
    "auto": {"desc": "Shows whether app auto-switch is on.", "params": {}},
    "play_pause": {"desc": "Icon-only button: pause icon while media is playing, play icon when paused.", "params": {}},
    "volume_button": {"desc": "Vol up/down button that turns a warning colour at its limit (0%/muted or 100%).",
                      "params": {"dir": ("choice:up|down", ""), "app": ("str", "optional exe for per-app volume"),
                                 "bare": ("bool", "icon only, no text")}},
    "audio_output": {"desc": "Shows the current default playback device.",
                     "params": {"devices": ("json", "[{match, label, icon}] - first whose match is in the device name wins")}},
    "mic": {"desc": "Microphone on/muted (red when muted).", "params": {}},
    "weather": {"desc": "Condition icon + temperature, from settings.weather's city or an HA weather entity.",
                "params": {"entity_id": ("str", "default weather.forecast_home")}},
    "forecast": {"desc": "One day of the HA daily forecast. high = day name + condition icon + high; low = the low.",
                 "params": {"entity_id": ("str", "default weather.forecast_home"),
                            "day": ("int", "0 = today, 1 = tomorrow, ..."), "field": ("choice:high|low", "")}},
    "thermostat": {"desc": "HA climate entity: current temp + setpoint; bg tints when heating/cooling.",
                   "params": {"entity_id": ("str", "e.g. climate.living_room")}},
    "ha_select": {"desc": "HA input_select/select shown per option: states {option: {label, icon, color, bg, top}}.",
                  "params": {"entity_id": ("str", ""), "states": ("json", "option -> look")}},
    "ha_sensor": {"desc": "HA numeric sensor with a name on top; tints amber/red outside its band from settings.thresholds_file.",
                  "params": {"entity_id": ("str", ""), "name": ("str", "caption"),
                             "thresholds": ("str", "key in that file, e.g. fish_tank"),
                             "unit": ("str", "suffix, default °")}},
    "fastrecord": {"desc": "fastrecord replay buffer: red record icon + buffered time while running, Off when stopped, "
                           "Offline when unreachable, and a green Saved for ~2.5 s after a clip is saved.",
                   "params": {"url": ("str", "base url, default http://127.0.0.1:7878"),
                              "token": ("str", "fastrecord api token")}},
    "poe2": {"desc": "Path of Exile 2 info from the game's log (zone, time in zone, level, deaths) or the "
                     "Divine Orb price from poe.ninja.",
             "params": {"show": ("choice:zone|time|level|deaths|divine", "")}},
    "ha_state": {"desc": "Any HA entity state or attribute.",
                 "params": {"entity_id": ("str", ""), "attribute": ("str", "optional attribute"),
                            "format": ("str", "python format, e.g. {:.0f}°")}},
}

WEATHER_ICONS = {
    "sunny": "☀️", "clear-night": "🌙", "partlycloudy": "⛅", "cloudy": "☁️", "rainy": "🌧️",
    "pouring": "🌧️", "snowy": "🌨️", "snowy-rainy": "🌨️", "lightning": "🌩️", "lightning-rainy": "⛈️",
    "fog": "🌫️", "windy": "💨", "windy-variant": "💨", "hail": "🧊", "exceptional": "⚠️",
}


def _num(v) -> str:
    try:
        return f"{float(v):.0f}"
    except (TypeError, ValueError):
        return "?"

psutil.cpu_percent(None)  # prime
_CPU = [0.0, 0.0]  # when it was read, percent


def cpu_percent() -> float:
    """One reading a second, shared: psutil measures since the last call, so close calls give nonsense."""
    if time.time() - _CPU[0] > 0.8:
        _CPU[:] = time.time(), psutil.cpu_percent(None)
    return _CPU[1]


_TH = {"mtime": 0, "data": {}}


def _thresholds(engine) -> dict:
    """Safe ranges from settings.thresholds_file: {"fish_tank": {"safe_min": 74, "safe_max": 80, "warn_min": 70, "warn_max": 84}}."""
    import json
    import os
    p = engine.store.settings.get("thresholds_file") or ""
    try:
        m = os.path.getmtime(p)
        if m != _TH["mtime"]:
            _TH["data"], _TH["mtime"] = json.load(open(p, encoding="utf-8")), m
    except OSError:
        pass
    return _TH["data"]


# ---- fastrecord poller: one background thread per (url, token), never on the render thread ----
_FR = {}
_FR_LOCK = threading.Lock()
_FR_BOOST = [0.0]  # until this time, poll fast (set after any key action)


def boost_polling(seconds: float = 6.0):
    """Poll fastrecord quickly for a few seconds (called after a key action runs)."""
    _FR_BOOST[0] = time.time() + seconds


def _fr_poll(st: dict, engine):
    import json
    import urllib.parse
    import urllib.request
    url = f"{st['url']}/api/status?" + urllib.parse.urlencode({"token": st["token"]})
    while time.time() - st["seen"] < 5:  # stop when no key shows it any more
        old = (st["state"], st["saved_until"])
        try:
            with urllib.request.urlopen(url, timeout=0.4) as r:
                d = json.loads(r.read().decode("utf-8", "replace"))
            if not d.get("ok", True):
                raise ValueError("not ok")
            sig = (d.get("clips_saved"), d.get("last_clip"))
            if st["sig"] is not None and sig != st["sig"]:
                st["saved_until"] = time.time() + 2.5
            st["sig"] = sig
            st["data"] = d
            st["state"] = "on" if d.get("running") else "off"
        except Exception:
            st["state"] = "offline"
        if (st["state"], st["saved_until"]) != old:
            engine.refresh_widgets()
        time.sleep(0.25 if time.time() < _FR_BOOST[0] else 1.0)
    with _FR_LOCK:
        st["thread"] = None


def _fr_value(w: dict, engine) -> tuple:
    url = (w.get("url") or "http://127.0.0.1:7878").rstrip("/")
    key = (url, w.get("token") or "")
    with _FR_LOCK:
        st = _FR.setdefault(key, {"url": url, "token": key[1], "state": None, "data": {}, "sig": None,
                                  "saved_until": 0.0, "seen": 0.0, "thread": None})
        st["seen"] = time.time()
        if st["thread"] is None:
            st["thread"] = threading.Thread(target=_fr_poll, args=(st, engine), name="m18-fastrecord", daemon=True)
            st["thread"].start()
    if time.time() < st["saved_until"]:
        return "Saved", "fluent:check", None, None, "green"
    s = st["state"]
    if s == "on":
        secs = int(float(st["data"].get("buffered_seconds") or 0))
        return "Clip", "fluent:record", None, f"{secs // 60}:{secs % 60:02d}", "red"
    if s == "off":
        return "Off", "fluent:record", None, None, "#64748b"
    if s == "offline":
        return "Offline", "fluent:record", None, None, "#334155"
    return "…", "fluent:record", None, None, "#334155"


def _weather_source(engine):
    """The city's own weather when one is set, else Home Assistant, else None."""
    return next((s for s in (engine.weather, engine.ha) if s.configured), None)


def _poe2_value(show: str, engine) -> tuple:
    def out(label, caption):
        return label, None, None, caption
    if show == "divine":
        r = engine.poe2.prices()
        return out(f"{r['exalted']:.0f} ex\n{r['chaos']:.3g} c" if r else "…", "Divine")
    s = engine.poe2.log_state()
    if s is None:
        return out("…", show.title())
    if show == "level":
        failed = time.time() < engine.poe2.xp_failed_until
        return str(s.level or "—"), None, None, "No XP bar" if failed else "Level", None, engine.poe2.xp()
    if show == "deaths":
        return out(str(s.deaths) if s.character else "—", "Deaths")
    playing = any(p.startswith("pathofexile") for p in engine.running_exes())
    if show == "time":
        secs = max(0, int(time.time() - s.entered))
        h, m = secs // 3600, secs // 60 % 60
        return out("—" if not playing or not s.entered else f"{h}:{m:02d}h" if h else f"{m}:{secs % 60:02d}", "In zone")
    return out(s.zone, f"Area lv {s.zone_level}") if playing and s.zone else out("—", "Zone")


def widget_value(w: dict, engine) -> tuple:
    """Returns (label, icon or None[, bg[, top_label[, icon_color[, progress 0..1]]]])."""
    t = w.get("type")
    try:
        if t == "clock":
            return time.strftime(w.get("format") or "%#I:%M\n%p"), None
        if t == "date":
            return time.strftime(w.get("format") or "%a %d"), None
        if t == "volume":
            v, m = winsys.get_volume()
            return ("Muted" if m else f"{v}%"), ("fluent:mute" if m else "fluent:volume")
        if t == "audio_output":
            cur = winsys.default_output().lower()
            for d in w.get("devices") or []:
                if d.get("match", "").lower() in cur:
                    return d.get("label", ""), d.get("icon")
            cur = winsys.default_output()
            head = any(x in cur.lower() for x in ("headphone", "headset", "earphone", "buds", "arctis", "airpods"))
            return cur.split(" (")[0][:12] or "Sound", "fluent:headphones" if head else "fluent:speakers"
        if t == "mic":
            m = winsys.mic_muted()
            if m is None:
                return "No mic", "fluent:mic", None, None, "#64748b"
            return ("Muted", "fluent:F781", "#7f1d1d", None, "#ffffff") if m else ("Mic on", "fluent:mic")
        if t == "play_pause":
            return "", ("fluent:pause" if winsys.media_playing() else "fluent:play")
        if t == "volume_button":
            app = w.get("app")
            r = winsys.get_app_volume(app) if app else winsys.get_volume()
            bare = bool(w.get("bare"))
            up = w.get("dir") == "up"
            if r is None:  # app not playing audio right now
                return "", "fluent:volume_up" if up else "fluent:volume_down", None
            v, m = r
            if up:
                if v >= 100:
                    return ("" if bare else "Max"), "fluent:volume_up", "#92400e"
                return ("" if bare else "Vol +"), "fluent:volume_up"
            if m:
                return ("" if bare else "Muted"), "fluent:mute", "#7f1d1d"
            if v <= 0:
                return ("" if bare else "Min"), "fluent:volume_low", "#7f1d1d"
            return ("" if bare else "Vol −"), "fluent:volume_down"
        if t == "app_volume":
            r = winsys.get_app_volume(w.get("app", ""))
            if r is None:
                return "Off", None
            v, m = r
            return ("Muted" if m else f"{v}%"), ("fluent:mute" if m else None)
        if t == "fastrecord":
            return _fr_value(w, engine)
        if t == "poe2":
            return _poe2_value(w.get("show") or "zone", engine)
        if t == "cpu":
            return f"CPU {cpu_percent():.0f}%", None
        if t == "ram":
            return f"RAM {psutil.virtual_memory().percent:.0f}%", None
        if t == "foreground":
            return (engine.foreground or "—").removesuffix(".exe")[:12], None
        if t == "auto":
            return ("Auto ON" if engine.auto_switch else "Auto OFF"), "fluent:layers"
        if t == "forecast":
            ha = _weather_source(engine)
            if ha is None:
                return "", None
            fc = ha.forecast(w.get("entity_id") or "weather.forecast_home")
            if not fc:
                return "…", None
            import datetime as dt
            today = dt.date.today()
            days = [d for d in fc if dt.datetime.fromisoformat(d["datetime"]).astimezone().date() >= today]
            i = int(w.get("day", 0))
            if i >= len(days):
                return "", None
            d = days[i]
            date = dt.datetime.fromisoformat(d["datetime"]).astimezone().date()
            name = "Today" if date == today else date.strftime("%a")
            if w.get("field") == "low":
                return f"{_num(d.get('templow'))}°", None, None, "low"
            return f"{_num(d.get('temperature'))}°", "wx:" + str(d.get("condition")), None, name
        if t in ("ha_select", "ha_sensor"):
            ha = engine.ha
            if not ha.configured:
                return "HA token?", "fluent:home"
            s = ha.state(w.get("entity_id", ""))
            if not s:
                return "…", None
            st = s.get("state")
            if t == "ha_select":
                look = (w.get("states") or {}).get(st, {})
                return (look.get("label", st), look.get("icon"), look.get("bg"), look.get("top"), look.get("color"))
            name = w.get("name") or ""
            if st in ("unavailable", "unknown", None):
                return "—", None, "#334155", name
            v = float(st)
            band = _thresholds(engine).get(w.get("thresholds") or "", {})
            bg = None
            if band:
                lo, hi = band.get("safe_min", -1e9), band.get("safe_max", 1e9)
                wlo, whi = band.get("warn_min", lo), band.get("warn_max", hi)
                if v < wlo or v > whi:
                    bg = "#7f1d1d"
                elif v < lo or v > hi:
                    bg = "#92400e"
            return f"{_num(v)}{w.get('unit', '°')}", None, bg, name
        if t in ("weather", "thermostat", "ha_state"):
            ha = _weather_source(engine) if t == "weather" else engine.ha
            if ha is None:
                return "Set city", "wx:partlycloudy"
            if not ha.configured:
                return "HA token?", "fluent:home"
            eid = w.get("entity_id") or ("weather.forecast_home" if t == "weather" else "")
            s = ha.state(eid)
            if not s:
                return "…", None
            a = s.get("attributes", {})
            if t == "weather":
                unit = a.get("temperature_unit", "°").replace("F", "").replace("C", "")
                return f"{_num(a.get('temperature'))}{unit or '°'}", "wx:" + str(s.get("state"))
            if t == "thermostat":
                cur = _num(a.get("current_temperature"))
                if a.get("temperature") is not None:
                    tgt = _num(a["temperature"])
                elif a.get("target_temp_low") is not None:
                    tgt = f"{_num(a['target_temp_low'])}-{_num(a.get('target_temp_high'))}"
                else:
                    tgt = s.get("state", "off")
                act = a.get("hvac_action") or ""
                bg = {"heating": "#7c2d12", "cooling": "#0c4a6e"}.get(act)
                return f"{cur}°\nset {tgt}", None, bg
            v = a.get(w["attribute"]) if w.get("attribute") else s.get("state")
            fmt = w.get("format")
            try:
                return (fmt.format(float(v)) if fmt else str(v)), None
            except (TypeError, ValueError):
                return str(v), None
        from . import plugins
        return plugins.value(w, engine) or ("", None)
    except Exception:
        return "err", None
