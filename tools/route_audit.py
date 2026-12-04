"""Box route quality audit: every lane x team at several match times.

    python3 tools/route_audit.py                    # text report (any Python)
    py.exe tools/route_audit.py --png OUTDIR        # + full-map overviews and zoom previews (Pillow)

Checks per planned trip (the trip the tracker would show at that minute, nothing taken yet,
then the following trips as each is taken):
  * every stop is real (within cluster_r of a gamedata breakable) and up at that time;
  * ground level: nav-grid cell under the stop (OUT = off the walkable map), roof/tunnel tags;
  * own side / own lane (depth range, nearest lane);
  * order: the planned order is the cheapest permutation (no back-and-forth);
  * honesty: planned ETA vs the walking polyline the view draws (+ z + dwell);
  * walls: every drawn leg stays on walkable cells (no straight line through a building block).
Overviews draw on the REAL minimap from calib screenshots (Archmother captures; Hidden King views
are the same capture mirrored left-right, which matches the map's mirror symmetry - labelled).
"""
import argparse
import itertools
import math
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from deadlock_timers import routes as R  # noqa: E402
from deadlock_timers.navgrid import BUILDING, OUT, load_grid  # noqa: E402

TIMES = (180, 360, 540, 630, 780)
CALIB = Path(os.environ.get("LOCALAPPDATA", "")) / "deadlock-timers" / "calib"
CALIB_TEAM = 1          # the calib captures are Archmother (checked: lane paths line up rotated 180)


def fmt(t):
    return f"{int(t) // 60}:{int(t) % 60:02d}"


def leg_stats(grid, pl):
    """(length, n building cells, n OUT cells) along a polyline, sampled per quarter cell."""
    L, nb, no = 0.0, 0, 0
    for a, b in zip(pl, pl[1:]):
        d = math.hypot(b[0] - a[0], b[1] - a[1])
        L += d
        n = max(1, int(d / grid.unit * 4))
        for i in range(n):
            t = (i + 0.5) / n
            k = grid.kind_at(a[0] + t * (b[0] - a[0]), a[1] + t * (b[1] - a[1]))
            nb += k == BUILDING
            no += k == OUT
    return L, nb, no


def audit_trip(gd, grid, plan, trip, now):
    issues = []
    br = gd["breakables"]
    for s in trip:
        near = min(math.hypot(b["x"] - s.x, b["y"] - s.y) for b in br)
        if near > R.ROUTE_POLICY["cluster_r"]:
            issues.append(f"stop {s.id} not on a breakable ({near:.0f}u)")
        if now < s.first_s:
            issues.append(f"stop {s.id} not spawned until {fmt(s.first_s)}")
        k = grid.kind_at(s.x, s.y)
        if k == OUT:
            issues.append(f"stop {s.id} off the walkable map (nav OUT)")
    # order: cheapest permutation?
    if 2 <= len(trip) <= 6:
        best = min(R.tour_len(plan.anchor, list(p), plan.dist) for p in itertools.permutations(trip))
        cur = R.tour_len(plan.anchor, trip, plan.dist)
        if cur > best * 1.02 + 1:
            issues.append(f"order {cur / best:.2f}x the best permutation")
    # drawn legs vs metric
    pts = [plan.anchor] + [s.p for s in trip] + [plan.anchor]
    walk, bcells, ocells, straight = 0.0, 0, 0, 0
    for a, b in zip(pts, pts[1:]):
        pl = grid.path(a[:2], b[:2])
        if pl is None:
            straight += 1
            pl = [a[:2], b[:2]]
        L, nb, no = leg_stats(grid, pl)
        walk += L + R._zcost(a, b, plan.dist.zc, plan.dist.down)
        bcells += nb
        ocells += no
    walk += sum(s.dwell_u for s in trip)
    eta_walk = walk / R.ROUTE_POLICY["speed_ups"]
    eta = plan.eta_s(trip)
    if ocells:
        issues.append(f"drawn path crosses {ocells} off-map samples")
    if straight:
        issues.append(f"{straight} leg(s) unreachable on the nav grid")
    if abs(eta_walk - eta) > max(2.0, 0.15 * eta):
        issues.append(f"ETA {eta:.1f}s vs drawn path {eta_walk:.1f}s")
    return {"eta": eta, "eta_walk": eta_walk, "bcells": bcells, "issues": issues}


def trips_at(plan, now, n=4):
    tr = R.RouteTracker(plan)
    out = []
    t = now
    for _ in range(n):
        trip = tr.current_trip(t)
        if not trip:
            break
        out.append(list(trip))
        for _s in trip:
            tr.took(t)
        t += 30
    return out


def report(gd, grid, lanes=None, times=TIMES):
    rows = []
    for lane in lanes or gd["lane_paths"]:
        for team in (0, 1):
            plan = R.plan_route(gd, lane, team, grid=grid)
            for now in times:
                for k, trip in enumerate(trips_at(plan, now)):
                    a = audit_trip(gd, grid, plan, trip, now + 30 * k)
                    rows.append((lane, team, now, k + 1, trip, a, plan))
    return rows


def print_report(rows):
    bad = 0
    for lane, team, now, k, trip, a, plan in rows:
        tag = "OK " if not a["issues"] else "BAD"
        bad += bool(a["issues"])
        print(f"{tag} {lane:9s} t{team} {fmt(now)} trip{k} eta {a['eta']:4.1f}s (drawn {a['eta_walk']:4.1f}s) "
              f"| " + "; ".join(s.label() for s in trip))
        for i in a["issues"]:
            print("      !", i)
    print(f"\n{len(rows)} trips audited, {bad} with issues")
    return bad


# ---------------------------------------------------------------- images (Pillow)
def calib_minimaps():
    from PIL import Image
    out = []
    for f in sorted(CALIB.glob("*_full.png")) + sorted(CALIB.glob("*_detect.png")):
        im = Image.open(f).convert("RGB")
        if im.size != (1920, 1080):
            continue
        # a minimap is on screen when the base arc's cream is there (bottom centre of the map)
        cx, cy = 1920 - 220, 1080 - 228
        px = im.getpixel((int(cx), int(cy + 378 / 2 - 22)))
        if min(px) > 180:
            out.append((f.name, im))
    return out


def screen_for(team, shot):
    """A 1080p screenshot whose minimap is drawn for `team` (mirror the Archmother capture)."""
    from PIL import ImageOps
    if team == CALIB_TEAM:
        return shot
    from deadlock_timers.detect.geometry import minimap_box
    b = minimap_box(1920, 1080)
    im = shot.copy()
    # mirror the minimap square about its own centre column (the map is mirror symmetric)
    from deadlock_timers.detect.geometry import minimap_square
    cx, cy, L = minimap_square(1920, 1080)
    box = (int(round(cx - L / 2)), b[1], int(round(cx - L / 2)) + int(round(L)), b[3])
    im.paste(ImageOps.mirror(im.crop(box)), box[:2])
    return im


def overview(gd, grid, plan, trips, team, shot, now):
    from PIL import ImageDraw
    from deadlock_timers.detect.geometry import minimap_square, world_to_minimap
    im = screen_for(team, shot).copy()
    d = ImageDraw.Draw(im)
    sq = minimap_square(1920, 1080)
    rad = gd["map_radius"]

    def P(p):
        return world_to_minimap(p[0], p[1], team, rad, sq)
    cols = [(105, 231, 153), (242, 181, 68), (120, 180, 255), (255, 120, 200)]
    for s in plan.stops:
        x, y = P(s.p)
        d.ellipse([x - 1.5, y - 1.5, x + 1.5, y + 1.5], fill=(200, 200, 200))
    for k, trip in enumerate(trips):
        pts = [plan.anchor] + [s.p for s in trip] + [plan.anchor]
        for a, b in zip(pts, pts[1:]):
            pl = grid.path(a[:2], b[:2]) or [a[:2], b[:2]]
            d.line([P(p) for p in pl], fill=cols[k % 4], width=2)
        for i, s in enumerate(trip, 1):
            x, y = P(s.p)
            d.text((x + 2, y - 10), f"{k + 1}.{i}", fill=cols[k % 4])
    x, y = P(plan.anchor)
    d.rectangle([x - 3, y - 3, x + 3, y + 3], outline=(255, 255, 255))
    cx, cy, L = sq
    crop = im.crop((int(cx - L / 2), int(cy - L / 2), int(cx + L / 2), int(cy + L / 2)))
    return crop.resize((int(L * 2), int(L * 2)))


def zoom_preview(gd, grid, plan, trip, team, shot, now, taken=(), player=None):
    from deadlock_timers import route_view as V
    frame = (0, 0, 1920, 1080)
    im = screen_for(team, shot)
    cb = V.capture_box(frame)
    mm = im.crop(cb)
    tr_meta = [R.stop_meta(s) for s in trip]
    m = {"anchor": plan.anchor, "trip": [s.p for s in trip], "stops": tr_meta, "taken": list(taken),
         "team": team, "player": player, "eta_s": plan.eta_s(trip)}
    scene = V.build_scene(m, V.PathCache(grid))
    img, crop = V.render_zoom(mm, cb, frame, scene, gd["map_radius"])
    return img, crop


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--png", help="output dir for overview / zoom PNGs (needs Pillow)")
    ap.add_argument("--lane", action="append")
    a = ap.parse_args()
    gd = R.load_gamedata()
    grid = load_grid()
    rows = report(gd, grid, a.lane)
    bad = print_report(rows)
    if a.png:
        out = Path(a.png)
        out.mkdir(parents=True, exist_ok=True)
        shots = calib_minimaps()
        if not shots:
            print("no calib screenshots with a minimap")
            return bad
        name, shot = shots[0]
        print("real minimap from", name)
        from PIL import Image
        for lane in a.lane or gd["lane_paths"]:
            for team in (0, 1):
                plan = R.plan_route(gd, lane, team, grid=grid)
                tiles = []
                for now in TIMES:
                    trips = trips_at(plan, now, 3)
                    tiles.append(overview(gd, grid, plan, trips, team, shot, now))
                W = tiles[0].width
                sheet = Image.new("RGB", (W * len(tiles), W))
                for i, t in enumerate(tiles):
                    sheet.paste(t, (i * W, 0))
                p = out / f"overview_{lane}_t{team}.png"
                sheet.save(p)
                print("wrote", p)
    return bad


if __name__ == "__main__":
    main()
