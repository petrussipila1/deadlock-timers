"""Box route drawn straight onto Deadlock's own minimap.

A second click-through, per-pixel-alpha window sits exactly over the in-game minimap
(geometry from detect/geometry.py, the same fit the lane detector uses), so the
route's numbered stops appear on the live map, next to your own hero icon.
Camps / Sinner's Sacrifice on a respawn timer are drawn there too, ALL match (the route only
during laning): the game's OWN minimap icon for that camp (game_icons, read from the install)
at the game's size and spot, on a dark dial that fills clockwise as the respawn approaches;
digits only in the last minute; the dial is coloured by urgency band (cream far, yellow < 60 s, amber + glow
< 20 s, green flash on spawn; quiet = no glow/flash when the relevance model says it is not card-worthy).
Nothing else is drawn there: transparent everywhere except the markers.
"""
import ctypes
import math

from PIL import Image, ImageDraw, ImageFilter

from .detect.geometry import minimap_square, world_to_minimap
from .hud_render import CARD, Painter, font

MM_POLICY = {"version": "2026-11-29d", "ss": 3, "stop_r": 6.5, "first_r": 7.5, "line_w": 2.2, "halo": 2.0,
             "taken_r": 2.2, "pad": 12,
             # ---- camp cooldown markers (px @1080p, x the HUD scale). player feedback 2026-11-29: "why does a Sinner's
             # cooldown look like a tier 1?" -> the marker IS the game's own minimap icon for that camp
             # (game_icons: neutral_small/medium/large/vault), at the game's size and spot, on a cooldown dial.
             "camp_game_box": 21.0,        # the game's 24-panorama-px .map_button.neutral box as drawn @1080p:
                                           # measured on calib shots (glyph 20/64 of the box = 6-7 px wide;
                                           # medium 6x9, large 6x12, Sinner's 6x8 px)
             "camp_dx": 0.6, "camp_dy": -0.7,   # game icon centre vs minimap_square projection, median of 29
                                                # camps over 2 calib shots (team 1, 1080p)
             "camp_disc_r": 7.5,           # cooldown dial behind the icon: covers the game's glyph + 1 px
             "camp_plate_r": 7.5, "camp_plate_corner": 2.6,   # Sinner's: rounded-square dial (own silhouette)
             "camp_ink": (10, 12, 8, 205),                     # dial background (contrast on any map colour)
             "camp_wipe_rgb": (255, 239, 215),                 # elapsed sector: neutral cream (no colour on
             "camp_wipe_a": 62, "camp_rim_a": 235, "camp_rim_w": 1.4,  # inactive states, DESIGN Refused)
             "camp_track_a": 40,           # faint full rim: the dial's extent before it fills
             "camp_wait_icon_a": 0.78, "camp_wait_sat": 0.35,  # waiting: the game icon dimmed + desaturated
             "camp_text_below_s": 60,      # countdown digits only inside the last minute (attention budget)
             "camp_text_px": 9.5,          # countdown (Valve Pulp bold), seconds only: "45"
             "camp_text_dy": 11.0,         # countdown centre below the dial centre
             "camp_text_a": 215,
             "camp_ring_r": 9.4, "camp_ring_w": 1.5, "camp_glow_blur": 2.6,   # amber warn ring + glow
             "flash_s": 2.0, "flash_r": (7.5, 15.0),                          # green spawn flash
             "flash_frame_s": 0.2,         # flash re-render cadence (else at most 1 Hz)
             "wipe_steps": 120,            # ring-only state re-renders on wipe steps (3 deg), not every second
             # ---- urgency colour bands (player feedback 2026-11-29: "make the timers on map have color cues to make
             # visualizing easier"). The cue lives in the DIAL (elapsed sector + rim + digits); the game's icon
             # is never recoloured (only dimmed/desaturated while waiting). Bands by time to spawn:
             #   far  > 60 s : neutral cream (inactive state - DESIGN "no colour on inactive states")
             #   soon <= 60 s: butter yellow - "start walking soon" (~60 s crosses the map); paler and less
             #                 saturated than York's lane yellow #F1CC30 so it never reads as a lane line
             #   warn <= 20 s: the card's amber accent + glow ring (same meaning as an amber card row)
             #   flash       : the card's "now" green, a 2 s expanding ring on spawn
             # No red (DESIGN palette: red = a problem you can fix). No per-class hue: Haunts vs Sinner's
             # already differ by the game's icon AND the dial silhouette (disc vs rounded square); a class
             # hue would collide with the urgency hues, and urgency is what a glance needs.
             "camp_bands": (("warn", 20), ("soon", 60)),   # remaining <= s -> band (checked in order)
             "band_rgb": {"far": (255, 239, 215), "soon": (246, 226, 140), "warn": (242, 181, 68),
                          "flash": (112, 248, 193)},
             "band_wipe_a": {"far": 62, "soon": 84, "warn": 96, "flash": 96},
             "band_text_a": {"far": 215, "soon": 240, "warn": 255}}

GWL_EXSTYLE = -20
EX = 0x80000 | 0x20 | 0x80 | 0x8 | 0x08000000   # LAYERED | TRANSPARENT | TOOLWINDOW | TOPMOST | NOACTIVATE


def render_route(m, team, radius, square, s, pol=MM_POLICY):
    """-> (RGBA image, (left, top) screen position) for the route markers."""
    cx, cy, L = square
    pad = pol["pad"] * s
    left, top = cx - L / 2 - pad, cy - L / 2 - pad
    size = int(L + 2 * pad)
    k = pol["ss"]
    im = Image.new("RGBA", (size * k, size * k), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)

    def P(pt):
        x, y = world_to_minimap(pt[0], pt[1], team, radius, square)
        return ((x - left) * k, (y - top) * k)
    ink = (10, 12, 8, 235)
    brand = CARD["brand"] + (255,)
    cream = CARD["text"] + (255,)
    for q in m.get("taken", []):
        x, y = P(q)
        r = pol["taken_r"] * s * k
        d.ellipse([x - r, y - r, x + r, y + r], fill=(160, 152, 136, 200), outline=ink, width=max(1, int(s * k)))
    mode = m.get("mode", "route")
    if mode == "route":              # lane -> stops -> lane
        pts = [P(m["anchor"])] + [P(q) for q in m.get("trip", [])] + [P(m["anchor"])]
    elif mode == "chain":            # the next legs only, revealed as you proceed (route_view.RV_POLICY)
        from .route_view import RV_POLICY
        pts = [P(q) for q in m.get("trip", [])[:RV_POLICY.get("chain_draw_legs", 99)]]
    else:                            # nearby: no order, no line
        pts = []
    if len(pts) >= 2 and m.get("trip"):
        w = pol["line_w"] * s * k
        d.line(pts, fill=ink, width=int(w + 2 * pol["halo"] * s * k), joint="curve")      # halo for contrast
        d.line(pts, fill=brand, width=int(w), joint="curve")
    f = font("tiny", int(10 * s * k))
    for i, q in enumerate(m.get("trip", []), 1):
        x, y = P(q)
        r = (pol["first_r"] if i == 1 else pol["stop_r"]) * s * k
        halo = pol["halo"] * s * k
        d.ellipse([x - r - halo, y - r - halo, x + r + halo, y + r + halo], fill=ink)
        if i == 1:
            d.ellipse([x - r, y - r, x + r, y + r], fill=brand)
            d.text((x, y), str(i), font=f, fill=(11, 26, 16, 255), anchor="mm")
        else:
            d.ellipse([x - r, y - r, x + r, y + r], fill=(20, 24, 16, 255), outline=brand, width=max(1, int(1.5 * s * k)))
            d.text((x, y), str(i), font=f, fill=cream, anchor="mm")
    return im.resize((size, size), Image.LANCZOS), (int(round(left)), int(round(top)))


def camp_band(c, pol=MM_POLICY):
    """Urgency band: 'far' | 'soon' | 'warn' | 'flash' | None (gone). Thresholds: MM_POLICY camp_bands."""
    rem = c["remaining"]
    if rem <= 0:
        return "flash" if rem > -pol["flash_s"] else None
    for band, s in pol["camp_bands"]:
        if rem <= s:
            return band
    return "far"


def camp_state(c, pol=MM_POLICY):
    """'wait' | 'warn' | 'flash' | None (gone) for a View.camp_map camp entry (far + soon = wait)."""
    b = camp_band(c, pol)
    return None if b is None else ("wait" if b in ("far", "soon") else b)


def wipe_fraction(c):
    """Elapsed share of the respawn, 0..1 (the dial fills as the camp comes back). None without a period."""
    per = c.get("period")
    if not per or per <= 0:
        return None
    return min(1.0, max(0.0, 1.0 - c["remaining"] / per))


def show_text(c, st, pol=MM_POLICY):
    """Digits only in the last minute (or the warn window): further out a number is not a move, the dial
    already says 'about how far', and a dozen m:ss labels were the noisiest pixels on the minimap."""
    return st == "warn" or (st == "wait" and c["remaining"] <= pol["camp_text_below_s"])


def camps_sig(camps, pol=MM_POLICY):
    """What is visible, quantised: countdown seconds while digits show (<= 1 Hz), wipe steps on the
    ring-only dial, flash frames while flashing. Also keyed on the icon set (game art loading late)."""
    from . import game_icons
    out = []
    for c in camps or ():
        st = camp_state(c, pol)
        if st is None:
            continue
        if st == "flash":
            q = int(-c["remaining"] / pol["flash_frame_s"])
        elif show_text(c, st, pol):
            q = math.ceil(c["remaining"] - 1e-6)
        else:
            f = wipe_fraction(c)
            q = ("w", None if f is None else int(f * pol["wipe_steps"]))
        out.append((c["raw"], c["rule"], camp_band(c, pol), bool(c.get("quiet")), q))
    return (game_icons.generation(), tuple(out)) if out else ()


def _desat(im, sat, alpha):
    from PIL import ImageEnhance
    out = ImageEnhance.Color(im).enhance(sat)
    a = out.getchannel("A").point(lambda v: int(v * alpha))
    out.putalpha(a)
    return out


def fallback_icon(rule, px, color):
    """No game art: a vector redraw of the game's own design (same shapes, same proportions), so the
    marker still reads as that camp. px = the game's button box; the glyph spans 20/64 of it."""
    from PIL import Image, ImageDraw
    n = 4
    S = max(4, int(round(px * n)))
    im = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    u = S / 64.0                                     # texture units
    col = tuple(color[:3]) + (255,)
    edge = (10, 12, 8, 255)
    cx = 32 * u
    def tri(y0, y1):
        d.polygon([(cx, y0 * u), (cx + 10 * u, y1 * u), (cx - 10 * u, y1 * u)], fill=col, outline=edge)
    def bar(y0):
        d.rounded_rectangle([cx - 10 * u, y0 * u, cx + 10 * u, (y0 + 5) * u], radius=1.2 * u, fill=col, outline=edge)
    if rule == "small":
        tri(22, 39)
    elif rule == "medium":
        tri(19, 36); bar(39)
    elif rule == "large":
        tri(15, 32); bar(35); bar(43)
    elif rule == "sinner":                       # the game's vault: rounded square with a ring
        d.rounded_rectangle([cx - 10 * u, 20 * u, cx + 10 * u, 43 * u], radius=4 * u, fill=col, outline=edge)
        r1, r0 = 6 * u, 3.2 * u
        d.ellipse([cx - r1, 31.5 * u - r1, cx + r1, 31.5 * u + r1], fill=edge)
        d.ellipse([cx - r0, 31.5 * u - r0, cx + r0, 31.5 * u + r0], fill=col)
    else:
        d.ellipse([cx - 8 * u, 24 * u, cx + 8 * u, 40 * u], fill=col, outline=edge)
    return im.resize((max(1, int(round(px))),) * 2, Image.LANCZOS)


GAME_NEUTRAL_RGB = (137, 171, 157)      # the game's own Haunt icon colour (neutral_*_psd texels)


def camp_icon(rule, px):
    """The game's own minimap icon for this camp in its button box of px, else the vector fallback."""
    from . import game_icons
    im = game_icons.raw_box(rule, px)
    return im if im is not None else fallback_icon(rule, px, GAME_NEUTRAL_RGB)


def draw_camps(im, camps, team, radius, square, s, left, top, pol=MM_POLICY):
    """Composite camp cooldown markers onto `im` (RGBA, screen px offset left/top).

    Each marker = the game's own icon for that camp (dimmed + desaturated while waiting, full colour in
    the warn window / on spawn) at the game's size and spot, over a dark dial that fills clockwise from
    12 o'clock as the respawn approaches (Sinner's: a rounded-square dial, its own silhouette). Digits
    only inside the last minute; the dial's colour is the urgency band (MM_POLICY camp_bands: cream far,
    yellow < 60 s, amber + glow < 20 s, green flash on spawn). A QUIET camp (relevance model: on the map but
    not worth a card row) keeps its band colours but never glows or flashes."""
    vis = [(c, camp_state(c, pol)) for c in camps or ()]
    vis = [(c, st) for c, st in vis if st is not None]
    if not vis:
        return im
    W, H = im.size
    p = Painter(W / s, H / s, s)                          # supersampled canvas (k = s * ss)
    glow = Image.new("RGBA", p.im.size, (0, 0, 0, 0))
    gd = ImageDraw.Draw(glow)
    k = p.k
    amber, green, cream = CARD["accent"], CARD["now"], CARD["text"]
    f = font("row_b", max(6, round(pol["camp_text_px"] * k)))
    for c, st in vis:
        band, quiet = camp_band(c, pol), bool(c.get("quiet"))
        if quiet and band == "flash":
            band = "far"                  # quiet: a full cream dial for the flash window, no green, no ring
        x, y = world_to_minimap(c["x"], c["y"], team, radius, square)
        X, Y = (x + pol["camp_dx"] * s - left) * k / s, (y + pol["camp_dy"] * s - top) * k / s
        sinner = c["rule"] == "sinner"
        R = (pol["camp_plate_r"] if sinner else pol["camp_disc_r"]) * k
        box = [X - R, Y - R, X + R, Y + R]
        # dial: dark plate, faint track, elapsed sector (cream, low alpha) + crisp rim arc
        T = int(math.ceil(2 * R)) + 4
        dial = Image.new("RGBA", (T, T), (0, 0, 0, 0))
        dd = ImageDraw.Draw(dial)
        o = (T - 2 * R) / 2
        lb = [o, o, o + 2 * R, o + 2 * R]
        mask = Image.new("L", (T, T), 0)
        md = ImageDraw.Draw(mask)
        if sinner:
            md.rounded_rectangle(lb, radius=pol["camp_plate_corner"] * k, fill=255)
        else:
            md.ellipse(lb, fill=255)
        dd.rectangle([0, 0, T, T], fill=pol["camp_ink"])
        fr = wipe_fraction(c) if st != "flash" else 1.0
        wc = tuple(pol.get("band_rgb", {}).get(band, pol["camp_wipe_rgb"]))
        wa = pol["camp_wipe_a"] if band == "far" else pol.get("band_wipe_a", {}).get(band, pol["camp_wipe_a"])
        if fr:
            big = [o - R, o - R, o + 3 * R, o + 3 * R]    # pie larger than the plate: the mask clips it
            dd.pieslice(big, -90, -90 + 360 * fr, fill=wc + (wa,))
        rim = Image.new("RGBA", (T, T), (0, 0, 0, 0))
        rd = ImageDraw.Draw(rim)
        rw = max(1, round(pol["camp_rim_w"] * k))
        inner = Image.new("L", (T, T), 0)
        idr = ImageDraw.Draw(inner)
        ib = [o + rw, o + rw, o + 2 * R - rw, o + 2 * R - rw]
        if sinner:
            idr.rounded_rectangle(ib, radius=max(0, pol["camp_plate_corner"] * k - rw), fill=255)
        else:
            idr.ellipse(ib, fill=255)
        ring = Image.eval(inner, lambda v: 255 - v)       # rim band = plate minus inset plate
        rd.rectangle([0, 0, T, T], fill=wc + (pol["camp_track_a"],))
        if fr:
            rd.pieslice([o - R, o - R, o + 3 * R, o + 3 * R], -90, -90 + 360 * fr, fill=wc + (pol["camp_rim_a"],))
        from PIL import ImageChops
        rim.putalpha(ImageChops.multiply(rim.getchannel("A"), ring))
        dial.alpha_composite(rim)
        dial.putalpha(ImageChops.multiply(dial.getchannel("A"), mask))
        p.im.alpha_composite(dial, (round(X - T / 2), round(Y - T / 2)))
        if st == "flash" and not quiet:
            u = min(1.0, max(0.0, -c["remaining"] / pol["flash_s"]))
            r0, r1 = pol["flash_r"]
            r = (r0 + (r1 - r0) * (1 - (1 - u) ** 2)) * k
            a = int(255 * (1 - u) ** 1.5)
            gd.ellipse([X - r, Y - r, X + r, Y + r], outline=green + (a,), width=max(1, round(2.2 * k)))
            p.d.ellipse([X - r, Y - r, X + r, Y + r], outline=green + (a,), width=max(1, round(1.4 * k)))
        if st == "warn" and not quiet:
            rr = pol["camp_ring_r"] * k
            gd.ellipse([X - rr, Y - rr, X + rr, Y + rr], outline=amber + (255,), width=max(1, round(3 * k)))
            if sinner:
                q = rr - 0.5 * k
                p.d.rounded_rectangle([X - q, Y - q, X + q, Y + q], radius=(pol["camp_plate_corner"] + 1.5) * k,
                                      outline=amber + (255,), width=max(1, round(pol["camp_ring_w"] * k)))
            else:
                p.d.ellipse([X - rr, Y - rr, X + rr, Y + rr], outline=amber + (255,),
                            width=max(1, round(pol["camp_ring_w"] * k)))
        g = camp_icon(c["rule"], pol["camp_game_box"] * k)
        if st == "wait":
            g = _desat(g, pol["camp_wait_sat"], pol["camp_wait_icon_a"])
        p.im.alpha_composite(g, (round(X - g.width / 2), round(Y - g.height / 2)))
        if show_text(c, st, pol):
            rem = max(0, math.ceil(c["remaining"] - 1e-6))
            txt = str(rem) if rem < 60 else f"{rem // 60}:{rem % 60:02d}"
            ta = pol["camp_text_a"] if band == "far" else pol.get("band_text_a", {}).get(band, pol["camp_text_a"])
            tcol = tuple(pol.get("band_rgb", {}).get(band, cream)) + (ta,)
            p.d.text((X, Y + pol["camp_text_dy"] * k), txt, font=f, fill=tcol, anchor="mm",
                     stroke_width=max(1, round(1.6 * k)), stroke_fill=(10, 12, 8, 210))
    glow = glow.filter(ImageFilter.GaussianBlur(pol["camp_glow_blur"] * k))
    layer = Image.alpha_composite(glow, p.im).resize((W, H), Image.LANCZOS)
    return Image.alpha_composite(im, layer)


def camps_outside(camps, rect, team, radius, square, margin=14.0):
    """Camps whose marker (glyph + countdown, ~margin px) stays clear of screen rect (l, t, r, b)."""
    l, t, r, b = rect
    out = []
    for c in camps or ():
        x, y = world_to_minimap(c["x"], c["y"], team, radius, square)
        if not (l - margin <= x <= r + margin and t - margin <= y <= b + margin):
            out.append(c)
    return out


def render_layer(m, camps, team, radius, square, s, pol=MM_POLICY):
    """Route (if any) + camp timers -> (RGBA image, (left, top)), or None when nothing to draw."""
    has_route = bool(m) and (m.get("trip") or m.get("taken"))
    if not has_route and not camps_sig(camps, pol):
        return None
    if has_route:
        img, (left, top) = render_route(m, team, radius, square, s, pol)
    else:
        cx, cy, L = square
        pad = pol["pad"] * s
        left, top = int(round(cx - L / 2 - pad)), int(round(cy - L / 2 - pad))
        size = int(L + 2 * pad)
        img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    return draw_camps(img, camps, team, radius, square, s, left, top, pol), (left, top)


class MinimapLayer:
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
        u.SetWindowLongPtrW(self.hwnd, GWL_EXSTYLE, ex | EX)
        self.win.deiconify()
        self.surface = surface_cls(self.hwnd)
        from . import game_icons
        game_icons.start(log)                 # the game's own camp icons, decoded off the UI thread
        self._sig = None
        self._visible = False

    def update(self, m, team, radius, screen_wh, scale, opacity=255, origin=(0, 0), camps=None, avoid=None):
        """screen_wh + origin: the corner-anchored HUD frame (placement.card_layout
        'frame') in screen px - the game window, inset on 21:9 - not the primary screen.
        camps: View.camp_map['camps'] (respawn timers). Re-renders only when what is visible
        changes: countdown seconds (<= 1 Hz) or a spawn-flash frame."""
        if avoid is not None and camps:
            # the zoomed route view is capturing this screen area and our window is NOT excluded from
            # capture (hide_overlay_from_recordings off): keep our glyphs out of its pixels
            cx, cy, side = minimap_square(screen_wh[0], screen_wh[1])
            camps = camps_outside(camps, avoid, team, radius, (cx + origin[0], cy + origin[1], side))
        sig = (repr(m), camps_sig(camps), team, screen_wh, opacity, tuple(origin))
        if sig == self._sig:
            return
        self._sig = sig
        try:
            cx, cy, side = minimap_square(screen_wh[0], screen_wh[1])
            square = (cx + origin[0], cy + origin[1], side)
            out = render_layer(m, camps, team, radius, square, scale)
            if out is None:
                if self._visible:
                    self.surface.show(Image.new("RGBA", (1, 1), (0, 0, 0, 0)), 0, 0, 0)
                    self._visible = False
                return
            img, (x, y) = out
            self._visible = self.surface.show(img, x, y, opacity)
        except Exception as e:
            self.log.record("overlay", "minimap_layer_failed", error=repr(e)[:200])

    def lift(self):
        try:
            ctypes.windll.user32.SetWindowPos(ctypes.c_void_p(self.hwnd), ctypes.c_void_p(-1), 0, 0, 0, 0, 0x13)
        except Exception:
            pass
