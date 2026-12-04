"""Synthetic read streams through ClockFusion (pure, runs under WSL python3)."""
import os
import unittest
from pathlib import Path

from deadlock_timers.clock_ocr.fusion import ClockFusion, FUSION_POLICY


class FakeWall:
    def __init__(self, t=1000.0):
        self.t = t

    def __call__(self):
        return self.t


class ListLog:
    def __init__(self):
        self.rows = []

    def record(self, component, kind, **kw):
        self.rows.append((component, kind, kw))

    def kinds(self):
        return [k for _, k, _ in self.rows]


class FusionTests(unittest.TestCase):
    def setUp(self):
        self.w, self.log = FakeWall(), ListLog()
        self.f = ClockFusion(FUSION_POLICY, self.log, wall=self.w)
        self.match0 = 300.3 - self.w.t   # true match = wall + match0 (5:00.3 now)

    def true(self):
        return self.w.t + self.match0

    def feed(self, secs, hz=2.0, read=None):
        """Advance wall time, feeding floor(true) (or read(true) override)."""
        out = []
        for _ in range(int(round(secs * hz))):
            self.w.t += 1.0 / hz
            m = int(self.true()) if read is None else read(self.true())
            out.append(self.f.observe(m, self.w.t))
        return out

    def test_starts_searching_none(self):
        self.assertIsNone(self.f.read())
        self.assertEqual(self.f.status()["state"], "searching")
        self.f.observe(None, self.w.t)
        self.assertIsNone(self.f.read())

    def test_lock_needs_distinct_seconds(self):
        # 2 frames of the SAME displayed second are one observation: no lock
        v = self.feed(1.0, read=lambda tr: 300)
        self.assertNotIn("lock", v)
        self.assertIsNone(self.f.read())
        v = self.feed(3.0)
        self.assertIn("lock", v)
        self.assertLessEqual(v.index("lock"), 4)

    def test_clean_lock_and_precision(self):
        self.feed(20)
        self.assertEqual(self.f.status()["state"], "locked")
        self.assertLess(abs(self.f.read() - self.true()), 0.3)
        self.assertEqual(self.f.status()["rejected_count"], 0)

    def test_single_misread_rejected(self):
        self.feed(5)
        self.w.t += 0.5
        self.assertEqual(self.f.observe(int(self.true()) + 120, self.w.t), "reject")
        self.assertIn("reject", self.log.kinds())
        self.feed(1)
        self.assertLess(abs(self.f.read() - self.true()), 0.6)

    def test_deterministic_one_second_misread_no_resync(self):
        # both frames of one displayed second misread the same way (reviewer E)
        self.feed(5)
        bad = int(self.true()) + 1
        self.feed(4, read=lambda tr: int(tr) + 30 if int(tr) == bad else int(tr))
        self.assertEqual(self.f.counts["resyncs"], 0)
        self.assertLess(abs(self.f.read() - self.true()), 0.6)

    def test_alternating_misreads_never_resync(self):
        self.feed(5)
        n = [0]

        def bad_every_other(tr):
            n[0] += 1
            return int(tr) + (90 if n[0] % 2 else 0)
        self.feed(10, read=bad_every_other)
        self.assertEqual(self.f.counts["resyncs"], 0)
        self.assertLess(abs(self.f.read() - self.true()), 0.6)

    def test_real_jump_resyncs_after_distinct_seconds(self):
        # Decision: desired. A genuine jump (bad manual sync, reconnect) heals in ~2 s.
        self.feed(5)
        self.match0 += 90.0
        v = self.feed(1.0)
        self.assertNotIn("resync", v)               # one second of evidence: not yet
        v = self.feed(1.5)
        self.assertIn("resync", v)
        self.assertLess(abs(self.f.read() - self.true()), 0.6)

    def test_pause_and_unpause(self):
        self.feed(5)
        frozen = int(self.true())
        for _ in range(10):
            self.w.t += 0.5
            self.f.observe(frozen, self.w.t)
        self.assertEqual(self.f.status()["state"], "paused")
        r1 = self.f.read()
        self.w.t += 2.0
        self.assertEqual(self.f.read(), r1)
        self.assertTrue(frozen <= r1 < frozen + 1)
        self.match0 = frozen + 0.2 - self.w.t
        self.feed(2.5)
        self.assertEqual(self.f.status()["state"], "locked")
        self.assertLess(abs(self.f.read() - self.true()), 0.6)

    def test_stuck_display_caps_read_before_pause(self):
        self.feed(5)
        frozen = int(self.true())
        for _ in range(4):
            self.w.t += 0.5
            self.f.observe(frozen, self.w.t)
        self.assertEqual(self.f.status()["state"], "locked")
        self.assertLess(self.f.read(), frozen + 1.0)
        self.w.t += 11
        self.assertEqual(self.f.status()["state"], "lost")
        self.assertGreater(self.f.read(), frozen + 5)

    def test_lost_then_recovery(self):
        self.feed(5)
        for _ in range(25):
            self.w.t += 0.5
            self.f.observe(None, self.w.t)
        st = self.f.status()
        self.assertEqual(st["state"], "lost")
        self.assertGreaterEqual(st["last_fix_age_s"], 10)
        self.assertLess(abs(self.f.read() - self.true()), 0.6)
        self.feed(0.5)
        self.assertEqual(self.f.status()["state"], "locked")

    def test_match_over_returns_none(self):
        # reviewer C: match ends -> menu, no clock text for minutes
        self.feed(20)
        for _ in range(100):                        # 50 s of blank ROI
            self.w.t += 0.5
            self.f.observe(None, self.w.t)
        self.assertIsNone(self.f.read())
        self.assertEqual(self.f.status()["state"], "lost")
        self.assertIn("lost_expired", self.log.kinds())
        self.match0 = 3.2 - self.w.t                # next match at 0:03
        self.feed(3)
        self.assertEqual(self.f.status()["state"], "locked")
        self.assertLess(abs(self.f.read() - self.true()), 0.6)

    def test_new_match_while_locked_resyncs_without_rollover(self):
        self.match0 = 2100.3 - self.w.t             # 35:00 into a match
        self.feed(10)
        self.match0 = 2.1 - self.w.t                # suddenly a new match at 0:02
        self.feed(3)
        self.assertLess(abs(self.f.read() - self.true()), 0.6)

    def test_countdown_is_unsupported(self):
        # reviewer B / sample_6: Street Brawl round timer counts DOWN
        v = self.feed(4, read=lambda tr: 171 - int(tr - 300.3))
        self.assertIn("unsupported", v)
        st = self.f.status()
        self.assertEqual(st["state"], "unsupported")
        self.assertEqual(st["unsupported"], "countdown")
        self.assertIsNone(self.f.read())
        self.assertIn("unsupported_mode", self.log.kinds())
        self.feed(10, read=lambda tr: 171 - int(tr - 300.3))
        self.assertIsNone(self.f.read())
        self.feed(3)                                # a normal, rising clock again
        self.assertEqual(self.f.status()["state"], "locked")

    def test_mode_hint(self):
        self.feed(5)
        self.f.mark_unsupported("red_pill")
        self.assertIsNone(self.f.read())
        self.assertEqual(self.f.status()["state"], "unsupported")
        self.f.mark_unsupported(None)
        self.feed(3)
        self.assertEqual(self.f.status()["state"], "locked")

    def test_manual_wins_and_needs_more_to_override(self):
        self.f.set(100.0)
        self.assertEqual(self.f.status()["state"], "manual")
        self.assertAlmostEqual(self.f.read(), 100.0)
        v = self.feed(2.0)
        self.assertNotIn("resync", v)
        st = self.f.status()
        self.assertEqual(st["state"], "manual")
        self.assertTrue(st["override_pending"])
        self.feed(3.0)
        self.assertEqual(self.f.status()["state"], "locked")
        self.assertFalse(self.f.status()["override_pending"])
        self.f.start()
        self.assertAlmostEqual(self.f.read(), 0.0)
        self.f.nudge(5)
        self.assertAlmostEqual(self.f.read(), 5.0)

    def test_manual_never_expires(self):
        self.f.set(100.0)
        self.w.t += 600
        self.assertAlmostEqual(self.f.read(), 700.0)
        self.assertEqual(self.f.status()["state"], "manual")

    def test_manual_then_agreeing_ocr_locks(self):
        self.f.set(self.true())
        self.feed(0.5)
        self.assertEqual(self.f.status()["state"], "locked")

    def test_nudge_before_anything_is_noop(self):
        self.f.nudge(5)
        self.assertIsNone(self.f.read())

    def test_monotonic_on_clean_stream(self):
        self.feed(3.0)
        last = self.f.read()
        for _ in range(400):
            self.w.t += 0.13
            if int(self.w.t * 100) % 50 < 13:
                self.f.observe(int(self.true()), self.w.t)
            r = self.f.read()
            self.assertGreaterEqual(r, last)
            last = r

    def test_none_reads_dont_break_lock(self):
        self.feed(3)
        for _ in range(6):
            self.w.t += 0.5
            self.assertEqual(self.f.observe(None, self.w.t), "none")
        self.assertEqual(self.f.status()["state"], "locked")
        self.assertEqual(self.f.status()["none"], 6)

    def test_status_keys(self):
        st = self.f.status()
        for k in ("state", "last_fix_age_s", "rejected_count", "offset_err_s",
                  "override_pending", "validated", "unsupported"):
            self.assertIn(k, st)


def minutes_5_as_6(tr):
    """Real HUD behaviour (sample_2, 49/49 crops): minutes '5' read as '6'."""
    mi, se = divmod(int(tr), 60)
    return (6 if mi == 5 else mi) * 60 + se


class DigitConfusionTests(unittest.TestCase):
    def setUp(self):
        self.w = FakeWall()
        self.f = ClockFusion(FUSION_POLICY, ListLog(), wall=self.w)

    def run_stream(self, true0, secs, read, worst_after=None):
        """-> (end true time, worst |error| of read() after true >= worst_after)"""
        worst = 0.0
        for i in range(int(secs * 2)):
            self.w.t += 0.5
            tr = true0 + (i + 1) * 0.5
            self.f.observe(read(tr), self.w.t)
            out = self.f.read()
            if worst_after is not None and tr >= worst_after and out is not None:
                worst = max(worst, abs(out - tr))
        return true0 + secs, worst

    def test_validated_lock_survives_minutes_digit_misread(self):
        # locked since 3:50 (rolled over 4:00 -> validated), then 5:xx reads as 6:xx
        t, _ = self.run_stream(230.2, 75, lambda tr: int(tr))
        self.assertTrue(self.f.status()["validated"])
        t, worst = self.run_stream(t, 65, minutes_5_as_6, worst_after=t)
        self.assertEqual(self.f.counts["resyncs"], 0)
        self.assertLess(worst, 1.5)

    def test_misread_first_lock_heals_after_rollover(self):
        # reviewer D / sample_2: misread from the very first frame at 5:10
        t, _ = self.run_stream(310.2, 50, minutes_5_as_6)   # wrong by +60: unavoidable
        _, worst = self.run_stream(t, 60, minutes_5_as_6, worst_after=360 + 7)
        self.assertLess(worst, 1.0, "must recover within ~7 s of the 6:00 rollover")

    def test_wrong_first_two_reads_then_correct(self):
        # reviewer A: only the first second is misread
        reads = iter([387, 387] + [None] * 0)

        def rd(tr):
            try:
                return next(reads)
            except StopIteration:
                return int(tr)
        _, worst = self.run_stream(327.2, 30, rd, worst_after=327.2 + 4)
        self.assertLess(worst, 1.0)

    def test_real_60s_jump_resyncs_after_rollover(self):
        t, _ = self.run_stream(290.2, 10, lambda tr: int(tr))
        t2, _ = self.run_stream(t + 60, 70, lambda tr: int(tr))
        self.assertEqual(self.f.counts["resyncs"], 1)
        self.assertLess(abs(self.f.read() - t2), 0.6)


@unittest.skipUnless(os.name == "nt", "real-sample regressions need Windows OCR")
class RealSampleRegression(unittest.TestCase):
    """py.exe -m unittest tests.test_clock_fusion  (Windows only)"""
    ROOT = Path(__file__).resolve().parent.parent / "data" / "ocr_samples"

    def crop(self, i):
        from PIL import Image
        from deadlock_timers.clock_ocr import capture
        im = Image.open(self.ROOT / f"sample_{i}.jpg").convert("RGB")
        return im.crop(capture.resolve_region(None, size=im.size))

    def test_sample2_minutes_misread_recovers(self):
        from deadlock_timers.clock_ocr.source import ocr_read
        from deadlock_timers.clock_ocr.winocr import WinOcr
        ocr = WinOcr()
        try:
            got, _ = ocr_read(ocr, self.crop(2))
        finally:
            ocr.close()
        self.assertIn(got, (327, 387))           # 5:27 (or the known 6:27 misread)
        mis = 60 if got == 387 else 0
        f, w = ClockFusion(FUSION_POLICY, ListLog(), wall=FakeWall(0.0)), None
        w = f.wall
        worst = 0.0
        for i in range(2 * 110):                 # 5:27.2 .. 7:17
            w.t += 0.5
            tr = 327.2 + w.t
            f.observe(int(tr) + (mis if 300 <= tr < 360 else 0), w.t)
            if tr >= 367:
                worst = max(worst, abs(f.read() - tr))
        self.assertLess(worst, 1.0)

    def test_sample6_street_brawl_red_pill(self):
        from deadlock_timers.clock_ocr import capture
        self.assertTrue(capture.unsupported_hint(self.crop(6)))
        for i in (1, 2, 3, 4, 5):
            self.assertFalse(capture.unsupported_hint(self.crop(i)), f"sample_{i}")


if __name__ == "__main__":
    unittest.main()
