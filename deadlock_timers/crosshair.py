"""Crosshair presets as Deadlock's own share codes (`DL.…`), so the native crosshair keeps its ammo and reload cues.

Nothing here draws on the game. We only produce the text you paste into Deadlock's crosshair import.

**Share-code format.** Reverse-engineered from api.deadlock-api.com's encoder and checked byte-for-byte against it
(see `verify_against_api`):

    "DL." + base64(payload) with the alphabet '+' -> '.', '/' -> '_'
    payload  = 0x01 0x00 | crc32(body) as 4 bytes little-endian | body
    body     = TLV(1, varint FORMAT_TAG) | TLV(2, entries)
    entries  = TLV(2, entry) per setting, in PARAMS order
    entry    = TLV(1, varint key id) | TLV(2, value as ASCII text)
    TLV(t,v) = byte t | varint len(v) | v

Values are text: `true`/`false`, ints as `16`/`-3`, floats as the shortest form that round-trips a float32
(`0.5`, `1`, `0.12345679`). The 32-bit key ids are the game's hashed setting names, learned from the encoder.
Decoding is local too. Codes that fail the checksum are refused, and unknown key ids are kept as data, not dropped
silently.

**Geometry** (`shapes`). Measured on the API's renderer, which draws "pixel for pixel as the game draws it".
Units are pixels at 1080p, scaled by s = screen_height / 1080:
- There are always 4 pips (up, down, left, right). The pip centre sits CENTRE_BASE(h) + pip_gap*s from screen centre,
  which is 11 + gap at 1080p. So with pip_gap 0 the inner edge is at 11 - pip_height/2. Pips never cross the centre.
- Pip thickness is pip_width*s, centred on the axis; odd widths straddle pixels, as in game.
- The dot is a disc of diameter dot_size*s.
- Outlines are rings. Inner edge = shape edge + outline_gap/2*s, thickness = outline_border*s.
  Pips get square rings, the dot a round one.
- Pips and dot share one colour, and both outlines share the outline colour.
- pip_gap_static=False spreads the pips with weapon spread in game. The preview shows the resting position.
"""
import base64
import binascii
import json
import re
import struct
import urllib.parse
import urllib.request
from decimal import Decimal

API = "https://api.deadlock-api.com/v1/crosshair"
PREFIX = "DL."
FORMAT_TAG = 6712            # field 1 of every code the encoder produced (2026-11); kept verbatim on decode
_B64_TO_DL = str.maketrans("+/", "._")
_DL_TO_B64 = str.maketrans("._", "+/")

# name: (kind, default, lo, hi, key id, label). Order = encoder order. lo/hi are OUR clamps (sane UI ranges);
# the game's own slider limits are unverified. Negative gaps are allowed because Deadlock's base offset is
# 11 px, and a tight CS-style cross needs to pull the pips in past it.
PARAMS = {
    "themed":              ("bool", False, None, None, 0x28C6C9A2, "Use the hero's own crosshair"),
    "pip_gap_static":      ("bool", False, None, None, 0x6F5DFC46, "Static pips (ignore weapon spread)"),
    "pip_width":           ("int", 2, 0, 12, 0x64DA8FED, "Pip thickness"),
    "pip_height":          ("int", 16, 0, 40, 0xCE75A234, "Pip length"),
    "pip_gap":             ("int", 4, -10, 40, 0x7D34524B, "Pip gap"),
    "pip_opacity":         ("float", 0.5, 0.0, 1.0, 0x4A466EE5, "Pip opacity"),
    "pip_outline_border":  ("int", 1, 0, 6, 0x36C9C3F3, "Pip outline thickness"),
    "pip_outline_gap":     ("int", 0, 0, 10, 0x541538F7, "Pip outline gap"),
    "pip_outline_opacity": ("float", 0.7, 0.0, 1.0, 0xC7D760D6, "Pip outline opacity"),
    "dot_size":            ("int", 4, 0, 20, 0x9E126112, "Dot size"),
    "dot_opacity":         ("float", 0.7, 0.0, 1.0, 0x0F21F2D5, "Dot opacity"),
    "dot_outline_border":  ("int", 2, 0, 6, 0xFEFE9D1D, "Dot outline thickness"),
    "dot_outline_gap":     ("int", 0, 0, 10, 0xFA09B05C, "Dot outline gap"),
    "dot_outline_opacity": ("float", 0.7, 0.0, 1.0, 0x85215959, "Dot outline opacity"),
    "color_r":             ("int", 255, 0, 255, 0x10DF609C, "Colour red"),
    "color_g":             ("int", 255, 0, 255, 0x73200401, "Colour green"),
    "color_b":             ("int", 255, 0, 255, 0x4C7C8D33, "Colour blue"),
    "outline_color_r":     ("int", 0, 0, 255, 0x7EF4D419, "Outline red"),
    "outline_color_g":     ("int", 0, 0, 255, 0x3438285B, "Outline green"),
    "outline_color_b":     ("int", 0, 0, 255, 0x5D02E7EC, "Outline blue"),
}
DEFAULTS = {k: v[1] for k, v in PARAMS.items()}
_BY_ID = {v[4]: k for k, v in PARAMS.items()}

# Centre distance of a pip at pip_gap 0, by screen height. Measured on the API renderer with a 4 px pip (centroid).
# It is not linear in height, so we interpolate. The 1080 value is exact.
CENTRE_BASE = ((480, 3.07), (600, 4.44), (720, 5.39), (768, 6.43), (800, 6.65), (900, 8.31), (1000, 9.26),
               (1080, 11.0), (1200, 13.36), (1440, 17.32), (1600, 20.72), (1800, 25.0), (2000, 29.64),
               (2160, 36.0), (2560, 47.4), (2880, 58.65), (3240, 72.0), (4320, 124.0))

def centre_base(screen_height):
    h = float(screen_height)
    pts = CENTRE_BASE
    if h <= pts[0][0]:
        return pts[0][1] * h / pts[0][0]
    for (h0, v0), (h1, v1) in zip(pts, pts[1:]):
        if h <= h1:
            return v0 + (v1 - v0) * (h - h0) / (h1 - h0)
    return pts[-1][1] * h / pts[-1][0]


# CS2 -> Deadlock mapping policy (approximate visual match at 1080p, not a pixel-exact port).
CS2_POLICY = {
    "px_per_size": 2.25,       # cl_crosshairsize 1 ~ 2.25 px long at 1080p (CS scales lengths by height/480)
    "px_per_thickness": 2.0,   # cl_crosshairthickness 1 ~ 2 px
    "inner_at_gap0": 4.0,      # cl_crosshairgap 0 ~ 4 px from centre to the line's inner end; each gap unit ~ 1 px
    "dot_min": 2,              # Deadlock's dot is a disc, so below 2 px it is a smudge
}
CS2_COLORS = {0: (255, 0, 0), 1: (0, 255, 0), 2: (255, 255, 0), 3: (0, 0, 255), 4: (0, 255, 255)}


# ---------- validation ----------

def clamp(settings):
    """(clean settings with every key, notes). Coerce types, clamp to PARAMS ranges, drop unknown keys."""
    out, notes = dict(DEFAULTS), []
    for k, v in (settings or {}).items():
        if k not in PARAMS:
            notes.append(f"ignored unknown setting {k!r}")
            continue
        kind, default, lo, hi = PARAMS[k][:4]
        try:
            if kind == "bool":
                val = v.strip().lower() in ("1", "true", "yes", "on") if isinstance(v, str) else bool(v)
            elif kind == "int":
                val = int(round(float(v)))
            else:
                val = round(float(v), 2)
                if val != val:          # NaN
                    raise ValueError
        except (TypeError, ValueError):
            notes.append(f"{k}: {v!r} is not a {kind}, kept {default}")
            continue
        if lo is not None and not lo <= val <= hi:
            notes.append(f"{k}: {val} clamped to {lo}..{hi}")
            val = min(hi, max(lo, val))
        out[k] = val
    return out, notes


# ---------- share code ----------

def _varint(n):
    n &= 0xFFFFFFFFFFFFFFFF
    b = bytearray()
    while True:
        x = n & 0x7F
        n >>= 7
        if n:
            b.append(x | 0x80)
        else:
            b.append(x)
            return bytes(b)


def _read_varint(bs, i):
    r = s = 0
    while True:
        if i >= len(bs) or s > 63:
            raise ValueError("truncated varint")
        x = bs[i]
        i += 1
        r |= (x & 0x7F) << s
        s += 7
        if x < 0x80:
            return r, i


def _tlv(tag, value):
    return bytes([tag]) + _varint(len(value)) + value


def _read_tlv(bs):
    i, out = 0, []
    while i < len(bs):
        tag = bs[i]
        n, i = _read_varint(bs, i + 1)
        if i + n > len(bs):
            raise ValueError("truncated field")
        out.append((tag, bs[i:i + n]))
        i += n
    return out


def _f32(v):
    return struct.unpack("<f", struct.pack("<f", float(v)))[0]


def format_float(v):
    """Shortest decimal that round-trips the float32, without exponent (the encoder's text form)."""
    f = _f32(v)
    for p in range(1, 10):
        s = "%.*g" % (p, f)
        if _f32(float(s)) == f:
            break
    if "e" in s or "E" in s:
        s = format(Decimal(s), "f")
    return s


def _value_text(k, v):
    kind = PARAMS[k][0]
    if kind == "bool":
        return "true" if v else "false"
    if kind == "int":
        return str(int(v))
    return format_float(v)


def encode(settings):
    """Settings (any subset; clamped) -> importable `DL.…` share code. Pure and offline."""
    s, _ = clamp(settings)
    entries = b"".join(_tlv(2, _tlv(1, _varint(PARAMS[k][4])) + _tlv(2, _value_text(k, s[k]).encode()))
                       for k in PARAMS)
    body = _tlv(1, _varint(FORMAT_TAG)) + _tlv(2, entries)
    payload = b"\x01\x00" + struct.pack("<I", binascii.crc32(body) & 0xFFFFFFFF) + body
    return PREFIX + base64.b64encode(payload).decode().translate(_B64_TO_DL)


def _parse_value(k, text):
    kind = PARAMS[k][0]
    if kind == "bool":
        return text.strip().lower() in ("true", "1")
    if kind == "int":
        return int(float(text))
    return float(text)


def decode(code):
    """Share code (`DL.…`) or console commands (`citadel_crosshair_dot_size 4; …`) -> {settings, unknown, notes}.

    Raises ValueError on anything that is not a valid code. Missing settings get the game's defaults."""
    code = (code or "").strip()
    if not code:
        raise ValueError("empty code")
    if not code.startswith(PREFIX):
        return _decode_console(code)
    raw = code[len(PREFIX):].translate(_DL_TO_B64)
    raw += "=" * (-len(raw) % 4)
    try:
        payload = base64.b64decode(raw, validate=True)
    except (binascii.Error, ValueError):
        raise ValueError("not a crosshair code (bad characters)")
    if len(payload) < 6 or payload[0] != 1:
        raise ValueError("unsupported crosshair code version")
    body = payload[6:]
    if struct.unpack("<I", payload[2:6])[0] != binascii.crc32(body) & 0xFFFFFFFF:
        raise ValueError("crosshair code checksum mismatch (copied incompletely?)")
    fields = dict(_read_tlv(body))
    settings, unknown, notes = dict(DEFAULTS), [], []
    if 1 in fields and _read_varint(fields[1], 0)[0] != FORMAT_TAG:
        notes.append(f"format tag {_read_varint(fields[1], 0)[0]} differs from {FORMAT_TAG}")
    for _tag, entry in _read_tlv(fields.get(2, b"")):
        e = dict(_read_tlv(entry))
        key = _read_varint(e.get(1, b"\x00"), 0)[0]
        text = e.get(2, b"").decode("utf-8", "replace")
        name = _BY_ID.get(key)
        if name is None:
            unknown.append({"id": key, "value": text})
            continue
        try:
            settings[name] = _parse_value(name, text)
        except ValueError:
            notes.append(f"{name}: unreadable value {text!r}")
    clean, cnotes = clamp(settings)
    return {"settings": clean, "unknown": unknown, "notes": notes + cnotes}


def _decode_console(text):
    settings, notes = {}, []
    for part in re.split(r"[;\n]+", text):
        m = re.match(r"\s*citadel_crosshair_(\w+)\s+\"?([-\w.]+)\"?\s*$", part)
        if not m:
            if part.strip():
                notes.append(f"skipped {part.strip()[:40]!r}")
            continue
        if m.group(1) not in PARAMS:
            notes.append(f"unknown setting {m.group(1)!r}")
            continue
        settings[m.group(1)] = m.group(2)
    if not settings:
        raise ValueError("not a crosshair code")
    clean, cnotes = clamp(settings)
    return {"settings": clean, "unknown": [], "notes": notes + cnotes}


def console(settings):
    """The same settings as console commands (the form the API decoder also accepts)."""
    s, _ = clamp(settings)
    return "; ".join(f"citadel_crosshair_{k} {_value_text(k, s[k])}" for k in PARAMS)


# ---------- CS2 concepts -> Deadlock ----------

def from_cs2(size, thickness, gap, outline=0, dot=False, color=(0, 255, 0), alpha=255, static=True):
    """Map CS2 crosshair concepts (cl_crosshairsize/thickness/gap/outlinethickness/dot/color/alpha) to Deadlock.

    Pixel targets at 1080p come from CS2_POLICY: length L, thickness W, inner edge distance I. Deadlock puts the
    pip centre at 11 + pip_gap (see the module doc), so pip_gap = I + L/2 - 11.
    """
    P = CS2_POLICY
    if isinstance(color, int):
        color = CS2_COLORS.get(color, (0, 255, 0))
    length = max(0, round(size * P["px_per_size"]))
    width = max(1, round(thickness * P["px_per_thickness"]))
    inner = max(0.0, P["inner_at_gap0"] + gap)
    pip_gap = round(inner + length / 2 - centre_base(1080))
    a = max(0.0, min(1.0, alpha / 255))
    s = {"themed": False, "pip_gap_static": bool(static), "pip_width": width, "pip_height": length,
         "pip_gap": pip_gap, "pip_opacity": a,
         "pip_outline_border": int(round(outline)), "pip_outline_gap": 0, "pip_outline_opacity": a if outline else 0.0,
         "dot_size": max(P["dot_min"], width) if dot else 0, "dot_opacity": a if dot else 0.0,
         "dot_outline_border": int(round(outline)) if dot else 0, "dot_outline_gap": 0,
         "dot_outline_opacity": a if (dot and outline) else 0.0,
         "color_r": color[0], "color_g": color[1], "color_b": color[2],
         "outline_color_r": 0, "outline_color_g": 0, "outline_color_b": 0}
    if length == 0:                  # dot-only: no pips at all
        s.update(pip_opacity=0.0, pip_outline_border=0, pip_outline_opacity=0.0)
    return clamp(s)[0]


# ---------- presets (registry: one entry = one preset) ----------

def _p(pid, name, blurb, cs2=None, **settings):
    base = from_cs2(**cs2) if cs2 else dict(DEFAULTS)
    base.update(settings)
    return {"id": pid, "name": name, "blurb": blurb, "cs2": cs2, "settings": clamp(base)[0]}


PRESETS = [
    _p("tight-green", "Tight Green Cross — s1mple-style", "Small, bright green, hugging the target. The classic AWP/rifle look.",
       cs2=dict(size=2, thickness=1, gap=-3, outline=1, color=1)),
    _p("cyan-micro", "Cyan Micro Cross", "Tiny cyan cross. Cyan pops on Deadlock's warm streets and snow alike.",
       cs2=dict(size=1.5, thickness=1, gap=-2, outline=1, color=4)),
    _p("small-dot", "Small Dot", "Just a dot with a dark rim. Nothing in the way of what you're shooting.",
       cs2=dict(size=0, thickness=1.5, gap=0, outline=1, dot=True, color=(255, 255, 255))),
    _p("white-classic", "White Classic, Outlined", "Medium white cross with a black outline. Readable on every background.",
       cs2=dict(size=3, thickness=1, gap=-1, outline=1, color=(255, 255, 255))),
    _p("hot-pink", "Hot Pink Cross", "Magenta-pink. A colour Deadlock's maps almost never use, so it never blends in.",
       cs2=dict(size=2.5, thickness=1, gap=-2, outline=1, color=(255, 64, 200))),
    _p("yellow", "Yellow Cross", "CS's yellow preset: high contrast on dark interiors.",
       cs2=dict(size=2, thickness=1, gap=-2, outline=1, color=2)),
    _p("green-dot-cross", "Green Cross + Dot", "Tight green cross with a centre dot, for tracking heroes.",
       cs2=dict(size=2, thickness=1, gap=-1, outline=1, dot=True, color=1)),
    _p("chunky-white", "Chunky Static Plus", "Thick, short, no gap. A bold plus that survives motion blur and effects.",
       cs2=dict(size=3, thickness=1.5, gap=-3, outline=1, color=(255, 255, 255))),
    _p("wide-gap", "Open Gap Cross", "Longer lines with a wide gap. Your target sits in the window, unobstructed.",
       cs2=dict(size=4, thickness=1, gap=3, outline=1, color=(255, 255, 255))),
    _p("lime-micro", "Neon Lime Micro", "Very small lime cross with no outline. Clean, for players who hate clutter.",
       cs2=dict(size=1.5, thickness=0.5, gap=-2, outline=0, color=(170, 255, 0))),
    _p("red-dot", "Red Dot Sight", "Red dot with a black rim, like a reflex sight.",
       cs2=dict(size=0, thickness=2, gap=0, outline=1, dot=True, color=(255, 40, 40))),
    _p("cyan-dynamic", "Cyan Dynamic", "Cyan cross that spreads with your gun like Deadlock's own, so you see your accuracy.",
       cs2=dict(size=2.5, thickness=1, gap=-1, outline=1, color=4, static=False)),
    _p("deadlock-default", "Deadlock Default", "The game's own default custom crosshair, for comparison or reset."),
]
_PRESET_BY_ID = {p["id"]: p for p in PRESETS}


def preset(pid):
    return _PRESET_BY_ID.get(pid)


def preset_list(screen_height=1080):
    """Presets with their code and preview shapes (what the control center renders)."""
    return [dict(p, code=encode(p["settings"]), shapes=shapes(p["settings"], screen_height)) for p in PRESETS]


# ---------- preview geometry (pure) ----------

def _hex(r, g, b):
    return "#%02x%02x%02x" % (r, g, b)


def shapes(settings, screen_height=1080):
    """Screen-pixel shapes centred on (0, 0), in draw order (outlines first).

    rect:      {kind, x, y, w, h, color, opacity}
    rect_ring: {kind, x, y, w, h (outer box), t (thickness), color, opacity}
    disc:      {kind, r, color, opacity}
    ring:      {kind, r (inner radius), t, color, opacity}
    The hero-themed crosshair (themed=True) has no custom geometry, so it returns []."""
    st, _ = clamp(settings)
    if st["themed"]:
        return []
    s = max(0.1, float(screen_height) / 1080)
    col = _hex(st["color_r"], st["color_g"], st["color_b"])
    ocol = _hex(st["outline_color_r"], st["outline_color_g"], st["outline_color_b"])
    out, pips, rings = [], [], []
    L, W = st["pip_height"] * s, st["pip_width"] * s
    if L > 0 and W > 0:
        c = centre_base(screen_height) + st["pip_gap"] * s
        inner, outer = max(0.0, c - L / 2), max(0.0, c + L / 2)
        if outer > inner:
            for sx, sy in ((0, -1), (0, 1), (-1, 0), (1, 0)):
                if sx == 0:
                    x, w_ = -W / 2, W
                    y, h_ = (-outer, outer - inner) if sy < 0 else (inner, outer - inner)
                else:
                    y, h_ = -W / 2, W
                    x, w_ = (-outer, outer - inner) if sx < 0 else (inner, outer - inner)
                pips.append((x, y, w_, h_))
    b, g = st["pip_outline_border"] * s, st["pip_outline_gap"] * s / 2
    if pips and b > 0 and st["pip_outline_opacity"] > 0:
        e = g + b
        for x, y, w_, h_ in pips:
            rings.append({"kind": "rect_ring", "x": x - e, "y": y - e, "w": w_ + 2 * e, "h": h_ + 2 * e, "t": b,
                          "color": ocol, "opacity": st["pip_outline_opacity"]})
    out += rings
    if st["pip_opacity"] > 0:
        out += [{"kind": "rect", "x": x, "y": y, "w": w_, "h": h_, "color": col, "opacity": st["pip_opacity"]}
                for x, y, w_, h_ in pips]
    r = st["dot_size"] * s / 2
    if r > 0:
        db, dg = st["dot_outline_border"] * s, st["dot_outline_gap"] * s / 2
        if db > 0 and st["dot_outline_opacity"] > 0:
            out.append({"kind": "ring", "r": r + dg, "t": db, "color": ocol, "opacity": st["dot_outline_opacity"]})
        if st["dot_opacity"] > 0:
            out.append({"kind": "disc", "r": r, "color": col, "opacity": st["dot_opacity"]})
    for sh in out:
        for k in ("x", "y", "w", "h", "t", "r"):
            if k in sh:
                sh[k] = round(sh[k], 3)
    return out


def extent(settings, screen_height=1080):
    """Half-size in px of the box that holds the crosshair (for sizing previews)."""
    m = 0.0
    for sh in shapes(settings, screen_height):
        if "r" in sh:
            m = max(m, sh["r"] + sh.get("t", 0))
        else:
            m = max(m, abs(sh["x"]), abs(sh["y"]), abs(sh["x"] + sh["w"]), abs(sh["y"] + sh["h"]))
    return m


# ---------- cross-check against the public API (online, optional) ----------

_api_cache = {}


def api_encode(settings, timeout=15):
    """The public API's code for the same settings (cached). For verification only; the app encodes locally."""
    s, _ = clamp(settings)
    q = urllib.parse.urlencode({k: (_value_text(k, v)) for k, v in s.items()})
    if q not in _api_cache:
        req = urllib.request.Request(f"{API}/settings/code?{q}", headers={"User-Agent": "deadlock-timers"})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            _api_cache[q] = json.loads(r.read())["code"]
    return _api_cache[q]


def api_decode(code, timeout=15):
    req = urllib.request.Request(f"{API}/code/settings?" + urllib.parse.urlencode({"code": code}),
                                 headers={"User-Agent": "deadlock-timers"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read())


def verify_against_api(settings_list=None):
    """[(name, local == api encode, api decode == settings)] for each preset (or given settings)."""
    rows = []
    for p in settings_list or PRESETS:
        st = p["settings"] if "settings" in p else p
        local = encode(st)
        dec = api_decode(local)
        same = all(abs(dec[k] - st[k]) < 1e-6 if PARAMS[k][0] == "float" else dec[k] == st[k] for k in PARAMS)
        rows.append((p.get("name", "custom"), local == api_encode(st), same))
    return rows


if __name__ == "__main__":
    import sys
    if "--verify" in sys.argv:
        for name, enc_ok, dec_ok in verify_against_api():
            print(f"{'OK ' if enc_ok and dec_ok else 'BAD'} encode={enc_ok} decode={dec_ok}  {name}")
    else:
        for p in preset_list():
            print(f"{p['name']}\n  {p['code']}")


# ---------- control-center glue (pure; the HTTP thread calls these, never the App) ----------

def param_info():
    return {k: {"kind": v[0], "default": v[1], "min": v[2], "max": v[3], "label": v[5]} for k, v in PARAMS.items()}


def _screen_height(body):
    try:
        return min(4320, max(480, int(body.get("screen_height") or 1080)))
    except (TypeError, ValueError):
        return 1080


def handle(kind, body):
    """POST /api/crosshair/<kind>. encode: {settings} -> code; decode: {code} -> settings. ValueError = 400."""
    if not isinstance(body, dict):
        raise ValueError("expected a JSON object")
    h = _screen_height(body)
    if kind == "encode":
        st, notes = clamp(body.get("settings") or {})
        return {"code": encode(st), "settings": st, "notes": notes, "console": console(st), "shapes": shapes(st, h)}
    if kind == "decode":
        code = body.get("code")
        if not isinstance(code, str) or len(code) > 4096:
            raise ValueError("code must be text")
        d = decode(code)
        return dict(d, code=encode(d["settings"]), shapes=shapes(d["settings"], h))
    raise ValueError("unknown crosshair action")


BG_POLICY = {"crop": (800, 450), "erase_half": 26, "blur": 14}
_bg_cache = {}


def background_png(calib_dir, log=None):
    """Centre crop of the newest calibration screenshot (`*_full.png`), at true pixel scale, as PNG bytes.

    The game's own crosshair in the shot is blurred out (BG_POLICY erase box) so the preview isn't drawn over it.
    The ammo arc under it stays visible. Returns None if there is no screenshot or no Pillow."""
    try:
        files = sorted(calib_dir.glob("*_full.png"), key=lambda p: p.stat().st_mtime)
    except OSError:
        return None
    if not files:
        return None
    f = files[-1]
    key = (str(f), f.stat().st_mtime)
    if key in _bg_cache:
        return _bg_cache[key]
    try:
        import io
        from PIL import Image, ImageFilter
        im = Image.open(f).convert("RGB")
        w, h = im.size
        cw, ch = BG_POLICY["crop"]
        cx, cy = w // 2, h // 2
        crop = im.crop((cx - cw // 2, cy - ch // 2, cx + cw // 2, cy + ch // 2))
        e = BG_POLICY["erase_half"]
        mx, my = cw // 2, ch // 2
        from PIL import ImageDraw
        box = (mx - 2 * e, my - 2 * e, mx + 2 * e, my + 2 * e)
        patch = crop.crop(box).filter(ImageFilter.GaussianBlur(BG_POLICY["blur"]))
        mask = Image.new("L", patch.size, 0)
        ImageDraw.Draw(mask).ellipse((e // 2, e // 2, 4 * e - e // 2, 4 * e - e // 2), fill=255)
        crop.paste(patch, box[:2], mask.filter(ImageFilter.GaussianBlur(e / 4)))
        buf = io.BytesIO()
        crop.save(buf, "PNG")
        _bg_cache.clear()
        _bg_cache[key] = buf.getvalue()
        return _bg_cache[key]
    except Exception as ex:          # failure-as-data: logged, the page falls back to the drawn background
        if log:
            log.record("crosshair", "bg_failed", error=repr(ex)[:200])
        return None
