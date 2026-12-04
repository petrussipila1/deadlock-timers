"""Team counters: matchup win rates vs every enemy, threat ranking, and counter items for the WHOLE
enemy team - mechanics/research PROPOSE, per-enemy data BOOSTS or VETOES (research/builds.md 4, 5).

Pipeline (TeamIntelService.analyze):
  1. Proposals (no statistics): research per-enemy-hero table (counters_by_enemy_hero.recommend),
     the EXPERT layer (expertcounters: mechanically obvious answers to every enemy hero's kit, read from
     the game files - "expert: Siphon Life Lifesteal 70%"), rule-based reactions to KNOWN enemy items
     (buildplan.TAG_POLICY, evidence from item data), and one anti-heal as a team baseline (research:
     anti-heal has ~0 hero-specific lift; reductions multiply, the same source does not stack -> at
     most ONE per team, delivered by your own damage type).
     Expert picks: lane opponents first, then the enemies your hero does worst against; items that
     need the other damage type to work are skipped; an expert pick the data gate or the research
     avoid list marks harmful vs THAT enemy is dropped with the reason before it is proposed.
  2. Data per enemy e (current patch only, min_unix_timestamp = patch boundary for the data's build):
        lift_e(i) = [WR(i|e) - WR(tier|e)] - [WR(i) - WR(tier)]       (tier = purchase-weighted mean)
     se = sqrt(DEFF * (p_e(1-p_e)/n_e + p(1-p)/n)). With a badge filter, the rank-band lift is shrunk to
     the all-rank lift: (n_b L_b + k L_all)/(n_b + k), k = 3000. Gates: n >= 1000, |z| >= 3, |lift| >= 1pp.
     A proposal passing the gate positively is BOOSTED; negatively it is VETOED. Research avoid lists
     (e.g. Metal Skin / Inhibitor / Unstoppable vs Wraith; anti-gun vs Vyper) veto too.
  3. data_counters: the FDR-controlled inverse-variance team aggregate (combine_team, see below) is
     reported for information only - data alone never adds a recommendation.
  Never ranks by raw item win rate; every filtered item is kept in TeamIntel.filtered with its reason
  (and one failure-as-data row per analysis).

combine_team statistics: per enemy the centred diff-in-diff above; team estimate
  L = sum w_e l_e / sum w_e, w_e = c_e / va_e (laners c_e = laner_weight), Var(L) = sum_ef w~_e w~_f
  rho_ef sqrt(va_e va_f) + vb (rho_ef = overlap_rho for e != f: one match holds 6 enemies), shrink
  n/(n+k), Benjamini-Hochberg FDR + min effect. Pure noise -> empty.

Mid-match rule: never call the API in a match. prefetch() warms the cache once per patch;
TeamIntelService(allow_network=False) then serves cache only (stale copies labelled).
"""
import threading
from dataclasses import dataclass, field

from .buildplan import (TAG_POLICY, BUILD_POLICY, Obs, effective_policy, flow_quality, load_facts,
                        main_category, phase_of, rank_candidates, research_for, validate)
from .expertcounters import EXPERT_POLICY, load_table, proposals as expert_proposals
from .failures import NullLog
from .intel import INTEL_POLICY, Api, _bh_flags, _wr, bonferroni_z

TEAM_POLICY = {
    "version": "2026-11-29a",
    "min_matches_vs": 150,       # combine_team (information aggregate)
    "min_pick_rate": 0.02,
    "shrink_k": 300,
    "alpha": 0.10,
    "fdr_q": 0.10,
    "min_effect": 0.005,
    "max_tier": 4,
    "top_n": 6,
    "min_average_badge": None,
    "laner_weight": 2.0,
    "overlap_rho": 0.15,
    "min_coverage": 0.5,
    "center_within_tier": True,
    "min_center_items": 3,
    "threat_shrink_k": 300,
    "threat_z": 1.645,
    "reaction_top_n": 3,
    # research defaults (builds_facts.json BUILD_POLICY), overridden from facts when present
    "counter_min_n": 1000,
    "counter_min_abs_z": 3.0,
    "counter_min_abs_lift_pp": 1.0,
    "k_rank_shrink": 3000,
    "deff": 1.15,
    "patch_boundaries": {6882: 1795716000},   # build -> min_unix_timestamp (11-26 18:00 UTC, hour aligned)
    "max_counters": 5,
    # ranking of unconfirmed proposals: expert score (sum of enemy weight x answer priority 1-3, see
    # expertcounters.EXPERT_POLICY) + this many points per research lift pp. 3.0 = one research pp counts
    # like one top-priority expert answer to a non-lane enemy (the research table is ~2 days of data).
    "research_pp_weight": 3.0,
}
_TEAM_RESEARCH_MAP = {"counter_min_n": "counter_min_n", "counter_min_abs_z": "counter_min_abs_z",
                      "counter_min_abs_lift_pp": "counter_min_abs_lift_pp", "stats_k_rank_shrink": "k_rank_shrink",
                      "stats_deff": "deff"}


def team_policy(facts, pol=TEAM_POLICY):
    r = research_for(facts)
    if not r:
        return pol
    out = dict(pol)
    for rk, k in _TEAM_RESEARCH_MAP.items():
        if r["policy"].get(rk) is not None:
            out[k] = r["policy"][rk]
    b = r["policy"].get("stats_patch_boundary_unix")
    if b and r.get("game_build") is not None:
        out["patch_boundaries"] = {**pol["patch_boundaries"], int(r["game_build"]): b}
    return out


def patch_min_unix(facts, pol=TEAM_POLICY):
    """Current-patch start for the data's build, or None (API default window, noted)."""
    b = facts.get("client_version")
    if b is None:
        return None
    # hand-set boundaries win; otherwise the one datarefresh derived (datarefresh.assign_patch)
    return pol["patch_boundaries"].get(int(b)) or facts.get("patch_boundary_unix")


@dataclass
class EnemyMatchup:
    enemy_id: int
    enemy: str
    laner: bool = False
    wr: float = None          # your hero's match WR in games vs this hero (any lane)
    n: int = 0
    delta: float = None       # wr - your hero's overall WR, shrunk
    se: float = 0.0
    clear: bool = False       # delta + z*se < 0: reliably a bad matchup


@dataclass
class TeamPick:
    item_id: int
    name: str
    slot: str
    tier: int
    cost: int
    lift: float
    se: float
    lb: float
    ub: float
    n: float
    coverage: float
    pick_rate: float
    per_enemy: dict = field(default_factory=dict)   # enemy name -> raw lift

    def is_buy(self, pol=TEAM_POLICY):
        return getattr(self, "sig_buy", False) and self.lift >= pol["min_effect"]

    def is_weak(self, pol=TEAM_POLICY):
        return getattr(self, "sig_weak", False) and self.lift <= -pol["min_effect"]


@dataclass
class Reaction:
    tag: str
    sources: list            # [(enemy name, enemy item name, evidence list)]
    counters: list           # [(item_id, name, evidence list)]
    note: str = ""
    seen_at: float = None    # earliest match time (s) the source items were observed, if known




# ---------------------------------------------------------------------------------------------
def combine_team(base, vs_by_enemy, hero_wr_all, hero_matches, items_by_id, weights, pol=TEAM_POLICY,
                 names=None):
    """Pure. base: hero item-stats rows (all games). vs_by_enemy: {enemy_id: (rows, hero_wr_vs_e)}.
    weights: {enemy_id: c_e}. -> [TeamPick] sorted by lb (BH flags set; use is_buy/is_weak)."""
    names = names or {}
    b = {r["item_id"]: r for r in base or []}
    total_c = sum(weights.get(e, 1.0) for e in vs_by_enemy) or 1.0
    vs_idx = {e: {r["item_id"]: r for r in rows or []} for e, (rows, _) in vs_by_enemy.items()}
    # pass 1: eligible items and their raw per-enemy diff-in-diff lifts
    elig = []
    for iid, rb in sorted(b.items()):
        it = items_by_id.get(iid)
        if it is None or not (0 < (it.get("tier") or 0) <= pol["max_tier"]) or not rb.get("matches"):
            continue
        pick_rate = rb["matches"] / hero_matches if hero_matches else 0.0
        if pick_rate < pol["min_pick_rate"]:
            continue
        wr_b = _wr(rb["wins"], rb["matches"])
        vb = max(wr_b * (1 - wr_b), 1e-4) / rb["matches"]
        parts = {}
        for e, (_, hwr_e) in vs_by_enemy.items():
            r = vs_idx[e].get(iid)
            if r is None or r.get("matches", 0) < pol["min_matches_vs"] or hwr_e is None:
                continue
            n = r["matches"]
            p = _wr(r["wins"], n)
            parts[e] = [(p - hwr_e) - (wr_b - hero_wr_all), max(p * (1 - p), 1e-4) / n, n]
        elig.append((iid, it, pick_rate, vb, parts))
    # pass 2 (optional): centre each enemy's lifts on the n-weighted mean lift of same-tier items
    # -> "better vs e than the other items of its tier are vs e". Cancels uniform per-enemy shifts
    # (population mismatch with hero-counter-stats; 'anything T4 looks good vs a late-game hero').
    if pol.get("center_within_tier"):
        for e in vs_by_enemy:
            groups = {}
            for iid, it, _, _, parts in elig:
                if e in parts:
                    groups.setdefault(it.get("tier") or 0, []).append(parts[e])
            pooled = [x for g in groups.values() for x in g]
            for tier, g in groups.items():
                ref = g if len(g) >= pol["min_center_items"] else pooled
                mean = sum(x[0] * x[2] for x in ref) / sum(x[2] for x in ref)
                for x in g:
                    x[0] -= mean
    cand = []
    for iid, it, pick_rate, vb, pd in elig:
        parts = [(e, l, va, n, weights.get(e, 1.0)) for e, (l, va, n) in pd.items()]
        cov = sum(c for *_, c in parts) / total_c
        if not parts or cov < pol["min_coverage"]:
            continue
        w = [c / va for _, _, va, _, c in parts]
        sw = sum(w)
        wt = [x / sw for x in w]
        raw = sum(wi * l for wi, (_, l, *_r) in zip(wt, parts))
        var = vb
        for i, (_, _, va_i, _, _) in enumerate(parts):
            for j, (_, _, va_j, _, _) in enumerate(parts):
                rho = 1.0 if i == j else pol["overlap_rho"]
                var += wt[i] * wt[j] * rho * (va_i * va_j) ** 0.5
        n_eff = sum(wi * n for wi, (_, _, _, n, _) in zip(wt, parts))
        lift = raw * n_eff / (n_eff + pol["shrink_k"])
        cand.append((iid, it, lift, var ** 0.5, n_eff, cov, pick_rate,
                     {names.get(e, str(e)): round(l, 4) for e, l, *_ in parts}))
    z = bonferroni_z(len(cand), pol["alpha"])
    picks = [TeamPick(iid, it["name"], it.get("slot"), it.get("tier") or 0, it.get("cost") or 0, lift, se,
                      lift - z * se, lift + z * se, n_eff, cov, pr, pe)
             for iid, it, lift, se, n_eff, cov, pr, pe in cand]
    _bh_flags(picks, pol["fdr_q"])
    picks.sort(key=lambda p: (-p.lb, p.item_id))
    return picks


def classify_team(picks, pol=TEAM_POLICY):
    buy = [p for p in picks if p.is_buy(pol)][: pol["top_n"]]
    weak = sorted((p for p in picks if p.is_weak(pol)), key=lambda p: (p.ub, p.item_id))[:3]
    return buy, weak


def rank_threats(matchups, hero_wr_all, pol=TEAM_POLICY):
    """Fill delta/se/clear; -> matchups with data, worst first."""
    z = pol["threat_z"]
    out = []
    for m in matchups:
        if m.wr is None or not m.n:
            continue
        m.se = (max(m.wr * (1 - m.wr), 1e-4) / m.n) ** 0.5
        m.delta = (m.wr - hero_wr_all) * m.n / (m.n + pol["threat_shrink_k"])
        m.clear = m.delta + z * m.se < 0
        out.append(m)
    out.sort(key=lambda m: (m.delta, m.enemy_id))
    return out


def item_reactions(enemy_items, facts, hero_pick=None, names=None, pol=TEAM_POLICY, tag_pol=TAG_POLICY):
    """Pure + deterministic. enemy_items: {enemy_id: [item name | class | id] or Obs([...], at_s)}.
    hero_pick: {item_id: pick rate on your hero} for ranking counters."""
    names, hero_pick = names or {}, hero_pick or {}
    items = facts["items"]
    lookup = {}
    for it in items.values():
        lookup[str(it["id"])] = it
        lookup[it["name"].lower()] = it
        if it.get("class"):
            lookup[it["class"].lower()] = it
    by_tag, seen = {}, {}
    for e in sorted(enemy_items or {}, key=str):
        v = enemy_items[e]
        at = v.at_s if isinstance(v, Obs) else None
        for raw in (v.value if isinstance(v, Obs) else v) or []:
            it = lookup.get(str(raw).strip().lower())
            if not it:
                continue
            for tag, ev in sorted(it.get("threat", {}).items()):
                by_tag.setdefault(tag, []).append((names.get(e, str(e)), it["name"], ev))
                if at is not None:
                    seen[tag] = min(seen.get(tag, at), at)
    out = []
    for tag in sorted(by_tag):
        answers = tag_pol["answers"].get(tag, [])
        cs = []
        for it in items.values():
            ev = [f"{a}: {x}" for a in answers for x in it.get("counter", {}).get(a, [])]
            if ev:
                mag = max((abs(float(x.split("=")[1])) for x in ev if "=" in x), default=0.0)
                cs.append((-hero_pick.get(it["id"], 0.0), -mag, it["cost"], it["id"], it["name"], sorted(ev)))
        cs.sort()
        top = [(iid, nm, ev) for _, _, _, iid, nm, ev in cs[: pol["reaction_top_n"]]]
        out.append(Reaction(tag, by_tag[tag], top, "" if top else "no item in the game data answers this",
                            seen.get(tag)))
    return out




# ---------------------------------------------------------------------------------------------
def enemy_lifts(base, vs, items_by_id, pol=TEAM_POLICY):
    """Pure. Tier-normalised diff-in-diff per item vs ONE enemy (research 4.2 / 5.3).
    -> ({item_id: (lift, se, n_vs)}, filtered [(item_id, reason)])."""
    def tier_wr(rows):
        acc = {}
        for r in rows or []:
            it = items_by_id.get(r["item_id"])
            if it and 0 < (it.get("tier") or 0) <= pol["max_tier"] and r.get("matches"):
                a = acc.setdefault(it["tier"], [0, 0])
                a[0] += r["wins"]
                a[1] += r["matches"]
        return {t: w / n for t, (w, n) in acc.items() if n}
    tb, tv = tier_wr(base), tier_wr(vs)
    b = {r["item_id"]: r for r in base or []}
    out, filtered = {}, []
    for r in vs or []:
        iid = r["item_id"]
        it = items_by_id.get(iid)
        if it is None or not (0 < (it.get("tier") or 0) <= pol["max_tier"]):
            filtered.append((iid, "not a normal-mode item"))
            continue
        rb = b.get(iid)
        if not rb or not rb.get("matches") or not r.get("matches"):
            filtered.append((iid, "no baseline row"))
            continue
        t = it["tier"]
        p, pb = r["wins"] / r["matches"], rb["wins"] / rb["matches"]
        lift = (p - tv[t]) - (pb - tb[t])
        se = (pol["deff"] * (max(p * (1 - p), 1e-4) / r["matches"] + max(pb * (1 - pb), 1e-4) / rb["matches"])) ** 0.5
        out[iid] = (lift, se, r["matches"])
    return out, filtered


def shrink_to_all(band, allr, k):
    """Rank-band estimates shrunk toward all-rank: (n_b L_b + k L_all)/(n_b + k); se from the band.
    band/allr: {item: (lift, se, n)}."""
    out = {}
    for iid, (lb, se, nb) in band.items():
        if iid in allr:
            out[iid] = ((nb * lb + k * allr[iid][0]) / (nb + k), se, nb)
        else:
            out[iid] = (lb * nb / (nb + k), se, nb)
    return out


def _trigger_rank(trigger, own):
    """Anti-heal delivered by your own damage type first (research 4.2), 'any' (actives) next."""
    return 0 if trigger == own else 1 if trigger == "any" else 2


@dataclass
class TeamCounter:
    item_id: int
    name: str
    status: str = "proposed"          # proposed | boosted | vetoed | dropped
    reasons: list = field(default_factory=list)    # [(source, detail)] source: research | rule | baseline
    evidence: dict = field(default_factory=dict)   # enemy -> (lift_pp, se_pp, n, z)
    veto: list = field(default_factory=list)       # veto / drop reasons
    best_lift_pp: float = 0.0
    research_lift_pp: float = 0.0
    anti_heal: bool = False
    expert_score: float = 0.0         # sum over enemies of weight (laner / threat) x answer priority
    expert_short: str = None          # e.g. "Haze Bullet Dance 3.5s" (heaviest expert reason)
    caveats: list = field(default_factory=list)    # data against it vs enemies it is NOT aimed at

    def basis(self):
        """Honest label of why this item is listed, strongest basis first:
        'data +2.1pp' | 'expert: Abrams Siphon Life 70%' | 'research +2.0pp' | 'rule' | 'baseline'."""
        src = [s for s, _ in self.reasons]
        parts = []
        if self.status == "boosted":
            parts.append(f"data +{self.best_lift_pp:.1f}pp")
        if "expert" in src:
            parts.append("expert: " + (self.expert_short or _short_reason(next(d for s, d in self.reasons if s == "expert"))))
        if "research" in src and self.status != "boosted":
            parts.append(f"research {self.research_lift_pp:+.1f}pp" if self.research_lift_pp else "research")
        if not parts:
            parts.append("rule" if "rule" in src else "baseline" if "baseline" in src else "proposal")
        return " + ".join(parts)


def _short_reason(detail):
    """'vs Haze: Bullet Dance: Duration 3.5s -> bullet immunity ...' -> 'Haze Bullet Dance Duration 3.5s'."""
    head = str(detail).split(" -> ")[0]
    head = head[3:] if head.startswith("vs ") else head
    return head.replace(": ", " ").replace('"', "")


def _veto_enemy(reason):
    """'data -2.1pp vs Wraith (z=..)' / 'research: avoid vs Wraith' -> 'Wraith' (None: not about one enemy)."""
    return reason.split(" vs ", 1)[1].split(" (")[0] if " vs " in reason else None


def gate(lift, se, n, pol):
    """-> +1 boost, -1 veto, 0 inconclusive (n >= counter_min_n, |z| >= 3, |lift| >= 1pp)."""
    if n < pol["counter_min_n"] or se <= 0:
        return 0
    z, pp = lift / se, lift * 100
    if z >= pol["counter_min_abs_z"] and pp >= pol["counter_min_abs_lift_pp"]:
        return 1
    if z <= -pol["counter_min_abs_z"] and pp <= -pol["counter_min_abs_lift_pp"]:
        return -1
    return 0


def decide_counters(proposals, lifts, avoid, facts, main_cat, ally_antiheal=None, names=None, pol=TEAM_POLICY,
                    expert=None):
    """Pure. proposals: {item_id: [(source, detail, research_lift_pp)]}; lifts: {enemy_id: {item: (lift, se, n)}};
    avoid: {item_id: [reason]}; expert: {item_id: {"score", "short", "targets"}} (expertcounters.proposals).
    An item the expert layer aims at enemy A is vetoed by data about A (that proposal never arrives here:
    it is dropped per enemy first) - data about a DIFFERENT enemy B only becomes a caveat on it.
    -> (counters ranked, vetoed/dropped list, data_only boosts)."""
    names, expert = names or {}, expert or {}
    items = facts["items"]
    out = {}
    for iid, props in proposals.items():
        it = items.get(str(iid))
        if not it:
            continue
        tc = TeamCounter(iid, it["name"], reasons=[(s, d) for s, d, _ in props],
                         research_lift_pp=max((x for *_, x in props if x), default=0.0),
                         anti_heal="anti_heal" in it.get("counter", {}),
                         expert_score=(expert.get(iid) or {}).get("score", 0.0),
                         expert_short=(expert.get(iid) or {}).get("short"))
        for e, lf in sorted(lifts.items(), key=lambda kv: str(kv[0])):
            if iid not in lf:
                continue
            lift, se, n = lf[iid]
            g = gate(lift, se, n, pol)
            tc.evidence[names.get(e, str(e))] = (round(lift * 100, 2), round(se * 100, 2), n,
                                                 round(lift / se, 1) if se else 0.0)
            if g > 0:
                tc.best_lift_pp = max(tc.best_lift_pp, lift * 100)
            elif g < 0:
                tc.veto.append(f"data {lift * 100:+.1f}pp vs {names.get(e, e)} (z={lift / se:.1f}, n={n})")
        tc.veto += avoid.get(iid, [])
        targets = (expert.get(iid) or {}).get("targets")
        if targets:
            hard = [v for v in tc.veto if _veto_enemy(v) is None or _veto_enemy(v) in targets]
            tc.caveats, tc.veto = [v for v in tc.veto if v not in hard], hard
        tc.status = "vetoed" if tc.veto else ("boosted" if tc.best_lift_pp > 0 else "proposed")
        out[iid] = tc
    keep = [t for t in out.values() if t.status != "vetoed"]
    # anti-heal: at most one per team, delivered by your own damage type
    ah = [t for t in keep if t.anti_heal]
    if ah:
        own = "spirit" if main_cat == "spirit" else "bullet"
        if ally_antiheal:
            winner = None
        else:
            winner = min(ah, key=lambda t: (t.status != "boosted", -t.best_lift_pp,
                                            _trigger_rank(items[str(t.item_id)]["trigger"], own), -t.expert_score,
                                            items[str(t.item_id)]["cost"], t.item_id))
        for t in ah:
            if t is not winner:
                t.status = "dropped"
                t.veto.append(f"ally has {ally_antiheal}" if ally_antiheal else
                              f"one anti-heal per team (reductions multiply; {winner.name} chosen)")
    def weight(t):
        return t.expert_score + pol.get("research_pp_weight", 0.0) * max(t.research_lift_pp, 0.0)
    ranked = sorted((t for t in keep if t.status in ("boosted", "proposed")),
                    key=lambda t: (t.status != "boosted", -t.best_lift_pp, -weight(t),
                                   not any(s == "research" for s, _ in t.reasons), -t.research_lift_pp,
                                   all(s == "baseline" for s, _ in t.reasons), t.item_id))
    rejected = sorted((t for t in out.values() if t.status in ("vetoed", "dropped")), key=lambda t: t.item_id)
    data_only = []
    for e, lf in lifts.items():
        for iid, (lift, se, n) in lf.items():
            if iid not in out and str(iid) in items and gate(lift, se, n, pol) > 0:
                data_only.append((items[str(iid)]["name"], names.get(e, str(e)), round(lift * 100, 2)))
    top = ranked[: pol["max_counters"]]
    top += [t for t in ranked[pol["max_counters"]:] if t.anti_heal]   # the team's one anti-heal always shown
    return top, rejected, sorted(data_only, key=lambda x: -x[2])


@dataclass
class TeamIntel:
    hero: str
    hero_id: int = None
    matchups: list = field(default_factory=list)
    threats: list = field(default_factory=list)
    team_counters: list = field(default_factory=list)   # TeamCounter (boosted first)
    vetoed: list = field(default_factory=list)          # TeamCounter vetoed / dropped, with reasons
    data_counters: list = field(default_factory=list)   # TeamPick (FDR aggregate, information only)
    data_weak: list = field(default_factory=list)
    data_only: list = field(default_factory=list)       # (item, enemy, lift_pp) data-gated but unproposed
    avoid: dict = field(default_factory=dict)           # item_id -> reasons (research avoid + data vetoes, any item)
    item_reactions: list = field(default_factory=list)
    expert: list = field(default_factory=list)          # per enemy: tags + evidence, picks, dropped (with why)
    filtered: list = field(default_factory=list)        # (item_id, scope, reason)
    hero_item_rows: list = None
    hero_flow: dict = None
    hero_matches: int = 0
    main_category: str = None
    patch_min_unix: int = None
    ok: bool = True
    scored: bool = False
    note: str = ""

    @property
    def team_weak(self):
        return self.data_weak

    def lines(self, max_items=4):
        out = []
        if self.threats:
            out.append("threats: " + ", ".join(
                f"{m.enemy} {m.wr * 100:.0f}%" + ("!" if m.clear else "") for m in self.threats[:3]))
        if self.team_counters:
            def fmt(t):
                weak = sorted({_veto_enemy(v) for v in t.caveats if _veto_enemy(v)})
                return f"{t.name} ({t.basis()}" + (f"; data: weak vs {', '.join(weak)}" if weak else "") + ")"
            shown = self.team_counters[:max_items]
            shown += [t for t in self.team_counters[max_items:] if t.anti_heal]
            out.append("COUNTER: " + ", ".join(fmt(t) for t in shown))
        elif self.scored:
            out.append("no counter items")
        av = [t for t in self.vetoed if t.status == "vetoed"]
        if av:
            def why(t):
                vs = sorted({v.split(" vs ")[-1].split(" (")[0] for v in t.veto if " vs " in v})
                pro = ["expert: " + _short_reason(d) for s, d in t.reasons if s == "expert"] or \
                      [d for s, d in t.reasons if s == "research"]
                return t.name + (f" (vs {', '.join(vs)}" + (f"; though {pro[0]}" if pro else "") + ")" if vs else "")
            out.append("AVOID: " + ", ".join(why(t) for t in av[:3]))
        for r in self.item_reactions:
            src = ", ".join(sorted({f"{e}'s {i}" for e, i, _ in r.sources}))
            seen = f" as of {int(r.seen_at) // 60}:{int(r.seen_at) % 60:02d}" if r.seen_at is not None else ""
            rejected = {t.item_id for t in self.vetoed}
            shown = [n for i, n, _ in r.counters if i not in rejected]
            if r.tag == "healing":
                pick = next((t.name for t in self.team_counters if t.anti_heal), None)
                shown = [pick] if pick else []
            if shown:
                extra = " (one anti-heal per team)" if r.tag == "healing" else ""
                out.append(f"vs {r.tag.replace('_', ' ')} ({src}{seen}): " + ", ".join(shown) + extra)
            elif r.counters:
                out.append(f"vs {r.tag.replace('_', ' ')} ({src}{seen}): counters vetoed for this team")
            else:
                out.append(f"vs {r.tag.replace('_', ' ')} ({src}{seen}): {r.note}")
        out += self.expert_lines()
        if self.note:
            out.append(self.note)
        return out

    def expert_lines(self, detail=False, laners_only=False):
        """One line per enemy (lane opponents first): the expert picks with the ability evidence they
        answer, and what the data overrode. detail=True adds what the item does (shop / pre-match view)."""
        status = {t.item_id: t for t in list(self.team_counters) + list(self.vetoed)}
        out = []
        for e in sorted(self.expert, key=lambda e: not e["laner"]):
            if laners_only and not e["laner"]:
                continue
            bits = []
            for p in e["picks"]:
                t = status.get(p["item_id"])
                st = t.status if t else "proposed"
                if st == "dropped":            # the team's one anti-heal is another item
                    continue
                if st == "vetoed":
                    bits.append(f"not {p['item']} ({'; '.join(t.veto)[:80]})")
                    continue
                ev = p["detail"].split(": ", 1)[1] if detail else p["vs"]
                bits.append(f"{p['item']} [{ev}]" + (" (unverified)" if p["confidence"] != "H" and not detail else "")
                            + (f" data +{t.best_lift_pp:.1f}pp" if st == "boosted" else ""))
            bits += [f"not {item} ({why})" for item, why, *_ in e["dropped"][:2]]
            if not bits:
                bits = e["advice"][:1] or [e.get("note") or "no expert pick fits your hero"]
            out.append(f"vs {e['enemy']}{' (lane)' if e['laner'] else ''} expert: " + ", ".join(bits))
        return out


def _offline_fetch(url):
    raise ConnectionError("network disabled (mid-match): cache only")


def prefetch(gamedata, hero_ids="all", api=None, log=None, enemies=True, pol=TEAM_POLICY):
    """Warm the cache for the current patch (run pre-match / after each patch, never mid-match).
    hero_ids: "all" (hero-level queries for every hero) or a list (also every hero x enemy query).
    -> {"ok": n, "failed": n}."""
    log = log or NullLog()
    api = api or Api(log, INTEL_POLICY)
    facts = load_facts(gamedata)
    pol = team_policy(facts, pol)
    t0, badge = patch_min_unix(facts, pol), pol["min_average_badge"]
    all_ids = [h["id"] for h in gamedata["heroes"]]
    ids = all_ids if hero_ids == "all" else list(hero_ids)
    calls = [("analytics/hero-counter-stats", {}), ("analytics/hero-stats", {})]
    for h in ids:
        calls += [("analytics/item-stats", {"hero_ids": h}), ("analytics/item-flow-stats", {"hero_ids": h})]
        if enemies and hero_ids != "all":
            calls += [("analytics/item-stats", {"hero_ids": h, "enemy_hero_ids": e}) for e in all_ids if e != h]
    res = {"ok": 0, "failed": 0}
    for path, p in calls:
        ok = api.get(path, min_unix_timestamp=t0, min_average_badge=badge, **p) is not None
        res["ok" if ok else "failed"] += 1
    log.record("teamintel", "prefetch", **res, heroes=len(ids), min_unix=t0)
    return res


class TeamIntelService:
    def __init__(self, gamedata, api=None, log=None, pol=TEAM_POLICY, allow_network=True, installed_build=None,
                 expert="load"):
        self.gd = gamedata
        self.log = log or NullLog()
        self.facts = load_facts(gamedata)
        self.pol = team_policy(self.facts, pol)
        self.bpol = effective_policy(self.facts, BUILD_POLICY)
        self.api = api or Api(self.log, INTEL_POLICY, fetch=None if allow_network else _offline_fetch)
        self.installed_build = installed_build
        self.heroes = {h["id"]: h["name"] for h in gamedata["heroes"]}
        self.items = {i["id"]: i for i in gamedata["items"]}
        self.expert = load_table() if expert == "load" else expert
        self.expert_pol = EXPERT_POLICY

    def _get(self, path, ages, **params):
        data, age, stale = self.api.get_meta(path, **params) if hasattr(self.api, "get_meta") \
            else (self.api.get(path, **params), None, False)
        if stale and age is not None:
            ages.append(age)
        return data

    def _research_proposals(self, enemy_ids):
        """research counters_by_enemy_hero -> proposals + avoid vetoes (+ the same avoids keyed per enemy)."""
        r = research_for(self.facts) or {}
        table = r.get("counters_by_enemy_hero") or {}
        by_name = {it["name"]: it["id"] for it in self.facts["items"].values()}
        props, avoid, avoid_vs = {}, {}, {}
        for e in enemy_ids:
            row = table.get(self.heroes.get(e, ""))
            if not row:
                continue
            for rec in row.get("recommend", []):
                iid = by_name.get(rec["item"])
                if iid is not None:
                    props.setdefault(iid, []).append(
                        ("research", f"vs {self.heroes[e]} {rec['lift_pp']:+.1f}pp ({rec.get('scope', '?')})",
                         rec.get("lift_pp", 0.0)))
            for nm in row.get("avoid", []):
                iid = by_name.get(nm)
                if iid is not None:
                    avoid.setdefault(iid, []).append(f"research: avoid vs {self.heroes[e]}")
                    avoid_vs[(iid, e)] = f"research data: avoid vs {self.heroes[e]}"
        return props, avoid, avoid_vs

    def analyze(self, hero_id, enemy_ids, laner_ids=(), enemy_items=None, ally_items=None, match_time_s=None):
        pol, badge = self.pol, self.pol["min_average_badge"]
        res = TeamIntel(self.heroes.get(hero_id, str(hero_id)), hero_id)
        probs = validate(self.facts, self.installed_build)
        if probs:
            res.ok, res.note = False, "NOT RECOMMENDING: " + "; ".join(probs)
            return res
        enemy_ids = [e for e in dict.fromkeys(enemy_ids or []) if e != hero_id]
        if not enemy_ids:
            res.note = "no enemies set"
            return res
        ages, notes = [], []
        t0 = patch_min_unix(self.facts, pol)
        res.patch_min_unix = t0
        if t0 is None:
            notes.append("patch boundary unknown for this build: API default window (mixes patches)")

        def finish():
            if ages:
                notes.append(f"cached {int(max(ages) // 86400)}d ago (offline)")
            if res.filtered:
                reasons = {}
                for _, _, why in res.filtered:
                    k = why.split(" ")[0]
                    reasons[k] = reasons.get(k, 0) + 1
                self.log.record("teamintel", "items_filtered", hero=hero_id, counts=reasons,
                                items=[list(x) for x in res.filtered[:400]])
            res.note = "; ".join(x for x in [res.note] + notes if x)
            return res

        q = dict(min_unix_timestamp=t0)
        counters = self._get("analytics/hero-counter-stats", ages, **q) or []
        stats = self._get("analytics/hero-stats", ages, **q) or []
        hs = next((r for r in stats if r.get("hero_id") == hero_id), None)
        hero_wr_all = _wr(hs["wins"], hs["matches"]) if hs and hs.get("matches") else None
        base = self._get("analytics/item-stats", ages, hero_ids=hero_id, **q)
        res.hero_flow = self._get("analytics/item-flow-stats", ages, hero_ids=hero_id, **q)
        res.hero_item_rows, res.hero_matches = base, (hs or {}).get("matches", 0)
        if res.hero_flow:
            _, fl = flow_quality(res.hero_flow, self.facts, self.bpol)
            res.filtered += [(i, f"flow phase {c}", why) for i, c, why in fl]
        cands = rank_candidates(self.gd, base, res.hero_matches, None, self.bpol, self.facts, res.hero_flow)
        phase = phase_of(match_time_s, self.bpol) if match_time_s is not None else 0
        res.main_category, _, _ = main_category(cands, self.facts, phase, self.bpol, res.hero)
        hero_pick = {c.item_id: max(c.pick.values(), default=0.0) for c in cands}

        # 1. proposals
        ei = {}
        for e, v in (enemy_items or {}).items():
            ei[e] = v
        res.item_reactions = item_reactions(ei, self.facts, hero_pick, self.heroes, pol)
        props, avoid, harmful = self._research_proposals(enemy_ids)
        for rx in res.item_reactions:
            for iid, _nm, _ev in rx.counters:
                props.setdefault(iid, []).append(("rule", f"vs {rx.tag.replace('_', ' ')}", 0.0))
        ah = [it for it in self.facts["items"].values() if "anti_heal" in it.get("counter", {})]
        if ah:
            own = "spirit" if res.main_category == "spirit" else "bullet"
            best = min(ah, key=lambda it: (_trigger_rank(it["trigger"], own), -hero_pick.get(it["id"], 0.0),
                                           it["cost"], it["id"]))
            props.setdefault(best["id"], []).append(("baseline", "anti-heal, one per team", 0.0))
        ally_ah = None
        for raw in _unwrap_list(ally_items):
            it = next((x for x in self.facts["items"].values()
                       if str(raw).strip().lower() in (x["name"].lower(), str(x["id"]))), None)
            if it and "anti_heal" in it.get("counter", {}):
                ally_ah = it["name"]

        # matchups / threats
        laners = set(laner_ids or [])
        for e in enemy_ids:
            m = EnemyMatchup(e, self.heroes.get(e, str(e)), e in laners)
            row = next((r for r in counters if r["hero_id"] == hero_id and r["enemy_hero_id"] == e), None)
            if row and row.get("matches_played"):
                m.wr, m.n = row["wins"] / row["matches_played"], row["matches_played"]
            res.matchups.append(m)
        if hero_wr_all is not None:
            res.threats = rank_threats(res.matchups, hero_wr_all, pol)

        # 2. per-enemy data
        lifts, vs_by_enemy, missing = {}, {}, []
        if base is not None:
            base_b = None
            if badge:
                base_b = self._get("analytics/item-stats", ages, hero_ids=hero_id, min_average_badge=badge, **q)
            for m in res.matchups:
                rows = self._get("analytics/item-stats", ages, hero_ids=hero_id, enemy_hero_ids=m.enemy_id, **q)
                if rows is None:
                    missing.append(m.enemy)
                    continue
                lf, fl = enemy_lifts(base, rows, self.items, pol)
                res.filtered += [(i, f"vs {m.enemy}", why) for i, why in fl]
                if badge and base_b is not None:
                    rb = self._get("analytics/item-stats", ages, hero_ids=hero_id, enemy_hero_ids=m.enemy_id,
                                   min_average_badge=badge, **q)
                    if rb is not None:
                        lf = shrink_to_all(enemy_lifts(base_b, rb, self.items, pol)[0], lf, pol["k_rank_shrink"])
                lifts[m.enemy_id] = lf
                if m.wr is not None:
                    vs_by_enemy[m.enemy_id] = (rows, m.wr)
        else:
            notes.append("item stats unavailable: counters are proposals without data checks")
        if missing:
            notes.append("no data vs " + ", ".join(missing))
        # expert layer: after the per-enemy data, so a pick the data marks harmful vs THAT enemy is dropped
        for e, lf in lifts.items():
            for iid, (lift, se, n) in lf.items():
                if gate(lift, se, n, pol) < 0:
                    harmful[(iid, e)] = f"data {lift * 100:+.1f}pp vs {self.heroes.get(e, e)} (z={lift / se:.1f}, n={n})"
        rank = {m.enemy_id: (2 if m.clear else 1) for m in res.threats if m.delta is not None and m.delta < 0}
        ex_props, ex_meta, res.expert, ex_notes = expert_proposals(
            self.expert, self.facts, [(e, self.heroes.get(e, str(e))) for e in enemy_ids], res.main_category,
            laners, rank, harmful, self.expert_pol)
        for iid, ps in ex_props.items():
            props.setdefault(iid, []).extend(ps)
        notes += ex_notes
        res.team_counters, res.vetoed, res.data_only = decide_counters(
            props, lifts, avoid, self.facts, res.main_category, ally_ah, self.heroes, pol, ex_meta)
        # expert picks the per-enemy data overrode: keep them visible as vetoed, with the reason
        listed = set(props) | {t.item_id for t in res.vetoed}
        dropped = [(x["enemy"], i, w, d, iid) for x in res.expert for i, w, d, iid in x["dropped"]]
        by_id = {t.item_id: t for t in res.vetoed}
        for _enemy, item, why, detail, iid in dropped:
            if not detail:
                continue
            if iid in by_id:                      # already rejected (e.g. research proposal): show what was overridden
                by_id[iid].reasons.append(("expert", detail))
            elif iid not in listed:
                listed.add(iid)
                by_id[iid] = TeamCounter(iid, item, "vetoed", [("expert", detail)], veto=[why])
                res.vetoed.append(by_id[iid])
        if dropped:
            self.log.record("teamintel", "expert_dropped", hero=hero_id, items=[list(d[:3]) for d in dropped[:60]])
        res.scored = True
        res.avoid = {k: list(v) for k, v in avoid.items()}
        for e, lf in lifts.items():
            for iid, (lift, se, n) in lf.items():
                if gate(lift, se, n, pol) < 0:
                    res.avoid.setdefault(iid, []).append(
                        f"data {lift * 100:+.1f}pp vs {self.heroes.get(e, e)} (z={lift / se:.1f}, n={n})")
        for t in res.vetoed:
            if t.status == "vetoed":
                res.avoid.setdefault(t.item_id, list(t.veto))
        if vs_by_enemy and hero_wr_all is not None:
            weights = {e: (pol["laner_weight"] if e in laners else 1.0) for e in vs_by_enemy}
            picks = combine_team(base, vs_by_enemy, hero_wr_all, res.hero_matches, self.items, weights, pol,
                                 self.heroes)
            res.data_counters, res.data_weak = classify_team(picks, pol)
        if hero_wr_all is None and base is None:
            res.ok = False
            notes.append("team intel data unavailable (offline / no data)")
        return finish()

    def analyze_async(self, hero_id, enemy_ids, callback, laner_ids=(), enemy_items=None, ally_items=None,
                      match_time_s=None):
        def run():
            try:
                callback(self.analyze(hero_id, enemy_ids, laner_ids, enemy_items, ally_items, match_time_s))
            except Exception as e:
                self.log.record("teamintel", "analyze_crashed", error=repr(e)[:300])
                callback(TeamIntel(self.heroes.get(hero_id, "?"), hero_id, ok=False, note="team intel error (logged)"))
        threading.Thread(target=run, daemon=True).start()


def _unwrap_list(x):
    if isinstance(x, Obs):
        x = x.value
    if isinstance(x, dict):
        return [i for v in x.values() for i in (v.value if isinstance(v, Obs) else v or [])]
    return list(x or [])
