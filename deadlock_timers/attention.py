"""Card attention policy: every line on the in-game card must be actionable NOW, or it is hidden.

the player (2026-11-28): "make sure the left overlay is attention engineered to its peak. I dont want
to have useless info competing for attention when its not useful." / "shop overlay should only
appear in shop view."

`App.view()` still builds the FULL view (the control center shows everything). `card_view()` is a
pure function of that view + a few facts (`Facts`) + a small memory dict, and returns the view the
card actually renders. Every threshold lives in ATTENTION_POLICY (versioned; tests pin the curve).

Sections and when they earn screen space (the reasoning is in DESIGN.md, "Card attention"):
  clock       always, but alone it is a small compact line (OCR-health confirmation, nothing else)
  problems    only while something YOU can fix is wrong; NumLock only in pre-game, right after it
              went off, or right after you pressed a numpad key with it off (never nags all match)
  pop-ups     unchanged (already budgeted in rules.py: alerts amber, own key presses quiet)
  timers      rows due within `timer_horizon_s`; open windows; "Mid Boss UP" only just after it
              respawns. Pinned objectives further out fold into ONE dim "Next" line (<= 3 min out)
  boxes       laning only, and only while the box view has boxes to show right now: chain / nearby (default
              chain) only while you are boxing (a break in the last box_active_s), route while a trip is up
              (same gate for the zoom and the minimap route)
  build       ONLY with the shop open, as the SHOP list (shop_list.py: vs their heroes, vs their builds,
              your next buys; the top pick may hold the accent). Outside: one "Can afford X - shop" nudge for <= 20 s, once
              per affordability change
  matchup     the first 90 s it is known in laning, and 60 s after it changes (lane swap,
              new counter/spike) - then it fades
  next move   only time-bound kinds (objectives, camps); buy advice belongs to the shop
  accent      exactly one amber/green element at a time: the most urgent one
"""
import re
from dataclasses import dataclass, field, replace

from .relevance import RELEVANCE_POLICY

ATTENTION_POLICY = {
    "version": "attn-3 (2026-11-29)",
    # ---- timers
    "timer_horizon_s": 90,             # 2x the longest warn window (Mid Boss -45 s): a row appears ~45 s
                                       # before it turns amber - time to finish the wave and walk there,
                                       # never minutes ahead. Camps further out live on the minimap.
    "pinned_compact_horizon_s": 180,   # Sinner's / bridge buffs / Urn / Mid / Rift beyond the horizon:
                                       # one dim "Next" line while <= 3 min out (rotation planning:
                                       # ~60 s to cross the map + a wave to clear); nothing further
    "pinned_compact_max": 2,           # objectives on that one line
    "mid_up_fresh_s": 30,              # "Mid Boss UP" only this long after it respawned (it is up from
                                       # 0:00 - a permanent green UP is noise you learn to ignore)
    "show_projected_windows": False,   # unconfirmed Rift windows ("11:00-13:00", "now-13:00"): the game
                                       # announces the Rift itself and a projection can't be acted on; once
                                       # announced (Num6 / auto-mark) the exact 20 s countdown row shows
    "hide_rules": ("buff2", "buff3"),  # buff-book upgrades: announced by the game, nothing to do at that moment
                                       # (the relevance model also prices them at 0; this is the fallback)
    # every other row: the relevance model's card verdict (row["card"], relevance.py RELEVANCE_POLICY
    # bars.card) - e.g. Small Haunts leave the card once a clear is worth less than the walk
    "timer_max_rows": RELEVANCE_POLICY["card_max_rows"],
    # ---- boxes (route)
    "route_requires_trip": True,       # route lines only while a trip is available right now ...
    "route_trip_only": True,           # ... and only that trip's stops ("N taken, next back" is not a move)
    "route_in_shop": False,            # not while the shop is open (you are shopping, not walking; the zoomed
                                       # route view already hides there) - room for the SHOP list
    # ---- build (shop) + nudge
    "nudge_s": 20,                     # "Can afford X - shop" stays at most this long ...
    "nudge_once_per_change": True,     # ... and once per affordability change (new item / new spike)
    # player feedback: "it should show me next item in the hud - then i know when to shop". One dim line, always
    # (outside the shop), never an accent by itself: the affordable moment is carried by the nudge.
    "next_item": True,
    # ---- matchup
    "matchup_first_s": 90,             # first ~90 s of laning it is known
    "matchup_change_s": 60,            # again for 60 s when it changes
    # ---- health
    # player feedback 2026-11-28: "numlock off error message could just not exist in my overlay" - camps/boxes/
    # objectives are auto-tracked, hotkeys are only an override. Card never shows it; Health page does.
    "numlock_on_card": False,
    # Hotkey conflicts (another app owns Ctrl+Alt+B ...): hotkeys are only overrides now, so it's never a
    # card problem (a friend's first launch showed a red "TAKEN by another app" line). Health page keeps it.
    "hotkeys_on_card": False,
    "numlock_pregame_s": 60,           # NumLock off: shown before the clock / in the first minute ...
    "numlock_after_off_s": 15,         # ... for 15 s after it turned off ...
    "numlock_after_press_s": 10,       # ... and 10 s after a numpad key press that NumLock swallowed
    # ---- next move
    "move_kinds": ("urn", "urn_far", "mid", "rift", "bridge", "camp"),   # time-bound only
    # ---- pop-ups
    "card_toasts": 2,                  # pop-ups on the card; alerts outrank newer info lines
}

@dataclass
class Facts:
    """Per-tick inputs the View doesn't carry (all optional)."""
    now: float = None                  # match seconds (None = no clock)
    wall: float = 0.0                  # monotonic seconds
    laning_until_s: float = 840.0      # APP_POLICY route_collapse_after_s
    trip_up: bool = False              # a box trip is available right now
    trip_len: int = 0                  # stops in that trip
    shop_open: bool = False
    shop_tab: str = None
    move_kind: str = ""
    afford: tuple = None               # (key, item name) when a spike-completing buy is affordable now
    health_keys: tuple = ()            # parallel to View.health
    numlock_off: bool = False
    key_attempt_wall: float = None     # last numpad key press seen with NumLock off
    mid_respawned_at: float = None     # match time of the latest Mid Boss respawn (None = never killed)
    intel_sig: tuple = None            # changes when the matchup content changes
    shop_lines: list = field(default_factory=list)   # extra build lines while the shop is open
    shop_list: list = field(default_factory=list)    # shop_list.build rows (the SHOP list; replaces the lines)
    next_item: tuple = None            # (name, price, unspent souls or None): the top shop pick


def new_memory():
    return {"numlock_off_since": None, "afford_key": None, "nudge_until": None,
            "intel_sig": None, "intel_since": None, "intel_first": True}


def _numlock_visible(f, mem, pol):
    if not pol.get("numlock_on_card", True):
        return False
    if not f.numlock_off:
        mem["numlock_off_since"] = None
        return False
    if mem["numlock_off_since"] is None:
        mem["numlock_off_since"] = f.wall
    if f.now is None or f.now < pol["numlock_pregame_s"]:
        return True
    if f.wall - mem["numlock_off_since"] <= pol["numlock_after_off_s"]:
        return True
    return f.key_attempt_wall is not None and f.wall - f.key_attempt_wall <= pol["numlock_after_press_s"]


def _row_due(it, f, pol):
    """Row inside the timer horizon? (it: App._row dict + 'remaining')"""
    rem = it.get("remaining")
    if it.get("rule") == "mid" and it.get("time") == "UP":
        fresh = f.mid_respawned_at is not None and f.now is not None \
            and 0 <= f.now - f.mid_respawned_at <= pol["mid_up_fresh_s"]
        return fresh
    if it.get("rule") in pol["hide_rules"]:
        return False
    if it.get("card") is False:
        return False                    # relevance model (relevance.py): not worth a card row right now
    if it.get("until"):
        return pol["show_projected_windows"] and (rem is None or rem <= pol["timer_horizon_s"])
    if rem is None:
        return True                     # unknown shape: keep (never silently drop a timer)
    return rem <= pol["timer_horizon_s"]


def _timers(items, f, pol):
    due, later = [], []
    for it in items:
        if it.get("label", "").startswith("+") and it.get("level") == "dim":
            continue                                  # "+N more timers": the cap no longer applies
        if _row_due(it, f, pol):
            due.append(dict(it))
        elif it.get("pinned") and it.get("card") is not False and it.get("remaining") is not None and not it.get("until") \
                and it["remaining"] <= pol["pinned_compact_horizon_s"] and it.get("time") != "UP":
            later.append(it)
    cap = pol.get("timer_max_rows")
    if cap and len(due) > cap:     # channel budget: imminent (amber / now) rows always stay - their cue may
        # just have played; the rest fill up to the cap, soonest first, then most relevant
        hot = [i for i, r in enumerate(due) if r.get("level") in ("warn", "now")]
        rest = sorted((i for i in range(len(due)) if i not in hot),
                      key=lambda i: (due[i].get("remaining") if due[i].get("remaining") is not None else -1e9,
                                     -(due[i].get("relevance") or 0)))
        due = [due[i] for i in sorted(hot + rest[:max(0, cap - len(hot))])]
    later.sort(key=lambda i: i["remaining"])
    if later:
        due.append({"label": "Next", "time": "", "level": "dim", "pinned": True, "rule": "",
                    "unverified": False, "compact": [(i.get("rule", ""), i["label"], i["time"], i["unverified"])
                                                     for i in later[:pol["pinned_compact_max"]]]})
    return due


def _trim_toasts(v, n):
    kinds = list(v.toast_kinds or ["alert"] * len(v.toast))
    if len(v.toast) <= n:
        return v
    idx = [i for i in range(len(v.toast)) if kinds[i] == "alert"][-n:]
    idx += [i for i in range(len(v.toast)) if kinds[i] != "alert"][-(n - len(idx)):] if len(idx) < n else []
    idx.sort()
    return replace(v, toast=[v.toast[i] for i in idx], toast_kinds=[kinds[i] for i in idx])


def _accent(v, rows, move, route, nudge, shop_top=False):
    """The single most urgent element -> ('toast', i) | ('row', i) | ('move',) | ('shop',) | ('route',) |
    ('nudge',) | None. ('shop',) = the shop list's top pick (brand colour), only while the shop is open."""
    kinds = list(v.toast_kinds or [])
    alerts = [i for i, k in enumerate(kinds) if k == "alert"]
    if alerts:
        return ("toast", alerts[-1])
    warn = [(r.get("remaining", 1e9), i) for i, r in enumerate(rows) if r.get("level") == "warn"]
    if warn:
        return ("row", min(warn)[1])
    now = [i for i, r in enumerate(rows) if r.get("level") == "now"]
    if now:
        return ("row", now[0])
    if move:
        return ("move",)
    if shop_top:
        return ("shop",)
    if route:
        return ("route",)
    if nudge:
        return ("nudge",)
    return None


def card_view(v, f, mem, pol=ATTENTION_POLICY):
    """Full View -> the View the card renders. Mutates `mem` (new_memory()); pure otherwise."""
    health = []
    keys = list(f.health_keys) + [None] * max(0, len(v.health) - len(f.health_keys))
    show_numlock = _numlock_visible(f, mem, pol)
    for h, k in zip(v.health, keys):
        if k == "numlock" and not show_numlock:
            continue
        if k and str(k).startswith("hk") and not pol.get("hotkeys_on_card", True):
            continue
        health.append(h)
    if f.now is None:                       # pre-game / menus: header message + problems only
        return replace(v, health=health, items=[], route=[], intel=[], intel_obj=None, build=[], move="",
                       map={}, accent=None, compact=False, shop_open=False, nudge="", card_lines=0)
    # pop-ups: the card shows 2 - an alert must never be pushed off by newer info lines (an auto-mark
    # confirmation + a key press within toast_s hid the callout AND its accent)
    v = _trim_toasts(v, pol.get("card_toasts", 2))
    rows = _timers(v.items, f, pol)
    # boxes: laning + a trip up right now
    route = list(v.route) if f.now < f.laning_until_s and (f.trip_up or not pol["route_requires_trip"]) else []
    if f.shop_open and not pol.get("route_in_shop", True):
        route = []                                    # same gate as the zoomed route view: not while shopping
    if route and pol["route_trip_only"]:
        n = max(1, f.trip_len)
        route = [ln for ln in route if "trip" in ln or ln.startswith(("Boxes:", "Boxes nearby:"))   # chain / nearby line
                 or (re.match(r"(\d+)\. ", ln) and int(ln.split(".", 1)[0]) <= n)]
    vmap = v.map if route else {}
    # build: shop only; nudge outside
    nudge = ""
    shop_list = []
    if f.shop_open and f.shop_list:
        # the shop list IS the shop section (player feedback: "as a list in the shop view"): its rows replace the
        # spike-plan lines + legend; build carries their plain text (Tk fallback, line metric)
        shop_list = [dict(r) for r in f.shop_list]
        build = [r.get("text") or "" for r in shop_list]
        mem["nudge_until"] = None
    elif f.shop_open:
        build = list(v.build) + [ln for ln in f.shop_lines if ln not in v.build]
        mem["nudge_until"] = None
    else:
        build = []
        key = f.afford[0] if f.afford else None
        if key != mem["afford_key"]:
            mem["afford_key"] = key
            mem["nudge_until"] = f.wall + pol["nudge_s"] if key is not None else None
        if f.afford and mem["nudge_until"] is not None and f.wall <= mem["nudge_until"]:
            nudge = f"Can afford {f.afford[1]} — shop"
    next_line = ""
    if pol.get("next_item") and f.next_item and not f.shop_open and not nudge:
        name, price, souls = f.next_item
        if price and souls is not None:
            to_go = int(price) - int(souls)
            next_line = (f"Next: {name} · {to_go:,} to go" if to_go > 0
                         else f"Next: {name} · {int(price):,} — ready")
        else:
            next_line = f"Next: {name}" + (f" · {int(price):,}" if price else "")
    # matchup: first appearance in laning + changes, then fade
    intel_obj, intel = None, []
    if f.intel_sig is not None:
        if f.intel_sig != mem["intel_sig"]:
            first = mem["intel_sig"] is None
            mem["intel_sig"], mem["intel_since"] = f.intel_sig, f.now
            mem["intel_first"] = first
        span = pol["matchup_first_s"] if mem["intel_first"] else pol["matchup_change_s"]
        fresh = mem["intel_since"] is not None and 0 <= f.now - mem["intel_since"] <= span
        if mem["intel_first"] and f.now >= f.laning_until_s:
            fresh = False                                   # first sighting after laning: not worth a flash
        if fresh:
            intel_obj, intel = v.intel_obj, list(v.intel)
    # next move: time-bound only, never in the shop
    move = v.move if (v.move and f.move_kind in pol["move_kinds"] and not f.shop_open) else ""
    acc = _accent(v, rows, move, route, nudge, any(r.get("top") for r in shop_list))
    for i, r in enumerate(rows):                    # one accent: demote every other amber/green row
        if acc != ("row", i) and r.get("level") in ("warn", "now"):
            r["level"] = "normal"
    out = replace(v, health=health, items=rows, route=route, map=vmap, intel=intel, intel_obj=intel_obj,
                  build=build, move=move, accent=acc, shop_open=f.shop_open, nudge=nudge, next_item=next_line,
                  shop_list=shop_list)
    body = bool(health or v.toast or rows or route or build or move or nudge or intel or intel_obj or next_line)
    out.compact = not body
    out.card_lines = card_lines(out)
    return out


def card_lines(v):
    """How many text lines the card shows (the attention metric the tests pin)."""
    if getattr(v, "hidden", False):
        return 0
    n = 1                                                    # clock / header
    n += len(v.health) + min(2, len(v.toast))
    n += 1 if getattr(v, "move", "") else 0
    n += len(v.items)
    n += sum(1 for ln in v.route if "trip" not in ln)
    n += len(getattr(v, "build", None) or [])
    n += 1 if getattr(v, "nudge", "") else 0
    n += 1 if getattr(v, "next_item", "") else 0
    it = getattr(v, "intel_obj", None)
    if it is not None:
        n += 1 + (1 if (getattr(it, "buy", None) or getattr(it, "scored", False)) else 0)
    else:
        n += len(v.intel)
    return n


def intel_signature(it):
    if it is None:
        return None
    return (tuple((m.enemy, None if m.lane_wr is None else round(m.lane_wr, 2)) for m in it.matchups),
            tuple(p.name for p in it.buy), tuple((sp.enemy, sp.item) for sp in getattr(it, "spikes", [])))
