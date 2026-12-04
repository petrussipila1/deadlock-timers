"""The card's SHOP list (shop_list.py): vs their heroes, vs their builds, your next buys.

player feedback 2026-11-28: "the 'point out items' is just useless imo, what i mean is showing the items in shop.
Suggestions against enemy heroes / builds is a real value holder but as a list in the shop view."
"""
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace as NS

sys.path.insert(0, str(Path(__file__).resolve().parent))

from deadlock_timers import attention as A  # noqa: E402
from deadlock_timers import shop_list as SL  # noqa: E402
from deadlock_timers.teamintel import Reaction, TeamCounter  # noqa: E402

try:
    import PIL  # noqa: F401
    HAVE_PIL = True
except ImportError:
    HAVE_PIL = False


def pick(item, iid, vs, conf="H"):
    return {"item": item, "item_id": iid, "vs": vs, "confidence": conf, "detail": f"vs X: {vs} -> y"}


def stub_intel():
    """Five enemies: Haze is the lane opponent; Abrams the worst matchup, then Seven, Lash, Wraith."""
    expert = [
        {"enemy": "Wraith", "laner": False, "picks": [pick("Metal Skin", 9, "Card Trick 80")]},
        {"enemy": "Abrams", "laner": False, "picks": [pick("Healbane", 1, "Siphon Life 70%"),
                                                      pick("Toxic Bullets", 2, "Siphon Life 70%")]},
        {"enemy": "Haze", "laner": True, "picks": [pick("Debuff Remover", 3, "Sleep Dagger 3.5s"),
                                                   pick("Return Fire", 4, "Bullet Dance 3.5s"),
                                                   pick("Spirit Shielding", 5, "Fixation")]},
        {"enemy": "Seven", "laner": False, "picks": [pick("Spirit Resilience", 6, "Static Charge 2.5s")]},
        {"enemy": "Lash", "laner": False, "picks": [pick("Reactive Barrier", 7, "Grapple stun", "M")]},
    ]
    tc = [TeamCounter(1, "Healbane", "boosted", [("expert", "x")], best_lift_pp=2.1, anti_heal=True),
          TeamCounter(3, "Debuff Remover", "proposed", [("expert", "x")]),
          TeamCounter(4, "Return Fire", "proposed", [("expert", "x")]),
          TeamCounter(6, "Spirit Resilience", "proposed", [("expert", "x")]),
          TeamCounter(7, "Reactive Barrier", "proposed", [("expert", "x")]),
          TeamCounter(8, "Spirit Sap", "proposed", [("research", "vs Seven +1.4pp (all)")], research_lift_pp=1.4)]
    vetoed = [TeamCounter(9, "Metal Skin", "vetoed", [("expert", "x")], veto=["research: avoid vs Wraith"]),
              TeamCounter(2, "Toxic Bullets", "dropped", [("expert", "x")], veto=["one anti-heal per team"])]
    threats = [NS(enemy="Abrams"), NS(enemy="Seven"), NS(enemy="Lash"), NS(enemy="Wraith"), NS(enemy="Haze")]
    return NS(expert=expert, team_counters=tc, vetoed=vetoed, threats=threats, item_reactions=[])


def seq(*rows):
    out = []
    for name, price, aff, after in rows:
        out.append({"name": name, "price": price, "why": "best value", "affordable": aff, "souls_after": after})
    return out


SEQ = seq(("Healbane", 1600, True, 2400), ("Swift Striker", 800, True, 1600), ("Burst Fire", 3200, False, -1600))
HEAL = Reaction("healing", [("Haze", "Leech", []), ("Haze", "Lifestrike", [])], [(11, "Spirit Burn", [])])
SPIRIT = Reaction("spirit_damage", [("Haze", "Leech", [])], [(12, "Fury Trance", [])])
CC = Reaction("crowd_control", [("Haze", "Lifestrike", []), ("Lash", "Knockdown", [])], [(13, "Debuff Reducer", [])])


class CompositionTests(unittest.TestCase):
    def rows(self, **kw):
        args = dict(ti=stub_intel(), seq=SEQ, blocked=set(), price_of=lambda n: 1250, reactions=[],
                    ability="Skill: max Sleep Dagger → Bullet Dance")
        args.update(kw)
        return SL.build(**args)

    def test_sections_in_order_laner_first_then_threats(self):
        rows = self.rows()
        secs = [r["section"] for r in rows]
        self.assertEqual(secs, sorted(secs, key=["heroes", "builds", "buys", "ability"].index))
        heroes = [r for r in rows if r["section"] == "heroes" and r["kind"] == "item"]
        self.assertEqual([r["hero"] for r in heroes], ["Haze", "Haze", "Abrams", "Seven", "Lash"])
        self.assertEqual([r["item"] for r in heroes[:2]], ["Debuff Remover", "Return Fire"])   # 2 for the laner
        self.assertEqual(rows[-1]["kind"], "ability")

    def test_laning_lists_only_your_lane_opponents(self):
        """player feedback: 'recommends High Velocity Rounds against Vyper ... not against me on my lane'."""
        heroes = [r["hero"] for r in self.rows(laning=True) if r["section"] == "heroes" and r["kind"] == "item"]
        self.assertEqual(set(heroes), {"Haze"})
        after = [r["hero"] for r in self.rows(laning=False) if r["section"] == "heroes" and r["kind"] == "item"]
        self.assertIn("Abrams", after)                     # after laning: the whole team again

    def test_basis_labels_and_vetoed_never_listed(self):
        rows = self.rows()
        by = {r["item"]: r for r in rows if r["kind"] == "item"}
        self.assertEqual(by["Healbane"]["basis"], "data +2.1pp")
        self.assertEqual(by["Debuff Remover"]["basis"], "expert")
        self.assertEqual(by["Reactive Barrier"]["basis"], "expert?")           # unverified mechanism
        self.assertNotIn("Toxic Bullets", by)                                  # dropped (one anti-heal)
        self.assertNotIn("Metal Skin", by)                                     # vetoed vs Wraith ...
        avoid = [r for r in rows if r["kind"] == "avoid"]
        self.assertEqual(avoid[0]["reason"], "Avoid vs Wraith: Metal Skin")    # ... said once, compactly
        self.assertEqual(by["Healbane"]["reason"], "Siphon Life 70%")

    def test_max_enemies_and_per_enemy_limits(self):
        rows = self.rows()
        heroes = {r["hero"] for r in rows if r["section"] == "heroes" and r["kind"] == "item"}
        self.assertLessEqual(len(heroes), SL.SHOP_LIST_POLICY["max_enemies"])
        self.assertNotIn("Wraith", heroes)                                     # 5th enemy (its pick was vetoed too)

    def test_no_duplicates_buy_number_and_top_pick_carried_up(self):
        rows = self.rows()
        names = [r["item"] for r in rows if r["kind"] in ("item", "next")]
        self.assertEqual(len(names), len(set(names)))
        heal = next(r for r in rows if r["item"] == "Healbane")
        self.assertEqual(heal["section"], "heroes")                            # listed once, above ...
        self.assertEqual(heal["n"], 1)                                         # ... carrying its buy number
        self.assertTrue(heal["top"])
        self.assertEqual(sum(r["top"] for r in rows), 1)
        buys = [r for r in rows if r["section"] == "buys"]
        self.assertEqual([(r["item"], r["n"], r["kind"]) for r in buys],
                         [("Swift Striker", 2, "item"), ("Burst Fire", None, "next")])
        self.assertEqual(buys[-1]["to_go"], 1600)
        self.assertIn("next Burst Fire 3,200 — 1,600 to go", [r["text"] for r in rows])
        self.assertEqual(heal["price"], 1600)                                  # the buy order's (discounted) price

    def test_owned_and_components_never_shown(self):
        rows = self.rows(blocked={"healbane", "debuff remover", "swift striker"})
        names = {r["item"] for r in rows if r["item"]}
        self.assertFalse(names & {"Healbane", "Debuff Remover", "Swift Striker"})
        haze = [r["item"] for r in rows if r.get("hero") == "Haze"]
        self.assertEqual(haze, ["Return Fire", "Spirit Shielding"])            # next picks fill in
        self.assertTrue(next(r for r in rows if r["kind"] in ("item", "next") and r["item"] == "Burst Fire"))

    def test_research_counter_aimed_at_a_hero(self):
        ti = stub_intel()
        ti.expert = [e for e in ti.expert if e["enemy"] != "Seven"]
        rows = self.rows(ti=ti)
        sap = next(r for r in rows if r["item"] == "Spirit Sap")
        self.assertEqual((sap["hero"], sap["basis"]), ("Seven", "research +1.4pp"))

    def test_builds_only_when_seen_one_tag_per_item(self):
        self.assertFalse([r for r in self.rows() if r["section"] == "builds"])
        rows = self.rows(reactions=[SPIRIT, HEAL, CC])
        b = [r for r in rows if r["section"] == "builds"]
        # healing -> the team's one anti-heal (Healbane) is already listed above: no second anti-heal row;
        # Leech/Lifestrike answered the sharper tag, so no generic spirit-damage row either
        self.assertEqual([(r["item"], r["reason"]) for r in b], [("Debuff Reducer", "Lash bought Knockdown")])
        ti = stub_intel()
        ti.team_counters = [t for t in ti.team_counters if not t.anti_heal]
        rows = self.rows(ti=ti, reactions=[HEAL])
        b = [r for r in rows if r["section"] == "builds"]
        self.assertEqual((b[0]["item"], b[0]["reason"], b[0]["hero"]),
                         ("Spirit Burn", "Haze bought Leech/Lifestrike", "Haze"))
        self.assertEqual(b[0]["text"], "Spirit Burn 1,250 — Haze bought Leech/Lifestrike")

    def test_row_cap_trims_lowest_priority_first(self):
        many = seq(*[(f"Item {i}", 500, True, 100) for i in range(8)]) + seq(("Big", 6400, False, -3000))
        full = self.rows(seq=many, reactions=[CC])
        self.assertLessEqual(len(full), SL.SHOP_LIST_POLICY["max_rows"])
        rows = self.rows(seq=many, reactions=[CC], pol=dict(SL.SHOP_LIST_POLICY, max_rows=11))
        self.assertEqual(len(rows), 11)
        self.assertEqual(len(full) - 3, 11)                                    # avoid + the 2 extra buys went
        kinds = [r["kind"] for r in rows]
        self.assertNotIn("avoid", kinds)                                       # lowest priority went first
        buys = [r["item"] for r in rows if r["section"] == "buys"]
        self.assertEqual(buys, ["Item 0", "Item 1", "Item 2", "Big"])           # 1-2-3 + the target kept
        self.assertTrue(next(r for r in rows if r["item"] == "Item 0")["top"])
        self.assertTrue(any(r["section"] == "builds" for r in rows))

    def test_no_intel_is_just_the_buy_order(self):
        rows = SL.build(None, SEQ, set(), None, None, "")
        self.assertEqual([r["section"] for r in rows], ["buys"] * 3)
        self.assertEqual(rows[0]["text"], "1 · Healbane 1,600 — best value")


class AttentionShopTests(unittest.TestCase):
    def _v(self, **kw):
        from deadlock_timers.app import View
        base = dict(header="", health=[], toast=[], rows=[], route=[], intel=[], map={}, hidden=False, alerts=[],
                    items=[], clock="8:00", source="locked", toast_kinds=[], build=["Weapon 4.8k spike"])
        base.update(kw)
        return View(**base)

    def test_list_replaces_build_lines_only_in_shop_and_holds_the_accent(self):
        rows = SL.build(stub_intel(), SEQ, set(), lambda n: 1000, [], "")
        out = A.card_view(self._v(), A.Facts(now=480, shop_open=True, shop_list=rows, shop_lines=["1 · X"]),
                          A.new_memory())
        self.assertEqual(out.shop_list, rows)
        self.assertEqual(out.build, [r["text"] for r in rows])               # no spike line, no legend
        self.assertEqual(out.accent, ("shop",))
        self.assertEqual(out.card_lines, 1 + len(rows))
        closed = A.card_view(self._v(), A.Facts(now=480, shop_open=False, shop_list=rows), A.new_memory())
        self.assertEqual((closed.shop_list, closed.build), ([], []))

    def test_an_urgent_timer_keeps_the_accent(self):
        rows = SL.build(stub_intel(), SEQ, set(), lambda n: 1000, [], "")
        it = {"label": "Mid Boss", "time": "0:20", "level": "warn", "remaining": 20, "rule": "mid", "pinned": True,
              "unverified": False}
        out = A.card_view(self._v(items=[it]), A.Facts(now=480, shop_open=True, shop_list=rows), A.new_memory())
        self.assertEqual(out.accent, ("row", 0))


    def test_box_route_hidden_while_shopping(self):
        v = self._v(route=["1. 3 crates (NW 7m)", "18 s trip"])
        f = dict(now=300, trip_up=True, trip_len=1)
        self.assertTrue(A.card_view(v, A.Facts(**f), A.new_memory()).route)
        self.assertEqual(A.card_view(v, A.Facts(shop_open=True, **f), A.new_memory()).route, [])


class RingsDefaultTests(unittest.TestCase):
    def test_rings_off_by_default(self):
        from deadlock_timers import config
        self.assertIs(config.DEFAULTS["shop_rings"], False)
        src = (Path(__file__).resolve().parents[1] / "deadlock_timers" / "overlay.py").read_text(encoding="utf-8")
        self.assertNotIn('"shop_rings", True', src)                           # every read defaults to off


@unittest.skipUnless(HAVE_PIL, "Pillow")
class RenderSmokeTests(unittest.TestCase):
    def test_renders_list_with_and_without_art(self):
        from deadlock_timers import game_icons, hud_render
        rows = SL.build(stub_intel(), SEQ, set(), lambda n: 1250, [CC], "Skill: max Sleep Dagger")
        v = AttentionShopTests._v(self, shop_open=True)
        card = A.card_view(v, A.Facts(now=480, shop_open=True, shop_list=rows), A.new_memory())
        game_icons.register_art("item", {})
        game_icons.register_art("hero", {})
        im = hud_render.render(card, {}, s=1.0)
        self.assertGreater(im.height, 34 * len([r for r in rows if r["kind"] == "item"]))
        from PIL import Image
        import tempfile
        d = Path(tempfile.mkdtemp())
        Image.new("RGBA", (200, 200), (200, 60, 60, 255)).save(d / "a.png")
        game_icons.register_art("item", {"Healbane": d / "a.png"})
        game_icons.register_art("hero", {"Haze": d / "a.png"})
        im2 = hud_render.render(card, {}, s=1.0)
        self.assertEqual(im.size, im2.size)
        self.assertNotEqual(im.tobytes(), im2.tobytes())                    # the art was drawn
        game_icons.register_art("item", {})
        game_icons.register_art("hero", {})


if __name__ == "__main__":
    unittest.main()
