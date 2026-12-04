"""Ability order: which ability to max first, which to unlock early, and the full upgrade order -
for every hero, with a matchup-specific deviation ONLY when the data clearly supports it.

Data (api.deadlock-api.com, current patch first):
  baseline   analytics/ability-max-first-stats  every player of the hero in exactly one row (exact
             distinct-player counts); analytics/ability-order-tree for the full order (one node per
             order prefix, unlocks included: 16 entries = 4 unlocks + 3 upgrades per ability).
  matchup    the analytics endpoints have NO enemy filter, so lane-opponent conditioning comes from
             a source registry (MATCHUP_SOURCES, first that answers wins):
               "sql"       one aggregate DuckDB query over the public data lake (full population:
                           hero X joined to the enemy players in the same assigned lane), ~20 s,
                           2 req/min + 20 req/h per IP -> process-wide gate, cached per patch.
               "metadata"  bounded sample of /v1/matches/metadata pages (hero X matches, players'
                           ability events from items.item_id, assigned_lane), parsed to the same
                           aggregate rows. Used when SQL is gone (it is deprecated) or rate-limited.
             Rows: (enemy laner, max-first) and (enemy laner, first-two unlocks) with wins, matches,
             DISTINCT players and MVPs (mvp_rank == 1).

Decisions and guards (ABILITY_POLICY):
  * an option needs min_matches games AND min_players distinct players (never one account's streak);
  * option WR is shrunk toward the hero average (empirical Bayes, prior_k pseudo-games);
  * the baseline is the CONSENSUS (most-played qualifying option). An alternative replaces it only
    if the lower bound of (alt - consensus), Bonferroni z over the alternatives, is >= min_edge_pp:
    choosing the max of many options would otherwise crown noise;
  * matchup: the within-matchup difference d_Y is shrunk toward the all-matchup difference d_0
    (n_eff/(n_eff+k)), z Bonferroni over laners x alternatives x decisions; deviate only if its lower
    bound clears mu_min_edge_pp. A deviation PROPOSED by the mechanics prior (ABILITY_PRIOR) is one
    pre-registered hypothesis and is tested with a single-test z (prior_z) - the prior proposes,
    data confirms; the prior alone never changes the order;
  * the full order is the most-played path through the order tree consistent with the chosen
    max-first and unlock pair (popularity, not WR: deep prefixes are survivorship-biased - only
    games that last get 16 points); entries past the tree's depth are completed deterministically.
  RESIDUAL BIAS: who chooses an option is not random (better players / item builds differ), so
  these are associations within a rank band, not causal effects. Reported in `why` as such.

Mid-match rule: recommend() only reads caches when allow_network=False; prefetch() warms them
pre-match on a background thread.
"""
import json
import math
import os
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from statistics import NormalDist

from .failures import NullLog
from .intel import API, INTEL_POLICY, Api, bonferroni_z

ABILITY_POLICY = {
    "version": "2026-11-28c",
    # baseline options (crowd analytics, full population)
    "min_matches": 2000,          # an option (max-first ability / unlock pair) needs this many games...
    "min_players": 800,           # ...by this many distinct players
    "prior_k": 1000,              # EB shrink of an option's WR toward the hero average
    "alpha": 0.10,                # Bonferroni over the alternatives
    "min_edge_pp": 1.0,           # alt replaces the consensus only if lb(alt - consensus) >= 1 WR point
    "report_z": 1.645,            # one-sided bound shown as wr_lb
    "tree_min_matches": 300,      # order-tree nodes used for the full order
    "fallback_days": 30,          # too few qualifying options in the patch window -> API default 30 d
    # matchup conditioning
    "mu_min_matches": 1000,       # per arm, vs that laner (backtest 11-28: a 443-game arm fired at +5.7
    "mu_min_players": 600,        #  pts on one half of the patch and came out -5.5 on the other)
    "mu_family": "hero",          # Bonferroni over EVERY laner x alternative of the hero (the table is
                                  #  consulted across many games), not only this game's laners
    "mu_shrink_k": 1500,          # pseudo-games pulling d_Y toward the all-matchup difference
    "mu_alpha": 0.10,
    "mu_min_edge_pp": 1.5,
    "prior_z": 1.645,             # single pre-registered test for a prior-proposed deviation
    "sources": ["sql", "metadata"],
    "sql_min_interval_s": 33,     # API: 2 req/min per IP
    "sql_max_per_hour": 15,       # API: 20 req/h per IP (headroom for manual use)
    "sql_max_wait_s": 75,         # longer than this to get a slot -> skip to the next source
    "sql_timeout_s": 70,          # server side times out at 45 s
    "sample_page": 2500,          # metadata matches per request (max 10000)
    "sample_max_matches": 20000,  # bounded sample per hero/window/band (~1.5k games vs each laner)
    "sample_timeout_s": 120,
    "matchup_ttl_s": 24 * 3600,
    "matchup_max_stale_s": 7 * 24 * 3600,
    "pool": ["Infernus", "Vindicta", "Haze", "Mina", "Wraith"],   # prefetch first
}

TIERS = ["Obscurus", "Initiate", "Seeker", "Acolyte", "Sentinel", "Mystic", "Ritualist", "Emissary",
         "Oracle", "Phantom", "Ascendant", "Eternus"]

# Mechanics prior (research knowledge, NOT data). Used to (a) propose one matchup hypothesis that the
# data then tests with a single-test z, (b) show a labelled hint, (c) give an order when no data exists.
ABILITY_PRIOR = {
    "version": "2026-11-28a",
    # hero -> its escape / defensive ability (mobility, invis, retreat)
    "escape": {"Infernus": "Flame Dash", "Haze": "Smoke Bomb", "Vindicta": "Flight", "Mina": "Sanguine Retreat",
               "Wraith": "Project Mind"},
    # lane opponents that win lanes by all-in / gap-close burst (engage tools in their kit)
    "dive": {"Abrams": "Shoulder Charge", "Shiv": "Slice and Dice", "Yamato": "Flying Slash", "Lash": "Grapple",
             "Mo & Krill": "Burrow", "Bebop": "Grapple Arm", "Warden": "Binding Word", "Billy": "Rising Ram"},
    # offline with an empty cache only: this module's own result on 2026-11-28 (patch 11-26, all ranks).
    # A dated snapshot, shown as "prior", never as live data. Refresh when a patch changes abilities.
    "snapshot_date": "2026-11-28",
    "snapshot": {"Infernus": ("Afterburn", ["Afterburn", "Flame Dash"]),
                 "Vindicta": ("Stake", ["Crow Familiar", "Stake"]),
                 "Haze": ("Sleep Dagger", ["Fixation", "Sleep Dagger"]),
                 "Mina": ("Rake", ["Love Bites", "Rake"]),
                 "Wraith": ("Full Auto", ["Card Trick", "Full Auto"])},
}

_ND = NormalDist()


# ---------------------------------------------------------------- ability table (assets)
def build_table(raw_heroes, raw_items):
    """Pure: assets/heroes + assets/items -> {str(hero_id): [{id, name, slot 1-4, ult}]}, in slot order."""
    by_cls = {i["class_name"]: i for i in raw_items if i.get("type") == "ability" and i.get("class_name")}
    out = {}
    for h in raw_heroes:
        if not h.get("player_selectable") or h.get("disabled"):
            continue
        abil = []
        for k in range(1, 5):
            a = by_cls.get((h.get("items") or {}).get(f"signature{k}"))
            if a is None:
                break
            abil.append({"id": a["id"], "name": a["name"], "slot": k, "ult": a.get("ability_type") == "ultimate"})
        if len(abil) == 4:
            out[str(h["id"])] = abil
    return out


# ---------------------------------------------------------------- pure sequence helpers
def max_first(seq, ids=None):
    """The ability that reaches 4 entries (unlock + 3 upgrades) before any other, else None."""
    cnt = {}
    for a in seq:
        if ids is not None and a not in ids:
            continue
        cnt[a] = cnt.get(a, 0) + 1
        if cnt[a] == 4:
            return a
    return None


def unlock_order(seq):
    seen = []
    for a in seq:
        if a not in seen:
            seen.append(a)
    return seen


def consistent(prefix, mf=None, unlock=None):
    """Prefix allowed under a max-first choice (no other ability maxed before it) and a required
    unlock prefix (the first distinct abilities, in order)."""
    if mf is not None:
        m = max_first(prefix)
        if m is not None and m != mf:
            return False
    if unlock:
        u = unlock_order(prefix)
        n = min(len(u), len(unlock))
        if u[:n] != list(unlock[:n]):
            return False
    return True


UNLOCK_AT = (1, 3, 5, 7)   # entry positions by which the 1st..4th unlock is due (levels 1/3/5/8, builds.md 2.6)


def complete(prefix, ids, mf, unlock=None):
    """Deterministic completion to 16 entries after the data runs out. Unlocks follow the required order,
    then slot order, ult last, at UNLOCK_AT; every other entry invests: the max-first, then the
    most-invested ability, ult upgrades last. ids are in slot order (slot 4 = ult)."""
    ult = ids[-1]
    seq = list(prefix)
    cnt = {a: seq.count(a) for a in ids}
    pref = [a for a in (unlock or []) if a in ids and a != ult] + [a for a in ids if a not in (unlock or []) and a != ult]
    pref.append(ult)
    while len(seq) < 4 * len(ids):
        locked = [a for a in pref if cnt[a] == 0]
        unlocked = len(ids) - len(locked)
        cands = [a for a in ids if 0 < cnt[a] < 4]
        if locked and (not cands or len(seq) + 1 >= UNLOCK_AT[min(unlocked, len(UNLOCK_AT) - 1)]):
            a = locked[0]
        else:
            a = min(cands, key=lambda x: (x == ult, x != mf, -cnt[x], pref.index(x)))
        seq.append(a)
        cnt[a] += 1
    return seq


def maxed_order(seq):
    """Abilities in the order they reach 4 entries."""
    cnt, out = {}, []
    for a in seq:
        cnt[a] = cnt.get(a, 0) + 1
        if cnt[a] == 4:
            out.append(a)
    return out


# ---------------------------------------------------------------- pure statistics
def shrink(w, n, p0, k):
    return (w + k * p0) / (n + k)


def shrunk_lb(w, n, p0, k, z):
    sh = shrink(w, n, p0, k)
    return sh, sh - z * math.sqrt(max(sh * (1 - sh), 1e-6) / (n + k))


def choose(options, pol, p0=None):
    """options: {key: {wins, matches, players}} -> (chosen key, consensus key, tests, qualifying).
    Consensus = most-played qualifying option; an alternative wins only if the Bonferroni lower bound of
    its shrunk WR difference vs the consensus is >= min_edge_pp. Pure."""
    q = {k: o for k, o in options.items()
         if o["matches"] >= pol["min_matches"] and o["players"] >= pol["min_players"]}
    if not q:
        return None, None, [], q
    if p0 is None:
        tw, tn = sum(o["wins"] for o in options.values()), sum(o["matches"] for o in options.values())
        p0 = tw / tn if tn else 0.5
    cons = max(q, key=lambda k: q[k]["matches"])
    k_ = pol["prior_k"]
    sb = shrink(q[cons]["wins"], q[cons]["matches"], p0, k_)
    alts = [k for k in q if k != cons]
    z = bonferroni_z(len(alts), pol["alpha"])
    tests = []
    for a in alts:
        o = q[a]
        sa = shrink(o["wins"], o["matches"], p0, k_)
        se = math.sqrt(sa * (1 - sa) / (o["matches"] + k_) + sb * (1 - sb) / (q[cons]["matches"] + k_))
        d = sa - sb
        tests.append({"key": a, "diff": d, "se": se, "lb": d - z * se, "z": z,
                      "clear": d - z * se >= pol["min_edge_pp"] / 100})
    best = max((t for t in tests if t["clear"]), key=lambda t: t["lb"], default=None)
    return (best["key"] if best else cons), cons, tests, q


def matchup_test(arm_a, arm_b, d0, pol, z):
    """Shrunk within-matchup difference (a - b) toward the all-matchup difference d0. Pure.
    -> dict(diff, se, lb, n_eff) or None if an arm misses the sample guards."""
    for arm in (arm_a, arm_b):
        if arm is None or arm["matches"] < pol["mu_min_matches"] or arm["players"] < pol["mu_min_players"]:
            return None
    na, nb = arm_a["matches"], arm_b["matches"]
    pa, pb = arm_a["wins"] / na, arm_b["wins"] / nb
    n_eff = 1 / (1 / na + 1 / nb)
    w = n_eff / (n_eff + pol["mu_shrink_k"])
    d = w * (pa - pb) + (1 - w) * d0
    se = w * math.sqrt(max(pa * (1 - pa), 1e-4) / na + max(pb * (1 - pb), 1e-4) / nb)
    return {"diff": d, "raw": pa - pb, "se": se, "lb": d - z * se, "n_eff": n_eff, "z": z}


# ---------------------------------------------------------------- rank bands
def band_badges(rank_band):
    """None -> (None, None) all ranks; badge int >= 10 (e.g. config intel_min_badge 70) -> (70, None);
    tier int 0-11 or tier name -> that tier +-1 (enough games); (lo, hi) tuple -> as given."""
    if rank_band in (None, 0, ""):
        return None, None
    if isinstance(rank_band, (tuple, list)):
        lo, hi = (list(rank_band) + [None, None])[:2]
        return lo, hi
    if isinstance(rank_band, str):
        names = [t.lower() for t in TIERS]
        if rank_band.strip().lower() not in names:
            return None, None
        rank_band = names.index(rank_band.strip().lower())
    t = int(rank_band)
    if t >= 12:
        return t, None
    return max(0, t - 1) * 10, min(11, t + 1) * 10 + 6


# ---------------------------------------------------------------- rate gate (process-wide)
class Gate:
    """Spacing + hourly cap for an endpoint with a tiny per-IP budget. Thread-safe; acquire() blocks up
    to max_wait_s, else returns False (caller moves on to the next source)."""

    def __init__(self, min_interval_s, max_per_hour, clock=time.monotonic, sleep=time.sleep):
        self.min_interval, self.max_hour = min_interval_s, max_per_hour
        self.clock, self.sleep = clock, sleep
        self.calls, self.blocked_until = [], 0.0
        self._lock = threading.Lock()

    def acquire(self, max_wait_s):
        with self._lock:
            now = self.clock()
            self.calls = [t for t in self.calls if now - t < 3600]
            if len(self.calls) >= self.max_hour:
                wait = 3600 - (now - self.calls[0])
            else:
                wait = 0.0
            if self.calls:
                wait = max(wait, self.min_interval - (now - self.calls[-1]))
            wait = max(wait, self.blocked_until - now)
            if wait > max_wait_s:
                return False
            if wait > 0:
                self.sleep(wait)
            self.calls.append(self.clock())
            return True

    def block(self, seconds):
        with self._lock:
            self.blocked_until = max(self.blocked_until, self.clock() + seconds)


_SQL_GATE = Gate(ABILITY_POLICY["sql_min_interval_s"], ABILITY_POLICY["sql_max_per_hour"])


def _http_once(url, timeout, gate=None):
    """Single GET, no retry (retries spend the budget). A 429 blocks the gate for next_request_in."""
    req = urllib.request.Request(url, headers={"User-Agent": "deadlock-timers/1", "Accept-Encoding": "identity"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.load(r)
    except urllib.error.HTTPError as e:
        if e.code == 429 and gate is not None:
            wait = 60.0
            try:
                wait = float(json.loads(e.read() or b"{}").get("error", {}).get("next_request_in") or
                             e.headers.get("Retry-After") or 60)
            except (ValueError, AttributeError):
                pass
            gate.block(wait + 1)
        raise


# ---------------------------------------------------------------- matchup sources (registry)
def _ts_sql(t0):
    return f"to_timestamp({int(t0)})" if t0 else "now() - INTERVAL 30 DAY"


def sql_query(hero_id, ids, t0, lo=None, hi=None, split_unix=None):
    """DuckDB aggregate: per (enemy laner, max-first) and (enemy laner, max-first, first-two unlocks)."""
    il = ",".join(str(int(i)) for i in ids)
    half = f"(start_time >= to_timestamp({int(split_unix)}))::INT" if split_unix else "0"   # backtest split
    band = (f" AND average_badge >= {int(lo)}" if lo else "") + (f" AND average_badge <= {int(hi)}" if hi else "")
    return (
        f"WITH base AS (SELECT match_id, account_id, team, assigned_lane, hero_id, won, mvp_rank, {half} AS half, \"items.item_id\" AS it "
        f"FROM match_player WHERE start_time >= {_ts_sql(t0)} AND game_mode = 'Normal' AND match_outcome = 'TeamWin'{band}), "
        f"me AS (SELECT match_id, account_id, team, assigned_lane, won, mvp_rank, half, list_filter(it, lambda x: x IN ({il})) AS s "
        f"FROM base WHERE hero_id = {int(hero_id)}), "
        f"fe AS (SELECT *, [list_filter(range(1, len(s) + 1), lambda i: s[i] = a)[4] FOR a IN [{il}]] AS p4, "
        f"list_transform(list_sort(list_filter([{{'p': list_position(s, a), 'a': a}} FOR a IN [{il}]], "
        "lambda x: x.p IS NOT NULL)), lambda x: x.a) AS uo FROM me), "
        f"j AS (SELECT b.hero_id AS enemy, CASE WHEN list_min(fe.p4) IS NULL THEN NULL ELSE [{il}][list_position(fe.p4, list_min(fe.p4))] END AS mf, "
        "fe.uo[1:2] AS u12, fe.won, fe.account_id, fe.mvp_rank, fe.half FROM fe JOIN base b ON fe.match_id = b.match_id "
        "AND fe.assigned_lane = b.assigned_lane AND fe.team <> b.team) "
        "SELECT half, enemy, mf, u12, GROUPING(u12) AS g_u12, count(*) AS matches, sum(won::INT) AS wins, "
        "count(DISTINCT account_id) AS players, sum((mvp_rank = 1)::INT) AS mvps FROM j "
        "GROUP BY GROUPING SETS ((half, enemy, mf), (half, enemy, mf, u12))")


def normalize_sql(rows):
    """SQL rows -> {"mf": [...], "u12": [...]} each {enemy, key, wins, matches, players, mvps}; u12 rows
    also carry the max-first they were played with (unlock pairs are compared WITHIN one max-first)."""
    out = {"mf": [], "u12": []}
    for r in rows or []:
        rec = {"enemy": r["enemy"], "wins": int(r["wins"] or 0), "matches": int(r["matches"] or 0),
               "players": int(r["players"] or 0), "mvps": int(r.get("mvps") or 0)}
        if r.get("half"):
            rec["half"] = 1
        if r.get("g_u12") == 1:
            out["mf"].append(dict(rec, key=r.get("mf")))
        else:
            u = r.get("u12")
            out["u12"].append(dict(rec, key=tuple(u) if u else None, mf=r.get("mf")))
    return out


def source_sql(adv, hero_id, ids, t0, lo, hi):
    if not adv.allow_network:
        return None
    if not adv.sql_gate.acquire(adv.pol["sql_max_wait_s"]):
        adv.log.record("abilities", "sql_budget_exhausted", hero=hero_id)
        return None
    url = API + "sql?" + urllib.parse.urlencode({"query": sql_query(hero_id, ids, t0, lo, hi)})
    rows = adv.fetch(url, adv.pol["sql_timeout_s"], adv.sql_gate)
    return normalize_sql(rows)


def aggregate_players(players_rows):
    """Per-player tuples (enemy, mf, u12, won, account, mvp) -> normalized aggregate rows (exact distinct
    players per arm). Pure; shared by the metadata source and tests."""
    acc = {"mf": {}, "u12": {}}
    for enemy, mf, u12, won, account, mvp in players_rows:
        for kind, key in (("mf", (enemy, mf, None)), ("u12", (enemy, mf, tuple(u12) if u12 else None))):
            a = acc[kind].setdefault(key, {"wins": 0, "matches": 0, "accts": set(), "mvps": 0})
            a["wins"] += int(bool(won))
            a["matches"] += 1
            a["accts"].add(account)
            a["mvps"] += int(bool(mvp))
    out = {"mf": [], "u12": []}
    for kind, d in acc.items():
        for (e, mf, u), a in d.items():
            rec = {"enemy": e, "wins": a["wins"], "matches": a["matches"], "players": len(a["accts"]), "mvps": a["mvps"]}
            out[kind].append(dict(rec, key=mf) if kind == "mf" else dict(rec, key=u, mf=mf))
    return out


def parse_metadata(matches, hero_id, ids):
    """/v1/matches/metadata page -> per-player tuples for hero_id vs its lane opponents. Pure."""
    out, idset = [], set(ids)
    for m in matches or []:
        if m.get("match_outcome") not in (None, "TeamWin"):
            continue
        ps = m.get("players") or []
        for p in ps:
            if p.get("hero_id") != hero_id:
                continue
            seq = [i for i in (p.get("items_item_id") or p.get("items.item_id") or []) if i in idset]
            if not seq:
                continue
            won = m.get("winning_team") == p.get("team")
            mvp = p.get("mvp_rank") == 1
            mf, u12 = max_first(seq), unlock_order(seq)[:2]
            for q in ps:
                if q.get("team") != p.get("team") and q.get("assigned_lane") == p.get("assigned_lane"):
                    out.append((q.get("hero_id"), mf, u12, won, p.get("account_id"), mvp))
    return out


def source_metadata(adv, hero_id, ids, t0, lo, hi):
    if not adv.allow_network:
        return None
    pol, rows, max_id, got = adv.pol, [], None, 0
    while got < pol["sample_max_matches"]:
        params = {"hero_ids": hero_id, "min_unix_timestamp": t0 or int(time.time()) - pol["fallback_days"] * 86400,
                  "min_average_badge": lo, "max_average_badge": hi, "max_match_id": max_id,
                  "extra_player_columns": "assigned_lane,items.item_id,mvp_rank", "game_mode": "normal",
                  "order_by": "match_id", "order_direction": "desc",
                  "limit": min(pol["sample_page"], pol["sample_max_matches"] - got)}
        params = {k: v for k, v in params.items() if v is not None}
        page = adv.fetch(API + "matches/metadata?" + urllib.parse.urlencode(params), pol["sample_timeout_s"], None)
        if not page:
            break
        rows += parse_metadata(page, hero_id, ids)
        got += len(page)
        max_id = min(m["match_id"] for m in page) - 1
        if len(page) < params["limit"]:
            break
    if not got:
        return None
    res = aggregate_players(rows)
    res["sample_matches"] = got
    return res


MATCHUP_SOURCES = {"sql": source_sql, "metadata": source_metadata}


# ---------------------------------------------------------------- service
class AbilityAdvisor:
    """recommend() / recommend_async() / prefetch(). Thread-safe; all network on background threads."""

    def __init__(self, gamedata, api=None, log=None, pol=ABILITY_POLICY, patch_min_unix=None,
                 allow_network=True, fetch=None, cache_dir=None, sql_gate=None):
        self.gd, self.pol, self.log = gamedata, pol, log or NullLog()
        self.allow_network = allow_network
        offline = None if allow_network else _offline
        self.api = api or Api(self.log, INTEL_POLICY, fetch=fetch or offline, cache_dir=cache_dir)
        self._raw_fetch = fetch
        self.sql_gate = sql_gate or _SQL_GATE
        self.patch_min_unix = patch_min_unix
        self.heroes = {h["id"]: h["name"] for h in gamedata.get("heroes", [])}
        self.table = {int(k): v for k, v in (gamedata.get("abilities") or {}).items()}
        self.store = Path(getattr(self.api, "cache_dir", None) or cache_dir or _tmp_cache()) / "abilities"
        self._mem, self._lock = {}, threading.Lock()
        self._key_locks = {}                       # one network fetch per matchup key (prefetch + recommend race)

    # -- plumbing
    def fetch(self, url, timeout, gate):
        if self._raw_fetch is not None:
            return self._raw_fetch(url)
        return _http_once(url, timeout, gate)

    def hero_id(self, hero):
        if isinstance(hero, int):
            return hero if hero in self.heroes else None
        n = (hero or "").strip().lower()
        return next((i for i, h in self.heroes.items() if h.lower() == n), None)

    def abilities(self, hero_id):
        t = self.table.get(hero_id)
        if t is None:                                   # gamedata built before the table existed
            heroes, items = self.api.get("assets/heroes"), self.api.get("assets/items")
            if heroes and items:
                self.table.update({int(k): v for k, v in build_table(heroes, items).items()})
            t = self.table.get(hero_id)
        return t

    # -- baseline
    def baseline(self, hero_id, lo=None, hi=None):
        key = ("base", hero_id, lo, hi)
        with self._lock:
            if key in self._mem:
                return self._mem[key]
        abil = self.abilities(hero_id)
        if not abil:
            return None
        ids = [a["id"] for a in abil]
        tries = []
        if self.patch_min_unix:
            tries.append((self.patch_min_unix, lo, hi, "current patch"))
            if lo or hi:
                tries.append((self.patch_min_unix, None, None, "current patch, all ranks"))
        tries.append((None, lo, hi, f"last {self.pol['fallback_days']} days"))
        b = None
        for t0, l, h, label in tries:
            b = self._baseline_window(hero_id, ids, t0, l, h)
            if b is None:
                continue
            b["window"] = label + (f", badge {l}-{h or '+'}" if (l or h) else "")
            b["t0"], b["lo"], b["hi"] = t0, l, h
            if b["mf_choice"] is not None:
                break
        with self._lock:
            if b is not None:
                self._mem[key] = b
        return b

    def _baseline_window(self, hero_id, ids, t0, lo, hi):
        common = dict(hero_id=hero_id, min_unix_timestamp=t0, min_average_badge=lo, max_average_badge=hi)
        mfrows, age, stale = self.api.get_meta("analytics/ability-max-first-stats", min_matches=1, **common)
        if mfrows is None:
            return None
        opts = {r["ability_id"]: r for r in mfrows if r.get("ability_id") in ids}
        tw, tn = sum(o["wins"] for o in opts.values()), sum(o["matches"] for o in opts.values())
        if not tn:
            return None
        p0 = tw / tn
        mf, mf_cons, mf_tests, mf_q = choose(opts, self.pol, p0)
        tree = self.api.get("analytics/ability-order-tree", min_matches=self.pol["tree_min_matches"], **common) or []
        u12 = _unlock_pairs(tree, mf)
        up, up_cons, up_tests, up_q = choose(u12, self.pol, p0) if u12 else (None, None, [], {})
        return {"ids": ids, "p0": p0, "opts": opts, "mf_choice": mf, "mf_consensus": mf_cons, "mf_tests": mf_tests,
                "mf_qualifying": list(mf_q), "tree": tree, "u12": u12, "u12_choice": up, "u12_consensus": up_cons,
                "u12_tests": up_tests, "stale_age_s": age if stale else None}

    # -- matchup rows (cached on disk per source/hero/window/band)
    def matchup_rows(self, hero_id, t0, lo, hi):
        abil = self.abilities(hero_id)
        if not abil:
            return None, None
        ids = [a["id"] for a in abil]
        key = f"mu_{hero_id}_{t0}_{lo}_{hi}_{self.pol['version']}"
        with self._lock:
            if key in self._mem:
                return self._mem[key]
            klock = self._key_locks.setdefault(key, threading.Lock())
        with klock:
            with self._lock:
                if key in self._mem:
                    return self._mem[key]
            return self._matchup_rows_locked(key, hero_id, ids, t0, lo, hi)

    def _matchup_rows_locked(self, key, hero_id, ids, t0, lo, hi):
        f = self.store / (key + ".json")
        cached = _read_json(f)
        age = time.time() - f.stat().st_mtime if cached is not None else None
        if cached is not None and age < self.pol["matchup_ttl_s"]:
            res = (_revive(cached["rows"]), cached["source"])
        else:
            res = None
            for name in self.pol["sources"]:
                try:
                    rows = MATCHUP_SOURCES[name](self, hero_id, ids, t0, lo, hi)
                except Exception as e:
                    self.log.record("abilities", "source_failed", source=name, hero=hero_id, error=repr(e)[:300])
                    rows = None
                if rows and (rows.get("mf") or rows.get("u12")):
                    res = (rows, name)
                    _write_json(f, {"source": name, "rows": _freeze(rows), "fetched": time.time()})
                    break
            if res is None and cached is not None and age < self.pol["matchup_max_stale_s"]:
                res = (_revive(cached["rows"]), cached["source"] + f" (cached {int(age // 3600)} h ago)")
        if res is None:
            return None, None                       # not memoised: retried next time (e.g. back online)
        with self._lock:
            self._mem[key] = res
        return res

    # -- the recommendation
    def recommend(self, hero, enemy_laners=(), enemies=(), rank_band=None):
        hid = self.hero_id(hero)
        name = self.heroes.get(hid, str(hero))
        lo, hi = band_badges(rank_band)
        out = {"hero": name, "order": [], "max_first": None, "unlock_order": [], "why": "", "basis": "none",
               "n": 0, "players": 0, "wr_lb": None, "deviations": [], "prior_hints": [], "matchups": [],
               "window": "", "policy": self.pol["version"], "ok": False}
        if hid is None:
            out["why"] = f"unknown hero {hero!r}"
            return out
        abil = self.abilities(hid)
        if not abil:
            out["why"] = "no ability table for this hero (refresh game data)"
            return out
        nm = {a["id"]: a["name"] for a in abil}
        by_name = {a["name"]: a["id"] for a in abil}
        ids = [a["id"] for a in abil]
        b = self.baseline(hid, lo, hi)
        laner_ids = [i for i in (self.hero_id(e) for e in enemy_laners or ()) if i is not None]
        enemy_names = [self.heroes[i] for i in laner_ids]
        hints = _prior_hints(name, enemy_names, [self.heroes.get(self.hero_id(e)) for e in enemies or ()], nm)

        if b is None or b["mf_choice"] is None:
            out["prior_hints"] = [h["text"] for h in hints]
            return self._prior_only(out, name, ids, nm, by_name, b)

        mf, up = b["mf_choice"], b["u12_choice"]
        arm = b["opts"][mf]
        why = []
        cons_name = nm[b["mf_consensus"]]
        if mf != b["mf_consensus"]:
            t = next(t for t in b["mf_tests"] if t["key"] == mf)
            why.append(f"max {nm[mf]}: +{t['diff'] * 100:.1f} WR pts over the usual {cons_name} (≥+{t['lb'] * 100:.1f})")
        else:
            near = max(b["mf_tests"], key=lambda t: t["lb"], default=None)
            why.append(f"max {nm[mf]}: most-played ({arm['matches']:,} games, {arm['players']:,} players)"
                       + (f"; {nm[near['key']]} {near['diff'] * 100:+.1f} pts is "
                          + ("within noise" if near["diff"] > 0 else "not better") if near else ""))
        basis, n, players, wr_lb = "data", arm["matches"], arm["players"], None
        _, wr_lb = shrunk_lb(arm["wins"], arm["matches"], b["p0"], self.pol["prior_k"], self.pol["report_z"])

        # -- matchup conditioning
        if laner_ids:
            rows, src = self.matchup_rows(hid, b["t0"], b["lo"], b["hi"])
            if rows:
                dev = self._matchup(b, rows, laner_ids, mf, up, nm, hints, out)
                out["matchup_source"] = src
                if dev:
                    d = max(dev, key=lambda x: x["lb"])
                    out["deviations"] = dev
                    if d["kind"] == "mf":
                        mf = d["key"]
                    else:
                        up = d["key"]
                    basis, n, players = "data+matchup", d["arm"]["matches"], d["arm"]["players"]
                    _, wr_lb = shrunk_lb(d["arm"]["wins"], d["arm"]["matches"], b["p0"], self.pol["prior_k"],
                                         self.pol["report_z"])
                    why.append(d["text"])
                else:
                    tested = [m["enemy"] for m in out["matchups"] if m.get("tested")]
                    why.append("vs " + ", ".join(tested or enemy_names) + ": no deviation clears the guards - baseline")
            else:
                why.append("matchup data unavailable - baseline")
        out["prior_hints"] = [h["text"] for h in hints]
        order = _walk(b["tree"], mf, up)
        depth = len(order)
        order = complete(order, ids, mf, up)
        out.update(order=[nm[a] for a in order], max_first=nm[mf], unlock_order=[nm[a] for a in unlock_order(order)],
                   maxed_order=[nm[a] for a in maxed_order(order)], data_depth=depth, basis=basis, n=n,
                   players=players, wr_lb=wr_lb, window=b["window"], ok=True,
                   baseline={"max_first": nm[b["mf_choice"]], "consensus": cons_name,
                             "options": {nm[k]: {"wr": o["wins"] / o["matches"], "n": o["matches"],
                                                 "players": o["players"]} for k, o in b["opts"].items()},
                             "unlock_pair": [nm[a] for a in (b["u12_choice"] or ())]})
        if b.get("stale_age_s"):
            why.append(f"cached {int(b['stale_age_s'] // 86400)} d ago (offline)")
        why.append("association within the rank band, not proof of cause")
        out["why"] = "; ".join(why)
        return out

    def _matchup(self, b, rows, laner_ids, mf, up, nm, hints, out):
        pol = self.pol
        idx = {"mf": {(r["enemy"], r["key"]): r for r in rows.get("mf", [])},
               "u12": {(r["enemy"], r["key"]): r for r in rows.get("u12", []) if r.get("mf") == mf}}
        proposed = {}                       # (enemy id, kind, key) -> hint: ONE pre-registered test each
        for h in hints:
            eid = self.hero_id(h.get("enemy")) if h.get("enemy") else None
            if h.get("kind") == "u12" and h.get("esc") and up and eid in laner_ids and h["esc"] not in up:
                proposed[(eid, "u12", (up[0], h["esc"]))] = h
        # family size: every data-mined alternative per laner and decision
        alts = {e: {"mf": [k for (ee, k) in idx["mf"] if ee == e and k not in (None, mf)],
                    "u12": [k for (ee, k) in idx["u12"] if ee == e and k and len(k) == 2 and k != up]}
                for e in laner_ids}
        m = sum(len(v["mf"]) + len(v["u12"]) for v in alts.values())
        if pol.get("mu_family") == "hero":        # every laner's alternatives that pass the sample guards
            big = lambda r: r["matches"] >= pol["mu_min_matches"] and r["players"] >= pol["mu_min_players"]
            m = max(m, sum(1 for (e, k), r in idx["mf"].items() if k not in (None, mf) and big(r))
                    + sum(1 for (e, k), r in idx["u12"].items() if k and len(k) == 2 and k != up and big(r)))
        z_mined = bonferroni_z(m, pol["mu_alpha"])
        devs = []
        for e in laner_ids:
            ename = self.heroes.get(e, str(e))
            base_arm = idx["mf"].get((e, mf))
            info = {"enemy": ename, "n": sum(r["matches"] for (ee, _), r in idx["mf"].items() if ee == e),
                    "baseline_wr": base_arm and base_arm["wins"] / base_arm["matches"],
                    "baseline_n": base_arm and base_arm["matches"], "tested": False, "tests": []}
            if base_arm and base_arm["matches"]:
                info["mvp_rate"] = base_arm.get("mvps", 0) / base_arm["matches"]
            for kind, base_key, opts in (("mf", mf, b["opts"]), ("u12", up, b["u12"])):
                if base_key is None:
                    continue
                arm_b = idx[kind].get((e, base_key))
                for k in alts[e][kind]:
                    arm_a = idx[kind][(e, k)]
                    oa, ob = opts.get(k), opts.get(base_key)
                    d0 = (oa["wins"] / oa["matches"] - ob["wins"] / ob["matches"]) if oa and ob and oa["matches"] else 0.0
                    pre = (e, kind, k) in proposed
                    t = matchup_test(arm_a, arm_b, d0, pol, pol["prior_z"] if pre else z_mined)
                    if t is None:
                        continue
                    info["tested"] = True
                    label = nm.get(k) if kind == "mf" else " → ".join(nm.get(a, "?") for a in k)
                    t.update(kind=kind, key=k, label=label, prior=pre, n=arm_a["matches"], players=arm_a["players"])
                    info["tests"].append({x: t[x] for x in ("kind", "label", "diff", "raw", "lb", "n", "players", "prior")})
                    if pre:
                        h = proposed[(e, kind, k)]
                        ok = t["lb"] >= pol["mu_min_edge_pp"] / 100
                        h["text"] += (f" - data: {t['diff'] * 100:+.1f} pts (≥{t['lb'] * 100:+.1f}), "
                                      + ("confirmed" if ok else "not confirmed, baseline kept"))
                    if t["lb"] >= pol["mu_min_edge_pp"] / 100:
                        if kind == "mf":
                            text = f"vs {ename} max {label} instead (+{t['diff'] * 100:.1f} pts, ≥+{t['lb'] * 100:.1f})"
                        else:
                            sec = nm.get(k[1]) if len(k) > 1 else None
                            text = (f"vs {ename} take {sec} 2nd" if up and k[0] == up[0] and sec
                                    else f"vs {ename} open {label}") + \
                                   f" (+{t['diff'] * 100:.1f} pts, ≥+{t['lb'] * 100:.1f})"
                        if pre:
                            text += " [prior proposed, data confirmed]"
                        devs.append(dict(t, enemy=ename, arm=arm_a, text=text))
            out["matchups"].append(info)
        return devs

    def _prior_only(self, out, name, ids, nm, by_name, b):
        mfname, unames = ABILITY_PRIOR["snapshot"].get(name, (None, []))
        if mfname not in by_name:
            out["why"] = "no qualifying ability data" + ("" if b is not None else " (offline / API down)") + \
                         " and no prior for this hero"
            return out
        mf = by_name[mfname]
        unlock = [by_name[u] for u in unames if u in by_name]
        order = complete([], ids, mf, unlock)
        out.update(order=[nm[a] for a in order], max_first=mfname, unlock_order=[nm[a] for a in unlock_order(order)],
                   maxed_order=[nm[a] for a in maxed_order(order)], basis="prior", ok=True, data_depth=0,
                   why=f"prior (dated snapshot {ABILITY_PRIOR['snapshot_date']}, not live data): no qualifying "
                       "ability data" + ("" if b is not None else " - offline / API down"))
        return out

    # -- async + prefetch
    def recommend_async(self, hero, enemy_laners, enemies, rank_band, callback):
        def run():
            try:
                callback(self.recommend(hero, enemy_laners, enemies, rank_band))
            except Exception as e:
                self.log.record("abilities", "recommend_crashed", error=repr(e)[:300])
                callback({"hero": str(hero), "ok": False, "basis": "none", "order": [], "why": "ability advice error (logged)"})
        threading.Thread(target=run, daemon=True, name="abilities").start()

    def prefetch(self, heroes=None, rank_band=None, matchups=True):
        """Warm baseline + matchup caches (pool heroes first). Blocking; run it on a background thread.
        -> {"ok": n, "failed": n}."""
        lo, hi = band_badges(rank_band)
        names = list(heroes) if heroes else self.pol["pool"]
        res = {"ok": 0, "failed": 0}
        for h in names:
            hid = self.hero_id(h)
            try:
                b = self.baseline(hid, lo, hi) if hid is not None else None
                ok = b is not None
                if ok and matchups:
                    ok = self.matchup_rows(hid, b["t0"], b["lo"], b["hi"])[0] is not None
            except Exception as e:
                self.log.record("abilities", "prefetch_failed", hero=str(h), error=repr(e)[:300])
                ok = False
            res["ok" if ok else "failed"] += 1
        self.log.record("abilities", "prefetch", **res, heroes=len(names))
        return res

    def prefetch_async(self, heroes=None, rank_band=None, callback=None):
        def run():
            r = self.prefetch(heroes, rank_band)
            if callback:
                callback(r)
        t = threading.Thread(target=run, daemon=True, name="abilities-prefetch")
        t.start()
        return t


# ---------------------------------------------------------------- tree + prior helpers
def _children(tree):
    kids = {}
    for node in tree:
        a = tuple(node["abilities"])
        kids.setdefault(a[:-1], []).append(node)
    return kids


def _maxes_at_end(a, mf):
    """Prefix whose last entry is the 4th point of mf, with nothing maxed before: a max-first decision node."""
    return bool(a) and a[-1] == mf and list(a).count(mf) == 4 and max_first(a) == mf


def _walk(tree, mf, unlock):
    """Path through the tree consistent with the decisions. Each step takes the child that leads the
    most players to actually max `mf` first (decision nodes below it), then plain popularity once mf
    is maxed. Popularity, not WR: deep prefixes are survivorship-biased (see module docstring)."""
    kids, path = _children(tree), ()
    dec = [tuple(n["abilities"]) + (n["matches"],) for n in tree
           if _maxes_at_end(n["abilities"], mf) and consistent(n["abilities"], mf, unlock)]

    def score(c):
        a = tuple(c["abilities"])
        if max_first(a) == mf:
            return c["matches"]
        return sum(d[-1] for d in dec if d[:len(a)] == a and len(d) - 1 >= len(a))

    while True:
        ok = [c for c in kids.get(path, []) if consistent(c["abilities"], mf, unlock)]
        if not ok:
            return list(path)
        path = tuple(max(ok, key=lambda c: (score(c), c["matches"]))["abilities"])


def _unlock_pairs(tree, mf=None):
    """Players by first-two unlocks. With mf: only players who max mf first (decision nodes, split by
    their first two unlocks; a node with one unlock so far is split over its children). Without (or
    if the tree is too sparse): nodes x^k y partition all players. Counts lose rare paths to the tree's
    min_matches; players = largest constituent node (a distinct-player LOWER bound)."""
    def add(out, key, node):
        o = out.setdefault(key, {"wins": 0, "matches": 0, "players": 0})
        o["wins"] += node["wins"]
        o["matches"] += node["matches"]
        o["players"] = max(o["players"], node["players"])

    if mf is not None:
        kids, out = _children(tree), {}
        for node in tree:
            a = node["abilities"]
            if not _maxes_at_end(a, mf):
                continue
            u = unlock_order(a)
            if len(u) >= 2:
                add(out, tuple(u[:2]), node)
            else:
                for c in kids.get(tuple(a), []):
                    if c["abilities"][-1] != u[0]:
                        add(out, (u[0], c["abilities"][-1]), c)
        if out:
            return out
    out = {}
    for node in tree:
        a = node["abilities"]
        if len(a) < 2 or a[-1] == a[0] or any(x != a[0] for x in a[:-1]):
            continue
        add(out, (a[0], a[-1]), node)
    return out


def _prior_hints(hero, laners, enemies, nm):
    """Labelled mechanics hints; each may PROPOSE one matchup test (kind u12: escape unlocked 2nd)."""
    out = []
    esc = ABILITY_PRIOR["escape"].get(hero)
    by_name = {v: k for k, v in nm.items()}
    for e in laners:
        tool = ABILITY_PRIOR["dive"].get(e)
        if esc and tool:
            out.append({"enemy": e, "kind": "u12", "key": None, "esc": by_name.get(esc),
                        "text": f"prior (mechanics, not data): {e} all-ins with {tool} - unlock {esc} early"})
    divers = [e for e in enemies if e and e in ABILITY_PRIOR["dive"] and e not in laners]
    if esc and len(divers) >= 2:
        out.append({"enemy": None, "kind": None, "key": None,
                    "text": f"prior (mechanics, not data): {len(divers)} divers on their team - keep {esc} ready"})
    return out


# ---------------------------------------------------------------- card
def card_line(rec):
    """'Skill: max Afterburn → Flame Dash; vs Haze take Napalm 2nd' - empty when there is nothing."""
    if not rec or not rec.get("ok") or not rec.get("max_first"):
        return ""
    mx = rec.get("maxed_order") or [rec["max_first"]]
    s = "Skill: max " + " → ".join(mx[:2])
    if rec.get("basis") == "prior":
        return s + " (prior)"
    dev = max(rec.get("deviations") or [], key=lambda d: d["lb"], default=None)
    if dev:
        s += "; " + dev["text"].split(" (")[0]
    return s


def public(rec):
    """JSON-safe compact view for the control center (snapshot field 'abilities')."""
    if not rec:
        return None
    return {"ok": bool(rec.get("ok")), "hero": rec.get("hero"), "card": card_line(rec), "basis": rec.get("basis"),
            "order": rec.get("order") or [], "max_first": rec.get("max_first"),
            "maxed_order": rec.get("maxed_order") or [], "unlock_order": rec.get("unlock_order") or [],
            "why": rec.get("why", ""), "n": rec.get("n", 0), "players": rec.get("players", 0),
            "wr_lb": rec.get("wr_lb"), "window": rec.get("window", ""), "data_depth": rec.get("data_depth", 0),
            "prior_hints": rec.get("prior_hints") or [],
            "matchups": [{"enemy": m["enemy"], "n": m["n"], "baseline_wr": m.get("baseline_wr"),
                          "mvp_rate": m.get("mvp_rate"),
                          "best": max(({"label": t["label"], "diff": t["diff"], "lb": t["lb"], "n": t["n"]}
                                       for t in m.get("tests", [])), key=lambda t: t["lb"], default=None)}
                         for m in rec.get("matchups") or []]}


# ---------------------------------------------------------------- small IO helpers
def _offline(url):
    raise ConnectionError("network disabled (mid-match): cache only")


def _tmp_cache():
    base = Path(os.environ["LOCALAPPDATA"]) if os.name == "nt" else Path.home() / ".cache"
    return base / "deadlock-timers" / "api-cache"


def _read_json(f):
    try:
        return json.loads(Path(f).read_text())
    except (OSError, ValueError):
        return None


def _write_json(f, data):
    try:
        f.parent.mkdir(parents=True, exist_ok=True)
        tmp = f.with_name(f"{f.name}.{os.getpid()}.{threading.get_ident()}.tmp")
        tmp.write_text(json.dumps(data))
        os.replace(tmp, f)
    except OSError:
        pass


def _freeze(rows):
    return {k: [dict(r, key=list(r["key"]) if isinstance(r["key"], tuple) else r["key"]) for r in v]
            if isinstance(v, list) else v for k, v in rows.items()}


def _revive(rows):
    return {k: [dict(r, key=tuple(r["key"]) if isinstance(r["key"], list) else r["key"]) for r in v]
            if isinstance(v, list) else v for k, v in rows.items()}


_DEFAULT = None


def recommend(hero, enemy_laners=(), enemies=(), rank_band=None):
    """Module-level convenience using a lazily built advisor on the packaged gamedata."""
    global _DEFAULT
    if _DEFAULT is None:
        from .routes import load_gamedata
        from .buildplan import load_facts
        from .teamintel import patch_min_unix
        gd = load_gamedata()
        _DEFAULT = AbilityAdvisor(gd, patch_min_unix=patch_min_unix(load_facts(gd)))
    return _DEFAULT.recommend(hero, enemy_laners, enemies, rank_band)
