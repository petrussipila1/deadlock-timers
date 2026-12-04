"""Zoomed real-map box route view (route_view = 'zoom', the default).

player feedback: "box routes still need serious work. Im starting to think they should have a zoomed up map
view with a little more exact lines drawn for them. Also, use the real map but capture and zoom it."

While (and only while) the card's attention policy shows a box trip, a click-through layered window
just above the minimap shows the REAL in-game minimap pixels around the trip, upscaled ~2.5-3x,
with the walking path drawn as exact nav-grid polylines (around buildings, not through them),
numbered stops with kind glyphs, and taken stops greyed. The player's own hero icon is in the
captured pixels, so it is live at the refresh rate (~5 Hz); the path starts at the player's
detected position (else the lane anchor).

Capture is read-only (GDI BitBlt of the minimap box, the same grab the detector uses). Our own
windows never end up in it: the zoom window is placed so it never overlaps the capture box (or the
minimap layer window), and both of our minimap-side windows ask Windows to be left out of screen
capture (WDA_EXCLUDEFROMCAPTURE, Win10 2004+; a refusal is logged as a failure row).

Pure geometry + rendering here (unit-tested in WSL where PIL exists); ZoomLayer is the Windows part.
"""
import ctypes
import math
import time
from functools import lru_cache

from .detect.geometry import minimap_box, minimap_square, scale, world_to_minimap

RV_POLICY = {
    "version": "rv-3",
    # window: square, px @1080p x HUD scale; right-aligned with the minimap, just above it
    "win": 250,                # player feedback: "make the big showcase of the map ... a little smaller so it doesnt fill
                               # too much screen" (was 330: ~1/3 of a 1080p screen's height above the map)
    "gap": 10,                 # px @1080p between the zoom window and our minimap-side exclusion box
    "mm_layer_pad": 12,        # minimap_layer MM_POLICY['pad']: that window reaches this far past the map
    "top_clear": 160,          # never higher than this from the game top (top bar + portraits + badges)
    # crop / zoom
    "zoom_max": 4.0,           # x the on-screen map. Trips span ~40-80 m = 30-60 minimap px (3x stacked the
                               # stops; 5.5x made hero icons fill the frame). The static map comes from the
                               # 1024 px texture (2.7x the screen map), so 4x is ~1.5x of texture: crisp.
    "margin": 9,               # minimap px (@1080p) around the trip's points
    "keep_inner": 5,           # keep the previous crop while every point stays this far inside it
    "keep_side": (0.82, 1.25),  # ... and the ideal side is within this ratio of the kept one
    # look
    "ss": 2,                   # supersampling of the overlay drawing
    "map_dim": 0.86,           # real map brightness (route pops; the map stays the map)
    "sharpen": (1.0, 70, 2),   # UnsharpMask(radius, percent, threshold) after the upscale
    "radius": 10, "border_a": 46,
    "line_w": 3.2, "halo": 2.2, "back_a": 150,       # the leg back to lane is drawn fainter
    "stop_r": 9.0, "first_r": 10.5, "badge_r": 5.6, "taken_r": 4.2,
    # player feedback: "draw the lines as i proceed in the route, otherwise crossing sections get way too confusing".
    # Chain mode draws only the next legs (you -> 1 -> 2); later boxes stay as faint small markers with no
    # line, and each break reveals the next leg.
    "chain_draw_legs": 2, "chain_faint_a": 110, "chain_faint_r": 0.62,
    "player_r": 7.5,           # start ring (detected position; the live hero icon is in the pixels)
    "num_px": 12,
    # crisp base (v2): the game's own 1024 px minimap texture instead of the 378 px screen raster
    "base": "texture",         # "texture" (crisp base + live dynamic pixels) | "capture" (v1: zoomed screen)
    # measured fit of the texture to the on-screen map (hi-pass NCC on 3 calib shots @1080p):
    # the drawn map is 2 px smaller than mm_size and its centre 1 px right/down. @1080p, x HUD scale.
    "fit_dl": -2.0, "fit_dx": 1.0, "fit_dy": 1.0,
    "street_a": 200,           # texture alpha of a street (buildings / off-map = 0)
    "pal_street": (9, 9, 8), "pal_building": (40, 44, 40),   # defaults; refit live from the capture
    "pal_every_s": 2.0, "pal_ema": 0.3,
    "dyn_t": (34, 70),         # live pixels this far (max channel) from the predicted static map are
                               # dynamic (heroes, pings, lanes, icons): smoothstep between these
    "dyn_grow": 3,
    "shade_blur": 2.0,         # capture px: blur of the live-minus-static residual (lighting only)             # MaxFilter size on the dynamic mask (icon outlines come with them)
    # refresh
    "max_duty": 0.15,          # adaptive: frame interval >= render time / this (4K ~120 ms -> ~1.25 Hz)
    "hz": 5.0,                 # every 200 ms overlay tick while shown (~20 ms/frame: 6 ms BitBlt + base)
    "player_max_from_anchor": 4500.0,   # a detected position farther than this is not "on this trip"
    # your own indicator (player feedback: "edits a smaller icon for my character"; "extract the center of the self
    # indicator and make it smaller in the zoomed up ver"). The game's self indicator (green eye in a tan
    # ring + a facing pointer) is ~22 px across @1080p with the pointer tip ~19 px out; at the zoom's ~4x
    # it was ~90 px and covered the stops around you. Each frame: its centre is found in the live capture
    # (detect.minimap.find_self_marker: green-eye centroid, near the detected position), the magnified
    # one is cut out of the live layer (static map there), and the SAME pixels (eye, ring, pointer) are
    # drawn at self_scale x native size, centred exactly on that centre.
    "self_icon": True,
    # shape, measured on 6 calib shots @1080p (median colour per 1 px ring around the green-eye centroid):
    # eye green to r 7, dark to 8, tan ring (~145,145,100) r 9-11, dark outline to 12.5; the facing pointer
    # (tan-edged dark-green triangle) reaches r ~19-20 inside about +-40 deg of its direction.
    "self_ring_r": 13.5,       # px @1080p: eye + ring + its dark outline
    "self_tip_r": 21.5,        # px @1080p: the pointer is a triangle: tip this far out along the facing ...
    "self_base_r": 12.0,       # ... its sides tangent to the ring: base corners at this radius ...
    "self_base_deg": 56.0,     # ... this many degrees either side of the facing (acos(12/21.5))
    "self_grow": 1.5,          # px @1080p: the cut reaches this far past the shape (soft drop shadow); the
                               # tighter the cut, the smaller the bite out of a hero icon under you
    "self_r": 22.5,            # px @1080p: patch / search radius (tip + grow + margin)
    "self_fill_diff": 110,     # map pixels just around the cut (4 px band: the local street / building colour,
                               # glow included) differ less than this from the static map; portraits more
    # facing = the pointer's fill: a dark green with NO red (R ~1, G 50-120, B ~0.55 G), unlike the map
    # (R ~30), hero portraits and the cream pointer edge (which hero portrait rims share). Found at the
    # true direction within ~8 deg on all 6 calib shots, incl. 3 with portraits overlapping the ring.
    "self_fill": {"r_max": 14, "g_min": 40, "bg": (0.35, 0.8)},
    "self_fill_r": (12.5, 20.5),   # px @1080p: the annulus it is searched in (outside the ring's outline)
    "self_fill_min_px": 6,     # px @1080p^2 of fill in the pointer annulus to trust a direction ...
    "self_fill_conc": 0.8,     # ... and how concentrated (mean resultant length) they must be
    "self_facing_hold_s": 1.0,  # pointer not seen this frame (covered): keep the last facing this long
    "self_scale": 1.3,         # x native minimap size in the window (1.0 = exactly as on the minimap;
                               # 1.3 reads at a glance next to the stop discs and stays ~3x smaller)
    "self_search": 34,         # px @1080p around the detected position to look for it (1 Hz -> 5 Hz:
                               # ~7 m/s is ~6 minimap px/s); not found there -> no cut, live pixels as-is
    "path_cache": 256,
}

INK = (10, 12, 8)
TEXT = (255, 239, 215)
MUTED = (169, 161, 144)
BRAND = (105, 231, 153)
ACCENT = (242, 181, 68)


# ---------------------------------------------------------------- placement
def capture_box(frame, policy=None):
    """Screen box (l, t, r, b) of the minimap pixels to grab. frame: the corner-HUD frame
    (l, t, w, h) in screen px (placement.card_layout['frame'])."""
    fl, ft, fw, fh = frame
    b = minimap_box(fw, fh) if policy is None else minimap_box(fw, fh, policy)
    return (fl + b[0], ft + b[1], fl + b[2], ft + b[3])


def minimap_square_screen(frame):
    fl, ft, fw, fh = frame
    cx, cy, L = minimap_square(fw, fh)
    return (fl + cx, ft + cy, L)


def fit_square(frame, pol=RV_POLICY):
    """(cx, cy, side) of the map as actually drawn on screen (texture-registered): the frame for
    the texture, the route and the live pixels alike."""
    cx, cy, L = minimap_square_screen(frame)
    s = scale(frame[3])
    return (cx + pol["fit_dx"] * s, cy + pol["fit_dy"] * s, L + pol["fit_dl"] * s)


def exclusion_box(frame, pol=RV_POLICY):
    """What the zoom window must never overlap: the capture box and the minimap layer window."""
    cx, cy, L = minimap_square_screen(frame)
    p = pol["mm_layer_pad"] * scale(frame[3])
    cb = capture_box(frame)
    return (min(cb[0], math.floor(cx - L / 2 - p)), min(cb[1], math.floor(cy - L / 2 - p)),
            max(cb[2], math.ceil(cx + L / 2 + p)), max(cb[3], math.ceil(cy + L / 2 + p)))


def zoom_rect(frame, pol=RV_POLICY):
    """Screen box (l, t, r, b) of the zoom window: above the minimap, right-aligned with it.
    If the screen is too short for that (top bar), left of the minimap, bottom-aligned."""
    fl, ft, fw, fh = frame
    s = scale(fh)
    side = int(round(pol["win"] * s))
    gap = int(math.ceil(pol["gap"] * s))
    ex = exclusion_box(frame, pol)
    r = min(fl + fw, ex[2])
    b = ex[1] - gap
    if b - side >= ft + pol["top_clear"] * s:
        return (r - side, b - side, r, b)
    r = ex[0] - gap
    b = min(ft + fh, ex[3])
    return (r - side, b - side, r, b)


# ---------------------------------------------------------------- crop math
def crop_for(pts, img_size, side_px, margin, prev=None, pol=RV_POLICY, inner=None):
    """Square crop (x0, y0, side) in captured-image px covering `pts` (image px) + margin,
    zoomed at most zoom_max into an output of side_px. Sticky: the previous crop is kept while
    it still fits (no 5 Hz jitter as the player walks)."""
    if not pts:
        return None
    xs, ys = [p[0] for p in pts], [p[1] for p in pts]
    bw, bh = max(xs) - min(xs), max(ys) - min(ys)
    ideal = max(bw, bh) + 2 * margin
    side = max(ideal, side_px / pol["zoom_max"])
    if prev is not None:
        x0, y0, ps = prev
        k = pol["keep_inner"] if inner is None else inner
        inside = (min(xs) >= x0 + k and max(xs) <= x0 + ps - k and min(ys) >= y0 + k and max(ys) <= y0 + ps - k)
        lo, hi = pol["keep_side"]
        if inside and lo <= side / ps <= hi:
            return prev
    cx, cy = (min(xs) + max(xs)) / 2, (min(ys) + max(ys)) / 2
    x0, y0 = cx - side / 2, cy - side / 2
    W, H = img_size
    if side <= W:                    # slide inside the captured map rather than show off-capture black
        x0 = min(max(0.0, x0), W - side)
    if side <= H:
        y0 = min(max(0.0, y0), H - side)
    return (x0, y0, side)


# ---------------------------------------------------------------- scene
class PathCache:
    """Nav-grid walking polylines, cached by (cell, cell)."""

    def __init__(self, grid, cap=RV_POLICY["path_cache"]):
        self.grid, self.cap, self._c = grid, cap, {}
        self.misses = 0          # unreachable legs (drawn straight, flagged in the scene)

    def leg(self, a, b):
        if self.grid is None:
            return [tuple(a[:2]), tuple(b[:2])], False
        key = (self.grid.to_cell(a[0], a[1]), self.grid.to_cell(b[0], b[1]))
        hit = self._c.get(key)
        if hit is None:
            pl = self.grid.path(a[:2], b[:2])
            hit = (pl, True) if pl else ([tuple(a[:2]), tuple(b[:2])], False)
            if not pl:
                self.misses += 1
            if len(self._c) >= self.cap:
                self._c.pop(next(iter(self._c)))
            self._c[key] = hit
        pl, ok = hit
        return [tuple(a[:2])] + pl[1:-1] + [tuple(b[:2])], ok


def _start(m, pol=RV_POLICY):
    a = m["anchor"]
    pl = m.get("player")
    if pl and math.hypot(pl[0] - a[0], pl[1] - a[1]) <= pol["player_max_from_anchor"]:
        return (pl[0], pl[1]), True
    return (a[0], a[1]), False


def build_scene(m, paths, pol=RV_POLICY):
    """View.map dict -> drawable scene (world coords) or None when there's no trip.
    legs: [(polyline, kind)] kind 'go' (to/between stops) | 'back' (last stop -> lane)."""
    if not m or not m.get("trip"):
        return None
    mode = m.get("mode", "route")
    start, from_player = _start(m, pol)
    trip = list(m["trip"])
    meta = list(m.get("stops") or [{}] * len(trip))
    if mode == "route":          # lane -> stops -> back to lane
        pts = [start] + [tuple(p[:2]) for p in trip] + [tuple(m["anchor"][:2])]
    elif mode == "chain":        # the next legs only (drawn as you proceed: no crossing spaghetti)
        pts = [start] + [tuple(p[:2]) for p in trip[:pol.get("chain_draw_legs", len(trip))]]
    else:                        # nearby: only the way to the nearest; the rest are choices, not an order
        pts = [start, tuple(trip[0][:2])]
    legs = []
    for i, (a, b) in enumerate(zip(pts, pts[1:])):
        pl, ok = paths.leg(a, b)
        legs.append((pl, "back" if mode == "route" and i == len(pts) - 2 else "go", ok))
    stops = []
    for i, p in enumerate(trip):
        md = meta[i] if i < len(meta) and meta[i] else {}
        stops.append({"n": i + 1 if mode != "nearby" else None, "hl": i == 0, "x": p[0], "y": p[1],
                      "faint": mode == "chain" and i >= pol.get("chain_draw_legs", len(trip)),
                      "kinds": md.get("kinds", {}),
                      "roof": bool(md.get("roof")), "tunnel": bool(md.get("tunnel")), "zone": md.get("zone", "")})
    chip = None
    if m.get("eta_s"):
        chip = f"{m['eta_s']:.0f} s trip" if mode == "route" else f"\u2248{m['eta_s']:.0f} s chain"
    return {"team": m.get("team", 0), "start": start, "from_player": from_player, "anchor": tuple(m["anchor"][:2]),
            "legs": legs, "stops": stops, "taken": [tuple(t[:2]) for t in m.get("taken", [])],
            "heals": [(h[0], h[1], bool(h[2])) for h in m.get("heals", [])],
            "eta_s": m.get("eta_s"), "mode": mode, "chip": chip}


def scene_points(scene):
    pts = [scene["start"]] + [(s["x"], s["y"]) for s in scene["stops"]]
    if scene.get("mode", "route") == "route":      # chain / nearby: the crop follows you, not the lane
        pts.append(scene["anchor"])
    for pl, _, _ in scene["legs"]:
        pts += pl
    return pts


def to_img(pt, team, radius, square, origin):
    x, y = world_to_minimap(pt[0], pt[1], team, radius, square)
    return (x - origin[0], y - origin[1])


def scene_crop(scene, radius, square, cap_box, side_px, s, prev=None, pol=RV_POLICY):
    """The crop (captured-image px) for a scene; square / cap_box in screen px."""
    o = (cap_box[0], cap_box[1])
    pts = [to_img(p, scene["team"], radius, square, o) for p in scene_points(scene)]
    size = (cap_box[2] - cap_box[0], cap_box[3] - cap_box[1])
    return crop_for(pts, size, side_px, pol["margin"] * s, prev, pol, pol["keep_inner"] * s)


def visible(card, route_view="zoom"):
    """The single gate: the zoom shows exactly when the card's attention policy shows a box trip
    (laning + a trip up now; attention.card_view puts the map in the card view only then), the
    overlay isn't hidden, the shop isn't open, and the user picked the zoom view."""
    if route_view != "zoom" or card is None or getattr(card, "hidden", False):
        return False
    if getattr(card, "shop_open", False):
        return False
    m = getattr(card, "map", None) or {}
    return bool(m.get("trip")) and bool(getattr(card, "route", None))


# ---------------------------------------------------------------- render
def _glyph(d, kind, x, y, r, col, w):
    if kind == "statue":                                   # buff box: diamond
        d.polygon([(x, y - r), (x + r, y), (x, y + r), (x - r, y)], outline=col, width=w)
    elif kind == "tough_crate":                            # tough crate: filled square
        d.rectangle([x - r * 0.72, y - r * 0.72, x + r * 0.72, y + r * 0.72], fill=col)
    else:                                                  # crate: square + lid line (card icon family)
        d.rectangle([x - r * 0.72, y - r * 0.72, x + r * 0.72, y + r * 0.72], outline=col, width=w)
        d.line([(x - r * 0.72, y - r * 0.1), (x + r * 0.72, y - r * 0.1)], fill=col, width=w)


def _main_kind(kinds):
    for k in ("statue", "tough_crate", "crate"):
        if kinds.get(k):
            return k
    return "crate"


def overlay_image(scene, crop, side_px, radius, square, cap_box, s, pol=RV_POLICY):
    """RGBA (side_px^2) with the route drawn for this crop. Pure; cached by the caller."""
    from PIL import Image, ImageDraw
    from .hud_render import font
    k = pol["ss"]
    S = side_px * k
    im = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    x0, y0, side = crop
    z = side_px / side
    o = (cap_box[0], cap_box[1])
    team = scene["team"]

    def P(pt):
        x, y = to_img(pt, team, radius, square, o)
        return ((x - x0) * z * k, (y - y0) * z * k)

    u = s * k                                               # 1 px @1080p in supersampled px
    lw, halo = pol["line_w"] * u, pol["halo"] * u
    # taken stops: small grey discs, under everything
    for q in scene["taken"]:
        x, y = P(q)
        r = pol["taken_r"] * u
        d.ellipse([x - r - u, y - r - u, x + r + u, y + r + u], fill=INK + (200,))
        d.ellipse([x - r, y - r, x + r, y + r], fill=(120, 116, 106, 210))
        d.line([(x - r * 0.6, y - r * 0.6), (x + r * 0.6, y + r * 0.6)], fill=INK + (230,), width=max(1, round(u)))
        d.line([(x - r * 0.6, y + r * 0.6), (x + r * 0.6, y - r * 0.6)], fill=INK + (230,), width=max(1, round(u)))
    # healing orbs: the game's health cross in the orb's own teal (misc-entities colour); down = grey
    for hx, hy, up in scene.get("heals", []):
        _heal(d, im, *P((hx, hy)), u, up, pol)
    # paths: halo pass for all legs, then colour pass (back leg fainter, dashed)
    for pl, kind, _ in scene["legs"]:
        pts = [P(p) for p in pl]
        if len(pts) >= 2:
            d.line(pts, fill=INK + (225 if kind == "go" else 150,), width=round(lw + 2 * halo), joint="curve")
    for pl, kind, _ in scene["legs"]:
        pts = [P(p) for p in pl]
        if len(pts) < 2:
            continue
        if kind == "go":
            d.line(pts, fill=BRAND + (255,), width=round(lw), joint="curve")
        else:
            _dashed(d, pts, TEXT + (pol["back_a"],), round(lw * 0.75), 7 * u, 5 * u)
    # start ring: the lane anchor; at your position the live (small) self indicator is drawn instead
    if not (scene["from_player"] and pol.get("self_icon")):
        sx, sy = P(scene["start"])
        start_ring(d, sx, sy, u, pol, scene["from_player"])
    # stops, last first so #1 is on top
    f = font("row_b", max(8, round(pol["num_px"] * u)))
    true = [P((st["x"], st["y"])) for st in scene["stops"]]
    radii = [(pol["first_r"] if st.get("hl", st["n"] == 1) else pol["stop_r"]) * u
             * (pol["chain_faint_r"] if st.get("faint") else 1.0) for st in scene["stops"]]
    placed = spread(true, [r + halo + 0.6 * pol["badge_r"] * u for r in radii], S, gap=3.0 * u)   # + badge room
    for (tx, ty), (x, y) in zip(true, placed):          # leader: disc pushed off its box -> exact spot
        if math.hypot(x - tx, y - ty) > 2 * u:
            d.line([(tx, ty), (x, y)], fill=INK + (230,), width=round(3.4 * u))
            d.line([(tx, ty), (x, y)], fill=TEXT + (230,), width=max(1, round(1.2 * u)))
            d.ellipse([tx - 2.2 * u, ty - 2.2 * u, tx + 2.2 * u, ty + 2.2 * u], fill=TEXT + (255,),
                      outline=INK + (255,), width=max(1, round(u)))
    for i in reversed(range(len(scene["stops"]))):
        st = scene["stops"][i]
        x, y = placed[i]
        first = st["n"] == 1
        r = radii[i]
        if st.get("faint"):                  # later in the chain: where it goes, no line, no number
            a = pol["chain_faint_a"]
            d.ellipse([x - r - halo, y - r - halo, x + r + halo, y + r + halo], fill=INK + (a,))
            d.ellipse([x - r, y - r, x + r, y + r], outline=BRAND + (a,), width=max(1, round(1.2 * u)))
            continue
        d.ellipse([x - r - halo, y - r - halo, x + r + halo, y + r + halo], fill=INK + (240,))
        if st["n"] is None:                  # nearby: no order - the box kind in the disc; nearest filled
            hl = st.get("hl")
            d.ellipse([x - r, y - r, x + r, y + r], fill=BRAND + (255,) if hl else (20, 24, 16, 255),
                      outline=BRAND + (255,), width=max(1, round(1.6 * u)))
            _glyph(d, _main_kind(st["kinds"]), x, y, r * 0.55, ((11, 26, 16) if hl else TEXT) + (255,),
                   max(1, round(1.3 * u)))
            continue
        if first:
            d.ellipse([x - r, y - r, x + r, y + r], fill=BRAND + (255,))
            d.text((x, y + 0.5 * u), str(st["n"]), font=f, fill=(11, 26, 16, 255), anchor="mm")
        else:
            d.ellipse([x - r, y - r, x + r, y + r], fill=(20, 24, 16, 255), outline=BRAND + (255,),
                      width=max(1, round(1.6 * u)))
            d.text((x, y + 0.5 * u), str(st["n"]), font=f, fill=TEXT + (255,), anchor="mm")
        # kind badge, upper right
        br = pol["badge_r"] * u
        bx, by = x + r * 0.95, y - r * 0.95
        d.ellipse([bx - br - u, by - br - u, bx + br + u, by + br + u], fill=INK + (245,))
        kind = _main_kind(st["kinds"])
        _glyph(d, kind, bx, by, br * 0.78, (BRAND if kind == "statue" else TEXT) + (255,), max(1, round(1.3 * u)))
        # level hint under the disc: roof = up chevron, tunnel = down chevron (amber: not ground level)
        if st["roof"] or st["tunnel"]:
            cy = y + r + halo + 4.5 * u
            h = 3.2 * u * (-1 if st["roof"] else 1)
            pts = [(x - 4.5 * u, cy - h / 2), (x, cy + h / 2), (x + 4.5 * u, cy - h / 2)]
            d.line(pts, fill=INK + (240,), width=round(4.2 * u), joint="curve")
            d.line(pts, fill=ACCENT + (255,), width=max(1, round(1.8 * u)), joint="curve")
    return im.resize((side_px, side_px), Image.LANCZOS)


HEAL_TEAL = (0, 255, 204)        # citadel_pickup_health_float_in_world colour (game data)


def _heal(d, im, x, y, u, up, pol=RV_POLICY):
    """One healing orb: dark disc + the game's minimap health cross (game_icons 'heal'), teal when up,
    grey when taken. Fallback when the game art can't be read: a drawn cross."""
    r = pol.get("heal_r", 6.0) * u
    col = HEAL_TEAL if up else (120, 116, 106)
    a = 255 if up else 170
    d.ellipse([x - r - u, y - r - u, x + r + u, y + r + u], fill=INK + (230 if up else 170,))
    d.ellipse([x - r, y - r, x + r, y + r], outline=col + (a,), width=max(1, round(1.3 * u)))
    try:
        from . import game_icons
        icon = game_icons.raw_box("heal", max(4, round(r * 1.25)))
    except Exception:
        icon = None
    if icon is not None:
        from PIL import Image
        mask = icon.getchannel("A")
        lum = icon.convert("L")
        from PIL import ImageChops
        mask = ImageChops.multiply(mask, lum).point(lambda v: v * a // 255)
        tint = Image.new("RGBA", icon.size, col + (255,))
        im.paste(tint, (round(x - icon.size[0] / 2), round(y - icon.size[1] / 2)), mask)
    else:
        h, w = r * 0.62, max(1, round(1.6 * u))
        d.line([(x - h, y), (x + h, y)], fill=col + (a,), width=w)
        d.line([(x, y - h), (x, y + h)], fill=col + (a,), width=w)


def start_ring(d, x, y, u, pol=RV_POLICY, live=False):
    r, halo = pol["player_r"] * u, pol["halo"] * u
    d.ellipse([x - r - halo, y - r - halo, x + r + halo, y + r + halo], outline=INK + (220,),
              width=round(2 * u + 2 * halo))
    d.ellipse([x - r, y - r, x + r, y + r], outline=(TEXT if live else MUTED) + (255,), width=max(1, round(2 * u)))


# ---------------------------------------------------------------- own indicator
def find_self(cap, s, hint=None, pol=RV_POLICY):
    """Centre (capture px) of the game's self indicator in the live capture, or None. hint: the detected
    position (capture px); only a window of self_search around it is searched (a teammate's green
    ping / a zipline elsewhere can't be taken for you). No hint = the whole capture."""
    import numpy as np
    from .detect.minimap import find_self_marker
    W, H = cap.size
    if hint is not None:
        r = pol["self_search"] * s
        box = (max(0, int(hint[0] - r)), max(0, int(hint[1] - r)), min(W, int(hint[0] + r) + 1),
               min(H, int(hint[1] + r) + 1))
        if box[2] - box[0] < 8 or box[3] - box[1] < 8:
            return None
    else:
        box = (0, 0, W, H)
    arr = np.asarray(cap.convert("RGB").crop(box))
    pos, _ = find_self_marker(arr, 1080 * s, box[:2])
    return pos


def self_facing(cap, c, s, pol=RV_POLICY):
    """Direction (radians, image axes: atan2(dy, dx)) of the self indicator's facing pointer, or None:
    angular centroid of the pointer's red-free dark-green fill in the annulus outside the ring."""
    import numpy as np
    R = pol["self_r"] * s
    x0, y0 = int(c[0] - R - 1), int(c[1] - R - 1)
    a = np.asarray(cap.convert("RGB").crop((x0, y0, x0 + int(2 * R + 3), y0 + int(2 * R + 3))), np.float32)
    yy, xx = np.mgrid[0:a.shape[0], 0:a.shape[1]].astype(np.float32)
    dx, dy = xx + 0.5 - (c[0] - x0), yy + 0.5 - (c[1] - y0)
    d = np.hypot(dx, dy)
    f = pol["self_fill"]
    r, g, b = a[..., 0], a[..., 1], a[..., 2]
    m = ((r <= f["r_max"]) & (g >= f["g_min"]) & (b >= f["bg"][0] * g) & (b <= f["bg"][1] * g)
         & (d >= pol["self_fill_r"][0] * s) & (d <= pol["self_fill_r"][1] * s))
    if m.sum() < pol["self_fill_min_px"] * s * s:
        return None
    ang = np.arctan2(dy[m], dx[m])
    cx, cy = float(np.cos(ang).mean()), float(np.sin(ang).mean())
    if math.hypot(cx, cy) < pol["self_fill_conc"]:
        return None
    return math.atan2(cy, cx)


def self_shape(dx, dy, s, facing, pol=RV_POLICY, soft=0.6, grow=0.0, ring_only=False):
    """0..1 weight of the self indicator's footprint at offsets (dx, dy) capture px from its centre (numpy
    arrays): the ring disc, plus the pointer triangle when the facing is known. Facing unknown (pointer
    not seen): the whole disc the pointer could be in, so a pointer we could not see is still cut.
    grow: px (@1080p) added all round; ring_only: the disc alone."""
    import numpy as np
    g = grow * s
    d = np.hypot(dx, dy)
    disc = np.clip((pol["self_ring_r"] * s + g - d) / soft + 0.5, 0.0, 1.0)
    if ring_only:
        return disc
    if facing is None:
        return np.clip((pol["self_tip_r"] * s + g - d) / soft + 0.5, 0.0, 1.0)
    tip = (pol["self_tip_r"] * s * math.cos(facing), pol["self_tip_r"] * s * math.sin(facing))
    b = math.radians(pol["self_base_deg"])
    rb = pol["self_base_r"] * s
    pts = [tip, (rb * math.cos(facing + b), rb * math.sin(facing + b)), (rb * math.cos(facing - b), rb * math.sin(facing - b))]
    sd = None                                   # signed distance to the (convex) triangle: max over edges
    for (ax, ay), (bx, by) in zip(pts, pts[1:] + pts[:1]):
        ex, ey = bx - ax, by - ay
        L = math.hypot(ex, ey)
        nx, ny = ey / L, -ex / L                 # outward normal for this winding (checked below)
        cx, cy = sum(p[0] for p in pts) / 3, sum(p[1] for p in pts) / 3
        if (cx - ax) * nx + (cy - ay) * ny > 0:
            nx, ny = -nx, -ny
        e = (dx - ax) * nx + (dy - ay) * ny
        sd = e if sd is None else np.maximum(sd, e)
    tri = np.clip((g - sd) / soft + 0.5, 0.0, 1.0)
    return np.maximum(disc, tri)


def spread(pts, radii, size, iters=40, gap=1.0):
    """Push overlapping discs apart (stacked boxes a few metres apart would hide each other's
    numbers). Pure: [(x, y)] + radii -> new centres, kept inside [0, size]."""
    pos = [list(p) for p in pts]
    n = len(pos)
    for _ in range(iters):
        moved = False
        for i in range(n):
            for j in range(i + 1, n):
                dx, dy = pos[j][0] - pos[i][0], pos[j][1] - pos[i][1]
                dist = math.hypot(dx, dy)
                need = radii[i] + radii[j] + gap
                if dist >= need:
                    continue
                if dist < 1e-6:
                    dx, dy, dist = math.cos(i + j), math.sin(i + j), 1.0
                push = (need - dist) / 2 + 1e-3
                ux, uy = dx / dist, dy / dist
                pos[i][0] -= ux * push
                pos[i][1] -= uy * push
                pos[j][0] += ux * push
                pos[j][1] += uy * push
                moved = True
        for k in range(n):
            pos[k][0] = min(max(radii[k], pos[k][0]), size - radii[k])
            pos[k][1] = min(max(radii[k], pos[k][1]), size - radii[k])
        if not moved:
            break
    return [tuple(p) for p in pos]


def _dashed(d, pts, fill, width, on, off):
    """Dashed polyline: dash phase measured along the whole line (continuous across vertices)."""
    period, s0 = on + off, 0.0
    for (ax, ay), (bx, by) in zip(pts, pts[1:]):
        L = math.hypot(bx - ax, by - ay)
        if L <= 1e-9:
            continue
        k = math.floor(s0 / period)
        while True:
            u0, u1 = max(s0, k * period), min(s0 + L, k * period + on)
            if k * period >= s0 + L:
                break
            if u1 > u0:
                t0, t1 = (u0 - s0) / L, (u1 - s0) / L
                d.line([(ax + (bx - ax) * t0, ay + (by - ay) * t0), (ax + (bx - ax) * t1, ay + (by - ay) * t1)],
                       fill=fill, width=width)
            k += 1
        s0 += L


TEXTURE = __import__("pathlib").Path(__file__).resolve().parent / "data" / "img" / "minimap.png"


TEX_N = 1024        # texture side (the map square)
TEX_PAD = 512       # padding around it in _texture (boxes are offset by this)


@lru_cache(maxsize=2)
def _texture(team):
    """(alpha, off-map mask) of the game's minimap texture, as seen by that team (team 1 = 180 deg).
    Off-map = transparent area connected to the border (like navgrid), drawn from the live capture."""
    from PIL import Image, ImageDraw
    a = Image.open(TEXTURE).getchannel("A")
    if team == 1:
        a = a.rotate(180)
    m = a.point(lambda v: 255 if v < 24 else 0)
    for c in ((0, 0), (a.width - 1, 0), (0, a.height - 1), (a.width - 1, a.height - 1)):
        if m.getpixel(c) == 255:
            ImageDraw.floodfill(m, c, 128)
    off = m.point(lambda v: 255 if v == 128 else 0)
    # pad so crops reaching past the map edge stay valid boxes (PIL refuses negative offsets)
    P = TEX_PAD
    ap = Image.new("L", (a.width + 2 * P, a.height + 2 * P), 0)
    ap.paste(a, (P, P))
    op = Image.new("L", ap.size, 255)
    op.paste(off, (P, P))
    return ap, op


def prewarm_textures():
    """Build both teams' texture masks (~0.5 s each: a pure-python flood fill). Run on a background
    thread at start-up, so the first trip of the match does not freeze the UI tick. Never raises."""
    try:
        for team in (0, 1):
            _texture(team)
    except Exception:
        pass


def tex_box(crop, cap_box, square, n):
    """Crop (captured-image px) -> the same area in texture px."""
    x0, y0, side = crop
    cx, cy, L = square
    l, t = cx - L / 2 - cap_box[0], cy - L / 2 - cap_box[1]
    k = n / L
    P = TEX_PAD
    return ((x0 - l) * k + P, (y0 - t) * k + P, (x0 + side - l) * k + P, (y0 + side - t) * k + P)


class MapBase:
    """Crisp zoom base: the static map from the game's texture in the live map's own colours, plus
    the LIVE capture only where it differs from that static map (heroes, your marker, pings, lane
    lines, icons). Palette refit from the capture every pal_every_s (smoothed)."""

    def __init__(self, pol=RV_POLICY):
        import numpy as np
        self.np, self.pol = np, pol
        self.pal = (np.array(pol["pal_street"], np.float32), np.array(pol["pal_building"], np.float32))
        self._pal_at = -1e18
        self._hi = None            # (key, RGB array) static base at output size

    def _static(self, team, box, size):
        """-> (RGB float array of the static map, off-map mask 0..1) for a texture box at size."""
        from PIL import Image
        np = self.np
        a, off = _texture(team)
        al = np.asarray(a.resize(size, Image.BICUBIC, box=box), np.float32)
        of = np.asarray(off.resize(size, Image.BILINEAR, box=box), np.float32) / np.float32(255)
        w = np.clip(al / self.pol["street_a"], 0.0, 1.0)[..., None]
        street, bld = self.pal
        return bld * (1 - w) + street * w, of

    def refit(self, cap, cap_box, square, team, now):
        if now - self._pal_at < self.pol["pal_every_s"]:
            return
        self._pal_at = now
        np = self.np
        from PIL import Image
        a, off = _texture(team)
        W, H = cap.size
        box = tex_box((0, 0, W), cap_box, square, TEX_N)
        box = (box[0], box[1], box[2], box[1] + (box[2] - box[0]) * H / W)
        al = np.asarray(a.resize((W, H), Image.BILINEAR, box=box), np.float32)
        of = np.asarray(off.resize((W, H), Image.BILINEAR, box=box), np.float32)
        c = np.asarray(cap.convert("RGB"), np.float32)
        st, bd = (al >= self.pol["street_a"] * 0.9) & (of < 1), (al < 8) & (of < 1)
        if st.sum() > 500 and bd.sum() > 500:
            k = self.pol["pal_ema"]
            new = (np.median(c[st], axis=0), np.median(c[bd], axis=0))
            self.pal = tuple(o * (1 - k) + n * k for o, n in zip(self.pal, new))
            self._hi = None

    def render(self, cap, cap_box, square, team, crop, side_px, dynamic=True, cut=None):
        """-> RGB PIL image (side_px^2): crisp static map + live dynamic pixels. cut: (x, y, s, facing):
        no live pixels on the self indicator's footprint (self_shape; it is drawn small by self_icon)."""
        from PIL import Image, ImageFilter
        np = self.np
        n = TEX_N
        key = (team, crop, side_px, tuple(map(tuple, self.pal)), tuple(cap_box), tuple(square))
        x0, y0, side = crop
        cs = max(8, int(round(side)))
        if self._hi is None or self._hi[0] != key:     # static parts: once per crop / palette
            box_t = tex_box(crop, cap_box, square, n)
            self._hi = (key, self._static(team, box_t, (side_px, side_px)), self._static(team, box_t, (cs, cs)))
        (hi, off_hi), (pred, off_lo) = self._hi[1], self._hi[2]
        live = np.asarray(cap.convert("RGB").resize((side_px, side_px), Image.BICUBIC,
                                                    box=(x0, y0, x0 + side, y0 + side)), np.float32)
        if not dynamic:
            m = off_hi
        else:
            # dynamic mask at capture resolution (where the live pixels are honest), then upscaled
            lo = np.asarray(cap.convert("RGB").resize((cs, cs), Image.BILINEAR,
                                                      box=(x0, y0, x0 + side, y0 + side)), np.float32)
            diff = np.abs(lo - pred).max(axis=2)
            t0, t1 = self.pol["dyn_t"]
            u = np.clip((diff - t0) / (t1 - t0), 0.0, 1.0)
            u = u * u * (3 - 2 * u)
            u = np.maximum(u, off_lo)
            mi = Image.fromarray((u * 255).astype(np.uint8)).filter(ImageFilter.MaxFilter(self.pol["dyn_grow"]))
            m = np.asarray(mi.resize((side_px, side_px), Image.BILINEAR), np.float32) / np.float32(255)
            m = np.maximum(m, off_hi)
            # the game's own lighting (vignette, vision glow) as a LOW-frequency residual on the crisp
            # static map: edges come from the texture, shading from the live map
            quiet = u < 0.5
            res = np.where(quiet[..., None], lo - pred, np.float32(0))
            if cut is not None:
                # under the cut indicator the game's lighting is unknown (its dark outline is not lighting):
                # fill it with the median residual of the street around it (lighting is low-frequency)
                zl = cs / side
                yl, xl = np.mgrid[0:cs, 0:cs].astype(np.float32)
                dx, dy = (xl + 0.5) / zl + x0 - cut[0], (yl + 0.5) / zl + y0 - cut[1]
                inside = self_shape(dx, dy, cut[2], cut[3], self.pol, grow=self.pol["self_grow"] + 2) >= 0.02
                # the map in a ring around it: near you the vision glow lifts the map well above the static
                # palette (the 'quiet' mask is nearly empty there), so a looser bound that still drops hero
                # portraits, objective icons and lane lines (> self_fill_diff off the prediction)
                near = self_shape(dx, dy, cut[2], cut[3], self.pol, grow=self.pol["self_grow"] + 6) >= 0.02
                ann = near & ~inside & (diff < self.pol["self_fill_diff"])
                local = self._local_palette(lo[ann], pred[ann]) if ann.sum() >= 12 else None
                if local is not None:            # the street / building colours right around you
                    res = np.where(inside[..., None], local(pred) - pred, res)
                else:
                    res = np.where(inside[..., None], np.float32(0), res)
            rb = Image.merge("RGB", [Image.fromarray(np.clip(res[..., i] + 128, 0, 255).astype(np.uint8))
                                     for i in range(3)]).filter(ImageFilter.GaussianBlur(self.pol["shade_blur"]))
            hi = hi + (np.asarray(rb.resize((side_px, side_px), Image.BILINEAR), np.float32) - 128)
        if cut is not None:
            z = side_px / side
            yy, xx = np.mgrid[0:side_px, 0:side_px].astype(np.float32)
            w = self_shape((xx + 0.5) / z + x0 - cut[0], (yy + 0.5) / z + y0 - cut[1], cut[2], cut[3],
                           self.pol, soft=0.8, grow=self.pol["self_grow"])
            m = np.maximum(m * (1 - w), off_hi)
        out = hi * (1 - m[..., None]) + live * m[..., None]
        return Image.fromarray(np.clip(out, 0, 255).astype(np.uint8), "RGB")


    def _local_palette(self, live, pred):
        """The street / building colours right here: per-class medians of the live pixels (class from the
        static prediction) -> f(pred array) giving the local colours, or None."""
        np = self.np
        st, bd = self.pal
        v = st - bd
        if float(v @ v) < 1.0:
            return None

        def w_of(p):
            return np.clip(((p - bd) @ v) / float(v @ v), 0.0, 1.0)
        w = w_of(pred)
        allm = np.median(live, axis=0)
        cs = np.median(live[w > 0.7], axis=0) if (w > 0.7).sum() >= 4 else allm
        cb = np.median(live[w < 0.3], axis=0) if (w < 0.3).sum() >= 4 else allm
        return lambda p: (cb + w_of(p)[..., None] * (cs - cb)).astype(np.float32)

    def self_patch(self, cap, cap_box, square, team, centre, s, facing, out_px):
        """The live self indicator as a small RGBA image (out_px^2), centred on `centre` (capture px):
        the eye + ring disc whole; the pointer wedge where the live pixels differ from the static map
        (its tan edge and dark-green fill, not the street behind it)."""
        from PIL import Image, ImageFilter
        np = self.np
        r = self.pol["self_r"] * s
        n = max(4, int(math.ceil(2 * r + 2)))
        x0, y0 = centre[0] - n / 2, centre[1] - n / 2
        k = 4                                                   # sub-pixel: sample the patch at 4x first
        N = n * k
        live = cap.convert("RGB").resize((N, N), Image.BICUBIC, box=(x0, y0, x0 + n, y0 + n))
        pred, _ = self._static(team, tex_box((x0, y0, n), cap_box, square, TEX_N), (N, N))
        diff = np.abs(np.asarray(live, np.float32) - pred).max(axis=2)
        t0, t1 = self.pol["dyn_t"]
        u = np.clip((diff - t0) / (t1 - t0), 0.0, 1.0)
        u = u * u * (3 - 2 * u)
        dyn = np.asarray(Image.fromarray((u * 255).astype(np.uint8)).filter(ImageFilter.MaxFilter(5))
                         .filter(ImageFilter.GaussianBlur(0.5 * k)), np.float32) / 255
        yy, xx = np.mgrid[0:N, 0:N].astype(np.float32)
        dx, dy = (xx + 0.5) / k - n / 2, (yy + 0.5) / k - n / 2
        ring = self_shape(dx, dy, s, None, self.pol, soft=0.5, ring_only=True)
        # pointer: its triangle (grown 1 px for the antialiased edge), only where it differs from the map
        a = ring if facing is None else np.maximum(ring, self_shape(dx, dy, s, facing, self.pol, soft=0.5, grow=1.0)
                                                     * np.maximum(dyn, ring))
        im = live.convert("RGBA")
        im.putalpha(Image.fromarray((a * 255).astype(np.uint8)))
        return im.convert("RGBa").resize((out_px, out_px), Image.LANCZOS).convert("RGBA")


def self_icon(base, cap, cap_box, square, team, crop, side_px, s, hint=None, pol=RV_POLICY):
    """-> (cut, (patch RGBA, (left, top) in window px)) or (None, None) when the indicator isn't found.
    cut feeds MapBase.render; the patch is pasted on top of the route overlay."""
    if not pol.get("self_icon") or base is None:
        return None, None
    c = find_self(cap, s, hint, pol)
    if c is None:
        return None, None
    x0, y0, side = crop
    z = side_px / side
    r = pol["self_r"] * s
    cx, cy = (c[0] - x0) * z, (c[1] - y0) * z
    if not (-r * z <= cx <= side_px + r * z and -r * z <= cy <= side_px + r * z):
        return None, None                                       # not in this crop
    facing = self_facing(cap, c, s, pol)
    now = time.monotonic()
    last = getattr(base, "_facing", None)
    if facing is not None:
        base._facing = (facing, now)
    elif last is not None and now - last[1] <= pol["self_facing_hold_s"]:
        facing = last[0]                                        # pointer covered this frame: keep it
    n = max(4, int(math.ceil(2 * r + 2)))
    out = max(4, int(round(n * pol["self_scale"])))
    patch = base.self_patch(cap, cap_box, square, team, c, s, facing, out)
    return (c[0], c[1], s, facing), (patch, (int(round(cx - out / 2)), int(round(cy - out / 2))))


def self_hint(scene, radius, square, cap_box):
    """Detected position (capture px) when the scene starts at the player, else None."""
    if not scene or not scene.get("from_player"):
        return None
    return to_img(scene["start"], scene["team"], radius, square, (cap_box[0], cap_box[1]))


@lru_cache(maxsize=4)
def _frame_layers(side_px, s, radius, border_a):
    """Rounded-corner alpha mask + hairline border for a window side (built once per size)."""
    from PIL import Image, ImageDraw
    k = 3
    mask = Image.new("L", (side_px * k, side_px * k), 0)
    ImageDraw.Draw(mask).rounded_rectangle([0, 0, side_px * k - 1, side_px * k - 1], radius=round(radius * s * k),
                                           fill=255)
    bd = Image.new("RGBA", (side_px * k, side_px * k), (0, 0, 0, 0))
    ImageDraw.Draw(bd).rounded_rectangle([0, 0, side_px * k - 1, side_px * k - 1], radius=round(radius * s * k),
                                         outline=TEXT + (border_a,), width=max(1, round(1.2 * s * k)))
    return mask.resize((side_px, side_px), Image.LANCZOS), bd.resize((side_px, side_px), Image.LANCZOS)


def compose(mm_img, crop, overlay, side_px, s, eta_s=None, pol=RV_POLICY, base=None, me=None, chip=None):
    """Captured minimap (PIL, the capture box) or a ready base (MapBase.render) + cached overlay
    -> final RGBA window image."""
    from PIL import Image, ImageChops, ImageDraw, ImageFilter
    x0, y0, side = crop
    bg = Image.new("RGB", (side_px, side_px), INK)
    if base is None:
        box = (x0, y0, x0 + side, y0 + side)
        zoomed = mm_img.convert("RGB").resize((side_px, side_px), Image.LANCZOS, box=box)
        r, pc, th = pol["sharpen"]
        zoomed = zoomed.filter(ImageFilter.UnsharpMask(radius=r * s, percent=pc, threshold=th))
    else:
        zoomed = base
    zoomed = Image.blend(bg, zoomed, pol["map_dim"])
    out = zoomed.convert("RGBA")
    out.alpha_composite(overlay)
    if me is not None:                                      # your own indicator, small, on top of the route
        patch, (px, py) = me
        layer = Image.new("RGBA", out.size, (0, 0, 0, 0))
        layer.paste(patch, (px, py))
        out.alpha_composite(layer)
    if eta_s or chip:                                       # one quiet chip: how long this trip / chain is
        from .hud_render import font
        d = ImageDraw.Draw(out)
        f = font("small_b", max(9, round(12 * s)))
        txt = chip or f"{eta_s:.0f} s trip"
        w = f.getlength(txt)
        pad = 6 * s
        d.rounded_rectangle([8 * s, 8 * s, 8 * s + w + 2 * pad, 8 * s + 20 * s], radius=round(6 * s),
                            fill=INK + (205,))
        d.text((8 * s + pad, 18 * s), txt, font=f, fill=TEXT + (235,), anchor="lm")
    mask, border = _frame_layers(side_px, round(s, 4), pol["radius"], pol["border_a"])
    out.putalpha(ImageChops.multiply(out.getchannel("A"), mask))
    out.alpha_composite(border)
    return out


def render_zoom(mm_img, cap_box, frame, scene, radius, prev_crop=None, pol=RV_POLICY, mapbase=None, dynamic=True):
    """One frame from a captured minimap image (the capture box) -> (RGBA, crop). Pure helper for
    previews/tests; ZoomLayer does the same with an overlay + base cache."""
    s = scale(frame[3])
    zr = zoom_rect(frame, pol)
    side_px = zr[2] - zr[0]
    square = fit_square(frame, pol)
    crop = scene_crop(scene, radius, square, cap_box, side_px, s, prev_crop, pol)
    ov = overlay_image(scene, crop, side_px, radius, square, cap_box, s, pol)
    base, me = None, None
    if pol["base"] == "texture":
        mapbase = mapbase or MapBase(pol)
        mapbase.refit(mm_img, cap_box, square, scene["team"], 0.0)
        cut, me = (self_icon(mapbase, mm_img, cap_box, square, scene["team"], crop, side_px, s,
                             self_hint(scene, radius, square, cap_box), pol) if dynamic else (None, None))
        base = mapbase.render(mm_img, cap_box, square, scene["team"], crop, side_px, dynamic, cut)
    return compose(mm_img, crop, ov, side_px, s, scene.get("eta_s"), pol, base, me, scene.get("chip")), crop


# ---------------------------------------------------------------- Windows layer
GWL_EXSTYLE = -20
EX = 0x80000 | 0x20 | 0x80 | 0x8 | 0x08000000   # LAYERED | TRANSPARENT | TOOLWINDOW | TOPMOST | NOACTIVATE
WDA_EXCLUDEFROMCAPTURE = 0x11


def exclude_from_capture(hwnd, log=None, what="window", on=True):
    """on: ask Windows to leave this window out of every screen capture (BitBlt, DXGI, WGC: our own
    grabs AND OBS / screen shares); off: capturable again (WDA_NONE). Win10 2004+; refusal = failure row.
    -> True when the requested state is in effect."""
    try:
        ok = bool(ctypes.windll.user32.SetWindowDisplayAffinity(ctypes.c_void_p(hwnd),
                                                                WDA_EXCLUDEFROMCAPTURE if on else 0))
    except Exception as e:
        ok = False
        if log is not None:
            log.record("overlay", "capture_exclusion_failed", what=what, error=repr(e)[:200])
        return False
    if not ok and log is not None:
        log.record("overlay", "capture_exclusion_failed", what=what, err=ctypes.GetLastError())
    return ok


class ZoomLayer:
    """Click-through, no-activate, topmost layered window with the zoomed real minimap."""

    def __init__(self, root, log, surface_cls, grid=None, grab=None, foreground=None, pol=RV_POLICY):
        import tkinter as tk
        self.log, self.pol = log, pol
        self.paths = PathCache(grid)
        if grab is None:
            from .clock_ocr.capture import grab
        if foreground is None:
            from .gamewin import game_is_foreground as foreground
        self.grab, self.foreground = grab, foreground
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
        self.excluded = False      # set by the overlay's capture policy (hide_overlay_from_recordings)
        self.win.deiconify()
        self.surface = surface_cls(self.hwnd)
        self._visible = False
        self._last = 0.0
        self._scene_key = None
        self._scene = None
        self._crop = None
        self._ov = None            # (key, overlay image)
        self.base = MapBase(pol)
        self._cb = None
        self._fails = 0
        if pol["base"] == "texture":
            import threading
            threading.Thread(target=prewarm_textures, daemon=True, name="zoom-texture").start()

    def capture_rect(self):
        """Screen rect (l, t, r, b) of the minimap area the zoom is reading right now, else None."""
        if not self._visible or self._crop is None or self._cb is None:
            return None
        x0, y0, side = self._crop
        return (self._cb[0] + x0, self._cb[1] + y0, self._cb[0] + x0 + side, self._cb[1] + y0 + side)

    def hide(self):
        if self._visible:
            try:
                from PIL import Image
                self.surface.show(Image.new("RGBA", (1, 1), (0, 0, 0, 0)), 0, 0, 0)
            except Exception:
                pass
            self._visible = False
        self._crop = None

    def update(self, card, frame, radius, route_view="zoom", opacity=255, now=None):
        """Call every overlay tick. Hides at once when the gate closes; else refreshes at <= hz."""
        try:
            if not visible(card, route_view) or not self.foreground():
                self.hide()
                return
            now = time.monotonic() if now is None else now
            interval = max(1.0 / self.pol["hz"], getattr(self, "_frame_cost", 0.0) / self.pol["max_duty"])
            if self._visible and now - self._last < interval - 0.02:
                return
            self._last = now
            t0 = time.perf_counter()
            m = card.map
            key = (repr(m), tuple(frame))
            if key != self._scene_key:
                self._scene_key, self._scene = key, build_scene(m, self.paths, self.pol)
            if self._scene is None:
                self.hide()
                return
            cb = capture_box(frame)
            self._cb = cb
            zr = zoom_rect(frame, self.pol)
            side_px = zr[2] - zr[0]
            s = scale(frame[3])
            square = fit_square(frame, self.pol)
            crop = scene_crop(self._scene, radius, square, cb, side_px, s, self._crop, self.pol)
            self._crop = crop
            okey = (self._scene_key, crop, side_px)
            if self._ov is None or self._ov[0] != okey:
                self._ov = (okey, overlay_image(self._scene, crop, side_px, radius, square, cb, s, self.pol))
            cap = self.grab(cb)
            base, me = None, None
            if self.pol["base"] == "texture":
                self.base.refit(cap, cb, square, self._scene["team"], now)
                cut, me = self_icon(self.base, cap, cb, square, self._scene["team"], crop, side_px, s,
                                    self_hint(self._scene, radius, square, cb), self.pol)
                base = self.base.render(cap, cb, square, self._scene["team"], crop, side_px, cut=cut)
            img = compose(cap, crop, self._ov[1], side_px, s, self._scene.get("eta_s"), self.pol, base, me,
                          self._scene.get("chip"))
            self._visible = self.surface.show(img, zr[0], zr[1], opacity)
            cost = time.perf_counter() - t0                 # smoothed render cost drives the frame rate
            self._frame_cost = cost if not getattr(self, "_frame_cost", 0.0) else 0.7 * self._frame_cost + 0.3 * cost
            self._fails = 0
        except Exception as e:
            self._fails += 1
            if self._fails <= 3:
                self.log.record("overlay", "zoom_layer_failed", error=repr(e)[:200])
            self.hide()

    def lift(self):
        try:
            ctypes.windll.user32.SetWindowPos(ctypes.c_void_p(self.hwnd), ctypes.c_void_p(-1), 0, 0, 0, 0, 0x13)
        except Exception:
            pass
