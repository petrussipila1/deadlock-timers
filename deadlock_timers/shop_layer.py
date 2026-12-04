"""Numbered rings over the REAL in-game shop: "1" on the top pick's card, "2" and "3" on the next buys, and a
ring on the category tab when the pick lives on another tab. the player asked whether the shop overlay
could click the item for him: no - the overlay never sends input to the game (VAC / anti-cheat hard
rule). It points; he clicks.

A click-through (WS_EX_TRANSPARENT), no-activate, per-pixel-alpha window over the game client, like
minimap_layer.py. Rings are drawn only on things the detector FOUND on screen this shop visit (tab
colour runs, item art matched by NCC) - never on a predicted position, because a ring in the wrong
place is worse than none. Transparent everywhere else; hidden when the shop closes.
"""
import ctypes

RING_POLICY = {"version": "rings-2 (2026-11-28)", "ss": 3,
               "max_rings": 3,            # picks ringed (1/2/3 = the first affordable buys in order)
               "pad": 6,                  # ring outside the found box, px @1080p
               "width": 3.0, "glow_blur": 3.0, "radius": 10,
               "badge_r": 11,             # number badge at the ring's top-left corner
               "tab_pad": 4}

GWL_EXSTYLE = -20
EX = 0x80000 | 0x20 | 0x80 | 0x8 | 0x08000000   # LAYERED | TRANSPARENT | TOOLWINDOW | TOPMOST | NOACTIVATE
TAB_NAMES = {"weapon": "weapon", "spirit": "spirit", "vitality": "vitality"}


def shop_rings(shop, picks):
    """Pure: detector shop state + picks -> [{n, kind 'item'|'tab', box (client px), name}].
    Item ring when the pick's card was found; else a tab ring when its category tab is visible and
    not the active one. Nothing for a pick that is neither (its own tab is open but the card wasn't
    found: unverified geometry must not guess)."""
    if not shop or not shop.get("open"):
        return []
    found, tabs, active = shop.get("found") or {}, shop.get("tabs") or {}, shop.get("tab")
    out, tab_rung = [], set()
    for n, pk in enumerate(picks or [], 1):
        hit = found.get(pk.get("name"))
        if hit:
            out.append({"n": n, "kind": "item", "box": list(hit["box"]), "name": pk["name"]})
            continue
        tab = TAB_NAMES.get(pk.get("slot"))
        if tab and tab != active and tab in tabs and tab not in tab_rung:
            tab_rung.add(tab)
            out.append({"n": n, "kind": "tab", "box": list(tabs[tab]), "name": pk["name"]})
    return out


def render_rings(rings, size, s, pol=RING_POLICY):
    """-> (RGBA image, (x, y) client px of its top-left) with the rings, or None when nothing to draw."""
    if not rings:
        return None
    from PIL import Image, ImageDraw, ImageFilter
    from .hud_render import CARD, font
    k = pol["ss"]
    W, H = size
    # draw only inside the union box (supersampled), then paste: full-screen supersampling is slow
    pad = (pol["pad"] + pol["badge_r"] * 2 + 8) * s
    ux0 = max(0, min(r["box"][0] for r in rings) - pad)
    uy0 = max(0, min(r["box"][1] for r in rings) - pad)
    ux1 = min(W, max(r["box"][2] for r in rings) + pad)
    uy1 = min(H, max(r["box"][3] for r in rings) + pad)
    bw, bh = int(ux1 - ux0) + 1, int(uy1 - uy0) + 1
    if bw <= 2 or bh <= 2:
        return None
    im = Image.new("RGBA", (bw * k, bh * k), (0, 0, 0, 0))
    glow = Image.new("RGBA", im.size, (0, 0, 0, 0))
    d, g = ImageDraw.Draw(im), ImageDraw.Draw(glow)
    amber = CARD["accent"] + (255,)
    ink = (14, 17, 11, 235)
    f = font("toast", int(13 * s * k))
    for r in rings:
        p = (pol["tab_pad"] if r["kind"] == "tab" else pol["pad"]) * s
        x0, y0, x1, y1 = r["box"]
        box = [(x0 - p - ux0) * k, (y0 - p - uy0) * k, (x1 + p - ux0) * k, (y1 + p - uy0) * k]
        wd = max(1, int(pol["width"] * s * k))
        rad = int(pol["radius"] * s * k)
        g.rounded_rectangle(box, radius=rad, outline=CARD["accent"] + (150,), width=wd * 3)
        d.rounded_rectangle([box[0] - wd, box[1] - wd, box[2] + wd, box[3] + wd], radius=rad + wd, outline=ink,
                            width=max(1, wd // 2))                       # dark halo: readable on beige paper
        d.rounded_rectangle(box, radius=rad, outline=amber, width=wd)
        br = pol["badge_r"] * s * k
        cx, cy = box[0] + br * 0.2, box[1] + br * 0.2
        d.ellipse([cx - br, cy - br, cx + br, cy + br], fill=amber, outline=ink, width=max(1, wd // 2))
        d.text((cx, cy), str(r["n"]), font=f, fill=(20, 14, 4, 255), anchor="mm")
    glow = glow.filter(ImageFilter.GaussianBlur(pol["glow_blur"] * s * k))
    glow.alpha_composite(im)
    part = glow.resize((bw, bh), Image.LANCZOS)
    return part, (int(ux0), int(uy0))


class ShopLayer:
    """The click-through window. update() re-renders only when the rings change."""

    def __init__(self, root, log, surface_cls):
        import tkinter as tk
        self.log = log
        self.win = tk.Toplevel(root)
        self.win.withdraw()
        self.win.overrideredirect(True)
        self.win.attributes("-topmost", True)
        self.win.geometry("1x1+0+0")
        self.win.update_idletasks()
        self.hwnd = int(self.win.wm_frame(), 16)
        u = ctypes.windll.user32
        u.GetWindowLongPtrW.restype = ctypes.c_ssize_t
        u.GetWindowLongPtrW.argtypes = [ctypes.c_void_p, ctypes.c_int]
        u.SetWindowLongPtrW.restype = ctypes.c_ssize_t
        u.SetWindowLongPtrW.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_ssize_t]
        ex = u.GetWindowLongPtrW(self.hwnd, GWL_EXSTYLE)
        u.SetWindowLongPtrW(self.hwnd, GWL_EXSTYLE, ex & ~0x80000)       # reset layered bit for ULW
        u.SetWindowLongPtrW(self.hwnd, GWL_EXSTYLE, ex | EX)              # click-through: clicks reach the game
        self.ex_style = u.GetWindowLongPtrW(self.hwnd, GWL_EXSTYLE)
        self.win.deiconify()
        self.surface = surface_cls(self.hwnd)
        self._sig = None
        self._visible = False

    def click_through(self):
        return bool(self.ex_style & 0x20) and bool(self.ex_style & 0x08000000)

    def update(self, rings, rect, scale):
        """rings: shop_rings(...) (client px); rect: game client (l, t, w, h) on screen."""
        from PIL import Image
        sig = (repr(rings), tuple(rect or ()), round(scale, 3))
        if sig == self._sig:
            return
        self._sig = sig
        try:
            out = render_rings(rings, (rect[2], rect[3]), scale) if rings and rect else None
            if out is None:
                if self._visible:
                    self.surface.show(Image.new("RGBA", (1, 1), (0, 0, 0, 0)), 0, 0, 0)
                    self._visible = False
                return
            img, (x, y) = out
            self._visible = self.surface.show(img, rect[0] + x, rect[1] + y, 255)
        except Exception as e:
            self.log.record("overlay", "shop_layer_failed", error=repr(e)[:200])

    def lift(self):
        try:
            ctypes.windll.user32.SetWindowPos(ctypes.c_void_p(self.hwnd), ctypes.c_void_p(-1), 0, 0, 0, 0, 0x13)
        except Exception:
            pass
