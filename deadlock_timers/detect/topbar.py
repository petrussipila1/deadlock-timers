"""Top-bar readers: hero portrait identification, own slot, team colour.

Portraits are matched with masked normalised cross-correlation (NCC) against the
game's own top-bar art (<hero>_sm, all compiled variants), batched as matrix
products per template size so one slot costs a few ms. Everything works in
"1080p half-res" units: the slot patch is resized by match_scale/s first.
"""
import numpy as np
from numpy.lib.stride_tricks import sliding_window_view

from .geometry import scale, slot_centers
from .policy import DETECT_POLICY


def _erode(m):
    """3x3 binary erosion of a (T, n, n) bool stack."""
    p = np.pad(m, ((0, 0), (1, 1), (1, 1)))
    out = np.ones_like(m)
    n = m.shape[1]
    for dy in range(3):
        for dx in range(3):
            out &= p[:, dy:dy + n, dx:dx + n]
    return out


def features(rgb, policy=DETECT_POLICY):
    """(H, W, 3) float -> (H, W, C): colour plus (weighted) luminance gradients,
    so matching keys on shape/edges as well as colour blobs."""
    gw = policy["grad_weight"]
    if not gw:
        return rgb
    L = rgb.mean(-1)
    gx = np.zeros_like(L)
    gy = np.zeros_like(L)
    gx[:, 1:-1] = L[:, 2:] - L[:, :-2]
    gy[1:-1] = L[2:] - L[:-2]
    return np.concatenate([rgb, gw * gx[..., None], gw * gy[..., None]], -1)


class PortraitMatcher:
    def __init__(self, hero_index, policy=DETECT_POLICY, variant="sm", load=None):
        """hero_index: [{name, sm: [png paths], ...}] (assets.load_hero_index).
        load(path) -> PIL RGBA image (injectable for tests)."""
        from PIL import Image
        load = load or (lambda p: Image.open(p).convert("RGBA"))
        self.p = policy
        k = policy["match_scale"]
        self.names = []
        groups = {}
        for e in hero_index:
            for path in e.get(variant) or []:
                try:
                    im = load(path)
                except Exception:
                    continue
                al = np.asarray(im)[..., 3]
                if (al >= policy["alpha_min"]).mean() < policy["tpl_min_coverage"]:
                    continue          # glow/mask layers (some hashed re-compiles), not art
                for S in policy["tpl_sizes"]:
                    n = max(4, int(round(S * k)))
                    a = np.asarray(im.resize((n, n), Image.BILINEAR), np.float32)
                    groups.setdefault((S, n), []).append((e["name"], a))
        self.groups = []
        for (S, n), items in sorted(groups.items()):
            names = [nm for nm, _ in items]
            A = np.stack([a for _, a in items])                       # (T, n, n, 4)
            alpha = A[..., 3:4] / 255.0
            m = A[..., 3] >= policy["alpha_min"]
            m = _erode(m) if policy["grad_weight"] else m              # no alpha-edge gradients
            F = np.stack([features(a, policy) for a in A[..., :3] * alpha])   # (T, n, n, C)
            T_, C = len(items), F.shape[-1]
            mf = m.reshape(T_, -1).astype(np.float32)                  # (T, n*n)
            Fc = F.reshape(T_, -1, C)                                  # (T, n*n, C)
            cnt = np.maximum(mf.sum(1), 1)                             # per channel
            mean = (Fc * mf[..., None]).sum(1) / cnt[:, None]          # (T, C)
            Tm = (Fc - mean[:, None, :]) * mf[..., None]
            tn = np.sqrt((Tm * Tm).sum((1, 2))) + 1e-6
            self.groups.append((S, n, names, Tm.reshape(T_, -1), mf, cnt, tn, C))
        self.hero_names = sorted({nm for g in self.groups for nm in g[2]})

    @property
    def ok(self):
        return bool(self.groups)

    def patch_box(self, cx, h):
        """Screen-px box around one slot that covers every template position."""
        p, s = self.p, scale(h)
        smax = max(p["tpl_sizes"]) / 2 + 2
        x0, x1 = p["tpl_cx_range"]
        y0, y1 = p["tpl_cy_range"]
        return (cx + (x0 - smax) * s, (y0 - smax) * s, cx + (x1 + smax) * s, (y1 + smax) * s)

    def score_patch(self, patch, only=None, region=None, where=None):
        """patch: float32 (H, W, 3) at match scale covering patch_box.
        only:   optional set of hero names to score (verification / refinement).
        region: optional {S: (y0, y1, x0, x1)} inclusive window-origin ranges per
                template size (restricts the search; the expensive part is the
                number of positions).
        where:  optional dict filled with hero -> (S, y, x) of its best match.
        -> {hero: best NCC over variants/sizes/positions}."""
        best = {}
        F = features(patch, self.p)
        for S, n, names, Tm, mf, cnt, tn, C in self.groups:
            if F.shape[0] < n or F.shape[1] < n:
                continue
            if only is not None:
                idx = [i for i, nm in enumerate(names) if nm in only]
                if not idx:
                    continue
                names = [names[i] for i in idx]
                Tm, mf, cnt, tn = Tm[idx], mf[idx], cnt[idx], tn[idx]
            oy = ox = 0
            Fs = F
            if region is not None:
                if S not in region:
                    continue
                y0, y1, x0, x1 = region[S]
                oy, ox = max(0, y0), max(0, x0)
                Fs = F[oy:max(oy, y1) + n, ox:max(ox, x1) + n]
                if Fs.shape[0] < n or Fs.shape[1] < n:
                    continue
            Wv = sliding_window_view(Fs, (n, n, C))[:, :, 0]          # (ny, nx, n, n, C)
            ny, nx = Wv.shape[:2]
            Wf = Wv.reshape(-1, n * n, C)                              # (P, n*n, C)
            num = Wf.reshape(len(Wf), -1) @ Tm.T                       # (P, T)
            var = np.zeros_like(num)
            for c in range(C):                                         # per-channel variance
                wc = np.ascontiguousarray(Wf[:, :, c])
                sw = wc @ mf.T
                var += (wc * wc) @ mf.T - sw * sw / cnt
            ncc = num / (np.sqrt(np.maximum(var, 1e-3)) * tn)
            arg = ncc.argmax(0)
            top = ncc[arg, np.arange(ncc.shape[1])]
            for nm, v, a in zip(names, top.tolist(), arg.tolist()):
                if v > best.get(nm, -2.0):
                    best[nm] = v
                    if where is not None:
                        where[nm] = (S, oy + a // nx, ox + a % nx)
        return best

    def slot_patch(self, frame, box_off, cx, h):
        """frame: PIL RGB image whose (0,0) is screen px box_off -> match-scale array."""
        from PIL import Image
        s = scale(h)
        l, t, r, b = self.patch_box(cx, h)
        ox, oy = box_off
        k = self.p["match_scale"] / s
        W, H = int(round((r - l) * k)), int(round((b - t) * k))
        # negative top (template tops just above the screen edge): edge-pad
        pad = max(0, int(np.ceil(-t)))
        crop = frame.crop((int(l - ox), int(t - oy + pad), int(r - ox), int(b - oy)))
        a = np.asarray(crop.resize((W, max(1, H - int(round(pad * k)))), Image.BILINEAR), np.float32)
        if pad:
            a = np.concatenate([np.repeat(a[:1], int(round(pad * k)), 0), a], 0)
        return a

    def rank(self, scores):
        """-> (hero, score, margin) for a slot's score dict."""
        if not scores:
            return None, 0.0, 0.0
        order = sorted(scores.items(), key=lambda t: -t[1])
        h, v = order[0]
        v2 = order[1][1] if len(order) > 1 else -1.0
        return h, float(v), float(v - v2)


def self_slot_contrast(arr, w, h, box_off=(0, 0), policy=DETECT_POLICY):
    """Per slot: strength of the portrait BACKDROP rectangle = the colour step
    between its inside edge and the gap between slots, per row, median over rows,
    and the WEAKER of the left/right sides (a scene edge is rarely on both sides).
    Local player: bright team-coloured backdrop (brightness 3, opacity 1);
    IsInLocalPlayerLane heroes (your laners, both teams): a fainter one (opacity
    0.5); everyone else: none. arr: (H, W, 3) screen-px array at box_off."""
    s = scale(h)
    ox, oy = box_off
    y0, y1 = (int(round(v * s)) - oy for v in policy["self_y"])
    a = arr[max(0, y0):y1].astype(np.float32)
    out = []

    def strip(x0, x1):
        l, r = int(round(min(x0, x1))) - ox, int(round(max(x0, x1))) - ox
        return np.median(a[:, max(0, l):max(0, r)], 1) if r > max(0, l) else None

    ia, ib = policy["self_inner_dx"]
    oa, ob = policy["self_outer_dx"]
    for cx in slot_centers(w, h, policy):
        sides = []
        for sg in (-1, 1):
            inn = strip(cx + sg * ia * s, cx + sg * ib * s)
            out_ = strip(cx + sg * oa * s, cx + sg * ob * s)
            if inn is None or out_ is None or inn.shape != out_.shape:
                sides.append(0.0)
                continue
            sides.append(float(np.median(np.abs(inn - out_).sum(1))))
        out.append(min(sides))
    return out


def in_lane_slots(contrast, self_slot, policy=DETECT_POLICY):
    """Slots (both teams) showing the fainter in-lane backdrop this frame."""
    own = contrast[self_slot] if self_slot is not None else 0.0
    lo = policy["lane_hl_min"]
    return [i for i, v in enumerate(contrast)
            if i != self_slot and v >= lo and (own <= 0 or v <= policy["lane_hl_max_frac"] * own)]


def pick_self(contrast, policy=DETECT_POLICY):
    """-> (slot index 0-5 or None, confidence 0-1). Own team only (left half)."""
    own = contrast[:policy["slots_per_team"]]
    if not own:
        return None, 0.0
    i = int(np.argmax(own))
    best = own[i]
    rest = sorted(own[:i] + own[i + 1:], reverse=True)
    second = rest[0] if rest else 0.0
    if best < policy["self_min_contrast"] or best < policy["self_min_ratio"] * max(second, 1.0):
        return None, 0.0
    ratio = best / max(second, 1.0)
    conf = min(1.0, (best / (2 * policy["self_min_contrast"]))) * min(1.0, ratio / (2 * policy["self_min_ratio"]))
    return i, round(max(0.5, conf), 3)


def team_from_box(arr, w, h, box_off=(0, 0), policy=DETECT_POLICY):
    """Own (left) score box colour -> (team 0 Hidden King | 1 Archmother | None, sep).
    Hidden King = amber (R >> B), Archmother = sapphire (B >> R)."""
    s = scale(h)
    ox, oy = box_off
    x0, x1 = (int(round(w / 2 + v * s)) - ox for v in policy["score_box_dx"])
    y0, y1 = (int(round(v * s)) - oy for v in policy["score_box_y"])
    reg = arr[y0:y1, x0:x1].reshape(-1, 3).astype(np.float32)
    if len(reg) == 0:
        return None, 0.0
    r, g, b = np.median(reg, 0)
    sep = float(b - r)
    if sep >= policy["team_min_sep"]:
        return 1, sep
    if -sep >= policy["team_min_sep"] and g > b:
        return 0, sep
    return None, sep


def enemy_box_team(arr, w, h, box_off=(0, 0), policy=DETECT_POLICY):
    """Same read on the mirrored (enemy) box: must be the other team for the top
    bar to count as present."""
    s = scale(h)
    ox, oy = box_off
    a, b_ = policy["score_box_dx"]
    x0, x1 = (int(round(w / 2 + v * s)) - ox for v in (-b_, -a))
    y0, y1 = (int(round(v * s)) - oy for v in policy["score_box_y"])
    reg = arr[y0:y1, x0:x1].reshape(-1, 3).astype(np.float32)
    if len(reg) == 0:
        return None
    r, g, b = np.median(reg, 0)
    if b - r >= policy["team_min_sep"]:
        return 1
    if r - b >= policy["team_min_sep"] and g > b:
        return 0
    return None


def backdrop_team(arr, w, h, slot, box_off=(0, 0), policy=DETECT_POLICY):
    """Team from the colour of the local player's portrait backdrop (washed with
    the team colour): -> 0 | 1 | None."""
    s = scale(h)
    ox, oy = box_off
    cx = slot_centers(w, h, policy)[slot]
    y0, y1 = (int(round(v * s)) - oy for v in policy["self_y"])
    a, b = policy["self_inner_dx"]
    reg = np.concatenate([
        arr[y0:y1, int(round(cx - b * s)) - ox:int(round(cx - a * s)) - ox].reshape(-1, 3),
        arr[y0:y1, int(round(cx + a * s)) - ox:int(round(cx + b * s)) - ox].reshape(-1, 3)]).astype(np.float32)
    if len(reg) == 0:
        return None
    r, g, bl = np.median(reg, 0)
    if bl - r >= policy["team_min_sep"]:
        return 1
    if r - bl >= policy["team_min_sep"] and g > bl:
        return 0
    return None
