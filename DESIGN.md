# DESIGN — deadlock-timers overlay

**Mode:** Operate. The player is mid-fight and glances at the overlay in peripheral vision for under 300 ms. Success means the right fact gets read at a glance, and the overlay stays invisible the rest of the time.

**Use scene:** a fast 3D game behind the panel, bright and dark scenes alternating, 900p to 4K, 16:10 to 32:9, any Windows scaling. Ambient light doesn't matter here; the game does. A dark translucent panel keeps text legible over both snow and night streets.

## Attention budget (the core rule)

Sound, pop-up text and colour are a budget. Spend them only where the player must **act**, so the brain never learns to ignore them.

| Channel | Spent on | Never on |
|---|---|---|
| Chime + voice | the moments in `audio_at` (camps −20 s / spawn, Mid Boss −45 s, Urn −30 s, bridge buffs −20 s, Breakables −20 s / up) **only when the relevance model says the event is worth it now** (see below): laning first spawns, Breakables, Large Haunts, Sinner's, Urn, Mid Boss; after 14:00 at most one cue per timer and one per 12 s | anything the game announces itself (Unstable Rift, buff books, Rejuvenator), Small / Medium Haunts once a clear is worth less than the walk, someone else's clears |
| Pop-up line (amber) | the same events as voice, plus confirming your own key presses | silent events |
| Amber row | a timer inside its own warning window | anything further out |
| Green dot | "happening now / window open" | |
| Red text | something broken that **you** can fix (taken hotkey, NumLock, bad config) | informational status |

`rules.py` says *when* a cue may play (`audio_at`, `warn_at`); `relevance.py` says *whether* it does. Tests: the 45-minute soak speaks at most 32 times and never Small / Medium Haunts after 14:00; a heavy-farming replay (`tests/test_relevance.py`) stays at most 10 cues per 10 min after laning (it was 24 before the model).

### Relevance model (`relevance.py`, `RELEVANCE_POLICY` rel-3)

**rel-3 (2026-11-29): presence and nearness.** (1) Off your lane (more than 3500 u from its path, or nearer another lane and more than 2000 u from yours, held for 5 s), the laning price no longer applies. You are already away, so a walk to your lane's camps costs real time and the late bar is used. (2) Sinner's and bridge buffs within a 15 s walk always sound, past every bar, crowd and budget (player feedback: "sinners should get pre-pinged when they are close enough to me at all times"). (3) The income meter ignores one-frame souls misreads, which had inflated the rate up to the 2x clamp and silenced real cues.

**rel-2 (2026-11-29), the crowding rule.** rel-1 used a fixed 11.5 s sound bar, so a strong farmer's T1 respawns lost their 20 s heads-up from about 3:30. player feedback: "early game tier 1s are REALLY important"; the clutter was mid game, when the bigger camps start spawning. A cue's attention price is what it crowds out. During laning, any timer worth a card row (rel >= 3) may sound, but only the 3 most relevant spawning within +-60 s do; timers that already sounded count. After laning, the rel-1 bar (11.5) and a limit of 1 per crowd apply. The verdict is decided at a timer's first cue, so its "in 20" and "spawned" cues agree. On the replay, 0-8 min is identical to before the relevance model (a test pins it).

player feedback: *"later in the game there are so many objectives the pings should not go for everything"*, *"tier 1s dont need to show in the top left in far mid game anymore cus they hold no significant value at that point"*, and *"this is not a one-off. Think about it properly."* So no timer has a hard-coded minute. One price decides all three channels for every timer, every tick:

- **value_s** = reward in souls at the moment it spawns ÷ your income rate then = *"worth N seconds of your farming"*. Rewards: Haunt bounties from the game data (43 / 71 / 189 per creature, +1.08 %/min, 3 creatures assumed); Sinner's 460 (detector gain-range midpoint, est.); bridge buffs 300 rising to 600 by 40:00 (est.); Breakables = the best two planned box trips. **Team objectives are priced at team level:** Mid Boss (600, 900 after 30:00), Soul Urn (350), Unstable Rift (300) per player × 6 players × 0.5 contest. Buff books are worth 0 (nothing to do). Income = your own souls readout over the last 3 min when known (clamped to 0.5–2× average), else the average net-worth curve (research/builds.md 2.7: 1.8k at 3 min … 31k at 30 min).
- **trip** = walk from your live minimap position (nav-grid distance field per site, computed once off the UI thread; no position → your lane anchor) + a clear time per rule + the walk back.
- **cost_s, laning** (until 14:00, lane + team known) = the trooper waves you lose while away, from the deterministic wave model (`waves.safe_window(lane, team, leave, trip, players=2).souls_at_risk` ÷ your income), + 10 % of the trip (the boxes you would farm between waves instead: ~8 % of income). You choose *when* to leave: farm can wait one wave cycle (30 s) after it spawns, team objectives can't, and the cheapest leave time in that window is the price. The reason says it: "leave 5:12, back by 5:40: no wave lost" or "best leave 5:02 still loses 0.4 wave (~90 souls)".
- **cost_s, after laning** = half the one-way walk + clear (between waves about half your time earns nothing anyway).
- **relevance** = value_s − cost_s.
- **Channel bars** (the attention price of each channel): sound ≥ 11.5, card row ≥ 3, minimap dial ≥ 0. Below the card bar a dial is drawn **quiet** (band colours, but no glow and no flash). The "next move" line obeys the card verdict too.
- **Budgets:** after laning (14:00) one cue per timer and at most one cue per 12 s; the most relevant of a moment wins, the rest stay on their card row / dial with no pop-up. Card: at most 6 timer rows; amber/now rows always stay.
- **Explainable:** every verdict (value, walk, score, channels, reason) is listed live in the control center, Health → *Why this is shown*, plus the last 24 sound verdicts with the reason a cue was silent.
- **New rule** = one `REWARDS` entry (+ `SITES` if it has a place on the map); a test fails if a rule in `rules.py` has none.

Typical match (average income, York lane until 14:00, then between lanes on your side). Score = relevance in seconds; S = sound, C = card row, M = map dial:

| min | Small | Medium | Large | Sinner's | Breakables | Bridge | Urn | Mid Boss | Rift |
|---|---|---|---|---|---|---|---|---|---|
| 2 | 17 SCM | 27 SCM | 77 SCM | 62 SCM | 29 SCM | 35 SCM | – | 146 SCM | – |
| 5 | 12 SCM | 18 SCM | 53 SCM | 43 SCM | – | 22 SCM | – | 93 SCM | – |
| 10 | 8 CM | 13 SCM | 38 SCM | 31 SCM | – | 17 SCM | 56 SCM | 57 SCM | 37 CM |
| 14 | 1 M | 7 CM | 21 SCM | 23 SCM | – | 17 SCM | 56 SCM | 80 SCM | 30 CM |
| 20 | 0 M | 6 CM | 18 SCM | 20 SCM | – | 17 SCM | 50 SCM | 66 SCM | 23 CM |
| 30 | −0.3 – | 5 CM | 16 SCM | 19 SCM | – | 18 SCM | 46 SCM | 92 SCM | 17 CM |

(Rift never sounds: the game announces it. Bridge buffs late: allowed, but they spawn with the Urn and its −30 s cue wins the 12 s budget.) Cue counts in the heavy-farming replay: **before** 22 in laning, 75 after 14:00 (24 per 10 min); **after** 22 in laning (same as before: the wave model finds a free window for laning farm), 22 after (≈7 per 10 min).

### Card attention (`attention.py`, `ATTENTION_POLICY` attn-1)

player feedback: *"make sure the left overlay is attention engineered to its peak. I dont want to have useless info competing for attention when its not useful."* and *"shop overlay should only appear in shop view."*

Every line on the card must be actionable **now**, or it is hidden. `App.view()` still builds the full view (the control center shows everything); `attention.card_view()` is a pure function that decides what the card shows each tick, and all thresholds live in one versioned dict.

| Section | Shown when | Why that threshold |
|---|---|---|
| Clock | always; **alone it shrinks to a small clock line** | It proves the HUD read is alive. A fully hidden card can't be told apart from a dead overlay. |
| Problems (red) | only while something you can fix is wrong. NumLock shows only before the clock / in the first minute, for 15 s after it turns off, and for 10 s after a numpad press it swallowed (key *state* is read, nothing is hooked) | NumLock off all match used to sit there unread. Now it appears when the press fails. |
| Timers | rows due within **90 s** that the relevance model rates card-worthy (≥ 3 s net; at most 6, amber rows always); "Mid Boss UP" only for 30 s after it respawns | 90 s is 2× the longest warn window (Mid −45 s): the row appears about 45 s before it turns amber, which is time to finish the wave and walk there. Camps further out live on the minimap. |
| "Next" line | pinned objectives (Sinner's, bridge buffs, Urn, Mid) more than 90 s but at most **3 min** out fold into **one** dim line, 2 objectives at most | Rotation planning: about 60 s to cross the map plus a wave to clear. Nothing further out can change what you do now. |
| Rift windows, buff books | hidden | The game announces both itself. Once the Rift is announced (Num6 or auto-mark) its exact 20 s countdown is a normal row. |
| Boxes | laning only, and only while you are **boxing**: a box broke in the last **15 s** (`box_active_s`; crate event, buff-box take, arrival or key). One line: "Boxes: next 9 m · chain 6 (≈40 s)". The zoomed view (or the minimap route) follows the same gate. `box_view = route` keeps the old planned trips. | player feedback: "only show routes for boxes when i have broken boxes within 15 s or some". "N taken, next back in 1:05" is not a move. |
| Build | **only with the shop open**, as the SHOP list (vs their heroes, vs their builds, your next buys) | player feedback: shop info only in the shop; "as a list in the shop view". |
| Buy nudge | outside the shop: "Can afford X — shop" for **≤ 20 s**, once per affordability change | The one moment the build matters outside the shop is when a spike becomes affordable. |
| Matchup | the first **90 s** it is known in laning, and **60 s** after it changes (lane swap, new counter or spike), then it fades | You read it once. After that it is wallpaper. |
| Next move | only time-bound kinds (Urn, Mid, Rift, bridge, camps); buy advice belongs to the shop | A line that's always there is a line you stop reading. |
| Accent | **exactly one** amber/green element: newest alert pop-up > most urgent amber row > "now" row > next move > box route > nudge. Everything else is neutral. | Two accents compete; one accent is read. |

Replayed 0:00–35:00 match (`tests/test_attention.py`), mean card lines per minute: **before** 14–17 in laning, 10 after; **after** 3–5 in laning, 1–3 mid-game. Peak per minute drops from 19 to 8.

### Box view: what is shown (`routes.py`, `ROUTE_POLICY`; setting `box_view`)

player feedback: *"show a box route as a long line, not some optimal 15s trip. It should chain boxes like the pros go get them, no matter what. Also, only show routes for boxes when i have broken boxes within 15 s or some."* Earlier: *"i kinda dislike how the box routes pick a route for me instead of showing for example whats closest."*

- **`chain` (default):** hidden until you break a box. Then, for `box_active_s` = 15 s after every break, it shows ONE line from you through the boxes that are up and not taken. The order is the known pro/community chain for your lane and side (`known_routes.py`, when present), starting at its point nearest you; otherwise greedy nearest-next by walking distance. No value or 20 s cut-off. It stops at `chain_max` = 9 boxes, `chain_max_s` = 60 s (about two waves), or a hop over `chain_leg_max` (~61 m: not one chain any more). The line is sticky while you walk it. A break drops that box at once and re-extends the line from you. You walking away (next box more than ~41 m off) rebuilds it from where you are.
- **`nearby`:** also only while boxing. Every box up within `nearby_r` (~41 m: about 6 s out, so the nearest one and back fits the gap after a wave). Nearest filled, with its walking path. No numbers and no order.
- **`route`:** the planned short trips (as before). A shown trip **closes** when every stop is taken/visited/skipped, or when you walk away from it (more than ~51 m from every remaining stop, ~20 m farther than when it opened, still moving away after 4 s: the rest is skipped for one cycle, and one Num0 brings it back). It then **holds** for `post_trip_hold_s` = 25 s (about one wave), so the boxes left over don't pop up as a new trip. It reopens on a genuinely new trip (a box spawned or respawned; its trip goes first), or after the hold once you are back in lane (within ~51 m of the anchor). `RouteTracker.shown`; tests use a scripted walk.
- **`off`:** nothing.
- Buff-box events carry only a position (no souls). They take a box on the shown line, or before boxing starts, a box around you. Arrival (standing 1.5 s at a box) counts only for the boxes shown.

### Box route view (`route_view.py`, `RV_POLICY` rv-3)

player feedback: *"box routes still need serious work. Im starting to think they should have a zoomed up map view with a little more exact lines drawn for them. Also, use the real map but capture and zoom it."*

- **Gate:** exactly the card's box gate (laning, a trip up right now), plus: not while the shop is open, the overlay is hidden, or Deadlock isn't the foreground window. It hides on the next tick when any of these flips.
- **What it is:** a click-through layered window (transparent, no-activate, topmost) **above the minimap, right-aligned with it** (left of it on screens too short for that). It is 250 px @1080p × the HUD scale (it was 330 px; player feedback: *"a little smaller so it doesnt fill too much screen"*), in the corner-HUD frame, so it also works on 21:9 inset. Zoom is at most 4× the on-screen map. Its opacity is the card's (`card_opacity`, live: *"make its opacity match the top left"*).
- **Your own indicator, small (rv-2):** player feedback: *"edits a smaller icon for my character"*. Magnified ~4×, the game's self indicator was about 90 px and covered the stops around you. Every frame its exact centre is found in the live capture (the green-eye centroid, searched within 34 px of the 1 Hz detected position). Its facing is the angular centroid of the pointer's red-free dark-green fill (R≈1, G 50–120). That was within ~8° on all 6 calib shots, including 3 with hero portraits overlapping the ring; colour on the tan edge failed there, because portrait rims share it. The magnified footprint (ring disc 13.5 px + the pointer triangle, +1.5 px of shadow) is cut from the live layer. The map under the cut is the texture in the local street/building colours: per-class medians of a 4 px band around it, because the vision glow lifts the map there. The SAME live pixels (eye, ring, pointer) are then drawn at 1.3× native size on that centre. Previews: scratchpad `routes/v3` (`self_*`, `chain_*`). Trade-off: a hero icon right under you loses the part under your magnified indicator, and its rim can look bitten.
- **Crisp base (v2):** the static map comes from the game's own 1024 px minimap texture (2.7× the 378 px screen raster). Its alignment to the screen was measured (high-pass NCC on calib shots: the drawn map is 2 px smaller and 1 px right/down of `mm_size` @1080p). It is coloured with the live map's own palette, refit from the capture every 2 s, and shaded by the low-frequency live-minus-static residual (vignette, vision glow).
- **Live pixels:** the live capture is used only where it differs strongly from that static prediction, at capture resolution: hero icons and your marker, pings, lane lines, objective and camp icons. Off-map areas come from the capture too. Before/after previews (v1 = zoomed screen raster at 5.5×) are in the scratchpad `routes/v2`. A texture-only base was tried and loses the lanes, objectives and heroes.
- **Drawn on top** (chain: one line from you, no way back, "≈N s chain" chip; nearby: only the path to the nearest): the walking path as nav-grid A* polylines, string-pulled, never through off-map cells, and around buildings when that is cheaper than climbing (3×). Also: numbered stops (#1 filled green) with a kind badge (crate square, tough crate filled square, buff box diamond), an amber chevron for roof (up) or tunnel (down) stops, taken stops greyed, the leg back to lane dashed and faint, and a quiet "N s trip" chip. Discs that would overlap are pushed apart, with a leader line to the exact spot.
- **Start:** the path starts at your detected minimap position, or at the lane anchor when you aren't detected or are more than about 115 m away. The trip's order is re-planned from where you stand (`RouteTracker.reorder_from`, only for more than a 10% saving, so it doesn't flicker), and the card numbers and hotkeys follow.
- **Own windows never captured:** the zoom window never overlaps the capture box or the minimap layer window (tested on every resolution in `test_resolutions`). That is the guarantee that always holds.
- **`hide_overlay_from_recordings`** (default on, also in Settings): every overlay window (card, minimap layer, zoom, shop rings) sets `WDA_EXCLUDEFROMCAPTURE`. OBS, screen shares and screenshots then show the clean game, and our own grabs never see our drawing. A refusal is logged as a failure row. With the option off, the overlay records, and the minimap layer drops camp glyphs inside the area the zoom is reading.
- **Cost:** about 20 ms per frame at 5 Hz while shown (6 ms BitBlt, the rest numpy). The route overlay is cached per crop, and the crop is sticky, so walking doesn't make it jitter. Nothing runs while it is hidden.
- **Setting:** `route_view` = `zoom` (default) | `minimap` (the old route on Deadlock's minimap) | `off`.
- **Audit:** `tools/route_audit.py` checks every lane × team at 3:00 / 6:00 / 9:00 / 10:30 / 13:00. It verifies that stops are real and spawned, the cheapest order, that the ETA matches the drawn path, and that no leg goes off-map. `--png` renders overviews on the real minimap.

### Shop view (`detect/shop.py`, `shop_layer.py`)

- **Detection:** the shop is detected from screen pixels at about 4 Hz: its category tabs (favorites teal, weapon gold, spirit purple, vitality green, colours measured on the game's own tab textures) stacked in one column, in the game's order. It opens after 2 positive reads and closes after 2 negative ones. Thresholds are in `DETECT_POLICY["shop_*"]`.
- **Rings (off by default since 2026-11-28, Settings "Rings in the shop" / config `shop_rings`):** player feedback: *"the 'point out items' is just useless imo, what i mean is showing the items in shop."* With it off no ring window exists and the detector does no card search. When on: while the shop is open, a click-through (`WS_EX_TRANSPARENT`, no-activate) layered window draws numbered amber rings in the **real** shop: "1", "2", "3" on the first three affordable buys in order, and a ring on the category tab when a pick lives on another tab. The overlay never clicks and never sends input (VAC hard rule); the player clicks the item himself.
- **Buy order (`buildplan.buy_sequence`):** the whole shop visit, not one item. Situational WIN picks first, then the build plan re-planned after every simulated purchase (upgrade discounts, consumed components, souls spent), so it runs on past the 4.8k spike into value buys until the souls are gone, then one "next X · N to go" target. A held item or any component of a held upgrade is never offered (the shop stamps them OWNED).
- **Rings only on what was found:** tabs are found by colour, and item cards by matching the item's own shop art (masked NCC on luminance and gradients; the corner ribbon, ring badge and border are masked) inside the padded tier box predicted from the Panorama CSS. A ring in the wrong place is worse than none. A card found once stays ringed until the tab changes, since cards never move and a hover tooltip can cover them.
- **Geometry status: VERIFIED on real shop screenshots** (`tests/fixtures/shop`, the player's 2026-11-28 match). The art is 76 px @1080p, and the active tab is measured inside its own column (a gold tooltip beside it used to cut it in half). With the shop open, the inventory sits 40 px higher and is 6 slots wide (`item_origin_shop`); reading it with the in-game boxes saw empty slots, so a held Rapid Rounds was recommended again. The detector still saves calibration shots on ambiguous reads and missed cards.
- **On the card: the SHOP list** (`shop_list.py`, `SHOP_LIST_POLICY` sl-1). player feedback: *"Suggestions against enemy heroes / builds is a real value holder but as a list in the shop view."* The shop opening replaces the build lines with one list, top to bottom; every row = column A (whose answer it is: the enemy's top-bar portrait, or the buy number) + the item's own shop art + game name + price, and under it one short reason with its basis right-aligned (faint; dropped when the reason needs the room).
  - **VS THEIR HEROES:** lane opponents first, then the matchups you lose most (max 4 enemies; 2 items for a lane opponent, 1 otherwise): the expert layer's answer to that hero's kit ("Sinclair · Vexing Bolt 120", basis `expert` / `expert?` unverified / `data +2.1pp` when the per-enemy data boosted it) and research counters aimed at one hero (`research +1.4pp`). Vetoed and dropped picks never show; one faint row "Avoid vs Abrams: Majestic Leap, …" says what the data says hurts.
  - **VS THEIR BUILDS:** only when enemy items were seen on Tab, recomputed live from them: "Haze bought Leech" → the answer (healing → the team's one anti-heal). Each seen item answers its sharpest tag only (healing > barrier > crowd control > generic damage).
  - **YOUR NEXT BUYS:** the buy order for the souls you hold, numbered 1·2·3 (more only if there is room), then "next X · N to go". An item already listed above is not repeated: that row carries its buy number (small circle before the price) or its to-go.
  - Owned items and their components never appear. Then the skill-order line, compact. At most 14 rows: the lowest-priority rows go first (avoid, extra buys, a lane opponent's 2nd item, …; the top pick never), then `fit_scale`. One accent: only the top pick (the first buy, wherever it is listed) may be brand green (`('shop',)` in the accent order after a due timer); nothing amber. Box route lines hide while the shop is open (`route_in_shop`), like the zoomed route view.
  - **Art = the game's own**, runtime-cached by the detector (items: the `shop_image` cache the card search uses; heroes: the top-bar portrait from the VPK) and published to `game_icons.register_art`; never committed. Missing art: the item gets a faint card outline, the hero is named in the reason anyway.

### Camp cooldown markers on the minimap (`minimap_layer.draw_camps`, `MM_POLICY` 2026-11-29d)

player feedback: *"Why does a sinner cooldown look like a tier 1?"* At ~10 px our old glyphs (square + pips, triangle) were near-identical grey discs.
- **The marker is the game's own icon** for that camp (the game hides its icon while the camp is dead, so ours fills that exact spot): game box 21 px @1080p (glyph 6×5 / 6×9 / 6×12, Sinner's 6×8), centred at the `minimap_square` projection + (0.6, −0.7) px. Verified on 31 live camps in calib shots: median centre error 0,0 px, median size error 0 px.
- **Cooldown dial:** a dark disc (Sinner's: a rounded square, its own silhouette) behind the icon, filling clockwise from 12 o'clock with a cream sector and rim as the respawn approaches (`period` from `View.camp_map`). The icon is dimmed and desaturated while waiting, and full colour in the warn window and on spawn. Neutral cream, never a hue, because it is an inactive state.
- **Digits only in the last 60 s** (seconds, "45"). Further out a number is not a move (it takes ~60 s to cross the map), the dial already says roughly how far, and a dozen m:ss labels were the noisiest pixels on the minimap. Your own camps within 90 s have exact times on the card anyway. The ring-only dial re-renders on 3° wipe steps, not every second.
- **Warn:** an amber glow ring (rounded square for Sinner's) plus amber digits. **Spawn:** a 2 s expanding green ring.
- **Urgency colour bands** (player feedback: *"make the timers on map have color cues to make visualizing easier"*; `MM_POLICY camp_bands`). The colour lives in the dial (elapsed sector, rim, digits), never in the game's icon: **far** (> 60 s) neutral cream · **soon** (≤ 60 s) pale butter yellow, less saturated than York's lane yellow so it never reads as a lane · **warn** (≤ 20 s) the card's amber + glow · **spawned** green flash. No red (red = a problem you can fix). No per-class hue: Haunts vs Sinner's already differ by the game icon and the dial silhouette, and a class hue would fight the urgency hues.
- **Quiet dials:** a camp the relevance model keeps on the map but not on the card (e.g. Small Haunts late) keeps its band colours but never glows or flashes. Previews on a real calib minimap: scratchpad `mapcolors/` (`all_bands_1x/3x`, `bands_sheet_4x`).

## Tokens

| Token | Value | Use |
|---|---|---|
| font | Bahnschrift (SemiBold for clock and pop-ups) | the only face: a DIN-style HUD sans already on Windows |
| size scale (×1.2) | 12 · 13 · 15 · 18 · 24 px @1080p, ×(screen height/1080) | health · secondary · rows · (spare) · clock |
| digits | fixed-width cells, drawn per character | countdowns never wobble |
| panel | `#0F1217` at 86% window alpha | |
| text | `#ECE6DC` | warm off-white, echoing the game HUD's `#FFEFD7` |
| muted | `#9AA3AD` | secondary lines, unverified `?` |
| faint | `#4A515B` | inactive dots |
| accent (imminent) | `#F2B544` | the single accent colour |
| now | `#7BD88F` | window open / happening now |
| problem | `#FF8A65` | fixable problems only |
| spacing | padding 14 · row 22 · section gap 12 | grouped by space, not lines or boxes |

## Structure (top → bottom)

1. **Clock and source:** `23:34` with a status dot (green = reading the HUD, amber = searching or lost, faint = manual).
2. **Problems:** only when there's something to fix.
3. **Pop-ups:** at most 2 lines, about 4 s each.
4. **Objectives:** only those due within 90 s, plus one dim "Next" line for pinned objectives up to 3 min out.
5. **Your timers:** camps you marked, plus milestones within 90 s.
6. **Boxes:** the stops of the trip that is up now, with numbers that match the map.
7. **Shop** (shop open only) **or** a 20 s buy nudge.
8. **Matchup:** win rate and BUY chips, for 90 s when first known and 60 s after a change.
9. **Map:** a zoomed view of your lane, in the same orientation as the in-game minimap.

## Refused

- Emoji or unicode glyphs as icons. Every mark is drawn.
- Monospace as costume. Bahnschrift with tabular digit cells is used instead.
- Section labels above headings, cards, or bars down the side of boxes.
- Decorative motion. Nothing animates except values changing.
- Colour on inactive states.

## Overlay card (v2, 2026-11-29)

Rendered with Pillow (`hud_render.py`) and pushed through `UpdateLayeredWindow` (`layered.py`): anti-aliased, with rounded corners, a soft shadow and real per-pixel translucency. Tk can draw none of this. The canvas HUD (`hud.py`) remains as the fallback.
- **Card:** 286 px wide × (game height / 1080, min 0.75), radius 13, background at 93%, 1 px border at 8%, shadow blur 8 offset 4.
- **Placement** (`placement.py`, pure + tested per resolution): relative to the *game window* (any monitor), top-left of Deadlock's HUD frame at (6, 24) — beside the top bar on 16:9 and wider; under the portraits (y 150) on 16:10 / 4:3, where the top bar reaches further left; inside the centred 16:9 frame on 21:9 when the game's "Inset HUD for 21x9" is on. A card taller than the room above the lower-left HUD (bottom 380 px) shrinks to at most 80%.
- **Sections:** a header (clock 30 px SemiBold plus a status pill), problem banners (red tint), alert banners (amber tint, budgeted events only) and quiet confirmations. Then small-caps section labels for Objectives / Your timers / Boxes / Matchup, and the map.
- **Icons = the game's own** (`game_icons.py`, `ICON_POLICY` gi-1). player feedback: *"if we are referring to something in game, why change the design the game already uses?"* Every in-game thing is drawn with the game's minimap art, read at runtime from the install's `pak01_dir.vpk` (like the fonts) and cached as PNG under `%LOCALAPPDATA%\deadlock-timers\cache\minimap_icons\`; never committed. Card rows: LANCZOS on premultiplied colour + a light unsharp mask, 16 px box; dim rows desaturate it. Control center: `/icons/<rule>.png` (token in the query).
  - Haunts small / medium / large = `neutral_small/medium/large` (triangle + 0/1/2 bars, one shared crop so the tiers keep the game's relative sizes), Sinner's Sacrifice = `neutral_vault`, Mid Boss = `super_neutral_marker`, Soul Urn = `soul_jar_marker`, Bridge Buffs = `gold_crate_marker`, Unstable Rift = `minimap_icon_koth`, Breakables = `item_crate_spawn`.
  - **Fallback** (no install / format change, one failure row): the game's shapes redrawn as vectors (triangle + bars, rounded square with a ring); buff books keep our book glyph (no game icon).
- **Names = the game's own words** (`rules.py` SEMANTICS 2026-11-29a, from `resource/localization`): Small / Medium / Large Haunts (was "… camp"), Sinner's Sacrifice (was "Sinner's"), Soul Urn York / Greenwich (was "Urn …"), Bridge Buffs, Unstable Rift (was "Rift"), Breakables (was "Boxes + snacks"), Mid Boss (unchanged). Voice lines and toasts follow, since they are built from the labels.
- **States:** an imminent row gets an amber tint behind it; "now" is green; dim is muted.
- **Phase-aware density:** the map and box route only appear during laning (before 14:00) and only while a trip is up. Item chips use one row at most. Everything else follows the card attention policy above.
- **Compact state:** when nothing is actionable, the card is just the clock (18 px) and its source dot.
- **Re-rendered only when something visible changes:** about 25–80 ms per render.

## Control center

`ui/index.html`, served by `control.py` on 127.0.0.1 with a per-run token and shown in an Edge `--app` window. Same tokens as the card, with Bahnschrift via `font-family`.
- **Layout:** sidebar navigation (Match · Sound · Hotkeys · Settings · Health) with live problem-count badges, and a live clock card.
- **Controls:** segmented controls for team and lane (lane dots use the game's lane colours), an autocomplete hero list, and switches for settings.
- **Reads and writes:** the window reads a snapshot every second. Changes go through the same action queue as the hotkeys, so the UI never mutates the app from another thread.
