"""Held-out check of deadlock_timers.abilities (chronological split of the current patch window).

    python3 tools/ability_backtest.py --heroes Infernus,Vindicta,Haze,Mina,Wraith

Per hero, the patch window [t0, now) is split at its midpoint:
  baseline   choose() on the first half (ability-max-first-stats + order tree), then the chosen
             option vs the consensus re-measured on the second half alone.
  matchup    ONE SQL query per hero with a half flag. For EVERY enemy laner, the matchup guard is run
             on the first half exactly as recommend() runs it for one laner (Bonferroni over that
             laner's alternatives, shrink toward the first-half all-matchup difference). For every
             test we keep the first-half shrunk difference and the second-half raw difference:
               fired        tests whose lower bound cleared mu_min_edge_pp (would change the order)
               replicated   fired tests whose second-half difference is > 0 / whose 90% bound is > 0
               calibration  slope of second-half raw diff on first-half shrunk diff over all tests
                            (1 = honest shrinkage, ~0 = the "effects" are noise)
SQL budget: 2 req/min, 20 req/h per IP - the module's Gate spaces the calls.
Results -> research/abilities_backtest.json.
"""
import argparse
import json
import math
import sys
import time
import urllib.parse
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from deadlock_timers.abilities import (ABILITY_POLICY, API, AbilityAdvisor, _unlock_pairs, choose,  # noqa: E402
                                       matchup_test, normalize_sql, sql_query)
from deadlock_timers.buildplan import load_facts  # noqa: E402
from deadlock_timers.intel import bonferroni_z  # noqa: E402
from deadlock_timers.routes import load_gamedata  # noqa: E402
from deadlock_timers.teamintel import patch_min_unix  # noqa: E402


def wr(o):
    return o["wins"] / o["matches"] if o and o["matches"] else None


def diff_se(a, b):
    pa, pb = wr(a), wr(b)
    return pa - pb, math.sqrt(pa * (1 - pa) / a["matches"] + pb * (1 - pb) / b["matches"])


def baseline_holdout(adv, hid, ids, t0, tm, pol):
    def window(lo_t, hi_t):
        c = dict(hero_id=hid, min_unix_timestamp=lo_t, max_unix_timestamp=hi_t)
        mf = {r["ability_id"]: r for r in adv.api.get("analytics/ability-max-first-stats", min_matches=1, **c) or []
              if r.get("ability_id") in ids}
        tree = adv.api.get("analytics/ability-order-tree", min_matches=pol["tree_min_matches"], **c) or []
        return mf, tree
    mf_tr, tree_tr = window(t0, tm)
    mf_te, tree_te = window(tm, None)
    p0 = sum(o["wins"] for o in mf_tr.values()) / max(1, sum(o["matches"] for o in mf_tr.values()))
    pick, cons, tests, _ = choose(mf_tr, pol, p0)
    out = {"train_n": sum(o["matches"] for o in mf_tr.values()), "test_n": sum(o["matches"] for o in mf_te.values()),
           "mf_pick": pick, "mf_consensus": cons, "mf_changed": pick != cons}
    if pick is not None and pick != cons and pick in mf_te and cons in mf_te:
        d, se = diff_se(mf_te[pick], mf_te[cons])
        out.update(mf_test_diff=d, mf_test_se=se, mf_test_lb90=d - 1.645 * se)
    u_tr, u_te = _unlock_pairs(tree_tr, pick), _unlock_pairs(tree_te, pick)
    up, ucons, _, _ = choose(u_tr, pol, p0) if u_tr else (None, None, [], {})
    out.update(u12_pick=up and list(up), u12_consensus=ucons and list(ucons), u12_changed=up != ucons)
    if up is not None and up != ucons and up in u_te and ucons in u_te:
        d, se = diff_se(u_te[up], u_te[ucons])
        out.update(u12_test_diff=d, u12_test_se=se)
    out["_mf_tr"], out["_u_tr"] = mf_tr, u_tr
    return out


def matchup_holdout(adv, hid, ids, t0, tm, base, pol, heroes):
    url = API + "sql?" + urllib.parse.urlencode({"query": sql_query(hid, ids, t0, split_unix=tm)})
    if not adv.sql_gate.acquire(600):
        raise RuntimeError("sql budget")
    rows = normalize_sql(adv.fetch(url, pol["sql_timeout_s"], adv.sql_gate))
    halves = [{k: [r for r in v if r.get("half", 0) == h] for k, v in rows.items()} for h in (0, 1)]
    mf = base["mf_pick"]
    up = tuple(base["u12_pick"]) if base["u12_pick"] else None
    res = []
    enemies = sorted({r["enemy"] for r in halves[0]["mf"]})
    per = {}
    for e in enemies:
        idx = []
        for hv in halves:
            idx.append({"mf": {r["key"]: r for r in hv["mf"] if r["enemy"] == e},
                        "u12": {r["key"]: r for r in hv["u12"] if r["enemy"] == e and r.get("mf") == mf}})
        cand = [("mf", k) for k in idx[0]["mf"] if k not in (None, mf)] + \
               [("u12", k) for k in idx[0]["u12"] if k and len(k) == 2 and k != up]
        per[e] = (idx, cand)
    big = lambda r: r["matches"] >= pol["mu_min_matches"] and r["players"] >= pol["mu_min_players"]
    m_hero = sum(1 for idx, cand in per.values() for kind, k in cand if big(idx[0][kind][k]))
    for e in enemies:
        idx, cand = per[e]
        z = bonferroni_z(max(len(cand), m_hero) if pol.get("mu_family") == "hero" else len(cand), pol["mu_alpha"])
        for kind, k in cand:
            bkey = mf if kind == "mf" else up
            if bkey is None:
                continue
            opts = base["_mf_tr"] if kind == "mf" else base["_u_tr"]
            d0 = (wr(opts[k]) - wr(opts[bkey])) if k in opts and bkey in opts else 0.0
            t = matchup_test(idx[0][kind].get(k), idx[0][kind].get(bkey), d0, pol, z)
            if t is None:
                continue
            a1, b1 = idx[1][kind].get(k), idx[1][kind].get(bkey)
            rec = {"enemy": heroes.get(e, e), "kind": kind, "key": k if kind == "mf" else list(k),
                   "train_shrunk": t["diff"], "train_raw": t["raw"], "train_lb": t["lb"],
                   "fired": t["lb"] >= pol["mu_min_edge_pp"] / 100, "train_n": idx[0][kind][k]["matches"]}
            if a1 and b1 and a1["matches"] >= 50 and b1["matches"] >= 50:
                d, se = diff_se(a1, b1)
                rec.update(test_raw=d, test_se=se, test_n=a1["matches"])
            res.append(rec)
    return res


def summarize(tests):
    paired = [t for t in tests if "test_raw" in t]
    fired = [t for t in paired if t["fired"]]
    slope = None
    if len(paired) >= 5:
        xs, ys = [t["train_shrunk"] for t in paired], [t["test_raw"] for t in paired]
        mx, my = sum(xs) / len(xs), sum(ys) / len(ys)
        vx = sum((x - mx) ** 2 for x in xs)
        slope = sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / vx if vx else None
    return {"tests": len(tests), "paired": len(paired), "fired": len(fired),
            "fired_test_positive": sum(t["test_raw"] > 0 for t in fired),
            "fired_test_lb90_positive": sum(t["test_raw"] - 1.645 * t["test_se"] > 0 for t in fired),
            "fired_mean_test_diff_pp": (sum(t["test_raw"] for t in fired) / len(fired) * 100) if fired else None,
            "calibration_slope": slope,
            "raw_test_sd_pp": (sum(t["test_raw"] ** 2 for t in paired) / len(paired)) ** 0.5 * 100 if paired else None}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--heroes", default=",".join(ABILITY_POLICY["pool"]))
    ap.add_argument("--out", default=str(ROOT / "research" / "abilities_backtest.json"))
    a = ap.parse_args()
    gd = load_gamedata()
    t0 = patch_min_unix(load_facts(gd))
    adv = AbilityAdvisor(gd, patch_min_unix=t0)
    now = int(time.time())
    tm = (t0 + now) // 2 // 3600 * 3600          # hour-aligned midpoint (API cache friendly)
    pol = ABILITY_POLICY
    report = {"policy": pol["version"], "t0": t0, "split": tm, "now": now, "heroes": {}}
    for name in a.heroes.split(","):
        hid = adv.hero_id(name.strip())
        ids = [x["id"] for x in adv.abilities(hid)]
        nm = {x["id"]: x["name"] for x in adv.abilities(hid)}
        base = baseline_holdout(adv, hid, ids, t0, tm, pol)
        try:
            tests = matchup_holdout(adv, hid, ids, t0, tm, base, pol, adv.heroes)
        except Exception as e:
            tests = []
            base["matchup_error"] = repr(e)[:200]
        for t in tests:
            t["label"] = nm.get(t["key"]) if t["kind"] == "mf" else " > ".join(nm.get(x, "?") for x in t["key"])
        b = {k: v for k, v in base.items() if not k.startswith("_")}
        for k in ("mf_pick", "mf_consensus"):
            b[k] = nm.get(b[k])
        for k in ("u12_pick", "u12_consensus"):
            b[k] = [nm.get(x) for x in b[k]] if b[k] else None
        report["heroes"][name] = {"baseline": b, "matchup": summarize(tests),
                                  "fired": [t for t in tests if t["fired"]],
                                  "top_train": sorted(tests, key=lambda t: -t["train_lb"])[:5]}
        print(name, json.dumps(report["heroes"][name]["baseline"]), json.dumps(report["heroes"][name]["matchup"]),
              flush=True)
    Path(a.out).write_text(json.dumps(report, indent=1, default=str))


if __name__ == "__main__":
    main()
