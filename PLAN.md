# deadlock-timers: plan (2026-11-28, autonomous run)

Goal: **never miss a timer, never waste a box, buy the right item against your lane.**
An overlay that only shows information and reads nothing but pixels on your own screen.

## 0. Ground rules (non-negotiable)

| Rule | Why |
|---|---|
| Never read or write game memory, never inject, never send input to the game | VAC. Screen pixels plus your own hotkeys are the same inputs a human has. |
| Every number has provenance (`source`, `client_version`) | Valve changes timers. The overlay has to know when its data is stale. |
| Live loop is deterministic. No network, no LLM in the tick | 200 ms tick. A stall or a hallucination during a fight is worse than no overlay. |
| Network use is pre-match only and cached; offline = degrade, never crash | Failure-as-data: each degradation is a row in `failures.sqlite`. |
| Thresholds live in versioned POLICY dicts | A balance patch means a data refresh, not a code change. |

## 1. Data: ground truth instead of wikis

The source is `api.deadlock-api.com/v1/assets/*`, which is extracted from the game files. Its latest client version is **6882, the same build as the installed game** (`game/citadel/steam.inf`, Nov 27 2026).

`tools/refresh_data.py` turns raw API JSON into `deadlock_timers/data/gamedata.json` (committed and versioned):
- camp timers from `misc-entities` `neutral_camp_*`: weak 120/85, medium 300/290, strong 480/335, vault 480/300, midboss 0/420
- breakable respawn (`citadel_breakable_*` 180/180), bridge powerup spawner (300/300), floating health (spawn_delay 180 / respawn 120)
- 51 camps with positions/kind, 423 crates, 78 tough crates, 168 golden statues, urn spawns, lanes York/Broadway/Greenwich
- heroes (id, name), items (id, name, tier, slot, cost)

The overlay compares the installed `steam.inf` ClientVersion against the data's client_version and shows **"DATA STALE vX vs vY"** when they differ.

Things the game data does not settle are researched on the web and marked `verified: false` until independently confirmed:
urn first spawn/interval, whether breakables exist at 0:00 or first appear at 3:00, whether vault/strong/medium respawns are clear-relative, mid boss cadence after the first kill, what happened in the 11-27 update.

## 2. Features

### F1 Timers (exists, upgrade)
- Rules are generated from gamedata plus a small hand-curated overlay for semantics (`after_kill` vs `schedule`).
- Add vaults, bridge powerups, breakable respawns (fed by box tracking), rejuv buff expiry (180 s after mid boss kill).
- Per-camp, not per-tier: "T1 cleared" applies to the nearest camp on the active route when known, otherwise it creates an anonymous instance.

### F2 Match clock: automatic
- `OcrClock`: grab the HUD clock region (PIL.ImageGrab, already on Windows Python) and read it with **Windows' built-in OCR engine** (`Windows.Media.Ocr` via a persistent PowerShell worker). Nothing is installed and no binaries are downloaded.
- **Self-calibrating digit templates:** once the clock is known (manual sync or confident OCR), crop each digit and label it with the known time. This builds a font-exact template set, then switches to fast numpy template matching (<5 ms). Windows OCR remains the fallback.
- Fusion: local monotonic counter + OCR fixes. A jump is applied only after **2 consecutive agreeing reads**, which rejects misreads. Tracks a pause (clock frozen) and a lost lock (≥10 s without a valid read). Every rejection is logged.
- Region: a resolution-scaled default for top-center plus `--calibrate`, which saves a screenshot and a crop preview.

### F3 Box routes
- For lane × team side (York/Broadway/Greenwich × Hidden King/Archmother), choose the crates and statues within the lane corridor on your half. Order them with **nearest-neighbour + 2-opt** from the lane's entry point (your T1 guardian). Statues are weighted above crates.
- Hotkeys: "took next" / "skip" / "undo". A taken box comes back into the route **180 s later** (respawn from game data).
- A compact minimap panel shows the route polyline, the next 3 numbered points, and greyed taken boxes.
- Routes are precomputed and cached in `data/routes.json`, which is regenerated on data refresh.

### F4 Matchup intel (item recommendations vs your laners)
- Setup window (an interactive window, not click-through; Ctrl+Alt+S): your hero, team, lane, and the 2 enemy laners.
- Pre-match fetch, cached for 24 h: `item-stats?hero_id=me&enemy_hero_ids=X&same_lane_filter=true` vs the baseline `item-stats?hero_id=me`.
  Items are ranked by **shrunk win-rate lift** (beta prior, `min_matches`), separately per tier (early/mid/late).
- Lane matchup win rate from `hero-counter-stats` (same_lane). Shown as 3–5 short lines; it never blocks the overlay.

### F5 Intelligence layer: decision
Jev (OpenJev / TypeSafe API) is a remote, unreviewed decision API. A local LLM is an option on the 3080 Ti.
**Neither goes in the live loop.** Every decision the overlay makes is a lookup or optimisation over real data, so it is exact, instant and explainable. An LLM adds latency and a hallucination risk on game facts. The seam is left open: `intel/` produces typed recommendation rows, so a model could phrase a pre-match briefing later without touching the core.

## 3. Reliability checks
- Unit tests: engine, rules generation, clock fusion (synthetic read streams incl. misreads, pauses, jumps), route solver (valid permutation, 2-opt never worse than NN, respawn re-entry), recommender math, cache/offline behaviour.
- Windows integration: overlay smoke test (window, hotkeys registered, alerts fire), OCR worker on **synthetic clock images** rendered in several fonts/sizes/backgrounds plus real HUD screenshots if obtainable, timing budget per tick.
- Soak test: 45-minute simulated match at 50× speed (no exceptions, no leaks, alert count = expected).
- Independent reviews (separate agents, fresh context, given code not conclusions): correctness, Windows/Win32 reliability, game-domain re-derivation of timers from the raw JSON, UX in a real match, adversarial blind-spot pass.

## 4. Known limits (stated, not hidden)
- No game state API exists, so kills and box pickups are your hotkeys. Only the clock is automatic.
- Exclusive fullscreen hides the overlay, so use Borderless Windowed.
- Item stats are crowd data (all ranks by default); the badge filter can be configured.

## 5. Research log (2026-11-28, 6 parallel agents + game files)

Settled (and how it changed the build):
| Finding | Source | Change made |
|---|---|---|
| Camps are now "Haunts", respawn timers start at the FULL clear: 120/85, 300/290, 480/335 | game data v6882 + wiki | labels Small/Medium/Large; per-camp naming |
| "vault" camps = Sinner's Sacrifice (11 sites, melee only), 480/300 clear-relative | npc-units + wiki | `sinner` rule, numpad 4 |
| Mid Boss is up at 0:00 (since 05-22); +7:00 in data, 6/5 escalation wiki-only | data + wiki | no 0:00 alert; escalation marked `?` |
| Rejuvenator is now 3 crystals; the game HUD shows its own countdown (11-26) | patch notes | dropped our rejuv timer (no duplicate) |
| Urn 10:00 then every 5:00, York first, alternating; may skip while carried | 06-30 notes + wiki | `labels` cycling Urn York/Greenwich |
| Unstable Rift: ~11:00±1, then 7:00±1; announced 60 s after start, opens 20 s later | wiki + notes | new `window` rule kind + "Rift announced" key |
| Bridge buffs on a fixed 5:00 grid (spawn_interval field) | data + wiki | schedule rule |
| Boxes: spawn timing is per breakable (map spawn group 0-3), see 5.1 | game files (map + generic_data) | gamedata breakables carry group/first_s/respawn_s; z heuristic + mid-room zone removed |
| Values: crate 60%×(18+2/min), tough crate 36+4/min (heavy melee), buff box ≈40 soul-eq | data + 11-26 notes | value model by match minute + dwell time |
| Trooper waves every 30 s (0-20 min); one wave ≈ 400 souls ≫ any box | wiki + data | trips sized to a ~20 s gap ("wave first, boxes as filler") |
| Lane/side geometry: zipline splines = lanes; objective_positions are minimap UI markers (not world) | map data | corridors from ziplines; world coords only |
| In-game minimap is rotated so your base is at the bottom | wiki | route map rotated 180° for Archmother |
| Only the `fi` OCR recognizer is installed; WinOCR needs ~3x upscale + padding | tested on this PC | handled in clock_ocr |
| Tk steals foreground on first show; styles must go on wm_frame(); DPI unaware by default | tested on this PC | overlay.py startup sequence |
| Ctrl = crouch, 1-4 = abilities in Deadlock; AltGr = Ctrl+Alt | plan review | numpad hotkeys; Ctrl+Alt only fallback/admin |
| Ctrl+Alt+M / Ctrl+Alt+S already taken on this PC | RegisterHotKey probe | setup on Ctrl+Alt+O; taken keys shown in overlay |
| Heroes with in_development=true are live (Violet, Baba) | data review | hero filter = player_selectable && !disabled |
| item-stats `hero_id` deprecated; 429/503 Retry-After; 504 = don't retry | API docs | intel client |

### 5.1 Breakables: true spawn mechanics (2026-11-28, build 6883, after the player's "boxes weren't there")

Confidence: H = read from the game files, M = wiki / patch notes, L = inference.

| Mechanic | Finding | Source | Conf |
|---|---|---|---|
| What exists | 669 `citadel_breakable_prop` entities: 423 wooden crates, 78 tough crates, 168 item containers ("buff box", ex golden statue). The assets API list is identical (0 unmatched, 0 extra). No decorative breakables in the list; the 3 Chinatown bells are separate and never routed | `maps/dl_midtown.vpk` `default_ents.vents_c` vs `assets/map` | H |
| When | Every entity has `breakable_spawn_group` 0-3, an index into `generic_data.vdata` `m_BreakableSpawnTimeDesc` (initial spawn / respawn interval): **0 = 180/180** (552), **1 = 300/300** (81: 77 half-scale crates + 4 containers), **2 = 600/180** (16, room under the map centre), **3 = 300/180** (20: bell tower roof z 2500, sunken plaza near (-2800, 2500)). Per-entity `initial_spawn_time_override` / `respawn_time_override` are all -1. The class vdata 180/180 (what the API's misc-entities shows) is NOT what the map uses, except for classes with `m_bUseVDataSpawnTimes` (cauldron, troll) | map entity lump + `scripts/generic_data.vdata_c` | H |
| Group 1 is not "tunnels" | Only 26 of the 81 five-minute boxes are below z -500; 55 sit at z -450..+180 (street-level corners, interiors). The old z heuristic sent the 3:00 route to them | map | H |
| Random subset? | No. No spawn chance / weight / deck on the entity, class or generic data: every spawner is populated every cycle. The only rolls are the DROP: crate 60 % x (18 + 2/min), tough crate 100 % x (36 + 4/min, heavy melee only), container 50 % x one permanent stat (deck of 3, tiers at 0/10/30 min) | misc.vdata `m_flPowerupDropChance`, `m_BreakablePowerupLootParams`; wiki agrees; no source mentions a spawn chance | H (files) |
| Respawn | Per box: interval after THAT box was broken (not a global wave). An uncollected drop could delay it (fixed 10-31) | deadlock.wiki/Crate ("respawn 3 minutes after being broken"), undeadlock.com changelog; field is named `m_flRespawnInterval` | M |
| Shared | Neutral map entities, anyone (lane partner, enemy) can break them; nothing on the minimap says a box is up | inference, no source | L |
| History | 05-22 spawn 2 -> 3 min; 09-16 tunnels 3 -> 5 min + "respawn group set"; 09-29 tough crates, statues renamed Buff Containers | deadlock.wiki patch pages | M |

Real-match evidence (failures.sqlite, 49 detector `box` rows, 2 matches): 38 of 49 named a box that could not
exist at that time (20 before 3:00, 24 in the 10:00 mid room at 1:45-8:50 - the player laned Broadway, right above
it; 7 at 5:00 boxes before 5:00). They were lane income attributed to the nearest crate. So that log is NOT a
ground truth of breaks; only 11 rows are physically possible.

What was wrong and what changed:
- Planner timing came from height (z < -500) and one hand-drawn zone. Now from the game files:
  `tools/map_breakables.py` (stdlib VPK + binary KV3 v5 reader) -> `data/breakable_groups.json` ->
  `datarefresh.attach_spawn_groups` -> `gamedata.breakables[].group/first_s/respawn_s`. A breakable the table
  does not know (map changed) is routed as "likely" at half value, and `pipeline check` flags
  `breakable_groups` (manual artifact: needs a local install, CI has none).
- On the build the player played (same planner as da934b6), 5 of 93 listed stops at 3:00-5:00 were not spawned
  (York/Hidden King 3, Broadway 1 per side - in the FIRST trip on Broadway). Now 0, by test.
- The larger cause of "weren't there": the route did not advance after a collect (auto_box_conf 0.3 dropped
  crate events at 0.12-0.2; a crate pays only 60 %, a buff box never pays souls), so it kept pointing at boxes
  he had just broken. Now: detector reports a box only if its group is up and it was not just taken; crate
  events take the stop that owns the breakable at any confidence; buff-box (position-only) events count only
  on the current trip; standing 1.5 s at a same-level stop of the current trip marks it visited (`arrive`).
- Not solvable from the screen: boxes broken by someone else out of your sight. Skip (Num key) = one respawn.

Still open (needs a real match): whether respawn is strictly break-relative (M), arrival radius/dwell feel
(ROUTE_POLICY arrive_r 170 u / 1.5 s), crate-event false takes from lane income beside an up crate.
Mid Boss 2nd/3rd respawn, urn behaviour when carried at the 5:00 mark,
whether an unclaimed bridge buff blocks the next one, exact Rift jitter, whether RegisterHotKey numpad keys
reach us while Deadlock has focus (research: SDL3 doesn't set RIDEV_NOHOTKEYS → should work),
whether ImageGrab captures the game reliably on this GPU.
