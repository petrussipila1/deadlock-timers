# Deadlock build research: reference for the build planner

Version `research-2026-11-29`. Game build 6882 (installed 2026-11-27). Written 2026-11-28 from 6 independent research lenses, cross-checked against `data/raw/*.json`.
Machine-readable companion: `research/builds_facts.json`, generated from the raw data by script so the numbers match the data exactly.

**Source ranking:** game data (GD) > API numbers (API, api.deadlock-api.com, queried 2026-11-28) > official patch notes (PN) > wiki (W) > guides (G).
**Confidence:** H = re-derived from game data or confirmed by two or more independent sources. M = one solid source, or an inference. L = suggestive only.
**Stale flag:** anything dated before 2026-09-29 ("City Never Sleeps", CNS) is marked **[pre-CNS]**.

**API sample windows:**
- Most post-patch analysis uses about 1.5 to 2 days of data, from 2026-11-26 17:21 UTC or from 2026-11-27 00:00 UTC.
- The 11-27 hero patch (Apollo and Baba) landed in the middle of that window.

---

## 1. Two layers: exact vs estimated (design constraint)

Only the shop arithmetic is exact: prices, components, investment, levels, slots. How much an item is worth in a given match can only be estimated statistically. The overlay also cannot read match state (souls, inventory, enemy items), because Deadlock has no game-state API (PLAN.md §4).

The planner should therefore have two layers:
- **EXACT:** unit-tested against `data/raw`.
- **ESTIMATE:** always shows n, a confidence interval and the patch window. Never format an estimate like an exact number.

(H, all lenses agree.)

---

## 2. Economy mechanics (exact)

### 2.1 Investment (category) bonuses (GD, H)

`assets_heroes.json cost_bonuses` is identical for all 44 selectable heroes (I re-checked: 1 distinct table). The values are **cumulative**: you get the bonus of the highest threshold reached.

| Souls held in category | 800 | 1600 | 2400 | 3200 | **4800** | 6400 | 8000 | 11200 | 16000 | 22400 | **28800** |
|---|---|---|---|---|---|---|---|---|---|---|---|
| Weapon (% Weapon Damage) | 9 | 12 | 15 | 18 | **46** | 54 | 62 | 74 | 86 | 100 | 115 |
| Vitality (% **base** max HP) | 9 | 12 | 15 | 20 | **38** | 42 | 46 | 50 | 54 | 60 | 66 |
| Spirit (flat Spirit Power) | 7 | 11 | 15 | 19 | **38** | 45 | 52 | 59 | 66 | 75 | **100** |

What each bonus applies to:
- **Weapon:** % weapon damage. It is assumed to add to item Weapon Damage % (the wiki formula implies this but does not state it; **unresolved**). It does not scale flat-damage items such as Headhunter or Headshot Booster (M).
- **Vitality:** % of BASE HP, where base HP = `starting_stats.max_health` + boons × HP per boon (W Max_Health: `(Base + boons·HP/boon)·(1+Vit%) + bonus HP`). This was reverted to "% base hp" in **PN 03-21-2026** [pre-CNS, consistent with the data]. One lens dated this note 03-06; `patches.json` shows 03-21. Because base HP grows with boons, a vitality % is worth more later in the game.
- **Spirit:** flat SP. Its real value is SP × each ability's spirit scaling, which is hero-specific and not computed here.
- **Ignore `percent_on_graph`.** It is UI segment width only (7,7,8,8,9,9,10,10,10,11,11, which sums to 100).

**The 3200→4800 step is the largest in every category:** Weapon +28 points, Spirit +19 SP, Vitality +18 points, each for 1600 souls. Spirit has a second jump at 22.4k→28.8k (+25 SP). The cap is 28.8k.

Table history:
- 04-30-2026: rescale.
- 05-22-2026: the 6.4k line was added.
- No change since then, through 11-27 (PN + `patches.json`, H).

**Counting rule (M):** investment = the sum of the costs of the items currently **held** in that category. Selling an item removes its cost (W Items/Investments, SteamDB 2026-11-11).
- **Unresolved:** whether an upgraded item counts its full parent price (held-item model, which the wiki implies) or only the souls paid. Most likely it counts the full price.
- **Unresolved:** the 5 cross-category component edges (see 2.3).

### 2.2 Tiers and prices (GD, H)
- `item_price_per_tier = [0, 800, 1600, 3200, 6400, 9999]`. `purchase_bonuses` is empty for every hero, so there are no discounts except component deduction.
- Normal mode has **156 items**: `type=='upgrade' && shopable && disabled is not True && item_tier<=4`. Of these, 44 are actives.
  - By tier: T1 23 / T2 43 / T3 46 / T4 44.
  - Weapon 7/16/19/11, Vitality 8/15/14/17, Spirit 8/12/13/16.
  - `shopable` alone is NOT a valid filter.
- **T5 (9999 souls) = 17 Legendaries, Street Brawl and sandbox only.** They had 0 normal-mode purchases after the patch (API). 3 more T5 items are unshopable (Apex Combat, Aerial Supremacy, Timeless Emblem).
- **Corrupted items are not part of normal mode.** The Broker was added 09-29 and removed from standard and ranked on 2026-10-02 (W). `item_corruption_price_per_tier` is all 0. Ignore the `corrupted_info` and `upgrades` fields; they are the Street Brawl variants (H).

### 2.3 Components (GD, H)

Rule: marginal cost = parent cost − cost of the held component. The component is consumed and its slot freed, with zero soul loss. Match data shows the component as "sold" in the same second the parent is bought (API metadata, H).

What the data contains:
- **63 component edges into 61 normal-mode parents.** The lenses reported 62 or 64; 64 includes the 3 unshopable T5 items.
- Items with two possible components: Sharpshooter (Long Range or High-Velocity Rounds) and Leech (Bullet Lifesteal or Spirit Lifesteal).
- Chain depth is up to 3 (for example Compress Cooldown → Superior Cooldown → Transcendent Cooldown).
- **5 cross-category edges:**
  - Kinetic Dash (W) ← Extra Stamina (V)
  - Shadow Weave (W) ← Sprint Boots (V)
  - Spiritual Overflow (W) ← Spirit Lifesteal (V)
  - Ballistic Enchantment (W) ← Mystic Expansion (S)
  - Arcane Surge (S) ← Extra Stamina (V)

  Under the held-item model, the component's cost leaves its old category. **Unverified; needs a sandbox check.**

Model a build as a path through this upgrade DAG, not as a set of items.

### 2.4 Slots and actives (M)
- **9 universal slots**, plus **3 flex slots** that unlock one per enemy Walker destroyed. Maximum 12 slots and **4 active items**.
- Source: PN 11-21-2025 (the stale date is noted, but no later change appears in any announcement through 11-27-2026), W Flex_Slots, SteamDB 2026-11-11.
- `item_slot_info.max_purchases_for_tier=[6,6,6]` is in the data but its meaning is unknown; ignore it (unresolved).
- The planner must fit everything into 9 slots until the user marks Walkers down.

### 2.5 Selling (M)
- Refund is **50%**, or **100% if you sell before leaving the shop area** where you bought the item. The item's investment is removed (W, SteamDB). No 2026 patch note changed this.
- **Resolved disagreement:**

  | Source | T1 "sold" |
  |---|---|
  | Infernus `item-stats` (skeptic lens) | 81% |
  | High-rank match timelines (spike lens) | 70% upgraded, 17% kept, **13% truly sold** |

  The API `sold` flag counts component consumption. So: component T1s are 93–97% upgraded, while dead-end T1s are sold 65–90% of the time (Restorative Shot 65%, Extra Regen 68%, Golden Goose Egg 90%). Souls lost to selling per player: median 400, p90 2000 (API, M).
- Effective cost of a temporary item ≈ 0.5 × price, plus the investment it takes with it when sold. Warn on any sell that crosses a threshold downward ("sell X: −400, weapon 46→18").

### 2.6 Levels, boons, ability points (GD, H)

**Resolved disagreement:**
- Some lenses said the unlocks come at 0/500/1400/3200 souls.
- Others said 600/1100/2000/3800.
- Both are right in different units. `level_info.required_gold` is counted *above the 600 starting souls*, so the **net-worth threshold = required_gold + 600**. This was verified on 4,706 of 4,800 high-rank players.
- So "the wiki's 3.8k ult is stale" is **wrong**: the ultimate becomes possible at 3,800 net worth.

The schedule:
- 36 levels = 35 boons.
- Unlocks at NW 600 / 1100 / 2000 / 3800 (levels 1/3/5/8).
- 32 ability points come from the other levels. They cost 1/2/5 per ability tier (W), so 32 points max out all four abilities exactly at **49,200 NW**.
- Selected net-worth thresholds: L2 800, L4 1.5k, L6 2.6k, L10 5.2k, L13 7.4k, L20 13.4k, L25 19.5k, L30 30.0k, L36 49.2k. The full table is in the JSON.
- Level depends on souls **earned**, so **items and abilities never compete for souls**. Ability points still create a *value* effect: a spirit item is worth more once a high-scaling ability is at T3.
- Since CNS 2026-09-29, ability points can be refunded by right-clicking within 10 s if the ability has not been cast.

Boon stats (`standard_level_up_upgrades`, hero-specific):
- Spirit power: +1.1 SP per boon for most heroes; Haze 0.5, Mo & Krill 0.6, Grey Talon 1.6.
- Health: +29 (Mina) to +68 (Mo & Krill) HP per boon.
- PN 11-26 cut base HP by 8% and moved it into boons. It also raised bullet growth per boon by 5%, except for Haze, Holliday, Venator, Vindicta, Warden and Wraith.

The stat model must add boon stats as a function of net worth before applying investment bonuses.

### 2.7 Income clock (API, H)

Average net worth (normal mode, since 11-26, about 3.3M samples):

| min | 3 | 6 | 9 | 12 | 20 | 30 | 40 |
|---|---|---|---|---|---|---|---|
| NW (all) | 1.8k | 3.6k | 6.1k | 8.9k | 17.7k | 31.0k | 45.5k |
| NW (Oracle+, badge ≥81) | 1.85k | 3.89k | 6.69k | 9.89k | 19.5k | 33.4k | 47.7k |

- SD is about 14% of the mean.
- High-rank players lead low-rank players by +8% at 6 min and +12% at 12 min.
- Values past 40 min are survivorship-biased.
- Lane income (including orbs) is about 55% of net worth at 12 min.
- An item is affordable when its cumulative cost ≤ NW(t), because the starting souls are spendable.
- Use net-worth targets rather than clock times; comeback mechanics shift the clock.

Individual soul-source values are in the economy lens. Use them only for what-if comparisons, not for timing.

---

## 3. Power spikes (quantified)

### 3.1 Value of the 4.8k step

The investment bonus is priced with the cheapest pure-stat items as exchange rates (M, heuristic; kept as tunable POLICY values):
- 100 souls per 1% WD (Extended Magazine or HV Rounds: 8% for 800)
- 80 souls per SP (Extra Spirit: 10 SP)
- 3.8 souls per HP (Extra Health: 210 HP)

| Step | Weapon | Spirit | Vitality |
|---|---|---|---|
| 0→800 | 1.13 | 0.70 | — |
| 800→3200 (per 800) | 0.38 | 0.40 | — |
| **3200→4800** | **1.75** | **0.95** | **~0.52** (+151/219/301 HP for min/median/max hero at ~7.8k NW) |
| 4800→8000 | 0.50 | 0.35 | ~0.15 |
| 22.4k→28.8k | ~0.23 | **0.31** | — |

Values are free bonus in souls-equivalent per soul spent.

A purchase that *completes* 4800 carries free value of about **+2800 souls-eq (Weapon), +1520 (Spirit), +830 (Vitality, median hero)**.

In-fight effect of the weapon step: weapon multiplier 1.18→1.46, which is **+23.7% gun DPS** with no other WD, or +20.9% with 16% WD from items. This assumes additive stacking.

### 3.2 When it happens (API metadata, 1,200 matches / ~14.3k player-games since 11-27, H)

First 4800 in any category, in minutes:

| Rank band | p10 | p25 | p50 | p75 | p90 |
|---|---|---|---|---|---|
| High (badge 90+) | 7.8 | 8.8 | **10.1** | 11.6 | 13.3 |
| Mid (badge 50–76) | — | — | 10.9 | — | — |
| Low (badge 0–46) | 8.6 | 9.9 | **11.7** | 13.6 | 15.4 |

- Net worth at the first 4800 (High): p25 / p50 / p75 = 6.6k / **7.8k** / 9.3k.
- The 3200→4800 gap is short: median 1.4 min.
- First T3 ability: High median 10.9 min.
- So **the first power-spike cluster is 6.6k–8k NW**: 8 ability points (a T3 becomes possible), the ult, and 4.8k in one category. Surface it as a fight or objective cue.
- Median time to 4800 by category (High): Weapon 11.8 min (74% ever reach it), Spirit 13.3 min (90%), Vitality 15.4 min (97%).

### 3.3 Fastest paths (API, M)

| Category, path | Median time | NW at crossing |
|---|---|---|
| Spirit (2,2,1,1) | 8.9 min | 6.4k |
| Spirit (3,2) | 10.7 min | 8.3k |
| Weapon (2,2,1,1) | 9.4 min | 7.1k |
| Weapon (3,2) | 9.7 min | 7.7k |

- Paths of tiers summing to 4800 are listed most cheap-piece first.
- 6×T1 essentially never happens (0 of ~14k crossings).
- Win-rate differences between paths are noise (±2 to 2.5 pp SE). The one exception is suggestive only: weapon (2,2,1,1) vs (3,2), +5.6 pp at about 2 SE.

### 3.4 Does rushing 4.8k win games? (API, M)

Matched on net worth, reaching 4800 vs not:
- Overall: +0 to +2 pp.
- Spirit heroes with spirit 4800 by 9 min: **+7.6 pp** (SE 2.1, n=3,153).
- Gun heroes: +1.3 pp.

What clearly matters is spending at all: holding at least 3200 in a category at 12 min, at the same NW, is +6.7 pp in High. Don't promise players a win-rate gain from the rush.

### 3.5 Archetype spike timing (API Oracle+, M; per-hero minutes ±2)

| Archetype | Heroes | 4.8k step | First T4 |
|---|---|---|---|
| Gun | Haze, Warden | ~8–12 min (Warden ~8–9) | 20–22 min (Capacitor, Mercurial Magnum) |
| Spirit | Lash, Geist, Seven | ~11–15 min | 20–26 min (Tankbuster at 17–20 min) |
| Hybrid/bruiser | Shiv, Drifter, Bebop | ~14–16 min | 25–29 min |

- Hybrid and bruiser power comes from mid-tier actives such as Spirit Snatch, Stalker and Decay.
- Vitality is part of every build (9–13k by 30 min) rather than an archetype of its own.
- Warden pivots from gun to spirit after about 18 min, so the planner should set the archetype **per phase**, not one label per hero.

Each hero's main (rush) category: see `hero_main_category_fallback` in the JSON (M). Prefer live data when available.

---

## 4. Counter-itemization

### 4.1 Effect taxonomy (GD properties and tooltips, H)

The full `{tag: [items]}` map is in the JSON (`effect_taxonomy.tags`, names validated against the data). Key facts:

**Anti-heal:**

| Item | Tier | Healing reduction | Notes |
|---|---|---|---|
| Healbane | T2 | −35% | from spirit damage |
| Toxic Bullets | T3 | −40% | |
| Decay | T3 | −55% | active |
| Spirit Burn | T4 | −70% | debuff 7 s since 11-26 |
| Crippling Headshot | T4 | −40% | also −16% bullet and spirit resist |
| Inhibitor | T4 | −40% | also −30% outgoing damage |

- Halloween 10-30 buffs: Toxic 35→40%, Crippling 35→40%, Decay 50→55%.
- Stacking: reductions **multiply** (two 40% sources = 64%, not 80%). The same source does not stack, except Healbane, which stacks with diminishing returns (11-04 made it 20% more diminishing) (W Healing_reduction, undated, M).
- Leech reduces anti-heal applied to its owner.

**Resists:**
- Bullet: Bullet Resilience 35% is the largest passive.
- Spirit: Spirit Resilience 30%; Scourge and Fury Trance 40%, both conditional.

**CC and cleanse:**
- Stun: Knockdown, Crushing Fists, Lightning Scroll, Arctic Blast.
- Silence: Silence Wave, Silencer, Focus Lens, Cursed Relic.
- Cleanse and immunity:
  - Dispel Magic: cooldown 45→52 s (11-26).
  - Cheat Death: cooldown 90→105 s (11-26).
  - Indomitable: auto-cleanse; blocks Baba's pigeon since 11-26.
  - Unstoppable.
  - Divine Barrier: cooldown 55 s.
- Since 11-26, taking a rejuv crystal also dispels non-ultimate debuffs.

**Information:**
- **Reveal:** Stalker is the only item that reveals.
- **No item reduces crit or headshot damage.** Never output "buy anti-crit".

**11-26 system changes (PN, H):**
- Damage amps and penalties (Inhibitor, Rebuttal, Cheat Death, Curse…) apply to all weapon, melee and spirit damage, including flat item damage, and stack with **diminishing returns**.
- Silencer and Afterburn spirit-damage reductions stack with diminishing returns.
- Any linear-additive damage model is wrong after 11-26.

### 4.2 Measured per-enemy counters

Method:
- Tier-normalised difference-in-differences (diff-in-diff) on API `item-stats`, 2026-11-27 to 11-28 18:45 UTC, 49.8M purchase rows.
- `lift = [WR(i|E) − WR(tier|E)] − [WR(i) − WR(tier)]`.
- The null is centred (mean −0.007 pp; 6.4% of cells have z>2). The SE is naive and optimistic.

| Enemy | Recommend (lift pp ± SE, scope) | Avoid (data negative) | Conf |
|---|---|---|---|
| **Haze** | **Metal Skin +3.85±0.39 lane (n=16.4k), +3.60 any**; Phantom Strike +1.55, Majestic Leap +1.53, Mystic Slow +1.35, Suppressor +0.93 | Decay −1.66; anti-heal in general; Plated Armor ~0 | H |
| **Infernus** | **Plated Armor +1.85±0.47 lane** (blocks Afterburn buildup, which is applied by bullets); Rusted Barrel +1.54, Counterspell +1.34, Slowing Bullets +1.31, Knockdown +1.08 | Dispel Magic −0.37 (bought 1.38×), Debuff Reducer | H |
| Seven | Dispel Magic +1.17±0.33 lane (n=23k), Counterspell +1.07, Knockdown +0.84, Bullet Resilience +1.51, Cheat Death +1.67 | Healbane −0.59; Spirit Resilience ~+0.2 | M |
| Lady Geist | Inhibitor +1.56, Cursed Relic +1.67, Spellbreaker +0.91, Debuff Reducer +0.94, Indomitable +0.73 | Metal Skin −1.43; pure anti-heal ~0 | M |
| Warden | Debuff Reducer +1.46, Spellbreaker +1.53, Unstoppable +1.37, Witchmail +1.43, Scourge +1.59, Ethereal Shift +1.46 (any-team only) | — | M |
| Rat King / Graves / Deadman Danny | Metal Skin +2.2 / +2.6 / +2.4; Bullet Resilience; Plated Armor; Armor Piercer +2.3 vs Graves | Ballistic Enchantment −4.0 vs Rat King | M |
| Abrams | **Rebuttal +2.01±0.41 lane**, Decay +1.48, Suppressor +1.31 | Rusted Barrel −2.26, Majestic Leap −2.15, Cursed Relic, Disarming Hex, Knockdown, Debuff Reducer | M |
| Wraith | Capacitor +2.12, Disarming Hex +1.49, Arctic Blast +1.29, Rusted Barrel +1.22 | **Metal Skin −2.32, Inhibitor −2.01, Unstoppable −1.81**, Debuff Reducer, Toxic, Dispel | M |
| Vyper | Spirit Burn +1.00, Arctic Blast +1.75 | Plated Armor, Metal Skin, Disarming Hex, Slowing Hex, Cursed Relic −3.5, Dispel | M |
| Nurse Harrow | Knockdown +1.70, Silencer +1.52 (interrupts) | anti-heal ~0 | M |
| Rem | nothing significant | Spellbreaker −1.48, Inhibitor −1.11 | M |

Cross-cutting conclusions (M):
- **Anti-heal is a team baseline, not a hero-specific counter.** Its lift is about 0 even against healers (Rem, Nurse Harrow, Viscous, Paige). Buy one source per team, delivered through your own damage type: Healbane or Spirit Burn for spirit heroes, Toxic Bullets or Crippling Headshot for gun heroes, Decay for either.
- **Key the counter table on individual enemy heroes, not archetypes.** Pooled archetype lifts are within ±0.3 pp, except Metal Skin vs gun (+0.86) and vs invisibility (+2.77), Knockdown vs spirit casters (+0.52), and Inhibitor vs hard CC (+0.31).
- Reactive community buying is often wrong. Examples: anti-gun items vs Vyper, Dispel vs Infernus, Phantom Strike vs Vindicta (−2.67, bought 1.78×).
- **Guides are about as good as random.** The thebackdash guide (2026-04-22, [pre-CNS]) scored mean +0.03 pp over 186 pairs, and 16 of those pairs are significantly negative now. Use guides as candidate generators only.
- Mechanisms still to verify in game: Seven/Dispel (Static Charge), Graves/Metal Skin, Wraith/Unstoppable.

Low-confidence pairs (in JSON `unresolved`) cover Bebop, Lash, Kelvin, Solomon, Grey Talon, Victor, Mina and Pocket.

### 4.2b Expert counters (kit mechanics, all 44 heroes)

The table above covers 13 heroes and is about two days of data. Some counters do not need statistics: they follow from what a kit does. `research/expert_counters.json` (generated by `tools/expert_counters.py` from `data/raw`, curated table in `deadlock_timers/expertcounters.py`) holds that layer:

- Per hero, threat tags with the ability evidence read from the game files ("Siphon Life: Lifesteal 70%", "Storm Cloud: Channel Duration 7s"), in importance order.
- Per tag, answer items with a reason built from the item's own properties ("active: immune to bullets for 5s"), a priority 1–3, and the main category the item needs (Healbane needs spirit damage, Toxic Bullets needs bullets).
- A few hero-specific cases (Metal Skin outlasts Bullet Dance; Dispel Magic during Static Charge's delay).
- Entries marked `confidence: M` are mechanisms the files cannot confirm (which abilities count as "movement-based", what counts as a bullet "on-hit effect", parrying a pull). The UI labels them "unverified mechanism".
- Threats with no item answer in this build (summons, long-range poke, hex / petrify / lift, CC immunity) are recorded with advice only. No item is invented for them.

How it combines with data (teamintel): an expert pick is a proposal with source `expert`. Per-enemy data wins: if the gate or the avoid list above marks the item harmful against **that** enemy, the pick is dropped and shown with the reason (Metal Skin and Unstoppable vs Wraith, Dispel Magic vs Infernus, Debuff Reducer vs Abrams). Data against it for a *different* enemy becomes a caveat ("data: weak vs Wraith"), not a veto. A positive gate boosts it and the label changes to "data +X pp". The one-anti-heal-per-team rule is unchanged. Ranking: lane opponents ×3, enemies your hero is below average against ×1.5–2, plus 3 points per research lift pp (`TEAM_POLICY.research_pp_weight`).

Regenerate after every patch. Abilities, properties or items that disappeared are listed under `problems`; threat properties the curated table does not cover are listed under `unreviewed`.

---

## 5. Data methodology (for the estimate layer)

### 5.1 What each endpoint means (openapi + live, H)

| Endpoint | Use for | Notes |
|---|---|---|
| `item-flow-stats` | **Primary source for item ranking and timing** | Phases 0–9 / 9–20 / 20–30 / 30+ min. Gives `adjusted_win_rate`, standardised to the phase's net-worth-at-buy distribution, plus edges, `reached_per_column`, and lock/leave-one-out. |
| `item-stats` | Enemy-conditioned queries, buy order, net-worth and time buckets | `hero_id` is deprecated; use `hero_ids`. |
| `item-permutation-stats` | Pair win rates | Has a wealth bias (see 5.2). `item_ids` returned 0 rows, and `item_ids` combined with `comb_size` gives HTTP 400. |
| `hero-build-stats` | Labels only | Covers the guide selected at game start; only demo-processed matches; about 46% of Haze games. |
| `build-item-stats` | Popularity prior only | Counts guides; has no outcome data. |
| `player-performance-curve` | Net-worth clock | |

### 5.2 Biases and guards (H unless noted)

1. **Wealth and survivorship.** Raw win rate measures the buyer's lead.
   - Correlation of buy minute with win rate: +0.42 (Infernus).
   - Pooled by tier: T1 48.9% vs T4 53.8%.
   - Boundless Spirit: 62% when bought at 10–14 min, 47% at 45–49 min.
   - Haze Ricochet: 52.5% bought at 5–10k NW, 66.6% at 50–55k.

   → **Never rank by raw win rate.**
2. **Purchase-count bias.** Winners buy more items, so the purchase-weighted baseline sits +0.6 to 2.2 pp above per-game win rate. → Compare against the purchase-weighted baseline for the same phase and tier.
3. **Positivity failure of `adjusted_win_rate`.** It cannot correct items bought far above the phase's typical wealth (for example a T3 in phase 0). → Flag an item when its `avg_net_worth_at_buy` is ≥1.2× the tier-cell mean.
4. **Reactive purchases.** For example, Metal Skin has a 38.5% raw win rate (bought at about 29.7 min, by players already losing). Situational items go through the counter path only; never drop them because their unconditional lift is negative (M).
5. **Pair double-counting.** Pair win rates fall 0.3–4.7 pp below what adding the two single-item effects predicts. → Compare a pair against other pairs with the same tier mix, or use flow `locked_item_ids` + `leave_one_out`.
6. **Rank mix (M).** Badge filters keep only about 18% of games. Lift correlation between low and high rank is r=0.58. → Shrink toward the all-rank estimate: `(n_b·L_b + k·L_all)/(n_b+k)`, with k≈3000.
7. **Patch mixing.** The API default window starts 2026-10-29 and spans 4 patches. Item `update_time` is NOT a freshness signal. → Use a PATCH_BOUNDARIES registry (current boundary: `1795716000` = 11-26 18:00 UTC, hour-aligned for cache hits). Fall back to the previous patch only through a shrinkage prior. Ranked Season 2 (11-05) recalibrated badges, so don't pool badge-filtered stats across that date.
8. **Popularity ≠ quality.** Since 11-26, the in-game recommended items update dynamically from popular items, which creates a feedback loop with the planner's own suggestions.

### 5.3 Ranking formula (M, tested live; split-half r=0.87)

For each hero, phase c and tier t:

```
B_ct  = Σ n_j·adj_j / Σ n_j                        (shopable items j in cell)
L_i   = logit(adj_i) − logit(B_ct)
s_i²  = DEFF / (n_i·adj_i·(1−adj_i)),  DEFF = 1.15
τ²    = max(0, var(L) − mean(s²))                  (empirical Bayes, items with n≥500)
shrunk = L_i·τ²/(τ²+s_i²);  rank by LCB = shrunk − 1·SD
```

Eligibility: n≥500, pick rate ≥2%, and not wealth-extrapolated.

Enemy adjustment: `Δ_iE = [logit WR(i|E) − logit B_t|E] − [logit WR(i) − logit B_t]`, shrunk, then summed over the 6 enemies. Gate it as rule-first (mechanics registry), and let the data veto or boost only when the LCB is above 0. Counter gates: n≥1000, |z|≥3, |lift|≥1 pp.

Order effects between same-tier items were undetectable (for example Burst Fire↔Surge of Power −0.2±0.46 pp). Plan buy order with the soul-curve simulator plus power spikes, and use flow edges only for "what players usually buy next".

### 5.4 Sample sizes (M)

At p≈0.55 with DEFF 1.15, 80% power:

| Effect to detect | n needed |
|---|---|
| 1 pp | ~22.3k |
| 2 pp | ~5.6k |
| 3 pp | ~2.5k |

- Enemy-conditional and order deltas need about 2× these numbers.
- Display floors: n≥500 to show an item; n≥5k to call a lift "reliable"; at least 3 days of in-patch data before the new patch's numbers replace the previous patch's prior.
- In high-badge slices, an item with n≈120 has a 95% CI of about ±9 pp, so widen the date window before narrowing by rank.

---

## 6. Meta and patch context (as of 2026-11-28)

Official patch notes since 10-01, pulled from the Steam News API (H):

**10-30 Halloween update** (the big item patch, mostly sustain buffs):
- Bullet Lifesteal: WD 6→10%, lifesteal 13→15%.
- Battle Vest: WD 18→22%.
- Bullet Resilience: 30→35%.
- Leech: 28→30%.
- Anti-heal buffs (see 4.1).
- Healbane on-kill heal: 275 → 170 + 3/boon.
- Divine Barrier cooldown: 45→55 s.
- High-Velocity Rounds velocity: 60→45%.
- Mid-Boss bounty: 3000+50/min → 1500+25/min.

**11-04:** Healbane stacking made more diminishing.

**11-05:** Ranked Season 2 started (4 bans, soft reset of about −1 badge).

**11-26:**
- Base HP −8%, moved into boons; bullet growth per boon +5%.
- Amps and penalties: the diminishing-returns rework (4.1).
- Capacitor 43→37, Cheat Death 105 s, Dispel 52 s, Spirit Burn 7 s, Express Shot −10% growth, Sharpshooter falloff 20→18%.
- First-kill bonus 125→175.
- Comeback souls about −5%, redirected to the two poorest teammates.
- Crates 18+2/min and 36+4/min.

All of these were checked against build 6882.

**11-27:** Apollo and Baba changes only (Baba buff after her win rate collapsed to 44.7%).

Hero shifts at Oracle+ since 11-26 (API, M; win rate moves ±5–15 pp within days):
- Warden: pick 19.7→43.8%, win rate 53.3% (56.3% at Phantom 6+).
- Lady Geist: pick 45.8→25.8%.
- Wraith: pick 45.5→27.5%, win rate 45.3%.
- Haze: pick 62.8%, win rate 53.6%.

**Regression test, Haze core (Oracle+, n=5,809, H):**
- Order: Extra Spirit → Rapid Rounds (95%) → Active Reload → Swift Striker (99%) → Battle Vest → Bullet Lifesteal → Fortitude → Tesla Bullets → Surge of Power → Bullet Resist Shredder → Burst Fire.
- Then T4s: Capacitor, Ricochet, Lucky Shot, Silencer.
- This matches Metabot (patch 6860, [pre-11-26]) and the most-used guide (updated 2026-11-07).

Warden, Lash, Shiv, Bebop and Drifter cores are in the meta-patch lens and can serve as further regression fixtures.

No independent guide dated after 11-26 exists yet.

---

## 7. Blind spots and guards

- **Runtime-blind (H):** the overlay cannot see your own souls, inventory or Walker/slot state; enemy items (only via Tab + OCR); fight context; or haunted (unsecured) souls. Treat these as user-supplied or OCR inputs that show their age ("as of 14:20"), and otherwise use priors labelled as priors.
- Per-hero item interactions appear only in patch notes (examples on 11-26: Witchmail on locked-out abilities; Restorative Locket on 7 heroes; Apollo Riposte).
- Assert at startup: 156 normal items, 1 distinct `cost_bonuses` table, and installed build == data build. Refuse to recommend on a mismatch.
- Exclude `game_mode=street_brawl`, T5 and corrupted items from all queries and recommendations.
- Do not query the API during a match. Pre-fetch after each patch and cache by patch_id. Responses are cached for 1 hour per parameter set and charged by compressed MB; 429/503 carry Retry-After; never retry a 504.
- Store every filtered-out item with its reason, as failure-as-data rows.

## 8. Open questions (ranked by impact on the planner)

1. Do cross-category component upgrades move investment between categories? Sandbox: buy Extra Stamina, then Kinetic Dash, and watch both bars.
2. Does an upgraded item count its full price toward investment? Sandbox: Extra Spirit → Improved Spirit, then check whether the spirit bar reads 1600.
3. Is weapon investment % additive with item WD %? Read the stats panel at 3200 and at 4800.
4. Does the vitality % include item bonus HP?
5. Exact resist stacking rule.
6. Meaning of `max_purchases_for_tier [6,6,6]`.
7. Is the full-refund window area-only, or also time-limited?
8. Do the counter lifts hold at 7 and 14 days? Run the missing same-lane queries (Warden, Rat King, Graves, Lash, Bebop, Paige, Mina, Pocket) and badge-filtered versions.
9. Why do badge filters keep only about 18% of games? Is the `item_ids` behaviour of `item-permutation-stats` a bug?
10. Baba and Apollo after 11-27; Vindicta's surprising 83% spirit-first split.
11. Will corrupted items or the Broker return to normal mode? (90+ items still carry `corrupted_info`.)
