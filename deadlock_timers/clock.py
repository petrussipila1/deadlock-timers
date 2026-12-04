"""Match-clock sources. Registry pattern: a new source = one class + one entry.

Every source returns match seconds (float) or None if it can't tell right now.
"""
import time


class ManualClock:
    """Local counter you sync by hand. Fallback + the dev/test source.

    start()  -> match clock = 0 now     nudge(+/-s) -> fix drift
    set(s)   -> match clock = s now
    """
    def __init__(self, wall=time.monotonic):
        self.wall = wall
        self._base = None   # wall time at match 0:00

    def start(self):
        self._base = self.wall()

    def set(self, match_s):
        self._base = self.wall() - match_s

    def nudge(self, ds):
        if self._base is not None:
            self._base -= ds

    def read(self):
        return None if self._base is None else self.wall() - self._base


def _ocr_clock(log=None, **kw):
    from .clock_ocr import OcrClock     # lazy: pillow/numpy, Windows at runtime
    return OcrClock(log=log, **kw)


CLOCK_SOURCES = {
    "manual": lambda log=None, **kw: ManualClock(),
    "ocr": _ocr_clock,
}
