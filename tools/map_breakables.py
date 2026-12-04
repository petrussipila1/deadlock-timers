"""Breakable spawn groups from the GAME FILES (ground truth for box routes).

    python3 tools/map_breakables.py [<.../game/citadel>] [--out deadlock_timers/data/breakable_groups.json]

The assets API gives breakable positions + kinds but NOT when each one spawns. The map does:
every `citadel_breakable_prop` entity in maps/dl_midtown.vpk carries `breakable_spawn_group` (0-3),
an index into scripts/generic_data.vdata_c `m_BreakableSpawnTimeDesc` (initial spawn / respawn
interval, seconds). This tool reads both from a local Deadlock install (read-only) and writes the
small table datarefresh merges into gamedata['breakables'] (group, first_s, respawn_s).

Stdlib only: single-file VPK tree reader, binary KV3 v5 decoder (LZ4 block in python, zstd through
the system libzstd via ctypes - present on any Linux/WSL; on a machine without it the tool says so).
Run it when `tools/pipeline.py check` flags `breakable_groups` (map changed: breakables without a group).
"""
import argparse
import ctypes
import ctypes.util
import json
import struct
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "deadlock_timers" / "data" / "breakable_groups.json"
DEFAULT_GAME = "/mnt/c/Program Files (x86)/Steam/steamapps/common/Deadlock/game/citadel"
HEAL_CLASS = "citadel_pickup_floating_health"      # misc-entities: spawn_delay 180 s, respawn_time 120 s
MAP, LUMP = "maps/dl_midtown.vpk", "maps/dl_midtown/entities/default_ents.vents_c"
KINDS = {"citadel_breakable_prop_wooden_crate": "crate", "citadel_breakable_prop_tough_crate": "tough_crate",
         "citadel_breakable_item_container": "statue"}


# ---------- VPK (tree only; data read by seek, the map is > 1 GB) ----------------
def vpk_read(path, name):
    with open(path, "rb") as f:
        sig, ver, tree = struct.unpack("<III", f.read(12))
        if sig != 0x55AA1234:
            raise ValueError(f"{path}: not a VPK")
        header = 28 if ver == 2 else 12
        f.seek(header)
        data = f.read(tree)
        pos = 0

        def cstr():
            nonlocal pos
            e = data.index(b"\0", pos)
            s = data[pos:e].decode("utf-8", "replace")
            pos = e + 1
            return s
        while True:
            ext = cstr()
            if not ext:
                break
            while True:
                p = cstr()
                if not p:
                    break
                while True:
                    n = cstr()
                    if not n:
                        break
                    _crc, pre, arch, off, ln, _term = struct.unpack_from("<IHHIIH", data, pos)
                    pos += 18
                    preload = data[pos:pos + pre]
                    pos += pre
                    if (f"{p}/" if p != " " else "") + f"{n}.{ext}" != name:
                        continue
                    if arch == 0x7FFF:
                        f.seek(header + tree + off)
                        return preload + f.read(ln)
                    pak = Path(path).with_name(Path(path).name.replace("_dir", f"_{arch:03d}"))
                    with open(pak, "rb") as g:
                        g.seek(off)
                        return preload + g.read(ln)
    raise KeyError(f"{name} not in {path}")


# ---------- binary KV3 v5 ---------------------------------------------------------
def lz4_block(src, usize):
    out = bytearray(); i = 0; n = len(src)
    while i < n:
        tok = src[i]; i += 1
        lit = tok >> 4
        if lit == 15:
            while True:
                b = src[i]; i += 1; lit += b
                if b != 255: break
        out += src[i:i+lit]; i += lit
        if i >= n: break
        off = src[i] | (src[i+1] << 8); i += 2
        ml = tok & 15
        if ml == 15:
            while True:
                b = src[i]; i += 1; ml += b
                if b != 255: break
        ml += 4
        st = len(out) - off
        if off >= ml: out += out[st:st+ml]
        else:
            for k in range(ml): out.append(out[st + k])
    assert len(out) == usize, (len(out), usize)
    return bytes(out)
def zstd(src, usize):
    lib = ctypes.util.find_library("zstd")
    if not lib:
        raise RuntimeError("libzstd not found (run this tool under Linux/WSL)")
    z = ctypes.CDLL(lib); z.ZSTD_decompress.restype = ctypes.c_size_t
    out = ctypes.create_string_buffer(usize)
    n = z.ZSTD_decompress(out, ctypes.c_size_t(usize), src, ctypes.c_size_t(len(src)))
    assert n == usize, (n, usize)
    return out.raw
class Buf:
    def __init__(s, d, pos, c1, c2, c4, c8):
        s.d = d; s.p1 = pos; pos += c1
        if c2: pos = (pos + 1) & ~1
        s.p2 = pos; pos += 2 * c2
        if c4: pos = (pos + 3) & ~3
        s.p4 = pos; pos += 4 * c4
        if c8: pos = (pos + 7) & ~7
        s.p8 = pos; pos += 8 * c8; s.end = pos
    def r(s, fmt, which, n):
        p = getattr(s, which); v = struct.unpack_from(fmt, s.d, p)[0]; setattr(s, which, p + n); return v
def data_block(d):
    size, hv, ver, boff, bcnt = struct.unpack_from("<IHHII", d, 0)
    pos = 8 + boff
    for i in range(bcnt):
        t = d[pos:pos+4]; off, sz = struct.unpack_from("<II", d, pos+4)
        if t == b'DATA': return d[pos+4+off:pos+4+off+sz]
        pos += 12
def parse(blk):
    assert blk[:4] == b'\x053VK', blk[:4]
    fmt = "<IHH" + "I"*4 + "HH" + "I"*4 + "II" + "I"*12
    names = "comp dict frame cb1 cb4 cb8 ctypes cobj carr uncTotal compTotal nblocks blobBytes cb2 blockSizesBytes u1 c1 u2 c2 b_cb1 b_cb2 b_cb4 b_cb8 unk b_obj b_arr unk2".split()
    H = dict(zip(names, struct.unpack_from(fmt, blk, 20))); hs = 20 + struct.calcsize(fmt)
    dec = lz4_block if H['comp'] == 1 else zstd
    a = dec(blk[hs:hs+H['c1']], H['u1']); b = dec(blk[hs+H['c1']:hs+H['c1']+H['c2']], H['u2'])
    A = Buf(a, 0, H['cb1'], H['cb2'], H['cb4'], H['cb8'])
    nstr = A.r("<I", "p4", 4)
    strs = []; p = A.p1
    for _ in range(nstr):
        e = a.index(b"\0", p); strs.append(a[p:e].decode('utf-8', 'replace')); p = e + 1
    A.p1 = p
    objlens = struct.unpack_from(f"<{H['b_obj']}I", b, 0); oi = [0]
    B = Buf(b, 4 * H['b_obj'], H['b_cb1'], H['b_cb2'], H['b_cb4'], H['b_cb8'])
    tp = [B.end]; bl = [B.end + H['ctypes']]
    def rtype():
        t = b[tp[0]]; tp[0] += 1
        if t & 0x80:
            t &= 0x3F; tp[0] += 1
        return t
    def val(t, S):
        if t == 1: return None
        if t == 2: return bool(S.r("<B", "p1", 1))
        if t == 3: return S.r("<q", "p8", 8)
        if t == 4: return S.r("<Q", "p8", 8)
        if t == 5: return S.r("<d", "p8", 8)
        if t == 6:
            i = S.r("<i", "p4", 4); return "" if i == -1 else strs[i]
        if t == 7:
            n = struct.unpack_from("<I", b, bl[0])[0]; bl[0] += 4; return f"<blob {n}>"
        if t == 8:
            n = S.r("<I", "p4", 4); return [val(rtype(), S) for _ in range(n)]
        if t == 9:
            n = objlens[oi[0]]; oi[0] += 1; o = {}
            for _ in range(n):
                k = strs[S.r("<i", "p4", 4)]
                o[k] = val(rtype(), S)
            return o
        if t == 10:
            n = S.r("<I", "p4", 4); st = rtype(); return [val(st, S) for _ in range(n)]
        if t == 11: return S.r("<i", "p4", 4)
        if t == 12: return S.r("<I", "p4", 4)
        if t == 13: return True
        if t == 14: return False
        if t == 15: return 0
        if t == 16: return 1
        if t == 17: return 0.0
        if t == 18: return 1.0
        if t == 19: return S.r("<f", "p4", 4)
        if t == 20: return S.r("<h", "p2", 2)
        if t == 21: return S.r("<H", "p2", 2)
        if t == 22: return S.r("<b", "p1", 1)
        if t == 23: return S.r("<B", "p1", 1)
        if t == 24:
            n = S.r("<B", "p1", 1); st = rtype(); return [val(st, S) for _ in range(n)]
        if t == 25:
            n = S.r("<B", "p1", 1); st = rtype(); return [val(st, A) for _ in range(n)]
        if t == 26: return 0
        if t == 27: return 1
        raise ValueError(f"type {t} at {tp[0]}")
    r = val(rtype(), B)
    if tp[0] - B.end != H['ctypes'] or oi[0] != len(objlens):      # every type/object consumed = parse is sound
        raise ValueError("KV3: buffers not fully consumed - format changed?")
    return r


# ---------- extraction ------------------------------------------------------------
def extract(game):
    game = Path(game)
    ents = parse(data_block(vpk_read(game / MAP, LUMP)))["m_entityKeyValues"]
    generic = parse(data_block(vpk_read(game / "pak01_dir.vpk", "scripts/generic_data.vdata_c")))
    desc = [{"first_s": float(d["m_flInitialSpawnTime"]), "respawn_s": float(d["m_flRespawnInterval"])}
            for d in generic["m_BreakableSpawnTimeDesc"]]
    rows, other, healing = [], {}, []
    for e in ents:
        v = e["keyValues3Data"]["values"]
        if v.get("classname") == "citadel_pickup_spawner" and v.get("subclass_name") == HEAL_CLASS:
            # the floating healing orbs ("healing spirits"): spawner origin + its first-spawn override
            healing.append([round(c, 1) for c in v["origin"]] + [float(v.get("spawn_delay_override", -1))])
            continue
        if v.get("classname") != "citadel_breakable_prop":
            continue
        kind = KINDS.get(v.get("subclass_name"))
        if kind is None:
            other[v.get("subclass_name")] = other.get(v.get("subclass_name"), 0) + 1
            continue
        g = int(v.get("breakable_spawn_group", 0))
        if not 0 <= g < len(desc):
            raise ValueError(f"spawn group {g} has no m_BreakableSpawnTimeDesc entry")
        row = [round(c, 1) for c in v["origin"]] + [g, kind]
        for key in ("initial_spawn_time_override", "respawn_time_override"):     # -1 = none (all, build 6883)
            if float(v.get(key, -1)) >= 0:
                row.append({key: float(v[key])})
        rows.append(row)
    build = None
    try:
        for line in (game / "steam.inf").read_text().splitlines():
            if line.startswith("ClientVersion="):
                build = int(line.split("=")[1])
    except OSError:
        pass
    counts = {}
    for r in rows:
        counts[f"{r[4]}:{r[3]}"] = counts.get(f"{r[4]}:{r[3]}", 0) + 1
    return {"version": 1, "game_build": build,
            "source": f"{MAP}:{LUMP} breakable_spawn_group + pak01 scripts/generic_data.vdata_c "
                      "m_BreakableSpawnTimeDesc (tools/map_breakables.py)",
            "spawn_time_desc": desc, "counts": dict(sorted(counts.items())), "ignored_subclasses": other,
            "breakables": sorted(rows, key=lambda r: (r[0], r[1], r[2])),
            "healing": sorted(healing, key=lambda r: (r[0], r[1], r[2]))}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("game", nargs="?", default=DEFAULT_GAME)
    ap.add_argument("--out", default=str(OUT))
    a = ap.parse_args()
    d = extract(a.game)
    text = json.dumps(d, separators=(",", ":")).replace('"breakables":[', '"breakables":[\n').replace("],[", "],\n[")
    Path(a.out).write_text(text + "\n")
    print(f"build {d['game_build']}: {len(d['breakables'])} breakables, {len(d['healing'])} healing orbs, groups {d['counts']}, "
          f"desc {d['spawn_time_desc']} -> {a.out}")


if __name__ == "__main__":
    main()
