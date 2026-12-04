"""Crosshair share codes: presets valid, CS2 mapping deterministic, local encode/decode round-trips (and matches
codes the public API produced), geometry matches the measured renderer, routes are token-gated and pure."""
import json
import os
import queue
import tempfile
import unittest
import urllib.error
import urllib.request
from unittest import mock

from deadlock_timers import crosshair as X

# Produced by api.deadlock-api.com /v1/crosshair/settings/code on 2026-11-28 (offline fixtures).
API_DEFAULT = ("DL.AQDAdYkfAQK4NAKGAgIOAQWik5vGAgIFZmFsc2UCDgEFxvj3.gYCBWZhbHNlAgoBBe2f6qYGAgEyAgsBBbTE1vMMAgIxNgIKAQXLpNHpBwIBNAIM"
               "AQXl3ZnSBAIDMC41AgoBBfOHp7YDAgExAgoBBffx1KAFAgEwAgwBBdbB3b4MAgMwLjcCCgEFksLJ8AkCATQCCwEE1eWHeQIDMC43AgoBBZ26.vcP"
               "AgEyAgoBBdzgptAPAgEwAgwBBdmyhakIAgMwLjcCDAEFnMH9hgECAzI1NQIMAQWBiICZBwIDMjU1AgwBBbOa8uMEAgMyNTUCCgEFmajT9wcCATAC"
               "CgEF29DgoQMCATACCgEF7M.L6AUCATA=")
API_GREEN = {"settings": dict(pip_width=1, pip_height=5, pip_gap=2, color_r=0, color_g=255, color_b=0, pip_opacity=1, dot_size=0),
             "code": "DL.AQC15z1WAQK4NAL_AQIOAQWik5vGAgIFZmFsc2UCDgEFxvj3.gYCBWZhbHNlAgoBBe2f6qYGAgExAgoBBbTE1vMMAgE1AgoBBcuk0ekHAgEy"
                     "AgoBBeXdmdIEAgExAgoBBfOHp7YDAgExAgoBBffx1KAFAgEwAgwBBdbB3b4MAgMwLjcCCgEFksLJ8AkCATACCwEE1eWHeQIDMC43AgoBBZ26.vcP"
                     "AgEyAgoBBdzgptAPAgEwAgwBBdmyhakIAgMwLjcCCgEFnMH9hgECATACDAEFgYiAmQcCAzI1NQIKAQWzmvLjBAIBMAIKAQWZqNP3BwIBMAIKAQXb"
                     "0OChAwIBMAIKAQXsz4voBQIBMA=="}


class CodecTests(unittest.TestCase):
    def test_matches_api_fixtures_byte_for_byte(self):
        self.assertEqual(X.encode({}), API_DEFAULT)
        self.assertEqual(X.encode(API_GREEN["settings"]), API_GREEN["code"])

    def test_decode_api_code(self):
        d = X.decode(API_GREEN["code"])["settings"]
        self.assertEqual((d["pip_width"], d["pip_height"], d["pip_gap"], d["color_r"], d["color_g"]), (1, 5, 2, 0, 255))
        self.assertEqual(d["pip_opacity"], 1.0)
        self.assertEqual(X.decode(API_DEFAULT)["settings"], X.DEFAULTS)

    def test_round_trip_every_preset_and_edge_values(self):
        cases = [p["settings"] for p in X.PRESETS] + [
            dict(X.DEFAULTS, pip_gap=-10, pip_opacity=0.0, dot_outline_opacity=0.33, themed=True, pip_gap_static=True)]
        for s in cases:
            d = X.decode(X.encode(s))
            self.assertEqual(d["settings"], X.clamp(s)[0])
            self.assertEqual(d["unknown"], [])

    def test_float_text_is_shortest_float32(self):
        self.assertEqual(X.format_float(1.0), "1")
        self.assertEqual(X.format_float(0.5), "0.5")
        self.assertEqual(X.format_float(0.7), "0.7")
        self.assertEqual(X.format_float(0.123456789), "0.12345679")
        self.assertEqual(X.format_float(0.0), "0")

    def test_bad_codes_refused(self):
        for bad in ("", "DL.", "DL.!!!!", "hello", API_DEFAULT[:-12] + "AAAAAAAAAAAA"):
            with self.assertRaises(ValueError):
                X.decode(bad)
        tampered = X.encode({"dot_size": 4}).replace("CATQ", "CATU", 1)
        with self.assertRaises(ValueError):
            X.decode(tampered)

    def test_console_form(self):
        d = X.decode("citadel_crosshair_dot_size 7; citadel_crosshair_color_r 245")["settings"]
        self.assertEqual((d["dot_size"], d["color_r"], d["pip_height"]), (7, 245, 16))
        self.assertEqual(X.decode(X.console(X.PRESETS[0]["settings"]))["settings"], X.PRESETS[0]["settings"])


class PresetTests(unittest.TestCase):
    def test_registry_valid_and_clamped(self):
        self.assertGreaterEqual(len(X.PRESETS), 12)
        ids = [p["id"] for p in X.PRESETS]
        self.assertEqual(len(ids), len(set(ids)))
        for p in X.PRESETS:
            self.assertEqual(set(p["settings"]), set(X.PARAMS))
            clean, notes = X.clamp(p["settings"])
            self.assertEqual(clean, p["settings"], p["id"])
            self.assertEqual(notes, [], p["id"])
            self.assertTrue(X.encode(p["settings"]).startswith("DL."))
            self.assertTrue(p["name"] and p["blurb"])
            if not p["settings"]["themed"]:
                self.assertTrue(X.shapes(p["settings"]), p["id"])

    def test_clamp(self):
        s, notes = X.clamp({"pip_width": 99, "pip_opacity": 2, "color_r": -5, "bogus": 1, "dot_size": "x", "themed": "true"})
        self.assertEqual((s["pip_width"], s["pip_opacity"], s["color_r"], s["dot_size"], s["themed"]), (12, 1.0, 0, 4, True))
        self.assertEqual(len(notes), 5)

    def test_cs2_mapping_deterministic(self):
        a = X.from_cs2(size=2, thickness=1, gap=-3, outline=1, color=1)
        self.assertEqual(a, X.from_cs2(size=2, thickness=1, gap=-3, outline=1, color=1))
        self.assertEqual((a["pip_height"], a["pip_width"], a["pip_gap"]), (4, 2, -8))     # 1 px inner gap at 1080p
        self.assertEqual((a["color_r"], a["color_g"], a["color_b"]), (0, 255, 0))
        dot = X.from_cs2(size=0, thickness=2, gap=0, dot=True, color=(255, 0, 0))
        self.assertEqual((dot["pip_opacity"], dot["dot_size"], dot["dot_opacity"]), (0.0, 4, 1.0))
        wider = X.from_cs2(size=2, thickness=1, gap=2)
        self.assertEqual(wider["pip_gap"] - a["pip_gap"], 5)                                 # 1 CS gap unit ~ 1 px


class GeometryTests(unittest.TestCase):
    def _pips(self, s, h=1080):
        return [r for r in X.shapes(s, h) if r["kind"] == "rect"]

    def test_measured_layout_at_1080(self):
        # renderer: pip centre 11 + gap from screen centre; length = pip_height; width = pip_width
        s = dict(X.DEFAULTS, pip_width=2, pip_height=10, pip_gap=4, pip_opacity=1, dot_size=0)
        down = [r for r in self._pips(s) if r["y"] > 0][0]
        self.assertEqual((down["x"], down["w"], down["y"], down["h"]), (-1, 2, 10, 10))
        self.assertEqual(len(self._pips(s)), 4)

    def test_pips_never_cross_centre_and_scale_with_height(self):
        s = dict(X.DEFAULTS, pip_height=4, pip_gap=-10)
        for r in self._pips(s):
            lo, size = (r["y"], r["h"]) if r["x"] == -1 else (r["x"], r["w"])     # vertical pips sit on x = -1..1
            self.assertTrue(lo >= 0 or lo + size <= 0, r)
        big = dict(X.DEFAULTS, pip_height=10, pip_gap=0)
        down = [r for r in self._pips(big, 2160) if r["y"] > 0][0]
        self.assertEqual((down["y"], down["h"]), (26, 20))                                   # measured at 2160p

    def test_outline_and_dot(self):
        s = dict(X.DEFAULTS, pip_height=0, dot_size=4, dot_outline_border=2, dot_outline_gap=2)
        kinds = {r["kind"]: r for r in X.shapes(s)}
        self.assertEqual(kinds["disc"]["r"], 2)
        self.assertEqual((kinds["ring"]["r"], kinds["ring"]["t"]), (3, 2))                    # gap counts half
        self.assertNotIn("rect", kinds)
        self.assertEqual(X.shapes(dict(X.DEFAULTS, themed=True)), [])


class RouteTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.env = mock.patch.dict(os.environ, {"LOCALAPPDATA": self.tmp.name, "HOME": self.tmp.name})
        self.env.start()
        from deadlock_timers import control, config
        self.p = mock.patch.object(control, "app_dir", lambda: config.Path(self.tmp.name))
        self.p.start()
        self.q = queue.Queue()

        class L:
            def record(self, *a, **k):
                pass
        self.srv = control.ControlServer(self.q, L())

    def tearDown(self):
        self.srv.close()
        self.p.stop()
        self.env.stop()
        self.tmp.cleanup()

    def req(self, path, body=None, token=True):
        h = {"Content-Type": "application/json"}
        if token:
            h["X-Token"] = self.srv.token
        r = urllib.request.Request(f"http://127.0.0.1:{self.srv.port}{path}", headers=h,
                                   data=None if body is None else json.dumps(body).encode(),
                                   method="GET" if body is None else "POST")
        with urllib.request.urlopen(r, timeout=3) as resp:
            return resp.status, resp.read()

    def test_routes_need_token(self):
        for path, body in (("/api/crosshair/presets", None), ("/api/crosshair/encode", {"settings": {}}),
                           ("/api/crosshair/decode", {"code": API_DEFAULT}), ("/crosshair/bg", None)):
            with self.assertRaises(urllib.error.HTTPError) as e:
                self.req(path, body, token=False)
            self.assertEqual(e.exception.code, 403, path)

    def test_presets_encode_decode_and_nothing_queued(self):
        code, raw = self.req("/api/crosshair/presets")
        presets = json.loads(raw)["presets"]
        self.assertEqual(len(presets), len(X.PRESETS))
        self.assertTrue(presets[0]["code"].startswith("DL.") and presets[0]["shapes"])
        _, raw = self.req("/api/crosshair/encode", {"settings": API_GREEN["settings"]})
        self.assertEqual(json.loads(raw)["code"], API_GREEN["code"])
        _, raw = self.req("/api/crosshair/decode", {"code": API_GREEN["code"]})
        self.assertEqual(json.loads(raw)["settings"]["pip_height"], 5)
        with self.assertRaises(urllib.error.HTTPError) as e:
            self.req("/api/crosshair/decode", {"code": "DL.nope"})
        self.assertEqual(e.exception.code, 400)
        self.assertTrue(self.q.empty())                        # pure: never touches the app's action queue

    def test_malformed_settings_are_a_400_not_a_dropped_request(self):
        for body in ({"settings": "notadict"}, {"settings": {"color_r": 1e308 * 10}}):
            with self.assertRaises(urllib.error.HTTPError) as e:
                self.req("/api/crosshair/encode", body)
            self.assertEqual(e.exception.code, 400)

    def test_bg_404_without_screenshot(self):
        with self.assertRaises(urllib.error.HTTPError) as e:
            self.req("/crosshair/bg")
        self.assertEqual(e.exception.code, 404)


if __name__ == "__main__":
    unittest.main()
