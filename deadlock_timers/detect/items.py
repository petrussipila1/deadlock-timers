"""Your own item slots (bottom-left HUD) -> item names, by matching the shop art.

Each slot is a ~54 px (1080p) square showing the item's `shop_image` with a tier
badge in its top-right corner (masked out). Empty slots are flat grey; locked
ones show a padlock (neither is an item). Same masked-NCC machinery as the
portraits (topbar.PortraitMatcher.score_patch).
"""
import numpy as np

from .geometry import scale
from .policy import DETECT_POLICY
from .topbar import PortraitMatcher, features


ITEM_LAYOUTS = ("hud", "shop")


def item_slot_boxes(w, h, policy=DETECT_POLICY, layout="hud"):
    """Screen-px boxes (l, t, r, b) of the inventory slots, row-major. layout "shop": with the shop open
    the game draws the inventory 40 px higher and 6 slots wide (measured on real shop shots) - read
    with the in-game boxes it is all empty slots, which used to wipe your items while you shop."""
    s = scale(h)
    shop = layout == "shop"
    x0, yb = policy["item_origin_shop" if shop else "item_origin"]   # left px, px above the bottom edge
    pitch, size = policy["item_pitch"], policy["item_size"]
    out = []
    for r in range(policy["item_rows"]):
        for c in range(policy["item_cols_shop" if shop else "item_cols"]):
            l = (x0 + c * pitch) * s
            t = h - (yb - r * pitch) * s
            out.append((l, t, l + size * s, t + size * s))
    return out


def tpl_mask(n, policy=DETECT_POLICY):
    """Template mask at n x n: drop the tier badge (top-right triangle) and the
    rounded corners."""
    yy, xx = np.mgrid[:n, :n]
    badge = (xx - yy) > n * (1 - policy["item_badge_frac"])
    c = max(1, int(round(n * 0.08)))
    corners = ((xx < c) | (xx >= n - c)) & ((yy < c) | (yy >= n - c))
    return ~(badge | corners)


class ItemMatcher(PortraitMatcher):
    def __init__(self, item_index, policy=DETECT_POLICY, load=None):
        from PIL import Image
        load = load or (lambda p: Image.open(p).convert("RGB"))
        self.p = policy
        k = policy["match_scale"]
        n = max(6, int(round(policy["item_size"] * k)))
        names, arrs = [], []
        for e in item_index:
            try:
                im = load(e["img"]).convert("RGB")
            except Exception:
                continue
            names.append(e["name"])
            arrs.append(np.asarray(im.resize((n, n), Image.BILINEAR), np.float32))
        self.groups = []
        if names:
            m = np.broadcast_to(tpl_mask(n, policy), (len(names), n, n))
            F = np.stack([features(a, policy) for a in arrs])
            T_, C = F.shape[0], F.shape[-1]
            mf = m.reshape(T_, -1).astype(np.float32)
            Fc = F.reshape(T_, -1, C)
            cnt = np.maximum(mf.sum(1), 1)
            mean = (Fc * mf[..., None]).sum(1) / cnt[:, None]
            Tm = (Fc - mean[:, None, :]) * mf[..., None]
            tn = np.sqrt((Tm * Tm).sum((1, 2))) + 1e-6
            self.groups.append((policy["item_size"], n, names, Tm.reshape(T_, -1), mf, cnt, tn, C))
        self.hero_names = names

    def slot_patch_box(self, box, h):
        r = self.p["item_search_px"] * scale(h)
        l, t, rr, b = box
        return (l - r, t - r, rr + r, b + r)

    def patch(self, frame, box_off, box, h):
        from PIL import Image
        l, t, r, b = self.slot_patch_box(box, h)
        k = self.p["match_scale"] / scale(h)
        ox, oy = box_off
        crop = frame.crop((int(round(l - ox)), int(round(t - oy)), int(round(r - ox)), int(round(b - oy))))
        W, H = max(1, int(round((r - l) * k))), max(1, int(round((b - t) * k)))
        return np.asarray(crop.resize((W, H), Image.BILINEAR), np.float32)


def slot_is_empty(arr, policy=DETECT_POLICY):
    """Flat grey slot (empty or padlock): low colour spread and low saturation."""
    a = arr.reshape(-1, 3).astype(np.float32)
    sat = (a.max(1) - a.min(1)).mean()
    return float(a.std(0).mean()) < policy["item_empty_std"] or sat < policy["item_empty_sat"]
