"""Build deadlock_timers/data/gamedata.json from api.deadlock-api.com assets.

The assets API is extracted from the game files, so this is ground truth for a
given client version. The overlay calls refresh() itself when the installed
game is newer than the data; manual use:

    python3 -m deadlock_timers.datarefresh            # fetch latest + rebuild
    python3 -m deadlock_timers.datarefresh --offline  # rebuild from data/raw/*.json

Stdlib only, so it runs under WSL python3 and Windows py.exe alike.
"""
import argparse
import datetime as dt
import json
import sys
import os
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
RAW = ROOT / "data" / "raw"
OUT = Path(__file__).resolve().parent / "data" / "gamedata.json"
API = "https://api.deadlock-api.com/v1/"
VERSIONS_FILE = "client_versions.json"
ENDPOINTS = {  # raw filename -> api path (all but client-versions accept ?client_version=, per openapi.json)
    "assets_map.json": "assets/map",
    "assets_misc-entities.json": "assets/misc-entities",
    "assets_generic-data.json": "assets/generic-data",
    "assets_heroes.json": "assets/heroes",
    "assets_items.json": "assets/items",
    "client_versions.json": "assets/client-versions",
}
VERSIONED = {fname for fname in ENDPOINTS if fname != VERSIONS_FILE}
SCHEMA_VERSION = 1


class RefreshError(Exception):
    """An online refresh could not fetch every asset - nothing was written."""


class DataSchemaError(Exception):
    """The upstream asset schema no longer matches what build() expects."""


def fetch(path, **params):
    url = API + path + ("?" + urllib.parse.urlencode(params) if params else "")
    req = urllib.request.Request(url, headers={"User-Agent": "deadlock-timers/1"})
    with urllib.request.urlopen(req, timeout=120) as r:
        return json.load(r)


def world_from_rel(left, top, radius):
    """Minimap-relative -> world xy. Verified on crates: x=-8976 <-> left 0.0826."""
    return left * 2 * radius - radius, radius - top * 2 * radius


GROUPS = Path(__file__).resolve().parent / "data" / "breakable_groups.json"
GROUP_POLICY = {"version": "2026-11-28a", "match_r": 2.0}   # API position <-> map origin (same numbers, rounding)


def load_groups(path=GROUPS):
    """The map's breakable spawn groups (tools/map_breakables.py, from the game files). None if absent."""
    try:
        return json.loads(Path(path).read_text())
    except (OSError, ValueError):
        return None


def attach_spawn_groups(breakables, groups, pol=GROUP_POLICY):
    """Stamp every breakable with its spawn group + (first_s, respawn_s) from the game files.
    The assets API has positions/kinds only; WHEN a box exists is per-entity map data. A breakable
    with no match (map changed since the extraction) gets group None -> consumers treat it as
    unconfirmed ('likely'), and the pipeline flags the table as stale. -> summary dict."""
    desc = (groups or {}).get("spawn_time_desc") or []
    index = {}
    for r in (groups or {}).get("breakables") or []:
        index.setdefault((round(r[0] / 64), round(r[1] / 64)), []).append(r)
    unmatched = 0
    for b in breakables:
        cx, cy = round(b["x"] / 64), round(b["y"] / 64)
        best, bd = None, pol["match_r"]
        for dx in (-1, 0, 1):
            for dy in (-1, 0, 1):
                for r in index.get((cx + dx, cy + dy), ()):
                    d = max(abs(r[0] - b["x"]), abs(r[1] - b["y"]), abs(r[2] - b["z"]))
                    if d <= bd and r[4] == b["kind"]:
                        best, bd = r, d
        if best is None:
            b["group"], b["first_s"], b["respawn_s"] = None, None, None
            unmatched += 1
            continue
        g = best[3]
        over = best[5] if len(best) > 5 else {}
        b["group"] = g
        b["first_s"] = over.get("initial_spawn_time_override", desc[g]["first_s"])
        b["respawn_s"] = over.get("respawn_time_override", desc[g]["respawn_s"])
    return {"source": (groups or {}).get("source"), "game_build": (groups or {}).get("game_build"),
            "spawn_time_desc": desc, "unmatched": unmatched,
            "extra_in_map": max(0, len((groups or {}).get("breakables") or []) - (len(breakables) - unmatched))}


def healing_orbs(raw, groups):
    """Floating healing orbs ("healing spirits"): positions from the map file (tools/map_breakables.py
    -> breakable_groups.json 'healing'), timing from misc-entities citadel_pickup_floating_health.
    -> [{x, y, z, first_s, respawn_s}] ([] when the map extraction predates them)."""
    by_class = {e.get("class_name"): e for e in raw["assets_misc-entities.json"]}
    e = by_class.get("citadel_pickup_floating_health") or {}
    first, resp = float(e.get("spawn_delay") or 180.0), float(e.get("respawn_time") or 120.0)
    out = []
    for r in (groups or {}).get("healing") or []:
        x, y, z = r[:3]
        over = r[3] if len(r) > 3 and r[3] is not None and r[3] >= 0 else first
        out.append({"x": x, "y": y, "z": z, "first_s": over, "respawn_s": resp})
    return out


def build(raw, groups=None):
    """Pure: raw asset dicts (+ the map's breakable spawn groups) -> gamedata. Raises DataSchemaError
    if upstream shape changed."""
    try:
        gd = _build(raw)
        groups = groups if groups is not None else load_groups()
        gd["breakable_groups"] = attach_spawn_groups(gd["breakables"], groups)
        gd["healing"] = healing_orbs(raw, groups)
        return gd
    except DataSchemaError:
        raise
    except (KeyError, TypeError, IndexError, AttributeError) as e:
        raise DataSchemaError(f"asset schema changed? {type(e).__name__}: {e}") from e


def _build(raw):
    m, misc, gen = raw["assets_map.json"], raw["assets_misc-entities.json"], raw["assets_generic-data.json"]
    R = m["radius"]
    by_class = {e["class_name"]: e for e in misc}

    def camp_timer(cls):
        e = by_class[cls]
        return {"first": e["initial_spawn_delay_in_seconds"], "respawn": e["spawn_interval_in_seconds"],
                "source": f"misc-entities:{cls}"}

    def respawn_timer(cls):
        e = by_class[cls]
        return {"first": e["initial_spawn_time"], "respawn": e["respawn_time"], "source": f"misc-entities:{cls}"}

    timers = {
        "weak": camp_timer("neutral_camp_weak"),
        "medium": camp_timer("neutral_camp_medium"),
        "strong": camp_timer("neutral_camp_strong"),
        "vault": camp_timer("neutral_camp_vaults"),
        "midboss": camp_timer("neutral_camp_midboss"),
        "bug": camp_timer("neutral_camp_bug"),
        "breakable": respawn_timer("citadel_breakable_prop_wooden_crate"),
        "statue": respawn_timer("citadel_breakable_item_container"),
        "powerup": {"first": by_class["citadel_item_powerup_spawner"]["initial_spawn_time"],
                    "respawn": by_class["citadel_item_powerup_spawner"]["spawn_interval"],
                    "source": "misc-entities:citadel_item_powerup_spawner"},
        "floating_health": {"first": by_class["citadel_pickup_floating_health"]["spawn_delay"],
                            "respawn": by_class["citadel_pickup_floating_health"]["respawn_time"],
                            "source": "misc-entities:citadel_pickup_floating_health"},
        "rejuv_buff": {"duration": gen["rejuv_params"]["rejuvinator_buff_duration"],
                       "source": "generic-data:rejuv_params.rejuvinator_buff_duration"},
    }

    def pt(e, **extra):
        x, y, z = e["position"]
        return {"x": round(x, 1), "y": round(y, 1), "z": round(z, 1),
                "left": round(e["left_relative"], 4), "top": round(e["top_relative"], 4), **extra}

    ents = m["entities"]
    breakables = ([pt(e, kind="crate") for e in ents["crates"]]
                  + [pt(e, kind="tough_crate") for e in ents["tough_crates"]]
                  + [pt(e, kind="statue") for e in ents["golden_statues"]])
    objectives = {}
    for k, v in m["objective_positions"].items():
        x, y = world_from_rel(v["left_relative"], v["top_relative"], R)
        objectives[k] = {"x": round(x, 1), "y": round(y, 1), "left": v["left_relative"], "top": v["top_relative"]}

    lanes = [{"index": i, "name": l["lane_name"], "color": l.get("css_class")}
             for i, l in enumerate(gen["lane_info"]) if l["lane_name"] not in ("Unused", "Enemy")]
    # Ziplines run along each lane base-to-base; their colour matches lane_info
    # colours, so they are the most accurate world-space lane centerlines we have.
    lane_by_rgb = {}
    for l in gen["lane_info"]:
        c = l.get("color")
        if c and l["lane_name"] not in ("Unused", "Enemy"):
            lane_by_rgb[(c["red"], c["green"], c["blue"])] = l["lane_name"]
    lane_paths = {}
    for z in m["zipline_paths"]:
        rgb = tuple(int(z["color"].lstrip("#")[i:i + 2], 16) for i in (0, 2, 4))
        name = lane_by_rgb.get(rgb)
        if name is None:
            raise DataSchemaError(f"zipline colour {z['color']} matches no lane - schema changed?")
        o = z["origin"]
        lane_paths[name] = [[round(o[0] + p[0], 1), round(o[1] + p[1], 1), round(o[2] + p[2], 1)]
                            for p in z["P0_points"]]

    # NB: do not filter on in_development - live heroes (e.g. Violet, Baba) carry it too
    heroes = sorted(({"id": h["id"], "name": h["name"]} for h in raw["assets_heroes.json"]
                     if h.get("player_selectable") and not h.get("disabled")),
                    key=lambda h: h["name"])
    items = sorted(({"id": i["id"], "name": i["name"], "class": i["class_name"], "slot": i.get("item_slot_type"),
                     "tier": i.get("item_tier"), "cost": i.get("cost"), "active": bool(i.get("is_active_item"))}
                    for i in raw["assets_items.json"] if i.get("type") == "upgrade" and i.get("shopable")),
                   key=lambda i: (i["tier"] or 0, i["name"]))

    try:                       # compact item/hero facts for the build planner (installed copies have no raw/)
        from .buildplan import build_facts
        facts = build_facts(raw["assets_items.json"], raw["assets_heroes.json"])
    except Exception:
        facts = None
    try:                       # hero -> 4 abilities (id, name, slot) for the ability-order advisor
        from .abilities import build_table
        abilities = build_table(raw["assets_heroes.json"], raw["assets_items.json"])
    except Exception:
        abilities = None
    return {
        "build_facts": facts,
        "schema": SCHEMA_VERSION,
        "client_version": max(raw["client_versions.json"]),
        "built_at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
        "source": "api.deadlock-api.com/v1/assets (extracted from game files)",
        "map_radius": R,
        "minimap_url": m["images"].get("minimap"),
        "timers": timers,
        # team 0 = Hidden King (amber, y<0 half), team 1 = Archmother (sapphire, y>0 half)
        "teams": {"0": "Hidden King", "1": "Archmother"},
        "camps": [pt(c, name=c["name"], kind=c["kind"],
                     side=("contested" if abs(c["position"][1]) < 1200 else ("0" if c["position"][1] < 0 else "1")))
                  for c in m["neutral_camps"]],
        "breakables": breakables,
        "urn_spawns": [pt(e) for e in ents["soul_urn_spawns"]],
        "urn_pads": [pt(e) for e in ents["soul_urn_pads"]],
        "powerups": [pt(e) for e in ents["bridge_buffs"]],
        "rifts": [pt(e) for e in ents["unstable_rifts"]],
        "shops": [pt(e, team=e.get("team"), kind=e.get("kind")) for e in ents["shops"]],
        "objectives": objectives,
        "lanes": lanes,
        "lane_paths": lane_paths,
        "heroes": heroes,
        "items": items,
        "abilities": abilities,
    }


def timer_diff(old, new):
    """Human-readable list of timer changes between two gamedata dicts."""
    out = []
    for k in sorted(set(old.get("timers", {})) | set(new.get("timers", {}))):
        a, b = old.get("timers", {}).get(k), new.get("timers", {}).get(k)
        strip = (lambda t: {x: y for x, y in (t or {}).items() if x != "source"})
        if strip(a) != strip(b):
            out.append(f"{k}: {strip(a)} -> {strip(b)}")
    return out


PATCH_POLICY = {
    "version": "patch-1 (2026-11-28)",
    # A stats window starts at the build that last changed GAMEPLAY (items, heroes, abilities, build facts).
    # Builds that only touch other files (e.g. Valve's "minor update" 6883) keep the previous boundary,
    # so live stats aren't thrown away for a cosmetic build. A new gameplay build starts at its Steam
    # release time (steam-info version_datetime, UTC), floored to the hour.
    "steam_info": "assets/steam-info/all",
}


def gameplay_hash(gd):
    import hashlib
    f = dict(gd.get("build_facts") or {})
    for k in ("client_version", "patch_boundary_unix", "research"):
        f.pop(k, None)
    blob = json.dumps([gd.get("heroes"), gd.get("items"), gd.get("abilities"), f], sort_keys=True, default=str)
    return hashlib.sha256(blob.encode()).hexdigest()[:16]


def build_release_unix(build, fetch=fetch):
    """Steam release time of `build` (hour-floored UTC unix), None when unknown. Never raises."""
    try:
        for si in fetch(PATCH_POLICY["steam_info"]):
            if int(si.get("client_version", -1)) == int(build):
                t = dt.datetime.fromisoformat(str(si["version_datetime"]).replace("Z", "+00:00"))
                if t.tzinfo is None:
                    t = t.replace(tzinfo=dt.timezone.utc)
                return int(t.timestamp()) // 3600 * 3600
    except Exception:
        return None
    return None


def assign_patch(gd, old, offline, fetch=fetch):
    """Stamp gd with gameplay_hash, patches {build: boundary} and build_facts.patch_boundary_unix."""
    gd["gameplay_hash"] = h = gameplay_hash(gd)
    patches = {str(k): v for k, v in ((old or {}).get("patches") or {}).items()}
    v = str(gd["client_version"])
    if v not in patches:
        prev = (old or {}).get("client_version")
        if old and old.get("gameplay_hash") == h and patches.get(str(prev)):
            patches[v] = patches[str(prev)]                  # no gameplay change: same stats window
        elif not offline:
            b = build_release_unix(gd["client_version"], fetch)
            if b:
                patches[v] = b
    gd["patches"] = patches
    if patches.get(v) and isinstance(gd.get("build_facts"), dict):
        gd["build_facts"]["patch_boundary_unix"] = patches[v]
    return gd


def _write_atomic(f, text):
    tmp = f.with_name(f.name + ".tmp")
    tmp.write_text(text)
    os.replace(tmp, f)


def refresh(offline=False, raw_dir=RAW, out=OUT, fetch=fetch, patch_fetch=None):
    """Fetch (unless offline) + rebuild. Returns the new gamedata dict.

    Online is all-or-nothing: client-versions first -> latest v, then every
    asset pinned to client_version=v, all into memory. ANY fetch failure (or a
    schema error in build) raises before a single raw file or gamedata.json is
    touched, so old timers are never stamped with a new client_version.
    Offline rebuilds from raw_dir. Writes are atomic (tmp + os.replace).
    patch_fetch: lets an offline rebuild (CI pipeline: raw assets come from its cache) still look up a
    new gameplay build's Steam release time for the patch boundary (one light steam-info call)."""
    raw_dir, out = Path(raw_dir), Path(out)
    raw = {}
    if offline:
        for fname in ENDPOINTS:
            raw[fname] = json.loads((raw_dir / fname).read_text())
    else:
        try:
            versions = fetch(ENDPOINTS[VERSIONS_FILE])
            v = max(int(x) for x in versions)
        except Exception as e:
            raise RefreshError(f"fetch {ENDPOINTS[VERSIONS_FILE]} failed: {e!r}") from e
        raw[VERSIONS_FILE] = versions
        for fname in VERSIONED:
            try:
                raw[fname] = fetch(ENDPOINTS[fname], client_version=v)
            except Exception as e:
                raise RefreshError(f"fetch {ENDPOINTS[fname]} (client_version={v}) failed: {e!r}") from e
    gd = build(raw)  # may raise DataSchemaError - still nothing written
    old = None
    if out.exists():
        try:
            old = json.loads(out.read_text())
            gd["timer_changes"] = timer_diff(old, gd) if old.get("client_version") != gd["client_version"] \
                else old.get("timer_changes", [])
        except ValueError:
            pass
    assign_patch(gd, old, offline and patch_fetch is None, patch_fetch or fetch)
    if not offline:
        raw_dir.mkdir(parents=True, exist_ok=True)
        for fname, data in raw.items():
            _write_atomic(raw_dir / fname, json.dumps(data))
    out.parent.mkdir(parents=True, exist_ok=True)
    _write_atomic(out, json.dumps(gd, indent=1))
    return gd


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--offline", action="store_true", help="use data/raw only, no network")
    a = ap.parse_args()
    try:
        gd = refresh(a.offline)
    except (RefreshError, DataSchemaError) as e:
        print(f"ERROR {type(e).__name__}: {e} (nothing written)", file=sys.stderr)
        sys.exit(1)
    t = gd["timers"]
    print(f"gamedata v{gd['client_version']}: {len(gd['camps'])} camps, {len(gd['breakables'])} breakables, "
          f"{len(gd['heroes'])} heroes, {len(gd['items'])} items; "
          f"weak {t['weak']['first']}/{t['weak']['respawn']} midboss {t['midboss']['first']}/{t['midboss']['respawn']}")


if __name__ == "__main__":
    main()
