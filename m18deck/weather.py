"""Weather without Home Assistant: Open-Meteo (free, no account), for the city in settings.weather.

Answers in the same shape as the Home Assistant client, so the weather/forecast widgets work with either.
"""
from __future__ import annotations

import json
import logging
import threading
import time
import urllib.parse
import urllib.request

log = logging.getLogger("m18.weather")
EVERY_S, RETRY_S = 900, 60


def _get(url: str, **params) -> dict:
    req = urllib.request.Request(url + "?" + urllib.parse.urlencode(params), headers={"User-Agent": "m18-deck/1.0"})
    with urllib.request.urlopen(req, timeout=8) as r:
        return json.loads(r.read())


def find_places(name: str) -> list[dict]:
    d = _get("https://geocoding-api.open-meteo.com/v1/search", name=name.split(",")[0].strip(), count=6)
    return [{"place": ", ".join(x for x in (p["name"], p.get("admin1"), p.get("country_code")) if x),
             "lat": round(p["latitude"], 2), "lon": round(p["longitude"], 2)} for p in d.get("results") or []]


def condition(code: int, day: bool = True) -> str:
    """WMO weather code -> the Home Assistant condition names that render.py draws."""
    if code <= 1:
        return "sunny" if day else "clear-night"
    if code == 2:
        return "partlycloudy" if day else "cloudy"
    if code == 3:
        return "cloudy"
    if code in (45, 48):
        return "fog"
    if code in (71, 73, 75, 77, 85, 86):
        return "snowy"
    return "lightning" if code >= 95 else "rainy"


class Weather:
    def __init__(self, settings_fn, on_update=lambda: None):
        self._settings = settings_fn
        self._on_update = on_update
        self._lock = threading.Lock()
        self._data: dict | None = None
        self._key = None
        self._next = 0.0
        self._busy = False

    def _cfg(self) -> dict:
        return self._settings().get("weather") or {}

    @property
    def configured(self) -> bool:
        return self._cfg().get("lat") is not None

    def _want(self) -> dict | None:
        c = self._cfg()
        key = (c.get("lat"), c.get("lon"), c.get("unit"))
        with self._lock:
            if key != self._key:
                self._key, self._data, self._next = key, None, 0.0
            if not self._busy and time.time() >= self._next:
                self._busy = True
                threading.Thread(target=self._fetch, args=(key,), name="m18-weather", daemon=True).start()
            return self._data

    def _fetch(self, key):
        data = None
        try:
            data = _get("https://api.open-meteo.com/v1/forecast", latitude=key[0], longitude=key[1],
                        current="temperature_2m,weather_code,is_day", forecast_days=6, timezone="auto",
                        daily="weather_code,temperature_2m_max,temperature_2m_min",
                        temperature_unit="celsius" if key[2] == "C" else "fahrenheit")
        except Exception as e:
            log.warning("weather: %s", e)
        with self._lock:
            self._busy = False
            if key == self._key:
                self._data = data or self._data
                self._next = time.time() + (EVERY_S if data else RETRY_S)
        self._on_update()

    def state(self, _entity: str = "") -> dict | None:
        d = self._want()
        if not d:
            return None
        c = d["current"]
        return {"state": condition(c["weather_code"], bool(c["is_day"])),
                "attributes": {"temperature": c["temperature_2m"], "temperature_unit": "°"}}

    def forecast(self, _entity: str = "") -> list[dict]:
        d = self._want()
        if not d:
            return []
        y = d["daily"]
        return [{"datetime": t, "condition": condition(c), "temperature": hi, "templow": lo} for t, c, hi, lo in
                zip(y["time"], y["weather_code"], y["temperature_2m_max"], y["temperature_2m_min"])]
