"""Pillow renderer: View -> anti-aliased RGBA card (rounded, shadowed, translucent).

Shown through a per-pixel-alpha layered window (layered.py). Pure function of its
inputs, so it can be previewed/tested as a PNG without any window. Design system:
DESIGN.md ("Overlay card" section); every token lives in CARD.
"""
import math
import os
import re
from functools import lru_cache

from PIL import Image, ImageDraw, ImageFilter, ImageFont

from .placement import CARD_BOX

FONT_DIR = os.path.join(os.environ.get("WINDIR", r"C:\Windows"), "Fonts")
CARD = {
    "version": "2026-11-29b",          # Deadlock palette + Deadlock UI fonts (from the local install)
    # 286 + shadow fits left of Deadlock's top bar (starts at x~310 @1080p): never covers portraits
    "width": CARD_BOX["width"], "pad": 14, "radius": 13, "shadow": CARD_BOX["shadow"], "ss": 2,   # ss = supersampling
    "bg": (14, 17, 11, 240), "border": (255, 239, 215, 22), "divider": (255, 239, 215, 18),
    "text": (255, 239, 215), "muted": (169, 161, 144), "faint": (106, 100, 87),
    "accent": (242, 181, 68), "now": (112, 248, 193), "problem": (238, 89, 69), "brand": (105, 231, 153),
    "tint_accent": (242, 181, 68, 34), "tint_problem": (238, 89, 69, 32), "chip": (255, 239, 215, 16),
    "street": (66, 68, 58, 255), "block": (24, 27, 20, 255), "lane": (105, 231, 153),
    "size": {"clock": 30, "row": 15, "small": 13, "tiny": 12, "label": 11, "toast": 14, "clock_compact": 18},
    "row_h": 25, "section_gap": 11, "map_h": 128,
}
WEIGHTS = {"clock": "SemiBold", "row": "Regular", "small": "Regular", "tiny": "Regular", "label": "SemiBold",
           "toast": "SemiBold", "row_b": "SemiBold", "small_b": "SemiBold"}


GAME_FONT = {   # kind -> Deadlock UI font file (from the local install; never copied)
    "clock": "valvepulp-bold.ttf", "row_b": "valvepulp-bold.ttf", "small_b": "radiance-semibold.otf",
    "label": "reaver-semibold.otf", "toast": "radiance-semibold.otf",
    "row": "radiance-regular.otf", "small": "radiance-regular.otf", "tiny": "radiance-regular.otf",
}


@lru_cache(maxsize=1)
def _game_font_dir():
    try:
        from .config import _deadlock_dir
        d = _deadlock_dir()
        return str(d / "panorama" / "fonts") if d else None
    except Exception:
        return None


@lru_cache(maxsize=64)
def font(kind, px):
    gdir = _game_font_dir()
    if gdir and kind in GAME_FONT:
        try:
            return ImageFont.truetype(os.path.join(gdir, GAME_FONT[kind]), px)
        except OSError:
            pass
    for name in ("bahnschrift.ttf", "segoeui.ttf"):
        try:
            f = ImageFont.truetype(os.path.join(FONT_DIR, name), px)
            if name.startswith("bahn"):
                try:
                    f.set_variation_by_name(WEIGHTS.get(kind, "Regular"))
                except Exception:
                    pass
            return f
        except OSError:
            continue
    return ImageFont.load_default()


class Painter:
    """Draws at supersampled scale; all public coords are in output px."""

    def __init__(self, w, h, s):
        self.k = s * CARD["ss"]
        self.s = s
        self.im = Image.new("RGBA", (round(w * self.k), round(h * self.k)), (0, 0, 0, 0))
        self.d = ImageDraw.Draw(self.im)

    def K(self, v):
        return round(v * self.k)

    def f(self, kind, size_key=None):
        base = kind.replace("_b", "")
        return font(kind, round(CARD["size"][size_key or base] * self.k))

    def rect(self, x0, y0, x1, y1, r, fill=None, outline=None, width=1):
        self.d.rounded_rectangle([self.K(x0), self.K(y0), self.K(x1), self.K(y1)], radius=self.K(r),
                                 fill=fill, outline=outline, width=max(1, self.K(width)))

    def text(self, x, y, t, kind, fill, anchor="la", size_key=None):
        self.d.text((self.K(x), self.K(y)), t, font=self.f(kind, size_key), fill=fill, anchor=anchor)

    def width(self, t, kind, size_key=None):
        return self.f(kind, size_key).getlength(t) / self.k

    def spaced(self, x, y, t, kind, fill, tracking=0.08):
        """Small-caps style section label with letter spacing."""
        f = self.f(kind)
        px = x * self.k
        for ch in t:
            self.d.text((px, self.K(y)), ch, font=f, fill=fill, anchor="la")
            px += f.getlength(ch) + tracking * f.size
        return px / self.k - x

    def tabular(self, x_right, y_mid, t, kind, fill, size_key=None):
        """Right-aligned; digits in fixed cells so countdowns never wobble."""
        f = self.f(kind, size_key)
        cell = max(f.getlength(d) for d in "0123456789")
        px = x_right * self.k
        for ch in reversed(t):
            w = cell if ch.isdigit() else f.getlength(ch)
            self.d.text((px - w / 2, self.K(y_mid)), ch, font=f, fill=fill, anchor="mm")
            px -= w
        return x_right - px / self.k

    def lines(self, t, kind, max_w):
        words, line, lines = t.split(), "", []
        for w in words:
            cand = (line + " " + w).strip()
            if self.width(cand, kind) <= max_w or not line:
                line = cand
            else:
                lines.append(line)
                line = w
        if line:
            lines.append(line)
        return lines

    def wrap(self, x, y, t, kind, fill, max_w, line_h):
        words, line, lines = t.split(), "", []
        for w in words:
            cand = (line + " " + w).strip()
            if self.width(cand, kind) <= max_w or not line:
                line = cand
            else:
                lines.append(line)
                line = w
        if line:
            lines.append(line)
        for i, ln in enumerate(lines):
            self.text(x, y + i * line_h, ln, kind, fill)
        return len(lines) * line_h

    def dot(self, cx, cy, r, fill):
        self.d.ellipse([self.K(cx - r), self.K(cy - r), self.K(cx + r), self.K(cy + r)], fill=fill)

    def line(self, pts, fill, width, joint="curve"):
        self.d.line([(self.K(x), self.K(y)) for x, y in pts], fill=fill, width=max(1, self.K(width)), joint=joint)

    def poly(self, pts, outline, width):
        P = [(self.K(x), self.K(y)) for x, y in pts]
        self.d.line(P + [P[0]], fill=outline, width=max(1, self.K(width)), joint="curve")


# ------------------------------------------------------------------ icons
GAME_ICON_PX = 16.0      # card row: the game's icon fit into this box (row height 25, text 15)


def icon(p, rule, cx, cy, color):
    """The game's OWN icon for this thing (game_icons: minimap art read from the install, LANCZOS +
    light sharpen), so a row reads exactly like the map. Dim rows (faint colour) get it desaturated.
    No art available -> a vector redraw of the game's design, 1.6 stroke, 14 px box."""
    from . import game_icons
    g = game_icons.fitted(rule, GAME_ICON_PX * p.k)
    if g is not None:
        rgb = tuple(color[:3])
        if rgb == CARD["faint"]:
            from PIL import ImageEnhance
            g = ImageEnhance.Color(g).enhance(0.15)
            g.putalpha(g.getchannel("A").point(lambda v: int(v * 0.55)))
        p.im.alpha_composite(g, (round(p.K(cx) - g.width / 2), round(p.K(cy) - g.height / 2)))
        return
    icon_vector(p, rule, cx, cy, color)


def icon_vector(p, rule, cx, cy, color):
    """Fallback glyphs: the game's shapes redrawn (Haunt tiers = triangle + 0/1/2 bars, Sinner's
    Sacrifice = rounded square with a ring), our own marks for the rest."""
    r, w = 6.0, 1.6
    if rule == "mid":                                       # diamond
        p.poly([(cx, cy - r), (cx + r, cy), (cx, cy + r), (cx - r, cy)], color, w)
    elif rule == "urn":                                     # urn: body + rim
        p.d.ellipse([p.K(cx - 4.5), p.K(cy - 2.5), p.K(cx + 4.5), p.K(cy + 6)], outline=color, width=p.K(w))
        p.line([(cx - 3, cy - 5.5), (cx + 3, cy - 5.5)], color, w)
    elif rule == "powerup":                                 # double chevron up
        for dy in (-1.5, 3):
            p.line([(cx - 5, cy + dy + 2.5), (cx, cy + dy - 2.5), (cx + 5, cy + dy + 2.5)], color, w)
    elif rule == "rift":                                    # hexagon
        p.poly([(cx + r * math.cos(a), cy + r * math.sin(a)) for a in [i * math.pi / 3 + math.pi / 6 for i in range(6)]],
               color, w)
    elif rule in ("small", "medium", "large"):              # the game's Haunt icon: triangle + 0/1/2 bars
        n = {"small": 0, "medium": 1, "large": 2}[rule]
        u = 16.0 / 36.0                                     # game texture units -> px (shared 20x36 crop)
        top = cy - 8 + {0: 8, 1: 5, 2: 1}[n] * u            # same triangle; bars add height (as in game)
        th = 17 * u
        p.d.polygon([(p.K(cx), p.K(top)), (p.K(cx + 10 * u), p.K(top + th)), (p.K(cx - 10 * u), p.K(top + th))],
                    fill=color)
        for i in range(n):
            y0 = top + th + (3 + 8 * i) * u
            p.d.rounded_rectangle([p.K(cx - 10 * u), p.K(y0), p.K(cx + 10 * u), p.K(y0 + 5 * u)],
                                  radius=p.K(0.6), fill=color)
    elif rule == "sinner":                                  # the game's vault: rounded square with a ring
        u = 16.0 / 36.0
        p.d.rounded_rectangle([p.K(cx - 10 * u), p.K(cy - 12 * u), p.K(cx + 10 * u), p.K(cy + 12 * u)],
                              radius=p.K(4 * u), fill=color)
        p.d.ellipse([p.K(cx - 6 * u), p.K(cy - 6 * u), p.K(cx + 6 * u), p.K(cy + 6 * u)], fill=(14, 17, 11, 255))
        p.d.ellipse([p.K(cx - 3 * u), p.K(cy - 3 * u), p.K(cx + 3 * u), p.K(cy + 3 * u)], fill=color)
    elif rule in ("boxes",):                                # crate
        p.rect(cx - 5.5, cy - 5.5, cx + 5.5, cy + 5.5, 1.5, outline=color, width=w)
        p.line([(cx - 5.5, cy - 1), (cx + 5.5, cy - 1)], color, w)
    elif rule in ("buff2", "buff3"):                        # book
        p.rect(cx - 5, cy - 6, cx + 5, cy + 6, 1.5, outline=color, width=w)
        p.line([(cx - 2, cy - 6), (cx - 2, cy + 6)], color, w)
    else:
        p.d.ellipse([p.K(cx - 4), p.K(cy - 4), p.K(cx + 4), p.K(cy + 4)], outline=color, width=p.K(w))


STATE = {  # level -> (icon, label, time, row tint)
    "normal": ("muted", "text", "text", None),
    "warn": ("accent", "text", "accent", "tint_accent"),
    "now": ("now", "text", "now", None),
    "dim": ("faint", "muted", "muted", None),
}
SOURCE = {"locked": ("HUD", "now"), "paused": ("Paused", "accent"), "searching": ("Searching", "accent"),
          "lost": ("No clock", "faint"), "manual": ("Manual", "muted"), "unsupported": ("Off", "faint")}


def C(key, a=255):
    v = CARD[key]
    return v if len(v) == 4 else v + (a,)


def deco_label(p, x, y, text, W, right_reserve=0):
    """Section label in Reaver caps followed by a hairline that ends in a small diamond."""
    w = p.spaced(x, y, text, "label", C("muted", 220), tracking=0.16)
    lx0, lx1, ly = x + w + 8, W - CARD["pad"] - right_reserve - 6, y + 6.5
    if lx1 - lx0 > 20:
        p.line([(lx0, ly), (lx1 - 6, ly)], C("divider"), 1)
        d = 2.6
        p.d.polygon([(p.K(lx1 - 3), p.K(ly - d)), (p.K(lx1 - 3 + d), p.K(ly)), (p.K(lx1 - 3), p.K(ly + d)),
                     (p.K(lx1 - 3 - d), p.K(ly))], outline=C("faint"))


# ------------------------------------------------------------------ layout
def render(v, ctx, s=1.0, flash=None):
    """v: app.View; ctx: dict(gd, lane, my_camps, map_rotate) for the map. Returns RGBA image
    (includes a transparent shadow margin of CARD['shadow']*s px on every side).
    flash: set of rule ids / labels to render in their 'pulse' state (synced with a sound cue)."""
    flash = set(flash or ())
    W, pad = CARD["width"], CARD["pad"]
    inner = W - 2 * pad
    # attention-filtered card (attention.card_view): exactly ONE amber/green element, v.accent names it
    attn = bool(getattr(v, "card_lines", 0))
    acc = getattr(v, "accent", None)

    def lit_ok(kind, i=None):
        return not attn or acc == ((kind, i) if i is not None else (kind,))
    if attn and getattr(v, "compact", False) and v.clock:
        return render_compact(v, s)
    # pass 1 at generous height, then crop to content
    p = Painter(W, 1400, s)
    y = pad + 2
    # header
    if v.clock:
        p.text(pad, y, v.clock, "clock", C("text"), anchor="lt")
        clock_h = CARD["size"]["clock"] * 0.82
    else:
        clock_h = p.wrap(pad, y + 4, v.header, "small", C("text"), inner - 90, 17)
    label, col = SOURCE.get(v.source, (v.source.title() or "Manual", "muted"))
    lw = p.width(label, "tiny")
    pill_w, pill_h = lw + 26, 22
    px0, py0 = W - pad - pill_w, y + max(0, clock_h - pill_h) / 2 + 1
    p.rect(px0, py0, px0 + pill_w, py0 + pill_h, 11, fill=C("chip"))
    p.dot(px0 + 11, py0 + pill_h / 2, 3.2, C(col))
    p.text(px0 + 19, py0 + pill_h / 2, label, "tiny", C("muted"), anchor="lm")
    y += max(clock_h, pill_h) + 12
    p.line([(pad, y), (W - pad, y)], C("divider"), 1)
    y += 10
    mv = getattr(v, "move", "")
    if mv:                      # the strategist's single next move: guidance (brand green), not an alarm
        d = 4.0
        cyd = y + 9
        mcol = C("brand") if lit_ok("move") else C("text")
        p.d.polygon([(p.K(pad + d), p.K(cyd - d)), (p.K(pad + 2 * d), p.K(cyd)), (p.K(pad + d), p.K(cyd + d)),
                     (p.K(pad), p.K(cyd))], fill=mcol)
        y += p.wrap(pad + 16, y, mv, "small_b", mcol, inner - 16, 18) + 8
    # problems (fixable only)
    for h in [h for h in v.health if h and h.strip()]:   # measure, then background, then text
        hh = 14 + 15 * len(p.lines(h, "tiny", inner - 34))
        p.rect(pad, y, W - pad, y + hh, 9, fill=C("tint_problem"))
        p.wrap(pad + 26, y + 7, h, "tiny", C("problem"), inner - 34, 15)
        p.d.ellipse([p.K(pad + 9), p.K(y + hh / 2 - 4), p.K(pad + 17), p.K(y + hh / 2 + 4)],
                    outline=C("problem"), width=p.K(1.6))
        y += hh + 6
    # alerts (budgeted) and quiet confirmations
    kinds = getattr(v, "toast_kinds", None) or ["alert"] * len(v.toast)
    shown = list(enumerate(zip(v.toast, kinds)))[-2:]
    for ti, (t, k) in shown:
        if k == "alert" and not lit_ok("toast", ti):
            k = "info"                                         # an older alert: quiet once something newer holds the accent
        if k == "alert":
            hh = 14 + 18 * len(p.lines(t, "toast", inner - 36))
            if flash:
                p.rect(pad, y, W - pad, y + hh, 10, fill=CARD["accent"] + (92,), outline=C("accent"), width=1.4)
            else:
                p.rect(pad, y, W - pad, y + hh, 10, fill=C("tint_accent"))
            p.wrap(pad + 28, y + 7, t, "toast", C("accent"), inner - 36, 18)
            p.dot(pad + 14, y + hh / 2, 4.2, C("accent"))
            y += hh + 6
        else:
            y += p.wrap(pad, y, t, "tiny", C("muted"), inner, 16) + 4
    # timers
    items = list(v.items)
    groups = [("Objectives", [i for i in items if i.get("pinned")]),
              ("Your timers", [i for i in items if not i.get("pinned")])]
    for title, rows in groups:
        if not rows:
            continue
        y += CARD["section_gap"] - 6
        deco_label(p, pad, y, title.upper(), W)
        y += 18
        rh = CARD["row_h"]
        for it in rows:
            if it.get("compact"):                              # "Next": pinned objectives beyond the horizon, one dim line
                cy = y + rh / 2
                x = pad
                p.text(x, cy, "Next", "tiny", C("faint"), anchor="lm")
                x += p.width("Next", "tiny") + 10
                for rule, label, tm, unv in it["compact"]:
                    icon(p, rule, x + 6, cy, C("faint"))
                    x += 16
                    txt = f"{label}{'?' if unv else ''} {tm}"
                    p.text(x, cy, txt, "tiny", C("muted"), anchor="lm")
                    x += p.width(txt, "tiny") + 12
                y += rh
                continue
            ic, lc, tc, tint = STATE.get(it["level"], STATE["normal"])
            lit = it.get("rule") in flash or it["label"] in flash
            if lit:                                            # pulse: the row the sound is about
                ic, tc = "accent", "accent"
                p.rect(pad - 6, y + 1, W - pad + 6, y + rh - 1, 9, fill=CARD["accent"] + (78,),
                       outline=C("accent"), width=1.2)
            elif tint:
                p.rect(pad - 6, y + 1, W - pad + 6, y + rh - 1, 9, fill=C(tint))
            cy = y + rh / 2
            icon(p, it.get("rule", ""), pad + 8, cy, C(ic))
            p.text(pad + 26, cy, it["label"], "row", C(lc), anchor="lm")
            if it["unverified"]:
                xq = pad + 26 + p.width(it["label"], "row") + 4
                p.text(xq, cy, "?", "tiny", C("faint"), anchor="lm")
            if it["time"]:
                if it.get("until") and "-" in it["time"]:           # window: "11:00-13:00"
                    p.tabular(W - pad, cy, it["time"].replace("-", "\u2013"), "small", C(tc))
                else:
                    p.tabular(W - pad, cy, it["time"], "row_b", C(tc), size_key="row")
            y += rh
    # boxes
    if v.route:
        y += CARD["section_gap"]
        head = v.route[0]
        trip = re.search(r"(\d+) s trip", head)
        deco_label(p, pad, y, "BOXES", W, right_reserve=150 if trip else 0)
        if trip:
            meta = f"{trip.group(1)} s trip \u00b7 after your wave"
            p.text(W - pad, y, meta, "tiny", C("faint"), anchor="ra")
        y += 20
        for line in v.route:
            m = re.match(r"(\d+)\. (.*)", line)
            if m:
                n, body = m.group(1), m.group(2)
                main, meta = (body.split(" (", 1) + [""])[:2]
                meta = meta.rstrip(")")
                first = n == "1"
                cy = y + 11
                if first and lit_ok("route"):
                    p.dot(pad + 9, cy, 9, C("brand"))
                    p.text(pad + 9, cy, n, "tiny", (11, 26, 16, 255), anchor="mm")
                elif first:
                    p.d.ellipse([p.K(pad), p.K(cy - 9), p.K(pad + 18), p.K(cy + 9)], outline=C("text"),
                                width=p.K(1.4))
                    p.text(pad + 9, cy, n, "tiny", C("text"), anchor="mm")
                else:
                    p.d.ellipse([p.K(pad), p.K(cy - 9), p.K(pad + 18), p.K(cy + 9)], outline=C("faint"),
                                width=p.K(1.4))
                    p.text(pad + 9, cy, n, "tiny", C("muted"), anchor="mm")
                p.text(pad + 28, cy, main, "small_b" if first else "small", C("text" if first else "muted"),
                       anchor="lm", size_key="small")
                if meta:
                    p.text(W - pad, cy, meta, "tiny", C("faint"), anchor="rm")
                y += 26
            elif "trip" in line:
                continue
            else:
                y += p.wrap(pad, y + 2, line, "tiny", C("muted"), inner, 16) + 4
    # build (exact spike plan from your souls/items) - guidance, never an alarm colour
    build = getattr(v, "build", None) or []
    nudge = getattr(v, "nudge", "")
    if nudge:                   # outside the shop: one short-lived line, never a section
        y += CARD["section_gap"] - 4
        ncol = C("brand") if lit_ok("nudge") else C("text")
        p.dot(pad + 4, y + 9, 3.2, ncol)
        y += p.wrap(pad + 16, y, nudge, "small_b", ncol, inner - 16, 18) + 4
    nxt = getattr(v, "next_item", "")
    if nxt and not build:       # quiet guidance: muted, never an accent
        y += CARD["section_gap"] - 4
        p.dot(pad + 4, y + 9, 3.2, C("muted"))
        y += p.wrap(pad + 16, y, nxt, "small", C("muted"), inner - 16, 18) + 4
    slist = getattr(v, "shop_list", None) or []
    if slist and getattr(v, "shop_open", False):
        y = draw_shop_list(p, slist, y, W, lit_ok("shop"))
        build = []
    if build:
        y += CARD["section_gap"]
        deco_label(p, pad, y, "SHOP" if getattr(v, "shop_open", False) else "BUILD", W)
        y += 20
        for i, line in enumerate(build):
            m = re.match(r"([1-9]) \u00b7 (.*)", line)
            if m:                                              # legend of the numbered rings drawn in the shop
                cy = y + 10
                p.d.ellipse([p.K(pad), p.K(cy - 9), p.K(pad + 18), p.K(cy + 9)], outline=C("text"), width=p.K(1.4))
                p.text(pad + 9, cy, m.group(1), "tiny", C("text"), anchor="mm")
                y += p.wrap(pad + 28, y + 2, m.group(2), "small_b" if m.group(1) == "1" else "small",
                            C("text" if m.group(1) == "1" else "muted"), inner - 28, 17) + 6
                continue
            y += p.wrap(pad, y, line, "small_b" if i == 0 else "tiny", C("text" if i == 0 else "muted"), inner,
                        17 if i == 0 else 16) + 3
    # matchup
    it = getattr(v, "intel_obj", None)
    if it is not None or v.intel:
        y += CARD["section_gap"]
        deco_label(p, pad, y, "MATCHUP", W)
        y += 20
        if it is None:
            for line in v.intel:
                y += p.wrap(pad, y, line, "tiny", C("muted"), inner, 16) + 2
        else:
            x = pad
            for m in it.matchups:                       # one line: "49% vs Haze   53% vs Seven"
                if m.lane_wr is None:
                    continue
                pct = f"{m.lane_wr * 100:.0f}%"
                pcol = C("text") if attn else C("now" if m.lane_wr >= 0.5 else "accent")
                p.text(x, y + 9, pct, "small_b", pcol, anchor="lm", size_key="small")
                x += p.width(pct, "small_b", "small") + 5
                p.text(x, y + 9, f"vs {m.enemy}", "small", C("text"), anchor="lm")
                x += p.width(f"vs {m.enemy}", "small") + 16
            p.text(W - pad, y + 9, "win rate laning", "tiny", C("faint"), anchor="rm")
            y += 22
            def chips(title, picks, sign_col):
                nonlocal y
                if not picks:
                    return
                x = pad
                for pk in picks[:3]:
                    lbl = pk.name
                    delta = f"{pk.lift * 100:+.1f}"
                    cw = p.width(lbl, "tiny") + p.width(delta, "tiny") + 24
                    if x + cw > W - pad:
                        break                                   # one row of chips, never wrap
                    p.rect(x, y, x + cw, y + 22, 11, fill=C("chip"))
                    p.text(x + 10, y + 11, lbl, "tiny", C("text"), anchor="lm")
                    p.text(x + cw - 10, y + 11, delta, "tiny", C(sign_col), anchor="rm")
                    x += cw + 6
                y += 28
            if it.buy:
                chips("", it.buy, "now")
            elif getattr(it, "scored", False):
                p.text(pad, y + 2, "No item clearly counters this lane \u2014 standard build", "tiny", C("faint"))
                y += 20
            # weaker-here items, enemy spikes and notes live in the control center (card stays glanceable)
    # map
    if v.map and ctx:
        y += CARD["section_gap"]
        mh = CARD["map_h"]
        draw_map(p, v.map, ctx, pad, y, inner, mh)
        y += mh
    y += pad
    return finish(p, W, y, s)


# ------------------------------------------------------------------ shop list
SHOP_ROW = {"h": 34, "single_h": 20, "col_a": 20, "item_px": 24, "hero_px": 22, "text_x": 58}


def _fit(p, t, kind, max_w):
    """t cut with an ellipsis to max_w px."""
    if p.width(t, kind) <= max_w:
        return t
    while t and p.width(t + "\u2026", kind) > max_w:
        t = t[:-1]
    return t.rstrip() + "\u2026"


def _art(p, kind, name, cx, cy, px):
    from . import game_icons
    g = game_icons.art(kind, name, px * p.k) if name else None
    if g is None:
        return False
    p.im.alpha_composite(g, (round(p.K(cx) - g.width / 2), round(p.K(cy) - g.height / 2)))
    return True


def _num(p, cx, cy, n, filled=False, r=9.0):
    if filled:
        p.dot(cx, cy, r, C("brand"))
        p.text(cx, cy, str(n), "tiny", (11, 26, 16, 255), anchor="mm")
    else:
        p.d.ellipse([p.K(cx - r), p.K(cy - r), p.K(cx + r), p.K(cy + r)], outline=C("muted"), width=p.K(1.3))
        p.text(cx, cy, str(n), "tiny", C("text"), anchor="mm")


def draw_shop_list(p, rows, y, W, lit_top=True):
    """The SHOP list (shop_list.build rows): section labels, then one row per item - column A = the enemy
    hero's game icon (vs heroes / builds) or the buy number, the item's own shop art, name, price, and one
    short reason with its basis. Neutral colours; only the top pick may use the brand colour (one accent).
    Returns the new y."""
    from .shop_list import SECTION_LABELS
    pad, R = CARD["pad"], SHOP_ROW
    tx = pad + R["text_x"]
    section = None
    for r in rows:
        sec = r.get("section")
        if sec != section:
            section = sec
            y += CARD["section_gap"] - (2 if sec != "ability" else 6)
            if sec in SECTION_LABELS:
                deco_label(p, pad, y, SECTION_LABELS[sec], W)
                y += 19
        if r["kind"] in ("ability", "avoid"):
            p.text(pad, y + R["single_h"] / 2, _fit(p, r["reason"], "tiny", W - 2 * pad), "tiny",
                   C("muted" if r["kind"] == "ability" else "faint"), anchor="lm")
            y += R["single_h"]
            continue
        cy1, cy2, cyi = y + 9, y + 25, y + R["h"] / 2 - 0.5
        top = bool(r.get("top"))
        # column A: whose answer it is (enemy hero art) or the buy order
        if sec in ("heroes", "builds") and r.get("hero"):
            _art(p, "hero", r["hero"], pad + R["col_a"] / 2, cyi, R["hero_px"])
        elif sec == "buys" and r.get("n"):
            _num(p, pad + R["col_a"] / 2, cyi, r["n"], filled=top and lit_top)
        # the item's own shop art (fallback: a faint card outline)
        icx = pad + R["col_a"] + 6 + R["item_px"] / 2
        if not _art(p, "item", r["item"], icx, cyi, R["item_px"]):
            h = R["item_px"] / 2
            p.rect(icx - h, cyi - h, icx + h, cyi + h, 4, outline=C("faint"), width=1.2)
        # line 1: name ... [n] price
        right = W - pad
        price = f"{r['price']:,}" if isinstance(r.get("price"), int) else ""
        pw = p.width(price, "small") if price else 0
        if price:
            p.tabular(right, cy1, price, "small", C("muted"))
        nx = right - pw - (8 if price else 0)
        if sec != "buys" and r.get("n"):                     # already in your buy order: its number
            _num(p, nx - 7, cy1, r["n"], filled=top and lit_top, r=7.0)
            nx -= 20
        name_col = C("brand") if (top and lit_top) else C("text") if r["kind"] != "next" else C("muted")
        p.text(tx, cy1, _fit(p, r["item"], "small_b", nx - tx - 4), "small_b" if r["kind"] != "next" else "small",
               name_col, anchor="lm", size_key="small")
        # line 2: reason ............ basis / to go
        if r["kind"] == "next":
            reason = "next" + (f" \u00b7 {r['to_go']:,} to go" if r.get("to_go") else "")
            basis = ""
        else:
            reason = r.get("reason") or ""
            if sec == "heroes" and r.get("hero"):
                reason = f"{r['hero']} \u00b7 {reason}" if reason else r["hero"]
            basis = f"{r['to_go']:,} to go" if r.get("to_go") else (r.get("basis") or "")
        bw = p.width(basis, "tiny") if basis else 0
        if basis and reason and p.width(reason, "tiny") > right - tx - bw - 8:
            basis, bw = "", 0                                # the reason wins the room; the basis is secondary
        if basis:
            p.text(right, cy2, basis, "tiny", C("faint"), anchor="rm")
        if reason:
            p.text(tx, cy2, _fit(p, reason, "tiny", right - tx - bw - (8 if basis else 0)), "tiny", C("muted"),
                   anchor="lm")
        y += R["h"]
    return y


def render_compact(v, s=1.0):
    """Nothing actionable: just the clock and its source dot, small (OCR-health confirmation)."""
    pad = 10
    label, col = SOURCE.get(v.source, (v.source.title() or "Manual", "muted"))
    probe = Painter(10, 10, s)
    cw = probe.width(v.clock, "clock", "clock_compact")
    W = round(pad + cw + 14 + 8 + pad)
    H = round(CARD["size"]["clock_compact"] * 0.82 + 2 * pad + 2)
    p = Painter(W, H, s)
    p.text(pad, pad + 1, v.clock, "clock", C("text"), anchor="lt", size_key="clock_compact")
    p.dot(W - pad - 4, H / 2, 3.2, C(col))
    return finish(p, W, H, s)


def finish(p, W, H, s):
    """Crop, downsample, put on a rounded translucent card with a soft shadow."""
    k = p.k
    content = p.im.crop((0, 0, round(W * k), round(H * k)))
    sh = CARD["shadow"]
    out_w, out_h = round((W + 2 * sh) * s), round((H + 2 * sh) * s)
    card = Image.new("RGBA", (round(W * k), round(H * k)), (0, 0, 0, 0))
    cd = ImageDraw.Draw(card)
    cd.rounded_rectangle([0, 0, card.width - 1, card.height - 1], radius=round(CARD["radius"] * k), fill=CARD["bg"],
                         outline=CARD["border"], width=max(1, round(k)))
    card.alpha_composite(content)
    mask = Image.new("L", card.size, 0)
    ImageDraw.Draw(mask).rounded_rectangle([0, 0, card.width - 1, card.height - 1], radius=round(CARD["radius"] * k),
                                           fill=255)
    card.putalpha(Image.composite(card.getchannel("A"), Image.new("L", card.size, 0), mask))
    card = card.resize((round(W * s), round(H * s)), Image.LANCZOS)
    out = Image.new("RGBA", (out_w, out_h), (0, 0, 0, 0))
    shadow = Image.new("RGBA", (out_w, out_h), (0, 0, 0, 0))
    ImageDraw.Draw(shadow).rounded_rectangle([round(sh * s), round((sh + 4) * s), round((sh + W) * s),
                                              round((sh + H + 4) * s)], radius=round(CARD["radius"] * s),
                                             fill=(0, 0, 0, 110))
    out.alpha_composite(shadow.filter(ImageFilter.GaussianBlur(radius=8 * s)))
    out.alpha_composite(card, (round(sh * s), round(sh * s)))
    return out


# --------------------------------------------------------------------- map
MINIMAP = os.path.join(os.path.dirname(__file__), "data", "img", "minimap.png")


@lru_cache(maxsize=8)
def _map_tile(key, w, h, flip, R):
    (ax, ay, team) = key
    x0, y0, x1, y1 = view_box(ax, ay, team, w / h)
    src = Image.open(MINIMAP).getchannel("A")
    Wd = src.size[0]
    box = (int((x0 + R) / (2 * R) * Wd), int((R - y1) / (2 * R) * Wd), int((x1 + R) / (2 * R) * Wd),
           int((R - y0) / (2 * R) * Wd))
    alpha = src.crop(box).resize((w, h), Image.LANCZOS)
    im = Image.new("RGBA", (w, h), CARD["block"])
    im.paste(Image.new("RGBA", (w, h), CARD["street"]), (0, 0), alpha.point(lambda a: 255 if a > 80 else 0))
    if flip:
        im = im.rotate(180)
    return im


def view_box(ax, ay, team, aspect, span=9000.0):
    hx, hy = span / 2, span / 2 / aspect
    cy = ay - 1500 if team == 0 else ay + 1500
    return ax - hx, cy - hy, ax + hx, cy + hy


def draw_map(p, m, ctx, ox, oy, w, h):
    W, H = p.K(w), p.K(h)
    team = m["team"]
    flip = team == 1 and ctx.get("map_rotate", True)
    R = ctx["gd"]["map_radius"]
    ax, ay = m["anchor"][0], m["anchor"][1]
    tile = _map_tile((round(ax), round(ay), team), W, H, flip, R).copy()
    td = ImageDraw.Draw(tile)
    x0, y0, x1, y1 = view_box(ax, ay, team, w / h)

    def xy(pt):
        x, y = (pt[0] - x0) / (x1 - x0) * W, (y1 - pt[1]) / (y1 - y0) * H
        return (W - x, H - y) if flip else (x, y)
    k = p.k
    lane = ctx["gd"].get("lane_paths", {}).get(ctx.get("lane", ""), [])
    if len(lane) > 1:
        td.line([xy(q) for q in lane], fill=CARD["muted"] + (150,), width=max(1, round(1.5 * k)))
    for camp in ctx.get("camps", []):
        x, y = xy((camp["x"], camp["y"]))
        r = 3 * k
        td.rounded_rectangle([x - r, y - r, x + r, y + r], radius=k, outline=CARD["faint"] + (255,), width=max(1, round(k)))
    for q in m["taken"]:
        x, y = xy(q)
        td.ellipse([x - 2 * k, y - 2 * k, x + 2 * k, y + 2 * k], fill=CARD["faint"] + (255,))
    pts = [xy(m["anchor"])] + [xy(q) for q in m["trip"]] + [xy(m["anchor"])]
    if len(pts) > 2:
        td.line(pts, fill=CARD["brand"] + (220,), width=max(1, round(2 * k)), joint="curve")
    f = font("tiny", round(10 * k))
    for i, q in enumerate(m["trip"], 1):
        x, y = xy(q)
        r = (7 if i == 1 else 6) * k
        if i == 1:
            td.ellipse([x - r, y - r, x + r, y + r], fill=CARD["brand"] + (255,))
            td.text((x, y), str(i), font=f, fill=(11, 26, 16, 255), anchor="mm")
        else:
            td.ellipse([x - r, y - r, x + r, y + r], fill=(14, 17, 11, 255), outline=CARD["brand"] + (255,),
                       width=max(1, round(1.4 * k)))
            td.text((x, y), str(i), font=f, fill=CARD["text"] + (255,), anchor="mm")
    x, y = xy(m["anchor"])
    r = 5 * k
    td.ellipse([x - r, y - r, x + r, y + r], outline=CARD["text"] + (255,), width=max(1, round(2 * k)))
    mask = Image.new("L", tile.size, 0)
    ImageDraw.Draw(mask).rounded_rectangle([0, 0, W - 1, H - 1], radius=round(10 * k), fill=255)
    p.im.paste(tile, (p.K(ox), p.K(oy)), mask)
