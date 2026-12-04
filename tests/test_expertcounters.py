"""Expert counter layer: table generation from (mocked) game files, runtime proposals, teamintel integration."""
import json
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from deadlock_timers import expertcounters as X
from deadlock_timers.buildplan import load_facts
from deadlock_timers.routes import load_gamedata
from deadlock_timers.teamintel import TEAM_POLICY, TeamIntelService, decide_counters

GD = load_gamedata()
FACTS = load_facts(GD)
ID = {it["name"]: it["id"] for it in FACTS["items"].values()}
HEROES = {h["name"]: h["id"] for h in GD["heroes"]}
try:
    from rawdata import RAW_OK                 # data/raw present (tests/rawdata.py)
except ImportError:
    from tests.rawdata import RAW_OK


# --------------------------------------------------------------------------------- mocked game files
def _prop(value, label=None, postfix=None):
    return {"value": value, **({"label": label} if label else {}), **({"postfix": postfix} if postfix else {})}


def _ability(cls, name, props, desc="", ult=False, ups=()):
    d = {"desc": desc}
    for i, u in enumerate(ups, 1):
        d[f"t{i}_desc"] = u
    return {"type": "ability", "class_name": cls, "name": name, "properties": props, "description": d,
            "ability_type": "ultimate" if ult else "signature"}


def _item(iid, name, props, slot="vitality", tier=2, cost=1600):
    return {"type": "upgrade", "id": iid, "class_name": "upgrade_" + name.lower().replace(" ", "_"), "name": name,
            "item_slot_type": slot, "item_tier": tier, "cost": cost, "shopable": True, "properties": props,
            "description": {}}


def _hero(hid, name, classes):
    return {"id": hid, "name": name, "player_selectable": True, "disabled": False,
            "items": {f"signature{i}": c for i, c in enumerate(classes, 1)}}


MOCK_ITEMS = [
    _ability("a_drain", "Drain", {"HealingFactor": _prop("70", "Lifesteal", "%"), "Radius": _prop("8m", "Radius", "m")},
             "Drain <b>health</b> from nearby enemies."),
    _ability("a_slam", "Slam", {"StunDuration": _prop(1.5, "Stun Duration", "s")}, "Leap and stun.", ult=True),
    _ability("a_dance", "Dance", {"AbilityDuration": _prop("3.5", "Duration", "s"),
                                  "AbilityChannelTime": _prop("4", "Channel Duration", "s")},
             "Fire at nearby enemies.", ult=True, ups=["", "+50% Bullet Lifesteal", ""]),
    _ability("a_new", "Brand New", {"SilenceDuration": _prop("2", "Silence Duration", "s")}, "Silences."),
    _item(1, "Healcut", {"HealAmpReceivePenaltyPercent": _prop("-35"), "AbilityDuration": _prop("8")}),
    _item(2, "Skin", {"AbilityDuration": _prop("5.0")}, tier=3, cost=3200),
    _item(3, "Barrier", {"VexBarrierCombatBarrier": _prop("325")}),
    _item(4, "Stunner", {"StunDelay": _prop("2"), "AbilityCastRange": _prop("45m")}, slot="spirit", tier=3, cost=3200),
]
MOCK_HEROES = [_hero(10, "Tank", ["a_drain", "a_slam"]), _hero(11, "Gunner", ["a_dance"]),
               _hero(12, "Rookie", ["a_new"]), {"id": 99, "name": "Disabled", "player_selectable": False, "items": {}}]
MOCK_POL = {
    "version": "test", "per_laner": 3, "per_enemy": 2, "laner_weight": 3.0, "threat_weight": 1.5,
    "clear_threat_weight": 2.0,
    "tags": {
        "sustain": {"desc": "self heal", "answers": [
            ("Healcut", 3, "spirit", "cuts healing {HealAmpReceivePenaltyPercent|abs}% for {AbilityDuration}s"),
            ("Gone Item", 2, None, "does not exist")]},
        "lockdown_ult": {"desc": "ult stun", "answers": [("Barrier", 1, None, "{VexBarrierCombatBarrier} barrier"),
                                                         ("Skin", 2, None, "needs {NoSuchProp}")]},
        "channel": {"desc": "channel", "answers": [("Stunner", 3, None, "stuns after {StunDelay}s", {"min": 3.0})]},
        "silence": {"desc": "silence", "answers": [("Barrier", 1, None, "{VexBarrierCombatBarrier} barrier")]},
        "summons": {"desc": "summons", "answers": [], "advice": "kill them"},
    },
    "specific": {"Gunner": [("Skin", "Dance|AbilityDuration", 3, None,
                             "immunity ({AbilityDuration}s) outlasts Dance ({a.AbilityDuration}s)")]},
    "heroes": {
        "Tank": {"sustain": ["Drain|HealingFactor", "Drain|~Drain health"],
                 "lockdown_ult": ["Slam|StunDuration"],
                 "summons": ["Invented Ability|Damage"]},
        "Gunner": {"channel": ["Dance|AbilityChannelTime"], "sustain": ["Dance|T2:Lifesteal", "Dance|T1:Lifesteal"]},
        "Ghost": {"sustain": ["Drain|HealingFactor"]},
    },
    "auto": {"hard_cc": ["StunDuration"], "silence": ["SilenceDuration"], "sustain": ["HealingFactor"],
             "channel": ["AbilityChannelTime"]},
    "auto_channel_min_s": 2.0,
    "auto_ignored": {},
}


def _mock_table():
    return X.build_table(MOCK_ITEMS, MOCK_HEROES, 1234, MOCK_POL, is_shop_item=lambda i: i.get("type") == "upgrade")


class GenerateFromMockedFilesTests(unittest.TestCase):
    def setUp(self):
        self.t = _mock_table()

    def test_evidence_values_come_from_the_files(self):
        tank = self.t["heroes"]["Tank"]
        tags = {r["tag"]: r for r in tank["tags"]}
        self.assertEqual([e["text"] for e in tags["sustain"]["evidence"]],
                         ["Drain: Lifesteal 70%", 'Drain: "Drain health"'])
        self.assertTrue(tags["lockdown_ult"]["evidence"][0]["ult"])
        c = next(c for c in tank["counters"] if c["item"] == "Healcut")
        self.assertEqual((c["why"], c["vs"], c["main"], c["item_id"]), ("cuts healing 35% for 8s", "Drain 70%", "spirit", 1))

    def test_nothing_invented_missing_things_become_problems(self):
        probs = " | ".join(f"{p['where']}: {p['problem']}" for p in self.t["problems"])
        self.assertIn("ability 'Invented Ability' not in the kit", probs)       # no invented abilities
        self.assertNotIn("summons", [r["tag"] for r in self.t["heroes"]["Tank"]["tags"]])
        self.assertIn("item 'Gone Item' is not in the shop", probs)             # no invented items
        self.assertIn("missing property NoSuchProp", probs)                     # no invented item effects
        self.assertIn("T1 upgrade no longer says", probs)
        self.assertIn("Ghost: curated hero is not a selectable hero", probs)
        items = {c["item"] for h in self.t["heroes"].values() for c in h["counters"]}
        self.assertLessEqual(items, {"Healcut", "Skin", "Barrier", "Stunner"})
        self.assertNotIn("Skin", [c["item"] for c in self.t["heroes"]["Tank"]["counters"]])

    def test_upgrade_evidence_condition_and_specific_case(self):
        g = self.t["heroes"]["Gunner"]
        self.assertEqual(g["tags"][1]["evidence"][0]["text"], "Dance T2 upgrade: +50% Bullet Lifesteal")
        spec = next(c for c in g["counters"] if c["tag"] == "specific")
        self.assertEqual(spec["why"], "immunity (5s) outlasts Dance (3.5s)")
        self.assertIn("Stunner", [c["item"] for c in g["counters"]])            # 4s channel >= min 3s
        pol = dict(MOCK_POL, tags=dict(MOCK_POL["tags"], channel={"desc": "c", "answers": [
            ("Stunner", 3, None, "stuns", {"min": 5.0})]}))
        t2 = X.build_table(MOCK_ITEMS, MOCK_HEROES, 1, pol, is_shop_item=lambda i: i.get("type") == "upgrade")
        self.assertNotIn("Stunner", [c["item"] for c in t2["heroes"]["Gunner"]["counters"]])

    def test_new_hero_and_new_ability_surface(self):
        rookie = self.t["heroes"]["Rookie"]                                     # not curated -> automatic tags
        self.assertEqual([(r["tag"], r["basis"]) for r in rookie["tags"]], [("silence", "auto")])
        self.assertEqual([c["item"] for c in rookie["counters"]], ["Barrier"])
        self.assertTrue(any(p["where"] == "Rookie" for p in self.t["problems"]))
        pol = dict(MOCK_POL, heroes=dict(MOCK_POL["heroes"], Tank={"sustain": ["Drain|HealingFactor"]}))
        t2 = X.build_table(MOCK_ITEMS, MOCK_HEROES, 1, pol, is_shop_item=lambda i: i.get("type") == "upgrade")
        self.assertIn(("Tank", "hard_cc", "Slam: Stun Duration 1.5s"),
                      [(u["hero"], u["tag"], u["evidence"]) for u in t2["unreviewed"]])

    def test_deterministic(self):
        a = X.build_table(list(reversed(MOCK_ITEMS)), list(reversed(MOCK_HEROES)), 1234, MOCK_POL,
                          is_shop_item=lambda i: i.get("type") == "upgrade")
        self.assertEqual(json.dumps(a, sort_keys=True), json.dumps(self.t, sort_keys=True))


# --------------------------------------------------------------------------------- the shipped table
class ShippedTableTests(unittest.TestCase):
    def setUp(self):
        X._CACHE.clear()
        self.t = X.load_table()
        self.assertIsNotNone(self.t, "run tools/expert_counters.py")

    def test_every_hero_has_a_tag_with_evidence_and_real_items(self):
        self.assertEqual(set(self.t["heroes"]), set(HEROES))
        self.assertEqual(len(self.t["heroes"]), 44)
        self.assertEqual(self.t["problems"], [])
        for name, h in self.t["heroes"].items():
            self.assertTrue(h["tags"], name)
            for r in h["tags"]:
                self.assertTrue(r["evidence"] and all(e["text"] and e["ability"] for e in r["evidence"]), (name, r["tag"]))
            self.assertTrue(h["counters"] or h["advice"], name)
            for c in h["counters"]:
                it = FACTS["items"].get(str(c["item_id"]))
                self.assertIsNotNone(it, (name, c["item"]))
                self.assertEqual((it["name"], it["slot"], it["cost"]), (c["item"], c["slot"], c["cost"]))
                self.assertNotIn("?", c["why"])
                self.assertIn(c["main"], (None, "weapon", "spirit"))

    def test_table_matches_game_build_and_both_copies_agree(self):
        self.assertEqual(self.t["game_build"], FACTS["client_version"])
        self.assertEqual(json.loads(X.RESEARCH_OUT.read_text()), json.loads(X.PACKAGED_OUT.read_text()))

    def test_known_obvious_counters(self):
        def items(hero, tag=None):
            return [c["item"] for c in self.t["heroes"][hero]["counters"] if tag in (None, c["tag"])]
        self.assertIn("Metal Skin", items("Haze", "specific"))
        self.assertIn("Healbane", items("Abrams", "sustain"))
        self.assertIn("Toxic Bullets", items("Abrams", "sustain"))
        self.assertIn("Knockdown", items("Seven", "channel"))
        self.assertIn("Knockdown", items("Vindicta", "flight"))
        self.assertIn("Unstoppable", items("Dynamo", "lockdown_ult"))
        self.assertNotIn("Knockdown", items("Dynamo", "channel"))               # 2.75s channel < 2s stun delay + margin
        self.assertIn("Cursed Relic", items("Dynamo", "channel"))
        ev = self.t["heroes"]["Abrams"]["tags"][0]["evidence"][0]
        self.assertEqual((ev["ability"], ev["prop"]), ("Siphon Life", "HealingFactor"))

    @unittest.skipUnless(RAW_OK, "data/raw missing")
    def test_shipped_table_is_what_the_generator_produces(self):
        fresh = X.generate()
        self.assertEqual(dict(fresh, generated=None), dict(self.t, generated=None))
        self.assertEqual(fresh["unreviewed"], [])


# --------------------------------------------------------------------------------- runtime proposals
def _c(item, prio, tag, vs, main=None, rank=0, conf="H"):
    it = FACTS["items"][str(ID[item])]
    return {"item": item, "item_id": it["id"], "slot": it["slot"], "tier": it["tier"], "cost": it["cost"], "prio": prio,
            "main": main, "confidence": conf, "tag": tag, "rank": rank, "vs": vs, "evidence": vs, "why": "does it",
            "ult": False}


TABLE = {"schema": 1, "game_build": FACTS.get("client_version"), "heroes": {
    "Haze": {"id": 13, "tags": [{"tag": "gun_carry", "evidence": [{"text": "Bullet Dance: Duration 3.5s"}]}], "advice": [],
             "counters": [_c("Metal Skin", 3, "specific", "Bullet Dance 3.5s", rank=-1),
                          _c("Weapon Shielding", 2, "gun_carry", "Fixation 0.2/stack"),
                          _c("Suppressor", 2, "gun_carry", "Fixation 0.2/stack", main="spirit"),
                          _c("Bullet Resilience", 2, "gun_carry", "Fixation 0.2/stack"),
                          _c("Reactive Barrier", 2, "hard_cc", "Sleep Dagger 2.75s", rank=1)]},
    "Abrams": {"id": 6, "tags": [{"tag": "sustain", "evidence": [{"text": "Siphon Life: Lifesteal 70%"}]}], "advice": [],
               "counters": [_c("Healbane", 3, "sustain", "Siphon Life 70%", main="spirit"),
                            _c("Toxic Bullets", 3, "sustain", "Siphon Life 70%", main="weapon"),
                            _c("Decay", 2, "sustain", "Siphon Life 70%"),
                            _c("Rebuttal", 2, "melee", "Shoulder Charge", rank=1)]},
    "Yamato": {"id": 27, "tags": [{"tag": "cc_immune", "evidence": [{"text": "Shadow Transformation"}]}],
               "advice": ["hold stuns"], "counters": []},
}}
ENEMIES = [(13, "Haze"), (6, "Abrams"), (27, "Yamato"), (2, "Seven")]


class ProposalTests(unittest.TestCase):
    def test_lane_opponent_first_and_category_respected(self):
        props, meta, per, notes = X.proposals(TABLE, FACTS, ENEMIES, "weapon", laners=[6])
        by = {e["enemy"]: e for e in per}
        self.assertEqual([p["item"] for p in by["Abrams"]["picks"]], ["Toxic Bullets", "Rebuttal"])   # no 2nd anti-heal
        self.assertEqual([p["item"] for p in by["Haze"]["picks"]], ["Metal Skin", "Weapon Shielding"])  # 2 non-lane
        self.assertNotIn(ID["Healbane"], props)                         # needs spirit damage, he is a gun hero
        self.assertNotIn(ID["Suppressor"], props)
        self.assertGreater(meta[ID["Toxic Bullets"]]["score"], meta[ID["Metal Skin"]]["score"])       # laner x3
        self.assertEqual(meta[ID["Metal Skin"]]["targets"], {"Haze"})
        self.assertEqual(by["Yamato"]["advice"], ["hold stuns"])
        self.assertEqual(by["Seven"]["note"], "no expert entry for this hero")
        self.assertEqual(notes, [])
        props_s, _, per_s, _ = X.proposals(TABLE, FACTS, ENEMIES, "spirit", laners=[13])
        self.assertIn(ID["Healbane"], props_s)
        self.assertEqual(len({e["enemy"]: e for e in per_s}["Haze"]["picks"]), 3)                     # 3 for a laner

    def test_every_proposal_is_labelled_expert_with_evidence(self):
        props, *_ = X.proposals(TABLE, FACTS, ENEMIES, "weapon", laners=[13])
        for ps in props.values():
            for src, detail, lift in ps:
                self.assertEqual((src, lift), ("expert", 0.0))
                self.assertRegex(detail, r"^vs \w+: .+ -> .+")

    def test_harmful_vs_that_enemy_is_dropped_with_reason_and_next_pick_fills_in(self):
        harm = {(ID["Metal Skin"], 13): "data -4.0pp vs Haze (z=-5.0, n=5000)"}
        props, meta, per, _ = X.proposals(TABLE, FACTS, ENEMIES, "weapon", harmful=harm)
        haze = per[0]
        self.assertNotIn(ID["Metal Skin"], props)
        self.assertEqual(haze["dropped"][0][:2], ("Metal Skin", "data -4.0pp vs Haze (z=-5.0, n=5000)"))
        self.assertEqual([p["item"] for p in haze["picks"]], ["Weapon Shielding", "Reactive Barrier"])

    def test_missing_table_stale_build_and_unknown_items_degrade(self):
        self.assertEqual(X.proposals(None, FACTS, ENEMIES, "weapon")[0], {})
        stale = dict(TABLE, game_build=1)
        self.assertIn("regenerate", " ".join(X.proposals(stale, FACTS, ENEMIES, "weapon")[3]))
        ghost = json.loads(json.dumps(TABLE))
        ghost["heroes"]["Haze"]["counters"][0]["item_id"] = 123456
        props, _, per, _ = X.proposals(ghost, FACTS, ENEMIES, "weapon")
        self.assertNotIn(123456, props)
        self.assertIn("not in the current item data", per[0]["dropped"][0][1])


# --------------------------------------------------------------------------------- teamintel integration
class FakeApi:
    """Mocked api.deadlock-api.com: hero 13 (Haze is the ENEMY here; hero = Infernus 1)."""

    def __init__(self, vs_rows=None):
        self.vs_rows = vs_rows or {}

    def get_meta(self, path, **p):
        if path == "analytics/hero-stats":
            return [{"hero_id": 1, "wins": 50000, "matches": 100000}], None, False
        if path == "analytics/hero-counter-stats":
            return [{"hero_id": 1, "enemy_hero_id": e, "wins": w, "matches_played": 10000}
                    for e, w in ((13, 4300), (6, 5200))], None, False
        if path == "analytics/item-stats":
            if p.get("enemy_hero_ids") is not None:
                return self.vs_rows.get(p["enemy_hero_ids"]), None, False
            return [{"item_id": i, "wins": 5000, "matches": 10000} for i in self.base_ids()], None, False
        return None, None, False

    @staticmethod
    def base_ids():
        return [ID["Metal Skin"], ID["Bullet Resilience"], ID["Spirit Resilience"], ID["Fortitude"]]


def _vs(metal_wr):
    return [{"item_id": i, "wins": int(5000 * (metal_wr if i == ID["Metal Skin"] else 0.5)), "matches": 5000}
            for i in FakeApi.base_ids()]


class TeamIntelIntegrationTests(unittest.TestCase):
    def _run(self, vs_rows=None, hero=1, enemies=(13, 6), laners=(13,), **kw):
        return TeamIntelService(GD, api=FakeApi(vs_rows), expert=TABLE).analyze(hero, list(enemies), list(laners), **kw)

    def test_expert_proposal_without_data_is_labelled_expert(self):
        r = self._run({13: _vs(0.5)})
        self.assertTrue(r.ok, r.note)
        ms = next(t for t in r.team_counters if t.name == "Metal Skin")
        self.assertEqual(ms.status, "proposed")
        counter = next(l for l in r.lines() if l.startswith("COUNTER:"))
        self.assertIn("Metal Skin (expert: Haze Bullet Dance 3.5s", counter)
        self.assertNotIn("pp (data)", counter)
        self.assertTrue(any(l.startswith("vs Haze (lane) expert: Metal Skin [Bullet Dance 3.5s]") for l in r.lines()))
        self.assertTrue(any("expert" == s for s, _ in ms.reasons))

    def test_data_boost_is_labelled_data(self):
        r = self._run({13: _vs(0.6)})
        ms = r.team_counters[0]
        self.assertEqual((ms.name, ms.status), ("Metal Skin", "boosted"))
        self.assertIn("Metal Skin (data +", r.lines()[1])
        self.assertIn("data +", " ".join(r.expert_lines()))

    def test_data_veto_overrides_expert(self):
        r = self._run({13: _vs(0.4)})
        self.assertNotIn("Metal Skin", [t.name for t in r.team_counters])
        v = next(t for t in r.vetoed if t.name == "Metal Skin")
        self.assertEqual(v.status, "vetoed")
        self.assertRegex(v.veto[0], r"^data -\d+\.\dpp vs Haze")
        self.assertIn("expert", [s for s, _ in v.reasons])                       # what was overridden stays visible
        lines = r.lines()
        self.assertTrue(any(l.startswith("AVOID:") and "Metal Skin (vs Haze; though expert:" in l for l in lines))
        haze = next(l for l in lines if l.startswith("vs Haze"))
        self.assertIn("not Metal Skin (data -", haze)
        self.assertIn("Weapon Shielding", haze)                                  # the next expert pick fills in

    def test_data_about_another_enemy_is_a_caveat_not_a_veto(self):
        ms = ID["Metal Skin"]
        props = {ms: [("expert", "vs Haze: Bullet Dance: Duration 3.5s -> immune", 0.0)]}
        avoid = {ms: ["research: avoid vs Wraith"]}
        meta = {ms: {"score": 9.0, "short": "Haze Bullet Dance 3.5s", "targets": {"Haze"}}}
        top, rej, _ = decide_counters(props, {}, avoid, FACTS, "weapon", pol=TEAM_POLICY, expert=meta)
        self.assertEqual([(t.name, t.status, t.caveats) for t in top],
                         [("Metal Skin", "proposed", ["research: avoid vs Wraith"])])
        self.assertEqual(rej, [])
        top, rej, _ = decide_counters(props, {}, {ms: ["research: avoid vs Haze"]}, FACTS, "weapon", expert=meta)
        self.assertEqual((top, rej[0].status), ([], "vetoed"))                   # about the SAME enemy: veto
        top, rej, _ = decide_counters(props, {}, avoid, FACTS, "weapon")         # no expert target: old global veto
        self.assertEqual((top, rej[0].status), ([], "vetoed"))

    def test_research_avoid_vs_that_enemy_drops_the_expert_pick(self):
        svc = TeamIntelService(GD, api=FakeApi(), expert=X.load_table())
        r0 = svc.facts.get("research") or {}
        # the packaged research is only used inside its own patch window (a new gameplay patch drops it:
        # buildplan.research_for); this test is about the veto, so put the facts in that window
        svc.facts = dict(svc.facts, client_version=r0.get("game_build"))
        r = svc.analyze(1, [HEROES["Wraith"]], [HEROES["Wraith"]])
        self.assertNotIn("Metal Skin", [t.name for t in r.team_counters])
        self.assertIn("Metal Skin", [t.name for t in r.vetoed])
        self.assertTrue(any("not Metal Skin (research data: avoid vs Wraith)" in l for l in r.lines()))

    def test_one_anti_heal_per_team_and_by_damage_type(self):
        r = self._run({13: _vs(0.5)}, enemies=(13, 6), laners=(6,))
        ah = [t for t in r.team_counters if t.anti_heal]
        self.assertEqual(len(ah), 1)
        trigger = "spirit" if r.main_category == "spirit" else "bullet"
        self.assertEqual(FACTS["items"][str(ah[0].item_id)]["trigger"], trigger)
        self.assertIn("expert", [s for s, _ in ah[0].reasons])
        self.assertIn("Abrams Siphon Life 70%", ah[0].basis())
        r2 = self._run({13: _vs(0.5)}, enemies=(13, 6), laners=(6,), ally_items=["Healbane"])
        self.assertEqual([t for t in r2.team_counters if t.anti_heal], [])
        dropped = [t for t in r2.vetoed if t.status == "dropped"]
        self.assertTrue(dropped and all(t.anti_heal and "ally has Healbane" in t.veto[0] for t in dropped))

    def test_ranking_lane_opponent_first_then_threat_and_research_adds(self):
        r = self._run({13: _vs(0.5)}, enemies=(13, 6), laners=(6,))
        sc = {t.name: t.expert_score for t in r.team_counters}
        ah = next(t.name for t in r.team_counters if t.anti_heal)
        self.assertEqual(sc[ah], 9.0)                                            # lane Abrams: 3.0 x priority 3
        self.assertEqual(sc["Metal Skin"], 6.0)                                  # Haze 43% WR, clear threat: 2.0 x 3
        ws, rb, ms = ID["Weapon Shielding"], ID["Reactive Barrier"], ID["Metal Skin"]
        props = {i: [("expert", "vs X: a -> b", 0.0)] for i in (ws, rb, ms)}
        props[ms].append(("research", "vs Haze +3.9pp", 3.85))
        meta = {ws: {"score": 2.0, "short": "x", "targets": {"X"}}, rb: {"score": 9.0, "short": "x", "targets": {"X"}},
                ms: {"score": 3.0, "short": "x", "targets": {"X"}}}
        top, _, _ = decide_counters(props, {}, {}, FACTS, "weapon", expert=meta)
        self.assertEqual([t.name for t in top], ["Metal Skin", "Reactive Barrier", "Weapon Shielding"])  # 3 + 3.85 x 3 > 9 > 2
        self.assertIn("expert: x + research +3.9pp", top[0].basis())

    def test_without_table_teamintel_still_works(self):
        r = TeamIntelService(GD, api=FakeApi(), expert=None).analyze(1, [13], [13])
        self.assertTrue(r.ok)
        self.assertEqual(r.expert, [])
        self.assertIn("expert counter table missing", r.note)


if __name__ == "__main__":
    unittest.main()
