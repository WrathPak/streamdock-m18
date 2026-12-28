"""One-click keys for whatever is in the user's Home Assistant. Empty when it isn't set up."""
from __future__ import annotations

import logging
import time

log = logging.getLogger("m18.ha")
ICON = {"light": ("fluent:EA80", "amber"), "switch": ("fluent:E7E8", "green"), "fan": ("fluent:E895", "sky"),
        "input_boolean": ("fluent:E73E", "green"), "automation": ("fluent:E99A", "violet"),
        "scene": ("fluent:E790", "pink"), "script": ("fluent:E768", "green"), "button": ("fluent:E815", "sky"),
        "input_button": ("fluent:E815", "sky"), "lock": ("fluent:E72E", "amber"), "cover": ("fluent:E8CB", "teal"),
        "media_player": ("fluent:E768", "green"), "binary_sensor": ("fluent:E946", "sky"),
        "vacuum": ("fluent:E99A", "teal"), "humidifier": ("fluent:E753", "sky")}
OFF = "#64748b"
GROUPS = [("Lights", {"light"}), ("Switches", {"switch", "input_boolean", "fan", "humidifier"}),
          ("Scenes and buttons", {"scene", "script", "button", "input_button"}), ("Climate and weather", {"climate", "weather"}),
          ("Doors, locks and covers", {"lock", "cover"}), ("Media players", {"media_player", "vacuum"}),
          ("Lists", {"input_select", "select"}), ("Sensors", {"sensor", "binary_sensor"}), ("Automations", {"automation"})]
_cache = {"t": 0.0, "src": None, "out": []}


def _svc(domain, service, eid, **data):
    a = {"type": "ha_service", "domain": domain, "service": service, "entity_id": eid}
    return {**a, "data": data} if data else a


def _states(name, icon, color, on, off):
    return {**{s: {"label": name, "icon": icon, "color": color} for s in on},
            **{s: {"label": name, "icon": icon, "color": OFF} for s in off}}


def _number(v) -> bool:
    try:
        float(v)
        return True
    except (TypeError, ValueError):
        return False


def items_for(s: dict) -> list[dict]:
    """[{name, words, key}] for one entity; none for entities a key can't do anything useful with."""
    eid = s["entity_id"]
    dom, _, obj = eid.partition(".")
    at = s.get("attributes") or {}
    full = str(at.get("friendly_name") or obj.replace("_", " ").title())
    name = full[:24]
    icon, color = ICON.get(dom, ("fluent:home", "sky"))
    base = {"icon": icon, "icon_color": color, "label": name}

    def item(key, title=full):
        return {"name": title, "words": f"{dom.replace('_', ' ')} {eid}", "key": key}

    def live(on, off, action=None, **extra):
        k = {**base, "widget": {"type": "ha_select", "entity_id": eid, "states": _states(name, icon, color, on, off)}, **extra}
        return item({**k, "action": action} if action else k)

    if dom in ("light", "switch", "fan", "input_boolean", "humidifier", "automation"):
        return [live(("on",), ("off", "unavailable"), _svc(dom, "toggle", eid))]
    if dom in ("scene", "script"):
        return [item({**base, "action": _svc(dom, "turn_on", eid)})]
    if dom in ("button", "input_button"):
        return [item({**base, "action": _svc(dom, "press", eid)})]
    if dom == "lock":  # a tap only ever locks; unlocking takes a deliberate hold
        k = live(("unlocked", "unlocking", "open"), ("locked", "locking"), _svc(dom, "lock", eid))
        k["key"]["hold_action"] = _svc(dom, "unlock", eid)
        return [{**k, "name": full + " (hold to unlock)"}]
    if dom == "cover":
        return [live(("open", "opening"), ("closed", "closing"), _svc(dom, "toggle", eid))]
    if dom == "media_player":
        return [live(("playing",), ("paused", "idle", "off", "standby", "on"), _svc(dom, "media_play_pause", eid))]
    if dom == "vacuum":
        return [live(("cleaning",), ("docked", "idle", "paused"), _svc(dom, "start", eid),
                     hold_action=_svc(dom, "return_to_base", eid))]
    if dom in ("input_select", "select"):  # never wraps round: some lists must stop at the last choice
        return [item({**base, "icon": "fluent:E8FD", "widget": {"type": "ha_select", "entity_id": eid, "states": {
                          str(o): {"label": str(o), "icon": "fluent:E8FD", "color": "sky", "top": name[:12]}
                          for o in (at.get("options") or [])[:40]}},
                      "action": _svc(dom, "select_next", eid, cycle=False),
                      "hold_action": _svc(dom, "select_previous", eid, cycle=False)})]
    if dom == "climate":
        step = {"type": "thermostat", "entity_id": eid}
        return [item({"widget": {"type": "thermostat", "entity_id": eid}, "label_pos": "middle", "font_size": 15}),
                item({"icon": "fluent:up", "icon_color": "orange", "label": "Warmer", "action": {**step, "step": 1}}, full + " warmer"),
                item({"icon": "fluent:down", "icon_color": "sky", "label": "Cooler", "action": {**step, "step": -1}}, full + " cooler")]
    if dom == "weather":
        if obj.startswith("nws"):  # its id contains the home's location
            return []
        return [item({"widget": {"type": "weather", "entity_id": eid}, "font_size": 14})]
    if dom == "binary_sensor":
        return [live(("on",), ("off", "unavailable"))]
    if dom == "sensor":
        unit = str(at.get("unit_of_measurement") or "")
        unit = "°" if unit.startswith("°") else unit if len(unit) < 4 else ""
        if _number(s.get("state")):
            return [item({"widget": {"type": "ha_sensor", "entity_id": eid, "name": name[:12], "unit": unit},
                          "label_pos": "middle", "font_size": 20})]
        if at.get("device_class") == "timestamp":
            return []
        return [item({"widget": {"type": "ha_state", "entity_id": eid}, "top_label": name[:12], "label_pos": "middle"})]
    return []


def sections(ha) -> list[dict]:
    """[{title, items}] grouped by kind. Raises if Home Assistant can't be reached."""
    if not ha.configured:
        return []
    if time.time() - _cache["t"] > 60 or _cache["src"] is not ha:
        states = sorted(ha._req("GET", "/api/states"),
                        key=lambda s: str((s.get("attributes") or {}).get("friendly_name") or s["entity_id"]).lower())
        out = []
        for title, doms in GROUPS:
            items = [i for s in states if s["entity_id"].split(".")[0] in doms for i in items_for(s)]
            if items:
                out.append({"title": title, "items": items})
        _cache.update(t=time.time(), src=ha, out=out)
    return _cache["out"]
