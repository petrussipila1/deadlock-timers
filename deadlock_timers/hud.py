"""Canvas renderer for the overlay. Design system: DESIGN.md (tokens mirrored in HUD_TOKENS).

One tk.Canvas draws everything so alignment is exact: fixed-width digit cells
(countdowns never wobble), drawn status dots (no glyph icons), spacing-based
grouping, and the route map in the same coordinate system.
"""
import tkinter as tk
import tkinter.font as tkfont
from pathlib import Path

HUD_TOKENS = {
    "version": "2026-11-28a",
    "font": "Bahnschrift", "font_fallback": "Segoe UI",
    "px": {"health": 12, "small": 13, "row": 15, "toast": 15, "clock": 24},
    "panel": "#0F1217", "text": "#ECE6DC", "muted": "#9AA3AD", "faint": "#4A515B",
    "accent": "#F2B544", "now": "#7BD88F", "problem": "#FF8A65",
    "street": (70, 76, 88), "block": (22, 25, 30), "lane": "#5B7BA8",
    "width": 300, "pad": 14, "row_h": 22, "gap": 12, "map_px": 180,
}
MINIMAP = Path(__file__).resolve().parent / "data" / "img" / "minimap.png"
SOURCE_LABEL = {"locked": ("HUD", "now"), "paused": ("paused", "accent"), "searching": ("searching", "accent"),
                "lost": ("HUD lost", "accent"), "manual": ("manual", "faint"),
                "unsupported": ("off", "faint")}
LEVEL = {"normal": ("faint", "text", "text"), "warn": ("accent", "text", "accent"),
         "now": ("now", "text", "now"), "dim": ("faint", "muted", "muted")}   # dot, label, time


class Hud:
    def __init__(self, root, cfg, log, tokens=HUD_TOKENS):
        self.root, self.cfg, self.log, self.t = root, cfg, log, tokens
        self.s = max(0.75, root.winfo_screenheight() / 1080.0)        # physical px (DPI-aware process)
        fam = tokens["font"] if tokens["font"] in tkfont.families(root) else tokens["font_fallback"]
        px = lambda k: -round(tokens["px"][k] * self.s)                 # noqa: E731
        self.f = {"health": tkfont.Font(root, family=fam, size=px("health")),
                  "small": tkfont.Font(root, family=fam, size=px("small")),
                  "row": tkfont.Font(root, family=fam, size=px("row")),
                  "toast": tkfont.Font(root, family=fam, size=px("toast"), weight="bold"),
                  "clock": tkfont.Font(root, family=fam, size=px("clock"), weight="bold")}
        self.cell = {k: max(f.measure(d) for d in "0123456789") for k, f in self.f.items()}
        self.W = round(tokens["width"] * self.s)
        self.pad = round(tokens["pad"] * self.s)
        self.c = tk.Canvas(root, width=self.W, height=10, bg=tokens["panel"], highlightthickness=0, bd=0)
        self.c.pack()
        self._map_img, self._map_key = None, None
        self._last_sig = None

    def col(self, name):
        return self.t[name]

    # ---------------------------------------------------------------- text
    def tabular(self, x_right, y, text, font_key, fill, anchor_y="n"):
        """Right-aligned text whose digits sit in fixed-width cells."""
        f, cell = self.f[font_key], self.cell[font_key]
        x = x_right
        for ch in reversed(text):
            w = cell if ch.isdigit() else f.measure(ch)
            self.c.create_text(x - w / 2, y, text=ch, font=f, fill=fill, anchor="n" if anchor_y == "n" else "center")
            x -= w
        return x_right - x

    def para(self, x, y, text, font_key, fill, width=None):
        """Wrapped text; returns its height."""
        item = self.c.create_text(x, y, text=text, font=self.f[font_key], fill=fill, anchor="nw",
                                  width=width or (self.W - x - self.pad))
        b = self.c.bbox(item)
        return (b[3] - b[1]) if b else 0

    def dot(self, cx, cy, r, color):
        self.c.create_oval(cx - r, cy - r, cx + r, cy + r, fill=color, outline="")

    # ---------------------------------------------------------------- frame
    def render(self, v, app):
        """Draw a View. Skips redraw when nothing visible changed. Returns canvas height."""
        sig = (v.clock, v.source, tuple(v.health), tuple(v.toast), tuple(tuple(sorted(i.items())) for i in v.items),
               tuple(v.route), tuple(v.intel), repr(v.map), v.header)
        if sig == self._last_sig:
            return None
        self._last_sig = sig
        c, s, pad, W = self.c, self.s, self.pad, self.W
        c.delete("all")
        y = pad
        # 1. clock + source
        if v.clock:
            self.c.create_text(pad, y, text=v.clock, font=self.f["clock"], fill=self.col("text"), anchor="nw")
            label, color = SOURCE_LABEL.get(v.source, (v.source, "faint"))
            fh = self.f["clock"].metrics("linespace")
            lw = self.f["small"].measure(label)
            c.create_text(W - pad, y + fh / 2, text=label, font=self.f["small"], fill=self.col("muted"), anchor="e")
            self.dot(W - pad - lw - 8 * s, y + fh / 2, 3.5 * s, self.col(color))
            y += fh + 2 * s
        else:
            y += self.para(pad, y, v.header, "small", self.col("text")) + 6 * s
        # 2. problems (fixable only)
        for h in v.health:
            y += self.para(pad, y, h, "health", self.col("problem")) + 2 * s
        # 3. pop-ups (attention budget: only actionable events + your own presses)
        kinds = getattr(v, "toast_kinds", None) or ["alert"] * len(v.toast)
        for t, k in list(zip(v.toast, kinds))[-2:]:
            if k == "alert":
                y += self.para(pad, y, t, "toast", self.col("accent")) + 2 * s
            else:
                y += self.para(pad, y, t, "small", self.col("muted")) + 2 * s
        # 4-5. timers
        if v.items:
            y += self.t["gap"] * s * 0.6
            rh = self.t["row_h"] * s
            prev_pinned = None
            for it in v.items:
                if prev_pinned and not it.get("pinned", False):
                    y += 6 * s                                        # objectives | your timers
                prev_pinned = it.get("pinned", False)
                d, lc, tc = LEVEL.get(it["level"], LEVEL["normal"])
                cy = y + rh / 2
                self.dot(pad + 4 * s, cy, 3.5 * s, self.col(d))
                lid = c.create_text(pad + 16 * s, cy, text=it["label"], font=self.f["row"],
                                    fill=self.col(lc), anchor="w")
                if it["unverified"]:
                    b = c.bbox(lid)
                    c.create_text(b[2] + 2 * s, cy, text="?", font=self.f["small"], fill=self.col("muted"), anchor="w")
                if it["time"]:
                    self.tabular(W - pad, cy, it["time"], "row", self.col(tc), anchor_y="center")
                y += rh
        # 6. boxes
        if v.route:
            y += self.t["gap"] * s
            for line in v.route:
                head, _, rest = line.partition(". ")
                if head.isdigit():
                    c.create_text(pad + 4 * s, y, text=head, font=self.f["small"],
                                  fill=self.col("accent" if head == "1" else "muted"), anchor="n")
                    y += self.para(pad + 16 * s, y, rest, "small", self.col("text" if head == "1" else "muted"))
                else:
                    y += self.para(pad, y, line, "small", self.col("text"))
                y += 1 * s
        # 7. matchup
        if v.intel:
            y += self.t["gap"] * s
            for line in v.intel:
                strong = line.startswith("BUY")
                y += self.para(pad, y, line, "small", self.col("text" if strong else "muted")) + 1 * s
        # 8. map
        if v.map:
            y += self.t["gap"] * s
            y += self.draw_map(v.map, app, pad, y)
        y += pad
        c.configure(height=round(y))
        return round(y)

    # ------------------------------------------------------------------ map
    def view_box(self, m, span=9000.0):
        half = span / 2
        ax, ay = m["anchor"][0], m["anchor"][1]
        cy = ay - 1500 if m["team"] == 0 else ay + 1500
        return ax - half, cy - half, ax + half, cy + half

    def _flip(self, m):
        return m["team"] == 1 and self.cfg.get("map_rotate_team1", True)

    def _load_map(self, m, size, R):
        try:
            from PIL import Image, ImageTk
            src = Image.open(MINIMAP).convert("RGBA")
            Wd = src.size[0]
            x0, y0, x1, y1 = self.view_box(m)
            box = tuple(int(v) for v in ((x0 + R) / (2 * R) * Wd, (R - y1) / (2 * R) * Wd,
                                         (x1 + R) / (2 * R) * Wd, (R - y0) / (2 * R) * Wd))
            alpha = src.getchannel("A").crop(box).resize((size, size))
            im = Image.new("RGBA", (size, size), self.t["block"] + (255,))
            im.paste(Image.new("RGBA", (size, size), self.t["street"] + (255,)), (0, 0),
                     alpha.point(lambda a: 255 if a > 80 else 0))
            if self._flip(m):
                im = im.rotate(180)          # in-game minimap puts YOUR base at the bottom
            return ImageTk.PhotoImage(im)
        except Exception as e:
            self.log.record("overlay", "minimap_failed", error=repr(e)[:200])
            return None

    def draw_map(self, m, app, ox, oy):
        c, s = self.c, self.s
        size = round(int(self.cfg.get("map_px", self.t["map_px"])) * s)
        R = app.gd["map_radius"]
        key = (m["team"], tuple(round(v) for v in m["anchor"][:2]), size)
        if self._map_key != key:
            self._map_img, self._map_key = self._load_map(m, size, R), key
        if self._map_img:
            c.create_image(ox, oy, image=self._map_img, anchor="nw")
        x0, y0, x1, y1 = self.view_box(m)
        flip = self._flip(m)

        def xy(p):
            x, y = (p[0] - x0) / (x1 - x0) * size, (y1 - p[1]) / (y1 - y0) * size
            if flip:
                x, y = size - x, size - y
            return ox + x, oy + y
        lane = app.gd.get("lane_paths", {}).get(app.setup.lane if app.setup else "", [])
        box = (ox, oy, ox + size, oy + size)
        for a, b in zip(lane, lane[1:]):
            seg = clip_segment(xy(a), xy(b), box)
            if seg:
                c.create_line(*seg[0], *seg[1], fill=self.col("lane"), width=max(1, round(2 * s)), dash=(4, 3))
        for camp in [cp for cs in app.my_camps.values() for cp in cs]:
            x, y = xy((camp["x"], camp["y"]))
            r = 3 * s
            c.create_rectangle(x - r, y - r, x + r, y + r, outline=self.col("faint"))
        for p in m["taken"]:
            x, y = xy(p)
            self.dot(x, y, 2 * s, self.col("faint"))
        pts = [xy(m["anchor"])] + [xy(p) for p in m["trip"]] + [xy(m["anchor"])]
        if len(pts) > 2:
            c.create_line(*[v for pt in pts for v in pt], fill=self.col("accent"), width=max(1, round(2 * s)))
        for i, p in enumerate(m["trip"], 1):
            x, y = xy(p)
            self.dot(x, y, (6 if i == 1 else 4.5) * s, self.col("accent" if i == 1 else "panel"))
            c.create_text(x, y, text=str(i), font=self.f["health"],
                          fill=self.col("panel" if i == 1 else "text"))
        ax, ay = xy(m["anchor"])
        c.create_oval(ax - 4 * s, ay - 4 * s, ax + 4 * s, ay + 4 * s, outline=self.col("text"), width=max(1, round(2 * s)))
        return size


def clip_segment(p, q, box):
    """Liang-Barsky: the part of segment p-q inside box (x0, y0, x1, y1), or None."""
    x0, y0, x1, y1 = box
    dx, dy = q[0] - p[0], q[1] - p[1]
    t0, t1 = 0.0, 1.0
    for pk, qk in ((-dx, p[0] - x0), (dx, x1 - p[0]), (-dy, p[1] - y0), (dy, y1 - p[1])):
        if pk == 0:
            if qk < 0:
                return None
            continue
        r = qk / pk
        if pk < 0:
            t0 = max(t0, r)
        else:
            t1 = min(t1, r)
        if t0 > t1:
            return None
    return (p[0] + t0 * dx, p[1] + t0 * dy), (p[0] + t1 * dx, p[1] + t1 * dy)
