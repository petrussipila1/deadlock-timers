"""Automatic match detection from visible HUD pixels only.

    det = MatchDetector(log=FailureLog())
    det.start(); ...; det.set_match_time(372); s = det.state(); ...; det.stop()

Reads ONLY the game window's own pixels (top bar, minimap) via GDI BitBlt of
small boxes, and only while Deadlock is the foreground window. Never reads
memory, never sends input. Each tick is cheap (see state()['cpu_ms']).
"""
import json
import threading
import time
from pathlib import Path

from . import geometry as G
from .lane import LaneTracker, LanerEvidence
from .policy import DETECT_POLICY

__all__ = ["MatchDetector", "DETECT_POLICY"]

TEAM_NAMES = {0: "Hidden King", 1: "Archmother"}
GAMEDATA = Path(__file__).resolve().parent.parent / "data" / "gamedata.json"


def _publish_art(item_index=None, hero_index=None):
    """Hand the cached game art to the card's shop list (game_icons registry). Never raises."""
    try:
        from .. import game_icons
        game_icons.register_indexes(item_index=item_index, hero_index=hero_index)
    except Exception:
        pass


class _NullLog:
    def record(self, *a, **k):
        pass


class ScreenSource:
    """Live frames: the Deadlock window's client rect + GDI grabs of boxes."""

    def __init__(self):
        from ..clock_ocr import capture
        self.cap = capture

    def rect(self):
        return self.cap.game_rect()

    def foreground(self):
        from .. import gamewin
        return gamewin.game_is_foreground()

    def grab(self, box):
        return self.cap.grab(box)


class ImageSource:
    """Frames from a still screenshot (bench / tests). Boxes are client px."""

    def __init__(self, img):
        self.img = img.convert("RGB")

    def rect(self):
        return (0, 0, self.img.width, self.img.height)

    def foreground(self):
        return True

    def grab(self, box):
        return self.img.crop(box)


def _slot_conf(score, margin, p):
    a = min(1.0, max(0.0, (score - p["hero_min_score"]) / 0.25 + 0.5))
    b = min(1.0, margin / (3 * p["hero_min_margin"]))
    return round(a * b, 3)


class MatchDetector:
    def __init__(self, log=None, hz=1.0, gamedata=None, policy=DETECT_POLICY,
                 source=None, hero_index=None, clock=time.time, ocr=None, item_index=None,
                 hud_inset=None, calib_dir=None):
        """ocr: optional shared clock_ocr.winocr.WinOcr (else one is started lazily
        for the souls read and closed by stop()). item_index: tests/bench.
        hud_inset: the game's 'Inset HUD for 21x9' setting - bool, a callable
        returning one, or None = read it from the installed game (default on)."""
        self.log = log or _NullLog()
        self.p = policy
        self.period = 1.0 / max(0.05, hz or policy["hz"])
        if gamedata is None:
            gamedata = json.loads(GAMEDATA.read_text())
        self.gd = gamedata
        self.lane_paths = {k: [(a[0], a[1]) for a in v] for k, v in gamedata.get("lane_paths", {}).items()}
        self.radius = gamedata.get("map_radius", 10752)
        self._source = source
        self._hud_inset, self._inset_at, self._inset_val = hud_inset, -1e18, True
        self._hero_index = hero_index
        self._item_index = item_index
        self.ocr, self._own_ocr = ocr, False
        self.items_m = self.sb_m = None
        self._items_retry_at = 0.0
        self.clock = clock
        self.matcher = None
        self._assets_retry_at = 0.0
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread = None
        self._match_time = None          # (seconds, wall t when set)
        self._last_mt = None
        self.lanes = LaneTracker(policy)
        self.laners = LanerEvidence(policy)
        from .income import IncomeTracker
        from .objectives import MidbossTracker, RiftWatch
        self.income = IncomeTracker(gamedata, policy)
        self.midboss = MidbossTracker(gamedata.get("timers", {}).get("midboss", {}).get("respawn", 420), policy)
        self.rift = RiftWatch(gamedata.get("rifts", []), policy)
        from .objectives import CampIcons
        self.camp_icons = CampIcons(gamedata.get("camps", []), gamedata.get("timers", {}), policy)
        from .waves import PushTracker
        self.push = PushTracker(policy)
        self._push_at = -1e18
        # ---- shop (shop.py): own ~4 Hz thread; targets = the 1-2 items the overlay rings
        from .shop import CalibSaver, ShopTracker
        self.shop = ShopTracker(policy)
        self._shop_state = {"open": False}
        self._shop_targets = []
        self._shop_thread = None
        self._shop_tpl = None             # item name -> shop art path
        self._shop_icons_at = -1e18
        self._shop_found = {}
        self.calib = CalibSaver(calib_dir, self.log, policy, clock=clock) if calib_dir is not None else None
        self._calib_default = calib_dir is None
        self._reset_match(initial=True)
        self._state = self._compose(["starting"])
        self._state.update(seq=0, cpu_ms=0.0, cpu_ms_avg=None)

    # ---- public API --------------------------------------------------------------
    def start(self):
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="match-detect", daemon=True)
        self._thread.start()
        if self.p.get("shop_hz"):
            self._shop_thread = threading.Thread(target=self._run_shop, name="shop-detect", daemon=True)
            self._shop_thread.start()

    def stop(self, timeout=3.0):
        self._stop.set()
        for t in (self._thread, self._shop_thread):
            if t and t.is_alive() and t is not threading.current_thread():
                t.join(timeout)
        if self._own_ocr and self.ocr is not None:   # never leave the OCR worker running
            try:
                self.ocr.close()
            except Exception:
                pass
            self.ocr, self._own_ocr = None, False

    def set_match_time(self, s):
        """Match clock hint (seconds) from the HUD clock; None = unknown.
        A clock jumping back by > 60 s means a new match -> full reset."""
        with self._lock:
            if s is not None and self._last_mt is not None and s < self._last_mt - 60:
                self._reset_match()
            self._match_time = None if s is None else (float(s), self.clock())
            if s is not None:
                self._last_mt = float(s)

    def state(self):
        with self._lock:
            out = json.loads(json.dumps(self._state))
            out["shop"] = json.loads(json.dumps(self._shop_state))
            return out

    def set_shop_targets(self, picks):
        """The items the overlay wants ringed: [{name, slot, tier}] (buy order, at most shop_max_targets)."""
        clean = [{"name": str(p.get("name")), "slot": p.get("slot"), "tier": p.get("tier")}
                 for p in (picks or [])[:self.p.get("shop_max_targets", 3)] if p and p.get("name")]
        with self._lock:
            if clean != self._shop_targets:
                self._shop_targets = clean
                self._shop_icons_at = -1e18          # search right away
                keep = {c["name"] for c in clean}    # cards don't move within a tab: keep the ones still wanted
                self._shop_found = {k: v for k, v in self._shop_found.items() if k in keep}

    def reset(self):
        with self._lock:
            self._reset_match()

    def set_exclusions(self, rects):
        """Screen-px rects (l, t, r, b) of OUR OWN windows (overlay card...). GDI
        grabs of the composited desktop include them, so any slot/marker read
        overlapping one is skipped instead of being matched against our own UI."""
        with self._lock:
            self._excl = [tuple(map(float, r)) for r in (rects or [])]

    def _excluded(self, pt_or_box):
        for l, t, r, b in getattr(self, "_excl", []):
            if len(pt_or_box) == 2:
                x, y = pt_or_box
                if l <= x <= r and t <= y <= b:
                    return True
            else:
                x0, y0, x1, y1 = pt_or_box
                if x0 < r and x1 > l and y0 < b and y1 > t:
                    return True
        return False

    # ---- internals ---------------------------------------------------------------
    def _clamp(self):
        """Current 'Inset HUD for 21x9' value (re-read every 30 s; never raises)."""
        v = self._hud_inset
        if isinstance(v, bool):
            return v
        now = time.monotonic()
        if now - self._inset_at >= 30.0:
            self._inset_at = now
            try:
                if v is None:
                    from ..config import hud_inset_21x9
                    v = hud_inset_21x9
                r = v()
                self._inset_val = True if r is None else bool(r)
            except Exception as ex:
                self.log.record("detect", "hud_inset_unreadable", error=repr(ex)[:200])
        return self._inset_val

    def hud_rect(self, rect):
        """Game client rect -> screen rect (l, t, w, h) of the corner-anchored HUD frame."""
        l, t, w, h = rect
        hx, hw = G.hud_frame(w, h, self._clamp(), self.p)
        return (l + int(round(hx)), t, int(round(hw)), h)

    def _reset_match(self, initial=False):
        n = 2 * self.p["slots_per_team"]
        self.slots = [{"hero": None, "conf": 0.0, "score": 0.0, "cand": None, "cand_n": 0,
                       "misses": 0, "checked": 0.0} for _ in range(n)]
        self.self_votes = [0.0] * self.p["slots_per_team"]
        self.self_slot, self.self_conf = None, 0.0
        self.team, self.team_n = None, 0
        self.lanes.reset()
        self.laners.reset()
        self._rr = 0
        self.enemy_items, self.enemy_items_seen_at = {}, {}
        self.item_slots, self.item_cands = None, None
        self.souls, self.souls_conf = None, 0.0
        self.scoreboard_open = False
        self.income.reset()
        self.midboss.reset()
        self.rift.reset()
        self.camp_icons.reset()
        self.push.reset()
        self.camp_events, self.box_events = [], []
        self._pos_world, self._income_souls_at = None, None
        if not initial:
            self.log.record("detect", "new_match")

    def match_time(self):
        mt = self._match_time
        if mt is None:
            return None
        return mt[0] + (self.clock() - mt[1])

    def _run(self):
        backoff = 0.0
        lo, hi = self.p["error_backoff_s"]
        while not self._stop.is_set():
            t0 = time.monotonic()
            try:
                self.tick()
                backoff = 0.0
            except Exception as ex:      # never crash: a row + exponential backoff
                backoff = min(hi, max(lo, backoff * 2))
                self.log.record("detect", "tick_error", error=repr(ex)[:300], backoff_s=backoff)
            wait = max(0.0, self.period - (time.monotonic() - t0)) + backoff
            self._stop.wait(wait)

    # ---- shop --------------------------------------------------------------------------
    def _run_shop(self):
        period = 1.0 / max(0.2, self.p["shop_hz"])
        backoff = 0.0
        lo, hi = self.p["error_backoff_s"]
        while not self._stop.is_set():
            t0 = time.monotonic()
            try:
                self.shop_tick()
                backoff = 0.0
            except Exception as ex:      # never crash: a row + backoff
                backoff = min(hi, max(lo, backoff * 2))
                self.log.record("detect", "shop_tick_error", error=repr(ex)[:300], backoff_s=backoff)
            self._stop.wait(max(0.0, period - (time.monotonic() - t0)) + backoff)

    def shop_tick(self):
        """One shop read: tab strip -> open/tab (hysteresis); on a category tab, find the targets' cards.
        Publishes self._shop_state = {open, tab, score, tabs, found, verified, ...} (client px)."""
        import numpy as np
        from . import shop as S
        src = self._source
        if src is None:
            src = self._source = ScreenSource()
        rect = src.rect()
        if not rect or not src.foreground():
            with self._lock:
                self.shop.observe(0.0, None)
                self._shop_state = {"open": False}
            return self._shop_state
        l, t, w, h = rect
        s = h / 1080.0
        lay = S.shop_layout(w, h, self.p)
        cx = (lay["tab_col"][0] + lay["tab_col"][2]) / 2
        x0 = int(max(0, cx + self.p["shop_strip_dx"][0] * s))
        x1 = int(min(w, cx + self.p["shop_strip_dx"][1] * s))
        y0, y1 = 0, int(min(h, lay["main"][3] + 40 * s))
        if x1 - x0 < 20:
            return self._shop_state
        step = max(1, int(round(self.p["shop_strip_step"] * s)))
        strip = np.asarray(src.grab((l + x0, t + y0, l + x1, t + y1)))[::step, ::step]
        tabs = S.find_tabs(strip, s, self.p, step=step)
        score, active = S.score_tabs(tabs, s, self.p)
        tabs_c = {k: [v[0] + x0, v[1] + y0, v[2] + x0, v[3] + y0] for k, v in tabs.items()}
        with self._lock:
            ev = self.shop.observe(score, active)
            is_open, tab = self.shop.open, self.shop.tab
            targets = list(self._shop_targets)
        if tab != getattr(self, "_found_tab", None):      # another tab: old card positions are void
            self._found_tab, self._shop_found, self._shop_icons_at = tab, {}, -1e18
        found = self._shop_found if is_open else {}
        now = self.clock()
        if is_open and tab in S.CATEGORY_TAB.values() and targets and \
                now - self._shop_icons_at >= self.p["shop_icon_every_s"]:
            self._shop_icons_at = now
            prev = found
            found = self._find_cards(src, rect, lay, tab, targets, tabs_c)
            # a card found earlier on this tab stays found: the cards never move within a tab, while a
            # hover tooltip, the hover glow or our own ring (when capture exclusion is off) can hide it
            for tg in targets:
                if tg["name"] not in found and tg["name"] in prev:
                    found[tg["name"]] = dict(prev[tg["name"]], sticky=True)
            missed = [tg["name"] for tg in targets if S.CATEGORY_TAB.get(tg.get("slot")) == tab
                      and tg["name"] not in found]
            if missed:
                self.log.record("detect", "shop_item_not_found", items=missed, tab=tab)
                self._maybe_calib("item_missed", src, rect, {"score": score, "tab": tab, "tabs": tabs_c,
                                                             "missed": missed})
        if "opened" in ev:
            self.log.record("detect", "shop_opened", score=score, tab=active, tabs=tabs_c)
            self._maybe_calib("first_open", src, rect, {"score": score, "tab": active, "tabs": tabs_c})
        elif "ambiguous" in ev:
            self._maybe_calib("ambiguous", src, rect, {"score": score, "tab": active, "tabs": tabs_c})
        st = {"open": is_open, "tab": tab, "score": score, "tabs": tabs_c if is_open else {},
              "found": found, "verified": bool(found), "rect": list(rect)}
        with self._lock:
            self._shop_found = found
            self._shop_state = st
        return st

    def _maybe_calib(self, reason, src, rect, meta):
        if self.calib is None and self._calib_default:
            try:
                from ..config import app_dir
                from .shop import CalibSaver
                self.calib = CalibSaver(app_dir() / "calib", self.log, self.p, clock=self.clock)
            except Exception as ex:
                self._calib_default = False
                self.log.record("detect", "shop_calib_unavailable", error=repr(ex)[:200])
                return
        if self.calib is None or not self.calib.due(reason):
            return
        l, t, w, h = rect
        try:
            img = src.grab((l, t, l + w, t + h))
        except Exception as ex:
            self.log.record("detect", "shop_calib_failed", reason=reason, error=repr(ex)[:200])
            return
        self.calib.save(reason, img, dict(meta, rect=list(rect), policy=self.p["version"],
                                          targets=self._shop_targets))

    def _shop_templates(self):
        if self._shop_tpl is None:
            idx = self._item_index
            if idx is None:
                from .assets import load_item_index
                idx = load_item_index(log=self.log, client_version=self.gd.get("client_version"))
            self._shop_tpl = {e["name"]: e["img"] for e in (idx or [])}
            _publish_art(item_index=idx)
        return self._shop_tpl

    def _find_cards(self, src, rect, lay, tab, targets, tabs_c):
        """Template-match each target's shop art inside its padded tier box -> {name: {box, score}}."""
        import numpy as np
        from PIL import Image
        from . import shop as S
        l, t, w, h = rect
        s = h / 1080.0
        k = self.p["shop_icon_scale"] / s
        # the measured tab column anchors the lists (the CSS prediction is only the fallback)
        col = tabs_c.get(tab)
        if col is not None:
            dx = col[0] - lay["tab_col"][0]
            lay = dict(lay, lists=(lay["lists"][0] + dx, lay["lists"][1], lay["lists"][2] + dx, lay["lists"][3]))
        tpls = self._shop_templates()
        out = {}
        for tg in targets:
            if S.CATEGORY_TAB.get(tg.get("slot")) != tab or tg["name"] not in tpls:
                continue
            n = sum(1 for it in self.gd.get("items", []) if it.get("slot") == tg.get("slot")
                    and it.get("tier") == tg.get("tier"))
            box = S.tier_box(lay, tab, tg.get("tier"), n, self.p)
            if box is None:
                continue
            bx0, by0 = int(max(0, box[0])), int(max(0, box[1]))
            bx1, by1 = int(min(w, box[2])), int(min(h, box[3]))
            if bx1 - bx0 < 20 or by1 - by0 < 20:
                continue
            reg = src.grab((l + bx0, t + by0, l + bx1, t + by1))
            if not isinstance(reg, Image.Image):
                reg = Image.fromarray(np.asarray(reg, np.uint8))
            reg = reg.resize((max(1, int((bx1 - bx0) * k)), max(1, int((by1 - by0) * k))), Image.BILINEAR)
            try:
                tpl = Image.open(tpls[tg["name"]]).convert("RGBA")
            except Exception as ex:
                self.log.record("detect", "shop_template_failed", item=tg["name"], error=repr(ex)[:200])
                continue
            hit = S.locate_icon(reg, tpl, [z * self.p["shop_icon_scale"] for z in self.p["shop_icon_sizes"]], self.p)
            if hit is None:
                continue
            x, y, size, sc, margin = hit
            if sc >= self.p["shop_icon_min"] and margin >= self.p["shop_icon_margin"]:
                out[tg["name"]] = {"box": [bx0 + x / k, by0 + y / k, bx0 + (x + size) / k, by0 + (y + size) / k],
                                   "score": round(sc, 3), "margin": round(margin, 3)}
        return out

    def _ensure_matcher(self, problems):
        if self.matcher is not None and self.matcher.ok:
            return True
        now = self.clock()
        if now < self._assets_retry_at:
            problems.append("hero images unavailable")
            return False
        idx = self._hero_index
        if idx is None:
            from .assets import load_hero_index
            idx = load_hero_index(log=self.log, client_version=self.gd.get("client_version"))
        _publish_art(hero_index=idx)
        from .topbar import PortraitMatcher
        self.matcher = PortraitMatcher(idx, self.p) if idx else None
        self.coarse = PortraitMatcher(idx, dict(self.p, match_scale=self.p["coarse_scale"])) if idx else None
        if not self.matcher or not self.matcher.ok:
            self._assets_retry_at = now + 60
            problems.append("hero images unavailable")
            self.log.record("detect", "no_hero_images")
            return False
        return True

    def tick(self):
        """One detection step (the thread calls this at hz; bench/tests call it directly)."""
        import numpy as np
        t_cpu = time.thread_time()
        problems = []
        src = self._source
        if src is None:
            src = self._source = ScreenSource()
        rect = src.rect()
        if not rect:
            problems.append("game window not found")
            return self._publish(problems, t_cpu)
        if not src.foreground():
            problems.append("game not in foreground")
            return self._publish(problems, t_cpu)
        l, t, w, h = rect
        self._rect = rect
        hud = self.hud_rect(rect)
        if not self._ensure_matcher(problems):
            pass
        # -- top bar
        tb = G.topbar_box(w, h, self.p)
        img = src.grab((l + tb[0], t + tb[1], l + tb[2], t + tb[3]))
        arr = np.asarray(img)
        from .topbar import backdrop_team, enemy_box_team, pick_self, self_slot_contrast, team_from_box
        team, _sep = team_from_box(arr, w, h, tb[:2], self.p)
        etm = enemy_box_team(arr, w, h, tb[:2], self.p)
        boxes = team is not None and etm is not None and etm != team
        c = self_slot_contrast(arr, w, h, tb[:2], self.p)
        sw = self.p["slot_w"] * G.scale(h) / 2
        for j, cx in enumerate(G.slot_centers(w, h, self.p)):   # our own card over a slot
            if self._excluded((l + cx - sw, t, l + cx + sw, t + tb[3])):
                c[j] = 0.0
        i, conf = pick_self(c, self.p)
        if not boxes and i is not None:
            # portraits but no team score boxes (Street Brawl, some spectator
            # views): team from the colour of your own portrait backdrop
            team = backdrop_team(arr, w, h, i, tb[:2], self.p)
            problems.append("no team score boxes (Street Brawl?)")
        present = boxes or (i is not None and team is not None)
        with self._lock:
            if present:
                if team == self.team:
                    self.team_n += 1
                else:
                    self.team, self.team_n = team, 1
            else:
                problems.append("top bar not found")
            if present and i is not None:
                # cumulative (no decay): while dead the highlight follows the
                # SPECTATED teammate; over a match your own slot dominates
                self.self_votes[i] += conf
                best = max(range(len(self.self_votes)), key=lambda k: self.self_votes[k])
                tot = sum(self.self_votes)
                self.self_slot = best
                self.self_conf = round(self.self_votes[best] / tot, 3) if tot else 0.0
            if boxes:
                from .objectives import midboss_icon_score
                sc = midboss_icon_score(arr, w, h, tb[:2], self.p)
                if self.midboss.observe(self.match_time(), sc >= self.p["mb_present"]):
                    self.log.record("detect", "midboss", up=self.midboss.up,
                                    respawn_at=self.midboss.respawn_at, match_time=self.match_time())
            if present and boxes and self.self_slot is not None and self.lanes.in_laning(self.match_time()):
                from .topbar import in_lane_slots
                hl = in_lane_slots(c, self.self_slot, self.p)
                self.laners.observe(self.clock(), {self.slots[j]["hero"] for j in hl if self.slots[j]["hero"]})
                self._hl = hl
            if present and self.matcher is not None and self.matcher.ok:
                # Street Brawl is 4v4: own team flows toward the centre
                # (.gamemode_streetbrawl .friend #PlayersContainer{flow-children:left})
                n = self.p["slots_per_team"]
                k = self.p["brawl_slots_per_team"]
                active = range(2 * n) if boxes else range(n - k, n + k)
                self._id_slots(img, tb, w, h, active)
        # -- minimap / lane
        with self._lock:
            team_now = self.team if self.team_n >= 2 else None
        mm_read = team_now is not None and boxes
        if mm_read:                                 # no lanes in Street Brawl
            self._minimap(src, hud, team_now, problems)
        # -- own souls / items, enemy items from YOUR open scoreboard (slower cadence)
        if present:
            self._hud_reads(src, rect, img, tb, problems, hud)
            self._income_tick(mm_read)
        return self._publish(problems, t_cpu)

    def _income_tick(self, pos_fresh=True):
        """Feed your position + confirmed souls to the IncomeTracker (once per tick, ~1 Hz: the
        statue dwell counts marker reads) -> camp_cleared / box candidate events for the app."""
        with self._lock:
            mt = self.match_time()
            if mt is None:
                return []
            souls = self.souls if self.souls_conf > 0 else None
            pos = self._pos_world if pos_fresh else None
            nd = len(self.income.diag)
            evs = self.income.observe(mt, souls, pos)
            for row in self.income.diag[nd:]:       # every closed camp episode = a row (tune ranges from real play)
                self.log.record("detect", "camp_episode", **{("camp_kind" if k == "kind" else k): v
                                                            for k, v in row.items()})
            for e in evs:
                (self.box_events if e["type"] == "box" else self.camp_events).append(e)
                self._log_event(e)
        return evs

    def _log_event(self, e):
        """Event dicts carry a 'kind' (camp/crate kind) that collides with log.record(component, kind, ...):
        passing them as **e raised TypeError mid-loop (tick error + the rest of that batch lost)."""
        self.log.record("detect", e.get("type", "event"),
                        **{("camp_kind" if k == "kind" else k): v for k, v in e.items() if k != "type"})

    # ---- souls / items / scoreboard ------------------------------------------------
    def _ensure_items(self):
        if self.items_m is not None:
            return self.items_m.ok
        if self.clock() < self._items_retry_at:
            return False
        idx = self._item_index
        if idx is None:
            from .assets import load_item_index
            idx = load_item_index(log=self.log, client_version=self.gd.get("client_version"))
        _publish_art(item_index=idx)
        if not idx:
            self._items_retry_at = self.clock() + 60
            return False
        from .items import ItemMatcher
        self.items_m = ItemMatcher(idx, self.p)
        sbp = dict(self.p, item_size=self.p["sb_icon"], match_scale=1.0, item_search_px=2)
        self.sb_m = ItemMatcher(idx, sbp)
        self.sb_m.p = sbp
        return self.items_m.ok

    def _hud_reads(self, src, rect, top_img, tb, problems, hud=None):
        """rect = game client (centred top bar / scoreboard); hud = corner-anchored frame."""
        import numpy as np
        hud = hud or rect
        l, t, w, h = rect
        now = self.clock()
        p = self.p
        sb_open = self._scoreboard_open(np.asarray(top_img), w, h, tb)
        with self._lock:
            self.scoreboard_open = sb_open
        every = p["souls_every_s"]
        pw = self._pos_world
        if pw is not None and (self.income._nearest(self.income.camps, pw[0], pw[1], p["camp_radius"])[0]
                               or self.income._nearest(self.income.crates, pw[0], pw[1], p["box_radius"])[0]):
            every = p["income_souls_every_s"]          # finer income sampling at camps/crates
        if now - getattr(self, "_souls_at", 0.0) >= every:
            self._souls_at = now
            self._read_souls(src, hud, problems)
        with self._lock:
            shop_open = self.shop.open
        items_every = p["items_every_s_shop"] if shop_open else p["items_every_s"]
        if now - getattr(self, "_items_at", 0.0) >= items_every or \
                (sb_open and now - getattr(self, "_sb_at", 0.0) >= p["sb_every_s"]):
            if not self._ensure_items():
                problems.append("item images unavailable")
                return
            if now - getattr(self, "_items_at", 0.0) >= items_every:
                self._items_at = now
                self._read_items(src, hud)
            if sb_open and now - getattr(self, "_sb_at", 0.0) >= p["sb_every_s"]:
                self._sb_at = now
                self._read_scoreboard(src, rect)

    def _scoreboard_open(self, arr, w, h, tb):
        """Tab scoreboard = every top-bar column expands; its rows of green
        ability-upgrade pips (y ~286-302 @1080p) are the cheapest tell."""
        import numpy as np
        p, s = self.p, G.scale(h)
        y0, y1 = (int(round(v * s)) for v in p["sb_pip_y"])
        if y1 > arr.shape[0]:
            return False          # top-bar grab too short: handled by _read_scoreboard grabs
        n = 0
        for cx in G.slot_centers(w, h, p):
            x = int(round(cx - tb[0]))
            reg = arr[y0:y1, max(0, x - int(32 * s)):x + int(32 * s)].reshape(-1, 3).astype(np.int16)
            if len(reg) and ((reg[:, 1] - reg[:, 0] > 40) & (reg[:, 1] - reg[:, 2] > 15)).mean() >= p["sb_pip_frac"]:
                n += 1
        return n >= p["sb_min_slots"]

    def _read_souls(self, src, rect, problems):
        from .souls import PREP_MODES, parse_souls, prepare, souls_box
        l, t, w, h = rect
        b = souls_box(w, h, self.p)
        if self.ocr is None:
            try:
                from ..clock_ocr.winocr import WinOcr
                self.ocr, self._own_ocr = WinOcr(log=self.log), True
            except Exception as ex:
                self.log.record("detect", "ocr_unavailable", error=repr(ex)[:200])
                return
        vals = []
        for _ in range(2):          # two different frames must agree
            if self._excluded((l + b[0], t + b[1], l + b[2], t + b[3])):
                return
            crop = src.grab((l + b[0], t + b[1], l + b[2], t + b[3]))
            v = None
            for mode in PREP_MODES:
                r = self.ocr.recognize(prepare(crop, self.p, mode=mode))
                v = parse_souls(r.get("text") if r else None, self.p)
                if v is not None or r is None:
                    break
            vals.append(v)
            time.sleep(0.03)
        with self._lock:
            if vals[0] is not None and vals[0] == vals[1]:
                self.souls, self.souls_conf, self.souls_at = vals[0], 1.0, self.clock()
            else:
                self.souls_conf = round(getattr(self, "souls_conf", 0.0) * 0.5, 3)
                if self.souls_conf < 0.1:
                    self.souls = None
                self._souls_reads = vals

    def _classify(self, m, img, off, boxes, h):
        import numpy as np
        from .items import slot_is_empty
        out = []
        for b in boxes:
            a = np.asarray(img.crop(tuple(int(round(v - o)) for v, o in zip(b, off * 2))))
            if a.size == 0:
                out.append((None, 0.0))
            elif slot_is_empty(a, self.p):
                out.append(("", 1.0))
            else:
                sc = m.score_patch(m.patch(img, off, b, h))
                name, score, margin = m.rank(sc)
                ok = score >= self.p["item_min_score"] and margin >= self.p["item_min_margin"]
                out.append((name if ok else None, round(score, 3)))
        return out

    def _read_items(self, src, rect):
        """Own inventory -> self.item_slots (stable after item_confirm_reads equal reads). The shop moves
        the inventory up: the layout comes from the shop state, and both layouts are read - when the other
        one shows MORE items (the shop opened/closed between reads, or its detection lags) the read is
        skipped, so held items are never wiped to empty slots and the other layout never adds phantoms."""
        from .items import ITEM_LAYOUTS, item_slot_boxes
        l, t, w, h = rect
        layouts = {k: item_slot_boxes(w, h, self.p, layout=k) for k in ITEM_LAYOUTS}
        allb = [b for bs in layouts.values() for b in bs]
        r = self.p["item_search_px"] * G.scale(h) + 2
        L, T = min(b[0] for b in allb) - r, min(b[1] for b in allb) - r
        R, B = max(b[2] for b in allb) + r, max(b[3] for b in allb) + r
        L, T, R, B = int(L), int(T), int(R + 1), int(min(h, B + 1))
        if self._excluded((l + L, t + T, l + R, t + B)):
            return
        img = src.grab((l + L, t + T, l + R, t + B))
        with self._lock:
            pref = "shop" if self.shop.open else "hud"
        reads = {k: self._classify(self.items_m, img, (L, T), bs, h) for k, bs in layouts.items()}
        hits = {k: sum(1 for n, _ in v if n) for k, v in reads.items()}
        if any(hits[k] > hits[pref] for k in reads):
            self.items_layout = "disagree"
            return
        lay = pref
        n_slots = self.p["item_rows"] * self.p["item_cols"]
        got = reads[lay]
        if lay == "shop":           # shop slot (row, col) -> the same (row, col) of the in-game grid
            cs, ch = self.p["item_cols_shop"], self.p["item_cols"]
            full = [(None, 0.0)] * n_slots
            for i, g in enumerate(got):
                full[(i // cs) * ch + i % cs] = g
            got = full
        self.items_layout = lay
        with self._lock:
            prev = self.item_cands or [None] * len(got)
            stable = list(self.item_slots or [None] * len(got))
            cands = []
            for i, (name, _sc) in enumerate(got):
                c = prev[i] if prev and i < len(prev) else None
                n = c[1] + 1 if c and c[0] == name else 1
                cands.append((name, n))
                if name is not None and n >= self.p["item_confirm_reads"]:
                    stable[i] = name
            self.item_cands, self.item_slots = cands, stable

    def _read_scoreboard(self, src, rect):
        from .items import ItemMatcher  # noqa: F401  (matcher built in _ensure_items)
        l, t, w, h = rect
        p, s = self.p, G.scale(h)
        n = p["slots_per_team"]
        centers = G.slot_centers(w, h, p)
        x0 = int(centers[n] - 40 * s)
        x1 = int(centers[-1] + 40 * s)
        y0 = int(p["sb_icon_top"] * s) - 4
        y1 = int((p["sb_icon_top"] + p["sb_rows"] * p["sb_pitch"]) * s) + 4
        if self._excluded((l + x0, t + y0, l + x1, t + y1)):
            return
        img = src.grab((l + x0, t + y0, l + x1, t + y1))
        now = self.clock()
        for j in range(n, 2 * n):
            hero = self.slots[j]["hero"]
            if not hero:
                continue
            cx = centers[j]
            boxes = []
            for r in range(p["sb_rows"]):
                for dx in p["sb_cols_dx"]:
                    bl = cx + dx * s
                    bt = (p["sb_icon_top"] + r * p["sb_pitch"]) * s
                    boxes.append((bl, bt, bl + p["sb_icon"] * s, bt + p["sb_icon"] * s))
            got = self._classify(self.sb_m, img, (x0, y0), boxes, h)
            names = [g for g, _ in got if g]
            with self._lock:
                if names:
                    self.enemy_items[hero] = names
                    self.enemy_items_seen_at[hero] = now

    def _id_slots(self, img, tb, w, h, active):
        p, now = self.p, self.clock()
        active = set(active)
        centers = G.slot_centers(w, h, p)
        # unidentified slots first; ones that keep failing (unknown art, empty
        # slot) back off to every unknown_retry_s so they can't hog the CPU
        todo = [i for _, i in sorted((s["checked"], i) for i, s in enumerate(self.slots)
                                     if i in active and s["hero"] is None and (s.get("fails", 0) < p["unknown_fast_tries"]
                                                               or now - s["checked"] >= p["unknown_retry_s"]))]
        if len(todo) < p["id_slots_per_tick"]:
            due = sorted((s["checked"], i) for i, s in enumerate(self.slots)
                         if s["hero"] is not None and now - s["checked"] >= p["verify_every_s"])
            todo += [i for _, i in due[:max(1, p["id_slots_per_tick"] - len(todo))]]
        todo = todo[:p["id_slots_per_tick"]] if todo else []
        rect = getattr(self, "_rect", (0, 0, w, h))
        for i in todo:
            s = self.slots[i]
            pb = self.matcher.patch_box(centers[i], h)
            if self._excluded((pb[0] + rect[0], pb[1] + rect[1], pb[2] + rect[0], pb[3] + rect[1])):
                s["checked"] = now
                continue
            patch = self.matcher.slot_patch(img, tb[:2], centers[i], h)
            r = p["refine_radius"]
            if s["hero"] is not None and s["misses"] == 0 and s.get("pos"):
                # steady state: the asserted hero at its known spot only (~1 ms)
                S, y, x = s["pos"]
                own = self.matcher.score_patch(patch, only={s["hero"]},
                                               region={S: (y - r, y + r, x - r, x + r)}).get(s["hero"], -1.0)
                s["checked"] = now
                if own >= p["hero_drop_score"]:
                    s["score"] = round(own, 3)
                    continue
            # coarse (quarter-res) over every hero -> fine (half-res) on the top K,
            # only around where the coarse pass found them
            cw = {}
            cs = self.coarse.score_patch(self.coarse.slot_patch(img, tb[:2], centers[i], h), where=cw)
            short = [k for k, _ in sorted(cs.items(), key=lambda t: -t[1])[:p["coarse_keep"]]]
            if s["hero"] and s["hero"] not in short:
                short.append(s["hero"])
            f = p["match_scale"] / p["coarse_scale"]
            region = {}
            for k in short:
                if k not in cw:
                    continue
                S, y, x = cw[k]
                y, x = int(round(y * f)), int(round(x * f))
                for S2 in p["tpl_sizes"]:       # neighbouring sizes too
                    if abs(S2 - S) > p["tpl_size_step"]:
                        continue
                    y0, y1, x0, x1 = region.get(S2, (y, y, x, x))
                    region[S2] = (min(y0, y - r), max(y1, y + r), min(x0, x - r), max(x1, x + r))
            fw = {}
            scores = self.matcher.score_patch(patch, only=set(short), region=region or None, where=fw)
            s["checked"] = now
            s["last_scores"] = sorted(((round(v, 3), k) for k, v in scores.items()), reverse=True)[:3]
            hero, score, margin = self.matcher.rank(scores)
            if s["hero"] is not None:      # verify an asserted slot
                own = scores.get(s["hero"], -1.0)
                if own < p["hero_drop_score"] or (hero != s["hero"] and score >= p["hero_min_score"]
                                                  and margin >= p["hero_min_margin"]):
                    s["misses"] += 1
                    if s["misses"] >= p["hero_drop_frames"]:
                        self.log.record("detect", "slot_reset", slot=i, was=s["hero"], now=hero)
                        s.update(hero=None, conf=0.0, cand=None, cand_n=0, misses=0)
                else:
                    s["misses"] = 0
                    s["score"] = round(own, 3)
                    s["pos"] = fw.get(s["hero"], s.get("pos"))
                continue
            if score >= p["hero_min_score"] and margin >= p["hero_min_margin"]:
                if s["cand"] == hero:
                    s["cand_n"] += 1
                else:
                    s["cand"], s["cand_n"] = hero, 1
                if s["cand_n"] >= p["hero_confirm_frames"]:
                    # a hero is in one slot only: a stronger claim elsewhere wins
                    other = next((j for j, o in enumerate(self.slots) if j != i and o["hero"] == hero), None)
                    if other is not None and self.slots[other]["score"] >= score:
                        s["cand"], s["cand_n"] = None, 0
                        continue
                    if other is not None:
                        self.slots[other].update(hero=None, conf=0.0, cand=None, cand_n=0)
                    s.update(hero=hero, score=round(score, 3), conf=_slot_conf(score, margin, p),
                             misses=0, pos=fw.get(hero))
            else:
                s["cand"], s["cand_n"] = None, 0
                s["fails"] = s.get("fails", 0) + 1
                s["weak"] = (hero, round(score, 3), round(margin, 3))
        # many asserted slots changing at once = a new match (clock hint may lag)
        resets = sum(1 for s in self.slots if s["hero"] is None and s.get("was_asserted"))
        for s in self.slots:
            s["was_asserted"] = s["hero"] is not None
        if resets >= 4:
            self._reset_match()

    def _minimap(self, src, rect, team, problems):
        import numpy as np
        from .minimap import find_self_marker
        l, t, w, h = rect
        mb = G.minimap_box(w, h, self.p)
        arr = np.asarray(src.grab((l + mb[0], t + mb[1], l + mb[2], t + mb[3])))
        pos, strength = find_self_marker(arr, h, mb[:2], self.p)
        now = self.clock()
        with self._lock:
            mt = self.match_time()
            sq = G.minimap_square(w, h, self.p)
            if self.rift.observe(arr, mt, team, self.radius, sq, mb[:2]):
                self.log.record("detect", "rift_candidate", at=self.rift.announced_at, side=self.rift.side)
            from .objectives import camp_icon_scores
            for e in self.camp_icons.observe(camp_icon_scores(arr, self.camp_icons.camps, team, self.radius,
                                                              sq, mb[:2], self.p), mt):
                self.camp_events.append(e)
                self._log_event(e)
            self._wave_push(arr, rect, team, mb, mt, now)
            if mt is None:
                problems.append("match time unknown (lane votes unfiltered)")
            if pos is None:
                self.lanes.observe(now, None, mt)
                self._marker = None
                self._pos_world = None
                return
            wx, wy = G.minimap_to_world(pos[0], pos[1], team, self.radius, G.minimap_square(w, h, self.p))
            self._pos_world = (wx, wy)
            lane, dist = G.nearest_lane(wx, wy, self.lane_paths, self.p)
            if abs(wy) > self.p["base_exclude_y"] or self._excluded((l + pos[0], t + pos[1])):
                lane = None
            self._marker = {"screen": [round(pos[0], 1), round(pos[1], 1)],
                            "world": [round(wx), round(wy)], "lane": lane, "dist": round(dist)}
            if self.lanes.observe(now, lane, mt):
                self.log.record("detect", "lane_change", lane=self.lanes.lane, match_time=mt)

    def _wave_push(self, arr, rect, team, mb, mt, now):
        """Trooper dots on the minimap -> per-lane push state (detect/waves.py), ~wave_every_s.
        Called with the lock held. Never raises: a failure is a log row."""
        if now - self._push_at < self.p.get("wave_every_s", 1.0):
            return
        self._push_at = now
        try:
            from .waves import lane_lut, trooper_dots
            l, t, w, h = rect
            lut = lane_lut(team, G.minimap_square(w, h, self.p), tuple(mb[:2]), arr.shape, self.radius,
                           self.p)
            dots = trooper_dots(arr, lut, h, self.p, excluded=lambda x, y: self._excluded((l + x, t + y)))
            before = self.push.anchor
            self.push.observe(dots, team, mt, now)
            if self.push.anchor is not None and (before is None or abs(self.push.anchor - before) > 1.0):
                self.log.record("detect", "wave_anchor", anchor=self.push.anchor,
                                phase_err=self.push.phase_err, match_time=mt)
        except Exception as ex:
            self.log.record("detect", "wave_push_error", error=repr(ex)[:300])

    def _compose(self, problems):
        n = self.p["slots_per_team"]
        allies = [s["hero"] for s in self.slots[:n] if s["hero"]]
        enemies = [s["hero"] for s in self.slots[n:] if s["hero"]]
        me = None
        conf = 0.0
        if self.self_slot is not None and self.slots[self.self_slot]["hero"]:
            me = self.slots[self.self_slot]["hero"]
            conf = round(min(self.slots[self.self_slot]["conf"], max(self.self_conf, 0.0)), 3)
        team = self.team if self.team_n >= 2 else None
        return {
            "my_hero": me, "my_hero_conf": conf,
            "team": team, "team_name": TEAM_NAMES.get(team),
            "allies": allies, "enemies": enemies,
            "slots": [{"hero": s["hero"], "conf": s["conf"], "score": s["score"],
                       "top": s.get("last_scores", [])} for s in self.slots],
            "self_slot": self.self_slot,
            "lane": self.lanes.lane, "lane_conf": self.lanes.conf,
            "lane_changed_at": self.lanes.changed_at,
            "enemy_laners": self.laners.laners(set(enemies), 2),
            "ally_laner": (self.laners.laners(set(allies) - {me}, 1) or [None])[0],
            "marker": getattr(self, "_marker", None),
            "in_lane_slots": getattr(self, "_hl", None),
            "my_souls": self.souls, "my_souls_conf": self.souls_conf,
            "my_items": [x for x in (self.item_slots or []) if x],
            "item_slots": self.item_slots,
            "scoreboard_open": self.scoreboard_open,
            "enemy_items": dict(self.enemy_items),
            "enemy_items_seen_at": dict(self.enemy_items_seen_at),
            "midboss_up": self.midboss.up, "midboss_respawn_at": self.midboss.respawn_at,
            "midboss_killed_at": self.midboss.killed_at, "midboss_conf": self.midboss.conf,
            "midboss_changed_at": self.midboss.changed_at,
            "rift_announced_at": self.rift.announced_at, "rift_side": self.rift.side,
            "rift_conf": self.rift.conf,
            "camps": self.camp_icons.public(),
            "lanes_push": self.push.public(),
            "wave_anchor": self.push.anchor, "wave_phase_err": self.push.phase_err,
            "camp_events": list(self.camp_events),
            "box_events": list(self.box_events),
            "problems": problems,
        }

    def _publish(self, problems, t_cpu):
        cpu_ms = round((time.thread_time() - t_cpu) * 1000, 1)
        with self._lock:
            new = self._compose(problems)
            old = self._state
            keys = [k for k in new if k not in ("slots", "marker", "lanes_push")]
            changed = any(old.get(k) != new[k] for k in keys)

            def _push(st):                    # its 'at' ticks every read: not a change by itself
                return {ln: {k: v for k, v in d.items() if k != "at"} for ln, d in (st or {}).items()}
            changed = changed or _push(old.get("lanes_push")) != _push(new["lanes_push"])
            new["seq"] = old.get("seq", 0) + (1 if changed else 0)
            new["cpu_ms"] = cpu_ms
            prev = old.get("cpu_ms_avg")
            new["cpu_ms_avg"] = cpu_ms if prev is None else round(0.9 * prev + 0.1 * cpu_ms, 1)
            self._state = new
        return new
