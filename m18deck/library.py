"""Everything the simple editor can put on a key with one click. Each item is a complete key."""
from __future__ import annotations

from . import apps, games, starter, updates, winsys

S = "slate"


def _k(label, icon, color, action, **extra):
    return {"label": label, "icon": "fluent:" + icon, "icon_color": color, "action": action, **extra}


def _hk(label, icon, color, keys):
    return _k(label, icon, color, {"type": "hotkey", "keys": keys})


def _item(name, words, key, note=""):
    return {"name": name, "words": words, "key": key, **({"note": note} if note else {})}


def _live(w, **extra):
    return {"widget": {"type": w}, "label_pos": "middle", **extra}


def basics() -> list[dict]:
    st = starter
    sound = [
        _item("Volume up", "louder sound", st.vol("up")),
        _item("Volume down", "quieter sound (hold to mute)", st.vol("down")),
        _item("Mute sound", "silence volume", {"widget": {"type": "volume"}, "icon": "fluent:volume", "icon_color": S,
                                               "action": {"type": "volume", "mute": "toggle"}}),
        _item("Mute microphone", "mic talk voice discord", st.MIC),
        _item("Switch speakers / headset", "switch output device headphones audio", st.output_key()),
        _item("Play / pause", "music video spotify media", st.media("play_pause")),
        _item("Next song", "skip track music media", st.media("next")),
        _item("Previous song", "back track music media", st.media("prev")),
        _item("Stop music", "media", st.media("stop")),
    ]
    live = [
        _item("Clock", "time hour", st.CLOCK),
        _item("Date", "day calendar", st.DATE),
        _item("Weather", "temperature forecast rain", st.WEATHER),
        _item("CPU use", "processor load performance", _live("cpu")),
        _item("Memory use", "ram performance", _live("ram")),
    ]
    pc = [
        _item("Screenshot (pick an area)", "snip capture picture", st.SNIP),
        _item("Screenshot (whole screen)", "capture picture photo print",
              _hk("Photo", "E722", "sky", "win+printscreen")),
        _item("Save last 30 seconds", "clip record game bar xbox video", _hk("Clip", "record", "red", "win+alt+g"), "Uses Xbox Game Bar"),
        _item("Start / stop recording", "record game bar xbox video", _hk("Record", "E714", "red", "win+alt+r"), "Uses Xbox Game Bar"),
        _item("Show desktop", "minimise windows", _hk("Desktop", "desktop", "teal", "win+d")),
        _item("See all windows", "task view switch", _hk("Windows", "E7C4", "teal", "win+tab")),
        _item("Switch window", "alt tab", _hk("Switch", "E8AB", "teal", "alt+tab")),
        _item("Close window", "quit exit", _hk("Close", "E8BB", "red", "alt+f4")),
        _item("Copy", "clipboard", _hk("Copy", "E8C8", "sky", "ctrl+c")),
        _item("Paste", "clipboard", _hk("Paste", "E77F", "sky", "ctrl+v")),
        _item("Undo", "", _hk("Undo", "undo", S, "ctrl+z")),
        _item("Redo", "", _hk("Redo", "redo", S, "ctrl+y")),
        _item("Save", "file", _hk("Save", "save", "green", "ctrl+s")),
        _item("File Explorer", "files folder", _hk("Files", "folder", "amber", "win+e")),
        _item("Task Manager", "processes", _hk("Tasks", "chart", "teal", "ctrl+shift+esc")),
        _item("Windows settings", "options", _hk("Settings", "settings", S, "win+i")),
        _item("Emoji picker", "smiley", _hk("Emoji", "E76E", "amber", "win+period")),
        _item("Lock PC", "security", _k("Lock", "lock", "amber", {"type": "system", "op": "lock"})),
        _item("Turn off screen", "monitor display", _k("Screen off", "E7F4", "violet", {"type": "system", "op": "monitor_off"})),
        _item("Sleep PC", "power", _k("Sleep", "moon", "violet", {"type": "system", "op": "sleep"})),
    ]
    deck = [
        _item("Go back", "return screen", st.BACK),
        _item("Home screen", "", _k("Home", "home", "sky", {"type": "home"})),
        _item("Next screen", "page", _k("Next", "E72A", S, {"type": "base_next"})),
        _item("Previous screen", "page", _k("Previous", "back", S, {"type": "base_prev"})),
        _item("Brighter deck", "brightness light", _k("Brighter", "sun", "amber", {"type": "brightness", "step": 15})),
        _item("Dimmer deck", "brightness dark", _k("Dimmer", "E708", S, {"type": "brightness", "step": -15})),
        _item("Brighter light strip", "led", _k("Lights +", "EA80", "amber", {"type": "led", "step": 15})),
        _item("Dimmer light strip", "led", _k("Lights −", "EA80", S, {"type": "led", "step": -15})),
        _item("Update this app", "new version download github m18 deck",
              _k("Update", "E896", S, {"type": "url", "url": updates.PAGE},
                 when=[{"if": {"type": "update"}, "bg": "#15803d", "color": "#ffffff", "label": "New version"}]),
              "Turns green when there's a new version"),
    ]
    return [{"id": "sound", "title": "Sound & music", "items": sound},
            {"id": "live", "title": "Clock, weather & stats", "items": live},
            {"id": "pc", "title": "Windows", "items": pc},
            {"id": "deck", "title": "Deck controls", "items": deck}]


def app_items(running: set[str] = frozenset()) -> list[dict]:
    return [{"open": a["exe"] in running, **_item(a["name"], a["exe"], apps.key_for(a))} for a in apps.installed()]


def game_items() -> list[dict]:
    return [{"id": g["id"], **_item(g["name"], "game " + g["store"], starter.game_key(g))} for g in games.installed()]


def app_volume_items() -> list[dict]:
    """Volume keys for programs that are making sound at the moment."""
    by_exe = {a["exe"]: a for a in apps.installed() if a["exe"]}
    out = []
    for exe in winsys.audio_apps():
        a = by_exe.get(exe)
        if not a:
            continue
        n = a["name"]
        out += [_item(f"{n} louder", "app volume up mixer", {**starter.vol("up", exe), "top_label": n[:12]}),
                _item(f"{n} quieter", "app volume down mixer", {**starter.vol("down", exe), "top_label": n[:12]}),
                _item(f"Mute {n}", "app volume mixer", starter.app_level(a))]
    return out


# Icon picker: Segoe Fluent codes with search words
ICONS = [tuple(x.split(" ", 1)) for x in """
E80F home house
E7FC game controller
E768 play start
E769 pause
E71A stop
E893 next skip
E892 previous
E767 volume sound speaker
E74F mute silent
E720 microphone mic talk
F781 mic off mute
E7F6 headphones
E7F5 speakers
E8D6 music note
E81D record target aim
E714 video camera
E722 camera photo
E924 snip screenshot
E753 cloud
E706 sun bright day
E708 moon night
E945 lightning bolt power energy skill
E7E8 power on off
E730 shield defend armor
EA18 shield armor protect
F272 weapon target crosshair
E7C1 flag marker
E707 map location pin
E774 globe world web
E81E layers map mining
E7B8 box inventory bag loot
E719 shop store bag market
E7BF cart shop buy
E77B person character player
E716 people party social friends team
E8BD chat message
E715 mail
E717 phone call
E8F2 chat bubble
E734 star favorite
E735 star filled
EB51 heart health
EB52 heart filled health
E8E1 like thumbs up
E8E0 dislike thumbs down
E76E smile emoji
E7BA warning danger
E946 info
E897 help question
E72E lock
E785 unlock
E713 settings gear
E90F tools repair wrench build craft
E70F edit pencil
E74D delete trash
E74E save
E8C8 copy
E77F paste
E8C6 cut scissors
E7A7 undo
E7A6 redo
E72C refresh reload
E895 sync reset
E721 search
E8A3 zoom in
E71F zoom out
E890 eye view look
E8B7 folder
E8A5 document file
E82D book wiki guide
E8F1 library books
E787 calendar
E823 clock time
E916 stopwatch timer
EA8F bell alert
E7F4 screen monitor
E7C4 windows task
E8BB close x
E73E check yes done
E710 add plus
E738 minus remove
E74A up arrow
E74B down arrow
E72B back left arrow
E72A forward right arrow
E70E chevron up
E70D chevron down
E8AB swap switch trade
E8EE repeat loop
E8B1 shuffle random
E896 download down gear
E898 upload up
E72D exit leave share
E8A7 open window
E95B headset support call tower
E701 wifi signal ping
E702 bluetooth
E709 plane airplane fly
E804 car drive vehicle
EC4A gauge speed engine
EC49 speed cruise
EA80 light lamp flashlight
E790 paint colour palette
E8EF calculator
E9D2 chart stats builds
E9D9 pulse health activity
E9E9 mixer sliders
E950 chip cpu
E83F battery
E8D7 key permissions
E8FD list quest
E8CB sort
E825 bank building
E913 landscape base outpost
E99A robot
ED54 laugh happy grin
E9CA thermometer temperature
""".strip().splitlines()]
