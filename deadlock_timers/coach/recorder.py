"""Recorder: called ~1 Hz during a match, stores a compact trace, never speaks.

observe() is O(stops) per call (box proximity) and stores ~10 numbers per sample: a 45-minute match is
~2,700 small tuples (well under 1 MB). Every field may be None (unknown) and is never guessed. Any
internal error is recorded as data (self.problems + log.record), never raised into the overlay.
"""
import bisect
import collections
from dataclasses import dataclass

from ..failures import NullLog
from .geo import Geo
from .policy import COACH_POLICY

CAMP_RULES = ("small", "medium", "large", "sinner")


@dataclass(frozen=True)
class Sample:
    t: float
    pos: tuple            # (x, y) world or None
    lane: str             # assigned lane or None
    team: int             # 0/1 or None
    souls: int            # unspent souls or None
    inv: dict             # {cat: invested souls} from the committed item list, or None
    state: str            # 'lane' | 'away' | 'base' | None


def _g(o, k, d=None):
    if o is None:
        return d
    if isinstance(o, dict):
        return o.get(k, d)
    return getattr(o, k, d)


class Recorder:
    def __init__(self, gamedata, pol=COACH_POLICY, log=None):
        self.pol = pol
        self.geo = Geo(gamedata, pol)
        self.gd = gamedata or {}
        self.log = log or NullLog()
        self.samples = []
        self._times = []
        self.hero = None
        self.team = None
        self.spawns = {"urn": {}, "powerup": {}}     # rule -> {key: (spawn_at, label)}
        self.marks = {}                              # rule -> [(t, name, raw)] (latest copy, undo honoured)
        self.box_visits = []                         # (t, stop_id, value)
        self._last_visit = {}
        self.stops_seen = set()
        self.items = None                            # committed Counter of held item names (lowercase)
        self._pending, self._pending_n = None, 0
        self._first_seen = {}
        self.item_events = []                        # dicts: t, kind, name, cost, slot, on_plan, plan_known
        self.plans = []                              # (t, snapshot) when the plan changed
        self.moves = []                              # (t, text) when the strategist line changed
        self.problems = collections.Counter()
        self.unknown_items = set()
        self.target = None                           # souls.TargetCurve (set pre-match)
        self.record = None                           # match record player (post-match)
        self.match_id = None
        self.duration_s = None

    # ------------------------------------------------------------------ input
    def observe(self, sample):
        try:
            self._observe(sample or {})
        except Exception as e:                       # the overlay must never die for the coach
            self.problems["observe_error"] += 1
            self.log.record("coach", "observe_error", error=repr(e)[:200])

    def _observe(self, s):
        t = s.get("match_time")
        if t is None:
            self.problems["no_match_time"] += 1
            return
        t = float(t)
        if self._times and t < self._times[-1] - 2:
            self.problems["clock_backwards"] += 1
            self.log.record("coach", "clock_backwards", prev=self._times[-1], now=t)
            return
        if self._times and t <= self._times[-1]:
            return                                    # duplicate tick
        self.hero = s.get("hero") or self.hero
        team = s.get("team")
        team = team if team in (0, 1) else self.team
        self.team = team
        lane = s.get("lane")
        pos = s.get("pos")
        if pos is not None:
            try:
                pos = (float(pos[0]), float(pos[1]))
            except (TypeError, ValueError, IndexError):
                self.problems["bad_pos"] += 1
                pos = None
        souls = s.get("souls")
        souls = int(souls) if isinstance(souls, (int, float)) and souls >= 0 else None

        plan = s.get("plan")
        if plan is not None:
            self._note_plan(t, plan)
        self._note_items(t, s.get("items"))
        self._note_upcoming(s.get("upcoming"))
        if s.get("marks") is not None:
            self.marks = {k: list(v) for k, v in s["marks"].items() if k in CAMP_RULES}
        if pos is not None and s.get("route_stops"):
            self._note_stops(t, pos, s["route_stops"])
        mv = s.get("move")
        if mv and (not self.moves or self.moves[-1][1] != mv):
            self.moves.append((t, str(mv)))

        inv = None
        if self.items is not None:
            inv, unknown = self.geo.invested(list(self.items.elements()))
            self.unknown_items.update(unknown)
        state = self.geo.lane_state(pos, lane, team) if lane else None
        self.samples.append(Sample(t, pos, lane, team, souls, inv, state))
        self._times.append(t)

    def _note_plan(self, t, plan):
        steps = _g(plan, "steps") or []
        names = {str(_g(x, "item")).lower() for x in steps if _g(x, "item")}
        buy_now = [str(x) for x in (_g(plan, "buy_now") or [])]
        names |= {b.lower() for b in buy_now}
        names |= {str(n[0]).lower() for n in (_g(plan, "next_buys") or []) if n}
        now_prices = [_g(x, "price") for x in steps if _g(x, "now") and _g(x, "price")]
        if not now_prices and buy_now:
            now_prices = [p for n, p, *_ in (_g(plan, "next_buys") or []) if n in buy_now]
        snap = {"primary": _g(plan, "primary"), "buy_now": buy_now, "names": names,
                "cheapest_now": min(now_prices) if now_prices else None,
                "target": (_g(plan, "target") or {}).get("cat") if isinstance(_g(plan, "target"), dict) else None}
        if not self.plans or self.plans[-1][1] != snap:
            self.plans.append((t, snap))

    def plan_at(self, t):
        """Latest plan snapshot strictly before t (what the plan said when you shopped)."""
        snap = None
        for pt, s in self.plans:
            if pt < t:
                snap = s
            else:
                break
        return snap

    def _note_items(self, t, items):
        if items is None:
            return
        cur = collections.Counter(str(i).strip().lower() for i in items
                                  if i is not None and str(i).strip())
        base = self.items or collections.Counter()
        for name, n in cur.items():                 # when each new item FIRST appeared (purchase time)
            if n > base.get(name, 0):
                self._first_seen.setdefault(name, t)
        for name in list(self._first_seen):
            if cur.get(name, 0) <= base.get(name, 0):
                del self._first_seen[name]          # flicker: it vanished again before committing
        if cur == self._pending:
            self._pending_n += 1
        else:
            self._pending, self._pending_n = cur, 1
        if self._pending_n < self.pol["samples"]["items_stable_n"] or cur == self.items:
            return
        old, self.items = self.items, cur
        if old is None:
            self._first_seen.clear()
            return                                  # first sight: baseline, not purchases
        added, removed = cur - old, old - cur
        consumed = set()
        for name in added.elements():
            consumed |= self.geo.components.get(name, set())
        t_buy = {}
        for name in sorted(added.elements()):
            tb = self._first_seen.pop(name, t)
            t_buy[name] = tb
            snap = self.plan_at(tb)                 # the plan as it stood just before you bought
            it = self.geo.item(name) or {}
            self.item_events.append({"t": tb, "kind": "buy", "name": it.get("name", name), "cost": it.get("cost"),
                                     "slot": it.get("slot"), "plan_known": snap is not None,
                                     "on_plan": (name in snap["names"]) if snap else None})
        t_rm = min(t_buy.values()) if t_buy else t
        for name in sorted(removed.elements()):
            it = self.geo.item(name) or {}
            kind = "upgrade" if name in consumed else "sell"
            self.item_events.append({"t": t_rm if kind == "upgrade" else t, "kind": kind,
                                     "name": it.get("name", name), "cost": it.get("cost"), "slot": it.get("slot"),
                                     "plan_known": None, "on_plan": None})
        self.item_events.sort(key=lambda e: (e["t"], e["kind"] != "buy", e["name"]))

    def _note_upcoming(self, ups):
        for u in ups or []:
            rid = _g(u, "rule_id")
            if rid in self.spawns:
                at = _g(u, "spawn_at")
                if at is not None:
                    self.spawns[rid][_g(u, "key") or f"{rid}@{at:.0f}"] = (float(at), _g(u, "label") or rid)

    def _note_stops(self, t, pos, stops):
        r2 = self.pol["boxes"]["visit_r"] ** 2
        for st in stops:
            sid = _g(st, "id")
            self.stops_seen.add(sid)
            if not _g(st, "available", True):
                continue
            x, y = _g(st, "x"), _g(st, "y")
            if x is None or y is None:
                continue
            if (pos[0] - x) ** 2 + (pos[1] - y) ** 2 <= r2:
                last = self._last_visit.get(sid)
                if last is None or t - last >= self.pol["boxes"]["revisit_s"]:
                    self.box_visits.append((t, sid, float(_g(st, "value", 0) or 0)))
                self._last_visit[sid] = t

    # -------------------------------------------------------------- post-match inputs
    def set_target(self, curve):
        """souls.TargetCurve for this hero (fetched PRE-match; never mid-match)."""
        self.target = curve

    def attach_match_record(self, player, match_id=None, duration_s=None):
        """The identified player's entry from the public match record (souls.identify_player)."""
        self.record, self.match_id, self.duration_s = player, match_id, duration_s

    # ------------------------------------------------------------------ queries
    @property
    def now(self):
        return self._times[-1] if self._times else None

    def at(self, t, field="pos", tol=None):
        """Value of a sample field at match time t: the nearest sample within tol having it, else None."""
        tol = self.pol["samples"]["nearest_tol_s"] if tol is None else tol
        i = bisect.bisect_left(self._times, t)
        best, bd = None, tol + 1e-9
        for j in range(max(0, i - 12), min(len(self.samples), i + 12)):
            s = self.samples[j]
            v = getattr(s, field)
            d = abs(s.t - t)
            if v is not None and d <= bd:
                best, bd = v, d
        return best

    def window(self, t0, t1):
        i, j = bisect.bisect_left(self._times, t0), bisect.bisect_right(self._times, t1)
        return self.samples[i:j]

    def review(self, now=None, final=False):
        """MatchReview. final=True at match end; mid-match calls give a partial review."""
        from .review import build_review
        return build_review(self, now, final)
