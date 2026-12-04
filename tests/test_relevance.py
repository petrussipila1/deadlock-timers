"""Relevance model (relevance.py): one price decides sound / card row / minimap dial for every timer."""
import collections
import math
import unittest

from deadlock_timers import relevance as R
from deadlock_timers.rules import SEMANTICS
from test_app import GD, GRID, make


def heavy_farmer():
    """A typical match: laning clears, then a camp of every tier on rotation + Mid Boss kills."""
    s = {125: "kill:small", 215: "kill:small", 300: "kill:medium", 482: "kill:large", 490: "kill:sinner",
         700: "kill:rift", 900: "kill:mid", 1330: "kill:mid", 1800: "kill:mid", 2300: "kill:mid"}
    t = 860
    while t < 45 * 60:
        s[t], s[t + 30], s[t + 60], s[t + 90] = "kill:small", "kill:medium", "kill:large", "kill:sinner"
        t += 240
    return s


def replay(team=0, lane="York", until=45 * 60, souls_per_s=None):
    """-> (cues [(t, rule, speech)], card samples {minute: set(rules on the card)}, app)."""
    app, clock, wall = make(team, lane)
    clock.start()
    sc, cues, card = heavy_farmer(), [], collections.defaultdict(set)
    late_pos = (-4500.0, -1500.0) if team == 0 else (4500.0, 1500.0)     # own side, between lanes
    souls, t = 600.0, 0.0
    while t <= until:
        wall.t += 0.2
        t = clock.read()
        for k in [k for k in sorted(sc) if t >= k]:
            app.handle(sc.pop(k))
        rate = souls_per_s(t) if souls_per_s else R.nw_rate(t)
        souls += rate * 0.2
        app._det = {"my_souls": int(souls)}
        if t >= 840:
            app._det["marker"] = {"world": list(late_pos)}
        v = app.view()
        cues += [(t, a.rule_id, a.speech()) for a in v.alerts]
        for i in v.card.items:
            if i.get("rule"):
                card[int(t // 60)].add(i["rule"])
    return cues, card, app


class RelevancePhaseTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.cues, cls.card, cls.app = replay()

    def late(self):
        return [c for c in self.cues if c[0] >= 840]

    def test_laning_cues_petru_praised_fall_out_of_the_model(self):
        early = " | ".join(s for t, _r, s in self.cues if t < 840).lower()
        for needle in ("small haunts in 20", "small haunts spawned", "breakables in 20", "breakables up",
                       "bridge buffs in 20", "large haunts", "sinner's sacrifice", "soul urn york in 30"):
            self.assertIn(needle, early)
        self.assertIn("small", self.card[1])                     # first T1 on the card before 2:00

    def test_late_small_and_medium_haunts_are_silent_and_off_the_card(self):
        late = self.late()
        self.assertFalse([c for c in late if c[1] in ("small", "medium")], late)
        for minute in range(16, 45):
            self.assertNotIn("small", self.card[minute], minute)

    def test_late_macro_objectives_still_sound(self):
        rules = {r for _t, r, _s in self.late()}
        for r in ("mid", "urn", "sinner"):
            self.assertIn(r, rules)
        self.assertNotIn("rift", {r for _t, r, _s in self.cues})   # the game announces it itself

    def test_late_cue_budget(self):
        late = self.late()
        times = [t for t, _r, _s in late]
        # near objectives (rel-3: a Sinner's / bridge buff within near_walk_s) always sound, past the gap
        budgeted = [t for t, r, _s in late if r not in R.RELEVANCE_POLICY["near_always"]]
        gaps = [b - a for a, b in zip(budgeted, budgeted[1:])]
        self.assertTrue(all(g >= R.RELEVANCE_POLICY["cue_min_gap_s"]["late"] - 0.21 for g in gaps), gaps)
        per10 = collections.Counter(int((t - 840) // 600) for t in budgeted)
        self.assertLessEqual(max(per10.values()), 10, per10)      # was 24 per 10 min before the model
        self.assertLessEqual(len(budgeted), 30, late)

    def test_why_table_explains_every_timer(self):
        w = self.app.why()
        self.assertTrue(w["timers"])
        for row in w["timers"]:
            self.assertIn("reason", row)
            self.assertIn("channels", row)
        self.assertTrue(any(s["verdict"].startswith("silent") for s in w["sounds"]))
        self.assertTrue(any(s["verdict"] == "SOUND" for s in w["sounds"]))
        import json
        json.dumps(w, allow_nan=False)                           # control center: strict JSON (no -Infinity)
        json.dumps(self.app.view().items, allow_nan=False)


class RelevanceModelTests(unittest.TestCase):
    def ctx(self, t, live=None, pos=(-8031.0, -1500.0)):
        app, _c, _w = make(0, "York")
        return R.Ctx(GD, t, pos, "lane", live, app.my_camps, [(146, 18), (128, 20)], GRID,
                     {c["name"]: c for c in GD["camps"]})

    def test_every_rule_has_a_reward(self):
        for rid in SEMANTICS["rules"]:
            self.assertIn(rid, R.REWARDS, f"new rule {rid}: add a REWARDS entry (relevance.py)")

    def test_more_income_never_raises_relevance(self):
        m = R.Model()
        for t in (120, 300, 600, 900, 1500, 2400):
            base = R.nw_rate(t)
            ctx_list = [self.ctx(t, base * f) for f in (0.6, 0.8, 1.0, 1.3, 1.7)]
            for rid in R.REWARDS:
                rel = [m.decide(c, {"rule": rid, "label": "Soul Urn York" if rid == "urn" else rid, "remaining": 0}).relevance
                       for c in ctx_list]
                if all(math.isinf(r) for r in rel):
                    continue
                self.assertEqual(rel, sorted(rel, reverse=True), (rid, t, rel))

    def test_value_shrinks_vs_income_for_small_haunts(self):
        m = R.Model()
        v = [m.decide(self.ctx(t), {"rule": "small", "label": "s", "remaining": 0}).value_s for t in (120, 600, 1500)]
        self.assertGreater(v[0], v[1])
        self.assertGreater(v[1], v[2])

    def test_farther_is_less_relevant(self):
        m = R.Model()
        near = m.decide(self.ctx(600, pos=(-3936.0, 0.0)), {"rule": "powerup", "label": "b", "remaining": 0})
        far = m.decide(self.ctx(600, pos=(7000.0, -1500.0)), {"rule": "powerup", "label": "b", "remaining": 0})
        self.assertGreater(near.relevance, far.relevance)
        self.assertGreater(far.cost_s, near.cost_s)

    def test_laning_cost_is_the_waves_you_miss(self):
        """In lane the price of leaving is waves.safe_window's souls at risk: a camp beside the lane fits
        between two waves (free), the same camp from across the map costs trooper waves."""
        m = R.Model()
        near = self.ctx(300, pos=(-7168.0, -1280.0))
        far = self.ctx(300, pos=(7000.0, 3000.0))
        for c in (near, far):
            c.lane, c.team, c.laning = "York", 0, True
        u = {"rule": "small", "label": "s", "remaining": 0, "raw": "dock_authority_camp"}
        dn, df = m.decide(near, u), m.decide(far, u)
        self.assertIn("no wave lost", dn.reason)
        self.assertIn("wave", df.reason)
        self.assertNotIn("no wave lost", df.reason)
        self.assertGreater(df.cost_s, dn.cost_s)
        self.assertGreater(dn.relevance, df.relevance)

    def test_buff_books_are_worth_nothing(self):
        d = R.Model().decide(self.ctx(600), {"rule": "buff2", "label": "b", "remaining": 0})
        self.assertFalse(d.sound or d.card or d.map)

    def test_income_meter_ignores_spending_and_misreads(self):
        im = R.IncomeMeter()
        for i in range(0, 121, 3):
            souls = 1000 + 30 * i - (800 if i >= 60 else 0) + (9000 if i == 90 else 0)
            im.feed(600 + i, souls)
        self.assertIsNotNone(im.rate(720))
        self.assertAlmostEqual(im.rate(720), 30.0, delta=3.0)

    def test_budget_one_cue_most_relevant_wins(self):
        b = R.CueBudget()
        A = collections.namedtuple("A", "threshold")
        D = collections.namedtuple("D", "relevance value_s rule")
        kept, dropped = b.take(1000, [(A(20), D(15, 30, "large")), (A(45), D(80, 100, "mid"))], laning=False)
        self.assertEqual(kept, [A(45)])
        kept, dropped = b.take(1005, [(A(20), D(15, 30, "large"))], laning=False)
        self.assertEqual(kept, [])
        kept, _ = b.take(1013, [(A(20), D(15, 30, "large"))], laning=False)
        self.assertEqual(kept, [A(20)])


if __name__ == "__main__":
    unittest.main()


def laning_farmer():
    """the player's laning: every T1 on respawn from 2:00, Mediums from 5:00, Larges from 7:00, then rotation."""
    s = {}
    for t in range(125, 840, 100):
        s[t] = "kill:small"
    for t in range(310, 840, 200):
        s[t + 1] = "kill:medium"
    for t in range(430, 840, 300):
        s[t + 2] = "kill:large"
    s[490], s[700], s[900] = "kill:sinner", "kill:rift", "kill:mid"
    t = 860
    while t < 30 * 60:
        s[t], s[t + 30], s[t + 60], s[t + 90] = "kill:small", "kill:medium", "kill:large", "kill:sinner"
        t += 240
    return s


class CrowdRuleTests(unittest.TestCase):
    """rel-2. the player after rel-1: "early game tier 1s are REALLY important", "i dont think it warned me 20s
    prior to a tier 1 camp spawning", "its towards the mid game when the bigger camps start spawning the
    pings start actually being too often", "keep the earlygame pre-correction"."""

    @classmethod
    def setUpClass(cls):
        global heavy_farmer
        keep, heavy_farmer = heavy_farmer, laning_farmer
        try:   # a strong farmer (1.5x average income): rel-1's fixed bar silenced his T1 respawns from ~3:30
            cls.cues, _card, cls.app = replay(until=20 * 60, souls_per_s=lambda t: 1.5 * R.nw_rate(t))
        finally:
            heavy_farmer = keep

    def test_every_early_tier1_respawn_gets_its_20s_heads_up(self):
        early = [(round(t), s) for t, r, s in self.cues if r == "small" and t < 7 * 60]
        heads = [s for _t, s in early if s.endswith("in 20")]
        self.assertGreaterEqual(len(heads), 4, early)       # 1:40, 3:10, 4:50, 6:30 (pre-correction cues)
        self.assertEqual(len(heads), len([s for _t, s in early if s.endswith("spawned")]))

    def test_early_game_matches_pre_correction(self):
        # recorded from 061979b (before the relevance model) on this exact replay: 0-8 min unchanged
        want = ["1:40 Small Haunts in 20", "2:00 Small Haunts spawned", "2:40 Breakables in 20",
                "3:00 Breakables up", "3:10 Small Haunts dock authority in 20",
                "3:30 Small Haunts dock authority spawned", "4:40 Medium Haunts in 20", "4:40 Bridge Buffs in 20",
                "4:50 Small Haunts dock authority in 20", "5:00 Medium Haunts spawned",
                "5:10 Small Haunts dock authority spawned", "6:30 Small Haunts dock authority in 20",
                "6:50 Small Haunts dock authority spawned", "7:40 Sinner's Sacrifice in 20"]
        got = [f"{int(t) // 60}:{int(t) % 60:02d} {s}" for t, _r, s in self.cues if t < 8 * 60]
        self.assertEqual(got, want)

    def test_mid_game_crowd_drops_the_least_relevant(self):
        # 9:30-10:10 Urn + bridge + Medium spawn together; 12:47-13:30 Large + Sinner's + Medium: the T1 that
        # spawns into each crowd stays on the card / dial but makes no sound
        mid = [(t, r) for t, r, _s in self.cues if 9 * 60 <= t < 14 * 60]
        self.assertNotIn("small", [r for t, r in mid if 9.5 * 60 <= t <= 10.3 * 60])
        self.assertNotIn("small", [r for t, r in mid if 13 * 60 <= t <= 13.6 * 60])
        why = [w for w in self.app.why_sound if "crowded out" in w["verdict"]]
        self.assertTrue(why)



class NearAndPresenceTests(unittest.TestCase):
    """rel-3. player feedback: "sinners should get pre-pinged when they are close enough to me at all times"; bridge buffs
    "are pretty significant"; "where i leave my lane for a flank ... the pings from that lane start to feel
    less important"."""

    def setUp(self):
        self.app, self.clock, self.wall = make(0, "York")
        self.m = R.Model(background=False)

    def ctx(self, t, pos, laning=True, live=None):
        a = self.app
        return R.Ctx(GD, t, pos, "you", live, a.my_camps, [], GRID, a._camps_by_name, "York", 0, laning)

    def test_near_sinner_always_sounds_late_even_at_double_income(self):
        site = R.SITES["sinner"](self.ctx(1500, (0, 0)), {"rule": "sinner", "raw": None})[0]
        d = self.m.decide(self.ctx(1500, (site[0] + 150, site[1]), laning=False, live=2 * R.nw_rate(1500)),
                          {"rule": "sinner", "label": "Sinner's Sacrifice", "remaining": 20})
        self.assertTrue(d.near and d.sound and d.card, d.reason)

    def test_far_sinner_late_is_not_forced(self):
        site = R.SITES["sinner"](self.ctx(1500, (0, 0)), {"rule": "sinner", "raw": None})[0]
        far = (-site[0], -site[1] + 9000)
        d = self.m.decide(self.ctx(1500, far, laning=False),
                          {"rule": "sinner", "label": "Sinner's Sacrifice", "remaining": 20})
        self.assertFalse(d.near)

    def test_presence_needs_a_hold_and_flank_switches_off_the_laning_price(self):
        path = GD["lane_paths"]["York"]
        on = path[len(path) // 2][:2]
        other = GD["lane_paths"]["Broadway"][len(GD["lane_paths"]["Broadway"]) // 2][:2]
        self.assertTrue(R.in_lane_area(GD, "York", on))
        self.assertFalse(R.in_lane_area(GD, "York", other))
        p = R.Presence()
        self.assertTrue(p.update(100, False))           # one reading is not a flank
        self.assertTrue(p.update(103, False))
        self.assertFalse(p.update(105.5, False))        # held 5 s: off lane
        self.assertFalse(p.update(106, None))           # unknown keeps it
        self.assertTrue(p.update(112, True) is False)   # coming back needs the hold too
        self.assertTrue(p.update(117.5, True))

    def test_off_lane_your_lane_camps_cost_real_walking(self):
        u = {"rule": "small", "label": "Small Haunts", "remaining": 20}
        camp = next(iter(self.app.my_camps.get("small") or []))
        other = GD["lane_paths"]["Broadway"][len(GD["lane_paths"]["Broadway"]) // 2][:2]
        in_lane = self.m.decide(self.ctx(400, tuple(other), laning=True), u)
        flank = self.m.decide(self.ctx(400, tuple(other), laning=False), u)
        self.assertNotIn("wave", flank.reason)          # off lane: walking time, not the lane's waves
        self.assertLess(flank.relevance, R.RELEVANCE_POLICY["bars"]["sound_late"])
        self.assertFalse(flank.sound, flank.reason)

    def test_income_meter_ignores_one_frame_misreads(self):
        im = R.IncomeMeter()
        for i in range(0, 121):
            souls = 1000 + 10 * i + (50 if i % 7 == 3 else 0)   # a +50 flicker every 7 reads
            im.feed(600 + i, souls)
        self.assertAlmostEqual(im.rate(720), 10.0, delta=1.0)
