"""Walkability grid from the official minimap + bounded Dijkstra distances.

The minimap PNG (from the game files) is a black alpha mask: streets/plazas are
semi-opaque, buildings and off-map are transparent. Off-map = transparent area
connected to the image border; enclosed transparent areas are buildings
(rooftops are reachable by climbing, so they cost extra instead of blocking).

Stdlib only (incl. a minimal PNG decoder) so it runs under any Python.
"""
import heapq
import json
import math
import struct
import zlib
from collections import deque
from pathlib import Path

IMG = Path(__file__).resolve().parent / "data" / "img" / "minimap.png"
CACHE = Path(__file__).resolve().parent / "data" / "navgrid.json"

NAV_POLICY = {
    "version": "2026-11-28a",
    "cells": 256,            # grid resolution (minimap 1024px -> 4px cells, ~84 world units)
    "walk_alpha": 80,        # mean alpha above this = walkable street
    "building_cost": 3.0,    # moving through a building cell (climb/go around) costs 3x
}

OUT, WALK, BUILDING = 0, 1, 2


def _png_alpha(path):
    """Decode an 8-bit RGBA, non-interlaced PNG; return (w, h, alpha rows)."""
    data = Path(path).read_bytes()
    assert data[:8] == b"\x89PNG\r\n\x1a\n", "not a PNG"
    pos, idat, w = 8, b"", None
    while pos < len(data):
        (ln,), typ = struct.unpack(">I", data[pos:pos + 4]), data[pos + 4:pos + 8]
        body = data[pos + 8:pos + 8 + ln]
        if typ == b"IHDR":
            w, h, depth, ctype, _, _, interlace = struct.unpack(">IIBBBBB", body)
            if (depth, ctype, interlace) != (8, 6, 0):
                raise ValueError(f"unsupported PNG format depth={depth} ctype={ctype} il={interlace}")
        elif typ == b"IDAT":
            idat += body
        pos += 12 + ln
    raw, bpp, stride = zlib.decompress(idat), 4, w * 4
    prev, rows, i = bytearray(stride), [], 0
    for _ in range(h):
        f, line = raw[i], bytearray(raw[i + 1:i + 1 + stride])
        i += 1 + stride
        for x in range(stride):
            a = line[x - bpp] if x >= bpp else 0
            b = prev[x]
            c = prev[x - bpp] if x >= bpp else 0
            if f == 1:
                line[x] = (line[x] + a) & 255
            elif f == 2:
                line[x] = (line[x] + b) & 255
            elif f == 3:
                line[x] = (line[x] + (a + b) // 2) & 255
            elif f == 4:
                p = a + b - c
                pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
                line[x] = (line[x] + (a if pa <= pb and pa <= pc else b if pb <= pc else c)) & 255
        rows.append(bytes(line[3::4]))
        prev = line
    return w, h, rows


def build_grid(img=IMG, pol=NAV_POLICY):
    w, h, alpha = _png_alpha(img)
    n = pol["cells"]
    sx, sy = w // n, h // n
    walk = [[False] * n for _ in range(n)]
    for gy in range(n):
        for gx in range(n):
            tot = 0
            for yy in range(gy * sy, gy * sy + sy):
                row = alpha[yy]
                tot += sum(row[gx * sx: gx * sx + sx])
            walk[gy][gx] = tot / (sx * sy) > pol["walk_alpha"]
    grid = [[BUILDING if not walk[y][x] else WALK for x in range(n)] for y in range(n)]
    dq = deque((x, y) for x in range(n) for y in (0, n - 1)) + deque((x, y) for y in range(n) for x in (0, n - 1))
    while dq:  # flood-fill non-walkable from the border = off-map
        x, y = dq.popleft()
        if 0 <= x < n and 0 <= y < n and grid[y][x] == BUILDING:
            grid[y][x] = OUT
            dq.extend(((x + 1, y), (x - 1, y), (x, y + 1), (x, y - 1)))
    return {"version": pol["version"], "cells": n, "rows": ["".join(map(str, r)) for r in grid]}


def load_grid(rebuild=False):
    if CACHE.exists() and not rebuild:
        g = json.loads(CACHE.read_text())
        if g.get("version") == NAV_POLICY["version"]:
            return NavGrid(g)
    g = build_grid()
    CACHE.write_text(json.dumps(g))
    return NavGrid(g)


class NavGrid:
    def __init__(self, g, radius=10752.0, pol=NAV_POLICY):
        self.n = g["cells"]
        self.cell = [[int(c) for c in r] for r in g["rows"]]
        self.R = radius
        self.unit = 2 * radius / self.n          # world units per cell
        self.pol = pol

    def to_cell(self, x, y):
        gx = int((x + self.R) / (2 * self.R) * self.n)
        gy = int((self.R - y) / (2 * self.R) * self.n)
        return min(self.n - 1, max(0, gx)), min(self.n - 1, max(0, gy))

    def snap(self, c):
        """Nearest non-OUT cell (entities sometimes sit on a wall edge)."""
        if self.cell[c[1]][c[0]] != OUT:
            return c
        for r in range(1, 6):
            for dx in range(-r, r + 1):
                for dy in range(-r, r + 1):
                    x, y = c[0] + dx, c[1] + dy
                    if 0 <= x < self.n and 0 <= y < self.n and self.cell[y][x] != OUT:
                        return (x, y)
        return c

    def to_world(self, c):
        """Cell centre -> world (x, y)."""
        return ((c[0] + 0.5) / self.n * 2 * self.R - self.R, self.R - (c[1] + 0.5) / self.n * 2 * self.R)

    def kind_at(self, x, y):
        gx, gy = self.to_cell(x, y)
        return self.cell[gy][gx]

    def _cost(self, k):
        return self.pol["building_cost"] if k == BUILDING else 1.0

    def _seg_cost(self, a, b):
        """Cost of walking the straight cell segment a -> b (inf if it touches OUT): samples at
        quarter-cell steps, so a diagonal cannot slip between two OUT cells."""
        dx, dy = b[0] - a[0], b[1] - a[1]
        L = math.hypot(dx, dy)
        n = max(1, int(L * 4))
        tot = 0.0
        for i in range(n):
            t = (i + 0.5) / n
            k = self.cell[int(a[1] + 0.5 + t * dy)][int(a[0] + 0.5 + t * dx)]
            if k == OUT:
                return math.inf
            tot += self._cost(k)
        return tot * L / n

    def path_cells(self, a_xy, b_xy, max_expand=60000):
        """A* over the same 8-connected costs as distances() -> list of cells a..b (None if unreachable)."""
        src, dst = self.snap(self.to_cell(*a_xy)), self.snap(self.to_cell(*b_xy))
        if src == dst:
            return [src]
        def h(c):                                      # octile, admissible (min cell cost is 1)
            ddx, ddy = abs(c[0] - dst[0]), abs(c[1] - dst[1])
            return max(ddx, ddy) + 0.4142 * min(ddx, ddy)
        g = {src: 0.0}
        came = {}
        pq = [(h(src), 0.0, src)]
        seen = 0
        while pq:
            _, d, c = heapq.heappop(pq)
            if c == dst:
                out = [c]
                while c in came:
                    c = came[c]
                    out.append(c)
                return out[::-1]
            if d > g.get(c, math.inf):
                continue
            seen += 1
            if seen > max_expand:
                return None
            x, y = c
            for dx, dy, step in ((1, 0, 1), (-1, 0, 1), (0, 1, 1), (0, -1, 1),
                                 (1, 1, 1.4142), (1, -1, 1.4142), (-1, 1, 1.4142), (-1, -1, 1.4142)):
                nx, ny = x + dx, y + dy
                if not (0 <= nx < self.n and 0 <= ny < self.n):
                    continue
                k = self.cell[ny][nx]
                if k == OUT:
                    continue
                if dx and dy and (self.cell[y][nx] == OUT or self.cell[ny][x] == OUT):
                    continue                           # no corner cutting through an off-map wall
                nd = d + step * self._cost(k)
                if nd < g.get((nx, ny), math.inf):
                    g[(nx, ny)] = nd
                    came[(nx, ny)] = c
                    heapq.heappush(pq, (nd + h((nx, ny)), nd, (nx, ny)))
        return None

    def smooth(self, cells, slack=1.02):
        """String-pull: drop a waypoint when the straight segment that skips it costs no more
        than the sub-path it replaces (never through OUT, never across more building)."""
        if len(cells) <= 2:
            return list(cells)
        pre = [0.0]
        for a, b in zip(cells, cells[1:]):
            pre.append(pre[-1] + math.hypot(b[0] - a[0], b[1] - a[1]) * self._cost(self.cell[b[1]][b[0]]))
        out, i = [cells[0]], 0
        while i < len(cells) - 1:
            j = len(cells) - 1
            while j > i + 1 and self._seg_cost(cells[i], cells[j]) > (pre[j] - pre[i]) * slack + 1e-9:
                j -= 1
            out.append(cells[j])
            i = j
        return out

    def path(self, a_xy, b_xy):
        """Walking polyline a -> b in world (x, y): exact endpoints, smoothed cell centres between.
        Falls back to the straight segment when unreachable (logged by the caller as data)."""
        cells = self.path_cells(a_xy, b_xy)
        if cells is None:
            return None
        mid = [self.to_world(c) for c in self.smooth(cells)[1:-1]]
        return [tuple(a_xy[:2])] + mid + [tuple(b_xy[:2])]

    def field(self, src_xy):
        """Walking distance (world units) from src to EVERY reachable cell: {(cx, cy): units}. ~80 ms; the
        relevance model computes one per objective site off the UI thread and then only looks cells up."""
        src = self.snap(self.to_cell(*src_xy))
        bc = self.pol["building_cost"]
        dist = {src: 0.0}
        pq = [(0.0, src)]
        while pq:
            d, (x, y) = heapq.heappop(pq)
            if d > dist.get((x, y), math.inf):
                continue
            for dx, dy, step in ((1, 0, 1), (-1, 0, 1), (0, 1, 1), (0, -1, 1),
                                 (1, 1, 1.4142), (1, -1, 1.4142), (-1, 1, 1.4142), (-1, -1, 1.4142)):
                nx, ny = x + dx, y + dy
                if not (0 <= nx < self.n and 0 <= ny < self.n):
                    continue
                k = self.cell[ny][nx]
                if k == OUT:
                    continue
                nd = d + step * (bc if k == BUILDING else 1.0)
                if nd < dist.get((nx, ny), math.inf):
                    dist[(nx, ny)] = nd
                    heapq.heappush(pq, (nd, (nx, ny)))
        return {c: d * self.unit for c, d in dist.items()}

    def distances(self, src_xy, targets_xy, limit):
        """Walking distance (world units) from src to each target; inf beyond limit."""
        src = self.snap(self.to_cell(*src_xy))
        want = {}
        for i, t in enumerate(targets_xy):
            want.setdefault(self.snap(self.to_cell(*t)), []).append(i)
        out = [math.inf] * len(targets_xy)
        lim = limit / self.unit
        bc = self.pol["building_cost"]
        dist = {src: 0.0}
        pq = [(0.0, src)]
        left = len(want)
        while pq and left:
            d, (x, y) = heapq.heappop(pq)
            if d > dist.get((x, y), math.inf):
                continue
            if d > lim:
                break
            if (x, y) in want:
                for i in want.pop((x, y)):
                    out[i] = d * self.unit
                left -= 1
            for dx, dy, step in ((1, 0, 1), (-1, 0, 1), (0, 1, 1), (0, -1, 1),
                                 (1, 1, 1.4142), (1, -1, 1.4142), (-1, 1, 1.4142), (-1, -1, 1.4142)):
                nx, ny = x + dx, y + dy
                if not (0 <= nx < self.n and 0 <= ny < self.n):
                    continue
                k = self.cell[ny][nx]
                if k == OUT:
                    continue
                nd = d + step * (bc if k == BUILDING else 1.0)
                if nd < dist.get((nx, ny), math.inf):
                    dist[(nx, ny)] = nd
                    heapq.heappush(pq, (nd, (nx, ny)))
        return out
