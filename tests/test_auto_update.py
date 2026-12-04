"""Auto-update: a found release installs itself between matches, never mid-match (overlay.AUTO_UPDATE)."""
import unittest
from unittest import mock

try:
    from deadlock_timers import overlay as O
except ImportError as e:                 # no tkinter (WSL without python3-tk): the overlay can't load here
    raise unittest.SkipTest(f"overlay not importable: {e}")


class _Log:
    def __init__(self):
        self.rows = []

    def record(self, c, k, /, **d):
        self.rows.append((c, k, d))


class AutoUpdateTests(unittest.TestCase):
    def ov(self, available=True):
        o = O.Overlay.__new__(O.Overlay)
        o.update = {"available": available, "version": "abc12345"}
        o.log, o.restarts = _Log(), []
        o.restart_to_update = lambda open_control=True: o.restarts.append(open_control)
        return o

    def run_at(self, o, t, clock):
        with mock.patch("time.monotonic", return_value=t):
            return o._auto_update(clock)

    def test_never_mid_match(self):
        o = self.ov()
        for t in range(0, 600, 5):
            self.assertFalse(self.run_at(o, t, 300.0 + t))     # a live match clock
        self.assertEqual(o.restarts, [])

    def test_installs_itself_between_matches_without_opening_anything(self):
        o = self.ov()
        self.assertFalse(self.run_at(o, 0, None))
        self.assertFalse(self.run_at(o, O.AUTO_UPDATE["idle_s"] - 1, None))
        self.assertTrue(self.run_at(o, O.AUTO_UPDATE["idle_s"] + 1, None))
        self.assertEqual(o.restarts, [False])                   # no control-center window pops up
        self.assertTrue(any(k == "auto_update" for _c, k, _d in o.log.rows))

    def test_a_match_starting_resets_the_wait(self):
        o = self.ov()
        self.run_at(o, 0, None)
        self.run_at(o, 20, 15.0)                                # match clock appeared
        self.assertFalse(self.run_at(o, 40, None))              # idle again only 0 s
        self.assertFalse(self.run_at(o, 40 + O.AUTO_UPDATE["idle_s"] - 1, None))
        self.assertTrue(self.run_at(o, 40 + O.AUTO_UPDATE["idle_s"] + 1, None))

    def test_nothing_without_an_update(self):
        o = self.ov(available=False)
        for t in range(0, 600, 30):
            self.assertFalse(self.run_at(o, t, None))
        self.assertEqual(o.restarts, [])


if __name__ == "__main__":
    unittest.main()
