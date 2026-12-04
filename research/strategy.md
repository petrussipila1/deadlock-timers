# Deadlock strategy layer: the model behind `strategy.py`

Policy `STRATEGY_POLICY` version `2026-11-28a`, built on research `research-2026-11-29` (game build 6882).
Code: `deadlock_timers/strategy.py`. Tests: `tests/test_strategy.py`. Companion: `research/builds.md` (cited below as B §n).

This document says what the strategy layer recommends, how each recommendation is derived, which parts are measured and which are judgement, and where it is known to be weak.

---

## 1. What it is and what it refuses to be

Two products, both deterministic (no LLM, no network, no wall clock at runtime):

| Product | When | Where it shows | Size |
|---|---|---|---|
| `briefing(ctx)` | pre-match and early lane | control center | 5 sections, at most 6 lines each (lane: 8) |
| `next_move(state)` | every tick in a match | one line on the in-game card | at most 60 characters, usually nothing |

Constraints it is built around:
- **Attention budget (DESIGN.md).** The card line is empty about 75% of a match (measured, §6.4). A line appears only when there is something to do in the next minute.
- **The overlay is runtime-blind (B §7).** It cannot see souls, inventory or Walkers unless the user or OCR supplies them. Rules that need them stay silent without them. The layer never prints a guessed "Buy X now".
- **Honest evidence.** Every briefing line and every move carries a confidence (`H`, `M`, `L`) and a basis (`data`, `research`, `rule`), plus its source.

| Basis | Meaning |
|---|---|
| `data` | computed from game files or from an API aggregate named in the source text |
| `research` | a resolved finding of `research/builds.md` |
| `rule` | a heuristic I chose; the number is in `STRATEGY_POLICY` with its reason in `WHY` |

| Confidence | Meaning |
|---|---|
| `H` | exact game data, or an estimate at least 2 SE from zero with n in the thousands |
| `M` | one solid source, or an inference from solid numbers |
| `L` | suggestive only, or a fallback because an input is missing |

---

## 2. Evidence the layer adds to the build research

Two API pulls were made for this layer on 2026-11-28, both restricted to the current patch (`min_unix_timestamp=1795716000`, 11-26 18:00 UTC), both through `intel.Api` (disk cache).

### 2.1 Income mix (`player-performance-curve`, resolution 0, about 3.5M player snapshots per point)

Cumulative souls per player, all ranks. Stored in `STRATEGY_POLICY["income"]`.

| Minute | Lane (troopers + orbs) | of which orbs | Camps | Boxes | Hero kills | Objectives | Urn |
|---|---|---|---|---|---|---|---|
| 3 | 971 | 391 | 30 | 3 | 136 | 0 | 0 |
| 6 | 2,228 | 920 | 113 | 166 | 411 | 20 | 0 |
| 9 | 3,506 | 1,478 | 320 | 342 | 914 | 174 | 0 |
| 12 | 4,749 | 2,025 | 689 | 602 | 1,439 | 456 | 74 |
| 15 | 5,992 | 2,574 | 1,128 | 927 | 2,018 | 793 | 193 |
| 20 | 8,087 | 3,518 | 1,949 | 1,518 | 3,104 | 1,320 | 432 |

What follows from it:
- **Lane income is flat at about 420 souls per minute per player from minute 3 to 20.** One trooper wave (every 30 s) is therefore about 210 souls for one player in a duo lane. This matches the "one wave is about 400 souls" for the lane in PLAN.md §5.
- **Orbs are 40–43% of lane souls.** Securing your orbs and shooting theirs is the largest lever inside the lane.
- **Boxes pay about 54 souls per minute at 3–6 min and 59 at 6–9 min.** A box trip is worth a quarter of a wave. This is the measured basis for "wave first, boxes as filler".
- **Camps pay 10, 28 and 69 souls per minute at 0–3, 3–6 and 6–9 min.** The average player barely farms camps in lane. Camp income passes box income only after 9 min.
- **Urn income averages 193 souls per player by 15:00 over both teams.** One urn has spawned by then, so the delivering team gets roughly 350–390 per player. The layer uses 350. This is an inference (`M`): the API does not report per-delivery values.

### 2.2 Lane soul curves (`lane-soul-curve`, `group_by=assigned_lane`)

The endpoint reports a duo's net-worth lead over the enemy duo at 3, 6, 9, 12 and 15 min, with the standard deviation across matchups. Passing one hero id on each side returns "duos containing my hero" against "duos containing that enemy", per lane.

Real numbers behind the two worked examples (§7):

| Matchup | n (lane) | Lead @3:00 | @6:00 | @9:00 | @12:00 | @15:00 |
|---|---|---|---|---|---|---|
| Haze, usual Broadway lane | 43,647 | +89 | +135 | +178 | +306 | +495 |
| Haze vs Abrams, Broadway | 2,310 | +70 | +93 | +120 | +200 | +393 |
| Haze vs Lady Geist, Broadway | 2,553 | +230 | +454 | +710 | +880 | +988 |
| Seven, usual York lane | 35,517 | −22 | −84 | −130 | −160 | +9 |
| Seven vs Haze, York | 3,074 | −95 | −166 | −260 | −376 | −428 |
| Seven vs Wraith, York | 1,868 | −27 | +12 | +139 | +230 | +365 |

The SE of a lead is about 14 souls at 3:00 and about 45–60 at 9:00 for n≈2,500.

Two things the data showed that the model had to respect:
- **Lanes differ.** Haze's usual lead at 9:00 is +178 on Broadway and +12 to +54 on the side lanes. The layer uses your own lane's row when it has at least 1,000 matchups and pools the three lanes otherwise.
- **The exact enemy duo is usually too small.** Haze vs exactly Abrams + Lady Geist has 222 matchups across all lanes. The exact duo replaces the per-enemy reads only at 500 or more.

---

## 3. Phase model

Four power phases, never moving backwards within a match: `laning → first_spike → mid → late`.
Observed inputs win over the clock (B §2.7: use net-worth targets, not clock times). The clock alone is labelled a prior.

| Transition | Observed rule | Clock-only prior | Hard cap |
|---|---|---|---|
| → `first_spike` | main category holds ≥ 3,200, or net worth ≥ 6,600 | 8:48 | 12:00 |
| → `mid` | main category holds ≥ 4,800, or net worth ≥ 9,300, or a Walker is down | 12:00 | 14:00 |
| → `late` | net worth ≥ 20,000 | 22:00 | 30:00 |

Where the numbers come from:
- 3,200 held is one purchase from the spike; the median gap from 3,200 to 4,800 is 1.4 min (B §3.2).
- 6,600 and 9,300 are the p25 and p75 of net worth at the first 4,800, high rank (B §3.2).
- 8:48 is the p25 time of the first 4,800, high rank. 12:00 is the research "late" flag.
- 14:00 matches `APP_POLICY.route_collapse_after_s`.
- 20,000 net worth and 22:00 are the first-T4 era (B §2.7, §3.5).

Net worth is "observed" only when both inventory and unspent souls are known (sum of held item costs plus souls). Sold items make this a lower bound.

**Map state is separate from power phase.** `PhaseRead.in_lane` is true until 14:00 or the first Walker. An early 4.8k moves the power phase to `mid` but does not switch off the lane rules (boxes, camps, bridge buff, distance-based urn advice). The first version tied them together and silenced the 8:00 camps for a player who spiked at 7:30; the simulation caught it.

`late_spike` is set when the main category is known to be under 4,800 after 12:00.

---

## 4. Briefing: how each section is derived

### 4.1 Lane plan

**Lead lines** (`data`). One per enemy laner: the duo lead at 3:00, 9:00 and 15:00 with n, the lane scope and the SE. When the lead differs from your hero's usual lane by at least 2 SE at 9:00, the difference is shown ("+532 vs your usual lane").

**Aggression windows** (`data`, confidence `M`). The lead is 0 at 0:00. The change of the lead between two samples is how much more your duo earned than theirs in that interval.
- An interval is `press` when the change is positive, at least 40 souls and at least 2 SE; `respect` when it is negative by the same margins; otherwise it is not mentioned.
- SE of a change = `sqrt(se_b² − se_a²)`. The spread of the lead across matches grows 0.75k → 1.5k → 2.4k → 3.4k → 4.4k souls over the five samples, which is what a sum of increments looks like, so the variance of one increment is the growth in variance. It is floored at half the later sample's SE.
- The verdict (`winning`, `losing`, `even`) needs the lead at 9:00 to be at least 150 souls and 2 SE. 150 souls is about two thirds of one wave for one player.
- **Split lanes.** If one laner is clearly ahead of you and the other is not, the verdict is `split` and the advice is to trade into the weaker one. Seven vs Haze + Wraith is the example: the averaged lead is near zero, which hides that Haze alone costs 260 souls by 9:00.

This is confidence `M`, not `H`, for three reasons: soul lead is a proxy for strength; the curve is for duos containing the hero, so your partner is averaged out; and all ranks are pooled.

**Kills** (`data`). Duo deaths and kills by 9:00 against this enemy versus your hero's usual lane. Reported only when the difference is at least 0.2 (the API rounds to 0.1) and 2 SE.

**Wave, orbs and boxes** (`data`, `H`). From §2.1.

**Camps** (`data`, `M`). Nearest small, medium, large and Sinner's site within 4,200 units of your lane position on your side or contested, with walking time and the per-creature bounty from the game files (43 / 71 / 189, Sinner's 155, +1.08% per minute). The number of creatures per camp is not in the data, so no per-camp total is claimed in the briefing.

**Bridge buff** (`data`, `M`). Shown when a spawner is within about 25 s on foot. The 5:00 buff is 160 s of +12% fire rate and +35% ammo, or +15 spirit and +12% cooldown reduction, or +200 HP (game files; values scale from minute 5 to 40).

Fallbacks: without curves, the section shows `intel.Intel` lane win rates if present, then one generic `L` line.

### 4.2 Spike plan

- **Category.** From the BuildPlan (`primary`), else TeamIntel (`main_category`), else the research fallback table (share of first-4,800 crossings per hero). Vitality is never proposed as a rush (B §3.1: about 0.5 souls of stats per soul against 1.75 and 0.95).
- **Value of the step** (`H`). Exact from `cost_bonuses`: weapon +18% → +46%, spirit +19 → +38 SP. Priced at the research exchange rates (100 souls per weapon point, 80 per spirit point): about 2,800 and 1,520 souls of stats for 1,600 spent.
- **Target time** (`H`). Fast path medians (B §3.3): weapon 9:24 at 7.1k net worth, spirit 8:54 at 6.4k. Also shown: high-rank and low-rank medians, the all-in floor (the time the average income curve reaches 5,400 net worth, about 8:09), and the 12:00 late flag.
- **Buy order.** The BuildPlan's steps when present; otherwise the research rule (two T2 plus two component T1).
- **Cluster** (`H`). Ultimate at 3.8k net worth, first T3 ability around 10:54, 4.8k at 6.6–9.3k net worth.
- **Size of the effect** (`M`). The line that says rushing is worth +0–2 pp, and that spending at all is what matters, is always included (B §3.4). The layer must not oversell its own advice.

### 4.3 Threats and counters

With a `TeamIntel`:
- win rate against each enemy, worst first, with the shrunk difference to your usual;
- its counters: `boosted` (data-confirmed for your hero) is `H data`; a research proposal is `M research`; a mechanics rule is `L rule`;
- reactions to known enemy items.

Without one, the research table (B §4.2) is used directly:
- an item is named only if it passes the research gate (lift ≥ 1 pp and z ≥ 3);
- otherwise the line says "no item passes the evidence gate" and shows the best guess with its SE;
- **conflicts are flagged.** An item recommended against one enemy but on another enemy's avoid list gets "(but weak vs X)". Metal Skin against Haze with Wraith on the same team is the standard case.

These lifts are pooled over all heroes in a 1.8-day window. The line says so.

Always included: the enemy 4.8k windows by archetype (B §3.5, ±2 min) and the anti-heal baseline rule (one per team, delivered by your damage type).

### 4.4 Objective plan

- **Your spike against the first Urn** (`M`). Your window opens at the fast-path minute for your category, or the archetype window when there is no fast path. If it opens before 10:30 the plan is "be shopped by 9:30 and bring the spike"; otherwise "join Urn 1 only with numbers, force Urn 2 or the Rift".
- **Distance to the Urn** (`M rule`). Straight-line distance from your lane position to the named lane's river crossing, ×1.3, at 7 m/s. York to Urn York is about 7 s, Broadway about 37 s, Greenwich about 70 s. More than 55 s is "too far: shove your wave and hit the Guardian while they rotate".
- **Bridge buff on the way** (`M rule`). When a buff spawner lies between your lane and the urn side, the 10:00 buff is on your path.
- **Enemy spikes** (`M`). Enemies whose archetype window opens at least 1 min before yours are listed as "spike before you"; at least 1 min after as "you spike first". Ties, and enemies of your own archetype (the same table row), are not reported because the table is ±2 min.
- **Mid Boss, Rift, structures.** Schedules from `rules.py`; Guardian 1,375 and Walker 3,675 souls from the game files; the Walker's flex slot from B §2.4. The advice on when to take them is heuristic.

### 4.5 Don't

Only traps the research measured: the consolidated avoid list for this enemy team, TeamIntel vetoes, wave-for-boxes, dead-end T1s, selling below a threshold, rushing Vitality, sitting on souls, and choosing items by raw win rate.

---

## 5. Live moves: rules and values

Every rule turns a state into at most one candidate with a **score in souls-equivalent**. Scores are for ranking only.

| Rule | Line (example) | Fires when | Score | Basis |
|---|---|---|---|---|
| `buy` (completes a threshold) | `Buy Burst Fire now — weapon 4.8k spike (+28%)` | souls ≤ 45 s old cover plan steps that reach the threshold | bonus step × exchange rate + 25% of the price (2,800 + 400 for the weapon step) | exact arithmetic, research rates |
| `buy` (a step) | `Buy Rapid Rounds — 2,400 left to weapon 4.8k` | a plan step is affordable | value of any lower threshold crossed + 25% of the price; ×1.5 when a contested objective is within 75 s | same |
| `hold` | `Hold souls: 300 more completes weapon 4.8k` | nothing affordable and ≤ 500 souls short | 200 | heuristic |
| `spiked` | `Weapon 4.8k online — force a fight or objective` | inventory seen below, then at or above 4,800; for 2 min | 500 | B §3.2 cue, heuristic value |
| `spike_check` | `Shop check: weapon at 4.8k yet? (+28%)` | **no** souls and **no** inventory known; one minute at the fast-path time | 300 | prior, `L` |
| `urn` | `Rotate to Urn York — spawns 10:00` | urn within max(30, walk + 20) s, capped at 50 | (350 + 0.3 × 5 × 350) × 0.5 = 438 | income table + heuristics |
| `urn_far` | `Urn York is far — shove wave, hit Guardian` | in lane, more than 55 s away | 120 | heuristic, `L` |
| `mid` | `Mid Boss back 17:20 — group mid` | you marked the kill; respawn within 45 s; not while laning | 600 (mid), 900 (late) | heuristic rank |
| `rift` | `Rift opens 15:15 — contest it together` | you pressed "announced"; within 25 s | 300 | heuristic, `L` |
| `bridge` | `Bridge buff 5:00 — grab it after this wave` | in lane, spawner within 25 s walk, 20 s before the spawn | 250 | game data + heuristic value |
| `camp` | `Large camp up 8:00 — clear when wave is shoved` / `Clear Medium camp X between waves` | first spawn near your lane, or a camp you marked respawns | per-creature bounty × 3 (assumed) × growth | game data, count assumed |
| `boxes` | `Box trip after this wave (~64 souls, 18 s)` | in lane and the route has a trip; once per 3-minute cycle | the trip's value from the route planner | income table |

Design choices worth defending:
- **Lines state absolute clock times ("spawns 10:00"), never countdowns.** A countdown changes every second, which would defeat the stability rules and duplicate the timer rows.
- **A spike-completing purchase outranks everything.** It takes seconds and makes you stronger for whatever comes next. A plain purchase ranks below an urn rotation unless the urn is close, in which case it is boosted and reworded ("Buy X before Urn York (10:00)").
- **Camp first spawns are worded conditionally.** The income table shows camps are marginal before 6 min, so the line says "when wave is shoved". It never tells you to leave a wave.
- **Trooper waves.** Waves spawn every 30 s, but the time they meet in lane is not in the data, so no rule claims "N seconds to the next wave". Lines say "after this wave" or "between waves".
- **Inventory beats the plan.** If `owned` is given, investment is recomputed from it and plan steps you already hold are dropped. A plan that buildplan labelled `PRIOR inventory` is ignored for buy lines when no inventory is supplied.

---

## 6. Selection and stability

### 6.1 Selection
Candidates are sorted by score (ties by key). Priority is derived from the score: ≥ 1,000 is 1 (act now), ≥ 250 is 2 (soon), else 3 (filler). Candidates under 40 are dropped.

### 6.2 Stability rules (all in `STRATEGY_POLICY["move"]`)

| Mechanism | Value | Purpose |
|---|---|---|
| minimum display | 6 s | a shorter line cannot be read in peripheral vision |
| switch margin | challenger must score ≥ 1.25× the shown line | hysteresis between near-equal lines |
| pre-emption | only a priority-1 line scoring ≥ 1.5× may cut the minimum display | urgent lines are not delayed |
| exit grace | 2 s | soul-OCR jitter around a price does not blink the line |
| maximum display | 20 s (buy 30 s, rotate 35 s) | a line that stays becomes wallpaper |
| re-show cooldown | buy 60 s, hold 180 s, others 600 s | no nagging |
| maximum shows per event | 1 (buy 3, hold 2) | an ignored buy line goes quiet for good |
| quiet gap | 4 s between different lines (priority 1 exempt) | the eye gets a break |
| rate cap | 4 new lines per minute (priority 1 exempt) | hard budget |
| reset | clock jumps back by more than 120 s | new match |

The same `Move` object is returned while the line is unchanged, so the renderer can skip re-rendering by identity.

### 6.3 Determinism
The only clock is `state.match_time`. There is no randomness, no wall time and no I/O in `next_move` or `briefing`. Two strategists fed the same states return identical sequences (tested over 1,500 ticks on the real timer engine).

### 6.4 Measured budget
Simulated 45-minute matches on the real engine (`FullMatchTests`), ticking once per second:

| Scenario | Lines in 45 min | Line visible |
|---|---|---|
| Haze, Broadway, souls unknown | 26 | 23% |
| Seven, York, souls unknown | 23 | 21% |
| Lady Geist, Greenwich, souls and inventory known | 28 | 26% |
| Haze, York, souls and inventory known | 26 | 25% |

About 8 of those lines are urn rotations (one per 5 minutes). These lines are silent text; the chime-and-voice budget in `rules.py` is unchanged.

---

## 7. Worked examples (real data, 2026-11-28)

**Haze, Broadway, Hidden King, vs Abrams + Lady Geist.**
- Lane: winning. Lead against Lady Geist +230 at 3:00 and +710 at 9:00 (+532 over Haze's usual Broadway lane); against Abrams +70 and +120, which is Haze's usual lane. Press Lady Geist the whole lane; press Abrams 0:00–3:00 and after 12:00.
- Spike: weapon 4.8k by about 9:24 at 7.1k net worth.
- Objectives: Urn York is about 37 s away, so shove the 9:00 wave, leave by 9:12 and take the bridge buff on the way.
- Counters: Rebuttal against Abrams (+2.0 ± 0.4 pp). Nothing passes the gate against Lady Geist.

**Seven, York, Archmother, vs Haze + Wraith.**
- Lane: split. Haze out-earns you throughout (−95 at 3:00, −260 at 9:00, −428 at 15:00); Wraith does not (+139 at 9:00). Give Haze space and trade into Wraith, mainly 6:00–9:00.
- Spike: Seven has no dominant category; the typical window is 11–15 min, after the first Urn. Urn York is 7 s away, so be there, but do not force the fight.
- Counters: Metal Skin against Haze (+3.9 ± 0.4 pp) is flagged "but weak vs Wraith" (−2.3 pp). Capacitor against Wraith.

---

## 8. Data-backed versus heuristic

| Element | Status |
|---|---|
| Investment thresholds, bonus sizes, prices, structure bounties, camp and buff numbers | exact (game files, build 6882) |
| Timer schedules | `rules.py`; Mid Boss escalation and Rift windows are still unverified there |
| Income mix, wave value, orb share, box and camp rates | measured (§2.1), all ranks, 2 days of the current patch |
| Lane leads | measured (§2.2); windows are an inference from them |
| Spike timing percentiles, fast paths, archetype windows, counter lifts | research (B §3, §4) |
| Souls-per-stat exchange rates | research heuristic (B §3.1) |
| Urn value per player (350) | inference from the income table |
| Team weight 0.3, contest probability 0.5 | heuristic |
| Mid Boss, Rift, bridge buff, spiked, hold, spike-check scores | heuristic rank only |
| Walking detour ×1.3, 7 m/s, "far" at 55 s | heuristic; ziplines are ignored |
| Creatures per camp (3) | assumed; not in the data |
| All display and stability constants | design choice (attention budget) |

---

## 9. Known limits

1. **Soul lead is not power.** A hero can out-earn a lane and still lose the 2v2 at a given minute. The windows say when your duo historically pulled ahead in souls, which is correlated with strength but is not a kill-threat model. The kills and deaths lines are the only direct read, and they are coarse (0.1 resolution).
2. **Duo curves average your partner out.** `ally_laner` is accepted in the context but not used. The exact duo-versus-duo row exists in the API but has tens of matchups, not thousands.
3. **All ranks pooled.** Badge-filtered lane curves were not pulled. High-rank lanes may differ (B §5.2 item 6 reports r = 0.58 between rank bands for item lifts).
4. **Two days of patch data.** Every measured number here should be refreshed with the next patch. The patch boundary is one policy value (`lane.min_unix_timestamp`); the income table and the embedded economy copy are static and need a re-pull.
5. **No per-hero ability model.** Ability scaling, cooldowns and matchup mechanics are not modelled. Power curves come only from aggregate outcomes.
6. **Objective values are ranks, not measurements.** Mid Boss, Rift and bridge buff scores are ordering judgements. The Unstable Rift's reward is not in the research at all, so it is ranked below the Urn and marked `L`.
7. **Position is unknown.** Distance-based advice assumes you are standing in your lane, and only while `in_lane`. After 14:00 the urn line uses a fixed 40 s lead for everyone.
8. **Wave phase is unknown.** No rule knows when the next wave arrives at your position.
9. **Buying needs a shop.** The layer does not know where you are relative to one. A buy line means "next time you pass the shop".
10. **Research unknowns carry over.** Cross-category upgrades, whether an upgrade counts its full price, and whether weapon investment adds to item weapon damage (B §8) affect the buy rule's arithmetic exactly as they affect the planner's. When the BuildPlan lists an unresolved mechanic, the briefing repeats it.
11. **Seven's category.** The research fallback table lists Seven as mixed while B §3.5 lists Seven among spirit heroes for timing. The layer uses mixed for the rush category and spirit (11–15 min) for timing.
12. **The spike cue is a prior.** "Force a fight or objective" after 4.8k follows B §3.2, but B §3.4 measured only +0–2 pp for reaching it early. It is a cue, not a promise.

## 10. What to check in real matches

- Does the 9:00 lead sign match how the lane felt? Record a few lanes against the briefing verdict.
- Walking times: York to Urn York (7 s), Broadway to Urn York (37 s), Greenwich (70 s). If ziplines make "far" reachable, lower `walk_detour` or raise `far_travel_s`.
- Creatures per camp, to replace the assumed 3.
- Whether the Rift line is worth showing at all once its reward is known.
- Whether 23–28 lines per match feels quiet enough. `max_display_s` and the box rule are the first things to cut.

---

## 11. Integration notes

```python
from deadlock_timers import strategy
st = strategy.Strategist(gamedata, facts=buildplan.load_facts(gamedata), log=failure_log)

# pre-match, background thread (network, cached by intel.Api):
curves = strategy.fetch_lane_curves(api, hero_id, enemy_laner_ids, names=hero_names)
b = st.briefing(strategy.MatchContext(hero, team, lane, ally, enemy_laners, enemy_team,
                                      team_intel, intel, build_plan, curves))
b.to_dict()      # control center (sections, lines with confidence / basis / source)
b.headline       # optional single card line, <= 60 chars

# every tick, UI thread (pure):
m = st.next_move(strategy.LiveState(match_time=now, souls=souls, souls_at=read_at, owned=items,
                                    plan=build_plan, upcoming=engine.upcoming(now), lane=lane, team=team,
                                    hero=hero, walkers=walkers, box_trip=trip))
# m is None most of the time; otherwise m.text, m.priority (1-3), m.reason, m.confidence, m.basis
```

- **Contexts and states are duck-typed.** Dicts work. Unknown fields are `None`. BuildPlan, TeamIntel and Intel are read with `getattr`, so both the old and the revised shapes are accepted.
- **`box_trip`.** Build it from the route tracker: `{"value": sum(s.value for s in trip), "eta_s": plan.eta_s(trip)}` for `tracker.current_trip(now)`; pass `None` when the trip is empty.
- **`souls` and `owned`.** Raw values or `buildplan.Obs`. Pass `owned=None` when the inventory is unknown; an empty list means "holds nothing".
- **Reset.** Call `st.reset()` on a new match. A clock jump back by more than 120 s also resets.
- **Threads.** `next_move` mutates the strategist and belongs on one thread. `briefing` does not touch live state and may run on another.
- **Installed copy.** `research/builds_facts.json` is outside the package, so the installed app does not have it. The strategist then uses the research subset inside `buildplan.load_facts()` if `gamedata["build_facts"]` has schema 2, and otherwise the economy numbers embedded in `STRATEGY_POLICY` (no counter table; the briefing says so in `notes`).
- **Failures.** A crashing rule or section writes one `strategy` row to the failure log and the rest keeps working.
- **Extending.** A new live rule is one function plus an entry in `MOVE_RULES` and `RATIONALE`. A new policy number needs a `WHY` entry. Tests fail otherwise.
