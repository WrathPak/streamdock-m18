"""python -m unittest discover tests   (uses a temporary data folder and never touches the deck)"""
import atexit
import json
import os
import re
import shutil
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
TMP = tempfile.mkdtemp(prefix="m18test")
atexit.register(shutil.rmtree, TMP, ignore_errors=True)
os.environ.update(M18DECK_DATA=TMP, M18DECK_DEMO="1")

from fastapi.testclient import TestClient  # noqa: E402

from m18deck import actions, apps, backup, games, ha_library, mykeys, paths, plugins, rules, share, starter, steam, updates, weather, web  # noqa: E402
from m18deck.engine import Engine  # noqa: E402
from m18deck.store import Store  # noqa: E402

starter.first_run(Store())
FIRST = set(Store().scenes)
for _p in [*starter.GENERATED, *starter.presets()]:
    starter.add(Store(), _p)
engine = Engine()
api = TestClient(web.create_app(engine), base_url="http://127.0.0.1")


def game(gid, path, exes=()):
    return {"id": gid, "name": gid, "path": path, "exes": list(exes), "store": "x", "launch": {"type": "none"},
            "icon": "fluent:game", "_dirs": {games._norm(path) + os.sep}}


class Poe2Character(unittest.TestCase):
    """Names are made up. The log never says who logged in, so it has to be worked out."""
    def setUp(self):
        self.s, self.n = self.fresh(), 0

    @staticmethod
    def fresh(picks=None, no=None):
        from m18deck.poe2 import LogState
        return LogState({} if picks is None else picks, set() if no is None else no)

    def feed(self, *events, into=None):
        for e in events:
            self.n += 1
            kind, *a = e.split()
            tail = {"login": "Async connecting to dal.login.pathofexile2.com:21268",
                    "area": 'Generating level {1} area "{0}" with seed 1', "up": ": {0} (Witch) is now level {1}",
                    "dies": ": {0} has been slain.", "joins": ": {0} has joined the area."}[kind].format(*a)
            line = f"2026/01/01 {self.n // 3600:02}:{self.n // 60 % 60:02}:{self.n % 60:02} 123 abc [INFO Client 1] {tail}"
            self.log = getattr(self, "log", []) + [line]
            (into or self.s).feed(line)

    def two(self):
        self.feed("login", "area G1_1 1", "up Ann 2", "area G2_town 32", "up Ann 30",
                  "login", "area G1_1 1", "up Bob 2", "dies Bob", "area G1_town 15")

    def test_area_tells_who_it_is(self):
        self.two()
        self.assertEqual((self.s.character, self.s.level, self.s.deaths), ("Bob", 2, 1))
        self.feed("login")
        self.assertEqual((self.s.character, self.s.level), ("", 0))
        self.feed("area G2_town 32")
        self.assertEqual((self.s.character, self.s.level, self.s.deaths, self.s.asking), ("Ann", 30, 0, False))
        self.feed("login", "area G1_town 15")
        self.assertEqual(self.s.character, "Bob")

    def test_same_place_or_unknown_place_asks(self):
        self.two()
        self.feed("area G2_town 32", "login", "area G2_town 32")
        self.assertTrue(self.s.asking)
        self.assertEqual(sorted(self.s.likely), ["Ann", "Bob"])
        self.s.pick("Ann")
        self.assertEqual((self.s.character, self.s.asking), ("Ann", False))
        self.feed("login", "area G9_9 60")
        self.assertTrue(self.s.asking)
        self.feed("up Bob 3")  # a level-up of your own character answers it
        self.assertEqual((self.s.character, self.s.level, self.s.asking), ("Bob", 3, False))

    def test_party_members_never_take_over(self):
        self.two()
        self.feed("up Stranger 90", "dies Stranger")
        self.assertEqual((self.s.character, self.s.deaths), ("Bob", 1))
        self.feed("login", "area G9_9 60", "joins Guest", "up Guest 50", "up Stranger 91")
        self.assertTrue(self.s.asking)
        self.assertEqual([c.name for c in self.s.options()], ["Bob", "Ann", "Stranger"])
        self.s.pick("")  # not listed: the next new name is the player, but not someone who joined
        self.feed("up Guest 51")
        self.assertEqual(self.s.character, "")
        self.feed("up Cat 60")
        self.assertEqual((self.s.character, self.s.level), ("Cat", 60))

    def test_wrong_guess_corrected_by_hand(self):
        self.two()
        self.feed("login", "area G2_town 32", "area G2_1 16")
        self.assertEqual(self.s.character, "Ann")
        self.s.pick("Bob")
        self.assertEqual(self.s.chars["Ann"].area, ("G2_town", 32))
        self.assertEqual(self.s.chars["Bob"].area, ("G2_1", 16))

    def test_removed_and_restart(self):
        self.two()
        self.feed("login", "area G9_9 60")
        self.s.pick("Ann")
        self.feed("area G3_1 40", "login", "area G3_1 40")
        self.assertEqual(self.s.character, "Ann")
        again = self.fresh(self.s.picks)
        for line in self.log:
            again.feed(line)
        self.assertEqual(again.chars, self.s.chars)
        self.assertEqual((again.character, again.asking), ("Ann", False))
        self.s.forget("Bob")
        self.feed("up Bob 9")
        self.assertNotIn("Bob", [c.name for c in self.s.options()])

    def test_blank_until_in_a_zone_and_sure_who(self):
        from m18deck.widgets import widget_value
        def shown():
            with mock.patch.object(engine.poe2, "log_state", lambda: self.s), \
                    mock.patch.object(engine, "running_exes", lambda: {"pathofexilesteam.exe"}):
                return [widget_value({"type": "poe2", "show": x}, engine)[0] for x in ("zone", "time", "level", "deaths")]
        self.two()
        self.assertNotIn("—", shown())
        for line in ("2026/01/02 10:00:00 ***** LOG FILE OPENING *****",
                     "2026/01/02 10:00:00 123 abc [INFO Client 1] Closing game gracefully"):
            self.feed("area G1_town 15")
            self.s.feed(line)
            self.assertEqual(shown(), ["—"] * 4)
            self.feed("login", "area G1_town 15")
            self.assertEqual(self.s.character, "Bob")
        self.feed("login")
        self.assertEqual(shown(), ["—"] * 4)
        self.feed("area G1_town 15")
        self.assertNotIn("—", shown())
        self.feed("login", "area G9_9 60")  # in a zone, but not sure who
        self.assertTrue(self.s.asking)
        self.assertEqual(shown()[2:], ["—", "—"])
        self.s.pick("Ann")
        self.assertNotIn("—", shown())

    def test_deck_asks_and_goes_back(self):
        self.two()
        self.feed("login", "area G9_9 60")
        tail = mock.Mock(state=self.s)
        starter.add(engine.store, "path-of-exile-2")
        with mock.patch.object(engine.poe2, "log_state", lambda: self.s), mock.patch.object(engine.poe2, "_tail", tail), \
                mock.patch.object(engine, "running_exes", lambda: {"pathofexilesteam.exe"}):
            engine.show_scene("path-of-exile-2")
            normal = engine.scene_keys("path-of-exile-2")
            keys = engine.visible_keys()
            self.assertEqual({p: k["label"] for p, k in keys.items()},
                             {"r0c1": "SELECT", "r0c2": "YOUR", "r0c3": "CHAR", "r1c1": "Bob", "r1c2": "Ann", "r1c3": "Not\nlisted"})
            actions.run_action(engine._key_def("r1c2")[0], engine)
            self.assertEqual(self.s.character, "Ann")
            self.assertEqual(engine.visible_keys(), normal)
            actions.run_action(engine._key_def("r0c2")[1], engine)  # hold Level
            self.assertEqual(engine.visible_keys()["r0c1"]["label"], "SELECT")
            engine.home()
            self.assertNotIn("SELECT", [k.get("label") for k in engine.visible_keys().values()])
            engine.show_scene("path-of-exile-2")
            self.assertEqual(engine.visible_keys(), normal)

    def test_layout_is_centered(self):
        from m18deck.engine import char_keys
        for n in range(0, 12):
            s = self.fresh()
            for i in range(n):
                s._play(f"C{i}")
            keys = char_keys(s)
            self.assertEqual(len(keys), 3 + min(n, 9) + 1)
            for row in "12":
                cols = sorted(int(p[3]) for p in keys if p[1] == row)
                self.assertEqual(cols, sorted(4 - c for c in cols))


class UpdateNotice(unittest.TestCase):
    def setUp(self):
        engine.store.update_settings({"check_updates": True})
        self.addCleanup(setattr, engine.updates, "found", "")

    def check(self, tag):
        reply = mock.MagicMock()
        reply.__enter__.return_value.read.return_value = json.dumps({"tag_name": tag, "html_url": "https://bad.example"}).encode()
        with mock.patch("urllib.request.urlopen", return_value=reply):
            return api.post("/api/easy/check-update")

    def test_only_newer_versions(self):
        with mock.patch("m18deck.updates.VERSION", "1.9.0"):
            for tag, want in (("v1.10.0", "1.10.0"), ("v2.0", "2.0.0"), ("v1.9.0", ""), ("v1.8.9", "")):
                self.assertEqual(self.check(tag).json()["update"], want, tag)
                self.assertEqual(engine.state()["update"], want)
            self.check("v3.0.0")
            engine.store.update_settings({"check_updates": False})
            self.assertEqual(engine.state()["update"], "")

    def test_page_is_fixed_and_errors_are_plain(self):
        self.assertEqual(self.check("v99.0.0").json()["update_page"], "https://github.com/WrathPak/streamdock-m18/releases/latest")
        self.assertEqual(self.check("<script>").status_code, 502)
        with mock.patch("urllib.request.urlopen", side_effect=OSError("no internet")):
            r = api.post("/api/easy/check-update")
        self.assertEqual((r.status_code, r.json()["detail"]), (502, "Couldn't reach GitHub. Try again later."))


class ReturnToGame(unittest.TestCase):
    def setUp(self):
        starter.add(engine.store, "path-of-exile-2")
        engine.store.update_settings({"app_return_s": 20})
        engine.app_scene, engine.auto_switch, engine.manual, engine.stack, engine._down = "path-of-exile-2", True, False, [], {}
        self.addCleanup(lambda: (setattr(engine, "app_scene", None), engine.home()))

    def after(self, s):
        engine._return_check(max(engine._last_input, engine._moved) + s)
        return engine.current

    def test_goes_back_after_a_while(self):
        engine.home()
        self.assertEqual(engine.current, "home")
        self.assertEqual(self.after(19), "home")
        engine._last_input = time.time() + 100  # another press starts the wait again
        self.assertEqual(self.after(19), "home")
        self.assertEqual(self.after(21), "path-of-exile-2")
        engine._last_input = 0

    def test_from_a_screen_opened_on_home(self):
        engine.home()
        engine.push_scene("forecast")
        self.assertEqual(self.after(21), "path-of-exile-2")

    def test_stays_when_it_should(self):
        engine.push_scene("forecast")  # opened from the game's own screen: like its second page
        self.assertEqual(self.after(999), "forecast")
        engine.home()
        engine._down = {"r0c0": 1.0}  # a button is being held
        self.assertEqual(self.after(999), "home")
        engine._down = {}
        engine.store.update_settings({"app_return_s": 0})
        self.assertEqual(self.after(999), "home")
        engine.store.update_settings({"app_return_s": 20})
        engine.app_scene = None  # no game in front
        self.assertEqual(self.after(999), "home")


class NothingPersonal(unittest.TestCase):
    def test_shipped_files(self):
        """Nothing that ships may hold a private address, path or token."""
        bad = re.compile(r"192\.168\.|users[\\/]+(?!me\b)\w|token=\w|SteamLibrary", re.I)
        for f in [*ROOT.glob("m18deck/presets/*.json"), *ROOT.glob("m18deck/static/easy.html"),
                  *(ROOT / "m18deck" / n for n in ("store.py", "starter.py", "library.py", "easy_api.py", "ha_library.py", "mykeys.py", "plugins.py", "backup.py"))]:
            self.assertIsNone(bad.search(f.read_text("utf-8")), f.name)

    def test_no_home_assistant_needed(self):
        for sid, s in engine.store.scenes.items():
            for p, k in s["keys"].items():
                self.assertTrue(share._ok(k), f"{sid} {p}")


class FirstRun(unittest.TestCase):
    def test_screens(self):
        self.assertLessEqual({"home", "forecast", "apps"}, FIRST)
        self.assertLessEqual(FIRST, {"home", "forecast", "apps", "games", "path-of-exile-2"})
        self.assertLessEqual({"home", "media", "mixer", "desktop", "star-citizen", "sc-combat", "path-of-exile-2",
                              "reaper", "forecast"}, set(engine.store.scenes))
        self.assertEqual(engine.store.settings["mode"], "simple")

    def test_every_link_works(self):
        for sid, s in engine.store.scenes.items():
            for a in share._links(s):
                self.assertIn(a["scene"], engine.store.scenes, sid)


class BasicScreens(unittest.TestCase):
    def test_games_most_played_first(self):
        g = [{**game(n, "x:/" + n), "playtime": p, "last_played": 1} for n, p in (("epic", 0), ("some", 5), ("most", 900))]
        with mock.patch.object(games, "installed", return_value=g), mock.patch.object(apps, "find", return_value=None):
            self.assertEqual([k["label"] for k in starter.games_screen()["keys"].values()], ["most", "some", "epic"])

    def test_apps_skips_what_is_missing(self):
        with mock.patch.object(apps, "find", return_value=None), mock.patch.object(starter, "_browser", return_value=None):
            self.assertEqual([k["label"] for k in starter.apps_screen()["keys"].values()], ["Files"])

    def test_path_of_exile_2_only_when_installed(self):
        with mock.patch.object(apps, "find", return_value=None):
            for g, there in (([], False), ([game("steam:2694490", "x:/p")], True)):
                with mock.patch.object(games, "installed", return_value=g):
                    scenes, settings = starter.basic()
                self.assertEqual("path-of-exile-2" in scenes, there)
                self.assertNotIn("path-of-exile-2", settings["base_scenes"])

    def test_steam_playtime(self):
        with tempfile.TemporaryDirectory() as t:
            f = Path(t, "userdata/1/config/localconfig.vdf")
            f.parent.mkdir(parents=True)
            f.write_text('"UserLocalConfigStore"\n{ "x" { "apps" { "9" { "Playtime" "1" } } } "Software" { "Valve" { "Steam" '
                         '{ "Apps" { "7" { "LastPlayed" "3" "Playtime" "42" } "8" { "a" "q\\"}" } } } } } }')
            with mock.patch.object(steam, "root", return_value=Path(t)):
                self.assertEqual(steam.playtimes(), {"7": 42})
            with mock.patch.object(steam, "root", return_value=Path(t, "none")):
                self.assertEqual(steam.playtimes(), {})


class SecondScreen(unittest.TestCase):
    def setUp(self):
        for sid, side, to in (("page1", "right", "page2"), ("page2", "left", "page1")):
            engine.store.save(sid, {"name": sid, "keys": {}, "rotation": False, "aux": {side: {"press": {"type": "scene", "scene": to}}}})
            self.addCleanup(engine.store.delete, sid)
        self.addCleanup(engine.stack.clear)

    def test_right_opens_it_and_left_goes_back(self):
        engine.show_scene("page1")
        for _ in range(3):
            engine.push_scene(engine._aux_def("right")["press"]["scene"])
            self.assertEqual(engine.current, "page2")
            engine.push_scene(engine._aux_def("left")["press"]["scene"])
            self.assertEqual((engine.current, len(engine.stack)), ("page1", 1))
        self.assertEqual({s["id"]: s["next"] for s in engine.store.list()}["page1"], "page2")

    def test_deleted_second_screen_gives_the_button_back(self):
        engine.store.delete("page2")
        self.assertEqual(engine._aux_def("right", "page1")["press"]["type"], "base_next")

    def test_shared_together(self):
        pack = share.export(engine.store, "page1")
        self.assertEqual(set(pack["scenes"]), {"page1", "page2"})
        new = share.import_pack(engine.store, pack)["id"]
        second = engine.store.get(new)["aux"]["right"]["press"]["scene"]
        for i in (new, second):
            self.addCleanup(engine.store.delete, i)
        self.assertNotIn(second, ("page1", "page2"))
        self.assertEqual(engine.store.get(second)["aux"]["left"]["press"]["scene"], new)
        bad = {"m18deck": 1, "main": "x", "scenes": {"x": {"keys": {}, "aux": {"right": {"press": {"type": "shell", "command": "x"}}}}}}
        i = share.import_pack(engine.store, bad)["id"]
        self.addCleanup(engine.store.delete, i)
        self.assertNotIn("aux", engine.store.get(i))


class LiveKeys(unittest.TestCase):
    def test_every_live_key_is_explained(self):
        from m18deck import plugins
        html = (Path(plugins.__file__).parent / "static" / "easy.html").read_text(encoding="utf-8")
        body = html.split("function liveText(k)")[1].split("function keyPanel()")[0]
        for t in plugins.BUILTIN_WIDGETS:
            self.assertIn(f'case "{t}":', body)


class ChangeWhen(unittest.TestCase):
    def shown(self, key):
        im = engine.render_pos(key)
        return im.getpixel((32, 60)), im.getpixel((1, 32))

    def test_update_button_turns_green_and_back(self):
        key = {"label": "", "icon": "fluent:E896", "when": [{"if": {"type": "update"}, "bg": "#15803d"}]}
        self.addCleanup(setattr, engine.updates, "found", "")
        engine.updates.found = ""
        self.assertEqual(self.shown(key)[0], (0, 0, 0))
        engine.updates.found = "999.0.0"
        self.assertGreater(self.shown(key)[0][1], 100)
        engine.updates.found = updates.VERSION
        self.assertEqual(self.shown(key)[0], (0, 0, 0))

    def test_first_true_one_wins_and_pictures_get_a_border(self):
        on = {"type": "always"}
        key = {"when": [{"if": {"type": "app_open"}, "bg": "#ff0000"}, {"if": on, "bg": "#00ff00"}, {"if": on, "bg": "#0000ff"}]}
        self.assertEqual(rules.active(key, engine)["bg"], "#00ff00")
        self.assertEqual(rules.restyle({"image": "x.png"}, {"bg": "#00ff00"}), {"image": "x.png", "border": "#00ff00"})
        self.assertGreater(self.shown({"image": "x.png", "when": [{"if": on, "bg": "#00ff00"}]})[1][1], 200)

    def test_conditions(self):
        def on(**c):
            return rules.true_now(c, engine)
        with mock.patch.object(engine, "running_exes", lambda: {"a.exe"}), mock.patch.object(engine, "foreground", "a.exe"), \
                mock.patch.object(rules.winsys, "get_volume", lambda: (50, True)):
            self.assertTrue(on(type="app_open", app="A.exe") and on(type="app_closed", app="b.exe") and on(type="app_front", app="a.exe"))
            self.assertFalse(on(type="app_closed", app="a.exe") or on(type="app_closed", app="") or on(type="app_open", app="b.exe"))
            self.assertTrue(on(type="muted") and on(type="volume_above", value=49) and on(type="volume_below", value=51))
            self.assertFalse(on(type="volume_above", value=50))
        for hour, late, day in ((23, True, False), (3, True, False), (12, False, True)):
            with mock.patch.object(rules.time, "localtime", lambda h=hour: time.struct_time((2026, 1, 1, h, 0, 0, 0, 1, 0))):
                self.assertEqual((on(type="time", **{"from": "22:00", "to": "07:00"}), on(type="time", **{"from": "09:00", "to": "17:00"})), (late, day))
        ha = mock.Mock(configured=True)
        ha.state = lambda e: {"state": {"a": "on", "t": "71.5", "u": "unavailable"}[e]}
        with mock.patch.object(engine, "ha", ha):
            self.assertTrue(on(type="ha", entity_id="a", op="is", value="On") and on(type="ha", entity_id="t", op="above", value="70"))
            self.assertFalse(on(type="ha", entity_id="a", op="is not", value="on") or on(type="ha", entity_id="u", op="is not", value="on"))
        for bad in ({}, {"type": "x"}, {"type": "time"}, {"type": "volume_above", "value": "x"}, {"type": []}):
            self.assertFalse(rules.true_now(bad, engine), bad)

    def test_every_rule_can_be_read(self):
        for t, (_, ps) in rules.RULES.items():
            self.assertIn(rules.true_now({"type": t, **{p: d for p, _, d in ps}}, engine), (True, False), t)

    def test_sharing_keeps_only_safe_ones(self):
        self.assertEqual(rules.clean([{"if": {"type": "ha", "entity_id": "lock.x"}, "bg": "#ffffff"}, {"if": {"type": "x"}}, 3,
                                      {"if": {"type": "app_open", "app": "a.exe", "x": 1}, "bg": "red\"", "label": "Hi", "y": 2}]),
                         [{"if": {"type": "app_open", "app": "a.exe"}, "label": "Hi"}])


class Colors(unittest.TestCase):
    def test_weather_clock_and_date_take_a_color(self):
        from m18deck import render
        for key, label, field in (({"icon": "wx:partlycloudy"}, "43", "icon_color"), ({"label_pos": "middle"}, "3:45", "fg")):
            im = render.render_key({**key, field: "#ff0000"}, label)
            icon = im.crop((0, 0, 64, 42)) if field == "icon_color" else im
            self.assertTrue(any(r > 200 and g < 60 and b < 60 for _, (r, g, b) in icon.getcolors(9999)), field)
            self.assertFalse(any(b > 120 for _, (r, g, b) in icon.getcolors(9999)), field)


class Backups(unittest.TestCase):
    def snap(self):
        return {f.relative_to(TMP).as_posix(): f.read_bytes() for f in backup._files()}

    def setUp(self):
        self.addCleanup(shutil.rmtree, backup.DIR, True)

    def test_start_over_and_back(self):
        (Path(TMP) / "secrets/ha_token.txt").write_text("secret")
        self.addCleanup((Path(TMP) / "secrets/ha_token.txt").unlink)
        (Path(TMP) / "images/mine.png").write_bytes(b"pic")
        plugins.DIR.mkdir(exist_ok=True)
        self.addCleanup(shutil.rmtree, plugins.DIR, True)
        (plugins.DIR / "bk.py").write_text("KEYS=[{'name':'Bk','key':{'label':'x'}}]", "utf-8")
        plugins.load()
        mykeys.add("Mine", {"label": "m"})
        self.addCleanup(mykeys.FILE.unlink, True)
        engine.store.update_settings({"home_assistant": {"url": "http://ha.example"}, "led": {"brightness": 7}})
        self.addCleanup(engine.store.update_settings, {"home_assistant": {"url": ""}})
        before = self.snap()
        saved = api.post("/api/easy/backups", json={"name": "Full deck"}).json()[0]
        self.assertEqual((saved["name"], saved["auto"]), ("Full deck", False))
        import zipfile
        self.assertNotIn("secret", " ".join(zipfile.ZipFile(backup._path(saved["id"])).namelist()))

        self.assertEqual(api.post("/api/easy/start-over").status_code, 200)
        self.assertEqual(set(engine.store.scenes), FIRST)
        self.assertEqual((mykeys.load(), plugins.keys(), engine.ha.configured, engine.current), ([], [], False, "home"))
        self.assertFalse(engine.store.settings.get("welcomed"))

        self.assertEqual(api.post(f"/api/easy/backups/{saved['id']}/load").status_code, 200)
        self.assertEqual(self.snap(), before)
        self.assertEqual((len(mykeys.load()), len(plugins.keys()), engine.ha.configured), (1, 1, True))
        self.assertEqual([b["name"] for b in api.get("/api/easy/backups").json() if b["auto"]],
                         ["Before loading a backup", "Before starting over"])

    def test_damaged_backup_changes_nothing(self):
        b = backup.create(engine.store, "x")
        f, before = backup._path(b["id"]), self.snap()
        raw = f.read_bytes()
        for bad in (b"junk", raw[:len(raw) // 2]):
            f.write_bytes(bad)
            self.assertEqual(api.post(f"/api/easy/backups/{b['id']}/load").status_code, 400)
            self.assertEqual(self.snap(), before)
        self.assertEqual(api.post("/api/easy/backups/nope/load").status_code, 404)

    def test_failed_write_puts_the_deck_back(self):
        before, real, n = self.snap(), backup._write, []

        def once(files):
            n.append(1)
            if len(n) == 1:
                next(iter(paths.SCENES.glob("*.json"))).unlink()
                raise PermissionError("in use")
            real(files)
        with mock.patch.object(backup, "_write", once):
            self.assertEqual(api.post("/api/easy/start-over").status_code, 500)
        self.assertEqual(self.snap(), before)


class GameDetection(unittest.TestCase):
    """Which screen shows depends on the running program, whatever drive or folder it's in."""

    def focus(self, path):
        with mock.patch("m18deck.winsys.foreground_app", return_value=(path.split("\\")[-1].lower(), path, "")):
            engine._check_foreground()
        return engine.current

    def setUp(self):
        engine.store.save("mygame", {"name": "My game", "keys": {}, "games": ["steam:1"]})
        self.addCleanup(engine.store.delete, "mygame")
        engine.auto_switch = True
        engine.stack.clear()

    def test_any_drive(self):
        for folder in (r"D:\SteamLibrary\steamapps\common\Game", r"X:\ünï cødé\Game", r"\\nas\games\Game"):
            with mock.patch.object(games, "cached", return_value=[game("steam:1", folder)]):
                self.focus(r"C:\Windows\notepad.exe")
                self.assertNotEqual(engine.current, "mygame")
                self.assertEqual(self.focus(folder.upper() + r"\bin\win64\Game-Shipping.exe"), "mygame", folder)
                self.focus(r"C:\Windows\notepad.exe")

    def test_similar_folder_is_not_the_game(self):
        with mock.patch.object(games, "cached", return_value=[game("steam:1", r"D:\G\Game")]):
            self.assertIsNone(games.game_for("x.exe", r"D:\G\Game 2\x.exe"))

    def test_hidden_path_falls_back_to_exe_name(self):
        with mock.patch.object(games, "cached", return_value=[game("steam:1", r"D:\G", ["game.exe"])]):
            self.assertEqual(games.game_for("game.exe", ""), "steam:1")

    def test_steam_libraries(self):
        with tempfile.TemporaryDirectory() as t:
            root, lib = Path(t, "Steam"), Path(t, "Other drive")
            for p in (root / "steamapps", lib / "steamapps/common/Cool Game"):
                p.mkdir(parents=True)
            esc = str(lib).replace("\\", "\\\\")
            (root / "steamapps/libraryfolders.vdf").write_text(f'"path"  "{esc}"\n"path"  "Q:\\\\unplugged"')
            for aid, d in (("7", "Cool Game"), ("8", "Deleted Game")):
                (lib / f"steamapps/appmanifest_{aid}.acf").write_text(f'"appid" "{aid}"\n"name" "{d}"\n"installdir" "{d}"')
            with mock.patch.object(steam, "root", return_value=root):
                self.assertEqual([g["appid"] for g in steam.installed_games()], ["7"])


class Sharing(unittest.TestCase):
    def test_round_trip(self):
        pack = json.loads(json.dumps(share.export(engine.store, "star-citizen")))
        self.assertEqual(set(pack["scenes"]), {"star-citizen", "sc-combat"})
        r = api.post("/api/easy/import", json=pack).json()
        new = engine.store.get(r["id"])
        self.assertEqual(new["keys"]["r2c4"]["action"]["scene"], "sc-combat-2")
        for s in (r["id"], "sc-combat-2"):
            engine.store.delete(s)

    def test_dangerous_keys_are_dropped(self):
        bad = [{"type": "shell", "command": "x"}, {"type": "http", "url": "http://x?token=1"},
               {"type": "launch", "path": r"C:\Windows\System32\cmd.exe", "args": "/c x"},
               {"type": "launch", "path": r"\\evil\x.exe"}, {"type": "url", "url": "file:///c:/x.bat"},
               {"type": "multi", "actions": [{"type": "shell", "command": "x"}]}]
        keys = {f"r0c{i}": {"action": a} for i, a in enumerate(bad[:5])}
        keys["r1c0"] = {"hold_action": bad[5]}
        keys["r1c1"] = {"action": {"type": "hotkey", "keys": "m"}}
        r = api.post("/api/easy/import", json={"m18deck": 1, "main": "x", "scenes": {"x": {"name": "x", "keys": keys}}}).json()
        self.assertEqual((r["left_out"], list(engine.store.get(r["id"])["keys"])), (6, ["r1c1"]))
        engine.store.delete(r["id"])

    def test_bad_files(self):
        for p in ({}, {"m18deck": 1, "scenes": {"../x": {}}}, {"m18deck": 1, "scenes": {"x": {}}, "images": {"a": "AAAA"}}):
            self.assertEqual(api.post("/api/easy/import", json=p).status_code, 400)


class AddOns(unittest.TestCase):
    GOOD = """
hits = []
ACTIONS = {"t_act": {"desc": "x", "params": {"n": ("int", "")}, "run": lambda a, e: hits.append(a["n"])}}
WIDGETS = {"t_wid": {"desc": "x", "value": lambda w, e: ("hi", None)}}
KEYS = [{"name": "T", "key": {"action": {"type": "t_act", "n": 1}}}]
"""

    def setUp(self):
        plugins.DIR.mkdir(exist_ok=True)
        self.addCleanup(plugins.load)
        self.addCleanup(shutil.rmtree, plugins.DIR)

    def put(self, name, text):
        (plugins.DIR / name).write_text(text, "utf-8")

    def test_load_run_and_unload(self):
        self.put("good.py", self.GOOD)
        self.put("broken.py", "raise RuntimeError('boom')")
        self.put("steals.py", 'ACTIONS = {"hotkey": {"run": print}}')
        got = {p["file"]: p["ok"] for p in api.post("/api/easy/plugins/reload").json()}
        self.assertEqual(got, {"good.py": True, "broken.py": False, "steals.py": False})
        lib = api.get("/api/easy/library").json()
        self.assertIn("t_act", lib["actions"])
        self.assertEqual(lib["addons"][0]["name"], "T")
        self.assertTrue(plugins.run("t_act", {"n": 5}, engine))
        for _ in range(50):
            if plugins.value({"type": "t_wid"}, engine)[0] == "hi":
                break
            time.sleep(0.02)
        self.assertEqual(plugins.value({"type": "t_wid"}, engine), ("hi", None))
        self.assertFalse(share._ok({"action": {"type": "t_act"}}))
        self.assertFalse(share._ok({"widget": {"type": "t_wid"}}))
        (plugins.DIR / "good.py").unlink()
        plugins.load()
        self.assertNotIn("t_act", api.get("/api/easy/library").json()["actions"])
        self.assertIn("hotkey", api.get("/api/easy/library").json()["actions"])


class MyKeys(unittest.TestCase):
    def tearDown(self):
        mykeys.FILE.unlink(missing_ok=True)

    def test_add_replace_remove(self):
        api.post("/api/easy/my-keys", json={"name": "Lamp", "key": {"label": "a"}})
        l = api.post("/api/easy/my-keys", json={"name": "lamp", "key": {"label": "b"}}).json()
        self.assertEqual([i["key"]["label"] for i in l], ["b"])
        self.assertEqual(api.delete("/api/easy/my-keys/" + l[0]["id"]).json(), [])
        self.assertEqual(api.post("/api/easy/my-keys", json={"name": " ", "key": {}}).status_code, 400)

    def test_damaged_file_is_never_overwritten(self):
        mykeys.FILE.write_text("[{oops", "utf-8")
        self.assertEqual(api.post("/api/easy/my-keys", json={"name": "x", "key": {}}).status_code, 500)
        self.assertEqual(mykeys.FILE.read_text("utf-8"), "[{oops")


class HomeAssistant(unittest.TestCase):
    def keys(self, eid, state="on", **at):
        return [i["key"] for i in ha_library.items_for({"entity_id": eid, "state": state, "attributes": at})]

    def test_hidden_when_not_set_up(self):
        self.assertFalse(api.get("/api/easy/status").json()["ha"])
        self.assertEqual(api.get("/api/easy/ha").json(), [])

    def test_safe_keys(self):
        lock = self.keys("lock.door", "locked")[0]
        self.assertEqual((lock["action"]["service"], lock["hold_action"]["service"]), ("lock", "unlock"))
        lst = self.keys("input_select.x", "a", options=["a", "b"])[0]
        self.assertIs(lst["action"]["data"]["cycle"], False)
        self.assertEqual(self.keys("weather.nws_somewhere"), [])


class Api(unittest.TestCase):
    def test_pages(self):
        for u in ("/", "/easy", "/advanced", "/api/easy/library", "/api/easy/status", "/api/easy/pc", "/api/easy/gallery",
                  "/api/easy/keys/home", "/api/easy/thumb/home.png", "/api/easy/gallery/star-citizen.png", "/api/easy/open-programs", "/api/easy/outputs",
                  "/api/easy/icon.png?src=fluent:E80F&color=sky"):
            self.assertEqual(api.get(u).status_code, 200, u)

    def test_new_home_is_only_the_basics(self):
        self.assertEqual([k["widget"]["type"] for k in starter.home()["keys"].values()],
                         ["weather", "clock", "date", "volume_button", "play_pause", "volume_button"])

    def test_choose_home(self):
        old = dict(engine.store.settings)
        self.addCleanup(engine.store.update_settings, {k: old[k] for k in ("home_scene", "home_scenes")})
        engine.store.update_settings({"home_scenes": ["home", "forecast"]})
        self.assertEqual(api.post("/api/easy/home/media").json(), {"home": "media"})
        self.assertEqual(engine.home_list(), ["media", "forecast"])
        api.post("/api/easy/home/forecast")  # already one of the extra home screens
        self.assertEqual(engine.home_list()[0], "forecast")
        engine.home()
        self.assertEqual(engine.current, "forecast")
        self.assertEqual(api.post("/api/easy/home/nope").status_code, 404)

    def test_foreign_sites_refused(self):
        self.assertEqual(api.post("/api/run", json={"type": "none"}, headers={"Origin": "https://evil.example"}).status_code, 403)

    def test_pick_on_deck(self):
        engine.pick_mode(True)
        engine._on_button("r1c1", True)
        engine._on_button("r1c1", False)
        self.assertEqual(engine.picked["pos"], "r1c1")
        self.assertTrue(engine._q.empty())
        engine.pick_mode(False)

    def test_add_twice_keeps_changes(self):
        engine.store.save("reaper", {**engine.store.get("reaper"), "name": "Mine"})
        api.post("/api/easy/screens", json={"kind": "ready", "id": "reaper"})
        self.assertEqual(engine.store.get("reaper")["name"], "Mine")

    def test_weather_codes(self):
        self.assertEqual([weather.condition(c) for c in (0, 2, 3, 45, 61, 75, 95)],
                         ["sunny", "partlycloudy", "cloudy", "fog", "rainy", "snowy", "lightning"])


if __name__ == "__main__":
    unittest.main()
