"""Minimap readers: your own marker (player_marker_self: a green ring)."""
import numpy as np

from .geometry import scale
from .policy import DETECT_POLICY


def box_sum(mask, k):
    """Sum of mask over every k x k window (integral image), same shape as mask
    (window centred), zero-padded."""
    m = mask.astype(np.int32)
    ii = np.pad(m.cumsum(0).cumsum(1), ((1, 0), (1, 0)))
    h, w = m.shape
    r = k // 2
    ys, xs = np.arange(h), np.arange(w)
    y0, y1 = np.clip(ys - r, 0, h), np.clip(ys + r + 1, 0, h)
    x0, x1 = np.clip(xs - r, 0, w), np.clip(xs + r + 1, 0, w)
    return (ii[y1][:, x1] - ii[y0][:, x1] - ii[y1][:, x0] + ii[y0][:, x0])


def self_marker_mask(arr, policy=DETECT_POLICY):
    a = arr.astype(np.int16)
    r, g, b = a[..., 0], a[..., 1], a[..., 2]
    lo, hi = policy["self_marker_b"]
    return (g >= policy["self_marker_rgb_min_g"]) & (r <= policy["self_marker_max_r"]) & \
        (b >= lo) & (b <= hi) & (g - r >= 110)


def find_self_marker(arr, h, box_off=(0, 0), policy=DETECT_POLICY):
    """arr: (H, W, 3) screen-px RGB of the minimap box at box_off.
    -> ((x, y) screen px, strength 0-1) or (None, 0)."""
    s = scale(h)
    m = self_marker_mask(arr, policy)
    if not m.any():
        return None, 0.0
    k = max(5, int(round(policy["self_marker_win"] * s)) | 1)
    cnt = box_sum(m, k)
    i = int(np.argmax(cnt))
    y, x = divmod(i, cnt.shape[1])
    need = policy["self_marker_min_px"] * s * s
    if cnt[y, x] < need:
        return None, 0.0
    r = k // 2
    ys, xs = np.nonzero(m[max(0, y - r):y + r + 1, max(0, x - r):x + r + 1])
    cx = xs.mean() + max(0, x - r) + box_off[0]
    cy = ys.mean() + max(0, y - r) + box_off[1]
    return (float(cx), float(cy)), float(min(1.0, cnt[y, x] / (2.5 * need)))
