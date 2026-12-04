"""OCR text -> seconds (pure, runs under WSL python3)."""
import unittest

from deadlock_timers.clock_ocr.parse import fmt_clock, parse_clock_text as p


class ParseTests(unittest.TestCase):
    def test_shapes(self):
        self.assertEqual(p("0:00"), 0)
        self.assertEqual(p("7:05"), 425)
        self.assertEqual(p("12:34"), 754)
        self.assertEqual(p("75:59"), 75 * 60 + 59)
        self.assertEqual(p("1:02:03"), 3723)

    def test_separators(self):
        for t in ("12.34", "12;34", "12,34", " 12:34 \n"):
            self.assertEqual(p(t), 754, t)

    def test_confusions(self):
        self.assertEqual(p("l2:3S"), 755)
        self.assertEqual(p("I2:O4"), 724)
        self.assertEqual(p("1B:00"), 18 * 60)
        self.assertEqual(p("O:O5"), 5)

    def test_rejects(self):
        for t in ("", None, "abc", "12:60", "1:5", "12345", "::", "12:3", "123:45",
                  "B:OO", "1:60:00", "Souls"):
            self.assertIsNone(p(t), t)

    def test_doubt(self):
        self.assertIsNone(p("12:34 12:35"))      # two different clocks
        self.assertIsNone(p("1 2:34"))           # 2:34 or 12:34?

    def test_tolerated_noise(self):
        self.assertEqual(p("12 : 34"), 754)
        self.assertEqual(p("Souls 12:34"), 754)
        self.assertEqual(p("12:34 12:34"), 754)

    def test_fmt_roundtrip(self):
        for s in (0, 9, 59, 60, 61, 599, 600, 4559):
            self.assertEqual(p(fmt_clock(s)), s)


if __name__ == "__main__":
    unittest.main()
