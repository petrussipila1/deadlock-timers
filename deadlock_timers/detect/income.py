"""Who-cleared-what from YOUR position + YOUR soul income (pure; unit-tested).

Idea: while your minimap marker is at a camp (gamedata camps, world coords) your
unspent souls rise in steps; when the rise stops, the episode's total gain is
compared with what that camp can pay at this minute. Inside the range -> a
`camp_cleared` candidate event (the app decides: auto-mark + undo toast).
Small rises right at a crate stop (and no camp) -> `box` candidate events.

Robust to:
  - shop spending: drops reset the baseline, never count as negative income;
  - lane income (troopers): a position match with a CAMP is required, the total
    must fall in the camp's range, and an episode next to a lane path is
    down-weighted;
  - 'haunted souls' securing delay: gains still count for secure_delay_s after
    you leave the camp; the episode closes only after quiet_s without gains.
Every closed episode is also returned as a diagnostic row, so POLICY ranges can
be tuned from real matches (failure-as-data).

Bounties (npc-units, build 6882): weak 43, normal 71, strong 189, Sinner's 155
souls per kill, each +1.08 %/min. Camp compositions are NOT in the game data, so
the per-kind totals below are ranges (in minute-0 souls) to be tightened from
logged episodes.
"""
import math

from .policy import DETECT_POLICY


def bounty_factor(minute, policy=DETECT_POLICY):
    return 1.0 + policy["bounty_pct_per_min"] / 100.0 * max(0.0, minute)


def camp_range(kind, minute, policy=DETECT_POLICY):
    lo, hi = policy["camp_gain_range"][kind]
    f = bounty_factor(minute, policy)
    return lo * f, hi * f


def crate_value(kind, minute, policy=DETECT_POLICY):
    base, per_min = policy["box_value"][kind]
    return base + per_min * max(0.0, minute)


class CampSchedule:
    """Spawn bookkeeping per camp: up by its first spawn, down after a clear
    until its respawn (timers from gamedata, clear-relative)."""

    def __init__(self, camps, timers):
        self.camps, self.timers = camps, timers
        self.cleared = {}            # name -> match s

    def is_up(self, camp, t):
        tm = self.timers.get(camp["kind"], {})
        first, resp = tm.get("first", 0), tm.get("respawn", 0)
        if t is not None and t < first:
            return False
        c = self.cleared.get(camp["name"])
        return c is None or t is None or t >= c + resp


class IncomeTracker:
    def __init__(self, gamedata, policy=DETECT_POLICY):
        self.p = policy
        self.camps = list(gamedata.get("camps", []))
        self.crates = [b for b in gamedata.get("breakables", []) if b.get("kind") in ("crate", "tough_crate")]
        self.statues = [b for b in gamedata.get("breakables", []) if b.get("kind") == "statue"]
        self.box_timer = gamedata.get("timers", {}).get("statue", {"first": 180.0, "respawn": 180.0})
        self.lanes = {k: [(a[0], a[1]) for a in v] for k, v in gamedata.get("lane_paths", {}).items()}
        self.sched = CampSchedule(self.camps, gamedata.get("timers", {}))
        self.reset()

    def reset(self):
        self.last_souls = None
        self.ep = None               # open camp episode
        self.box_ep = None
        self.events, self.diag = [], []
        self._statue_dwell, self._statue_taken = (None, 0), {}
        self._box_taken = {}         # (x, y) -> match s of the last break WE detected there
        self.sched.cleared = {}

    # -- helpers ------------------------------------------------------------------
    def _nearest(self, items, x, y, r):
        best, bd = None, r
        for it in items:
            d = math.hypot(it["x"] - x, it["y"] - y)
            if d <= bd:
                best, bd = it, d
        return best, bd

    def _box_timing(self, b):
        """(first_s, respawn_s) of one breakable: its own spawn group from the game files
        (gamedata breakables[].first_s/respawn_s), else the class timer."""
        first, resp = b.get("first_s"), b.get("respawn_s")
        if first is None or resp is None:
            first, resp = self.box_timer.get("first", 180.0), self.box_timer.get("respawn", 180.0)
        return first, resp

    def box_up(self, b, t):
        """Can this breakable exist at match time t? Not before its group's first spawn, and not
        while it is down after a break we detected. (A 5:00 box cannot pay at 3:00: without this
        check lane income next to a not-yet-spawned crate was reported as a box.)"""
        first, resp = self._box_timing(b)
        last = self._box_taken.get((b["x"], b["y"]))
        return t >= first and (last is None or t >= last + resp)

    def _near_lane(self, x, y):
        from .geometry import lane_distances
        if not self.lanes:
            return False
        return min(lane_distances(x, y, self.lanes).values()) <= self.p["lane_income_r"]

    # -- main ---------------------------------------------------------------------
    def observe(self, t, souls, pos):
        """t: match seconds; souls: confirmed unspent souls or None; pos: world
        (x, y) of your marker or None. -> list of new events."""
        p, out = self.p, []
        gain = 0.0
        if souls is not None:
            if self.last_souls is not None and souls > self.last_souls:
                gain = souls - self.last_souls
                if gain > p["max_step_gain"]:          # misread / big unrelated payout
                    gain = 0.0
            self.last_souls = souls                    # drops (shop) just rebase
        camp = None
        if pos is not None:
            camp, _ = self._nearest(self.camps, pos[0], pos[1], p["camp_radius"])
        # -- camp episode
        ep = self.ep
        if camp is not None and (ep is None or ep["camp"]["name"] != camp["name"]):
            if ep is not None:
                out += self._close(ep, t)
            ep = self.ep = {"camp": camp, "start": t, "gain": 0.0, "last_gain_t": None,
                            "last_seen": t, "steps": 0, "lane": self._near_lane(pos[0], pos[1])}
        if ep is not None:
            if camp is not None:
                ep["last_seen"] = t
            if gain > 0 and t - ep["last_seen"] <= p["secure_delay_s"]:
                if ep.get("first_gain_t") is None:
                    ep["first_gain_t"] = t
                ep["gain"] += gain
                ep["steps"] += 1
                ep["last_gain_t"] = t
                gain = 0.0                             # consumed by the camp episode
            idle_from = ep["last_gain_t"] if ep["last_gain_t"] is not None else ep["start"]
            gone = t - ep["last_seen"] > p["secure_delay_s"]
            if (ep["gain"] > 0 and t - idle_from >= p["quiet_s"]) or (ep["gain"] == 0 and gone):
                out += self._close(ep, t)          # income stopped (camp empty) / walked past
                self.ep = None
        # -- box candidates (gain not explained by a camp)
        if gain > 0 and pos is not None:
            crate, d = self._nearest([b for b in self.crates if self.box_up(b, t)], pos[0], pos[1], p["box_radius"])
            if crate is not None:
                m = t / 60.0
                v = crate_value(crate["kind"], m, p)
                lo, hi = v * (1 - p["box_tol"]), v * p["box_max_stack"] * (1 + p["box_tol"])
                if lo <= gain <= hi:
                    conf = round(max(0.2, 1 - d / p["box_radius"]) * (0.6 if self._near_lane(*pos) else 1.0), 2)
                    self._box_taken[(crate["x"], crate["y"])] = t
                    out.append({"type": "box", "kind": crate["kind"], "x": crate["x"], "y": crate["y"],
                                "at": t, "gain": gain, "confidence": conf})
        # -- buff boxes (statues): no souls -> position-only (you stood on it),
        # low confidence, once per spawn
        if pos is not None and t is not None:
            st, _ = self._nearest(self.statues, pos[0], pos[1], p["statue_radius"])
            key = (st["x"], st["y"]) if st else None
            n = self._statue_dwell[1] + 1 if key is not None and key == self._statue_dwell[0] else 1
            self._statue_dwell = (key, n)
            first, resp = self._box_timing(st) if st else (0.0, 0.0)
            last = self._statue_taken.get(key)
            if key is not None and n == p["statue_dwell_reads"] and t >= first and \
                    (last is None or t >= last + resp):
                self._statue_taken[key] = t
                out.append({"type": "box", "kind": "statue", "x": key[0], "y": key[1], "at": t,
                            "gain": 0, "confidence": p["statue_conf"]})
        self.events += out
        return out

    def _close(self, ep, t):
        p = self.p
        camp, g = ep["camp"], ep["gain"]
        at = ep["last_gain_t"] if ep["last_gain_t"] is not None else t
        m = at / 60.0
        lo, hi = camp_range(camp["kind"], m, p)
        # judge "was it up" when the income came, not when you arrived: players wait at the first
        # small camp for its 2:00 spawn, and arriving at 1:55 rejected the very first clear (live 2026-11-28)
        up = self.sched.is_up(camp, ep.get("first_gain_t") or ep["start"])
        row = {"camp": camp["name"], "kind": camp["kind"], "gain": g, "steps": ep["steps"],
               "start": ep["start"], "at": at, "range": [round(lo), round(hi)],
               "camp_up": up, "near_lane": ep["lane"]}
        self.diag.append(row)
        if g <= 0 or not up or not (lo <= g <= hi) or ep["steps"] < p["camp_min_steps"]:
            return []
        mid = (lo + hi) / 2
        fit = 1 - abs(g - mid) / ((hi - lo) / 2 + 1e-6) * 0.5          # 0.5..1 inside range
        conf = fit * (p["lane_penalty"] if ep["lane"] else 1.0)
        self.sched.cleared[camp["name"]] = at
        return [{"type": "camp_cleared", "camp": camp["name"], "kind": camp["kind"], "at": at,
                 "gain": g, "confidence": round(conf, 2)}]
