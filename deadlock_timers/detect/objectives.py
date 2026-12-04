"""Objective state from HUD pixels: Mid Boss cooldown icon, Unstable Rift marker.

Mid Boss: while it is dead the top bar shows #RejuvenatorTimer (.midboss_cooldown):
a dark disc with a white angel glyph centred under the clock (~(W/2, 104) @1080p,
+8 px while spectating) and a tiny 10 px 'm:ss' label at opacity 0.3. That label
is too small/faint for Windows OCR (tested: empty reads on every sample), so the
respawn time is taken from the TRANSITION: icon appears at T -> killed at T ->
respawn_at = T + respawn (gamedata). When the detector starts mid-cooldown the
kill time is unknown -> midboss_up False, respawn_at None.

Rift: the minimap spot of each unstable rift (gamedata rifts) is compared with
its own learned baseline; a sustained large change during the rift windows is a
candidate 'announced'. EXPERIMENTAL: no screenshot of a live rift marker yet.
"""
import numpy as np

from . import geometry as G
from .policy import DETECT_POLICY


def midboss_icon_score(arr, w, h, box_off=(0, 0), policy=DETECT_POLICY):
    """Fraction of bright, unsaturated (glyph) pixels in the icon area."""
    s = G.scale(h)
    ox, oy = box_off
    x0, x1 = (int(round(w / 2 + v * s)) - ox for v in policy["mb_icon_dx"])
    y0, y1 = (int(round(v * s)) - oy for v in policy["mb_icon_y"])
    p = arr[max(0, y0):y1, max(0, x0):x1].reshape(-1, 3).astype(np.int16)
    if len(p) == 0:
        return 0.0
    mx, mn = p.max(1), p.min(1)
    return float(((mn >= policy["mb_glyph_min"]) & (mx - mn <= policy["mb_glyph_sat"])).mean())


class MidbossTracker:
    def __init__(self, respawn_s, policy=DETECT_POLICY):
        self.p, self.respawn = policy, respawn_s
        self.reset()

    def reset(self):
        self.up, self.respawn_at, self.killed_at, self.conf = None, None, None, 0.0
        self._run_state, self._run_n = None, 0
        self.changed_at = None

    def observe(self, mt, icon_present):
        """mt: match seconds (None ok); icon_present: bool|None (None = can't see)."""
        if icon_present is None:
            return False
        if icon_present == self._run_state:
            self._run_n += 1
        else:
            self._run_state, self._run_n = icon_present, 1
        if self._run_n < self.p["mb_confirm_reads"]:
            return False
        up = not icon_present
        if up == self.up:
            return False
        first = self.up is None
        self.up = up
        self.changed_at = mt
        if not up:
            if first or mt is None:          # started mid-cooldown: kill time unknown
                self.killed_at = self.respawn_at = None
                self.conf = 0.5
            else:
                self.killed_at = mt - self.p["mb_confirm_reads"] + 1
                self.respawn_at = self.killed_at + self.respawn
                self.conf = 0.9
        else:
            self.respawn_at, self.conf = None, 0.9
        return True


class RiftWatch:
    """Learned-baseline change detector at the rift minimap spots (experimental)."""

    def __init__(self, rifts, policy=DETECT_POLICY):
        self.p, self.rifts = policy, rifts
        self.reset()

    def reset(self):
        self.base = [None] * len(self.rifts)
        self.n = [0] * len(self.rifts)
        self.hot = [0] * len(self.rifts)
        self.announced_at, self.side, self.conf = None, None, 0.0

    def observe(self, arr, mt, team, radius, square, box_off):
        """arr: minimap box RGB. -> True when a new announcement is accepted."""
        p = self.p
        k = p["rift_win"]
        new = False
        for i, r in enumerate(self.rifts):
            x, y = G.world_to_minimap(r["x"], r["y"], team, radius, square)
            xi, yi = int(round(x - box_off[0])), int(round(y - box_off[1]))
            patch = arr[max(0, yi - k):yi + k + 1, max(0, xi - k):xi + k + 1].astype(np.float32)
            if patch.size == 0:
                continue
            if self.base[i] is None or self.base[i].shape != patch.shape:
                self.base[i], self.n[i] = patch, 1
                continue
            d = float(np.abs(patch - self.base[i]).mean())
            in_window = mt is not None and mt >= p["rift_earliest_s"]
            if d >= p["rift_change"] and in_window:
                self.hot[i] += 1
            else:
                self.hot[i] = 0
                a = 1.0 / min(self.n[i] + 1, p["rift_base_n"])      # slow baseline update
                self.base[i] = (1 - a) * self.base[i] + a * patch
                self.n[i] += 1
            if self.hot[i] == p["rift_confirm_reads"] and \
                    (self.announced_at is None or mt - self.announced_at > p["rift_min_gap_s"]):
                self.announced_at = mt - p["rift_confirm_reads"] + 1
                self.side = "York" if r["x"] < 0 else "Greenwich"   # York = west half of the map
                self.conf = 0.4
                new = True
        return new


def camp_icon_scores(arr, camps, team, radius, square, box_off, policy=DETECT_POLICY):
    """Share of light, unsaturated pixels (the stacked-triangle camp icon) in a
    small window at each camp's minimap position. -> {name: score}."""
    k = policy["camp_icon_win"]
    out = {}
    for c in camps:
        x, y = G.world_to_minimap(c["x"], c["y"], team, radius, square)
        xi, yi = int(round(x - box_off[0])), int(round(y - box_off[1]))
        p = arr[max(0, yi - k):yi + k + 1, max(0, xi - k):xi + k + 1].reshape(-1, 3).astype(np.int16)
        if len(p) == 0:
            continue
        mx, mn = p.max(1), p.min(1)
        out[c["name"]] = float(((mn >= policy["camp_icon_min"]) & (mx - mn <= policy["camp_icon_sat"])).mean())
    return out


class CampIcons:
    """SECONDARY camp state from the minimap icons (bonus: camps others clear).
    up/down need camp_icon_confirm consecutive agreeing reads; a hero icon or
    ping parked on a camp can fake 'down' -> confidence is capped."""

    def __init__(self, camps, timers, policy=DETECT_POLICY):
        self.p, self.camps, self.timers = policy, camps, timers
        self.reset()

    def reset(self):
        self.state = {}            # name -> {"up": bool|None, "changed_at": s, "run": (val, n)}

    def observe(self, scores, mt):
        p, changed = self.p, []
        for c in self.camps:
            sc = scores.get(c["name"])
            if sc is None:
                continue
            first = self.timers.get(c["kind"], {}).get("first", 0)
            if mt is not None and mt < first + p["camp_icon_grace_s"]:
                continue                       # not spawned yet: absence means nothing
            v = True if sc >= p["camp_icon_up"] else (False if sc <= p["camp_icon_down"] else None)
            st = self.state.setdefault(c["name"], {"up": None, "changed_at": None, "run": (None, 0)})
            if v is None:
                continue
            run = (v, st["run"][1] + 1) if st["run"][0] == v else (v, 1)
            st["run"] = run
            if run[1] >= p["camp_icon_confirm"] and st["up"] != v:
                prev = st["up"]
                st["up"] = v
                st["changed_at"] = None if mt is None else mt - run[1] + 1
                if prev is True and v is False:
                    changed.append({"type": "camp_icon_cleared", "camp": c["name"], "kind": c["kind"],
                                    "at": st["changed_at"], "confidence": p["camp_icon_conf"]})
        return changed

    def public(self):
        return {k: {"up": v["up"], "changed_at": v["changed_at"]} for k, v in self.state.items()}
