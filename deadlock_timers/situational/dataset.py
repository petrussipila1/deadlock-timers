"""Situational build dataset: a local match store + per-hero purchase DECISION POINTS.

Run PRE-MATCH / offline only (never from the overlay tick):

    python3 -m deadlock_timers.situational.dataset fetch --heroes Infernus,Vindicta --per-hero 6000
    python3 -m deadlock_timers.situational.dataset fetch --all-heroes --pool 20000   # every hero, resumable
    python3 -m deadlock_timers.situational.dataset status

Source: api.deadlock-api.com /v1/matches/metadata (bulk). Only the columns we need are requested
(player info + items + `mvp_rank` + four `stats.*` series) - ~0.14 MB compressed read per match,
charged x2.7 on this endpoint (openapi.json). Fetches are SEQUENTIAL, streamed (ndjson), paged by
match id (resumable cursor per stream), de-duplicated by match id, and stopped by a charge budget.
429/503 honour Retry-After, 504 is never retried (same conventions as intel.Api).

Store (NOT in git): %LOCALAPPDATA%\\deadlock-timers\\situational\\ or ~/.cache/deadlock-timers/situational/
  matches/part-*.jsonl.gz   one compact record per match, all 12 players (so one fetched match feeds
                            every hero in it); account ids are stored only as salted hashes
  state.json                cursors + totals (failure-as-data rows go to the FailureLog)

MVP: Valve's own post-match ranking, exposed by the API as the player column `mvp_rank`
(1 = MVP, 2, 3; only the top three get a rank). No proxy is used: mvp = (mvp_rank == 1).

Decision point = one shop purchase by the hero's player, with the state JUST BEFORE it:
  minute, own net worth (linear interpolation of the 3-min snapshots), spendable budget
  (net worth - cost of held items), team net-worth lead per player, lane lead (vs enemies with the
  same assigned lane), kills/deaths/damage share so far, own held items, enemy heroes, enemy threat
  tags (number of enemies holding >=1 item with a buildplan threat tag), rank, and the outcomes
  win / mvp / top3. Everything is pre-purchase except that interpolation uses the next 3-min snapshot.
"""
import argparse
import gzip
import hashlib
import io
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from calendar import timegm
from pathlib import Path

from ..failures import NullLog

API_URL = "https://api.deadlock-api.com/v1/matches/metadata"

DATASET_POLICY = {
    "version": "2026-11-29a",
    "batch": 400,                    # matches per request (~45 MB json, ~150 MB charge)
    "charge_factor": 2.7,            # openapi: MB are charged 2.7x on matches/metadata
    "budget_mb_default": 20000,      # per CLI run; the IP limit is 65,000 MB/h, 26,000 MB/min
    "pace_mb_per_min": 6000,         # stay far below the per-minute limit, leave room for the overlay's prefetch
    "timeout_s": 180,
    "min_duration_s": 480,           # drop remakes / instant surrenders
    "max_retries": 2,
    "part_matches": 2000,            # matches per store file
    "min_minute": 0.5,               # ignore purchases in the first 30 s (starting souls, no context yet)
    "account_salt": "dl-sit-1",
    "slice_s": 6 * 3600,             # the patch window is sampled evenly in 6 h slices (no time-of-day/region skew)
    "extra_player_columns": "mvp_rank,stats.time_stamp_s,stats.net_worth,stats.player_damage,stats.kills,stats.deaths",
}
THREAT_TAGS = ("healing", "spirit_damage", "bullet_damage", "crowd_control", "invisibility", "barrier")


def base_dir():
    base = Path(os.environ["LOCALAPPDATA"]) if os.name == "nt" else Path.home() / ".cache"
    return base / "deadlock-timers" / "situational"


def _acct(a, pol=DATASET_POLICY):
    """Salted hash: distinct-player counting without keeping account ids."""
    return int(hashlib.sha1(f"{pol['account_salt']}:{a}".encode()).hexdigest()[:12], 16)


def _unix(s):
    try:
        return timegm(time.strptime(s, "%Y-%m-%d %H:%M:%S"))
    except (TypeError, ValueError):
        return 0


# ---------------------------------------------------------------------------------------------
# compact match records
def compact_match(m, shop_ids, pol=DATASET_POLICY):
    """Raw API match -> compact record, or (None, reason). Pure."""
    if m.get("game_mode") not in (None, "Normal") or m.get("not_scored"):
        return None, "not_normal_scored"
    if (m.get("duration_s") or 0) < pol["min_duration_s"]:
        return None, "too_short"
    wt = {"Team0": 0, "Team1": 1}.get(m.get("winning_team"))
    pl = m.get("players") or []
    if wt is None or len(pl) != 12:
        return None, "bad_teams"
    out = []
    for p in pl:
        tm = {"Team0": 0, "Team1": 1}.get(p.get("team"))
        ts = p.get("stats_time_stamp_s") or []
        if tm is None or not ts:
            return None, "no_stats"
        items = [[i["game_time_s"], i["item_id"], i.get("sold_time_s") or 0]
                 for i in p.get("items") or [] if i.get("item_id") in shop_ids]
        out.append({"a": _acct(p.get("account_id"), pol), "h": p.get("hero_id"), "tm": tm,
                    "ln": p.get("assigned_lane"), "k": p.get("kills", 0), "d": p.get("deaths", 0),
                    "as": p.get("assists", 0), "nw": p.get("net_worth", 0), "mvp": p.get("mvp_rank") or 0,
                    "rk": p.get("player_rank_initial_display_rank") or 0,
                    "ab": 1 if p.get("abandon_match_time_s") else 0,
                    "it": items, "ts": ts, "nwS": p.get("stats_net_worth") or [],
                    "dmg": p.get("stats_player_damage") or [], "kS": p.get("stats_kills") or [],
                    "dS": p.get("stats_deaths") or []})
    if sum(1 for p in out if p["tm"] == 0) != 6:
        return None, "bad_teams"
    return {"id": m["match_id"], "t": _unix(m.get("start_time")), "dur": m["duration_s"], "win": wt,
            "badge": m.get("average_badge") or 0, "p": out}, None


class MatchStore:
    def __init__(self, root=None):
        self.root = Path(root) if root else base_dir()
        self.mdir = self.root / "matches"
        self.mdir.mkdir(parents=True, exist_ok=True)
        self.state_f = self.root / "state.json"
        try:
            self.state = json.loads(self.state_f.read_text())
        except (OSError, ValueError):
            self.state = {}
        self.state.setdefault("streams", {})
        self.state.setdefault("charged_mb", 0.0)
        self._ids = None
        self._buf = []

    def ids(self):
        if self._ids is None:
            self._ids = set()
            for line in self.lines():
                try:
                    self._ids.add(int(line[6:line.index(",")]))      # records start with {"id":N,
                except ValueError:
                    continue
        return self._ids

    def parts(self):
        return sorted(self.mdir.glob("part-*.jsonl.gz"))

    def lines(self):
        for f in self.parts():
            try:
                with gzip.open(f, "rt") as fh:
                    yield from fh
            except (OSError, EOFError):
                continue

    def matches(self, hero_id=None):
        """All stored matches; with hero_id only those containing that hero (cheap string prefilter)."""
        needle = f'"h":{hero_id},' if hero_id is not None else None
        for line in self.lines():
            if needle and needle not in line:
                continue
            try:
                yield json.loads(line)
            except ValueError:
                continue                      # torn last line of an interrupted write

    def add(self, rec, pol=DATASET_POLICY):
        if rec["id"] in self.ids():
            return False
        self._ids.add(rec["id"])
        self._buf.append(rec)
        if len(self._buf) >= pol["part_matches"]:
            self.flush()
        return True

    def flush(self):
        if self._buf:
            n = len(self.parts())
            f = self.mdir / f"part-{n:05d}.jsonl.gz"
            tmp = f.with_suffix(".tmp")
            with gzip.open(tmp, "wt", compresslevel=6) as fh:
                for r in self._buf:
                    fh.write(json.dumps(r, separators=(",", ":")) + "\n")
            os.replace(tmp, f)
            self._buf = []
        tmp = self.state_f.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.state, indent=1, sort_keys=True))
        os.replace(tmp, self.state_f)

    def hero_counts(self):
        c = {}
        for m in self.matches():
            for p in m["p"]:
                c[p["h"]] = c.get(p["h"], 0) + 1
        return c


# ---------------------------------------------------------------------------------------------
# fetching
def http_stream(url, pol=DATASET_POLICY, log=None):
    """-> (iterator of raw match dicts, charged MB). Streams ndjson; 429/503 honour Retry-After,
    504 (query timeout) is not retried."""
    log = log or NullLog()
    for attempt in range(pol["max_retries"] + 1):
        req = urllib.request.Request(url, headers={"User-Agent": "deadlock-timers/1", "Accept-Encoding": "gzip"})
        try:
            r = urllib.request.urlopen(req, timeout=pol["timeout_s"])
        except urllib.error.HTTPError as e:
            if e.code in (429, 503) and attempt < pol["max_retries"]:
                log.record("situational", f"http_{e.code}_retry", url=url)
                time.sleep(min(60.0, float(e.headers.get("Retry-After") or 2)))
                continue
            raise
        mb = float(r.headers.get("x-ch-read-compressed-bytes") or 0) / 1e6 * pol["charge_factor"]
        raw = gzip.GzipFile(fileobj=r) if (r.headers.get("Content-Encoding") or "") == "gzip" else r

        def it(raw=raw, r=r):
            try:
                for line in io.TextIOWrapper(raw, encoding="utf-8"):
                    line = line.strip()
                    if line:
                        yield json.loads(line)
            finally:
                r.close()
        return it(), mb


def fetch_stream(store, shop_ids, hero_id=None, want=1000, min_unix=None, min_badge=None, budget_mb=None,
                 pol=DATASET_POLICY, log=None, stream=http_stream, sleep=time.sleep, out=None, max_unix=None):
    """Add up to `want` NEW matches for one stream (hero_id, or None = unfiltered pool), newest first,
    resuming below the stream's cursor. -> {"added", "seen", "charged_mb", "stopped"}."""
    log = log or NullLog()
    key = f"{hero_id or 'all'}:{min_unix or 0}:{min_badge or 0}" + (f":{max_unix}" if max_unix else "")
    st = store.state["streams"].setdefault(key, {"next_max": None, "added": 0, "done": False})
    res = {"added": 0, "seen": 0, "charged_mb": 0.0, "stopped": "want"}
    budget_mb = pol["budget_mb_default"] if budget_mb is None else budget_mb
    while res["added"] < want:
        if st["done"]:
            res["stopped"] = "exhausted"
            break
        if res["charged_mb"] >= budget_mb:
            res["stopped"] = "budget"
            break
        q = {"include_info": "true", "include_player_info": "true", "include_player_items": "true",
             "extra_player_columns": pol["extra_player_columns"], "game_mode": "normal",
             "order_by": "match_id", "order_direction": "desc", "limit": pol["batch"], "format": "ndjson"}
        if hero_id:
            q["hero_ids"] = hero_id
        if min_unix:
            q["min_unix_timestamp"] = min_unix
        if min_badge:
            q["min_average_badge"] = min_badge
        if max_unix:
            q["max_unix_timestamp"] = max_unix
        if st["next_max"] is not None:
            q["max_match_id"] = st["next_max"]
        url = API_URL + "?" + urllib.parse.urlencode(q)
        t0 = time.time()
        try:
            rows, mb = stream(url, pol, log)
            n = 0
            low = None
            skipped = {}
            for m in rows:
                n += 1
                mid = m.get("match_id")
                low = mid if low is None or (mid is not None and mid < low) else low
                rec, why = compact_match(m, shop_ids, pol)
                if rec is None:
                    skipped[why] = skipped.get(why, 0) + 1
                elif store.add(rec, pol):
                    res["added"] += 1
        except Exception as e:                      # failure-as-data; the cursor is unchanged -> resumable
            log.record("situational", "fetch_failed", url=url, error=repr(e)[:300])
            res["stopped"] = "error: " + repr(e)[:120]
            break
        res["seen"] += n
        res["charged_mb"] += mb
        store.state["charged_mb"] += mb
        if skipped:
            log.record("situational", "matches_skipped", stream=key, counts=skipped)
        if n < pol["batch"] or low is None:
            st["done"] = True
        if low is not None:
            st["next_max"] = low - 1
        store.flush()
        if out:
            out(f"  stream {key}: +{n} seen, {res['added']}/{want} new, {res['charged_mb']:.0f} MB charged")
        # pacing: never exceed pace_mb_per_min on average
        need = mb / pol["pace_mb_per_min"] * 60 - (time.time() - t0)
        if need > 0:
            sleep(need)
    st["added"] += res["added"]
    store.flush()
    log.record("situational", "fetch", stream=key, **{k: (round(v, 1) if isinstance(v, float) else v)
                                                       for k, v in res.items()})
    return res


def fetch_sliced(store, shop_ids, hero_id, want, min_unix, min_badge=None, budget_mb=None, pol=DATASET_POLICY,
                 log=None, out=None, now=None, **kw):
    """Spread `want` new matches evenly over the patch window: fixed slice_s slices from min_unix
    (stable boundaries -> every slice keeps its own resumable cursor); two rounds so slices that ran
    dry hand their share to the others."""
    now = now or time.time()
    bounds = []
    a = min_unix
    while a < now:
        bounds.append((a, a + pol["slice_s"] - 1))
        a += pol["slice_s"]
    tot = {"added": 0, "charged_mb": 0.0}
    budget_mb = pol["budget_mb_default"] if budget_mb is None else budget_mb
    for _round in range(2):
        left = want - tot["added"]
        if left <= 0 or not bounds:
            break
        share = -(-left // len(bounds))
        for lo, hi in bounds:
            if tot["added"] >= want or tot["charged_mb"] >= budget_mb:
                break
            r = fetch_stream(store, shop_ids, hero_id, min(share, want - tot["added"]), lo, min_badge,
                             budget_mb - tot["charged_mb"], pol, log, out=out, max_unix=hi, **kw)
            tot["added"] += r["added"]
            tot["charged_mb"] += r["charged_mb"]
    return tot


# ---------------------------------------------------------------------------------------------
# decision points
def _interp(ts, vs, t, v0=0.0):
    """Piecewise-linear value at t from snapshots (ts, vs), anchored at (0, v0)."""
    pt, pv = 0.0, v0
    for a, b in zip(ts, vs):
        if t <= a:
            return pv + (b - pv) * (t - pt) / (a - pt) if a > pt else b
        pt, pv = a, b
    return pv


def item_index(facts):
    ids = sorted(int(k) for k in facts["items"])
    return ids, {i: n for n, i in enumerate(ids)}


def hero_index(gamedata):
    ids = sorted(h["id"] for h in gamedata["heroes"])
    return ids, {i: n for n, i in enumerate(ids)}


def decisions_for(hero_id, matches, facts, gamedata, pol=DATASET_POLICY):
    """-> dict of numpy arrays, one row per purchase decision of `hero_id` (see module docstring).
    Rows are ordered by (match, purchase order); `item` is an index into meta['item_ids']."""
    import numpy as np
    iids, ipos = item_index(facts)
    hids, hpos = hero_index(gamedata)
    items = facts["items"]
    cost = {i: items[str(i)]["cost"] for i in iids}
    comps = {i: items[str(i)]["components"] for i in iids}
    slot = {i: items[str(i)]["slot"] for i in iids}
    tags = {i: [t for t in THREAT_TAGS if t in items[str(i)]["threat"]] for i in iids}
    cats = ("weapon", "vitality", "spirit")
    num, owned_rows, enemy_rows = [], [], []
    n_matches = 0
    for m in matches:
        me = next((p for p in m["p"] if p["h"] == hero_id), None)
        if me is None or me["ab"] or not me["it"]:
            continue
        n_matches += 1
        mine = [p for p in m["p"] if p["tm"] == me["tm"]]
        foes = [p for p in m["p"] if p["tm"] != me["tm"]]
        laners = [p for p in foes if p["ln"] == me["ln"]]
        win = 1 if m["win"] == me["tm"] else 0
        foe_h = [hpos.get(p["h"], -1) for p in foes]
        held = []                                           # [item_id, sold_t]
        for t, iid, sold in sorted(me["it"], key=lambda x: x[0]):
            if t > m["dur"]:
                continue
            row_held = [h for h in held if h[1] == 0 or h[1] >= t]
            if t >= pol["min_minute"] * 60 and iid not in [h[0] for h in row_held]:
                nw = _interp(me["ts"], me["nwS"], t, 600.0)
                inv = {c: 0 for c in cats}
                for h in row_held:
                    inv[slot[h[0]]] += cost[h[0]]
                marg = cost[iid] - sum(cost[c] for c in comps[iid] if c in [h[0] for h in row_held])
                budget = max(nw - sum(inv.values()), marg)
                tn = sum(_interp(p["ts"], p["nwS"], t, 600.0) for p in mine)
                en = sum(_interp(p["ts"], p["nwS"], t, 600.0) for p in foes)
                lane = (nw - sum(_interp(p["ts"], p["nwS"], t, 600.0) for p in laners) / len(laners)) if laners else 0.0
                td = sum(_interp(p["ts"], p["dmg"], t) for p in mine)
                tagc = {tg: 0 for tg in THREAT_TAGS}
                for p in foes:
                    have = set()
                    for bt, bi, bs in p["it"]:
                        if bt < t and (bs == 0 or bs >= t):
                            have.update(tags[bi])
                    for tg in have:
                        tagc[tg] += 1
                num.append([n_matches - 1, me["a"], t / 60.0, nw, budget, (tn - en) / 6.0, lane,
                            _interp(me["ts"], me["kS"], t), _interp(me["ts"], me["dS"], t),
                            (_interp(me["ts"], me["dmg"], t) / td) if td > 0 else 1 / 6,
                            m["badge"], me["rk"] or m["badge"], inv["weapon"], inv["vitality"], inv["spirit"],
                            ipos[iid], marg, win, 1 if me["mvp"] == 1 else 0, 1 if me["mvp"] in (1, 2, 3) else 0,
                            m["t"], m["id"]] + [tagc[tg] for tg in THREAT_TAGS])
                o = np.zeros(len(iids), dtype=bool)
                for h in row_held:
                    o[ipos[h[0]]] = True
                owned_rows.append(o)
                enemy_rows.append(foe_h)
            held.append([iid, sold])
    cols = ["match", "player", "minute", "nw", "budget", "lead", "lane_lead", "kills", "deaths", "dmg_share",
            "badge", "rank", "inv_weapon", "inv_vitality", "inv_spirit", "item", "marg_cost", "win", "mvp", "top3",
            "start", "match_id"] + ["tag_" + t for t in THREAT_TAGS]
    a = np.array(num, dtype=np.float64) if num else np.zeros((0, len(cols)))
    d = {c: a[:, j] for j, c in enumerate(cols)}
    for c in ("match", "player", "item", "win", "mvp", "top3", "start", "match_id"):
        d[c] = d[c].astype(np.int64)
    d["owned"] = np.array(owned_rows, dtype=bool) if owned_rows else np.zeros((0, len(iids)), dtype=bool)
    d["enemy"] = np.array(enemy_rows, dtype=np.int16) if enemy_rows else np.zeros((0, 6), dtype=np.int16)
    d["meta"] = {"hero_id": hero_id, "item_ids": iids, "hero_ids": hids, "matches": n_matches,
                 "tags": list(THREAT_TAGS), "policy": pol["version"]}
    return d


def load_decisions(hero_id, gamedata, store=None, facts=None, pol=DATASET_POLICY):
    from ..buildplan import load_facts
    store = store or MatchStore()
    return decisions_for(hero_id, store.matches(hero_id), facts or load_facts(gamedata), gamedata, pol)


def subset(d, mask):
    """Row subset of a decisions dict (meta shared)."""
    return {k: (v if k == "meta" else v[mask]) for k, v in d.items()}


# ---------------------------------------------------------------------------------------------
def _gamedata():
    f = Path(__file__).resolve().parent.parent / "data" / "gamedata.json"
    return json.loads(f.read_text())


def main(argv=None):
    from ..buildplan import load_facts
    from ..teamintel import patch_min_unix, team_policy
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    f = sub.add_parser("fetch", help="fetch matches (sequential, cached, resumable)")
    f.add_argument("--heroes", default="", help="comma separated hero names or ids")
    f.add_argument("--per-hero", type=int, default=4000, help="target matches in the store per listed hero")
    f.add_argument("--all-heroes", action="store_true", help="also fill the unfiltered pool (feeds every hero)")
    f.add_argument("--pool", type=int, default=10000, help="new unfiltered matches to add with --all-heroes")
    f.add_argument("--budget-mb", type=float, default=DATASET_POLICY["budget_mb_default"],
                   help="max charged MB for this run (IP limit: 65,000/h)")
    f.add_argument("--min-badge", type=int, default=None)
    f.add_argument("--root", default=None)
    s = sub.add_parser("status", help="store size and matches per hero")
    s.add_argument("--root", default=None)
    a = ap.parse_args(argv)
    gd = _gamedata()
    facts = load_facts(gd)
    names = {h["id"]: h["name"] for h in gd["heroes"]}
    store = MatchStore(a.root)
    if a.cmd == "status":
        hc = store.hero_counts()
        size = sum(p.stat().st_size for p in store.parts()) / 1e6
        print(f"{len(store.ids())} matches, {size:.1f} MB in {store.root}; charged so far {store.state['charged_mb']:.0f} MB")
        for h, n in sorted(hc.items(), key=lambda kv: -kv[1]):
            print(f"  {names.get(h, h):<18} {n}")
        return 0
    from ..failures import FailureLog
    log = FailureLog()
    t0 = patch_min_unix(facts, team_policy(facts))
    if t0 is None:
        print("patch boundary unknown for this build: refusing to mix patches (run datarefresh)")
        return 2
    shop = {int(k) for k in facts["items"]}
    left = a.budget_mb
    ids = []
    for tok in [x.strip() for x in a.heroes.split(",") if x.strip()]:
        hid = int(tok) if tok.isdigit() else next((i for i, n in names.items() if n.lower() == tok.lower()), None)
        if hid is None:
            print(f"unknown hero {tok!r}")
            return 2
        ids.append(hid)
    if a.all_heroes and left > 0:
        r = fetch_sliced(store, shop, None, a.pool, t0, a.min_badge, left, log=log, out=print)
        left -= r["charged_mb"]
        print(f"pool: +{r['added']}, {r['charged_mb']:.0f} MB")
    hc = store.hero_counts() if ids else {}
    for hid in ids:
        want = a.per_hero - hc.get(hid, 0)
        if want <= 0 or left <= 0:
            print(f"{names[hid]}: {hc.get(hid, 0)} matches in store, nothing to fetch")
            continue
        print(f"{names[hid]}: fetching {want} more matches")
        r = fetch_sliced(store, shop, hid, want, t0, a.min_badge, left, log=log, out=print)
        left -= r["charged_mb"]
        print(f"{names[hid]}: +{r['added']}, {r['charged_mb']:.0f} MB")
    store.flush()
    return 0


if __name__ == "__main__":
    sys.exit(main())
