"""Pure screen <-> HUD <-> world geometry (no PIL, no Windows; unit-tested in WSL)."""
import math

from .policy import DETECT_POLICY


def scale(h):
    return h / 1080.0


def is_wide(w, h, policy=DETECT_POLICY):
    """True when Deadlock lays the HUD out as 21:9 (.AspectRatio21x9)."""
    return h > 0 and w / h >= policy["hud_wide_aspect"]


def hud_frame(w, h, clamp=True, policy=DETECT_POLICY):
    """(x0, width) of the frame the corner-anchored HUD (minimap, souls, items) lives in,
    in client px. Full width unless ultrawide with the game's 'Inset HUD for 21x9' on:
    then a centred 1920-panorama-px (16:9) frame."""
    if clamp and is_wide(w, h, policy):
        fw = min(w, policy["hud_clamp_w"] * scale(h))
        return (w - fw) / 2.0, fw
    return 0.0, float(w)


def slot_centers(w, h, policy=DETECT_POLICY):
    """Screen x of the 12 top-bar portrait slots, left to right: 0-5 = own team
    (left half), 6-11 = enemy team."""
    s, cx = scale(h), w / 2.0
    half, sw, n = policy["topbar_half_width"], policy["slot_w"], policy["slots_per_team"]
    left = [cx + s * (-half + sw / 2 + sw * k) for k in range(n)]
    right = [cx + s * (half - sw / 2 - sw * (n - 1 - k)) for k in range(n)]
    return left + right


def topbar_box(w, h, policy=DETECT_POLICY):
    """Pixel box (l, t, r, b) covering all portraits + score boxes."""
    s = scale(h)
    half = policy["topbar_half_width"] + 20
    return (int(w / 2 - half * s), 0, int(math.ceil(w / 2 + half * s)),
            int(math.ceil(policy["sb_pip_y"][1] * s)) + 2)     # down to the scoreboard tell


def minimap_square(w, h, policy=DETECT_POLICY):
    """(cx, cy, side) of the full-map square on screen, px."""
    s = scale(h)
    dx, dy = policy["mm_center_from_br"]
    return (w - dx * s, h - dy * s, policy["mm_size"] * s)


def minimap_box(w, h, policy=DETECT_POLICY):
    cx, cy, L = minimap_square(w, h, policy)
    r = L / 2 + 4
    return (int(cx - r), int(cy - r), int(math.ceil(cx + r)), int(math.ceil(cy + r)))


def world_to_minimap(x, y, team, radius, square):
    """World (x, y) -> screen px on the in-game minimap. The minimap is drawn with
    your own base at the bottom: Hidden King (team 0) = world north up; Archmother
    (team 1) = rotated 180 deg ('invert_map')."""
    cx, cy, L = square
    u, v = 0.5 + x / (2 * radius), 0.5 - y / (2 * radius)
    if team == 1:
        u, v = 1 - u, 1 - v
    return (cx + (u - 0.5) * L, cy + (v - 0.5) * L)


def minimap_to_world(px, py, team, radius, square):
    cx, cy, L = square
    u, v = 0.5 + (px - cx) / L, 0.5 + (py - cy) / L
    if team == 1:
        u, v = 1 - u, 1 - v
    return ((u - 0.5) * 2 * radius, (0.5 - v) * 2 * radius)


def seg_dist(px, py, ax, ay, bx, by):
    dx, dy = bx - ax, by - ay
    L2 = dx * dx + dy * dy
    t = 0.0 if L2 == 0 else max(0.0, min(1.0, ((px - ax) * dx + (py - ay) * dy) / L2))
    return math.hypot(px - (ax + t * dx), py - (ay + t * dy))


def lane_distances(x, y, lane_paths):
    """{lane: min distance from (x, y) to that lane's zipline polyline} (world units)."""
    out = {}
    for name, pl in lane_paths.items():
        d = float("inf")
        for a, b in zip(pl, pl[1:]):
            d = min(d, seg_dist(x, y, a[0], a[1], b[0], b[1]))
        out[name] = d
    return out


def nearest_lane(x, y, lane_paths, policy=DETECT_POLICY):
    """-> (lane or None, distance). None when too far from every lane or when
    two lanes are about equally near (bases / mid where lanes converge)."""
    ds = sorted(lane_distances(x, y, lane_paths).items(), key=lambda t: t[1])
    if not ds:
        return None, float("inf")
    (lane, d0), d1 = ds[0], (ds[1][1] if len(ds) > 1 else float("inf"))
    if d0 > policy["lane_max_dist"] or d1 < policy["lane_ambiguity"] * max(d0, 1.0) \
            or d1 - d0 < policy["lane_min_gap"]:
        return None, d0
    return lane, d0
