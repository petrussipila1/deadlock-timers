"""Self-calibrating digit templates: the fast path (pure numpy, ~1 ms).

learn(crop, true_s): segment the clock glyphs and stage each digit as a
template labelled from the KNOWN time (a confirmed lock); commit() at a
trusted checkpoint makes them usable. After every digit
0-9 has >= min_per_digit samples, classify(crop) reads new crops by
normalized correlation. Low confidence -> None, caller falls back to OCR.
Persisted per capture-region size (the HUD font size depends on it).
"""
import os
import tempfile
from pathlib import Path

import numpy as np
from PIL import Image

from .capture import clock_glyphs, ink_mask
from .parse import fmt_clock, parse_token

TEMPLATE_POLICY = {
    "version": "templates-2",
    "size": 24,               # glyph canvas side after normalization
    "min_per_digit": 3,
    "max_per_digit": 8,
    "dedupe_ncc": 0.97,       # don't store near-duplicates
    "accept_ncc": 0.80,       # every glyph's best score must reach this
    "accept_margin": 0.08,    # ...and beat the best other label by this
    "max_pending": 2000,      # staged samples awaiting a trusted checkpoint
}


def default_path():
    base = Path(os.environ.get("LOCALAPPDATA", tempfile.gettempdir())) / "deadlock-timers"
    return base / "digit_templates.npz"


def segment(mask, policy=TEMPLATE_POLICY):
    """Bool ink mask -> [('d', glyph) | (':', None), ...] for the clock token
    (located by capture.clock_glyphs), or None."""
    found = clock_glyphs(mask)
    if found is None:
        return None
    a, b, cl = found
    lh = b - a
    return [(k, None if k == ":" else _norm(mask[a:b, c0:c1], lh, policy["size"]))
            for c0, c1, k in cl]


def _norm(g, lh, size):
    """Center glyph in an lh x lh square (keeps aspect: '1' stays thin), resize,
    zero-mean / unit-norm for correlation."""
    sq = np.zeros((lh, lh), dtype=np.uint8)
    w = min(g.shape[1], lh)
    x0 = (lh - w) // 2
    sq[:, x0:x0 + w] = g[:, :w] * 255
    a = np.asarray(Image.fromarray(sq).resize((size, size), Image.BILINEAR), dtype=np.float32)
    a -= a.mean()
    n = np.linalg.norm(a)
    return a / n if n > 0 else a


class DigitTemplates:
    """store[key][label] = {"g": [glyph arrays], "hits": [int]}.

    Provenance: learn() only stages samples as PENDING. The caller commit()s
    them at the next trusted checkpoint (the lock rolled over a minute) or
    discard()s them (resync, audit mismatch) -> one bad stretch of labels
    can't poison the set. Full labels evict their least-used template.
    The file stores the policy version; a mismatch discards it.
    """

    def __init__(self, path="default", policy=TEMPLATE_POLICY, log=None):
        self.p, self.log = policy, log
        self.path = default_path() if path == "default" else (Path(path) if path else None)
        self.store = {}
        self.seen = {}            # key -> np.int32[10]: committed observations per digit
        self.pending = []         # [(key, label, glyph)] awaiting a trusted checkpoint
        self.dirty = False
        self._load()

    def _rec(self, kind, **kw):
        if self.log is not None:
            try:
                self.log.record("templates", kind, **kw)
            except Exception:
                pass

    @staticmethod
    def key(crop):
        return f"{crop.width}x{crop.height}"

    def _load(self):
        if not self.path or not self.path.exists():
            return
        try:
            with np.load(self.path) as z:
                ver = str(z["__version__"]) if "__version__" in z.files else None
                if ver != self.p["version"]:
                    self._rec("version_mismatch_discarded", file=ver, want=self.p["version"])
                    return
                for name in z.files:
                    if name == "__version__":
                        continue
                    k, lab = name.split("__", 1)
                    if lab == "seen":
                        self.seen[k] = z[name].astype(np.int32)
                    elif lab.endswith("__hits"):
                        self._slot(k, lab[:-6])["hits"] = [int(v) for v in z[name]]
                    else:
                        self._slot(k, lab)["g"] = list(z[name])
            for d in self.store.values():
                for sl in d.values():
                    sl["hits"] = (sl["hits"] + [0] * len(sl["g"]))[:len(sl["g"])]
        except Exception as e:
            self._rec("load_failed", err=str(e)[:200])
            self.store, self.seen = {}, {}

    def _slot(self, key, label):
        return self.store.setdefault(key, {}).setdefault(label, {"g": [], "hits": []})

    def save(self):
        if not self.path or not self.dirty:
            return
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            arrs = {"__version__": np.array(self.p["version"])}
            for k, d in self.store.items():
                for lab, sl in d.items():
                    if sl["g"]:
                        arrs[f"{k}__{lab}"] = np.stack(sl["g"])
                        arrs[f"{k}__{lab}__hits"] = np.array(sl["hits"], dtype=np.int32)
            arrs.update({f"{k}__seen": v for k, v in self.seen.items()})
            tmp = self.path.with_suffix(".tmp.npz")
            np.savez_compressed(tmp, **arrs)
            os.replace(tmp, self.path)
            self.dirty = False
        except Exception as e:
            self._rec("save_failed", err=str(e)[:200])

    def _seen(self, key):
        return self.seen.setdefault(key, np.zeros(10, dtype=np.int32))

    def ready(self, key):
        d, n = self.store.get(key, {}), self._seen(key)
        return all(d.get(str(i), {}).get("g") and n[i] >= self.p["min_per_digit"]
                   for i in range(10))

    def coverage(self, key):
        return {str(i): int(v) for i, v in enumerate(self._seen(key))}

    def learn(self, crop, true_s, mask=None):
        """Stage digit samples from a crop whose displayed time is known. -> #staged."""
        segs = segment(ink_mask(crop) if mask is None else mask, self.p)
        want = fmt_clock(true_s)
        if segs is None or "".join(":" if k == ":" else "d" for k, _ in segs) != \
                "".join(":" if ch == ":" else "d" for ch in want):
            return 0
        key, n = self.key(crop), 0
        for (kind, g), ch in zip(segs, want):
            if kind == "d" and len(self.pending) < self.p["max_pending"]:
                self.pending.append((key, ch, g))
                n += 1
        return n

    def discard(self, why):
        if self.pending:
            self._rec("pending_discarded", why=why, n=len(self.pending))
        self.pending = []

    def commit(self):
        """Pending -> store (dedupe, suspicious-label check, least-used eviction)."""
        added = 0
        for key, ch, g in self.pending:
            d, seen = self.store.setdefault(key, {}), self._seen(key)
            best = self._best(d, g)
            same = best.get(ch, -1.0)
            if seen[int(ch)] >= self.p["min_per_digit"] and \
                    any(v > same + 0.02 for lab, v in best.items() if lab != ch):
                self._rec("suspicious_label", label=ch, same=round(same, 3))
                continue        # looks more like another digit: don't poison the set
            seen[int(ch)] += 1
            self.dirty = True
            sl = self._slot(key, ch)
            if same >= self.p["dedupe_ncc"]:
                continue
            if len(sl["g"]) < self.p["max_per_digit"]:
                sl["g"].append(g)
                sl["hits"].append(1)
            else:                                   # evict the least-used template
                i = int(np.argmin(sl["hits"]))
                sl["g"][i], sl["hits"][i] = g, 1
            added += 1
        self.pending = []
        return added

    @staticmethod
    def _best(d, g):
        return {lab: float(max(np.tensordot(t, g, axes=2) for t in sl["g"]))
                for lab, sl in d.items() if sl["g"]}

    def classify(self, crop, mask=None):
        """-> (seconds|None, confidence 0..1). None unless every glyph is confident."""
        key = self.key(crop)
        if not self.ready(key):
            return None, 0.0
        segs = segment(ink_mask(crop) if mask is None else mask, self.p)
        if not segs:
            return None, 0.0
        d = self.store[key]
        text, conf, used = [], 1.0, []
        for kind, g in segs:
            if kind == ":":
                text.append(":")
                continue
            scores = {lab: [float(np.tensordot(t, g, axes=2)) for t in sl["g"]]
                      for lab, sl in d.items() if sl["g"]}
            best = sorted(((max(v), lab) for lab, v in scores.items()), reverse=True)
            (s1, lab), s2 = best[0], best[1][0] if len(best) > 1 else -1.0
            if s1 < self.p["accept_ncc"] or s1 - s2 < self.p["accept_margin"]:
                return None, min(conf, s1)
            conf = min(conf, s1)
            text.append(lab)
            used.append((lab, int(np.argmax(scores[lab]))))
        v = parse_token("".join(text))
        if v is None:
            return None, 0.0
        for lab, i in used:
            d[lab]["hits"][i] += 1
        return v, conf
