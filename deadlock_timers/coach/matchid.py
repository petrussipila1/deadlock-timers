"""Match id from the HUD ("MATCH: 100200784", bottom-right, above SERVER CPU). Read-only screen OCR.

The trailing digits sit under semi-transparent HUD icons, so single reads are unreliable (on the six
calibration screenshots Windows OCR read the full id once; the first 6 digits most of the time).
So reads are voted twice: full ids (consensus_k identical reads making >= consensus_frac of all reads)
and digit PREFIXES. A voted prefix with <= 3 missing digits is resolved post-match by
souls.find_match_by_prefix (a match-id range query filtered by your hero + team composition +
duration). A misread that still wins the vote is caught by souls.identify_player (hero/team/duration).

Parsing and voting are pure (unit-tested in WSL). Capture uses clock_ocr.capture (GDI BitBlt of only
the ROI) and clock_ocr.winocr (Windows OCR), imported lazily; never sends input to the game.
"""
import collections
import re

from .policy import COACH_POLICY

_FIX = str.maketrans({"O": "0", "o": "0", "D": "0", "Q": "0", "I": "1", "l": "1", "|": "1", "i": "1",
                      "T": "1", "t": "1",
                      "S": "5", "s": "5", "B": "8", "Z": "2", "z": "2", "G": "6", "g": "9"})
_RX = re.compile(r"[MK]A[TI17L]C[HN]\s*[:;.,]?\s*([0-9OoDQIl|iTtSsBZzGg ]{1,20})", re.I)
_RX_LABEL = re.compile(r"[MmKk][AaXx][TtIi17][CcO0][HhIl]", re.I)


def _digits(text):
    if not text:
        return None
    m = _RX.search(str(text))
    if not m:
        return None
    raw = m.group(1).strip().split("  ")[0]          # a wide gap ends the number
    d = re.match(r"\d+", raw.replace(" ", "").translate(_FIX))
    return d.group(0) if d else None


def parse_match_id(text, pol=COACH_POLICY):
    """OCR text -> int match id or None. Needs the 'MATCH' label (never grabs a random number) and the
    expected digit count (a read cut short by the HUD icons is a prefix, see parse_prefix)."""
    d = _digits(text)
    p = pol["matchid"]
    if d is None or not (p["min_digits"] <= len(d) <= p["max_digits"]) or len(d) != p["digits"]:
        return None
    return int(d)


def parse_prefix(text, pol=COACH_POLICY):
    """Leading digits of a partial read ('MATCH: 100200' -> '100200'), or None if too short."""
    d = _digits(text)
    p = pol["matchid"]
    if d is None or len(d) < p["min_prefix"] or len(d) > p["digits"]:
        return None
    return d


class MatchIdReader:
    """Feed OCR texts (or ids); .value is the voted id or None."""

    def __init__(self, pol=COACH_POLICY):
        self._pol, self.p = pol, pol["matchid"]
        self.votes = collections.Counter()
        self.prefixes = collections.Counter()
        self.reads = 0

    def feed_text(self, text):
        pre = parse_prefix(text, self._pol)
        if pre is not None:
            for n in range(self.p["min_prefix"], len(pre) + 1):
                self.prefixes[pre[:n]] += 1
        return self.feed(parse_match_id(text, self._pol))

    def feed(self, mid):
        self.reads += 1
        if mid is not None:
            self.votes[mid] += 1
        return self.value

    @property
    def prefix(self):
        """Longest digit prefix with consensus (>= consensus_k reads, >= consensus_frac of the reads
        that reached that length), or None. Shorter prefixes are implied by longer ones."""
        best = None
        for pre, n in self.prefixes.items():
            same_len = sum(c for q, c in self.prefixes.items() if len(q) == len(pre))
            if n >= self.p["consensus_k"] and n / same_len >= self.p["consensus_frac"]:
                if best is None or len(pre) > len(best):
                    best = pre
        return best

    @property
    def value(self):
        if not self.votes:
            return None
        (mid, n), = self.votes.most_common(1)
        tied = sum(1 for c in self.votes.values() if c == n) > 1
        valid = sum(self.votes.values())
        if n >= self.p["consensus_k"] and n / valid >= self.p["consensus_frac"] and not tied:
            return mid
        return None

    def reset(self):
        self.votes.clear()
        self.prefixes.clear()
        self.reads = 0


def roi(rect, pol=COACH_POLICY):
    """Game rect (l, t, w, h) -> pixel box of the match-id line (scaled by h/1080, right-anchored)."""
    l, t, w, h = rect
    sc = h / 1080.0
    x0, y0, x1, y1 = pol["matchid"]["roi_1080_from_br"]
    r, b = l + w, t + h
    return (round(r + x0 * sc), round(b + y0 * sc), round(r + x1 * sc), round(b + y1 * sc))


def variants(img, pol=COACH_POLICY):
    """OCR inputs, best first. Measured on the 6 calibration screenshots: the un-binarised inverted
    'text gray' read the most digits (full id once, 6+ digits 3 times); a binarised greyscale read
    helps on bright backgrounds."""
    from PIL import Image, ImageOps
    import numpy as np
    from ..clock_ocr.capture import text_gray
    up = pol["matchid"]["upscale"]
    g = text_gray(img).astype(float)
    inv = 255 - np.clip((g - g.min()) / max(1.0, g.max() - g.min()) * 255, 0, 255)
    a = Image.fromarray(inv.astype("uint8"))
    yield ImageOps.expand(a.resize((a.width * up, a.height * up), Image.LANCZOS), border=12, fill=255)
    L = np.asarray(img.convert("L")).astype(float)
    lo, hi = np.percentile(L, 50), np.percentile(L, 99.5)
    bw = Image.fromarray(((L < lo + 0.5 * (hi - lo)) * 255).astype("uint8"))
    yield ImageOps.expand(bw.resize((bw.width * up, bw.height * up), Image.LANCZOS), border=12, fill=255)


def read_once(ocr, reader=None, grab=None, rect=None, pol=COACH_POLICY):
    """One screen read (Windows): every OCR variant is fed to `reader` (MatchIdReader).
    ocr: clock_ocr.winocr.WinOcr. -> list of OCR texts. Read-only: GDI BitBlt of the ROI only."""
    from ..clock_ocr import capture
    if rect is None:
        rect = capture.game_rect() or ((0, 0) + capture.screen_size())
    img = (grab or capture.grab)(roi(rect, pol))
    texts = []
    for v in variants(img, pol):
        r = ocr.recognize(v)
        t = (r or {}).get("text") or ""
        texts.append(t)
        if reader is not None and _RX_LABEL.search(t):
            reader.feed_text(t)
    return texts
