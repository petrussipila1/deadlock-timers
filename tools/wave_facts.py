"""Trooper wave facts from the GAME FILES, compared with deadlock_timers/waves.py WAVE_POLICY.

    python3 tools/wave_facts.py [<.../game/citadel>] [--json]

Run it after a game patch (waves.validate() flags a new build). It reads, read-only:
  * bin/win64/server.dll   - defaults of the trooper spawn convars (the float each convar is
                             registered with; needs `objdump` from binutils)
  * pak01 scripts/*.vdata_c - trooper zipline / walk speeds, first-wave zipline modifier
  * maps/dl_midtown.vpk    - zipline nodes (team, guard boss, from-base speed bonus),
                             trooper spawns, Guardian / Walker positions
and prints every fact plus a DRIFT line for each one that no longer matches the policy.
Exit code 1 when anything drifted or could not be read (failure as data: the reason is printed).
"""
import json
import re
import shutil
import struct
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools"))

import map_breakables as mb          # noqa: E402  (VPK + KV3 readers)
from vpk import VPK                  # noqa: E402
from deadlock_timers import waves as W   # noqa: E402

CONVARS = {  # convar -> (policy value, what it is)
    "citadel_trooper_spawn_initial": (W.WAVE_POLICY["first_spawn_s"], "first wave, clock s"),
    "citadel_trooper_spawn_interval_early": (W.WAVE_POLICY["intervals"][0][1], "s between waves"),
    "citadel_trooper_spawn_interval_late_time": (W.WAVE_POLICY["intervals"][1][0] / 60, "min"),
    "citadel_trooper_spawn_interval_late": (W.WAVE_POLICY["intervals"][1][1], "s"),
    "citadel_trooper_spawn_interval_very_late_time": (W.WAVE_POLICY["intervals"][2][0] / 60, "min"),
    "citadel_trooper_spawn_interval_very_late": (W.WAVE_POLICY["intervals"][2][1], "s"),
    "citadel_trooper_spawn_wave_spread": (W.WAVE_POLICY["wave_spread_s"], "s between troopers"),
    "trooper_zipline_distance_to_drop_from_enemy": (W.WAVE_POLICY["drop_before_enemy_zip"], "units"),
    "citadel_trooper_gold_reward_bonus_per_minute": (W.WAVE_POLICY["trooper_bounty"][1], "souls/min"),
    "citadel_trooper_health_mult_gametime": (W.WAVE_POLICY["late_health_mult"][0] / 60, "min"),
    "citadel_super_trooper_gold_mult": (W.WAVE_POLICY["super_trooper"]["bounty"], "x"),
}
LANE_NUM = {"1": "York", "4": "Broadway", "6": "Greenwich"}
TEAM = {"2": 0, "3": 1}


class Pe:
    """Just enough PE to find a string, the code that references it and a float it loads."""

    def __init__(self, path):
        self.path, self.d = str(path), Path(path).read_bytes()
        d = self.d
        pe = struct.unpack_from("<I", d, 0x3C)[0]
        nsec, optsz = struct.unpack_from("<H", d, pe + 6)[0], struct.unpack_from("<H", d, pe + 20)[0]
        self.base = struct.unpack_from("<Q", d, pe + 24 + 24)[0]
        self.secs, o = [], pe + 24 + optsz
        for _ in range(nsec):
            vs, va, rs, ro = struct.unpack_from("<IIII", d, o + 8)
            self.secs.append((d[o:o + 8].rstrip(b"\0").decode(), va, vs, ro, rs))
            o += 40

    def rva(self, off):
        return next(va + off - ro for _n, va, _vs, ro, rs in self.secs if ro <= off < ro + rs)

    def off(self, rva):
        return next(ro + rva - va for _n, va, vs, ro, rs in self.secs if va <= rva < va + max(vs, rs))

    def convar_float(self, name):
        """The float loaded into xmm2 just before `lea rdx, [name]` (Source 2 ConVar ctor)."""
        i = self.d.find(b"\0" + name.encode() + b"\0") + 1
        if i <= 0:
            raise LookupError("name not in the binary")
        target = self.rva(i)
        _n, va, _vs, ro, rs = next(s for s in self.secs if s[0] == ".text")
        text = self.d[ro:ro + rs]
        for m in re.finditer(rb"[\x48\x4c]\x8d[\x05\x0d\x15\x1d\x25\x2d\x35\x3d]", text):
            if va + m.start() + 7 + struct.unpack_from("<i", text, m.start() + 3)[0] != target:
                continue
            start = m.start()
            while start > 0 and text[start - 1] != 0xCC and m.start() - start < 64:
                start -= 1
            a = self.base + va
            out = subprocess.run(["objdump", "-d", "-M", "intel", "--start-address", hex(a + start),
                                  "--stop-address", hex(a + m.start() + 8), self.path],
                                 capture_output=True, text=True, check=True).stdout
            hit = re.findall(r"movss\s+xmm2,DWORD PTR \[rip\+0x[0-9a-f]+\]\s+# 0x([0-9a-f]+)", out)
            if hit:
                return round(struct.unpack_from("<f", self.d, self.off(int(hit[-1], 16) - self.base))[0], 4)
            if re.search(r"xorps\s+xmm2,xmm2", out):
                return 0.0
        raise LookupError("no float default found next to the name (not a float convar?)")


def convar_facts(game):
    if not shutil.which("objdump"):
        return {"error": "objdump not found (binutils; add it to ~/bootstrap/apt.txt)"}
    try:
        pe = Pe(Path(game) / "bin" / "win64" / "server.dll")
    except (OSError, struct.error, StopIteration) as e:
        return {"error": f"server.dll unreadable: {e}"}
    out = {}
    for name in CONVARS:
        try:
            out[name] = pe.convar_float(name)
        except (LookupError, subprocess.CalledProcessError, StopIteration) as e:
            out[name] = f"error: {e}"
    return out


def vdata_facts(game):
    v = VPK(Path(game) / "pak01_dir.vpk")

    def load(name):
        return mb.parse(mb.data_block(v.read(f"scripts/{name}.vdata_c")))
    ab = load("abilities")["citadel_ability_trooper_zip_line"]["m_mapAbilityProperties"]
    npc, mod = load("npc_units"), load("modifiers")
    return {
        "zip_speed_inner": float(ab["ZipSpeedInner"]["m_strValue"]),
        "zip_speed_outer": float(ab["ZipSpeedOuter"]["m_strValue"]),
        "walk_speed": float(npc["trooper_normal"]["m_flWalkSpeed"]),
        "walk_speed_melee": float(npc["trooper_melee"]["m_flWalkSpeed"]),
        "engage_range": float(npc["trooper_normal"]["m_VSTrooper"]["m_flMaxRange"]),
        "guardian_range": float(npc["trooper_normal"]["m_VSGuardian"]["m_flMaxRange"]),
        "first_wave_zip_bonus_pct": float(
            mod["modifier_zipline_speed_trooper_first_wave"]["m_flPercentageMultiplierEnd"]),
        "share_frac": [float(x) for x in load("generic_data")["m_flTrooperKillGoldShareFrac"]],
    }


def map_facts(game):
    ents = [e["keyValues3Data"]["values"] for e in
            mb.parse(mb.data_block(mb.vpk_read(Path(game) / mb.MAP, mb.LUMP)))["m_entityKeyValues"]]
    paths = {e["targetname"].split("_")[-1]: e for e in ents
             if e.get("classname") == "citadel_zipline_path" and "Lane" in e.get("targetname", "")}
    nodes = {}
    for e in ents:
        if e.get("classname") == "citadel_zipline_path_node":
            nodes.setdefault(e["path_uniqueid"], []).append(e)
    out = {"lanes": {}, "spawns": {}, "towers": {}}
    for e in ents:
        if e.get("classname") == "info_trooper_spawn":
            key = f"{LANE_NUM.get(e['LaneNum'], e['LaneNum'])}/{TEAM.get(e['teamnumber'])}"
            out["spawns"][key] = out["spawns"].get(key, 0) + 1
        boss = e.get("BossName", "") if e.get("classname") == "info_super_trooper_spawn" else ""
        if boss or e.get("classname") == "npc_boss_tier2":
            lane, team = LANE_NUM.get(e["LaneNum"]), TEAM.get(e["teamnumber"])
            out["towers"][f"{lane}/{team}/{1 if boss else 2}"] = [round(c, 1) for c in e["origin"][:2]]
    for chain in nodes.values():
        chain.sort(key=lambda n: n["path_Index"])
        lane = next((LANE_NUM[str(p["lane_number"])] for p in paths.values()
                     if [round(c) for c in p["origin"]] == [round(c) for c in chain[0]["origin"]]), None)
        if lane is None:
            continue
        teams = [n.get("teamnumber") for n in chain]
        idx = {t: [i for i, x in enumerate(teams) if x == t] for t in ("2", "3")}
        fwd = teams[0] == "2"                       # path starts at the amber (team 0) base
        # the first enemy-held node each team's wave reaches, riding out of its own base
        first_enemy = ({0: idx["3"][0], 1: idx["2"][-1]} if fwd else {0: idx["3"][-1], 1: idx["2"][0]})
        out["lanes"][lane] = {
            "nodes": len(chain),
            "enemy_zip_from_base": first_enemy,
            "from_base_bonus": {str(n["path_Index"]): float(n["speed_multiplier_from_base_bonus"])
                                for n in chain if float(n.get("speed_multiplier_from_base_bonus", 0))},
        }
    return out


def drift(facts, pol=W.WAVE_POLICY):
    out = []
    cv = facts["convars"]
    if "error" in cv:
        out.append(f"convars: {cv['error']}")
    else:
        for name, (want, what) in CONVARS.items():
            if cv.get(name) != want:
                out.append(f"{name}: game {cv.get(name)!r} != policy {want!r} ({what})")
    vd = facts["vdata"]
    for key, want in (("zip_speed_inner", pol["zip_speed"]["Broadway"]), ("zip_speed_outer", pol["zip_speed"]["York"]),
                      ("walk_speed", pol["walk_speed"]), ("engage_range", pol["engage_range"]),
                      ("guardian_range", pol["guardian_range"]),
                      ("first_wave_zip_bonus_pct", round(pol["first_wave_zip_bonus"] * 100, 4)),
                      ("share_frac", list(pol["share_frac"]))):
        if vd.get(key) != want:
            out.append(f"vdata {key}: game {vd.get(key)!r} != policy {want!r}")
    mp = facts["map"]
    for lane, n in pol["path_nodes"].items():
        got = mp["lanes"].get(lane)
        if not got:
            out.append(f"map {lane}: zipline path not found")
            continue
        if got["nodes"] != n:
            out.append(f"map {lane}: {got['nodes']} zipline nodes != policy {n}")
        for team in (0, 1):
            if got["enemy_zip_from_base"][team] != pol["enemy_zip_from"][lane][team]["base"]:
                out.append(f"map {lane}/team {team}: first enemy node {got['enemy_zip_from_base'][team]} "
                           f"!= policy {pol['enemy_zip_from'][lane][team]['base']}")
            if mp["spawns"].get(f"{lane}/{team}") != pol["troopers_per_wave"]:
                out.append(f"map {lane}/team {team}: {mp['spawns'].get(f'{lane}/{team}')} trooper spawns "
                           f"!= policy {pol['troopers_per_wave']}")
            for tier in (1, 2):
                got_xy = mp["towers"].get(f"{lane}/{team}/{tier}")
                if got_xy != list(pol["towers"][lane][team][tier]):
                    out.append(f"map {lane}/team {team} tier {tier}: at {got_xy} != policy "
                               f"{pol['towers'][lane][team][tier]}")
        want = {str(k): v for t in pol["from_base_bonus"].get(lane, {}).values() for k, v in t.items()}
        if got["from_base_bonus"] != want:
            out.append(f"map {lane}: from-base bonus {got['from_base_bonus']} != policy {want}")
    return out


def main(argv=None):
    args = [a for a in (argv if argv is not None else sys.argv[1:]) if a != "--json"]
    as_json = len(args) != len(argv if argv is not None else sys.argv[1:])
    game = args[0] if args else mb.DEFAULT_GAME
    facts = {}
    for key, fn in (("convars", convar_facts), ("vdata", vdata_facts), ("map", map_facts)):
        try:
            facts[key] = fn(game)
        except Exception as e:                      # a patch may change any of the three formats
            facts[key] = {"error": f"{type(e).__name__}: {e}", "lanes": {}, "spawns": {}, "towers": {}}
    problems = drift(facts)
    if as_json:
        print(json.dumps({"policy": W.WAVE_POLICY["version"], "facts": facts, "drift": problems}, indent=1))
    else:
        for key, val in facts.items():
            print(f"== {key}")
            for k, v in val.items():
                print(f"  {k}: {json.dumps(v)}")
        print(f"== policy {W.WAVE_POLICY['version']}: " + ("matches the game files" if not problems else ""))
        for p in problems:
            print(f"DRIFT {p}")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
