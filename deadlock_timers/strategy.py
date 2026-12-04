"""Strategy layer: deterministic, explainable game plan on top of timers, routes, intel and builds.

No LLM, no network and no wall clock at runtime. Two products (model + limits: research/strategy.md):

  Strategist.briefing(ctx) -> Briefing     pre-match / early. Five short sections (Lane plan, Spike
      plan, Threats & counters, Objective plan, Don't). Every line carries a confidence (H/M/L), a
      basis (data | research | rule) and its source. Lives in the control center.
  Strategist.next_move(state) -> Move|None live. At most ONE imperative line (<= 60 chars) for the
      in-game card, picked from a rule registry by souls-equivalent value, with hysteresis, minimum
      and maximum display time, re-show cooldowns and a new-lines-per-minute cap. Returns None most
      of the time (DESIGN.md attention budget).

Layers (research/builds.md section 1):
  EXACT     shop arithmetic (investment thresholds, prices), timer schedules, map geometry.
  DATA      api.deadlock-api.com aggregates: lane-soul-curve (duo lead over time), the income mix
            embedded in STRATEGY_POLICY["income"], research counters / spike timing.
  HEURISTIC everything else (objective values, travel detours). Marked basis="rule", confidence L/M.

Inputs the overlay cannot see (souls, inventory, Walkers) are optional. Without them every rule that
needs them stays silent or is labelled a prior - a guessed "Buy X now" would burn the player's trust.

Extending: a new live recommendation = one function + one MOVE_RULES entry (+ RATIONALE text); a new
briefing section = one function + one SECTIONS entry. All numbers live in STRATEGY_POLICY, each with
a WHY entry (tests enforce both).
"""
import json
import math
from dataclasses import dataclass, field
from pathlib import Path

from .failures import NullLog

ROOT = Path(__file__).resolve().parent.parent
RESEARCH = ROOT / "research" / "builds_facts.json"
CATS = ("weapon", "vitality", "spirit")
PHASES = ("laning", "first_spike", "mid", "late")
UNIT = {"weapon": "%", "spirit": " SP", "vitality": "% HP"}

STRATEGY_POLICY = {
    "version": "2026-11-28a",
    "research_version": "research-2026-11-29",
    "game_build": 6882,
    # ---- embedded copies of research facts (used when research/builds_facts.json is not shipped,
    # e.g. the installed copy). tests/test_strategy.py fails when they drift from the JSON.
    "economy": {
        "spike_threshold": 4800,
        "approach_threshold": 3200,
        "thresholds": [800, 1600, 2400, 3200, 4800, 6400, 8000, 11200, 16000, 22400, 28800],
        "bonus": {"weapon": [9, 12, 15, 18, 46, 54, 62, 74, 86, 100, 115],
                  "vitality": [9, 12, 15, 20, 38, 42, 46, 50, 54, 60, 66],
                  "spirit": [7, 11, 15, 19, 38, 45, 52, 59, 66, 75, 100]},
        "souls_per_stat": {"weapon": 100, "spirit": 80},
        "vitality_souls_per_point": 46,
        "start_souls": 600,
        "nw_curve_min": {3: 1800, 6: 3600, 9: 6100, 12: 8900, 20: 17700, 30: 31000, 40: 45500},
        "first_4800_min": {"high": {"p25": 8.8, "p50": 10.1, "p75": 11.6}, "mid": {"p50": 10.9},
                           "low": {"p25": 9.9, "p50": 11.7, "p75": 13.6}},
        "nw_at_first_4800": {"p25": 6600, "p50": 7800, "p75": 9300},
        "late_flag": {"nw": 9000, "minute": 12.0},
        "fast_path": {"weapon": {"tiers": "T2+T2+T1+T1", "minute": 9.4, "nw": 7100},
                      "spirit": {"tiers": "T2+T2+T1+T1", "minute": 8.9, "nw": 6400}},
        "archetype_spike_min": {"weapon": [8, 12], "spirit": [11, 15], "mixed": [14, 16]},
        "archetype_heroes": {"Haze": "weapon", "Warden": "weapon", "Lash": "spirit", "Lady Geist": "spirit",
                             "Seven": "spirit", "Shiv": "mixed", "Drifter": "mixed", "Bebop": "mixed"},
        "ult_nw": 3800,
        "t3_ability_min": 10.9,
        "guardian_souls": 1375,
        "walker_souls": 3675,
        "midboss_bounty": [1500, 25],
        "bridge_buff_s": 160,
    },
    # ---- cumulative souls per player by source (all ranks, normal mode)
    "income": {
        "source": "api player-performance-curve resolution=0, min_unix_timestamp=1795716000 "
                  "(since patch 11-26), ~3.5M player snapshots per point, queried 2026-11-28",
        "cols": ["lane", "orbs", "neutral", "box", "kills", "boss", "urn"],
        "cum": {180: [971, 391, 30, 3, 136, 0, 0],
                360: [2228, 920, 113, 166, 411, 20, 0],
                540: [3506, 1478, 320, 342, 914, 174, 0],
                720: [4749, 2025, 689, 602, 1439, 456, 74],
                900: [5992, 2574, 1128, 927, 2018, 793, 193],
                1200: [8087, 3518, 1949, 1518, 3104, 1320, 432]},
        "wave_interval_s": 30,
        "neutral_unit_souls": {"small": 43, "medium": 71, "large": 189, "sinner": 155},
        "neutral_growth_per_min": 0.0108,
    },
    "phase": {
        "approach_invested": 3200,
        "spike_invested": 4800,
        "first_spike_nw": 6600,
        "first_spike_open_s": 528,
        "mid_nw": 9300,
        "mid_time_s": 720,
        "lane_hard_end_s": 840,
        "late_nw": 20000,
        "late_time_s": 1320,
        "late_hard_s": 1800,
        "walkers_mid": 1,
    },
    "lane": {
        "api_path": "analytics/lane-soul-curve",
        "min_unix_timestamp": 1795716000,
        "max_time_s": 900,
        "stats": "kills,deaths",
        "min_lane_n": 1000,
        "min_n": 300,
        "min_duo_n": 500,
        "z": 2.0,
        "min_step_souls": 40,
        "ref_time_s": 540,
        "verdict_souls": 150,
        "kill_min_delta": 0.2,
        "camp_radius": 4200.0,
        "buff_adjacent_s": 25,
    },
    "geometry": {
        "walk_detour": 1.3,
        "urn_buffer_s": 20,
        "urn_lead_s": [30, 50],
        "far_travel_s": 55,
        "free_roam_lead_s": 40,
    },
    "values": {
        "urn_personal_souls": 350,
        "team_weight": 0.3,
        "contest_p": 0.5,
        "urn_far": 120,
        "mid_boss": {"mid": 600, "late": 900},
        "rift": 300,
        "bridge_buff": 250,
        "spiked": 500,
        "hold": 200,
        "spike_check": 300,
        "idle_soul_frac": 0.25,
        "pre_objective_boost": 1.5,
        "camp_units": 3,
        "box_trip_default": 50,
    },
    "move": {
        "max_chars": 60,
        "min_display_s": 6.0,
        "max_display_s": {"default": 20.0, "buy": 30.0, "rotate": 35.0},
        "reshow_s": {"default": 600.0, "buy": 60.0, "hold": 180.0},
        "max_shows": {"default": 1, "buy": 3, "hold": 2},
        "preempted_reshow_s": 8.0,
        "exit_grace_s": 2.0,
        "switch_margin": 0.25,
        "preempt_factor": 1.5,
        "min_gap_s": 4.0,
        "max_new_per_min": 4,
        "min_score": 40,
        "priority_cut": [1000, 250],
        "reset_back_s": 120,
        "souls_max_age_s": 45,
        "hold_window_souls": 500,
        "spike_window_s": 120,
        "spike_check_window_s": 60,
        "camp_window_s": [10, 30],
        "objective_soon_s": 75,
    },
    "briefing": {
        "max_lines": {"default": 6, "lane": 8},
        "counter_min_z": 3.0,
        "counter_min_lift_pp": 1.0,
        "laner_weight": 2.0,
        "max_counter_enemies": 4,
    },
}

# Why each number is what it is. Keys are "section.key"; tests require one per policy leaf.
WHY = {
    "economy.spike_threshold": "3200->4800 is the largest bonus step in every category (builds.md 2.1)",
    "economy.approach_threshold": "median 1.4 min from 3200 to 4800 (builds.md 3.2): the approach window",
    "economy.thresholds": "assets_heroes.json cost_bonuses, one table for all heroes (builds.md 2.1)",
    "economy.bonus": "assets_heroes.json cost_bonuses, cumulative (builds.md 2.1)",
    "economy.souls_per_stat": "cheapest pure-stat exchange rates: 8% WD / 10 SP for 800 (builds.md 3.1)",
    "economy.vitality_souls_per_point": "~830 souls-eq for the 18-point step, median hero at 7.8k NW (builds.md 3.1)",
    "economy.start_souls": "net-worth thresholds = required_gold + 600 starting souls (builds.md 2.6)",
    "economy.nw_curve_min": "average net worth by minute, all ranks, since 11-26 (builds.md 2.7)",
    "economy.first_4800_min": "first 4800 in any category by rank band (builds.md 3.2)",
    "economy.nw_at_first_4800": "net worth at first 4800, high rank p25/p50/p75 (builds.md 3.2)",
    "economy.late_flag": "main category still <4800 at 12 min = late (builds_facts.json BUILD_POLICY.late_flag)",
    "economy.fast_path": "fastest observed paths to 4800 (builds.md 3.3)",
    "economy.archetype_spike_min": "4.8k step timing by archetype, Oracle+, +-2 min (builds.md 3.5)",
    "economy.archetype_heroes": "heroes builds.md 3.5 names explicitly; others use their main category",
    "economy.ult_nw": "ultimate unlocks at 3,800 net worth (builds.md 2.6)",
    "economy.t3_ability_min": "first T3 ability, high rank median (builds.md 3.2)",
    "economy.guardian_souls": "generic-data objective_params.tier1_gold_kill, build 6882",
    "economy.walker_souls": "generic-data objective_params.tier2_gold_kill, build 6882",
    "economy.midboss_bounty": "10-30 patch notes: Mid Boss bounty 1500 + 25/min (builds.md 6)",
    "economy.bridge_buff_s": "misc-entities powerup modifier duration 160 s, build 6882",
    "income.source": "where the income table comes from",
    "income.cols": "column order of income.cum",
    "income.cum": "measured cumulative souls per player by source; rates are differences between rows",
    "income.wave_interval_s": "trooper waves every 30 s (PLAN.md 5)",
    "income.neutral_unit_souls": "npc-units gold_reward per creature (weak/normal/strong, Sinner's), build 6882",
    "income.neutral_growth_per_min": "npc-units gold_reward_bonus_percent_per_minute = 1.08",
    "phase.approach_invested": "holding 3200 in the main category = one purchase from the spike (builds.md 3.2)",
    "phase.spike_invested": "4800 held = first spike done (builds.md 2.1)",
    "phase.first_spike_nw": "p25 net worth at first 4800, high rank (builds.md 3.2)",
    "phase.first_spike_open_s": "p25 time of first 4800, high rank = 8.8 min (builds.md 3.2); prior only",
    "phase.mid_nw": "p75 net worth at first 4800 (builds.md 3.2): past the first-spike cluster",
    "phase.mid_time_s": "12:00 late flag (builds_facts.json late_flag); prior only",
    "phase.lane_hard_end_s": "14:00, same as APP_POLICY.route_collapse_after_s: lanes are over",
    "phase.late_nw": "average net worth at ~20-22 min, the first-T4 era (builds.md 2.7, 3.5)",
    "phase.late_time_s": "first T4 at 20-22 min for gun heroes (builds.md 3.5); prior only",
    "phase.late_hard_s": "30:00: buff books level 3, everyone holds T4s",
    "phase.walkers_mid": "a destroyed Walker means lanes are open (flex slot, builds.md 2.4)",
    "lane.api_path": "duo-vs-duo lead curve; samples at 3/6/9/12/15 min as the game records them",
    "lane.min_unix_timestamp": "current patch boundary 11-26 18:00 UTC (builds.md 5.2 item 7)",
    "lane.max_time_s": "15:00 = last sample before the recording cadence coarsens",
    "lane.stats": "kills and deaths curves for the kill-threat read",
    "lane.min_lane_n": "use your own lane's row only with >= 1000 matchups, else pool the 3 lanes",
    "lane.min_n": "below 300 matchups the 3-minute lead SE exceeds ~45 souls: not shown",
    "lane.min_duo_n": "exact enemy duo replaces per-enemy reads only with >= 500 matchups",
    "lane.z": "an interval is 'yours' or 'theirs' only when the lead change is >= 2 SE",
    "lane.min_step_souls": "ignore lead changes under 40 souls per 3 min (<4% of a player's lane income)",
    "lane.ref_time_s": "9:00 = last sample inside the laning phase for most matches",
    "lane.verdict_souls": "150 souls duo lead at 9:00 ~ 2/3 of one wave for one player: a real edge",
    "lane.kill_min_delta": "API rounds kills/deaths to 0.1: only differences >= 0.2 are reported",
    "lane.camp_radius": "same as APP_POLICY.my_camps_radius",
    "lane.buff_adjacent_s": "a bridge buff is 'yours' when it is within ~25 s on foot",
    "geometry.walk_detour": "straight-line distance x1.3 for streets; heuristic, ziplines are faster",
    "geometry.urn_buffer_s": "arrive ~20 s around the spawn: the urn has to be carried, not tagged",
    "geometry.urn_lead_s": "show the rotate line 30-50 s ahead depending on travel time",
    "geometry.far_travel_s": "more than ~55 s away = cross-map: trade your lane instead",
    "geometry.free_roam_lead_s": "after laning your position is unknown: one fixed 40 s lead",
    "values.urn_personal_souls": "urn income averages 193 souls/player by 15:00 over both teams -> ~350-390 "
                                 "for the delivering side (income table); medium confidence",
    "values.team_weight": "a teammate's soul is worth 0.3 of your own for ranking; heuristic",
    "values.contest_p": "contested objectives are taken about half the time; heuristic",
    "values.urn_far": "shoving a wave while enemies rotate ~ half a wave + Guardian damage; heuristic",
    "values.mid_boss": "bounty 1500+25/min split by 6, plus Rejuvenator; heuristic rank only",
    "values.rift": "Unstable Rift reward is not in the research: ranked below Urn; heuristic",
    "values.bridge_buff": "160 s of roughly T1-item stats (12% fire rate / 15 SP / 200 HP at 5 min); heuristic",
    "values.spiked": "first-spike cluster is a fight/objective cue (builds.md 3.2); heuristic value",
    "values.hold": "avoiding an off-path buy when <= 500 souls from the spike; heuristic",
    "values.spike_check": "one reminder at the median spike time when souls are unknown; heuristic",
    "values.idle_soul_frac": "unspent souls give no stats; >=3200 in a category at 12 min is +6.7pp (builds.md 3.4)",
    "values.pre_objective_boost": "shop before a contested objective: stats count in the fight; heuristic",
    "values.camp_units": "creatures per camp is not in the data: assume 3; heuristic",
    "values.box_trip_default": "boxes earn ~55 souls/min for the average player at 3-9 min (income table)",
    "move.max_chars": "one glanceable line on the card (DESIGN.md)",
    "move.min_display_s": "a line that vanishes in under ~6 s cannot be read in peripheral vision",
    "move.max_display_s": "a line that stays becomes wallpaper (attention budget)",
    "move.reshow_s": "the same advice is not repeated: once per event; buys may repeat after 60 s",
    "move.max_shows": "one event = one line; an unbought spike item may be repeated twice, then silence",
    "move.preempted_reshow_s": "a pre-empted line may return shortly after the urgent one",
    "move.exit_grace_s": "souls OCR noise must not blink a line off and on",
    "move.switch_margin": "a challenger must be 25% better to replace the shown line (hysteresis)",
    "move.preempt_factor": "only a priority-1 line 1.5x better may cut the minimum display time",
    "move.min_gap_s": "a short quiet gap between two different lines",
    "move.max_new_per_min": "hard cap on new lines per minute (attention budget)",
    "move.min_score": "below ~40 souls-eq nothing is worth a glance",
    "move.priority_cut": "score >= 1000 = act now (1), >= 250 = soon (2), else filler (3)",
    "move.reset_back_s": "clock jumped back by 2 min = new match (APP_POLICY.new_match_drop_s)",
    "move.souls_max_age_s": "buy lines need a soul count at most 45 s old",
    "move.hold_window_souls": "within 500 souls of completing the spike: do not spend elsewhere",
    "move.spike_window_s": "the spike cue is shown for at most 2 min after it is detected",
    "move.spike_check_window_s": "the prior-based reminder is valid for 1 min",
    "move.camp_window_s": "camp lines from 10 s before to 30 s after the spawn",
    "move.objective_soon_s": "a contested objective within 75 s makes shopping urgent",
    "briefing.max_lines": "sections stay short enough to read before the match starts (lane has more inputs)",
    "briefing.counter_min_z": "research gate |z| >= 3 (builds.md 5.3)",
    "briefing.counter_min_lift_pp": "research gate |lift| >= 1 pp (builds.md 5.3)",
    "briefing.laner_weight": "lane opponents count double (TEAM_POLICY.laner_weight)",
    "briefing.max_counter_enemies": "counter lines for the laners plus the worst other threats",
}

# Rationale per live rule and per briefing section (tests require every registry entry here).
RATIONALE = {
    "buy": "Completing an investment threshold is free stats: 3200->4800 = +28 weapon pts / +19 SP / "
           "+18% base HP for 1600 souls (builds.md 2.1, 3.1). Unspent souls give nothing (3.4).",
    "spiked": "The first-spike cluster (4.8k + ult + 8 AP at 6.6-8k NW) is a fight/objective cue (builds.md 3.2).",
    "spike_check": "Souls are not visible to the overlay (builds.md 7): one prior-based reminder at the "
                   "median first-spike time, never a fake 'buy now'.",
    "urn": "Urn 10:00 then every 5:00, York first (PLAN.md 5); reach is decided by map geometry.",
    "mid": "Mid Boss respawn is clear-relative (rules.py); bounty 1500+25/min + Rejuvenator (builds.md 6).",
    "rift": "Rift opens 20 s after the global announcement (rules.py); reward value unknown -> low rank.",
    "bridge": "Bridge buffs on a fixed 5:00 grid, 160 s of stats (game data); only for adjacent lanes.",
    "camp": "Camp first spawns 2:00/5:00/8:00 are silent in the timer layer; neutral income only becomes "
            "material after 6 min (income table), so the line says 'when the wave is shoved'.",
    "boxes": "Wave first, boxes as filler: a wave is ~210 souls per player, a box trip ~50 (income table).",
    "lane": "Duo lead curve from lane-soul-curve: the intervals where your lead grows are your windows.",
    "spike": "Spike plan from the investment table (exact) + spike timing percentiles (builds.md 3).",
    "threats": "Per-enemy counter lifts gated at n, |z| >= 3, >= 1 pp (builds.md 4.2, 5.3).",
    "objectives": "Timer schedules (rules.py) + lane geometry + spike timing by archetype (builds.md 3.5).",
    "dont": "Traps the research measured (builds.md 2.5, 3.1, 3.4, 4.2, 5.2).",
}


# ============================================================================================
# small helpers
def _g(o, k, d=None):
    """Field of a dict or an object (contexts, states, plans and intel are duck-typed)."""
    if o is None:
        return d
    if isinstance(o, dict):
        return o.get(k, d)
    return getattr(o, k, d)


def _val(x):
    """Unwrap buildplan.Obs-like values -> (value, observed_at_s | None)."""
    if x is not None and hasattr(x, "value") and hasattr(x, "at_s"):
        return x.value, x.at_s
    return x, None


def clock(s):
    s = max(0, int(math.floor(s + 1e-6)))
    return f"{s // 60}:{s % 60:02d}"


def _k(souls):
    return f"{souls / 1000:.1f}k".replace(".0k", "k")


def _fit(variants, n):
    """First variant that fits n chars; else the last one, hard-cut."""
    for v in variants:
        if len(v) <= n:
            return v
    return variants[-1][:n]


def _interp(points, x):
    """Piecewise-linear through sorted (x, y); linear extrapolation past the ends."""
    if x <= points[0][0]:
        return points[0][1]
    for (x0, y0), (x1, y1) in zip(points, points[1:]):
        if x <= x1:
            return y0 + (y1 - y0) * (x - x0) / (x1 - x0)
    (x0, y0), (x1, y1) = points[-2], points[-1]
    return y1 + (y1 - y0) * (x - x1) / (x1 - x0)


# ============================================================================================
# facts: whatever the caller has (buildplan facts, the research JSON, or nothing) -> one view
class Facts:
    """Read-only view. Sources, best first: explicit facts (buildplan.load_facts shape with a
    'research' subset, or the full research JSON), research/builds_facts.json next to the source
    tree, then the copies embedded in STRATEGY_POLICY (economy only: no counter table)."""

    def __init__(self, gamedata=None, facts=None, pol=STRATEGY_POLICY, research_path=RESEARCH):
        self.pol, self.gd = pol, gamedata or {}
        self.notes = []
        full = None
        if isinstance(facts, dict) and "investment" in facts:       # the research JSON itself
            full, facts = facts, None
        elif research_path:
            try:
                full = json.loads(Path(research_path).read_text())
            except (OSError, ValueError):
                full = None
        sub = (facts or {}).get("research") if isinstance(facts, dict) else None
        if full and full.get("game_build") not in (None, pol["game_build"]):
            self.notes.append(f"research facts are for build {full.get('game_build')}, policy for {pol['game_build']}")
        build = self.gd.get("client_version")
        if build is not None and build != pol["game_build"]:
            self.notes.append(f"game data build {build} != strategy research build {pol['game_build']}: re-check")
        e = pol["economy"]
        # investment tables -------------------------------------------------------------
        self.tables = {c: list(zip(e["thresholds"], e["bonus"][c])) for c in CATS}
        t = ((facts or {}).get("cost_bonuses") or {}).get("table") if isinstance(facts, dict) else None
        if t:
            self.tables = {c: [tuple(x) for x in t[c]] for c in CATS if c in t} or self.tables
        elif full:
            cats = (full.get("investment") or {}).get("categories") or {}
            for c in CATS:
                if c in cats:
                    self.tables[c] = list(zip(cats[c]["thresholds"], cats[c]["bonus_cumulative"]))
        # items -------------------------------------------------------------------------
        self.items = {}
        src = (facts or {}).get("items") if isinstance(facts, dict) else None
        rows = list(src.values()) if isinstance(src, dict) and src else (self.gd.get("items") or [])
        for it in rows:
            if it.get("slot") in CATS and 0 < (it.get("tier") or 0) <= 4:
                self.items[it["name"].lower()] = it
                self.items[str(it["id"])] = it
                if it.get("class"):
                    self.items[it["class"].lower()] = it
        # research tables ---------------------------------------------------------------
        self.counters = ((sub or {}).get("counters_by_enemy_hero")
                         or ((full or {}).get("counters_by_enemy_hero") or {}).get("table") or {})
        self.main_cat = ((sub or {}).get("hero_main_category_fallback")
                         or (full or {}).get("hero_main_category_fallback") or {})
        curve = (sub or {}).get("nw_curve") or ((full or {}).get("net_worth_curve_avg") or {}).get("minutes_to_nw")
        curve = curve or e["nw_curve_min"]
        self.nw_points = [(0.0, float(e["start_souls"]))] + sorted((float(m) * 60, float(v)) for m, v in curve.items())
        self.unresolved = (sub or {}).get("unresolved") or (full or {}).get("unresolved") or []
        if not self.counters:
            self.notes.append("research counter table not available (research/builds_facts.json not shipped)")

    def item(self, ref):
        return self.items.get(str(ref).strip().lower())

    def invested(self, owned):
        """-> ({cat: souls held}, [unknown refs]). Held-item model (builds.md 2.1)."""
        inv, unknown = {c: 0 for c in CATS}, []
        for o in owned or []:
            it = self.item(_g(o, "name", o) if not isinstance(o, (str, int)) else o)
            if it:
                inv[it["slot"]] += it["cost"]
            else:
                unknown.append(str(o))
        return inv, unknown

    def bonus_at(self, cat, invested):
        b = 0
        for thr, bonus in self.tables[cat]:
            if invested >= thr:
                b = bonus
        return b

    def step_value(self, cat, b_from, b_to):
        """Souls-equivalent of an investment bonus step (builds.md 3.1 exchange rates; heuristic)."""
        e = self.pol["economy"]
        rate = e["vitality_souls_per_point"] if cat == "vitality" else e["souls_per_stat"][cat]
        return max(0.0, (b_to - b_from) * rate)

    def nw_at(self, t_s):
        return _interp(self.nw_points, t_s)

    def time_for_nw(self, nw):
        return _interp([(v, t) for t, v in self.nw_points], nw)

    def hero_category(self, hero):
        """-> (category | 'mixed' | None, share | None) from the research fallback table."""
        if not hero:
            return None, None
        for c in ("weapon", "spirit"):
            for name, share in (self.main_cat.get(c) or {}).items():
                if name.lower() == hero.lower():
                    return c, share
        if any(n.lower() == hero.lower() for n in self.main_cat.get("mixed") or []):
            return "mixed", None
        return None, None


def income_rate(col, t_s, pol=STRATEGY_POLICY):
    """Measured souls per minute per player from one source in the 3-minute bucket containing t_s."""
    inc = pol["income"]
    i = inc["cols"].index(col)
    ts = sorted(inc["cum"])
    prev_t, prev = 0, 0
    for t in ts:
        if t_s <= t or t == ts[-1]:
            return (inc["cum"][t][i] - prev) / ((t - prev_t) / 60.0)
        prev_t, prev = t, inc["cum"][t][i]


def wave_souls(pol=STRATEGY_POLICY):
    """Souls one player earns per trooper wave (lane income incl. orbs, 3-15 min: ~420/min)."""
    return income_rate("lane", 400, pol) * pol["income"]["wave_interval_s"] / 60.0


# ============================================================================================
# phase model
@dataclass(frozen=True)
class PhaseRead:
    phase: str
    index: int
    basis: str                 # "observed" (souls / inventory / Walkers) or "prior" (clock only)
    why: str
    net_worth: float           # observed or prior
    late_spike: bool = False   # past the 12:00 flag with the main category still under 4800
    in_lane: bool = True       # MAP state: lanes still intact (clock < 14:00 and no Walker down).
                               # Independent of the power phase: an early 4.8k does not end the lane.


def phase_of(match_time, net_worth=None, main_invested=None, walkers=0, prev_index=0, facts=None,
             pol=STRATEGY_POLICY):
    """Pure. laning -> first_spike -> mid -> late; never moves back (prev_index).
    Observed inputs win over the clock (builds.md 2.7: use net-worth targets, not clock times); the
    clock alone is a prior and only hard caps (14:00, 30:00) override observations."""
    p, t = pol["phase"], float(match_time or 0)
    observed = net_worth is not None or main_invested is not None
    idx, why = 0, "start"
    if main_invested is not None and main_invested >= p["approach_invested"]:
        idx, why = 1, f"{main_invested} held in main category (>= {p['approach_invested']})"
    elif net_worth is not None and net_worth >= p["first_spike_nw"]:
        idx, why = 1, f"net worth {net_worth:.0f} >= {p['first_spike_nw']}"
    elif not observed and t >= p["first_spike_open_s"]:
        idx, why = 1, f"clock >= {clock(p['first_spike_open_s'])} (prior)"
    elif t >= p["mid_time_s"]:
        idx, why = 1, f"clock >= {clock(p['mid_time_s'])}"
    if main_invested is not None and main_invested >= p["spike_invested"]:
        idx, why = 2, f"{main_invested} held in main category: spike done"
    elif net_worth is not None and net_worth >= p["mid_nw"]:
        idx, why = 2, f"net worth {net_worth:.0f} >= {p['mid_nw']}"
    elif not observed and t >= p["mid_time_s"]:
        idx, why = 2, f"clock >= {clock(p['mid_time_s'])} (prior)"
    elif t >= p["lane_hard_end_s"]:
        idx, why = 2, f"clock >= {clock(p['lane_hard_end_s'])}: lanes are over"
    if walkers and walkers >= p["walkers_mid"] and idx < 2:
        idx, why = 2, f"{walkers} Walker(s) down"
    if net_worth is not None and net_worth >= p["late_nw"]:
        idx, why = 3, f"net worth {net_worth:.0f} >= {p['late_nw']}"
    elif net_worth is None and t >= p["late_time_s"]:
        idx, why = 3, f"clock >= {clock(p['late_time_s'])} (prior)"
    elif t >= p["late_hard_s"]:
        idx, why = 3, f"clock >= {clock(p['late_hard_s'])}"
    if idx < prev_index:
        idx, why = prev_index, "kept (phases never move back)"
    nw = net_worth if net_worth is not None else (facts.nw_at(t) if facts else None)
    late = (main_invested is not None and main_invested < p["spike_invested"]
            and t >= pol["economy"]["late_flag"]["minute"] * 60)
    in_lane = t < p["lane_hard_end_s"] and not (walkers and walkers >= p["walkers_mid"])
    return PhaseRead(PHASES[idx], idx, "observed" if observed else "prior", why, nw, late, in_lane)


# ============================================================================================
# lane curves (DATA layer). fetch_* touches the network: pre-match / background thread only.
def lane_ids(gamedata):
    return {l["name"]: l["index"] for l in (gamedata or {}).get("lanes", [])}


def fetch_lane_curves(api, hero_id, enemy_ids, names=None, pol=STRATEGY_POLICY):
    """PRE-MATCH ONLY (network; cached on disk by intel.Api). One call for your hero's usual lane
    curve, one per enemy laner, one for the exact enemy duo. -> dict for MatchContext.lane_curves.
    Any failed call is simply missing (the briefing degrades)."""
    lp, names = pol["lane"], names or {}
    common = dict(group_by="assigned_lane", max_time_s=lp["max_time_s"], min_matches=1,
                  min_unix_timestamp=lp["min_unix_timestamp"], stats=lp["stats"])
    out = {"window_min_unix": lp["min_unix_timestamp"], "baseline": None, "vs": {}, "enemy_duo": None}
    out["baseline"] = api.get(lp["api_path"], hero_ids=hero_id, **common)
    enemy_ids = [e for e in dict.fromkeys(enemy_ids or []) if e is not None]
    for e in enemy_ids:
        out["vs"][names.get(e, str(e))] = api.get(lp["api_path"], hero_ids=hero_id, enemy_hero_ids=e, **common)
    if len(enemy_ids) == 2:
        out["enemy_duo"] = api.get(lp["api_path"], hero_ids=hero_id,
                                   enemy_hero_ids=",".join(str(e) for e in sorted(enemy_ids)), **common)
    return out


@dataclass
class LaneRead:
    """A duo's soul lead over the enemy duo at the recorded sample times (+ per-interval verdicts)."""
    label: str
    times: list
    lead: list
    se: list
    n: int
    scope: str                         # "Broadway lanes" | "all lanes"
    windows: list = field(default_factory=list)   # [(t0, t1, "press" | "respect" | "even", change, se)]
    rel_ref: float = None              # lead minus your hero's usual lead at ref_time_s
    rel_se: float = None
    deaths: tuple = None               # (matchup, usual, se) duo deaths by ref_time_s
    kills: tuple = None

    def at(self, t):
        return self.lead[self.times.index(t)] if t in self.times else None


def _merge_rows(rows, lane_id, lp):
    """-> (times, mean, se, n, scope_is_lane, stats) pooling rows by sample count. Uses only your
    lane's row when it has enough matchups (lanes differ: Broadway reads are not side-lane reads)."""
    rows = [r for r in rows or [] if r.get("sample_times_s")]
    if not rows:
        return None
    own = [r for r in rows if lane_id is not None and r.get("assigned_lane") == lane_id
           and r.get("matches_played", 0) >= lp["min_lane_n"]]
    use = own or rows
    times = sorted(set(use[0]["sample_times_s"]).intersection(*[set(r["sample_times_s"]) for r in use[1:]]))
    mean, se = [], []
    for t in times:
        num = var = tot = 0.0
        for r in use:
            i = r["sample_times_s"].index(t)
            n = r["sample_matches"][i]
            num += n * r["net_worth_diff"][i]
            var += n * r["net_worth_diff_std"][i] ** 2
            tot += n
        if not tot:
            return None
        mean.append(num / tot)
        se.append(math.sqrt(var) / tot)
    stats = {}
    for name in ("kills", "deaths"):
        for t in times:
            num = var = tot = 0.0
            for r in use:
                st = (r.get("stats") or {}).get(name)
                if not st:
                    continue
                i = r["sample_times_s"].index(t)
                n = r["sample_matches"][i]
                num += n * st["value"][i]
                var += n * st["value_std"][i] ** 2
                tot += n
            if tot:
                stats.setdefault(name, {})[t] = (num / tot, math.sqrt(var) / tot)
    return times, mean, se, int(sum(r.get("matches_played", 0) for r in use)), bool(own), stats


def read_lane(label, rows, baseline_rows=None, lane_id=None, lane_name=None, pol=STRATEGY_POLICY, min_n=None):
    """Pure. API rows (group_by=assigned_lane) -> LaneRead, or None below the sample floor.
    Interval verdicts: change of the lead between samples (lead is 0 at 0:00); 'press' / 'respect'
    need |change| >= min_step_souls and >= z * SE (see _windows for the SE)."""
    lp = pol["lane"]
    m = _merge_rows(rows, lane_id, lp)
    if not m or m[3] < (lp["min_n"] if min_n is None else min_n):
        return None
    times, lead, se, n, own, stats = m
    rd = LaneRead(label, times, lead, se, n, f"{lane_name} lanes" if own and lane_name else "all lanes")
    rd.windows = _windows(times, lead, se, lp)
    ref = lp["ref_time_s"]
    b = _merge_rows(baseline_rows, lane_id if own else None, lp) if baseline_rows else None
    if b and ref in times and ref in b[0]:
        i, j = times.index(ref), b[0].index(ref)
        rd.rel_ref, rd.rel_se = lead[i] - b[1][j], math.sqrt(se[i] ** 2 + b[2][j] ** 2)
        for name in ("deaths", "kills"):
            if ref in stats.get(name, {}) and ref in b[5].get(name, {}):
                mv, ms = stats[name][ref]
                bv, bs = b[5][name][ref]
                setattr(rd, name, (mv, bv, math.sqrt(ms * ms + bs * bs)))
    return rd


def _windows(times, lead, se, lp):
    """[(t0, t1, press | respect | even, change, se_change)] between samples; lead is 0 at 0:00.
    SE of a change = sqrt(se_b^2 - se_a^2): the lead behaves like a sum of increments (its spread
    grows 0.75k -> 1.5k -> 2.4k -> 3.4k -> 4.4k souls over the five samples), so the variance of one
    increment is the growth in variance. Floored at the later sample's SE / 2."""
    out, pt, pv, ps = [], 0, 0.0, 0.0
    for t, v, s in zip(times, lead, se):
        d, sd = v - pv, max(math.sqrt(max(s * s - ps * ps, 0.0)), s / 2)
        kind = "even"
        if abs(d) >= lp["min_step_souls"] and abs(d) >= lp["z"] * sd:
            kind = "press" if d > 0 else "respect"
        out.append((pt, t, kind, d, sd))
        pt, pv, ps = t, v, s
    return out


def _spans(windows, kind):
    """Merge adjacent intervals of one kind -> 'a-b, c-d' clock text."""
    out = []
    for t0, t1, k, *_ in windows:
        if k != kind:
            continue
        if out and out[-1][1] == t0:
            out[-1][1] = t1
        else:
            out.append([t0, t1])
    return ", ".join(f"{clock(a)}-{clock(b)}" for a, b in out)


# ============================================================================================
# geometry (EXACT positions, HEURISTIC walking speed)
class Geo:
    def __init__(self, gamedata, pol=STRATEGY_POLICY):
        self.gd, self.pol = gamedata or {}, pol
        self._anchors = {}
        try:
            from .routes import ROUTE_POLICY
            self.speed = ROUTE_POLICY["speed_ups"]
        except Exception:
            self.speed = 275.6

    def lanes(self):
        return list((self.gd.get("lane_paths") or {}).keys())

    def anchor(self, lane, team):
        if (lane, team) not in self._anchors:      # pure function of static map data
            from .routes import lane_anchor
            self._anchors[(lane, team)] = lane_anchor(self.gd, lane, team)
        return self._anchors[(lane, team)]

    def river_point(self, lane):
        return min(self.gd["lane_paths"][lane], key=lambda p: abs(p[1]))

    def travel_s(self, a, b):
        return math.hypot(a[0] - b[0], a[1] - b[1]) * self.pol["geometry"]["walk_detour"] / self.speed

    def to_lane_river(self, lane, team, target_lane):
        """Seconds on foot from your lane position to another lane's river crossing, or None."""
        try:
            return self.travel_s(self.anchor(lane, team), self.river_point(target_lane))
        except Exception:
            return None

    def nearest(self, lane, team, key):
        """-> (seconds, point) to the nearest gamedata[key] entry (powerups, rifts), or (None, None)."""
        try:
            a = self.anchor(lane, team)
            pts = self.gd.get(key) or []
            best = min(pts, key=lambda p: math.hypot(p["x"] - a[0], p["y"] - a[1]))
            return self.travel_s(a, (best["x"], best["y"])), best
        except Exception:
            return None, None

    def my_camps(self, lane, team):
        """{rule id: [camp names nearest first]} within camp_radius on your side or contested."""
        kinds = {"weak": "small", "medium": "medium", "strong": "large", "vault": "sinner"}
        out = {v: [] for v in kinds.values()}
        try:
            a = self.anchor(lane, team)
        except Exception:
            return out
        rows = []
        for c in self.gd.get("camps") or []:
            d = math.hypot(c["x"] - a[0], c["y"] - a[1])
            if c.get("kind") in kinds and c.get("side") in (str(team), "contested") and d <= self.pol["lane"]["camp_radius"]:
                rows.append((d, kinds[c["kind"]], c["name"]))
        for d, k, name in sorted(rows):
            out[k].append((name, d * self.pol["geometry"]["walk_detour"] / self.speed))
        return out


def _camp_name(raw):
    for junk in ("_camp", "_neutrals", "_vault"):
        raw = raw.replace(junk, "")
    return " ".join(raw.replace("_0", " ").replace("_", " ").split())


# ============================================================================================
# briefing
@dataclass(frozen=True)
class Line:
    text: str
    confidence: str            # H | M | L
    basis: str                 # data | research | rule
    source: str = ""

    def render(self):
        return f"{self.text}  [{self.confidence} {self.basis}: {self.source}]" if self.source \
            else f"{self.text}  [{self.confidence} {self.basis}]"


@dataclass
class Section:
    id: str
    title: str
    lines: list = field(default_factory=list)
    headline: str = ""         # lane section only: the short card line

    def add(self, text, confidence, basis, source=""):
        self.lines.append(Line(text, confidence, basis, source))


@dataclass
class Briefing:
    hero: str
    sections: list = field(default_factory=list)
    headline: str = ""         # the ONE short line the in-game card may show (<= 60 chars)
    notes: list = field(default_factory=list)
    policy: str = STRATEGY_POLICY["version"]

    def section(self, sid):
        return next((s for s in self.sections if s.id == sid), None)

    def lines(self, with_basis=True):
        out = []
        for s in self.sections:
            out.append(s.title.upper())
            out += ["  " + (l.render() if with_basis else l.text) for l in s.lines]
        out += [f"note: {n}" for n in self.notes]
        return out

    def to_dict(self):
        return {"hero": self.hero, "headline": self.headline, "policy": self.policy, "notes": list(self.notes),
                "sections": [{"id": s.id, "title": s.title,
                              "lines": [{"text": l.text, "confidence": l.confidence, "basis": l.basis,
                                         "source": l.source} for l in s.lines]} for s in self.sections]}


@dataclass
class MatchContext:
    """Everything the briefing can use; all optional except what you know. Dicts work too."""
    hero: str = ""
    team: int = None
    lane: str = None
    ally_laner: str = None
    enemy_laners: list = field(default_factory=list)
    enemy_team: list = field(default_factory=list)
    team_intel: object = None      # teamintel.TeamIntel
    intel: object = None           # intel.Intel
    build_plan: object = None      # buildplan.BuildPlan
    lane_curves: dict = None       # fetch_lane_curves(...)


@dataclass
class LiveState:
    """Everything next_move can use; only match_time is required. Dicts work too."""
    match_time: float = None
    souls: object = None           # unspent souls: int or Obs(value, at_s); None = unknown
    souls_at: float = None         # match time the soul count was read (None = now)
    owned: object = None           # item names / ids held; None = unknown
    plan: object = None            # buildplan.BuildPlan
    upcoming: list = field(default_factory=list)   # engine.upcoming(now)
    lane: str = None
    team: int = None
    hero: str = None
    phase: str = None              # override the phase model
    walkers: int = 0               # enemy Walkers destroyed, if known
    box_trip: dict = None          # {"value": souls, "eta_s": seconds, "stops": n} for the next trip


@dataclass(frozen=True)
class Move:
    text: str
    priority: int              # 1 act now, 2 soon, 3 filler
    reason: str
    kind: str
    key: str
    score: float               # souls-equivalent used for ranking
    confidence: str = "M"
    basis: str = "rule"
    family: str = "default"    # display-time / re-show class in STRATEGY_POLICY["move"]


class _Ctx:
    """Normalised briefing context."""

    def __init__(self, raw, facts):
        self.hero = (_g(raw, "hero") or "").strip()
        self.team = _g(raw, "team")
        self.lane = _g(raw, "lane")
        self.ally = _g(raw, "ally_laner")
        self.laners = [e for e in (_g(raw, "enemy_laners") or []) if e]
        team = [e for e in (_g(raw, "enemy_team") or []) if e]
        self.enemies = list(dict.fromkeys(self.laners + team))
        self.team_intel = _g(raw, "team_intel")
        self.intel = _g(raw, "intel")
        self.plan = _g(raw, "build_plan")
        self.curves = _g(raw, "lane_curves") or {}
        cat = _g(self.plan, "primary") or _g(self.team_intel, "main_category")
        self.cat_source = "your build data" if cat in CATS else "research fallback table"
        self.cat_share = None
        if cat not in CATS:
            cat, self.cat_share = facts.hero_category(self.hero)
        self.cat = cat             # weapon | spirit | vitality | mixed | None


def _plan_view(plan, facts, owned=None):
    """Duck-typed BuildPlan -> {cat, threshold, missing, b_from, b_to, steps[(name, price, gain)],
    invested} or None. With `owned`, investment is recomputed (the plan may be older than the
    inventory) and steps already held are dropped."""
    tgt = _g(plan, "target")
    cat = _g(tgt, "cat")
    if not tgt or cat not in CATS or _g(plan, "ok", True) is False:
        return None
    thr = _g(tgt, "threshold")
    inv = (_g(plan, "invested") or {}).get(cat)
    held = set()
    if owned is not None:
        inv = facts.invested(owned)[0][cat]
        held = {facts.item(o)["name"].lower() for o in owned if facts.item(o)}
    if inv is None:
        inv = thr - (_g(tgt, "missing") or 0)
    steps = []
    for s in _g(plan, "steps") or []:
        name = _g(s, "item") or _g(s, "name")
        if not name or name.lower() in held:
            continue
        steps.append((name, int(_g(s, "price") or 0), int(_g(s, "gain") or 0)))
    return {"cat": cat, "threshold": thr, "missing": max(0, thr - inv), "invested": inv,
            "b_from": facts.bonus_at(cat, inv), "b_to": facts.bonus_at(cat, thr), "steps": steps}


# ---- sections ------------------------------------------------------------------------------
def _sec_lane(st, c):
    pol, lp = st.pol, st.pol["lane"]
    sec = Section("lane", "Lane plan")
    lane_id = lane_ids(st.gd).get(c.lane)
    reads, duo = [], None
    base = c.curves.get("baseline")
    for e in c.laners:
        r = read_lane(e, (c.curves.get("vs") or {}).get(e), base, lane_id, c.lane, pol)
        if r:
            reads.append(r)
    if c.curves.get("enemy_duo") and len(c.laners) == 2:
        duo = read_lane(" + ".join(c.laners), c.curves["enemy_duo"], base, lane_id, c.lane, pol, lp["min_duo_n"])
    src = "lane-soul-curve since 11-26"
    ref = lp["ref_time_s"]
    for r in ([duo] if duo else []) + reads:
        pts = [t for t in (180, ref, r.times[-1]) if t in r.times]
        txt = f"vs {r.label}: duo soul lead " + ", ".join(f"{r.at(t):+.0f} @{clock(t)}" for t in pts)
        if r.rel_ref is not None and abs(r.rel_ref) >= lp["z"] * r.rel_se:
            txt += f" ({r.rel_ref:+.0f} vs your usual lane at {clock(ref)})"
        i = r.times.index(ref) if ref in r.times else -1
        strong = abs(r.lead[i]) >= lp["z"] * r.se[i] and r.n >= 2 * lp["min_lane_n"]
        sec.add(txt, "H" if strong else "M", "data", f"{src}, n={r.n:,} {r.scope}, +-{r.se[i]:.0f} at {clock(r.times[i])}")
    plan = duo or (_combine(reads, lp) if reads else None)
    if plan:
        def stand(r):
            """-1 / 0 / +1: clearly behind / even / clearly ahead at the reference time."""
            v = r.at(ref)
            if v is None:
                return 0
            sig = abs(v) >= max(lp["verdict_souls"], lp["z"] * r.se[r.times.index(ref)])
            return 0 if not sig else (1 if v > 0 else -1)

        def spans(r):
            bits = [f"{k} {x}" for k in ("press", "respect") if (x := _spans(r.windows, k))]
            return ", ".join(bits)
        per = [(r, spans(r)) for r in (reads if not duo else [duo])]
        parts = [f"vs {r.label}: {sp}" for r, sp in per if sp] or ["no interval is clearly yours or theirs"]
        st_all = stand(plan)
        bad = [r.label for r in reads if stand(r) < 0]
        good = [r.label for r in reads if stand(r) > 0]
        rest = [r.label for r in reads if r.label not in bad]
        if bad and rest and not duo and (good or st_all == 0):
            verdict = "split"
            how = (f"Split lane: {', '.join(bad)} out-earns you, {', '.join(rest)} does not - take your trades into "
                   f"{', '.join(rest)}, give {', '.join(bad)} space.")
        else:
            verdict = "even" if st_all == 0 else ("winning" if st_all > 0 else "losing")
            how = {"winning": "Winning lane: shove, deny their orbs, take camps/boxes between waves, hit the Guardian.",
                   "losing": "Losing lane: farm near your Guardian, secure your orbs, skip trades, catch up on camps.",
                   "even": "Even lane: decided by orbs and by who misses fewer waves."}[verdict]
        sec.add(f"Aggression windows (press = your duo out-earns them, respect = they out-earn you): "
                f"{'; '.join(parts)}. {how}", "M", "data",
                f"change of the duo lead between samples, >= {lp['z']:g} SE and >= {lp['min_step_souls']} souls")
        short = [f"{k} {r.label} {x}" if len(per) > 1 else f"{k} {x}" for r, _sp in per
                 for k in ("press", "respect") if (x := _spans(r.windows, k))]
        sec.headline = _fit([f"Lane {verdict}: " + "; ".join(short), f"Lane {verdict}: " + (short[0] if short else "orbs + waves"),
                             f"Lane {verdict} vs {' + '.join(c.laners)}", f"Lane {verdict}"], pol["move"]["max_chars"])
    else:
        ms = [m for m in (_g(c.intel, "matchups") or []) if _g(m, "lane_wr") is not None]
        for m in ms:
            sd = _g(m, "souls_diff")
            sec.add(f"vs {_g(m, 'enemy')}: {_g(m, 'lane_wr') * 100:.0f}% match win rate when laning against them"
                    + (f", final net worth {sd:+.0f}" if sd is not None else ""), "M", "data",
                    f"hero-counter-stats same lane, n={_g(m, 'n', 0):,}")
        sec.add("No lane soul-curve data for this matchup: default to wave first, trade only with a trooper "
                "or numbers advantage.", "L", "rule", "no data (offline or sample too small)")
    hi_t, lo_t, kw = [], [], []                       # kill threat / window: duo deaths, kills by 9:00 vs usual
    for r in reads:
        if r.deaths and abs(r.deaths[0] - r.deaths[1]) >= lp["kill_min_delta"] \
                and abs(r.deaths[0] - r.deaths[1]) >= lp["z"] * r.deaths[2]:
            (hi_t if r.deaths[0] > r.deaths[1] else lo_t).append(f"{r.label} ({r.deaths[0]:.1f} vs {r.deaths[1]:.1f} usual)")
        if r.kills and r.kills[0] - r.kills[1] >= lp["kill_min_delta"] and r.kills[0] - r.kills[1] >= lp["z"] * r.kills[2]:
            kw.append(f"{r.label} ({r.kills[0]:.1f} vs {r.kills[1]:.1f} usual)")
    bits = []
    if hi_t:
        bits.append(f"HIGH kill threat from {', '.join(hi_t)} duo deaths by {clock(ref)}: keep stamina for the escape")
    if lo_t:
        bits.append(f"low kill threat from {', '.join(lo_t)} duo deaths by {clock(ref)}: you can stand closer to the wave")
    if kw:
        bits.append(f"kill window on {', '.join(kw)} duo kills by {clock(ref)}: commit when they misstep")
    if bits:
        sec.add("Kills: " + "; ".join(bits) + ".", "M", "data", f"{src}, kills/deaths curves")
    w = wave_souls(pol)
    orbs = pol["income"]["cum"][360][1] / pol["income"]["cum"][360][0]
    box = income_rate("box", 300, pol)
    sec.add(f"Wave first: one wave is ~{w:.0f} souls for you ({orbs * 100:.0f}% of lane souls are orbs - secure yours, "
            f"shoot theirs). Boxes pay ~{box:.0f}/min from 3:00: one <=20 s trip right after your wave dies, "
            f"back before the next (waves every {pol['income']['wave_interval_s']} s).", "H", "data",
            "player-performance-curve since 11-26 (income table); PLAN.md 5")
    if c.lane and c.team in (0, 1):
        camps = st.geo.my_camps(c.lane, c.team)
        u = pol["income"]["neutral_unit_souls"]
        bits = []
        for rid, first in (("small", "2:00"), ("medium", "5:00"), ("large", "8:00"), ("sinner", "8:00")):
            if camps[rid]:
                name, secs = camps[rid][0]
                label = _CAMP_LABEL.get(rid, rid.capitalize())
                bits.append(f"{first} {label} ({_camp_name(name)}, ~{secs:.0f} s away, {u[rid]} souls per "
                            f"{'machine' if rid == 'sinner' else 'Haunt'})")
        if bits:
            n3, n6, n9 = income_rate("neutral", 100, pol), income_rate("neutral", 300, pol), income_rate("neutral", 500, pol)
            sec.add("Camps near your lane: " + "; ".join(bits) + f". Average players earn only {n3:.0f}/{n6:.0f}/{n9:.0f} "
                    "souls/min from camps at 0-3/3-6/6-9 min: take one only when your wave is shoved, never instead of a wave.",
                    "M", "data", "gamedata camps + npc-units gold (build 6882); income table")
        secs, _pt = st.geo.nearest(c.lane, c.team, "powerups")
        if secs is not None and secs <= lp["buff_adjacent_s"]:
            sec.add(f"Bridge buff is ~{secs:.0f} s from your lane: grab the 5:00 one after shoving a wave "
                    f"({pol['economy']['bridge_buff_s']} s of +12% fire rate/+35% ammo, +15 spirit/+12% cooldown or +200 HP).",
                    "M", "data", "misc-entities powerup modifiers (build 6882); distance from map data")
    return sec


def _combine(reads, lp):
    """Average several per-enemy reads into one plan read (same sample times)."""
    times = [t for t in reads[0].times if all(t in r.times for r in reads)]
    k = len(reads)
    lead = [sum(r.at(t) for r in reads) / k for t in times]
    se = [math.sqrt(sum(r.se[r.times.index(t)] ** 2 for r in reads)) / k for t in times]
    out = LaneRead(" + ".join(r.label for r in reads), times, lead, se, min(r.n for r in reads), reads[0].scope)
    out.windows = _windows(times, lead, se, lp)
    return out


def _archetype(st, hero):
    """Spike-timing archetype: the heroes builds.md 3.5 names, else the main category."""
    e = st.pol["economy"]
    for name, a in e["archetype_heroes"].items():
        if hero and name.lower() == hero.lower():
            return a
    cat = st.facts.hero_category(hero)[0]
    return cat if cat in e["archetype_spike_min"] else None


def _my_spike_eta(st, c):
    """-> (category | None, lo_min, hi_min, source text). Minutes of your first 4.8k (prior)."""
    e = st.pol["economy"]
    arch = _archetype(st, c.hero) or (c.cat if c.cat in e["archetype_spike_min"] else None)
    if arch:
        lo, hi = e["archetype_spike_min"][arch]
        fp = e["fast_path"].get(c.cat)
        if fp:                       # your target is the fast path; the archetype window is what is typical
            lo = fp["minute"]
        return c.cat, lo, max(hi, lo), "builds.md 3.3, 3.5"
    q = e["first_4800_min"]
    return None, q["high"]["p50"], q["low"]["p50"], "builds.md 3.2"


def _sec_spike(st, c):
    e, f = st.pol["economy"], st.facts
    sec = Section("spike", "Spike plan")
    pv = _plan_view(c.plan, f)
    cat = (pv or {}).get("cat") or (c.cat if c.cat in ("weapon", "spirit") else None)
    thr, app = e["spike_threshold"], e["approach_threshold"]
    if cat:
        b0, b1 = f.bonus_at(cat, app), f.bonus_at(cat, thr)
        share = f" ({c.cat_share * 100:.0f}% of {c.hero}s cross it there first)" if c.cat_share and not pv else ""
        sec.add(f"Rush {cat} to {_k(thr)}{share}: the {_k(app)}->{_k(thr)} step takes the bonus from +{b0:g}{UNIT[cat]} to "
                f"+{b1:g}{UNIT[cat]} - about {f.step_value(cat, b0, b1):.0f} souls of stats for {thr - app} spent.",
                "H", "data", "cost_bonuses (game files) + builds.md 3.1; category: " + c.cat_source)
    elif c.cat == "mixed":
        sec.add(f"{c.hero} has no dominant category (mixed builds): the {_k(thr)} step still exists in each category "
                f"(weapon +28%, spirit +19 SP) - push whichever your first two T2 items are in.", "M", "research",
                "builds.md 3.5; builds_facts.json hero_main_category_fallback")
    else:
        sec.add(f"Main category unknown for this hero: push the category your core items share to {_k(thr)} "
                f"(weapon +28%, spirit +19 SP for the last 1600).", "L", "research", "builds.md 2.1")
    _c, lo, hi, src = _my_spike_eta(st, c)
    fp = e["fast_path"].get(cat or "")
    q = e["nw_at_first_4800"]
    floor = f.time_for_nw(thr + e["start_souls"]) / 60
    tgt = (f"Target: {_k(thr)} by ~{clock(fp['minute'] * 60)} / {_k(fp['nw'])} net worth on the {fp['tiers']} path"
           if fp else f"Target: first {_k(thr)} in any category at ~{_k(q['p50'])} net worth; typical for this kind of "
                      f"hero: {lo:g}-{hi:g} min")
    sec.add(f"{tgt} (high-rank median {clock(e['first_4800_min']['high']['p50'] * 60)}, low-rank "
            f"{clock(e['first_4800_min']['low']['p50'] * 60)}; all-in floor ~{clock(floor * 60)} on an average income; "
            f"after {clock(e['late_flag']['minute'] * 60)} it is late).", "H", "data", "builds.md 3.2, 3.3, 2.7")
    if pv and pv["steps"]:
        path = " > ".join(f"{n} {p}" for n, p, _ in pv["steps"])
        total = sum(p for _, p, _ in pv["steps"])
        sec.add(f"Buy order: {path} = {total} souls ({pv['missing']} of {pv['cat']} missing).", "H", "data",
                "buildplan (exact shop arithmetic; item choice = estimate)")
        for u in (_g(c.plan, "unresolved") or [])[:1]:
            sec.add(f"Unverified mechanic in this path: {str(u).replace('UNRESOLVED: ', '')}", "L", "research",
                    "builds.md 8")
    else:
        sec.add("Buy order: two T2 + two T1 of that category, T1s only if they are components of something you "
                "will build (component T1s are upgraded 93-97% of the time at no loss; dead-end T1s get sold at 50%).",
                "M", "research", "builds.md 2.5, 3.3")
    sec.add(f"The spike is a cluster: ultimate at {_k(e['ult_nw'])} net worth, a T3 ability around "
            f"{clock(e['t3_ability_min'] * 60)}, {_k(thr)} at {_k(q['p25'])}-{_k(q['p75'])} net worth. Fight when all three are up.",
            "H", "data", "builds.md 2.6, 3.2")
    sec.add("Honest size of the effect: reaching 4.8k early is worth +0-2 pp win rate at equal net worth (spirit heroes "
            "by 9:00: +7.6 pp). What clearly matters is spending at all: >= 3.2k in one category at 12:00 is +6.7 pp.",
            "M", "data", "builds.md 3.4")
    return sec


def _enemy_spikes(st, c):
    """[(enemy, category, lo, hi)] 4.8k windows from the archetype table (prior)."""
    out = []
    for en in c.enemies:
        cat = _archetype(st, en)
        if cat in st.pol["economy"]["archetype_spike_min"]:
            lo, hi = st.pol["economy"]["archetype_spike_min"][cat]
            out.append((en, cat, lo, hi))
    return out


def _research_counters(st, c):
    """Fallback when no TeamIntel is given: research table lines + conflicts across the enemy team."""
    bp, table = st.pol["briefing"], st.facts.counters
    avoid_by = {}
    for en in c.enemies:
        for it in (table.get(en) or {}).get("avoid", []):
            avoid_by.setdefault(it, []).append(en)
    out = []
    order = c.laners + [e for e in c.enemies if e not in c.laners]
    for en in order[: bp["max_counter_enemies"]]:
        row = table.get(en)
        if not row:
            continue
        gated = [r for r in row.get("recommend", []) if r.get("se_pp") and r["lift_pp"] >= bp["counter_min_lift_pp"]
                 and r["lift_pp"] / r["se_pp"] >= bp["counter_min_z"]]
        seen, uniq = set(), []
        for r in sorted(gated, key=lambda r: (-r["lift_pp"], r["item"])):
            if r["item"] not in seen:
                seen.add(r["item"])
                uniq.append(r)
        if uniq:
            bits = []
            for r in uniq[:2]:
                clash = [x for x in avoid_by.get(r["item"], []) if x != en]
                bits.append(f"{r['item']} +{r['lift_pp']:.1f}+-{r['se_pp']:.1f} pp"
                            + (f" (but weak vs {', '.join(clash)})" if clash else ""))
            txt = f"vs {en}: " + ", ".join(bits)
            conf = "H" if row.get("confidence") == "high" and not any("but weak" in b for b in bits) else "M"
        else:
            best = max(row.get("recommend", []), key=lambda r: r["lift_pp"], default=None)
            txt = f"vs {en}: no item passes the evidence gate" + (
                f" (best guess {best['item']} +{best['lift_pp']:.1f}+-{best.get('se_pp', 0):.1f} pp)" if best else "")
            conf = "L"
        if row.get("avoid"):
            txt += f"; avoid {', '.join(row['avoid'][:3])}"
        out.append((txt, conf, "research", "builds.md 4.2 (lift pooled over all heroes, 1.8-day window)"))
    return out


def _sec_threats(st, c):
    sec = Section("threats", "Threats & counters")
    ti = c.team_intel
    threats = _g(ti, "threats") or []
    if threats:
        bits = [f"{_g(m, 'enemy')} {_g(m, 'wr') * 100:.0f}%"
                + (f" ({_g(m, 'delta') * 100:+.1f} pp vs your usual{', reliable' if _g(m, 'clear') else ''})"
                   if _g(m, "delta") is not None else "")
                for m in threats[:3] if _g(m, "wr") is not None]
        if bits:
            sec.add("Your win rate against them, worst first: " + ", ".join(bits) + ".", "M", "data",
                    f"hero-counter-stats, n>={min(_g(m, 'n', 0) for m in threats[:3]):,}")
    counters = _g(ti, "team_counters") or []
    shown = 0
    for t in counters:
        name = _g(t, "name")
        if hasattr(t, "status") or isinstance(t, dict) and "status" in t:      # teamintel.TeamCounter
            ev = _g(t, "evidence") or {}
            if _g(t, "status") == "boosted":
                vs = ", ".join(f"{en} {v[0]:+.1f} pp (n={v[2]:,})" for en, v in sorted(ev.items()) if v[0] > 0)
                sec.add(f"Counter item: {name} - data-confirmed: {vs}.", "H", "data", "teamintel gate n, |z|>=3, >=1 pp")
            else:
                why = "; ".join(str(d) for _s, d in (_g(t, "reasons") or [])[:2])
                rs = any(s == "research" for s, _ in _g(t, "reasons") or [])
                ex = [str(d) for s, d in _g(t, "reasons") or [] if s == "expert"]
                if ex and not rs:      # kit mechanics from the game files: obvious, but not a measured effect
                    sec.add(f"Counter item: {name} - expert (kit mechanics), not measured for your hero "
                            f"({'; '.join(ex[:2])}).", "M", "rule", "research/expert_counters.json (game files)")
                else:
                    sec.add(f"Counter item: {name} - {'research' if rs else 'rule'} proposal, not confirmed for your "
                            "hero" + (f" ({why})" if why else "") + ".", "M" if rs else "L",
                            "research" if rs else "rule", "teamintel proposals (builds.md 4.2)")
        elif _g(t, "lift") is not None:                                           # TeamPick (older shape)
            sec.add(f"Counter item: {name} {_g(t, 'lift') * 100:+.1f} pp vs their team.", "M", "data", "teamintel FDR 10%")
        shown += 1
        if shown >= 3:
            break
    if not counters:
        for txt, conf, basis, src in _research_counters(st, c):
            sec.add(txt, conf, basis, src)
    for p in (_g(c.intel, "buy") or [])[:2]:
        sec.add(f"In this lane: {_g(p, 'name')} {_g(p, 'lift') * 100:+.1f} pp for your hero vs these laners.", "M", "data",
                f"intel lane diff-in-diff, FDR 10%, n={_g(p, 'n', 0):,}")
    for r in (_g(ti, "item_reactions") or [])[:2]:
        cs = ", ".join(n for _i, n, _e in (_g(r, "counters") or [])[:2])
        srcs = ", ".join(sorted({f"{e}'s {i}" for e, i, _ in _g(r, "sources") or []}))
        if cs:
            sec.add(f"They bought {srcs} ({_g(r, 'tag', '').replace('_', ' ')}): answer with {cs}.", "M", "rule",
                    "item properties (buildplan.TAG_POLICY)")
    sp = _g(c.intel, "spikes") or []
    if sp:
        sec.add("Their usual power items: " + "; ".join(
            f"{_g(s, 'enemy')} {_g(s, 'item')} ~{clock(_g(s, 'at_s'))}" for s in sp[:4])
            + " (average purchase times, not a live read).", "M", "data", "item-stats avg_buy_time_s")
    es = _enemy_spikes(st, c)
    if es:
        sec.add("Their 4.8k windows by archetype: " + ", ".join(f"{en} ({cat}) ~{lo}-{hi} min" for en, cat, lo, hi in es)
                + ".", "M", "research", "builds.md 3.5 (+-2 min)")
    dmg = {"spirit": "Healbane (or Spirit Burn later)", "weapon": "Toxic Bullets (or Crippling Headshot later)"}.get(
        c.cat, "Decay, or the anti-heal your damage type triggers")
    sec.add(f"Anti-heal is a team baseline, not a hero counter (lift ~0 even vs healers): one source per team; "
            f"yours would be {dmg}. Reductions multiply, they do not add.", "M", "research", "builds.md 4.1, 4.2")
    missing = [e for e in c.enemies if e not in st.facts.counters] if not counters else []
    if missing and st.facts.counters:
        sec.add("No measured counter data for: " + ", ".join(missing) + " (not guessing).", "L", "research",
                "builds_facts.json unresolved")
    if not c.enemies:
        sec.lines.insert(0, Line("Enemy team not set: only the generic rules apply.", "L", "rule", "missing input"))
    return sec


def _sec_objectives(st, c):
    e, pol = st.pol["economy"], st.pol
    sec = Section("objectives", "Objective plan")
    rules = st.rules
    urn = rules.get("urn") or {"first": 600, "interval": 300, "labels": ["Soul Urn York", "Soul Urn Greenwich"]}
    cat, lo, hi, src = _my_spike_eta(st, c)
    urn1 = urn["first"]
    labels = urn.get("labels") or ["Urn"]
    lanes = st.geo.lanes()

    def urn_lane(i):
        return next((l for l in lanes if l.lower() in labels[i % len(labels)].lower()), None)

    if lo * 60 <= urn1 + 30:
        sec.add(f"Your {_k(e['spike_threshold'])} window (~{lo:g}-{hi:g} min) opens before the first Urn ({clock(urn1)}, "
                f"{urn_lane(0) or 'York'} side): be shopped by {clock(urn1 - 30)} and bring the spike to that fight.",
                "M", "research", f"{src}; urn schedule rules.py")
    else:
        sec.add(f"Your {_k(e['spike_threshold'])} window (~{lo:g}-{hi:g} min) opens after the first Urn ({clock(urn1)}): "
                f"join Urn 1 only with numbers; plan your first forced fight for Urn 2 ({clock(urn1 + urn['interval'])}) or the Rift.",
                "M", "research", f"{src}; urn schedule rules.py")
    if c.lane and c.team in (0, 1):
        tl = urn_lane(0)
        secs = st.geo.to_lane_river(c.lane, c.team, tl) if tl else None
        if secs is not None:
            nxt = f" The {clock(urn1 + urn['interval'])} one ({labels[1 % len(labels)]}) comes after lanes break: go from wherever you are."
            if secs > pol["geometry"]["far_travel_s"]:
                sec.add(f"{labels[0]} {clock(urn1)} is ~{secs:.0f} s from your lane - too far: stay, shove your wave and "
                        f"hit the Guardian while they rotate.{nxt}", "M", "rule", "map geometry x1.3 walking detour (heuristic)")
            else:
                sec.add(f"{labels[0]} {clock(urn1)} is ~{secs:.0f} s from your lane: shove the {clock(urn1 - 60)} wave and "
                        f"leave by {clock(urn1 - secs - 10)}.{nxt}", "M", "rule", "map geometry x1.3 walking detour (heuristic)")
        if tl and tl != c.lane and secs is not None and secs <= pol["geometry"]["far_travel_s"]:
            try:
                ax, ux = st.geo.anchor(c.lane, c.team)[0], st.geo.river_point(tl)[0]
                if any(min(ax, ux) < pt["x"] < max(ax, ux) for pt in st.gd.get("powerups") or []):
                    sec.add(f"The {clock(urn1)} bridge buff spawns on your way to {labels[0]}: take it first.", "M", "rule",
                            "powerup position between your lane and the urn side (map data)")
            except Exception as ex:
                st.log.record("strategy", "geometry_failed", error=repr(ex)[:200])
    es = _enemy_spikes(st, c)
    mine = _archetype(st, c.hero) or cat                       # same archetype = same table row: no claim
    es = [x for x in es if x[1] != mine]
    early = [en for en, _c, elo, _h in es if elo <= lo - 1]      # +-2 min table: only clear gaps
    late = [en for en, _c, elo, _h in es if elo >= lo + 1]
    if early:
        sec.add(f"{', '.join(early)} usually spike before you (~{min(x[2] for x in es if x[0] in early)} min): "
                f"no even fights until your own {_k(e['spike_threshold'])} is in.", "M", "research", "builds.md 3.5")
    if late:
        sec.add(f"You usually spike before {', '.join(late)}: force objectives in that gap "
                f"(~{lo:g} to ~{min(x[2] for x in es if x[0] in late)} min).", "M", "research", "builds.md 3.5")
    mid = rules.get("mid") or {}
    resp = mid.get("respawn", 420)
    resp = resp[0] if isinstance(resp, (list, tuple)) else resp
    b0, b1 = e["midboss_bounty"]
    sec.add(f"Mid Boss is up from 0:00 (bounty {b0}+{b1}/min, respawn {clock(resp)} after the kill): take it right after "
            f"a won fight once the spike cluster is in, not before.", "M", "rule", "rules.py + 10-30 patch notes; timing = heuristic")
    rift = rules.get("rift")
    if rift:
        a0 = rift["first_window"][0] + rift["announce_lead"]
        a1 = rift["first_window"][1] + rift["announce_lead"]
        rs, _p = st.geo.nearest(c.lane, c.team, "rifts") if c.lane and c.team in (0, 1) else (None, None)
        sec.add(f"Unstable Rift: first call {clock(a0)}-{clock(a1)}, opens {rift['open_delay']} s after the call"
                + (f"; a Rift site is ~{rs:.0f} s from your lane" if rs is not None and rs <= pol["geometry"]["far_travel_s"] else "")
                + ". Press the Rift key at the call to get the exact timer.", "L", "rule", "rules.py (unverified window)")
    sec.add(f"Structures: Guardian {e['guardian_souls']} souls, Walker {e['walker_souls']} souls and +1 item slot for your "
            f"team. After a won fight past ~12:00 a Walker beats chasing kills.", "M", "data",
            "generic-data objective_params (build 6882); slot rule builds.md 2.4")
    return sec


def _sec_dont(st, c):
    e, f = st.pol["economy"], st.facts
    sec = Section("dont", "Don't")
    by_item = {}
    for en in c.enemies:
        for it in (f.counters.get(en) or {}).get("avoid") or []:
            by_item.setdefault(it, []).append(en)
    rank = sorted(by_item.items(), key=lambda kv: (-sum(st.pol["briefing"]["laner_weight"] if e_ in c.laners else 1
                                                        for e_ in kv[1]), kv[0]))
    if rank:
        sec.add("Don't buy into this team: " + "; ".join(f"{it} (weak vs {', '.join(ens)})" for it, ens in rank[:4])
                + ".", "M", "research", "builds.md 4.2 avoid lists (measured negative lift)")
    listed = {it for it, _ens in rank[:4]}
    for t in [t for t in (_g(c.team_intel, "vetoed") or []) if _g(t, "name") not in listed][:2]:
        if _g(t, "status") == "vetoed":
            sec.add(f"Don't buy {_g(t, 'name')}: {'; '.join(_g(t, 'veto') or [])[:120]}.", "M", "data", "teamintel veto")
    w = wave_souls(st.pol)
    sec.add(f"Don't trade a wave (~{w:.0f} souls) for a box trip (~{st.pol['values']['box_trip_default']}) or a camp "
            f"you cannot finish before the next wave.", "H", "data", "income table")
    sec.add("Don't pad the rush with dead-end T1s: they are sold 65-90% of the time at a 50% refund (-400 each) and "
            "take their investment with them.", "H", "data", "builds.md 2.5")
    sec.add(f"Don't sell below a threshold: dropping from {_k(e['spike_threshold'])} to under it costs the whole step "
            f"(weapon +46% -> +18%).", "H", "data", "builds.md 2.1, 2.5")
    if c.cat != "vitality":
        sec.add("Don't rush Vitality to 4.8k: ~0.5 souls of stats per soul vs 1.75 (weapon) / 0.95 (spirit); it gets "
                "there by ~15 min anyway.", "H", "data", "builds.md 3.1, 3.2")
    sec.add(f"Don't sit on souls: under {_k(e['approach_threshold'])} in any category at 12:00 is -6.7 pp at the same net worth.",
            "M", "data", "builds.md 3.4")
    sec.add("Don't pick items by raw win rate or by what the shop shows as popular: both mostly measure who was "
            "already winning.", "H", "data", "builds.md 5.2")
    return sec


SECTIONS = [("lane", _sec_lane), ("spike", _sec_spike), ("threats", _sec_threats),
            ("objectives", _sec_objectives), ("dont", _sec_dont)]


# ============================================================================================
# live rules. Each: fn(strategist, s) -> iterable of Move candidates (or None).
class _S:
    """Normalised live state."""

    def __init__(self, raw, st):
        self.t = _g(raw, "match_time")
        souls, at = _val(_g(raw, "souls"))
        self.souls = None if souls is None else float(souls)
        at = _g(raw, "souls_at", at)
        self.souls_age = 0.0 if (at is None or self.t is None) else max(0.0, self.t - at)
        owned, _ = _val(_g(raw, "owned"))
        self.owned = None if owned is None else list(owned)
        self.plan = _g(raw, "plan")
        self.lane, self.team, self.hero = _g(raw, "lane"), _g(raw, "team"), _g(raw, "hero")
        self.phase_override = _g(raw, "phase")
        self.walkers = int(_val(_g(raw, "walkers", 0))[0] or 0)
        self.box_trip = _g(raw, "box_trip")
        self.up = []
        for u in _g(raw, "upcoming") or []:
            rem = _g(u, "remaining")
            at_s = _g(u, "spawn_at")
            if rem is None and at_s is not None and self.t is not None:
                rem = at_s - self.t
            if rem is None:
                continue
            self.up.append({"rule": _g(u, "rule_id") or _g(u, "rule"), "label": _g(u, "label") or "", "rem": float(rem),
                            "at": at_s if at_s is not None else self.t + rem, "marked": bool(_g(u, "marked", False)),
                            "window": _g(u, "until") is not None})
        self.inv = st.facts.invested(self.owned)[0] if self.owned is not None else None
        # a plan built on a PRIOR inventory (buildplan labels it) is not an observation of what you hold
        prior = self.owned is None and any("PRIOR" in str(x) and "inventory" in str(x)
                                           for x in _g(self.plan, "inputs") or [])
        self.pv = None if prior else _plan_view(self.plan, st.facts, self.owned)
        cat = (self.pv or {}).get("cat") or _g(self.plan, "primary")
        if cat not in CATS:
            cat = st.facts.hero_category(self.hero)[0]
        self.cat = cat if cat in CATS else None
        self.main_inv = None
        if self.cat:
            if self.inv is not None:
                self.main_inv = self.inv[self.cat]
            elif self.pv and self.pv["cat"] == self.cat and self.owned is None and _g(self.plan, "invested"):
                self.main_inv = self.pv["invested"]      # plan built from an observed inventory
        self.nw = (sum(self.inv.values()) + self.souls) if (self.inv is not None and self.souls is not None) else None
        self.phase = None          # PhaseRead, set by the strategist

    def next_up(self, rule, lo, hi, marked=None):
        """Soonest upcoming instance of a rule with lo < remaining <= hi."""
        xs = [u for u in self.up if u["rule"] == rule and not u["window"] and lo < u["rem"] <= hi
              and (marked is None or u["marked"] == marked)]
        return min(xs, key=lambda u: u["rem"]) if xs else None

    def contested_soon(self, within):
        xs = [u for u in self.up if u["rule"] in ("urn", "mid", "rift") and not u["window"] and 0 < u["rem"] <= within
              and (u["rule"] == "urn" or u["marked"])]
        return min(xs, key=lambda u: u["rem"]) if xs else None


def _mv(st, kind, key, variants, score, reason, confidence="M", basis="rule", family="default"):
    cut = st.pol["move"]["priority_cut"]
    pr = 1 if score >= cut[0] else 2 if score >= cut[1] else 3
    return Move(_fit(variants, st.pol["move"]["max_chars"]), pr, reason, kind, key, round(float(score), 1),
                confidence, basis, family)


def _rule_buy(st, s):
    mp, e, f = st.pol["move"], st.pol["economy"], st.facts
    if s.souls is None or s.souls_age > mp["souls_max_age_s"]:
        return
    pv = s.pv
    if pv is None and s.inv is not None and s.cat in ("weapon", "spirit") and s.inv[s.cat] < e["spike_threshold"]:
        inv = s.inv[s.cat]                       # no plan: exact generic advice from the shop arithmetic
        miss = e["spike_threshold"] - inv
        price = next((p for p in (800, 1600, 3200, 6400) if p >= miss), None)
        pv = {"cat": s.cat, "threshold": e["spike_threshold"], "missing": miss, "invested": inv,
              "b_from": f.bonus_at(s.cat, inv), "b_to": f.bonus_at(s.cat, e["spike_threshold"]),
              "steps": [(f"any {price} {s.cat} item", price, price)] if price else [], "generic": True}
    if not pv or pv["missing"] <= 0 or not pv["steps"]:
        return
    cat, thr = pv["cat"], pv["threshold"]
    left, picked, gain, spent = s.souls, [], 0, 0
    for name, price, g in pv["steps"]:
        if price <= left and gain < pv["missing"]:
            picked.append(name)
            left, gain, spent = left - price, gain + g, spent + price
    total = sum(p for _n, p, _g in pv["steps"])
    obj = s.contested_soon(mp["objective_soon_s"])
    tail = f"{cat} {_k(thr)}"
    if picked and gain >= pv["missing"]:
        d = pv["b_to"] - pv["b_from"]
        val = f.step_value(cat, pv["b_from"], pv["b_to"]) + st.pol["values"]["idle_soul_frac"] * spent
        names = " + ".join(picked) if len(picked) <= 2 else f"{picked[0]} +{len(picked) - 1}"
        bonus = f"(+{d:g}{UNIT[cat]})"
        yield _mv(st, "buy", "buy:" + "|".join(picked),
                  [f"Buy {names} now — {tail} spike {bonus}", f"Buy {names} — {tail} spike {bonus}",
                   f"Buy {picked[0]} +{len(picked) - 1} — {tail} {bonus}" if len(picked) > 1 else f"Buy {names} — {tail} {bonus}",
                   f"Buy now — {tail} spike {bonus}"],
                  val, f"completes {cat} {thr}: bonus +{pv['b_from']:g} -> +{pv['b_to']:g}{UNIT[cat]} "
                       f"(~{f.step_value(cat, pv['b_from'], pv['b_to']):.0f} souls of stats). " + RATIONALE["buy"],
                  "M" if pv.get("generic") else "H", "data", "buy")
        return
    if picked:
        inv_after = pv["invested"] + gain
        cross = f.step_value(cat, pv["b_from"], f.bonus_at(cat, inv_after))
        val = cross + st.pol["values"]["idle_soul_frac"] * spent
        name = picked[0]
        if obj:
            val *= st.pol["values"]["pre_objective_boost"]
            variants = [f"Buy {name} before {obj['label']} ({clock(obj['at'])})", f"Buy {name} before {obj['label']}",
                        f"Shop before {obj['label']} ({clock(obj['at'])})"]
        else:
            rest = max(0, pv["missing"] - gain)
            variants = [f"Buy {name} — {rest:,} left to {tail}", f"Buy {name} — toward {tail}", f"Buy {name}"]
        yield _mv(st, "buy", "buy:" + name, variants, val,
                  f"{spent} unspent souls give no stats; {name} is on your path to {cat} {thr}. " + RATIONALE["buy"],
                  "M", "data", "buy")
        return
    short = total - s.souls
    if 0 < short <= mp["hold_window_souls"] and sum(g for _n, _p, g in pv["steps"]) >= pv["missing"]:
        yield _mv(st, "hold", f"hold:{cat}:{thr}",
                  [f"Hold souls: {short:,.0f} more completes {tail}", f"Hold: {short:,.0f} more = {tail}"],
                  st.pol["values"]["hold"], f"{short:.0f} souls short of {cat} {thr}: an off-path buy now delays the "
                  f"biggest bonus step. " + RATIONALE["buy"], "M", "data", "hold")


def _rule_spiked(st, s):
    e, mp = st.pol["economy"], st.pol["move"]
    if s.main_inv is None or not s.cat:
        return
    if s.main_inv >= e["spike_threshold"]:
        if st._spiked_at is None:
            first_obs = st._seen_below_spike
            st._spiked_at = s.t if first_obs else -1e9      # already spiked when we first looked: no cue
        if 0 <= s.t - st._spiked_at <= mp["spike_window_s"]:
            yield _mv(st, "spiked", f"spiked:{s.cat}",
                      [f"{s.cat.capitalize()} {_k(e['spike_threshold'])} online — force a fight or objective"],
                      st.pol["values"]["spiked"], RATIONALE["spiked"], "M", "research")
    else:
        st._seen_below_spike = True


def _rule_spike_check(st, s):
    e, mp = st.pol["economy"], st.pol["move"]
    if s.souls is not None or s.main_inv is not None:
        return                                    # observed inputs exist: the buy rule owns this
    cat = s.cat if s.cat in ("weapon", "spirit") else None
    at = (e["fast_path"][cat]["minute"] if cat else e["first_4800_min"]["high"]["p50"]) * 60
    if at <= s.t <= at + mp["spike_check_window_s"]:
        b = st.facts.bonus_at(cat, e["spike_threshold"]) - st.facts.bonus_at(cat, e["approach_threshold"]) if cat else None
        txt = (f"Shop check: {cat} at {_k(e['spike_threshold'])} yet? (+{b:g}{UNIT[cat]})" if cat
               else f"Shop check: main category at {_k(e['spike_threshold'])} yet?")
        yield _mv(st, "spike_check", "spike_check", [txt], st.pol["values"]["spike_check"],
                  RATIONALE["spike_check"], "L", "research")


def _rule_urn(st, s):
    g, v = st.pol["geometry"], st.pol["values"]
    u = s.next_up("urn", 0, g["urn_lead_s"][1])
    if not u:
        return
    value = (v["urn_personal_souls"] * (1 + 5 * v["team_weight"])) * v["contest_p"]
    laning = s.phase.in_lane and s.lane and s.team in (0, 1)
    target = next((l for l in st.geo.lanes() if l.lower() in u["label"].lower()), None)
    secs = st.geo.to_lane_river(s.lane, s.team, target) if (laning and target) else None
    key = f"urn:{u['at']:.0f}"
    if secs is None:
        if u["rem"] <= g["free_roam_lead_s"]:
            yield _mv(st, "urn", key, [f"Rotate to {u['label']} — spawns {clock(u['at'])}"], value,
                      RATIONALE["urn"] + " Position unknown after laning: fixed lead.", "M", "rule", "rotate")
        return
    if secs > g["far_travel_s"]:
        if u["rem"] <= g["urn_lead_s"][0]:
            yield _mv(st, "urn_far", key + ":far", [f"{u['label']} is far — shove wave, hit Guardian",
                                                    "Urn is far — shove wave, hit Guardian"], v["urn_far"],
                      f"~{secs:.0f} s on foot from {s.lane}: you arrive after the fight. Trade your lane instead. "
                      + RATIONALE["urn"], "L", "rule", "rotate")
        return
    lead = min(g["urn_lead_s"][1], max(g["urn_lead_s"][0], secs + g["urn_buffer_s"]))
    if u["rem"] <= lead:
        yield _mv(st, "urn", key, [f"Rotate to {u['label']} — spawns {clock(u['at'])}"], value,
                  f"~{secs:.0f} s on foot from {s.lane}. Urn income ~{v['urn_personal_souls']} souls per player on the "
                  f"delivering team. " + RATIONALE["urn"], "M", "data", "rotate")


def _rule_mid(st, s):
    if s.phase.index < 2 and s.phase.in_lane:
        return
    u = s.next_up("mid", -5, 45, marked=True)
    if u:
        yield _mv(st, "mid", f"mid:{u['at']:.0f}", [f"Mid Boss back {clock(u['at'])} — group mid"],
                  st.pol["values"]["mid_boss"]["late" if s.phase.index >= 3 else "mid"], RATIONALE["mid"], "M", "rule", "rotate")


def _rule_rift(st, s):
    u = s.next_up("rift", 0, 25, marked=True)
    if not u:
        return
    if s.phase.in_lane and s.lane and s.team in (0, 1):
        secs, _p = st.geo.nearest(s.lane, s.team, "rifts")
        if secs is None or secs > st.pol["geometry"]["far_travel_s"]:
            return
    yield _mv(st, "rift", f"rift:{u['at']:.0f}", [f"Rift opens {clock(u['at'])} — contest it together"],
              st.pol["values"]["rift"], RATIONALE["rift"], "L", "rule", "rotate")


def _rule_bridge(st, s):
    if not s.phase.in_lane or not s.lane or s.team not in (0, 1):
        return
    u = s.next_up("powerup", 0, 20)
    if not u or s.contested_soon(60):
        return
    secs, _p = st.geo.nearest(s.lane, s.team, "powerups")
    if secs is not None and secs <= st.pol["lane"]["buff_adjacent_s"]:
        yield _mv(st, "bridge", f"bridge:{u['at']:.0f}", [f"Bridge buff {clock(u['at'])} — grab it after this wave"],
                  st.pol["values"]["bridge_buff"], f"~{secs:.0f} s from {s.lane}. " + RATIONALE["bridge"], "M", "data")


_CAMP_LABEL = {"small": "Small Haunts", "medium": "Medium Haunts", "large": "Large Haunts", "sinner": "Sinner's Sacrifice"}


def _rule_camp(st, s):
    lo, hi = st.pol["move"]["camp_window_s"]
    inc, v = st.pol["income"], st.pol["values"]
    grow = 1 + inc["neutral_growth_per_min"] * s.t / 60
    best = None
    for u in s.up:
        if u["rule"] not in _CAMP_LABEL or not (-hi < u["rem"] <= lo):
            continue
        val = inc["neutral_unit_souls"][u["rule"]] * grow * (1 if u["rule"] == "sinner" else v["camp_units"])
        if u["marked"]:
            mv = _mv(st, "camp", f"camp:{u['rule']}:{u['at']:.0f}",
                     [f"Clear {u['label']} between waves", f"Clear {_CAMP_LABEL[u['rule']]} between waves"], val,
                     f"respawned {clock(u['at'])}; ~{val:.0f} souls. " + RATIONALE["camp"], "M", "data")
        elif s.phase.in_lane and s.lane and s.team in (0, 1) and st.geo.my_camps(s.lane, s.team)[u["rule"]]:
            mv = _mv(st, "camp", f"camp:{u['rule']}:first",
                     [f"{_CAMP_LABEL[u['rule']]} up {clock(u['at'])} — clear when wave is shoved"], val,
                     f"first spawn near {s.lane}; ~{val:.0f} souls. " + RATIONALE["camp"], "M", "data")
        else:
            continue
        if best is None or (mv.score, mv.key) > (best.score, best.key):
            best = mv
    if best:
        yield best


def _rule_boxes(st, s):
    bt = s.box_trip
    if not bt or not s.phase.in_lane:
        return
    val = float(_g(bt, "value") or 0)
    eta = _g(bt, "eta_s")
    if val < st.pol["move"]["min_score"]:
        return
    txt = f"Box trip after this wave (~{val:.0f} souls" + (f", {eta:.0f} s)" if eta else ")")
    yield _mv(st, "boxes", f"boxes:{int(s.t // 180)}", [txt, f"Box trip after this wave (~{val:.0f} souls)"], val,
              RATIONALE["boxes"], "M", "data")


MOVE_RULES = [("buy", _rule_buy), ("spiked", _rule_spiked), ("spike_check", _rule_spike_check), ("urn", _rule_urn),
              ("mid", _rule_mid), ("rift", _rule_rift), ("bridge", _rule_bridge), ("camp", _rule_camp),
              ("boxes", _rule_boxes)]


# ============================================================================================
class Strategist:
    """See module docstring. One instance per app; live state resets when the clock jumps back."""

    def __init__(self, gamedata, facts=None, pol=STRATEGY_POLICY, log=None):
        self.gd, self.pol, self.log = gamedata or {}, pol, log or NullLog()
        if facts is None:
            try:                                     # the build planner's facts carry items + research subset
                from .buildplan import load_facts
                facts = load_facts(self.gd)
            except Exception as e:
                self.log.record("strategy", "facts_unavailable", error=repr(e)[:200])
        self.facts = facts if isinstance(facts, Facts) else Facts(self.gd, facts, pol)
        self.geo = Geo(self.gd, pol)
        try:
            from .rules import build_policy
            self.rules = build_policy(self.gd)["rules"]
        except Exception as e:
            self.rules = {}
            self.log.record("strategy", "rules_unavailable", error=repr(e)[:200])
        self._failed = set()
        self.reset()

    # ---- live state ------------------------------------------------------------------------
    def reset(self):
        self._cur = None             # Move on the card
        self._since = None           # match time it appeared
        self._gone_since = None      # match time its condition was first seen false
        self._cool = {}              # key -> match time it may be shown again
        self._starts = []            # match times new lines appeared (rate cap)
        self._shown = {}             # key -> times it has been put on the card
        self._last_end = -1e9
        self._last_t = None
        self._phase_idx = 0
        self._spiked_at = None
        self._seen_below_spike = False

    def phase(self, state):
        s = state if isinstance(state, _S) else _S(state, self)
        if s.phase_override in PHASES:
            i = PHASES.index(s.phase_override)
            return PhaseRead(s.phase_override, i, "override", "set by caller", s.nw if s.nw is not None
                             else self.facts.nw_at(s.t or 0), False, i <= 1)
        pr = phase_of(s.t or 0, s.nw, s.main_inv, s.walkers, self._phase_idx, self.facts, self.pol)
        self._phase_idx = pr.index
        return pr

    def candidates(self, state):
        """All rule outputs for a state, best first (for the control center / debugging)."""
        s = state if isinstance(state, _S) else _S(state, self)
        if s.t is None:
            return []
        if s.phase is None:
            s.phase = self.phase(s)
        out = {}
        for rid, fn in MOVE_RULES:
            try:
                for m in fn(self, s) or ():
                    if m.score >= self.pol["move"]["min_score"] and (m.key not in out or m.score > out[m.key].score):
                        out[m.key] = m
            except Exception as e:                   # failure-as-data: one row per rule, never a crash
                if rid not in self._failed:
                    self._failed.add(rid)
                    self.log.record("strategy", "rule_failed", rule=rid, error=repr(e)[:300])
        return sorted(out.values(), key=lambda m: (-m.score, m.key))

    def _fam(self, table, m):
        return table.get(m.family, table["default"])

    def _retire(self, t, reshow):
        self._cool[self._cur.key] = t + reshow
        self._cur, self._since, self._gone_since, self._last_end = None, None, None, t

    def next_move(self, state):
        """-> Move | None. Stable: the same Move object is returned while the line is unchanged."""
        mp = self.pol["move"]
        s = _S(state, self)
        if s.t is None:
            return None
        if self._last_t is not None and s.t < self._last_t - mp["reset_back_s"]:
            self.reset()
        self._last_t = s.t
        cands = self.candidates(s)
        by_key = {m.key: m for m in cands}
        fresh = [m for m in cands if self._cool.get(m.key, -1e9) <= s.t
                 and self._shown.get(m.key, 0) < self._fam(mp["max_shows"], m)]
        best = fresh[0] if fresh else None
        cur = self._cur
        if cur is not None:
            age = s.t - self._since
            if cur.key not in by_key:                # condition gone: short grace, then drop
                if self._gone_since is None:
                    self._gone_since = s.t
                if s.t - self._gone_since < mp["exit_grace_s"]:
                    return cur
                self._retire(s.t, self._fam(mp["reshow_s"], cur))
                cur = None
            else:
                self._gone_since = None
                if age >= self._fam(mp["max_display_s"], cur):
                    self._retire(s.t, self._fam(mp["reshow_s"], cur))
                    return None
                ch = next((m for m in fresh if m.key != cur.key), None)
                if ch is not None:
                    better = ch.score >= by_key[cur.key].score * (1 + mp["switch_margin"])
                    urgent = ch.priority == 1 and cur.priority > 1 and ch.score >= cur.score * mp["preempt_factor"]
                    if (age >= mp["min_display_s"] and better) or urgent:
                        self._cool[cur.key] = s.t + mp["preempted_reshow_s"]
                        self._shown[cur.key] = max(0, self._shown.get(cur.key, 1) - 1)   # cut short: may return
                        return self._show(ch, s.t)
                return cur
        if best is None:
            return None
        self._starts = [x for x in self._starts if s.t - x < 60]
        if best.priority > 1 and (s.t - self._last_end < mp["min_gap_s"] or len(self._starts) >= mp["max_new_per_min"]):
            return None
        return self._show(best, s.t)

    def _show(self, m, t):
        self._cur, self._since, self._gone_since = m, t, None
        self._starts.append(t)
        self._shown[m.key] = self._shown.get(m.key, 0) + 1
        return m

    # ---- briefing --------------------------------------------------------------------------
    def briefing(self, ctx):
        """Never raises: a failing section becomes one 'unavailable' line + a failure row."""
        c = _Ctx(ctx, self.facts)
        b = Briefing(c.hero or "?")
        caps = self.pol["briefing"]["max_lines"]
        titles = {"lane": "Lane plan", "spike": "Spike plan", "threats": "Threats & counters",
                  "objectives": "Objective plan", "dont": "Don't"}
        for sid, fn in SECTIONS:
            try:
                sec = fn(self, c)
                sec.lines = sec.lines[:caps.get(sid, caps["default"])]
            except Exception as e:
                self.log.record("strategy", "section_failed", section=sid, error=repr(e)[:300])
                sec = Section(sid, titles[sid], [Line("unavailable (logged)", "L", "rule", "internal error")])
            b.sections.append(sec)
        b.headline = next((x.headline for x in b.sections if x.headline), "")
        b.notes = list(self.facts.notes)
        if not c.hero:
            b.notes.append("hero not set: spike and counter lines are generic")
        if not c.lane or c.team not in (0, 1):
            b.notes.append("lane/team not set: no camp, urn-distance or bridge-buff lines")
        if not c.curves:
            b.notes.append("no lane curves: call strategy.fetch_lane_curves() pre-match for aggression windows")
        return b
