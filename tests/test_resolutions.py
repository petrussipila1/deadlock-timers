"""Screen geometry on other PCs: resolutions, ultrawide HUD modes, second monitors.

Pure parts run everywhere (WSL); the image fixtures (real 1080p screenshots re-laid-out
like Deadlock's own HUD would draw them, tools/res_bench.py) need Windows Python + Pillow.
"""
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from deadlock_timers import config as C  # noqa: E402
from deadlock_timers.clock_ocr import capture  # noqa: E402
from deadlock_timers.detect import geometry as G  # noqa: E402
from deadlock_timers.detect.items import item_slot_boxes  # noqa: E402
from deadlock_timers.detect.souls import souls_box  # noqa: E402
from deadlock_timers.placement import (CARD_BOX, aspect_name, card_layout, fit_scale,  # noqa: E402
                                       hud_obstacles, overlaps)

try:
    import PIL  # noqa: F401
    HAVE_PIL = True
except ImportError:
    HAVE_PIL = False

# (W, H, inset) incl. 16:10 / 4:3 and both ultrawide HUD modes
SCREENS = [(1920, 1080, True), (1600, 900, True), (2560, 1440, True), (3840, 2160, True), (1280, 720, True),
           (2560, 1080, True), (2560, 1080, False), (3440, 1440, True), (3440, 1440, False),
           (5120, 1440, True), (1920, 1200, True), (2560, 1600, True), (1440, 1080, True)]
TALL_CARD = 520          # ref px: a busy mid-laning card (objectives + timers + boxes + matchup)


class HudFrame(unittest.TestCase):
    def test_16x9_is_full_width(self):
        for W, H in ((1920, 1080), (2560, 1440), (3840, 2160), (1600, 900)):
            self.assertEqual(G.hud_frame(W, H, True), (0.0, float(W)))

    def test_21x9_inset_centres_a_16x9_frame(self):
        x0, w = G.hud_frame(2560, 1080, True)
        self.assertEqual((x0, w), (320.0, 1920.0))
        x0, w = G.hud_frame(3440, 1440, True)
        self.assertAlmostEqual(w, 2560.0)
        self.assertAlmostEqual(x0, 440.0)

    def test_21x9_corners_is_full_width(self):
        self.assertEqual(G.hud_frame(3440, 1440, False), (0.0, 3440.0))

    def test_16x10_and_4x3_not_wide(self):
        for W, H in ((1920, 1200), (2560, 1600), (1440, 1080)):
            self.assertFalse(G.is_wide(W, H))
            self.assertEqual(G.hud_frame(W, H, True), (0.0, float(W)))

    def test_minimap_sits_bottom_right_of_the_frame(self):
        for W, H, inset in SCREENS:
            x0, fw = G.hud_frame(W, H, inset)
            cx, cy, L = G.minimap_square(fw, H)
            s = H / 1080
            self.assertAlmostEqual(x0 + cx, x0 + fw - 220 * s, places=6)
            self.assertAlmostEqual(cy, H - 228 * s, places=6)
            self.assertAlmostEqual(L, 378 * s, places=6)
            mb = G.minimap_box(fw, H)
            self.assertLessEqual(mb[2], fw + 1)
            self.assertLessEqual(mb[3], H + 1)

    def test_lower_left_reads_stay_in_the_frame_corner(self):
        for W, H, inset in SCREENS:
            x0, fw = G.hud_frame(W, H, inset)
            sb = souls_box(fw, H)
            self.assertGreaterEqual(sb[0], 0)
            self.assertLessEqual(sb[3], H)
            for b in item_slot_boxes(fw, H):
                self.assertGreaterEqual(b[0], 0)
                self.assertLessEqual(b[3], H + 0.5)
                self.assertLess(b[2], fw / 2)


class ClockRoi(unittest.TestCase):
    def test_centred_and_scaled_on_the_game_window(self):
        for W, H, _ in SCREENS:
            for l, t in ((0, 0), (1920, 0), (-2560, 120)):          # second monitors, any side
                x0, y0, x1, y1 = capture.clock_roi((l, t, W, H))
                s = H / 1080
                self.assertAlmostEqual((x0 + x1) / 2, l + W / 2, delta=1)
                self.assertAlmostEqual(y0, t + 4 * s, delta=1)
                self.assertAlmostEqual(x1 - x0, 120 * s, delta=1.5)

    def test_resolve_region_uses_given_size(self):
        self.assertEqual(capture.resolve_region(None, size=(2560, 1440)), capture.clock_roi((0, 0, 2560, 1440)))


class CardPlacement(unittest.TestCase):
    def body(self, lay, rect):
        h = min(lay["max_h"], TALL_CARD * lay["s"])
        return (lay["x"], lay["y"], lay["x"] + CARD_BOX["width"] * lay["s"], lay["y"] + h)

    def test_never_covers_the_top_bar_or_lower_left_hud(self):
        for W, H, inset in SCREENS:
            for l, t in ((0, 0), (-W, 0), (1920, 200)):
                rect = (l, t, W, H)
                lay = card_layout(rect, 6, 24, inset)
                body = self.body(lay, rect)
                for name, ob in hud_obstacles(rect, inset).items():
                    self.assertFalse(overlaps(body, ob), f"{W}x{H} inset={inset} at {l},{t}: covers {name}")
                self.assertGreaterEqual(body[0], l)
                self.assertGreaterEqual(body[1], t)
                self.assertLessEqual(body[3], t + H)

    def test_mode_by_aspect(self):
        self.assertEqual(card_layout((0, 0, 1920, 1080))["mode"], "beside")
        self.assertEqual(card_layout((0, 0, 3840, 2160))["mode"], "beside")
        self.assertEqual(card_layout((0, 0, 2560, 1080), clamp=True)["mode"], "beside")
        self.assertEqual(card_layout((0, 0, 1920, 1200))["mode"], "below")       # 16:10: top bar reaches x~260
        self.assertEqual(card_layout((0, 0, 1440, 1080))["mode"], "below")

    def test_1080p_matches_the_calibrated_spot(self):
        lay = card_layout((0, 0, 1920, 1080), 6, 24)
        self.assertEqual((lay["x"], lay["y"], lay["s"]), (6, 24, 1.0))

    def test_scales_with_the_game_not_the_monitor(self):
        lay = card_layout((100, 50, 2560, 1440), 6, 24)
        self.assertEqual((lay["x"], lay["y"]), (108, 82))
        self.assertAlmostEqual(lay["s"], 4 / 3)

    def test_ultrawide_inset_follows_the_hud(self):
        inset = card_layout((0, 0, 3440, 1440), 6, 24, clamp=True)
        corners = card_layout((0, 0, 3440, 1440), 6, 24, clamp=False)
        self.assertEqual(inset["x"], 440 + 8)
        self.assertEqual(corners["x"], 8)
        self.assertEqual(inset["frame"], (440, 0, 2560, 1440))

    def test_small_window_keeps_card_legible(self):
        self.assertEqual(card_layout((0, 0, 1280, 720))["s"], 0.75)

    def test_fit_scale(self):
        lay = card_layout((0, 0, 1920, 1080))
        self.assertIsNone(fit_scale(lay, 400))
        s = fit_scale(lay, lay["max_h"] * 1.1)
        self.assertAlmostEqual(s, 1 / 1.1, places=3)
        self.assertEqual(fit_scale(lay, lay["max_h"] * 3), 0.8)

    def test_aspect_names(self):
        self.assertEqual(aspect_name(2560, 1440), "16:9")
        self.assertEqual(aspect_name(1920, 1200), "16:10")
        self.assertEqual(aspect_name(3440, 1440), "21:9")
        self.assertEqual(aspect_name(5120, 1440), "32:9")


class GameInstall(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self._orig = C._steam_installs
        C._steam_installs = lambda: [self.root / "Steam"]
        C.set_game_dir(None)

    def tearDown(self):
        C._steam_installs = self._orig
        C.set_game_dir(None)
        self.tmp.cleanup()

    def convars(self, acct, text, mtime):
        f = self.root / "Steam" / "userdata" / acct / C.APP_ID / "local" / "cfg" / "user_convars_0_slot0.vcfg"
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text('"config"\n{\n\t"convars"\n\t{\n' + text + "\t}\n}\n")
        os.utime(f, (mtime, mtime))

    def test_hud_inset_from_the_account_that_played_last(self):
        self.convars("111", '\t\t"citadel_21x9_clamp_hud"\t\t"false"\n', 1000)
        self.convars("222", '\t\t"citadel_21x9_clamp_hud"\t\t"true"\n', 2000)
        self.assertIs(C.hud_inset_21x9(), True)
        self.convars("111", '\t\t"citadel_21x9_clamp_hud"\t\t"false"\n', 3000)
        self.assertIs(C.hud_inset_21x9(), False)

    def test_hud_inset_unknown_and_overrides(self):
        self.assertIsNone(C.hud_inset_21x9())
        self.assertIs(C.hud_inset_21x9("on"), True)
        self.assertIs(C.hud_inset_21x9("off"), False)

    def test_install_in_another_library_and_override(self):
        lib = self.root / "Games"
        game = lib / "steamapps" / "common" / "Deadlock" / "game" / "citadel"
        (game / "cfg").mkdir(parents=True)
        (game / "steam.inf").write_text("ClientVersion=7001\n")
        (game / "cfg" / "video.txt").write_text('"setting.fullscreen" "0"\n"setting.nowindowborder" "1"\n')
        if os.name != "nt":                  # no running game to fall back on in WSL
            self.assertIsNotNone(C.game_install_problem())
        vdf = self.root / "Steam" / "steamapps" / "libraryfolders.vdf"
        vdf.parent.mkdir(parents=True)
        vdf.write_text('"libraryfolders"\n{\n "1"\n {\n  "path"  "%s"\n }\n}\n' % str(lib).replace("\\", "\\\\"))
        self.assertEqual(C._deadlock_dir(), game)
        self.assertEqual(C.installed_client_version(), 7001)
        self.assertEqual(C.video_mode(), "borderless")
        self.assertIsNone(C.game_install_problem())
        vdf.unlink()
        C.set_game_dir(str(lib / "steamapps" / "common" / "Deadlock"))     # user points at the folder
        self.assertEqual(C._deadlock_dir(), game)

    def test_config_defaults_for_new_keys(self):
        cfg = C.Config(path=self.root / "cfg.json")
        self.assertIs(cfg["onboarded"], False)
        self.assertEqual(cfg["hud_inset_21x9"], "auto")
        (self.root / "bad.json").write_text('{"hud_inset_21x9": "maybe"}')
        bad = C.Config(path=self.root / "bad.json")
        self.assertEqual(bad["hud_inset_21x9"], "auto")
        self.assertTrue(bad.problems)


class OtherPCs(unittest.TestCase):
    def test_souls_parse_rejects_glued_noise(self):
        from deadlock_timers.detect.souls import parse_souls
        self.assertIsNone(parse_souls("4'4(69"))           # green counter through the cream filter
        self.assertEqual(parse_souls("4,469 SOULS"), 4469)
        self.assertEqual(parse_souls("600SOULS"), 600)
        self.assertEqual(parse_souls("7 815"), 7815)          # other locales group with a space

    def test_english_voice_detection(self):
        from deadlock_timers.notify import _is_english_lcid
        self.assertTrue(_is_english_lcid("409"))
        self.assertTrue(_is_english_lcid("809;409"))
        self.assertFalse(_is_english_lcid("40b"))            # Finnish
        self.assertFalse(_is_english_lcid("407"))            # German
        self.assertFalse(_is_english_lcid(None))

    def test_game_exe_check(self):
        from deadlock_timers.gamewin import is_game_exe
        self.assertTrue(is_game_exe(r"D:\SteamLibrary\steamapps\common\Deadlock\game\bin\win64\deadlock.exe"))
        self.assertFalse(is_game_exe(r"C:\Windows\explorer.exe"))     # a folder named Deadlock
        self.assertTrue(is_game_exe(""))                                 # unreadable: trust the title


@unittest.skipUnless(HAVE_PIL and sys.platform == "win32", "Windows Python + Pillow (real screenshots, Windows OCR)")
class RealScreenshotsRelaid(unittest.TestCase):
    """The detector + clock OCR on the real screenshots at other resolutions / HUD modes
    give the same answers as at native 1080p."""

    @classmethod
    def setUpClass(cls):
        sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
        import res_bench
        from PIL import Image
        from deadlock_timers.clock_ocr.winocr import WinOcr
        cls.rb, cls.Image = res_bench, Image
        cls.ocr = WinOcr()
        cls.base = Image.open(res_bench.SAMPLES / "sample_1.jpg").convert("RGB")
        cls.truth = res_bench.run_detector(cls.base, res_bench.CLOCKS["sample_1.jpg"], True, 40, cls.ocr)

    @classmethod
    def tearDownClass(cls):
        cls.ocr.close()

    def test_clock_reads_at_every_resolution(self):
        """The ROI must always contain the clock token; single-frame OCR may slip a digit
        (the live clock needs several agreeing frames), so >= 3 of 4 exact per screen."""
        from deadlock_timers.clock_ocr import capture
        for name, W, H, inset in self.rb.RESOLUTIONS:
            exact = 0
            for f in ("sample_1.jpg", "sample_2.jpg", "sample_3.jpg", "sample_5.jpg"):
                full = self.rb.relayout(self.Image.open(self.rb.SAMPLES / f), W, H, inset)
                self.assertIsNotNone(capture.locate(self.rb.clock_crop(full)), f"{f} @ {name}: no clock in ROI")
                exact += self.rb.read_clock(self.ocr, full) == self.rb.CLOCKS[f]
            self.assertGreaterEqual(exact, 3, name)

    def test_clock_on_real_16x10(self):
        s4 = self.Image.open(self.rb.SAMPLES / "sample_4.jpg").convert("RGB")
        self.assertEqual(self.rb.read_clock(self.ocr, s4), self.rb.CLOCKS["sample_4.jpg"])

    def test_detector_same_answers_at_every_resolution(self):
        want = [s["hero"] for s in self.truth["slots"]]
        self.assertGreaterEqual(sum(1 for h in want if h), 4)          # scoreboard-open JPEG: 4 sure at 1080p
        for name, W, H, inset in self.rb.RESOLUTIONS[1:]:
            st = self.rb.run_detector(self.rb.relayout(self.base, W, H, inset), self.rb.CLOCKS["sample_1.jpg"],
                                      inset, 40, self.ocr)
            got = [s["hero"] for s in st["slots"]]
            wrong = [(w, g) for w, g in zip(want, got) if g is not None and g != w]
            self.assertEqual(wrong, [], name)
            self.assertGreaterEqual(sum(g == w for w, g in zip(want, got) if w), sum(1 for h in want if h) - 2, name)
            self.assertEqual(st["team"], self.truth["team"], name)
            self.assertEqual(st["my_hero"], self.truth["my_hero"], name)
            for i, (b, g) in enumerate(zip(self.truth["item_slots"], st["item_slots"])):
                if b:                                   # every item read at 1080p is still read the same
                    self.assertEqual(g, b, f"{name} item slot {i}")

    def test_ultrawide_hud_mode_is_honoured(self):
        """Corner-pinned 3440x1440 pixels: read as corners -> marker + lane found; read as
        inset the minimap box lands on the scene -> no marker (the setting really matters)."""
        cal = Path(os.environ.get("LOCALAPPDATA", "")) / "deadlock-timers" / "calib" / "20261128-190205_detect.png"
        if not cal.exists():
            self.skipTest("calib fixture not on this PC")
        im = self.Image.open(cal).convert("RGB")
        full = self.rb.relayout(im, 3440, 1440, inset=False)
        ok = self.rb.run_detector(full, 119, False, 40, self.ocr)
        self.assertIsNotNone(ok["marker"])
        self.assertEqual(ok["lane"], "Greenwich")
        self.assertEqual(ok["my_souls"], 372)
        bad = self.rb.run_detector(full, 119, True, 5, self.ocr)
        self.assertIsNone(bad["marker"])


if __name__ == "__main__":
    unittest.main()
