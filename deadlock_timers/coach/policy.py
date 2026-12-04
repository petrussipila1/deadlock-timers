"""COACH_POLICY: every threshold the coach uses, versioned, each with a rationale (RATIONALE).

Coach mode is SILENT during the match (DESIGN.md attention budget): it only records. All output is
the post-match review. Values copied from strategy.STRATEGY_POLICY / routes.ROUTE_POLICY are
re-checked by tests/test_coach.py so the two can't drift apart silently.

Basis labels used in the review:
  research  = a measured number from research/builds.md or research/strategy.md
  data      = game data (gamedata.json) or the public match record
  heuristic = a reasoned guess, tunable here; never presented as measured
"""

COACH_POLICY = {
    "version": "coach-2026-11-28a",
    # ---- switches ----------------------------------------------------------------------------
    "enabled": False,                 # coach mode is opt-in (the app owns the switch)
    "use_match_record": True,         # post-match: fetch the public match record by match id
    "use_match_record_disclosure": (
        "Coach sends this match's id (shown on your HUD; if only partly readable: its first digits plus "
        "your hero) to api.deadlock-api.com after the match to read the public match record. "
        "No account id is ever sent."),
    # ---- sampling ----------------------------------------------------------------------------
    "samples": {
        "max_gap_s": 5.0,             # a gap between samples longer than this counts as unknown time
        "items_stable_n": 2,          # an item list must repeat this many samples before it counts
        "nearest_tol_s": 10.0,        # "position/souls at time t" = nearest sample within this
    },
    # ---- map geometry (world units; 39.37 u = 1 m) -------------------------------------------
    "geometry": {
        "speed_ups": 7.0 * 39.37,     # = routes.ROUTE_POLICY["speed_ups"]
        "walk_detour": 1.3,           # = strategy geometry.walk_detour
        "corridor_w": 2200.0,         # = routes.ROUTE_POLICY["corridor_w"]
        "own_half_min_depth": -800,   # = routes.ROUTE_POLICY["own_half_min_depth"]
        "own_half_max_depth": 6500,   # = routes.ROUTE_POLICY["own_half_max_depth"]; deeper = base
        "teleport_u": 3000.0,         # a jump this long in <= 2 s is not walking (death / recall)
    },
    # ---- phases ------------------------------------------------------------------------------
    "laning": {"start_s": 90, "end_s": 840},   # troopers meet ~1:30; 14:00 = route_collapse_after_s
    # ---- objectives --------------------------------------------------------------------------
    "objectives": {
        "urn_arrive_r": 1500.0,       # within ~38 m of an urn spawn point = "at the urn"
        "urn_lead_s": 50,             # judge reachability from where you were 50 s before the spawn
        "urn_far_s": 55,              # = strategy geometry.far_travel_s: further = skip is correct
        "urn_on_time_s": 20,          # = strategy geometry.urn_buffer_s
        "urn_window_s": [-60, 90],    # arrivals looked for in [spawn-60, spawn+90]
        "bridge_arrive_r": 900.0,
        "bridge_lead_s": 20,
        "bridge_reach_s": 30,         # strategy offers the buff when the spawner is <= 25 s walk (+5 s)
        "bridge_on_time_s": 30,
        "bridge_window_s": [-15, 60],
        "camp_arrive_r": 900.0,
        "camp_on_time_s": 30,
        "camp_window_s": [-10, 150],
        "min_known_frac": 0.5,        # need position for >= half the window, else "unknown"
    },
    # ---- lane discipline ---------------------------------------------------------------------
    "lane": {
        "wave_interval_s": 30,        # = strategy income.wave_interval_s
        "wave_souls": 210,            # research strategy.md 2.1: ~420 souls/min/player = 210 per wave
        "gap_s": 25,                  # routes trip_time_s (20 s) + 5 s: the free gap after a wave dies
        "wave_loss_frac": 0.75,       # heuristic: you catch the tail of a wave / partner keeps orbs
        "good_in_lane_frac": 0.80,
    },
    # ---- boxes -------------------------------------------------------------------------------
    "boxes": {
        "visit_r": 350.0,             # ~9 m: came this close to an AVAILABLE stop -> probably broke it
        "revisit_s": 150,             # the same stop counts again only after this (respawn 180 s)
        # research strategy.md 2.1 cumulative box souls per player (all ranks) by minute
        "benchmark_cum": {0: 0, 180: 3, 360: 166, 540: 342, 720: 602, 900: 927, 1200: 1518},
    },
    # ---- economy -----------------------------------------------------------------------------
    "economy": {
        "float_souls_no_plan": 3200,  # without a plan: holding more than a T3 unspent is floating
        "float_grace_s": 45,          # time to walk to a shop / finish a fight before it counts
        "purchase_drop": 300,         # souls falling by this much (or a new item) = you shopped
        "invest_check_s": 720,        # research builds.md 3.4: >= 3200 in a category at 12:00
        "invest_check_souls": 3200,
        "invest_check_pp": 6.7,       # +6.7 pp (High rank, matched on net worth) - association
        "float_pp_per_min": 0.3,      # heuristic: each minute of floating past the grace
        "float_pp_cap": 2.0,
        "thresholds": [800, 1600, 3200, 4800],
        "gap_3200_to_4800_s": 84,     # research builds.md 3.2: median 1.4 min
    },
    # ---- spike timing ------------------------------------------------------------------------
    "spike": {
        "souls": 4800,
        "target_min": {"weapon": 9.4, "spirit": 8.9, "vitality": 15.4},   # fast paths (3.3); vit = High median
        "median_min": {"weapon": 11.8, "spirit": 13.3, "vitality": 15.4},  # High-rank medians (3.2)
        "late_tol_s": 60,
        "pp": {"spirit": 7.6, "weapon": 1.3, "vitality": 1.0},  # 3.4: spirit by 9:00 +7.6, gun +1.3, overall 0-2
        "pp_deadline_s": 540,
    },
    # ---- build adherence ---------------------------------------------------------------------
    "build": {"off_plan_pp": 0.3, "off_plan_pp_cap": 1.5},
    # ---- value exchange ----------------------------------------------------------------------
    "value": {
        "pp_per_1k_souls": 2.0,       # heuristic: 1k souls of personal net worth at 12-15 min ~ +2 pp
        "urn_souls": 350,             # = strategy values.urn_personal_souls
        "contest_p": 0.5,             # = strategy values.contest_p
        "bridge_buff_souls": 250,     # = strategy values.bridge_buff
        "camp_units": 3,              # strategy: creature count per camp is assumed 3
        "neutral_unit_souls": {"small": 43, "medium": 71, "large": 189, "sinner": 155},  # = strategy
        "neutral_growth_per_min": 0.0108,
    },
    # ---- soul goal curve ---------------------------------------------------------------------
    "souls": {
        "api_path": "analytics/player-performance-curve",
        "min_unix_timestamp": 1795716000,   # = strategy lane.min_unix_timestamp (patch 11-26)
        "min_average_badge": None,          # set to a badge (e.g. 70) to benchmark a rank band
        "good_z": 0.5244,                   # mean + 0.52 sd = 70th percentile under a normal curve
        "good_pct": 70,
        "start_nw": 600,                    # everyone starts with 600 souls (builds.md 2.4)
        "report_minutes": [3, 6, 9, 12, 15, 20, 25, 30, 35, 40],
        "wr_minute": 15,                    # the gap that is converted into win rate
        "min_reason_souls": 100,            # decomposition rows smaller than this are not narrated
        "sample_n": 50,                     # matches in the fallback benchmark sample
        # match-record stat fields grouped into plain-language sources (sign -1 = a loss)
        "groups": {
            "lane": (["gold_lane_creep"], 1),
            "orbs": (["gold_lane_creep_orbs"], 1),
            "kills": (["gold_player", "gold_player_orbs", "gold_assists", "gold_ability_assassinate"], 1),
            "camps": (["gold_neutral_creep", "gold_neutral_creep_orbs"], 1),
            "boxes": (["gold_breakable"], 1),
            "objectives": (["gold_boss", "gold_boss_orb", "gold_team_bonus"], 1),
            "urn": (["gold_treasure"], 1),
            "denies": (["gold_denied"], 1),
            "item income": (["gold_item_trophy_collector", "gold_item_cultist_sacrifice",
                             "gold_item_goose_egg"], 1),
            "deaths": (["gold_death_loss"], -1),
        },
    },
    # ---- match record ------------------------------------------------------------------------
    "match_record": {
        "api_path": "matches/{match_id}/metadata",
        "sample_path": "matches/metadata",
        "duration_tol_s": 150,        # the record's duration must match what we observed
    },
    # ---- review ------------------------------------------------------------------------------
    "review": {"top_n": 3, "keep_n": 5},
    # ---- match id OCR (bottom-right "MATCH: 100200784") ---------------------------------------
    "matchid": {
        "roi_1080_from_br": (-125, -37, -2, -19),   # (x0,y0,x1,y1) from bottom-right, 1080p px: the
                                                    # MATCH line only (verified on 6 calib screenshots)
        "digits": 9,                  # ids are 9 digits now (145,233,501); ~600k matches/day -> 10 digits ~2028
        "min_digits": 8,
        "max_digits": 11,
        "min_prefix": 5,              # shorter partial reads are ignored
        "max_missing": 3,             # a voted prefix may miss at most 3 digits (1,000-id range query)
        "upscale": 4,
        "consensus_k": 3,             # the same id read this many times ...
        "consensus_frac": 0.6,        # ... and >= 60% of all reads
    },
}

RATIONALE = {
    "use_match_record": "exact per-source souls need the public record; only the match id is sent",
    "samples.items_stable_n": "one OCR frame missing an item must not count as a sell + rebuy",
    "geometry.corridor_w": "same corridor the box planner allows while the wave is pushed (routes.py)",
    "laning.end_s": "14:00 matches route_collapse_after_s and the strategy in_lane flag",
    "objectives.urn_far_s": "strategy.md 4.6: more than 55 s away = shove the wave and hit the Guardian",
    "objectives.urn_on_time_s": "strategy geometry.urn_buffer_s: be there ~20 s around the spawn",
    "objectives.bridge_reach_s": "strategy rule 'bridge': offered only when the spawner is within 25 s",
    "lane.wave_souls": "research strategy.md 2.1: lane income ~420/min/player from 3 to 20 min",
    "lane.gap_s": "routes: a box trip is sized to ~20 s, the gap after your wave dies",
    "lane.wave_loss_frac": "heuristic: absence rarely loses the whole wave (tail, partner, orbs)",
    "boxes.benchmark_cum": "research strategy.md 2.1 income table, all ranks",
    "economy.invest_check_pp": "research builds.md 3.4: >=3200 in a category at 12:00 = +6.7 pp, "
                               "matched on net worth (association, High rank)",
    "economy.float_pp_per_min": "heuristic: unspent souls give no stats (builds.md 3.4)",
    "spike.target_min": "research builds.md 3.3 fastest common paths; vitality uses the High median",
    "spike.pp": "research builds.md 3.4: spirit 4.8k by 9:00 +7.6 pp (SE 2.1); gun +1.3; overall 0-2",
    "value.pp_per_1k_souls": "heuristic exchange rate; no research number exists for personal NW -> WR",
    "souls.good_z": "70th percentile: beats most same-hero players without needing stomp games; the "
                    "API returns mean/sd only, so this assumes a normal curve (NW is right-skewed: approximate)",
    "match_record.duration_tol_s": "a misread match id fails this check instead of reviewing a stranger",
    "matchid.consensus_k": "trailing digits sit under semi-transparent HUD icons: vote across reads",
}
