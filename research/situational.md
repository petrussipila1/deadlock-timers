# Situational build optimizer: method, data, backtest

Version `situational-2026-11-29a`. Game build 6882, patch window from 2026-11-26 18:00 UTC (`1795716000`).
Code: `deadlock_timers/situational/` (`dataset.py`, `model.py`, `__init__.py`), `tools/situational_backtest.py`,
`tests/test_situational.py`. Raw backtest numbers: `research/situational_backtest.json`.

**Bottom line (read this first).** With ~21-27k training matches per hero in a 2-day-old patch, the
statistically defensible answer is mostly *"no single purchase has a detectable situational edge"*:

- In the backtest (models trained on the earliest 75% of matches) a recommendation with a **win** edge
  (lower bound > 0) exists for **1 of the 5 pool heroes (Haze)**. On held-out matches, decisions that followed it were associated with **+1.7 pp win** (95% CI +0.7 to +2.6) and
  +1.2 pp MVP (+0.5 to +1.8) after adjustment. That is better than "most popular" (+0.8) and "best published
  build" (+1.0) in point estimate, but the intervals overlap: **not significantly better than the baselines.**
- For Infernus, Vindicta, Mina and Wraith the backtest advisor makes **no win-based recommendation** and
  says so (labelled fallback to buildplan). The shipped models (all matches) add three weak, *unvalidated*
  Infernus edges (section 4) and keep Vindicta, Mina and Wraith silent.
- **Enemy-specific terms contribute nothing yet.** Item x enemy-hero, item x enemy-item-tag and item x lead
  interactions are statistically indistinguishable from noise (z-scores have SD 1.00; almost none survive
  FDR). The advisor with full context picks exactly the same items as the advisor that only knows time,
  souls and inventory. What does survive is a handful of main effects and timing effects.
- **MVP-only edges did not hold up**: of three heroes with MVP-based picks, the MVP benefit replicated on one
  (Haze), was absent on one (Vindicta) and came with a *negative* win association on one (Wraith,
  -1.2 pp, CI -2.4 to 0.0). They are therefore shown as "MVP-leaning", confidence low, never `recommended`.

Everything here is observational. "Associated with, after adjustment" is the strongest claim available.

---

## 1. What MVP is

Valve ranks the top three players of every match; the API exposes it as the per-player column `mvp_rank`
(request it with `extra_player_columns=mvp_rank`; `HeroStats.mvp_rank_counts` is aggregated from it:
"Matches by the MVP rank Valve awarded the player: index 0 is rank 1 (MVP)"). Reported since 2026-01-06.

- **MVP = `mvp_rank == 1`. No proxy is used.** `top3 = mvp_rank in (1,2,3)` is stored but not modelled.
- Accolades (`/v1/assets/accolades`, 31 stat awards such as "Killer Instinct") are *not* the MVP.
- In a 40-match probe rank 1 was always on the winning team, rank 2 mostly, rank 3 usually on the losing
  team. So P(MVP) is largely P(win) x P(best on team | win): base rate 8-10% per player.
- Valve's formula is not published; we model the award itself, not a guess at the formula.

## 2. Data

`/v1/matches/metadata`, `game_mode=normal`, ranked + unranked, all ranks, `min_unix_timestamp` = patch
boundary. Requested columns only: player info, items, `mvp_rank`, and five `stats.*` series (time stamp,
net worth, player damage, kills, deaths; snapshots every 3 min, 5 min after 15:00).

| | |
|---|---|
| Matches stored | **85,148** (unfiltered pool 60,355 spread evenly over eight 6-hour slices of the patch window, plus hero-filtered top-ups for Infernus / Vindicta / Mina / Wraith) |
| Store size | 196 MB gzip jsonl, outside git (`~/.cache/deadlock-timers/situational/` or `%LOCALAPPDATA%\deadlock-timers\situational\`) |
| API charge | **8,199 MB** of the 65,000 MB/h IP limit (about 0.03 MB per unfiltered match, ~0.3 MB per hero-filtered match because of overlap with the pool) |
| Matches per hero | 5,881 (Baba) to 36,811 (Haze); pool heroes: Haze 36.8k, Mina 31.4k, Infernus 30.5k, Wraith 28.6k, Vindicta 27.5k |
| Decisions | ~17.5 purchases per player-match: e.g. Infernus 529k decision rows from 30,263 matches by 24,437 players |

Notes:
- One stored match feeds all 12 heroes in it, so the same store trains every hero.
- Account ids are stored only as salted hashes (needed to count distinct players); model files contain no
  player data.
- `average_badge` is 0 (unknown) for ~75% of matches; rank enters the adjustment as "known?" + value.
- Skipped: matches under 8 minutes, not scored, or without 6v6 / stats; players who abandoned.

**Decision point** = one shop purchase, with the state just before it: minute, own net worth (interpolated
from the snapshots), spendable budget (net worth - cost of held items), team net-worth lead per player, lane
lead (vs enemies with the same `assigned_lane`), kills / deaths / damage share so far, held items, investment
per category, enemy heroes, enemy threat tags (number of enemies holding at least one item with a buildplan
`TAG_POLICY` threat tag: healing, spirit damage, bullet damage, crowd control, invisibility, barrier), rank.
Outcomes: win, MVP, top-3.

## 3. Method

**Estimand.** For hero h, item a, context x: the change in P(win) (or P(MVP)) from buying a at this decision
instead of what players in similar situations bought instead (the propensity-weighted mix of alternatives).
A core item that everybody buys eventually is therefore judged on *when* it is bought.

**Why not a regularised item x context logistic model.** Its item coefficients absorb the confounding
(rich, winning, skilled players buy different items; research/builds.md 5.2). Regularisation shrinks noise,
not bias.

**Estimator: residual-on-residual (Robinson / R-learner, "double ML").**

1. `m(x) = P(Y | state before the purchase)`, no item information. Ridge logistic, ~112 features. Out-of-fold
   Brier for win 0.185 vs 0.250 for the base rate (Infernus); predicted and observed win rates agree within
   about 1 pp in the five probability bins checked.
2. `e_a(x) = P(buy a | state)` per item, on rows where a is a real option (not held, affordable), same
   features plus the item's affordability margin.
3. Both cross-fitted over 5 folds of *players*. (Propensity folds use a one-step Newton leave-fold-out update
   from the all-rows optimum: an approximation chosen because it is ~5x faster. It was not compared
   number-by-number against exact refits; the synthetic recovery tests pass under both.)
4. `(Y - m) = (A_a - e_a) * (beta_a + gamma_a . z) + noise` by least squares, with z = live-observable context,
   centred: team lead (k souls per player), six enemy tag counts, enemy hero presence, and one timing term
   `ln(own net worth / the item's median net worth at purchase)` clipped to +-1.

Why this one: errors of m and e enter only as their product (robust to either being imperfect); there are no
inverse-propensity weights, so rows without overlap get weight ~0 instead of exploding (research guard 3,
positivity); effects come out in probability points; the exported model is a few linear terms per item.

**Guards against lucky results**

| Guard | Value (`MODEL_POLICY`) |
|---|---|
| Standard errors | cluster-robust sandwich by **player** (a match is ~17 decisions with one outcome) |
| Item support | >= 300 purchases by >= 150 distinct players |
| Context-term support | >= 80 purchases by >= 60 distinct players *in that context* (lead and timing: on both sides) |
| Hero support | >= 1,500 matches, else no model (labelled fallback) |
| Shrinkage | empirical Bayes per family (main / timing / lead / tag / enemy): `tau^2 = max(0, weighted mean(est^2 - se^2))`, `shrunk = est * tau^2 / (tau^2 + se^2)`. A family that looks like noise gets `tau^2 = 0` and is zeroed entirely |
| Multiplicity | Benjamini-Hochberg q = 0.10 per family and outcome (~5,100 tests per hero). Context terms are exported only if they pass |
| Recommendation | lower bound (estimate - 1.645 sd) of the summed win uplift > 0 **and** estimate >= 0.5 pp |

Tests (`tests/test_situational.py`) check on synthetic data that the estimator recovers a planted +8 pp main
effect and a +5 pp-per-healing-enemy interaction, reports a confounded zero-effect item as slightly negative
(its true value relative to the alternatives) where the naive comparison shows +4 pp, and recommends
nothing on null data.

## 4. What the models found (trained on all stored matches)

Per-hero coverage is in section 7. Typical picture, Infernus (30.5k matches; this diagnostic run used 60
candidate items and no timing term, the shipped models use 50 and the timing term):

| Family | Tests | SD of z (1.0 = pure noise) | abs(z) > 2 | Median SE |
|---|---|---|---|---|
| main, win | 60 | 1.16 | 13% | 0.9 pp |
| lead, win | 58 | 0.99 | 2% | 0.2 pp per k |
| enemy tag, win | 352 | 1.00 | 4% | 0.7 pp |
| enemy hero, win | 2,503 | 1.01 | 6% | 1.8 pp |

Largest raw main effects on win for Infernus in that run: Healbane +1.6 +- 0.5, Sprint Boots +2.0 +- 0.6,
Dispel Magic +2.6 +- 0.9. In the shipped Infernus model (all 30,263 matches) three items end up with a win
lower bound above 0 after shrinkage: Enduring Speed +0.8 pp (>= +0.3), Sprint Boots +1.0 (>= +0.2), Dispel
Magic +1.0 (>= +0.1). **These three were not validated out of sample**: the model trained on the earliest 75%
of matches was silent for Infernus (section 5), so they rest on the last quarter of data tipping them over
the line. Treat them as weak.

**Power.** With these SEs, an enemy-hero-specific effect has to be roughly 7 pp to survive FDR over ~2,500
tests, and a main effect about 2-3 pp. research/builds.md 4.2 measured real per-enemy counter lifts of 1-4 pp on 49.8M purchase rows.
We have ~0.5M rows per hero. Detecting 1-2 pp context effects needs roughly 10-30x more matches per hero,
which the API has (~600k matches per day); see section 8.

## 5. Backtest (held-out matches)

`python3 tools/situational_backtest.py --heroes Infernus,Vindicta,Haze,Mina,Wraith --jobs 2`

- Chronological split: model trained on the earliest 75% of matches, evaluated on the latest 25%.
- At every held-out decision each policy names one item among the real options. "Followed" = the player
  bought exactly that item at that decision.
- **adj** = difference in outcome residuals `Y - m(x)` between followed and not-followed decisions, with m
  fitted on the training matches only. **raw** = plain difference in rates (confounded, for contrast).
- 95% CI: cluster bootstrap over players (400 resamples). pp = percentage points.

Policies: `advisor` (win-based recommendation), `advisor_mvp` (decisions where only an MVP-leaning pick
exists), `advisor_any` (top estimated win uplift, no confidence gate), `advisor_blind` (no lead / enemy
information), `popular` (most bought at that net worth), `best_build` (next unheld item of buildfinder's top
build), `buildplan` (`buildplan.plan(...).buy_now[0]` with item-flow quality, no team counters, 3,000 sampled
decisions).

### Win, adjusted difference in pp [95% CI] (followed decisions)

| Policy | Infernus | Vindicta | Haze | Mina | Wraith |
|---|---|---|---|---|---|
| **advisor** | silent | silent | **+1.67 [+0.65, +2.63]** (5,726; picks 55%) | silent | silent |
| advisor_mvp | none | +1.39 [+0.27, +2.59] (4,949) | +0.70 [-1.01, +2.39] (4,325) | none | **-1.21 [-2.38, +0.00]** (5,667) |
| advisor_any | +3.15 [+0.14, +5.78] (981) | +0.90 [-0.12, +1.89] (7,101) | +1.24 [+0.48, +1.97] (7,326) | -0.20 [-1.13, +0.72] (5,669) | -0.25 [-0.82, +0.35] (16,156) |
| popular | -0.69 [-1.40, -0.01] (39,026) | -0.32 [-1.06, +0.45] (36,543) | +0.80 [+0.24, +1.43] (43,339) | +0.01 [-0.62, +0.60] (55,971) | +0.13 [-0.55, +0.85] (36,002) |
| best_build | +0.18 [-0.47, +0.78] (12,474) | +0.72 [+0.07, +1.50] (10,642) | +1.00 [+0.17, +1.92] (16,703) | +0.42 [-0.44, +1.29] (15,572) | -0.39 [-1.34, +0.50] (7,240) |
| buildplan | -0.68 [-6.48, +4.28] (277) | +4.45 [-0.88, +10.93] (222) | -1.02 [-6.35, +3.92] (335) | -2.26 [-6.09, +2.53] (603) | -1.55 [-6.26, +3.54] (329) |

### MVP, adjusted difference in pp [95% CI]

| Policy | Infernus | Vindicta | Haze | Mina | Wraith |
|---|---|---|---|---|---|
| **advisor** | silent | silent | **+1.15 [+0.49, +1.83]** | silent | silent |
| advisor_mvp | none | +0.09 [-0.62, +0.82] | +2.30 [+1.25, +3.35] | none | +0.06 [-0.76, +0.82] |
| advisor_any | +0.77 [-0.78, +2.23] | +0.21 [-0.45, +0.87] | +1.02 [+0.52, +1.52] | -0.33 [-0.89, +0.13] | +0.43 [+0.13, +0.71] |
| popular | +0.07 [-0.41, +0.50] | +0.05 [-0.41, +0.52] | +0.76 [+0.34, +1.15] | +0.14 [-0.23, +0.52] | +0.26 [-0.11, +0.61] |
| best_build | +0.02 [-0.36, +0.36] | +0.62 [+0.23, +1.08] | +1.53 [+0.92, +2.09] | -0.11 [-0.50, +0.31] | -0.06 [-0.50, +0.41] |
| buildplan | -0.57 [-3.88, +2.56] | +0.35 [-3.84, +4.58] | -0.62 [-4.41, +2.72] | -0.48 [-2.72, +1.71] | -1.25 [-3.65, +1.61] |

Train / test matches: Infernus 22,697 / 7,566; Vindicta 20,421 / 6,807; Haze 27,413 / 9,138; Mina 23,347 /
7,783; Wraith 21,261 / 7,088. Held-out decisions: 115k-147k per hero.

### Reading it honestly

1. **Where the advisor speaks with a win basis (Haze), following it is associated with about +1.7 pp win and
   +1.2 pp MVP per followed decision**, and the interval excludes 0. It is the best row for Haze, but its
   interval overlaps `popular` and `best_build`. One hero is one result, not a pattern.
2. **Where it is silent, silence looks right**: `advisor_any` (the same model without the confidence gate) is
   indistinguishable from 0 on Mina and Wraith, borderline on Vindicta, and positive on Infernus only on 981
   decisions with a lower bound of +0.1.
3. **MVP-only picks are not trustworthy** (see bottom line). This is why they are excluded from `recommended`.
   That rule was tightened *after* seeing this backtest, so the `advisor` row for Vindicta and Wraith being
   "silent" is a post-hoc design decision, not a prediction that was tested.
4. `advisor` and `advisor_blind` are identical on every hero: no lead / enemy term changes a top pick.
5. **Raw differences mislead in both directions** (e.g. best_build on Haze: raw -0.60, adjusted +1.00), which
   is the reason no raw rate is ever shown to the player.
6. `buildplan`'s first buy is rarely the item players bought at that moment (222-603 followed decisions), so
   its intervals are +-5 pp and say nothing either way. `popular` is at or slightly below 0 on four heroes.
7. **Replication of main effects** (re-estimated on the held-out matches alone): the correlation between
   train and test raw estimates is 0.70 for Infernus win, 0.18 for Haze win, and about 0 for Vindicta, Mina
   and Wraith. Haze's one significant win item kept its sign (+2.1 pp held-out vs +1.1 pp shrunk in training);
   significant MVP items kept their sign in 8 of 10 cases (Haze 4/6, Wraith 4/4). Mina's one significant win
   item flipped sign.
8. A followed decision is one of ~17 purchases in a match, and "followed vs not" is still a comparison of
   players who chose differently. The adjustment removes what the pre-purchase state explains, nothing more.
   Do not multiply +1.7 pp by the number of purchases.

## 6. Integration contract

```python
from deadlock_timers.situational import SituationalAdvisor, card_line
adv = SituationalAdvisor(gamedata, models_dir=None, log=log)     # models: deadlock_timers/data/situational/hero_<id>.json
advice = adv.rank(hero, {
    "match_time": now_s, "souls": det["my_souls"], "owned_items": det["my_items"],
    "enemy_heroes": app.enemy_team, "lane_opponents": app.setup.enemies,
    "enemy_items": det["enemy_items"] or None,      # {hero: [items]} for enemies seen on Tab; partial is fine
    "lead": None,                                    # team net-worth lead per player in souls, if ever known
    "team_intel": app.team_intel,                    # optional: enables the labelled buildplan fallback
})
adv.last_note        # what was unknown / why nothing was recommended
card_line(advice)    # "" unless there is a win-based recommendation (attention budget)
```

`ItemAdvice`: `item, item_id, price` (held components deducted), `win_uplift, win_lb, mvp_uplift, mvp_lb` (pp),
`n, players` (`.support`), `why`, `confidence` (high / medium / low / none), `source`
(`situational` / `fallback:buildplan` / `fallback:popular`), `basis` (win / mvp), `recommended`, `.line()`.

- Pure Python, no numpy, no network, well under 1 ms per call: safe in `_update_build` whenever souls, items or
  enemy items change.
- Missing context never raises: unknown terms contribute 0 (the training-average context) and are named in
  `last_note`. No model file, wrong schema or a corrupt file -> labelled fallback plus a `situational/no_model`
  failure row.
- Only items that are not held and cost <= souls are returned (souls unknown -> no price filter, said so).
- Suggested wiring (not done; `app.py` was not edited): build the advisor next to `team_svc`, call it at the
  end of `_update_build`, show `card_line` as one muted row under BUILD only when non-empty, and list
  `[a.line() for a in advice]` plus `last_note` in the control center's Build card.

**Refresh after a patch** (pre-match, never mid-match; resumable, de-duplicated, budgeted):

```
python3 -m deadlock_timers.datarefresh
python3 -m deadlock_timers.situational.dataset fetch --all-heroes --pool 60000 --budget-mb 20000
python3 -m deadlock_timers.situational.dataset fetch --heroes Infernus,Vindicta --per-hero 25000   # optional top-up
python3 -m deadlock_timers.situational.model build --all --jobs 2        # ~2 min per hero, ~1.5 GB RAM per job
python3 -m deadlock_timers.situational.model coverage
python3 tools/situational_backtest.py --heroes Haze --jobs 1
```

The patch boundary comes from `teamintel.patch_min_unix`; the fetch refuses to run when it is unknown.

## 7. Per-hero coverage

All 44 selectable heroes have a model file (`deadlock_timers/data/situational/hero_<id>.json`, ~10 kB each,
437 kB in total), trained on every stored match. `python3 -m deadlock_timers.situational.model coverage`
prints the live version of this table; a hero without a file gets the labelled fallback.

- **26 of 44 heroes** have at least one item with a win edge at the average context (40 hero-item pairs out of
  2,200 modelled, 1.8%); 18 heroes have none and the advisor stays silent for them.
- All win edges are small: +0.6 to +2.0 pp, lower bounds +0.0 to +0.8 pp.
- The same few items recur across independently estimated heroes (Healbane on 8 heroes, Torment Pulse on 7,
  Fortitude on 3), which is mild evidence of a real effect rather than 40 separate accidents. It could also be a
  shared residual bias (e.g. who buys Healbane), so it is not proof.
- Context terms kept across all heroes: 62 timing, 43 lead, 22 enemy-tag, 6 enemy-hero, out of ~225,000 tested.
- Only the five pool heroes were backtested. For the other 39 the edges below are in-sample estimates that
  passed the gates, nothing more.

| Hero | Matches | Players | Decisions | Items modelled | Items with a win edge (avg. context) | MVP-leaning items | Context / timing terms kept | Top win edges, pp (lower bound) |
|---|---|---|---|---|---|---|---|---|
| Abrams | 28,941 | 23,444 | 448,139 | 50 | 1 | 3 | 2 | Hunter's Aura +0.8 (≥+0.1) |
| Apollo | 22,832 | 18,210 | 376,430 | 50 | 2 | 4 | 4 | Torment Pulse +1.4 (≥+0.5), Healbane +1.1 (≥+0.4) |
| Baba | 5,810 | 4,830 | 101,099 | 50 | 1 | 1 | 0 | Torment Pulse +2.0 (≥+0.6) |
| Bebop | 35,801 | 28,256 | 568,284 | 50 | 1 | 3 | 4 | Healbane +0.7 (≥+0.0) |
| Billy | 32,678 | 25,917 | 554,273 | 50 | 3 | 4 | 0 | Melee Charge +0.8 (≥+0.3), Spirit Snatch +0.8 (≥+0.1), Bullet Resist Shredder +0.7 (≥+0.1) |
| Calico | 17,303 | 13,418 | 293,198 | 50 | 1 | 2 | 0 | Enduring Speed +1.2 (≥+0.4) |
| Celeste | 25,749 | 20,242 | 437,149 | 50 | 1 | 1 | 4 | Healbane +1.3 (≥+0.7) |
| Deadman Danny | 16,272 | 13,560 | 282,712 | 50 | 0 | 0 | 1 | none |
| Drifter | 36,172 | 28,381 | 621,354 | 50 | 1 | 2 | 5 | Fortitude +0.6 (≥+0.0) |
| Dynamo | 22,354 | 18,002 | 384,075 | 50 | 0 | 2 | 10 | none |
| Graves | 33,823 | 27,463 | 558,324 | 50 | 3 | 3 | 3 | Torment Pulse +0.9 (≥+0.1), Enchanter's Emblem +0.7 (≥+0.1), Toxic Bullets +0.7 (≥+0.0) |
| Grey Talon | 15,953 | 12,933 | 274,811 | 50 | 0 | 1 | 1 | none |
| Haze | 36,551 | 29,213 | 592,418 | 50 | 3 | 3 | 8 | Bullet Resist Shredder +1.4 (≥+0.8), Extra Charge +1.1 (≥+0.3), Battle Vest +0.8 (≥+0.0) |
| Holliday | 19,940 | 15,179 | 347,716 | 50 | 0 | 0 | 0 | none |
| Infernus | 30,263 | 24,437 | 528,968 | 50 | 3 | 0 | 1 | Enduring Speed +0.8 (≥+0.3), Sprint Boots +1.0 (≥+0.2), Dispel Magic +1.0 (≥+0.1) |
| Ivy | 17,869 | 14,011 | 293,439 | 50 | 0 | 3 | 8 | none |
| Kelvin | 14,546 | 11,444 | 259,789 | 50 | 2 | 3 | 1 | Torment Pulse +1.8 (≥+0.8), Healbane +1.2 (≥+0.5) |
| Lady Geist | 26,793 | 21,677 | 461,647 | 50 | 1 | 1 | 3 | Mystic Vulnerability +0.7 (≥+0.2) |
| Lash | 29,928 | 23,564 | 519,988 | 50 | 0 | 1 | 6 | none |
| McGinnis | 13,357 | 10,701 | 227,490 | 50 | 2 | 1 | 0 | Mystic Slow +1.3 (≥+0.5), Heroic Aura +1.1 (≥+0.1) |
| Mina | 31,130 | 24,951 | 541,784 | 50 | 0 | 0 | 7 | none |
| Mirage | 10,484 | 8,450 | 166,148 | 50 | 0 | 0 | 2 | none |
| Mo & Krill | 14,160 | 11,439 | 235,770 | 50 | 2 | 1 | 1 | Healbane +1.2 (≥+0.3), Torment Pulse +1.2 (≥+0.2) |
| Nurse Harrow | 18,864 | 14,673 | 311,789 | 50 | 0 | 3 | 3 | none |
| Paige | 24,658 | 19,367 | 449,920 | 50 | 1 | 2 | 2 | Healbane +1.1 (≥+0.4) |
| Paradox | 25,706 | 20,334 | 413,574 | 50 | 1 | 5 | 6 | Fortitude +0.6 (≥+0.1) |
| Pocket | 16,662 | 12,911 | 295,867 | 50 | 0 | 1 | 1 | none |
| Rat King | 32,094 | 25,800 | 545,028 | 50 | 2 | 6 | 5 | Mystic Expansion +0.8 (≥+0.2), Fortitude +0.6 (≥+0.1) |
| Rem | 26,164 | 20,660 | 453,593 | 50 | 0 | 1 | 3 | none |
| Seven | 28,639 | 23,476 | 513,715 | 50 | 2 | 1 | 2 | Mystic Vulnerability +1.0 (≥+0.4), Healbane +1.0 (≥+0.4) |
| Shiv | 32,823 | 24,490 | 515,522 | 50 | 1 | 1 | 10 | Torment Pulse +0.7 (≥+0.0) |
| Silver | 26,090 | 20,383 | 417,889 | 50 | 1 | 0 | 0 | Point Blank +0.6 (≥+0.1) |
| Sinclair | 12,229 | 9,501 | 204,308 | 50 | 0 | 0 | 2 | none |
| Solomon | 10,602 | 8,435 | 175,593 | 50 | 1 | 1 | 1 | Enchanter's Emblem +1.2 (≥+0.4) |
| The Doorman | 16,880 | 13,195 | 291,401 | 50 | 0 | 2 | 2 | none |
| Venator | 35,664 | 28,754 | 595,560 | 50 | 0 | 0 | 2 | none |
| Victor | 24,869 | 20,229 | 420,849 | 50 | 1 | 1 | 1 | Torment Pulse +0.7 (≥+0.0) |
| Vindicta | 27,228 | 21,266 | 482,804 | 50 | 0 | 0 | 3 | none |
| Violet | 15,516 | 12,207 | 269,849 | 50 | 1 | 3 | 0 | Spirit Shielding +1.2 (≥+0.3) |
| Viscous | 12,704 | 9,996 | 222,001 | 50 | 0 | 1 | 0 | none |
| Vyper | 13,101 | 10,256 | 212,624 | 50 | 1 | 3 | 1 | Split Shot +1.3 (≥+0.5) |
| Warden | 24,099 | 18,744 | 435,950 | 50 | 1 | 0 | 8 | Spirit Resilience +0.7 (≥+0.1) |
| Wraith | 28,349 | 22,589 | 464,605 | 50 | 0 | 0 | 1 | none |
| Yamato | 21,727 | 17,065 | 357,090 | 50 | 0 | 1 | 9 | none |

## 8. Limitations and next steps

1. **Power, not method, is the bottleneck.** The patch is two days old and we used roughly 7% of the
   available matches (if the README's ~600k matches per day holds). The same pipeline on 300k-1M matches per hero (budget: about 10-30k MB, a few hours of fetching;
   training then needs chunked or out-of-core fitting, the current code holds one hero in ~1.5 GB) is the way to
   get enemy-specific terms. Until then the context terms are structurally present but empty.
2. **Unobserved confounding.** Skill within a rank, intent, team composition synergy, voice comms and who is
   fed on the enemy team are not in the state. Rank is unknown for ~75% of matches.
3. **Small leak.** Net worth, lead, K/D and damage at a decision are interpolated between 3-minute snapshots,
   so they use the snapshot up to 3 minutes after the purchase. This conditions slightly on a consequence of
   the purchase and should bias effects toward 0.
4. **Budget is estimated** (net worth - held item cost; ignores sell losses), so "affordable" is approximate
   in training. Live it is the HUD souls value.
5. **"Buy now vs what others bought now"** is the estimand. It does not evaluate full builds, selling, or
   saving for a bigger item; `buildplan` still owns spike arithmetic and slot logic.
6. **Enemy items live are partial and stale** (only when Tab was open); unseen enemies are imputed at the
   training average. `lead` is not observable by the overlay today.
7. **One patch, two days.** Effects can move with the meta; the model file carries `patch_min_unix` and
   `built_at`, and the installed build check in `buildplan.validate` still gates everything upstream.
8. **Sampling.** The pool is spread evenly over the patch window; hero-filtered top-ups over-represent matches
   containing those heroes in other heroes' data (as enemies / allies).
9. **Backtest design.** Players overlap between train and test; the split is by time, not by player. The
   MVP-basis rule was changed after seeing the backtest (section 5, point 3).
10. **Baselines.** `buildplan` was run without team counters (those need one API query per enemy per match-up),
    so it is the plain spike / value planner that was tested, on 3,000 sampled decisions per hero.
