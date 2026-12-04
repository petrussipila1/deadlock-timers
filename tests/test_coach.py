"""Coach mode: synthetic matches (scripted positions / souls / items / time) -> each metric, the
'what was lacking' ranking, two-sided soul decomposition, missing-data robustness, history trends,
match-id parsing, player identification, determinism. No network, no wall clock, no PIL."""
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace as NS

from deadlock_timers import coach
from deadlock_timers.coach import COACH_POLICY as POL, History, MatchIdReader, Recorder, TargetCurve
from deadlock_timers.coach import souls as S
from deadlock_timers.coach.matchid import parse_match_id, parse_prefix, roi
from deadlock_timers.routes import ROUTE_POLICY, load_gamedata, point_at_depth

GD = load_gamedata()
A = point_at_depth(GD["lane_paths"]["York"], 1500, 0)[:2]          # where you stand in York, team 0
BOX = (A[0] + 3000.0, A[1])                                         # a route stop outside the lane corridor
URN_YORK = (-6584.0, 0.0)
BRIDGE = (-3936.0, 136.0)
CAMP = next(c for c in GD["camps"] if c["name"] == "slums_garage_down_camp")
PATH = [("Mystic Burst", 800), ("Mystic Expansion", 800), ("Arcane Surge", 1600), ("Compress Cooldown", 1600)]
VALUE = ["Battle Vest", "Bullet Lifesteal", "Debuff Reducer", "Enduring Speed", "Guardian Ward", "Healbane",
         "Healing Booster", "Reactive Barrier", "Restorative Locket", "Return Fire", "Spirit Lifesteal"]


def plan_for(owned, souls):
    """Duck-typed BuildPlan: spirit rush along PATH; buy_now = the affordable prefix."""
    rest = [(n, p) for n, p in PATH if n not in owned]
    if not rest:                                   # value mode after the spike: one best buy at a time
        nxt = next((v for v in VALUE if v not in owned), None)
        nb = [(nxt, 1600, 1.0)] if nxt else []
        return NS(primary="spirit", steps=[], buy_now=[nxt] if nxt and souls >= 1600 else [], next_buys=nb,
                  target=None)
    steps, left = [], souls
    for n, p in rest:
        now = p <= left
        if now:
            left -= p
        steps.append(NS(item=n, price=p, now=now and all(s.now for s in steps)))
    return NS(primary="spirit", steps=steps, buy_now=[s.item for s in steps if s.now], next_buys=[],
              target={"cat": "spirit"})


def upcoming(t):
    ups = []
    for i, at in enumerate((600, 900, 1200)):
        ups.append(NS(rule_id="urn", label=("Urn York", "Urn Greenwich")[i % 2], spawn_at=at, key=f"urn@{at}"))
    for at in (300, 600, 900, 1200):
        ups.append(NS(rule_id="powerup", label="Bridge buffs", spawn_at=at, key=f"powerup@{at}"))
    return [u for u in ups if u.spawn_at >= t - 120]


def stops(t, taken):
    return [{"id": 1, "x": BOX[0], "y": BOX[1], "z": 0, "value": 210.0, "first_s": 180, "respawn_s": 180,
             "available": t >= 180 and (taken.get(1) is None or t - taken[1] >= 180)}]


def simulate(good=True, duration=1500, drop=None, extra=None):
    """good: on-time objectives, short box trips, buys at once. bad: long box trips, misses urn/bridge/camp,
    floats souls until 11:00. drop: set of field names to blank out (missing-data runs)."""
    rec = Recorder(GD)
    souls, owned, taken = 600, [], {}
    marks = {"medium": [(400.0, "garage", CAMP["name"])]}
    for t in range(0, duration + 1):
        souls += 10
        pos = A
        if 200 <= t % 180 + 180 and t >= 200:
            phase = (t - 200) % 180
            if phase < (15 if good else 60):
                pos = BOX
        if good:
            if 590 <= t <= 615 or 1190 <= t <= 1215:
                pos = URN_YORK
            if 295 <= t <= 305:
                pos = BRIDGE
            if 690 <= t <= 700:
                pos = (CAMP["x"], CAMP["y"])
        route = stops(t, taken)                       # what the tracker showed this tick
        if pos == BOX and route[0]["available"]:
            taken[1] = t
        plan = plan_for(owned, souls)
        if good or t >= 760:
            for name in list(plan.buy_now):
                price = dict(PATH).get(name, 1600)
                if price <= souls:
                    owned.append(name)
                    souls -= price
        s = {"match_time": float(t), "pos": list(pos), "lane": "York", "souls": souls, "items": list(owned),
             "team": 0, "hero": "Seven", "upcoming": upcoming(t), "marks": marks if t >= 400 else {},
             "route_stops": route, "plan": plan, "move": None}
        for k in drop or ():
            s[k] = None
        if extra:
            extra(t, s)
        rec.observe(s)
    return rec


def perf_rows(scale=1.0):
    """player-performance-curve shaped rows: mean NW ~ 600 + 11/s, sd 15%, sources per minute."""
    rows = []
    for t in (180, 360, 540, 720, 900, 1200, 1500):
        m = (600 + 11 * t) * scale
        rows.append({"game_time": t, "net_worth_avg": m, "net_worth_std": 0.15 * m, "samples": 100000,
                     "gold_lane_creep_avg": 4.0 * t, "gold_lane_creep_orbs_avg": 2.5 * t,
                     "gold_player_avg": 1.5 * t, "gold_neutral_creep_avg": 1.0 * t, "gold_breakable_avg": 0.8 * t,
                     "gold_death_loss_avg": 0.2 * t, "gold_assists_avg": 0.5 * t})
    return rows


class TestMetrics(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.good = simulate(True).review(final=True)
        cls.bad = simulate(False).review(final=True)

    def test_objectives(self):
        g, b = self.good.metrics["objectives"], self.bad.metrics["objectives"]
        self.assertEqual(g["score"], 100, g["evidence"]["events"])
        bk = g["evidence"]["by_kind"]
        self.assertEqual(bk["urn"]["on_time"], 2)          # York urns at 10:00 and 20:00
        self.assertGreaterEqual(bk["urn"]["skipped_far"], 1)  # Greenwich urn from York = correct skip
        self.assertEqual(bk["camp"]["on_time"], 1)
        self.assertEqual(bk["bridge"]["on_time"], 1)        # 5:00 buff; later ones are out of reach of lane
        self.assertLess(b["score"], 50)
        self.assertGreaterEqual(b["evidence"]["by_kind"]["urn"]["missed"], 1)
        self.assertEqual(b["evidence"]["by_kind"]["camp"]["missed"], 1)

    def test_lane_discipline(self):
        g, b = self.good.metrics["lane"], self.bad.metrics["lane"]
        self.assertGreater(g["evidence"]["in_lane_frac"], 0.8)
        self.assertLess(g["evidence"]["missed_waves_est"], 1.0)
        self.assertEqual(g["evidence"]["box_trips_long"], 0)
        self.assertGreater(b["evidence"]["missed_waves_est"], 3.0)
        self.assertGreaterEqual(b["evidence"]["box_trips_long"], 3)
        lane_f = next(f for f in self.bad.lacking if f["key"] == "lane")
        self.assertLess(lane_f["souls"], 0)
        self.assertIn("box trips", lane_f["fix"].lower())
        # wave math: one 60 s trip = (60 - 25) / 30 waves
        ab = b["evidence"]["absences"][0]
        self.assertAlmostEqual(ab["missed_waves"], round((ab["dur_s"] - POL["lane"]["gap_s"]) / 30, 2), places=1)

    def test_economy(self):
        g, b = self.good.metrics["economy"], self.bad.metrics["economy"]
        self.assertEqual(g["evidence"]["invest_12_status"], "pass")
        self.assertEqual(b["evidence"]["invest_12_status"], "fail")
        self.assertGreater(b["evidence"]["float_s_over_grace"], 300)
        self.assertLess(g["evidence"]["float_s_over_grace"], 10)
        inv = next(f for f in self.bad.lacking if f["key"] == "invest12")
        self.assertEqual((inv["pp"], inv["basis"]), (6.7, "research"))

    def test_spike(self):
        g, b = self.good.metrics["spike"], self.bad.metrics["spike"]
        self.assertEqual(g["evidence"]["status"], "on_time")
        self.assertEqual(g["evidence"]["reached_at"], "7:00")   # 600 + 10/s earned = 4800 at 7:00
        self.assertEqual(b["evidence"]["status"], "late")
        sp = next(f for f in self.bad.lacking if f["key"] == "spike")
        self.assertEqual((sp["pp"], sp["basis"]), (7.6, "research"))

    def test_build_adherence_and_purchases(self):
        g = self.good.metrics["build"]
        self.assertGreaterEqual(g["evidence"]["purchases"], 4)
        self.assertEqual(g["score"], 100)

        def off(t, s):
            if t >= 100 and s["items"] is not None:
                s["items"] = s["items"] + ["Extra Health"]
        r = simulate(True, 400, extra=off).review()
        ev = r.metrics["build"]["evidence"]
        self.assertEqual(ev["off_plan"], ["1:40 Extra Health"])   # time of first sight, judged vs the plan then

    def test_boxes_inferred(self):
        g, b = self.good.metrics["boxes"], self.bad.metrics["boxes"]
        self.assertGreater(g["evidence"]["visits_inferred"], 2)
        self.assertEqual(g["evidence"]["visits_inferred"], b["evidence"]["visits_inferred"])
        self.assertIn("inferred", g["name"])

    def test_top3_ranked_by_pp(self):
        pps = [f["pp"] or 0 for f in self.bad.lacking]
        self.assertEqual(pps, sorted(pps, reverse=True))
        self.assertEqual([f["key"] for f in self.bad.top3][:2], ["spike", "invest12"])
        for f in self.bad.lacking:
            self.assertTrue(f["title"] and f["basis"] in ("research", "heuristic", "data", "data + heuristic rate"))
            self.assertIsInstance(f["evidence"], list)
        self.assertFalse(any(f["key"] in ("spike", "invest12") for f in self.good.lacking))
        self.assertTrue(any(f["key"] == "spike" for f in self.good.keep_doing))

    def test_text_order(self):
        txt = self.bad.to_text()
        i = [txt.index(h) for h in ("WHAT WAS LACKING", "WHAT WENT WELL", "SOUL GOAL", "METRICS")]
        self.assertEqual(i, sorted(i))
        self.assertIn("Next game:", txt)
        json.dumps(self.bad.to_dict())                     # serialisable

    def test_determinism(self):
        a = json.dumps(simulate(False, 900).review(final=True).to_dict(), sort_keys=True)
        b = json.dumps(simulate(False, 900).review(final=True).to_dict(), sort_keys=True)
        self.assertEqual(a, b)

    def test_partial_review_mid_match(self):
        rec = simulate(True, 400)
        r = rec.review()
        self.assertTrue(r.partial)
        self.assertEqual(r.metrics["economy"]["evidence"]["invest_12_status"], "pending")
        self.assertEqual(r.metrics["spike"]["evidence"]["status"], "pending")


class TestRobustness(unittest.TestCase):
    def test_all_unknown(self):
        rec = simulate(True, 600, drop=("pos", "souls", "items", "lane", "team", "plan", "upcoming",
                                        "route_stops", "marks"))
        r = rec.review(final=True)
        for k, m in r.metrics.items():
            self.assertIsNone(m["score"], k)
        self.assertEqual(r.lacking, [])
        self.assertTrue(all(row["actual"] is None for row in r.soul_goal["table"]))
        r.to_text()

    def test_garbage_never_raises(self):
        rec = Recorder(GD)
        for s in (None, {}, {"match_time": None}, {"match_time": 5, "pos": "abc"}, {"match_time": 6, "pos": [1]},
                  {"match_time": 7, "souls": -5, "items": [None, 3]}, {"match_time": 8, "upcoming": [object()]},
                  {"match_time": 9, "route_stops": [{"id": 1}]}, {"match_time": 1}):
            rec.observe(s)
        self.assertGreaterEqual(rec.problems["clock_backwards"], 1)
        rec.review().to_dict()

    def test_no_gamedata(self):
        rec = Recorder({})
        rec.observe({"match_time": 10, "pos": [0, 0], "lane": "York", "souls": 700, "items": []})
        rec.review().to_text()

    def test_item_flicker_is_not_a_sale(self):
        def flicker(t, s):
            if t == 500:
                s["items"] = s["items"][:-1]
        r = simulate(True, 600, extra=flicker).review()
        self.assertEqual(r.metrics["build"]["evidence"]["sells"], [])

    def test_upgrade_is_not_a_sale(self):
        rec = Recorder(GD)
        for t, items in ((1, ["Extra Spirit"]), (2, ["Extra Spirit"]), (3, ["Improved Spirit"]),
                         (4, ["Improved Spirit"])):
            rec.observe({"match_time": t, "items": items})
        kinds = [(e["kind"], e["name"]) for e in rec.item_events]
        self.assertEqual(kinds, [("buy", "Improved Spirit"), ("upgrade", "Extra Spirit")])


class TestSoulGoal(unittest.TestCase):
    def test_curve_math(self):
        c = TargetCurve.from_perf_curve(perf_rows())
        self.assertAlmostEqual(c.avg(180), 600 + 1980)
        self.assertAlmostEqual(c.good(180), (600 + 1980) * (1 + 0.15 * POL["souls"]["good_z"]))
        self.assertAlmostEqual(c.avg(270), (c.avg(180) + c.avg(360)) / 2)
        self.assertAlmostEqual(c.avg(90), (600 + c.avg(180)) / 2)       # from the 600 start
        self.assertIsNone(c.avg(4000))                                   # never extrapolated
        self.assertAlmostEqual(c.source_avg(720, "deaths"), -0.2 * 720)
        self.assertAlmostEqual(c.source_avg(720, "kills"), 2.0 * 720)
        self.assertEqual(c.n(700), 100000)

    def test_actual_curve_and_gaps(self):
        def lose_souls(t, s):
            if 290 <= t <= 310:
                s["souls"] = None
        rec = simulate(True, 600, extra=lose_souls)
        rec.set_target(TargetCurve.from_perf_curve(perf_rows()))
        tab = rec.review().soul_goal["table"]
        m5 = next(r for r in tab if r["minute"] == 5)
        self.assertIsNone(m5["actual"])
        self.assertEqual(m5["missing"], ["souls"])
        m3 = next(r for r in tab if r["minute"] == 3)
        self.assertEqual(m3["actual"], 600 + 1810)        # items + unspent souls = everything earned
        self.assertEqual(m3["vs_avg"], 2410 - 2580)
        self.assertEqual(m3["status"], "behind")

    def test_percentile_sample_benchmark(self):
        matches = [{"match_info": {"players": [{"hero_id": 2, "team": 0, "stats": [
            {"time_stamp_s": 0, "net_worth": 600}, {"time_stamp_s": 600, "net_worth": 5000 + 100 * i}]}]}}
            for i in range(11)]
        c = TargetCurve.from_match_sample(matches, 2, minutes=[5, 10])
        self.assertAlmostEqual(c.avg(600), 5500)           # median of 5000..6000
        self.assertAlmostEqual(c.good(600), 5700)          # 70th percentile

    def _record(self):
        stats = []
        for t in (0, 300, 600, 900):
            stats.append({"time_stamp_s": t, "net_worth": 600 + 10 * t, "gold_lane_creep": 3.0 * t,
                          "gold_lane_creep_orbs": 2.5 * t, "gold_player": 2.5 * t, "gold_neutral_creep": 0.5 * t,
                          "gold_breakable": 0.8 * t, "gold_death_loss": 0.6 * t, "gold_assists": 0.5 * t})
        return {"match_info": {"duration_s": 1500, "players": [
            {"hero_id": 2, "team": "k_ECitadelLobbyTeam_Team0", "player_slot": 3, "stats": stats},
            {"hero_id": 13, "team": "k_ECitadelLobbyTeam_Team1", "stats": []}]}}

    def test_exact_decomposition_two_sided(self):
        target = TargetCurve.from_perf_curve(perf_rows())
        p, why = S.identify_player(self._record(), 2, 0, 1490)
        self.assertEqual(why, "ok")
        rows = S.decompose_exact(p, target, minutes=[15])
        r = rows[0]
        self.assertEqual(r["sources"]["lane"], round(3.0 * 900 - 4.0 * 900))       # -900
        self.assertEqual(r["sources"]["deaths"], round(-0.6 * 900 + 0.2 * 900))    # -360
        self.assertEqual(r["sources"]["kills"], round(3.0 * 900 - 2.0 * 900))      # +900
        txt = S.explain(r)
        self.assertTrue(txt.startswith(f"{r['gap']:+,} vs average at 15:00"))
        self.assertIn("-900 lane (≈4.3 waves)", txt)
        self.assertIn("+900 kills", txt)
        self.assertLess(txt.index("-900 lane"), txt.index("+900 kills"))        # losses first, then gains

    def test_review_with_record_lacking_and_keep(self):
        rec = simulate(True, 1500)
        rec.set_target(TargetCurve.from_perf_curve(perf_rows()))
        p, _ = S.identify_player(self._record(), 2, 0)
        rec.attach_match_record(p, 1002007, 1500)
        r = rec.review(final=True)
        keys = {f["key"] for f in r.lacking}
        self.assertIn("deaths", keys)
        self.assertIn("lane", keys)
        self.assertTrue(any(f["key"] == "kills" for f in r.keep_doing))
        lane_f = next(f for f in r.lacking if f["key"] == "lane")
        self.assertIn("match record", lane_f["evidence"][0])
        self.assertTrue(r.soul_goal["explain"])

    def test_identify_player(self):
        rec = self._record()
        self.assertIsNone(S.identify_player(rec, 2, 1)[0])                         # wrong team
        self.assertEqual(S.identify_player(rec, 2, 1)[1], "hero found only on the other team")
        self.assertIsNotNone(S.identify_player(rec, 2, None)[0])                   # unique hero, no team
        self.assertIn("duration mismatch", S.identify_player(rec, 2, 0, 600)[1])   # misread id -> other match
        self.assertEqual(S.identify_player(rec, 99, 0)[1], "hero not in record")
        dup = {"players": [{"hero_id": 2, "team": 0}, {"hero_id": 2, "team": 1}]}
        self.assertIn("ambiguous", S.identify_player(dup, 2)[1])
        self.assertEqual(S.identify_player(dup, 2, 1)[0]["team"], 1)
        self.assertEqual(S.identify_player(None, 2)[1], "no players in record")

    def test_fetch_gating(self):
        calls = []
        api = NS(get=lambda path, **kw: calls.append((path, kw)) or {"match_info": {}})
        self.assertIsNone(S.fetch_match_record(api, 123, dict(POL, use_match_record=False)))
        self.assertEqual(calls, [])
        S.fetch_match_record(api, 123, POL)
        self.assertEqual(calls[-1][0], "matches/123/metadata")
        self.assertNotIn("account_ids", calls[-1][1])
        S.fetch_target_curve(NS(get=lambda path, **kw: calls.append((path, kw)) or perf_rows()), 2)
        self.assertEqual(calls[-1][1]["hero_ids"], 2)
        self.assertEqual(calls[-1][1]["resolution"], 0)

    def test_finish_match(self):
        rec = simulate(True, 1500)
        rec.set_target(TargetCurve.from_perf_curve(perf_rows()))
        api = NS(get=lambda path, **kw: self._record())
        with tempfile.TemporaryDirectory() as d:
            review, why = coach.finish_match(rec, api, 1002007, History(d))
            self.assertEqual(why, "ok")
            self.assertFalse(review.partial)
            self.assertEqual(len(list(Path(d).glob("*.json"))), 1)


class TestMatchId(unittest.TestCase):
    def test_parse(self):
        self.assertEqual(parse_match_id("MATCH: 100200784"), 100200784)
        self.assertEqual(parse_match_id("MATCH: 10030050l\nSERVER CPU: 31% (peak: 36%)"), 100300501)
        self.assertEqual(parse_match_id("MATCH 1003 00501"), 100300501)
        self.assertEqual(parse_match_id("MATCH: lOOlOO784"), 100100784)
        self.assertIsNone(parse_match_id("SERVER CPU: 17% (peak: 20%)"))
        self.assertIsNone(parse_match_id("100200784"))                 # no label: never a random number
        self.assertIsNone(parse_match_id("MATCH: 1002"))               # too short (icon covered the rest)
        self.assertIsNone(parse_match_id(""))

    def test_vote(self):
        r = MatchIdReader()
        for t in ("MATCH: 100200784", "MATCH: 100200786", "MATCH: 100200784", "garbage"):
            r.feed_text(t)
        self.assertIsNone(r.value)                                     # only 2 agreeing reads
        r.feed_text("MATCH: 100200784")
        self.assertEqual(r.value, 100200784)
        for _ in range(3):
            r.feed_text("MATCH: 100200786")
        self.assertIsNone(r.value)                                     # 4 vs 3: under 60%, no consensus

    def test_real_ocr_strings(self):
        """Exact Windows-OCR outputs from the 6 calibration screenshots (coach.matchid.variants)."""
        self.assertEqual(parse_match_id("MATCH: 100300501"), 100300501)
        self.assertEqual(parse_match_id("MATCH: T4S2.33SOT"), None)          # '.' breaks it: never guessed
        self.assertEqual(parse_prefix("MATCH: 100200"), "100200")
        self.assertEqual(parse_prefix("MATCH: 100250.-\ufffd-"), "100250")
        self.assertEqual(parse_prefix("MA7CH: 10030"), "10030")
        self.assertIsNone(parse_prefix("MATCH:"))
        self.assertIsNone(parse_prefix("MATCH: 1452"))

    def test_prefix_vote(self):
        r = MatchIdReader()
        for t in ["MATCH: 100200", "MATCH: 14566", "MATCH: 1002007", "MATCH: 100200", "MATCH:", "MATCH: 100200"]:
            r.feed_text(t)
        self.assertIsNone(r.value)
        self.assertEqual(r.prefix, "100200")      # dropped-digit misread '14566' is outvoted

    def test_pick_candidate(self):
        def m(mid, team_of_me, dur, others):
            ps = [{"hero_id": 2, "team": team_of_me}] + [{"hero_id": h, "team": t} for h, t in others]
            return {"match_info": {"match_id": mid, "duration_s": dur, "players": ps}}
        ms = [m(100200001, 0, 1500, [(13, 1), (6, 0)]),
              m(100200784, 0, 1490, [(13, 1), (6, 0), (77, 1)]),
              m(100200900, 1, 1500, [(13, 0)]),                    # hero on the other team
              m(100200950, 0, 600, [(13, 1), (6, 0), (77, 1)])]    # duration mismatch
        self.assertEqual(coach.pick_candidate(ms, 2, 0, [6], [13, 77], 1495), (100200784, "ok"))
        self.assertEqual(coach.pick_candidate(ms[:1], 2, 0, [6], [13, 77], 1495)[0], None)   # only 2 of 3 heroes
        self.assertEqual(coach.pick_candidate([], 2, 0, [6], [13], 1495)[0], None)
        calls = []
        api = NS(get=lambda path, **kw: calls.append(kw) or ms)
        self.assertEqual(coach.find_match_by_prefix(api, "100200", 2, 0, [6], [13, 77], 1495)[0], 100200784)
        self.assertEqual((calls[0]["min_match_id"], calls[0]["max_match_id"]), (100200000, 100200999))
        self.assertNotIn("account_ids", calls[0])
        self.assertIsNone(coach.find_match_by_prefix(api, "1451", 2)[0])        # 5 digits missing: refused
        self.assertIsNone(coach.find_match_by_prefix(api, "100200", 2, pol=dict(POL, use_match_record=False))[0])

    def test_roi_scales(self):
        self.assertEqual(roi((0, 0, 1920, 1080)), (1795, 1043, 1918, 1061))
        self.assertEqual(roi((0, 0, 2560, 1440)), (2393, 1391, 2557, 1415))


class TestHistory(unittest.TestCase):
    def test_trends(self):
        with tempfile.TemporaryDirectory() as d:
            h = History(d)
            for i in range(20):
                h.save({"hero": "Seven", "partial": False, "match_id": i,
                        "scores": {"lane": 40 + 2 * i + (i % 3), "build": 70 + (i % 2) * 4, "boxes": None},
                        "top3": [{"key": "lane"}]}, when=1_800_000_000 + i * 3600)
            h.save({"hero": "Seven", "partial": True, "scores": {"lane": 0}}, when=1_900_000_000)
            (Path(d) / "corrupt.json").write_text("{nope")
            tr = h.trends()
            self.assertEqual(tr["lane"]["verdict"], "improving")
            self.assertEqual((tr["lane"]["n_last"], tr["lane"]["n_prev"]), (10, 10))
            self.assertGreater(tr["lane"]["ci95"][0], 0)
            self.assertEqual(tr["build"]["verdict"], "no clear change")
            self.assertNotIn("boxes", tr)
            s = h.summary()
            self.assertTrue(any(x.startswith("You are improving at lane discipline") for x in s))
            self.assertTrue(any("Recurring weakness: 'lane'" in x for x in s))
            self.assertEqual(len(h.recent(5)), 5)

    def test_empty(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertEqual(History(Path(d) / "none").trends(), {})
            self.assertIn("Not enough", History(Path(d) / "none").summary()[0])


class TestPolicyDrift(unittest.TestCase):
    def test_copied_values_match_sources(self):
        from deadlock_timers.strategy import STRATEGY_POLICY as SP
        g = POL["geometry"]
        self.assertAlmostEqual(g["speed_ups"], ROUTE_POLICY["speed_ups"])
        self.assertEqual(g["corridor_w"], ROUTE_POLICY["corridor_w"])
        self.assertEqual(g["own_half_min_depth"], ROUTE_POLICY["own_half_min_depth"])
        self.assertEqual(g["own_half_max_depth"], ROUTE_POLICY["own_half_max_depth"])
        self.assertEqual(g["walk_detour"], SP["geometry"]["walk_detour"])
        self.assertEqual(POL["objectives"]["urn_far_s"], SP["geometry"]["far_travel_s"])
        self.assertEqual(POL["objectives"]["urn_on_time_s"], SP["geometry"]["urn_buffer_s"])
        self.assertEqual(POL["value"]["urn_souls"], SP["values"]["urn_personal_souls"])
        self.assertEqual(POL["value"]["bridge_buff_souls"], SP["values"]["bridge_buff"])
        self.assertEqual(POL["value"]["contest_p"], SP["values"]["contest_p"])
        self.assertEqual(POL["value"]["neutral_unit_souls"], SP["income"]["neutral_unit_souls"])
        self.assertEqual(POL["lane"]["wave_interval_s"], SP["income"]["wave_interval_s"])
        self.assertEqual(POL["souls"]["min_unix_timestamp"], SP["lane"]["min_unix_timestamp"])
        for cat in ("weapon", "spirit"):
            self.assertEqual(POL["spike"]["target_min"][cat], SP["economy"]["fast_path"][cat]["minute"])

    def test_silent_by_design(self):
        """Coach never touches sound/notify modules (attention budget: post-match only)."""
        src = "".join(p.read_text() for p in Path(coach.__file__).parent.glob("*.py"))
        for banned in ("import notify", "from ..notify", "winsound", "pyttsx", "SAPI", "_toast("):
            self.assertNotIn(banned, src)


if __name__ == "__main__":
    unittest.main()
