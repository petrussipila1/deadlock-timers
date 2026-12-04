"""Derived-artifact pipeline: everything the repo ships that is BUILT from upstream data.

    python3 tools/pipeline.py check [--json]          what is stale and why (no writes, light API calls)
    python3 tools/pipeline.py run [--only X] [--force] [--report F]
                                                      rebuild stale artifacts in dependency order,
                                                      validate, ALL-OR-NOTHING
    python3 tools/pipeline.py outputs                 tracked output paths (what CI commits)

Registry pattern: one Artifact per derived thing = name, deps, inputs it depends on, rebuild,
validator, staleness rule. A new artifact is one entry in REGISTRY (docs/RELEASING.md).
Kinds:
  rebuild  stale -> rebuilt by `run`
  manual   produced by a human (research); `check`/`run` flag it when its inputs move on, never rebuild it
  guard    patch-sensitive hand-made constants (crosshair key ids, shop layout); validators only,
           flagged for review when the game build passes the last reviewed one
All-or-nothing: each artifact's outputs are snapshotted right before its rebuild; any rebuild error or
validator problem (including guards/manual validators downstream of a rebuilt artifact) restores EVERY
snapshot and exits 1. Every run writes a report JSON (failure-as-data) and appends it to the state
file's history (STATE, kept in the CI cache next to the situational match store).
Game builds come from api.deadlock-api.com/v1/assets/client-versions (+ steam-info for the build time).
"""
import argparse
import datetime as dt
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PKG = ROOT / "deadlock_timers"
STATE = Path(os.environ.get("PIPELINE_STATE")
             or Path.home() / ".cache" / "deadlock-timers" / "pipeline" / "state.json")

PIPELINE_POLICY = {
    "version": "2026-11-28a",
    "api": "https://api.deadlock-api.com/v1/",
    "http_timeout_s": 60,
    "history_keep": 200,
    "gamedata": {"min_heroes": 40, "min_items": 100, "required_timers": ["weak", "medium", "strong", "midboss",
                                                                        "breakable", "powerup"],
                 "tests": ["tests.test_datarefresh"]},
    "situational": {                      # the HEAVY one: ~50 min for all heroes, ~1.5 GB RAM per hero job
        "min_interval_days": 6.5,         # never rebuilt more than ~weekly (API budget + runner time)
        "max_age_days": 14,               # rebuilt when this old even without a patch
        "patch_settle_h": 48,             # after a patch, wait for matches on the new build to accumulate
        "pool": 20000,                    # unfiltered matches added per rebuild (feeds every hero)
        "budget_mb": 12000,               # charged MB cap per rebuild (deadlock-api IP limit 65,000 MB/h)
        "jobs": 3,                        # parallel hero trainings (ubuntu-latest: 4 vCPU / 16 GB)
        "timeout_s": 3 * 3600,
        "min_models": 40,                 # heroes with a model (of ~44) for the rebuild to count
        "tests": ["tests.test_situational"]},
    "expert_counters": {"max_age_days": 7, "timeout_s": 1800, "tests": []},
    "builds_facts": {"tests": ["tests.test_buildplan", "tests.test_strategy"]},
    "guards_reviewed_build": 6882,        # bump after checking crosshair key ids + shop layout on a new build
    "guards": {"crosshair_keys": ["tests.test_crosshair"], "shop_layout": ["tests.test_shop"]},
}


# ------------------------------------------------------------------ context (all inputs, injectable)
class Context:
    """Lazily probed inputs. Tests pass `fetch`, `now`, `root` and `run` fakes."""

    def __init__(self, root=ROOT, fetch=None, now=None, run=None, state=None, pol=PIPELINE_POLICY):
        self.root, self.pol = Path(root), pol
        self._fetch = fetch or _fetch
        self.now = time.time() if now is None else now
        self.run = run or _run
        self.state = state if state is not None else load_state()
        self._cache = {}

    def _memo(self, key, fn):
        if key not in self._cache:
            self._cache[key] = fn()
        return self._cache[key]

    def latest_build(self):
        """Newest Deadlock client version known to the assets API."""
        return self._memo("build", lambda: max(int(v) for v in self._fetch("assets/client-versions")))

    def build_time(self, build):
        """Unix time of that build (steam-info version_datetime), None when unknown."""
        def get():
            try:
                for si in self._fetch("assets/steam-info/all"):
                    if int(si.get("client_version", -1)) == int(build):
                        return _parse_ts(si.get("version_datetime"))
            except Exception:
                return None
            return None
        return self._memo(("bt", build), get)

    def gamedata(self):
        try:
            return json.loads((self.root / "deadlock_timers" / "data" / "gamedata.json").read_text())
        except (OSError, ValueError):
            return {}

    def forget(self):
        """After a rebuild: re-read local files (gamedata may have changed); API answers stay cached."""
        self._cache = {k: v for k, v in self._cache.items() if k == "build" or (isinstance(k, tuple) and k[0] == "bt")}


def _fetch(path):
    req = urllib.request.Request(PIPELINE_POLICY["api"] + path, headers={"User-Agent": "deadlock-timers-pipeline/1"})
    with urllib.request.urlopen(req, timeout=PIPELINE_POLICY["http_timeout_s"]) as r:
        return json.load(r)


def _run(cmd, timeout, cwd=ROOT):
    """-> (returncode, tail of output). Subprocess: heavy builds get their own memory, crash isolated."""
    r = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, timeout=timeout)
    return r.returncode, ((r.stdout or "") + (r.stderr or ""))[-3000:]


def _parse_ts(s):
    if not s:
        return None
    try:
        return dt.datetime.fromisoformat(str(s).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def run_tests(ctx, modules, timeout=900):
    """Validator helper: [] or one problem line per failing test module run."""
    if not modules:
        return []
    code, out = ctx.run([sys.executable, "-m", "unittest", *modules], timeout)
    return [] if code == 0 else [f"tests failed ({' '.join(modules)}): {out[-600:]}"]


# ------------------------------------------------------------------ registry
@dataclass
class Artifact:
    name: str
    kind: str                              # rebuild | manual | guard
    outputs: list                          # paths relative to the repo root (files or dirs) - snapshotted
    deps: list = field(default_factory=list)
    inputs: list = field(default_factory=list)       # documentation: what moves it (game build, patch, age)
    stale: object = None                   # ctx -> [reasons]; [] = fresh
    rebuild: object = None                 # ctx -> None, raises on failure
    validate: object = None                # ctx -> [problems]; [] = valid
    enabled: object = None                 # ctx -> None | "reason it is disabled"
    commit: bool = True                    # outputs are tracked in git (CI commits them)
    note: str = ""


class PipelineError(Exception):
    pass


def _rel(ctx, *parts):
    return ctx.root.joinpath(*parts)


# ---- raw assets (data/raw: gitignored input cache; CI keeps it in the actions cache)
def _raw_build(ctx):
    try:
        return max(int(v) for v in json.loads(_rel(ctx, "data", "raw", "client_versions.json").read_text()))
    except (OSError, ValueError):
        return None


def raw_stale(ctx):
    sys.path.insert(0, str(ctx.root))
    from deadlock_timers.datarefresh import ENDPOINTS
    missing = [f for f in ENDPOINTS if not _rel(ctx, "data", "raw", f).exists()]
    if missing:
        return [f"data/raw missing {', '.join(sorted(missing))}"]
    have, latest = _raw_build(ctx), ctx.latest_build()
    return [f"game build {latest} > raw build {have}"] if have is None or have < latest else []


def raw_rebuild(ctx):
    """Every asset pinned to ONE client version (as datarefresh does), written only if all fetched."""
    sys.path.insert(0, str(ctx.root))
    from deadlock_timers.datarefresh import ENDPOINTS, VERSIONS_FILE
    versions = ctx._fetch(ENDPOINTS[VERSIONS_FILE])
    v = max(int(x) for x in versions)
    got = {VERSIONS_FILE: versions}
    for fname, path in ENDPOINTS.items():
        if fname != VERSIONS_FILE:
            got[fname] = ctx._fetch(f"{path}?client_version={v}")
    d = _rel(ctx, "data", "raw")
    d.mkdir(parents=True, exist_ok=True)
    for fname, data in got.items():
        (d / fname).write_text(json.dumps(data))


def raw_validate(ctx):
    sys.path.insert(0, str(ctx.root))
    from deadlock_timers.datarefresh import ENDPOINTS
    bad = []
    for f in ENDPOINTS:
        try:
            json.loads(_rel(ctx, "data", "raw", f).read_text())
        except (OSError, ValueError) as e:
            bad.append(f"data/raw/{f}: {type(e).__name__}")
    return bad


# ---- gamedata (cheap; every new client build)
def gamedata_stale(ctx):
    gd = ctx.gamedata()
    if not gd:
        return ["gamedata.json missing/unreadable"]
    have, latest = gd.get("client_version"), ctx.latest_build()
    if gd.get("schema") is None or have is None:
        return ["gamedata.json has no schema/client_version"]
    if int(have) < latest:
        return [f"game build {latest} > data build {have}"]
    if not _patch_boundary(ctx, int(have)):    # steam-info lagged / was down at the last rebuild: retry
        return [f"no patch boundary for build {have} yet"]
    try:                                        # the map extraction moved on (breakable_groups / healing)
        g = json.loads(_rel(ctx, "deadlock_timers", "data", "breakable_groups.json").read_text())
        used = (gd.get("breakable_groups") or {}).get("game_build")
        if g.get("game_build") and g.get("game_build") != used:
            return [f"map extraction is build {g.get('game_build')}, gamedata used {used}"]
        if g.get("healing") and len(gd.get("healing") or []) != len(g["healing"]):
            return ["healing orbs in the map extraction are not in gamedata yet"]
    except (OSError, ValueError):
        pass
    return []


def gamedata_rebuild(ctx):
    sys.path.insert(0, str(ctx.root))
    from deadlock_timers import datarefresh
    datarefresh.refresh(offline=True, raw_dir=_rel(ctx, "data", "raw"),
                        out=_rel(ctx, "deadlock_timers", "data", "gamedata.json"),
                        patch_fetch=ctx._fetch)    # offline assets, but a new gameplay build needs its boundary


def gamedata_validate(ctx):
    p, gd = ctx.pol["gamedata"], ctx.gamedata()
    bad = []
    for k in ("schema", "client_version", "timers", "camps", "heroes", "items", "lanes", "map_radius"):
        if not gd.get(k):
            bad.append(f"gamedata: missing {k}")
    if len(gd.get("heroes") or []) < p["min_heroes"]:
        bad.append(f"gamedata: {len(gd.get('heroes') or [])} heroes < {p['min_heroes']}")
    if len(gd.get("items") or []) < p["min_items"]:
        bad.append(f"gamedata: {len(gd.get('items') or [])} items < {p['min_items']}")
    for t in p["required_timers"]:
        if not isinstance((gd.get("timers") or {}).get(t), dict):
            bad.append(f"gamedata: timer {t} missing")
    if not gd.get("build_facts"):
        bad.append("gamedata: build_facts missing (buildplan.build_facts failed)")
    return bad + run_tests(ctx, p["tests"])


# ---- situational models (heavy; patch boundary + age, throttled weekly)
def _models(ctx):
    d = _rel(ctx, "deadlock_timers", "data", "situational")
    out = {}
    for f in sorted(d.glob("hero_*.json")) if d.is_dir() else []:
        try:
            out[f.name] = json.loads(f.read_text())
        except ValueError:
            out[f.name] = None
    return out


def _patch_boundary(ctx, build):
    """teamintel.TEAM_POLICY / research boundary for `build` (None = unknown -> the dataset refuses)."""
    sys.path.insert(0, str(ctx.root))
    from deadlock_timers.buildplan import load_facts
    from deadlock_timers.teamintel import patch_min_unix, team_policy
    facts = dict(load_facts(ctx.gamedata()), client_version=build)
    return patch_min_unix(facts, team_policy(facts))


def situational_stale(ctx):
    p = ctx.pol["situational"]
    models = [m for m in _models(ctx).values() if m]
    built = max((m.get("built_at") or 0 for m in models), default=0)
    last_try = (ctx.state.get("attempts") or {}).get("situational_models", 0)
    if ctx.now - max(built, last_try) < p["min_interval_days"] * 86400:
        return []                                         # throttled: at most ~weekly
    boundary = _patch_boundary(ctx, ctx.gamedata().get("client_version"))
    reasons = []
    patches = {m.get("patch_min_unix") for m in models}
    if not models:
        reasons.append("no models")
    elif patches != {boundary} and ctx.now - boundary >= p["patch_settle_h"] * 3600:
        reasons.append(f"new patch (boundary {boundary}, models {sorted(x for x in patches if x)})")
    if not reasons and ctx.now - built >= p["max_age_days"] * 86400:
        reasons.append(f"models {(ctx.now - built) / 86400:.0f} days old > {p['max_age_days']}")
    return reasons


def situational_enabled(ctx):
    build = ctx.gamedata().get("client_version")
    if build is None or _patch_boundary(ctx, build) is None:
        bt = ctx.build_time(build) if build is not None else None
        hint = f"; steam-info says the build is from {int(bt // 3600 * 3600)} (hour-floored)" if bt else ""
        return (f"blocked: no patch boundary for build {build} (datarefresh derives it from steam-info; "
                f"steam-info had no entry or was unreachable) - or set teamintel.TEAM_POLICY['patch_boundaries']{hint}")
    return None


def situational_rebuild(ctx):
    p = ctx.pol["situational"]
    ctx.state.setdefault("attempts", {})["situational_models"] = ctx.now
    try:
        save_state(ctx.state)                              # the weekly throttle holds even if this run fails
    except OSError:
        pass
    py = sys.executable
    for cmd in ([py, "-m", "deadlock_timers.situational.dataset", "fetch", "--all-heroes",
                 "--pool", str(p["pool"]), "--budget-mb", str(p["budget_mb"])],
                [py, "-m", "deadlock_timers.situational.model", "build", "--all", "--jobs", str(p["jobs"])]):
        code, out = ctx.run(cmd, p["timeout_s"])
        if code != 0:
            raise PipelineError(f"{' '.join(cmd[2:5])} exited {code}: {out[-800:]}")


def situational_validate(ctx):
    p = ctx.pol["situational"]
    models = _models(ctx)
    bad = [f"situational: {n} unreadable" for n, m in models.items() if m is None]
    ok = [m for m in models.values() if m and m.get("schema") == 1 and m.get("items") is not None]
    if len(ok) < p["min_models"]:
        bad.append(f"situational: {len(ok)} hero models < {p['min_models']}")
    heroes = {h["id"] for h in ctx.gamedata().get("heroes") or []}
    stray = sorted(m.get("hero_id") for m in ok if m.get("hero_id") not in heroes)
    if heroes and stray:
        bad.append(f"situational: models for unknown heroes {stray}")
    return bad + run_tests(ctx, p["tests"])


# ---- expert counters (tools/expert_counters.py -> research/ + packaged copy, from data/raw)
EXPERT_OUTPUTS = ["research/expert_counters.json", "deadlock_timers/data/expert_counters.json"]


def expert_enabled(ctx):
    if not _rel(ctx, "tools", "expert_counters.py").exists():
        return "tools/expert_counters.py not present"
    return None


def _expert_generate(ctx):
    sys.path.insert(0, str(ctx.root))
    from deadlock_timers.expertcounters import generate
    return generate(str(_rel(ctx, "data", "raw")), generated=None)


def expert_stale(ctx):
    """Same comparison as `expert_counters.py --check`, minus its exit-1-on-curation-problems."""
    fresh = _expert_generate(ctx)
    reasons = []
    for rel in EXPERT_OUTPUTS:
        try:
            old = json.loads(_rel(ctx, rel).read_text())
        except (OSError, ValueError):
            reasons.append(f"{rel} missing")
            continue
        if dict(old, generated=None) != dict(fresh, generated=None):
            reasons.append(f"{rel} differs from the game files (build {fresh.get('game_build')})")
    return reasons


def expert_rebuild(ctx):
    code, out = ctx.run([sys.executable, str(_rel(ctx, "tools", "expert_counters.py"))],
                        ctx.pol["expert_counters"]["timeout_s"])
    if code != 0:
        raise PipelineError(f"expert_counters exited {code}: {out[-800:]}")


def hero_coverage(table, heroes):
    """Selectable heroes (by id or name) NOT covered by a table keyed by hero (dict or list of rows)."""
    keys = set()
    if isinstance(table, dict):
        for sub in (table, table.get("heroes"), table.get("table"), table.get("counters")):
            if isinstance(sub, dict):
                keys |= {str(k).lower() for k in sub}
            elif isinstance(sub, list):
                for r in sub:
                    if isinstance(r, dict):
                        keys |= {str(r.get(k)).lower() for k in ("hero_id", "id", "hero", "name") if r.get(k) is not None}
    return sorted(h["name"] for h in heroes if str(h["id"]) not in keys and h["name"].lower() not in keys)


def expert_validate(ctx):
    heroes = ctx.gamedata().get("heroes") or []
    bad = []
    for rel in EXPERT_OUTPUTS:
        try:
            table = json.loads(_rel(ctx, rel).read_text())
        except (OSError, ValueError) as e:
            bad.append(f"{rel} unreadable: {type(e).__name__}")
            continue
        miss = hero_coverage(table, heroes)
        if miss:
            bad.append(f"{rel} misses {len(miss)}/{len(heroes)} heroes: {', '.join(miss[:8])}")
    tests = [m for m in ctx.pol["expert_counters"]["tests"] if _rel(ctx, *m.split(".")).with_suffix(".py").exists()]
    return bad + run_tests(ctx, tests)


def expert_attention(ctx):
    """Curation problems (an ability/item the table names is gone) are for a human, not a rollback."""
    try:
        t = json.loads(_rel(ctx, EXPERT_OUTPUTS[1]).read_text())
    except (OSError, ValueError):
        return []
    return [f"curation: {x.get('where')}: {x.get('problem')}" for x in (t.get("problems") or [])][:20]


# ---- research/builds_facts.json (manual: the generator is not in the repo)
def facts_stale(ctx):
    try:
        b = json.loads(_rel(ctx, "research", "builds_facts.json").read_text()).get("game_build")
    except (OSError, ValueError):
        return ["research/builds_facts.json missing"]
    latest = ctx.latest_build()
    return [f"researched on build {b}, game is {latest}: re-run the build research"] if b and int(b) < latest else []


def facts_validate(ctx):
    try:
        d = json.loads(_rel(ctx, "research", "builds_facts.json").read_text())
    except (OSError, ValueError) as e:
        return [f"builds_facts.json unreadable: {e!r}"]
    bad = [f"builds_facts.json: missing {k}" for k in ("version", "game_build", "BUILD_POLICY") if not d.get(k)]
    return bad + run_tests(ctx, ctx.pol["builds_facts"]["tests"])


# ---- breakable spawn groups + healing orbs (read from a local game install; CI has no game files)
# 6895 cut box respawns 180 -> 165 s in the map file and CI kept the old table: re-extracted
# automatically now wherever the game is installed (same mechanism as wave_facts)
def groups_stale(ctx):
    f = _rel(ctx, "deadlock_timers", "data", "breakable_groups.json")
    if not f.exists():
        return ["breakable_groups.json missing: run tools/map_breakables.py (needs the game install)"]
    try:
        have = json.loads(f.read_text()).get("game_build")
    except ValueError:
        return ["breakable_groups.json unreadable"]
    inst = _installed_build(ctx)
    if inst and have and int(have) < inst:
        return [f"map extracted on build {have}, installed game is {inst}"]
    br = ctx.gamedata().get("breakables") or []
    n = sum(1 for b in br if b.get("group") is None)
    return [f"{n}/{len(br)} breakables have no spawn group: re-run tools/map_breakables.py"] if n else []


def groups_rebuild(ctx):
    code, out = ctx.run([sys.executable, "tools/map_breakables.py", str(_game_dir(ctx))], 600)
    if code != 0:
        raise PipelineError(f"tools/map_breakables.py failed: {out[-600:]}")


def groups_validate(ctx):
    try:
        d = json.loads(_rel(ctx, "deadlock_timers", "data", "breakable_groups.json").read_text())
    except (OSError, ValueError) as e:
        return [f"breakable_groups.json unreadable: {e!r}"]
    return [f"breakable_groups.json: missing {k}" for k in ("spawn_time_desc", "breakables") if not d.get(k)]


# ---- build-stamped facts: re-verified (not just flagged) on every new build. 6883 and 6890 both broke CI
# by moving a stamp (the player's rule: second occurrence -> the mechanism). A stamp only moves when the facts
# were RE-CHECKED against the new build and still hold; drift fails loudly and keeps the old stamp.
GAME_DIRS = ("/mnt/c/Program Files (x86)/Steam/steamapps/common/Deadlock/game/citadel",     # WSL
             "C:/Program Files (x86)/Steam/steamapps/common/Deadlock/game/citadel")          # Windows


def _game_dir(ctx):
    for d in ([os.environ["DEADLOCK_GAME_DIR"]] if os.environ.get("DEADLOCK_GAME_DIR") else []) + list(GAME_DIRS):
        try:
            if (Path(d) / "steam.inf").exists():
                return Path(d)
        except OSError:                              # e.g. a WSL path probed from Windows Python
            continue
    return None


def _installed_build(ctx):
    g = _game_dir(ctx)
    if g is None:
        return None
    for line in (g / "steam.inf").read_text(errors="replace").splitlines():
        if line.startswith("ClientVersion="):
            return int(line.split("=", 1)[1])
    return None


def waves_enabled(ctx):
    return None if _game_dir(ctx) else "no game install here (CI): run the pipeline on a PC with Deadlock"


def waves_stale(ctx):
    sys.path.insert(0, str(ctx.root))
    from deadlock_timers import waves as W
    return W.stale_build(ctx.gamedata())


def waves_rebuild(ctx):
    gd_build = int(ctx.gamedata().get("client_version") or 0)
    inst = _installed_build(ctx)
    if inst != gd_build:
        raise PipelineError(f"game install is build {inst}, gamedata {gd_build}: update the game first")
    code, out = ctx.run([sys.executable, "tools/wave_facts.py", str(_game_dir(ctx)), "--json"], 300)
    rep = json.loads(out[out.index("{"):])
    if code != 0 or rep.get("drift"):
        raise PipelineError(f"wave facts drifted on build {gd_build}: {rep.get('drift')}")
    f = _rel(ctx, "deadlock_timers", "data", "verified_builds.json")
    try:
        st = json.loads(f.read_text())
    except (OSError, ValueError):
        st = {}
    st["waves"] = {"build": gd_build, "policy": rep["policy"], "checked_unix": int(ctx.now),
                   "how": "tools/wave_facts.py: convars + vdata + map entities, no drift"}
    f.write_text(json.dumps(st, indent=1) + "\n")


def routes_stale(ctx):
    try:
        b = json.loads(_rel(ctx, "deadlock_timers", "data", "known_routes.json").read_text()).get("game_build")
    except (OSError, ValueError):
        return ["known_routes.json missing"]
    gb = ctx.gamedata().get("client_version")
    if b != gb:
        return [f"known routes stamped on build {b}, gamedata is {gb}: re-match the tracks"]
    sys.path.insert(0, str(ctx.root))
    from deadlock_timers import known_routes as K
    bad = K.validate(ctx.gamedata())                # same build, but box timing / positions moved
    return [f"{len(bad)} known-route stops no longer match the game data: re-match"] if bad else []


def routes_rebuild(ctx):
    code, out = ctx.run([sys.executable, "tools/known_routes.py"], 300)
    if code != 0:
        raise PipelineError(f"tools/known_routes.py failed: {out[-600:]}")


# ---- guards
def guard_stale(ctx):
    b, rev = ctx.latest_build(), ctx.pol["guards_reviewed_build"]
    return [f"game build {b} > reviewed build {rev}: re-check, then bump PIPELINE_POLICY['guards_reviewed_build']"] \
        if b > rev else []


def guard_validate(name):
    return lambda ctx: run_tests(ctx, ctx.pol["guards"][name])


REGISTRY = [
    Artifact("raw_assets", "rebuild", ["data/raw"], inputs=["game build (assets/client-versions)"],
             stale=raw_stale, rebuild=raw_rebuild, validate=raw_validate, commit=False,
             note="assets API pinned to one client version; gitignored, CI caches it"),
    Artifact("gamedata", "rebuild", ["deadlock_timers/data/gamedata.json"], deps=["raw_assets", "breakable_groups"],
             inputs=["game build"], stale=gamedata_stale, rebuild=gamedata_rebuild, validate=gamedata_validate,
             note="datarefresh --offline: timers/map/heroes/items/build_facts/abilities"),
    Artifact("situational_models", "rebuild", ["deadlock_timers/data/situational"], deps=["gamedata"],
             inputs=["patch boundary (teamintel)", "model age", "weekly throttle"],
             stale=situational_stale, rebuild=situational_rebuild, validate=situational_validate,
             enabled=situational_enabled, note="dataset fetch (budget-capped) + model build --all"),
    Artifact("expert_counters", "rebuild", EXPERT_OUTPUTS, deps=["raw_assets", "gamedata"],
             inputs=["game build (data/raw)", "curated EXPERT_POLICY"], stale=expert_stale, rebuild=expert_rebuild,
             validate=expert_validate, enabled=expert_enabled, note="tools/expert_counters.py"),
    Artifact("builds_facts", "manual", ["research/builds_facts.json"], deps=["gamedata"],
             inputs=["game build"], stale=facts_stale, validate=facts_validate,
             note="human research; generator script not in the repo"),
    Artifact("breakable_groups", "rebuild", ["deadlock_timers/data/breakable_groups.json"], deps=[],
             inputs=["map (maps/dl_midtown.vpk in a local install)"], stale=groups_stale, rebuild=groups_rebuild,
             validate=groups_validate, enabled=waves_enabled,
             note="tools/map_breakables.py: box spawn groups + healing orbs from the map file"),
    Artifact("wave_facts", "rebuild", ["deadlock_timers/data/verified_builds.json"], deps=["gamedata"],
             inputs=["game build", "local game install (server.dll convars, vdata, map)"], stale=waves_stale,
             rebuild=waves_rebuild, validate=lambda ctx: run_tests(ctx, ["tests.test_waves"]),
             enabled=waves_enabled, note="tools/wave_facts.py re-derives the wave model's facts; stamps on no drift"),
    Artifact("known_routes", "rebuild", ["research/box_routes.json", "deadlock_timers/data/known_routes.json"],
             deps=["gamedata"], inputs=["gamedata breakables", "research/box_route_tracks.json"],
             stale=routes_stale, rebuild=routes_rebuild,
             validate=lambda ctx: run_tests(ctx, ["tests.test_known_routes"]),
             note="tools/known_routes.py: pro chains matched onto this build's breakables"),
    Artifact("crosshair_keys", "guard", [], deps=["gamedata"], inputs=["game build"], stale=guard_stale,
             validate=guard_validate("crosshair_keys"), note="crosshair.py hashed setting key ids"),
    Artifact("shop_layout", "guard", [], deps=["gamedata"], inputs=["game build"], stale=guard_stale,
             validate=guard_validate("shop_layout"), note="detect/shop.py layout constants"),
]
ATTENTION = {"expert_counters": expert_attention}      # extra human-review notes after a successful rebuild

# ------------------------------------------------------------------ ordering + state
def topo(registry):
    """Dependency order (stable: registry order among peers). Raises on cycles / unknown deps."""
    by = {a.name: a for a in registry}
    out, state = [], {}

    def visit(n, path):
        if state.get(n) == "done":
            return
        if state.get(n) == "busy":
            raise PipelineError(f"dependency cycle: {' -> '.join(path + [n])}")
        if n not in by:
            raise PipelineError(f"unknown dependency {n!r} (from {path[-1] if path else '?'})")
        state[n] = "busy"
        for d in by[n].deps:
            visit(d, path + [n])
        state[n] = "done"
        out.append(by[n])
    for a in registry:
        visit(a.name, [])
    return out


def downstream(registry, names):
    names, changed = set(names), True
    while changed:
        changed = False
        for a in registry:
            if a.name not in names and set(a.deps) & names:
                names.add(a.name)
                changed = True
    return names


def load_state(path=None):
    try:
        return json.loads(Path(path or STATE).read_text())
    except (OSError, ValueError):
        return {}


def save_state(state, path=None):
    p = Path(path or STATE)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, indent=1))
    os.replace(tmp, p)


# ------------------------------------------------------------------ check / run
def check(registry, ctx):
    """-> [{name, kind, status, reasons}] in dependency order. status: fresh|stale|attention|disabled|error."""
    rows, status = [], {}
    for a in topo(registry):
        row = {"name": a.name, "kind": a.kind, "deps": a.deps, "inputs": a.inputs, "reasons": []}
        # an upstream rebuild is pending: this one is judged after it (its own check may need the new
        # inputs - e.g. a fresh CI runner has no data/raw until raw_assets runs; that used to be 'error')
        pending = [d for d in a.deps if status.get(d) in ("stale", "error")]
        try:
            why = a.enabled(ctx) if a.enabled else None
            if why:
                row.update(status="disabled", reasons=[why])
            elif pending:
                row.update(status="stale" if a.kind == "rebuild" else "attention",
                           reasons=[f"re-checked after {', '.join(pending)}"])
            else:
                r = a.stale(ctx) if a.stale else []
                row.update(status=("fresh" if not r else "stale" if a.kind == "rebuild" else "attention"), reasons=r)
        except Exception as e:
            row.update(status="error", reasons=[f"{type(e).__name__}: {e}"[:400]])
        status[a.name] = row["status"]
        rows.append(row)
    return rows


class Snapshots:
    """Copies of outputs taken before a rebuild; restore() puts every one back (absent stays absent)."""

    def __init__(self, root):
        self.root, self.dir, self.taken = Path(root), Path(tempfile.mkdtemp(prefix="pipeline_snap_")), []

    def take(self, rels):
        for rel in rels:
            if rel in (r for r, _ in self.taken):
                continue
            src, keep = self.root / rel, self.dir / str(len(self.taken))
            if src.is_dir():
                shutil.copytree(src, keep)
            elif src.exists():
                shutil.copy2(src, keep)
            self.taken.append((rel, keep if src.exists() else None))

    def restore(self):
        for rel, keep in reversed(self.taken):
            dst = self.root / rel
            if dst.is_dir():
                shutil.rmtree(dst)
            elif dst.exists():
                dst.unlink()
            if keep is not None:
                (shutil.copytree if keep.is_dir() else shutil.copy2)(keep, dst)

    def drop(self):
        shutil.rmtree(self.dir, ignore_errors=True)


def run(registry, ctx, only=None, force=False):
    """Rebuild stale artifacts in order, validate, all-or-nothing. -> report dict (report['ok'])."""
    order = topo(registry)
    if only:
        unknown = set(only) - {a.name for a in order}
        if unknown:
            raise PipelineError(f"unknown artifact(s) {sorted(unknown)}")
    report = {"policy": ctx.pol["version"], "started": ctx.now, "ok": True, "rebuilt": [], "skipped": [],
              "attention": [], "failures": [], "restored": []}
    snaps, rebuilt = Snapshots(ctx.root), []
    try:
        for a in order:
            if only and a.name not in only:
                continue
            try:
                why = a.enabled(ctx) if a.enabled else None
                if why:
                    report["skipped"].append({"name": a.name, "reason": why})
                    continue
                reasons = a.stale(ctx) if a.stale else []
            except Exception as e:
                report["failures"].append({"name": a.name, "stage": "stale", "error": f"{type(e).__name__}: {e}"[:600]})
                break
            if a.kind != "rebuild":
                if reasons:
                    report["attention"].append({"name": a.name, "kind": a.kind, "reasons": reasons})
                continue
            if not reasons and not force:
                continue
            snaps.take(a.outputs)
            t0 = time.time()
            try:
                a.rebuild(ctx)
                ctx.forget()
                problems = a.validate(ctx) if a.validate else []
            except Exception as e:
                problems = [f"rebuild {type(e).__name__}: {e}"[:1500]]
            if problems:
                report["failures"].append({"name": a.name, "stage": "rebuild/validate", "problems": problems})
                break
            rebuilt.append(a.name)
            report["rebuilt"].append({"name": a.name, "reasons": reasons or ["forced"], "seconds": round(time.time() - t0)})
            notes = ATTENTION.get(a.name, lambda c: [])(ctx)
            if notes:
                report["attention"].append({"name": a.name, "kind": "review", "reasons": notes})
        if not report["failures"] and rebuilt:            # everything downstream must still validate
            for a in order:
                if a.name in rebuilt or a.name not in downstream(registry, rebuilt) or not a.validate:
                    continue
                try:                                    # a validator crash / test timeout is a failure,
                    if a.enabled and a.enabled(ctx):    # never an exit that skips the rollback
                        continue
                    problems = a.validate(ctx)
                except Exception as e:
                    problems = [f"validate {type(e).__name__}: {e}"[:1500]]
                if problems:
                    report["failures"].append({"name": a.name, "stage": "downstream validate", "problems": problems})
        if report["failures"]:
            report["ok"] = False
            snaps.restore()
            report["restored"] = [rel for rel, _ in snaps.taken]
            report["rebuilt_then_rolled_back"] = [r["name"] for r in report.pop("rebuilt")]
            report["rebuilt"] = []
    except BaseException:                                  # anything unexpected (incl. Ctrl+C): all-or-nothing
        snaps.restore()
        raise
    finally:
        snaps.drop()
    report["finished"] = time.time()
    hist = ctx.state.setdefault("history", [])
    hist.append({k: report[k] for k in ("started", "ok", "failures")} | {"rebuilt": [r["name"] for r in report["rebuilt"]]})
    del hist[:-ctx.pol["history_keep"]]
    try:
        save_state(ctx.state)
    except OSError:
        pass
    return report


def _github_output(**kv):
    f = os.environ.get("GITHUB_OUTPUT")
    if f:
        with open(f, "a") as fh:
            for k, v in kv.items():
                fh.write(f"{k}={v}\n")


def main(argv=None, registry=None, ctx=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("check")
    c.add_argument("--json", action="store_true")
    r = sub.add_parser("run")
    r.add_argument("--only", default="", help="comma separated artifact names")
    r.add_argument("--force", action="store_true", help="rebuild even if fresh (with --only)")
    r.add_argument("--report", default=str(ROOT / "dist" / "pipeline-report.json"))
    sub.add_parser("outputs")
    a = ap.parse_args(argv)
    registry = registry or REGISTRY
    ctx = ctx or Context()
    if a.cmd == "outputs":
        for art in topo(registry):
            if art.kind == "rebuild" and art.commit and not (art.enabled and art.enabled(ctx)):
                for o in art.outputs:
                    print(o)
        return 0
    if a.cmd == "check":
        rows = check(registry, ctx)
        if a.json:
            print(json.dumps(rows, indent=1))
        else:
            for row in rows:
                print(f"{row['name']:<20} {row['kind']:<8} {row['status']:<10} {'; '.join(row['reasons'])}")
        stale = [x["name"] for x in rows if x["status"] == "stale"]
        _github_output(stale=",".join(stale), any_stale=str(bool(stale)).lower())
        return 2 if any(x["status"] == "error" for x in rows) else 0
    only = [x.strip() for x in a.only.split(",") if x.strip()] or None
    rep = run(registry, ctx, only=only, force=a.force)
    Path(a.report).parent.mkdir(parents=True, exist_ok=True)
    Path(a.report).write_text(json.dumps(rep, indent=1))
    print(json.dumps({k: rep[k] for k in ("ok", "rebuilt", "attention", "failures")}, indent=1)[:4000])
    _github_output(rebuilt=",".join(x["name"] for x in rep["rebuilt"]), ok=str(rep["ok"]).lower())
    return 0 if rep["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
