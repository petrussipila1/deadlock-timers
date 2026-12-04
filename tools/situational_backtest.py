"""Backtest of the situational advisor on HELD-OUT matches (chronological split).

    python3 tools/situational_backtest.py --heroes Infernus,Vindicta,Haze,Mina,Wraith --jobs 3

Per hero: train the model on the earliest 75% of matches, then on the latest 25%:
  * for every purchase decision, each policy names ONE item among the real options (not held, affordable):
      advisor        top recommended item with a WIN edge (win lower bound > 0 in that context); silent otherwise
      advisor_mvp    decisions where the advisor only has an MVP-edge pick (MVP lower bound > 0, win unclear)
      advisor_any    top estimated win uplift even without confidence (shows what the gates buy)
      advisor_blind  advisor with only match time / souls / inventory (no lead, enemy heroes or items)
      popular        most bought item at that net worth (training data)
      best_build     next unheld item of the highest-WR published build (buildfinder; pre-match API call)
      buildplan      buildplan.plan(...).buy_now[0] with item-flow quality (no team counters; row subsample)
  * "followed" = the player bought exactly that item at that decision. We compare followed vs not followed:
      raw       difference in win / MVP rate (CONFOUNDED - shown for contrast only)
      adjusted  difference in outcome residuals Y - m(x), m = outcome model fitted on the training
                matches from the pre-purchase state only (no item information)
    95% CIs: cluster bootstrap over players. Still observational: "associated with", not "causes".
  * replication: effects re-estimated on the held-out matches alone vs the trained (shrunk) main effects.
Results -> research/situational_backtest.json (numbers quoted in research/situational.md).
"""
import argparse
import json
import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

BACKTEST_POLICY = {
    "version": "2026-11-29a",
    "test_fraction": 0.25,
    "bootstrap": 400,
    "seed": 7,
    "buildplan_rows": 3000,
    "min_followed": 30,
}


def boot_diff(y, f, clusters, reps, seed):
    """Mean(y | f) - mean(y | ~f) with a cluster-bootstrap 95% CI. -> (diff, lo, hi, n_f, n_not)."""
    import numpy as np
    f = f.astype(bool)
    n1, n0 = int(f.sum()), int((~f).sum())
    if n1 == 0 or n0 == 0:
        return None, None, None, n1, n0
    _, inv = np.unique(clusters, return_inverse=True)
    G = inv.max() + 1
    s1, c1 = np.bincount(inv, y * f, G), np.bincount(inv, f.astype(float), G)
    s0, c0 = np.bincount(inv, y * ~f, G), np.bincount(inv, (~f).astype(float), G)
    diff = s1.sum() / c1.sum() - s0.sum() / c0.sum()
    rng = np.random.default_rng(seed)
    out = []
    for _ in range(reps):
        w = rng.multinomial(G, np.full(G, 1.0 / G))
        a, b = (w * c1).sum(), (w * c0).sum()
        if a > 0 and b > 0:
            out.append((w * s1).sum() / a - (w * s0).sum() / b)
    lo, hi = np.percentile(out, [2.5, 97.5]) if out else (None, None)
    return float(diff), float(lo), float(hi), n1, n0


def option_mask(d, ids, facts, pol):
    """[n, len(ids)] bool: item is a real option at that decision."""
    import numpy as np
    from deadlock_timers.situational import model as M
    pos = {i: n for n, i in enumerate(d["meta"]["item_ids"])}
    out = np.zeros((len(d["win"]), len(ids)), dtype=bool)
    for c, iid in enumerate(ids):
        out[:, c] = M.eligible(d, pos[iid], facts, pol)[0]
    return out


def run_hero(hero_id, pol=BACKTEST_POLICY, network=True, root=None, log=print):
    import numpy as np
    from deadlock_timers import buildplan as bp
    from deadlock_timers.situational import dataset as D, model as M
    gd = D._gamedata()
    facts = bp.load_facts(gd)
    name = {h["id"]: h["name"] for h in gd["heroes"]}[hero_id]
    d = D.load_decisions(hero_id, gd, D.MatchStore(root), facts)
    res = {"hero": name, "hero_id": hero_id, "matches": d["meta"]["matches"], "policy": pol["version"]}
    starts = d["start"][np.unique(d["match"], return_index=True)[1]]
    if len(starts) < 2 * M.MODEL_POLICY["min_matches"]:
        res["note"] = "too few matches for a train/test split"
        return res
    cut = np.quantile(starts, 1 - pol["test_fraction"])
    tr, te = D.subset(d, d["start"] < cut), D.subset(d, d["start"] >= cut)
    for part in (tr, te):
        part["meta"] = dict(d["meta"], matches=int(len(np.unique(part["match"]))))
    model, rows, note = M.train(tr, facts, gd, patch_min_unix=None)
    if model is None:
        res["note"] = note
        return res
    res.update(train_matches=tr["meta"]["matches"], test_matches=te["meta"]["matches"],
               test_decisions=int(len(te["win"])), test_players=int(len(np.unique(te["player"]))),
               items=len(model["items"]), significant=model["data"]["significant"], tested=model["data"]["tested"],
               sig_main=sorted(([facts["items"][k]["name"], o, v[0], v[1]] for k, it in model["items"].items()
                                for o, v in it["main"].items() if v[3]), key=lambda x: -abs(x[2]))[:12],
               sig_terms=sorted(([facts["items"][k]["name"]] + t[:4] for k, it in model["items"].items()
                                 for t in it["terms"]), key=lambda x: -abs(x[3]))[:12])
    # outcome residuals on the test matches (model fitted on train only)
    spec = M.feature_spec(tr)
    Xtr, st = M.standardise(M.raw_features(tr, spec))
    Xte, _ = M.standardise(M.raw_features(te, spec), st)
    resid = {}
    for o in M.OUTCOMES:
        w = M.fit_logit(Xtr, tr[o].astype(float), M.MODEL_POLICY["ridge"], M.MODEL_POLICY["newton_iters"])
        resid[o] = te[o] - M.predict_logit(w, Xte)
    del Xtr, Xte
    ids = [int(k) for k in sorted(model["items"])]
    all_ids = d["meta"]["item_ids"]
    opt = option_mask(te, ids, facts, M.MODEL_POLICY)
    chosen = np.array(all_ids)[te["item"]]
    n = len(chosen)
    picks = {}

    def advisor(use, basis):
        s = M.score_rows(model, te, use=use)
        (wu, wl), (mu, ml) = s["win"], s["mvp"]
        me = model["min_effect_pp"]
        by_win = (wl > 0) & (wu >= me)
        by_mvp = (ml > 0) & (mu >= me) & (wu >= 0)
        if basis == "win":
            sc = np.where(by_win & opt, wl + model["mvp_weight"] * ml, -np.inf)
        elif basis == "mvp":                      # rows where the advisor's top pick is an MVP-only pick
            sc = np.where(by_mvp & opt, ml, -np.inf)
            sc[(by_win & opt).any(1)] = -np.inf
        else:
            sc = np.where(opt, wu, -np.inf)
        top = sc.argmax(1)
        ok = np.isfinite(sc[np.arange(n), top])
        return np.where(ok, np.array(ids)[top], -1), wu[np.arange(n), top]
    picks["advisor"], pred = advisor(("lead", "tag", "enemy"), "win")
    picks["advisor_mvp"], _ = advisor(("lead", "tag", "enemy"), "mvp")
    picks["advisor_any"], _ = advisor(("lead", "tag", "enemy"), "any")
    picks["advisor_blind"], _ = advisor((), "win")
    res["advisor_predicted_win_pp"] = float(pred[picks["advisor"] >= 0].mean()) if (picks["advisor"] >= 0).any() else None

    # popular: most bought at this net worth among the options (all items)
    opt_all = option_mask(te, all_ids, facts, M.MODEL_POLICY)
    bk = M.MODEL_POLICY["nw_buckets"]
    btr = np.searchsorted(bk, tr["nw"], side="right") - 1
    bte = np.searchsorted(bk, te["nw"], side="right") - 1
    pop = np.full(n, -1)
    for k in range(len(bk)):
        cnt = np.bincount(tr["item"][btr == k], minlength=len(all_ids)).astype(float)
        sel = np.flatnonzero(bte == k)
        if len(sel):
            sc = np.where(opt_all[sel], cnt[None, :], -1.0)
            top = sc.argmax(1)
            pop[sel] = np.where(sc[np.arange(len(sel)), top] > 0, np.array(all_ids)[top], -1)
    picks["popular"] = pop
    pos_all = {i: c for c, i in enumerate(all_ids)}

    if network:
        try:
            from deadlock_timers.buildfinder import BuildFinder
            from deadlock_timers.intel import Api
            from deadlock_timers.teamintel import patch_min_unix, team_policy
            api = Api()
            t0 = patch_min_unix(facts, team_policy(facts))
            fnd = BuildFinder(gd, api, patch_min_unix=t0).find(hero_id)
            if fnd.ok and fnd.best:
                by_name = {it["name"]: it["id"] for it in facts["items"].values()}
                order = [by_name[nm] for _, names in fnd.best[0].phases for nm in names if nm in by_name]
                order = list(dict.fromkeys(order))
                bb = np.full(n, -1)
                for iid in reversed(order):
                    bb = np.where(opt_all[:, pos_all[iid]], iid, bb)
                picks["best_build"] = bb
                res["best_build"] = {"name": fnd.best[0].name, "matches": fnd.best[0].matches,
                                     "players": fnd.best[0].players, "clear": fnd.best[0].clear, "window": fnd.window}
            else:
                res["best_build"] = {"note": fnd.note or "no qualifying build"}
            flow = api.get("analytics/item-flow-stats", hero_ids=hero_id, min_unix_timestamp=t0)
            if flow:
                cands = bp.rank_candidates(gd, flow=flow, facts=facts)
                rng = np.random.default_rng(pol["seed"])
                sel = rng.choice(n, size=min(n, pol["buildplan_rows"]), replace=False)
                bpk = np.full(n, -2)                       # -2 = not evaluated (subsample)
                by_name = {it["name"]: it["id"] for it in facts["items"].values()}
                for i in sel:
                    held = [str(all_ids[j]) for j in np.flatnonzero(te["owned"][i])]
                    p = bp.plan(hero_id, held, int(te["budget"][i]), gd, cands, facts=facts,
                                match_time_s=float(te["minute"][i]) * 60)
                    bpk[i] = by_name.get(p.buy_now[0], -1) if p.buy_now else -1
                picks["buildplan"] = bpk
        except Exception as e:
            res["baseline_error"] = repr(e)[:300]

    res["policies"] = {}
    for pname, pk in picks.items():
        rows_ok = pk >= 0
        f = (pk == chosen)[rows_ok]
        out = {"decisions_with_pick": int(rows_ok.sum()), "coverage": float(rows_ok.mean()) if pname != "buildplan"
               else float(rows_ok.sum() / max((pk != -2).sum(), 1)),
               "followed": int(f.sum()), "followed_players": int(len(np.unique(te["player"][rows_ok][f])))}
        if f.sum() >= pol["min_followed"]:
            for o in M.OUTCOMES:
                y = te[o][rows_ok].astype(float)
                raw = boot_diff(y, f, te["player"][rows_ok], pol["bootstrap"], pol["seed"])
                adj = boot_diff(resid[o][rows_ok], f, te["player"][rows_ok], pol["bootstrap"], pol["seed"])
                out[o] = {"raw_pp": [round(100 * x, 2) for x in raw[:3]], "adj_pp": [round(100 * x, 2) for x in adj[:3]],
                          "rate_followed": round(float(y[f].mean()) * 100, 2), "rate_other": round(float(y[~f].mean()) * 100, 2)}
        else:
            out["note"] = "too few followed decisions"
        res["policies"][pname] = out

    # replication of main effects on the held-out matches alone
    try:
        rows_te, _ = M.estimate(te, facts, M.MODEL_POLICY)
        te_main = {(r["item"], r["outcome"]): r for r in rows_te if r["term"] == "main" and r["gate"] is None}
        res["replication"] = {}
        for o in M.OUTCOMES:
            pairs = [(r["shrunk"], r["est"], te_main[(r["item"], o)]["est"], te_main[(r["item"], o)]["se"], r["sig"])
                     for r in rows if r["term"] == "main" and r["gate"] is None and r["outcome"] == o
                     and (r["item"], o) in te_main]
            if len(pairs) >= 5:
                a = np.array([p[:4] for p in pairs], dtype=float)
                sig = np.array([p[4] for p in pairs])
                wts = 1 / a[:, 3] ** 2
                slope = float((wts * a[:, 0] * a[:, 2]).sum() / max((wts * a[:, 0] ** 2).sum(), 1e-12))
                res["replication"][o] = {
                    "items": len(pairs), "corr_raw": round(float(np.corrcoef(a[:, 1], a[:, 2])[0, 1]), 3),
                    "slope_test_on_shrunk": round(slope, 3) if (a[:, 0] ** 2).sum() > 0 else None,
                    "sig_items": int(sig.sum()),
                    "sig_same_sign": int((np.sign(a[sig, 1]) == np.sign(a[sig, 2])).sum()),
                    "sig_mean_train_shrunk_pp": round(float(100 * np.abs(a[sig, 0]).mean()), 2) if sig.any() else None,
                    "sig_mean_test_signed_pp": round(float(100 * (np.sign(a[sig, 0]) * a[sig, 2]).mean()), 2) if sig.any() else None}
    except Exception as e:
        res["replication_error"] = repr(e)[:300]
    return res


def _job(args):
    hid, network, root = args
    t = time.time()
    try:
        r = run_hero(hid, network=network, root=root)
    except Exception as e:
        import traceback
        r = {"hero_id": hid, "error": repr(e)[:300], "trace": traceback.format_exc()[-1500:]}
    r["seconds"] = round(time.time() - t)
    return r


def fmt(r):
    out = [f"== {r.get('hero', r.get('hero_id'))}: {r.get('note') or r.get('error') or ''}"]
    if "policies" not in r:
        return "\n".join(out)
    out[0] = (f"== {r['hero']}: train {r['train_matches']} / test {r['test_matches']} matches, "
              f"{r['test_decisions']} test decisions, {r['significant']} significant terms of {r['tested']} tested")
    for p, v in r["policies"].items():
        line = f"  {p:<14} picks {v['coverage'] * 100:5.1f}%  followed {v['followed']:>6}"
        for o in ("win", "mvp"):
            if o in v:
                a, lo, hi = v[o]["adj_pp"]
                line += f" | {o} adj {a:+.2f} [{lo:+.2f},{hi:+.2f}] raw {v[o]['raw_pp'][0]:+.2f}"
        out.append(line + (" | " + v["note"] if "note" in v else ""))
    for o, v in (r.get("replication") or {}).items():
        out.append(f"  replication {o}: corr {v['corr_raw']}, slope {v['slope_test_on_shrunk']}, "
                   f"sig {v['sig_same_sign']}/{v['sig_items']} same sign, test {v['sig_mean_test_signed_pp']}pp "
                   f"vs train {v['sig_mean_train_shrunk_pp']}pp")
    return "\n".join(out)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--heroes", required=True)
    ap.add_argument("--jobs", type=int, default=1)
    ap.add_argument("--no-network", action="store_true", help="skip the buildfinder / buildplan baselines")
    ap.add_argument("--root", default=None)
    ap.add_argument("--out", default=str(ROOT / "research" / "situational_backtest.json"))
    a = ap.parse_args(argv)
    from deadlock_timers.situational.dataset import _gamedata
    names = {h["name"].lower(): h["id"] for h in _gamedata()["heroes"]}
    ids = [names[x.strip().lower()] for x in a.heroes.split(",") if x.strip()]
    jobs = [(h, not a.no_network, a.root) for h in ids]
    if a.jobs > 1:
        os.environ.setdefault("OMP_NUM_THREADS", "4")
        os.environ.setdefault("OPENBLAS_NUM_THREADS", "4")
        from multiprocessing import get_context
        with get_context("spawn").Pool(a.jobs) as pool:
            results = []
            for r in pool.imap(_job, jobs):
                print(fmt(r), flush=True)
                results.append(r)
    else:
        results = []
        for j in jobs:
            r = _job(j)
            print(fmt(r), flush=True)
            results.append(r)
    try:
        old = {r["hero_id"]: r for r in json.loads(Path(a.out).read_text())["results"]}
    except (OSError, ValueError, KeyError):
        old = {}
    for r in results:
        old[r["hero_id"]] = r
    Path(a.out).write_text(json.dumps({"policy": BACKTEST_POLICY, "results": [old[k] for k in sorted(old)]}, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
