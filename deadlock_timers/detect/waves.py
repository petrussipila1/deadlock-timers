"""Live lane PUSH STATE from the minimap trooper dots (pure numpy on the minimap crop).

The minimap draws every trooper as a small disc (~5 px @1080p): cream (255, 239, 215) for your
team, red (220, 77, 48) for the enemy, on the zipline while riding and on the street below it
once they drop (research/waves.md section 4b). A riding wave is a string of up to 4 discs
exactly on the lane line.

    lut = lane_lut(team, square, box_off, crop_shape, radius)     # cached per team / HUD geometry
    dots = trooper_dots(arr, lut, h, policy, excluded=None)        # [{side, lane, dist, perp, ...}]
    st = lane_push(dots, team, mt, anchor=None, policy)            # {lane: {...}} (one frame)
    tr = PushTracker(policy); tr.observe(dots, team, mt, now)      # + hold / re-phase over frames

Conventions: `team` = YOUR team (0 Hidden King, 1 Archmother; the minimap is rotated for 1).
'own' = cream dots, 'enemy' = red dots. A dot's `dist` is measured along the lane's zipline from
ITS OWN team's base (deadlock_timers.waves convention); `front` / `meet` are from YOUR base.

What it ignores, and how (DETECT_POLICY 'wave_*', fitted on the 1080p calib shots):
  * hero icons (22 px discs, 4 px cream / red rim, portrait inside): `is_icon` - a centre within
    wave_icon_keep_out with rim colour on most of a 10 px circle and no rim colour at the centre;
    plus `shape` (the same-colour px around a dot spread in 2-D: a rim arc, an outline) and
    `busy` (a dot sits on dark ground, a portrait does not). Dots just OUTSIDE an icon are kept;
  * towers / base / shrine diamonds: `big` (a 5x5 colour core: a 5 px disc has none) and
    `dense`; enemy towers are red and own towers lane-coloured, so they only matter per colour;
  * pings, camp icons (teal), the self marker (green), lane lines (1-2 px, darker red / yellow /
    green / blue): colour + 3x3 core;
  * anything off the lanes: only px within wave_corridor_px of a zipline, and not within
    wave_base_min of either base (the bases draw cream / red shapes);
  * our own windows: `excluded(x, y)` (screen px) drops dots under them (the detector's
    set_exclusions rects; with hide_overlay_from_recordings the layers are not in the grab at all).
Known misses: troopers merged into a hero icon (a laner standing in the wave) and troopers inside
a tower diamond are not read; the counts undercount merged blobs (px / wave_core_per_dot).
Fog: troopers are drawn through fog on the minimap (enemy strings are visible near the enemy
base on every calib shot), so "no red dots" means no enemy troopers, not "unknown".
"""
import math

import numpy as np

from . import geometry as G
from .policy import DETECT_POLICY
from .. import waves as W

SIDES = ("own", "enemy")


# ---------- lane lookup table (once per team / HUD geometry) -------------------------
_LUT = {}


def lane_lut(team, square, box_off, shape, radius, policy=DETECT_POLICY, gd=None):
    """Per crop pixel: nearest lane index (-1 = none), dist0 along it (from team 0's base),
    perpendicular distance in px. Only pixels within wave_corridor_px of a zipline and not within
    wave_base_min of either base. square/box_off in the same (client or HUD) px as the crop."""
    key = (int(team), tuple(round(v, 2) for v in square), tuple(box_off), tuple(shape[:2]), radius,
           policy["version"], id(gd))
    if key in _LUT:
        return _LUT[key]
    H, Wd = shape[:2]
    names = sorted(W._gamedata(gd)["lane_paths"])
    geoms = [W.lane_geom(n, gd) for n in names]
    L = square[2]
    step_w = 0.4 * (2 * radius) / L                   # world units per 0.4 px
    corr = policy["wave_corridor_px"] * L / policy["mm_size"]     # 1080p px -> this minimap's px
    R = int(math.ceil(corr)) + 1
    oy, ox = np.mgrid[-R:R + 1, -R:R + 1]
    oy, ox = oy.ravel(), ox.ravel()
    best = np.full(H * Wd, np.inf)
    lane = np.full(H * Wd, -1, np.int8)
    dist = np.zeros(H * Wd, np.float32)
    for li, g in enumerate(geoms):
        ds = np.arange(0.0, g.length, step_w)
        pts = np.array([g.at(d)[:2] for d in ds])
        px, py = G.world_to_minimap(pts[:, 0], pts[:, 1], team, radius, square)
        px, py = np.asarray(px) - box_off[0], np.asarray(py) - box_off[1]
        cx, cy = np.round(px).astype(int), np.round(py).astype(int)
        X = cx[:, None] + ox[None, :]
        Y = cy[:, None] + oy[None, :]
        d2 = (X - px[:, None]) ** 2 + (Y - py[:, None]) ** 2
        D = np.broadcast_to(ds[:, None], X.shape)
        ok = (X >= 0) & (X < Wd) & (Y >= 0) & (Y < H) & (d2 <= corr ** 2)
        idx, d2, D = (Y * Wd + X)[ok], d2[ok], D[ok]
        order = np.lexsort((d2, idx))                  # per pixel: nearest sample first
        idx, d2, D = idx[order], d2[order], D[order]
        first = np.r_[True, idx[1:] != idx[:-1]]
        idx, d2, D = idx[first], d2[first], D[first]
        better = d2 < best[idx]
        best[idx[better]] = d2[better]
        lane[idx[better]] = li
        dist[idx[better]] = D[better]
    lane = lane.reshape(H, Wd)
    dist = dist.reshape(H, Wd)
    lens = np.array([g.length for g in geoms] + [0.0])
    end = np.minimum(dist, lens[lane] - dist)                   # lane == -1 -> lens[-1] = 0
    lane[(lane >= 0) & (end < policy["wave_base_min"])] = -1     # bases: cream / red base art
    near = lane >= 0
    wide = near.copy()                                           # + 2 px: a dot's core needs its rim
    for _ in range(2):
        wide[1:] |= wide[:-1].copy()
        wide[:-1] |= wide[1:].copy()
        wide[:, 1:] |= wide[:, :-1].copy()
        wide[:, :-1] |= wide[:, 1:].copy()
    nw = np.flatnonzero(wide)
    out = {"names": names, "geoms": geoms, "lane": lane, "near": near, "near_wide": wide,
           "nw_idx": nw, "nw_near": near.ravel()[nw], "dist0": dist,
           "perp": np.sqrt(best).reshape(H, Wd).astype(np.float32), "team": int(team),
           "box_off": tuple(box_off), "square": tuple(square), "radius": radius}
    if len(_LUT) > 8:
        _LUT.clear()
    _LUT[key] = out
    return out


# ---------- dots -------------------------------------------------------------------
def _match(pix, ref, tol):
    """pix: (n, 3) int16 -> bool (n,): every channel within tol of ref."""
    return (np.abs(pix - np.asarray(ref, np.int16)) <= tol).all(1)


def _erode3(m):
    """3x3 binary erosion (border = False)."""
    out = np.zeros_like(m)
    c = m[1:-1, 1:-1].copy()
    for dy in (0, 1, 2):
        for dx in (0, 1, 2):
            if dy != 1 or dx != 1:
                c &= m[dy:dy + m.shape[0] - 2, dx:dx + m.shape[1] - 2]
    out[1:-1, 1:-1] = c
    return out


_ICON = {}


def _icon_probe(s, p):
    """Sample offsets for the hero-icon test: candidate icon centres around a dot (inside an icon
    or on its rim) x ring samples at radius wave_icon_r +- 1.5 (the rim is ~4 px thick)."""
    key = (round(s, 3), p["wave_icon_r"], p["wave_icon_n"], p["wave_icon_keep_out"])
    if key not in _ICON:
        cs = [(0.0, 0.0)]
        for rc in (4.0, 8.0, 11.0):
            if rc > p["wave_icon_keep_out"]:
                continue
            n = max(6, int(round(2 * math.pi * rc / 4.0)))
            cs += [(rc * s * math.cos(2 * math.pi * k / n), rc * s * math.sin(2 * math.pi * k / n))
                   for k in range(n)]
        cs = np.array(cs)
        ang = np.arange(p["wave_icon_n"]) * 2 * math.pi / p["wave_icon_n"]
        rings = [np.stack([r * s * np.cos(ang), r * s * np.sin(ang)], 1)
                 for r in (p["wave_icon_r"] - 1.5, p["wave_icon_r"] + 1.5)]
        _ICON[key] = (cs, rings)
    return _ICON[key]


def is_icon(a, xs, ys, ref, s, policy=DETECT_POLICY):
    """For each (x, y) (crop px): True when it lies inside or on the rim of a hero icon of rim
    colour `ref` - some centre within wave_icon_keep_out has rim-coloured px all around it
    (>= wave_icon_frac of the circle at wave_icon_r +- 1.5) and is not itself rim-coloured (a
    portrait inside, not a filled shape). Tower diamonds are not round; dot strings cover a small
    part of a circle. Vectorised over all points."""
    p = policy
    xs, ys = np.atleast_1d(np.asarray(xs, float)), np.atleast_1d(np.asarray(ys, float))
    if not len(xs):
        return np.zeros(0, bool)
    cs, rings = _icon_probe(s, p)
    H, Wd = a.shape[:2]
    t = p["wave_rim_tol"]
    cx = xs[:, None] + cs[None, :, 0]                   # (k, c) candidate icon centres
    cy = ys[:, None] + cs[None, :, 1]
    hit = None
    for ring in rings:
        X = np.clip(np.rint(cx[..., None] + ring[:, 0]).astype(int), 0, Wd - 1)
        Y = np.clip(np.rint(cy[..., None] + ring[:, 1]).astype(int), 0, H - 1)
        m = _match(a[Y.ravel(), X.ravel(), :3].astype(np.int16), ref, t).reshape(X.shape)
        hit = m if hit is None else (hit | m)
    frac = hit.mean(2)
    Xc = np.clip(np.rint(cx).astype(int), 0, Wd - 1)
    Yc = np.clip(np.rint(cy).astype(int), 0, H - 1)
    filled = _match(a[Yc.ravel(), Xc.ravel(), :3].astype(np.int16), ref, t).reshape(Xc.shape)
    return ((frac >= p["wave_icon_frac"]) & ~filled).any(1)


def _patches(arr, xi, yi, r):
    """(k, (2r+1)^2, ...) windows of arr around each (xi, yi), edge-clamped (vectorised)."""
    H, Wd = arr.shape[:2]
    o = np.arange(-r, r + 1)
    Y = np.clip(yi[:, None, None] + o[None, :, None], 0, H - 1)
    X = np.clip(xi[:, None, None] + o[None, None, :], 0, Wd - 1)
    return arr[Y, X].reshape(len(xi), (2 * r + 1) ** 2, *arr.shape[2:])


def _other_share(w, ref, p, on_cable):
    """w: (k, n, 3) int16 windows. Share of each window that is bright but not the dot colour, a lane
    line, our green self marker or (on_cable: (k,) bool) an own tower diamond: a dot sits on dark
    ground + a 1-2 px line; a hero icon rim sits beside its portrait art."""
    bright = w.max(-1) >= p["wave_busy_min"]
    dot = (np.abs(w - np.asarray(ref, np.int16)) <= p["wave_rim_tol"]).all(-1)
    r, g = w[..., 0], w[..., 1]
    me = (g >= p["self_marker_rgb_min_g"]) & (r <= p["self_marker_max_r"]) & (g - r >= 110)
    line = np.zeros(bright.shape, bool)
    for c in p["wave_line_rgb"]:
        line |= (np.abs(w - np.asarray(c, np.int16)) <= p["wave_line_tol"]).all(-1)
    tower = np.zeros(bright.shape, bool)
    for c in p["wave_tower_rgb"]:
        tower |= (np.abs(w - np.asarray(c, np.int16)) <= p["wave_line_tol"]).all(-1)
    other = bright & ~dot & ~me & ~line
    return np.where(on_cable, (other & ~tower).mean(1), other.mean(1))


def _minor_std(xx, yy):
    """Std along the minor principal axis of a point set (closed-form 2x2 eigenvalue)."""
    n = len(xx)
    mx, my = xx.sum() / n, yy.sum() / n
    a = float((xx * xx).sum()) / n - mx * mx
    c = float((yy * yy).sum()) / n - my * my
    b = float((xx * yy).sum()) / n - mx * my
    lam = (a + c) / 2 - math.sqrt(((a - c) / 2) ** 2 + b * b)
    return math.sqrt(max(0.0, lam * n / (n - 1)))


def _group(xs, ys, r):
    """Core px -> dots: bin into r-sized cells, then join cells whose centroids are within r
    (a 5 px disc straddles cells). Vectorised. -> (cx, cy, n) arrays."""
    cell = max(1, int(round(r)))
    key = (ys // cell) * 100000 + xs // cell
    u, inv, cnt = np.unique(key, return_inverse=True, return_counts=True)
    sx = np.bincount(inv, xs, len(u))
    sy = np.bincount(inv, ys, len(u))
    mx, my = sx / cnt, sy / cnt
    lab = np.arange(len(u))
    if len(u) > 1:
        adj = (np.abs(mx[:, None] - mx[None, :]) <= r) & (np.abs(my[:, None] - my[None, :]) <= r)
        for _ in range(64):
            new = np.where(adj, lab[None, :], len(u)).min(1)
            if (new == lab).all():
                break
            lab = new
    _, g = np.unique(lab, return_inverse=True)
    n = np.bincount(g, cnt)
    return np.bincount(g, sx) / n, np.bincount(g, sy) / n, n.astype(int)


def trooper_dots(arr, lut, h, policy=DETECT_POLICY, excluded=None, diag=None):
    """arr: (H, W, 3) RGB minimap crop (the crop the lut was built for). -> list of dots
    {side, lane, dist (from that side's base), dist0, perp (px @1080p), x, y (screen px), px}.
    diag: optional list that collects rejected candidates (side, x, y, reason) for tuning."""
    p, s = policy, G.scale(h)
    a = np.asarray(arr)
    lane_px = lut["lane"]
    if a.shape[:2] != lane_px.shape:
        raise ValueError(f"crop {a.shape[:2]} != lut {lane_px.shape}")
    H, Wd = lane_px.shape
    tol = p["wave_tol"]
    lo = min(p["wave_cream"][0], p["wave_red"][0]) - tol
    nw = lut["nw_idx"]                                    # only px near a lane are ever read
    flat = a.reshape(-1, a.shape[2])
    sel = nw[flat[nw, 0] >= lo]                           # both colours are red-heavy: cheap prefilter
    if not len(sel):
        return []
    ys, xs = np.divmod(sel, Wd)
    pix = flat[sel, :3].astype(np.int16)
    team = lut["team"]
    rb = max(1, int(round(p["wave_busy_win"] * s / 2)))
    rd = max(1, int(round(p["wave_dense_win"] * s / 2)))
    r_merge = p["wave_merge_px"] * s
    rs = max(2, int(round(p["wave_shape_win"] * s / 2)))
    out = []
    for side, ref in (("own", p["wave_cream"]), ("enemy", p["wave_red"])):
        ok = _match(pix, ref, tol)
        if not ok.any():
            continue
        m = np.zeros((H, Wd), bool)
        m[ys[ok], xs[ok]] = True
        core = _erode3(m)
        cflat = core.ravel()[nw]
        cidx = nw[cflat & lut["nw_near"]]
        if not len(cidx):
            continue
        cy, cx = np.divmod(cidx, Wd)
        bidx = nw[_erode3(core).ravel()[nw]]   # 5x5 core: a filled shape (diamond, base); a disc has none
        if len(bidx):                          # drop core px on / next to one
            by, bx = np.divmod(bidx, Wd)
            g = int(round(p["wave_big_grow"] * s)) + 2
            keep = np.ones(len(cx), bool)
            for k in range(0, len(bx), 512):    # chunks: bounded memory
                keep &= ~((np.abs(cx[:, None] - bx[None, k:k + 512]) <= g) &
                          (np.abs(cy[:, None] - by[None, k:k + 512]) <= g)).any(1)
            cx, cy = cx[keep], cy[keep]
            if not len(cx):
                continue
        gx, gy, gn = _group(cx, cy, r_merge)
        xi, yi = np.rint(gx).astype(int), np.rint(gy).astype(int)
        why = [None] * len(gx)
        stats = [(None, None, None)] * len(gx)
        lis = lane_px[yi, xi]
        dense = _patches(m, xi, yi, rd).mean(1)          # a dot fills ~1/3 of this window ...
        on_cable = lut["perp"][yi, xi] <= p["wave_ride_px"] * s
        busy = _other_share(_patches(a[..., :3], xi, yi, rb).astype(np.int16), ref, p, on_cable)
        for j in range(len(gx)):
            sec = None
            if lis[j] < 0:
                why[j] = "off_lane"
                continue
            if dense[j] > p["wave_dense_max"]:
                why[j] = "dense"                              # filled diamond / base shape
            elif busy[j] > p["wave_busy_max"]:
                why[j] = "busy"                               # beside portrait art / big icon
            else:
                # shape: the same-colour px around a dot lie on one line (the dot, or its string
                # along the lane); a hero icon's rim / a diamond outline spreads in 2-D
                sw = m[max(0, yi[j] - rs):yi[j] + rs + 1, max(0, xi[j] - rs):xi[j] + rs + 1]
                yy, xx = np.nonzero(sw)
                if len(yy) >= 3:
                    sec = _minor_std(xx, yy)
                    if sec > p["wave_shape_minor"] * s:
                        why[j] = "shape"
            stats[j] = (float(dense[j]), float(busy[j]), sec)
        todo = [j for j in range(len(gx)) if why[j] is None]
        if todo:                                              # on / inside a hero icon (just outside: kept)
            for j, icon in zip(todo, is_icon(a, gx[todo], gy[todo], ref, s, p)):
                if icon:
                    why[j] = "icon"
        for j in range(len(gx)):
            x, y, n = float(gx[j]), float(gy[j]), int(gn[j])
            sx_, sy_ = x + lut["box_off"][0], y + lut["box_off"][1]
            if why[j] is None and excluded is not None and excluded(sx_, sy_):
                why[j] = "excluded"                           # our own window over the minimap
            if diag is not None:
                dense, busy, sec = stats[j]
                diag.append({"side": side, "x": round(sx_, 1), "y": round(sy_, 1), "why": why[j], "px": n,
                             "dense": dense and round(dense, 2), "busy": busy and round(busy, 2),
                             "minor": sec and round(sec, 2)})
            if why[j] is not None:
                continue
            g = lut["geoms"][int(lane_px[yi[j], xi[j]])]
            d0 = float(lut["dist0"][yi[j], xi[j]])
            dist = d0 if (side == "own") == (team == 0) else g.length - d0
            out.append({"side": side, "lane": g.name, "dist": round(dist), "dist0": round(d0),
                        "perp": round(float(lut["perp"][yi[j], xi[j]]) / s, 2), "x": round(sx_, 1),
                        "y": round(sy_, 1), "px": n})
    return out


# ---------- push state -------------------------------------------------------------
def _strings(ds, gap):
    """Split dots (sorted by dist) into runs whose neighbours are closer than gap."""
    out, cur = [], []
    for d in ds:
        if cur and d["dist"] - cur[-1]["dist"] > gap:
            out.append(cur)
            cur = []
        cur.append(d)
    if cur:
        out.append(cur)
    return out


def _implied_spawn(lane, side_team, dist, mt, anchor, pol):
    """Spawn clock a riding wave whose lead is at `dist` now must have left at, and the
    scheduled spawn (with anchor) nearest to it -> (implied, scheduled, k)."""
    t = mt - W.zip_time(lane, side_team, dist)
    k = max(0, W.wave_index_at(t + 15.0, anchor=anchor))       # nearest spawn, either side
    cands = [i for i in (k - 1, k) if i >= 0]
    k = min(cands, key=lambda i: abs(W.spawn_time(i, anchor=anchor) - t))
    if k == 0:                                                   # the first wave rides 33 % faster
        t = mt - W.zip_time(lane, side_team, dist, first_wave=True)
    return t, W.spawn_time(k, anchor=anchor), k


def _front(length, of, ef, on, en, p):
    """Fight position (distance from YOUR base) from the two ground fronts -> (front, contact).
    Both sides within reach of each other: the midpoint (they fight there). Apart (one side is
    walking into an empty lane, or a stray dot): the side with more troopers decides."""
    if of is None and ef is None:
        return None, False
    if ef is None:
        return of, False
    e = length - ef                                  # enemy front in your coordinates
    if of is None:
        return e, False
    if abs(e - of) <= 2 * W.WAVE_POLICY["engage_range"]:
        return (of + e) / 2, True
    return (of if on >= en else e), False


_MEET = {}


def meet_dist(lane, team):
    """Unpushed meeting point of a normal wave, as distance from `team`'s base."""
    key = (lane, int(team))
    if key not in _MEET:
        g = W.lane_geom(lane)
        d0 = W.meeting(lane, 1).dist0
        _MEET[key] = d0 if int(team) == 0 else g.length - d0
    return _MEET[key]


def lane_push(dots, team, mt=None, anchor=None, policy=DETECT_POLICY):
    """One frame of dots -> ({lane: push state}, [riding observations]).

    Per lane:
      own_front / enemy_front  furthest GROUND trooper of that side, distance from ITS base (None = none)
      front        where the two sides' ground troopers meet, distance from YOUR base (the
                   midpoint of the two fronts; one side only = that side's front)
      meet         the unpushed meeting point (waves.meeting), distance from your base
      front_offset front - meet: + = the fight is toward the ENEMY base (your lane is pushed in)
      riding       a wave string is on the zipline; riding_own / riding_enemy = its lead dot
      own_n / enemy_n  ground dots seen (a count estimate: merged dots undercount)
      conf         0..1 from the number of dots and whether both sides are seen
    Riding observations: {lane, side, lead, implied, scheduled, k} - feed PushTracker's anchor."""
    p = policy
    team = int(team)
    by = {}
    for d in dots:
        by.setdefault(d["lane"], {"own": [], "enemy": []})[d["side"]].append(d)
    lanes, rides = {}, []
    for lane in sorted(W._gamedata()["lane_paths"]):
        g = W.lane_geom(lane)
        sides = by.get(lane, {"own": [], "enemy": []})
        st = {"own_front": None, "enemy_front": None, "riding": False, "riding_own": None,
              "riding_enemy": None, "own_n": 0, "enemy_n": 0}
        for side in SIDES:
            side_team = team if side == "own" else 1 - team
            ds = sorted(sides[side], key=lambda d: d["dist"])
            drop = W.drop_dist(lane, side_team)
            ground = []
            ds = [d for d in ds if d["px"] >= p["wave_min_core_px"]]
            for run in _strings(ds, p["wave_string_gap"]):
                lead = run[-1]["dist"]
                # with the clock a merged string (1 dot) counts: the schedule check below confirms it
                need = 1 if mt is not None else p["wave_ride_min_dots"]
                # on the cable: without the clock only dots exactly on the line (near the bases the
                # drawn lines leave the gamedata path by a few px; the schedule check covers that)
                ride = (len(run) >= need and lead < drop - p["wave_ride_drop_margin"]
                        and (mt is not None or all(d["perp"] <= p["wave_ride_px"] for d in run)))
                if ride and mt is not None:
                    imp, sch, k = _implied_spawn(lane, side_team, lead, mt, anchor, p)
                    ride = abs(imp - sch) <= p["wave_ride_tol_s"]
                    if ride:
                        rides.append({"lane": lane, "side": side, "lead": lead, "implied": round(imp, 2),
                                      "scheduled": round(sch, 2), "k": k})
                if ride:
                    st["riding"] = True
                    st["riding_" + side] = max(lead, st["riding_" + side] or 0)
                else:
                    ground.extend(run)
            # a lone dot far ahead of the rest of its side is more likely a stray than the front
            if len(ground) >= 3 and ground[-1]["dist"] - ground[-2]["dist"] > p["wave_ground_gap"]:
                ground = ground[:-1]
            st[side + "_n"] = sum(max(1, int(round(d["px"] / p["wave_core_per_dot"]))) for d in ground)
            st[side + "_front"] = ground[-1]["dist"] if ground else None
        front, contact = _front(g.length, st["own_front"], st["enemy_front"], st["own_n"], st["enemy_n"], p)
        of, ef = st["own_front"], st["enemy_front"]
        st["contact"] = contact
        meet = meet_dist(lane, team)
        n = st["own_n"] + st["enemy_n"]
        conf = min(1.0, n / p["wave_conf_dots"]) * (1.0 if contact else 0.7)
        st.update(front=None if front is None else round(front), meet=round(meet),
                  front_offset=None if front is None else round(front - meet),
                  conf=round(conf if front is not None else (0.5 if st["riding"] else 0.0), 2), at=mt)
        lanes[lane] = st
    return lanes, rides


class PushTracker:
    """Frames -> published lanes_push + a schedule anchor from the riding waves it saw.

    anchor: an observed spawn clock (pass as waves.*(anchor=...)): the scheduled spawn shifted by
    the median of the last wave_anchor_keep riding observations, once wave_anchor_min exist
    (None before). phase_err = that median shift in seconds (+ = waves run late vs the game files).
    A side's front not seen in a frame (a hero icon over it) is held for wave_hold_s."""

    def __init__(self, policy=DETECT_POLICY):
        self.p = policy
        self.reset()

    def reset(self):
        self.state, self.offsets, self.anchor, self.phase_err = {}, [], None, None
        self._seen = {}

    def observe(self, dots, team, mt, now):
        p = self.p
        lanes, rides = lane_push(dots, team, mt, self.anchor, p)
        for r in rides:
            off = r["implied"] - W.spawn_time(r["k"])      # vs the game-file schedule
            if abs(off) <= p["wave_anchor_max_s"]:
                self.offsets = (self.offsets + [off])[-p["wave_anchor_keep"]:]
        if len(self.offsets) >= p["wave_anchor_min"] and mt is not None:
            sh = float(np.median(self.offsets))
            self.phase_err = round(sh, 2)
            self.anchor = round(W.spawn_time(max(0, W.wave_index_at(mt - sh))) + sh, 2)
        for lane, st in lanes.items():
            held = False
            for side in SIDES:
                key = (lane, side)
                if st[side + "_front"] is not None:
                    self._seen[key] = (now, st[side + "_front"], st[side + "_n"])
                elif key in self._seen and now - self._seen[key][0] <= p["wave_hold_s"]:
                    st[side + "_front"], st[side + "_n"] = self._seen[key][1], self._seen[key][2]
                    held = True
            st["held"] = held
            if held:                                           # recompute the front with held values
                g = W.lane_geom(lane)
                front, contact = _front(g.length, st["own_front"], st["enemy_front"], st["own_n"],
                                        st["enemy_n"], p)
                n = st["own_n"] + st["enemy_n"]
                st.update(front=round(front), contact=contact, front_offset=round(front - st["meet"]),
                          conf=round(0.5 * min(1.0, n / p["wave_conf_dots"]) * (1.0 if contact else 0.7), 2))
        self.state = lanes
        return lanes

    def public(self):
        return json_safe(self.state)


def json_safe(x):
    if isinstance(x, dict):
        return {k: json_safe(v) for k, v in x.items()}
    if isinstance(x, (list, tuple)):
        return [json_safe(v) for v in x]
    if isinstance(x, (np.floating, np.integer)):
        return x.item()
    return x
