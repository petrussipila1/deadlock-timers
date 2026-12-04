"""Card attention policy (attention.py): unit rules + a replayed 0:00-35:00 match whose per-minute
card line counts are pinned (player feedback: "no useless info competing for attention when it's not useful")."""
import copy
import unittest
from types import SimpleNamespace as NS

from deadlock_timers import attention as A
from deadlock_timers.app import App, Setup, View
from deadlock_timers.clock import ManualClock
from deadlock_timers.intel import Intel, ItemPick, Matchup
from deadlock_timers.navgrid import load_grid
from deadlock_timers.routes import load_gamedata
from deadlock_timers.rules import POLICY

GD = load_gamedata()
GRID = load_grid()


class FakeWall:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


class StubIntel:
    def hero_id(self, name):
        return {"haze": 1, "abrams": 2, "seven": 3}.get(name.lower())

    def analyze(self, hid, eids):
        return Intel("Haze", [Matchup(2, "Abrams", 0.51, 1000)],
                     [ItemPick(9, "Return Fire", 2, 1600, 0.018, 9000, 0.53, 0.012, 0.024, 0.05)])

    def analyze_async(self, hid, eids, cb):
        cb(self.analyze(hid, eids))


class StubStrategist:
    """Emits a buy move 5:00-5:30 and an urn move 9:20-9:50 (like strategy.Strategist would)."""

    def briefing(self, ctx):
        return None

    def reset(self):
        pass

    def next_move(self, st):
        t = st.match_time
        if 300 <= t < 330:
            return NS(text="Buy Mystic Burst now", kind="buy")
        if 560 <= t < 590:
            return NS(text="Rotate to Urn York — spawns 10:00", kind="urn")
        return None


def fake_plan(souls):
    """A rush-mode build plan like buildplan.plan returns (what _build_card_lines reads)."""
    step = NS(item="Mystic Burst", price=1250, now=souls >= 1250)
    return NS(ok=True, target={"cat": "spirit", "threshold": 4800}, buy_now=["Mystic Burst"] if souls >= 1250 else [],
              eta_souls=max(0, 1250 - souls), steps=[step], next_buys=[], mode="rush")


def make(team=0, lane="York"):
    wall = FakeWall()
    clock = ManualClock(wall=wall)
    app = App(clock, copy.deepcopy(POLICY), GD, grid=GRID, intel=StubIntel(), wall=wall)
    app.apply_setup(Setup("Haze", team, lane, ["Abrams"]))
    return app, clock, wall


def replay(app, clock, wall, until_s=35 * 60, shop=None, numlock_off=False):
    """5 Hz replay with a scripted player. -> {minute: max card lines in that minute} for (full, card)."""
    script = {125: "kill:small", 185: "box:took", 190: "box:took", 560: "kill:medium", 700: "kill:rift",
              900: "kill:mid", 1300: "kill:mid", 1400: "box:took"}
    app.strategist = StubStrategist()
    team = NS(team_counters=[NS(name="Return Fire"), NS(name="Debuff Remover")])
    app.team_intel = team
    full, card = {}, {}
    replay.avg = {"full": {}, "card": {}}
    clock.start()
    t = 0.0
    while t <= until_s:
        wall.t += 0.2
        t = clock.read()
        for k in [k for k in sorted(script) if t >= k]:
            app.handle(script.pop(k))
        souls = int(200 + 40 * t / 6)                     # ~400 souls/min
        app.build_plan = fake_plan(souls % 2500)          # affordability flips as he spends
        app._det = {"my_souls": souls % 2500, "shop": shop(t) if shop else {}}
        if numlock_off:
            app.health["numlock"] = "NUMLOCK OFF - numpad keys inactive"
        v = app.view()
        m = int(t // 60)
        full[m] = max(full.get(m, 0), A.card_lines(v))
        card[m] = max(card.get(m, 0), v.card.card_lines)
        for k, n in (("full", A.card_lines(v)), ("card", v.card.card_lines)):
            replay.avg[k].setdefault(m, []).append(n)
    return full, card


class PolicyUnitTests(unittest.TestCase):
    def _v(self, **kw):
        base = dict(header="", health=[], toast=[], rows=[], route=[], intel=[], map={}, hidden=False, alerts=[],
                    items=[], clock="5:00", source="locked", toast_kinds=[])
        base.update(kw)
        return View(**base)

    def test_rows_outside_horizon_are_hidden_pinned_fold_into_one_line(self):
        items = [{"label": "Small camp", "time": "0:40", "level": "normal", "remaining": 40, "rule": "small",
                  "unverified": False},
                 {"label": "Large camp", "time": "4:00", "level": "normal", "remaining": 240, "rule": "large",
                  "unverified": False},
                 {"label": "Bridge buffs", "time": "2:10", "level": "normal", "remaining": 130, "rule": "powerup",
                  "pinned": True, "unverified": True},
                 {"label": "Urn York", "time": "8:00", "level": "normal", "remaining": 480, "rule": "urn",
                  "pinned": True, "unverified": False}]
        out = A.card_view(self._v(items=items), A.Facts(now=300, wall=1), A.new_memory())
        labels = [i["label"] for i in out.items]
        self.assertEqual(labels, ["Small camp", "Next"])
        self.assertEqual([c[1] for c in out.items[1]["compact"]], ["Bridge buffs"])     # Urn 8 min out: gone

    def test_mid_up_only_fresh(self):
        up = [{"label": "Mid Boss", "time": "UP", "level": "now", "rule": "mid", "pinned": True, "unverified": False}]
        self.assertEqual(A.card_view(self._v(items=up), A.Facts(now=300), A.new_memory()).items, [])
        out = A.card_view(self._v(items=up), A.Facts(now=1220, mid_respawned_at=1200), A.new_memory())
        self.assertEqual(out.items[0]["level"], "now")

    def test_single_accent_most_urgent_row(self):
        items = [{"label": "Urn", "time": "0:25", "level": "warn", "remaining": 25, "rule": "urn", "unverified": False},
                 {"label": "Small camp", "time": "0:12", "level": "warn", "remaining": 12, "rule": "small",
                  "unverified": False},
                 {"label": "Boxes + snacks", "time": "0:00", "level": "now", "remaining": -0.5,
                  "rule": "boxes", "unverified": False}]
        out = A.card_view(self._v(items=items, move="Rotate"), A.Facts(now=600, move_kind="urn"), A.new_memory())
        self.assertEqual(out.accent, ("row", 1))
        self.assertEqual([i["level"] for i in out.items], ["normal", "warn", "normal"])
        # an alert pop-up outranks every row
        out = A.card_view(self._v(items=items, toast=["Urn in 30s"], toast_kinds=["alert"]), A.Facts(now=600),
                          A.new_memory())
        self.assertEqual(out.accent, ("toast", 0))
        self.assertFalse(any(i["level"] in ("warn", "now") for i in out.items))

    def test_build_only_in_shop_and_nudge_once_per_change(self):
        v = self._v(build=["Spirit 4.8k spike · buy Mystic Burst"])
        mem = A.new_memory()
        aff = (("spirit", 4800, ("Mystic Burst",)), "Mystic Burst")
        out = A.card_view(v, A.Facts(now=300, wall=10, afford=aff), mem)
        self.assertEqual(out.build, [])
        self.assertIn("Can afford Mystic Burst", out.nudge)
        self.assertEqual(A.card_view(v, A.Facts(now=315, wall=25, afford=aff), mem).nudge != "", True)
        self.assertEqual(A.card_view(v, A.Facts(now=331, wall=31, afford=aff), mem).nudge, "")   # > 20 s
        self.assertEqual(A.card_view(v, A.Facts(now=400, wall=100, afford=aff), mem).nudge, "")  # same change
        aff2 = (("spirit", 4800, ("Extra Spirit",)), "Extra Spirit")
        self.assertIn("Extra Spirit", A.card_view(v, A.Facts(now=401, wall=101, afford=aff2), mem).nudge)
        shop = A.card_view(v, A.Facts(now=402, wall=102, afford=aff2, shop_open=True, shop_lines=["1 · X"]), mem)
        self.assertEqual(shop.build, ["Spirit 4.8k spike · buy Mystic Burst", "1 · X"])
        self.assertEqual(shop.nudge, "")

    def test_move_only_time_bound(self):
        v = self._v(move="Buy Mystic Burst now")
        self.assertEqual(A.card_view(v, A.Facts(now=300, move_kind="buy"), A.new_memory()).move, "")
        self.assertTrue(A.card_view(v, A.Facts(now=300, move_kind="urn"), A.new_memory()).move)

    def test_matchup_first_90s_then_on_change(self):
        it = StubIntel().analyze(1, [2])
        v = self._v(intel_obj=it, intel=it.lines())
        mem = A.new_memory()
        sig = A.intel_signature(it)
        self.assertIsNotNone(A.card_view(v, A.Facts(now=60, intel_sig=sig), mem).intel_obj)
        self.assertIsNotNone(A.card_view(v, A.Facts(now=149, intel_sig=sig), mem).intel_obj)
        self.assertIsNone(A.card_view(v, A.Facts(now=151, intel_sig=sig), mem).intel_obj)
        sig2 = (sig[0], ("Debuff Remover",), ())
        self.assertIsNotNone(A.card_view(v, A.Facts(now=900, intel_sig=sig2), mem).intel_obj)
        self.assertIsNone(A.card_view(v, A.Facts(now=961, intel_sig=sig2), mem).intel_obj)

    def test_numlock_never_on_card_by_default(self):
        v = self._v(health=["NUMLOCK OFF"])
        f = dict(health_keys=("numlock",), numlock_off=True, key_attempt_wall=0)
        for now, wall in ((None, 0), (600, 1), (620, 5)):
            self.assertFalse(A.card_view(v, A.Facts(now=now, wall=wall, **f), A.new_memory()).health)

    def test_numlock_only_when_it_matters(self):
        """Opt-in policy (numlock_on_card=True) keeps the old, timed behaviour."""
        A_pol = dict(A.ATTENTION_POLICY, numlock_on_card=True)
        _cv = A.card_view
        card_view = lambda v, f, m: _cv(v, f, m, A_pol)
        v = self._v(health=["NUMLOCK OFF"])
        mem = A.new_memory()
        f = dict(health_keys=("numlock",), numlock_off=True)
        self.assertTrue(card_view(v, A.Facts(now=None, wall=0, **f), mem).health)      # pre-game
        self.assertTrue(card_view(v, A.Facts(now=600, wall=5, **f), mem).health)       # just went off
        self.assertFalse(card_view(v, A.Facts(now=620, wall=30, **f), mem).health)     # no nagging
        self.assertTrue(card_view(v, A.Facts(now=625, wall=35, key_attempt_wall=33, **f), mem).health)
        other = A.card_view(self._v(health=["ROUTE FAILED"]), A.Facts(now=620, wall=30, health_keys=("route",)), mem)
        self.assertTrue(other.health)                                                     # real problems: always

    def test_empty_card_is_compact_clock(self):
        out = A.card_view(self._v(), A.Facts(now=1100), A.new_memory())
        self.assertTrue(out.compact)
        self.assertEqual(A.card_lines(out), 1)


class MatchReplayTests(unittest.TestCase):
    def test_lines_per_minute_curve(self):
        """0:00-35:00 replay. Before = the full view the card used to render; after = attention policy."""
        app, clock, wall = make()
        full, card = replay(app, clock, wall)
        mins = sorted(card)
        avg = {k: {m: sum(x) / len(x) for m, x in d.items()} for k, d in replay.avg.items()}
        print("\npeak lines/min  before:", [full[m] for m in mins])
        print("peak lines/min  after: ", [card[m] for m in mins])
        print("mean lines/min  before:", [round(avg["full"][m], 1) for m in mins])
        print("mean lines/min  after: ", [round(avg["card"][m], 1) for m in mins])
        avg_before = sum(full.values()) / len(full)
        avg_after = sum(card.values()) / len(card)
        print(f"mean before {avg_before:.1f}  after {avg_after:.1f}  peak after {max(card.values())}")
        # +1 vs the first budget: the player asked for the "Next: <item>" line to stay on the card
        self.assertLessEqual(max(card.values()), 9, card)          # never a wall of text
        self.assertLessEqual(avg_after, 5.0, card)                 # mostly the clock + what's due + next item
        self.assertLess(avg_after, avg_before / 2, (full, card))
        quiet = [m for m in mins if m >= 15 and card[m] <= 4]
        self.assertGreaterEqual(len(quiet), 8, card)               # mid/late game: long quiet stretches

    def test_shop_open_shows_build_and_rings_only_there(self):
        app, clock, wall = make()
        shop = lambda t: {"open": 300 <= t < 320, "tab": "spirit"}      # noqa: E731
        app.strategist = StubStrategist()
        clock.start()
        seen_shop, seen_out = False, False
        for _ in range(int(340 / 0.2)):
            wall.t += 0.2
            t = clock.read()
            app.build_plan = fake_plan(1300)
            app._det = {"my_souls": 1300, "shop": shop(t)}
            v = app.view()
            if 302 <= t < 318:
                seen_shop = True
                self.assertTrue(v.card.shop_open)
                self.assertTrue(v.card.build, t)
                self.assertEqual(v.shop["picks"][0]["name"], "Mystic Burst")
            elif t > 330:
                seen_out = True
                self.assertEqual(v.card.build, [])
        self.assertTrue(seen_shop and seen_out)

    def test_numlock_off_does_not_nag_all_match(self):
        app, clock, wall = make()
        _full, card = replay(app, clock, wall, until_s=10 * 60, numlock_off=True)
        app2, clock2, wall2 = make()
        _f2, card2 = replay(app2, clock2, wall2, until_s=10 * 60)
        late = [m for m in card if m >= 2]
        self.assertTrue(all(card[m] == card2[m] for m in late), (card, card2))


if __name__ == "__main__":
    unittest.main()


class HotkeyHealthTests(unittest.TestCase):
    def test_hotkey_conflicts_never_on_card(self):
        v = PolicyUnitTests._v(PolicyUnitTests(), health=["TAKEN by another app: CTRL+ALT+B", "ROUTE FAILED (logged)"])
        f = A.Facts(now=None, wall=0, health_keys=("hk_taken", "route"))
        self.assertEqual(A.card_view(v, f, A.new_memory()).health, ["ROUTE FAILED (logged)"])
