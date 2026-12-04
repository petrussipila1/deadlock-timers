"""Pure timer engine: match clock + user marks -> upcoming events + alerts.

No I/O, no UI, no wall clock. Fully unit-testable.

Rule kinds (all numbers come from rules.py):
  schedule    first, interval[, labels (cycled per occurrence), until]
  once        at                      one-shot fixed-time event
  after_kill  first, respawn (int | list escalating by kill index)
              pre-first-spawn countdown unless first <= 0 (already up at 0:00)
  window      first_window [lo, hi] = when the event STARTS (hidden); players see the
              announcement announce_lead later, so rows/alerts use the
              announcement window [lo+lead, hi+lead]. mark(rid, t) = "announced at t":
              exact event at t + open_delay; next announcement window
              t + [next_lo, next_hi]. Unmarked windows keep chaining
              (lo+next_lo, hi+next_hi) so the event is never dropped.
Every instance has a unique key so alerts fire exactly once.
"""
import math
from dataclasses import dataclass, field

from .failures import NullLog

CHAIN_WARN_AT = (30,)


@dataclass(frozen=True)
class Upcoming:
    rule_id: str
    label: str
    spawn_at: float          # match seconds (window: window start)
    remaining: float
    verified: bool
    key: str                 # unique instance id (for alert de-dup)
    warn_at: tuple = None    # None = policy default; () = only at 0
    silent: bool = False
    verb: str = "SPAWNED"
    until: float = None      # window end (window rules only)
    pinned: bool = False     # objectives always shown in the UI
    marked: bool = False     # instance exists because the PLAYER marked something
    raw: str = None          # camp id of a marked camp (its site, for the relevance model)

    def text_time(self, fmt, fmt_at=None):
        fmt_at = fmt_at or fmt
        if self.until is not None:
            if self.remaining > 0:
                return f"{fmt_at(self.spawn_at)}-{fmt_at(self.until)}"
            return f"now-{fmt_at(self.until)}"
        return fmt(self.remaining)


@dataclass(frozen=True)
class Alert:
    label: str
    threshold: int           # 0 = event now
    spawn_at: float
    verified: bool
    verb: str = "SPAWNED"
    rule_id: str = ""
    marked: bool = False

    def text(self):
        q = "" if self.verified else "?"
        return f"{self.label}{q} {self.verb}" if self.threshold == 0 else f"{self.label}{q} in {self.threshold}s"

    def speech(self):
        return f"{self.label} {self.verb.lower()}" if self.threshold == 0 else f"{self.label} in {self.threshold}"


def _respawn_for(rule, kill_index):
    r = rule["respawn"]
    if isinstance(r, (list, tuple)):
        return r[min(kill_index, len(r) - 1)]
    return r


@dataclass
class Engine:
    policy: dict
    log: object = field(default_factory=NullLog)
    marks: dict = field(default_factory=dict)      # rule_id -> [(time, name, raw_id), ...]
    _fired: set = field(default_factory=set)
    _last_now: float = None

    # ---- user input ---------------------------------------------------------
    def mark(self, rule_id, now, name=None, raw=None):
        if rule_id not in self.policy["rules"]:
            self.log.record("engine", "unknown_rule", rule_id=rule_id)
            return False
        self.marks.setdefault(rule_id, []).append((now, name, raw))
        return True

    mark_kill = mark   # backwards-compatible name

    def undo(self, rule_id):
        if self.marks.get(rule_id):
            self.marks[rule_id].pop()
            return True
        return False

    undo_kill = undo

    # ---- queries ------------------------------------------------------------
    def upcoming(self, now):
        out = []
        grace = self.policy["alert_grace_s"]
        for rid, rule in self.policy["rules"].items():
            if not rule.get("enabled", True):
                continue
            v = rule.get("verified", False)
            pinned = rule.get("pinned", False)

            def mk(label, t, key, verb=rule.get("verb", "SPAWNED"), warn=None, until=None, marked=False, raw=None):
                w = warn if warn is not None else rule.get("warn_at")
                return Upcoming(rid, label, t, t - now, v, key, None if w is None else tuple(w),
                                rule.get("silent", False), verb, until, pinned, marked, raw)

            kind = rule["kind"]
            if kind == "schedule":
                first, iv = rule["first"], rule["interval"]
                if "until" in rule and now > rule["until"] + grace:
                    continue
                labels = rule.get("labels") or [rule["label"]]
                n = 0 if now <= first else math.ceil((now - first) / iv)
                if n > 0 and now - (first + (n - 1) * iv) <= grace:   # just happened: let spawn alert fire
                    t0 = first + (n - 1) * iv
                    out.append(mk(labels[(n - 1) % len(labels)], t0, f"{rid}@{t0:.0f}"))
                t = first + n * iv
                out.append(mk(labels[n % len(labels)], t, f"{rid}@{t:.0f}"))
            elif kind == "once":
                t = rule["at"]
                if now <= t + grace:
                    out.append(mk(rule["label"], t, f"{rid}@once"))
            elif kind == "after_kill":
                ms = self.marks.get(rid, [])
                if not ms and rule["first"] > 0 and now <= rule["first"] + grace:
                    out.append(mk(rule["label"], rule["first"], f"{rid}@first"))
                for i, (k, name, raw) in enumerate(ms):
                    t = k + _respawn_for(rule, i)
                    label = f"{rule['label']} {name}" if name else rule["label"]
                    # key by mark time, not index: undo + re-mark must not reuse a fired key
                    if t >= now - grace:
                        out.append(mk(label, t, f"{rid}#{k:.2f}", marked=True, raw=raw))
                    for j, (clabel, delay, verb) in enumerate(rule.get("chain", ())):
                        if k + delay >= now - grace:
                            out.append(mk(clabel, k + delay, f"{rid}#{k:.2f}:c{j}", verb, CHAIN_WARN_AT))
            elif kind == "window":
                ms = self.marks.get(rid, [])
                nlo, nhi = rule["next_window"]
                if ms:
                    k = ms[-1][0]
                    t_open = k + rule["open_delay"]
                    if t_open >= now - grace:
                        out.append(mk(rule["label"], t_open, f"{rid}#{k:.2f}", rule.get("open_verb", "OPEN"),
                                      rule.get("open_warn_at", (10,)), marked=True))
                    lo, hi = k + nlo, k + nhi
                else:
                    lead = rule["announce_lead"]
                    lo, hi = rule["first_window"][0] + lead, rule["first_window"][1] + lead
                guess = False
                while now > hi:                        # missed/unmarked: keep projecting, wider
                    lo, hi, guess = lo + nlo, hi + nhi, True
                label = rule.get("window_label", rule["label"]) + ("~" if guess else "")
                # windows are rows only: a fake exact countdown would be worse than none
                out.append(Upcoming(rid, label, lo, lo - now, v and not guess, f"{rid}@win{lo:.0f}",
                                    (), True, "WINDOW", hi, pinned))
            else:
                self.log.record("engine", "unknown_kind", rule_id=rid, kind=kind)
        return sorted(out, key=lambda u: u.spawn_at)

    def tick(self, now):
        """Return alerts that became due since the last tick."""
        if self._last_now is not None and now < self._last_now - 2:
            self.log.record("engine", "clock_backwards", prev=self._last_now, now=now)
        self._last_now = now
        grace = self.policy["alert_grace_s"]
        alerts = []
        for u in self.upcoming(now):
            if u.silent:
                continue
            warn = self.policy["warn_at"] if u.warn_at is None else u.warn_at
            for th in sorted(set(warn) | {0}, reverse=True):
                fid = (u.key, th)
                if fid in self._fired:
                    continue
                # Only fire inside [th-grace, th]. A threshold skipped by a clock jump is
                # NOT recorded, so it can still fire if the clock is corrected back.
                if th - grace < u.remaining <= th:
                    self._fired.add(fid)
                    alerts.append(Alert(u.label, th, u.spawn_at, u.verified, u.verb, u.rule_id, u.marked))
        return alerts
