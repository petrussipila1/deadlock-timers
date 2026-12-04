import json
import random
import unittest

from deadlock_timers import buildplan as bp
from deadlock_timers.buildplan import (BUILD_POLICY, RAW, RESEARCH, Candidate, Obs, Option, bonus_at, bonus_table,
                                       brute_force, build_facts, effective_policy, flow_quality, investment,
                                       load_facts, main_category, make_options, next_threshold, plan, sell_warnings,
                                       solve, validate)
from deadlock_timers.routes import load_gamedata
from deadlock_timers.teamintel import (TEAM_POLICY, TeamIntelService, classify_team, combine_team, decide_counters,
                                       enemy_lifts, gate, item_reactions, patch_min_unix, prefetch, shrink_to_all,
                                       team_policy)

GD = load_gamedata()
FACTS = load_facts(GD)
try:
    from rawdata import RAW_OK                 # data/raw present (tests/rawdata.py)
except ImportError:
    from tests.rawdata import RAW_OK
ID = {it["name"]: it["id"] for it in FACTS["items"].values()}
HAS_RESEARCH = RESEARCH.exists()


def _cands(names, pick=0.5, phase=0):
    return [Candidate(ID[n], {phase: pick}) for n in names]


def _raw(name):
    return json.loads((RAW / name).read_text())


@unittest.skipUnless(RAW_OK, "data/raw missing")
class ExactDataTests(unittest.TestCase):
    def test_bonus_ladder_comes_from_data(self):
        haze = next(h for h in _raw("assets_heroes.json") if h["name"] == "Haze")
        W = bonus_table(FACTS, 13, "weapon")
        self.assertEqual(W, [(r["gold_threshold"], r["bonus"]) for r in haze["cost_bonuses"]["weapon"]])
        self.assertEqual(bonus_at(W, 0), 0)
        self.assertEqual(bonus_at(W, 3199), bonus_at(W, 2400))
        self.assertGreater(bonus_at(W, 4800) - bonus_at(W, 3200), bonus_at(W, 3200) - bonus_at(W, 2400))
        self.assertEqual(next_threshold(W, 3300)[0::2], (4800, 1500))
        self.assertIsNone(next_threshold(W, W[-1][0]))

    def test_single_cost_bonus_table_asserted(self):
        self.assertEqual(FACTS["cost_bonuses"]["distinct"], 1)
        bad = build_facts(_raw("assets_items.json"), [dict(h, cost_bonuses={**h["cost_bonuses"], "weapon": [
            {"gold_threshold": 1, "bonus": 1}]}) if h["name"] == "Haze" else h for h in _raw("assets_heroes.json")],
            research_path=None)
        self.assertEqual(bad["cost_bonuses"]["distinct"], 2)
        self.assertTrue(any("differ" in p for p in validate(bad)))

    def test_normal_mode_item_filter(self):
        raw = _raw("assets_items.json")
        want = [i for i in raw if i.get("type") == "upgrade" and i.get("shopable") and i.get("disabled") is not True
                and i.get("item_tier") <= 4]
        self.assertEqual(sorted(int(k) for k in FACTS["items"]), sorted(i["id"] for i in want))
        self.assertTrue(all(it["tier"] <= 4 and it["cost"] < 9999 for it in FACTS["items"].values()))
        if HAS_RESEARCH:
            self.assertEqual(FACTS["normal_item_count"], FACTS["research"]["normal_item_count"])

    def test_refuses_on_build_mismatch_and_degraded_data(self):
        f = dict(FACTS, client_version=6882)
        self.assertEqual(validate(f, installed_build=6882), [])
        self.assertEqual(validate(f, installed_build=6883), [])          # small patch: API lag tolerated
        p = plan("Haze", [], 900, GD, _cands(["Extended Magazine"]), facts=f, installed_build=6900)
        self.assertFalse(p.ok)
        self.assertIn("NOT RECOMMENDING", p.note)
        self.assertEqual(p.steps, [])
        self.assertTrue(validate({"degraded": True, "cost_bonuses": {}, "note": "x"}))

    def test_investment_sums_held_costs(self):
        inv = investment([ID["Rapid Rounds"], ID["High-Velocity Rounds"], ID["Extra Health"]], FACTS)
        self.assertEqual(inv, {"weapon": 1600, "vitality": 800, "spirit": 0})

    def test_base_hp_uses_boons(self):
        h = FACTS["heroes"]["13"]
        self.assertEqual(bp.base_hp(FACTS, 13, 600), h["max_health"])
        self.assertEqual(bp.base_hp(FACTS, 13, 1100), h["max_health"] + 2 * h["hp_per_boon"])


@unittest.skipUnless(HAS_RESEARCH and RAW_OK, "research/builds_facts.json missing")
class PolicyDriftTests(unittest.TestCase):
    """Defaults in code must equal the research file (no silent drift between the two)."""

    def test_build_policy_matches_research(self):
        self.assertEqual(effective_policy(FACTS), BUILD_POLICY)
        self.assertEqual(FACTS["research"]["version"], BUILD_POLICY["research_version"])
        self.assertEqual(BUILD_POLICY["base_slots"] + BUILD_POLICY["flex_slots"],
                         FACTS["research"]["slots"]["max_total"])

    def test_team_policy_matches_research(self):
        self.assertEqual(team_policy(FACTS), TEAM_POLICY)
        self.assertEqual(patch_min_unix(dict(FACTS, client_version=6882)),
                         FACTS["research"]["policy"]["stats_patch_boundary_unix"])


def _random_options(rng, n):
    owned_comps = [9000 + k for k in range(3)]
    ids = list(range(1, n + 1))
    opts = []
    for i in ids:
        consumes = tuple(sorted(rng.sample(owned_comps, rng.choice([0, 0, 1]))))
        comps = tuple(sorted(set(consumes) | ({rng.choice(ids)} - {i} if rng.random() < 0.25 else set())))
        price = rng.choice([800, 1600, 3200, 6400]) - 800 * len(consumes)
        gain = price + (rng.choice([0, 800]) if consumes else 0)
        opts.append(Option(i, f"i{i}", price, gain, 1 - len(consumes), round(rng.uniform(-200, 4000), 3),
                           consumes, comps, rng.choice([0, 0, 1])))
    return opts


class SolverTests(unittest.TestCase):
    def _obj(self, sel):
        return None if sel is None else (sum(o.price for o in sel), round(sum(o.score for o in sel), 6),
                                         sum(o.slots for o in sel))

    def test_dp_matches_brute_force(self):
        rng = random.Random(7)
        for trial in range(400):
            opts = _random_options(rng, rng.randint(1, 9))
            need = rng.choice([0, 800, 1600, 2400, 3200, 4000, 4800, 9600])
            slots, acts = rng.randint(0, 5), rng.randint(0, 2)
            got = solve(opts, need, slots, free_actives=acts)
            ref = brute_force(opts, need, slots, acts)
            self.assertEqual(self._obj(got), self._obj(ref), (trial, opts, need, slots, acts))
            if got:
                self.assertGreaterEqual(sum(o.gain for o in got), need)
                self.assertLessEqual(sum(o.slots for o in got), slots)
                self.assertLessEqual(sum(o.actives for o in got), acts)

    def test_min_price_first_then_value(self):
        a = Option(1, "T3", 3200, 3200, 1, 500)
        b = Option(2, "T2a", 1600, 1600, 1, 900)
        c = Option(3, "T2b", 1600, 1600, 1, 900)
        d = Option(4, "T4", 6400, 6400, 1, 9000)
        self.assertEqual([o.item_id for o in solve([a, b, c, d], 3200, 5)], [2, 3])
        self.assertEqual([o.item_id for o in solve([a, b, c, d], 3200, 1)], [1])

    def test_active_cap(self):
        a = Option(1, "act", 1600, 1600, 1, 900, actives=1)
        b = Option(2, "act2", 1600, 1600, 1, 900, actives=1)
        c = Option(3, "pas", 3200, 3200, 1, 100)
        self.assertEqual([o.item_id for o in solve([a, b, c], 3200, 5, free_actives=1)], [3])
        self.assertEqual([o.item_id for o in solve([a, b, c], 3200, 5, free_actives=2)], [1, 2])

    def test_infeasible(self):
        self.assertIsNone(solve([Option(1, "x", 800, 800, 1, 1.0)], 1600, 5))
        self.assertEqual(solve([], 0, 0), [])


@unittest.skipUnless(RAW_OK, "data/raw missing")
class UpgradePathTests(unittest.TestCase):
    def test_same_category_upgrade_discount(self):
        opts = make_options("weapon", [ID["Rapid Rounds"]], _cands(["Burst Fire", "Rapid Rounds"]), FACTS)
        bf = next(o for o in opts if o.name == "Burst Fire")
        self.assertEqual((bf.price, bf.gain, bf.slots), (2400, 2400, 0))
        self.assertNotIn("Rapid Rounds", [o.name for o in opts])

    def test_cross_category_upgrade(self):
        sw = make_options("weapon", [ID["Sprint Boots"]], _cands(["Shadow Weave"]), FACTS)[0]
        self.assertEqual((sw.price, sw.gain, sw.slots), (2400, 3200, 0))     # held-item model (unresolved)

    def test_components_of_held_items_not_offered_at_any_depth(self):
        held = [ID["Transcendent Cooldown"]]
        opts = make_options("spirit", held, _cands(["Superior Cooldown", "Compress Cooldown", "Extra Spirit"]), FACTS)
        self.assertEqual([o.name for o in opts], ["Extra Spirit"])
        o = make_options("weapon", [], _cands(["Rapid Rounds", "Burst Fire"]), FACTS)
        self.assertTrue(bp.conflict(o[0], o[1]))

    def test_path_buys_component_first_when_parent_unaffordable(self):
        p = plan("Haze", ["Extended Magazine", "High-Velocity Rounds"], 900, GD, _cands(["Burst Fire"]),
                 facts=FACTS, target_cat="weapon", match_time_s=300)
        self.assertEqual([(s.item, s.price, s.now, s.final) for s in p.steps],
                         [("Rapid Rounds", 800, True, False), ("Burst Fire", 2400, False, True)])
        self.assertEqual(p.steps[-1].invested_after, 4800)
        self.assertEqual(p.total_price, 3200)
        self.assertEqual(p.eta_souls, 2300)
        self.assertTrue(any("full" in u for u in p.unresolved))

    def test_cross_category_plan_notes_unresolved(self):
        p = plan("Haze", ["Sprint Boots", "Close Quarters", "High-Velocity Rounds"], 900, GD,
                 _cands(["Shadow Weave", "Extended Magazine", "Headshot Booster"]), facts=FACTS, target_cat="weapon")
        self.assertEqual(p.total_price, 2400)
        self.assertEqual([s.item for s in p.steps], ["Shadow Weave"])
        self.assertTrue(any("cross-category" in u.lower() for u in p.unresolved))
        self.assertIn("UNRESOLVED", p.note)

    def test_buy_now_is_exact_affordable_prefix(self):
        cands = _cands(["Extended Magazine", "Rapid Rounds", "Headshot Booster", "Monster Rounds",
                        "High-Velocity Rounds", "Close Quarters"])
        p = plan("Haze", [], 1700, GD, cands, facts=FACTS, target_cat="weapon")
        self.assertTrue(p.ok)
        self.assertEqual(p.total_price, 4800)
        now = [s for s in p.steps if s.now]
        self.assertEqual(len(now), 2)
        self.assertEqual(p.steps[: len(now)], now)
        self.assertEqual(p.eta_souls, 3100)

    def test_slots_nine_plus_flex_per_walker(self):
        held = ["Extended Magazine", "Rapid Rounds", "Headshot Booster", "Monster Rounds", "High-Velocity Rounds",
                "Close Quarters", "Extra Health", "Extra Spirit", "Extra Stamina"]
        cands = _cands(["Titanic Magazine", "Burst Fire", "Swift Striker", "Kinetic Dash", "Active Reload"])
        p0 = plan("Haze", held, 0, GD, cands, facts=FACTS, target_cat="weapon")
        self.assertEqual(p0.slots["limit"], 9)
        self.assertTrue(all(not s.final or s.consumes for s in p0.steps))   # full: upgrades only
        p2 = plan("Haze", held, 0, GD, cands, facts=FACTS, target_cat="weapon", walkers_destroyed=Obs(2, 600))
        self.assertEqual(p2.slots["limit"], 11)

    def test_sell_warning_on_threshold_drop(self):
        w = sell_warnings([ID["Rapid Rounds"], ID["High-Velocity Rounds"]], FACTS, 13)
        W = bonus_table(FACTS, 13, "weapon")
        self.assertIn(f"sell Rapid Rounds: +400 souls, weapon +{bonus_at(W, 1600):g} -> +{bonus_at(W, 800):g}", w)

    def test_unknown_items_reported(self):
        p = plan("Haze", ["Not An Item"], 0, GD, _cands(["Extended Magazine"]), facts=FACTS, target_cat="weapon")
        self.assertIn("Not An Item", p.note)


@unittest.skipUnless(RAW_OK, "data/raw missing")
class ScoringTests(unittest.TestCase):
    def test_vitality_is_never_the_rush_category(self):
        cands = _cands(["Extra Health", "Fortitude", "Colossus"], 0.9) + _cands(["Extended Magazine"], 0.05)
        cat, shares, src = main_category(cands, FACTS, 0)
        self.assertEqual((cat, src), ("weapon", "live"))
        self.assertGreater(shares["vitality"], shares["weapon"])

    def test_completion_unlock_value_weapon_spirit(self):
        p = plan("Haze", ["Extended Magazine", "Rapid Rounds"], 0, GD, _cands(["Titanic Magazine", "Burst Fire"]),
                 facts=FACTS, target_cat="weapon")
        W = bonus_table(FACTS, 13, "weapon")
        self.assertEqual(p.target["unlock_souls_eq"],
                         (bonus_at(W, 4800) - bonus_at(W, 1600)) * BUILD_POLICY["souls_per_stat"]["weapon"])

    def test_post_spike_is_value_mode_except_late_spirit(self):
        held = ["Burst Fire", "Titanic Magazine"]           # 4800 weapon
        p = plan("Haze", held, 3500, GD, _cands(["Active Reload", "Extra Health", "Toxic Bullets"]), facts=FACTS,
                 target_cat="weapon")
        self.assertEqual(p.mode, "value")
        self.assertIsNone(p.target)
        self.assertTrue(p.next_buys)
        spirit_t4 = [it["name"] for it in FACTS["items"].values() if it["slot"] == "spirit" and it["tier"] == 4]
        q = plan("Haze", spirit_t4[:4], 0, GD, _cands(spirit_t4[4:9]), facts=FACTS, target_cat="spirit")
        self.assertEqual(q.target["threshold"], BUILD_POLICY["late_spirit_spike"][1])

    def test_dead_end_t1_penalised(self):
        it = FACTS["items"]
        dead = [n for n in ("Restorative Shot", "Extra Regen") if not it[str(ID[n])]["parents"]]
        self.assertTrue(dead)
        comp = "Extended Magazine"
        self.assertTrue(it[str(ID[comp])]["parents"])
        o = {x.name: x for x in make_options("weapon" if it[str(ID[dead[0]])]["slot"] == "weapon" else "vitality",
                                             [], _cands([dead[0]]), FACTS)}
        o2 = make_options("weapon", [], _cands([comp]), FACTS)[0]
        self.assertAlmostEqual(o2.score - o[dead[0]].score, BUILD_POLICY["dead_end_t1_penalty_souls"], places=6)

    def test_phase_window_never_borrows_far_phases(self):
        c = Candidate(1, {0: 0.01, 2: 0.4}, {2: 3.0})
        self.assertEqual(c.own_value(1000, 0), 1000 * (1 + BUILD_POLICY["w_pop"] * 0.01))
        self.assertGreater(c.own_value(1000, 1), c.own_value(1000, 0))


class InputTests(unittest.TestCase):
    @unittest.skipUnless(RAW_OK, "data/raw missing")
    def test_priors_and_stale_inputs_are_labelled(self):
        p = plan("Haze", None, None, GD, _cands(["Extended Magazine"]), facts=FACTS, target_cat="weapon",
                 match_time_s=600)
        self.assertEqual(p.inputs, ["PRIOR inventory", "PRIOR souls", "PRIOR walkers"])
        self.assertTrue(any("PRIOR" in line for line in p.lines()))
        q = plan("Haze", Obs([], 300), Obs(900, 590), GD, _cands(["Extended Magazine"]), facts=FACTS,
                 target_cat="weapon", match_time_s=600)
        self.assertIn("inventory as of 5:00 STALE (300s old)", q.inputs)
        self.assertIn("souls as of 9:50", q.inputs)


class FlowQualityTests(unittest.TestCase):
    F = {"items": {str(i): {"id": i, "name": str(i), "tier": 1, "slot": "weapon", "cost": 800} for i in range(1, 9)}}

    def _flow(self, rng, effect=None, n=20000):
        nodes = []
        for i in range(1, 9):
            p = 0.52 + (effect or {}).get(i, 0.0)
            w = sum(rng.random() < p for _ in range(n))
            nodes.append({"column": 0, "item_id": i, "matches": n, "wins": w, "adjusted_win_rate": w / n,
                          "avg_net_worth_at_buy": 2000})
        nodes.append({"column": 0, "item_id": 99, "matches": 5000, "adjusted_win_rate": 0.6})   # not normal-mode
        return {"nodes": nodes, "reached_per_column": [100000]}

    def test_noise_rarely_gives_a_small_positive_lower_bound(self):
        vals = []
        for seed in range(3, 13):
            q, _ = flow_quality(self._flow(random.Random(seed)), self.F)
            vals += [r["quality"][0] for r in q.values()]
        pos = [v for v in vals if v > 1e-9]
        self.assertLessEqual(len(pos) / len(vals), 0.16)        # 1-SD LCB: ~16% under noise at most
        self.assertTrue(all(v < 0.5 for v in vals))              # and never a meaningful size

    def test_planted_effect_ranks_first_and_filters_recorded(self):
        fl = self._flow(random.Random(4), {5: 0.04})
        fl["nodes"][0]["matches"] = 100                     # too few
        fl["nodes"][1]["avg_net_worth_at_buy"] = 9000       # wealth-extrapolated
        q, filtered = flow_quality(fl, self.F)
        best = max((r["quality"][0], i) for i, r in q.items() if 0 in r["quality"])[1]
        self.assertEqual(best, 5)
        reasons = {i: why for i, _, why in filtered}
        self.assertIn("n=100", reasons[1])
        self.assertIn("wealth", reasons[2])
        self.assertIn("normal-mode", reasons[99])


def _rows(rng, items, n_per, wr, effect=None):
    out = []
    for iid in items:
        p = wr + (effect or {}).get(iid, 0.0)
        w = sum(rng.random() < p for _ in range(n_per))
        out.append({"item_id": iid, "wins": w, "matches": n_per})
    return out


class TeamCombineTests(unittest.TestCase):
    ITEMS = {i: {"name": f"it{i}", "tier": 1 + i % 3, "cost": 800, "slot": "weapon"} for i in range(1, 41)}

    def test_exact_combination_math(self):
        pol = dict(TEAM_POLICY, center_within_tier=False, shrink_k=0, min_matches_vs=1, min_pick_rate=0)
        items = {1: {"name": "x", "tier": 1, "cost": 800}}
        base = [{"item_id": 1, "wins": 5500, "matches": 10000}]
        vs = {10: ([{"item_id": 1, "wins": 600, "matches": 1000}], 0.50),
              20: ([{"item_id": 1, "wins": 260, "matches": 500}], 0.50)}
        (p,) = combine_team(base, vs, 0.50, 20000, items, {10: 2.0, 20: 1.0}, pol)
        l10, l20 = (0.6 - 0.5) - (0.55 - 0.5), (0.52 - 0.5) - (0.55 - 0.5)
        va10, va20, vb = 0.6 * 0.4 / 1000, 0.52 * 0.48 / 500, 0.55 * 0.45 / 10000
        w10, w20 = 2.0 / va10, 1.0 / va20
        t10, t20 = w10 / (w10 + w20), w20 / (w10 + w20)
        self.assertAlmostEqual(p.lift, t10 * l10 + t20 * l20, places=12)
        var = vb + t10 ** 2 * va10 + t20 ** 2 * va20 + 2 * t10 * t20 * pol["overlap_rho"] * (va10 * va20) ** 0.5
        self.assertAlmostEqual(p.se, var ** 0.5, places=12)

    def test_centering_cancels_uniform_enemy_shift(self):
        pol = dict(TEAM_POLICY, shrink_k=0, min_matches_vs=1, min_pick_rate=0)
        items = {i: {"name": str(i), "tier": 1, "cost": 800} for i in (1, 2, 3)}
        base = [{"item_id": i, "wins": 5000, "matches": 10000} for i in (1, 2, 3)]
        vs = {10: ([{"item_id": i, "wins": 580, "matches": 1000} for i in (1, 2, 3)], 0.5)}
        for p in combine_team(base, vs, 0.5, 30000, items, {10: 1.0}, pol):
            self.assertAlmostEqual(p.lift, 0.0, places=12)

    def test_pure_noise_yields_no_team_counters(self):
        rng = random.Random(1234)
        ids = list(self.ITEMS)
        for rep in range(3):
            base = _rows(rng, ids, 20000, 0.52)
            vs = {e: (_rows(rng, ids, 2000, 0.49), 0.49) for e in range(100, 106)}
            buy, weak = classify_team(combine_team(base, vs, 0.52, 100000, self.ITEMS, {e: 1.0 for e in vs}))
            self.assertEqual((buy, weak), ([], []), rep)

    def test_planted_effect_is_found(self):
        rng = random.Random(99)
        ids = list(self.ITEMS)
        base = _rows(rng, ids, 20000, 0.52)
        vs = {e: (_rows(rng, ids, 3000, 0.49, {7: 0.05}), 0.49) for e in range(100, 106)}
        buy, _ = classify_team(combine_team(base, vs, 0.52, 100000, self.ITEMS, {e: 1.0 for e in vs}))
        self.assertEqual([p.item_id for p in buy], [7])


class EnemyGateTests(unittest.TestCase):
    ITEMS = {1: {"tier": 1}, 2: {"tier": 1}, 3: {"tier": 2}}

    def test_enemy_lift_is_tier_normalised(self):
        base = [{"item_id": 1, "wins": 600, "matches": 1000}, {"item_id": 2, "wins": 400, "matches": 1000},
                {"item_id": 3, "wins": 500, "matches": 1000}]
        vs = [{"item_id": 1, "wins": 700, "matches": 1000}, {"item_id": 2, "wins": 300, "matches": 1000},
              {"item_id": 3, "wins": 900, "matches": 1000}]
        lf, _ = enemy_lifts(base, vs, self.ITEMS)
        self.assertAlmostEqual(lf[1][0], (0.7 - 0.5) - (0.6 - 0.5), places=12)
        self.assertAlmostEqual(lf[3][0], 0.0, places=12)       # alone in its tier: a tier-wide shift is no counter
        se = (TEAM_POLICY["deff"] * (0.7 * 0.3 / 1000 + 0.6 * 0.4 / 1000)) ** 0.5
        self.assertAlmostEqual(lf[1][1], se, places=12)

    def test_gate_thresholds(self):
        self.assertEqual(gate(0.02, 0.005, 2000, TEAM_POLICY), 1)
        self.assertEqual(gate(0.02, 0.005, 999, TEAM_POLICY), 0)       # n < 1000
        self.assertEqual(gate(0.008, 0.001, 9000, TEAM_POLICY), 0)     # < 1pp
        self.assertEqual(gate(0.02, 0.01, 9000, TEAM_POLICY), 0)       # z = 2
        self.assertEqual(gate(-0.02, 0.005, 2000, TEAM_POLICY), -1)

    def test_shrink_to_all_rank(self):
        out = shrink_to_all({1: (0.04, 0.01, 1000)}, {1: (0.0, 0.002, 50000)}, 3000)
        self.assertAlmostEqual(out[1][0], 0.04 * 1000 / 4000, places=12)


@unittest.skipUnless(RAW_OK, "data/raw missing")
class DecideCounterTests(unittest.TestCase):
    def test_rules_propose_data_boosts_or_vetoes_and_never_adds(self):
        ms, ar, ext = ID["Metal Skin"], ID["Armor Piercer"], ID["Extended Magazine"]
        props = {ms: [("research", "vs Haze", 3.85)], ar: [("rule", "x", 0.0)]}
        lifts = {13: {ms: (0.03, 0.004, 5000), ar: (-0.02, 0.005, 3000), ext: (0.05, 0.005, 5000)}}
        top, rej, data_only = decide_counters(props, lifts, {}, FACTS, "weapon", names={13: "Haze"})
        self.assertEqual([(t.name, t.status) for t in top], [("Metal Skin", "boosted")])
        self.assertEqual([(t.name, t.status) for t in rej], [("Armor Piercer", "vetoed")])
        self.assertEqual([x[0] for x in data_only], ["Extended Magazine"])       # data alone never recommends

    def test_research_avoid_vetoes(self):
        ms = ID["Metal Skin"]
        top, rej, _ = decide_counters({ms: [("rule", "x", 0)]}, {}, {ms: ["research: avoid vs Wraith"]}, FACTS,
                                      "weapon")
        self.assertEqual(top, [])
        self.assertEqual(rej[0].veto, ["research: avoid vs Wraith"])

    def test_one_anti_heal_per_team_by_damage_type(self):
        ah = [it for it in FACTS["items"].values() if "anti_heal" in it["counter"]]
        props = {it["id"]: [("rule", "vs healing", 0.0)] for it in ah}
        for cat, trig in (("weapon", "bullet"), ("spirit", "spirit")):
            top, rej, _ = decide_counters(props, {}, {}, FACTS, cat)
            chosen = [t for t in top if t.anti_heal]
            self.assertEqual(len(chosen), 1)
            self.assertEqual(FACTS["items"][str(chosen[0].item_id)]["trigger"], trig)
            self.assertTrue(all(t.status == "dropped" for t in rej))
        top, rej, _ = decide_counters(props, {}, {}, FACTS, "weapon", ally_antiheal="Toxic Bullets")
        self.assertEqual([t for t in top if t.anti_heal], [])


@unittest.skipUnless(RAW_OK, "data/raw missing")
class TagTests(unittest.TestCase):
    def test_build_facts_is_deterministic(self):
        ri, rh = _raw("assets_items.json"), _raw("assets_heroes.json")
        a, b = build_facts(ri, rh), build_facts(list(reversed(ri)), rh)
        self.assertEqual(json.dumps(a, sort_keys=True), json.dumps(b, sort_keys=True))

    def test_known_tags_with_evidence(self):
        it = FACTS["items"]
        self.assertIn("HealAmpReceivePenaltyPercent=-40", it[str(ID["Toxic Bullets"])]["counter"]["anti_heal"])
        self.assertIn("BulletLifestealPercent", " ".join(it[str(ID["Bullet Lifesteal"])]["threat"]["healing"]))
        self.assertNotIn("anti_heal", it[str(ID["Cheat Death"])]["counter"])
        self.assertNotIn("disarm", it[str(ID["Unstoppable"])]["counter"])
        self.assertNotIn("silence", it[str(ID["Fury Trance"])]["counter"])
        self.assertNotIn("crowd_control", it[str(ID["Dispel Magic"])]["threat"])
        self.assertIn("reveal", it[str(ID["Stalker"])]["counter"])
        self.assertNotIn("reveal", it[str(ID["Shadow Weave"])]["counter"])
        self.assertEqual(it[str(ID["Healbane"])]["trigger"], "spirit")
        self.assertEqual(it[str(ID["Toxic Bullets"])]["trigger"], "bullet")

    def test_reactions_deterministic_order_invariant_and_timestamped(self):
        e1 = {6: Obs(["Bullet Lifesteal", "Shadow Weave"], 400), 1: ["spirit lifesteal"]}
        e2 = {1: ["Spirit Lifesteal"], 6: Obs(["Shadow Weave", "Bullet Lifesteal"], 400)}
        r1, r2 = item_reactions(e1, FACTS), item_reactions(e2, FACTS)
        self.assertEqual([(r.tag, r.counters) for r in r1], [(r.tag, r.counters) for r in r2])
        tags = {r.tag: r for r in r1}
        self.assertEqual(tags["invisibility"].seen_at, 400)
        self.assertEqual([n for _, n, _ in tags["invisibility"].counters], ["Stalker"])


class OfflineTests(unittest.TestCase):
    class DeadApi:
        def get_meta(self, path, **params):
            return None, None, False

    class CountApi:
        def __init__(self):
            self.calls = []

        def get(self, path, **params):
            self.calls.append((path, params))
            return []

    def test_offline_degrades_without_crash_and_keeps_proposals(self):
        r = TeamIntelService(GD, api=self.DeadApi()).analyze(13, [6, 1], [6], {6: ["Bullet Lifesteal"]})
        self.assertFalse(r.ok)
        self.assertIn("unavailable", r.note)
        if RAW_OK:
            self.assertIn("healing", [x.tag for x in r.item_reactions])
            self.assertTrue(any(t.anti_heal for t in r.team_counters))
        self.assertTrue(r.lines())

    def test_async_reports_through_callback(self):
        import threading
        done, out = threading.Event(), []
        TeamIntelService(GD, api=self.DeadApi()).analyze_async(13, [6], lambda r: (out.append(r), done.set()))
        self.assertTrue(done.wait(10))
        self.assertFalse(out[0].ok)

    @unittest.skipUnless(HAS_RESEARCH, "research facts missing")
    def test_prefetch_uses_patch_window(self):
        api = self.CountApi()
        res = prefetch(GD, [13], api=api, enemies=True)
        n_heroes = len(GD["heroes"])
        self.assertEqual(res["ok"], 2 + 2 + (n_heroes - 1))
        b = patch_min_unix(FACTS)
        self.assertTrue(all(p["min_unix_timestamp"] == b for _, p in api.calls))
        self.assertIsNotNone(b)

    def test_no_network_mode_never_fetches(self):
        import tempfile
        from deadlock_timers.intel import Api
        from deadlock_timers import teamintel
        with tempfile.TemporaryDirectory() as d:
            api = Api(fetch=teamintel._offline_fetch, cache_dir=d)
            self.assertIsNone(api.get("analytics/hero-stats"))


if __name__ == "__main__":
    unittest.main()


class BuildFinderTests(unittest.TestCase):
    def test_lucky_small_build_never_wins(self):
        from deadlock_timers.buildfinder import rank
        rows = [{"hero_build_id": 1, "wins": 3, "matches": 3, "players": 1},          # 100%, one player
                {"hero_build_id": 2, "wins": 60, "matches": 80, "players": 70},       # 75% but tiny
                {"hero_build_id": 3, "wins": 21000, "matches": 40000, "players": 15000},
                {"hero_build_id": 4, "wins": 50000, "matches": 100000, "players": 40000}]
        p0, ranked = rank(rows)
        self.assertEqual([b.build_id for b in ranked], [3, 4])
        self.assertLess(ranked[0].lb, ranked[0].wr)

    def test_players_floor_blocks_one_account_spam(self):
        from deadlock_timers.buildfinder import rank
        rows = [{"hero_build_id": 1, "wins": 900, "matches": 1500, "players": 2},
                {"hero_build_id": 2, "wins": 5000, "matches": 10000, "players": 4000}]
        self.assertEqual([b.build_id for b in rank(rows)[1]], [2])

    def test_noise_build_not_called_better(self):
        from deadlock_timers.buildfinder import rank, FINDER_POLICY
        rows = [{"hero_build_id": i, "wins": 1010 + i, "matches": 2000, "players": 1500} for i in range(10)]
        p0, ranked = rank(rows)
        self.assertTrue(all((b.lb - p0) * 100 < FINDER_POLICY["min_edge_pp"] for b in ranked))


# the player's first match with the shop view (Vindicta, 2026-11-28): (match s, souls, items held)
VINDICTA_MATCH = [(59, 447, ["Rapid Rounds"]), (111, 844, ["Rapid Rounds"]), (275, 3226, ["Rapid Rounds"]),
                  (300, 26, ["Rapid Rounds", "Alchemical Fire"]), (477, 5047, ["Rapid Rounds", "Alchemical Fire"]),
                  (478, 4247, ["Swift Striker", "Alchemical Fire"]), (900, 9000, ["Swift Striker", "Alchemical Fire"])]
VINDICTA_CANDS = ["Rapid Rounds", "Swift Striker", "Burst Fire", "Alchemical Fire", "Close Quarters", "Headshot Booster",
                  "Monster Rounds", "Extended Magazine", "High-Velocity Rounds", "Kinetic Dash", "Long Range",
                  "Titanic Magazine", "Sharpshooter", "Toxic Bullets", "Crippling Headshot", "Extra Stamina",
                  "Extra Health", "Mystic Burst", "Fleetfoot", "Opening Rounds", "Metal Skin"]


@unittest.skipUnless(RAW_OK, "data/raw missing")
class ShopBuyOrderReplayTests(unittest.TestCase):
    """Live feedback: 'shop rings ... didnt go further than rapid rounds, alchemical flask, the upgrade to rapid
    rounds'. The buy order must advance with every purchase, run on past the spike while souls last, and never
    offer a held item or a component of a held upgrade."""

    def setUp(self):
        self.cands = [Candidate(ID[n], {p: 0.5 - i * 0.01 for p in (0, 1, 2, 3)}) for i, n in enumerate(VINDICTA_CANDS)]

    def seq(self, t, souls, held):
        return bp.buy_sequence("Vindicta", held, souls, GD, self.cands, facts=FACTS, match_time_s=t)

    def blocked(self, held):
        ids = [ID[n] for n in held]
        return {FACTS["items"][str(i)]["name"] for i in set(ids) | bp.components_below(ids, FACTS)}

    def test_never_offers_held_items_or_their_components(self):
        for t, souls, held in VINDICTA_MATCH:
            seq = self.seq(t, souls, held)
            self.assertTrue(seq, (t, held))
            self.assertFalse({b.item for b in seq} & self.blocked(held), (t, held, [b.item for b in seq]))

    def test_component_of_held_upgrade_never_bought_on_the_way(self):
        for souls in (0, 300, 900, 2000):
            seq = self.seq(900, souls, ["Swift Striker"])
            self.assertNotIn("Rapid Rounds", [b.item for b in seq], souls)

    def test_order_spends_souls_exactly_and_ends_with_the_next_target(self):
        for t, souls, held in VINDICTA_MATCH:
            seq = self.seq(t, souls, held)
            aff = [b for b in seq if b.affordable]
            self.assertLessEqual(sum(b.price for b in aff), souls)
            self.assertTrue(all(b.affordable for b in seq[:len(aff)]))      # affordable prefix, then the target
            self.assertLessEqual(len(seq) - len(aff), 1)
            if len(seq) > len(aff):
                self.assertGreater(seq[-1].price, souls - sum(b.price for b in aff))
                self.assertEqual(seq[-1].souls_after, souls - sum(b.price for b in aff) - seq[-1].price)

    def test_7_57_goes_past_the_spike(self):
        """5,047 souls holding Rapid Rounds + Alchemical Fire: Swift Striker (800 as an upgrade) completes the
        4.8k spike, and the order keeps going with what the remaining 4,247 buy."""
        seq = self.seq(477, 5047, ["Rapid Rounds", "Alchemical Fire"])
        self.assertEqual((seq[0].item, seq[0].price, seq[0].consumes), ("Swift Striker", 800, ["Rapid Rounds"]))
        aff = [b for b in seq if b.affordable]
        self.assertGreaterEqual(len(aff), 3)
        self.assertGreater(sum(b.price for b in aff), 4000)
        self.assertTrue(any(b.why == "best value" for b in aff))

    def test_plan_advances_through_the_match(self):
        firsts = [self.seq(t, s, h)[0].item for t, s, h in VINDICTA_MATCH]
        self.assertEqual(firsts[0], "Swift Striker")            # 0:59, RR held: not Rapid Rounds again
        self.assertEqual(firsts[2], "Alchemical Fire")
        self.assertEqual(firsts[4], "Swift Striker")
        self.assertNotIn(firsts[5], ("Swift Striker", "Rapid Rounds", "Alchemical Fire"))
        for (t, s, h), f in zip(VINDICTA_MATCH, firsts):          # each purchase leaves the next state's order
            self.assertNotIn(f, h)

    def test_preferred_situational_pick_first_and_paid_for(self):
        seq = bp.buy_sequence("Vindicta", ["Rapid Rounds", "Alchemical Fire"], 5047, GD, self.cands, facts=FACTS,
                              prefer=[("Metal Skin", "win edge", "situational"), ("Rapid Rounds", "x", "situational")],
                              match_time_s=477)
        self.assertEqual((seq[0].item, seq[0].source), ("Metal Skin", "situational"))
        self.assertNotIn("Rapid Rounds", [b.item for b in seq])
        self.assertEqual(seq[1].souls_after, 5047 - seq[0].price - seq[1].price)
