"""Build planner: exact shop arithmetic (EXACT layer) + statistically ranked choices (ESTIMATE layer).

Reference: research/builds.md + research/builds_facts.json (version research-2026-11-29, build 6882).

EXACT layer - every number comes from the game files (data/raw, or gamedata["build_facts"]):
  * cost_bonuses (assets_heroes.json): ONE table for all selectable heroes (asserted - refuse otherwise).
    Cumulative step function over souls HELD per category. Units (research 2.1): weapon = % weapon
    damage, vitality = % of BASE max HP (starting HP + boons x HP/boon), spirit = flat spirit power.
  * normal-mode items: type=='upgrade' and shopable and disabled is not True and item_tier<=4
    (156 for build 6882, asserted; T5 9999 = Street Brawl legendaries; corrupted items not in normal mode).
  * components: marginal cost = parent - held components; component consumed, slot freed, no soul loss.
    A build is a PATH through this upgrade DAG (buy Rapid Rounds now, Burst Fire later = 800 + 2400).
  * slots (research 2.4, medium): 9 universal + 1 flex per enemy Walker destroyed (max 3); max 4 actives.
  * selling: 50% refund (100% before leaving the shop - ignored), the item's investment leaves with it.

UNRESOLVED mechanics (research 8) are written into BuildPlan.note whenever a recommendation depends
on them: cross-category upgrades moving investment, upgraded items counting full price, weapon % being
additive with item weapon damage, vitality % vs item bonus HP.

ESTIMATE layer - item value in souls-equivalent (all weights in BUILD_POLICY, research defaults):
  own(i)    = cost * (1 + w_quality * clip(LCB_pp / quality_scale_pp) + w_pop * pick_rate)
              LCB_pp: phase x tier normalised, empirical-Bayes shrunk lower bound from item-flow-stats
              adjusted_win_rate (research 5.3; never raw win rate). No data -> 0 (prior, labelled).
  counter   = counter_souls_per_pp * data-confirmed per-enemy lift (teamintel 'boosted')
              or rule_counter_souls for a mechanics/research proposal the data did not confirm.
  option    = own + counter - slot_penalty_souls * slots - dead_end_t1_penalty (T1 that upgrades into nothing).
  investment unlock (souls-eq) = bonus step x souls_per_stat: completing 4800 is +2800 (weapon) /
  +1520 (spirit). Vitality is NOT a rush target (research 3.1: ~0.5 souls-eq per soul, reached anyway).
  After 4800 in the main category investment is only a tiebreaker, except spirit 22.4k -> 28.8k.

SELECTION (exact): options = target-category items you do not hold, priced relative to what you hold.
Pick a conflict-free subset S with gain(S) >= missing, slots(S) <= free slots, actives(S) <= free actives,
minimising (price, -value, slots) lexicographically - a grouped knapsack DP, cross-checked by brute force.
Then each chosen item is expanded into its cheapest affordable component path, and buy_now is the exact
best affordable prefix set.

INPUTS the overlay cannot see (souls, inventory, Walkers) are passed as Obs(value, at_s) or raw values;
missing ones become PRIORS and the plan says so.
"""
import json
import math
import re
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
RAW = ROOT / "data" / "raw"
RESEARCH = ROOT / "research" / "builds_facts.json"
CATS = ("weapon", "vitality", "spirit")

# Defaults mirror research/builds_facts.json BUILD_POLICY (version below); facts["research"] overrides
# them at runtime (effective_policy) and tests fail if the two drift apart.
BUILD_POLICY = {
    "version": "2026-11-29a",
    "research_version": "research-2026-11-29",
    "rush_target_souls": 4800,
    "rush_categories": ["weapon", "spirit"],
    "late_spirit_spike": [22400, 28800],
    "souls_per_stat": {"weapon": 100, "spirit": 80},  # per bonus point (8% WD / 10 SP for 800)
    "vit_souls_per_hp": 3.8,                           # Extra Health 210 HP for 800
    "post_spike_investment_weight": 0.1,               # after 4800: investment is a tiebreaker
    "dead_end_t1_penalty_souls": 400,                  # 0.5 x 800 expected sell loss
    "sell_refund_fraction": 0.5,
    "base_slots": 9,
    "flex_slots": 3,
    "max_actives": 4,
    "w_quality": 0.5,
    "quality_scale_pp": 2.0,
    "w_pop": 0.3,
    "counter_souls_per_pp": 300,
    "counter_cap_pp": 4.0,
    "rule_counter_souls": 250,
    "slot_penalty_souls": 300,
    "min_pick_rate": 0.02,
    "stats_min_n": 500,
    "deff": 1.15,
    "lcb_z": 1.0,
    "wealth_ratio": 1.2,
    "max_tier": 4,
    "max_candidates": 16,
    "max_group_size": 14,
    "phase_bounds_s": [540, 1200, 1800],   # item-flow-stats normal-mode phases 0-9 / 9-20 / 20-30 / 30+ min
    "stale_input_s": 120,                  # observed inputs older than this are flagged
    "next_buys_n": 3,
    "sequence_max": 8,                     # shop buy order: at most this many purchases (+ the next target)
    "sequence_value_n": 12,                # ... in value mode: first affordable among this many best-value buys
}

# research BUILD_POLICY key -> (our key, transform)
_RESEARCH_MAP = {
    "rush_target_souls": ("rush_target_souls", None),
    "rush_categories": ("rush_categories", None),
    "dead_end_t1_penalty_souls": ("dead_end_t1_penalty_souls", None),
    "temporary_item_effective_cost_factor": ("sell_refund_fraction", None),
    "base_slots_before_walker": ("base_slots", None),
    "max_actives": ("max_actives", None),
    "stats_min_n_display": ("stats_min_n", None),
    "stats_min_pick_rate": ("min_pick_rate", None),
    "stats_deff": ("deff", None),
    "stats_lcb_z": ("lcb_z", None),
    "wealth_extrapolated_ratio": ("wealth_ratio", None),
    "souls_per_stat": ("souls_per_stat", lambda v: {"weapon": v["weapon_damage_pct"], "spirit": v["spirit_power"]}),
}

UNRESOLVED_TEXT = {   # fallback wording; research "unresolved" strings are used when present
    "cross_category": "UNRESOLVED: whether a cross-category upgrade moves the component's cost out of its bar",
    "full_price": "UNRESOLVED: whether an upgraded item counts its full price toward investment (assumed yes)",
    "weapon_additive": "UNRESOLVED: whether weapon investment % adds to item Weapon Damage % (assumed additive)",
    "vitality_hp": "UNRESOLVED: whether vitality % applies to item bonus HP (assumed base HP only)",
}
_UNRESOLVED_MATCH = {"cross_category": "cross-category", "full_price": "full parent cost",
                     "weapon_additive": "weapon investment", "vitality_hp": "vitality %"}

# ---------------------------------------------------------------------------------------------
# Item tags: every tag is a rule over item PROPERTIES (or description words) in assets_items.json.
# Each derived tag carries its evidence ("BulletLifestealPercent=20"), so any advice is traceable.
# "pos": property value > min; "neg": value < -min; "slot": rule only for that item category;
# "desc": regex on the description (clauses mentioning "immune" are stripped first so
# "immune to Stun ... Disarm" never tags an item as a disarm); "desc_req": additionally required;
# "not_tag": excluded if the item has that (threat) tag.
# CC verbs only when applied TO an enemy ("Silences you", "Cannot be used while Stunned" must not match)
_CC_ON_ENEMY = (r"\bsilences (enem\w*|their)\b|\bsilence them\b|\bdisarms enem\w*|\bcurses an enemy\b|"
                r"\band disarm\b|\bapply a stun\b|\bstuns? (an |the )?(enem\w*|target)\b")
TAG_POLICY = {
    "version": "2026-11-28a",
    "threat": {   # what an ENEMY item gives them
        "healing": [{"pos": ["BulletLifestealPercent", "AbilityLifestealPercentHero", "BonusSpiritLifesteal",
                             "HealthStealPctHero", "TotalHealthRegen", "HealPercentAmount", "HealAmpCastPercent",
                             "HealAmpRegenPercent", "LifestrikeHeal", "HealPercentPerHeadshot"]}],
        "spirit_damage": [{"slot": "spirit", "pos": ["Damage", "DPS"]},
                          {"pos": ["TechPower", "SpiritPower"], "min": 10},
                          {"neg": ["MagicResistReduction", "TechArmorDamageReduction"]}],
        "bullet_damage": [{"slot": "weapon", "pos": ["BaseAttackDamagePercent", "BonusFireRate"], "min": 10},
                          {"neg": ["BulletArmorReduction", "BulletResistReduction"]}],
        "crowd_control": [{"pos": ["StunDuration", "SilenceDuration", "SlowPercent", "MovementSpeedSlow"]},
                          {"desc": _CC_ON_ENEMY}],
        "invisibility": [{"pos": ["InvisFadeToDuration", "InvisDuration"]}],
        "barrier": [{"pos": ["CombatBarrier", "VexBarrierCombatBarrier"]}],
    },
    "counter": {  # what YOUR item does about it
        "anti_heal": [{"neg": ["HealAmpReceivePenaltyPercent"], "desc_req": r"\b(enem\w*|target\w*|their)\b"}],
        "spirit_resist": [{"pos": ["TechResist"], "min": 15}],
        "silence": [{"pos": ["SilenceDuration"]},
                    {"desc": r"\bsilences enem\w*|\bto silence them\b|\bcurses an enemy\b[^.]*\bsilencing\b"}],
        "spirit_power_reduction": [{"neg": ["TechPowerReduction"]}],
        "bullet_resist": [{"pos": ["BulletResist"], "min": 15}],
        "fire_rate_slow": [{"pos": ["FireRateSlow"]}],
        "disarm": [{"desc": r"\bdisarms enem\w*|\bcurses an enemy\b[^.]*\bdisarming\b|\band disarm\b"}],
        "status_resist": [{"pos": ["StatusResistancePercent", "SlowResistancePercent"], "min": 20},
                          {"desc": r"\bpurge\b"}],
        "reveal": [{"desc": r"\brevealed through walls\b|\breveals? (enem\w*|the target)\b", "not_tag": "invisibility"}],
    },
    # threat tag -> counter tags that answer it (barrier: no item in the data answers barriers
    # specifically - reported as such rather than invented)
    "answers": {
        "healing": ["anti_heal"],
        "spirit_damage": ["spirit_resist", "silence", "spirit_power_reduction"],
        "bullet_damage": ["bullet_resist", "fire_rate_slow", "disarm"],
        "crowd_control": ["status_resist"],
        "invisibility": ["reveal"],
        "barrier": [],
    },
}

_NUM = re.compile(r"^\s*(-?\d+(?:\.\d+)?)")


def _num(v):
    m = _NUM.match(str(v if v is not None else ""))
    return float(m.group(1)) if m else 0.0


def _desc_text(item):
    d = item.get("description") or {}
    txt = " ".join(str(v) for v in (d.values() if isinstance(d, dict) else [d]) if v)
    txt = re.sub(r"<[^>]+>", " ", txt)
    return re.sub(r"\s+", " ", txt).strip()


def _strip_immune(txt):
    return " ".join(s for s in re.split(r"(?<=[.!?])\s+|(?<=[a-z])(?=[A-Z])", txt) if "immune" not in s.lower())


def _apply_rules(item, rules, have_tags=()):
    """-> evidence list (strings) or [] when no rule matches. Pure + deterministic."""
    props = {k: _num((v or {}).get("value")) for k, v in (item.get("properties") or {}).items()}
    desc = _desc_text(item)
    ev = []
    for r in rules:
        if r.get("slot") and item.get("item_slot_type") != r["slot"]:
            continue
        if r.get("not_tag") and r["not_tag"] in have_tags:
            continue
        mn = r.get("min", 0)
        hit = [f"{p}={props[p]:g}" for p in r.get("pos", ()) if props.get(p, 0) > mn]
        hit += [f"{p}={props[p]:g}" for p in r.get("neg", ()) if props.get(p, 0) < -mn]
        if r.get("desc"):
            m = re.search(r["desc"], _strip_immune(desc), re.I)
            if m:
                hit.append(f"desc:'{m.group(0)}'")
        if hit and r.get("desc_req") and not re.search(r["desc_req"], desc, re.I):
            hit = []
        ev += hit
    return sorted(set(ev))


def derive_tags(item, pol=TAG_POLICY):
    """-> (threat_tags {tag: [evidence]}, counter_tags {tag: [evidence]}) for one raw item."""
    threat = {t: ev for t, rules in sorted(pol["threat"].items()) if (ev := _apply_rules(item, rules))}
    counter = {t: ev for t, rules in sorted(pol["counter"].items()) if (ev := _apply_rules(item, rules, threat))}
    return threat, counter


# ---------------------------------------------------------------------------------------------
# facts (EXACT layer)
def is_normal_item(i, pol=BUILD_POLICY):
    """Normal-mode shop item (research 2.2): shopable alone is NOT a valid filter."""
    return (i.get("type") == "upgrade" and bool(i.get("shopable")) and i.get("disabled") is not True
            and i.get("item_slot_type") in CATS and 0 < (i.get("item_tier") or 0) <= pol["max_tier"])


def _research_subset(path=RESEARCH):
    try:
        r = json.loads(Path(path).read_text())
    except (OSError, ValueError):
        return None
    return {
        "version": r.get("version"), "game_build": r.get("game_build"),
        "normal_item_count": (r.get("tiers") or {}).get("counts_normal", {}).get("total"),
        "policy": {k: (v.get("value") if isinstance(v, dict) else v) for k, v in (r.get("BUILD_POLICY") or {}).items()},
        "slots": r.get("slots"), "sell": r.get("sell"),
        "counters_by_enemy_hero": (r.get("counters_by_enemy_hero") or {}).get("table", {}),
        "hero_main_category_fallback": r.get("hero_main_category_fallback"),
        "nw_curve": (r.get("net_worth_curve_avg") or {}).get("minutes_to_nw"),
        "stacking": (r.get("effect_taxonomy") or {}).get("stacking"),
        "unresolved": r.get("unresolved", []),
    }


def build_facts(raw_items, raw_heroes=None, pol=BUILD_POLICY, tag_pol=TAG_POLICY, research_path=RESEARCH,
                client_version=None):
    """Pure (+ optional research file): raw assets -> compact facts. Stored by datarefresh as
    gamedata["build_facts"]; signature build_facts(raw_items, raw_heroes) stays valid."""
    shop = [i for i in raw_items if is_normal_item(i, pol)]
    by_class = {i["class_name"]: i["id"] for i in raw_items if i.get("type") == "upgrade"}
    shop_ids = {i["id"] for i in shop}
    items = {}
    for i in sorted(shop, key=lambda x: x["id"]):
        thr, ctr = derive_tags(i, tag_pol)
        comps = sorted(by_class[c] for c in i.get("component_items") or [] if by_class.get(c) in shop_ids)
        desc = _desc_text(i).lower()
        items[str(i["id"])] = {"id": i["id"], "name": i["name"], "class": i["class_name"],
                               "slot": i["item_slot_type"], "tier": i["item_tier"], "cost": i["cost"],
                               "active": bool(i.get("is_active_item")), "components": comps, "parents": [],
                               "threat": thr, "counter": ctr,
                               "trigger": ("spirit" if "spirit damage" in desc else
                                           "bullet" if re.search(r"\bbullets?\b|headshot", desc) else "any")}
    for it in items.values():
        for c in it["components"]:
            items[str(c)]["parents"].append(it["id"])
    for it in items.values():
        it["parents"].sort()
    tables, heroes = {}, {}
    for h in raw_heroes or []:
        if not (h.get("player_selectable") and not h.get("disabled")):
            continue
        cb = h.get("cost_bonuses")
        if cb:
            t = {c: [[r["gold_threshold"], r["bonus"]] for r in cb.get(c, [])] for c in CATS}
            tables.setdefault(json.dumps(t, sort_keys=True), []).append(h["id"])
        up = h.get("standard_level_up_upgrades") or {}
        li = h.get("level_info") or {}
        heroes[str(h["id"])] = {
            "name": h["name"],
            "max_health": ((h.get("starting_stats") or {}).get("max_health") or {}).get("value"),
            "hp_per_boon": up.get("MODIFIER_VALUE_BASE_HEALTH_FROM_LEVEL"),
            # boon i granted at net worth required_gold + 600 (research 2.6, verified on 4,706 players)
            "boon_nw": sorted(v["required_gold"] + 600 for v in li.values()
                              if isinstance(v, dict) and v.get("use_standard_upgrade")),
        }
    distinct = sorted(tables.items(), key=lambda kv: -len(kv[1]))
    return {"schema": FACTS_SCHEMA, "policy": pol["version"], "tags": tag_pol["version"], "client_version": client_version,
            "items": items, "normal_item_count": len(items),
            "cost_bonuses": {"table": json.loads(distinct[0][0]) if distinct else None,
                             "distinct": len(distinct),
                             "per_hero": ({str(i): json.loads(k) for k, ids in distinct for i in ids}
                                          if len(distinct) > 1 else {})},
            "heroes": heroes, "research": _research_subset(research_path) if research_path else None}


_FACTS_CACHE = {}
FACTS_SCHEMA = 2   # older gamedata["build_facts"] are rebuilt from data/raw (or refused) - rerun datarefresh


def load_facts(gamedata=None, raw_dir=RAW):
    """gamedata["build_facts"] (datarefresh) -> else data/raw/*.json -> else degraded (plan refuses)."""
    if gamedata and (gamedata.get("build_facts") or {}).get("schema", 0) >= FACTS_SCHEMA:
        f = gamedata["build_facts"]
        if f.get("client_version") is None and gamedata.get("client_version") is not None:
            f = dict(f, client_version=gamedata["client_version"])
        return f
    key = (str(raw_dir), (gamedata or {}).get("client_version"))
    if key in _FACTS_CACHE:
        return _FACTS_CACHE[key]
    try:
        raw_items = json.loads((Path(raw_dir) / "assets_items.json").read_text())
        raw_heroes = json.loads((Path(raw_dir) / "assets_heroes.json").read_text())
        facts = build_facts(raw_items, raw_heroes, client_version=(gamedata or {}).get("client_version"))
    except (OSError, ValueError):
        facts = {"schema": 2, "items": {}, "cost_bonuses": {"table": None, "distinct": 0}, "heroes": {},
                 "degraded": True, "research": None, "client_version": (gamedata or {}).get("client_version"),
                 "note": "no usable item data (gamedata build_facts missing/old schema and no data/raw)"}
    _FACTS_CACHE[key] = facts
    return facts


BUILD_LAG_TOLERANCE = 5


def validate(facts, installed_build=None):
    """-> list of problems; any problem means: do not recommend (research 7 startup asserts)."""
    probs = []
    if facts.get("degraded") or not (facts.get("cost_bonuses") or {}).get("table"):
        probs.append(facts.get("note") or "no cost_bonuses in data")
    elif facts["cost_bonuses"].get("distinct", 1) != 1:
        probs.append(f"cost_bonuses differ between heroes ({facts['cost_bonuses']['distinct']} tables)")
    data_build = facts.get("client_version")
    # A small patch (the stats API usually lags a few hours) must not blank the advice: tolerate a
    # gap of up to BUILD_LAG_TOLERANCE builds (shown as a note by the app); refuse only on big jumps.
    if installed_build is not None and data_build is not None and \
            abs(int(installed_build) - int(data_build)) > BUILD_LAG_TOLERANCE:
        probs.append(f"game build {installed_build} != data build {data_build} (refresh data)")
    r = facts.get("research")
    if r and data_build is not None and r.get("game_build") == data_build and r.get("normal_item_count") \
            and facts.get("normal_item_count") != r["normal_item_count"]:
        probs.append(f"{facts.get('normal_item_count')} normal items, expected {r['normal_item_count']}")
    return probs


def research_for(facts):
    """Research facts only when they describe the same game build as the data - or a build in the same
    patch window (a minor build with unchanged gameplay keeps the boundary: datarefresh.assign_patch)."""
    r = facts.get("research")
    if not r:
        return None
    if facts.get("client_version") is None or r.get("game_build") == facts.get("client_version"):
        return r
    rb, fb = (r.get("policy") or {}).get("stats_patch_boundary_unix"), facts.get("patch_boundary_unix")
    return r if rb and fb and int(rb) == int(fb) else None


def effective_policy(facts, pol=BUILD_POLICY):
    r = research_for(facts)
    if not r:
        return pol
    out = dict(pol)
    for rk, (k, tf) in _RESEARCH_MAP.items():
        if rk in r["policy"] and r["policy"][rk] is not None:
            out[k] = tf(r["policy"][rk]) if tf else r["policy"][rk]
    if r.get("slots"):
        out["flex_slots"] = r["slots"].get("flex_slots", out["flex_slots"])
    if r.get("sell"):
        out["sell_refund_fraction"] = r["sell"].get("refund_fraction", out["sell_refund_fraction"])
    return out


def bonus_table(facts, hero_id, cat):
    cb = facts.get("cost_bonuses") or {}
    t = (cb.get("per_hero") or {}).get(str(hero_id)) or cb.get("table")
    if not t:
        raise ValueError("no cost_bonuses in facts")
    return [tuple(x) for x in t[cat]]


def bonus_at(table, invested):
    """Bonus held at `invested` souls (0 below the first threshold). Cumulative, not summed."""
    b = 0
    for thr, bonus in table:
        if invested >= thr:
            b = bonus
    return b


def next_threshold(table, invested):
    """-> (threshold, bonus_there, souls_missing) or None when maxed."""
    for thr, bonus in table:
        if invested < thr:
            return thr, bonus, thr - invested
    return None


def base_hp(facts, hero_id, net_worth):
    """Exact base max HP at a net worth: starting HP + boons x HP/boon (game data)."""
    h = (facts.get("heroes") or {}).get(str(hero_id))
    if not h or h.get("max_health") is None:
        return None
    boons = sum(1 for nw in h.get("boon_nw", []) if nw <= net_worth)
    return h["max_health"] + boons * (h.get("hp_per_boon") or 0)


def unlock_value(cat, b_from, b_to, pol, hp=None):
    """Souls-equivalent of an investment-bonus step (research 3.1 exchange rates; heuristic)."""
    if cat == "vitality":
        return None if hp is None else (b_to - b_from) / 100 * hp * pol["vit_souls_per_hp"]
    return (b_to - b_from) * pol["souls_per_stat"][cat]


def investment(owned_ids, facts):
    inv = {c: 0 for c in CATS}
    for i in owned_ids:
        it = facts["items"].get(str(i))
        if it:
            inv[it["slot"]] += it["cost"]
    return inv


# ---------------------------------------------------------------------------------------------
# observed inputs
@dataclass
class Obs:
    """A user / OCR supplied input with the match time it was observed at (s)."""
    value: object
    at_s: float = None
    source: str = "user"


def _unwrap(x):
    return (x.value, x) if isinstance(x, Obs) else (x, None if x is None else Obs(x))


def _fmt_t(s):
    s = int(s)
    return f"{s // 60}:{s % 60:02d}"


def input_label(name, obs, now_s, pol=BUILD_POLICY):
    if obs is None:
        return f"PRIOR {name}"
    if obs.at_s is None:
        return f"{name} (time unknown)"
    lab = f"{name} as of {_fmt_t(obs.at_s)}"
    if now_s is not None and now_s - obs.at_s > pol["stale_input_s"]:
        lab += f" STALE ({int(now_s - obs.at_s)}s old)"
    return lab


def nw_prior(facts, match_time_s):
    """Average net worth at a match time (research API curve, all ranks) - a PRIOR, not your souls."""
    r = research_for(facts)
    curve = (r or {}).get("nw_curve")
    if not curve or match_time_s is None:
        return None
    pts = sorted((float(k) * 60, v) for k, v in curve.items())
    pts = [(0.0, 600)] + pts
    t = min(max(match_time_s, 0), pts[-1][0])
    for (t0, v0), (t1, v1) in zip(pts, pts[1:]):
        if t0 <= t <= t1:
            return v0 + (v1 - v0) * (t - t0) / (t1 - t0)
    return pts[-1][1]


def minute_for_nw(facts, nw):
    r = research_for(facts)
    curve = (r or {}).get("nw_curve")
    if not curve:
        return None
    pts = [(0.0, 600)] + sorted((float(k), v) for k, v in curve.items())
    for (m0, v0), (m1, v1) in zip(pts, pts[1:]):
        if v0 <= nw <= v1:
            return m0 + (m1 - m0) * (nw - v0) / (v1 - v0)
    return pts[-1][0] if nw > pts[-1][1] else 0.0


def phase_of(seconds, pol=BUILD_POLICY):
    return sum(1 for b in pol["phase_bounds_s"] if seconds >= b)


# ---------------------------------------------------------------------------------------------
# ESTIMATE layer: item quality from item-flow-stats (research 5.3)
def _logit(p):
    p = min(max(p, 1e-6), 1 - 1e-6)
    return math.log(p / (1 - p))


def flow_quality(flow, facts, pol=BUILD_POLICY):
    """Pure. item-flow-stats response -> ({item_id: {"pick": {c: rate}, "quality": {c: lcb_pp}, "n": {c: n}}},
    filtered [(item_id, phase, reason)]). Quality = phase x tier normalised, empirical-Bayes shrunk
    logit lift minus lcb_z posterior SD, converted to win-rate points at the cell baseline."""
    out, filtered = {}, []
    if not flow:
        return out, filtered
    reached = flow.get("reached_per_column") or []
    nodes = [n for n in flow.get("nodes", []) if str(n.get("item_id")) in facts["items"]]
    for n in flow.get("nodes", []):
        if str(n.get("item_id")) not in facts["items"]:
            filtered.append((n.get("item_id"), n.get("column"), "not a normal-mode item"))
    by_cell = {}
    for n in nodes:
        by_cell.setdefault((n["column"], facts["items"][str(n["item_id"])]["tier"]), []).append(n)
    per_col = {}
    for (c, t), cell in by_cell.items():
        sn = sum(x["matches"] for x in cell if x.get("adjusted_win_rate") is not None)
        if not sn:
            continue
        B = sum(x["matches"] * x["adjusted_win_rate"] for x in cell if x.get("adjusted_win_rate") is not None) / sn
        nw_mean = sum(x["matches"] * (x.get("avg_net_worth_at_buy") or 0) for x in cell) / \
            max(1, sum(x["matches"] for x in cell))
        for x in cell:
            iid, n = x["item_id"], x["matches"]
            rec = out.setdefault(iid, {"pick": {}, "quality": {}, "n": {}})
            r = reached[c] if c < len(reached) and reached[c] else None
            rec["pick"][c] = n / r if r else 0.0
            rec["n"][c] = n
            adj = x.get("adjusted_win_rate")
            if adj is None:
                filtered.append((iid, c, "no adjusted_win_rate"))
            elif n < pol["stats_min_n"]:
                filtered.append((iid, c, f"n={n} < {pol['stats_min_n']}"))
            elif rec["pick"][c] < pol["min_pick_rate"]:
                filtered.append((iid, c, f"pick {rec['pick'][c]:.3f} < {pol['min_pick_rate']}"))
            elif nw_mean and (x.get("avg_net_worth_at_buy") or 0) >= pol["wealth_ratio"] * nw_mean:
                filtered.append((iid, c, "wealth-extrapolated (bought far above the cell's net worth)"))
            else:
                L = _logit(adj) - _logit(B)
                s2 = pol["deff"] / (n * adj * (1 - adj))
                per_col.setdefault(c, []).append((iid, L, s2, B))
    for c, rows in per_col.items():
        Ls = [L for _, L, _, _ in rows]
        mean = sum(Ls) / len(Ls)
        varL = sum((L - mean) ** 2 for L in Ls) / max(1, len(Ls) - 1)
        tau2 = max(0.0, varL - sum(s2 for *_, s2, _ in rows) / len(rows))
        for iid, L, s2, B in rows:
            w = tau2 / (tau2 + s2) if tau2 + s2 > 0 else 0.0
            post_sd = math.sqrt(w * s2)
            lcb = L * w - pol["lcb_z"] * post_sd
            out[iid]["quality"][c] = 100 * lcb * B * (1 - B)
    return out, filtered


@dataclass
class Candidate:
    item_id: int
    pick: dict = field(default_factory=dict)       # phase -> pick rate on this hero
    quality: dict = field(default_factory=dict)    # phase -> LCB lift, win-rate points
    counter_pp: float = 0.0                        # data-confirmed counter lift (pp)
    rule_counter: bool = False                     # proposed by mechanics/research, not data-confirmed
    why: str = ""

    @staticmethod
    def _window(d, phase, agg):
        """Phase `phase` and the next one (a spike plan completes ~1 phase later); never borrows a far
        phase (an item that is good at 25 min is not evidence for 6 min). None = no data (prior)."""
        v = [d[c] for c in (phase, phase + 1) if c in d]
        return agg(v) if v else None

    def own_value(self, cost, phase, pol=BUILD_POLICY):
        q = self._window(self.quality, phase, lambda v: sum(v) / len(v)) or 0.0
        p = self._window(self.pick, phase, max) or 0.0
        qn = max(-1.0, min(1.0, q / pol["quality_scale_pp"]))
        return cost * (1 + pol["w_quality"] * qn + pol["w_pop"] * p)

    def value(self, cost, phase, pol=BUILD_POLICY):
        v = self.own_value(cost, phase, pol)
        v += pol["counter_souls_per_pp"] * min(self.counter_pp, pol["counter_cap_pp"])
        if self.rule_counter and self.counter_pp <= 0:
            v += pol["rule_counter_souls"]
        return v


def rank_candidates(gamedata, hero_item_rows=None, hero_matches=None, team=None, pol=BUILD_POLICY, facts=None,
                    flow=None):
    """-> [Candidate] (vetoed items removed). Quality from item-flow-stats (flow or team.hero_flow);
    without flow only a popularity prior from item-stats rows (labelled in plan notes)."""
    facts = facts or load_facts(gamedata)
    pol = effective_policy(facts, pol)
    items = facts["items"]
    flow = flow if flow is not None else getattr(team, "hero_flow", None)
    if hero_item_rows is None and team is not None:
        hero_item_rows, hero_matches = team.hero_item_rows, team.hero_matches
    cands = {}
    if flow:
        q, _ = flow_quality(flow, facts, pol)
        for iid, rec in q.items():
            cands[iid] = Candidate(iid, rec["pick"], rec["quality"])
    else:
        for r in hero_item_rows or []:
            if str(r.get("item_id")) in items and hero_matches:
                cands[r["item_id"]] = Candidate(r["item_id"], {0: r["matches"] / hero_matches})
    vetoed = set()
    if team is not None:
        for tc in getattr(team, "team_counters", []):
            c = cands.setdefault(tc.item_id, Candidate(tc.item_id))
            if tc.status == "boosted":
                c.counter_pp = tc.best_lift_pp
                c.why = f"counter +{tc.best_lift_pp:.1f}pp (data)"
            else:
                c.rule_counter = True
                c.why = "counter (" + ", ".join(sorted({s for s, *_ in tc.reasons})) + ")"
        vetoed = {tc.item_id for tc in getattr(team, "vetoed", [])} | set(getattr(team, "avoid", {}) or {})
    out = []
    for c in cands.values():
        if c.item_id in vetoed or str(c.item_id) not in items:
            continue
        if max(c.pick.values(), default=0.0) >= pol["min_pick_rate"] or c.counter_pp > 0 or c.rule_counter:
            if not c.why:
                c.why = f"{max(c.pick.values(), default=0) * 100:.0f}% of games"
            out.append(c)
    out.sort(key=lambda c: (-max((c.value(items[str(c.item_id)]["cost"], ph, pol) / items[str(c.item_id)]["cost"]
                                  for ph in (list(c.pick) or [0])), default=0), c.item_id))
    return out


def main_category(candidates, facts, phase, pol=BUILD_POLICY, hero_name=None):
    """Rush category for this phase: spend share (pick x cost) among rush categories (weapon/spirit;
    vitality is never a rush target). No live data -> research per-hero fallback (labelled prior).
    -> (cat, shares, source)."""
    tot = {c: 0.0 for c in CATS}
    for c in candidates:
        it = facts["items"].get(str(c.item_id))
        p = c.pick.get(phase)
        if it and p:
            tot[it["slot"]] += p * it["cost"]
    s = sum(tot.values())
    rush = pol["rush_categories"]
    if s:
        shares = {c: tot[c] / s for c in CATS}
        return max(rush, key=lambda c: (shares[c], c == rush[0])), shares, "live"
    fb = (research_for(facts) or {}).get("hero_main_category_fallback") or {}
    for c in rush:
        if hero_name and hero_name in (fb.get(c) or {}):
            return c, {c: None for c in CATS}, "research prior"
    return rush[0], {c: None for c in CATS}, "default prior"


# ---------------------------------------------------------------------------------------------
# options + exact solver
@dataclass(frozen=True)
class Option:
    item_id: int
    name: str
    price: int            # souls paid relative to what you hold now
    gain: int             # change of the TARGET category investment
    slots: int            # change in occupied slots (1 - consumed held components)
    score: float          # option value (souls-eq)
    consumes: tuple = ()  # held component ids consumed
    comps: tuple = ()     # all component ids (for conflicts)
    actives: int = 0      # change in active items held


def option_value(value, slots, dead_end, pol=BUILD_POLICY):
    return value - pol["slot_penalty_souls"] * slots - (pol["dead_end_t1_penalty_souls"] if dead_end else 0)


def components_below(owned_ids, facts):
    """Every component (any depth) of the held items. The shop shows them as owned: they are never offered,
    never ringed and never bought on the way to something else."""
    items, acc = facts["items"], set()

    def below(i):
        for c in items.get(str(i), {}).get("components", []):
            if c not in acc:
                acc.add(c)
                below(c)
    for o in owned_ids:
        below(o)
    return acc


def make_options(target_cat, owned_ids, candidates, facts, pol=BUILD_POLICY, phase=0):
    items, owned = facts["items"], set(owned_ids)
    under = components_below(owned, facts)
    opts, seen = [], set()
    for c in candidates:
        it = items.get(str(c.item_id))
        if not it or it["slot"] != target_cat or c.item_id in owned or c.item_id in under or c.item_id in seen:
            continue
        seen.add(c.item_id)
        consumed = tuple(sorted(x for x in it["components"] if x in owned))
        cost_c = sum(items[str(x)]["cost"] for x in consumed)
        gain = it["cost"] - sum(items[str(x)]["cost"] for x in consumed if items[str(x)]["slot"] == target_cat)
        slots = 1 - len(consumed)
        dead_end = it["tier"] == 1 and not it.get("parents")
        acts = int(it.get("active", False)) - sum(int(items[str(x)].get("active", False)) for x in consumed)
        opts.append(Option(c.item_id, it["name"], it["cost"] - cost_c, gain, slots,
                           round(option_value(c.value(it["cost"], phase, pol), slots, dead_end, pol), 6),
                           consumed, tuple(it["components"]), acts))
        if len(opts) >= pol["max_candidates"]:
            break
    return opts


def conflict(a, b):
    return bool(set(a.consumes) & set(b.consumes)) or a.item_id in b.comps or b.item_id in a.comps


def _key(price, score, slots, ids):
    return (price, -round(score, 6), slots, tuple(sorted(ids)))


def brute_force(options, need, free_slots, free_actives=99):
    """Reference solver (exponential): same objective as solve()."""
    if need <= 0:
        return []
    best = None
    n = len(options)
    for mask in range(1 << n):
        sel = [options[i] for i in range(n) if mask >> i & 1]
        if any(conflict(a, b) for k, a in enumerate(sel) for b in sel[k + 1:]):
            continue
        if sum(o.gain for o in sel) < need or sum(o.slots for o in sel) > free_slots \
                or sum(o.actives for o in sel) > free_actives:
            continue
        k = _key(sum(o.price for o in sel), sum(o.score for o in sel), sum(o.slots for o in sel),
                 [o.item_id for o in sel])
        if best is None or k < best[0]:
            best = (k, sel)
    return None if best is None else sorted(best[1], key=lambda o: o.item_id)


def solve(options, need, free_slots, pol=BUILD_POLICY, free_actives=99):
    """Exact grouped-knapsack DP over (capped gain, slots, actives). -> [Option] or None if infeasible."""
    if need <= 0:
        return []
    n = len(options)
    parent = list(range(n))

    def find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x
    for i in range(n):
        for j in range(i + 1, n):
            if conflict(options[i], options[j]):
                parent[find(i)] = find(j)
    groups = {}
    for i in range(n):
        groups.setdefault(find(i), []).append(options[i])
    choices = []
    for g in groups.values():
        if len(g) > pol["max_group_size"]:
            g = sorted(g, key=lambda o: (-o.score, o.item_id))[: pol["max_group_size"]]
        ch = []
        for mask in range(1, 1 << len(g)):
            sel = [g[i] for i in range(len(g)) if mask >> i & 1]
            if not any(conflict(a, b) for k, a in enumerate(sel) for b in sel[k + 1:]):
                ch.append(tuple(sel))
        choices.append(ch)
    dp = {(0, 0, 0): (_key(0, 0.0, 0, ()), ())}
    for ch in choices:
        nxt = dict(dp)
        for (gain, slots, acts), (k, sel) in dp.items():
            for c in ch:
                ns = slots + sum(o.slots for o in c)
                na = acts + sum(o.actives for o in c)
                if ns > free_slots or na > free_actives:
                    continue
                ng = min(need, gain + sum(o.gain for o in c))
                nsel = sel + c
                nk = _key(k[0] + sum(o.price for o in c), -k[1] + sum(o.score for o in c), ns,
                          [o.item_id for o in nsel])
                cur = nxt.get((ng, ns, na))
                if cur is None or nk < cur[0]:
                    nxt[(ng, ns, na)] = (nk, nsel)
        dp = nxt
    done = [v for (g, s, a), v in dp.items() if g >= need]
    if not done:
        return None
    return sorted(min(done)[1], key=lambda o: o.item_id)


def component_path(item_id, owned, souls, facts, cand_ids=(), avoid=()):
    """Upgrade-DAG path ending at item_id: descend into unheld components (preferring ranked candidates,
    then the cheaper one) while the first purchase is unaffordable. -> [item ids], first = buy first."""
    items = facts["items"]
    path = [item_id]
    while True:
        it = items[str(path[0])]
        if it["cost"] - sum(items[str(x)]["cost"] for x in it["components"] if x in owned) <= souls:
            break
        free = [c for c in it["components"] if c not in owned and c not in avoid]
        if not free or any(c in owned for c in it["components"]):
            break
        nxt = min(free, key=lambda c: (c not in cand_ids, items[str(c)]["cost"], c))
        path.insert(0, nxt)
    return path


# ---------------------------------------------------------------------------------------------
@dataclass
class Step:
    item: str
    item_id: int
    price: int
    gain: int                    # change of the target category investment
    consumes: list
    invested_after: int
    bonus_after: float
    now: bool
    why: str = ""
    final: bool = True           # False = a component bought on the way (upgraded later, no loss)


@dataclass
class BuildPlan:
    hero: str
    primary: str
    shares: dict
    souls: int
    invested: dict
    bonus: dict
    next: dict                     # cat -> (threshold, bonus_there, souls_missing) | None
    phase: int = 0
    mode: str = "rush"             # rush (threshold target) | value (post-spike: best value buys)
    target: dict = None            # {cat, threshold, bonus_from, bonus_to, missing, unlock_souls_eq}
    steps: list = field(default_factory=list)
    total_price: int = 0
    buy_now: list = field(default_factory=list)
    eta_souls: int = 0
    next_buys: list = field(default_factory=list)    # value mode: [(name, price, value_per_soul)]
    alternatives: dict = field(default_factory=dict)
    sell_warnings: list = field(default_factory=list)
    slots: dict = field(default_factory=dict)        # {held, limit, actives, actives_limit}
    inputs: list = field(default_factory=list)       # input labels (observed / PRIOR)
    unresolved: list = field(default_factory=list)
    ok: bool = True
    note: str = ""

    def lines(self):
        out = []
        if not self.ok and not self.steps and not self.target:
            return [self.note or "build plan unavailable"]
        inv = " · ".join(f"{c[:3].upper()} {self.invested[c]} (+{self.bonus[c]:g})" for c in CATS)
        out.append(f"invested {inv}")
        t = self.target
        if t:
            ue = f", ≈{t['unlock_souls_eq']:.0f} souls-eq" if t.get("unlock_souls_eq") else ""
            out.append(f"SPIKE {t['cat']} {t['threshold']}: +{t['bonus_from']:g} -> +{t['bonus_to']:g}{ue}, "
                       f"{t['missing']} souls of {t['cat']} missing")
        if self.steps:
            out.append("path: " + " > ".join(
                f"{s.item} {s.price}" + (f" (upgr. {'+'.join(s.consumes)})" if s.consumes else "")
                for s in self.steps) + f" = {self.total_price}")
            if self.buy_now:
                out.append("BUY NOW: " + ", ".join(self.buy_now))
            out.append("spike now" if self.eta_souls == 0 else f"{self.eta_souls} more souls to spike")
        if self.next_buys:
            out.append("next: " + ", ".join(f"{n} {p}" for n, p, _ in self.next_buys))
        if self.slots and self.slots["limit"] - self.slots["held"] <= 1:
            out += self.sell_warnings[:2]          # selling only matters when slots run out
        flagged = [x for x in self.inputs if "STALE" in x or ("PRIOR" in x and "walkers" not in x)]
        if flagged:
            out.append("inputs: " + "; ".join(flagged))
        if self.note:
            out.append(self.note)
        return out


def _resolve_owned(owned, facts):
    by = {}
    for it in facts["items"].values():
        by[str(it["id"])] = it["id"]
        by[it["name"].lower()] = it["id"]
        if it.get("class"):
            by[it["class"].lower()] = it["id"]
    ids, unknown = [], []
    for o in owned or []:
        i = by.get(str(o).strip().lower())
        (ids.append(i) if i is not None else unknown.append(str(o)))
    return ids, unknown


def sell_warnings(owned, facts, hero_id, pol=BUILD_POLICY):
    """Selling refunds refund_fraction and removes the item's investment: warn when that crosses a
    threshold downward ("sell X: +400 souls, weapon +46 -> +18")."""
    inv = investment(owned, facts)
    out = []
    for i in owned:
        it = facts["items"][str(i)]
        t = bonus_table(facts, hero_id, it["slot"])
        b0, b1 = bonus_at(t, inv[it["slot"]]), bonus_at(t, inv[it["slot"]] - it["cost"])
        if b1 < b0:
            out.append(f"sell {it['name']}: +{int(it['cost'] * pol['sell_refund_fraction'])} souls, "
                       f"{it['slot']} +{b0:g} -> +{b1:g}")
    return out


def _unresolved(facts, key):
    for s in (research_for(facts) or {}).get("unresolved", []):
        if _UNRESOLVED_MATCH[key] in s.lower():
            return "UNRESOLVED: " + s
    return UNRESOLVED_TEXT[key]


def _best_prefixes(paths, souls):
    """Exact: choose a prefix length per path with total price <= souls, maximising (target gain, #steps),
    then minimising price. paths: [[(price, gain), ...]]. -> [prefix length per path]."""
    best, best_k = [0] * len(paths), None

    def rec(i, lens, price, gain, steps):
        nonlocal best, best_k
        if i == len(paths):
            k = (-gain, -steps, price, tuple(lens))
            if best_k is None or k < best_k:
                best, best_k = list(lens), k
            return
        p = g = 0
        rec(i + 1, lens + [0], price, gain, steps)
        for L, (sp, sg) in enumerate(paths[i], 1):
            p += sp
            g += sg
            if price + p > souls:
                break
            rec(i + 1, lens + [L], price + p, gain + g, steps + L)
    rec(0, [], 0, 0, 0)
    return best


def plan(hero, owned_items, souls, gamedata, ranked_candidates, free_slots=None, pol=BUILD_POLICY,
         facts=None, target_cat=None, walkers_destroyed=None, match_time_s=None, installed_build=None):
    """See module docstring. hero: id or name. owned_items / souls / walkers_destroyed: raw values or
    Obs(value, at_s); None = unknown -> labelled PRIOR (empty inventory / 0 souls / 0 Walkers)."""
    facts = facts or load_facts(gamedata)
    pol = effective_policy(facts, pol)
    heroes = {h["id"]: h["name"] for h in (gamedata or {}).get("heroes", [])}
    hero_id = hero if isinstance(hero, int) else next(
        (i for i, n in heroes.items() if n.lower() == str(hero).strip().lower()), hero)
    name = heroes.get(hero_id, str(hero_id))
    owned_v, owned_o = _unwrap(owned_items)
    souls_v, souls_o = _unwrap(souls)
    walk_v, walk_o = _unwrap(walkers_destroyed)
    inputs = [input_label("inventory", owned_o, match_time_s, pol), input_label("souls", souls_o, match_time_s, pol),
              input_label("walkers", walk_o, match_time_s, pol)]
    probs = validate(facts, installed_build)
    if probs:
        bp = BuildPlan(name, None, {}, souls_v or 0, {c: 0 for c in CATS}, {c: 0 for c in CATS}, {}, ok=False,
                       note="NOT RECOMMENDING: " + "; ".join(probs), inputs=inputs)
        return bp
    notes = []
    owned, unknown = _resolve_owned(owned_v or [], facts)
    souls_v = int(souls_v or 0)
    walk_v = int(walk_v or 0)
    if unknown:
        notes.append("unknown items ignored: " + ", ".join(unknown))
    if souls_o is None and match_time_s is not None and nw_prior(facts, match_time_s):
        notes.append(f"PRIOR: avg net worth at {_fmt_t(match_time_s)} is {nw_prior(facts, match_time_s):.0f} "
                     f"(not your souls)")
    inv = investment(owned, facts)
    tables = {c: bonus_table(facts, hero_id, c) for c in CATS}
    nw_est = sum(inv.values()) + souls_v
    if match_time_s is not None:
        phase = phase_of(match_time_s, pol)
    else:
        m = minute_for_nw(facts, nw_est)
        phase = phase_of(m * 60, pol) if m is not None else 0
        notes.append(f"phase {phase} from net worth ~{nw_est}" + ("" if m is not None else " (no NW curve: phase 0)"))
    if not any(c.quality for c in ranked_candidates):
        notes.append("no item-flow quality data: popularity prior only")
    primary, shares, src = main_category(ranked_candidates, facts, phase, pol, name)
    if src != "live":
        notes.append(f"main category = {primary} ({src})")
    bp = BuildPlan(name, primary, shares, souls_v, inv, {c: bonus_at(tables[c], inv[c]) for c in CATS},
                   {c: next_threshold(tables[c], inv[c]) for c in CATS}, phase=phase, inputs=inputs)
    items = facts["items"]
    limit = pol["base_slots"] + min(pol["flex_slots"], max(0, walk_v))
    held_actives = sum(1 for o in owned if items[str(o)].get("active"))
    free = (limit - len(owned)) if free_slots is None else free_slots
    free_act = pol["max_actives"] - held_actives
    bp.slots = {"held": len(owned), "limit": limit, "actives": held_actives, "actives_limit": pol["max_actives"]}
    if len(owned) > limit:
        notes.append(f"{len(owned)} items held but only {limit} slots known (set Walkers destroyed?)")
    bp.sell_warnings = sell_warnings(owned, facts, hero_id, pol)
    hp = base_hp(facts, hero_id, nw_est)

    def target_for(cat):
        rt = pol["rush_target_souls"]
        lo, hi = pol["late_spirit_spike"]
        if inv[cat] < rt:
            thr = rt
        elif cat == "spirit" and lo <= inv[cat] < hi:
            thr = hi
        else:
            return None
        b0, b1 = bonus_at(tables[cat], inv[cat]), bonus_at(tables[cat], thr)
        return {"cat": cat, "threshold": thr, "bonus_from": b0, "bonus_to": b1, "missing": thr - inv[cat],
                "unlock_souls_eq": unlock_value(cat, b0, b1, pol, hp)}

    def solve_for(cat, t):
        return solve(make_options(cat, owned, ranked_candidates, facts, pol, phase), t["missing"], free, pol,
                     free_act)

    cat = target_cat or primary
    if cat == "vitality":
        notes.append("vitality is not a rush target (research: low return per soul, reached anyway)")
        bp.unresolved.append(_unresolved(facts, "vitality_hp"))
    bp.target = target_for(cat)
    for c in CATS:
        if c == cat:
            continue
        t = target_for(c)
        s = solve_for(c, t) if t else None
        bp.alternatives[c] = None if s is None else {"threshold": t["threshold"], "price": sum(o.price for o in s),
                                                     "rush_target": c in pol["rush_categories"]}
    if bp.target is None:
        bp.mode = "value"
        _value_mode(bp, owned, souls_v, ranked_candidates, facts, pol, phase, free, free_act, tables, hp)
        bp.note = "; ".join(notes + ([bp.note] if bp.note else []) + bp.unresolved)
        return bp
    sel = solve_for(cat, bp.target)
    if sel is None:
        bp.ok = False
        notes.append("no candidate set reaches the spike (slots / actives / candidates)")
        bp.note = "; ".join(notes + bp.unresolved)
        return bp
    cand_by = {c.item_id: c for c in ranked_candidates}
    cand_ids = set(cand_by)
    under = components_below(owned, facts)      # never re-buy a component of a held upgrade
    # expand each chosen option into its upgrade path and price every step exactly
    paths, taken = [], set()
    for o in sel:
        ids = component_path(o.item_id, set(owned), souls_v, facts, cand_ids, taken | under) \
            if not o.consumes else [o.item_id]
        taken.update(ids[:-1])
        held, steps = set(owned), []
        for i in ids:
            it = items[str(i)]
            cons = [x for x in it["components"] if x in held]
            price = it["cost"] - sum(items[str(x)]["cost"] for x in cons)
            gain = (it["cost"] if it["slot"] == cat else 0) - \
                sum(items[str(x)]["cost"] for x in cons if items[str(x)]["slot"] == cat)
            steps.append((i, price, gain, cons))
            held = (held - set(cons)) | {i}
        paths.append((o, steps))
    pref = _best_prefixes([[(p, g) for _, p, g, _ in st] for _, st in paths], souls_v)
    order = sorted(range(len(paths)), key=lambda k: (-pref[k], -sum(g for _, _, g, _ in paths[k][1][:pref[k]]),
                                                     paths[k][0].price, paths[k][0].item_id))
    flat = [(k, j) for k in order for j in range(pref[k])]
    pending = sorted((k for k in range(len(paths)) if pref[k] < len(paths[k][1])),
                     key=lambda k: (paths[k][1][pref[k]][1], paths[k][0].item_id))
    rest = [(k, j) for k in pending for j in range(pref[k], len(paths[k][1]))]
    run = inv[cat]
    cross = upgr = False
    for n, (k, j) in enumerate(flat + rest):
        i, price, gain, cons = paths[k][1][j]
        run += gain
        last = j == len(paths[k][1]) - 1
        if cons:
            upgr = True
            cross = cross or any(items[str(x)]["slot"] != items[str(i)]["slot"] for x in cons)
        bp.steps.append(Step(items[str(i)]["name"], i, price, gain, [items[str(x)]["name"] for x in cons], run,
                             bonus_at(tables[cat], run), n < len(flat),
                             cand_by[i].why if i in cand_by else "component (upgraded later, no soul loss)",
                             last))
    bp.total_price = sum(s.price for s in bp.steps)
    bp.buy_now = [s.item for s in bp.steps if s.now]
    bp.eta_souls = max(0, bp.total_price - souls_v)
    if upgr:
        bp.unresolved.append(_unresolved(facts, "full_price"))
    if cross:
        bp.unresolved.append(_unresolved(facts, "cross_category"))
    if cat == "weapon":
        bp.unresolved.append(_unresolved(facts, "weapon_additive"))
    bp.note = "; ".join(notes + bp.unresolved)
    return bp


def _value_mode(bp, owned, souls, cands, facts, pol, phase, free, free_act, tables, hp):
    """Post-spike: best value-per-soul single purchases (any category); investment steps add only a
    tiebreaker (post_spike_investment_weight). Never sums stat amps (diminishing since 11-26)."""
    if free <= 0:
        bp.note = "no free slot: upgrade a held item or sell (see warnings)"
    rows = []
    for c in CATS:
        for o in make_options(c, owned, cands, facts, pol, phase):
            if o.slots > free or o.actives > free_act or o.price <= 0:
                continue
            b0 = bonus_at(tables[c], bp.invested[c])
            b1 = bonus_at(tables[c], bp.invested[c] + o.gain)
            inv_v = unlock_value(c, b0, b1, pol, hp) or 0.0
            v = o.score + pol["post_spike_investment_weight"] * inv_v
            rows.append((-(v / o.price), o.price, o.item_id, o.name))
    rows.sort()
    bp.next_buys = [(n, p, -vps) for vps, p, _, n in rows[: pol["next_buys_n"]]]
    aff = [n for n, p, _ in bp.next_buys if p <= souls]
    bp.buy_now = aff[:1]


# ---------------------------------------------------------------------------------------------
# shop buy order (what the numbered shop rings + the card legend show)
@dataclass
class Buy:
    item: str
    item_id: int
    price: int                   # souls paid at that point (held components already discounted)
    consumes: list               # held component names this purchase upgrades
    souls_after: int             # unspent souls after it (negative = souls still missing)
    affordable: bool
    why: str = ""
    source: str = "buildplan"    # buildplan | situational


def marginal_price(item_id, held, facts):
    """(souls paid, [held component ids consumed]) for buying item_id while holding `held`."""
    items = facts["items"]
    it = items[str(item_id)]
    cons = [x for x in it["components"] if x in held]
    return it["cost"] - sum(items[str(x)]["cost"] for x in cons), cons


def buy_sequence(hero, owned_items, souls, gamedata, ranked_candidates, prefer=(), facts=None, pol=BUILD_POLICY,
                 max_items=None, **plan_kw):
    """The whole shop visit: what to buy, in order, with the souls you hold now - then the next target.

    Simulates each purchase (its price relative to what is held at that point, components consumed, souls
    spent) and re-plans after it, so the order keeps going past a spike (rush -> value mode -> late spike)
    instead of stopping at the spike path's affordable prefix. prefer = [(name or id, why, source)] bought
    first when affordable (situational picks with a WIN edge). Never returns a held item or a component of
    one (the shop shows those as owned). -> [Buy]: affordable ones first, then at most one with
    affordable=False (what to save for)."""
    facts = facts or load_facts(gamedata)
    items = facts["items"]
    max_items = max_items or pol.get("sequence_max", 8)
    pol_v = dict(pol, next_buys_n=max(pol["next_buys_n"], pol.get("sequence_value_n", 12)))
    held, unknown = _resolve_owned(_unwrap(owned_items)[0] or [], facts)
    held = list(held)
    left = int(_unwrap(souls)[0] or 0)
    pref = []
    for ref, why, src in prefer or ():
        ids, _ = _resolve_owned([ref], facts)
        if ids:
            pref.append((ids[0], why, src))
    out = []
    for _ in range(max_items):
        blocked = set(held) | components_below(held, facts)
        nxt = None
        for iid, why, src in pref:
            if iid not in blocked and marginal_price(iid, held, facts)[0] <= left:
                nxt = (iid, why, src)
                break
        if nxt is None:
            p = plan(hero, list(held), left, gamedata, ranked_candidates, facts=facts, pol=pol_v, **plan_kw)
            if not p.ok:
                break
            by_name = {it["name"]: int(k) for k, it in items.items()}
            if p.steps:      # rush: the spike path's next step (its affordable prefix comes first)
                opts = [(s.item_id, s.why or "spike path") for s in p.steps if s.item_id not in blocked][:1]
            else:            # value mode: best value per soul, the first affordable one
                opts = [(by_name[n], "best value") for n, _p, _v in p.next_buys
                        if n in by_name and by_name[n] not in blocked]
                aff = [o for o in opts if marginal_price(o[0], held, facts)[0] <= left]
                opts = aff[:1] or opts[:1]
            if not opts:
                break
            nxt = (opts[0][0], opts[0][1], "buildplan")
        iid, why, src = nxt
        price, cons = marginal_price(iid, held, facts)
        ok = price <= left
        out.append(Buy(items[str(iid)]["name"], iid, price, [items[str(x)]["name"] for x in cons], left - price,
                       ok, why, src))
        if not ok:
            break
        left -= price
        held = [x for x in held if x not in cons] + [iid]
        pref = [x for x in pref if x[0] != iid]
    return out
