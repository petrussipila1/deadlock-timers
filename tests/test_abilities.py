import json
import random
import tempfile
import unittest
import urllib.parse

from deadlock_timers import abilities as AB
from deadlock_timers.abilities import (ABILITY_POLICY, AbilityAdvisor, Gate, aggregate_players, band_badges,
                                       build_table, card_line, choose, complete, consistent, matchup_test,
                                       max_first, maxed_order, normalize_sql, parse_metadata, sql_query, unlock_order)
from deadlock_timers.routes import load_gamedata

GD = load_gamedata()
INF = 1
HAZE, ABRAMS, WRAITH = 13, 6, 7
N, D, A, U = 491391007, 3516947824, 1593133799, 1142270357     # Infernus: Napalm, Flame Dash, Afterburn, ult
IDS = [N, D, A, U]
NAME = {N: "Napalm", D: "Flame Dash", A: "Afterburn", U: "Concussive Combustion"}

ORDER_A = [A, A, D, D, N, A, U, A, N, D, N, N, D, U, U, U]    # max Afterburn (crowd consensus)
ORDER_D = [A, A, D, D, N, D, U, D, N, A, N, N, A, U, U, U]    # max Flame Dash
ORDER_N2 = [A, A, N, N, D, A, U, A, D, D, N, N, D, U, U, U]   # Afterburn, then Napalm 2nd


def tree_from(pop):
    """pop: [(seq, wins, matches, players)] -> ability-order-tree nodes (prefix aggregates)."""
    nodes = {}
    for seq, w, n, p in pop:
        for i in range(1, len(seq) + 1):
            k = tuple(seq[:i])
            o = nodes.setdefault(k, {"abilities": list(k), "wins": 0, "matches": 0, "players": 0, "losses": 0,
                                     "avg_upgrade_time_s": 0, "total_kills": 0, "total_deaths": 0, "total_assists": 0})
            o["wins"] += w
            o["matches"] += n
            o["players"] += p
    return list(nodes.values())


def maxfirst_rows(pop):
    acc = {}
    for seq, w, n, p in pop:
        o = acc.setdefault(max_first(seq), {"wins": 0, "matches": 0, "players": 0, "losses": 0})
        o["wins"] += w
        o["matches"] += n
        o["players"] += p
    return [dict(o, ability_id=k) for k, o in acc.items()]


BASE_POP = [(ORDER_A, 36000, 73000, 45000), (ORDER_D, 16700, 33300, 20900), (ORDER_N2, 8000, 16000, 9000)]


def sql_rows(per_enemy):
    """per_enemy: {enemy: {"mf": {key: (w, n, p)}, "u12": {key: (w, n, p)}}} -> raw SQL JSON rows."""
    out = []
    for e, d in per_enemy.items():
        for k, (w, n, p) in d.get("mf", {}).items():
            out.append({"enemy": e, "mf": k, "u12": None, "g_u12": 1, "wins": w, "matches": n, "players": p, "mvps": n // 10})
        for k, (w, n, p) in d.get("u12", {}).items():          # unlock pairs within the Afterburn-max arm
            out.append({"enemy": e, "mf": A, "u12": list(k), "g_u12": 0, "wins": w, "matches": n, "players": p,
                        "mvps": n // 10})
    return out


def neutral_enemy(scale=1.0):
    s = lambda w, n, p: (int(w * scale), int(n * scale), int(p * scale))
    return {"mf": {A: s(3000, 6100, 5000), D: s(1400, 2800, 2400), N: s(200, 400, 350)},
            "u12": {(A, D): s(3700, 7400, 6000), (A, N): s(800, 1600, 1400)}}


class Router:
    """Fake fetch: routes API URLs to canned JSON; records calls."""

    def __init__(self, pop=BASE_POP, sql=None, sql_fail=False, metadata=None):
        self.pop, self.sql, self.sql_fail, self.metadata = pop, sql, sql_fail, metadata
        self.calls = []

    def __call__(self, url):
        u = urllib.parse.urlparse(url)
        path = u.path.split("/v1/")[-1]
        q = dict(urllib.parse.parse_qsl(u.query))
        self.calls.append(path)
        if path == "analytics/ability-max-first-stats":
            return maxfirst_rows(self.pop) if q.get("hero_id") == str(INF) else []
        if path == "analytics/ability-order-tree":
            mm = int(q.get("min_matches", 1))
            return [n for n in tree_from(self.pop) if n["matches"] >= mm] if q.get("hero_id") == str(INF) else []
        if path == "sql":
            if self.sql_fail or self.sql is None:
                raise ConnectionError("sql gone")
            return self.sql
        if path == "matches/metadata":
            if self.metadata is None:
                raise ConnectionError("no metadata")
            return self.metadata if "max_match_id" not in q else []
        raise ConnectionError("unexpected " + path)


def advisor(router, **kw):
    gate = Gate(0, 1000, clock=lambda: 0.0, sleep=lambda s: None)
    return AbilityAdvisor(GD, fetch=router, cache_dir=tempfile.mkdtemp(), patch_min_unix=1795716000, sql_gate=gate, **kw)


class PureTests(unittest.TestCase):
    def test_table_from_assets(self):
        heroes = [{"id": 1, "name": "Infernus", "player_selectable": True,
                   "items": {"signature1": "a1", "signature2": "a2", "signature3": "a3", "signature4": "a4"}},
                  {"id": 9, "name": "Off", "player_selectable": False, "items": {}}]
        items = [{"type": "ability", "class_name": f"a{k}", "id": 100 + k, "name": f"Ab{k}",
                  "ability_type": "ultimate" if k == 4 else "signature"} for k in range(1, 5)]
        t = build_table(heroes, items)
        self.assertEqual(list(t), ["1"])
        self.assertEqual([a["name"] for a in t["1"]], ["Ab1", "Ab2", "Ab3", "Ab4"])
        self.assertTrue(t["1"][3]["ult"])

    def test_packaged_gamedata_has_every_hero(self):
        self.assertEqual(len(GD["abilities"]), len(GD["heroes"]))
        self.assertEqual([a["name"] for a in GD["abilities"]["1"]], [NAME[i] for i in IDS])

    def test_sequence_helpers(self):
        self.assertEqual(max_first(ORDER_A), A)
        self.assertEqual(max_first(ORDER_D), D)
        self.assertIsNone(max_first([A, A, D]))
        self.assertEqual(unlock_order(ORDER_N2), [A, N, D, U])
        self.assertEqual(maxed_order(ORDER_A)[:2], [A, N])
        self.assertTrue(consistent([A, A, D], mf=A, unlock=(A, D)))
        self.assertFalse(consistent([A, A, N], mf=A, unlock=(A, D)))
        self.assertFalse(consistent([D, D, D, D], mf=A))

    def test_complete_is_a_legal_full_order(self):
        for pre in ([], [A, A], ORDER_D[:9]):
            seq = complete(pre, IDS, max_first(ORDER_D) if pre == ORDER_D[:9] else A, (A, D))
            self.assertEqual(len(seq), 16)
            self.assertTrue(all(seq.count(a) == 4 for a in IDS))
            self.assertEqual(seq[:len(pre)], pre)

    def test_choose_keeps_consensus_under_noise_and_needs_players(self):
        pol = ABILITY_POLICY
        opts = {A: {"wins": 5050, "matches": 10000, "players": 6000},
                D: {"wins": 2560, "matches": 5000, "players": 3000},       # +0.7 pts: noise
                N: {"wins": 1900, "matches": 3000, "players": 100}}        # 63% but 100 players: excluded
        pick, cons, tests, q = choose(opts, pol)
        self.assertEqual((pick, cons), (A, A))
        self.assertNotIn(N, q)
        opts[D] = {"wins": 2900, "matches": 5000, "players": 3000}          # +7.5 pts: real
        self.assertEqual(choose(opts, pol)[0], D)

    def test_matchup_test_guards_and_shrink(self):
        pol = ABILITY_POLICY
        a = {"wins": 1500, "matches": 2500, "players": 2000}
        b = {"wins": 1250, "matches": 2500, "players": 2000}
        t = matchup_test(a, b, 0.0, pol, 2.5)
        self.assertLess(abs(t["diff"]), abs(t["raw"]))                      # pulled toward d0
        self.assertIsNone(matchup_test(dict(a, players=10), b, 0.0, pol, 2.5))
        self.assertIsNone(matchup_test(dict(a, matches=500), b, 0.0, pol, 2.5))   # below mu_min_matches

    def test_band_badges(self):
        self.assertEqual(band_badges(None), (None, None))
        self.assertEqual(band_badges(0), (None, None))
        self.assertEqual(band_badges(70), (70, None))
        self.assertEqual(band_badges("Phantom"), (80, 106))
        self.assertEqual(band_badges(9), (80, 106))
        self.assertEqual(band_badges((50, 66)), (50, 66))
        self.assertEqual(band_badges("nonsense"), (None, None))

    def test_gate_spacing_and_hourly_cap(self):
        now = [0.0]
        slept = []

        def sleep(s):
            slept.append(s)
            now[0] += s
        g = Gate(33, 3, clock=lambda: now[0], sleep=sleep)
        self.assertTrue(g.acquire(100))
        self.assertTrue(g.acquire(100))
        self.assertAlmostEqual(slept[-1], 33)
        self.assertTrue(g.acquire(100))
        self.assertFalse(g.acquire(100))           # 4th within the hour: would wait ~55 min
        g2 = Gate(33, 10, clock=lambda: now[0], sleep=sleep)
        g2.block(500)
        self.assertFalse(g2.acquire(75))           # a 429 told us to back off

    def test_metadata_parse_and_distinct_players(self):
        def pl(acc, hero, team, lane, items, mvp=None):
            p = {"account_id": acc, "hero_id": hero, "team": team, "assigned_lane": lane, "items_item_id": items}
            if mvp:
                p["mvp_rank"] = mvp
            return p
        m = [{"match_id": 2, "winning_team": "Team0", "match_outcome": "TeamWin", "players": [
                 pl(10, INF, "Team0", 1, [A, 7, A, D, D, N, A, U, A], mvp=1),
                 pl(11, HAZE, "Team1", 1, []), pl(12, ABRAMS, "Team1", 1, []), pl(13, WRAITH, "Team1", 4, [])]},
             {"match_id": 1, "winning_team": "Team0", "match_outcome": "TeamWin", "players": [
                 pl(10, INF, "Team1", 6, [A, A, N, N, D]),
                 pl(14, HAZE, "Team0", 6, [])]}]
        rows = parse_metadata(m, INF, IDS)
        self.assertEqual(sorted(r[0] for r in rows), [ABRAMS, HAZE, HAZE])   # lane opponents only
        agg = aggregate_players(rows)
        haze = [r for r in agg["mf"] if r["enemy"] == HAZE]
        self.assertEqual(sum(r["matches"] for r in haze), 2)
        u = {(r["enemy"], r["key"]): r for r in agg["u12"]}
        self.assertEqual(u[(HAZE, (A, D))]["wins"], 1)
        self.assertEqual(u[(HAZE, (A, N))]["wins"], 0)
        self.assertEqual(u[(HAZE, (A, D))]["mvps"], 1)
        self.assertEqual(u[(HAZE, (A, D))]["players"], 1)

    def test_normalize_sql_and_query(self):
        rows = normalize_sql(sql_rows({HAZE: neutral_enemy()}))
        self.assertTrue(all(isinstance(r["key"], tuple) for r in rows["u12"]))
        self.assertEqual({r["key"] for r in rows["mf"]}, {A, D, N})
        q = sql_query(INF, IDS, 1795716000, 80, 106)
        self.assertIn("hero_id = 1", q)
        self.assertIn("average_badge >= 80", q)
        self.assertIn("GROUPING SETS", q)

    def test_card_line(self):
        self.assertEqual(card_line(None), "")
        r = {"ok": True, "max_first": "Afterburn", "maxed_order": ["Afterburn", "Flame Dash"], "basis": "data"}
        self.assertEqual(card_line(r), "Skill: max Afterburn → Flame Dash")
        r["deviations"] = [{"lb": 0.02, "text": "vs Haze take Napalm 2nd (+3.0 pts, ≥+2.0)"}]
        self.assertEqual(card_line(r), "Skill: max Afterburn → Flame Dash; vs Haze take Napalm 2nd")


class AdvisorTests(unittest.TestCase):
    def test_baseline_is_consensus_with_full_order(self):
        r = advisor(Router()).recommend("Infernus")
        self.assertEqual(r["basis"], "data")
        self.assertEqual(r["max_first"], "Afterburn")
        self.assertEqual(r["order"], [NAME[a] for a in ORDER_A])
        self.assertEqual(r["unlock_order"][:2], ["Afterburn", "Flame Dash"])
        self.assertEqual(r["n"], 73000 + 16000)
        self.assertGreater(r["players"], 800)
        self.assertLess(r["wr_lb"], 36000 / 73000 + 0.01)
        self.assertEqual(r["data_depth"], 16)

    def test_walk_follows_players_who_actually_max_the_choice(self):
        pop = [(ORDER_D, 40000, 80000, 50000), (ORDER_A, 20000, 30000, 20000)]   # A: far better, less played
        r = advisor(Router(pop=pop)).recommend("Infernus")
        self.assertEqual(r["max_first"], "Afterburn")
        self.assertEqual(r["order"], [NAME[a] for a in ORDER_A])
        self.assertIn("over the usual Flame Dash", r["why"])

    def test_completion_unlocks_on_schedule(self):
        seq = complete([], IDS, A, (A, D))
        self.assertEqual(seq[0], A)
        self.assertEqual(unlock_order(seq), [A, D, N, U])
        self.assertLessEqual(seq.index(U), 6)          # ult unlocked by the 7th entry (level 8)
        self.assertEqual(maxed_order(seq)[0], A)
        self.assertEqual(seq[-3:], [U, U, U])

    def test_matchup_without_effect_stays_baseline(self):
        sql = sql_rows({HAZE: neutral_enemy(), ABRAMS: neutral_enemy()})
        r = advisor(Router(sql=sql)).recommend("Infernus", ["Haze", "Abrams"])
        self.assertEqual(r["basis"], "data")
        self.assertEqual(r["deviations"], [])
        self.assertIn("baseline", r["why"])
        self.assertEqual({m["enemy"] for m in r["matchups"]}, {"Haze", "Abrams"})
        self.assertTrue(any("prior (mechanics, not data)" in h for h in r["prior_hints"]))   # Abrams dives

    def test_clear_matchup_effect_deviates(self):
        e = neutral_enemy()
        e["u12"][(A, N)] = (1150, 1600, 1400)          # 72% vs 50%: enormous, many players
        r = advisor(Router(sql=sql_rows({HAZE: e}))).recommend("Infernus", ["Haze"])
        self.assertEqual(r["basis"], "data+matchup")
        self.assertEqual(r["unlock_order"][:2], ["Afterburn", "Napalm"])
        self.assertEqual(r["order"][:4], ["Afterburn", "Afterburn", "Napalm", "Napalm"])
        self.assertEqual(r["n"], 1600)
        self.assertIn("vs Haze take Napalm 2nd", card_line(r))

    def test_matchup_effect_on_few_players_is_ignored(self):
        e = neutral_enemy()
        e["u12"][(A, N)] = (1150, 1600, 40)            # one stack of 40 accounts: not a real effect
        r = advisor(Router(sql=sql_rows({HAZE: e}))).recommend("Infernus", ["Haze"])
        self.assertEqual(r["basis"], "data")

    def test_pure_noise_rarely_deviates(self):
        rnd = random.Random(7)
        hits = 0
        for seed in range(40):
            per = {}
            for enemy in (HAZE, ABRAMS):
                d = {"mf": {}, "u12": {}}
                for kind, arms in (("mf", {A: 6100, D: 2800, N: 400}), ("u12", {(A, D): 7400, (A, N): 1600})):
                    p = {A: 0.49, D: 0.505, N: 0.474, (A, D): 0.495, (A, N): 0.49}
                    for k, n in arms.items():
                        w = sum(rnd.random() < p[k] for _ in range(n))
                        d[kind][k] = (w, n, int(n * 0.85))
                per[enemy] = d
            r = advisor(Router(sql=sql_rows(per))).recommend("Infernus", ["Haze", "Abrams"])
            hits += r["basis"] == "data+matchup"
        self.assertLessEqual(hits, 2)                  # family-wise alpha 0.10, plus min effect

    def test_sql_down_falls_back_to_metadata_sample(self):
        def pl(acc, hero, team, items):
            return {"account_id": acc, "hero_id": hero, "team": team, "assigned_lane": 1, "items_item_id": items}
        meta = [{"match_id": 1000 + i, "winning_team": "Team0", "match_outcome": "TeamWin",
                 "players": [pl(i, INF, "Team0", ORDER_A), pl(10 ** 6 + i, HAZE, "Team1", [])]} for i in range(50)]
        router = Router(sql_fail=True, metadata=meta)
        adv = advisor(router)
        r = adv.recommend("Infernus", ["Haze"])
        self.assertEqual(r["matchup_source"], "metadata")
        self.assertIn("matches/metadata", router.calls)
        self.assertEqual(r["basis"], "data")           # 50 games: far below the guards

    def test_matchup_rows_are_cached_on_disk(self):
        router = Router(sql=sql_rows({HAZE: neutral_enemy()}))
        d = tempfile.mkdtemp()
        gate = Gate(0, 1000, clock=lambda: 0.0, sleep=lambda s: None)
        AbilityAdvisor(GD, fetch=router, cache_dir=d, patch_min_unix=1795716000, sql_gate=gate).recommend("Infernus", ["Haze"])
        n = router.calls.count("sql")
        AbilityAdvisor(GD, fetch=router, cache_dir=d, patch_min_unix=1795716000, sql_gate=gate).recommend("Infernus", ["Haze"])
        self.assertEqual(router.calls.count("sql"), n)

    def test_offline_without_cache_uses_labelled_prior(self):
        r = AbilityAdvisor(GD, allow_network=False, cache_dir=tempfile.mkdtemp(), patch_min_unix=1).recommend(
            "Haze", ["Abrams"])
        self.assertEqual(r["basis"], "prior")
        self.assertEqual(r["max_first"], "Sleep Dagger")
        self.assertEqual(r["unlock_order"][:2], ["Fixation", "Sleep Dagger"])
        self.assertEqual(len(r["order"]), 16)
        self.assertIn("not live data", r["why"])
        self.assertTrue(card_line(r).endswith("(prior)"))

    def test_unknown_hero_and_no_prior(self):
        adv = AbilityAdvisor(GD, allow_network=False, cache_dir=tempfile.mkdtemp())
        self.assertFalse(adv.recommend("Nobody")["ok"])
        r = adv.recommend("Seven")
        self.assertFalse(r["ok"])
        self.assertEqual(r["basis"], "none")
        self.assertEqual(card_line(r), "")

    def test_async_and_prefetch_never_block_caller(self):
        import threading
        done = threading.Event()
        got = {}
        adv = advisor(Router(sql=sql_rows({HAZE: neutral_enemy()})))
        adv.recommend_async("Infernus", ["Haze"], [], None, lambda r: (got.update(r), done.set()))
        self.assertTrue(done.wait(10))
        self.assertTrue(got["ok"])
        res = {}
        t = adv.prefetch_async(["Infernus", "Nobody"], callback=res.update)
        t.join(10)
        self.assertEqual(res, {"ok": 1, "failed": 1})


if __name__ == "__main__":
    unittest.main()
