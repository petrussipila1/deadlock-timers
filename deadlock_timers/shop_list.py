"""The card's SHOP list while the in-game shop is open: what to buy against THEIR heroes, against THEIR
builds, then YOUR next buys - one scannable list, each row = the game's item art + name + price + one
short reason.

the player (2026-11-28): "the 'point out items' is just useless imo, what i mean is showing the items in shop.
Suggestions against enemy heroes / builds is a real value holder but as a list in the shop view."
(The numbered rings over the real shop are off by default since then: config 'shop_rings'.)

Sections, top to bottom (`build()`, pure; every threshold in SHOP_LIST_POLICY):
  heroes   VS THEIR HEROES - per enemy (lane opponents first, then the matchups you lose most, at most
           `max_enemies`), 1-2 items: the expert layer's mechanical answers to that hero's kit
           (expertcounters via TeamIntel.expert) and research-data counters aimed at that hero, each with
           its basis label ("expert" | "data +2.1pp" | "research +1.4pp"). Vetoed / dropped picks never
           show; one compact "avoid" row lists counters the data says hurt vs a hero.
  builds   VS THEIR BUILDS - reactions to items enemies actually own (seen on Tab): "Haze bought
           Lifestrike/Leech" -> the answer item. Nothing when no enemy item is known.
  buys     YOUR NEXT BUYS - buildplan.buy_sequence for the souls you hold: the affordable buys numbered
           in buy order, then one "next X · N to go" target. An item already listed above is not
           repeated: that row carries its buy number / to-go instead.
  ability  the skill-order line, compact, last.
Owned items and components of owned items never appear anywhere. Too many rows -> the lowest-priority
rows go first (`prio`, the top pick never), then the renderer's fit_scale shrinks the card.
One accent: only the top pick (the first buy) may be drawn in the brand colour; nothing amber/green.
"""

import re

SHOP_LIST_POLICY = {
    "version": "sl-1 (2026-11-28)",
    "max_rows": 14,              # rows on the card (ability included, section labels not): ~one glance
    "max_enemies": 4,            # VS THEIR HEROES: enemies listed
    "per_laner": 2,              # items per lane opponent ...
    "per_enemy": 1,              # ... and per other enemy
    "max_reactions": 3,          # VS THEIR BUILDS rows
    "max_buys": 3,               # numbered affordable buys always kept (1·2·3) ...
    "max_more_buys": 2,          # ... and up to this many more (trimmed first)
    "max_avoid": 2,              # items on the one compact avoid row
    # player feedback: "recommends High Velocity Rounds against Vyper, who is on the opposite side of the map ...
    # not against me on my lane". While laning, VS THEIR HEROES lists your lane opponents only.
    "laning_laners_only": True,
    # VS THEIR BUILDS: one enemy item often carries several threat tags (Leech = healing + spirit damage).
    # Each seen item answers its FIRST tag in this order only; generic damage tags come last (every hero
    # deals damage - the specific mechanic is the one worth an item).
    "reaction_tag_order": ("healing", "barrier", "crowd_control", "bullet_damage", "spirit_damage"),
    # trim order when over max_rows: the HIGHEST prio goes first (ties: the lowest row first)
    "prio": {"top": 0, "buy": 1, "laner_first": 1, "next": 2, "enemy_first": 2, "reaction": 2,
             "laner_second": 3, "ability": 3, "more_buy": 4, "avoid": 5},
}

_RESEARCH = re.compile(r"vs (.+?) ([+-]\d+(?:\.\d+)?)pp")
SECTION_LABELS = {"heroes": "VS THEIR HEROES", "builds": "VS THEIR BUILDS", "buys": "YOUR NEXT BUYS"}


def _short_vs(text, limit=34):
    text = " ".join(str(text).split())
    return text if len(text) <= limit else text[:limit - 1].rstrip() + "…"


def _enemy_order(ti, entries, pol):
    """Lane opponents first, then the matchups you lose most (TeamIntel.threats: worst first), then the rest."""
    threat = {getattr(m, "enemy", None): i for i, m in enumerate(getattr(ti, "threats", None) or [])}
    order = sorted(range(len(entries)), key=lambda i: (not entries[i].get("laner"),
                                                       threat.get(entries[i].get("enemy"), 99), i))
    return [entries[i] for i in order]


def _research_by_enemy(ti):
    """{enemy: [(TeamCounter, lift_pp)]} from team counters whose reason is research data aimed at one hero
    (teamintel reason 'vs Haze +1.2pp (scope)')."""
    out = {}
    for t in getattr(ti, "team_counters", None) or []:
        for src, det in getattr(t, "reasons", None) or []:
            m = _RESEARCH.match(str(det)) if src == "research" else None
            if m:
                out.setdefault(m.group(1), []).append((t, float(m.group(2))))
    return out


def build(ti, seq, blocked=(), price_of=None, reactions=None, ability="", pol=SHOP_LIST_POLICY, laning=False):
    """Pure. ti: TeamIntel (or None); seq: App._shop_picks() (buy order: dicts name/price/why/affordable/
    souls_after); blocked: lower-case names of held items + their components; price_of(name) -> list price;
    reactions: [teamintel.Reaction] from the enemy items seen (None -> ti.item_reactions).
    -> [row]: {section, kind, item, price, hero, reason, basis, n, to_go, top, prio, text}."""
    blocked = {str(b).lower() for b in blocked or ()}
    price_of = price_of or (lambda n: None)
    P = pol["prio"]
    seq = [pk for pk in seq or [] if str(pk.get("name", "")).lower() not in blocked]
    in_seq = {pk["name"]: pk for pk in seq}
    top_name = seq[0]["name"] if seq else None
    status = {}
    for t in list(getattr(ti, "team_counters", None) or []) + list(getattr(ti, "vetoed", None) or []):
        status[t.item_id] = t
    rows, listed = [], set()

    def usable(name):
        return name and name.lower() not in blocked and name not in listed

    def item_row(section, name, prio, hero=None, reason="", basis=""):
        pk = in_seq.get(name)
        r = {"section": section, "kind": "item", "item": name,
             "price": pk["price"] if pk and pk.get("price") is not None else price_of(name),
             "hero": hero, "reason": reason, "basis": basis, "n": None, "to_go": None,
             "top": name == top_name, "prio": P["top"] if name == top_name else prio}
        if pk is not None:
            if pk.get("affordable") is False:
                if pk.get("souls_after") is not None and pk is next((x for x in seq if x.get("affordable") is False), None):
                    r["to_go"] = -pk["souls_after"]
            else:
                r["n"] = seq.index(pk) + 1
        rows.append(r)
        listed.add(name)
        return r

    # ---- VS THEIR HEROES
    if ti is not None:
        research = _research_by_enemy(ti)
        entries = [e for e in (getattr(ti, "expert", None) or []) if e.get("enemy")]
        named = {e["enemy"] for e in entries}
        entries += [{"enemy": en, "laner": False, "picks": []} for en in research if en not in named]
        if laning and pol.get("laning_laners_only") and any(e.get("laner") for e in entries):
            entries = [e for e in entries if e.get("laner")]      # the rest of their team isn't your fight yet
        shown = 0
        for e in _enemy_order(ti, entries, pol):
            if shown >= pol["max_enemies"]:
                break
            limit = pol["per_laner"] if e.get("laner") else pol["per_enemy"]
            cands = []
            for p in e.get("picks") or []:
                t = status.get(p.get("item_id"))
                if t is not None and t.status in ("vetoed", "dropped"):
                    continue
                boosted = t is not None and t.status == "boosted"
                basis = f"data +{t.best_lift_pp:.1f}pp" if boosted else (
                    "expert" if p.get("confidence", "H") == "H" else "expert?")
                cands.append((p["item"], p.get("vs") or "", basis))
            for t, pp in research.get(e["enemy"], []):
                if t.status in ("boosted", "proposed"):
                    lab = f"data +{t.best_lift_pp:.1f}pp" if t.status == "boosted" else f"research {pp:+.1f}pp"
                    cands.append((t.name, "wins more vs them", lab))
            got = 0
            for name, vs, basis in cands:
                if got >= limit:
                    break
                if not usable(name):
                    continue
                first = got == 0
                prio = (P["laner_first"] if e.get("laner") else P["enemy_first"]) if first else P["laner_second"]
                item_row("heroes", name, prio, e["enemy"], _short_vs(vs), basis)
                got += 1
            shown += 1 if got else 0
        # avoid: counters the data / research says HURT vs a hero (compact, one row, lowest priority)
        by_enemy = {}                         # "Avoid vs Abrams: Majestic Leap, Disarming Hex"
        n_av = 0
        for t in getattr(ti, "vetoed", None) or []:
            if t.status != "vetoed" or t.name.lower() in blocked or n_av >= pol["max_avoid"]:
                continue
            vs = sorted({v.split(" vs ", 1)[1].split(" (")[0] for v in t.veto if " vs " in v})
            if vs:
                by_enemy.setdefault("/".join(vs[:2]), []).append(t.name)
                n_av += 1
        if by_enemy:
            rows.append({"section": "heroes", "kind": "avoid", "item": None, "price": None, "hero": None,
                         "reason": "Avoid " + "; ".join(f"vs {e}: {', '.join(n)}" for e, n in by_enemy.items()),
                         "basis": "", "n": None, "to_go": None, "top": False, "prio": P["avoid"]})

    # ---- VS THEIR BUILDS (only what was seen)
    rx = reactions if reactions is not None else (getattr(ti, "item_reactions", None) or [])
    rejected = {t.item_id for t in getattr(ti, "vetoed", None) or []}
    anti_heal = next((t.name for t in getattr(ti, "team_counters", None) or [] if getattr(t, "anti_heal", False)),
                     None)
    n_rx, used = 0, set()
    order = {t: i for i, t in enumerate(pol["reaction_tag_order"])}
    for r in sorted(rx, key=lambda r: (order.get(r.tag, len(order)), r.tag)):
        if n_rx >= pol["max_reactions"]:
            break
        srcs = [(e, it) for e, it, _ev in r.sources if (e, it) not in used]
        if not srcs:
            continue                                            # those items already answered a sharper tag
        used.update(srcs)
        if r.tag == "healing" and anti_heal:
            opts = [anti_heal]                                  # one anti-heal per team (teamintel)
        else:
            opts = [nm for iid, nm, _ev in r.counters if iid not in rejected]
        name = next((o for o in opts if usable(o)), None)
        if name is None:
            continue
        by = {}
        for enemy, item in srcs:
            by.setdefault(enemy, [])
            if item not in by[enemy]:
                by[enemy].append(item)
        es = list(by)
        if len(es) == 1:
            reason = f"{es[0]} bought {'/'.join(by[es[0]][:2])}"
        else:
            reason = " · ".join(f"{e} {'/'.join(by[e][:1])}" for e in es[:2])
        item_row("builds", name, P["reaction"], es[0] if es else None, _short_vs(reason, 40),
                 "vs " + r.tag.replace("_", " "))
        n_rx += 1

    # ---- YOUR NEXT BUYS
    aff = [pk for pk in seq if pk.get("affordable") is not False]
    k = 0
    for pk in aff:
        if pk["name"] in listed:
            continue
        if k >= pol["max_buys"] + pol["max_more_buys"]:
            break
        item_row("buys", pk["name"], P["buy"] if k < pol["max_buys"] else P["more_buy"],
                 reason=_short_vs(pk.get("why") or ""))
        k += 1
    nxt = next((pk for pk in seq if pk.get("affordable") is False), None)
    if nxt is not None and nxt["name"] not in listed:
        r = item_row("buys", nxt["name"], P["next"], reason="next")
        r["kind"] = "next"
    if ability:
        rows.append({"section": "ability", "kind": "ability", "item": None, "price": None, "hero": None,
                     "reason": ability, "basis": "", "n": None, "to_go": None, "top": False, "prio": P["ability"]})

    # ---- trim to max_rows: highest prio first, the lowest row first among equals; never the top pick
    while len(rows) > pol["max_rows"]:
        cand = [i for i, r in enumerate(rows) if not r["top"]]
        if not cand:
            break
        drop = max(cand, key=lambda i: (rows[i]["prio"], i))
        rows.pop(drop)
    for r in rows:
        r["text"] = row_text(r)
    return rows


def row_text(r):
    """Plain-text form (Tk fallback card, control center, tests)."""
    if r["kind"] in ("ability", "avoid"):
        return r["reason"]
    price = f" {r['price']:,}" if isinstance(r.get("price"), int) else ""
    head = (f"{r['n']} · " if r.get("n") else "next " if r["kind"] == "next" else "") + r["item"] + price
    tail = []
    if r.get("to_go"):
        tail.append(f"{r['to_go']:,} to go")
    if r["section"] in ("heroes", "builds") and r.get("hero"):
        tail.append(f"{r['hero']}: {r['reason']}" if r["section"] == "heroes" else r["reason"])
    elif r["kind"] != "next" and r.get("reason"):
        tail.append(r["reason"])
    return head + (" — " + " · ".join(tail) if tail else "")
