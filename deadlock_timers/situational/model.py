"""Situational item model: uplift of buying item a NOW on P(win) / P(MVP), relative to what players in
similar situations actually bought instead. Offline training (numpy); the exported json is evaluated
by SituationalAdvisor in pure Python.

    python3 -m deadlock_timers.situational.model build --heroes Infernus,Vindicta     # or --all

METHOD (and why)
  Observational purchase data is confounded: rich / winning / skilled players buy different items.
  A regularised "item x context" logistic model would put the confounding straight into the item
  coefficients. We use a residual-on-residual (Robinson / R-learner, "double ML") estimator instead:

    1. outcome nuisance   m(x) = P(Y | state before the purchase), NO item information:
       ridge logistic on minute, net worth, budget, team lead, lane lead, K/D and damage share so far,
       rank, investment per category, held items, enemy heroes, enemy threat tags.
    2. propensity         e_a(x) = P(buy item a | state), per item, on rows where a is a real option
       (not held, affordable). Ridge logistic, same features + the item's affordability margin.
    Both are CROSS-FITTED over folds of PLAYERS (a row is never scored by a model fitted on its player;
    propensity folds use a one-step Newton leave-fold-out update from the all-rows optimum).
    3. effect             (Y - m) = (A_a - e_a) * (beta_a + gamma_a . z) + noise        (least squares)
       z = live-observable context, centred: team lead per player (k souls), number of enemies holding
       each threat tag (healing, spirit/bullet damage, CC, invisibility, barrier), enemy hero presence.
       plus one timing term: ln(own net worth / the item's median net worth at purchase), clipped +-1.
       beta_a = uplift in probability points at the average context and usual timing; gamma_a = how it changes.

  Why this estimator: (i) Neyman-orthogonal - errors of m and e only enter as their product, so it is
  robust to either nuisance being imperfect (doubly-robust in that sense); (ii) no inverse-propensity
  weights - rows without overlap get weight (A-e)^2 ~ 0 instead of exploding; (iii) the reference is
  exactly "the alternatives players chose in similar contexts" (the propensity-weighted mix);
  (iv) effects are in probability points and the exported model is a few linear terms per item.

  Honesty guards
    * standard errors are cluster-robust (sandwich) by PLAYER: a match contributes ~25 decisions with one
      outcome, and a player several matches - rows are not independent.
    * support gates: an item needs min_decisions purchases by min_players distinct players; an
      interaction additionally needs int_min_decisions purchases by int_min_players players IN that context.
    * shrinkage toward 0: empirical Bayes per family (main / timing / lead / tag / enemy hero):
      tau^2 = max(0, weighted mean(est^2 - se^2), weights 1/se^4); shrunk = est * tau^2/(tau^2+se^2). Pure noise -> tau^2 = 0 -> 0.
    * multiplicity: Benjamini-Hochberg (q) within each family and outcome. Interaction terms are exported
      only when they pass; main effects are exported with a `sig` flag.
    * the advisor recommends only when the LOWER bound (est - z*sd) of the summed uplift is > 0.
  Still observational: unobserved skill / intent can remain. Uplifts are associations after adjustment.
"""
import argparse
import json
import math
import sys
from pathlib import Path
from statistics import NormalDist

MODEL_POLICY = {
    "version": "2026-11-29a",
    "schema": 1,
    "folds": 5,
    "ridge": 2.0,                 # L2 on standardised nuisance features
    "newton_iters": 7,
    "top_owned": 40,              # held-item indicators in the nuisance features
    "max_items": 50,              # candidate items per hero (most bought first)
    "min_matches": 1500,          # no model for a hero below this (labelled fallback instead)
    "min_decisions": 300,         # item support: purchases...
    "min_players": 150,           # ...by distinct players
    "int_min_decisions": 80,      # interaction support: purchases in that context...
    "int_min_players": 60,        # ...by distinct players
    "lead_clip_k": 6.0,
    "lead_support_k": 1.0,
    "nw_clip": 1.0,               # timing term: z = clip(ln(net worth / item's median net worth at purchase), +-1)
    "nw_support": 0.2,            # ...needs support both clearly earlier and clearly later than usual        # lead term needs support both below -1k and above +1k per player
    "afford_slack": 1.1,          # budget is estimated (interpolated net worth): allow 10% + 100 souls
    "ridge_effect": 1e-3,         # relative ridge on interaction coefficients (enemy dummies sum to 6)
    "fdr_q": 0.10,
    "lb_z": 1.645,                # one-sided 95% lower bound
    "min_effect_pp": 0.5,
    "mvp_weight": 0.5,            # ranking score = win_lb + mvp_weight * mvp_lb (pp)
    "nw_buckets": [0, 2000, 4000, 6500, 9500, 13000, 18000, 25000, 35000],
    "popular_top": 10,
}
OUTCOMES = ("win", "mvp")


def models_dir():
    """Shipped with the package (small json, copied by the installer)."""
    return Path(__file__).resolve().parent.parent / "data" / "situational"


# ---------------------------------------------------------------------------------------------
# features
def feature_spec(d, pol=MODEL_POLICY):
    import numpy as np
    n_items = len(d["meta"]["item_ids"])
    cnt = np.bincount(d["item"], minlength=n_items)
    top = [int(i) for i in np.argsort(-cnt, kind="stable")[: pol["top_owned"]] if cnt[i] > 0]
    kb = d["badge"] > 0
    return {"top_owned": top, "badge_mean": float(d["badge"][kb].mean()) if kb.any() else 0.0}


def raw_features(d, spec):
    """Nuisance features (state BEFORE the purchase; never the chosen item). float32, unstandardised."""
    import numpy as np
    n = len(d["win"])
    mn = d["minute"]
    lead = np.clip(d["lead"] / 1000.0, -8, 8)
    kb = d["badge"] > 0
    badge = np.where(kb, d["badge"], spec["badge_mean"]) / 100.0
    rk = np.where((d["rank"] > 0) & kb, (d["rank"] - d["badge"]) / 10.0, 0.0)
    cols = [mn / 10.0] + [np.maximum(mn - k, 0) / 10.0 for k in (6, 12, 20, 30)]
    cols += [np.log(np.maximum(d["nw"], 300.0) / 1000.0), d["nw"] / 10000.0, lead, lead * lead / 8.0,
             lead * mn / 20.0, np.clip(d["lane_lead"] / 1000.0, -4, 4) * (mn < 12),
             d["kills"] / 5.0, d["deaths"] / 5.0, d["dmg_share"], kb.astype(float), badge, rk,
             d["owned"].sum(1) / 10.0, np.clip(d["budget"] / 1000.0, 0, 10),
             d["inv_weapon"] / 4800.0, d["inv_vitality"] / 4800.0, d["inv_spirit"] / 4800.0]
    cols += [d["tag_" + t] / 6.0 for t in d["meta"]["tags"]]
    X = np.empty((n, len(cols) + len(d["meta"]["hero_ids"]) + len(spec["top_owned"])), dtype=np.float32)
    for j, c in enumerate(cols):
        X[:, j] = c
    X[:, len(cols): len(cols) + len(d["meta"]["hero_ids"])] = enemy_matrix(d)
    X[:, len(cols) + len(d["meta"]["hero_ids"]):] = d["owned"][:, spec["top_owned"]]
    return X


def enemy_matrix(d):
    import numpy as np
    n = len(d["win"])
    E = np.zeros((n, len(d["meta"]["hero_ids"])), dtype=np.float32)
    r = np.arange(n)
    for k in range(d["enemy"].shape[1]):
        ok = d["enemy"][:, k] >= 0
        E[r[ok], d["enemy"][ok, k]] = 1.0
    return E


def standardise(X, stats=None):
    import numpy as np
    if stats is None:
        mu, sd = X.mean(0), X.std(0)
        stats = (mu, np.where(sd > 1e-6, sd, 1.0))
    return (X - stats[0]) / stats[1], stats


def _newton_stats(Xd, y, w, folds=None, k=0):
    """Gradient and Hessian of the (unpenalised) logistic loss at w; with `folds` also per fold."""
    import numpy as np
    q = Xd.shape[1]
    H, g = np.zeros((q, q)), np.zeros(q)
    Hk, gk = np.zeros((k, q, q)), np.zeros((k, q))
    w32 = w.astype(np.float32)
    step = 100000
    for s in range(0, len(y), step):
        Xs = Xd[s:s + step]
        pr = 1.0 / (1.0 + np.exp(-np.clip(Xs @ w32, -30, 30)))
        W = np.maximum(pr * (1 - pr), 1e-6)
        r = (pr - y[s:s + step]).astype(np.float32)
        if folds is None:
            g += Xs.T @ r
            H += (Xs * W[:, None]).T @ Xs
        else:
            fs = folds[s:s + step]
            for j in range(k):
                sel = fs == j
                if sel.any():
                    Xj = Xs[sel]
                    gk[j] += Xj.T @ r[sel]
                    Hk[j] += (Xj * W[sel][:, None]).T @ Xj
    if folds is not None:
        H, g = Hk.sum(0), gk.sum(0)
    return H, g, Hk, gk


def _solve(H, g):
    import numpy as np
    try:
        return np.linalg.solve(H, g)
    except np.linalg.LinAlgError:
        return np.linalg.lstsq(H, g, rcond=None)[0]


def fit_logit(X, y, lam, iters=7, extra=None, w0=None, tol=1e-4, design=None):
    """Ridge logistic regression by Newton (intercept unpenalised). X standardised float32; `extra` one
    more column. -> weights [intercept, features..., extra]."""
    import numpy as np
    Xd = design if design is not None else _design(X, extra)
    q = Xd.shape[1]
    w = np.zeros(q)
    ybar = min(max(float(y.mean()), 1e-4), 1 - 1e-4)
    w[0] = math.log(ybar / (1 - ybar))
    if w0 is not None:
        w = np.array(w0, dtype=np.float64)
    pen = np.full(q, float(lam))
    pen[0] = 0.0
    for _ in range(iters):
        H, g, _, _ = _newton_stats(Xd, y, w)
        dw = _solve(H + np.diag(pen), g + pen * w)
        w -= dw
        if np.abs(dw).max() < tol:
            break
    return w


def fit_logit_folds(Xd, y, folds, k, lam, iters=7):
    """-> out-of-fold predictions. The all-rows optimum w* is found by Newton; each fold's model is ONE
    more Newton step on the fold-excluded objective from w* (H - H_k, g - g_k: one data pass for all
    folds). The fold optimum differs from w* by O(1/folds), so the one-step error is second order."""
    import numpy as np
    w = fit_logit(None, y, lam, iters, tol=1e-3, design=Xd)
    q = Xd.shape[1]
    pen = np.full(q, float(lam))
    pen[0] = 0.0
    H, g, Hk, gk = _newton_stats(Xd, y, w, folds, k)
    out = np.zeros(len(y))
    for j in range(k):
        te = folds == j
        if not te.any():
            continue
        wj = w - _solve(H - Hk[j] + np.diag(pen), g - gk[j] + pen * w)
        out[te] = 1.0 / (1.0 + np.exp(-np.clip(Xd[te] @ wj.astype(np.float32), -30, 30)))
    return out


def _design(X, extra):
    import numpy as np
    cols = [np.ones((len(X), 1), dtype=np.float32), X]
    if extra is not None:
        cols.append(extra.reshape(-1, 1).astype(np.float32))
    return np.hstack(cols)


def predict_logit(w, X, extra=None):
    import numpy as np
    return 1.0 / (1.0 + np.exp(-np.clip(_design(X, extra) @ w.astype(np.float32), -30, 30)))


def folds_of(d, k):
    return (d["player"] % 1000003) % k


def marginal_cost(d, a, facts):
    """Price of item index a for every row given the held components."""
    import numpy as np
    ids = d["meta"]["item_ids"]
    pos = {i: n for n, i in enumerate(ids)}
    it = facts["items"][str(ids[a])]
    c = np.full(len(d["win"]), float(it["cost"]))
    for comp in it["components"]:
        c -= d["owned"][:, pos[comp]] * facts["items"][str(comp)]["cost"]
    return c


def eligible(d, a, facts, pol=MODEL_POLICY):
    """Rows where item a is a real option: not held and affordable (the bought row always is)."""
    mc = marginal_cost(d, a, facts)
    return ((~d["owned"][:, a]) & (mc <= d["budget"] * pol["afford_slack"] + 100)) | (d["item"] == a), mc


def context_matrix(d, pol=MODEL_POLICY):
    """Live-observable context z (uncentred) + names: lead (k souls per player), tag counts, enemy heroes."""
    import numpy as np
    lead = np.clip(d["lead"] / 1000.0, -pol["lead_clip_k"], pol["lead_clip_k"])
    tags = [d["tag_" + t] for t in d["meta"]["tags"]]
    E = enemy_matrix(d)
    Z = np.column_stack([lead] + tags + [E]).astype(np.float32)
    names = ["lead"] + ["tag:" + t for t in d["meta"]["tags"]] + [f"enemy:{h}" for h in d["meta"]["hero_ids"]]
    return Z, names


# ---------------------------------------------------------------------------------------------
# estimation
def candidates(d, pol=MODEL_POLICY):
    import numpy as np
    cnt = np.bincount(d["item"], minlength=len(d["meta"]["item_ids"]))
    out = []
    for a in np.argsort(-cnt, kind="stable")[: pol["max_items"]]:
        if cnt[a] >= pol["min_decisions"] and len(np.unique(d["player"][d["item"] == a])) >= pol["min_players"]:
            out.append(int(a))
    return out


def cross_fit_outcomes(d, X, pol=MODEL_POLICY, outcomes=OUTCOMES):
    """-> {outcome: m_hat (out-of-fold P(Y | state))}."""
    import numpy as np
    f = folds_of(d, pol["folds"])
    out = {}
    for o in outcomes:
        y = d[o].astype(np.float64)
        m = np.zeros(len(y))
        for k in range(pol["folds"]):
            te = f == k
            if not te.any():
                continue
            w = fit_logit(X[~te], y[~te], pol["ridge"], pol["newton_iters"])
            m[te] = predict_logit(w, X[te])
        out[o] = m
    return out


def cross_fit_propensity(d, X, a, facts, pol=MODEL_POLICY):
    """-> (eligible mask, e_hat on all rows (0 where not eligible))."""
    import numpy as np
    el, mc = eligible(d, a, facts, pol)
    idx = np.flatnonzero(el)
    Xe = X[idx]
    ye = (d["item"][idx] == a).astype(np.float64)
    ex = np.clip((d["budget"][idx] - mc[idx]) / 1000.0, -1, 8).astype(np.float32)
    f = folds_of(d, pol["folds"])[idx]
    if ye.sum() < 5 * pol["folds"]:
        e = np.full(len(idx), float(ye.mean()) if len(ye) else 0.0)
    else:
        e = fit_logit_folds(_design(Xe, ex), ye, f, pol["folds"], pol["ridge"], pol["newton_iters"])
    full = np.zeros(len(el))
    full[idx] = e
    return el, full


def effect_fit_multi(resids, tt, Zc, clusters, ridge_rel=1e-3):
    """Least squares of each resid on tt*[1, Zc] with a small ridge on the interaction block and a
    cluster-robust sandwich covariance. -> [(theta, se)] per resid (the design work is shared)."""
    import numpy as np
    D = tt[:, None] * np.column_stack([np.ones(len(tt)), Zc])
    B = D.T @ D
    pen = np.zeros(B.shape[0])
    pen[1:] = ridge_rel * max(float(B[0, 0]), 1e-9)
    Bi = np.linalg.pinv(B + np.diag(pen))
    order = np.argsort(clusters, kind="stable")
    cs = np.asarray(clusters)[order]
    starts = np.flatnonzero(np.r_[True, cs[1:] != cs[:-1]]) if len(cs) else np.zeros(0, dtype=int)
    G = max(len(starts), 1)
    Do = D[order]
    out = []
    for resid in resids:
        th = Bi @ (D.T @ resid)
        r = (resid - D @ th)[order]
        S = np.add.reduceat(Do * r[:, None], starts, axis=0) if len(cs) else np.zeros((1, D.shape[1]))
        V = Bi @ (S.T @ S) @ Bi * (G / max(G - 1, 1))
        out.append((th, np.sqrt(np.maximum(np.diag(V), 0.0))))
    return out


def effect_fit(resid, tt, Zc, clusters, ridge_rel=1e-3):
    return effect_fit_multi([resid], tt, Zc, clusters, ridge_rel)[0]


def estimate(d, facts, pol=MODEL_POLICY, outcomes=OUTCOMES, progress=None):
    """-> (rows, info). rows: one dict per (item, outcome, term) with raw est/se (probability units) and
    support; gated-out terms are kept with `gate` = reason (failure-as-data)."""
    import numpy as np
    spec = feature_spec(d, pol)
    X, _ = standardise(raw_features(d, spec))
    m = cross_fit_outcomes(d, X, pol, outcomes)
    Z, names = context_matrix(d, pol)
    zmean = Z.mean(0)
    Zc = Z - zmean
    keep = np.flatnonzero(Z.std(0) > 1e-9)
    ids = d["meta"]["item_ids"]
    rows = []
    cands = candidates(d, pol)
    for n_done, a in enumerate(cands):
        el, e = cross_fit_propensity(d, X, a, facts, pol)
        A = (d["item"] == a)
        idx = np.flatnonzero(el)
        tt = A[idx].astype(np.float64) - e[idx]
        tr = A[idx]
        pl = d["player"][idx]
        n_t, pl_t = int(tr.sum()), len(np.unique(pl[tr]))
        Zraw = Z[idx][:, keep]
        nw_med = float(np.median(d["nw"][idx][tr])) if n_t else 1.0
        znw = np.clip(np.log(np.maximum(d["nw"][idx], 300.0) / max(nw_med, 300.0)), -pol["nw_clip"], pol["nw_clip"])
        plt, Zt, znt = pl[tr], Zraw[tr], znw[tr]                 # support is counted on the purchases only
        lo, hi = znt < -pol["nw_support"], znt > pol["nw_support"]
        nw_sup = (min(int(lo.sum()), int(hi.sum())), min(len(np.unique(plt[lo])), len(np.unique(plt[hi]))))
        Zfit = np.column_stack([Zc[idx][:, keep], znw]).astype(np.float64)
        sup = []
        for jj, j in enumerate(keep):
            if names[j] == "lead":
                lo = Zt[:, jj] < -pol["lead_support_k"]
                hi = Zt[:, jj] > pol["lead_support_k"]
                nn = min(int(lo.sum()), int(hi.sum()))
                pp = min(len(np.unique(plt[lo])), len(np.unique(plt[hi])))
            else:
                c = Zt[:, jj] > 0
                nn, pp = int(c.sum()), len(np.unique(plt[c]))
            sup.append((nn, pp))
        fits = effect_fit_multi([d[o][idx] - m[o][idx] for o in outcomes], tt, Zfit, pl, pol["ridge_effect"])
        for o, (th, se) in zip(outcomes, fits):
            rows.append({"item": ids[a], "outcome": o, "term": "main", "est": float(th[0]), "se": float(se[0]),
                         "n": n_t, "players": pl_t, "gate": None, "nw_med": nw_med})
            rows.append({"item": ids[a], "outcome": o, "term": "nw", "est": float(th[-1]), "se": float(se[-1]),
                         "n": nw_sup[0], "players": nw_sup[1],
                         "gate": None if (nw_sup[0] >= pol["int_min_decisions"] and nw_sup[1] >= pol["int_min_players"])
                         else "support"})
            for jj, j in enumerate(keep):
                nn, pp = sup[jj]
                gate = None if (nn >= pol["int_min_decisions"] and pp >= pol["int_min_players"]) else "support"
                rows.append({"item": ids[a], "outcome": o, "term": names[j], "est": float(th[1 + jj]),
                             "se": float(se[1 + jj]), "n": nn, "players": pp, "gate": gate})
        if progress:
            progress(n_done + 1, len(cands))
    info = {"zmean": {names[j]: float(zmean[j]) for j in range(len(names))}, "spec": spec,
            "decisions": int(len(d["win"])), "matches": int(d["meta"]["matches"]),
            "players": int(len(np.unique(d["player"]))),
            "rates": {o: float(np.mean(d[o][np.unique(d["match"], return_index=True)[1]])) if len(d["win"]) else 0.0
                      for o in outcomes}}
    return rows, info


def family_of(term):
    return term.split(":")[0]


def shrink_and_select(rows, pol=MODEL_POLICY):
    """Empirical-Bayes shrinkage + BH per (outcome, family). Adds shrunk / sd / z / sig to each row."""
    nd = NormalDist()
    groups = {}
    for r in rows:
        r.update(shrunk=0.0, sd=0.0, z=0.0, sig=False)
        if r["gate"] is None and r["se"] > 0 and math.isfinite(r["est"]) and math.isfinite(r["se"]):
            groups.setdefault((r["outcome"], family_of(r["term"])), []).append(r)
        elif r["gate"] is None:
            r["gate"] = "degenerate"
    taus = {}
    for key, g in sorted(groups.items()):
        wsum = sum(r["se"] ** -4 for r in g)                 # precision weights: noisy items must not drown the rest
        tau2 = max(0.0, sum((r["est"] ** 2 - r["se"] ** 2) * r["se"] ** -4 for r in g) / wsum)
        taus[key] = tau2
        for r in g:
            k = tau2 / (tau2 + r["se"] ** 2)
            r["shrunk"] = r["est"] * k
            r["sd"] = math.sqrt(k) * r["se"]
            r["z"] = r["est"] / r["se"]
        ps = sorted(((2 * (1 - nd.cdf(abs(r["z"]))), i) for i, r in enumerate(g)))
        kmax = 0
        for k, (pv, _) in enumerate(ps, 1):
            if pv <= k / len(g) * pol["fdr_q"]:
                kmax = k
        for _, i in ps[:kmax]:
            g[i]["sig"] = tau2 > 0
    return taus


# ---------------------------------------------------------------------------------------------
# export / import
def popular_by_bucket(d, pol=MODEL_POLICY):
    import numpy as np
    ids = d["meta"]["item_ids"]
    b = np.searchsorted(pol["nw_buckets"], d["nw"], side="right") - 1
    out = []
    for k in range(len(pol["nw_buckets"])):
        sel = b == k
        cnt = np.bincount(d["item"][sel], minlength=len(ids))
        tot = max(int(cnt.sum()), 1)
        out.append([[ids[int(i)], round(float(cnt[i]) / tot, 4)] for i in np.argsort(-cnt, kind="stable")[: pol["popular_top"]]
                    if cnt[i] > 0])
    return out


def export(rows, info, d, gamedata, pol=MODEL_POLICY, built_at=None, patch_min_unix=None):
    """-> compact json-able model. Deterministic (sorted, rounded; built_at only when given)."""
    hero_id = d["meta"]["hero_id"]
    names = {h["id"]: h["name"] for h in gamedata["heroes"]}
    items = {}
    for r in rows:
        if r["gate"] is not None:
            continue
        it = items.setdefault(str(r["item"]), {"n": 0, "players": 0, "main": {}, "terms": []})
        rec = [round(r["shrunk"] * 100, 3), round(r["sd"] * 100, 3), round(r["z"], 2), bool(r["sig"])]
        if r["term"] == "main":
            it["n"], it["players"], it["nw_med"] = r["n"], r["players"], round(r.get("nw_med", 0.0))
            it["main"][r["outcome"]] = rec
        elif r["sig"]:
            it["terms"].append([r["outcome"], r["term"]] + rec + [r["n"], r["players"]])
    for it in items.values():
        it["terms"].sort()
    tested = sum(1 for r in rows if r["gate"] is None)
    return {"schema": pol["schema"], "policy": pol["version"], "hero_id": hero_id, "hero": names.get(hero_id, str(hero_id)),
            "built_at": built_at, "patch_min_unix": patch_min_unix,
            "data": {"matches": info["matches"], "decisions": info["decisions"], "players": info["players"],
                     "win_rate": round(info["rates"].get("win", 0.0), 4), "mvp_rate": round(info["rates"].get("mvp", 0.0), 4),
                     "tested": tested, "gated_out": len(rows) - tested,
                     "significant": sum(1 for r in rows if r["sig"])},
            "zmean": {k: round(v, 5) for k, v in sorted(info["zmean"].items())},
            "lead_clip_k": pol["lead_clip_k"], "nw_clip": pol["nw_clip"], "lb_z": pol["lb_z"], "min_effect_pp": pol["min_effect_pp"],
            "mvp_weight": pol["mvp_weight"], "nw_buckets": pol["nw_buckets"], "popular": popular_by_bucket(d, pol),
            "items": {k: items[k] for k in sorted(items)}}


def dumps(model):
    return json.dumps(model, sort_keys=True, separators=(",", ":"))


def save(model, directory=None):
    directory = Path(directory) if directory else models_dir()
    directory.mkdir(parents=True, exist_ok=True)
    f = directory / f"hero_{model['hero_id']}.json"
    tmp = f.with_suffix(".tmp")
    tmp.write_text(dumps(model))
    tmp.replace(f)
    return f


def load(hero_id, directory=None):
    f = (Path(directory) if directory else models_dir()) / f"hero_{hero_id}.json"
    try:
        m = json.loads(f.read_text())
    except (OSError, ValueError):
        return None
    return m if m.get("schema") == MODEL_POLICY["schema"] else None


def train(d, facts, gamedata, pol=MODEL_POLICY, built_at=None, patch_min_unix=None, progress=None):
    """decisions -> (model dict | None, rows, note)."""
    if d["meta"]["matches"] < pol["min_matches"]:
        return None, [], f"only {d['meta']['matches']} matches (< {pol['min_matches']})"
    rows, info = estimate(d, facts, pol, progress=progress)
    shrink_and_select(rows, pol)
    return export(rows, info, d, gamedata, pol, built_at, patch_min_unix), rows, ""


# ---------------------------------------------------------------------------------------------
# vectorised scoring (backtest); SituationalAdvisor implements the same formula for one context
def score_rows(model, d, pol=MODEL_POLICY, use=("lead", "tag", "enemy")):
    """-> {outcome: (uplift_pp [n, items], lb_pp [n, items])}, item order = model['items'] sorted keys,
    plus `ids`. `use` selects which context families are known (partial-context evaluation)."""
    import numpy as np
    Z, names = context_matrix(d, pol)
    col = {nm: j for j, nm in enumerate(names)}
    keys = sorted(model["items"])
    n = len(d["win"])
    out = {"ids": [int(k) for k in keys]}
    use = tuple(use) + ("nw",)
    for o in OUTCOMES:
        U = np.zeros((n, len(keys)))
        V = np.zeros((n, len(keys)))
        for c, k in enumerate(keys):
            it = model["items"][k]
            b = it["main"].get(o)
            if b:
                U[:, c] += b[0]
                V[:, c] += b[1] ** 2
            for t in it["terms"]:
                if t[0] != o or family_of(t[1]) not in use or (t[1] not in col and t[1] != "nw"):
                    continue
                if t[1] == "nw":
                    c_ = model.get("nw_clip", 1.0)
                    z = np.clip(np.log(np.maximum(d["nw"], 300.0) / max(it.get("nw_med", 0), 300.0)), -c_, c_)
                else:
                    z = Z[:, col[t[1]]] - model["zmean"].get(t[1], 0.0)
                U[:, c] += t[2] * z
                V[:, c] += (t[3] * z) ** 2
        out[o] = (U, U - model["lb_z"] * np.sqrt(V))
    return out


# ---------------------------------------------------------------------------------------------
def main(argv=None):
    from ..buildplan import load_facts
    from ..teamintel import patch_min_unix, team_policy
    from .dataset import _gamedata
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("build", help="train + export per-hero models from the local match store")
    b.add_argument("--heroes", default="")
    b.add_argument("--all", action="store_true", help="every selectable hero (skips heroes with too little data)")
    b.add_argument("--skip-existing", action="store_true", help="resume: keep models that already exist")
    b.add_argument("--out", default=None)
    b.add_argument("--root", default=None)
    b.add_argument("--jobs", type=int, default=1, help="heroes trained in parallel (each ~1 GB RAM)")
    sub.add_parser("coverage", help="per-hero model coverage").add_argument("--out", default=None)
    a = ap.parse_args(argv)
    gd = _gamedata()
    facts = load_facts(gd)
    names = {h["id"]: h["name"] for h in gd["heroes"]}
    if a.cmd == "coverage":
        for hid, nm in sorted(names.items(), key=lambda kv: kv[1]):
            m = load(hid, a.out)
            if m is None:
                print(f"{nm:<18} no model -> labelled fallback")
                continue
            sig_main = sum(1 for it in m["items"].values() for v in it["main"].values() if v[3])
            terms = sum(len(it["terms"]) for it in m["items"].values())
            print(f"{nm:<18} {m['data']['matches']:>6} matches {m['data']['players']:>6} players "
                  f"{len(m['items']):>3} items, {sig_main} sig main, {terms} sig context terms")
        return 0
    ids = sorted(names) if a.all else []
    for tok in [x.strip() for x in a.heroes.split(",") if x.strip()]:
        hid = int(tok) if tok.isdigit() else next((i for i, n in names.items() if n.lower() == tok.lower()), None)
        if hid is None:
            print(f"unknown hero {tok!r}")
            return 2
        ids.append(hid)
    t0 = patch_min_unix(facts, team_policy(facts))
    jobs = [(hid, a.root, a.out, t0) for hid in dict.fromkeys(ids)
            if not (a.skip_existing and load(hid, a.out) is not None)]
    if a.jobs > 1 and len(jobs) > 1:
        import os
        os.environ.setdefault("OMP_NUM_THREADS", "4")          # inherited by the spawned workers
        os.environ.setdefault("OPENBLAS_NUM_THREADS", "4")
        from multiprocessing import get_context
        with get_context("spawn").Pool(a.jobs) as pool:
            for line in pool.imap_unordered(_build_one, jobs):
                print(line, flush=True)
    else:
        for j in jobs:
            print(_build_one(j), flush=True)
    return 0


def _build_one(job):
    """One hero: decisions -> model file. Failures are returned as text and logged (failure-as-data)."""
    import time
    from ..buildplan import load_facts
    from .dataset import MatchStore, _gamedata, load_decisions
    hid, root, out, t0 = job
    gd = _gamedata()
    name = {h["id"]: h["name"] for h in gd["heroes"]}.get(hid, str(hid))
    t = time.time()
    try:
        facts = load_facts(gd)
        d = load_decisions(hid, gd, MatchStore(root), facts)
        model, rows, note = train(d, facts, gd, built_at=int(time.time()), patch_min_unix=t0)
        if model is None:
            return f"{name}: no model - {note}"
        f = save(model, out)
        return (f"{name}: {model['data']['matches']} matches, {len(model['items'])} items, "
                f"{model['data']['significant']} significant terms of {model['data']['tested']} tested "
                f"-> {f.name} ({f.stat().st_size / 1024:.1f} kB, {time.time() - t:.0f}s)")
    except Exception as e:
        try:
            from ..failures import FailureLog
            FailureLog().record("situational", "build_failed", hero=hid, error=repr(e)[:300])
        except Exception:
            pass
        return f"{name}: FAILED {e!r}"


if __name__ == "__main__":
    sys.exit(main())
