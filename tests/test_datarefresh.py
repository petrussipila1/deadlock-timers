import copy
import json
import tempfile
import unittest
from pathlib import Path

from deadlock_timers import datarefresh as dr

try:
    from rawdata import RAW_OK, WHY            # discover -s tests
except ImportError:
    from tests.rawdata import RAW_OK, WHY      # python -m unittest tests.<module> (pipeline validators)

if not RAW_OK:
    raise unittest.SkipTest(WHY)
RAW = {f: json.loads((dr.RAW / f).read_text()) for f in dr.ENDPOINTS}


class FakeApi:
    """Serves the checked-in raw assets; records calls; can fail one path."""

    def __init__(self, raw, fail=None):
        self.raw, self.fail, self.calls = raw, fail, []
        self.by_path = {p: f for f, p in dr.ENDPOINTS.items()}

    def __call__(self, path, **params):
        self.calls.append((path, params))
        if path == self.fail:
            raise OSError("boom")
        return copy.deepcopy(self.raw[self.by_path[path]])


class RefreshTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        d = Path(self.tmp.name)
        self.raw_dir, self.out = d / "raw", d / "gamedata.json"
        dr.refresh(offline=True, raw_dir=self._seed(d), out=self.out)  # last good gamedata (old version)

    def tearDown(self):
        self.tmp.cleanup()

    def _seed(self, d):
        """raw_dir with an OLDER client version than the fake API serves."""
        self.raw_dir.mkdir(parents=True)
        for f, data in RAW.items():
            if f == dr.VERSIONS_FILE:
                data = [v for v in data if v < max(data)]
            (self.raw_dir / f).write_text(json.dumps(data))
        return self.raw_dir

    def _snapshot(self):
        return {p.name: p.read_bytes() for p in sorted(self.raw_dir.iterdir())} | {"out": self.out.read_bytes()}

    def test_one_failing_endpoint_writes_nothing_and_raises(self):
        for path in dr.ENDPOINTS.values():
            before = self._snapshot()
            with self.assertRaises(dr.RefreshError):
                dr.refresh(raw_dir=self.raw_dir, out=self.out, fetch=FakeApi(RAW, fail=path))
            self.assertEqual(self._snapshot(), before, path)
            self.assertFalse(list(self.raw_dir.glob("*.tmp")))

    def test_success_pins_version_writes_and_stamps(self):
        api = FakeApi(RAW)
        gd = dr.refresh(raw_dir=self.raw_dir, out=self.out, fetch=api)
        v = max(RAW[dr.VERSIONS_FILE])
        self.assertEqual(api.calls[0], ("assets/client-versions", {}))   # versions first
        assets = [c for c in api.calls[1:] if c[0] != dr.PATCH_POLICY["steam_info"]]   # build-time lookup: unpinned
        for path, params in assets:
            self.assertEqual(params, {"client_version": v}, path)
        self.assertEqual(len(assets) + 1, len(dr.ENDPOINTS))
        self.assertEqual(gd["client_version"], v)
        self.assertEqual(json.loads(self.out.read_text())["client_version"], v)
        self.assertEqual(json.loads((self.raw_dir / dr.VERSIONS_FILE).read_text()), RAW[dr.VERSIONS_FILE])

    def test_timer_diff_reported_on_new_version(self):
        raw = copy.deepcopy(RAW)
        camp = next(e for e in raw["assets_misc-entities.json"] if e["class_name"] == "neutral_camp_weak")
        camp["spawn_interval_in_seconds"] += 15
        gd = dr.refresh(raw_dir=self.raw_dir, out=self.out, fetch=FakeApi(raw))
        self.assertEqual(len(gd["timer_changes"]), 1)
        self.assertTrue(gd["timer_changes"][0].startswith("weak:"))
        old = {"timers": {"a": {"first": 1, "respawn": 2, "source": "x"}}}
        new = {"timers": {"a": {"first": 1, "respawn": 2, "source": "y"}, "b": {"first": 3}}}
        self.assertEqual(dr.timer_diff(old, new), ["b: {} -> {'first': 3}"])

    def test_schema_change_raises_schema_error_not_systemexit(self):
        raw = copy.deepcopy(RAW)
        raw["assets_map.json"]["zipline_paths"][0]["color"] = "#010203"
        with self.assertRaises(dr.DataSchemaError):
            dr.build(raw)
        raw = copy.deepcopy(RAW)
        del raw["assets_map.json"]["radius"]
        before = self._snapshot()
        with self.assertRaises(dr.DataSchemaError):
            dr.refresh(raw_dir=self.raw_dir, out=self.out, fetch=FakeApi(raw))
        self.assertEqual(self._snapshot(), before)
        self.assertFalse(issubclass(dr.DataSchemaError, SystemExit))


class SpawnGroupTests(unittest.TestCase):
    GROUPS = {"source": "t", "game_build": 1,
              "spawn_time_desc": [{"first_s": 180.0, "respawn_s": 180.0}, {"first_s": 300.0, "respawn_s": 300.0}],
              "breakables": [[0.0, 0.0, 0.0, 0, "crate"], [100.0, 0.0, 0.0, 1, "crate"],
                             [100.0, 0.0, 0.0, 0, "statue"],
                             [500.0, 0.0, 0.0, 1, "crate", {"initial_spawn_time_override": 42.0}]]}

    def br(self, x, kind="crate"):
        return {"x": x, "y": 0.0, "z": 0.0, "kind": kind}

    def test_attach_by_position_and_kind(self):
        bs = [self.br(0.04), self.br(100.0), self.br(100.0, "statue"), self.br(500.0), self.br(900.0)]
        info = dr.attach_spawn_groups(bs, self.GROUPS)
        self.assertEqual([(b["group"], b["first_s"], b["respawn_s"]) for b in bs],
                         [(0, 180.0, 180.0), (1, 300.0, 300.0), (0, 180.0, 180.0), (1, 42.0, 300.0),
                          (None, None, None)])
        self.assertEqual((info["unmatched"], info["extra_in_map"]), (1, 0))

    def test_no_table_marks_everything_unknown_never_raises(self):
        bs = [self.br(0.0)]
        self.assertEqual(dr.attach_spawn_groups(bs, None)["unmatched"], 1)
        self.assertIsNone(bs[0]["group"])

    def test_shipped_table_covers_the_shipped_map(self):
        gd = dr.build(copy.deepcopy(RAW))
        self.assertEqual(gd["breakable_groups"]["unmatched"], 0)
        self.assertEqual(gd["breakable_groups"]["extra_in_map"], 0)
        self.assertEqual({b["group"] for b in gd["breakables"]}, {0, 1, 2, 3})


if __name__ == "__main__":
    unittest.main()


class PatchBoundaryTests(unittest.TestCase):
    """The stats window per build is derived, never hand-maintained (6882 -> 6883 blocked CI once)."""
    def gd(self, v, items):
        return {"client_version": v, "heroes": [{"id": 1}], "items": items, "abilities": {},
                "build_facts": {"schema": 2, "items": {}}}

    def test_minor_build_keeps_boundary_gameplay_build_gets_release_time(self):
        from deadlock_timers.datarefresh import assign_patch
        from deadlock_timers.teamintel import patch_min_unix
        steam = [{"client_version": 6883, "version_datetime": "2026-11-28T08:23:41"},
                 {"client_version": 6890, "version_datetime": "2026-12-03T19:05:00"}]
        old = assign_patch(self.gd(6882, ["a"]), None, True)
        old["patches"] = {"6882": 1795716000}
        minor = assign_patch(self.gd(6883, ["a"]), old, False, fetch=lambda p: steam)
        self.assertEqual(minor["patches"]["6883"], 1795716000)
        self.assertEqual(patch_min_unix(minor["build_facts"] | {"client_version": 6883}), 1795716000)
        real = assign_patch(self.gd(6890, ["a", "b"]), minor, False, fetch=lambda p: steam)
        self.assertEqual(real["patches"]["6890"] % 3600, 0)
        self.assertEqual(real["build_facts"]["patch_boundary_unix"], real["patches"]["6890"])
        self.assertNotEqual(real["patches"]["6890"], 1795716000)

    def test_offline_rebuild_with_patch_fetch_derives_the_boundary(self):
        # CI pipeline: raw assets from its cache (offline) - a new gameplay build must still get a boundary
        with tempfile.TemporaryDirectory() as t:
            raw_dir, out = Path(t) / "raw", Path(t) / "gamedata.json"
            raw_dir.mkdir()
            for f, data in RAW.items():
                (raw_dir / f).write_text(json.dumps(data))
            v = max(RAW[dr.VERSIONS_FILE])
            steam = [{"client_version": v, "version_datetime": "2026-12-03T19:05:00Z"}]
            seen = []
            gd = dr.refresh(offline=True, raw_dir=raw_dir, out=out,
                            patch_fetch=lambda path: seen.append(path) or steam)
            self.assertEqual(seen, [dr.PATCH_POLICY["steam_info"]])
            self.assertEqual(gd["patches"][str(v)] % 3600, 0)
            self.assertEqual(gd["build_facts"]["patch_boundary_unix"], gd["patches"][str(v)])
            plain = dr.refresh(offline=True, raw_dir=raw_dir, out=Path(t) / "g2.json")   # plain offline: no network
            self.assertNotIn(str(v), plain["patches"])

    def test_steam_info_failure_leaves_boundary_unknown(self):
        from deadlock_timers.datarefresh import assign_patch
        def boom(p):
            raise OSError("offline")
        gd = assign_patch(self.gd(6900, ["x"]), None, False, fetch=boom)
        self.assertNotIn("6900", gd["patches"])
        self.assertNotIn("patch_boundary_unix", gd["build_facts"])
