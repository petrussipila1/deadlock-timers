"""Pure fusion of noisy OCR clock reads + a local wall clock. No Windows imports.

Model: match_s = wall + offset while running; frozen while paused.
The HUD shows whole seconds (floor), so a read m at wall t only says the
true offset is in [m - t, m + 1 - t). Each accepted fix projects the offset
into that interval (minimal nudge, capped): sub-second accuracy at 2 Hz.

States: manual | searching | locked | paused (frozen >= pause_after_s)
        | lost (no fix >= lost_after_s: dead-reckons; after
          lost_return_none_after_s without ANY clock text, read() -> None,
          e.g. the match ended) | unsupported (countdown clock / Street Brawl:
          read() -> None).

Evidence rule (lock AND resync): a *track* of reads that agree with each other
must show >= min_distinct DISTINCT displayed seconds spanning >= min_span_s.
At 2 Hz two frames of the same second are one observation (OCR is
deterministic on identical pixels), so counting frames proves nothing.

Minutes-digit misreads (real HUD: '5:27' -> '6:27' on every frame) make a
track that is off by ~k*60 s (k*600 s) with matching seconds. Such a
candidate replaces the lock only if
  (a) the candidate itself rolled over a minute (a misread can't: '6:59'
      is followed by a correct '6:00'), or
  (b) the lock is NOT validated (never rolled over a minute itself), got no
      fix while the candidate grew, and the candidate shows
      suspect_min_distinct distinct seconds over suspect_span_s.
A rollover-validated lock is protected from (b): only (a) beats it.
A small reading (< new_match_max_s) while the prediction is large or the
clock is lost is a NEW MATCH and needs only the normal evidence rule.
Manual set/start/nudge wins immediately; OCR overrides it only with
manual_resync_reads frames of evidence (status()['override_pending']).
"""
import time
from collections import deque

FUSION_POLICY = {
    "version": "fusion-3",
    "min_distinct": 2,            # distinct displayed seconds to lock / resync
    "min_span_s": 1.5,            # ...spanning at least this much wall time
    "manual_resync_reads": 6,     # frames of evidence to override a manual set
    "suspect_jump_units_s": (60, 600),
    "suspect_min_distinct": 4,    # rule (b) above
    "suspect_span_s": 4.0,
    "new_match_max_s": 120,       # reading below this...
    "new_match_min_pred_s": 300,  # ...while we predict above this = new match
    "agree_tol_s": 0.75,          # slack beyond the 1 s display quantization
    "max_step_s": 0.5,            # max offset nudge per accepted fix
    "pause_after_s": 3.0,
    "lost_after_s": 10.0,
    "lost_return_none_after_s": 45.0,
    "countdown_min_distinct": 4,  # strictly decreasing seconds -> unsupported
    "max_back_hold_s": 1.0,       # read() holds instead of stepping back by < this
}


class ClockFusion:
    def __init__(self, policy=FUSION_POLICY, log=None, wall=time.monotonic):
        self.p, self.wall, self.log = policy, wall, log
        self._offset = self._frozen = self._hold = self._cand = None
        self._state = "searching"
        self._manual = False
        self._unsupported = None          # reason string while unsupported
        self._last_fix_t = self._last_text_t = None
        self._last_m = self._last_m_since = self._last_out = None
        self._lock_rolled = set()         # units (60/600) the lock has rolled over
        self._recent = deque(maxlen=12)   # (m, t) of recent non-None reads
        self.rejected_count = 0
        self.offset_err_s = None
        self.epoch = 0                    # +1 at every minute rollover seen by the lock
        self.resync_epoch = 0             # +1 at every resync (distrust recent learning)
        self.counts = {"reads": 0, "none": 0, "fixes": 0, "resyncs": 0}

    # ---- logging / state -------------------------------------------------
    def _rec(self, kind, **kw):
        if self.log is not None:
            try:
                self.log.record("clock_ocr", kind, **kw)
            except Exception:
                pass

    def _set_state(self, new, **kw):
        if new != self._state:
            self._rec("state", old=self._state, new=new, **kw)
            self._state = new

    def _tick(self, now):
        if self._state in ("locked", "paused") and self._last_fix_t is not None \
                and now - self._last_fix_t >= self.p["lost_after_s"]:
            self._set_state("lost", fix_age_s=round(now - self._last_fix_t, 2))
            self._hold = None
        if self._state == "lost" and self._offset is not None and \
                now - (self._last_text_t or self._last_fix_t) >= self.p["lost_return_none_after_s"]:
            self._rec("lost_expired", no_text_s=round(now - (self._last_text_t or 0), 1))
            self._offset = self._frozen = self._cand = None   # match over: stop guessing

    # ---- manual overrides (same semantics as clock.ManualClock) ----------
    def _manual_lock(self, offset, why):
        now = self.wall()
        self._offset, self._frozen, self._cand, self._hold = offset, None, None, None
        self._manual, self._unsupported, self._lock_rolled = True, None, set()
        self._last_m = self._last_m_since = self._last_out = None
        self._last_fix_t = now
        self._rec("manual", why=why, match_s=round(now + offset, 2))
        self._set_state("manual", why=why)

    def start(self):
        self._manual_lock(-self.wall(), "start")

    def set(self, match_s):
        self._manual_lock(match_s - self.wall(), "set")

    def nudge(self, ds):
        cur = self.read()
        if cur is not None:
            self._manual_lock(cur + ds - self.wall(), "nudge")

    def mark_unsupported(self, why):
        """External mode hint (e.g. red Street Brawl pill). None clears it."""
        if why and self._unsupported is None:
            self._enter_unsupported(why)
        elif not why and self._unsupported and self._unsupported != "countdown":
            self._unsupported = None
            self._set_state("searching", why="mode_hint_cleared")

    def _enter_unsupported(self, why):
        self._unsupported = why
        self._offset = self._frozen = self._cand = self._hold = None
        self._manual = False
        self._rec("unsupported_mode", why=why)
        self._set_state("unsupported", why=why)

    # ---- output ------------------------------------------------------------
    def read(self):
        now = self.wall()
        self._tick(now)
        if self._offset is None:
            return None
        out = self._frozen if self._frozen is not None else now + self._offset
        if self._hold is not None and self._frozen is None:
            out = min(out, self._hold)
        lo = self._last_out
        if lo is not None and lo - self.p["max_back_hold_s"] < out < lo and self._frozen is None:
            out = lo      # tiny backward correction: hold instead of stepping back
        self._last_out = out
        return out

    def predict(self, t):
        if self._offset is None:
            return None
        return self._frozen if self._frozen is not None else t + self._offset

    def status(self):
        now = self.wall()
        self._tick(now)
        age = None if self._last_fix_t is None else round(now - self._last_fix_t, 2)
        return {"state": self._state, "last_fix_age_s": age,
                "rejected_count": self.rejected_count,
                "offset_err_s": None if self.offset_err_s is None else round(self.offset_err_s, 3),
                "validated": 60 in self._lock_rolled,
                "override_pending": bool(self._manual and self._cand is not None),
                "unsupported": self._unsupported,
                "policy": self.p["version"], **self.counts}

    # ---- evidence tracks -------------------------------------------------------
    def _agrees(self, pred, m):
        tol = self.p["agree_tol_s"]           # display shows floor(true): true in [m, m+1)
        return m - tol <= pred < m + 1 + tol

    def _candidate(self, m, t):
        """Extend the pending track if this read agrees with it, else restart it."""
        lo, hi, c, tol = m - t, m + 1 - t, self._cand, self.p["agree_tol_s"]
        if c is not None and lo < c["hi"] + tol and hi > c["lo"] - tol and m >= c["m"]:
            nlo, nhi = max(lo, c["lo"]), min(hi, c["hi"])
            if nlo >= nhi:
                nlo, nhi = lo, hi
            for u in self.p["suspect_jump_units_s"]:
                if m // u != c["m"] // u:
                    c["rolled"].add(u)
            c.update(lo=nlo, hi=nhi, n=c["n"] + 1, m=m, t=t)
            c["ms"].add(m)
        else:
            self._cand = c = {"lo": lo, "hi": hi, "n": 1, "m": m, "t0": t, "t": t,
                              "ms": {m}, "rolled": set()}
        return c

    def _established(self, c, distinct=None, span=None):
        return len(c["ms"]) >= (distinct or self.p["min_distinct"]) and \
            c["t"] - c["t0"] >= (span or self.p["min_span_s"])

    def _suspect_unit(self, pred, m):
        d = m + 0.5 - pred
        for u in self.p["suspect_jump_units_s"]:
            k = round(d / u)
            if k != 0 and abs(d - k * u) <= 1.0 + self.p["agree_tol_s"]:
                return u
        return None

    def _countdown(self):
        """Strictly decreasing distinct values at ~-1 s/s = round timer."""
        vals = []
        for m, t in self._recent:
            if not vals or m != vals[-1][0]:
                vals.append((m, t))
        k = self.p["countdown_min_distinct"]
        if len(vals) < k:
            return False
        tail = vals[-k:]
        dec = all(b[0] < a[0] for a, b in zip(tail, tail[1:]))
        drop, el = tail[0][0] - tail[-1][0], tail[-1][1] - tail[0][1]
        return dec and abs(drop - el) <= 2.0

    def _lock(self, c, m, t, kind):
        old = self._offset
        self._offset = (c["lo"] + c["hi"]) / 2
        self._frozen = self._hold = self._cand = self._last_out = None
        self._manual, self._unsupported = False, None
        self._lock_rolled = set(c["rolled"])
        if 60 in self._lock_rolled:
            self.epoch += 1
        self._last_fix_t, self._last_m, self._last_m_since = t, m, t
        if kind == "resync":
            self.counts["resyncs"] += 1
            self.resync_epoch += 1
            self._rec("resync", m=m, jump_s=None if old is None else round(self._offset - old, 3))
        self._set_state("locked", via=kind)

    # ---- input ---------------------------------------------------------------
    def observe(self, m, t):
        """Feed one read (match seconds or None) captured at wall time t.
        -> none|pending|lock|fix|frozen|reject|resync|unsupported"""
        self.counts["reads"] += 1
        if m is None:
            self.counts["none"] += 1
            self._tick(t)
            return "none"
        self._last_text_t = t
        self._recent.append((m, t))
        if self._countdown() and self._unsupported is None and self._state != "manual":
            self._enter_unsupported("countdown")
            return "unsupported"
        if self._offset is None:                     # searching / lost-expired / unsupported
            c = self._candidate(m, t)
            if self._established(c):
                self._lock(c, m, t, "lock")
                return "lock"
            return "unsupported" if self._unsupported else "pending"

        pred = self.predict(t)
        if self._frozen is not None and m == self._last_m:
            self._last_fix_t = t                     # still paused, still seeing the clock
            if self._state == "lost":
                self._set_state("paused")
            return "frozen"
        if self._frozen is None and m == self._last_m and \
                t - self._last_m_since > 1.0 + 0.5 * self.p["agree_tol_s"]:
            # same value for longer than a second: freezing? never nudge on these
            self._hold = m + 0.99
            if t - self._last_m_since >= self.p["pause_after_s"]:
                self._frozen = min(max(self._last_m_since + self._offset, m), m + 0.99)
                self._last_fix_t = t
                self._set_state("paused", m=m)
            return "frozen"
        if self._frozen is None and self._agrees(pred, m):
            self._fix(m, t, pred)
            return "fix"
        return self._reject(m, t, pred)

    def _reject(self, m, t, pred):
        self.rejected_count += 1
        c = self._candidate(m, t)
        ok = self._established(c)
        if self._manual:
            ok = ok and c["n"] >= self.p["manual_resync_reads"]
        u = self._suspect_unit(pred, m)
        new_match = m < self.p["new_match_max_s"] and \
            (pred > self.p["new_match_min_pred_s"] or self._state == "lost")
        if ok and u and not new_match and u not in c["rolled"]:
            ok = (u not in self._lock_rolled and self._last_fix_t < c["t0"] and
                  self._established(c, self.p["suspect_min_distinct"], self.p["suspect_span_s"]))
        self._rec("reject", m=m, pred=round(pred, 2), state=self._state, cand_n=c["n"],
                  distinct=len(c["ms"]), suspect=u)
        if ok:
            self._lock(c, m, t, "resync")
            return "resync"
        return "reject"

    def _fix(self, m, t, pred):
        self.offset_err_s = pred - (m + 0.5)
        lo, hi = m - t, m + 1 - t
        target = min(max(self._offset, lo + 0.05), hi - 0.05)
        step = max(-self.p["max_step_s"], min(self.p["max_step_s"], target - self._offset))
        self._offset += step
        self._cand, self._manual, self._hold = None, False, None
        if m != self._last_m:
            if self._last_m is not None and m > self._last_m:
                for u in self.p["suspect_jump_units_s"]:
                    if m // u != self._last_m // u:
                        if u == 60:               # every minute rollover = trusted checkpoint
                            self.epoch += 1
                        if u not in self._lock_rolled:
                            self._lock_rolled.add(u)
                            self._rec("validated", m=m, unit=u)
            self._last_m, self._last_m_since = m, t
        self._last_fix_t = t
        self.counts["fixes"] += 1
        self._set_state("locked")
