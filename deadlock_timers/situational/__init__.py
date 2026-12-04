"""Situational build advisor: "which item should I buy NOW, in THIS game?"

    adv = SituationalAdvisor(gamedata)                 # loads data/situational/hero_<id>.json lazily
    advice = adv.rank("Infernus", {"match_time": 612, "souls": 3300, "owned_items": [...],
                                   "enemy_heroes": [...], "enemy_items": {"Haze": [...]} or None,
                                   "lead": -1800 or None, "lane_opponents": [...]})

Pure Python, no network, instant (a few linear terms per item) - safe to call from the overlay.
The model files are trained offline by situational.model from situational.dataset (see those modules
and research/situational.md for method, guards and the backtest).

context keys (all optional; missing ones degrade, never crash):
  match_time      seconds
  souls           spendable souls (HUD). None -> affordability is not filtered and the timing term
                  (own net worth = souls + held items) is skipped (said in `last_note`)
  owned_items     names / ids / class names of held items
  enemy_heroes    names / ids of the enemy team (lane_opponents are merged in)
  enemy_items     {enemy hero: [items]} for the enemies whose items were seen (Tab), or None.
                  Unseen enemies count as the training average.
  lead            your team's net-worth lead in souls PER PLAYER (team total difference / 6), or None
  team_intel      teamintel.TeamIntel (optional): used for the labelled buildplan fallback
  candidates      [buildplan.Candidate] (optional): same purpose

Every ItemAdvice says where it comes from:
  source "situational"          model estimate. basis "win": the LOWER bound of the win uplift is above 0
                                in this context -> `recommended`, confidence high/medium, ranked first.
                                basis "mvp": only the MVP uplift's lower bound is above 0 -> listed as
                                MVP-leaning, confidence low, NOT `recommended` (did not hold up out of sample)
  source "fallback:buildplan"   no model / no situational edge: buildplan value ranking (not an uplift claim)
  source "fallback:popular"     no buildplan data either: most bought at this net worth
Uplifts are percentage points of P(win) / P(MVP) versus what players in similar situations bought
instead - adjusted associations from observational data, not guaranteed causal effects.
"""
import math
from dataclasses import dataclass

from ..failures import NullLog

ADVISOR_POLICY = {
    "version": "2026-11-29a",
    "top_n": 5,
    "why_terms": 2,
}
TAG_WORDS = {"healing": "healing", "spirit_damage": "spirit-damage", "bullet_damage": "gun-damage",
             "crowd_control": "CC", "invisibility": "invisible", "barrier": "barrier"}


@dataclass
class ItemAdvice:
    item: str
    item_id: int
    price: int                    # what it costs you now (held components deducted)
    win_uplift: float = None      # pp, shrunk estimate in this context
    win_lb: float = None          # pp, lower bound
    mvp_uplift: float = None
    mvp_lb: float = None
    n: int = 0                    # purchases behind the estimate...
    players: int = 0              # ...by this many distinct players
    why: str = ""
    confidence: str = "none"      # high | medium | low | none (fallback)
    source: str = "situational"
    recommended: bool = False     # True only for basis "win"
    basis: str = ""               # "win": win lower bound > 0 | "mvp": only the MVP lower bound is > 0
    score: float = 0.0

    @property
    def support(self):
        return self.n, self.players

    def line(self):
        if self.source != "situational" or self.win_uplift is None:
            return f"{self.item} {self.price} ({self.why})"
        return (f"{self.item} {self.price}: win {self.win_uplift:+.1f}pp (≥{self.win_lb:+.1f}), "
                f"MVP {self.mvp_uplift:+.1f}pp (≥{self.mvp_lb:+.1f}), {self.why}, n={self.n}/{self.players} players")


class SituationalAdvisor:
    def __init__(self, gamedata, models_dir=None, log=None, pol=ADVISOR_POLICY):
        from ..buildplan import load_facts
        self.gd, self.dir, self.log, self.pol = gamedata, models_dir, log or NullLog(), pol
        self.facts = load_facts(gamedata)
        self.heroes = {h["id"]: h["name"] for h in gamedata.get("heroes", [])}
        self._hero_by = {n.lower(): i for i, n in self.heroes.items()}
        self._item_by = {}
        for it in self.facts.get("items", {}).values():
            for k in (str(it["id"]), it["name"].lower(), (it.get("class") or "").lower()):
                if k:
                    self._item_by[k] = it["id"]
        self._models = {}
        self.last_note = ""

    # ------------------------------------------------------------------ resolving
    def hero_id(self, h):
        if isinstance(h, int):
            return h if h in self.heroes else None
        s = str(h or "").strip().lower()
        return self._hero_by.get(s, int(s) if s.isdigit() and int(s) in self.heroes else None)

    def item_ids(self, xs):
        out = []
        for x in xs or []:
            i = self._item_by.get(str(getattr(x, "value", x)).strip().lower())
            if i is not None:
                out.append(i)
        return out

    def model(self, hero_id):
        if hero_id not in self._models:
            from .model import load
            m = load(hero_id, self.dir)
            if m is None:
                self.log.record("situational", "no_model", hero=hero_id)
            self._models[hero_id] = m
        return self._models[hero_id]

    def coverage(self):
        """{hero name: None | {matches, players, items, significant}} for every selectable hero."""
        out = {}
        for hid, nm in sorted(self.heroes.items(), key=lambda kv: kv[1]):
            m = self.model(hid)
            out[nm] = None if m is None else {"matches": m["data"]["matches"], "players": m["data"]["players"],
                                               "items": len(m["items"]), "significant": m["data"]["significant"]}
        return out

    # ------------------------------------------------------------------ context -> z
    def _context_z(self, m, ctx, notes):
        """-> {term name: centred value} for the terms that are KNOWN live; unknown ones are absent
        (contribute 0 = the training-average context)."""
        z = {}
        zm = m["zmean"]
        lead = ctx.get("lead")
        if lead is not None:
            c = m.get("lead_clip_k", 6.0)
            z["lead"] = max(-c, min(c, float(lead) / 1000.0)) - zm.get("lead", 0.0)
        else:
            notes.append("lead unknown")
        enemies = [self.hero_id(e) for e in list(ctx.get("enemy_heroes") or []) + list(ctx.get("lane_opponents") or [])]
        enemies = [e for e in dict.fromkeys(enemies) if e is not None][:6]
        if enemies:
            known = sum(zm.get(f"enemy:{e}", 0.0) for e in enemies)
            rest = max(0.0, 6 - len(enemies)) / max(6 - known, 1e-9)       # unknown slots: expected presence
            for k, mu in zm.items():
                if k.startswith("enemy:"):
                    z[k] = (1.0 - mu) if int(k[6:]) in enemies else (mu * rest - mu)
        else:
            notes.append("enemy heroes unknown")
        ei = ctx.get("enemy_items")
        if ei:
            items = self.facts["items"]
            seen = 0
            counts = {}
            for hero, held in ei.items():
                held = getattr(held, "value", held)
                if held is None:
                    continue
                seen += 1
                tags = set()
                for i in self.item_ids(held):
                    tags.update(items[str(i)].get("threat", {}))
                for t in tags:
                    counts[t] = counts.get(t, 0) + 1
            if seen:
                unseen = max(0, 6 - seen)
                for k, mu in zm.items():
                    if k.startswith("tag:"):
                        z[k] = counts.get(k[4:], 0) + unseen * mu / 6.0 - mu
                if unseen:
                    notes.append(f"items seen for {seen}/6 enemies")
            else:
                notes.append("enemy items unknown")
        else:
            notes.append("enemy items unknown")
        self._raw = {"lead": lead, "enemies": enemies,
                     "tags": {k[4:]: z[k] + zm[k] for k in z if k.startswith("tag:")}}
        return z

    def _why(self, contribs):
        out = []
        for term, c in sorted(contribs, key=lambda x: -x[1])[: self.pol["why_terms"]]:
            if c <= 0:
                continue
            if term == "nw":
                out.append("earlier than most buy it" if (self._znw or 0) < 0 else "later than most buy it")
            elif term == "lead":
                lead = self._raw["lead"]
                out.append(f"when {'behind' if lead < 0 else 'ahead'} {abs(lead) / 1000:.1f}k")
            elif term.startswith("tag:"):
                n = self._raw["tags"].get(term[4:], 0)
                word = TAG_WORDS.get(term[4:], term[4:])
                out.append(f"vs {n:.0f} {word} enemies" if n >= 0.5 else f"no {word} enemies yet")
            elif term.startswith("enemy:"):
                h = int(term[6:])
                out.append(f"vs {self.heroes.get(h, h)}" if h in self._raw["enemies"] else f"no {self.heroes.get(h, h)}")
        return ", ".join(out)

    def _score(self, m, it, z, nw=None):
        """-> {outcome: (uplift_pp, lb_pp, contribs, sig_used)} - same formula as model.score_rows."""
        out = {}
        z = dict(z)
        if nw is not None and it.get("nw_med"):
            c = m.get("nw_clip", 1.0)
            z["nw"] = max(-c, min(c, math.log(max(nw, 300.0) / max(it["nw_med"], 300.0))))
        self._znw = z.get("nw")
        for o in ("win", "mvp"):
            b = it["main"].get(o)
            u = b[0] if b else 0.0
            v = b[1] ** 2 if b else 0.0
            sig = bool(b and b[3])
            contribs = []
            for t in it["terms"]:
                if t[0] != o or t[1] not in z:
                    continue
                c = t[2] * z[t[1]]
                u += c
                v += (t[3] * z[t[1]]) ** 2
                contribs.append((t[1], c))
                sig = sig or c > 0
            out[o] = (u, u - m.get("lb_z", 1.645) * math.sqrt(v), contribs, sig)
        return out

    # ------------------------------------------------------------------ ranking
    def _price(self, iid, owned):
        it = self.facts["items"][str(iid)]
        return it["cost"] - sum(self.facts["items"][str(c)]["cost"] for c in it["components"] if c in owned)

    def rank(self, hero, context=None, top_n=None):
        """-> [ItemAdvice] best first (recommended situational picks, then labelled fallback picks).
        self.last_note explains what was (not) known."""
        ctx = context or {}
        top_n = top_n or self.pol["top_n"]
        notes = []
        hid = self.hero_id(hero)
        if hid is None or not self.facts.get("items"):
            self.last_note = "unknown hero" if hid is None else "no item data"
            return []
        owned = set(self.item_ids(getattr(ctx.get("owned_items"), "value", ctx.get("owned_items"))))
        souls = getattr(ctx.get("souls"), "value", ctx.get("souls"))
        if souls is None:
            notes.append("souls unknown: not filtered by price")

        def ok(iid):
            return iid not in owned and str(iid) in self.facts["items"] and (
                souls is None or self._price(iid, owned) <= souls)

        out = []
        m = self.model(hid)
        if m is None:
            notes.append(f"no situational model for {self.heroes[hid]} yet")
        else:
            try:
                z = self._context_z(m, ctx, notes)
                nw = None if souls is None else souls + sum(self.facts["items"][str(i)]["cost"] for i in owned)
                for k, it in m["items"].items():
                    iid = int(k)
                    if not ok(iid):
                        continue
                    s = self._score(m, it, z, nw)
                    (wu, wl, wc, wsig), (mu, ml, mc, msig) = s["win"], s["mvp"]
                    me = m.get("min_effect_pp", 0.5)
                    by_win = wl > 0 and wu >= me
                    by_mvp = ml > 0 and mu >= me and wu >= 0
                    if not (by_win or by_mvp):
                        continue
                    why = self._why(wc if by_win else mc) or "in most situations"
                    if by_win:
                        conf = "high" if wsig else "medium"
                    else:      # MVP edge without a win edge: on held-out matches these did NOT reliably pay off
                        conf, why = "low", "MVP-leaning only, win effect unclear; " + why   # (research/situational.md)
                    out.append(ItemAdvice(self.facts["items"][k]["name"], iid, self._price(iid, owned),
                                          round(wu, 2), round(wl, 2), round(mu, 2), round(ml, 2), it["n"], it["players"],
                                          why, conf, "situational", by_win, "win" if by_win else "mvp",
                                          round((100 if by_win else 0) + wl + m.get("mvp_weight", 0.5) * ml, 3)))
            except Exception as e:                       # a broken model file must never take the overlay down
                self.log.record("situational", "score_failed", hero=hid, error=repr(e)[:300])
                notes.append("situational model error (logged)")
                out = []
            out.sort(key=lambda a: (-a.score, a.item_id))
            if not any(a.recommended for a in out) and "error" not in " ".join(notes):
                notes.append("no item has a clear situational edge here")
        if len(out) < top_n:
            have = {a.item_id for a in out}
            for a in self._fallback(hid, ctx, m, owned, souls, ok):
                if a.item_id not in have:
                    out.append(a)
                    have.add(a.item_id)
                if len(out) >= top_n:
                    break
        self.last_note = "; ".join(notes)
        return out[:top_n]

    def _fallback(self, hid, ctx, m, owned, souls, ok):
        """Labelled non-situational ranking: buildplan value (team intel / cached item flow) -> popularity."""
        out = []
        try:
            from .. import buildplan as bp
            cands = ctx.get("candidates")
            if cands is None and ctx.get("team_intel") is not None:
                cands = bp.rank_candidates(self.gd, team=ctx["team_intel"], facts=self.facts)
            if cands:
                pol = bp.effective_policy(self.facts, bp.BUILD_POLICY)
                phase = bp.phase_of(ctx.get("match_time") or 0, pol)
                scored = []
                for c in cands:
                    if ok(c.item_id):
                        cost = self.facts["items"][str(c.item_id)]["cost"]
                        scored.append((-c.value(cost, phase, pol) / cost, c.item_id, c))
                for _, iid, c in sorted(scored, key=lambda x: x[:2]):
                    out.append(ItemAdvice(self.facts["items"][str(iid)]["name"], iid, self._price(iid, owned),
                                          why=c.why or "build value", source="fallback:buildplan"))
        except Exception as e:
            self.log.record("situational", "fallback_failed", hero=hid, error=repr(e)[:300])
        if not out and m is not None:
            nw = (souls or 0) + sum(self.facts["items"][str(i)]["cost"] for i in owned)
            b = max(0, sum(1 for x in m["nw_buckets"] if nw >= x) - 1)
            for iid, share in m["popular"][min(b, len(m["popular"]) - 1)]:
                if ok(iid):
                    out.append(ItemAdvice(self.facts["items"][str(iid)]["name"], iid, self._price(iid, owned),
                                          why=f"bought here by {share * 100:.0f}% of players", source="fallback:popular"))
        return out


def card_line(advice):
    """One line for the in-game card, or "" - only a recommended pick with a WIN edge earns screen space
    (attention budget: fallbacks are already covered by the build plan row; MVP-only picks failed to
    show a win benefit on held-out matches, so they stay in the control center)."""
    a = next((x for x in advice or [] if x.recommended), None)
    if a is None:
        return ""
    return f"Situational: {a.item} {a.price} · win {a.win_uplift:+.1f}pp (≥{a.win_lb:+.1f}) · {a.why}"
