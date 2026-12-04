"""Screen capture of the HUD clock + preprocessing for OCR / templates.

Only grab() needs Windows; the preprocessing is pure PIL/numpy (unit-testable).
Coordinates are PHYSICAL pixels: the process is made per-monitor DPI aware
before the first grab, otherwise ImageGrab coordinates are scaled on >100%
display scaling and the crop lands in the wrong place.
"""
import ctypes
import os

import numpy as np
try:
    from PIL import Image, ImageOps
except ImportError:          # geometry (clock_roi) stays importable without Pillow (WSL tests)
    Image = ImageOps = None

CAPTURE_POLICY = {
    "version": "capture-2",
    # Deadlock's clock (citadel_hud_top_bar.vcss, build 6882): a pill centred at
    # x = W/2, text ~(941,20)-(979,28) at 1080p, everything scales by s = H/1080.
    # ROI relative to (centre x, top), in 1080p px, *s. y to 52 covers the +8 px
    # shift while dead/spectating. Verified on 6 real screenshots (data/ocr_samples).
    "roi_1080": (-60, 4, 60, 52),
    "game_window_title": "Deadlock",
    "game_exes": ("deadlock.exe", "project8.exe"),
    "target_cap_px": 30,      # upscale so glyphs are ~this tall for Windows OCR
    "max_upscale": 6,
    "pad_px": 12,
    "min_ink_frac": 0.003,    # less ink than this -> nothing to read (occluded)
    "max_ink_frac": 0.6,
    "gap_frac": 0.6,          # glyph gap > this * line height splits clusters
    "colon_w_frac": 0.45,     # colon is narrower than this * line height
    "min_line_px": 6,
}

_dpi_done = False


def make_dpi_aware():
    """Per-monitor DPI awareness (v2 if available). Idempotent, never raises."""
    global _dpi_done
    if _dpi_done or os.name != "nt":
        return
    _dpi_done = True
    try:
        # DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 = -4
        if ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4)):
            return
    except Exception:
        pass
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass


def screen_size():
    make_dpi_aware()
    u = ctypes.windll.user32
    return u.GetSystemMetrics(0), u.GetSystemMetrics(1)


def game_rect(policy=CAPTURE_POLICY):
    """Deadlock window client rect in physical screen px (l, t, w, h), or None.
    Only a window of the game's own exe counts (not a folder/tab titled 'Deadlock')."""
    make_dpi_aware()
    from .. import gamewin
    pol = dict(gamewin.GAME_WIN_POLICY, title=policy["game_window_title"], exes=policy["game_exes"])
    return gamewin.game_rect(pol)


def _is_game_process(hwnd, policy):
    """Title 'Deadlock' must belong to the game's exe (not e.g. a browser tab)."""
    from .. import gamewin
    return gamewin.is_game_exe(gamewin.process_exe(hwnd), dict(gamewin.GAME_WIN_POLICY, exes=policy["game_exes"]))


def clock_roi(rect, policy=CAPTURE_POLICY):
    """(l, t, w, h) of the game area -> pixel box of the clock ROI."""
    l, t, w, h = rect
    sc = h / 1080.0
    x0, y0, x1, y1 = policy["roi_1080"]
    cx = l + w / 2
    return (round(cx + x0 * sc), round(t + y0 * sc), round(cx + x1 * sc), round(t + y1 * sc))


def resolve_region(region=None, size=None, policy=CAPTURE_POLICY):
    """None -> clock ROI of the game window (else primary screen / `size`);
    fractions (all floats <= 1.0) of the screen; or a pixel box."""
    if region is None:
        if size is not None:
            return clock_roi((0, 0) + tuple(size), policy)
        rect = game_rect(policy)
        return clock_roi(rect or ((0, 0) + screen_size()), policy)
    if all(isinstance(v, float) and 0.0 <= v <= 1.0 for v in region):
        w, h = size or screen_size()
        l, t, r, b = region
        return (round(l * w), round(t * h), round(r * w), round(b * h))
    return tuple(int(v) for v in region)


def virtual_screen():
    """(l, t, r, b) of the whole virtual desktop (all monitors), physical px."""
    make_dpi_aware()
    m = ctypes.windll.user32.GetSystemMetrics
    l, t = m(76), m(77)
    return (l, t, l + m(78), t + m(79))


def onscreen(box):
    l, t, r, b = virtual_screen()
    return box[0] >= l and box[1] >= t and box[2] <= r and box[3] <= b and \
        box[2] > box[0] and box[3] > box[1]


class _BMIH(ctypes.Structure):
    _fields_ = [("biSize", ctypes.c_uint32), ("biWidth", ctypes.c_int32),
                ("biHeight", ctypes.c_int32), ("biPlanes", ctypes.c_uint16),
                ("biBitCount", ctypes.c_uint16), ("biCompression", ctypes.c_uint32),
                ("biSizeImage", ctypes.c_uint32), ("biXPelsPerMeter", ctypes.c_int32),
                ("biYPelsPerMeter", ctypes.c_int32), ("biClrUsed", ctypes.c_uint32),
                ("biClrImportant", ctypes.c_uint32)]


_gdi_ready = False


def _gdi_init():
    global _gdi_ready
    if _gdi_ready:
        return
    vp, i, u = ctypes.c_void_p, ctypes.c_int, ctypes.c_uint
    U, G = ctypes.windll.user32, ctypes.windll.gdi32
    U.GetDC.argtypes, U.GetDC.restype = [vp], vp
    U.ReleaseDC.argtypes = [vp, vp]
    G.CreateCompatibleDC.argtypes, G.CreateCompatibleDC.restype = [vp], vp
    G.CreateCompatibleBitmap.argtypes, G.CreateCompatibleBitmap.restype = [vp, i, i], vp
    G.SelectObject.argtypes, G.SelectObject.restype = [vp, vp], vp
    G.BitBlt.argtypes = [vp, i, i, i, i, vp, i, i, ctypes.c_uint32]
    G.GetDIBits.argtypes = [vp, vp, u, u, vp, vp, u]
    G.DeleteObject.argtypes, G.DeleteDC.argtypes = [vp], [vp]
    _gdi_ready = True


def grab(box):
    """Virtual-desktop pixel box -> RGB image. GDI BitBlt of ONLY the box (any
    monitor, negative coords OK); no CAPTUREBLT, so our layered overlay window
    is never captured. Off-desktop parts come back black."""
    make_dpi_aware()
    _gdi_init()
    U, G = ctypes.windll.user32, ctypes.windll.gdi32
    l, t, r, b = box
    w, h = r - l, b - t
    sdc = U.GetDC(None)
    mdc = G.CreateCompatibleDC(sdc)
    bmp = G.CreateCompatibleBitmap(sdc, w, h)
    old = G.SelectObject(mdc, bmp)
    try:
        if not G.BitBlt(mdc, 0, 0, w, h, sdc, l, t, 0x00CC0020):   # SRCCOPY
            raise OSError("BitBlt failed")
        bi = _BMIH(40, w, -h, 1, 32, 0, 0, 0, 0, 0, 0)            # top-down BGRX
        buf = ctypes.create_string_buffer(w * h * 4)
        if G.GetDIBits(mdc, bmp, 0, h, buf, ctypes.byref(bi), 0) != h:
            raise OSError("GetDIBits failed")
        return Image.frombuffer("RGB", (w, h), buf.raw, "raw", "BGRX", 0, 1)
    finally:
        G.SelectObject(mdc, old)
        G.DeleteObject(bmp)
        G.DeleteDC(mdc)
        U.ReleaseDC(None, sdc)


def grab_full():
    """The whole virtual desktop (all monitors)."""
    return grab(virtual_screen())


def unsupported_hint(img, mask=None, loc=None):
    """Street Brawl's round timer sits in a RED pill (sample_6: median bg
    ~(187,38,32)); the normal clock pill is dark/tinted (samples 1-5: R-max(G,B)
    <= 13). -> 'red_pill' or None. Pure."""
    mask = ink_mask(img) if mask is None else mask
    loc = locate(img, mask) if loc is None else loc
    if not loc:
        return None
    (x0, y0, x1, y1), _ = loc
    a = np.asarray(img.convert("RGB"))[y0:y1, x0:x1].reshape(-1, 3).astype(np.int16)
    bg = a[~mask[y0:y1, x0:x1].reshape(-1)]
    if len(bg) < 10:
        return None
    r, g, b = np.median(bg, axis=0)
    return "red_pill" if r >= 100 and r - max(g, b) >= 60 else None


# ---- preprocessing (pure) ------------------------------------------------------
def text_gray(img):
    """Text-likeness per pixel: min(R,G,B) minus half the saturation spread.
    The cream HUD text (~205,196,185) stays bright; team-coloured bars, the
    tinted pill and coloured scene go dark."""
    a = np.asarray(img.convert("RGB"), dtype=np.int16)
    mn, mx = a.min(axis=2), a.max(axis=2)
    return np.clip(mn - (mx - mn) // 2, 0, 255).astype(np.uint8)


def text_threshold(g):
    """Mid-level between background (median) and the text core (99.5th pct).
    Otsu alone splits 'dark pill' vs 'everything else' on busy ROIs."""
    bg, hi = np.percentile(g, 50), np.percentile(g, 99.5)
    return max(int(bg + 0.5 * (hi - bg)), otsu(g))


def otsu(g):
    hist = np.bincount(g.ravel(), minlength=256).astype(np.float64)
    total = hist.sum()
    if total == 0:
        return 128
    w0 = np.cumsum(hist)
    mu = np.cumsum(hist * np.arange(256))
    w1 = total - w0
    with np.errstate(divide="ignore", invalid="ignore"):
        between = (mu[-1] * w0 / total - mu) ** 2 / (w0 * w1 / total)
    between[~np.isfinite(between)] = 0
    return int(np.argmax(between))


def ink_mask(img, policy=CAPTURE_POLICY):
    """Bool array, True = text pixel. Text assumed lighter than background
    (Deadlock HUD); flips automatically if the 'ink' is the majority."""
    g = text_gray(img)
    ink = g > text_threshold(g)
    if ink.mean() > 0.5:
        ink = ~ink
    return ink


def has_text(mask, policy=CAPTURE_POLICY):
    f = mask.mean() if mask.size else 0.0
    return policy["min_ink_frac"] <= f <= policy["max_ink_frac"]


def runs(v):
    """Indices of True runs in a 1-D bool array -> [(start, stop), ...]."""
    d = np.diff(np.concatenate(([0], np.asarray(v).astype(np.int8), [0])))
    return list(zip(np.flatnonzero(d == 1).tolist(), np.flatnonzero(d == -1).tolist()))


def _split_wide(sub, rs, lh):
    """Tiny HUD text (8-9 px) + JPEG/AA makes neighbours touch: split runs much
    wider than a digit at the column-ink minima near the expected boundaries."""
    col = sub.sum(axis=0)
    out = []
    for c0, c1 in rs:
        w = c1 - c0
        if w <= 1.15 * lh:
            out.append((c0, c1))
            continue
        n = max(2, round(w / (0.95 * lh)))   # VALVE Pulp bold digits ~0.9 lh wide
        cuts, r = [c0], max(1, int(0.25 * lh))
        for i in range(1, n):
            x = int(c0 + i * w / n)
            lo, hi = max(cuts[-1] + 2, x - r), min(c1 - 2, x + r + 1)
            if lo >= hi:
                continue
            cuts.append(lo + int(np.argmin(col[lo:hi])))
        cuts.append(c1)
        out += [(a, b) for a, b in zip(cuts, cuts[1:]) if b - a >= 2]
    return out


def _band_glyphs(sub, policy):
    lh = sub.shape[0]
    out = []
    for c0, c1 in _split_wide(sub, runs(sub.any(axis=0)), lh):
        g = sub[:, c0:c1]
        n = int(g.sum())
        if n < 2:
            continue
        w = c1 - c0
        rows = runs(g.any(axis=1))
        narrow = w <= policy["colon_w_frac"] * lh
        if narrow and (len(rows) == 2 or (len(rows) == 1 and n <= 0.3 * w * lh
                                          and rows[0][1] - rows[0][0] < 0.85 * lh)):
            out.append((c0, c1, ":"))
        else:
            out.append((c0, c1, "d"))
    clusters, cur = [], []
    for gl in out:
        if cur and gl[0] - cur[-1][1] > policy["gap_frac"] * lh:
            clusters.append(cur)
            cur = []
        cur.append(gl)
    return clusters + ([cur] if cur else [])


def clock_glyphs(mask, policy=CAPTURE_POLICY):
    """Find the clock token in an ink mask: the glyph cluster shaped like
    d{1,2}:dd (or d:dd:dd) whose centre is nearest the crop centre.
    -> (row0, row1, [(c0, c1, 'd'|':'), ...]) or None."""
    if mask.size == 0 or not mask.any():
        return None
    best, cx = None, mask.shape[1] / 2
    # text lines from the central strip only (the clock is centred; frame
    # borders / pill edges at the sides would otherwise glue rows together)
    q = mask.shape[1] // 4 if mask.shape[1] >= 40 else 0
    for a, b in runs(mask[:, q:mask.shape[1] - q].any(axis=1)):
        if b - a < policy["min_line_px"] or b - a > 0.8 * mask.shape[0]:
            continue
        for cl in _band_glyphs(mask[a:b], policy):
            shape = "".join(k for _, _, k in cl)
            if shape not in ("d:dd", "dd:dd", "d:dd:dd"):
                continue
            if any(k == "d" and c1 - c0 > 1.25 * (b - a) for c0, c1, k in cl):
                continue                      # merged glyphs
            dist = abs((cl[0][0] + cl[-1][1]) / 2 - cx)
            if best is None or dist < best[0]:
                best = (dist, a, b, cl)
    return None if best is None else best[1:]


def locate(img, mask=None, policy=CAPTURE_POLICY):
    """-> (box in img px around the clock text with a margin, line height) or None."""
    mask = ink_mask(img) if mask is None else mask
    found = clock_glyphs(mask, policy)
    if found is None:
        return None
    a, b, cl = found
    lh = b - a
    mx, my = max(2, int(0.6 * lh)), max(2, int(0.4 * lh))
    return (max(0, cl[0][0] - mx), max(0, a - my),
            min(img.width, cl[-1][1] + mx), min(img.height, b + my)), lh


def preprocess(img, policy=CAPTURE_POLICY, mode="bin", loc=None):
    """Crop image -> L image for Windows OCR: clock text localized, upscaled to
    ~target_cap_px, dark text on white, padded. Upscale BEFORE thresholding so
    glyph edges stay smooth. Falls back to the whole crop if not localized."""
    loc = locate(img, policy=policy) if loc is None else loc
    lh = 9
    if loc:
        box, lh = loc
        img = img.crop(box)
    k = max(2, min(policy["max_upscale"], round(policy["target_cap_px"] / max(lh, 1))))
    g = Image.fromarray(text_gray(img))
    g = g.resize((g.width * k, g.height * k), Image.BICUBIC)
    a = np.asarray(g)
    th = text_threshold(a)
    ink = a > th
    if ink.mean() > 0.5:
        ink = ~ink
        a = 255 - a
    if mode == "gray":
        lo, hi = np.percentile(a, 5), np.percentile(a, 99.5)
        v = np.clip((a.astype(np.float32) - lo) / max(hi - lo, 1) * 255, 0, 255)
        out = Image.fromarray((255 - v).astype(np.uint8), "L")
    else:
        out = Image.fromarray(np.where(ink, 0, 255).astype(np.uint8), "L")
    return ImageOps.expand(out, border=policy["pad_px"], fill=255)
