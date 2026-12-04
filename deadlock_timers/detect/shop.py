"""The in-game shop (Panorama `CitadelHudHeroShop`): is it open, which tab, where are the category
tabs, and where is a given item's card. Pure numpy over RGB arrays + small trackers; the detector
thread (detect/__init__.py) grabs the pixels at DETECT_POLICY["shop_hz"].

Read-only, like everything in detect/: screen pixels only, never input. Petru clicks the item
himself; the overlay only rings it (shop_layer.py).

Geometry comes from the game's own Panorama files (build 6882+, pak01_dir.vpk via tools/vpk.py):
  citadel_hud_hero_shop.vxml  tree: Shop > MainPanel > ShopModsContainer > [ShopNavigation (tabs:
                              Favorites, Recommended, All, Weapon, Spirit, Vitality), ShopModListsContainer]
  citadel_hud_hero_shop.vcss  CitadelHudHeroShop full-screen veil #070b0be8; #Shop width 99%,
                              margin-right 150px (16:9), 0 (16:10), max-width 1700 (21:9),
                              flow-children: left -> MainPanel (1200 x 960, margin-top 20) sits at the
                              right end; tabs 70 px wide (Weapon/Spirit/Vitality 60), 75 tall + 8 gap,
                              the active tab 200 tall
  citadel_shop_mods_filtered  single-category tabs place tier rows absolutely (x/y/width per tier)
  citadel_shop_mod_view       CitadelShopMod 76 x 114 + 3 px margin (82 x 120 pitch)
Tab colours were measured on the tab textures themselves (catalog_shop_tab_*_sm_psd): weapon hue
~46 deg sat .92, vitality ~76/.70, spirit ~292/.35, builds (favorites) ~184/.33.

STATUS: no real shop screenshot existed when this was written, so the predicted geometry is
UNVERIFIED. The detector therefore never relies on it for anything it can measure: tabs are FOUND
by colour in a wide strip, and an item's card is FOUND by template-matching its own shop art inside
a generously padded tier box. A ring is only drawn on something that was found. The detector saves
calibration screenshots (CalibSaver) on the first open and on ambiguous reads, so the next match
produces the fixtures to verify (and tune) all of this.
"""
import json
import math
import time
from pathlib import Path

import numpy as np

from .policy import DETECT_POLICY

TABS = ("favorites", "recommended", "all", "weapon", "spirit", "vitality")
COLOR_TABS = ("favorites", "weapon", "spirit", "vitality")       # found by hue (the other two are grey/orange)
CATEGORY_TAB = {"weapon": "weapon", "spirit": "spirit", "vitality": "vitality"}   # item slot -> tab
# citadel_shop_mods_filtered.vcss: single-category tier rows (x, y, width) inside #ModTiers
TIER_ROWS = {
    "weapon": {1: (44, 120, 500), 2: (530, 10, 540), 3: (44, 480, 600), 4: (694, 480, 400)},
    "vitality": {1: (44, 120, 500), 2: (530, 10, 540), 3: (44, 480, 500), 4: (530, 480, 550)},
    "spirit": {1: (44, 120, 500), 2: (530, 10, 540), 3: (44, 480, 500), 4: (530, 480, 560)},
}


# --------------------------------------------------------------------------- geometry
def shop_layout(w, h, policy=DETECT_POLICY):
    """Predicted (UNVERIFIED) shop geometry in client px for a w x h game client."""
    s = h / 1080.0
    W = w / s
    a = w / h if h else 0
    if a >= policy["hud_wide_aspect"]:
        shop_w, mr = min(policy["shop_max_w_21x9"], W), 0.0            # .AspectRatio21x9 #Shop
    elif a < 1.7:
        shop_w, mr = 0.99 * W, 0.0                                     # .AspectRatio16x10 #Shop
    else:
        shop_w, mr = 0.99 * W, policy["shop_margin_right"]
    shop_x = (W - shop_w - mr) / 2.0                                   # horizontal-align: center (+ margins)
    main_r = shop_x + shop_w
    main_l = main_r - policy["shop_main_w"]
    top = policy["shop_main_top"]
    bot = top + policy["shop_main_h"]
    tw = policy["shop_tab_w"]
    return {"s": s, "main": (main_l * s, top * s, main_r * s, bot * s),
            "tab_col": (main_l * s, top * s, (main_l + tw) * s, bot * s),
            "lists": ((main_l + tw) * s, top * s, (main_r - 20) * s, bot * s)}


def predicted_tab_rects(layout, active=None, policy=DETECT_POLICY):
    """Tab rects stacked top-down (75 tall, 8 gap; the active one 200 tall)."""
    s = layout["s"]
    x0, y, x1, _ = layout["tab_col"]
    out = {}
    for name in TABS:
        hh = (policy["shop_tab_active_h_css"] if name == active else policy["shop_tab_h_css"]) * s
        out[name] = (x0, y, x1, y + hh)
        y += hh + policy["shop_tab_gap_css"] * s
    return out


def tier_box(layout, cat, tier, n_items, policy=DETECT_POLICY):
    """Where the cards of (category tab, tier) live, client px, padded by shop_icon_pad (the header
    height above the cards is the least certain number). None for tiers the tab doesn't show."""
    row = TIER_ROWS.get(cat, {}).get(tier)
    if row is None:
        return None
    s = layout["s"]
    lx, ly = layout["lists"][0] + policy["shop_tiers_dx"] * s, layout["lists"][1]
    x, y, wd = row
    per_row = max(1, int((wd - 22) // policy["shop_card_pitch"][0]))
    rows = max(1, math.ceil(max(1, n_items) / per_row))
    hh = policy["shop_tier_header_css"] + rows * policy["shop_card_pitch"][1]
    pad = policy["shop_icon_pad"]
    return ((lx + (x - pad) * s), (ly + (y - pad) * s), (lx + (x + wd + pad) * s), (ly + (y + hh + pad) * s))


# --------------------------------------------------------------------------- tabs
def hue_sat_val(rgb):
    """(H deg, S, V) arrays for an (..., 3) uint8/float RGB array."""
    a = rgb.astype(np.float32) / 255.0
    mx, mn = a.max(-1), a.min(-1)
    d = mx - mn
    r, g, b = a[..., 0], a[..., 1], a[..., 2]
    safe = np.where(d > 1e-6, d, 1.0)
    h = np.where(mx == r, ((g - b) / safe) % 6, np.where(mx == g, (b - r) / safe + 2, (r - g) / safe + 4)) * 60.0
    h = np.where(d > 1e-6, h, 0.0)
    s = np.where(mx > 1e-6, d / np.where(mx > 1e-6, mx, 1.0), 0.0)
    return h, s, mx


def tab_masks(rgb, policy=DETECT_POLICY):
    """{tab: bool mask} of pixels in that tab's colour."""
    h, s, v = hue_sat_val(rgb)
    out = {}
    for name, (hc, hw, smin) in policy["shop_hue"].items():
        dh = np.abs((h - hc + 180.0) % 360.0 - 180.0)
        out[name] = (dh <= hw) & (s >= smin) & (v >= policy["shop_min_v"])
    return out


def _runs(flags):
    """[(start, end)] of True runs in a 1-D bool array (end exclusive)."""
    f = np.concatenate([[False], flags, [False]]).astype(np.int8)
    d = np.diff(f)
    return list(zip(np.flatnonzero(d == 1), np.flatnonzero(d == -1)))


def find_tabs(rgb, s, policy=DETECT_POLICY, step=1):
    """Coloured shop tabs in an RGB strip -> {tab: (l, t, r, b)} in strip px (of the FULL-res strip;
    rgb may be subsampled by `step`). A tab = the tallest run of rows whose colour span is tab-wide."""
    out = {}
    min_w = policy["shop_tab_min_w"] * s / step
    max_w = policy["shop_tab_max_w"] * s / step
    min_h = policy["shop_tab_min_h"] * s / step
    gap = policy["shop_tab_gap_fill"] * s / step
    for name, m in tab_masks(rgb, policy).items():
        cnt = m.sum(1)
        ok = (cnt >= min_w) & (cnt <= max_w * 1.3)
        runs = []
        for a, b in _runs(ok):                          # the tab's dark icon thins a few rows: bridge short gaps
            if runs and a - runs[-1][1] <= gap:
                runs[-1] = (runs[-1][0], b)
            else:
                runs.append((a, b))
        best = None
        for a, b in runs:                               # every tall run; the catalogue paper can be tab-coloured too
            if b - a < min_h:
                continue
            on = m[a:b].mean(0) >= 0.4
            merged = []
            for c0, c1 in _runs(on):                    # 1-col breaks (texture wear) don't split a tab
                if merged and c0 - merged[-1][1] <= 1:
                    merged[-1] = (merged[-1][0], c1)
                else:
                    merged.append((c0, c1))
            if not merged:
                continue
            c0, c1 = max(merged, key=lambda g: g[1] - g[0])   # the tab, not a neighbouring paper edge
            if not (min_w <= c1 - c0 <= max_w) or m[a:b, c0:c1].mean() < policy["shop_tab_fill"]:
                continue
            if best is None or b - a > best[1] - best[0]:
                best = (a, b, c0, c1)
        if best is None:
            continue
        a, b, c0, c1 = best
        a, b = _extend_rows(m[:, c0:c1].mean(1) >= policy["shop_tab_fill"], a, b, gap)
        out[name] = (float(c0 * step), float(a * step), float(c1 * step), float(b * step))
    return out


def _extend_rows(on, a, b, gap):
    """Grow the row run [a, b) while the tab's OWN columns stay in its colour (short gaps bridged).
    A tooltip or the catalogue paper in that colour to the right of the tab widens whole rows past
    shop_tab_max_w and used to cut the active tab in half (real shop, 2026-11-28: weapon read as 70 px
    tall -> 'other' tab -> no card search)."""
    g = max(1, int(round(gap)))
    n = len(on)
    while True:
        nb = next((b + k + 1 for k in range(g) if b + k < n and on[b + k]), None)
        if nb is None:
            break
        b = nb
    while True:
        na = next((a - k - 1 for k in range(g) if a - k - 1 >= 0 and on[a - k - 1]), None)
        if na is None:
            break
        a = na
    return a, b


def score_tabs(tabs, s, policy=DETECT_POLICY):
    """-> (score 0..1, active tab or None). Score = share of the 4 coloured tabs found stacked in the
    game's order (favorites < weapon < spirit < vitality, top-down) in one column."""
    found = {k: v for k, v in tabs.items() if k in COLOR_TABS}
    if not found:
        return 0.0, None
    best = []
    for anchor in found.values():                       # the largest aligned subset
        cx = (anchor[0] + anchor[2]) / 2
        grp = [k for k, v in found.items() if abs((v[0] + v[2]) / 2 - cx) <= policy["shop_align_px"] * s]
        if len(grp) > len(best):
            best = grp
    order = [k for k in COLOR_TABS if k in best]
    ys = [found[k][1] for k in order]
    if any(b <= a for a, b in zip(ys, ys[1:])):
        return 0.0, None                                # wrong vertical order: not the shop
    score = len(order) / len(COLOR_TABS)
    if len(order) < 2:
        score = min(score, policy["shop_single_tab_score"])
    tall = [k for k in order if found[k][3] - found[k][1] >= policy["shop_tab_active_h"] * s]
    active = max(tall, key=lambda k: found[k][3] - found[k][1]) if tall else None
    if active is None and len(order) >= 3:
        active = "other"                                # Recommended / All items (grey and orange tabs)
    return round(score, 3), active


class ShopTracker:
    """Hysteresis over per-read scores: open after N positive reads, closed after M negative."""

    def __init__(self, policy=DETECT_POLICY):
        self.p = policy
        self.reset()

    def reset(self):
        self.open, self._pos, self._neg, self.opened_count = False, 0, 0, 0
        self.tab, self.score = None, 0.0

    def observe(self, score, tab):
        """-> list of events: 'opened' | 'closed' | 'ambiguous'."""
        ev = []
        lo, hi = self.p["shop_ambiguous"]
        self.score = score
        if score >= self.p["shop_open_score"]:
            self._pos, self._neg = self._pos + 1, 0
            if not self.open and self._pos >= self.p["shop_open_reads"]:
                self.open = True
                self.opened_count += 1
                ev.append("opened")
        else:
            self._neg, self._pos = self._neg + 1, 0
            if self.open and self._neg >= self.p["shop_close_reads"]:
                self.open = False
                ev.append("closed")
        if lo < score < hi:
            ev.append("ambiguous")
        if self.open and tab:
            self.tab = tab
        elif not self.open:
            self.tab = None
        return ev


# --------------------------------------------------------------------------- item cards
def features(rgb):
    """Luminance + its gradients (robust to the shop's red 'can't afford' wash and dimming)."""
    L = rgb[..., :3].astype(np.float32).mean(-1)
    gx = np.zeros_like(L)
    gy = np.zeros_like(L)
    gx[:, 1:-1] = L[:, 2:] - L[:, :-2]
    gy[1:-1] = L[2:] - L[:-2]
    return np.stack([L, gx, gy], -1)


def _corr(I, K, shape):
    """Valid cross-correlation of I (H, W) with K (h, w) via FFT."""
    H, W = I.shape
    h, w = K.shape
    F = np.fft.rfft2(I, shape) * np.conj(np.fft.rfft2(K, shape))
    return np.fft.irfft2(F, shape)[:H - h + 1, :W - w + 1]


def masked_ncc(img_f, tpl_f, mask):
    """Normalised cross-correlation map (valid positions) of a masked multi-channel template."""
    H, W, C = img_f.shape
    h, w, _ = tpl_f.shape
    if H < h or W < w:
        return None
    shape = (H + h - 1, W + w - 1)
    M = mask.astype(np.float32)
    n = max(1.0, M.sum())
    num = np.zeros((H - h + 1, W - w + 1), np.float64)
    var = np.zeros_like(num)
    tn = 0.0
    for c in range(C):
        T = tpl_f[..., c]
        Tm = (T - (T * M).sum() / n) * M
        tn += float((Tm * Tm).sum())
        I = img_f[..., c].astype(np.float64)
        num += _corr(I, Tm, shape)
        s1 = _corr(I, M, shape)
        s2 = _corr(I * I, M, shape)
        var += np.maximum(s2 - s1 * s1 / n, 0.0)
    # flat image areas: the variance is ~0 (and FFT round-off makes it noisy) -> no match there
    ncc = np.where(var > n * C * 1.0, num / (np.sqrt(var * tn) + 1e-6), 0.0)
    return np.clip(ncc, -1.0, 1.0)


def card_mask(n, policy=DETECT_POLICY):
    """Template mask for the art on a shop card: drop the corners the game (and our ring) draw over -
    top-right tier / "UPGRADE" ribbon, top-left ring badge - and a thin border (hover glow, ring stroke).
    Real shop 2026-11-28: hovered + ringed Swift Striker 0.58 -> 0.63, unaffordable Alchemical Fire
    0.59 -> 0.91."""
    m = policy.get("shop_icon_mask") or {}
    yy, xx = np.mgrid[:n, :n]
    keep = np.ones((n, n), bool)
    if m.get("tr"):
        keep &= (xx - yy) <= n * m["tr"]
    if m.get("tl"):
        keep &= (xx + yy) >= n * m["tl"]
    e = int(n * m.get("edge", 0.0))
    if e:
        keep &= (xx >= e) & (yy >= e) & (xx < n - e) & (yy < n - e)
    return keep


def locate_icon(region_rgb, tpl_rgba, sizes_px, policy=DETECT_POLICY):
    """Find one item's art inside a region (both already at the matching scale).
    -> (x, y, size, score, margin) in region px of the best hit, or None."""
    from PIL import Image
    img_f = features(np.asarray(region_rgb, np.float32))
    best = None
    for n in sizes_px:
        n = int(round(n))
        if n < 8:
            continue
        t = tpl_rgba.resize((n, n), Image.BILINEAR)
        a = np.asarray(t, np.float32)
        mask = a[..., 3] > 128 if a.shape[-1] == 4 else np.ones(a.shape[:2], bool)
        mask = mask & card_mask(n, policy)
        if mask.mean() < 0.25:
            continue
        rgb = a[..., :3] * (a[..., 3:4] / 255.0) if a.shape[-1] == 4 else a
        r = masked_ncc(img_f, features(rgb), mask)
        if r is None:
            continue
        y, x = np.unravel_index(int(np.argmax(r)), r.shape)
        sc = float(r[y, x])
        rr = r.copy()                                   # runner-up outside this card
        rr[max(0, y - n):y + n, max(0, x - n):x + n] = -1
        second = float(rr.max()) if rr.size else -1.0
        if best is None or sc > best[3]:
            best = (int(x), int(y), n, sc, sc - second)
    return best


# --------------------------------------------------------------------------- calibration capture
class CalibSaver:
    """Saves full-frame calibration screenshots of the shop (rate-limited per reason), so the next
    match produces real fixtures. Every save / failure is a failure-log row."""

    def __init__(self, directory, log, policy=DETECT_POLICY, clock=time.time):
        self.dir = Path(directory) if directory else None
        self.log, self.p, self.clock = log, policy, clock
        self.count, self.last, self.last_any = {}, {}, -1e18

    def due(self, reason):
        if self.dir is None:
            return False
        pol = self.p["shop_calib"].get(reason)
        if pol is None:
            return False
        now = self.clock()
        if self.count.get(reason, 0) >= pol["max"] or now - self.last.get(reason, -1e18) < pol["every_s"]:
            return False
        return now - self.last_any >= self.p["shop_calib_min_gap_s"]

    def save(self, reason, img, meta):
        now = self.clock()
        self.count[reason] = self.count.get(reason, 0) + 1
        self.last[reason] = self.last_any = now
        try:
            self.dir.mkdir(parents=True, exist_ok=True)
            stem = time.strftime("%Y%m%d-%H%M%S", time.localtime(now)) + f"_shop-{reason}"
            img.save(self.dir / f"{stem}.png")
            (self.dir / f"{stem}.json").write_text(json.dumps(meta, default=str))
            self.log.record("detect", "shop_calib_saved", file=stem, reason=reason, score=meta.get("score"))
            return stem
        except Exception as e:
            self.log.record("detect", "shop_calib_failed", reason=reason, error=repr(e)[:200])
            return None
