# Trooper wave timing: mechanics, evidence and the model

Until now the app knew "a wave every 30 s" but not **when** a wave is in your lane (`strategy.md`, limitation 8: "Wave phase is unknown"). It is knowable: the spawn clock, the zipline ride and the drop point are all in the game files, and the minimap screenshots confirm them to about a second.

Code: `deadlock_timers/waves.py` (pure, `WAVE_POLICY` version `2026-11-29a`, game build 6883). Tests: `tests/test_waves.py`. Re-derive after a patch: `python3 tools/wave_facts.py`.

## 1. The short version

| Lane | Waves meet mid-lane at | First wave meets | An unstopped enemy wave reaches your Guardian |
|---|---|---|---|
| Broadway | **:00 and :30** (+0.4 s) | 0:27 | :07 and :37 |
| York | **:06 and :36** | 0:31 | :10–:12 and :40–:42 |
| Greenwich | **:06 and :36** | 0:31 | :10–:12 and :40–:42 |

- Waves leave both bases at **0:16, then every 30 s** (0:46, 1:16 …). After 20:00 every 25 s, after 35:00 every 20 s.
- They ride the lane zipline and drop **at the lane midpoint**. Broadway takes 14 s, the outer lanes 18–20 s.
- The "2:30 wave" of the box-route sources is the wave that spawns at 2:16. It meets at 2:30 on Broadway and 2:36 on York and Greenwich. The next one meets at 3:00 / 3:06, when the first boxes spawn.
- Model error against 19 measured wave positions: mean 0.4 s, worst 0.9 s. Budget ±2 s.

## 2. Mechanics, with source and confidence

Sources: **bin** = convar default in `game/citadel/bin/win64/server.dll`; **vdata** = `pak01` `scripts/*.vdata_c`; **map** = `maps/dl_midtown.vpk` entities; **wiki** = deadlock.wiki/Trooper (read 2026-11-29); **shots** = the calibration screenshots in §4.

| Fact | Value | Source | Confidence |
|---|---|---|---|
| First wave spawns | clock 0:16 | bin `citadel_trooper_spawn_initial` = 16; shots (spawns seen at 1:16, 1:46, 2:16, 2:46, 3:46, 9:16) | high |
| Interval 0–20 min | 30 s | bin `…_spawn_interval_early` = 30; wiki | high |
| Interval 20–35 min | 25 s | bin `…_interval_late` = 25, `…_late_time` = 20; wiki | high (value), medium (exact phase after the switch) |
| Interval 35 min+ | 20 s | bin `…_interval_very_late` = 20, `…_very_late_time` = 35; wiki | same |
| Troopers per wave | 4, leaving 0.4 s apart | map: 4 `info_trooper_spawn` per lane per team; bin `…_spawn_wave_spread` = 0.4 | high |
| Composition | 3 ranged + 1 medic; from 5:00: 2 ranged + 1 melee + 1 medic | wiki only (not found in the files) | medium |
| Spawn place | inside the base, at the foot of the lane's zipline | map `info_trooper_spawn` (y ≈ ∓10,550) | high |
| Zipline speed | 700 u/s on Broadway, 830 u/s on York and Greenwich | vdata `citadel_ability_trooper_zip_line` ZipSpeedInner / ZipSpeedOuter; shots | high |
| Broadway boost out of base | +150 % / +100 % / +150 % / +50 % on four segments | map zipline nodes `speed_multiplier_from_base_bonus`; shots (Broadway is 1,400 units ahead of the outer lanes 6 s after spawn) | high |
| First wave rides faster | +33 % | vdata `modifier_zipline_speed_trooper_first_wave` | medium (sign inferred; consistent with nobody on a zipline at 0:35) |
| Where they leave the zipline | 2,000 units before the first enemy-held zipline node = within 300 units of the lane midpoint | bin `trooper_zipline_distance_to_drop_from_enemy` = 2000; map node `teamnumber` | high for the untouched lane |
| Walk speed | 248 u/s (6.3 m/s); melee 320; sprint 512 | vdata `m_flWalkSpeed` / `m_flRunSpeed`; wiki | high (value), medium (which one they use when the lane is empty) |
| Fight range | 700 vs troopers, 472 vs a Guardian | vdata `m_VSTrooper` / `m_VSGuardian` `m_flMaxRange` | high |
| Bounty | 100 + 2/min per trooper; a wave = 400 + 8/min; each of two laners gets 54 % | bin `citadel_trooper_gold_reward_bonus_per_minute` = 2; vdata `m_flTrooperKillGoldShareFrac`; wiki | high |
| No orbs without a hero | no enemy hero within 42 m when a trooper dies = no souls | wiki (2026-11-26 patch) | medium |

1 m = 39.37 world units. The clock is the HUD game clock.

### What changes late

| Change | Value | Source | Confidence |
|---|---|---|---|
| Enemy Guardian dead | your waves ride on and drop about 350–900 units further; the meeting point moves about 1,300–1,850 units toward the enemy | map: zipline nodes carry `guard_boss_name`, so they change hands with the Guardian | **low: inferred from the tags, not measured** |
| Enemy Walker dead | drop point 2,100–4,500 units past the midpoint | same | low |
| Your Guardian / Walker dead | mirror image: your waves drop 3,700–7,900 units short of the midpoint and walk | same | low |
| Shrine dead | that lane's troopers become Super Troopers: +40 % health, +60 % damage, 15 % less bounty | vdata `modifier_citadel_trooper_shrine_down_buff`; bin `citadel_super_trooper_gold_mult` = 0.85; wiki | high |
| 35 min+ | trooper health ×1.5 | bin `citadel_trooper_health_mult` = 1.5, `…_gametime` = 35 | medium |
| Reinforcements | extra troopers that ride at double speed exist (`info_super_trooper_spawn ReinforcementsOnly`, `modifier_zipline_speed_trooper_reinforcement` +100 %) | map, vdata | **trigger unknown, not modelled** |

Street Brawl uses its own timer (15–18 s, `m_StreetBrawl.m_flTrooperSpawnTimer`). The model is for the normal mode only.

## 3. Per lane: what is fixed and what depends on the push

The map is point-symmetric, but each base sits off-centre (Hidden King's at x = −1,280). So each team has one short and one long outer lane, and the short side's wave lands about 2 s earlier.

| Lane | Team | Base → midpoint | Ride | Lands at |
|---|---|---|---|---|
| York | Hidden King | 14,499 | 17.9 s | :03.9 / :33.9 |
| York | Archmother | 16,022 | 19.8 s | :05.8 / :35.8 |
| Broadway | Hidden King | 11,909 | 14.4 s | :00.4 / :30.4 |
| Broadway | Archmother | 11,887 | 14.0 s | :00.0 / :30.0 |
| Greenwich | Hidden King | 16,197 | 20.0 s | :06.0 / :36.0 |
| Greenwich | Archmother | 14,708 | 18.2 s | :04.2 / :34.2 |

The two waves drop 50–570 units apart, inside fight range, so they meet where they land: **at the midpoint, when the later wave lands**. Your Guardian is 1,800–2,100 units behind the midpoint, about 6 s of walking for an enemy wave.

**Deterministic** (game files, measured):
- Every spawn time for the whole match.
- The ride, so where a wave is at any moment until it drops.
- The meeting point and time of two fresh waves in a lane where no troopers are left over.

**Depends on the push** (the model gives the earliest possible time and marks it `deterministic=False`):
- Anything past the meeting point. A wave only walks on if it wins the fight.
- Leftover troopers. Troopers on a zipline get off early when enemies are below them (`COND_TROOPER_ZIPLINING_NEAR_ENEMY_CAN_DISMOUNT`), so if the enemy wave is at your Guardian, your next wave meets it there. The **time** it arrives is still the fixed ride time or less; only the **place** moves.
- Lane swaps do not change anything. Wave timing belongs to the lane, not to the heroes in it.
- Objective state (dead Guardian or Walker) shifts the drop point as in §2. Pass it with `dead=`.

## 4. Validation

### (a) Box-route research

`research/box_routes.json`: "First box wave is 3:00: win / shove the 2:30 wave, then box", "a no-miss route has 20–30 s", "about one minute per route: one laner skips a wave".

| Claim | Model | Result |
|---|---|---|
| There is a wave at 2:30 | spawns 2:16, meets 2:30.4 (Broadway), 2:35.8 (York), 2:36.0 (Greenwich) | matches |
| Shove it, then box at 3:00 | shoved about 10 s after it meets (2:40–2:46); the next wave loses its first trooper at 3:05–3:11 | 25 s free, and the boxes spawn inside it |
| No-miss routes are 20–30 s | `safe_window(...).max_trip_s` = 25 s after a shove | matches |
| A one-minute route skips a wave | `safe_window(..., 60).waves_missed` = 1 (1.25 waves with the partial one) | matches |
| `coach.md`: missed = max(0, D − 25) / 30 | same slope; within 0.5 wave for 30–150 s trips | matches (the coach rule is this model's average) |

One correction to the sources: on the outer lanes the "2:30 wave" arrives at 2:36, and the box window is 2:46–3:11, not 2:40–3:05.

### (b) Real data

**The minimap does show trooper waves.** Each trooper is a small dot, cream for your team and red for the enemy, both on the zipline and on the ground. A wave riding out is a string of 4 dots on the lane line. (The game has a dedicated `CCitadelTrooperMinimap` entity for it, updated 5 times a second.)

That makes every screenshot with a clock a measurement. From `%LOCALAPPDATA%\deadlock-timers\calib\` (2026-11-28, 1920×1080):

| Screenshot | Clock | Since the 16 + 30k spawn | What the minimap shows | Model |
|---|---|---|---|---|
| 190125 | 1:19 | 3 s | strings just out of both bases, 2,900–3,500 units | 0.4–0.9 s off |
| 211644 | 2:22 | 6 s | outer lanes 4,650–4,730, Broadway 6,420 | 0.1–0.4 s off |
| 232936 | 2:52 | 6 s | outer 4,590–4,790, Broadway 6,490 | 0.2–0.5 s off |
| 211818 | 3:56 | 10 s | Broadway 9,210–9,230 | 0.1–0.5 s off |
| 164044 | 9:26 | 10 s | Broadway 8,940–9,270, outer 7,550–7,620 | 0.1–0.9 s off |
| 190205 | 1:59 | 13 s | outer lanes between Walker and Guardian | 0.6 s off |
| 163734 | 6:15 | 29 s | no dots on any zipline | agrees (next spawn 6:16) |
| 232719, 190045 | 0:35, 0:39 | 19 s, 23 s | troopers on the ground mid-lane, none riding | agrees (first wave down by 0:31) |

- 19 lead-dot positions on 6 screenshots: mean absolute error **0.4 s**, worst **0.9 s**, no bias (the HUD clock itself is ±0.5 s).
- A schedule shifted by 3 s fits clearly worse (mean error above 2.5 s), so the 0:16 phase is pinned, not just the 30 s period.
- The model has one fitted number: 0.5 s of mounting delay (`zip_latency_s`). Everything else is from the game files.
- Two detections were dropped by hand: a ground trooper cluster and a dot merged with a hero icon.
- Limits: four matches, one patch, all before 10:00. Nothing measured after 20:00 or with a dead Guardian.

**`failures.sqlite` cannot validate the phase.** It has 238 `camp_episode` rows (souls gained near a camp), 72 of them without a camp up, which should be lane income. Their start times modulo 30 s are flat (3–10 per 3-second bin). The rows are too few and each spans several seconds. A raw souls time series would do it; there is none.

## 5. API

```python
from deadlock_timers import waves

waves.wave_spawn_times(0, 130)                  # [(0, 16.0), (1, 46.0), (2, 76.0), (3, 106.0)]
waves.next_wave_in_lane("York", t)              # Meet(t, wave, dist0, point, offset, deterministic)
waves.arrival_time("York", team, k, dist=9000)  # Arrival(t, wave, mode 'zip'|'walk', deterministic, dist)
waves.arrival_time("York", team, k, point=(x, y))
waves.next_wave_at_tower("York", team, t)       # TowerHit(t, wave, tier, deterministic=False)
waves.meeting_point("York")                     # world (x, y, z of the cable)
waves.safe_window("York", team, t, trip_s)      # SafeWindow, below
waves.wave_value(t, players=2)                  # souls one laner gets from a full wave
waves.composition(t), waves.interval_at(t), waves.lane_summary(lane, team), waves.validate()
```

- `team`: 0 = Hidden King (base at the bottom of the world map), 1 = Archmother. `lane`: the `gamedata['lane_paths']` names.
- `dist`: distance along the lane's zipline from that team's own base. `point`: any world (x, y), projected onto the lane.
- `dead=("enemy_t1", "own_t2", …)`: objective state from that team's point of view (low confidence, §2).
- `anchor=<observed spawn time>`: re-phase the schedule if a spawn is ever seen off-schedule.
- Bad input raises `ValueError`. `validate()` returns a list of problems instead of raising.

### `safe_window(lane, team, t, trip_s, players=2, wave_cleared=True)`

Leaving at `t`, back in lane at `t + trip_s`.

| Field | Meaning |
|---|---|
| `waves_missed` | whole waves gone |
| `waves_lost` | the same as a fraction, partial waves included |
| `latest_return` | be back by this and the trip costs nothing |
| `max_trip_s` | `latest_return − t`; ≤ 0 means a wave is dying right now |
| `next_meet` | when the next waves meet |
| `hard_return` | after this the next wave is entirely gone |
| `tower_hit` | earliest the next enemy wave can reach your Guardian (only if your wave is not in the way) |
| `souls_at_risk` | `waves_lost` × your share of a wave |

A wave's souls are lost while its troopers die without you. The model spreads that evenly from 5 s (`grace_s`) to 25 s (`fight_s`) after the waves meet. `wave_cleared=True` assumes you killed the wave in lane before leaving. These three numbers (`grace_s`, `fight_s`, `shove_s` = 10) are the only heuristics in the module; the box-route sources fit them, nothing measures them yet.

## 6. Where to plug it in

| Consumer | Call | Replaces |
|---|---|---|
| Relevance model, "cost of leaving lane" | `safe_window(lane, team, now, eta_there_and_back).souls_at_risk` | flat "210 × 0.75 per 30 s" |
| Box chain / box trips (`routes.py` `trip_time_s`, `post_trip_hold_s`) | `safe_window(...).max_trip_s` as the budget for the next trip, at the real moment | fixed 20 s gap, fixed 25 s hold |
| Camps: "leave now, back before the wave hits your tower" | `next_wave_at_tower(lane, team, now).t` and `latest_return` | "when wave is shoved" wording |
| Card next-move hints (`strategy.py` `boxes`, `camp`, `bridge`, `urn_far`) | `next_wave_in_lane(lane, now).t − now` → "wave in 12 s" / "after this wave (≈18 s free)" | "after this wave" with no number |
| Coach "missed waves" (`coach/metrics.py`, `COACH_POLICY["lane"]`) | `safe_window(lane, team, left_at, away_s, wave_cleared=False)`: `waves_lost` and `souls_at_risk` per absence | `max(0, D − gap_s) / wave_interval_s × wave_souls × wave_loss_frac` |
| Health page / `tools/pipeline.py check` | `waves.validate()`; on a new build run `tools/wave_facts.py` | — |

Three things worth building on top, in order of value:

1. **Read the dots.** The minimap shows every wave. Detecting the dot strings gives the real push state per lane (where the waves actually are), which is the one thing this model cannot know. It would also re-phase the schedule for free (`anchor=`).
2. **Measure the heuristics.** Log the souls counter around wave times for a few matches and fit `grace_s` / `fight_s` / `shove_s`.
3. **Check the late game.** One screenshot after 20:00 and one with a dead Guardian would settle the 25 s phase and the drop-point inference.

## 7. How to re-derive

```
python3 tools/wave_facts.py            # prints every fact, DRIFT lines if the policy is stale
python3 -m unittest tests.test_waves
```

- The tool reads the convar defaults out of `server.dll` (the float each convar is registered with), the vdata and the map entities, and compares them with `WAVE_POLICY`.
- Convar defaults are what the binary ships. A server could override them; the screenshots say the live servers do not.
- If the lane paths change, `validate()` reports it and the drop points fall back to "300 units before the midpoint" until the node indices in `WAVE_POLICY["enemy_zip_from"]` are updated.

## 8. Live push state from the minimap dots (built 2026-11-29)

`deadlock_timers/detect/waves.py` reads the trooper dots every detector tick (~1 Hz; numpy on the 386 px minimap crop: median 2.4 ms in WSL Python, 3.8 ms in Windows Python 3.12, worst 6 ms) and publishes `state['lanes_push']`, `state['wave_anchor']` and `state['wave_phase_err']`. Thresholds: `DETECT_POLICY['wave_*']`. Tests and the hand-checked truth: `tests/test_wave_detect.py`, `tests/fixtures/waves/` (`python3 tests/test_wave_detect.py --report` prints the table below).

How a dot is read: exact colour with a 3x3 core near a lane path (not near either base); rejected when it is part of a filled shape (5x5 core), on or inside a hero icon (a round rim of that colour around it), spread in 2-D (an icon rim or outline), or next to bright art that is not a lane line or the self marker. Then per lane and side: a string on the cable whose lead fits a scheduled spawn (± 4 s) is **riding**; everything else is **ground**, and its furthest dot is the front.

Accuracy on the 22 in-match calib minimaps (1080p):

| What | Result |
|---|---|
| Riding strings (hand-checked, 43 scored) | 40 found, 3 missed (strings over our own tower icon or merged into a hero icon), 0 false |
| Riding vs the schedule (48 strings) | implied spawn − scheduled: mean 0.5 s, max 1.7 s; lead vs model position mean ~480 units |
| Ground fronts (10 scored) | 8 found, 2 missed (dots touching the self marker; faint 1-3 px fragments), 0 false fronts on 22 shots |
| Front position | within the hand-read range on all 8 (dot centroid ±1 px ≈ ±60 units) |
| Dots on non-match screens | 0 |

Known limits: troopers merged into a hero icon (a laner standing in the wave) or inside a tower diamond are not read, so the front is the visible part of the wave; counts undercount merged blobs. Nothing measured after 10:00 or at 1440p+ (the geometry scales with H/1080; untested).

Anchor: every riding string gives an implied spawn time. The `PushTracker` keeps the median offset of the last 9 (needs 3) as `phase_err` and publishes `wave_anchor` = an observed spawn clock; pass it as `anchor=` to every `waves.*` call so the schedule self-corrects (after a pause, a late-game interval switch or a patch).
