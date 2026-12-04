"""Derived-artifact pipeline: ordering, staleness, all-or-nothing rollback, report; real validators on the repo."""
import importlib.util
import json
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
_spec = importlib.util.spec_from_file_location("pipeline", ROOT / "tools" / "pipeline.py")
P = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(P)


def ctx_for(root, build=7000, now=None, run=None):
    def fetch(path):
        if path == "assets/client-versions":
            return [build - 1, build]
        raise AssertionError(f"unexpected fetch {path}")
    return P.Context(root=root, fetch=fetch, now=now or time.time(), run=run or (lambda cmd, t: (0, "")), state={})


def writer(rel, text, fail=False):
    def rb(ctx):
        f = ctx.root / rel
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(text)
        if fail:
            raise RuntimeError("boom")
    return rb


class OrderingTests(unittest.TestCase):
    def test_dependency_order_and_stability(self):
        reg = [P.Artifact("c", "rebuild", [], deps=["b"]), P.Artifact("a", "rebuild", []),
               P.Artifact("b", "rebuild", [], deps=["a"]), P.Artifact("d", "guard", [])]
        self.assertEqual([a.name for a in P.topo(reg)], ["a", "b", "c", "d"])

    def test_cycle_and_unknown_dep_raise(self):
        with self.assertRaises(P.PipelineError):
            P.topo([P.Artifact("a", "rebuild", [], deps=["b"]), P.Artifact("b", "rebuild", [], deps=["a"])])
        with self.assertRaises(P.PipelineError):
            P.topo([P.Artifact("a", "rebuild", [], deps=["zz"])])

    def test_real_registry_orders(self):
        names = [a.name for a in P.topo(P.REGISTRY)]
        self.assertLess(names.index("raw_assets"), names.index("gamedata"))
        self.assertLess(names.index("gamedata"), names.index("situational_models"))
        self.assertLess(names.index("gamedata"), names.index("expert_counters"))
        self.assertLess(names.index("breakable_groups"), names.index("gamedata"))   # the map feeds gamedata
        up = {"gamedata", "raw_assets", "breakable_groups"}
        self.assertEqual(set(P.downstream(P.REGISTRY, ["gamedata"])) - up, set(names) - up)


class RunTests(unittest.TestCase):
    def setUp(self):
        self.t = tempfile.TemporaryDirectory()
        self.root = Path(self.t.name)
        P.STATE = self.root / "state.json"
        (self.root / "a.txt").write_text("old-a")
        (self.root / "b").mkdir()
        (self.root / "b" / "x.txt").write_text("old-b")

    def tearDown(self):
        self.t.cleanup()

    def reg(self, b_fail=False, b_invalid=False, guard_ok=True, a_stale=True):
        return [
            P.Artifact("a", "rebuild", ["a.txt"], stale=lambda c: ["new build"] if a_stale else [],
                       rebuild=writer("a.txt", "new-a"), validate=lambda c: []),
            P.Artifact("b", "rebuild", ["b", "new.txt"], deps=["a"], stale=lambda c: ["upstream"],
                       rebuild=lambda c: (writer("new.txt", "created")(c), writer("b/x.txt", "new-b", b_fail)(c)),
                       validate=lambda c: ["bad schema"] if b_invalid else []),
            P.Artifact("g", "guard", [], deps=["a"], stale=lambda c: ["review"],
                       validate=lambda c: [] if guard_ok else ["guard test failed"]),
        ]

    def read(self):
        return ((self.root / "a.txt").read_text(), (self.root / "b" / "x.txt").read_text(),
                (self.root / "new.txt").exists())

    def test_check_reports_reasons(self):
        rows = P.check(self.reg(a_stale=False), ctx_for(self.root))
        self.assertEqual([(r["name"], r["status"]) for r in rows], [("a", "fresh"), ("b", "stale"), ("g", "attention")])

    def test_success_rebuilds_in_order(self):
        rep = P.run(self.reg(), ctx_for(self.root))
        self.assertTrue(rep["ok"], rep)
        self.assertEqual([r["name"] for r in rep["rebuilt"]], ["a", "b"])
        self.assertEqual(self.read(), ("new-a", "new-b", True))
        self.assertEqual(rep["attention"][0]["name"], "g")

    def test_rebuild_error_restores_everything(self):
        rep = P.run(self.reg(b_fail=True), ctx_for(self.root))
        self.assertFalse(rep["ok"])
        self.assertEqual(self.read(), ("old-a", "old-b", False))       # a rolled back too, new file removed
        self.assertEqual(rep["rebuilt_then_rolled_back"], ["a"])
        self.assertIn("boom", rep["failures"][0]["problems"][0])

    def test_validator_failure_restores_everything(self):
        rep = P.run(self.reg(b_invalid=True), ctx_for(self.root))
        self.assertFalse(rep["ok"])
        self.assertEqual(self.read(), ("old-a", "old-b", False))

    def test_downstream_guard_failure_rolls_back(self):
        rep = P.run(self.reg(guard_ok=False), ctx_for(self.root))
        self.assertFalse(rep["ok"])
        self.assertEqual(rep["failures"][0]["stage"], "downstream validate")
        self.assertEqual(self.read(), ("old-a", "old-b", False))

    def test_downstream_validator_crash_still_rolls_back(self):
        reg = self.reg()
        def crash(c):
            raise TimeoutError("test run timed out")
        reg[2].validate = crash
        rep = P.run(reg, ctx_for(self.root))
        self.assertFalse(rep["ok"])
        self.assertIn("TimeoutError", rep["failures"][0]["problems"][0])
        self.assertEqual(self.read(), ("old-a", "old-b", False))

    def test_unexpected_exception_restores_then_raises(self):
        reg = self.reg()
        def interrupt(c):
            raise KeyboardInterrupt
        reg[1].stale = interrupt          # outside the per-artifact try (BaseException)
        with self.assertRaises(KeyboardInterrupt):
            P.run(reg, ctx_for(self.root))
        self.assertEqual(self.read(), ("old-a", "old-b", False))

    def test_only_and_force(self):
        rep = P.run(self.reg(a_stale=False), ctx_for(self.root), only=["a"], force=True)
        self.assertEqual([r["name"] for r in rep["rebuilt"]], ["a"])
        self.assertEqual(self.read()[:2], ("new-a", "old-b"))
        with self.assertRaises(P.PipelineError):
            P.run(self.reg(), ctx_for(self.root), only=["nope"])

    def test_main_writes_failure_report_and_exits_nonzero(self):
        rep_f = self.root / "out" / "report.json"
        code = P.main(["run", "--report", str(rep_f)], registry=self.reg(b_fail=True), ctx=ctx_for(self.root))
        self.assertEqual(code, 1)
        rep = json.loads(rep_f.read_text())
        self.assertFalse(rep["ok"])
        self.assertEqual(rep["restored"], ["a.txt", "b", "new.txt"])
        hist = json.loads(P.STATE.read_text())["history"]
        self.assertFalse(hist[-1]["ok"])


class RealArtifactTests(unittest.TestCase):
    """The real staleness rules / validators, read-only against the repo (tests are not re-run here)."""

    def setUp(self):
        gd = json.loads((ROOT / "deadlock_timers" / "data" / "gamedata.json").read_text())
        self.build = int(gd["client_version"])
        self.ctx = ctx_for(ROOT, build=self.build, run=lambda cmd, t: (0, ""))
        self.by = {a.name: a for a in P.REGISTRY}

    def test_gamedata_fresh_valid_then_stale_on_new_build(self):
        self.assertEqual(P.gamedata_stale(self.ctx), [])
        self.assertEqual(P.gamedata_validate(self.ctx), [])
        self.assertIn("game build", P.gamedata_stale(ctx_for(ROOT, build=self.build + 1))[0])

    def test_gamedata_stale_while_build_has_no_patch_boundary(self):
        import shutil
        with tempfile.TemporaryDirectory() as t:
            d = Path(t) / "deadlock_timers" / "data"
            d.mkdir(parents=True)
            gd = json.loads((ROOT / "deadlock_timers" / "data" / "gamedata.json").read_text())
            gd["client_version"] = 7000
            gd["patches"] = {}
            gd["build_facts"].pop("patch_boundary_unix", None)
            (d / "gamedata.json").write_text(json.dumps(gd))
            self.assertIn("no patch boundary", P.gamedata_stale(ctx_for(Path(t), build=7000))[0])
            shutil.rmtree(Path(t) / "deadlock_timers")

    def test_situational_models_cover_heroes(self):
        self.assertEqual(P.situational_validate(self.ctx), [])

    def test_situational_throttle_and_age(self):
        built = max(m.get("built_at") or 0 for m in P._models(self.ctx).values() if m)
        self.assertEqual(P.situational_stale(ctx_for(ROOT, self.build, now=built + 86400)), [])     # 1 day: throttled
        if P.situational_enabled(self.ctx) is None:
            old = P.situational_stale(ctx_for(ROOT, self.build, now=built + 30 * 86400))
            # old models are stale: by age, or (on a newer gameplay patch than the models') by the patch first
            self.assertTrue(old and ("days old" in old[0] or "new patch" in old[0]), old)
            c = ctx_for(ROOT, self.build, now=built + 30 * 86400)
            c.state = {"attempts": {"situational_models": built + 29 * 86400}}                     # tried yesterday
            self.assertEqual(P.situational_stale(c), [])

    def test_situational_blocked_without_patch_boundary(self):
        c = ctx_for(ROOT, self.build)
        c.gamedata = lambda: {"client_version": 1, "heroes": []}
        c.build_time = lambda b: None
        self.assertIn("patch boundary", P.situational_enabled(c))

    def test_expert_counters_coverage(self):
        if self.by["expert_counters"].enabled(self.ctx):
            self.skipTest("tools/expert_counters.py not present")
        if not (ROOT / "data" / "raw" / "assets_heroes.json").exists():
            self.skipTest("data/raw not present")
        self.assertEqual([p for p in P.expert_validate(self.ctx) if "misses" in p or "unreadable" in p], [])

    def test_hero_coverage_shapes(self):
        heroes = [{"id": 1, "name": "Infernus"}, {"id": 2, "name": "Haze"}]
        self.assertEqual(P.hero_coverage({"heroes": {"Infernus": {}, "Haze": {}}}, heroes), [])
        self.assertEqual(P.hero_coverage({"heroes": [{"hero_id": 1}]}, heroes), ["Haze"])
        self.assertEqual(P.hero_coverage({}, heroes), ["Haze", "Infernus"])

    def test_guard_and_manual_flag_new_builds(self):
        c = ctx_for(ROOT, build=P.PIPELINE_POLICY["guards_reviewed_build"] + 1)
        self.assertTrue(P.guard_stale(c))
        self.assertEqual(P.guard_stale(ctx_for(ROOT, build=P.PIPELINE_POLICY["guards_reviewed_build"])), [])
        self.assertTrue(P.facts_stale(ctx_for(ROOT, build=10 ** 6)))

    def test_breakable_groups_flag_boxes_without_a_spawn_group(self):
        c = ctx_for(ROOT, build=self.build)
        self.assertEqual(P.groups_stale(c), [])
        self.assertEqual(P.groups_validate(c), [])
        c.gamedata = lambda: {"breakables": [{"group": 0}, {"group": None}]}
        self.assertIn("1/2 breakables", P.groups_stale(c)[0])

    def test_check_on_real_registry_never_errors(self):
        rows = P.check(P.REGISTRY, ctx_for(ROOT, build=self.build))
        self.assertFalse([r for r in rows if r["status"] == "error"], rows)


if __name__ == "__main__":
    unittest.main()
