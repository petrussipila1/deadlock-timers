"""Find the highest win-rate build for a hero - statistically, never one lucky game.

Source: api.deadlock-api.com hero-build-stats (per published build: wins, matches and
DISTINCT players who started a match with it selected) + /v1/builds for its items.

Why a naive "highest WR" is wrong, and the guards used:
  * small samples (3-0 = 100%)      -> hard floors: min_matches AND min_players
                                       (many different players, not one account's streak)
  * regression to the mean          -> empirical-Bayes shrink toward the hero's average
                                       WR with prior strength k (pseudo-matches)
  * picking the max of many builds  -> rank by a LOWER confidence bound with a
                                       Bonferroni z over the number of candidates
  * patch drift                     -> current patch first; widen to 30 days only when
                                       too few builds qualify (said so in the result)
  * selection (skilled players pick -> reported as a caveat; the optional rank filter
    certain builds)                    (min_average_badge) compares within a rank band
The build is the one SELECTED at match start (per the API), not necessarily what was bought.
"""
import math
import threading
from dataclasses import dataclass, field
from statistics import NormalDist

from .failures import NullLog

FINDER_POLICY = {
    "version": "2026-11-29a",
    "min_matches": 1000,          # a build needs this many matches...
    "min_players": 300,           # ...played by this many different players
    "prior_k": 2000,              # shrink strength (pseudo-matches at the hero's average WR)
    "alpha": 0.10,                # family-wise, Bonferroni over qualifying builds
    "min_qualifying": 3,          # fewer qualifying builds in the patch window -> widen to 30 days
    "top_n": 3,
    "min_edge_pp": 0.5,           # a 'best' build must beat the hero average by this (lower bound)
}


@dataclass
class RankedBuild:
    build_id: int
    name: str
    wins: int
    matches: int
    players: int
    wr: float            # raw
    shrunk: float        # empirical-Bayes estimate
    lb: float            # lower confidence bound (ranking key)
    edge_pp: float       # lb - hero average, in WR points
    clear: bool = False  # lower bound beats the hero average by >= min_edge_pp (a real edge)
    phases: list = field(default_factory=list)   # [(phase name, [item names])]
    updated: int = 0


@dataclass
class BuildFinding:  # noqa: D101
    hero: str
    hero_avg: float = None
    window: str = ""
    qualifying: int = 0
    considered: int = 0
    best: list = field(default_factory=list)       # RankedBuild, best first
    ok: bool = True
    note: str = ""

    def lines(self):
        if not self.ok:
            return [self.note or "No build data"]
        if not self.best:
            return [f"Not enough games on any {self.hero} build yet ({self.considered} builds checked)"]
        out = []
        for i, b in enumerate(self.best, 1):
            tag = "clearly above average" if b.clear else "within noise of average"
            out.append(f"{i}. {b.name}: {b.shrunk * 100:.1f}% WR (≥{b.lb * 100:.1f}%), "
                       f"{b.matches:,} games by {b.players:,} players - {tag}")
        out.append(f"Hero average {self.hero_avg * 100:.1f}% · {self.window} · {self.qualifying} of "
                   f"{self.considered} builds had enough games")
        return out


def rank(rows, pol=FINDER_POLICY):
    """Pure: hero-build-stats rows -> (hero_avg, qualifying RankedBuilds sorted by lb)."""
    tot_w = sum(r.get("wins", 0) for r in rows)
    tot_n = sum(r.get("matches", 0) for r in rows)
    if not tot_n:
        return None, []
    p0 = tot_w / tot_n
    q = [r for r in rows if r.get("matches", 0) >= pol["min_matches"] and r.get("players", 0) >= pol["min_players"]]
    if not q:
        return p0, []
    z = NormalDist().inv_cdf(1 - pol["alpha"] / len(q))
    k = pol["prior_k"]
    out = []
    for r in q:
        n, w = r["matches"], r["wins"]
        sh = (w + k * p0) / (n + k)
        se = math.sqrt(sh * (1 - sh) / (n + k))
        lb = sh - z * se
        out.append(RankedBuild(r["hero_build_id"], str(r["hero_build_id"]), w, n, r.get("players", 0), w / n,
                               sh, lb, (lb - p0) * 100))
    out.sort(key=lambda b: b.lb, reverse=True)
    return p0, out


class BuildFinder:
    def __init__(self, gamedata, api, log=None, pol=FINDER_POLICY, patch_min_unix=None):
        self.gd, self.api, self.log, self.pol = gamedata, api, log or NullLog(), pol
        self.patch_min_unix = patch_min_unix
        self.items = {i["id"]: i["name"] for i in gamedata.get("items", [])}
        self.heroes = {h["id"]: h["name"] for h in gamedata.get("heroes", [])}

    def find(self, hero_id, min_badge=None):
        hero = self.heroes.get(hero_id, str(hero_id))
        res = BuildFinding(hero)
        rows, window = None, ""
        if self.patch_min_unix:
            rows = self.api.get("analytics/hero-build-stats", hero_ids=hero_id, min_matches=100,
                                min_unix_timestamp=self.patch_min_unix, min_average_badge=min_badge)
            window = "current patch"
            _, q = rank(rows or [], self.pol)
            if len(q) < self.pol["min_qualifying"]:
                rows = None
        if rows is None:
            rows = self.api.get("analytics/hero-build-stats", hero_ids=hero_id, min_matches=100,
                                min_average_badge=min_badge)
            window = "last 30 days"
        if rows is None:
            res.ok, res.note = False, "Build stats unavailable (offline?)"
            return res
        p0, ranked = rank(rows, self.pol)
        res.hero_avg, res.window, res.considered, res.qualifying = p0, window, len(rows), len(ranked)
        best = ranked[: self.pol["top_n"]]          # best-supported builds, always shown...
        for b in best:                               # ...but only called better if the edge is real
            b.clear = b.edge_pp >= self.pol["min_edge_pp"]
        for b in best:
            self._fill(hero_id, b)
        res.best = best
        if min_badge:
            res.window += f", rank {min_badge // 10}+"
        return res

    def _fill(self, hero_id, b):
        d = self.api.get(f"builds/{hero_id}/{b.build_id}")
        hb = (d or {}).get("hero_build") or {}
        b.name = (hb.get("name") or b.name).strip()[:60]
        b.updated = hb.get("last_updated_timestamp", 0)
        phases = []
        for cat in (hb.get("details") or {}).get("mod_categories", []):
            names = [self.items.get(m.get("ability_id")) for m in cat.get("mods", [])]
            names = [n for n in names if n]
            if names:
                phases.append(((cat.get("name") or "").title(), names))
        b.phases = phases

    def find_async(self, hero_id, callback, min_badge=None):
        def run():
            try:
                callback(self.find(hero_id, min_badge))
            except Exception as e:
                self.log.record("buildfinder", "failed", error=repr(e)[:300])
                callback(BuildFinding(self.heroes.get(hero_id, "?"), ok=False, note="Build finder error (logged)"))
        threading.Thread(target=run, daemon=True, name="buildfinder").start()


def card_line(finding):
    """One muted line for the in-game card."""
    if finding is None or not finding.ok or not finding.best:
        return ""
    b = finding.best[0]
    mark = "" if b.clear else " (≈avg)"
    return f"Best build: {b.name[:26]} {b.shrunk * 100:.1f}%{mark}, {b.matches:,} games"
