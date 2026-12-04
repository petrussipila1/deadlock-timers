"""Known box routes: the long chains creators / pros actually walk, as ordered game-file breakables.

player feedback: "does box routes actually use the mainstream best box routes or is that just some fable determined
one?" and "show a box route as a long line ... chain boxes like the pros go get them, no matter what."

Data: data/known_routes.json (packaged copy of research/box_routes.json, built by tools/known_routes.py from
the on-screen coordinates of Leif's City Never Sleeps route videos; sources, method and confidence are in
the file). Per lane x side there is ONE chain: the minute-long route first, then the boxes the same
author's shorter routes add, in his order.

    chain_for(lane, team, t, pos, up_boxes, taken) -> Chain (a list of box dicts, in walking order)
    label_for(lane, team)                          -> what to call it + where it comes from
    routes_for(lane, team)                         -> every known route of that lane / side
    validate(gd)                                   -> stored stops the game data no longer has (failure rows)

Pure: no I/O except the one cached read of the data file. No known route (other lane name, file missing,
all its boxes down) = an empty Chain, and the caller falls back to its own planner.
"""
import json
import math
from pathlib import Path

DATA = Path(__file__).resolve().parent / "data" / "known_routes.json"

KNOWN_ROUTES_POLICY = {
    "version": "2026-11-28a",
    "match_r": 150.0,      # an up / taken box given by position is this chain box if this close (2D) ...
    "match_dz": 250.0,     # ... and, when a z is given, on the same level
    "exact_r": 1.0,        # validate(): a stored stop must sit on a game-data breakable
}

_cache = {}


def load(path=None):
    """The route data ({} when the file is missing or broken: see status())."""
    path = Path(path) if path else DATA
    key = str(path)
    if key not in _cache:
        try:
            _cache[key] = (json.loads(path.read_text()), None)
        except Exception as e:           # no file / bad json: no known routes, the planner carries on
            _cache[key] = ({}, repr(e)[:200])
    return _cache[key][0]


def status(path=None):
    """{'ok', 'error', 'routes', 'lanes'}: for a health line / failure row; never raises."""
    data = load(path)
    err = _cache[str(Path(path) if path else DATA)][1]
    return {"ok": bool(data.get("routes")) and err is None, "error": err,
            "routes": sum(1 for r in data.get("routes", ()) if r.get("stops")),
            "lanes": sorted(data.get("primary", {}))}


def _key(lane, team):
    return f"{lane}|{int(team)}"


def routes_for(lane, team, path=None):
    """Known routes of this lane + side, the long one first ([] = none)."""
    data = load(path)
    try:
        ids = data.get("primary", {}).get(_key(lane, team), ())
    except (TypeError, ValueError):
        return []
    by_id = {r["id"]: r for r in data.get("routes", ())}
    return [by_id[i] for i in ids if i in by_id and by_id[i].get("stops")]


def label_for(lane, team, path=None):
    """What the control center shows: {'label': 'standard York route', 'source': 'Leif, Optimized Box Routes
    (City Never Sleeps), 2026-10-26', 'url', 'confidence', 'premise'} or None."""
    rs = routes_for(lane, team, path)
    if not rs:
        return None
    src = load(path).get("sources", {}).get(rs[0]["source"], {})
    return {"label": f"standard {lane} route",
            "source": f"{src.get('author', '?')}, {src.get('title', '?')}, {src.get('date', '?')}",
            "url": src.get("url", ""), "confidence": rs[0].get("confidence", ""),
            "premise": src.get("premise", ""), "route": rs[0]["name"]}


class Chain(list):
    """Ordered box dicts ({'x', 'y', 'z', 'kind', 'first_s', 'respawn_s', 'route', 'sure'}) + where the
    chain comes from. Empty (falsy) = no known route applies: fall back to the planner."""
    label = ""
    source = ""
    url = ""
    confidence = ""
    routes = ()


def _xyz(p):
    """(x, y, z|None) of a point given as a tuple / list, a dict or an object with x / y[/ z]."""
    if isinstance(p, dict):
        return float(p["x"]), float(p["y"]), (float(p["z"]) if p.get("z") is not None else None)
    if hasattr(p, "x"):
        z = getattr(p, "z", None)
        return float(p.x), float(p.y), (float(z) if z is not None else None)
    return float(p[0]), float(p[1]), (float(p[2]) if len(p) > 2 and p[2] is not None else None)


def _matched(boxes, points, pol):
    """Indices of the chain boxes the given positions are: each position is its NEAREST chain box within
    match_r (crates of one stack sit ~80 u apart: a radius alone would take the neighbours too)."""
    out = set()
    for p in points or ():
        try:
            x, y, z = _xyz(p)
        except Exception:
            continue
        best, bd = None, pol["match_r"]
        for i, b in enumerate(boxes):
            if z is not None and abs(b["z"] - z) > pol["match_dz"]:
                continue
            d = math.hypot(b["x"] - x, b["y"] - y)
            if d <= bd:
                best, bd = i, d
        if best is not None:
            out.add(best)
    return out


def full_chain(lane, team, path=None):
    """Every box of the lane + side's known routes once, in route order (long route first)."""
    out, seen = [], set()
    for r in routes_for(lane, team, path):
        for s in r["stops"]:
            k = (s["x"], s["y"], s["z"])
            if k in seen:
                continue
            seen.add(k)
            out.append({"x": s["x"], "y": s["y"], "z": s["z"], "kind": s["kind"], "first_s": s.get("first_s"),
                        "respawn_s": s.get("respawn_s"), "route": r["id"], "sure": bool(s.get("sure"))})
    return out


def chain_for(lane, team, t=None, pos=None, up_boxes=None, taken=None, wrap=True, path=None,
              pol=KNOWN_ROUTES_POLICY):
    """The known chain for the player's lane / side, ready to draw as one long line.

    lane      'York' | 'Broadway' | 'Greenwich' (gamedata lane name); team 0 = Hidden King, 1 = Archmother
    t         match seconds: boxes whose spawn group is not up yet (first_s > t) are left out. None = all.
    pos       player (x, y[, z]) or the box just broken: the chain starts at its box nearest to that point
              and runs on in route order; with wrap, the boxes before that point follow at the end (the
              routes are loops from the lane back to the lane). None = from the route's own start.
    up_boxes  positions of the boxes that are up right now (the caller's truth: spawned, not broken).
              Given -> only chain boxes among them stay. None -> every spawned box counts as up.
    taken     positions of boxes that are down (broken, waiting for respawn): skipped.
    -> Chain (list of box dicts in order; .label 'standard <lane> route', .source, .url, .confidence).
       Empty when there is no known route here or none of its boxes is up: use the planner."""
    out = Chain()
    info = label_for(lane, team, path)
    if info is None:
        return out
    out.label, out.source, out.url, out.confidence = info["label"], info["source"], info["url"], info["confidence"]
    out.routes = tuple(r["id"] for r in routes_for(lane, team, path))
    boxes = full_chain(lane, team, path)
    if t is not None:
        boxes = [b for b in boxes if b["first_s"] is None or b["first_s"] <= t]
    if up_boxes is not None:
        up = _matched(boxes, up_boxes, pol)
        boxes = [b for i, b in enumerate(boxes) if i in up]
    if taken:
        down = _matched(boxes, taken, pol)
        boxes = [b for i, b in enumerate(boxes) if i not in down]
    if boxes and pos is not None:
        x, y, z = _xyz(pos)

        def far(i):
            b = boxes[i]
            d = math.hypot(b["x"] - x, b["y"] - y)
            # a box above / below you (roof, tunnel) is not 'nearest' just because it shares your x, y
            return (d + (abs(b["z"] - z) if z is not None else 0.0), i)
        k = min(range(len(boxes)), key=far)
        boxes = boxes[k:] + (boxes[:k] if wrap else [])
    out.extend(boxes)
    return out


def validate(gd, path=None, pol=KNOWN_ROUTES_POLICY):
    """Stored stops vs the current game data -> list of problem rows (empty = all good). A map patch that
    moves / removes a box or changes its spawn group shows up here: rerun tools/known_routes.py."""
    br = gd.get("breakables", ())
    index = {}
    for b in br:
        index.setdefault((round(b["x"] / 64), round(b["y"] / 64)), []).append(b)
    rows = []
    for r in load(path).get("routes", ()):
        for n, s in enumerate(r.get("stops", ())):
            cx, cy = round(s["x"] / 64), round(s["y"] / 64)
            near = [b for dx in (-1, 0, 1) for dy in (-1, 0, 1) for b in index.get((cx + dx, cy + dy), ())
                    if math.dist((b["x"], b["y"], b["z"]), (s["x"], s["y"], s["z"])) <= pol["exact_r"]]
            if not near:
                rows.append({"route": r["id"], "stop": n, "problem": "no breakable here", "x": s["x"], "y": s["y"]})
                continue
            b = near[0]
            if b["kind"] != s["kind"]:
                rows.append({"route": r["id"], "stop": n, "problem": f"kind {s['kind']} -> {b['kind']}"})
            if b.get("first_s") != s.get("first_s") or b.get("respawn_s") != s.get("respawn_s"):
                rows.append({"route": r["id"], "stop": n, "problem": "spawn timing changed",
                             "was": [s.get("first_s"), s.get("respawn_s")],
                             "now": [b.get("first_s"), b.get("respawn_s")]})
    return rows
