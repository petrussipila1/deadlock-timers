"""hotkeys binding validation, config validation/migration, Windows-only hotkey smoke."""
import json
import sys
import tempfile
import unittest
from pathlib import Path

from deadlock_timers import hotkeys as hk
from deadlock_timers.config import DEFAULTS, Config


class ListLog:
    def __init__(self):
        self.rows = []

    def record(self, component, kind, **detail):
        self.rows.append((component, kind, detail))


class TestBindings(unittest.TestCase):
    def test_f13_override_replaces_defaults(self):
        b, problems = hk.bindings_report({"f13": "box:took"})
        self.assertEqual(problems, [])
        self.assertEqual([k for k, v in b.items() if v == "box:took"], ["f13"])
        self.assertEqual(hk.parse("f13"), (0, 0x7C))
        self.assertEqual(hk.parse("f24"), (0, 0x87))

    def test_new_keys_parse(self):
        self.assertEqual(hk.parse("num*")[1], 0x6A)
        self.assertEqual(hk.parse("num+")[1], 0x6B)
        self.assertEqual(hk.parse("ctrl+num+"), (hk.MOD_CONTROL, 0x6B))
        self.assertEqual(hk.parse("num-")[1], 0x6D)
        self.assertEqual(hk.parse("num.")[1], 0x6E)
        self.assertEqual(hk.parse("num/")[1], 0x6F)
        self.assertEqual(hk.parse("pause")[1], 0x13)
        self.assertEqual(hk.parse("scrolllock")[1], 0x91)

    def test_invalid_key_keeps_defaults(self):
        b, problems = hk.bindings_report({"f99": "box:took"})
        self.assertEqual(problems, ["HOTKEY f99 INVALID KEY"])
        self.assertEqual(b, hk.DEFAULT_BINDINGS)

    def test_invalid_action_keeps_defaults(self):
        b, problems = hk.bindings_report({"x": "box:tok"})
        self.assertEqual(problems, ["HOTKEY x -> box:tok INVALID ACTION"])
        self.assertEqual(b, hk.DEFAULT_BINDINGS)

    def test_unbind_and_clock_steps(self):
        b, problems = hk.bindings_report({"num9": "", "f14": "clock:-30", "f15": "clock:start"})
        self.assertEqual(problems, [])
        self.assertNotIn("num9", b)
        self.assertEqual(b["f14"], "clock:-30")

    def test_bindings_carries_problems(self):
        b = hk.bindings({"f99": "undo"})
        self.assertEqual(b.problems, ["HOTKEY f99 INVALID KEY"])
        self.assertEqual(dict(b), hk.DEFAULT_BINDINGS)

    def test_non_dict_overrides(self):
        b, problems = hk.bindings_report(["f13"])
        self.assertEqual(b, hk.DEFAULT_BINDINGS)
        self.assertEqual(len(problems), 1)

    def test_all_defaults_valid(self):
        for combo, action in hk.DEFAULT_BINDINGS.items():
            hk.parse(combo)
            self.assertTrue(hk.valid_action(action), action)

    def test_game_only_split(self):
        for a in ("kill:small", "box:took", "undo", "hide"):
            self.assertTrue(hk.is_game_only(a))
        for a in ("setup", "quit", "map", "clock:start", "clock:-10"):
            self.assertFalse(hk.is_game_only(a))


class TestConfig(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "config.json"
        self.log = ListLog()

    def tearDown(self):
        self.tmp.cleanup()

    def write(self, text, encoding="utf-8"):
        self.path.write_text(text, encoding=encoding)

    def test_defaults_when_missing(self):
        c = Config(self.path, self.log)
        self.assertEqual(dict(c), DEFAULTS)
        self.assertEqual(c.problems, [])
        self.assertTrue(c["map_rotate_team1"])
        self.assertEqual(c["mute"], [])
        self.assertEqual(c["route_collapse_after_s"], 840)

    def test_bom(self):
        self.write(json.dumps({"hero": "Haze"}), encoding="utf-8-sig")
        c = Config(self.path, self.log)
        self.assertEqual(c["hero"], "Haze")
        self.assertEqual(c.problems, [])

    def test_bad_json_backup_with_line_col(self):
        self.write('{"hero": "Haze",\n "team": }')
        c = Config(self.path, self.log)
        self.assertEqual(dict(c), DEFAULTS)
        self.assertEqual(len(c.problems), 1)
        self.assertIn("line 2", c.problems[0])
        self.assertFalse(self.path.exists())
        backups = list(Path(self.tmp.name).glob("config.corrupt-*.json"))
        self.assertEqual(len(backups), 1)
        self.assertRegex(backups[0].name, r"config\.corrupt-\d{8}-\d{6}\.json")
        self.assertTrue(any(r[1] == "corrupt" for r in self.log.rows))

    def test_null_file(self):
        self.write("null")
        c = Config(self.path, self.log)
        self.assertEqual(dict(c), DEFAULTS)
        self.assertEqual(len(c.problems), 1)

    def test_bad_values_fall_back(self):
        self.write(json.dumps({"team": 2, "map_px": 50, "voice": "yes", "ui_x": True,
                               "enemies": "Haze", "hotkeys": [], "hero": "Abrams", "map_px_ok": 1}))
        c = Config(self.path, self.log)
        for k in ("team", "map_px", "voice", "ui_x", "enemies", "hotkeys"):
            self.assertEqual(c[k], DEFAULTS[k], k)
        self.assertEqual(c["hero"], "Abrams")
        self.assertEqual(len(c.problems), 6)
        self.assertEqual(sum(r[1] == "bad_value" for r in self.log.rows), 6)

    def test_valid_values(self):
        self.write(json.dumps({"team": 1, "map_px": 400, "mute": ["rift"], "route_collapse_after_s": 600}))
        c = Config(self.path, self.log)
        self.assertEqual((c["team"], c["map_px"], c["mute"], c["route_collapse_after_s"]),
                         (1, 400, ["rift"], 600))
        self.assertEqual(c.problems, [])

    def test_migrate_map_flip(self):
        self.write(json.dumps({"map_flip_team1": True}))
        c = Config(self.path, self.log)
        self.assertFalse(c["map_rotate_team1"])
        self.assertNotIn("map_flip_team1", c)
        self.write(json.dumps({"map_flip_team1": False}))
        self.assertTrue(Config(self.path, self.log)["map_rotate_team1"])

    def test_save_roundtrip_and_never_raises(self):
        c = Config(self.path, self.log)
        c["hero"] = "Seven"
        self.assertTrue(c.save())
        self.assertEqual(Config(self.path, self.log)["hero"], "Seven")
        bad = Config(Path(self.tmp.name) / "nodir" / "config.json", self.log)
        self.assertFalse(bad.save())
        self.assertTrue(any(r[1] == "save_failed" for r in self.log.rows))

    def test_defaults_not_shared(self):
        c = Config(self.path, self.log)
        c["mute"].append("x")
        self.assertEqual(DEFAULTS["mute"], [])


@unittest.skipUnless(sys.platform == "win32", "Windows-only")
class TestHotkeysWindows(unittest.TestCase):
    def test_start_stop(self):
        h = hk.Hotkeys(lambda a: None, hk.bindings(), ListLog())
        self.assertIsInstance(h.failed, list)
        self.assertIsInstance(h.skipped_altgr, list)
        self.assertIsInstance(h.game_focused, bool)
        h.stop()
        self.assertFalse(h._t.is_alive())


if __name__ == "__main__":
    unittest.main()
