"""Known (community / pro) box routes: video footage -> ordered breakable chains.

    python3 tools/known_routes.py                 # tracks -> research/box_routes.json + packaged copy
    python3 tools/known_routes.py --compare       # + known route vs our planner, per lane x side
    python3 tools/known_routes.py --tracks OCRDIR # rebuild research/box_route_tracks.json from OCR dumps

Why this exists: nobody publishes box routes as data. They are videos ("you do this, then you pick up
this"). Leif's two City Never Sleeps videos were recorded with cl_showpos on, so every frame carries the
player's world position (x y z) in the corner. Read that, and a route is no longer an opinion about a
video: it is the ordered list of gamedata breakables the creator's path actually passes.

Pipeline (each step re-runnable on its own):
  1. OCR (outside this repo, throwaway venv: yt-dlp + imageio-ffmpeg + rapidocr-onnxruntime; no system
     packages): 5 fps crops of the `pos:` row -> OCRDIR/<video id>.json = [{"t": s, "txt": "x y z"}].
  2. --tracks: parse + clean (longest speed-consistent subsequence: OCR drops / swaps digits, a wrong
     number is a teleport and is thrown out) -> research/box_route_tracks.json (the committed evidence).
  3. default: split by the video's chapter list, snap each path to the CURRENT gamedata breakables
     (within KNOWN_POLICY pass_r / pass_dz), order by time of closest approach -> box_routes.json.
     A map patch that moves boxes = rerun step 3; stops that no longer snap show up as lower counts,
     and deadlock_timers.known_routes.validate() names every stored stop that left the game data.

A new source = one SOURCES entry (+ its OCR dump). Videos without on-screen coordinates (Piggy, Wouks,
Toast, Natan) are listed as corroborating sources only: their routes cannot be read off exactly.
"""
import argparse
import json
import math
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from deadlock_timers import routes as R  # noqa: E402

TRACKS = ROOT / "research" / "box_route_tracks.json"
OUT = ROOT / "research" / "box_routes.json"
PACKAGED = ROOT / "deadlock_timers" / "data" / "known_routes.json"

KNOWN_POLICY = {
    "version": "2026-11-28a",
    "fps": 5.0,
    "v_max": 2400.0,        # u/s between kept samples (dash-jump / zipline peaks ~2200 on the vel readout)
    "v_slack": 80.0,
    "teleport_pen": 8,      # a break in the track must be worth this many consistent samples
    "look_back": 60,        # samples (12 s) the cleaner may bridge
    "interp_max_s": 2.5,    # longer holes in the track are not bridged when snapping
    "pass_r": 200.0,        # ~5 m: path this close (2D) to a breakable = taken (melee / dash / slide reach)
    "pass_dz": 250.0,       # ... on the same level (roof and tunnel boxes share x, y with the street)
    "sure_r": 120.0,        # within this = 'sure'; pass_r = 'likely' (may have been shot or skipped)
    "boundary_s": 3.0,      # a teleport this close to a chapter mark is the real route start
    "min_stops": 3,
    "path_step_s": 1.0,     # stored polyline resolution
}


def _c(s):
    m, sec = s.split(":")
    return int(m) * 60 + int(sec)


# lane names as the creators say them -> gamedata lane. Leif's 'Left / Right' are from that side's own
# minimap (Archmother sees the map rotated 180 deg): checked against the tracks (see lane_check).
def _lane(team_word, lane_word):
    team = 0 if team_word == "HK" else 1
    lane = {"Mid": "Broadway", "Blue": "Broadway", "Yellow": "York", "Green": "Greenwich",
            "Left": "York" if team == 0 else "Greenwich", "Right": "Greenwich" if team == 0 else "York"}[lane_word]
    return lane, team


SOURCES = {
    "leif_optimized": {
        "url": "https://www.youtube.com/watch?v=ls2P06a74HU", "video": "ls2P06a74HU",
        "title": "Optimized Box Routes (City Never Sleeps)", "author": "Leif", "date": "2026-10-26",
        "credibility": "movement / box-route specialist, 28k subs; 280k views in a month (most-watched box-route "
                       "video of the patch); BoxRun mod's sample routes are built from creator videos like this",
        "extraction": "exact: cl_showpos coordinates on screen, read per frame",
        "premise": "about one minute per route: one laner SKIPS A WAVE and makes it up with boxes while the "
                   "partner takes the wave; 'Short' = sub-30 s routes for the boxes the long one leaves",
        "chapters": [("HK Mid Long", "0:00"), ("HK Mid Short", "0:54"), ("HK Right Long", "1:21"),
                     ("HK Right Short", "2:20"), ("HK Left Long", "2:49"), ("M Mid Long", "3:54"),
                     ("M Mid Short", "4:53"), ("M Right Long", "5:19"), ("M Right Short", "6:17"),
                     ("M Right Extra", "6:47"), ("M Left Long", "7:01"), ("M Left Short", "8:00"),
                     ("Outro", "8:27")],
    },
    "leif_tech": {
        "url": "https://www.youtube.com/watch?v=cNJ8UG5-slM", "video": "cNJ8UG5-slM",
        "title": "Box Routing and Tech (City Never Sleeps)", "author": "Leif", "date": "2026-10-11",
        "credibility": "same author, 149k views",
        "extraction": "exact: cl_showpos coordinates on screen (missing in 3 chapters: M Blue IV, M Green I, "
                      "M Yellow III were recorded without the overlay)",
        "premise": "20-30 s routes that do NOT miss a wave; 'most don't repeat boxes for that lane'",
        "chapters": [("HK Yellow I", "1:37"), ("HK Yellow II", "2:06"), ("HK Yellow III", "2:38"),
                     ("HK Yellow IV", "3:04"), ("HK Yellow V", "3:36"), ("HK Blue I", "4:05"),
                     ("HK Blue II", "4:33"), ("HK Blue III", "5:02"), ("HK Green I", "5:34"),
                     ("HK Green II", "6:05"), ("HK Green III", "6:39"), ("HK Green IV", "7:08"),
                     ("HK Green V", "7:45"), ("M Blue I", "8:09"), ("M Blue II", "8:38"),
                     ("M Blue III", "9:06"), ("M Blue IV", "10:17"), ("M Green I", "10:57"),
                     ("M Green II", "11:25"), ("M Green III", "11:57"), ("M Green IV", "12:25"),
                     ("M Green V", "12:57"), ("M Yellow I", "13:33"), ("M Yellow Ia", "14:08"),
                     ("M Yellow II", "14:27"), ("M Yellow III", "14:48"), ("Outro", "15:16")],
    },
}

# read / watched, no coordinates to extract: what they add is in "general" below
CORROBORATING = [
    {"id": "piggy", "url": "https://www.youtube.com/watch?v=clLXyccPoLA", "author": "Piggy", "date": "2026-10-02",
     "title": "BEST HEAVY-BOX AND HEALING BAT ROUTES FOR ALL LANES.",
     "credibility": "pro player / coach (self-described), 36k subs, 64k views", "extraction": "none (gameplay "
     "footage, 'you do this, pick up this'); transcript read"},
    {"id": "wouks", "url": "https://www.youtube.com/watch?v=W_r-7JGl9S8", "author": "Wouks - Deadlock Academy",
     "date": "2026-10-18", "title": "NOUVELLE MAP DEADLOCK : tout en detail (+ ROUTES BOX)",
     "credibility": "Eternus (self-described, 'mes routes de caisses Eternus'), FR, 23k views",
     "extraction": "none (route chapters 11:15-22:00 have no commentary and no coordinates); theory part read"},
    {"id": "natan", "url": "https://www.youtube.com/watch?v=Hj3p8cSiN_M", "author": "Natan", "date": "2026-10-02",
     "title": "The ULTIMATE NEW Boxes & Healing Bats Guide for Deadlock", "credibility": "13k views; rank not stated",
     "extraction": "none; transcript read (when / why to box, route classes: aggressive / neutral / passive / gank)"},
    {"id": "toast", "url": "https://www.youtube.com/watch?v=uVV6YrhmMwI", "author": "Toast", "date": "2026-11-09",
     "title": "Deadlock Box Routes For Every lane", "credibility": "small channel (10 subs, 1.2k views), most recent",
     "extraction": "none (no transcript, no coordinates); description read: 3 routes per lane x side, 2 'long' ones"},
    {"id": "ryezor", "url": "https://www.youtube.com/watch?v=927z5Is31qA", "author": "Ryezor", "date": "2026-10-06",
     "title": "Every NEW Heavy Crate Location in Deadlock (City Never Sleeps)", "credibility": "1.3k views; "
     "written up by guides-factory.com/guides/deadlock-tough-crates-guide (wiki fact-check 2026-10-19)",
     "extraction": "landmark list of tough crates per lane (73 counted; game files: 78)"},
    {"id": "poshypop", "url": "https://poshypop.com/resources/heavy-crates", "author": "POSHYPOP", "date": "2026-10-25",
     "title": "Deadlock Heavy Crate Map", "credibility": "coach / creator (34k subs); checked against game files "
     "(build of 2026-10-25): 74 heavy crates = 60 at 3:00 + 8 at 5:00 + 6 at 10:00",
     "extraction": "counts + spawn schedule (ours from the map file: 64 + 8 + 6 = 78 at build 6883)"},
    {"id": "wiki", "url": "https://deadlock.wiki/Crate", "author": "deadlock.wiki", "date": "2026-10",
     "title": "Crate / Crate update history", "credibility": "community wiki",
     "extraction": "timings: 3:00 / +3:00 (since 2026-05-22); tunnels 5:00 / +5:00 (since 2026-09-16); bell "
                   "tower + sunken plaza 5:00 / +3:00; room above mid boss 10:00; values 23 + 2/min at 60 % "
                   "(crate), 46 + 4/min at 100 % (tough crate, added 2026-09-29)"},
    {"id": "guides_factory", "url": "https://guides-factory.com/guides/deadlock-farming-guide", "author": "ItzMaze "
     "(from AndrewChicken's 2026-10-02 video)", "date": "2026-10", "title": "Deadlock Farming: Haunts, Tough Crates "
     "& Fast Soul Routes", "credibility": "secondary write-up of creator videos",
     "extraction": "one Archmother yellow loop in words (Guardian crates -> Fairfax Tower behind the Curiosity Shop)"},
]

GENERAL = [
    {"claim": "First box wave is 3:00: win / shove the 2:30 wave, then box. At 3:00 the enemy can barely hurt "
              "the Guardian, so the first run is the most valuable one.", "sources": ["leif_tech", "natan",
              "guides_factory"], "confidence": "high"},
    {"claim": "Wave first, boxes second; tell your lane partner before leaving. A wave is worth ~216 + 4/min "
              "souls to each of two laners = more than four tough boxes or ~16 crates, so a no-miss route has "
              "20-30 s (waves every 30 s).", "sources": ["leif_tech", "natan", "piggy", "wouks"], "confidence": "high"},
    {"claim": "Since tough boxes (2026-09-29) one laner skipping a wave for a ~1 minute route is accepted play: "
              "the partner takes the full 400-soul wave, the runner makes up his 216 with boxes.",
     "sources": ["leif_optimized", "wouks", "toast"], "confidence": "high"},
    {"claim": "Disagreement: Piggy argues against the long routes ('by the time you come back your tower is "
              "dead'): short, close routes only. Leif and Toast publish both and leave the choice to the lane state.",
     "sources": ["piggy", "leif_optimized", "toast"], "confidence": "high (that they disagree)"},
    {"claim": "Tough box = always pays, twice a crate: ~3.5 crates in expectation. Routes are built around "
              "tough boxes; lone crates far from lane are skipped early.", "sources": ["leif_tech", "piggy", "ryezor"],
     "confidence": "high"},
    {"claim": "Side lanes at 3:00: the two tough boxes by the bridge + the buff boxes next to the lane first.",
     "sources": ["wouks", "ryezor"], "confidence": "medium"},
    {"claim": "5:00: bell tower (Hidden King side, 4 tough boxes) and sunken plaza (Archmother side, 4 tough "
              "boxes) are ~200 free souls during lane; tunnels 5:00 / +5:00 for the tunnel heroes.",
     "sources": ["wouks", "piggy", "wiki"], "confidence": "high (matches the map's spawn groups 1 and 3)"},
    {"claim": "10:00: room above the mid boss (6 tough boxes + buff boxes, ~600 souls).",
     "sources": ["wouks", "piggy", "wiki"], "confidence": "high (spawn group 2)"},
    {"claim": "Mid (Broadway) has the fewest boxes near lane: 'path backwards' toward your own base.",
     "sources": ["piggy"], "confidence": "medium (Leif's mid routes do go back toward base first)"},
    {"claim": "Greenwich: the Archmother side (theater) is the best 3:00 box area of the map; Piggy calls the "
              "other Greenwich side 'terrible'. Hidden King has 3 more crates, 4 more tough boxes and 6 more buff "
              "boxes overall (~420 souls on a full clear at 10:00).", "sources": ["wouks", "piggy"],
     "confidence": "medium (two creators; which Greenwich side Piggy means is only visible in the footage)"},
    {"claim": "Routes are run with movement tech (dash onto boxes, slide, heavy-melee mantle, ziplines, jump "
              "pads, steam vents). Leif re-recorded on slow heroes: 4-5 s slower per route than on a fast one.",
     "sources": ["leif_tech", "leif_optimized"], "confidence": "high"},
    {"claim": "Box routes combined with small Haunts: no source gives a concrete box + camp rotation. Generic "
              "advice only: wave -> nearby camp -> lane from 2:00, boxes on the way.", "sources": ["natan"],
     "confidence": "unknown (not found)"},
    {"claim": "Solo vs duo lane: every source assumes the duo lane (a partner who holds the wave). Nothing found "
              "for a solo lane.", "sources": [], "confidence": "unknown (not found)"},
]

NUM = re.compile(r"-?\d{1,5}\.\d\d")


# ---------- step 2: OCR text -> clean track -----------------------------------
def parse_pos(txt):
    txt = txt.replace("—", "-").replace("–", "-").replace(",", ".").replace("O", "0").replace("o", "0")
    parts = txt.split()
    if len(parts) == 3 and all(NUM.fullmatch(p) for p in parts):
        p = [float(v) for v in parts]
    else:
        glued = txt.replace(" ", "")
        mm = NUM.findall(glued)
        if len(mm) != 3 or "".join(mm) != glued:
            return None
        p = [float(v) for v in mm]
    if abs(p[0]) > 11000 or abs(p[1]) > 11000 or not -1500 < p[2] < 4000:
        return None
    return p


def clean_track(samples, pol=KNOWN_POLICY):
    """samples [(t, [x, y, z])] -> the longest subsequence whose consecutive points are reachable at v_max,
    allowing real teleports (route changes) at a price. -> [(t, x, y, z)]"""
    n = len(samples)
    best, prev = [1] * n, [-1] * n
    for i in range(n):
        ti, pi = samples[i]
        for j in range(max(0, i - pol["look_back"]), i):
            tj, pj = samples[j]
            ok = math.dist(pi, pj) <= pol["v_max"] * (ti - tj) + pol["v_slack"]
            v = best[j] + 1 - (0 if ok else pol["teleport_pen"])
            if v > best[i]:
                best[i], prev[i] = v, j
    i = max(range(n), key=lambda k: (best[k], k))
    keep = []
    while i >= 0:
        keep.append(i)
        i = prev[i]
    return [(round(samples[k][0], 1), *[round(v) for v in samples[k][1]]) for k in reversed(keep)]


def build_tracks(ocr_dir, pol=KNOWN_POLICY):
    out = {"policy": pol["version"], "note": "t = video seconds, x y z = cl_showpos world position (rounded)",
           "videos": {}}
    for sid, src in SOURCES.items():
        raw = json.loads((Path(ocr_dir) / f"{src['video']}.json").read_text())
        samples = [(r["t"], p) for r in raw for p in [parse_pos(r["txt"])] if p]
        tr = clean_track(samples, pol)
        out["videos"][src["video"]] = {"source": sid, "frames": len(raw), "parsed": len(samples), "kept": len(tr),
                                       "track": tr}
        print(f"{sid}: {len(raw)} frames, {len(samples)} parsed, {len(tr)} kept")
    TRACKS.write_text(json.dumps(out, separators=(",", ":")) + "\n")


# ---------- step 3: track -> routes -------------------------------------------
def _teleport(a, b, pol):
    return math.dist(a[1:], b[1:]) > pol["v_max"] * (b[0] - a[0]) + pol["v_slack"]


def chapter_segments(track, chapters, pol=KNOWN_POLICY):
    """Per chapter: the samples of that route. Chapter marks are typed by hand (a second or two off); a
    teleport within boundary_s of a mark is the real boundary."""
    jumps = [b[0] for a, b in zip(track, track[1:]) if _teleport(a, b, pol)]

    def snap(t):
        near = [j for j in jumps if abs(j - t) <= pol["boundary_s"]]
        return min(near, key=lambda j: abs(j - t)) if near else t
    out = []
    for (name, s), (_, e) in zip(chapters, chapters[1:]):
        s, e = snap(_c(s)), snap(_c(e))
        seg = [p for p in track if s <= p[0] < e]
        # a teleport inside a chapter: keep the longest continuous piece (the route itself)
        pieces = [[]]
        for p in seg:
            if pieces[-1] and _teleport(pieces[-1][-1], p, pol):
                pieces.append([])
            pieces[-1].append(p)
        seg = max(pieces, key=len)
        out.append((name, seg, len(pieces)))
    return out


def _closest(b, a, c):
    """Closest approach of segment a->c (track samples) to breakable b: (2D distance, dz, t)."""
    dx, dy = c[1] - a[1], c[2] - a[2]
    L = dx * dx + dy * dy
    u = 0.0 if L == 0 else max(0.0, min(1.0, ((b["x"] - a[1]) * dx + (b["y"] - a[2]) * dy) / L))
    return (math.hypot(b["x"] - a[1] - u * dx, b["y"] - a[2] - u * dy),
            a[3] + u * (c[3] - a[3]) - b["z"], a[0] + u * (c[0] - a[0]))


def snap_stops(seg, breakables, pol=KNOWN_POLICY):
    out = []
    for i, b in enumerate(breakables):
        best = None
        for a, c in zip(seg, seg[1:]):
            if c[0] - a[0] > pol["interp_max_s"]:
                continue
            if min(abs(a[1] - b["x"]), abs(c[1] - b["x"])) > 1500 or min(abs(a[2] - b["y"]), abs(c[2] - b["y"])) > 1500:
                continue
            d, dz, t = _closest(b, a, c)
            if abs(dz) <= pol["pass_dz"] and (best is None or d < best[0]):
                best = (d, dz, t)
        if best and best[0] <= pol["pass_r"]:
            out.append((best[2], i, best[0]))
    return sorted(out)


def route_value(stops, minute=3.0):
    kinds = {}
    for s in stops:
        kinds[s["kind"]] = kinds.get(s["kind"], 0) + 1
    return R.stop_value(kinds, minute), kinds


def build_routes(gd, tracks, pol=KNOWN_POLICY):
    br = gd["breakables"]
    routes = []
    for sid, src in SOURCES.items():
        track = [tuple(p) for p in tracks["videos"][src["video"]]["track"]]
        for name, seg, pieces in chapter_segments(track, src["chapters"], pol):
            if name == "Outro":
                continue
            w = name.split()
            lane, team = _lane("HK" if w[0] == "HK" else "M", w[1])
            rid = f"{sid}:{name}"
            if len(seg) < 10:
                routes.append({"id": rid, "source": sid, "name": name, "lane": lane, "team": team, "stops": [],
                               "status": "no coordinates on screen in this chapter"})
                continue
            t0 = seg[0][0]
            stops = []
            for t, i, d in snap_stops(seg, br, pol):
                b = br[i]
                stops.append({"x": b["x"], "y": b["y"], "z": b["z"], "kind": b["kind"], "group": b.get("group"),
                              "first_s": b.get("first_s"), "respawn_s": b.get("respawn_s"),
                              "at_s": round(t - t0, 1), "pass_u": round(d),
                              "sure": d <= pol["sure_r"]})
            if len(stops) < pol["min_stops"]:
                routes.append({"id": rid, "source": sid, "name": name, "lane": lane, "team": team, "stops": [],
                               "status": "track too short / no boxes on it"})
                continue
            val, kinds = route_value(stops)
            path, last = [], -1e9
            for p in seg:
                if p[0] - last >= pol["path_step_s"]:
                    path.append([p[1], p[2], p[3]])
                    last = p[0]
            path.append(list(seg[-1][1:]))
            nearest = {}
            for s in stops:
                ln = min(gd["lane_paths"], key=lambda n: R.dist_to_path((s["x"], s["y"]), gd["lane_paths"][n]))
                nearest[ln] = nearest.get(ln, 0) + 1
            own = sum(1 for s in stops if R.depth(s["y"], team) >= 0)
            kind = ("long" if "Long" in name else "short" if "Short" in name else "extra" if "Extra" in name
                    else "no-miss")
            marks = []
            for st in stops:                     # the walk in the game's own place names (nearest camp)
                st["landmark"] = R._landmark((st["x"], st["y"]), gd.get("camps", []),
                                             R.ROUTE_POLICY["landmark_max_r"])
                if st["landmark"] and (not marks or marks[-1] != st["landmark"]):
                    marks.append(st["landmark"])
            holes = sum(1 for a, c in zip(seg, seg[1:]) if c[0] - a[0] > pol["interp_max_s"])
            routes.append({
                "id": rid, "source": sid, "name": name, "lane": lane, "team": team, "kind": kind,
                "video_s": [seg[0][0], seg[-1][0]], "duration_s": round(seg[-1][0] - seg[0][0], 1),
                "start": list(seg[0][1:]), "end": list(seg[-1][1:]),
                "n": len(stops), "kinds": kinds, "value_3min": round(val),
                "first_wave_n": sum(1 for s in stops if s["first_s"] == 180.0),
                "later_groups": sorted({int(s["first_s"]) for s in stops if s["first_s"] and s["first_s"] > 180.0}),
                "sure_n": sum(1 for s in stops if s["sure"]),
                "own_half_n": own, "lane_check": nearest,
                "confidence": ("high" if holes == 0 and pieces == 1 else "medium"),
                "track_holes": holes, "track_pieces": pieces,
                "landmarks": marks, "stops": stops, "path": path})
    return routes


# the long line per lane x side: the minute-long route first, then what the same author's shorter routes
# add (in his order). chain_for() rotates it to where the player is.
def primary(routes):
    out = {}
    order = {"long": 0, "short": 1, "extra": 2, "no-miss": 3}
    for r in routes:
        if r.get("stops"):
            out.setdefault(f"{r['lane']}|{r['team']}", []).append(r)
    return {k: [r["id"] for r in sorted(v, key=lambda r: (order[r["kind"]], r["source"], r["video_s"][0]))]
            for k, v in sorted(out.items())}


def build(gd, tracks, pol=KNOWN_POLICY):
    routes = build_routes(gd, tracks, pol)
    return {
        "schema": 1, "policy": dict(pol), "game_build": gd.get("client_version"),
        "map_era": "City Never Sleeps (2026-09-29 map rework; tough crates added). Sources 2026-10-02..11-09.",
        "method": "player world positions read off the videos' cl_showpos overlay (5 fps), snapped to the "
                  "game-file breakables: a box the path passes within pass_r on its level is a stop, in the "
                  "order passed. Not read: whether each box was actually broken (sure = within sure_r).",
        "sources": {k: {a: b for a, b in v.items() if a != "chapters"} for k, v in SOURCES.items()},
        "corroborating": CORROBORATING, "general": GENERAL,
        "primary": primary(routes), "routes": routes,
    }


# ---------- comparison with our planner ---------------------------------------
def compare(gd, data, grid=None, pol=R.ROUTE_POLICY):
    """Per lane x side: the known long route vs what our planner offers at 3:00 (trip 1, and all trips)."""
    rows = []
    by_id = {r["id"]: r for r in data["routes"]}
    for key, ids in data["primary"].items():
        lane, team = key.split("|")
        team = int(team)
        plan = R.plan_route(gd, lane, team, grid=grid)
        tr = R.RouteTracker(plan)
        tr.next(180.0)
        ours_all = [s for s in tr.queue if tr.eligible(s, 180.0)]
        trip1 = tr.current_trip(180.0)

        def members(stops):
            return {(round(x), round(y)) for s in stops for x, y in s.members}
        long = by_id[ids[0]]
        kn = {(round(s["x"]), round(s["y"])) for s in long["stops"] if s["first_s"] == 180.0}
        in_stops = members(plan.stops)
        o1, oa = members(trip1), members(ours_all)
        val = lambda stops: sum(R.stop_value(s.kinds, 3) for s in stops)  # noqa: E731
        kn_val, _ = route_value([s for s in long["stops"] if s["first_s"] == 180.0])
        rows.append({
            "lane": lane, "team": team, "known": long["name"], "known_n": len(kn), "known_value": round(kn_val),
            "known_s": long["duration_s"], "known_rate": round(kn_val / max(1.0, long["duration_s"]), 1),
            "ours_trip1_n": len(o1), "ours_trip1_value": round(val(trip1)),
            "ours_trip1_s": round(plan.eta_s(trip1), 1) if trip1 else 0.0,
            "ours_trip1_rate": round(val(trip1) / max(1.0, plan.eta_s(trip1)), 1) if trip1 else 0.0,
            "ours_all_n": len(oa), "ours_all_value": round(val(ours_all)),
            "ours_all_s": round(sum(plan.eta_s(t) for t in _trips(tr, 180.0)), 1),
            "overlap_trip1": len(kn & o1), "overlap_all": len(kn & oa),
            "known_in_our_stops": len(kn & in_stops), "known_outside_corridor": len(kn - in_stops),
            "ours_not_in_known": len(oa - kn),
        })
    return rows


def _trips(tr, now):
    out = {}
    for s in tr.queue:
        if tr.eligible(s, now):
            out.setdefault(tr.trip_of.get(s.id), []).append(s)
    return list(out.values())


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--tracks", metavar="OCRDIR")
    ap.add_argument("--compare", action="store_true")
    a = ap.parse_args()
    if a.tracks:
        build_tracks(a.tracks)
    gd = R.load_gamedata()
    data = build(gd, json.loads(TRACKS.read_text()))
    text = json.dumps(data, indent=1) + "\n"
    OUT.write_text(text)
    PACKAGED.write_text(json.dumps(data, separators=(",", ":")) + "\n")
    for r in data["routes"]:
        if not r["stops"]:
            print(f"  {r['id']:38s} -- {r['status']}")
            continue
        print(f"  {r['id']:38s} {r['lane']:9s} t{r['team']} {r['duration_s']:5.1f}s n={r['n']:2d} sure={r['sure_n']:2d} "
              f"3:00={r['first_wave_n']:2d} val={r['value_3min']:4d} own={r['own_half_n']:2d} {r['confidence']:6s} "
              f"{r['kinds']} lanes={r['lane_check']}")
    if a.compare:
        try:
            from deadlock_timers.navgrid import load_grid
            grid = load_grid()
        except Exception:
            grid = None
        for row in compare(gd, data, grid):
            print(row)


if __name__ == "__main__":
    main()
