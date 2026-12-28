"""Home Assistant client: cached entity states (polled in the background) and service calls.

The long-lived token lives in data/secrets/ha_token.txt (never logged, never returned by the API).
"""
from __future__ import annotations

import json
import logging
import threading
import time
import urllib.request

from . import paths

log = logging.getLogger("m18.ha")
SECRETS = paths.DATA / "secrets"
SECRETS.mkdir(exist_ok=True)
TOKEN_FILE = SECRETS / "ha_token.txt"
POLL_S = 15


class HA:
    def __init__(self, settings_fn):
        self._settings = settings_fn
        self._states: dict[str, dict] = {}
        self._fetched: dict[str, float] = {}
        self._watch: set[str] = set()
        self._lock = threading.Lock()
        self.error = ""
        self._on_update = []
        threading.Thread(target=self._poll, name="m18-ha", daemon=True).start()

    # ---------- config ----------
    @property
    def url(self) -> str:
        return (self._settings().get("home_assistant", {}).get("url") or "").rstrip("/")

    def _token(self) -> str:
        try:
            return TOKEN_FILE.read_text("utf-8").strip()
        except OSError:
            return ""

    @property
    def configured(self) -> bool:
        return bool(self.url and self._token())

    def _req(self, method: str, path: str, body: dict | None = None):
        tok = self._token()
        if not tok:
            raise RuntimeError("no HA token (data/secrets/ha_token.txt)")
        req = urllib.request.Request(self.url + path, method=method,
                                     data=json.dumps(body).encode() if body is not None else None,
                                     headers={"Authorization": f"Bearer {tok}", "Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=6) as r:
            return json.loads(r.read() or b"null")

    # ---------- states ----------
    def state(self, entity_id: str) -> dict | None:
        """Cached state; registers the entity for background polling."""
        with self._lock:
            if entity_id not in self._watch:
                self._watch.add(entity_id)
                threading.Thread(target=self.refresh, args=(entity_id,), daemon=True).start()
            return self._states.get(entity_id)

    def refresh(self, entity_id: str):
        try:
            s = self._req("GET", f"/api/states/{entity_id}")
            with self._lock:
                self._states[entity_id] = s
                self._fetched[entity_id] = time.time()
            self.error = ""
        except Exception as e:
            self.error = str(e)
            log.debug("HA state %s failed: %s", entity_id, e)
        for fn in self._on_update:
            fn()

    def _poll(self):
        while True:
            time.sleep(POLL_S)
            if not self.configured:
                continue
            for eid in list(self._watch):
                if not eid.startswith("forecast:"):
                    self.refresh(eid)

    # ---------- forecast ----------
    def forecast(self, entity_id: str, kind: str = "daily") -> list[dict] | None:
        """Cached daily forecast (refreshed every 30 min in the background)."""
        key = f"forecast:{entity_id}:{kind}"
        with self._lock:
            cached = self._states.get(key)
            stale = time.time() - self._fetched.get(key, 0) > 1800
            if stale and key not in self._watch:
                self._watch.add(key)  # marks fetch in flight
                threading.Thread(target=self._fetch_forecast, args=(entity_id, kind, key), daemon=True).start()
        return cached

    def _fetch_forecast(self, entity_id, kind, key):
        try:
            r = self._req("POST", "/api/services/weather/get_forecasts?return_response",
                          {"entity_id": entity_id, "type": kind})
            fc = r["service_response"][entity_id]["forecast"]
            with self._lock:
                self._states[key] = fc
                self._fetched[key] = time.time()
        except Exception as e:
            self.error = f"forecast: {e}"
        finally:
            with self._lock:
                self._watch.discard(key)
        for fn in self._on_update:
            fn()

    # ---------- services ----------
    def call(self, domain: str, service: str, data: dict):
        self._req("POST", f"/api/services/{domain}/{service}", data)
        eid = data.get("entity_id")
        if isinstance(eid, str):
            threading.Timer(0.8, self.refresh, args=(eid,)).start()

    def nudge_thermostat(self, entity_id: str, step: float):
        s = self.state(entity_id) or self._req("GET", f"/api/states/{entity_id}")
        a = s.get("attributes", {})
        lo, hi, t = a.get("target_temp_low"), a.get("target_temp_high"), a.get("temperature")
        if t is not None:
            new = float(t) + step
            with self._lock:  # optimistic update so the key redraws immediately
                a["temperature"] = new
            self.call("climate", "set_temperature", {"entity_id": entity_id, "temperature": new})
        elif lo is not None and hi is not None:
            nlo, nhi = float(lo) + step, float(hi) + step
            with self._lock:
                a["target_temp_low"], a["target_temp_high"] = nlo, nhi
            self.call("climate", "set_temperature",
                      {"entity_id": entity_id, "target_temp_low": nlo, "target_temp_high": nhi})
        else:
            raise RuntimeError(f"{entity_id} has no setpoint (mode {s.get('state')})")
        for fn in self._on_update:
            fn()

    def status(self) -> dict:
        return {"url": self.url, "token_present": bool(self._token()), "error": self.error,
                "watching": sorted(w for w in self._watch if not w.startswith("forecast:"))}
