"""Reference images for the detector: hero portraits (top bar), minimap icons.

Sources, in order of preference:
  1. the INSTALLED game's own UI textures (pak01_dir.vpk, read-only): always the
     exact art the HUD draws for this build. The public API art is stale for some
     heroes (e.g. Seven's top-bar portrait was redrawn; API still serves the old one).
  2. api.deadlock-api.com public images (same file names) when the VPK is absent.

Cached as PNG under %LOCALAPPDATA%\\deadlock-timers\\heroes\\<version>-<client>-<src>\\.
Network/disk work happens ONLY here, called once from the detector's own thread
before matching starts; offline with an empty cache -> [] (+ failure row), never raise.

Variants (verified against 1080p screenshots, build 6882):
  - top-bar portraits  = <stem>_sm  (128x128 BGRA8888: head with outline over a coin)
  - minimap hero icons = <stem>_mm  (50x50)
"""
import io
import json
import os
import re
import struct
import urllib.request
from pathlib import Path

API = "https://api.deadlock-api.com/v1/assets/"
UA = {"User-Agent": "deadlock-timers/1"}
ASSET_POLICY = {
    "version": "assets-2",
    # (top_bar_vertical_image was tested as the top-bar art: it is NOT what the
    #  top bar draws for Seven/Rat King either; <hero>_sm matches 10/10 others)
    "hero_variants": {"sm": "icon_image_small", "mm": "minimap_image"},
    "timeout_s": 30,
}
RAW_HEROES = Path(__file__).resolve().parents[2] / "data" / "raw" / "assets_heroes.json"
VPK_HERO_DIR = "panorama/images/heroes/"


def cache_root():
    if os.name == "nt":
        return Path(os.environ["LOCALAPPDATA"]) / "deadlock-timers"
    return Path(__file__).resolve().parents[2] / ".cache"


def _get(url, timeout):
    req = urllib.request.Request(url, headers=UA)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


# ---- minimal read-only VPK v2 + vtex_c (uncompressed 8888) readers ---------------
class Vpk:
    """Directory-only index of a Valve VPK (same format as tools/vpk.py; duplicated
    here because the installed app ships only the package)."""

    def __init__(self, dir_path, prefix=""):
        self.dir_path = Path(dir_path)
        d = self.dir_path.read_bytes()
        sig, ver, tree = struct.unpack_from("<III", d, 0)
        if sig != 0x55AA1234:
            raise ValueError("not a VPK")
        hdr = 28 if ver == 2 else 12
        self.tree_end, self.entries, pos = hdr + tree, {}, hdr
        self._d = d

        def cstr():
            nonlocal pos
            e = d.index(b"\0", pos)
            s = d[pos:e].decode("utf-8", "replace")
            pos = e + 1
            return s
        while True:
            ext = cstr()
            if not ext:
                break
            while True:
                path = cstr()
                if not path:
                    break
                while True:
                    name = cstr()
                    if not name:
                        break
                    _crc, pre, arch, off, ln, _t = struct.unpack_from("<IHHIIH", d, pos)
                    pos += 18
                    full = (f"{path}/" if path != " " else "") + f"{name}.{ext}"
                    if full.startswith(prefix):
                        self.entries[full] = (arch, off, ln, d[pos:pos + pre])
                    pos += pre

    def read(self, name):
        arch, off, ln, pre = self.entries[name]
        if ln == 0:
            return pre
        if arch == 0x7FFF:
            s = self.tree_end + off
            return pre + self._d[s:s + ln]
        pak = self.dir_path.with_name(self.dir_path.name.replace("_dir", f"_{arch:03d}"))
        with open(pak, "rb") as f:
            f.seek(off)
            return pre + f.read(ln)


def vtex_to_rgba(data):
    """Compiled Source 2 texture -> (w, h, RGBA bytes) for the formats panorama
    uses for portraits: BGRA8888 (28) / RGBA8888 (4) single mip, PNG/JPEG (16/15).
    Raises ValueError for anything else."""
    file_size, = struct.unpack_from("<I", data, 0)
    boff, bcount = struct.unpack_from("<II", data, 8)
    for i in range(bcount):
        p = 8 + boff + i * 12
        if data[p:p + 4] != b"DATA":
            continue
        off, _ = struct.unpack_from("<II", data, p + 4)
        q = p + 4 + off
        w, h, _dp = struct.unpack_from("<HHH", data, q + 20)
        fmt, _mips = struct.unpack_from("<BB", data, q + 26)
        px = data[file_size:]
        if fmt in (15, 16):   # JPEG_RGBA8888 / PNG_RGBA8888: an embedded image file
            from PIL import Image
            im = Image.open(io.BytesIO(px)).convert("RGBA")
            return im.width, im.height, im.tobytes()
        if fmt == 20:         # BC7, mips stored smallest-first: decode the top mip via
            return (w, h) + (_bc7_top(px[-w * h:], w, h),)   # Pillow's DDS reader
        if fmt not in (4, 28) or len(px) < w * h * 4:
            raise ValueError(f"unsupported vtex format {fmt}")
        px = px[:w * h * 4]
        if fmt == 28:     # BGRA -> RGBA
            b = bytearray(px)
            b[0::4], b[2::4] = px[2::4], px[0::4]
            px = bytes(b)
        return w, h, px
    raise ValueError("no DATA block")


def _bc7_top(blocks, w, h):
    from PIL import Image
    hdr = struct.pack("<4sIIIIIII44sIIIIIIIIIIIII", b"DDS ", 124, 0x81007, h, w, w * h, 0, 1,
                      b"\0" * 44, 32, 0x4, struct.unpack("<I", b"DX10")[0],
                      0, 0, 0, 0, 0, 0x1000, 0, 0, 0, 0)
    dx10 = struct.pack("<IIIII", 98, 3, 0, 1, 0)          # DXGI_FORMAT_BC7_UNORM, 2D
    im = Image.open(io.BytesIO(hdr + dx10 + blocks))
    return im.convert("RGBA").tobytes()


def game_vpk_path():
    try:
        from ..config import _deadlock_dir
        d = _deadlock_dir()
    except Exception:
        d = None
    p = d / "pak01_dir.vpk" if d else None
    return p if p and p.exists() else None


def selectable_heroes(raw):
    return [h for h in raw if h.get("player_selectable") and not h.get("disabled")]


def _stem(url):
    """'.../heroes/gigawatt_sm.png' -> 'gigawatt_sm'."""
    return re.sub(r"\.(png|webp)$", "", url.rsplit("/", 1)[-1])


def _png_bytes(w, h, px):
    from PIL import Image
    buf = io.BytesIO()
    Image.frombytes("RGBA", (w, h), px).save(buf, "PNG")
    return buf.getvalue()


def _vpk_pngs(vpk, stem):
    """All compiled variants of one UI image -> [png bytes]: the plain
    '<stem>_psd' first, then hashed re-compiles '<stem>_psd_<8hex>' (BC7; for
    ~30 heroes these hold the CURRENT art the HUD draws, e.g. Seven's redraw)."""
    out = []
    names = [VPK_HERO_DIR + stem + sfx for sfx in ("_psd.vtex_c", "_png.vtex_c")]
    pat = re.compile(re.escape(VPK_HERO_DIR + stem) + r"_(psd|png)_[0-9a-f]{8}\.vtex_c$")
    names += sorted(n for n in vpk.entries if pat.match(n))
    for name in names:
        if name in vpk.entries:
            out.append((name, _png_bytes(*vtex_to_rgba(vpk.read(name)))))
    return out


def _write(f, blob):
    tmp = f.with_suffix(".tmp")
    tmp.write_bytes(blob)
    os.replace(tmp, f)


def _resolve(root, e, variants):
    out = dict(e)
    for v in variants:
        out[v] = [str(root / fn) for fn in e[v]]
    return out


def load_hero_index(root=None, log=None, policy=ASSET_POLICY, client_version=None,
                    use_vpk=True):
    """-> list of {id, name, src, sm: [png paths], mm: [png paths]} (every known
    variant of that art; matchers take the best). Builds what is missing.
    Never raises; returns [] when nothing is available."""
    try:
        vpk_path = game_vpk_path() if use_vpk else None
        src = "vpk" if vpk_path else "api"
        root = Path(root or cache_root()) / "heroes" / \
            f"{policy['version']}-{client_version or 'x'}-{src}"
        root.mkdir(parents=True, exist_ok=True)
        idx_f = root / "index.json"
        variants = policy["hero_variants"]
        if idx_f.exists():
            idx = json.loads(idx_f.read_text())
            if idx and all((root / fn).exists() for e in idx for v in variants for fn in e[v]):
                return [_resolve(root, e, variants) for e in idx]
        raw = json.loads(RAW_HEROES.read_text()) if RAW_HEROES.exists() else \
            json.loads(_get(API + "heroes", policy["timeout_s"]))
        vpk = Vpk(vpk_path, prefix=VPK_HERO_DIR) if vpk_path else None
        idx = []
        for h in selectable_heroes(raw):
            e = {"id": h["id"], "name": h["name"], "src": src}
            for v, key in variants.items():
                url = (h.get("images") or {}).get(key)
                if not url:
                    continue
                blobs = []
                if vpk:
                    try:
                        blobs = [b for _, b in _vpk_pngs(vpk, _stem(url))]
                    except Exception as ex:   # unknown format: API copy instead
                        if log is not None:
                            log.record("detect", "vtex_unsupported", stem=_stem(url), error=repr(ex)[:200])
                        blobs = []
                if not blobs:
                    blobs = [_get(url, policy["timeout_s"])]
                e[v] = []
                for i, b in enumerate(blobs):
                    fn = f"{h['id']}_{v}_{i}.png"
                    _write(root / fn, b)
                    e[v].append(fn)
            if all(e.get(v) for v in variants):
                idx.append(e)
        idx_f.write_text(json.dumps(idx))
        return [_resolve(root, e, variants) for e in idx]
    except Exception as ex:   # offline / API or format change: degrade, never crash
        if log is not None:
            log.record("detect", "assets_failed", error=repr(ex)[:300])
        return []


RAW_ITEMS = Path(__file__).resolve().parents[2] / "data" / "raw" / "assets_items.json"
ITEM_POLICY = {"version": "items-1", "timeout_s": 30}


def load_item_index(root=None, log=None, policy=ITEM_POLICY, client_version=None):
    """Shop-able upgrade items -> [{id, name, tier, slot, img: png path}]. The HUD
    inventory draws the illustrated `shop_image` (not the white `image` glyph).
    Never raises; [] when nothing is available (+ failure row)."""
    try:
        root = Path(root or cache_root()) / "items" / f"{policy['version']}-{client_version or 'x'}"
        root.mkdir(parents=True, exist_ok=True)
        idx_f = root / "index.json"
        if idx_f.exists():
            idx = json.loads(idx_f.read_text())
            if idx and all((root / e["img"]).exists() for e in idx):
                return [dict(e, img=str(root / e["img"])) for e in idx]
        raw = json.loads(RAW_ITEMS.read_text()) if RAW_ITEMS.exists() else \
            json.loads(_get(API + "items/by-type/upgrade", policy["timeout_s"]))
        idx = []
        for it in raw:
            if it.get("type") != "upgrade" or not it.get("shopable") or it.get("disabled"):
                continue
            url = it.get("shop_image")
            if not url:
                continue
            fn = f"{it['id']}.png"
            f = root / fn
            if not f.exists():
                _write(f, _get(url, policy["timeout_s"]))
            idx.append({"id": it["id"], "name": it["name"], "tier": it.get("item_tier"),
                        "slot": it.get("item_slot_type"), "img": fn})
        idx_f.write_text(json.dumps(idx))
        return [dict(e, img=str(root / e["img"])) for e in idx]
    except Exception as ex:
        if log is not None:
            log.record("detect", "item_assets_failed", error=repr(ex)[:300])
        return []
