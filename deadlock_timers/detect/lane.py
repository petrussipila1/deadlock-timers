"""Lane decision from a stream of per-tick lane observations (pure, unit-tested).

Time-weighted vote over a sliding window with hysteresis:
  - the first lane is taken once >= lane_first_min_s of evidence points at it;
  - a SWAP is accepted only when another lane holds >= lane_swap_min_s of the last
    lane_window_s (e.g. 45 of 60 s) -> a box trip, a gank or a recall never flips it.
Observations outside the laning window (match_time hint) are ignored.
"""
from collections import deque

from .policy import DETECT_POLICY


class LaneTracker:
    def __init__(self, policy=DETECT_POLICY):
        self.p = policy
        self.reset()

    def reset(self):
        self.obs = deque()           # (t, lane|None, weight_s)
        self.lane = None
        self.changed_at = None
        self.conf = 0.0
        self._last_t = None

    def in_laning(self, match_time):
        if match_time is None:
            return True              # unknown clock: still vote (caller adds a problem)
        lo, hi = self.p["laning_window"]
        return lo <= match_time <= hi

    def observe(self, t, lane, match_time=None):
        """t = wall seconds; lane = name or None (no marker / between lanes).
        -> True when the decided lane changed."""
        w = 0.0 if self._last_t is None else max(0.0, min(t - self._last_t, 3.0))
        self._last_t = t
        if not self.in_laning(match_time):
            return False
        self.obs.append((t, lane, w))
        win = self.p["lane_window_s"]
        while self.obs and self.obs[0][0] < t - win:
            self.obs.popleft()
        tot = {}
        for _, ln, wt in self.obs:
            if ln is not None:
                tot[ln] = tot.get(ln, 0.0) + wt
        changed = False
        if tot:
            best = max(tot, key=tot.get)
            if self.lane is None and tot[best] >= self.p["lane_first_min_s"]:
                self.lane, self.changed_at, changed = best, t, True
            elif self.lane is not None and best != self.lane and \
                    tot[best] >= self.p["lane_swap_min_s"]:
                self.lane, self.changed_at, changed = best, t, True
        cur = tot.get(self.lane, 0.0) if self.lane else 0.0
        seen = sum(tot.values())
        self.conf = 0.0 if not self.lane or seen <= 0 else \
            round(min(1.0, cur / self.p["lane_conf_full_s"]) * (cur / seen), 3)
        return changed


class LanerEvidence:
    """Who the game marks as 'in your lane' (top-bar backdrop), with exponential
    memory (tau) so a lane swap re-converges within about a minute (pure)."""

    def __init__(self, policy=DETECT_POLICY):
        self.p = policy
        self.reset()

    def reset(self):
        self.s, self.total, self._last = {}, 0.0, None

    def observe(self, t, highlighted):
        import math
        dt = 1.0 if self._last is None else max(0.0, min(t - self._last, 3.0))
        self._last = t
        k = math.exp(-dt / self.p["laner_tau_s"])
        for n in self.s:
            self.s[n] *= k
        self.total = self.total * k + dt
        for n in highlighted:
            self.s[n] = self.s.get(n, 0.0) + dt

    def laners(self, names, k):
        if self.total <= 0:
            return []
        ok = [(v, n) for n, v in self.s.items() if n in names and
              v >= self.p["laner_min_s"] and v / self.total >= self.p["laner_min_frac"]]
        return [n for _, n in sorted(ok, reverse=True)[:k]]
