"""Controller tests incl. a full simulated 45-minute match (soak)."""
import copy
import time
import unittest

from deadlock_timers.app import App, Setup, fmt
from deadlock_timers.clock import ManualClock
from deadlock_timers.intel import Intel, ItemPick, Matchup
from deadlock_timers.navgrid import load_grid
from deadlock_timers.routes import load_gamedata
from deadlock_timers.rules import POLICY

GD = load_gamedata()
GRID = load_grid()
from deadlock_timers.relevance import Model as _RelModel
_RelModel.prewarm(GRID, GD)          # nav-grid walk fields for every objective site: deterministic replays


class FakeWall:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


class StubIntel:
    heroes = {1: "Haze", 2: "Abrams"}

    def hero_id(self, name):
        return {"haze": 1, "abrams": 2}.get(name.lower())

    def analyze(self, hid, eids):
        return Intel("Haze", [Matchup(2, "Abrams", 0.51, 1000)],
                     [ItemPick(9, "Return Fire", 2, 1600, 0.018, 9000, 0.53, 0.012, 0.024, 0.05)])

    def analyze_async(self, hid, eids, cb):
        cb(self.analyze(hid, eids))


def make(team=0, lane="Broadway"):
    wall = FakeWall()
    clock = ManualClock(wall=wall)
    app = App(clock, copy.deepcopy(POLICY), GD, grid=GRID, intel=StubIntel(), wall=wall)
    app.apply_setup(Setup("Haze", team, lane, ["Abrams"]))
    return app, clock, wall


class AppTests(unittest.TestCase):
    def test_waiting_state_before_clock(self):
        app, clock, wall = make()
        v = app.view()
        self.assertIn("waiting", v.header.lower())
        app.handle("kill:small")             # no clock -> friendly toast, no crash
        self.assertIn("Set the clock", app.view().toast[-1])

    def test_rows_pin_objectives_and_mid_up(self):
        app, clock, wall = make()
        clock.set(30)
        rows = [r for r, _ in app.view().rows]
        self.assertTrue(rows[0].startswith("Mid Boss"))
        for needle in ("Bridge Buffs", "Soul Urn York", "Rift call"):
            self.assertTrue(any(needle in r for r in rows), needle)

    def test_camp_mark_names_nearest_own_camp(self):
        app, clock, wall = make(team=0, lane="Broadway")
        clock.set(400)
        app.handle("kill:medium")
        rows = [r for r, _ in app.view().rows]
        named = [r for r in rows if r.startswith("Medium Haunts ")]
        self.assertTrue(named, rows)
        app.handle("kill:medium")            # second mark -> different camp
        names = [nm for _, nm, _ in app.engine.marks["medium"]]
        self.assertEqual(len(set(names)), 2, names)

    def test_undo_covers_marks_and_boxes(self):
        app, clock, wall = make()
        clock.set(200)
        app.handle("box:took")
        app.handle("kill:small")
        app.handle("undo")
        self.assertFalse(app.engine.marks.get("small"))
        app.handle("undo")
        self.assertFalse(app.tracker.taken_at)
        app.handle("undo")
        self.assertIn("Nothing to undo", app.view().toast[-1])

    def test_quit_needs_double_press(self):
        app, clock, wall = make()
        app.handle("quit")
        self.assertFalse(app.quit_requested)
        wall.t += 1
        app.handle("quit")
        self.assertTrue(app.quit_requested)
        app2, _, wall2 = make()
        app2.handle("quit")
        wall2.t += 5                         # too slow -> re-arms instead
        app2.handle("quit")
        self.assertFalse(app2.quit_requested)

    def test_intel_lines_present(self):
        app, clock, wall = make()
        clock.set(10)
        self.assertTrue(any("Return Fire" in line for line in app.view().intel))

    def test_bad_lane_degrades(self):
        app, clock, wall = make()
        app.apply_setup(Setup("Haze", 0, "Nowhere", []))
        self.assertIsNone(app.tracker)
        clock.set(200)
        self.assertIn("ROUTE FAILED (logged)", app.view().health)
        app.handle("box:took")               # no crash

    def test_full_match_soak(self):
        """45 minutes at 5 Hz with a scripted player. Checks behaviour + speed."""
        for team, lane in ((0, "York"), (1, "Greenwich")):
            app, clock, wall = make(team, lane)
            clock.start()
            script = {125: "kill:small", 185: "box:took", 190: "box:took", 200: "box:skip", 205: "undo",
                      560: "kill:medium", 700: "kill:rift", 900: "kill:mid", 1300: "kill:mid",
                      1400: "box:took", 2000: "clock:-1"}
            spoken, late, worst = [], [], 0.0
            t = 0.0
            while t <= 45 * 60:
                wall.t += 0.2
                t = clock.read()
                for key in [k for k in sorted(script) if t >= k]:
                    app.handle(script.pop(key))
                t0 = time.perf_counter()
                v = app.view()
                worst = max(worst, time.perf_counter() - t0)
                spoken += [a.speech() for a in v.alerts]
                late += [a for a in v.alerts if t >= app.pol["route_collapse_after_s"]]
                self.assertLessEqual(len(v.rows), app.pol["max_rows"])
            joined = " | ".join(spoken).lower()
            # attention budget: these (and only these kinds) are spoken
            for needle in ("breakables up", "breakables in 20", "soul urn york in 30", "soul urn greenwich in 30",
                           "mid boss in 45", "small haunts", "medium haunts", "large haunts", "sinner's sacrifice",
                           "bridge buffs in 20"):
                self.assertIn(needle, joined, (team, lane, needle))
            for never in ("rift", "buff books", "urn york spawned", "mid boss spawned", "bridge buffs spawned"):
                self.assertNotIn(never, joined, (team, lane, never))
            # budget after the player's first-game feedback (boxes, camp spawns, bridge buffs, Sinner's call out)
            # + the relevance model (2026-11-29): after laning only what beats the sound bar, one cue per timer
            # and per 12 s -> no Small / Medium Haunts, about one cue per 2 min
            self.assertFalse([a.speech() for a in late if a.rule_id in ("small", "medium")])
            self.assertLessEqual(len(late), 16, [a.speech() for a in late])
            self.assertLessEqual(len(spoken), 32, spoken)
            self.assertFalse(script, f"unfired script actions {script}")
            # tick budget: overlay redraws at 5 Hz; keep worst case well under 200ms
            self.assertLess(worst, 0.15, f"slowest view() {worst * 1000:.0f}ms")


class ReviewRegressionTests(unittest.TestCase):
    """One test per confirmed review finding (2026-11-28 review round 1)."""

    def test_new_match_via_clock_start_resets_everything(self):
        app, clock, wall = make()
        clock.set(1300)
        app.handle("kill:mid")
        app.view()
        app.handle("clock:start")              # mid-match: needs confirmation
        self.assertTrue(app.engine.marks)
        wall.t += 0.5
        app.handle("clock:start")
        self.assertFalse(app.engine.marks)
        clock_alerts = []
        t = 0
        while t < 700:
            wall.t += 0.5
            t = clock.read()
            clock_alerts += [a.text() for a in app.view().alerts]
        self.assertTrue(any("Soul Urn York" in a for a in clock_alerts))      # not silenced by match 1
        self.assertTrue(app.view().rows[0][0].startswith("Mid Boss") and "UP" in app.view().rows[0][0])

    def test_new_match_auto_detected_from_clock_drop(self):
        app, clock, wall = make()
        clock.set(1500)
        app.handle("kill:small")
        app.view()
        clock.set(20)                           # OCR now reads a fresh match
        v = app.view()
        self.assertFalse(app.engine.marks)
        self.assertTrue(any("New match" in t for t in v.toast))

    def test_clock_undo_and_unset_nudge(self):
        app, clock, wall = make()
        app.handle("clock:10")                  # unset clock: nudge starts it
        self.assertAlmostEqual(clock.read(), 10, delta=0.01)
        app.handle("clock:10")
        app.handle("undo")
        self.assertAlmostEqual(clock.read(), 10, delta=0.01)

    def test_setup_reapply_keeps_route_progress(self):
        app, clock, wall = make()
        clock.set(200)
        app.handle("box:took")
        taken = dict(app.tracker.taken_at)
        app.apply_setup(Setup("Haze", 0, "Broadway", ["Abrams", "Haze"]))
        self.assertEqual(app.tracker.taken_at, taken)
        app.apply_setup(Setup("Haze", 0, "York", ["Abrams"]))           # lane change: new route
        self.assertFalse(app.tracker.taken_at)
        self.assertFalse([u for u in app.undo_stack if u[0] == "box"])

    def test_colliding_camp_names_are_distinct_and_busy_by_identity(self):
        app, clock, wall = make(team=1, lane="Broadway")
        names = list(app.camp_names.values())
        self.assertEqual(len(names), len(set(names)), names)
        clock.set(900)
        n_large = len(app.my_camps["large"])
        for _ in range(n_large):
            app.handle("kill:large")
        got = [n for _, n, _ in app.engine.marks["large"]]
        self.assertEqual(len(set(got)), n_large, got)
        self.assertNotIn(None, got)

    def test_stale_intel_result_is_dropped(self):
        app, clock, wall = make()
        held = []

        class Slow(StubIntel):
            def analyze_async(self, hid, eids, cb):
                held.append(cb)
        app.intel_svc = Slow()
        app.apply_setup(Setup("Haze", 0, "Broadway", ["Abrams"]))
        app.apply_setup(Setup("Haze", 0, "Broadway", ["Haze"]))
        held[1](Intel("Haze", note="new"))
        held[0](Intel("Haze", note="old"))       # late result of the superseded setup
        self.assertEqual(app.intel.note, "new")

    def test_unknown_names_reported_and_cleared(self):
        app, clock, wall = make()
        app.apply_setup(Setup("Hazee", 0, "Broadway", ["Abrms"]))
        self.assertIn("hero 'Hazee'", app.health["intel"])
        app.apply_setup(Setup("Haze", 0, "Broadway", ["Abrams"]))
        self.assertNotIn("intel", app.health)

    def test_simultaneous_alerts_merge_into_one_toast(self):
        app, clock, wall = make()
        clock.set(400)
        app.handle("kill:large")
        app.handle("kill:sinner")
        L, S = app.policy["rules"]["large"]["respawn"], app.policy["rules"]["sinner"]["respawn"]
        L, S = (L[0] if isinstance(L, list) else L), (S[0] if isinstance(S, list) else S)
        app.engine.marks["sinner"][-1] = (400 + L - S,) + app.engine.marks["sinner"][-1][1:]  # same spawn time
        clock.set(400 + L - 0.5)
        app.view()
        wall.t += 1.0
        v = app.view()
        merged = [t for t in v.toast if "Large Haunts" in t and "SPAWNED" in t]
        self.assertTrue(merged and "Sinner's Sacrifice" in merged[0], v.toast)

    def test_silent_events_never_toast_or_speak(self):
        app, clock, wall = make()
        clock.set(599.0)
        app.view()
        wall.t += 1.5
        v = app.view()            # 10:00: bridge buffs + buff books + (urn spawn) happen here
        self.assertEqual(v.alerts, [])
        self.assertFalse([t for t in v.toast if "Bridge" in t or "Buff" in t])

    def test_truncated_rows_say_so(self):
        app, clock, wall = make()
        clock.set(1200)
        for _ in range(4):
            for r in ("small", "medium", "large", "sinner"):
                app.handle(f"kill:{r}")
        rows = app.view().rows
        self.assertLessEqual(len(rows), app.pol["max_rows"])
        self.assertIn("more timers", rows[-1][0])

    def test_session_roundtrip(self):
        import tempfile, os
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "s.json")
            app, clock, wall = make()
            app.session_path = __import__("pathlib").Path(path)
            clock.set(400)
            app.handle("kill:medium")
            app.handle("box:took")
            app2, clock2, _ = make()
            app2.session_path = app.session_path
            self.assertTrue(app2.load_session())
            self.assertEqual([m[0] for m in app2.engine.marks["medium"]], [m[0] for m in app.engine.marks["medium"]])
            app2._restore_route_state()
            self.assertEqual(set(app2.tracker.taken_at), set(app.tracker.taken_at))


class ReviewRound2Tests(unittest.TestCase):
    """Confirmed findings of review round 2 (lifecycle)."""

    def _session_app(self, d, epoch):
        import pathlib
        app, clock, wall = make()
        app.session_path = pathlib.Path(d) / "s.json"
        app.epoch = lambda: epoch[0]
        return app, clock, wall

    def test_session_from_another_match_is_discarded(self):
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            ep = [10_000.0]
            a, c, w = self._session_app(d, ep)
            c.set(150)
            a.handle("kill:medium")                 # saved at 2:30 of match A
            ep[0] += 40 * 60                        # 40 min later, match B at 3:20
            b, c2, w2 = self._session_app(d, ep)
            self.assertTrue(b.load_session())
            c2.set(200)
            v = b.view()
            self.assertFalse(b.engine.marks.get("medium"))
            self.assertTrue(any("another match" in t for t in v.toast))

    def test_session_from_this_match_is_kept(self):
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            ep = [10_000.0]
            a, c, w = self._session_app(d, ep)
            c.set(600)
            a.handle("kill:medium")
            ep[0] += 120                            # restart 2 min later, same match
            b, c2, w2 = self._session_app(d, ep)
            b.load_session()
            c2.set(720)
            b.view()
            self.assertTrue(b.engine.marks.get("medium"))

    def test_accidental_reset_is_one_undo_away(self):
        app, clock, wall = make()
        clock.set(900)
        app.handle("kill:large")
        app.handle("box:took") if False else None
        app.handle("clock:start")
        wall.t += 0.5
        app.handle("clock:start")                   # confirmed reset
        self.assertFalse(app.engine.marks)
        app.handle("undo")
        self.assertTrue(app.engine.marks.get("large"))
        self.assertAlmostEqual(clock.read(), 900.5, delta=0.6)
        app.view()
        self.assertTrue(app.engine.marks.get("large"))   # no second spurious reset

    def test_new_match_flags_stale_setup_until_setup_applied(self):
        app, clock, wall = make()
        clock.set(1500)
        app.view()
        clock.set(10)
        app.view()
        self.assertIn("setup", app.health)
        app.apply_setup(Setup("Haze", 0, "York", ["Abrams"]))
        self.assertNotIn("setup", app.health)

    def test_no_alerts_while_clock_lost(self):
        app, clock, wall = make()
        clock.set(565)
        clock.status = lambda: {"state": "lost", "last_fix_age_s": 120}
        alerts = []
        for _ in range(60):
            wall.t += 0.5
            alerts += app.view().alerts
        self.assertEqual(alerts, [])

    def test_data_swap_keeps_box_progress(self):
        app, clock, wall = make()
        clock.set(200)
        s1 = app.tracker.took(200)
        app.swap_data(GD, copy.deepcopy(POLICY))
        self.assertTrue(any(abs(st.x - s1.x) < 1 for st in app.tracker.plan.stops if st.id in app.tracker.taken_at))


class DetectionTests(unittest.TestCase):
    def test_detection_fills_setup_and_follows_lane_swap(self):
        app, clock, wall = make(team=0, lane="Broadway")
        clock.set(200)
        app.apply_detection({"seq": 1, "my_hero": "Haze", "team": 1, "lane": "York", "enemy_laners": ["Abrams"],
                             "enemies": ["Abrams", "Haze"]})
        self.assertEqual((app.setup.hero, app.setup.team, app.setup.lane), ("Haze", 1, "York"))
        app.apply_detection({"seq": 2, "my_hero": "Haze", "team": 1, "lane": "Greenwich", "enemy_laners": ["Abrams"]})
        self.assertEqual(app.setup.lane, "Greenwich")
        self.assertTrue(any("Lane swap" in t for t in app.view().toast))

    def test_manual_setup_wins_until_next_match(self):
        app, clock, wall = make()
        app.detector_active = True
        clock.set(400)
        app.manual_setup(Setup("Abrams", 0, "York", ["Haze"]))
        app.apply_detection({"seq": 5, "my_hero": "Seven", "team": 1, "lane": "Broadway"})
        self.assertEqual(app.setup.hero, "Abrams")
        clock.set(1500); app.view(); clock.set(20); app.view()        # new match detected
        app.apply_detection({"seq": 6, "my_hero": "Seven", "team": 1, "lane": "Broadway"})
        self.assertEqual(app.setup.hero, "Seven")

    def test_same_seq_is_ignored(self):
        app, clock, wall = make()
        app.apply_detection({"seq": 1, "my_hero": "Haze", "team": 0, "lane": "York"})
        app.setup.hero = "X"
        app.apply_detection({"seq": 1, "my_hero": "Haze", "team": 0, "lane": "York"})
        self.assertEqual(app.setup.hero, "X")


class BuildBrainTests(unittest.TestCase):
    def test_detection_drives_team_intel_and_build_lines(self):
        from deadlock_timers import teamintel
        calls = []

        class StubTeam:
            def analyze_async(self, hid, enemies, cb, laner_ids=(), enemy_items=None, match_time_s=None):
                calls.append((hid, tuple(enemies), tuple(laner_ids)))
                cb(teamintel.TeamIntel(hero="Infernus") if hasattr(teamintel, "TeamIntel") else None)
        app, clock, wall = make()
        app.team_svc = StubTeam()
        clock.set(330)
        app.apply_detection({"seq": 1, "my_hero": "Infernus", "team": 1, "lane": "Broadway",
                             "enemy_laners": ["Haze"], "enemies": ["Haze", "Abrams", "Seven"],
                             "my_souls": 1300, "my_items": ["Extra Spirit", "Mystic Burst"]})
        self.assertEqual(len(calls), 1)
        self.assertEqual(len(calls[0][1]), 3)
        app.apply_detection({"seq": 1, "my_hero": "Infernus", "team": 1, "lane": "Broadway",
                             "enemy_laners": ["Haze"], "enemies": ["Haze", "Abrams", "Seven"],
                             "my_souls": 1500, "my_items": ["Extra Spirit", "Mystic Burst"]})
        self.assertEqual(len(calls), 1)                    # same team: no new fetch
        v = app.view()
        self.assertIsInstance(v.build, list)


def camp_ev(raw, kind="medium", at=395.0, conf=0.8, typ="camp_cleared"):
    return {"type": typ, "camp": raw, "kind": kind, "at": at, "gain": 300, "confidence": conf}


class AutoMarkTests(unittest.TestCase):
    """Detector events -> marks (player feedback: the overlay keeps up by itself; hotkeys only as override)."""

    def setUp(self):
        self.app, self.clock, self.wall = make(team=0, lane="Broadway")
        self.clock.set(400)
        self.camps = [c["name"] for c in self.app.my_camps["medium"]]
        self.assertGreaterEqual(len(self.camps), 2)

    def det(self, seq=1, **kw):
        st = {"seq": seq}
        st.update(kw)
        self.app.apply_detection(st)

    def test_camp_cleared_marks_exact_camp_once_with_undo_toast(self):
        raw = self.camps[1]                                  # not the one _pick_camp would guess
        self.det(camp_events=[camp_ev(raw)])
        ms = self.app.engine.marks["medium"]
        self.assertEqual(len(ms), 1)
        self.assertEqual((ms[0][0], ms[0][2]), (395.0, raw))
        self.assertEqual(ms[0][1], self.app.camp_display(raw))
        t = self.app.view().toast[-1]
        self.assertIn("Auto: Medium Haunts", t)
        self.assertIn("cleared", t)
        self.assertIn("Undo (Num0)", t)
        self.det(seq=2, camp_events=[camp_ev(raw)])          # same event again: deduped
        self.assertEqual(len(self.app.engine.marks["medium"]), 1)
        self.app.handle("undo")
        self.assertFalse(self.app.engine.marks["medium"])

    def test_low_confidence_camp_event_is_ignored(self):
        self.det(camp_events=[camp_ev(self.camps[0], conf=0.3)])
        self.assertFalse(self.app.engine.marks.get("medium"))

    def test_future_or_bad_times_are_ignored(self):
        self.det(camp_events=[camp_ev(self.camps[0], at=900.0), camp_ev(self.camps[1], at=None)])
        self.assertFalse(self.app.engine.marks.get("medium"))

    def test_icon_cleared_marks_only_free_camps_and_stays_silent(self):
        raw = self.camps[0]
        self.app.engine.mark("medium", 300.0, name="x", raw=raw)        # already on a timer
        self.det(camp_events=[camp_ev(raw, typ="camp_icon_cleared", conf=0.5)])
        self.assertEqual(len(self.app.engine.marks["medium"]), 1)
        enemy = next(c for c in GD["camps"] if c["kind"] == "strong" and c["side"] == "1")
        self.det(seq=2, camp_events=[camp_ev(enemy["name"], kind="strong", at=398.0, typ="camp_icon_cleared",
                                             conf=0.5)])
        self.assertEqual(self.app.engine.marks["large"][0][2], enemy["name"])
        self.assertIn("seen cleared", self.app.view().toast[-1])
        resp = self.app._respawn("large")
        spoken = []
        for t in range(400, int(398 + resp) + 3):
            self.clock.set(t)
            spoken += [a for a in self.app.view().alerts if a.rule_id == "large"]
        self.assertEqual(spoken, [])                          # others' clears: row only, never a callout
        self.clock.set(398 + resp - 10)
        self.assertTrue(any(i["label"].startswith("Large Haunts") for i in self.app.view().items))

    def test_own_clear_still_calls_out(self):
        # a camp worth the walk (Large Haunts: ~40 s of laning income) -> both laning cues. (A 6:35 Medium
        # respawning at 11:25 is now priced below the sound bar by the relevance model: row + dial only.)
        big = self.app.my_camps["large"][0]["name"]
        self.det(camp_events=[camp_ev(big, kind="strong")])
        resp = self.app._respawn("large")
        heard = []
        for t in range(400, int(395 + resp) + 3):
            self.clock.set(t)
            heard += [a.threshold for a in self.app.view().alerts if a.rule_id == "large"]
        self.assertEqual(sorted(heard), [0, 20])

    def test_manual_press_after_auto_replaces_and_undo_restores_auto(self):
        raw = self.camps[1]
        self.det(camp_events=[camp_ev(raw, at=392.0)])
        self.clock.set(405)
        self.app.handle("kill:medium")
        ms = self.app.engine.marks["medium"]
        self.assertEqual(len(ms), 1)
        self.assertEqual((ms[0][0], ms[0][2]), (405.0, raw))
        self.assertIn("replaced auto", self.app.view().toast[-1])
        self.app.handle("undo")
        ms = self.app.engine.marks["medium"]
        self.assertEqual([(m[0], m[2]) for m in ms], [(392.0, raw)])

    def test_manual_press_long_after_auto_is_a_new_mark(self):
        self.det(camp_events=[camp_ev(self.camps[1], at=300.0)])
        self.app.handle("kill:medium")
        self.assertEqual(len(self.app.engine.marks["medium"]), 2)

    def test_auto_event_after_guessed_manual_mark_relabels_it(self):
        self.app.handle("kill:medium")                      # _pick_camp guesses the nearest camp
        guess = self.app.engine.marks["medium"][0][2]
        real = next(c for c in self.camps if c != guess)
        self.det(camp_events=[camp_ev(real, at=397.0)])
        ms = self.app.engine.marks["medium"]
        self.assertEqual(len(ms), 1)
        self.assertEqual((ms[0][0], ms[0][2]), (400.0, real))
        self.app.handle("undo")                             # the press is still one undo away
        self.assertFalse(self.app.engine.marks["medium"])

    def test_midboss_auto_mark_and_dedupe(self):
        self.clock.set(700)
        self.det(midboss_killed_at=600.0, midboss_conf=0.9)
        self.assertEqual([m[0] for m in self.app.engine.marks["mid"]], [600.0])
        self.assertIn("Auto: Mid Boss killed @ 10:00", self.app.view().toast[-1])
        self.det(seq=2, midboss_killed_at=600.0, midboss_conf=0.9)
        self.assertEqual(len(self.app.engine.marks["mid"]), 1)
        self.clock.set(612)
        self.app.handle("kill:mid")                          # same kill pressed by hand: replace
        self.assertEqual([m[0] for m in self.app.engine.marks["mid"]], [612.0])

    def test_midboss_manual_first_then_detector_is_not_doubled(self):
        self.clock.set(605)
        self.app.handle("kill:mid")
        self.det(midboss_killed_at=590.0, midboss_conf=0.9)
        self.assertEqual(len(self.app.engine.marks["mid"]), 1)
        self.det(seq=2, midboss_killed_at=1100.0, midboss_conf=0.5)     # low confidence: ignored
        self.assertEqual(len(self.app.engine.marks["mid"]), 1)

    def test_rift_auto_mark(self):
        self.clock.set(700)
        self.det(rift_announced_at=690.0, rift_conf=0.4)
        self.assertEqual([m[0] for m in self.app.engine.marks["rift"]], [690.0])
        self.assertIn("Rift announced", self.app.view().toast[-1])

    def test_box_event_takes_nearest_route_stop_with_undo(self):
        self.clock.set(200)
        s = self.app.tracker.plan.stops[0]
        bx, by = s.members[-1]                               # events carry the broken box's own position
        self.det(box_events=[{"type": "box", "kind": "crate", "x": bx, "y": by, "at": 198.0, "gain": 30,
                              "confidence": 0.8}])
        self.assertEqual(self.app.tracker.taken_at.get(s.id), 198.0)
        self.assertFalse(any("Auto: took" in t for t in self.app.view().toast))   # silent: the line updating is the feedback
        self.app.handle("undo")
        self.assertNotIn(s.id, self.app.tracker.taken_at)

    def test_box_event_far_from_route_is_ignored(self):
        self.clock.set(200)
        s = self.app.tracker.plan.stops[0]
        self.det(box_events=[{"type": "box", "kind": "crate", "x": s.x + 5000, "y": s.y + 5000, "at": 198.0,
                              "gain": 30, "confidence": 0.8}])
        self.assertFalse(self.app.tracker.taken_at)

    # ---- the player, real match 2026-11-28: "box route doesn't update after collecting, it just stays there"
    def _trip(self, now):
        return self.app.tracker.current_trip(now)

    def test_low_confidence_crate_break_beside_the_lane_still_advances_the_route(self):
        """The log had real-looking crate rows at confidence 0.12-0.2 (far side of the cluster, next
        to the lane) that the old 0.3 floor dropped. The map/zoom view moves on in the same frame."""
        self.app.box_view = "route"                          # planned-trip mode (box_view)
        self.clock.set(200)
        before = self.app.view().map
        s = self._trip(200)[0]
        self.assertEqual(tuple(before["next"]), s.p)
        self.det(box_events=[{"type": "box", "kind": "crate", "x": s.members[0][0], "y": s.members[0][1],
                              "at": 199.0, "gain": 26, "confidence": 0.12}])
        self.assertEqual(self.app.tracker.taken_at.get(s.id), 199.0)
        after = self.app.view().map
        self.assertNotEqual(after["next"] and tuple(after["next"]), s.p)
        self.assertIn(s.p, [tuple(p) for p in after["taken"]])
        self.assertNotIn(s.label(), " ".join(self.app._route_lines(200)[1:1 + 3]))

    def test_statue_event_off_the_current_trip_takes_nothing(self):
        """Logged: position-only buff-box rows fired while walking through statues that were not on
        the route's trip. Position-only evidence counts for the current trip only."""
        self.app.box_view = "route"                          # planned-trip mode (box_view)
        self.clock.set(200)
        trip = {s.id for s in self._trip(200)}
        off = next(s for s in self.app.tracker.plan.stops
                   if s.id not in trip and "statue" in s.kinds and s.first_s <= 200)
        self.det(box_events=[{"type": "box", "kind": "statue", "x": off.members[0][0], "y": off.members[0][1],
                              "at": 199.0, "gain": 0, "confidence": 0.3}])
        self.assertFalse(self.app.tracker.taken_at)

    def test_statue_event_on_the_current_trip_takes_it(self):
        self.app.box_view = "route"                          # planned-trip mode (box_view)
        self.clock.set(200)
        tr = self.app.tracker
        on = next((s for s in self._trip(200) if "statue" in s.kinds), None)
        if on is None:                                       # make one current: skip trips until a statue leads
            for _ in range(40):
                on = next((s for s in self._trip(200) if "statue" in s.kinds), None)
                if on is not None or tr.skip(200) is None:
                    break
        self.assertIsNotNone(on)
        self.det(box_events=[{"type": "box", "kind": "statue", "x": on.members[0][0], "y": on.members[0][1],
                              "at": 199.0, "gain": 0, "confidence": 0.3}])
        self.assertEqual(tr.taken_at.get(on.id), 199.0)

    def test_standing_at_a_trip_stop_marks_it_visited_and_undo_sticks(self):
        """A crate pays only 60 % of the time: with no soul gain there is no event, and the stop used
        to stay first forever. Standing at it does it; walking past does not."""
        self.app.box_view = "route"                          # planned-trip mode (box_view)
        tr = self.app.tracker
        self.clock.set(200)
        s = next(s for s in self._trip(200) if abs(s.z - tr.plan.anchor[2]) <= 250)
        mk = {"world": [s.members[0][0] + 60, s.members[0][1]]}
        self.det(seq=1, marker=mk)                           # first sight: walking past is not a visit
        self.assertNotIn(s.id, tr.taken_at)
        self.clock.set(200.8); self.det(seq=2, marker=mk)
        self.assertNotIn(s.id, tr.taken_at)
        self.clock.set(201.8); self.det(seq=3, marker=mk)
        self.assertIn(s.id, tr.taken_at)
        self.assertFalse(any("Auto: took" in t for t in self.app.view().toast))   # silent: the line updating is the feedback
        self.app.handle("undo")
        self.assertNotIn(s.id, tr.taken_at)
        for k in range(4):                                   # still standing there: undo is respected
            self.clock.set(203 + k); self.det(seq=10 + k, marker=mk)
        self.assertNotIn(s.id, tr.taken_at)

    def test_old_match_events_do_not_mark_the_new_match(self):
        self.det(camp_events=[camp_ev(self.camps[0])], midboss_killed_at=300.0, midboss_conf=0.9)
        self.clock.set(1500); self.app.view(); self.clock.set(20); self.app.view()     # new match
        self.det(seq=2, camp_events=[camp_ev(self.camps[0])], midboss_killed_at=300.0, midboss_conf=0.9)
        self.assertFalse(self.app.engine.marks.get("medium"))
        self.assertFalse(self.app.engine.marks.get("mid"))

    def test_camp_map_lists_timers_with_positions_and_flash(self):
        raw = self.camps[0]
        self.det(camp_events=[camp_ev(raw, at=395.0)])
        cm = self.app.view().camp_map
        self.assertEqual(cm["team"], 0)
        (c,) = cm["camps"]
        camp = next(x for x in GD["camps"] if x["name"] == raw)
        self.assertEqual((c["rule"], c["x"], c["y"], c["warn"]), ("medium", camp["x"], camp["y"], 20))
        resp = self.app._respawn("medium")
        self.assertAlmostEqual(c["remaining"], 395 + resp - 400, places=1)
        self.clock.set(395 + resp + 1)                      # just spawned: kept for the green flash
        self.assertAlmostEqual(self.app.view().camp_map["camps"][0]["remaining"], -1, places=1)
        self.clock.set(395 + resp + 5)                      # then gone
        self.assertEqual(self.app.view().camp_map, {})


if __name__ == "__main__":
    unittest.main()


class ReviewRegressions(unittest.TestCase):
    """Independent review 2026-11-28 (live-match scenarios)."""

    def test_row_cap_never_hides_a_due_row_from_the_card(self):
        app, clock, wall = make()
        clock.set(1500)
        for i, c in enumerate([c for c in GD["camps"] if c["kind"] == "medium"][:3]):
            app._add_mark("medium", 1260 + 5 * i, c["name"], c["name"])
        smalls = [c["name"] for c in GD["camps"] if c["kind"] == "weak"]
        for i, n in enumerate(smalls):
            app._add_mark("small", 1500 + 4 * i, n, n)
        clock.set(1530)
        v = app.view()
        self.assertTrue(any(i["label"].startswith("+") for i in v.items))       # full view still capped
        # the full view's max_rows cap never decides the card: the card filters the UNCAPPED rows, and
        # its own budget (relevance model) does. Small Haunts at 25:00 are worth less than the walk
        # (relevance < card bar) -> none on the card; card-worthy rows stay (imminent ones always)
        self.assertFalse([i for i in v.card.items if i.get("rule") == "small"])
        full = app._items(1530, cap=False)
        smalls_rel = [i for i in full if i.get("rule") == "small"]
        self.assertEqual(len(smalls_rel), len(smalls))
        self.assertTrue(all(i.get("card") is False for i in smalls_rel), smalls_rel)
        clock.set(1500 + 4 * len(smalls) + 85 - 15)                              # mediums long up; smalls due
        v = app.view()
        warn = [i for i in v.card.items if i.get("level") == "warn"]
        self.assertFalse([i for i in warn if i.get("rule") == "small"])

    def test_two_sinners_cleared_both_have_rows(self):
        app, clock, wall = make()
        clock.set(1500)
        sins = [c["name"] for c in GD["camps"] if c["kind"] == "vault"][:2]
        for i, n in enumerate(sins):
            app._add_mark("sinner", 1500 + 10 * i, n, n)
        clock.set(1740)                       # both respawn within 90 s
        v = app.view()
        self.assertEqual(len([i for i in v.items if i.get("rule") == "sinner"]), 2)
        self.assertEqual(len([i for i in v.card.items if i.get("rule") == "sinner"]), 2)

    def test_undo_reset_restores_auto_and_quiet_provenance(self):
        app, clock, wall = make()
        clock.set(600)
        camp = next(c for c in GD["camps"] if c["kind"] == "medium")
        app.apply_detection({"seq": 1, "camp_events": [{"type": "camp_icon_cleared", "camp": camp["name"],
                                                       "kind": "medium", "at": 598, "confidence": 0.5}]})
        self.assertEqual((len(app._auto), len(app._quiet)), (1, 1))
        app.handle("clock:start")
        app.handle("clock:start")             # confirmed reset (new match)
        app.handle("undo")                    # ... undone
        self.assertEqual((len(app._auto), len(app._quiet)), (1, 1))
        # someone else's clear stays quiet: its respawn alerts are not audible
        alerts = []
        med = app.policy["rules"]["medium"]["respawn"]
        for t in range(int(598 + med - 25), int(598 + med + 2)):
            clock.set(t)
            alerts += [a for a in app.view().alerts if a.rule_id == "medium"]
        self.assertEqual(alerts, [])

    def test_alert_toast_is_never_pushed_off_the_card_by_info_lines(self):
        app, clock, wall = make()
        clock.set(300)
        app.handle("kill:large")
        clock.set(300 + app.policy["rules"]["large"]["respawn"] - 20)
        app.view()                            # "Large Haunts ... in 20s" alert
        app.handle("box:took")
        app.handle("kill:medium")             # two newer info lines within toast_s
        card = app.view().card
        self.assertIn("alert", card.toast_kinds)
        self.assertEqual(len(card.toast), 2)
        self.assertEqual(card.accent, ("toast", card.toast_kinds.index("alert")))


class AbilityWiringTests(unittest.TestCase):
    """Ability order follows hero + lane opponents, async, and shows with the matchup and in the shop."""
    def test_recommend_on_setup_and_card_line(self):
        from deadlock_timers.app import App, Setup
        from deadlock_timers.clock import ManualClock
        from deadlock_timers.routes import load_gamedata
        from deadlock_timers import rules
        gd = load_gamedata()
        calls = []

        class FakeAdv:
            def recommend_async(self, hero, laners, enemies, band, cb):
                calls.append((hero, tuple(laners)))
                cb({"ok": True, "hero": hero, "max_first": "Afterburn", "maxed_order": ["Afterburn", "Napalm"],
                    "basis": "data", "deviations": []})
        c = ManualClock(); c.set(100)
        app = App(c, rules.build_policy(gd), gd)
        app.ability_advisor = FakeAdv()
        app.apply_setup(Setup("Infernus", 0, "York", ["Haze"]), async_intel=False)
        app._update_abilities()
        self.assertEqual(calls[-1], ("Infernus", ("Haze",)))
        self.assertEqual(app._ability_line(), "Skill: max Afterburn → Napalm")
        n = len(calls)
        app._update_abilities()                     # unchanged key: no new request
        self.assertEqual(len(calls), n)
        app.apply_setup(Setup("Infernus", 0, "York", ["Abrams"]), async_intel=False)
        app._update_abilities()
        self.assertEqual(calls[-1], ("Infernus", ("Abrams",)))

    def test_advisor_crash_never_breaks_the_app(self):
        from deadlock_timers.app import App, Setup
        from deadlock_timers.clock import ManualClock
        from deadlock_timers.routes import load_gamedata
        from deadlock_timers import rules
        gd = load_gamedata()

        class Boom:
            def recommend_async(self, *a):
                raise RuntimeError("x")
        c = ManualClock(); c.set(100)
        app = App(c, rules.build_policy(gd), gd)
        app.ability_advisor = Boom()
        app.apply_setup(Setup("Infernus", 0, "York", ["Haze"]), async_intel=False)
        app._update_abilities()
        self.assertEqual(app._ability_line(), "")
        app.view()


class StaleIntelAcrossMatchesTests(unittest.TestCase):
    """Review 2026-11-28: the next-item line (always on the card) must never show a pick computed for the
    previous match's hero / enemy team."""
    def _app(self):
        from types import SimpleNamespace as NS
        from deadlock_timers.app import App, Setup
        from deadlock_timers.clock import ManualClock
        from deadlock_timers.routes import load_gamedata
        from deadlock_timers import rules
        gd = load_gamedata()
        c = ManualClock(); c.set(900)
        app = App(c, rules.build_policy(gd), gd)
        app.apply_setup(Setup("Infernus", 0, "York", ["Haze"]), async_intel=False)
        item = gd["items"][0]["name"]
        app.team_intel = object()
        app._team_key = (app._hid("Infernus"), (1,), ())
        app.build_plan = NS(ok=True, steps=[NS(now=True, item=item, price=3000)], next_buys=[])
        return app, Setup, item

    def test_new_match_drops_last_matchs_plan(self):
        app, _, item = self._app()
        self.assertEqual(app._next_item()[0], item)
        snap = app.new_match("test")
        self.assertIsNone(app.build_plan)
        self.assertIsNone(app.team_intel)
        self.assertIsNone(app._next_item())
        app.undo_stack.append(("reset", 900, app.wall(), snap))
        app.handle("undo")                       # an accidental reset brings the plan back
        self.assertEqual(app._next_item()[0], item)

    def test_hero_change_drops_the_other_heros_intel(self):
        app, Setup, _ = self._app()
        app.team_svc = type("Svc", (), {"analyze_async": lambda *a, **k: None})()
        app.apply_setup(Setup("Haze", 0, "York", ["Abrams"]), async_intel=False)
        self.assertIsNone(app.team_intel)
        self.assertIsNone(app.build_plan)


class CueGroupTests(unittest.TestCase):
    """First-match feedback: bridge buffs / Sinner's coincide with camp callouts and got drowned."""
    def test_objectives_get_their_own_cue_and_teammate_sinners_still_call_out(self):
        app, clock, wall = make(0, "York")
        clock.start()
        groups, t = [], 0
        while t < 8 * 60 + 2:
            wall.t += 0.2
            t = clock.read()
            v = app.view()
            if v.alerts:
                groups.append((int(t), [[a.rule_id for a in g] for g in app.cue_groups(v.alerts)]))
        at = dict(groups)
        self.assertEqual(at[280], [["medium"], ["powerup"]])
        self.assertEqual(at[460], [["large"], ["sinner"]])
        self.assertEqual(at[480], [["large"], ["sinner"]])
        # a Sinner's someone else cleared (minimap icon -> quiet) still calls out on respawn
        rid = "sinner"
        from types import SimpleNamespace
        r = app.policy["rules"][rid]
        app._quiet.add((rid, 1000.0))
        a = SimpleNamespace(rule_id=rid, marked=True, spawn_at=1000.0, threshold=0)
        self.assertTrue(app._audible(a))
        app._quiet.add(("medium", 1000.0))
        self.assertFalse(app._audible(SimpleNamespace(rule_id="medium", marked=True, spawn_at=1000.0, threshold=0)))


class ShopBuyOrderTests(unittest.TestCase):
    """Real match (Vindicta, 2026-11-28): the shop showed one pick, rang an owned item at 0:59 and stopped at
    the spike. The shop view now carries the whole buy order; rings 1-3 = the first affordable buys."""

    def _app(self, souls, items, t=477):
        from types import SimpleNamespace as NS
        from deadlock_timers.app import App, Setup
        from deadlock_timers.clock import ManualClock
        from deadlock_timers.routes import load_gamedata
        from deadlock_timers import rules
        gd = load_gamedata()
        c = ManualClock(); c.set(t)
        app = App(c, rules.build_policy(gd), gd)
        app.apply_setup(Setup("Vindicta", 1, "Broadway", ["Sinclair"]), async_intel=False)
        ids = {it["name"]: it["id"] for it in gd["items"]}
        names = ["Rapid Rounds", "Swift Striker", "Burst Fire", "Alchemical Fire", "Close Quarters",
                 "Headshot Booster", "Monster Rounds", "Kinetic Dash", "Titanic Magazine", "Sharpshooter",
                 "Toxic Bullets", "Crippling Headshot", "Extra Stamina", "Mystic Burst", "Fleetfoot"]
        app.team_intel = NS(hero_item_rows=[{"item_id": ids[n], "matches": 500 - 10 * i} for i, n in enumerate(names)],
                            hero_matches=1000, team_counters=[], vetoed=[], avoid={}, hero_flow=None)
        app.apply_detection({"seq": None, "my_souls": souls, "my_items": items,
                             "shop": {"open": True, "tab": "weapon", "tabs": {}, "found": {}}})
        return app

    def test_owned_item_never_picked_at_0_59(self):
        app = self._app(447, ["Rapid Rounds"], t=59)
        v = app.view()
        names = [p["name"] for p in v.shop["sequence"]]
        self.assertNotIn("Rapid Rounds", names)
        self.assertEqual(v.shop["picks"][0]["name"], "Swift Striker")      # nothing affordable: the target
        self.assertIn("353 to go", " ".join(app._shop_lines(v.shop)))

    def test_7_57_rings_three_and_legend_runs_on(self):
        app = self._app(5047, ["Rapid Rounds", "Alchemical Fire"])
        v = app.view()
        picks, seq = v.shop["picks"], v.shop["sequence"]
        self.assertEqual(len(picks), 3)
        self.assertEqual(picks[0]["name"], "Swift Striker")
        self.assertEqual(picks[0]["price"], 800)
        self.assertTrue(all(p["affordable"] for p in picks))
        self.assertFalse({p["name"] for p in seq} & {"Rapid Rounds", "Alchemical Fire"})
        self.assertLessEqual(sum(p["price"] for p in seq if p["affordable"]), 5047)
        lines = app._shop_lines(v.shop)
        self.assertTrue(lines[0].startswith("1 · Swift Striker 800"), lines)
        self.assertTrue(lines[1].startswith("2 · ") and lines[2].startswith("3 · "), lines)
        self.assertTrue(any(ln.startswith("next ") for ln in lines[3:]), lines)
        # the card shows the SHOP list (no team intel here: just the buy order, numbered like the legend)
        sl = v.card.shop_list
        self.assertEqual([(r["n"], r["item"]) for r in sl if r["n"]],
                         [(1, "Swift Striker"), (2, "Burst Fire"), (3, "Mystic Burst")])
        self.assertTrue(sl[0]["top"])
        self.assertEqual(v.card.build, [r["text"] for r in sl])

    def test_shop_list_vs_heroes_and_builds_owned_filtered(self):
        from deadlock_timers.teamintel import TeamCounter
        app = self._app(5047, ["Rapid Rounds", "Alchemical Fire"])
        ti = app.team_intel
        ti.expert = [{"enemy": "Sinclair", "laner": True,
                      "picks": [{"item": "Alchemical Fire", "item_id": 1, "vs": "owned already", "confidence": "H"},
                                {"item": "Spirit Shielding", "item_id": 2, "vs": "Vexing Bolt", "confidence": "H"}]}]
        ti.team_counters = [TeamCounter(2, "Spirit Shielding", "proposed", [("expert", "x")])]
        ti.threats, ti.item_reactions = [], []
        app._picks_key = None
        app.apply_detection({"seq": None, "my_souls": 5047, "my_items": ["Rapid Rounds", "Alchemical Fire"],
                             "enemy_items": {"Sinclair": ["Leech"]},
                             "shop": {"open": True, "tab": "weapon", "tabs": {}, "found": {}}})
        sl = app.view().card.shop_list
        names = [r["item"] for r in sl if r["item"]]
        self.assertNotIn("Alchemical Fire", names)                     # owned: never listed
        self.assertEqual(sl[0]["section"], "heroes")
        self.assertEqual((sl[0]["item"], sl[0]["hero"]), ("Spirit Shielding", "Sinclair"))
        b = [r for r in sl if r["section"] == "builds"]
        self.assertTrue(b and b[0]["reason"] == "Sinclair bought Leech", sl)   # live from the Tab read
        self.assertEqual(len(names), len(set(names)))

    def test_after_buying_the_order_advances(self):
        before = [p["name"] for p in self._app(5047, ["Rapid Rounds", "Alchemical Fire"]).view().shop["sequence"]]
        after = [p["name"] for p in self._app(4247, ["Swift Striker", "Alchemical Fire"]).view().shop["sequence"]]
        self.assertEqual(after[0], before[1])
        self.assertNotIn("Swift Striker", after)


class BoxChainViewTests(unittest.TestCase):
    """box_view = 'chain' (default): the card BOXES line, the zoom and the minimap route appear only while
    the player is breaking boxes (a break in the last box_active_s) and show one chained line from him."""

    def setUp(self):
        self.app, self.clock, self.wall = make(team=0, lane="York")
        self.assertEqual(self.app.box_view, "chain")
        self.app.tracker.known = []

    def det(self, seq, **kw):
        st = {"seq": seq}
        st.update(kw)
        self.app.apply_detection(st)

    def test_hidden_until_a_break_then_one_line_then_gone_after_the_window(self):
        from deadlock_timers.routes import ROUTE_POLICY
        tr = self.app.tracker
        a = tr.plan.anchor
        self.clock.set(200)
        self.det(1, marker={"world": [a[0], a[1]]})
        v = self.app.view()
        self.assertEqual(v.card.route, [])                   # boxes are up, but no break yet: nothing
        self.assertFalse(v.card.map)
        s = min((o for o in tr.plan.stops if tr.available(o, 200)), key=lambda o: o.dist2d(a[0], a[1]))
        self.det(2, marker={"world": [s.x, s.y]},
                 box_events=[{"type": "box", "kind": "crate", "x": s.members[0][0], "y": s.members[0][1],
                              "at": 199.5, "gain": 20, "confidence": 0.8}])
        self.clock.set(201)
        v = self.app.view()
        self.assertEqual(len(v.card.route), 1)
        self.assertRegex(v.card.route[0], r"^Boxes: next \d+ m · chain \d+ \(≈\d+ s\)$")
        self.assertEqual(v.card.map["mode"], "chain")
        self.assertGreater(len(v.card.map["trip"]), 4)
        self.assertNotIn(s.p, [tuple(p) for p in v.card.map["trip"]])
        self.det(3, marker={"world": [a[0], a[1]]})          # back in lane (off lane keeps it open)
        self.clock.set(200 + ROUTE_POLICY["box_active_s"] + 1)
        self.app.view()
        self.clock.set(200 + ROUTE_POLICY["box_active_s"] + 1 + ROUTE_POLICY["off_lane_grace_s"] + 0.5)
        v = self.app.view()
        self.assertEqual(v.card.route, [])                   # the window lapsed: closed
        self.assertFalse(v.card.map)

    def test_off_shows_nothing(self):
        self.app.box_view = "off"
        tr = self.app.tracker
        self.clock.set(200)
        s = next(o for o in tr.plan.stops if tr.available(o, 200))
        tr.took_at(s.x, s.y, 200, 200)
        self.assertEqual(self.app.view().card.route, [])


class MapWideBoxTests(unittest.TestCase):
    """player feedback 2026-11-29: "nearby boxes" must show from the FIRST box, and claimed boxes are logged and
    shown on the box map. Live log: breaks outside the lane corridor (mid, enemy half) matched no stop and
    were dropped silently -> chain / nearby know every breakable on the map (stop_scope 'map')."""

    def setUp(self):
        self.app, self.clock, self.wall = make(team=0, lane="Broadway")
        self.app.set_box_view("nearby")
        self.app.tracker.known = []

    def det(self, seq, **kw):
        st = {"seq": seq}
        st.update(kw)
        self.app.apply_detection(st)

    def test_first_box_outside_the_lane_corridor_opens_the_view_and_shows_claimed(self):
        tr = self.app.tracker
        self.assertEqual(tr.plan.scope, "map")
        # 2026-11-29 01:13 live: a crate at (48, 944) on the ENEMY half of Broadway at 9:04 was dropped
        self.clock.set(544)
        self.det(1, marker={"world": [48.0, 944.0]},
                 box_events=[{"type": "box", "kind": "crate", "x": 48.0, "y": 944.0, "at": 544.1,
                              "gain": 128, "confidence": 0.27}])
        self.clock.set(545)
        v = self.app.view()
        self.assertTrue(v.card.route and v.card.route[0].startswith("Boxes nearby:"), v.card.route)
        self.assertEqual(v.card.map["mode"], "nearby")
        self.assertTrue(v.card.map["taken"])                 # the claimed box is drawn (greyed)
        s = min(tr.plan.stops, key=lambda o: o.dist2d(48.0, 944.0))
        self.assertIn(tuple(s.p), [tuple(p) for p in v.card.map["taken"]])

    def test_claimed_boxes_hidden_when_the_box_map_is_closed(self):
        from deadlock_timers.routes import ROUTE_POLICY
        tr = self.app.tracker
        s = min((o for o in tr.plan.stops if tr.available(o, 200)), key=lambda o: o.first_s)
        self.clock.set(200)
        tr.took_at(s.x, s.y, 200, 200)
        self.clock.set(200 + ROUTE_POLICY["box_active_s"] + 1)
        self.assertFalse(self.app.view().card.map)

    def test_route_view_keeps_the_lane_corridor_and_claims_survive_the_switch(self):
        tr = self.app.tracker
        s = next(o for o in tr.plan.stops if o.first_s <= 200 and abs(o.y) < 3000 and o.y < 0)
        self.clock.set(200)
        tr.took_at(s.x, s.y, 200, 200)
        self.app.set_box_view("route")
        self.assertEqual(self.app.tracker.plan.scope, "lane")
        self.assertLess(len(self.app.tracker.plan.stops), len(tr.plan.stops))
        self.app.set_box_view("chain")
        self.assertEqual(self.app.tracker.plan.scope, "map")
        near = min(self.app.tracker.plan.stops, key=lambda o: o.dist2d(s.x, s.y))
        self.assertLess(near.dist2d(s.x, s.y), 60)          # carried both ways (orphan claims kept)
        self.assertIn(near.id, self.app.tracker.taken_at)

    def test_unmatched_break_is_logged(self):
        rows = []
        self.app.log = type("L", (), {"record": lambda _s, c, k, /, **d: rows.append((c, k, d))})()
        self.clock.set(300)
        self.app._auto_box({"kind": "crate", "x": 99999.0, "y": 99999.0, "at": 300, "gain": 40,
                            "confidence": 0.9}, 300)
        self.assertTrue(any(k == "auto_box_unmatched" for _c, k, _d in rows))


class SessionTakenByPositionTests(unittest.TestCase):
    def test_taken_restores_by_position_across_scopes(self):
        import json, tempfile, pathlib
        app, clock, wall = make(team=0, lane="Broadway")
        app.box_view = "route"
        app.set_box_view("route")
        tr = app.tracker
        s = next(o for o in tr.plan.stops if o.first_s <= 200)
        clock.set(210)
        tr.took_at(s.x, s.y, 205, 210)
        d = tempfile.mkdtemp()
        app.session_path = pathlib.Path(d) / "session.json"
        app.save_session()
        saved = json.loads(app.session_path.read_text())
        self.assertTrue(saved["taken_xy"])
        app2, clock2, _ = make(team=0, lane="Broadway")      # chain: map scope, other ids
        app2.session_path = app.session_path
        app2._restored = saved
        app2._restore_route_state()
        near = min(app2.tracker.plan.stops, key=lambda o: o.dist2d(s.x, s.y))
        self.assertEqual(app2.tracker.taken_at.get(near.id), 205)


class BoxMapOnLeavingLaneTests(unittest.TestCase):
    """player feedback 2026-11-29: "the box map should appear the second i leave lane"."""

    def setUp(self):
        self.app, self.clock, self.wall = make(team=0, lane="Broadway")
        self.app.set_box_view("nearby")
        self.app.tracker.known = []

    def at(self, t, xy):
        self.clock.set(t)
        self.app.apply_detection({"seq": int(t * 10), "marker": {"world": list(xy)}})
        return self.app.view()

    def test_opens_when_you_step_off_and_closes_after_you_are_back(self):
        from deadlock_timers.routes import dist_to_path
        tr, path = self.app.tracker, GD["lane_paths"]["Broadway"]
        up = [s for s in tr.plan.stops if tr.available(s, 300)]
        # an off-lane spot with boxes around it, 1000-1500 u from the lane line
        s = next(o for o in up if 1000 <= dist_to_path((o.x, o.y), path) <= 1500)
        on = min(((x, y) for x, y in [tuple(p[:2]) for p in path]), key=lambda p: (p[0] - s.x) ** 2 + (p[1] - s.y) ** 2)
        self.assertFalse(self.at(300, on).card.map)                    # in lane: nothing
        self.assertFalse(self.at(300.4, (s.x, s.y)).card.map)          # a dodge is not leaving
        v = self.at(301.5, (s.x, s.y))                                 # off lane for > 1 s: up
        self.assertEqual(v.card.map.get("mode"), "nearby")
        self.assertTrue(v.card.route and v.card.route[0].startswith("Boxes nearby:"))
        self.assertTrue(self.at(302, on).card.map)                     # back: grace
        self.assertFalse(self.at(306, on).card.map)                    # ... then gone

    def test_not_after_laning(self):
        tr, path = self.app.tracker, GD["lane_paths"]["Broadway"]
        from deadlock_timers.routes import dist_to_path
        s = next(o for o in tr.plan.stops if 1000 <= dist_to_path((o.x, o.y), path) <= 1500)
        self.at(900, (s.x, s.y))
        self.assertFalse(self.at(902, (s.x, s.y)).card.map)


class HealingOrbTests(unittest.TestCase):
    """Player 2026-12-04: "i would like the box map to have the healing spirits in it too"."""

    def test_orbs_from_the_map_file_with_game_timing(self):
        self.assertGreaterEqual(len(GD.get("healing") or []), 30)
        o = GD["healing"][0]
        self.assertEqual((o["first_s"], o["respawn_s"]), (180.0, 120.0))

    def test_walking_through_takes_it_until_respawn_and_the_box_map_shows_them(self):
        from deadlock_timers.routes import HealTracker
        app, clock, wall = make(team=0, lane="Broadway")
        app.set_box_view("nearby")
        o = min(GD["healing"], key=lambda h: abs(h["x"]) + abs(h["y"] + 1500))
        clock.set(200)
        app.apply_detection({"seq": 1, "marker": {"world": [o["x"] + 3000, o["y"]]}})
        app.view()
        self.assertFalse(app.heals.taken_at)
        app.apply_detection({"seq": 2, "marker": {"world": [o["x"] + 50, o["y"]]}})
        clock.set(201)
        app.view()
        self.assertEqual(len(app.heals.taken_at), 1)
        i = next(iter(app.heals.taken_at))
        self.assertFalse(app.heals.up(i, 300))
        self.assertTrue(app.heals.up(i, 201 + 120))
        near = HealTracker(GD).near(200, (o["x"], o["y"]))
        self.assertTrue(any(abs(x - o["x"]) < 1 and up for x, y, up, _b in near))
        m = app._map(201)
        if m.get("trip"):                                   # box map up: the orbs ride along
            self.assertTrue(m["heals"])
