"""Coach mode, app side: the match lifecycle around coach/ (Recorder -> finish_match -> History).

SILENT in-match (DESIGN.md attention budget): no toasts, no sounds, no card lines. It only
records ~1 Hz samples from the UI tick, votes the match id from the HUD every ~10 s (background,
read-only OCR), and at match end (new match / clock lost > 240 s after a match / quit / coach off)
builds the review OFF the UI thread and saves it to History. The control center's Review page
reads `public()`.

Every failure is recorded as data (log rows + self.problems); nothing here can raise into a tick.
"""
import collections
import json
import threading
import time

from . import coach as C
from .failures import NullLog

COACH_LIVE_POLICY = {
    "version": "2026-11-29a",
    "observe_every_s": 1.0,       # Recorder sample cadence (coach docs: ~1 Hz)
    "matchid_every_s": 10.0,      # HUD match-id OCR cadence (coach docs: every ~10 s)
    "lost_end_s": 240.0,          # clock lost this long = match over. Long, so an Esc-menu / alt-tab mid-match
                                  # never splits the review (new_match / quit still end it at once)
    "min_samples": 120,           # shorter traces (2 min) are not worth a review: discarded, logged
    "history_n": 15,              # past matches listed on the Review page
    "history_refresh_s": 30.0,    # re-read the history folder at most this often (UI thread)
}


def windows_match_id_reader(log=None):
    """-> (read(reader), close()) for the HUD match id: Windows OCR of a tiny ROI, only while
    Deadlock is the foreground window. Never sends input; never reads memory."""
    st = {"ocr": None}

    def read(reader):
        from . import gamewin
        from .coach.matchid import read_once
        if not gamewin.game_is_foreground():
            return
        if st["ocr"] is None:
            from .clock_ocr.winocr import WinOcr
            st["ocr"] = WinOcr(log=log)
        read_once(st["ocr"], reader)

    def close():
        if st["ocr"] is not None:
            try:
                st["ocr"].close()
            except Exception:
                pass
            st["ocr"] = None
    return read, close


class CoachSession:
    def __init__(self, gamedata, log=None, api=None, history=None, use_match_record=True, read_match_id=None,
                 close_reader=None, wall=time.monotonic, pol=COACH_LIVE_POLICY, coach_pol=None, run=None):
        """api: intel.Api (target curve + match record; None = offline). read_match_id(reader): one OCR
        read feeding a MatchIdReader (None = no match id). run(fn, daemon): thread starter (tests run inline)."""
        self.gd, self.log, self.api = gamedata, log or NullLog(), api
        self.history = history if history is not None else C.History()
        self.coach_pol = dict(coach_pol or C.COACH_POLICY, enabled=True, use_match_record=bool(use_match_record))
        self.read_match_id, self.close_reader = read_match_id, close_reader
        self.wall, self.pol = wall, pol
        self._run = run or self._thread
        self._lock = threading.Lock()
        self.rec = None
        self.reader = None
        self._last_obs = -1e18
        self._last_mid = -1e18
        self._mid_busy = False
        self._lost_since = None
        self.finishing = 0
        self.latest = None             # dict: MatchReview.to_dict() + reason
        self.problems = collections.Counter()
        self._hist, self._hist_at = None, -1e18
        self._allies, self._enemies = (), ()     # detected hero names (finish_match id-prefix search)

    # ------------------------------------------------------------------ config
    def set_use_match_record(self, on):
        self.coach_pol["use_match_record"] = bool(on)

    @staticmethod
    def _thread(fn, daemon=True):
        threading.Thread(target=fn, daemon=daemon, name="coach").start()

    # ------------------------------------------------------------------ in-match (UI thread)
    def tick(self, app, now, state=None):
        """Called from App.view() every UI tick. Cheap unless a sample is due (1 Hz)."""
        try:
            w = self.wall()
            if now is None or state == "lost":
                if self.rec is not None and self.rec.samples:
                    if self._lost_since is None:
                        self._lost_since = w
                    elif w - self._lost_since > self.pol["lost_end_s"]:
                        self.match_ended("clock lost")
                return
            self._lost_since = None
            if self.rec is None:
                self.rec = C.Recorder(self.gd, pol=self.coach_pol, log=self.log)
                self.reader = C.MatchIdReader(self.coach_pol)
                self.log.record("coach", "recording", at=now)
            if w - self._last_obs >= self.pol["observe_every_s"]:
                self._last_obs = w
                det = app._det or {}
                self._allies = tuple(det.get("allies") or self._allies)
                self._enemies = tuple(det.get("enemies") or self._enemies)
                self.rec.observe(self.sample(app, now))
            if self.read_match_id is not None and not self._mid_busy and \
                    w - self._last_mid >= self.pol["matchid_every_s"]:
                self._last_mid = w
                self._mid_busy = True
                reader = self.reader

                def read():
                    try:
                        self.read_match_id(reader)
                    except Exception as e:
                        self.problems["matchid_read"] += 1
                        self.log.record("coach", "matchid_read_failed", error=repr(e)[:200])
                    finally:
                        self._mid_busy = False
                self._run(read, True)
        except Exception as e:                       # the overlay must never die for the coach
            self.problems["tick"] += 1
            self.log.record("coach", "tick_failed", error=repr(e)[:300])

    @staticmethod
    def sample(app, now):
        """The fields coach.Recorder.observe documents; unknown = None, never guessed."""
        det = app._det or {}
        setup = app.setup
        marker = det.get("marker") or {}
        tr = app.tracker
        stops = None
        if tr is not None:
            stops = [{"id": s.id, "x": s.x, "y": s.y, "value": s.value, "available": tr.available(s, now)}
                     for s in tr.plan.stops]
        team = det.get("team") if det.get("team") in (0, 1) else (setup.team if setup else None)
        return {"match_time": float(now), "hero": det.get("my_hero") or (setup.hero if setup else None),
                "team": team, "lane": det.get("lane") or (setup.lane if setup else None),
                "pos": marker.get("world"), "souls": det.get("my_souls"), "items": det.get("my_items"),
                "plan": app.build_plan, "upcoming": app.engine.upcoming(now),
                "marks": {k: list(v) for k, v in app.engine.marks.items()}, "route_stops": stops,
                "move": getattr(app, "last_move", "") or None}

    # ------------------------------------------------------------------ match end
    def match_ended(self, reason, daemon=True):
        """Close the current match: review + save in the background. Never blocks the UI thread."""
        rec, reader = self.rec, self.reader
        allies, enemies = self._allies, self._enemies
        self._allies, self._enemies = (), ()
        self.rec, self.reader, self._lost_since = None, None, None
        self._last_obs = self._last_mid = -1e18
        if rec is None:
            return False
        if len(rec.samples) < self.pol["min_samples"]:
            self.log.record("coach", "match_too_short", reason=reason, samples=len(rec.samples))
            return False
        mid = reader.value if reader else None
        prefix = reader.prefix if reader and mid is None else None
        with self._lock:
            self.finishing += 1

        def run():
            try:
                if rec.target is None and self.api is not None and rec.hero:
                    hid = {h["name"].lower(): h["id"] for h in self.gd.get("heroes", [])}.get(str(rec.hero).lower())
                    if hid is not None:
                        try:                         # post-match: the hero's soul curve (cached by intel.Api)
                            rec.set_target(C.fetch_target_curve(self.api, hid, self.coach_pol))
                        except Exception as e:
                            self.log.record("coach", "target_curve_failed", error=repr(e)[:200])
                review, why = C.finish_match(rec, self.api, match_id=mid, history=self.history, pol=self.coach_pol,
                                             prefix=prefix, allies=allies, enemies=enemies)
                d = json.loads(json.dumps(review.to_dict(), default=str))     # plain JSON for the control center
                d["record_reason"], d["ended_by"] = why, reason
                with self._lock:
                    self.latest = d
                    self._hist_at = -1e18            # re-read history on the next snapshot
                self.log.record("coach", "review_saved", reason=reason, samples=len(rec.samples), match_id=mid,
                                record=why)
            except Exception as e:
                self.problems["finish"] += 1
                self.log.record("coach", "finish_failed", error=repr(e)[:300])
            finally:
                with self._lock:
                    self.finishing -= 1
        self._run(run, daemon)
        return True

    def stop(self, finish=False, reason="quit"):
        """Coach off (discard the running match) or quit (finish it, non-daemon so it gets saved)."""
        if finish:
            self.match_ended(reason, daemon=False)
        else:
            self.rec, self.reader = None, None
        if self.close_reader is not None:
            try:
                self.close_reader()
            except Exception:
                pass

    # ------------------------------------------------------------------ control center
    def public(self):
        w = self.wall()
        if w - self._hist_at >= self.pol["history_refresh_s"]:
            self._hist_at = w
            self._hist = history_public(self.history, self.pol["history_n"])
        with self._lock:
            latest, finishing = self.latest, self.finishing
        h = self._hist or {}
        if latest is None and h.get("latest"):
            latest = h["latest"]
        return {"enabled": True, "recording": self.rec is not None,
                "samples": len(self.rec.samples) if self.rec is not None else 0,
                "finishing": finishing > 0, "latest": latest, "past": h.get("past", []),
                "trends": h.get("trends", []), "use_match_record": self.coach_pol["use_match_record"]}


def history_public(history, n=15):
    """Past matches (newest first, compact), the newest full review, and the trends summary."""
    try:
        recent = history.recent(n)
        past = [{"saved_at": d.get("saved_at"), "hero": d.get("hero"), "match_id": d.get("match_id"),
                 "match_time": d.get("match_time_text"), "partial": d.get("partial"), "scores": d.get("scores"),
                 "top": [f.get("title") for f in (d.get("top3") or [])[:1]]} for d in recent]
        return {"past": past, "latest": recent[0] if recent else None, "trends": history.summary()}
    except Exception as e:
        return {"past": [], "latest": None, "trends": [f"history unreadable ({type(e).__name__})"]}
