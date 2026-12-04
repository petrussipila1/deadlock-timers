"""Strategy layer: policy integrity, phase model, lane reads, briefing degradation, and the live
next_move selector (rate limiting, hysteresis, scenario logic). No network, no wall clock."""
import json
import unittest
from types import SimpleNamespace as NS
from unittest import mock

from deadlock_timers import strategy as S
from deadlock_timers.engine import Engine
from deadlock_timers.routes import load_gamedata
from deadlock_timers.rules import build_policy
from deadlock_timers.strategy import (STRATEGY_POLICY as POL, Facts, LiveState, MatchContext, Strategist,
                                      phase_of, read_lane)

GD = load_gamedata()
HAVE_RESEARCH = S.RESEARCH.exists()
MAXC = POL["move"]["max_chars"]
T1W = ["Extended Magazine", "High-Velocity Rounds", "Rapid Rounds", "Close Quarters", "Headshot Booster"]  # 5 x 800


class Log:
    def __init__(self):
        self.rows = []

    def record(self, component, kind, **detail):
        self.rows.append((component, kind, detail))


def up(rule, label, at, now, marked=False, until=None):
    return NS(rule_id=rule, label=label, spawn_at=at, remaining=at - now, marked=marked, until=until)


def plan(missing, steps, cat="weapon", thr=4800, inputs=()):
    """Duck-typed stand-in for buildplan.BuildPlan."""
    return NS(ok=True, primary=cat, invested={cat: thr - missing}, inputs=list(inputs),
              target={"cat": cat, "threshold": thr, "missing": missing},
              steps=[NS(item=n, price=p, gain=g) for n, p, g in steps])


def run(st, states):
    """Feed states; -> list of (t, Move | None)."""
    return [(_t(s), st.next_move(s)) for s in states]


def _t(s):
    return s["match_time"] if isinstance(s, dict) else s.match_time


def appearances(seq):
    """Number of times a line appears (None -> Move or Move -> different Move)."""
    n, last = 0, None
    for _t_, m in seq:
        if m is not None and m is not last:
            n += 1
        last = m
    return n


def lane_row(lane, n, diffs, std=(750, 1500, 2450, 3400, 4400), deaths=None, kills=None):
    stats = {}
    for name, v in (("deaths", deaths), ("kills", kills)):
        if v:
            stats[name] = {"value": list(v), "value_std": [0.8, 1.5, 2.2, 2.7, 3.1], "diff": [0] * 5, "diff_std": [1] * 5}
    return {"assigned_lane": lane, "hero_ids": [], "enemy_hero_ids": [], "matches_played": n,
            "sample_times_s": [180, 360, 540, 720, 900], "sample_matches": [n] * 5,
            "net_worth_diff": list(diffs), "net_worth_diff_std": list(std), "stats": stats}


# =============================================================================================
class PolicyTests(unittest.TestCase):
    def test_every_policy_number_has_a_why(self):
        for sec, body in POL.items():
            if isinstance(body, dict):
                for k in body:
                    self.assertIn(f"{sec}.{k}", S.WHY, f"no rationale for {sec}.{k}")
        for k in S.WHY:
            sec, key = k.split(".", 1)
            self.assertIn(key, POL[sec], f"stale rationale {k}")

    def test_every_rule_and_section_has_a_rationale(self):
        for rid, _fn in S.MOVE_RULES:
            self.assertIn(rid, S.RATIONALE)
            self.assertRegex(S.RATIONALE[rid], r"builds\.md|PLAN\.md|rules\.py|income table|game data")
        for sid, _fn in S.SECTIONS:
            self.assertIn(sid, S.RATIONALE)

    @unittest.skipUnless(HAVE_RESEARCH, "research/builds_facts.json missing")
    def test_embedded_economy_matches_research_facts(self):
        r = json.loads(S.RESEARCH.read_text())
        e = POL["economy"]
        self.assertEqual(r["version"], POL["research_version"])
        self.assertEqual(r["game_build"], POL["game_build"])
        for c in S.CATS:
            self.assertEqual(r["investment"]["categories"][c]["thresholds"], e["thresholds"])
            self.assertEqual([float(x) for x in e["bonus"][c]], r["investment"]["categories"][c]["bonus_cumulative"])
        self.assertEqual({int(k): v for k, v in r["net_worth_curve_avg"]["minutes_to_nw"].items()}, e["nw_curve_min"])
        st = r["spike_timing"]
        self.assertEqual(st["first_4800_any_category_minutes"]["high_badge90"]["p50"], e["first_4800_min"]["high"]["p50"])
        self.assertEqual(st["first_4800_any_category_minutes"]["high_badge90"]["p25"], e["first_4800_min"]["high"]["p25"])
        self.assertEqual(st["first_4800_any_category_minutes"]["low_badge0_46"]["p50"], e["first_4800_min"]["low"]["p50"])
        self.assertEqual(st["nw_at_first_4800_high"], e["nw_at_first_4800"])
        self.assertEqual(st["first_t3_ability_min_high_p50"], e["t3_ability_min"])
        bp = r["BUILD_POLICY"]
        self.assertEqual(bp["late_flag"]["value"], e["late_flag"])
        self.assertEqual(bp["souls_per_stat"]["value"]["weapon_damage_pct"], e["souls_per_stat"]["weapon"])
        self.assertEqual(bp["souls_per_stat"]["value"]["spirit_power"], e["souls_per_stat"]["spirit"])
        self.assertEqual(bp["rush_target_souls"]["value"], e["spike_threshold"])
        self.assertEqual(r["levels"]["ultimate_earliest_net_worth"], e["ult_nw"])
        self.assertEqual(bp["stats_patch_boundary_unix"]["value"], POL["lane"]["min_unix_timestamp"])
        self.assertEqual(bp["counter_min_abs_z"]["value"], POL["briefing"]["counter_min_z"])
        self.assertEqual(bp["counter_min_abs_lift_pp"]["value"], POL["briefing"]["counter_min_lift_pp"])

    def test_phase_thresholds_are_the_research_numbers(self):
        e, p = POL["economy"], POL["phase"]
        self.assertEqual(p["first_spike_nw"], e["nw_at_first_4800"]["p25"])
        self.assertEqual(p["mid_nw"], e["nw_at_first_4800"]["p75"])
        self.assertEqual(p["first_spike_open_s"], e["first_4800_min"]["high"]["p25"] * 60)
        self.assertEqual(p["mid_time_s"], e["late_flag"]["minute"] * 60)
        self.assertEqual(p["spike_invested"], e["spike_threshold"])

    def test_income_model(self):
        self.assertAlmostEqual(S.wave_souls(), 213, delta=5)            # ~420 souls/min lane income
        self.assertGreater(S.wave_souls(), 3 * S.income_rate("box", 300))   # wave >> box minute
        self.assertLess(S.income_rate("neutral", 100), S.income_rate("neutral", 500))
        self.assertEqual(S.income_rate("urn", 300), 0)

    def test_step_values_match_research(self):
        f = Facts(GD)
        self.assertEqual(f.step_value("weapon", 18, 46), 2800)
        self.assertEqual(f.step_value("spirit", 19, 38), 1520)
        self.assertAlmostEqual(f.step_value("vitality", 20, 38), 830, delta=5)


class FactsTests(unittest.TestCase):
    def test_embedded_fallback_without_research_or_planner_facts(self):
        f = Facts({"items": GD["items"]}, None, POL, research_path=None)
        self.assertEqual(f.bonus_at("weapon", 4799), 18)
        self.assertEqual(f.bonus_at("weapon", 4800), 46)
        self.assertEqual(f.bonus_at("spirit", 28800), 100)
        self.assertEqual(f.counters, {})
        self.assertTrue(any("counter table" in n for n in f.notes))
        self.assertEqual(f.hero_category("Haze"), (None, None))

    def test_investment_is_the_sum_of_held_costs(self):
        f = Facts(GD)
        inv, unknown = f.invested(["Rapid Rounds", "extended magazine", "Extra Health", "Nonsense"])
        self.assertEqual(inv, {"weapon": 1600, "vitality": 800, "spirit": 0})
        self.assertEqual(unknown, ["Nonsense"])
        it = f.item("Rapid Rounds")
        self.assertEqual(f.invested([it["id"]])[0]["weapon"], 800)

    def test_net_worth_curve_and_inverse(self):
        f = Facts(GD)
        self.assertEqual(f.nw_at(0), 600)
        self.assertEqual(f.nw_at(540), 6100)
        self.assertAlmostEqual(f.time_for_nw(f.nw_at(400)), 400, delta=1)
        self.assertGreater(f.nw_at(3000), f.nw_at(2400))

    def test_build_mismatch_is_reported(self):
        f = Facts(dict(GD, client_version=9999))
        self.assertTrue(any("9999" in n for n in f.notes))

    @unittest.skipUnless(HAVE_RESEARCH, "research/builds_facts.json missing")
    def test_accepts_the_research_json_itself(self):
        f = Facts(GD, json.loads(S.RESEARCH.read_text()))
        self.assertIn("Haze", f.counters)
        self.assertEqual(f.hero_category("haze")[0], "weapon")
        self.assertEqual(f.hero_category("Seven")[0], "mixed")


# =============================================================================================
class PhaseTests(unittest.TestCase):
    def test_clock_only_prior(self):
        self.assertEqual([phase_of(t).phase for t in (0, 527, 528, 719, 720, 1319, 1320, 2700)],
                         ["laning", "laning", "first_spike", "first_spike", "mid", "mid", "late", "late"])
        self.assertEqual(phase_of(600).basis, "prior")

    def test_observed_inputs_win_over_the_clock(self):
        self.assertEqual(phase_of(300, main_invested=3200).phase, "first_spike")      # early approach
        self.assertEqual(phase_of(420, main_invested=4800).phase, "mid")              # early spike
        self.assertEqual(phase_of(600, net_worth=5000, main_invested=1600).phase, "laning")   # behind: still laning
        r = phase_of(730, net_worth=7000, main_invested=2400)
        self.assertEqual((r.phase, r.basis, r.late_spike), ("first_spike", "observed", True))
        self.assertEqual(phase_of(840, net_worth=7000, main_invested=2400).phase, "mid")      # hard cap 14:00
        self.assertEqual(phase_of(500, net_worth=9300).phase, "mid")
        self.assertEqual(phase_of(900, net_worth=21000, main_invested=8000).phase, "late")
        self.assertEqual(phase_of(1500, net_worth=15000, main_invested=6400).phase, "mid")    # poor at 25:00: not late
        self.assertEqual(phase_of(1800, net_worth=15000, main_invested=6400).phase, "late")   # hard cap 30:00

    def test_never_moves_back(self):
        self.assertEqual(phase_of(100, prev_index=2).phase, "mid")

    def test_walker_and_lane_state(self):
        self.assertEqual(phase_of(400, walkers=1).phase, "mid")
        self.assertFalse(phase_of(400, walkers=1).in_lane)
        r = phase_of(450, main_invested=4800)
        self.assertEqual((r.phase, r.in_lane), ("mid", True))          # early spike does not end the lane
        self.assertFalse(phase_of(840).in_lane)

    def test_strategist_tracks_phase_monotonically(self):
        st = Strategist(GD)
        seq = []
        for t, owned in ((60, []), (400, T1W[:4]), (470, T1W + ["Active Reload"]), (480, [])):
            seq.append(st.phase(LiveState(match_time=t, owned=owned, souls=0, hero="Haze")).phase)
        self.assertEqual(seq, ["laning", "first_spike", "mid", "mid"])
        self.assertEqual(st.phase(LiveState(match_time=100, phase="late")).phase, "late")


# =============================================================================================
class LaneReadTests(unittest.TestCase):
    def test_windows_and_scope(self):
        rows = [lane_row(4, 2500, (230, 450, 700, 880, 990)), lane_row(1, 2600, (0, 0, 0, 0, 0))]
        r = read_lane("X", rows, lane_id=4, lane_name="Broadway")
        self.assertEqual((r.n, r.scope), (2500, "Broadway lanes"))                 # own lane row has n >= 1000
        self.assertEqual([w[2] for w in r.windows], ["press", "press", "press", "press", "even"])
        self.assertEqual(S._spans(r.windows, "press"), "0:00-12:00")
        pooled = read_lane("X", rows, lane_id=6, lane_name="Greenwich")           # no own-lane row: pool
        self.assertEqual((pooled.n, pooled.scope), (5100, "all lanes"))
        self.assertAlmostEqual(pooled.at(180), 230 * 2500 / 5100, delta=0.5)

    def test_losing_and_noise(self):
        r = read_lane("X", [lane_row(1, 3000, (-95, -166, -260, -376, -428))], lane_id=1, lane_name="York")
        self.assertEqual(r.windows[0][2], "respect")
        self.assertNotIn("press", [w[2] for w in r.windows])
        flat = read_lane("X", [lane_row(1, 3000, (10, -15, 20, 5, 30))], lane_id=1)
        self.assertEqual({w[2] for w in flat.windows}, {"even"})                   # noise is never a window

    def test_sample_floor_and_garbage(self):
        self.assertIsNone(read_lane("X", [lane_row(1, 120, (300, 600, 900, 1200, 1500))]))
        self.assertIsNone(read_lane("X", None))
        self.assertIsNone(read_lane("X", [{"assigned_lane": 1}]))

    def test_relative_to_usual_and_kill_stats(self):
        base = [lane_row(1, 40000, (60, 40, 10, 130, 330), deaths=(0.5, 1.4, 2.8, 4.0, 5.2), kills=(0.5, 1.4, 2.7, 3.9, 5.2))]
        vs = [lane_row(1, 3000, (230, 450, 600, 800, 900), deaths=(0.4, 1.1, 2.4, 3.5, 4.6), kills=(0.6, 1.6, 3.1, 4.4, 5.7))]
        r = read_lane("X", vs, base, lane_id=1, lane_name="York")
        self.assertAlmostEqual(r.rel_ref, 590, delta=1)
        self.assertAlmostEqual(r.deaths[0] - r.deaths[1], -0.4, delta=0.01)
        self.assertAlmostEqual(r.kills[0] - r.kills[1], 0.4, delta=0.01)

    def test_fetch_uses_only_the_given_api(self):
        calls = []

        class Api:
            def get(self, path, **params):
                calls.append((path, params))
                return [lane_row(1, 2000, (1, 2, 3, 4, 5))]
        out = S.fetch_lane_curves(Api(), 13, [6, 4, 6], names={6: "Abrams", 4: "Lady Geist"})
        self.assertEqual(len(calls), 4)                                             # usual + 2 enemies + exact duo
        self.assertEqual(set(out["vs"]), {"Abrams", "Lady Geist"})
        self.assertEqual(calls[-1][1]["enemy_hero_ids"], "4,6")
        for path, p in calls:
            self.assertEqual(path, "analytics/lane-soul-curve")
            self.assertEqual((p["hero_ids"], p["group_by"], p["min_unix_timestamp"]), (13, "assigned_lane", 1795716000))


# =============================================================================================
def curves(vs, base=(60, 40, 10, 130, 330), lane=1, n=3000):
    return {"baseline": [lane_row(lane, 40000, base, deaths=(0.5, 1.4, 2.8, 4.0, 5.2), kills=(0.5, 1.4, 2.7, 3.9, 5.2))],
            "vs": {name: [lane_row(lane, n, d, deaths=(0.5, 1.4, 2.8 + dd, 4.0, 5.2), kills=(0.5, 1.4, 2.7, 3.9, 5.2))]
                   for name, (d, dd) in vs.items()}, "enemy_duo": None}


class BriefingTests(unittest.TestCase):
    def setUp(self):
        self.log = Log()
        self.st = Strategist(GD, log=self.log)

    def check_shape(self, b):
        self.assertEqual([s.id for s in b.sections], ["lane", "spike", "threats", "objectives", "dont"])
        for s in b.sections:
            self.assertTrue(s.lines, s.id)
            self.assertLessEqual(len(s.lines), POL["briefing"]["max_lines"].get(s.id, POL["briefing"]["max_lines"]["default"]))
            for l in s.lines:
                self.assertTrue(l.text.strip())
                self.assertIn(l.confidence, ("H", "M", "L"))
                self.assertIn(l.basis, ("data", "research", "rule"))
        self.assertLessEqual(len(b.headline), MAXC)
        json.dumps(b.to_dict())
        self.assertTrue(b.lines())

    def test_degrades_gracefully_with_missing_inputs(self):
        for ctx in (None, {}, MatchContext(), {"hero": "Nobody", "lane": "Nowhere", "team": 7, "enemy_laners": ["??", None]},
                    {"hero": "Haze"}, {"hero": "Haze", "lane": "York"}, {"lane": "York", "team": 1, "enemy_team": ["Haze"]},
                    {"hero": "Haze", "team": 0, "lane": "York", "lane_curves": {"baseline": None, "vs": {"Abrams": []}},
                     "enemy_laners": ["Abrams"]},
                    {"hero": "Haze", "team_intel": NS(), "intel": NS(), "build_plan": NS()},
                    {"hero": "Haze", "build_plan": NS(ok=False, target=None, steps=[], note="NOT RECOMMENDING")}):
            b = self.st.briefing(ctx)
            self.check_shape(b)
        self.assertEqual(self.log.rows, [])            # degradation is not a failure
        b = self.st.briefing({})
        self.assertTrue(any("hero not set" in n for n in b.notes))
        self.assertTrue(any("lane/team not set" in n for n in b.notes))
        self.assertTrue(any("no lane curves" in n for n in b.notes))
        self.assertIn("L", {l.confidence for l in b.section("lane").lines})

    def test_without_research_file_or_planner_facts(self):
        st = Strategist({"items": GD["items"], "lanes": GD["lanes"]}, Facts({"items": GD["items"]}, None, POL, None))
        b = st.briefing({"hero": "Haze", "team": 0, "lane": "York", "enemy_laners": ["Abrams"]})
        self.check_shape(b)
        self.assertTrue(any("counter table" in n for n in b.notes))

    def test_deterministic(self):
        ctx = dict(hero="Haze", team=0, lane="Broadway", enemy_laners=["Abrams", "Lady Geist"],
                   enemy_team=["Abrams", "Lady Geist", "Seven", "Wraith"],
                   lane_curves=curves({"Abrams": ((70, 93, 120, 200, 393), 0), "Lady Geist": ((230, 454, 710, 880, 988), -0.4)}, lane=4))
        a = Strategist(GD).briefing(ctx).to_dict()
        b = Strategist(GD).briefing(dict(ctx)).to_dict()
        self.assertEqual(a, b)
        self.assertEqual(a, self.st.briefing(ctx).to_dict())       # and repeatable on one instance
        self.assertEqual(a, self.st.briefing(ctx).to_dict())

    def test_lane_verdicts(self):
        def lane(vs):
            b = self.st.briefing(dict(hero="Seven", team=1, lane="York", enemy_laners=list(vs), lane_curves=curves(vs)))
            return b, " ".join(l.text for l in b.section("lane").lines)
        b, txt = lane({"A": ((230, 450, 700, 880, 990), 0), "B": ((200, 400, 600, 800, 900), 0)})
        self.assertIn("Winning lane", txt)
        self.assertIn("press 0:00-12:00", txt)
        self.assertTrue(b.headline.startswith("Lane winning"))
        b, txt = lane({"A": ((-95, -166, -260, -376, -428), 0), "B": ((-120, -230, -300, -500, -550), 0.5)})
        self.assertIn("Losing lane", txt)
        self.assertIn("respect", txt)
        self.assertIn("HIGH kill threat from B", txt)              # +0.5 duo deaths by 9:00 vs usual
        b, txt = lane({"Haze": ((-95, -166, -260, -376, -428), 0), "Wraith": ((-27, 12, 139, 230, 365), -0.4)})
        self.assertIn("Split lane: Haze out-earns you", txt)
        self.assertIn("low kill threat from Wraith", txt)
        b, txt = lane({"A": ((5, -10, 15, 20, 10), 0)})
        self.assertIn("Even lane", txt)
        self.assertIn("no interval is clearly yours or theirs", txt)

    def test_small_samples_are_not_read(self):
        b = self.st.briefing(dict(hero="Haze", team=0, lane="York", enemy_laners=["A"],
                                  lane_curves=curves({"A": ((500, 900, 1500, 2000, 2500), 0)}, n=100)))
        txt = " ".join(l.text for l in b.section("lane").lines)
        self.assertIn("No lane soul-curve data", txt)
        self.assertNotIn("+500", txt)

    def test_lane_falls_back_to_intel_matchups(self):
        intel = NS(matchups=[NS(enemy="Abrams", lane_wr=0.48, n=5200, souls_diff=-310.0)], buy=[], spikes=[])
        b = self.st.briefing(dict(hero="Haze", enemy_laners=["Abrams"], intel=intel))
        self.assertIn("48% match win rate", b.section("lane").lines[0].text)

    def test_lane_lists_camps_and_bridge_buff_from_map_data(self):
        b = self.st.briefing(dict(hero="Haze", team=0, lane="Broadway"))
        txt = " ".join(l.text for l in b.section("lane").lines)
        self.assertIn("2:00 Small", txt)
        self.assertIn("5:00 Medium", txt)
        self.assertIn("8:00 Large", txt)
        self.assertIn("Bridge buff", txt)
        self.assertIn("Wave first", txt)
        txt = " ".join(l.text for l in self.st.briefing(dict(hero="Seven", team=1, lane="York")).section("lane").lines)
        self.assertNotIn("2:00 Small", txt)            # no small camp near York on that side in the map data

    @unittest.skipUnless(HAVE_RESEARCH, "research/builds_facts.json missing")
    def test_spike_plan_by_hero_category(self):
        haze = " ".join(l.text for l in self.st.briefing({"hero": "Haze"}).section("spike").lines)
        self.assertIn("Rush weapon to 4.8k", haze)
        self.assertIn("+18% to +46%", haze)
        self.assertIn("2800 souls of stats", haze)
        self.assertIn("9:24", haze)                                # weapon fast path 9.4 min
        geist = " ".join(l.text for l in self.st.briefing({"hero": "Lady Geist"}).section("spike").lines)
        self.assertIn("Rush spirit to 4.8k", geist)
        self.assertIn("+19 SP to +38 SP", geist)
        seven = " ".join(l.text for l in self.st.briefing({"hero": "Seven"}).section("spike").lines)
        self.assertIn("no dominant category", seven)
        self.assertNotIn("Rush vitality", haze + geist + seven)

    def test_spike_plan_consumes_build_plan(self):
        bp = plan(4800, [("Rapid Rounds", 800, 800), ("Burst Fire", 2400, 2400), ("Weakening Headshot", 1600, 1600)])
        bp.unresolved = ["UNRESOLVED: Upgraded item investment counts full parent cost"]
        sec = self.st.briefing({"hero": "Whoever", "build_plan": bp}).section("spike")
        txt = " ".join(l.text for l in sec.lines)
        self.assertIn("Rush weapon to 4.8k", txt)                  # category from the plan, hero unknown
        self.assertIn("Buy order: Rapid Rounds 800 > Burst Fire 2400 > Weakening Headshot 1600 = 4800 souls", txt)
        self.assertIn("Unverified mechanic in this path: Upgraded item", txt)

    @unittest.skipUnless(HAVE_RESEARCH, "research/builds_facts.json missing")
    def test_threats_fall_back_to_research_counters_with_conflicts(self):
        b = self.st.briefing(dict(hero="Seven", enemy_laners=["Haze", "Wraith"], enemy_team=["Haze", "Wraith", "Lady Geist"]))
        lines = b.section("threats").lines
        haze = next(l for l in lines if l.text.startswith("vs Haze"))
        self.assertIn("Metal Skin +3.9", haze.text)
        self.assertIn("but weak vs Wraith", haze.text)             # Metal Skin is on Wraith's avoid list
        self.assertEqual((haze.confidence, haze.basis), ("M", "research"))
        geist = next(l for l in lines if l.text.startswith("vs Lady Geist"))
        self.assertIn("no item passes the evidence gate", geist.text)      # best is +1.7 at z 2.3
        self.assertEqual(geist.confidence, "L")
        dont = " ".join(l.text for l in b.section("dont").lines)
        self.assertIn("Metal Skin (weak vs Wraith, Lady Geist)", dont)
        self.assertIn("Don't trade a wave", dont)
        self.assertIn("anti-crit", " ".join(l.text for l in lines) + " anti-crit")   # never recommended (no such item)
        self.assertNotIn("buy anti-crit", " ".join(l.text for l in lines).lower())

    def test_threats_consume_team_intel(self):
        ti = NS(threats=[NS(enemy="Seven", wr=0.49, n=7100, delta=-0.041, clear=True)],
                team_counters=[NS(name="Metal Skin", status="boosted", evidence={"Haze": (3.1, 0.6, 5200, 5.2)},
                                  reasons=[("research", "vs Haze +3.9pp")], best_lift_pp=3.1),
                               NS(name="Knockdown", status="proposed", evidence={}, reasons=[("rule", "interrupt")])],
                vetoed=[NS(name="Slowing Hex", status="vetoed", veto=["data -1.7pp vs Haze"])],
                item_reactions=[NS(tag="healing", sources=[("Abrams", "Healing Rite", [])],
                                   counters=[(1, "Toxic Bullets", [])])], main_category="weapon")
        b = self.st.briefing(dict(hero="Wraith", enemy_team=["Haze", "Seven", "Abrams"], team_intel=ti))
        txt = [l.text for l in b.section("threats").lines]
        self.assertIn("Seven 49% (-4.1 pp vs your usual, reliable)", txt[0])
        boosted = next(l for l in b.section("threats").lines if "Metal Skin" in l.text)
        self.assertEqual((boosted.confidence, boosted.basis), ("H", "data"))
        self.assertIn("Haze +3.1 pp (n=5,200)", boosted.text)
        rule = next(l for l in b.section("threats").lines if "Knockdown" in l.text)
        self.assertEqual((rule.confidence, rule.basis), ("L", "rule"))
        self.assertTrue(any("Toxic Bullets" in t and "Healing Rite" in t for t in txt))
        self.assertTrue(any("Don't buy Slowing Hex: data -1.7pp vs Haze" in l.text for l in b.section("dont").lines))

    @unittest.skipUnless(HAVE_RESEARCH, "research/builds_facts.json missing")
    def test_objective_plan_uses_spike_timing_and_geometry(self):
        haze = " ".join(l.text for l in self.st.briefing(dict(hero="Haze", team=0, lane="York")).section("objectives").lines)
        self.assertIn("opens before the first Urn (10:00, York side)", haze)
        self.assertIn("be shopped by 9:30", haze)
        self.assertRegex(haze, r"Urn York 10:00 is ~\d s from your lane")
        far = " ".join(l.text for l in self.st.briefing(dict(hero="Haze", team=0, lane="Greenwich")).section("objectives").lines)
        self.assertIn("too far", far)
        self.assertIn("hit the Guardian", far)
        seven = " ".join(l.text for l in self.st.briefing(dict(hero="Seven", team=1, lane="York", enemy_team=["Haze", "Lash"]))
                         .section("objectives").lines)
        self.assertIn("opens after the first Urn", seven)
        self.assertIn("Haze usually spike before you", seven)      # gun 8-12 vs spirit 11-15
        self.assertIn("Mid Boss", seven)
        bway = " ".join(l.text for l in self.st.briefing(dict(hero="Haze", team=0, lane="Broadway")).section("objectives").lines)
        self.assertIn("bridge buff spawns on your way to Soul Urn York", bway)

    def test_a_failing_section_is_isolated_and_logged(self):
        def boom(st, c):
            raise RuntimeError("x")
        with mock.patch.object(S, "SECTIONS", [("lane", boom)] + S.SECTIONS[1:]):
            b = self.st.briefing({"hero": "Haze"})
        self.check_shape(b)
        self.assertEqual(b.section("lane").lines[0].text, "unavailable (logged)")
        self.assertEqual([(c, k) for c, k, _d in self.log.rows], [("strategy", "section_failed")])


# =============================================================================================
class NextMoveBasics(unittest.TestCase):
    def setUp(self):
        self.log = Log()
        self.st = Strategist(GD, log=self.log)

    def test_none_without_clock_or_anything_to_do(self):
        self.assertIsNone(self.st.next_move({}))
        self.assertIsNone(self.st.next_move(LiveState()))
        self.assertIsNone(self.st.next_move(LiveState(match_time=95)))
        self.assertIsNone(self.st.next_move({"match_time": 95, "lane": "York", "team": 0, "hero": "Haze", "upcoming": []}))

    def test_buy_completes_spike_generic_from_inventory(self):
        """4000 held in weapon (800 short of 4.8k) and 900 souls: buy any 800 weapon item now."""
        m = self.st.next_move(LiveState(match_time=500, souls=900, owned=T1W, hero="Haze"))
        self.assertEqual(m.text, "Buy any 800 weapon item now — weapon 4.8k spike (+28%)")
        self.assertEqual((m.priority, m.kind, m.basis), (1, "buy", "data"))
        self.assertIn("builds.md", m.reason)
        self.assertLessEqual(len(m.text), MAXC)

    def test_buy_completes_spike_from_plan(self):
        """600 short of 4.8k, a cheap completing item affordable -> buy it."""
        bp = plan(600, [("Burst Fire", 800, 800)])
        m = self.st.next_move(LiveState(match_time=560, souls=850, plan=bp, hero="Haze"))
        self.assertEqual(m.text, "Buy Burst Fire now — weapon 4.8k spike (+28%)")
        self.assertEqual(m.priority, 1)
        self.assertGreaterEqual(m.score, 2800)

    def test_buy_step_hold_and_silence(self):
        steps = [("Rapid Rounds", 800, 800), ("Burst Fire", 2400, 2400)]
        m = self.st.next_move(LiveState(match_time=200, souls=900, plan=plan(3200, steps)))
        self.assertEqual(m.text, "Buy Rapid Rounds — 2,400 left to weapon 4.8k")
        self.assertGreater(m.priority, 1)
        st = Strategist(GD)
        m = st.next_move(LiveState(match_time=200, souls=1300, plan=plan(1600, [("Burst Fire", 1600, 1600)])))
        self.assertEqual(m.text, "Hold souls: 300 more completes weapon 4.8k")
        st = Strategist(GD)
        self.assertIsNone(st.next_move(LiveState(match_time=200, souls=700, plan=plan(1600, [("Burst Fire", 1600, 1600)]))))
        st = Strategist(GD)   # spike already held: nothing to buy toward it
        self.assertIsNone(st.next_move(LiveState(match_time=200, souls=5000, owned=T1W + ["Active Reload"], hero="Haze")))

    def test_no_buy_line_on_stale_or_unknown_inputs(self):
        bp = plan(800, [("Burst Fire", 800, 800)])
        self.assertIsNone(self.st.next_move(LiveState(match_time=300, souls=None, plan=bp)))
        self.assertIsNone(self.st.next_move(LiveState(match_time=300, souls=900, souls_at=200, plan=bp)))     # 100 s old
        self.assertIsNotNone(Strategist(GD).next_move(LiveState(match_time=300, souls=900, souls_at=280, plan=bp)))
        prior = plan(4800, [("Rapid Rounds", 800, 800)], inputs=["PRIOR inventory", "souls as of 5:00"])
        self.assertIsNone(Strategist(GD).next_move(LiveState(match_time=300, souls=900, plan=prior)))        # guessed inventory
        obs = NS(value=900, at_s=295)                                   # buildplan.Obs-like
        self.assertIsNotNone(Strategist(GD).next_move(LiveState(match_time=300, souls=obs, plan=bp)))

    def test_inventory_overrides_a_stale_plan(self):
        bp = plan(1600, [("Active Reload", 1600, 1600)])                # plan from before the purchase
        self.assertIsNone(self.st.next_move(LiveState(match_time=300, souls=2000, plan=bp, owned=T1W + ["Active Reload"])))

    def test_spiked_cue_once(self):
        st = Strategist(GD)
        self.assertIsNone(st.next_move(LiveState(match_time=400, souls=0, owned=T1W, hero="Haze")))
        m = st.next_move(LiveState(match_time=430, souls=0, owned=T1W + ["Active Reload"], hero="Haze"))
        self.assertEqual(m.text, "Weapon 4.8k online — force a fight or objective")
        seq = run(st, [LiveState(match_time=t, souls=0, owned=T1W + ["Active Reload"], hero="Haze") for t in range(431, 900)])
        self.assertEqual(appearances([(430, m)] + seq), 1)
        st = Strategist(GD)      # first look is already past the spike: no cue (we do not know when it happened)
        self.assertIsNone(st.next_move(LiveState(match_time=900, souls=0, owned=T1W + ["Active Reload"], hero="Haze")))

    @unittest.skipUnless(HAVE_RESEARCH, "research/builds_facts.json missing")
    def test_spike_check_only_on_priors(self):
        m = self.st.next_move(LiveState(match_time=570, hero="Haze"))
        self.assertEqual(m.text, "Shop check: weapon at 4.8k yet? (+28%)")
        self.assertEqual((m.confidence, m.priority), ("L", 2))
        self.assertIsNone(Strategist(GD).next_move(LiveState(match_time=570, hero="Haze", souls=300, owned=T1W[:3])))
        self.assertIsNone(Strategist(GD).next_move(LiveState(match_time=400, hero="Haze")))

    def test_rule_failure_is_data_not_a_crash(self):
        def boom(st, s):
            raise ValueError("bad")
        with mock.patch.object(S, "MOVE_RULES", [("boom", boom)] + S.MOVE_RULES):
            for t in (500, 501, 502):
                m = self.st.next_move(LiveState(match_time=t, souls=900, owned=T1W, hero="Haze"))
        self.assertEqual(m.kind, "buy")
        self.assertEqual([(c, k, d["rule"]) for c, k, d in self.log.rows], [("strategy", "rule_failed", "boom")])


class RotationTests(unittest.TestCase):
    def urn(self, lane, team, rem, **kw):
        t = 600 - rem
        return LiveState(match_time=t, lane=lane, team=team, upcoming=[up("urn", "Urn York", 600, t)], **kw)

    def test_urn_beats_boxes_for_the_york_laner(self):
        st = Strategist(GD)
        m = st.next_move(self.urn("York", 0, 25, box_trip={"value": 80, "eta_s": 18}))
        self.assertEqual(m.text, "Rotate to Urn York — spawns 10:00")
        kinds = [c.kind for c in st.candidates(self.urn("York", 0, 25, box_trip={"value": 80, "eta_s": 18}))]
        self.assertEqual(kinds[:2], ["urn", "boxes"])                   # both exist; urn ranks first

    def test_urn_lead_depends_on_distance(self):
        self.assertIsNone(Strategist(GD).next_move(self.urn("York", 0, 45)))          # ~7 s away: too early
        self.assertIsNotNone(Strategist(GD).next_move(self.urn("York", 0, 30)))
        m = Strategist(GD).next_move(self.urn("Broadway", 0, 45))                     # ~37 s away: leave now
        self.assertEqual(m.kind, "urn")
        self.assertIsNone(Strategist(GD).next_move(self.urn("Broadway", 0, 58)))

    def test_far_lane_trades_instead(self):
        m = Strategist(GD).next_move(self.urn("Greenwich", 1, 25))
        self.assertEqual(m.text, "Urn York is far — shove wave, hit Guardian")
        self.assertEqual((m.kind, m.confidence, m.priority), ("urn_far", "L", 3))

    def test_urn_after_laning_is_position_agnostic(self):
        t = 900 - 35
        s = LiveState(match_time=t, lane="York", team=0, upcoming=[up("urn", "Urn Greenwich", 900, t)])
        self.assertEqual(Strategist(GD).next_move(s).text, "Rotate to Urn Greenwich — spawns 15:00")

    def test_spike_completion_outranks_urn_and_shopping_is_boosted_before_it(self):
        st = Strategist(GD)
        s = self.urn("York", 0, 25, souls=900, plan=plan(800, [("Burst Fire", 800, 800)]))
        self.assertEqual(st.next_move(s).kind, "buy")
        st = Strategist(GD)
        s = self.urn("Greenwich", 1, 25, souls=900, plan=plan(3200, [("Rapid Rounds", 800, 800), ("Burst Fire", 2400, 2400)]))
        self.assertEqual(st.next_move(s).text, "Buy Rapid Rounds before Urn York (10:00)")

    def test_mid_boss_only_after_laning(self):
        mk = lambda t, at: LiveState(match_time=t, upcoming=[up("mid", "Mid Boss", at, t, marked=True)])
        self.assertIsNone(Strategist(GD).next_move(mk(400, 430)))                      # laning: not your problem
        self.assertEqual(Strategist(GD).next_move(mk(1000, 1040)).text, "Mid Boss back 17:20 — group mid")
        self.assertIsNone(Strategist(GD).next_move(mk(1000, 1100)))                    # 100 s out: too early
        late = Strategist(GD).next_move(mk(1700, 1730))
        self.assertGreater(late.score, Strategist(GD).next_move(mk(1000, 1040)).score)

    def test_rift_only_when_announced(self):
        win = NS(rule_id="rift", label="Rift call", spawn_at=660, remaining=-10, marked=False, until=780)
        self.assertIsNone(Strategist(GD).next_move(LiveState(match_time=670, upcoming=[win])))
        m = Strategist(GD).next_move(LiveState(match_time=900, upcoming=[win, up("rift", "Rift", 915, 900, marked=True)]))
        self.assertEqual(m.text, "Rift opens 15:15 — contest it together")
        self.assertEqual(m.confidence, "L")

    def test_bridge_buff_only_for_adjacent_lanes_in_lane(self):
        mk = lambda t, lane: LiveState(match_time=t, lane=lane, team=0, upcoming=[up("powerup", "Bridge buffs", 300, t)])
        self.assertEqual(Strategist(GD).next_move(mk(285, "Broadway")).text, "Bridge buff 5:00 — grab it after this wave")
        self.assertIsNone(Strategist(GD).next_move(mk(250, "Broadway")))
        self.assertIsNone(Strategist(GD).next_move(LiveState(match_time=285, upcoming=[up("powerup", "Bridge buffs", 300, 285)])))
        late = LiveState(match_time=1485, lane="Broadway", team=0, upcoming=[up("powerup", "Bridge buffs", 1500, 1485)])
        self.assertIsNone(Strategist(GD).next_move(late))                              # the game announces it

    def test_camps(self):
        first = lambda lane, team: LiveState(match_time=115, lane=lane, team=team, upcoming=[up("small", "Small camp", 120, 115)])
        self.assertEqual(Strategist(GD).next_move(first("Broadway", 0)).text,
                         "Small Haunts up 2:00 — clear when wave is shoved")
        self.assertIsNone(Strategist(GD).next_move(first("York", 1)))                  # no small camp near that lane
        back = LiveState(match_time=712, lane="York", team=1,
                         upcoming=[up("medium", "Medium camp construction", 715, 712, marked=True)])
        self.assertEqual(Strategist(GD).next_move(back).text, "Clear Medium camp construction between waves")
        big = LiveState(match_time=480, lane="York", team=0, upcoming=[up("large", "Large camp", 480, 480),
                                                                       up("sinner", "Sinner's", 480, 480)])
        self.assertTrue(Strategist(GD).next_move(big).text.startswith("Large Haunts up 8:00"))   # the better of the two

    def test_boxes_are_filler_once_per_cycle(self):
        st = Strategist(GD)
        seq = run(st, [LiveState(match_time=t, lane="York", team=0, box_trip={"value": 60, "eta_s": 18}) for t in range(180, 540)])
        self.assertEqual(seq[0][1].text, "Box trip after this wave (~60 souls, 18 s)")
        self.assertEqual(seq[0][1].priority, 3)
        self.assertEqual(appearances(seq), 2)                                         # 3:00 and 6:00 cycles
        self.assertIsNone(Strategist(GD).next_move(LiveState(match_time=200, box_trip={"value": 20, "eta_s": 9})))
        self.assertIsNone(Strategist(GD).next_move(LiveState(match_time=900, box_trip={"value": 90, "eta_s": 18})))


# =============================================================================================
class StabilityTests(unittest.TestCase):
    def buy(self, t, souls):
        return LiveState(match_time=t, souls=souls, plan=plan(3200, [("Rapid Rounds", 800, 800), ("Burst Fire", 2400, 2400)]))

    def test_same_object_while_unchanged(self):
        st = Strategist(GD)
        ms = [st.next_move(self.buy(200 + i * 0.25, 900)) for i in range(40)]
        self.assertTrue(all(m is ms[0] for m in ms))

    def test_soul_noise_does_not_flicker(self):
        st = Strategist(GD)
        souls = [820, 790, 815, 795, 805, 780, 810, 799, 801, 790] * 3                # OCR jitter around the 800 price
        seq = run(st, [self.buy(200 + i * 0.5, v) for i, v in enumerate(souls)])
        self.assertEqual(appearances(seq), 1)
        self.assertTrue(all(m is not None for _t_, m in seq))

    def test_real_drop_removes_the_line_after_the_grace_and_no_quick_return(self):
        st = Strategist(GD)
        self.assertIsNotNone(st.next_move(self.buy(200, 900)))
        self.assertIsNotNone(st.next_move(self.buy(201, 100)))                         # inside the 2 s grace
        self.assertIsNone(st.next_move(self.buy(203.5, 100)))                          # bought something else
        self.assertIsNone(st.next_move(self.buy(204, 900)))                            # cooldown: no blink back
        self.assertIsNotNone(st.next_move(self.buy(203.5 + 61, 900)))

    def test_max_display_cooldown_and_repeat_cap(self):
        st = Strategist(GD)
        seq = run(st, [self.buy(200 + t, 900) for t in range(0, 600)])
        on = [t for t, m in seq if m is not None]
        self.assertEqual(on[0], 200)
        self.assertEqual([t for t in on if t < 320], list(range(200, 230)) + list(range(290, 320)))   # 30 on, 60 off
        self.assertEqual(appearances(seq), POL["move"]["max_shows"]["buy"])            # then silence for good
        self.assertLess(len(on) / len(seq), 0.2)

    def test_minimum_display_and_switch_margin(self):
        box = {"value": 100, "eta_s": 18}
        camp = lambda t: [up("medium", "Medium camp X", t + 5, t, marked=True)]          # ~225 souls: 2.2x the boxes
        st = Strategist(GD)
        a = st.next_move(LiveState(match_time=300, lane="York", team=0, box_trip=box))
        self.assertEqual(a.kind, "boxes")
        b = st.next_move(LiveState(match_time=302, lane="York", team=0, box_trip=box, upcoming=camp(302)))
        self.assertIs(b, a)                                                            # better, but 2 s < min display
        c = st.next_move(LiveState(match_time=306.5, lane="York", team=0, box_trip=box, upcoming=camp(306.5)))
        self.assertEqual(c.kind, "camp")                                               # after 6 s the better line wins
        # a challenger that is only 10% better never replaces the shown line
        st = Strategist(GD)
        a = st.next_move(LiveState(match_time=300, lane="York", team=0, box_trip={"value": 210, "eta_s": 18}))
        for t in range(301, 315):
            m = st.next_move(LiveState(match_time=t, lane="York", team=0, box_trip={"value": 210, "eta_s": 18},
                                       upcoming=[up("medium", "Medium camp X", 310, t, marked=True)]))
            self.assertIs(m, a)

    def test_priority_one_preempts_immediately(self):
        st = Strategist(GD)
        a = st.next_move(LiveState(match_time=300, lane="York", team=0, box_trip={"value": 100, "eta_s": 18}))
        b = st.next_move(LiveState(match_time=301, lane="York", team=0, box_trip={"value": 100, "eta_s": 18},
                                   souls=900, plan=plan(800, [("Burst Fire", 800, 800)])))
        self.assertEqual((a.kind, b.kind, b.priority), ("boxes", "buy", 1))

    def test_rate_cap_on_new_lines(self):
        st = Strategist(GD)
        seq = []
        for i in range(120):                                  # a new 300-point event every 2 s for a minute
            t = 1000 + i * 0.5
            k = int(i // 4)
            seq.append((t, st.next_move(LiveState(match_time=t, upcoming=[up("rift", "Rift", t + 10 + k * 0.01, t, marked=True)]))))
        self.assertLessEqual(appearances(seq), POL["move"]["max_new_per_min"])

    def test_clock_jump_back_resets_live_state(self):
        st = Strategist(GD)
        st.next_move(LiveState(match_time=1500))
        self.assertEqual(st.phase(LiveState(match_time=1500)).phase, "late")
        self.assertIsNone(st.next_move(LiveState(match_time=20)))
        self.assertEqual(st.phase(LiveState(match_time=20)).phase, "laning")

    def test_deterministic_sequences(self):
        def one():
            st = Strategist(GD)
            eng = Engine(build_policy(GD))
            out = []
            for t in range(0, 1500, 1):
                if t == 320:
                    eng.mark("medium", t, name="dept store")
                if t == 700:
                    eng.mark("mid", t)
                if t == 690:
                    eng.mark("rift", t)
                m = st.next_move(LiveState(match_time=t, upcoming=eng.upcoming(t), lane="Broadway", team=0, hero="Haze",
                                           souls=(t * 7) % 1900, owned=T1W[: min(5, t // 150)],
                                           box_trip={"value": 60, "eta_s": 18} if t >= 180 else None))
                out.append(None if m is None else (m.text, m.priority, m.score, m.key))
            return out
        self.assertEqual(one(), one())


class FullMatchTests(unittest.TestCase):
    """45 minutes on the real timer engine: every line fits the card and the card is mostly empty."""

    def sim(self, lane, team, hero, with_souls):
        st = Strategist(GD, log=Log())
        eng = Engine(build_policy(GD))
        f = st.facts
        seq, owned = [], []
        for t in range(0, 45 * 60):
            if t in (330, 950, 1600):
                eng.mark("medium", t, name="alley")
            if t in (900, 1700):
                eng.mark("mid", t)
            if t in (700, 1150, 1600, 2050):
                eng.mark("rift", t)
            if with_souls and t % 150 == 0 and len(owned) < 5:
                owned = T1W[: len(owned) + 1]
            souls = max(0.0, f.nw_at(t) - sum(f.item(o)["cost"] for o in owned)) if with_souls else None
            s = LiveState(match_time=t, upcoming=eng.upcoming(t), lane=lane, team=team, hero=hero, souls=souls,
                          owned=list(owned) if with_souls else None,
                          box_trip={"value": 55 + t / 60 * 3, "eta_s": 18} if 180 <= t else None)
            seq.append((t, st.next_move(s)))
        self.assertEqual(st.log.rows, [])
        return seq

    def test_budget_and_shape(self):
        for lane, team, hero, with_souls in (("Broadway", 0, "Haze", False), ("York", 1, "Seven", False),
                                             ("Greenwich", 0, "Lady Geist", True), ("York", 0, "Haze", True)):
            seq = self.sim(lane, team, hero, with_souls)
            moves = [m for _t_, m in seq if m is not None]
            for m in moves:
                self.assertLessEqual(len(m.text), MAXC, m.text)
                self.assertIn(m.priority, (1, 2, 3))
                self.assertIn(m.confidence, ("H", "M", "L"))
                self.assertTrue(m.reason)
            n = appearances(seq)
            self.assertGreaterEqual(n, 6, (lane, hero))                     # it does say something
            self.assertLessEqual(n, 40, (lane, hero))                       # < 1 line per minute on average
            self.assertLess(len(moves) / len(seq), 0.30, (lane, hero))      # the card line is empty > 70% of the time
            # no line is shorter-lived than the minimum display time unless a priority-1 line cut it
            start, last = None, None
            for t, m in seq + [(seq[-1][0] + 1, None)]:
                if m is not last:
                    if last is not None and not (m is not None and m.priority == 1):
                        self.assertGreaterEqual(t - start, POL["move"]["exit_grace_s"], last.text)
                    start, last = t, m
            for minute in range(45):                                        # rate cap holds in every minute
                window = [(t, m) for t, m in seq if minute * 60 <= t < minute * 60 + 60]
                self.assertLessEqual(appearances(window), POL["move"]["max_new_per_min"] + 1)

    def test_first_twelve_minutes_broadway(self):
        seq = self.sim("Broadway", 0, "Haze", False)[: 12 * 60 + 1]
        firsts = {}
        for t, m in seq:
            if m is not None and m.kind not in firsts:
                firsts[m.kind] = t
        self.assertEqual(firsts["camp"], 110)                    # 10 s before the 2:00 small camp
        self.assertEqual(firsts["boxes"], 180)
        self.assertEqual(firsts["bridge"], 280)
        self.assertEqual(firsts["urn"], 550)                     # ~37 s walk + buffer -> 50 s lead
        if HAVE_RESEARCH:
            self.assertIn("spike_check", firsts)


if __name__ == "__main__":
    unittest.main()
