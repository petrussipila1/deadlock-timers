"""Synthetic decision data with KNOWN item effects (shared by tests/test_situational.py)."""
import numpy as np

TAGS = ("healing", "spirit_damage", "bullet_damage", "crowd_control", "invisibility", "barrier")


def facts_for(n_items=6):
    return {"items": {str(100 + i): {"id": 100 + i, "name": f"Item{i}", "cost": 800, "components": [], "parents": [],
                                     "slot": "weapon", "tier": 1, "active": False, "threat": {}, "counter": {},
                                     "trigger": "any"} for i in range(n_items)}}


def gamedata_for(n_heroes=8):
    return {"heroes": [{"id": i + 1, "name": f"Hero{i + 1}"} for i in range(n_heroes)],
            "items": [{"id": 100 + i, "name": f"Item{i}", "tier": 1, "cost": 800, "slot": "weapon"} for i in range(6)]}


def make(n_matches=6000, seed=0, main=None, tag=None, enemy=None, n_items=6, n_heroes=8, per_match=4, null=False):
    """One player-match = `per_match` purchases. Skill/wealth u confounds: rich players prefer item 0 AND win
    more. True effects (probability units) are added to P(win) for the items actually bought:
    main {item: eff}, tag {item: eff per healing enemy above 1}, enemy {(item, hero_index): eff}."""
    rng = np.random.default_rng(seed)
    main, tag, enemy = main or {}, tag or {}, enemy or {}
    rows = []
    owned, enemies = [], []
    for m in range(n_matches):
        player = int(rng.integers(0, n_matches // 2)) + 1
        u = rng.normal()
        heal = int(rng.integers(0, 4))
        foes = rng.choice(np.arange(1, n_heroes), size=3, replace=False)       # hero index 0 = self
        p = 0.5 + 0.10 * np.tanh(u)
        have = np.zeros(n_items, dtype=bool)
        picks = []
        for k in range(per_match):
            logits = np.zeros(n_items)
            logits[0] += 1.2 * u                      # confounded item: bought by the rich
            logits[2] += 0.4 * (heal - 1.5)           # bought reactively vs healing
            logits[have] = -1e9
            pr = np.exp(logits - logits.max())
            a = int(rng.choice(n_items, p=pr / pr.sum()))
            picks.append((k, a, have.copy()))
            have[a] = True
            if not null:
                p += main.get(a, 0.0) + tag.get(a, 0.0) * (heal - 1) + sum(
                    e for (ia, h), e in enemy.items() if ia == a and h in foes)
        win = int(rng.random() < min(max(p, 0.02), 0.98))
        mvp = int(win and rng.random() < 0.17)
        for k, a, hv in picks:
            nw = 2000 + 1500 * k + 600 * u + rng.normal(0, 150)
            rows.append([m, player, 2.0 + 3 * k, nw, 5000.0, 900 * u + rng.normal(0, 300), 0.0, 0.0, 0.0, 1 / 6, 0.0, 0.0,
                         0.0, 0.0, 0.0, a, 800.0, win, mvp, mvp, 1000 + m, m, heal, 0, 0, 0, 0, 0])
            owned.append(hv)
            e = np.full(6, -1, dtype=np.int16)
            e[:3] = foes
            enemies.append(e)
    cols = ["match", "player", "minute", "nw", "budget", "lead", "lane_lead", "kills", "deaths", "dmg_share",
            "badge", "rank", "inv_weapon", "inv_vitality", "inv_spirit", "item", "marg_cost", "win", "mvp", "top3",
            "start", "match_id"] + ["tag_" + t for t in TAGS]
    a = np.array(rows, dtype=np.float64)
    d = {c: a[:, j] for j, c in enumerate(cols)}
    for c in ("match", "player", "item", "win", "mvp", "top3", "start", "match_id"):
        d[c] = d[c].astype(np.int64)
    d["owned"] = np.array(owned, dtype=bool)
    d["enemy"] = np.array(enemies, dtype=np.int16)
    d["meta"] = {"hero_id": 1, "item_ids": [100 + i for i in range(n_items)],
                 "hero_ids": [i + 1 for i in range(n_heroes)], "matches": n_matches, "tags": list(TAGS), "policy": "synthetic"}
    return d
