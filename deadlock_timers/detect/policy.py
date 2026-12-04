"""Every detector threshold/geometry constant, versioned (a HUD patch = edit here).

Geometry is in 1080p reference px ("panorama px"), scaled by s = H/1080 and
anchored like the game's own layout (top bar centred at W/2, minimap bottom-right).
Sources: panorama/styles/citadel_hud_top_bar.vcss_c + hud_minimap.vcss_c (build
6882) and measurements on real 1920x1080 screenshots (calib/*_full.png).
"""

DETECT_POLICY = {
    "version": "detect-4",      # +trooper dots / lane push state (2026-11-29); detect-3: +shop
    "hz": 1.0,
    # ---- top bar (citadel_hud_top_bar.vcss: TeamsContainer 1260, team 528 wide,
    # player 88 wide; own team flows right from the left edge, enemy team is
    # right-aligned -> slot centres W/2 +- (630 - 44 - 88k))
    "topbar_half_width": 630,
    "slot_w": 88,
    "slots_per_team": 6,
    "brawl_slots_per_team": 4,            # Street Brawl (no score boxes): 4v4 next to the clock
    "portrait_roi_y": (0, 100),          # HeroImageArea is 100 px tall
    # template search (fitted on calib fixtures: art S~68-74 px, centre at
    # cx+~2, y~36-48; local/in-lane portraits use pre-transform-scale 1)
    "tpl_sizes": (64, 70, 76),
    "tpl_cx_range": (-10, 12),            # template centre x offset from slot centre
    "tpl_cy_range": (30, 54),             # template centre y
    "match_step": 2,                      # px (1080p) of the search grid (=1 px at half-res)
    "match_scale": 0.5,                   # work at half resolution
    "coarse_scale": 0.25,                 # first pass over all heroes at quarter res ...
    "coarse_keep": 6,                     # ... keeps this many for the half-res pass
    "refine_radius": 2,                   # half-res px searched around the coarse hit
    "tpl_size_step": 6,                   # = spacing of tpl_sizes (neighbour sizes refined too)
    "alpha_min": 200,                     # template mask: alpha above this
    "tpl_min_coverage": 0.25,
    "grad_weight": 1.0,                   # weight of edge channels in the NCC (0 = colour only)             # templates with less opaque area are skipped
    # confidence gating (NCC in [-1, 1])
    "hero_min_score": 0.50,               # never assert a hero below this
    "hero_min_margin": 0.06,              # ...or closer than this to the runner-up hero
    "hero_confirm_frames": 2,             # consecutive agreeing frames before asserting
    "hero_drop_score": 0.35,              # asserted hero re-check below this ...
    "hero_drop_frames": 3,                # ... this many times in a row -> slot reset
    "id_slots_per_tick": 2,               # spread the full search over ticks (CPU)
    "unknown_fast_tries": 4,              # failed IDs before a slot backs off ...
    "unknown_retry_s": 6.0,               # ... to one attempt per this many seconds
    "verify_every_s": 10.0,               # re-check asserted portraits (new match / swap)
    # local player = the slot with the bright team-coloured coin backdrop
    # (.LocalPlayer .HeroContentsCoinBackground{brightness:3; opacity:1})
    "self_inner_dx": (31, 35),            # inside the backdrop, both sides of the slot
    "self_outer_dx": (40, 43),            # the gap between slots
    "self_y": (4, 24),
    "self_min_contrast": 90,              # |inside - outside| colour step (sum RGB)
    "self_min_ratio": 1.6,                # best / runner-up slot contrast
    # your laners: the game marks heroes in your lane with a fainter backdrop
    # (.IsInLocalPlayerLane .HeroContentsCoinBackground{opacity:0.5}); measured
    # 39-89 on fixtures vs scene noise mostly < 30 (transient)
    "lane_hl_min": 35,
    "lane_hl_max_frac": 0.75,             # must be clearly weaker than your own backdrop
    "laner_tau_s": 60.0,                  # exponential memory of the per-hero evidence
    "laner_min_frac": 0.3,                # highlighted in >= this share of recent ticks
                                          # (enemy marks come and go on live frames)
    "laner_min_s": 8.0,                   # ... and for at least this much (decayed) time
    # team score boxes (TeamNetworth 300 wide, margin-top 45; TeamScore 145)
    "score_box_dx": (-100, -30),          # left (own) box, relative to W/2
    "score_box_y": (50, 72),
    "team_min_sep": 40,                   # |B - R| of the box colour to call a team
    # ---- HUD frame on wide screens (hud.vcss, build 6882): Panorama scales by height
    # (s = H/1080) and tags the root .AspectRatio21x9 on ultrawide. With the game's
    # "Inset HUD for 21x9" option (convar citadel_21x9_clamp_hud, default true) it adds
    # .AspectRatio21x9_clampwidth and '.clamp_width{max-width:1920px}' centres the HUD
    # (minimap, lower-left souls/items) in a 16:9 frame; off = pinned to the corners.
    # The top bar and clock are centred either way.
    "hud_wide_aspect": 2.2,               # W/H at or above this = 21:9 class (21:9 is 2.33-2.39;
                                          # cutoff between 16:9 and 21:9 is our assumption)
    "hud_clamp_w": 1920,                  # panorama px
    # ---- minimap (hud_minimap.vcss: 360 px panel; fitted map square 378 px at
    # 1080p centred at (W-220, H-228); rotated 180 deg for Archmother/team 1)
    "mm_center_from_br": (220, 228),
    "mm_size": 378,
    # own marker (player_marker_self: green ring ~14 px)
    "self_marker_rgb_min_g": 160,
    "self_marker_max_r": 85,
    "self_marker_b": (75, 145),
    "self_marker_min_px": 40,             # in the 15x15 (1080p) window around the peak
    "self_marker_win": 15,
    # ---- lane voting
    "lane_window_s": 60.0,                # vote over the last N seconds
    "lane_swap_min_s": 45.0,              # >= this much of the window in another lane
    "lane_first_min_s": 30.0,             # first lane needs this much evidence
    "lane_max_dist": 2200.0,              # world units from a lane centerline to count
    "lane_ambiguity": 1.25,               # 2nd-nearest lane must be this x farther
    "lane_min_gap": 700.0,                # ... and this many world units farther (bases)
    "laning_window": (90, 720),           # match seconds when lane votes count (walk-out
                                          # from base along mid misled a 60 s start)
    "base_exclude_y": 7000.0,             # |world y| beyond this = base/spawn area: no vote
    "lane_conf_full_s": 60.0,             # conf = evidence / this (capped at 1)
    # ---- own items (bottom-left inventory; measured on 1080p screenshots:
    # first slot at (26, 946), pitch 62, 54 px squares, up to 8 per row x 2 rows)
    "item_origin": (26, 134),             # x from left, y = px above the bottom edge
    "item_pitch": 62,
    "item_size": 54,
    "item_rows": 2,
    "item_cols": 8,
    "item_search_px": 3,                  # +- search around the nominal slot
    "item_badge_frac": 0.35,              # tier badge triangle masked out
    "item_empty_std": 9.0,
    "item_empty_sat": 18.0,
    "item_min_score": 0.60,
    "item_min_margin": 0.05,
    "item_confirm_reads": 2,
    "items_every_s": 4.0,
    "items_every_s_shop": 1.0,            # purchases happen in the shop: read faster while it is open
    "item_origin_shop": (26, 174),        # shop open: inventory 40 px higher (real shop shots 2026-11-28)
    "item_cols_shop": 6,                  # ... and 6 slots wide (the rest is the hero model)
    # ---- enemy items: ONLY from the scoreboard the player opened (Tab). Each top-bar
    # column expands; item icons 27 px in 2 columns (cx-29, cx+6), rows every 35 px
    # from y=334 (measured on data/ocr_samples/sample_1.jpg, 1080p)
    "sb_pip_y": (286, 302),               # green ability-pip rows = scoreboard tell
    "sb_pip_frac": 0.12,
    "sb_min_slots": 8,
    "sb_icon": 27,
    "sb_cols_dx": (-29, 6),
    "sb_icon_top": 334,
    "sb_pitch": 35,
    "sb_rows": 7,
    "sb_every_s": 2.0,
    # ---- souls (bottom-left "$ 1,240 SOULS"; crop starts right after the "$")
    "souls_box": (111, 220, 245, 145),    # l, top(px above bottom), r, bottom(px above bottom)
    "souls_every_s": 3.0,
    "souls_upscale": 3,
    "souls_max": 200000,
    # ---- camp / box clears from YOUR position + YOUR soul income (income.py)
    "bounty_pct_per_min": 1.08,           # npc-units gold_reward_bonus_percent_per_minute
    # total souls one clear pays, minute-0 units (weak 43 / normal 71 / strong 189 /
    # Sinner's 155 per kill; compositions not in game data -> ranges, tune from
    # the logged 'camp_episode' rows)
    "camp_gain_range": {"weak": (70, 260), "medium": (120, 480),
                        "strong": (260, 1100), "vault": (120, 800)},
    "camp_radius": 1100.0,                # world units (~19 minimap px @1080p)
    "camp_min_steps": 2,                  # >= 2 separate rises (several creatures)
    "secure_delay_s": 10.0,               # gains still count this long after leaving
    "quiet_s": 6.0,                       # no rise for this long = camp empty
    "max_step_gain": 3000,                # bigger single jumps are not camp income
    "lane_income_r": 900.0,               # episode this close to a lane path ...
    "lane_penalty": 0.8,                  # ... gets its confidence scaled (troopers)
    "box_value": {"crate": (18.0, 2.0), "tough_crate": (36.0, 4.0)},   # souls when it pays
    "box_radius": 350.0,
    "box_tol": 0.35,
    "statue_radius": 250.0,               # buff box: you stood this close ...
    "statue_dwell_reads": 2,              # ... for this many marker reads (~2 s)
    "statue_conf": 0.3,                   # position-only -> low confidence
    "box_max_stack": 3,                   # crates come in clusters of up to ~3
    "events_keep": 30,                    # last N camp/box events kept in state()
    "income_souls_every_s": 1.5,          # souls read cadence while near a camp/crate
    # ---- Mid Boss cooldown icon (#RejuvenatorTimer.midboss_cooldown, under the clock)
    "mb_icon_dx": (-12, 12),
    "mb_icon_y": (90, 122),               # covers the +8 px spectator shift
    "mb_glyph_min": 150,
    "mb_glyph_sat": 45,
    "mb_present": 0.04,                   # glyph share: icon 0.06-0.16 (spectating lowest), none 0.00-0.02
    "mb_confirm_reads": 3,
    # ---- Unstable Rift marker at the gamedata rift spots (experimental)
    "rift_win": 5,                        # +- px around the spot
    "rift_change": 35.0,                  # mean |RGB - baseline|
    "rift_earliest_s": 540,
    "rift_base_n": 30,
    "rift_confirm_reads": 4,
    "rift_min_gap_s": 240,
    # ---- camp icons on the minimap (SECONDARY; fixtures: alive 0.15-0.28, absent 0.00-0.05)
    "camp_icon_win": 5,
    "camp_icon_min": 110,
    "camp_icon_sat": 70,
    "camp_icon_up": 0.12,
    "camp_icon_down": 0.04,
    "camp_icon_confirm": 5,
    "camp_icon_grace_s": 10,
    "camp_icon_conf": 0.5,
    # ---- in-game shop (shop.py). Geometry in 1080p panorama px from citadel_hud_hero_shop.vcss /
    # citadel_shop_mods_filtered.vcss / citadel_shop_mod_view.vcss (build 6882+); UNVERIFIED on a real
    # shop screenshot - everything that matters is MEASURED (tab colours, item art), the CSS only
    # says where to look. Calibration shots are saved automatically (shop_calib) to verify it.
    "shop_hz": 4.0,                       # cheap strip read ~4x a second (own thread)
    "shop_margin_right": 150,             # #Shop margin-right (16:9)
    "shop_max_w_21x9": 1700,              # .AspectRatio21x9 #Shop max-width
    "shop_main_w": 1200, "shop_main_h": 960, "shop_main_top": 20,   # #MainPanel
    "shop_tab_w": 70,                     # .NavigationButton
    "shop_tab_h_css": 75, "shop_tab_active_h_css": 200, "shop_tab_gap_css": 8,
    "shop_tiers_dx": 12,                  # #ModTiers margin 0 12px
    "shop_card_pitch": (82, 120),         # CitadelShopMod 76x114 + 2x3 margin
    "shop_tier_header_css": 66,           # cost sticker + ModList/tier padding above the first card (estimate)
    "shop_strip_dx": (-300, 300),         # tab search strip around the predicted tab column (wide on purpose)
    "shop_strip_step": 3,                 # sample every 3rd px of the strip (cheap)
    # tab colours: hue centre (deg), half width, min saturation - measured on catalog_shop_tab_*_sm_psd
    "shop_hue": {"favorites": (184.0, 16.0, 0.2), "weapon": (46.0, 12.0, 0.55),
                 "spirit": (300.0, 30.0, 0.14), "vitality": (76.0, 14.0, 0.45)},
    "shop_min_v": 0.3,
    "shop_tab_min_w": 24, "shop_tab_max_w": 110,   # a tab is 60-70 px wide (its dark icon eats up to ~45%
                                                   # of a row): a 3 px ring stroke or a paper edge is not
    "shop_tab_gap_fill": 9,               # rows thinned by the tab icon don't split a tab (px)
    "shop_tab_fill": 0.55,                # share of a tab's box in its colour (textures: 0.6-0.8 with the icon)
    "shop_tab_min_h": 45, "shop_tab_active_h": 150,
    "shop_align_px": 30,                  # tab centres in one column within this
    "shop_single_tab_score": 0.2,         # one coloured block alone is never 'open' (nor ambiguous)
    "shop_open_score": 0.75,              # >= 3 of the 4 coloured tabs stacked in order
    "shop_ambiguous": (0.3, 0.75),        # 2 of 4 -> save a calibration shot to learn from
    "shop_open_reads": 2, "shop_close_reads": 2,    # ~0.5 s at 4 Hz either way
    # item card search (only on a category tab, only for the 1-2 ringed picks)
    "shop_icon_every_s": 1.0,
    # measured on real shop shots (calib 2026-11-28, tests/fixtures/shop): the art is 76 px @1080p
    # (52-68 scored 0.44 on clean cards); true cards 0.55-0.97 with a >= 0.19 lead, absent/owned items
    # <= 0.51 with <= 0.04 lead
    "shop_icon_sizes": (68, 72, 76, 80),
    "shop_icon_mask": {"tr": 0.55, "tl": 0.45, "edge": 0.15},   # shop.card_mask: ribbon, ring badge, border
    "shop_icon_scale": 0.5,               # match at half 1080p resolution
    "shop_icon_min": 0.52,                # NCC to accept a ring position ...
    "shop_icon_margin": 0.12,             # ... and lead over the best other card in that tier box
    "shop_max_targets": 3,                # rings 1/2/3
    "shop_icon_pad": 40,                  # tier box padding (header height is an estimate)
    "shop_calib": {"first_open": {"max": 2, "every_s": 20.0},
                   "ambiguous": {"max": 5, "every_s": 60.0},
                   "item_missed": {"max": 3, "every_s": 120.0}},
    "shop_calib_min_gap_s": 10.0,
    # ---- trooper dots on the minimap -> lane push state (waves.py). Measured on the 1080p calib
    # shots (2026-11-28/29): a trooper = ~5 px disc, exactly (255,239,215) own / (220,77,48) enemy;
    # lane lines are 1-2 px (red (140,55,38), yellow/green/blue own side) and never have a 3x3 core.
    "wave_every_s": 1.0,
    "wave_cream": (255, 239, 215),
    "wave_red": (220, 77, 48),
    "wave_tol": 28,                       # max |channel - ref| of a dot's core px
    "wave_rim_tol": 60,                   # looser: hero-icon rims (anti-aliased) for the ring test
    "wave_busy_min": 90,                  # 'bright' px (max channel) ...
    "wave_busy_win": 13,                  # ... in this window (1080p px) around a dot ...
    "wave_busy_max": 0.15,                # ... that are neither the dot colour nor the self marker: a dot
                                          # sits on dark ground + a 1-2 px line; an icon rim beside its
                                          # portrait (calib: real 0.02-0.12, icon rims 0.16-0.30)
    "wave_line_rgb": ((140, 55, 38), (190, 169, 78), (102, 153, 92), (85, 155, 190)),   # lane lines: enemy
                                          # red, own yellow / green / blue (calib: commonest colours on the paths)
    "wave_tower_rgb": ((47, 200, 230), (108, 179, 72), (255, 223, 65)),   # own tower diamonds: not 'other'
                                          # for a dot ON the cable (a wave riding over its own Guardian)
    "wave_line_tol": 25,
    "wave_dense_win": 7,                  # colour share in this window (1080p px) around a dot ...
    "wave_big_grow": 4,                   # px around a 5x5-core (filled) shape where no dot is read
    "wave_dense_max": 0.75,               # ... above this = a filled shape, not a 5 px disc
    "wave_merge_px": 3,                   # core px within this (1080p) = one dot (strings split ~every 4 px)
    "wave_icon_r": 10.0,                  # hero icon: rim (4 px thick, cream / red) centred at this radius ...
    "wave_icon_n": 16,                    # ... sampled at this many angles (half resolution) ...
    "wave_icon_frac": 0.75,               # ... rim px on >= this share (and no filled centre) = an icon
    "wave_icon_keep_out": 13.0,           # no dot read this close (1080p px) to an icon centre
    "wave_shape_win": 13,                 # same-colour px in this window (1080p px) around a dot ...
    "wave_shape_minor": 2.45,             # ... minor-axis std above this = 2-D shape (hero icon rim,
                                          # diamond outline), not a dot / a string along the lane
    "wave_corridor_px": 5.0,              # dots this close (1080p px) to a zipline belong to that lane
    "wave_ride_px": 1.8,                  # ... this close = on the cable (riding candidate)
    "wave_base_min": 1500.0,              # world units: ignore dots this near either base (base art)
    "wave_string_gap": 1200.0,            # riding dots closer than this (world) form one string
    "wave_core_per_dot": 9,               # 3x3-core px per trooper: merged blobs count px / this
    "wave_min_core_px": 4,                # a dot's 3x3-core px (a real disc has 5-14; icon art specks 1-3)
    "wave_ride_min_dots": 2,              # a riding string needs this many dots
    "wave_ride_drop_margin": 1500.0,      # riding = lead dot at least this far before the drop point
    "wave_ride_tol_s": 4.0,               # riding string vs the schedule: |implied spawn - spawn| <= this
    "wave_anchor_max_s": 8.0,             # implied spawns further than this off the schedule are ignored
    "wave_anchor_keep": 9,                # median of the last N implied spawns = the published anchor
    "wave_anchor_min": 3,                 # ... once at least this many agree
    "wave_ground_gap": 1500.0,            # a lone dot this far ahead of its team's next dot = outlier
    "wave_hold_s": 3.0,                   # a front not seen this tick is kept this long (icon over it)
    "wave_conf_dots": 4,                  # conf = min(1, dots / this) per side
    # ---- robustness
    "error_backoff_s": (2.0, 30.0),
}
