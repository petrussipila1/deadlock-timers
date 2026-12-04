import copy
import unittest

from deadlock_timers.clock import ManualClock
from deadlock_timers.engine import Engine
from deadlock_timers.rules import POLICY, build_policy, _safe_policy

FIXTURE = {
    "version": "test", "warn_at": [20], "alert_grace_s": 3.0,
    "rules": {
        "small": {"label": "Small", "kind": "after_kill", "first": 120, "respawn": 85, "verified": False},
        "urn": {"label": "Urn", "labels": ["Urn York", "Urn Green"], "kind": "schedule", "first": 600,
                "interval": 300, "verified": True, "warn_at": [30]},
        "mid": {"label": "Mid Boss", "kind": "after_kill", "first": 0, "respawn": [420, 360, 300], "verified": False,
                "warn_at": [60, 20], "chain": [("Rejuv", 180, "ENDS")]},
        "quiet": {"label": "Quiet", "kind": "schedule", "first": 50, "interval": 1000, "verified": True,
                  "silent": True},
        "boxes": {"label": "Boxes", "kind": "once", "at": 180, "verb": "UP", "verified": True, "warn_at": []},
        "rift": {"label": "Rift", "kind": "window", "first_window": [600, 720], "next_window": [360, 480],
                 "announce_lead": 60, "open_delay": 20, "open_verb": "OPENS", "verified": True},
        "off": {"label": "Off", "kind": "once", "at": 10, "enabled": False},
    },
}


def run(engine, start, end, step=0.25):
    alerts, t = [], start
    while t <= end:
        alerts += [(t, a.text()) for a in engine.tick(t)]
        t += step
    return alerts


class EngineTests(unittest.TestCase):
    def setUp(self):
        self.e = Engine(copy.deepcopy(FIXTURE))

    def only(self, alerts, prefix):
        return [txt for _, txt in alerts if txt.startswith(prefix)]

    def test_first_spawn_warn_and_spawn(self):
        self.assertEqual(self.only(run(self.e, 90, 125), "Small"), ["Small? in 20s", "Small? SPAWNED"])

    def test_kill_relative_respawn_with_camp_name(self):
        self.e.mark("small", 200, name="dock")
        a = [(t, txt) for t, txt in run(self.e, 200, 290) if txt.startswith("Small")]
        self.assertEqual([txt for _, txt in a], ["Small dock? in 20s", "Small dock? SPAWNED"])
        self.assertAlmostEqual(a[1][0], 285, delta=0.5)

    def test_mid_boss_up_at_start_no_spurious_alert(self):
        self.assertEqual(self.only(run(self.e, 0, 10), "Mid"), [])

    def test_mid_boss_escalates(self):
        self.e.mark("mid", 600)
        self.e.mark("mid", 1100)
        spawns = [u.spawn_at for u in self.e.upcoming(1101) if u.label == "Mid Boss"]
        self.assertEqual(spawns, [1100 + 360])

    def test_chain_and_custom_thresholds(self):
        self.e.mark("mid", 600)
        a = run(self.e, 600, 1025)
        self.assertEqual(self.only(a, "Rejuv"), ["Rejuv? in 30s", "Rejuv? ENDS"])
        self.assertEqual(self.only(a, "Mid"), ["Mid Boss? in 60s", "Mid Boss? in 20s", "Mid Boss? SPAWNED"])

    def test_urn_alternates_lanes(self):
        a = self.only(run(self.e, 560, 1205), "Urn")
        self.assertEqual(a, ["Urn York in 30s", "Urn York SPAWNED", "Urn Green in 30s", "Urn Green SPAWNED",
                             "Urn York in 30s", "Urn York SPAWNED"])
        u = [x for x in self.e.upcoming(650) if x.rule_id == "urn"][0]
        self.assertEqual((u.spawn_at, u.label), (900, "Urn Green"))

    def test_once_event_with_no_warning(self):
        self.assertEqual(self.only(run(self.e, 150, 200), "Boxes"), ["Boxes UP"])
        self.assertFalse([u for u in self.e.upcoming(400) if u.rule_id == "boxes"])

    def test_rift_window_is_the_audible_announcement_and_silent(self):
        u = [x for x in self.e.upcoming(100) if x.rule_id == "rift"][0]
        self.assertEqual((u.spawn_at, u.until), (660, 780))        # start 10-12 + 60 s lead
        fmtc = lambda s: f"{int(s) // 60}:{int(s) % 60:02d}"        # noqa: E731
        self.assertEqual(u.text_time(fmtc), "11:00-13:00")
        self.assertEqual(self.only(run(self.e, 590, 790), "Rift"), [])   # windows never beep

    def test_rift_row_survives_until_window_end_and_projects_when_unmarked(self):
        self.assertTrue([u for u in self.e.upcoming(770) if u.rule_id == "rift"])
        later = [u for u in self.e.upcoming(800) if u.rule_id == "rift"][0]
        self.assertEqual((later.spawn_at, later.until), (660 + 360, 780 + 480))
        self.assertTrue(later.label.endswith("~"))
        self.assertFalse(later.verified)
        far = [u for u in self.e.upcoming(3000) if u.rule_id == "rift"][0]
        self.assertLessEqual(far.spawn_at, 3000 + 480)
        self.assertGreaterEqual(far.until, 3000)

    def test_rift_announcement_gives_exact_open_and_anchors_next(self):
        self.e.mark("rift", 700)                       # announced at 11:40
        self.assertEqual(self.only(run(self.e, 700, 725), "Rift"), ["Rift in 10s", "Rift OPENS"])
        nxt = [x for x in self.e.upcoming(730) if x.rule_id == "rift" and x.until][0]
        self.assertEqual((nxt.spawn_at, nxt.until), (700 + 360, 700 + 480))

    def test_clock_forward_then_back_keeps_prealerts(self):
        self.e.tick(565)
        self.e.tick(578)               # accidental +10 s jump over the 30 s urn warning (at 570)
        self.e.tick(568)               # corrected back
        a = self.only(run(self.e, 568, 575), "Urn")
        self.assertEqual(a, ["Urn York in 30s"])

    def test_disabled_rule_ignored(self):
        self.assertFalse([u for u in self.e.upcoming(0) if u.rule_id == "off"])

    def test_silent_rule_never_alerts(self):
        self.assertEqual(self.only(run(self.e, 0, 60), "Quiet"), [])

    def test_clock_jump_does_not_spam_stale_alerts(self):
        self.e.tick(0)
        self.assertEqual(self.e.tick(1000), [])

    def test_undo_then_remark_still_alerts(self):
        self.e.mark("small", 200)
        run(self.e, 200, 286)
        self.e.mark("small", 290)
        self.e.undo("small")
        self.e.mark("small", 291)
        self.assertEqual(self.only(run(self.e, 291, 380), "Small"), ["Small? in 20s", "Small? SPAWNED"])

    def test_unknown_rule_logged_not_crash(self):
        rows = []

        class L:
            def record(self, *a, **k):
                rows.append(a)
        e = Engine(copy.deepcopy(FIXTURE), log=L())
        self.assertFalse(e.mark("nope", 10))
        self.assertEqual(rows[0][:2], ("engine", "unknown_rule"))

    def test_manual_clock(self):
        now = [100.0]
        c = ManualClock(wall=lambda: now[0])
        self.assertIsNone(c.read())
        c.set(60)
        now[0] += 5
        self.assertEqual(c.read(), 65)
        c.nudge(-2)
        self.assertEqual(c.read(), 63)


class RulesTests(unittest.TestCase):
    def test_policy_built_from_gamedata(self):
        self.assertEqual(POLICY["client_version"], __import__("deadlock_timers.routes", fromlist=["x"]).load_gamedata()["client_version"])
        r = POLICY["rules"]
        # the timers come from the game data of whatever build is packaged (6890 moved medium / large):
        # pin the mapping, not one patch's numbers
        tm = __import__("deadlock_timers.routes", fromlist=["x"]).load_gamedata()["timers"]
        for rid, key in (("small", "weak"), ("medium", "medium"), ("large", "strong"), ("sinner", "vault")):
            self.assertEqual((r[rid]["first"], r[rid]["respawn"]), (tm[key]["first"], tm[key]["respawn"]), rid)
        self.assertEqual((r["small"]["first"], r["large"]["first"]), (120, 480))   # first spawns: long stable
        self.assertEqual(r["mid"]["respawn"], [420, 360, 300])
        for rule in r.values():
            self.assertIn("source", rule)

    def test_data_change_drops_wiki_escalation(self):
        gd = __import__("deadlock_timers.routes", fromlist=["x"]).load_gamedata()
        gd = copy.deepcopy(gd)
        gd["timers"]["midboss"]["respawn"] = 480
        self.assertEqual(build_policy(gd)["rules"]["mid"]["respawn"], [480])

    def test_real_policy_runs_a_full_match(self):
        e = Engine(copy.deepcopy(POLICY))
        e.mark("small", 130)
        e.mark("mid", 1200)
        e.mark("rift", 740)
        a = [t for _, t in run(e, 0, 3000, step=0.5)]
        for needle in ("Soul Urn York", "Soul Urn Greenwich", "Bridge Buffs", "Breakables UP", "OPENS",
                       "Mid Boss? in 45s", "Small Haunts in 20s"):
            self.assertTrue(any(needle in t for t in a), needle)
        self.assertFalse(any("Mid Boss? SPAWNED" == t for t in a[:3]))

    def test_fallback_policy_when_gamedata_broken(self):
        p = _safe_policy()
        self.assertIn("small", p["rules"])
        with self.assertRaises(Exception):
            build_policy({"timers": {}, "client_version": 1})


if __name__ == "__main__":
    unittest.main()
