# Coach mode: design and evidence

Coach mode compares how you actually played with the plan the overlay already computes. The goal is to raise win rate and MVP rate over many matches.

It is **silent during the match**. The attention budget in DESIGN.md is respected: no sound, no pop-ups, no card lines. The recorder only stores numbers. All output is a post-match review, plus trends across matches.

Code: `deadlock_timers/coach/`. Tests: `tests/test_coach.py`. All thresholds live in `COACH_POLICY`, and each has a rationale in `RATIONALE`.

## 1. Data flow

| When | What | Network |
|---|---|---|
| Pre-match | `fetch_target_curve(api, hero_id)` → `Recorder.set_target()` | `analytics/player-performance-curve`, cached by `intel.Api` |
| About 1 Hz in the match | `Recorder.observe(sample)` | none |
| Every ~10 s in the match (optional) | `matchid.read_once(ocr, reader)`: a read-only BitBlt of a 123×18 px ROI, then Windows OCR | none |
| Match end | `coach.finish_match(rec, api, match_id or prefix, History())`: match record (opt-in), then the final review, then save | `matches/{id}/metadata`, or a `matches/metadata` id-range query |

## 2. Metrics

Every metric gets a score from 0 to 100, which is what the trends use. Each metric also returns evidence (numbers and timestamps) and findings. A finding is either **lacking** or **keep doing**. Each finding has its own win-rate estimate and a `basis`:
- `research`: a number measured in research/*.md.
- `data + heuristic rate`: exact souls from the match record, converted to win rate with a heuristic rate.
- `heuristic`: a reasoned guess.

### 2.1 Objective punctuality

Only objectives you could reasonably reach are judged.

**Urn**
- Reachability is judged from your position 50 s before the spawn. If the urn is more than 55 s away, skipping it is the correct play (strategy.md 4.6), and it is not counted.
- "Arrived" means you came within 1,500 u of that side's urn spawn points. York's points are at x<0, Greenwich's at x>0.
- On time means arriving no later than spawn + 20 s (strategy `urn_buffer_s`).

**Bridge buffs**
- Judged only during laning, and only when the spawner was within 30 s walk 20 s before the spawn.

**Camps you marked**
- The respawn time is the mark time plus the game-data respawn time.
- The camp position comes from the mark's raw camp id, using gamedata camps.
- If you mark the same camp again inside the window, that counts as an arrival.

Two more rules:
- A miss while you were at **another** objective inside the same window is scored `chose_other`, not missed. The usual case is the 10:00 bridge buff against the 10:00 Urn.
- If your position was known for less than half of the window, the objective is `unknown`.

Estimated losses (heuristic):
- A missed Urn costs 350 × 0.5 contest probability.
- A missed bridge buff costs 250 × 0.5.
- A missed camp costs its souls × 0.5.
- An objective you were late to costs the same value, scaled by how late you were (0 to 1 over 60 s past the on-time limit).

### 2.2 Lane discipline (90 s to 14:00)

Each sample is classified as `lane`, `away`, `base` or `unknown`:
- `lane` means inside the corridor around your assigned lane path: within 2,200 u and on your own side, the same values as routes.py.
- `base` means deeper than 6,500 u into your own half.
- Unknown samples don't close an open absence.

**Missed waves per absence** = max(0, D − 25 s) / 30 s.
- With unknown wave timing, the expected number of wave arrivals in an interval is proportional to its length.
- The first 25 s are free: that is routes.py's 20 s box trip plus 5 s.

**Souls lost** = waves × 210 × 0.75.
- 210 per wave comes from research (strategy.md 2.1).
- 0.75 is a heuristic: you usually catch the tail of a wave, and your partner keeps the orbs.

Absences are then separated by cause:
- Absences that reached an objective are excluded, because objectives are scored on their own.
- Absences with a base visit, or a jump of more than 3,000 u in 2 s or less, are reported as **probable deaths or recalls (inferred)**.
- Box trips longer than 25 s are reported as overlapping a wave.

### 2.3 Economy

**Floating.** Time spent holding at least the plan's cheapest BUY NOW step without shopping. Without a plan, the threshold is 3,200. It only counts beyond a 45 s grace period, which covers walking to a shop and finishing a fight.
- Shopping is detected as a new item or a souls drop of at least 300.
- Estimated cost: 0.3 pp per minute of floating, capped at 2 pp. This is a heuristic, based on "unspent souls give no stats" (builds.md 3.4).

**Holding at least 3,200 in one category at 12:00.**
- Research says this is **+6.7 pp** in High rank, matched on net worth (builds.md 3.4). It is an association, not a proven cause.
- Investment is exact: the summed game-data cost of the items you hold, per category.

**Thresholds.** The first time your main category reached 800, 1,600, 3,200 and 4,800, against targets:
- 4,800 target: the fast-path minute.
- 3,200 target: 84 s before that (the median 1.4 min gap).

### 2.4 Spike timing

**Main category:** the plan's `primary`, or otherwise your most-invested category.

**Target:** the fast-path median, which is 9.4 min for weapon and 8.9 min for spirit (builds.md 3.3). For vitality it is the High-rank median of 15.4 min. The High-rank medians are reported alongside.

**Estimated cost if late:**

| Category | Cost | Basis |
|---|---|---|
| Spirit | +7.6 pp for spirit at 4,800 by 9:00 (SE 2.1) | research |
| Weapon | +1.3 pp | research |
| Other | 1.0 pp | the overall 0–2 pp |

If you reach 4,800 after the target but before the 9:00 research deadline, the cost is 0.5 pp (heuristic).

### 2.5 Build adherence

Purchases come from **item-list diffs**:
- A list only counts after it has been stable for 2 samples, so a missing OCR frame isn't treated as a sell and a rebuy.
- The purchase time is when the item **first appeared**.
- Each purchase is judged against the plan **as it stood just before** you bought: its steps, BUY NOW and next_buys.
- A component that disappears when its parent appears (build_facts components) is an **upgrade**, not a sale.

Estimated cost: 0.3 pp per off-plan purchase, capped at 1.5 pp (heuristic). Research found that path choice is noise (builds.md 3.3), so adherence mostly matters through spike timing.

### 2.6 Box efficiency (inferred)

A stop counts as visited when you came within 350 u of an **available** route stop. It can count again once it has respawned (150 s or more later).

Inferred souls are the summed stop values up to 14:00. They are compared with your hero's average `gold_breakable` from the target curve, or with the all-ranks research table if there is no target curve.

## 3. Soul goal: target vs actual, and why

### 3.1 Target

**Source:** `analytics/player-performance-curve` with `hero_ids=<your hero>`, `resolution=0` and the current patch (`min_unix_timestamp` as in strategy). Set `souls.min_average_badge` to benchmark a rank band.
- Each point carries `samples`, which is labelled as n.
- For the all-heroes curve, n is about 3.5M per point up to 15 min.

**Average** is the API **mean**. The endpoint returns only the mean and sd.

**Good** is the **70th percentile**, computed as mean + 0.5244 sd:
- It beats most same-hero players without needing stomp games. p90 is mostly games where your team was already winning.
- Net worth is right-skewed, so the normal approximation is labelled approximate.
- When a sample of match records is used (`fetch_benchmark_sample`, `TargetCurve.from_match_sample`), the median and p70 are **true percentiles**.

**Interpolation:** linear, starting from 600 souls at 0:00. The curve is never extrapolated past the last point.

### 3.2 Actual

Net worth = Σ cost of held items (game data) + unspent souls (HUD OCR), read at each minute (±10 s).
- Ability points are not bought with souls (builds.md 2.4), so nothing is missing from the sum.
- Sold items make it a lower bound.
- A minute with unknown souls or items is shown as `unknown: souls/items`, never filled in.

### 3.3 Why: two-sided

**Exact (match record).** Each source group is compared with your hero's per-source average at 3, 6, 9, 12, 15, 20 … min. The output names losses first, then gains, for example: `-2,515 vs average at 15:00: -1,178 objectives, -718 lane (≈3.4 waves), -324 orbs, -314 deaths …; +108 kills`.
- Groups that are behind become **lacking** findings.
- Groups that are ahead become **keep doing**.
- An exact number replaces the inferred one for the same source (lane, boxes, deaths).

| Group | Record stat fields |
|---|---|
| lane | `gold_lane_creep` |
| orbs | `gold_lane_creep_orbs` |
| kills | `gold_player`, `gold_player_orbs`, `gold_assists`, `gold_ability_assassinate` |
| camps | neutral creep and neutral creep orbs |
| boxes | `gold_breakable` |
| team objectives | boss, boss orb, team bonus |
| urn | `gold_treasure` |
| denies | `gold_denied` |
| item income | trophy collector, cultist sacrifice, goose egg |
| deaths | −`gold_death_loss` |

**Live (no record).** Inferred lane absence and inferred box souls against the benchmark. The rest is reported as "unexplained (needs match record)". If the unexplained part is 300 or more souls behind, it becomes a lacking item of its own.

Win-rate cost of a soul deficit: **2 pp per 1,000 souls**. This is a **heuristic**: research has no number for personal net worth → win rate, so it is labelled as such everywhere.

## 4. Match id and the public record (opt-in)

`use_match_record` is True by default once coach mode is enabled, but it is its own visible setting, with the one-line disclosure in `COACH_POLICY`. Only the match id is sent (or an id range plus your hero id). An account id is never sent. The player is identified by hero + team, never by account.

### 4.1 OCR measurements

Measured on the 6 screenshots in `%LOCALAPPDATA%\deadlock-timers\calib\`. The ROI is (−125, −37, −2, −19) px from the bottom-right corner, at 1080p.
- The last 2–3 digits sit under semi-transparent HUD icons.
- Windows OCR read the **full id once** (`100300501`).
- It read a **6-digit prefix 3 times** (`100200`, `100250`, `100300`).
- One read dropped a digit (`14566`).
- Two reads produced nothing.

### 4.2 Voting and resolving the id

Because single reads are unreliable, reads are voted (`MatchIdReader`):
- A **full id** needs 3 identical reads that make up at least 60% of all reads.
- A **prefix** needs the same at each length.

If no full id wins the vote, a voted prefix with 3 or fewer missing digits is resolved by `find_match_by_prefix`:
1. One `matches/metadata` query over the id range (1,000 ids at most), filtered by `hero_ids=<you>`.
2. Candidates must contain your hero on your team.
3. Candidates are scored by the detected ally and enemy heroes (at least 3 must match) and the duration (±150 s).
4. Ties are refused.

`identify_player` re-checks the duration, so a misread id cannot produce a review of a stranger's match.

## 5. Review output (`MatchReview`)

Sections are in this order. `to_text()` renders them the same way, and `to_dict()` is the JSON for the UI.
1. **What was lacking:** ranked by estimated win-rate points. The top 3 get evidence and a fix for next game; the rest get one line each.
2. **What went well (keep doing):** research-backed items first, then by souls.
3. **Soul goal:** the explanation lines, then the per-minute table (actual / average / good / vs average / status).
4. **Metrics:** 0–100 scores with one-line summaries.
5. **Timeline:** up to 20 key moments.
6. **Data quality:** the share of samples with position, souls and items; recorded problems.

Partial reviews (`final=False`) can be produced mid-match. The History trends ignore them.

## 6. Trends (`History`)

- **Storage:** JSON per match in `%LOCALAPPDATA%\deadlock-timers\coach\`, or `~/.local/share/deadlock-timers/coach` on Linux.
- **Comparison:** per metric, the last 10 vs the previous 10 matches, as a Welch difference of means with a 95% CI.
  - "Improving" when the CI excludes 0 and the difference is at least 5 points.
  - "Slipped" for the mirror case.
- **Recurring weakness:** a lacking key that was in the top 3 in at least 3 of the last 10 matches.
- **Robustness:** corrupt files are skipped.

## 7. Known limits

- **Wave timing is unknown.** Missed waves are an expectation, not a count.
- **Deaths are inferred** from base visits and teleports, and are reported as "probable deaths or recalls". Their soul cost comes only from the match record.
- **Box visits are inferred** from proximity to the stop.
- **Bridge buffs.** The coach can't see whether the enemy took the buff first.
- **No research number exists for net worth → win rate.** The 2 pp per 1k souls rate is a heuristic. Calibrate it once History holds enough matches with results.
- **The OCR ROI** was verified only at 1920×1080. Other resolutions are scaled by height.
