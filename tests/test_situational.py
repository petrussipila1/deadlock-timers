"""Situational optimizer: estimator math on synthetic data with KNOWN effects, gates, degradation, export."""
import json
import math
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

try:
    import numpy as np
    import sit_synth as S
    from deadlock_timers.situational import model as M
except ImportError:                                   # training needs numpy; the advisor does not
    np = None

from deadlock_timers.situational import ADVISOR_POLICY, ItemAdvice, SituationalAdvisor, card_line
from deadlock_timers.situational import dataset as D


def _gd(n_items=6, n_heroes=8):
    f = S.facts_for(n_items)
    gd = S.gamedata_for(n_heroes)
    gd["build_facts"] = {"schema": 2, "items": f["items"], "client_version": 1, "research": None, "heroes": {}}
    return gd, f


_CACHE = {}


def _trained(key, **kw):
    if key not in _CACHE:
        gd, f = _gd()
        d = S.make(**kw)
        rows, info = M.estimate(d, f)
        M.shrink_and_select(rows)
        _CACHE[key] = (d, rows, info, M.export(rows, info, d, gd), gd, f)
    return _CACHE[key]


def _row(rows, item, term, outcome="win"):
    return next(r for r in rows if r["item"] == item and r["term"] == term and r["outcome"] == outcome)


@unittest.skipIf(np is None, "numpy not available")
class TestEstimator(unittest.TestCase):
    def test_recovers_known_effects_and_removes_confounding(self):
        # one purchase per match: item 1 +8pp everywhere, item 2 +5pp per healing enemy, item 0 has NO
        # effect but is bought by rich players who win more (confounded)
        d, rows, info, model, gd, f = _trained("fx", n_matches=14000, seed=3, per_match=1,
                                               main={1: 0.08}, tag={2: 0.05})
        r1 = _row(rows, 101, "main")
        self.assertTrue(r1["sig"])
        self.assertAlmostEqual(r1["est"], 0.08, delta=3 * r1["se"] + 0.02)
        self.assertGreater(r1["shrunk"], 0.03)
        self.assertLess(r1["shrunk"], r1["est"] + 1e-9)             # shrunk toward 0, never away
        t2 = _row(rows, 102, "tag:healing")
        self.assertTrue(t2["sig"])
        self.assertAlmostEqual(t2["est"], 0.05, delta=3 * t2["se"] + 0.01)
        # the confounded item: naive comparison shows a big fake edge, the adjusted estimate does not
        buy0 = d["item"] == 0
        naive = d["win"][buy0].mean() - d["win"][~buy0].mean()
        r0 = _row(rows, 100, "main")
        self.assertGreater(naive, 0.03)                              # looks like a +4pp item...
        # ...but relative to the alternatives (which include the truly good items) it is slightly NEGATIVE:
        # truth = 0 - mean effect of the other five = -(0.08 + 0.05 * 0.5) / 5
        self.assertAlmostEqual(r0["est"], -(0.08 + 0.025) / 5, delta=3 * r0["se"])
        self.assertLessEqual(r0["shrunk"], 0.0)
        # standard errors are honest about clustering: > 0 and of the binomial order of magnitude
        self.assertGreater(r1["se"], 0.5 * math.sqrt(0.25 / r1["n"]))

    def test_null_data_gives_no_recommendations(self):
        for seed in (11, 12):
            d, rows, info, model, gd, f = _trained(("null", seed), n_matches=5000, seed=seed, null=True)
            adv = SituationalAdvisor(gd, models_dir=self._save(model))
            for ctx in ({}, {"lead": -3000, "enemy_heroes": [2, 3, 4], "souls": 5000},
                        {"lead": 4000, "enemy_heroes": [5, 6, 7], "enemy_items": {2: [], 3: []}}):
                self.assertEqual([a for a in adv.rank(1, ctx) if a.recommended], [], (seed, ctx))
            self.assertLess(max(abs(r["shrunk"]) for r in rows), 0.02)
            self.assertLessEqual(sum(r["sig"] for r in rows), 2)

    def _save(self, model):
        tmp = tempfile.mkdtemp()
        M.save(model, tmp)
        return tmp

    def test_support_gates(self):
        gd, f = _gd()
        d = S.make(n_matches=1500, seed=5, per_match=2)
        # item 5 is bought plenty of times but only by 3 accounts -> not a candidate (one lucky player)
        buy5 = np.flatnonzero(d["item"] == 5)
        d["player"][buy5] = np.array([7, 8, 9])[np.arange(len(buy5)) % 3]
        pol = dict(M.MODEL_POLICY, min_decisions=100, min_players=50)
        cands = M.candidates(d, pol)
        self.assertNotIn(5, cands)
        self.assertIn(1, cands)
        self.assertEqual(M.candidates(d, dict(pol, min_decisions=10 ** 6)), [])
        # interaction support: with an unreachable threshold every context term is gated and none is exported
        pol2 = dict(pol, int_min_decisions=10 ** 6)
        rows, info = M.estimate(d, f, pol2)
        M.shrink_and_select(rows, pol2)
        self.assertTrue(all(r["gate"] == "support" for r in rows if r["term"] != "main"))
        self.assertTrue(all(not r["sig"] and r["shrunk"] == 0.0 for r in rows if r["term"] != "main"))
        model = M.export(rows, info, d, gd, pol2)
        self.assertTrue(all(it["terms"] == [] for it in model["items"].values()))
        self.assertEqual(model["data"]["gated_out"], sum(1 for r in rows if r["gate"]))
        # too few matches -> no model at all (the advisor then falls back, labelled)
        self.assertIsNone(M.train(d, f, gd, dict(M.MODEL_POLICY, min_matches=10 ** 6))[0])

    def test_multiplicity_and_shrinkage(self):
        rng = np.random.default_rng(0)
        rows = [{"item": i, "outcome": "win", "term": "main", "est": float(z) * 0.01, "se": 0.01, "n": 999,
                 "players": 999, "gate": None} for i, z in enumerate(rng.normal(size=300))]
        taus = M.shrink_and_select(rows)
        self.assertEqual(sum(r["sig"] for r in rows), 0)             # ~15 would pass an uncorrected 5% test
        self.assertLess(taus[("win", "main")], 0.004 ** 2)
        self.assertLess(max(abs(r["shrunk"]) for r in rows), 0.006)
        # a real effect among the noise survives, and is still shrunk
        rows2 = [dict(r, shrunk=0, sig=False) for r in rows] + [
            {"item": 1000 + k, "outcome": "win", "term": "main", "est": 0.06, "se": 0.01, "n": 999, "players": 999,
             "gate": None} for k in range(10)]
        M.shrink_and_select(rows2)
        strong = [r for r in rows2 if r["item"] >= 1000]
        self.assertTrue(all(r["sig"] for r in strong))
        self.assertTrue(all(0.02 < r["shrunk"] < 0.06 for r in strong))
        self.assertLessEqual(sum(r["sig"] for r in rows2 if r["item"] < 1000), 4)     # FDR, not FWER
        # families are corrected separately; gated rows never enter
        rows3 = [{"item": 1, "outcome": "win", "term": "tag:healing", "est": 0.5, "se": 0.01, "n": 1, "players": 1,
                  "gate": "support"}]
        M.shrink_and_select(rows3)
        self.assertFalse(rows3[0]["sig"])

    def test_cluster_robust_se_is_wider_than_naive(self):
        # 40 decisions per player sharing one outcome: the naive SE would be ~sqrt(40) too small
        rng = np.random.default_rng(1)
        g = np.repeat(np.arange(300), 40)
        y = np.repeat(rng.normal(size=300), 40)
        tt = np.repeat(rng.normal(size=300), 40) * 0.5
        th, se = M.effect_fit(y, tt, np.zeros((len(y), 0)), g)
        th2, se2 = M.effect_fit(y, tt, np.zeros((len(y), 0)), np.arange(len(y)))
        self.assertGreater(se[0], 4 * se2[0])


@unittest.skipIf(np is None, "numpy not available")
class TestAdvisor(unittest.TestCase):
    def setUp(self):
        self.d, self.rows, self.info, self.model, self.gd, self.f = _trained(
            "fx", n_matches=14000, seed=3, per_match=1, main={1: 0.08}, tag={2: 0.05})
        self.tmp = tempfile.mkdtemp()
        M.save(self.model, self.tmp)
        self.adv = SituationalAdvisor(self.gd, models_dir=self.tmp)

    def test_full_context(self):
        ctx = {"match_time": 300, "souls": 3000, "owned_items": [], "enemy_heroes": ["Hero2", "Hero3", "Hero4"],
               "enemy_items": None, "lead": 0, "lane_opponents": ["Hero2"]}
        out = self.adv.rank("Hero1", ctx)
        self.assertTrue(out and isinstance(out[0], ItemAdvice))
        top = out[0]
        self.assertEqual((top.item, top.source, top.recommended), ("Item1", "situational", True))
        self.assertGreater(top.win_lb, 0)
        self.assertLess(top.win_lb, top.win_uplift)
        self.assertEqual(top.support, (top.n, top.players))
        self.assertGreaterEqual(top.players, M.MODEL_POLICY["min_players"])
        self.assertIn(top.confidence, ("high", "medium"))
        self.assertEqual(top.basis, "win")
        self.assertIn("Item1", card_line(out))
        # everything after the recommended picks is a LABELLED fallback, never an uplift claim
        for a in out:
            if a.source != "situational":
                self.assertTrue(a.source.startswith("fallback:"))
                self.assertEqual(a.confidence, "none")
                self.assertIsNone(a.win_uplift)

    def test_context_changes_the_answer_with_a_reason(self):
        base = {"souls": 3000, "enemy_heroes": [2, 3, 4], "lead": 0}
        many = self.adv.rank(1, dict(base, enemy_items={2: [], 3: [], 4: []}))       # healing unknown items -> 0
        self.assertNotIn("Item2", [a.item for a in many if a.recommended])
        # fake "healing" threat on Item5 so that enemy inventories carry the tag
        self.adv.facts["items"]["105"]["threat"] = {"healing": ["test"]}
        ctx = dict(base, enemy_items={2: [105], 3: ["Item5"], 4: [105], 5: [105], 6: [105], 7: [105]})
        out = self.adv.rank(1, ctx)
        a2 = next(a for a in out if a.item == "Item2")
        self.assertTrue(a2.recommended)
        self.assertIn("healing enemies", a2.why)
        self.adv.facts["items"]["105"]["threat"] = {}

    def test_partial_context_degrades(self):
        for ctx in (None, {}, {"souls": None}, {"enemy_heroes": ["nobody"]}, {"enemy_items": {}},
                    {"enemy_items": {"Hero2": None}}, {"owned_items": ["??", 101]}, {"lead": None, "souls": 800}):
            out = self.adv.rank(1, ctx)
            self.assertIsInstance(out, list)
            self.assertTrue(self.adv.last_note)
        self.assertIn("lead unknown", self.adv.last_note)
        # owned items are never recommended; unaffordable ones neither
        self.assertNotIn(101, [a.item_id for a in self.adv.rank(1, {"owned_items": ["Item1"], "souls": 5000})])
        self.assertEqual(self.adv.rank(1, {"souls": 100}), [])
        # the main effect needs no context at all
        self.assertEqual(self.adv.rank(1, {})[0].item, "Item1")
        self.assertEqual(self.adv.rank("no such hero", {}), [])

    def test_no_model_falls_back_labelled(self):
        log = []

        class Log:
            def record(self, *a, **k):
                log.append((a, k))
        adv = SituationalAdvisor(self.gd, models_dir=tempfile.mkdtemp(), log=Log())
        self.assertEqual(adv.rank(1, {"souls": 3000}), [])
        self.assertIn("no situational model", adv.last_note)
        self.assertEqual(log[0][0], ("situational", "no_model"))
        self.assertIsNone(adv.coverage()["Hero1"])
        from deadlock_timers.buildplan import Candidate
        out = adv.rank(1, {"souls": 3000, "candidates": [Candidate(103, {0: 0.5}), Candidate(104, {0: 0.1})]})
        self.assertEqual([a.item for a in out], ["Item3", "Item4"])
        self.assertTrue(all(a.source == "fallback:buildplan" and not a.recommended for a in out))
        self.assertEqual(card_line(out), "")
        # a corrupt / wrong-schema file is "no model", not a crash
        d = tempfile.mkdtemp()
        from pathlib import Path
        Path(d, "hero_1.json").write_text("{broken")
        self.assertEqual(SituationalAdvisor(self.gd, models_dir=d).rank(1, {}), [])
        Path(d, "hero_1.json").write_text(json.dumps(dict(self.model, schema=999)))
        self.assertEqual(SituationalAdvisor(self.gd, models_dir=d).rank(1, {}), [])

    def test_mvp_only_edge_is_labelled_and_kept_off_the_card(self):
        from pathlib import Path
        m = json.loads(M.dumps(self.model))
        m["items"] = {"103": {"n": 900, "players": 700, "nw_med": 3000, "terms": [],
                              "main": {"win": [0.0, 0.0, 0.3, False], "mvp": [1.2, 0.3, 4.0, True]}},
                      "104": {"n": 900, "players": 700, "nw_med": 3000, "terms": [],
                              "main": {"win": [-0.4, 0.3, -1.0, False], "mvp": [1.2, 0.3, 4.0, True]}}}
        d = tempfile.mkdtemp()
        Path(d, "hero_1.json").write_text(json.dumps(m))
        out = SituationalAdvisor(self.gd, models_dir=d).rank(1, {"souls": 3000})
        rec = [a for a in out if a.source == "situational"]
        self.assertEqual([(a.item, a.basis, a.confidence, a.recommended) for a in rec],
                         [("Item3", "mvp", "low", False)])                                # 104: win negative
        self.assertIn("MVP-leaning only", rec[0].why)
        self.assertEqual(card_line(out), "")

    def test_export_is_deterministic_and_round_trips(self):
        again = M.export(self.rows, self.info, self.d, self.gd)
        self.assertEqual(M.dumps(again), M.dumps(self.model))
        self.assertEqual(M.load(1, self.tmp), json.loads(M.dumps(self.model)))
        self.assertLess(len(M.dumps(self.model)), 20000)             # SMALL: evaluated instantly offline
        self.assertNotIn("player", M.dumps(self.model).replace("players", ""))   # no account data in the file

    def test_advisor_matches_vectorised_scoring(self):
        s = M.score_rows(self.model, self.d)
        ids = s["ids"]
        m = self.adv.model(1)
        for i in (0, 17, 4242):
            ctx = {"lead": float(self.d["lead"][i]),
                   "enemy_heroes": [self.d["meta"]["hero_ids"][j] for j in self.d["enemy"][i] if j >= 0] + [0] * 0}
            z = self.adv._context_z(m, ctx, [])
            # 3 of 6 enemy slots known in the synthetic data: compare main + lead + timing terms exactly
            for c, iid in enumerate(ids):
                it = m["items"][str(iid)]
                sub = {**it, "terms": [t for t in it["terms"] if t[1] in ("lead", "nw")] + [["win", "nw", 1.5, 0.4, 3.0, True, 99, 99]]}
                u = self.adv._score(m, sub, z, nw=float(self.d["nw"][i]))
                s2 = M.score_rows({**self.model, "items": {str(iid): sub}},
                                  D.subset(self.d, np.arange(len(self.d["win"])) == i))
                self.assertAlmostEqual(u["win"][0], s2["win"][0][0, 0], places=5)
                self.assertAlmostEqual(u["win"][1], s2["win"][1][0, 0], places=5)


class TestDataset(unittest.TestCase):
    FACTS = {"items": {"10": {"id": 10, "name": "A", "cost": 800, "components": [], "slot": "weapon",
                              "threat": {"healing": ["x"]}},
                       "11": {"id": 11, "name": "B", "cost": 1600, "components": [10], "slot": "weapon", "threat": {}},
                       "12": {"id": 12, "name": "C", "cost": 800, "components": [], "slot": "spirit", "threat": {}}}}
    GD = {"heroes": [{"id": i, "name": f"H{i}"} for i in range(1, 13)]}

    def raw(self, mid=5, win="Team0"):
        pl = []
        for s in range(12):
            pl.append({"account_id": 1000 + s, "hero_id": s + 1, "team": "Team0" if s < 6 else "Team1",
                       "assigned_lane": 1 + s % 3 * 0 + (s % 6) // 2 * 0 + (0 if s % 6 < 2 else 3), "kills": 1, "deaths": 1,
                       "assists": 0, "net_worth": 9000, "mvp_rank": 1 if s == 0 else (2 if s == 7 else None),
                       "abandon_match_time_s": 0, "player_rank_initial_display_rank": 55,
                       "items": [{"game_time_s": 100, "item_id": 10, "sold_time_s": 400},
                                 {"game_time_s": 400, "item_id": 11, "sold_time_s": 0},
                                 {"game_time_s": 500, "item_id": 999, "sold_time_s": 0},      # ability: ignored
                                 {"game_time_s": 20, "item_id": 12, "sold_time_s": 0}],        # before min_minute
                       "stats_time_stamp_s": [180, 360, 540, 600],
                       "stats_net_worth": [2400 if s < 6 else 1800, 4200 if s < 6 else 3000, 7000, 9000],
                       "stats_player_damage": [100, 200, 300, 400], "stats_kills": [0, 1, 1, 1],
                       "stats_deaths": [0, 0, 1, 1]})
        return {"match_id": mid, "start_time": "2026-11-27 12:00:00", "winning_team": win, "duration_s": 600,
                "game_mode": "Normal", "not_scored": False, "average_badge": 0, "players": pl}

    def test_compact_and_decisions(self):
        rec, why = D.compact_match(self.raw(), {10, 11, 12})
        self.assertIsNone(why)
        self.assertNotIn("1000", json.dumps(rec))                    # account ids only as salted hashes
        self.assertEqual(len({p["a"] for p in rec["p"]}), 12)
        self.assertEqual(D.compact_match(dict(self.raw(), duration_s=100), {10})[1], "too_short")
        self.assertEqual(D.compact_match(dict(self.raw(), players=[]), {10})[1], "bad_teams")
        self.assertEqual(D.compact_match(dict(self.raw(), game_mode="StreetBrawl"), {10})[1], "not_normal_scored")
        try:
            import numpy  # noqa: F401
        except ImportError:
            self.skipTest("numpy not available")
        d = D.decisions_for(1, [rec], self.FACTS, self.GD)
        self.assertEqual(len(d["win"]), 2)                           # A at 100 s, B at 400 s (C too early, 999 not shop)
        self.assertEqual(list(d["item"]), [0, 1])
        self.assertEqual(list(d["win"]), [1, 1])
        self.assertEqual(list(d["mvp"]), [1, 1])
        self.assertAlmostEqual(d["nw"][0], 600 + (2400 - 600) * 100 / 180)
        self.assertAlmostEqual(d["lead"][0], (1800 - 1200) * 100 / 180)                 # per player
        self.assertEqual(list(d["marg_cost"]), [800, 800])           # B = 1600 - held component A
        self.assertEqual(d["owned"].sum(1).tolist(), [1, 2])         # C held; then C + A (A consumed AT 400 s)
        self.assertEqual(d["tag_healing"].tolist(), [0, 6])          # enemy A: not held BEFORE 100 s; held until consumed at 400 s
        self.assertEqual(sorted(d["enemy"][0].tolist()), [6, 7, 8, 9, 10, 11])
        d7 = D.decisions_for(7, [rec], self.FACTS, self.GD)
        self.assertEqual((int(d7["win"][0]), int(d7["mvp"][0]), int(d7["top3"][0])), (0, 0, 0))
        self.assertEqual(int(D.decisions_for(8, [rec], self.FACTS, self.GD)["top3"][0]), 1)
        self.assertEqual(len(D.decisions_for(99, [rec], self.FACTS, self.GD)["win"]), 0)

    def test_fetch_is_resumable_deduplicated_and_budgeted(self):
        calls = []

        def stream(url, pol, log):
            calls.append(url)
            q = dict(x.split("=") for x in url.split("?")[1].split("&"))
            top = int(q.get("max_match_id", 100))
            ids = [i for i in range(top, top - int(q["limit"]), -1) if i > 80]
            return iter([self.raw(i) for i in ids]), 10.0

        pol = dict(D.DATASET_POLICY, batch=5, part_matches=4)
        with tempfile.TemporaryDirectory() as tmp:
            st = D.MatchStore(tmp)
            r = D.fetch_stream(st, {10, 11, 12}, 1, 7, 123, pol=pol, stream=stream, sleep=lambda s: None)
            self.assertEqual((r["added"], r["stopped"]), (10, "want"))
            self.assertIn("hero_ids=1", calls[0])
            self.assertIn("min_unix_timestamp=123", calls[0])
            self.assertNotIn("max_match_id", calls[0])
            self.assertIn("max_match_id=95", calls[1])
            st2 = D.MatchStore(tmp)                                   # new process: resumes below the cursor
            self.assertEqual(len(st2.ids()), 10)
            r = D.fetch_stream(st2, {10, 11, 12}, 1, 100, 123, pol=pol, stream=stream, sleep=lambda s: None)
            self.assertEqual((r["added"], r["stopped"]), (10, "exhausted"))
            self.assertEqual(sorted(m["id"] for m in D.MatchStore(tmp).matches()), list(range(81, 101)))
            # another stream returning the same matches adds nothing (dedupe), and the budget stops it
            r = D.fetch_stream(st2, {10, 11, 12}, 2, 100, 123, budget_mb=15, pol=pol, stream=stream, sleep=lambda s: None)
            self.assertEqual((r["added"], r["stopped"]), (0, "budget"))
            self.assertEqual(len(list(D.MatchStore(tmp).matches(hero_id=3))), 20)

            def boom(url, pol, log):
                raise ConnectionError("offline")
            r = D.fetch_stream(st2, {10}, 3, 5, 123, pol=pol, stream=boom, sleep=lambda s: None)
            self.assertTrue(r["stopped"].startswith("error"))


if __name__ == "__main__":
    unittest.main()
