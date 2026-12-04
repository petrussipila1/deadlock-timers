"""Coach mode lifecycle in the app: observe ~1 Hz, match id votes, finish off-thread, history, silence."""
import copy
import tempfile
import unittest

from deadlock_timers.app import App, Setup
from deadlock_timers.clock import ManualClock
from deadlock_timers.coach import History
from deadlock_timers.coach_live import CoachSession
from deadlock_timers.navgrid import load_grid
from deadlock_timers.routes import load_gamedata
from deadlock_timers.rules import POLICY

GD = load_gamedata()
GRID = load_grid()


class Wall:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


class LostClock(ManualClock):
    """ManualClock whose HUD reading can be 'lost' (menus / queue after a match)."""
    lost = False

    def read(self):
        return None if self.lost else super().read()

    def status(self):
        return {"state": "lost" if self.lost else "locked", "last_fix_age_s": 99 if self.lost else 0}


def make(tmp, mid_reads=None):
    wall = Wall()
    clock = LostClock(wall=wall)
    app = App(clock, copy.deepcopy(POLICY), GD, grid=GRID, wall=wall)
    app.apply_setup(Setup("Haze", 0, "Broadway", []), async_intel=False)
    runs = []

    def run(fn, daemon=True):          # inline "thread" so the test sees the result
        runs.append(daemon)
        fn()

    def read(reader):
        reader.feed_text("MATCH: 100200784")
        if mid_reads is not None:
            mid_reads.append(1)
    app.coach = CoachSession(GD, history=History(tmp), use_match_record=True, read_match_id=read, wall=wall,
                             run=run)
    return app, clock, wall, runs


def play(app, clock, wall, t0, t1, det=None):
    clock.set(t0)
    for t in range(t0, t1):
        app._det = det or {"my_hero": "Haze", "team": 0, "lane": "Broadway", "my_souls": 500 + t,
                           "my_items": [], "marker": {"world": [0, -3000]}, "allies": ["Haze"],
                           "enemies": ["Abrams"]}
        for _ in range(5):                    # 5 UI ticks per second
            wall.t += 0.2
            clock.set(t + 0.2 * _)
            v = app.view()
            assert not [x for x in v.toast if "coach" in x.lower() or "review" in x.lower()], v.toast
            assert not v.alerts or all(a.rule_id for a in v.alerts)


class CoachLifecycleTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()

    def tearDown(self):
        self.tmp.cleanup()

    def test_observes_at_1hz_with_documented_fields(self):
        app, clock, wall, runs = make(self.tmp.name)
        play(app, clock, wall, 60, 90)
        rec = app.coach.rec
        self.assertTrue(28 <= len(rec.samples) <= 31, len(rec.samples))
        s = rec.samples[-1]
        self.assertEqual((s.team, s.lane, s.pos), (0, "Broadway", (0.0, -3000.0)))
        self.assertEqual(rec.hero, "Haze")
        self.assertIsNotNone(s.souls)
        smp = CoachSession.sample(app, 90.0)
        for k in ("match_time", "hero", "team", "lane", "pos", "souls", "items", "plan", "upcoming", "marks",
                  "route_stops", "move"):
            self.assertIn(k, smp)

    def test_match_id_read_every_10s_and_voted(self):
        reads = []
        app, clock, wall, runs = make(self.tmp.name, reads)
        play(app, clock, wall, 60, 120)
        self.assertTrue(5 <= len(reads) <= 7, len(reads))
        self.assertEqual(app.coach.reader.value, 100200784)

    def test_new_match_finishes_saves_history_and_resets(self):
        app, clock, wall, runs = make(self.tmp.name)
        play(app, clock, wall, 60, 400)
        app.new_match("test")
        pub = app.coach.public()
        self.assertIsNotNone(pub["latest"])
        self.assertFalse(pub["latest"]["partial"])
        self.assertEqual(pub["latest"]["match_id"], None)        # match record off-line: id not attached
        self.assertEqual(pub["latest"]["ended_by"], "test")
        self.assertEqual(len(History(self.tmp.name).load_all()), 1)
        self.assertEqual(len(pub["past"]), 1)
        self.assertIsNone(app.coach.rec)
        play(app, clock, wall, 10, 20)                            # next match records into a fresh Recorder
        self.assertLessEqual(len(app.coach.rec.samples), 11)

    def test_clock_lost_long_ends_the_match(self):
        app, clock, wall, runs = make(self.tmp.name)
        play(app, clock, wall, 60, 300)
        clock.lost = True
        for _ in range(5 * 200):                                  # 200 s lost (Esc menu, alt-tab): same match
            wall.t += 0.2
            app.view()
        self.assertIsNotNone(app.coach.rec)
        for _ in range(5 * 45):
            wall.t += 0.2
            app.view()
        self.assertIsNone(app.coach.rec)
        self.assertEqual(len(History(self.tmp.name).load_all()), 1)
        self.assertEqual(app.coach.latest["ended_by"], "clock lost")

    def test_short_trace_is_discarded(self):
        app, clock, wall, runs = make(self.tmp.name)
        play(app, clock, wall, 60, 80)
        self.assertFalse(app.coach.match_ended("test"))
        self.assertEqual(History(self.tmp.name).load_all(), [])

    def test_quit_finishes_in_a_non_daemon_thread(self):
        app, clock, wall, runs = make(self.tmp.name)
        play(app, clock, wall, 60, 300)
        runs.clear()
        app.coach.stop(finish=True, reason="quit")
        self.assertEqual(runs, [False])
        self.assertEqual(len(History(self.tmp.name).load_all()), 1)

    def test_coach_off_discards_without_saving(self):
        app, clock, wall, runs = make(self.tmp.name)
        play(app, clock, wall, 60, 300)
        app.coach.stop(finish=False)
        self.assertIsNone(app.coach.rec)
        self.assertEqual(History(self.tmp.name).load_all(), [])

    def test_errors_never_reach_the_tick(self):
        app, clock, wall, runs = make(self.tmp.name)
        app.coach.read_match_id = lambda reader: 1 / 0
        play(app, clock, wall, 60, 75)
        self.assertGreaterEqual(app.coach.problems["matchid_read"], 1)
        self.assertTrue(app.coach.rec.samples)


if __name__ == "__main__":
    unittest.main()
