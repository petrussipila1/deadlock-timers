"""OcrClock: ManualClock-compatible clock source fed by HUD OCR.

Background thread at ~hz: timestamp -> grab -> (templates | Windows OCR) ->
ClockFusion.observe. read()/start()/set()/nudge() are thread-safe and never
block on OCR. The thread never dies: every exception becomes a log row and
a backoff.
"""
import threading
import time

from . import capture
from .fusion import ClockFusion, FUSION_POLICY
from .parse import parse_clock_text

SOURCE_POLICY = {
    "version": "source-2",
    "audit_every": 10,          # every Nth template read is cross-checked by OCR
    "learn_min_fixes": 6,       # don't label templates until the lock has settled
                                # AND has been validated by a minute rollover
    "learn_frac_margin": 0.3,   # ...and only when prediction is >=0.3 s from a boundary
    "region_refresh_s": 5.0,    # re-find the game window (moved / resolution change)
    "mode_hint_frames": 3,      # consecutive red-pill frames -> unsupported (Street Brawl)
    "save_every_s": 30.0,
    "error_backoff_s": (0.5, 1, 2, 5, 10),
    # Windows OCR attempts, in order, until one parses (bench: 97% exact,
    # 1.07 calls/read). gray = contrast-stretched; bin = Otsu-like binarized.
    "ocr_chain": (("gray", {}), ("bin", {"pad_px": 64, "target_cap_px": 45}),
                  ("gray", {"pad_px": 32, "target_cap_px": 45})),
}


def ocr_read(ocr, crop, mask=None, chain=SOURCE_POLICY["ocr_chain"]):
    """crop -> (seconds|None, raw texts). Localizes once, tries the chain."""
    loc = capture.locate(crop, mask=mask)
    texts = []
    for mode, over in chain:
        pol = dict(capture.CAPTURE_POLICY, **over)
        r = ocr.recognize(capture.preprocess(crop, policy=pol, mode=mode, loc=loc))
        if r is None:
            return None, texts            # worker down: don't hammer it
        texts.append(r.get("text", ""))
        m = parse_clock_text(texts[-1])
        if m is not None:
            return m, texts
    return None, texts


def _default_log():
    try:
        from ..failures import FailureLog
        return FailureLog()
    except Exception:
        from ..failures import NullLog
        return NullLog()


class OcrClock:
    def __init__(self, log=None, region=None, hz=2.0, wall=time.monotonic,
                 grabber=None, ocr=None, templates="default", autostart=True,
                 policy=SOURCE_POLICY, fusion_policy=FUSION_POLICY):
        self.log = log if log is not None else _default_log()
        self.p, self.hz, self.wall = policy, float(hz), wall
        self.region = region
        self.fusion = ClockFusion(fusion_policy, self.log, wall=wall)
        self._lock = threading.Lock()
        self._grab = grabber            # callable() -> PIL crop; default: screen
        self._ocr = ocr                 # object with recognize(img) -> dict|None
        self._tpl = templates           # DigitTemplates | None | "default"
        self.stats = {"tpl_reads": 0, "tpl_rejected": 0, "ocr_reads": 0, "ocr_none": 0,
                      "audits": 0, "audit_mismatch": 0, "errors": 0, "learned": 0,
                      "last_ms": None, "last_method": None, "region": None}
        self._force_ocr = False
        self._n = 0
        self._epoch, self._resync_epoch = 0, 0
        self._red, self._not_red = 0, 0
        self._last_save = wall()
        self._stop = threading.Event()
        self.thread = None
        if autostart:
            self.thread = threading.Thread(target=self._run, daemon=True, name="ocr-clock")
            self.thread.start()

    # ---- ManualClock interface -------------------------------------------
    def start(self):
        with self._lock:
            self.fusion.start()

    def set(self, match_s):
        with self._lock:
            self.fusion.set(match_s)

    def nudge(self, ds):
        with self._lock:
            self.fusion.nudge(ds)

    def read(self):
        with self._lock:
            return self.fusion.read()

    def status(self):
        with self._lock:
            st = self.fusion.status()
        st.update({k: v for k, v in self.stats.items()})
        tpl = self._tpl if not isinstance(self._tpl, str) else None
        st["templates_ready"] = bool(tpl and self._key and tpl.ready(self._key))
        st["templates_seen"] = tpl.coverage(self._key) if tpl and self._key else None
        st["templates_pending"] = len(tpl.pending) if tpl else 0
        return st

    def stop(self):
        self._stop.set()
        if self._tpl is not None and not isinstance(self._tpl, str):
            self._tpl.save()
        if self._ocr is not None and hasattr(self._ocr, "close"):
            self._ocr.close()

    # ---- worker ----------------------------------------------------------------
    _key = None

    _box, _box_t = None, None

    def _screen_grab(self):
        now = time.monotonic()
        if self._box is None or (self.region is None and
                                 now - self._box_t >= self.p["region_refresh_s"]):
            box = capture.resolve_region(self.region)
            if box != self._box:
                self.log.record("clock_ocr", "region", box=list(box))
                if not capture.onscreen(box):
                    self.log.record("clock_ocr", "capture_offscreen", box=list(box),
                                    desktop=list(capture.virtual_screen()))
            self._box, self._box_t = box, now
            self.stats["region"] = box
        return capture.grab(self._box)

    def _lazy_init(self):
        if self._grab is None:
            self._grab = self._screen_grab
        if self._ocr is None:
            from .winocr import WinOcr
            self._ocr = WinOcr(log=self.log)
        if self._tpl == "default":
            from .templates import DigitTemplates
            self._tpl = DigitTemplates(log=self.log)

    def _run(self):
        period, fails = 1.0 / max(self.hz, 0.1), 0
        while not self._stop.is_set():
            t0 = time.monotonic()
            try:
                self._lazy_init()
                self.step()
                fails = 0
                delay = period - (time.monotonic() - t0)
            except Exception as e:
                b = self.p["error_backoff_s"]
                delay = b[min(fails, len(b) - 1)]
                fails += 1
                self.stats["errors"] += 1
                try:
                    self.log.record("clock_ocr", "loop_error", err=repr(e)[:300], fails=fails)
                except Exception:
                    pass
            self._stop.wait(max(0.0, delay))

    def step(self):
        """One capture -> read -> fuse cycle. Public so tests/bench can drive it."""
        t = self.wall()                        # timestamp BEFORE the grab
        crop = self._grab()
        self._key = f"{crop.width}x{crop.height}"
        t1 = time.perf_counter()
        mask = capture.ink_mask(crop)
        m, method = None, None
        if not capture.has_text(mask):
            method = "blank"
        else:
            self._n += 1
            tpl = self._tpl if not isinstance(self._tpl, str) else None
            if tpl is not None and not self._force_ocr:
                m, _conf = tpl.classify(crop, mask=mask)
                if m is not None:
                    method = "tpl"
                    if self._n % self.p["audit_every"] == 0:
                        self._audit(crop, m, mask)
            if m is None:
                m, method = self._ocr_read(crop, mask), "ocr"
        self.stats["last_ms"] = round((time.perf_counter() - t1) * 1000, 2)
        self.stats["last_method"] = method
        hint = capture.unsupported_hint(crop, mask) if method in ("tpl", "ocr") else None
        with self._lock:
            self._mode_hint(hint, method)
            pred = self.fusion.predict(t)
            verdict = self.fusion.observe(m, t)
            st = self.fusion.status()
            epoch, repoch = self.fusion.epoch, self.fusion.resync_epoch
        self._trust(epoch, repoch)
        if method == "tpl":
            self.stats["tpl_reads"] += 1
            if verdict == "reject":
                self.stats["tpl_rejected"] += 1
                self._force_ocr = True         # next frame: let OCR decide
        else:
            self._force_ocr = False
        if method == "ocr" and verdict == "fix" and self._tpl and not isinstance(self._tpl, str):
            self._maybe_learn(crop, m, pred, st, mask)
        return m, method, verdict

    def _mode_hint(self, hint, method):
        """Street Brawl red pill: sustained -> fusion 'unsupported'; sustained
        normal pill -> clear. (Caller holds self._lock.)"""
        if hint:
            self._red, self._not_red = self._red + 1, 0
            if self._red == self.p["mode_hint_frames"]:
                self.fusion.mark_unsupported(hint)
        elif method in ("tpl", "ocr"):
            self._not_red, self._red = self._not_red + 1, 0
            if self._not_red == self.p["mode_hint_frames"]:
                self.fusion.mark_unsupported(None)

    def _trust(self, epoch, repoch):
        """Templates: commit staged samples at each minute rollover the lock
        confirms; throw them away when the lock resyncs."""
        tpl = self._tpl if not isinstance(self._tpl, str) else None
        if tpl is None:
            return
        if repoch != self._resync_epoch:
            self._resync_epoch, self._epoch = repoch, epoch
            tpl.discard("resync")
        elif epoch != self._epoch:
            self._epoch = epoch
            self.stats["learned"] += tpl.commit()

    def _ocr_read(self, crop, mask=None):
        m, _texts = ocr_read(self._ocr, crop, mask, self.p["ocr_chain"])
        self.stats["ocr_reads"] += 1
        if m is None:
            self.stats["ocr_none"] += 1
        return m

    def _audit(self, crop, m_tpl, mask=None):
        self.stats["audits"] += 1
        m_ocr = self._ocr_read(crop, mask)
        if m_ocr is not None and m_ocr != m_tpl:
            self.stats["audit_mismatch"] += 1
            self.log.record("clock_ocr", "template_audit_mismatch", tpl=m_tpl, ocr=m_ocr)
            self._tpl.discard("audit_mismatch")

    def _maybe_learn(self, crop, m, pred, st, mask):
        # stage labels only when the lock is rollover-validated and settled, OCR
        # and prediction agree on the second, and we're >= margin from a boundary
        if pred is None or st["fixes"] < self.p["learn_min_fixes"] or \
                st["state"] != "locked" or not st["validated"]:
            return
        frac, mg = pred - int(pred), self.p["learn_frac_margin"]
        if int(pred) != m or not (mg <= frac <= 1 - mg):
            return
        self._tpl.learn(crop, m, mask=mask)
        if self.wall() - self._last_save >= self.p["save_every_s"]:
            self._tpl.save()
            self._last_save = self.wall()
