"""Box (breakable) route planning + live tracking.

Model
-----
* Breakables near your lane on your half are clustered into *stops*
  (several crates in one spot = one stop, value = sum).
* Laning means you must be back at the lane for each trooper wave, so a route
  is a sequence of short *trips*: lane anchor -> a few stops -> back to the
  anchor, each within a distance budget. Trips are built by best value-density
  seed + cheapest insertion, then 2-opt; this beats one long tour that drags
  you away from lane.
* WHEN a box exists is per entity, from the game files: every breakable carries a
  spawn group (gamedata breakables[].group/first_s/respawn_s, extracted from the map by
  tools/map_breakables.py): 0 = 3:00 / +3:00, 1 = 5:00 / +5:00 (small crates, tunnels AND
  many ground-level corners), 2 = 10:00 / +3:00 (mid room), 3 = 5:00 / +3:00 (bell tower,
  sunken plaza). A stop is only routed once its group has spawned; taken stops come back
  after their own respawn. Spawns are deterministic (no random subset); only the DROP is
  a roll, which is in the value model. A breakable the table does not know (map changed
  since the extraction) is routed as 'likely' at a discounted value.

Everything tunable is in ROUTE_POLICY. Pure python, no I/O except load().
"""
import itertools
import json
import math
from dataclasses import dataclass, field
from pathlib import Path

DATA = Path(__file__).resolve().parent / "data" / "gamedata.json"

UNITS_PER_M = 39.37             # Source units are inches (checked: trooper 248 u/s = 6.3 m/s)

ROUTE_POLICY = {
    "version": "2026-11-28e",
    # geometry (world units)
    "corridor_w": 2200.0,        # ~56 m: max excursion from the lane while the wave is pushed
    "own_half_min_depth": -800,  # allow slightly past the river (depth<0 = enemy side)
    "own_half_max_depth": 6500,  # beyond this you're in your base, not laning
    "anchor_depth": 1500,        # where you stand in lane (depth along your side)
    "cluster_r": 120.0,          # ~3 m: crates this close are one stop
    "z_cost": 1.5,               # vertical units cost more than flat (climbing UP)
    "z_down_frac": 0.2,          # dropping down costs this fraction of z_cost (near free)
    "anchor_ground_r": 1500.0,   # anchor z = median z of (non-tunnel) breakables this close (2D):
                                 # lane_paths are zipline splines, their z is in the air
    "landmark_max_r": 1000.0,    # farther camp names are dropped from labels (misleading)
    "roof_dz": 250.0,            # stop this far above the anchor is labelled 'roof'
    # value: expected souls (or soul-equivalent) = base + per_min * minute
    #   crate: 60% x (18 + 2/min) small gold; tough crate: 100% x (36 + 4/min), heavy melee only;
    #   buff container: 50% x permanent stat book ~= 40 soul-eq (estimate, see PLAN.md)
    "value": {"crate": [10.8, 1.2], "tough_crate": [36.0, 4.0], "statue": [40.0, 0.0]},
    "dwell_s": {"crate": 0.3, "tough_crate": 1.2, "statue": 0.5},
    # time: trooper waves every 30 s (0-20 min). A trip must fit in the gap after your
    # wave dies: wave first, boxes as filler. ~7 m/s median hero speed.
    "speed_ups": 7.0 * UNITS_PER_M,
    "trip_time_s": 20.0,
    "max_stops_per_trip": 4,
    "max_trips": 8,
    # Spawn timing is PER BREAKABLE (gamedata first_s / respawn_s from the map's spawn groups; see the
    # module docstring). the player's first real match: "boxes weren't there" - the old height heuristic
    # (z < -500 = tunnel = 5:00) missed 55 of the 81 five-minute boxes (they sit at z -450..+180) and
    # all 20 of group 3, so the 3:00 route pointed at boxes that did not exist until 5:00.
    "first_available_s": 180.0,  # group 0, the baseline: later groups get a 'from M:SS' tag
    "respawn_s": 180.0,
    "tunnel_z": -500.0,          # LEVEL display only (down chevron / 'tunnel' tag), never timing
    "group_tags": {2: "mid room"},
    # breakable without a spawn group (not in the extracted table): assume the baseline timing,
    # say 'likely', count only this share of its value so confirmed boxes win the trip
    "unknown_group": {"first_s": 180.0, "respawn_s": 180.0, "value_frac": 0.5},
    # ---- progress without hotkeys (player feedback: "route doesn't update after collecting, it just stays there")
    # A detector box event carries the broken breakable's own position: it takes the stop that
    # breakable belongs to (any member of the cluster, within take_r).
    "take_r": 150.0,
    # which breakables are stops: 'lane' (your lane corridor, own half: planned trips) | 'map' (all of
    # them). player feedback: nearby boxes must show from the FIRST box and claimed boxes must be logged; a box
    # outside the lane corridor (mid, enemy half, another lane) used to match no stop -> silently dropped.
    "stop_scope": "lane",
    # Arrival: a crate pays only 60 % of the time and a buff box never pays souls, so income alone
    # cannot confirm a visit. Standing at a stop of the CURRENT trip for arrive_dwell_s = visited
    # (broken, or found empty: either way the route moves on; Undo brings it back). Same-level stops
    # only: the marker is 2D, a tunnel/roof stop under/over your lane must not be taken from the street.
    "arrive_r": 170.0,           # ~4.3 m around any box of the stop
    "arrive_dwell_s": 1.5,
    "arrive_gap_s": 3.0,         # marker lost longer than this -> the dwell starts over
    # ---- trip lifecycle (player feedback: "make sure it closes when i have walked the route"): RouteTracker.shown
    # A shown trip closes when every stop of it is taken / visited / skipped ('done'), or when you walk
    # away from it ('abandon': its remaining stops are skipped for one respawn cycle; Num0 restores).
    # Then it HOLDS: boxes that were already up when you finished do not pop a new trip straight away.
    # It reopens on a genuinely new trip (a box spawned / respawned / a skip ran out: its trip goes
    # first), or once the hold is over and you are back in lane (the normal 'trip up' rule, anew).
    "post_trip_hold_s": 25.0,    # ~one trooper wave (30 s cadence) minus the walk back: you take the next
                                 # wave first, THEN the leftovers are worth a trip again
    "back_in_lane_r": 2000.0,    # ~51 m from the lane anchor = back in lane (marker unknown: no veto)
    "abandon_r": 2000.0,         # walked away = > ~51 m from every remaining stop of the trip ...
    "abandon_margin": 800.0,     # ... and ~20 m farther than when the trip opened / last advanced (you
                                 # can wait for your wave far from the stops without it closing) ...
    "abandon_s": 4.0,            # ... still moving away after this long (recall, rotation, chasing)
    "abandon_slack": 120.0,      # coming back by more than ~3 m restarts the 'moving away' clock
    # ---- nearby mode (box_view = 'nearby', the default; player feedback: "i kinda dislike how the box routes pick a
    # route for me instead of showing for example whats closest"): every box that is up and not taken
    # around your live position, nearest highlighted with its walking path. No order is prescribed.
    "nearby_r": 1600.0,          # ~41 m (straight line). ~6 s out at 7 m/s, so the nearest box and back +
                                 # breaking it fits the ~20 s gap after your wave (trip_time_s) with room;
                                 # and the zoom's tightest crop (4x, ~82 minimap px = ~4700 u across) still
                                 # holds the whole circle around you
    "nearby_max": 8,             # at most this many (nearest first): more is a cloud, not a choice
    "nearby_walk_limit": 3200.0,  # walking-distance search cut-off (2x nearby_r: around a building)
    # ---- chain mode (box_view = 'chain', the default). player feedback: "show a box route as a long line, not some
    # optimal 15s trip. It should chain boxes like the pros go get them, no matter what. Also, only show
    # routes for boxes when i have broken boxes within 15 s or some."
    "box_active_s": 15.0,        # shown only this long after your last box break (event / arrival / key)
    # ... or while you are off your lane (player feedback 2026-11-29: "the box map should appear the second i leave
    # lane"): your marker farther than off_lane_r from your lane's centre line for off_lane_hold_s (a dodge
    # to the side is not leaving); it stays up off_lane_grace_s after you step back on.
    "off_lane_r": 700.0,         # ~18 m: Broadway's street boxes sit within ~150 u of the line, the lane's
                                 # side alleys / camps start ~400-1000 u out
    "off_lane_hold_s": 1.0,
    "off_lane_grace_s": 3.0,
    "chain_max": 9,              # boxes in the line (a whole tunnel / alley run; more is noise)
    "chain_max_s": 60.0,         # ... or this much walking + breaking: about two trooper waves
    "chain_leg_max": 2400.0,     # ~61 m: a longer hop between two boxes is not one chain (pros break off)
    # player feedback: "chain boxes like the pros go get them, no matter what". A KNOWN pro chain (known_routes) is
    # followed as recorded: no time cap, its own hops are evidence (exempt from chain_leg_max); only this
    # many boxes are shown at once so the zoom stays readable - the line re-extends as you break them.
    "chain_known_max": 15,
    "chain_rebuild_r": 1600.0,   # the line's next box this far from you (walked elsewhere) -> rebuilt from you
    "known_in_stops": True,      # boxes of the lane's known route are stops even outside corridor_w
    "known_match_r": 300.0,      # a known-route point maps to the stop with a box this close (~8 m)
}
ROUTE_POLICY["trip_budget"] = ROUTE_POLICY["trip_time_s"] * ROUTE_POLICY["speed_ups"]


def stop_value(kinds, minute, pol=ROUTE_POLICY):
    return sum(n * (pol["value"][k][0] + pol["value"][k][1] * minute) for k, n in kinds.items())


def load_gamedata(path=DATA):
    return json.loads(Path(path).read_text())


# ---------- geometry ----------------------------------------------------------
def _zcost(a, b, zc, down_frac):
    """Climbing up costs zc per unit; dropping down only down_frac of that."""
    dz = b[2] - a[2]
    return zc * dz if dz > 0 else -zc * down_frac * dz


def _d(a, b, zc, down_frac=ROUTE_POLICY["z_down_frac"]):
    return math.hypot(a[0] - b[0], a[1] - b[1]) + _zcost(a, b, zc, down_frac)


class Metric:
    """Travel cost a -> b between points (tuples). Straight-line by default; with a
    NavGrid it is walking distance around buildings. Plus an asymmetric z cost
    (up expensive, down cheap), so metric(a, b) != metric(b, a) in general."""

    def __init__(self, zc, grid=None, points=(), limit=math.inf, down_frac=ROUTE_POLICY["z_down_frac"]):
        self.zc, self.down, self._m = zc, down_frac, {}   # _m: 2D walking distance only
        # rows are walked lazily, one bounded search per source point on its first use: a map-wide plan
        # (every breakable, stop_scope 'map') only pays for the points a view actually asks about
        self._grid, self._pts, self._limit, self._rows = grid, list(points), limit, set()

    def _row(self, a):
        if self._grid is None or a in self._rows or a not in self._pt_set():
            return
        self._rows.add(a)
        row = self._grid.distances(a[:2], [b[:2] for b in self._pts], self._limit)
        for b, dab in zip(self._pts, row):
            self._m[(a, b)] = dab

    def _pt_set(self):
        ps = getattr(self, "_ps", None)
        if ps is None:
            ps = self._ps = set(self._pts)
        return ps

    def __call__(self, a, b):
        if a == b:
            return 0.0
        v = self._m.get((a, b))
        if v is None:
            v = self._m.get((b, a))
        if v is None and self._grid is not None:
            self._row(a)
            v = self._m.get((a, b))
        if v is None:
            return _d(a, b, self.zc, self.down)
        return v + _zcost(a, b, self.zc, self.down)


def _seg_dist(p, a, b):
    ax, ay, bx, by = a[0], a[1], b[0], b[1]
    dx, dy = bx - ax, by - ay
    L = dx * dx + dy * dy
    t = 0.0 if L == 0 else max(0.0, min(1.0, ((p[0] - ax) * dx + (p[1] - ay) * dy) / L))
    return math.hypot(p[0] - ax - t * dx, p[1] - ay - t * dy)


def dist_to_path(p, path):
    return min(_seg_dist(p, path[i], path[i + 1]) for i in range(len(path) - 1))


def depth(y, team):
    """Distance into your own half. team 0 = Hidden King (y<0 side), 1 = Archmother."""
    return -y if team == 0 else y


def point_at_depth(path, d, team):
    """Interpolate the lane path at a given own-side depth."""
    for a, b in zip(path, path[1:]):
        da, db = depth(a[1], team), depth(b[1], team)
        if (da - d) * (db - d) <= 0 and da != db:
            t = (d - da) / (db - da)
            return tuple(a[i] + t * (b[i] - a[i]) for i in range(3))
    return tuple(min(path, key=lambda p: abs(depth(p[1], team) - d)))


def lane_anchor(gd, lane, team, pol=ROUTE_POLICY):
    """Where you stand in lane. xy from the lane path at anchor_depth; z from the
    ground around it (the lane path is the zipline, ~700 units in the air)."""
    a = point_at_depth(gd["lane_paths"][lane], pol["anchor_depth"], team)
    ground = [b for b in gd["breakables"] if b["z"] >= pol["tunnel_z"]]
    near = [b["z"] for b in ground if math.hypot(b["x"] - a[0], b["y"] - a[1]) <= pol["anchor_ground_r"]]
    if not near:   # fallback: everything on this half
        near = [b["z"] for b in ground if depth(b["y"], team) >= 0] or [a[2]]
    near.sort()
    m = len(near) // 2
    z = near[m] if len(near) % 2 else (near[m - 1] + near[m]) / 2
    return (a[0], a[1], float(z))


COMPASS = ("N", "NE", "E", "SE", "S", "SW", "W", "NW")


def bearing(anchor, p, team):
    """Compass direction anchor -> p as seen on that team's minimap. Team 1
    (Archmother) sees the map rotated 180 deg: screen-up is world -y."""
    dx, dy = p[0] - anchor[0], p[1] - anchor[1]
    if team == 1:
        dx, dy = -dx, -dy
    return COMPASS[int(((math.degrees(math.atan2(dx, dy)) + 360 + 22.5) % 360) // 45)]


# ---------- stops -------------------------------------------------------------
NAMES = {"crate": ("crate", "crates"), "tough_crate": ("tough crate", "tough crates"),
         "statue": ("buff box", "buff boxes")}


@dataclass
class Stop:
    id: int
    x: float
    y: float
    z: float
    value: float
    kinds: dict
    landmark: str = ""
    dwell_u: float = 0.0      # time spent breaking, as distance-equivalent
    first_s: float = 180.0
    respawn_s: float = 180.0
    zone: str = ""
    where: str = ""           # e.g. "NE 31m" from the lane anchor, player's minimap view
    roof: bool = False
    group: object = 0         # map spawn group (0-3); None = not in the game-file table
    likely: bool = False      # existence unconfirmed (unknown group): label says so
    value_frac: float = 1.0   # share of the nominal value counted when planning
    members: tuple = ()       # (x, y) of every breakable in the stop

    def dist2d(self, x, y):
        """Distance from (x, y) to the nearest box of this stop."""
        return min(math.hypot(mx - x, my - y) for mx, my in (self.members or ((self.x, self.y),)))

    @property
    def p(self):
        return (self.x, self.y, self.z)

    def label(self):
        order = ("statue", "tough_crate", "crate")
        parts = [f"{self.kinds[k]} {NAMES[k][self.kinds[k] > 1]}" for k in order if k in self.kinds]
        at = f" @ {self.landmark}" if self.landmark else ""
        tags = [self.where] if self.where else []
        if self.roof:
            tags.append("roof")
        if getattr(self, "zone", ""):
            tags.append(self.zone)
        elif self.z < ROUTE_POLICY["tunnel_z"]:
            tags.append("tunnel")
        if self.first_s > ROUTE_POLICY["first_available_s"]:
            tags.append(f"from {int(self.first_s // 60)}:{int(self.first_s % 60):02d}")
        return ("likely " if self.likely else "") + ", ".join(parts) + at + (f" ({', '.join(tags)})" if tags else "")


def _landmark(p, camps, max_r=math.inf):
    if not camps:
        return ""
    c = min(camps, key=lambda c: math.hypot(c["x"] - p[0], c["y"] - p[1]))
    if math.hypot(c["x"] - p[0], c["y"] - p[1]) > max_r:
        return ""
    name = c["name"]
    for junk in ("_camp", "_neutrals", "_vault", "_01", "_02", "_03", "_1", "_2", "1", "2", "3"):
        name = name.replace(junk, "")
    return name.replace("_", " ").strip()


def spawn_timing(b, pol=ROUTE_POLICY):
    """(first_s, respawn_s, known) of one gamedata breakable. known=False: no spawn group from the
    game files -> baseline timing, flagged so the stop is labelled 'likely'."""
    if b.get("first_s") is None or b.get("respawn_s") is None:
        u = pol["unknown_group"]
        return float(u["first_s"]), float(u["respawn_s"]), False
    return float(b["first_s"]), float(b["respawn_s"]), True


def _known_boxes(lane, team):
    """(x, y, z) of every box on this lane + side's known routes (known_routes.py); empty without it.
    The pros' lines leave the lane corridor (York HK: 12 of 27 boxes, Greenwich AM: 20 of 39): a chain
    can only follow them if those boxes are stops."""
    try:
        from . import known_routes as K
        return {(b["x"], b["y"], b["z"]) for b in K.full_chain(lane, team)}
    except Exception:
        return set()


def build_stops(gd, lane, team, pol=ROUTE_POLICY):
    path = gd["lane_paths"][lane]
    cand = []
    known = _known_boxes(lane, team) if pol.get("known_in_stops", True) else set()
    whole_map = pol.get("stop_scope", "lane") == "map"
    for b in gd["breakables"]:
        if whole_map or (b["x"], b["y"], b["z"]) in known:   # map scope: all; else on the lane's known route
            cand.append(b)
            continue
        dp = depth(b["y"], team)
        if not (pol["own_half_min_depth"] <= dp <= pol["own_half_max_depth"]):
            continue
        if dist_to_path((b["x"], b["y"]), path) > pol["corridor_w"]:
            continue
        # a box belongs to the lane it is closest to (corridors may overlap near bases)
        nearest = min(gd["lane_paths"], key=lambda n: dist_to_path((b["x"], b["y"]), gd["lane_paths"][n]))
        if nearest != lane:
            continue
        cand.append(b)
    # single-link clustering
    clusters = []
    for b in cand:
        # one stop = boxes that are up together: never merge across spawn timings
        hit = [c for c in clusters if spawn_timing(c[0], pol) == spawn_timing(b, pol)
               and any(math.hypot(b["x"] - o["x"], b["y"] - o["y"]) <= pol["cluster_r"]
                       and abs(b["z"] - o["z"]) <= pol["cluster_r"] for o in c)]
        merged = [b]
        for c in hit:
            merged += c
            clusters.remove(c)
        clusters.append(merged)
    anchor = lane_anchor(gd, lane, team, pol)
    stops = []
    for i, c in enumerate(sorted(clusters, key=lambda c: (c[0]["x"], c[0]["y"]))):
        kinds = {}
        for b in c:
            kinds[b["kind"]] = kinds.get(b["kind"], 0) + 1
        n = len(c)
        p = (sum(b["x"] for b in c) / n, sum(b["y"] for b in c) / n, sum(b["z"] for b in c) / n)
        first_s, respawn_s, known = spawn_timing(c[0], pol)
        group = c[0].get("group") if known else None
        frac = 1.0 if known else pol["unknown_group"]["value_frac"]
        stops.append(Stop(i, *p, value=frac * stop_value(kinds, 3, pol), kinds=kinds,
                          landmark=_landmark(p, gd.get("camps", []), pol["landmark_max_r"]),
                          where=f"{bearing(anchor, p, team)} "
                                f"{round(math.hypot(p[0] - anchor[0], p[1] - anchor[1]) / UNITS_PER_M)}m",
                          roof=p[2] > anchor[2] + pol["roof_dz"],
                          dwell_u=sum(pol["dwell_s"][k] * v for k, v in kinds.items()) * pol["speed_ups"],
                          first_s=first_s, respawn_s=respawn_s, group=group, likely=not known,
                          value_frac=frac, zone=pol.get("group_tags", {}).get(group, ""),
                          members=tuple((b["x"], b["y"]) for b in c)))
    return stops


# ---------- trips -------------------------------------------------------------
def tour_len(anchor, seq, dist):
    """Travel + breaking time of anchor -> seq -> anchor, in distance units."""
    pts = [anchor] + [s.p for s in seq] + [anchor]
    return sum(dist(pts[i], pts[i + 1]) for i in range(len(pts) - 1)) + sum(s.dwell_u for s in seq)


def two_opt(anchor, seq, dist):
    best = list(seq)
    improved = True
    while improved:
        improved = False
        for i in range(len(best) - 1):
            for j in range(i + 1, len(best)):
                cand = best[:i] + best[i:j + 1][::-1] + best[j + 1:]
                if tour_len(anchor, cand, dist) < tour_len(anchor, best, dist) - 1e-6:
                    best, improved = cand, True
    return best


def plan_trips(stops, anchor, pol=ROUTE_POLICY, dist=None):
    budget = pol["trip_budget"]
    dist = dist or Metric(pol["z_cost"], down_frac=pol["z_down_frac"])
    left = [s for s in stops if dist(anchor, s.p) + dist(s.p, anchor) + s.dwell_u <= budget]
    trips = []
    while left and len(trips) < pol["max_trips"]:
        seed = max(left, key=lambda s: s.value / max(1.0, dist(anchor, s.p) + dist(s.p, anchor)))
        trip = [seed]
        left.remove(seed)
        while len(trip) < pol["max_stops_per_trip"]:
            base = tour_len(anchor, trip, dist)
            best = None
            for s in left:
                for pos in range(len(trip) + 1):
                    cand = trip[:pos] + [s] + trip[pos:]
                    L = tour_len(anchor, cand, dist)
                    if L <= budget:
                        score = s.value / max(1.0, L - base)
                        if best is None or score > best[0]:
                            best = (score, s, cand)
            if best is None:
                break
            _, s, trip = best
            left.remove(s)
        trips.append(two_opt(anchor, trip, dist))
    return trips


@dataclass
class RoutePlan:
    lane: str
    team: int
    anchor: tuple
    stops: list
    trips: list
    dist: object = None
    grid: object = None       # navgrid.NavGrid (walking polylines / distances from the player)
    scope: str = "lane"       # ROUTE_POLICY stop_scope the stops were built with ('lane' | 'map')

    def eta_s(self, trip):
        return tour_len(self.anchor, trip, self.dist) / ROUTE_POLICY["speed_ups"]

    def summary(self):
        return [{"trip": i + 1, "value": round(sum(s.value for s in t)), "eta_s": round(self.eta_s(t), 1),
                 "stops": [s.label() for s in t]} for i, t in enumerate(self.trips)]


def plan_route(gd, lane, team, pol=ROUTE_POLICY, grid=None, scope=None):
    """grid: a navgrid.NavGrid for walking distances (None = straight lines). scope: stop_scope override
    ('lane' = your lane's corridor on your half, the planned-trip view; 'map' = every breakable, for the
    views that follow you: chain / nearby must see and log whatever box you break, anywhere)."""
    if scope is not None:
        pol = dict(pol, stop_scope=scope)
    anchor = lane_anchor(gd, lane, team, pol)
    stops = build_stops(gd, lane, team, pol)
    # every leg of a trip within budget B is <= B/2 (triangle inequality)
    dist = Metric(pol["z_cost"], grid, [anchor] + [s.p for s in stops], pol["trip_budget"] / 2,
                  pol["z_down_frac"])
    return RoutePlan(lane, team, anchor, stops, plan_trips(stops, anchor, pol, dist), dist, grid,
                     pol.get("stop_scope", "lane"))


def stop_meta(s, pol=ROUTE_POLICY):
    """What the route views need beyond the position: kinds, level (roof / tunnel), zone."""
    return {"kinds": dict(s.kinds), "roof": bool(s.roof), "zone": s.zone,
            "tunnel": s.z < pol["tunnel_z"] and not s.zone}


# ---------- live tracking -----------------------------------------------------
@dataclass
class RouteTracker:
    """Hotkey-driven progress through a plan, respawn-aware.

    Replans (with current-minute values) at trip boundaries, whenever the set of
    available stops grows (a stop spawned/respawned, a skip expired), and, if
    nothing in the queue is available, at most every REBUILD_EVERY_S. A trip in
    progress is kept as-is at the head of a mid-trip replan.
    A skip lasts one respawn cycle of that stop."""
    plan: RoutePlan
    pol: dict = field(default_factory=lambda: dict(ROUTE_POLICY))
    taken_at: dict = field(default_factory=dict)     # stop id -> match seconds
    skipped: dict = field(default_factory=dict)      # stop id -> skipped at (match seconds)
    history: list = field(default_factory=list)      # undo stack: (action, stop_id, prev)
    queue: list = field(default_factory=list)        # remaining stops in order
    trip_of: dict = field(default_factory=dict)      # stop id -> trip index
    rebuilds: int = 0
    _last_rebuild: float = -1e9
    _seen: frozenset = frozenset()                   # eligible stop ids at last observation
    _active: object = None                           # trip index in progress (after a took/skip)
    _dwell: tuple = (None, 0.0, 0.0)                 # arrival: (stop id, since, last seen) match seconds
    gate: dict = field(default_factory=lambda: {"state": "ready"})   # shown-trip lifecycle (see shown())
    last_break: tuple = None                         # (match seconds, stop id) of the latest box break
    known: object = None                             # known chain as stop ids (None = not looked up yet)

    REBUILD_EVERY_S = 5.0

    def __post_init__(self):
        self._by_id = {s.id: s for s in self.plan.stops}
        self.queue = [s for t in self.plan.trips for s in t]
        self.trip_of = {s.id: i for i, t in enumerate(self.plan.trips) for s in t}

    def available(self, s, now):
        t = self.taken_at.get(s.id)
        return now >= s.first_s and (t is None or now - t >= s.respawn_s)

    def skip_active(self, s, now):
        t = self.skipped.get(s.id)
        return t is not None and now < t + s.respawn_s

    def eligible(self, s, now):
        return self.available(s, now) and not self.skip_active(s, now)

    def _rebuild(self, now):
        self._last_rebuild = now
        self.rebuilds += 1
        minute = max(3.0, now / 60.0)
        for s in self.plan.stops:            # values grow with match time
            s.value = s.value_frac * stop_value(s.kinds, minute, self.pol)
        keep = []
        if self._active is not None:         # don't reshuffle the trip you're on
            keep = [s for s in self.queue if self.trip_of.get(s.id) == self._active and self.eligible(s, now)]
        kept = {s.id for s in keep}
        stops = [s for s in self.plan.stops if self.eligible(s, now) and s.id not in kept]
        trips = ([keep] if keep else []) + plan_trips(stops, self.plan.anchor, self.pol, self.plan.dist)
        self._active = 0 if keep else None
        self.queue = [s for t in trips for s in t]
        self.trip_of = {s.id: i for i, t in enumerate(trips) for s in t}

    def _refresh(self, now, force_if_empty=False):
        elig = frozenset(s.id for s in self.plan.stops if self.eligible(s, now))
        grew = bool(elig - self._seen)
        self._seen = elig
        if grew:
            self._rebuild(now)
        elif not any(s.id in elig for s in self.queue) and (
                force_if_empty or now - self._last_rebuild >= self.REBUILD_EVERY_S):
            self._rebuild(now)

    def next(self, now, n=3):
        """Next n stops to visit. Empty while boxes haven't spawned yet."""
        self._refresh(now)
        return [s for s in self.queue if self.eligible(s, now)][:n]

    def _pick(self, now, k):
        self._refresh(now, force_if_empty=True)
        q = [s for s in self.queue if self.eligible(s, now)]
        return q[k - 1] if 1 <= k <= len(q) else None

    def _done(self, s, now):
        """s left the queue: at the end of its trip, replan right away."""
        self.queue.remove(s)
        trip = self.trip_of.get(s.id)
        if any(self.trip_of.get(o.id) == trip and self.eligible(o, now) for o in self.queue):
            self._active = trip
        else:
            self._active = None
            self._rebuild(now)
        self._seen = frozenset(i for i in self._seen if i != s.id)

    def took_nearest(self, now, k=1):
        """Mark the k-th listed next stop (1-based) as taken (out-of-order breaks)."""
        s = self._pick(now, k)
        if s is None:
            return None
        self.history.append(("took", s.id, self.taken_at.get(s.id)))
        self.taken_at[s.id] = now
        self.last_break = (now, s.id)
        self._done(s, now)
        return s

    def took(self, now):
        return self.took_nearest(now, 1)

    def took_at(self, x, y, at, now, radius=None, within=None):
        """Auto-detected take (detector box event at the broken breakable's position): the stop with a
        box within `radius` of (x, y) that was up at match time `at` is taken at `at`. `within`: only
        these stops qualify (position-only evidence counts on the current trip only). Same undo
        history as took()."""
        radius = self.pol["take_r"] if radius is None else radius
        ok = None if within is None else {s.id for s in within}
        best, bd = None, radius
        for s in self.plan.stops:
            if ok is not None and s.id not in ok:
                continue
            d = s.dist2d(x, y)
            if d <= bd and self.available(s, at):
                best, bd = s, d
        if best is None:
            return None
        return self._take(best, at, now)

    def _take(self, s, at, now):
        self.history.append(("took", s.id, self.taken_at.get(s.id)))
        self.taken_at[s.id] = at
        self.last_break = (now, s.id)
        if s in self.queue:
            self._done(s, now)
        else:
            self._seen = frozenset(i for i in self._seen if i != s.id)
        return s

    def arrive(self, xy, now, among=None):
        """Position-only progress: the player (world x, y; None = marker lost) has stood at a stop of
        the current trip for arrive_dwell_s -> that stop is visited (taken now). Stops on another
        level than the lane (roof / below ground) never count: the marker has no height. among: the stops
        that qualify instead of the current trip (nearby mode: the boxes shown around you). -> Stop|None"""
        if xy is None:
            if now - self._dwell[2] > self.pol["arrive_gap_s"]:
                self._dwell = (None, 0.0, 0.0)
            return None
        az, dz = self.plan.anchor[2], self.pol["roof_dz"]
        here, hd = None, self.pol["arrive_r"]
        for s in (self.current_trip(now) if among is None else among):
            if abs(s.z - az) > dz:
                continue
            d = s.dist2d(xy[0], xy[1])
            if d <= hd:
                here, hd = s, d
        if here is None or here.id == getattr(self, "_undone", None):
            if here is None:
                self._undone = None          # walked away: an undone stop can be visited again
            self._dwell = (None, 0.0, 0.0)
            return None
        sid, since, last = self._dwell
        if sid != here.id or now - last > self.pol["arrive_gap_s"] or now < last:
            self._dwell = (here.id, now, now)
            return None
        self._dwell = (sid, since, now)
        if now - since < self.pol["arrive_dwell_s"]:
            return None
        self._dwell = (None, 0.0, 0.0)
        return self._take(here, now, now)

    def skip(self, now):
        s = self._pick(now, 1)
        if s is None:
            return None
        self.history.append(("skip", s.id, self.skipped.get(s.id)))
        self.skipped[s.id] = now
        self._done(s, now)
        return s

    def undo(self):
        if not self.history:
            return None
        action, sid, prev = self.history.pop()
        if action == "abandon":              # one Num0 brings back the whole walked-away trip
            restore = list(prev)
            for i, p in restore:
                if p is None:
                    self.skipped.pop(i, None)
                else:
                    self.skipped[i] = p
            ids = [i for i, _ in restore]
        else:
            store = self.taken_at if action == "took" else self.skipped
            if prev is None:
                store.pop(sid, None)
            else:
                store[sid] = prev
            ids = [sid]
        back = [self._by_id[i] for i in ids]
        # back to the head of the queue, once, in the trip you're on
        self.queue = back + [o for o in self.queue if o.id not in ids]
        if self.gate.get("state") == "hold":
            # undoing what closed the trip (its last take / the walk-away): that trip is shown again, alone
            k = max(self.trip_of.values(), default=-1) + 1
            for i in ids:
                self.trip_of[i] = k
            self._active = k
            self.gate = {"state": "open", "ids": set(ids), "d_open": None, "away": None}
        else:
            head = next((o for o in self.queue[len(back):]), None)
            for i in ids:
                self.trip_of[i] = self.trip_of.get(head.id, 0) if head else 0
        self._seen = self._seen | set(ids)   # not a "new" stop: don't replan it away
        self._undone = sid if action != "abandon" else None   # arrival must not re-take it while you stand there
        return back[0]

    def respawns(self, now):
        """(stop, respawn_at) for taken stops still down, soonest first."""
        out = [(s, self.taken_at[s.id] + s.respawn_s) for s in self.plan.stops
               if s.id in self.taken_at and not self.available(s, now)]
        return sorted(out, key=lambda x: x[1])

    def reorder_from(self, xy, now, gain=0.1, max_perm=5):
        """Re-order the remaining stops of the current trip for the cheapest walk from the player's
        position `xy` (world x, y) through every stop and back to the lane anchor. The trip is the
        same set of stops; only the order changes, and only when it saves > `gain` (no flicker while
        the player walks). Card numbers, hotkeys and both map views follow the queue. -> changed?"""
        if xy is None:
            return False
        trip = self.current_trip(now)
        if len(trip) < 2 or len(trip) > max_perm:
            return False
        lead = self._lead_costs(xy, trip)
        d, anchor = self.plan.dist, self.plan.anchor

        def cost(seq):
            return lead[seq[0].id] + sum(d(a.p, b.p) for a, b in zip(seq, seq[1:])) + d(seq[-1].p, anchor)
        best = min(itertools.permutations(trip), key=cost)
        if cost(best) >= cost(trip) * (1 - gain) - 1e-6:
            return False
        ids = {s.id for s in trip}
        slots = [i for i, s in enumerate(self.queue) if s.id in ids]
        for i, s in zip(slots, best):
            self.queue[i] = s
        return True

    def _lead_costs(self, xy, trip):
        """Player -> each stop: walking distance on the nav grid (cached per player cell), else 2D."""
        g = self.plan.grid
        if g is None:
            return {s.id: math.hypot(s.x - xy[0], s.y - xy[1]) for s in trip}
        key = (g.to_cell(*xy), tuple(s.id for s in trip))
        if getattr(self, "_lead_key", None) != key:
            row = g.distances(xy, [s.p[:2] for s in trip], self.pol["trip_budget"])
            self._lead_key = key
            self._lead = {s.id: (v if v != math.inf else 3 * math.hypot(s.x - xy[0], s.y - xy[1]))
                          for s, v in zip(trip, row)}
        return self._lead

    def current_trip(self, now):
        """Available stops of the trip the next stop belongs to (for the map panel)."""
        nxt = self.next(now, 1)
        if not nxt:
            return []
        k = self.trip_of.get(nxt[0].id)
        return [s for s in self.queue if self.trip_of.get(s.id) == k and self.eligible(s, now)]

    # ---- shown-trip lifecycle ------------------------------------------------
    def _near(self, trip, xy):
        return min(s.dist2d(xy[0], xy[1]) for s in trip)

    def _open(self, trip, xy):
        self._active = self.trip_of.get(trip[0].id)          # a mid-trip replan keeps this trip as-is
        self.gate = {"state": "open", "ids": {s.id for s in trip},
                     "d_open": None if xy is None else self._near(trip, xy), "away": None}

    def _hold(self, now, why):
        self._active = None
        self.gate = {"state": "hold", "why": why, "until": now + self.pol["post_trip_hold_s"],
                     "ids": {s.id for s in self.plan.stops if self.eligible(s, now)}}

    def _promote(self, new, now):
        """Put the trip holding the best newly-up stop first (that is the trip worth reopening for)."""
        cand = [s for s in self.queue if s.id in new and self.eligible(s, now)]
        if not cand:
            return
        k = self.trip_of.get(max(cand, key=lambda s: s.value).id)
        self.queue = [s for s in self.queue if self.trip_of.get(s.id) == k] + \
                     [s for s in self.queue if self.trip_of.get(s.id) != k]

    def abandon(self, now):
        """Skip every remaining stop of the shown trip for one respawn cycle (one undo entry)."""
        ids = [i for i in self.gate.get("ids", ()) if self.eligible(self._by_id[i], now)]
        if not ids:
            return []
        self.history.append(("abandon", None, [(i, self.skipped.get(i)) for i in ids]))
        for i in ids:
            self.skipped[i] = now
        self.queue = [s for s in self.queue if s.id not in ids]
        self._seen = frozenset(i for i in self._seen if i not in ids)
        self._active = None
        self._rebuild(now)
        return [self._by_id[i] for i in ids]

    def shown(self, now, xy=None):
        """The trip the views show right now (card BOXES, minimap route, zoom) + the transition this call
        made: None | 'open' | 'done' | 'abandon' | 'new' | 'again'. xy: player world (x, y) or None.
        Idempotent within one tick: transitions happen once.
          ready -> open     a trip is up
          open  -> hold     every stop of it taken / visited / skipped ('done'), or walked away ('abandon')
          hold  -> open     a stop that was NOT up when it closed is up now ('new': its trip goes first), or
                            post_trip_hold_s is over and you are back in lane ('again')"""
        pol, g = self.pol, self.gate
        trip = self.current_trip(now)
        st = g.get("state", "ready")
        if st == "ready":
            if not trip:
                return [], None
            self._open(trip, xy)
            return trip, "open"
        if st == "open":
            ids = g["ids"]
            if all(not self.eligible(self._by_id[i], now) for i in ids if i in self._by_id):
                self._hold(now, "done")
                return [], "done"
            cur = {s.id for s in trip}
            if trip and cur & ids:
                g["ids"] = cur                               # follows re-orders and undos
            elif trip:                                       # replanned under it: follow the new head trip
                self._open(trip, xy)
                g = self.gate
            if xy is not None:
                rest = [self._by_id[i] for i in g["ids"] if self.eligible(self._by_id[i], now)]
                d = self._near(rest, xy) if rest else 0.0
                if g["d_open"] is None:
                    g["d_open"] = d
                if d <= pol["abandon_r"] or d <= g["d_open"] + pol["abandon_margin"]:
                    g["away"] = None
                    g["d_open"] = min(g["d_open"], d)
                elif g["away"] is None or d < g["away"][1] - pol["abandon_slack"]:
                    g["away"] = (now, d)
                elif now - g["away"][0] >= pol["abandon_s"] and d > g["away"][1]:
                    self.abandon(now)
                    self._hold(now, "abandon")
                    return [], "abandon"
            return trip, None
        # hold
        elig = {s.id for s in self.plan.stops if self.eligible(s, now)}
        g["ids"] &= elig                                     # gone (taken / skipped) and back later = new
        new = elig - g["ids"]
        if new:
            self._promote(new, now)
            trip = self.current_trip(now)
            if trip and {s.id for s in trip} & new:
                self._open(trip, xy)
                return trip, "new"
        if trip and now >= g["until"] and (xy is None or math.hypot(
                xy[0] - self.plan.anchor[0], xy[1] - self.plan.anchor[1]) <= pol["back_in_lane_r"]):
            self._open(trip, xy)
            return trip, "again"
        return [], None

    # ---- nearby mode -------------------------------------------------------------
    def nearby(self, now, xy, radius=None):
        """Boxes up and not taken within `radius` (straight line) of the player at xy (world x, y), nearest
        first by WALKING distance (nav grid; straight line where unknown) -> [(stop, walk_units)]. Skips
        don't apply here (nothing is prescribed); taking a box removes it at once."""
        if xy is None:
            return []
        r = self.pol["nearby_r"] if radius is None else radius
        near = [s for s in self.plan.stops if self.available(s, now) and s.dist2d(xy[0], xy[1]) <= r]
        if not near:
            return []
        walk = self._walk_from(xy, near)
        out = sorted(((s, walk[s.id]) for s in near), key=lambda t: (t[1], t[0].id))
        return out[:self.pol["nearby_max"]]

    def _walk_from(self, xy, stops):
        """Player -> each stop: walking distance (cached per player cell + stop set), else 2D."""
        g = self.plan.grid
        straight = {s.id: math.hypot(s.x - xy[0], s.y - xy[1]) for s in stops}
        if g is None:
            return straight
        key = (g.to_cell(*xy), tuple(s.id for s in stops))
        if getattr(self, "_near_key", None) != key:
            row = g.distances(xy, [s.p[:2] for s in stops], self.pol["nearby_walk_limit"])
            self._near_key = key
            self._near_walk = {s.id: (v if v != math.inf else 1.5 * straight[s.id]) for s, v in zip(stops, row)}
        return self._near_walk

    # ---- chain mode ----------------------------------------------------------------
    def active(self, now):
        """Boxing right now: a box broke within box_active_s, or you are off your lane (roam())."""
        lb = self.last_break
        if lb is not None and 0 <= now - lb[0] <= self.pol["box_active_s"]:
            return True
        ru = getattr(self, "roam_until", None)
        return ru is not None and now <= ru

    def roam(self, now, xy, lane_path):
        """Feed your position (world x, y; None = marker lost) against your lane's centre line: off it for
        off_lane_hold_s opens the box views until off_lane_grace_s after you are back. -> off lane now?"""
        if xy is None or not lane_path:
            return False
        off = dist_to_path(xy[:2], lane_path) > self.pol["off_lane_r"]
        if not off:
            self._off_since = None
            return False
        since = getattr(self, "_off_since", None)
        if since is None or now < since:
            since = self._off_since = now
        if now - since >= self.pol["off_lane_hold_s"]:
            self.roam_until = now + self.pol["off_lane_grace_s"]
            return True
        return False

    def _known_ids(self):
        """The known pro / community chain for this lane + side as stop ids in order ([] = none)."""
        if self.known is None:
            pts = known_chain(self.plan.lane, self.plan.team)
            ids = []
            for x, y in pts or ():
                st = min(self.plan.stops, key=lambda o: o.dist2d(x, y), default=None)
                if st is not None and st.dist2d(x, y) <= self.pol["known_match_r"] and st.id not in ids:
                    ids.append(st.id)
            self.known = ids
        return self.known

    def _chain_build(self, now, origin):
        """Up, untaken boxes chained from origin (x, y): the known chain (known_routes.chain_for) from its
        point nearest you, wrapping (its routes are loops), then greedy nearest-next by walking distance; capped by chain_max / chain_max_s / chain_leg_max."""
        pol, d = self.pol, self.plan.dist
        up = {s.id: s for s in self.plan.stops if self.available(s, now)}
        if not up:
            return []
        seq = []
        known = [i for i in self._known_ids() if i in up]
        if known:
            k0 = min(range(len(known)), key=lambda k: up[known[k]].dist2d(*origin))
            seq = [up[i] for i in known[k0:] + known[:k0]]       # the known routes are loops: wrap
        first = self._walk_from(origin, list(up.values()))
        out, t, here = [], 0.0, None
        rest = dict(up)
        on_known = bool(seq)
        while rest and len(out) < (pol.get("chain_known_max", pol["chain_max"]) if on_known else pol["chain_max"]):
            from_known = bool(seq)
            if seq:
                nxt = seq.pop(0)
                if nxt.id not in rest:
                    continue
                leg = first[nxt.id] if here is None else self._leg(here, nxt)
                if not math.isfinite(leg):
                    leg = nxt.dist2d(*origin)
            else:
                cands = [(first[o.id] if here is None else d(here.p, o.p), o) for o in rest.values()]
                leg, nxt = min(cands, key=lambda c: (c[0], c[1].id))
            if out and leg > pol["chain_leg_max"] and not from_known:
                break                        # greedy only: the pros' own hops are kept
            t += (leg + nxt.dwell_u) / pol["speed_ups"]
            if out and t > pol["chain_max_s"] and not from_known:
                break
            if not seq:
                on_known = False             # known chain exhausted: greedy caps apply to the tail
            out.append(nxt)
            rest.pop(nxt.id)
            here = nxt
        return out

    def chain(self, now, xy=None):
        """The chained box line while boxing (active()), else []. Sticky: the order is kept while you walk
        it; rebuilt after every break (from where you are / the box you just broke), when one of its boxes
        is gone, or when you walked away from it. -> [Stop]"""
        if not self.active(now):
            self._chain = None
            return []
        c = getattr(self, "_chain", None)
        lb = self.last_break
        if xy is None and lb is None:
            return []                        # opened by roaming, marker lost: nothing to chain from
        origin = tuple(xy) if xy is not None else (self._by_id[lb[1]].x, self._by_id[lb[1]].y)
        stale = (c is None or (lb is not None and c["built"] < lb[0]) or any(not self.available(self._by_id[i], now) for i in c["ids"])
                 or not c["ids"])
        if not stale and xy is not None:
            stale = self._by_id[c["ids"][0]].dist2d(*xy) > self.pol["chain_rebuild_r"]
        if stale:
            ids = [s.id for s in self._chain_build(now, origin)]
            c = self._chain = {"ids": ids, "built": now}
        return [self._by_id[i] for i in c["ids"]]

    def chain_eta_s(self, chain, xy=None):
        """Walking + breaking time of the whole line from xy (else from its first box)."""
        if not chain:
            return 0.0
        v = self.pol["speed_ups"]
        lead = self._walk_from(xy, chain)[chain[0].id] if xy is not None else 0.0
        lead = lead if math.isfinite(lead) else chain[0].dist2d(*xy)
        return (lead + sum(self._leg(a, b) for a, b in zip(chain, chain[1:])) + sum(s.dwell_u for s in chain)) / v

    def _leg(self, a, b):
        """Walking distance a -> b; pros' hops our flat nav grid can't walk (ziplines, jump pads, drops)
        fall back to the straight line instead of 'unreachable'."""
        x = self.plan.dist(a.p, b.p)
        return x if math.isfinite(x) else math.hypot(a.x - b.x, a.y - b.y)


class HealTracker:
    """The floating healing orbs ("healing spirits", citadel_pickup_floating_health; gamedata 'healing':
    map positions + misc-entities timing). Nothing on screen says an orb was taken, so walking through
    one counts as taking it (pickup radius 138 u + marker error): it shows as down until it respawns.
    Others' pickups are invisible - an orb shown up may already be gone."""

    POL = {"take_r": 220.0,          # marker within this of the orb = you picked it up
           "show_r": 2600.0}         # orbs drawn on the box map within this of you (~the zoom crop)

    def __init__(self, gd, pol=None):
        self.pol = dict(self.POL, **(pol or {}))
        self.orbs = [(float(o["x"]), float(o["y"]), float(o.get("first_s", 180.0)), float(o.get("respawn_s", 120.0)))
                     for o in (gd.get("healing") or [])]
        self.taken_at = {}

    def up(self, i, now):
        x, y, first, resp = self.orbs[i]
        t = self.taken_at.get(i)
        return now >= first and (t is None or now - t >= resp)

    def arrive(self, now, xy):
        """You passed over an orb that was up -> taken now. -> [orb index]"""
        if xy is None:
            return []
        got = []
        for i, (x, y, _f, _r) in enumerate(self.orbs):
            if math.hypot(x - xy[0], y - xy[1]) <= self.pol["take_r"] and self.up(i, now):
                self.taken_at[i] = now
                got.append(i)
        return got

    def near(self, now, xy):
        """[(x, y, up, back_in_s)] within show_r of you (all spawned-or-not orbs; down ones say when back)."""
        if xy is None:
            return []
        out = []
        for i, (x, y, first, resp) in enumerate(self.orbs):
            if math.hypot(x - xy[0], y - xy[1]) > self.pol["show_r"]:
                continue
            up = self.up(i, now)
            t = self.taken_at.get(i)
            back = 0.0 if up else (first - now if t is None else t + resp - now)
            out.append((x, y, up, max(0.0, back)))
        return out


def known_chain(lane, team):
    """Known pro / community box chain for a lane + side from known_routes.py (if present): a list of
    (x, y) world points in walking order, or None. Tolerant of the module's exact API: the first of
    chain_for / known_chain / get_chain / route_for; items may be (x, y[, z]), dicts or objects with x / y."""
    try:
        from . import known_routes as K
    except Exception:
        return None
    for name in ("chain_for", "known_chain", "get_chain", "route_for"):
        fn = getattr(K, name, None)
        if callable(fn):
            try:
                pts = fn(lane, team)
            except Exception:
                return None
            break
    else:
        return None
    out = []
    for p in pts or ():
        try:
            if isinstance(p, dict):
                out.append((float(p["x"]), float(p["y"])))
            elif hasattr(p, "x"):
                out.append((float(p.x), float(p.y)))
            else:
                out.append((float(p[0]), float(p[1])))
        except Exception:
            continue
    return out or None
