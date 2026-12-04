"""Where the overlay card goes, for any game window (pure; unit-tested in WSL).

Reference is always the GAME WINDOW's client rect (windowed / borderless, any
monitor), never the primary screen. Deadlock's Panorama HUD scales by height
(s = H/1080) and anchors like this (build 6882 styles, see detect/policy.py):
  * top bar: centred, portraits span W/2 +- 650*s (incl. art overhang), ~150*s tall
    with level badges + spectate eyes;
  * lower-left HUD (stats, souls, items): bottom ~380*s of the HUD frame's left side;
  * on 21:9 with 'Inset HUD for 21x9', the corner HUD moves into a centred 16:9 frame.
The card sits top-left of the HUD frame, beside the top bar when there is room
(16:9 and wider); on narrower screens (16:10, 4:3) the top bar reaches further left,
so the card drops below the portraits instead of covering them.
"""
import math

from .detect.geometry import hud_frame, is_wide, scale

# card box in 1080p reference px (hud_render.CARD reads these: one source of truth)
CARD_BOX = {"width": 286, "shadow": 10}

PLACEMENT_POLICY = {
    "version": "place-1",
    "topbar_clear": 650,      # W/2 - this*s = left edge of the top bar (detect topbar_half_width + 20)
    "below_topbar_y": 150,    # first free y under portraits + level badges + spectate eyes
    "bottom_hud": 380,        # lower-left HUD reach above the bottom edge, measured on 1080p calib
                              # shots: stat icons top ~310 + a 40 px buff-icon row + margin
                              # (#hudBacker is 450 tall but invisible, opacity 0)
    "lower_left_w": 540,      # ... and width: item grid item_cols x item_pitch from x=26 (detect policy)
    "min_card_s": 0.75,       # never render the card smaller than this (legibility)
    "fit_min_frac": 0.8,      # a too-tall card may shrink to this share of its scale, no further
}


def aspect_name(w, h):
    """Human label of the screen shape (for the control center / logs)."""
    if h <= 0:
        return "?"
    a = w / h
    if is_wide(w, h):
        return "32:9" if a >= 3.2 else "21:9"
    for name, r in (("16:9", 16 / 9), ("16:10", 1.6), ("5:4", 1.25), ("4:3", 4 / 3)):
        if abs(a - r) < 0.03:
            return name
    return f"{a:.2f}:1"


def card_layout(rect, ui_x=6, ui_y=24, clamp=True, policy=PLACEMENT_POLICY, box=CARD_BOX):
    """rect: game client (l, t, w, h) in screen px -> dict:
        x, y      screen px of the card body's top-left (the image adds the shadow margin)
        s         card render scale
        max_h     tallest card body (px at scale s) that stays clear of the lower-left HUD
        mode      'beside' (left of the top bar) | 'below' (under the portraits)
        frame     corner-HUD frame (l, t, w, h) in screen px
        hud_s     the game's HUD scale H/1080
    """
    l, t, w, h = rect
    hs = scale(h)
    cs = max(policy["min_card_s"], hs)
    hx, _hw = hud_frame(w, h, clamp)
    x = hx + ui_x * hs
    right = x + (box["width"] + box["shadow"]) * cs
    if right <= w / 2.0 - policy["topbar_clear"] * hs:
        mode, y = "beside", ui_y * hs
    else:
        mode, y = "below", max(ui_y, policy["below_topbar_y"]) * hs
    y = math.ceil(y) if mode == "below" else round(y)          # never a pixel into the portraits
    max_h = max(0.0, math.floor(h - policy["bottom_hud"] * hs - y))
    return {"x": int(round(l + x)), "y": int(t + y), "s": cs, "max_h": max_h, "mode": mode,
            "frame": (int(round(l + hx)), t, int(round(_hw)), h), "hud_s": hs}


def fit_scale(layout, body_h, policy=PLACEMENT_POLICY):
    """Scale to re-render a card whose body is body_h px tall (at layout['s']) so it
    clears the lower-left HUD; never below fit_min_frac of the base scale. None = fits."""
    s, room = layout["s"], layout["max_h"]
    if body_h <= room or body_h <= 0:
        return None
    return max(s * policy["fit_min_frac"], s * room / body_h)


def overlaps(a, b):
    """Two (l, t, r, b) boxes intersect."""
    return a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3]


def hud_obstacles(rect, clamp=True, policy=PLACEMENT_POLICY):
    """Screen boxes (l, t, r, b) of the game HUD the card must never cover."""
    l, t, w, h = rect
    hs = scale(h)
    hx, hw = hud_frame(w, h, clamp)
    tb = policy["topbar_clear"] * hs
    return {
        "topbar": (l + w / 2 - tb, t, l + w / 2 + tb, t + policy["below_topbar_y"] * hs),
        "lower_left": (l + hx, t + h - policy["bottom_hud"] * hs, l + hx + policy["lower_left_w"] * hs, t + h),
    }
