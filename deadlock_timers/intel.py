"""Matchup intel: win rates when laning vs your opponents + counter items.

Runs PRE-MATCH (or in a background thread) - never in the overlay tick.
Data: api.deadlock-api.com analytics (crowd data from ~600k matches/day).

Counter-item scoring (why not just "highest win rate"):
  Raw item win rate is confounded - teams that are already winning buy more
  and pricier items. We cancel most of that by comparing the SAME item for the
  SAME hero with and without the enemy laner present:

      lift = (WR_item|vs - WR_hero|vs) - (WR_item|all - WR_hero|all)

  i.e. "how much more does this item help *in this matchup* than it usually
  does". Both terms carry the same wealth bias, so it largely subtracts out.
  WR_hero|vs and the "vs" item stats come from the SAME enemy set (enemies
  that have a counter-stats row), so the two halves describe one population.

  Significance: SE(lift) = sqrt(p_vs(1-p_vs)/n_vs + p_b(1-p_b)/n_b). The lift
  is shrunk toward 0 by lift * n/(n+k). Because ~40 items are tested per
  query, a fixed z=1.28 would yield ~4 false BUY + ~4 false WEAK under pure
  noise; an item is shown only if it survives Benjamini-Hochberg FDR control
  (q = INTEL_POLICY.fdr_q, per side) over the m eligible candidates AND has a
  practical effect |lift| >= min_effect. (lb/ub shown for ranking use a
  Bonferroni z = Phi^-1(1 - alpha/m).) Nothing survives ->
  "no clear counter items" (an honest answer, not a failure).

  Candidates: bought before max_bought_s, bought by this hero in >=
  min_pick_rate of games (real builds - off-meta picks carry selection bias
  the lift cannot remove), and tier <= max_tier (lane-phase affordable).
  RESIDUAL BIAS: the subtraction only cancels wealth bias that is the same
  with and without this enemy. If the matchup itself shifts how rich you are
  when you buy an item (e.g. a losing lane delays a T3), the lift still
  carries part of that; capping tier keeps us to items most players afford
  in lane, where that effect is smallest. Treat lifts as hints, not causes.
"""
import hashlib
import json
import os
import threading
import time
from statistics import NormalDist
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path

from .failures import NullLog

API = "https://api.deadlock-api.com/v1/"

INTEL_POLICY = {
    "version": "2026-11-28b",
    "cache_ttl_s": 24 * 3600,
    "max_stale_s": 7 * 24 * 3600,  # offline: older cache than this is treated as missing
    "timeout_s": 25,
    "min_matches_vs": 150,       # item must have this many matches in the matchup
    "min_pick_rate": 0.02,       # item must be bought in >=2% of this hero's games (real builds only)
    "shrink_k": 300,             # lift * n/(n+k)
    "alpha": 0.10,               # Bonferroni alpha for the displayed confidence bounds (lb/ub)
    "fdr_q": 0.10,               # Benjamini-Hochberg: at most ~10% of shown BUY (and WEAK) items are false
    "min_effect": 0.005,         # |lift| must be >= 0.5 WR points to be worth a slot
    "max_tier": 3,               # BUY/WEAK candidates: lane-phase affordable items only
    "max_bought_s": 1200,        # only purchases before 20:00 (lane/early-mid relevant)
    "top_n": 6,
    "min_average_badge": None,   # e.g. 70 to only use Phantom+ matches; None = all ranks
    "spike_min_tier": 3,         # enemy power spikes: their most-bought tier>=3 (real power) items...
    "spike_min_pick_rate": 0.25, # ...bought in >=25% of their games...
    "spike_max_buy_s": 1500,     # ...on average before 25:00 (rows fetched WITHOUT a buy-time cap)
    "spike_top_n": 2,
}


def _cache_dir():
    base = Path(os.environ["LOCALAPPDATA"]) if os.name == "nt" else Path.home() / ".cache"
    d = base / "deadlock-timers" / "api-cache"
    d.mkdir(parents=True, exist_ok=True)
    return d


class Api:
    """GET with on-disk cache. Offline or failing -> stale cache, else None."""

    def __init__(self, log=None, pol=INTEL_POLICY, fetch=None, cache_dir=None):
        self.log, self.pol = log or NullLog(), pol
        self._fetch = fetch or self._http
        self.cache_dir = Path(cache_dir) if cache_dir else _cache_dir()
        self._tls = threading.local()

    def _http(self, url):
        """GET with the API's documented back-off: 429/503 -> honour Retry-After
        (max 2 retries); 504 (query timeout) is not retried - it keeps failing."""
        import urllib.error
        for attempt in range(3):
            req = urllib.request.Request(url, headers={"User-Agent": "deadlock-timers/1"})
            try:
                with urllib.request.urlopen(req, timeout=self.pol["timeout_s"]) as r:
                    return json.load(r)
            except urllib.error.HTTPError as e:
                if e.code in (429, 503) and attempt < 2:
                    self.log.record("intel", f"http_{e.code}_retry", url=url)
                    time.sleep(min(10.0, float(e.headers.get("Retry-After") or 1)))
                    continue
                raise

    def get(self, path, **params):
        """Data or None. Side channel: self.last_age_s / self.last_stale describe
        what was returned (per thread). Use get_meta() for an explicit tuple."""
        data, age, stale = self.get_meta(path, **params)
        return data

    @property
    def last_age_s(self):
        return getattr(self._tls, "age", None)

    @property
    def last_stale(self):
        return getattr(self._tls, "stale", False)

    def get_meta(self, path, **params):
        """-> (data | None, age_s | None, stale). stale=True means the fetch failed
        and an expired cache copy (younger than max_stale_s) was served."""
        data, age, stale = self._get(path, params)
        self._tls.age, self._tls.stale = age, stale
        return data, age, stale

    def _read(self, f):
        try:
            return json.loads(f.read_text())
        except (OSError, ValueError):
            return None

    def _get(self, path, params):
        params = {k: v for k, v in params.items() if v is not None}
        url = API + path + ("?" + urllib.parse.urlencode(sorted(params.items())) if params else "")
        f = self.cache_dir / (hashlib.sha1(url.encode()).hexdigest() + ".json")
        age = (time.time() - f.stat().st_mtime) if f.exists() else None
        if age is not None and age < self.pol["cache_ttl_s"]:
            data = self._read(f)
            if data is not None:
                return data, age, False
        try:
            data = self._fetch(url)
        except Exception as e:
            self.log.record("intel", "fetch_failed", url=url, error=repr(e)[:300])
            if age is None:
                return None, None, False
            if age > self.pol["max_stale_s"]:
                self.log.record("intel", "stale_cache_too_old", url=url, age_s=int(age))
                return None, None, False
            data = self._read(f)
            if data is None:
                self.log.record("intel", "stale_cache_corrupt", url=url)
                return None, None, False
            self.log.record("intel", "using_stale_cache", url=url, age_s=int(age))
            return data, age, True
        try:
            tmp = f.with_name(f"{f.name}.{os.getpid()}.{threading.get_ident()}.tmp")
            tmp.write_text(json.dumps(data))
            os.replace(tmp, f)
        except OSError as e:
            self.log.record("intel", "cache_write_failed", url=url, error=repr(e)[:300])
        return data, 0.0, False


def _wr(w, n):
    return w / n if n else None


@dataclass
class ItemPick:
    item_id: int
    name: str
    tier: int
    cost: int
    lift: float          # shrunk, in win-rate points (0.03 = +3%)
    n: int               # matches in the matchup
    wr_vs: float
    lb: float = 0.0      # lift - z*SE (z Bonferroni over the m candidates)
    ub: float = 0.0      # lift + z*SE
    pick_rate: float = 0.0
    se: float = 0.0
    z: float = 0.0

    def is_buy(self, pol=INTEL_POLICY):
        return getattr(self, "sig_buy", self.lb > 0) and self.lift >= pol["min_effect"]

    def is_weak(self, pol=INTEL_POLICY):
        return getattr(self, "sig_weak", self.ub < 0) and self.lift <= -pol["min_effect"]


@dataclass
class Matchup:
    enemy_id: int
    enemy: str
    lane_wr: float = None    # your hero's MATCH win rate in games where it laned vs this hero
    n: int = 0
    souls_diff: float = None # avg final net worth diff (you - them)


@dataclass
class Spike:
    enemy: str
    item: str
    at_s: float          # average purchase time
    pick_rate: float


@dataclass
class Intel:
    hero: str
    matchups: list = field(default_factory=list)
    buy: list = field(default_factory=list)
    avoid: list = field(default_factory=list)
    spikes: list = field(default_factory=list)
    ok: bool = True
    note: str = ""
    scored: bool = False     # item scoring ran (so an empty BUY list is a real answer)

    def lines(self, max_items=4):
        out = []
        for m in self.matchups:
            if m.lane_wr is not None:
                out.append(f"{m.lane_wr * 100:.0f}% WR when laning vs {m.enemy} (n={m.n})")
        if self.buy:
            out.append("BUY: " + ", ".join(f"{p.name} +{p.lift * 100:.1f}%" for p in self.buy[:max_items]))
        elif self.scored:
            out.append("no clear counter items")
        if self.avoid:
            out.append("WEAK HERE: " + ", ".join(f"{p.name} {p.lift * 100:.1f}%" for p in self.avoid[:2]))
        by_enemy = {}
        for sp in self.spikes:
            by_enemy.setdefault(sp.enemy, []).append(f"{sp.item} ~{int(sp.at_s) // 60}:{int(sp.at_s) % 60:02d}")
        for e, items in by_enemy.items():
            out.append(f"{e} spikes: " + ", ".join(items))
        if self.note:
            out.append(self.note)
        return out


def bonferroni_z(m, alpha):
    """One-sided z controlling the family-wise error over m tests at alpha."""
    return NormalDist().inv_cdf(1 - alpha / max(1, m))


def score_items(base, vs, hero_wr_all, hero_wr_vs, items_by_id, hero_matches, pol=INTEL_POLICY):
    """Pure scoring - see module docstring. base/vs: item-stats rows.
    Returns eligible picks sorted by lower bound, best first; use
    ItemPick.is_buy / is_weak (or classify()) for the recommendation."""
    b = {r["item_id"]: r for r in base or []}
    cand = []
    for r in vs or []:
        it = items_by_id.get(r["item_id"])
        n = r.get("matches", 0)
        if it is None or n < pol["min_matches_vs"] or r["item_id"] not in b:
            continue
        if (it.get("tier") or 0) > pol["max_tier"]:
            continue
        rb = b[r["item_id"]]
        pick_rate = rb["matches"] / hero_matches if hero_matches else 0.0
        if pick_rate < pol["min_pick_rate"]:
            continue
        wr_vs, wr_b = _wr(r["wins"], n), _wr(rb["wins"], rb["matches"])
        if wr_b is None:
            continue
        cand.append((r, rb, it, n, wr_vs, wr_b, pick_rate))
    z = bonferroni_z(len(cand), pol["alpha"])
    picks = []
    for r, rb, it, n, wr_vs, wr_b, pick_rate in cand:
        lift = (wr_vs - hero_wr_vs) - (wr_b - hero_wr_all)
        lift *= n / (n + pol["shrink_k"])
        se = (max(wr_vs * (1 - wr_vs), 1e-4) / n + max(wr_b * (1 - wr_b), 1e-4) / rb["matches"]) ** 0.5
        picks.append(ItemPick(r["item_id"], it["name"], it.get("tier") or 0, it.get("cost") or 0, lift, n, wr_vs,
                              lift - z * se, lift + z * se, pick_rate, se, z))
    _bh_flags(picks, pol["fdr_q"])
    picks.sort(key=lambda p: p.lb, reverse=True)
    return picks


def _bh_flags(picks, q):
    """Benjamini-Hochberg over the m candidates, separately for 'helps' and 'hurts'.
    Controls the expected share of false items among those shown (FDR), which is
    what matters for a short advice list - Bonferroni (family-wise) was so strict
    that real ~0.5-1 pt effects never showed."""
    nd = NormalDist()
    m = len(picks)
    for side, attr in ((1, "sig_buy"), (-1, "sig_weak")):
        ps = sorted(((1 - nd.cdf(side * p.lift / p.se) if p.se > 0 else 1.0), i) for i, p in enumerate(picks))
        k_max = 0
        for k, (pv, _) in enumerate(ps, 1):
            if pv <= k / max(1, m) * q:
                k_max = k
        sig = {i for _, i in ps[:k_max]}
        for i, p in enumerate(picks):
            setattr(p, attr, i in sig)


def classify(picks, pol=INTEL_POLICY):
    """-> (buy best-first, weak worst-first) after the significance + effect gates."""
    buy = [p for p in picks if p.is_buy(pol)][: pol["top_n"]]
    weak = sorted((p for p in picks if p.is_weak(pol)), key=lambda p: p.ub)[:3]
    return buy, weak


def enemy_spikes(rows, enemy, hero_matches, items_by_id, pol=INTEL_POLICY):
    """Pure: the enemy's most common tier>=spike_min_tier purchases bought on
    average before spike_max_buy_s. Rows must come WITHOUT max_bought_at_s:
    a buy-time cap truncates late buys and drags avg_buy_time_s early."""
    out = []
    for r in rows or []:
        it = items_by_id.get(r["item_id"])
        if not it or (it.get("tier") or 0) < pol["spike_min_tier"] or not hero_matches:
            continue
        pr = r["matches"] / hero_matches
        t = r.get("avg_buy_time_s")
        if pr >= pol["spike_min_pick_rate"] and t and t <= pol["spike_max_buy_s"]:
            out.append(Spike(enemy, it["name"], t, pr))
    out.sort(key=lambda s: -s.pick_rate)
    return sorted(out[: pol["spike_top_n"]], key=lambda s: s.at_s)


class IntelService:
    def __init__(self, gamedata, api=None, log=None, pol=INTEL_POLICY):
        self.gd, self.pol = gamedata, pol
        self.log = log or NullLog()
        self.api = api or Api(self.log, pol)
        self.heroes = {h["id"]: h["name"] for h in gamedata["heroes"]}
        self.items = {i["id"]: i for i in gamedata["items"]}

    def hero_id(self, name):
        n = (name or "").strip().lower()
        for i, h in self.heroes.items():
            if h.lower() == n:
                return i
        return None

    def resolve(self, names):
        """-> (ids, unknown_names). Blank names are skipped, unknown ones reported
        (so the UI can say "unknown enemy 'Abram'" instead of silently dropping it)."""
        ids, unknown = [], []
        for name in names or []:
            if not name or not name.strip():
                continue
            i = self.hero_id(name)
            (ids.append(i) if i is not None else unknown.append(name.strip()))
        return ids, unknown

    def _get(self, path, ages, **params):
        data, age, stale = self.api.get_meta(path, **params) if hasattr(self.api, "get_meta") \
            else (self.api.get(path, **params), None, False)
        if stale and age is not None:
            ages.append(age)
        return data

    def analyze(self, hero_id, enemy_ids):
        badge = self.pol["min_average_badge"]
        hero = self.heroes.get(hero_id, str(hero_id))
        res = Intel(hero)
        if not enemy_ids:
            res.note = "no enemy laners set"
            return res
        ages, notes = [], []
        counters = self._get("analytics/hero-counter-stats", ages, same_lane_filter="true",
                             min_average_badge=badge) or []
        stats = self._get("analytics/hero-stats", ages, min_average_badge=badge) or []
        hs = next((r for r in stats if r.get("hero_id") == hero_id), None)
        hero_wr_all = _wr(hs["wins"], hs["matches"]) if hs and hs.get("matches") else None

        vs_w = vs_n = 0
        used, excluded = [], []
        for e in enemy_ids:
            m = Matchup(e, self.heroes.get(e, str(e)))
            row = next((r for r in counters if r["hero_id"] == hero_id and r["enemy_hero_id"] == e), None)
            if row and row["matches_played"]:
                m.lane_wr, m.n = row["wins"] / row["matches_played"], row["matches_played"]
                m.souls_diff = (row["networth"] - row["enemy_networth"]) / row["matches_played"]
                vs_w, vs_n = vs_w + row["wins"], vs_n + row["matches_played"]
                used.append(e)
            else:
                excluded.append(m.enemy)
            res.matchups.append(m)
        if excluded and used:
            notes.append("no matchup data vs " + ", ".join(excluded) + " (excluded)")

        def finish():
            if ages:
                notes.append(f"cached {int(max(ages) // 86400)}d ago (offline)")
            res.note = "; ".join(x for x in [res.note] + notes if x)
            return res

        if hero_wr_all is None or not vs_n:
            res.ok, res.note = False, "intel unavailable (offline / no data)"
            return finish()
        common = dict(hero_ids=hero_id, max_bought_at_s=self.pol["max_bought_s"], min_average_badge=badge)
        base = self._get("analytics/item-stats", ages, **common)
        vs = self._get("analytics/item-stats", ages, enemy_hero_ids=",".join(map(str, used)),
                       same_lane_filter="true", **common)
        if base is None or vs is None:
            res.ok, res.note = False, "item stats unavailable"
            return finish()
        picks = score_items(base, vs, hero_wr_all, vs_w / vs_n, self.items, hs["matches"], self.pol)
        res.buy, res.avoid = classify(picks, self.pol)
        res.scored = True
        for e in enemy_ids:
            es = next((r for r in stats if r.get("hero_id") == e), None)
            rows = self._get("analytics/item-stats", ages, hero_ids=e, min_average_badge=badge)
            res.spikes += enemy_spikes(rows, self.heroes.get(e, str(e)), es and es.get("matches"), self.items, self.pol)
        return finish()

    def analyze_async(self, hero_id, enemy_ids, callback):
        def run():
            try:
                callback(self.analyze(hero_id, enemy_ids))
            except Exception as e:
                self.log.record("intel", "analyze_crashed", error=repr(e)[:300])
                callback(Intel(self.heroes.get(hero_id, "?"), ok=False, note="intel error (logged)"))
        threading.Thread(target=run, daemon=True).start()
