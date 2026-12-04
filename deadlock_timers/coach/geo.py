"""Static map lookups for the coach, built once per Recorder from gamedata (pure, no I/O)."""
import math


def seg_dist(p, a, b):
    ax, ay = a[0], a[1]
    dx, dy = b[0] - ax, b[1] - ay
    L = dx * dx + dy * dy
    t = 0.0 if L == 0 else max(0.0, min(1.0, ((p[0] - ax) * dx + (p[1] - ay) * dy) / L))
    return math.hypot(p[0] - ax - t * dx, p[1] - ay - t * dy)


def dist_to_path(p, path):
    if not path:
        return math.inf
    if len(path) == 1:
        return math.hypot(p[0] - path[0][0], p[1] - path[0][1])
    return min(seg_dist(p, path[i], path[i + 1]) for i in range(len(path) - 1))


def depth(y, team):
    """Distance into your own half (routes.depth): team 0 = Hidden King (y<0 side)."""
    return -y if team == 0 else y


CAMP_KIND = {"small": "weak", "medium": "medium", "large": "strong", "sinner": "vault"}
UNIT_KEY = {"small": "small", "medium": "medium", "large": "large", "sinner": "sinner"}


class Geo:
    def __init__(self, gamedata, pol):
        gd = gamedata or {}
        self.pol = pol
        self.lane_paths = {k: [(p[0], p[1]) for p in v] for k, v in (gd.get("lane_paths") or {}).items()}
        self.camps = {c.get("name"): c for c in gd.get("camps") or [] if c.get("name")}
        self.powerups = [(p["x"], p["y"]) for p in gd.get("powerups") or []]
        self.timers = gd.get("timers") or {}
        # urn spawn points split by side: York's river crossing is at x<0, Greenwich's at x>0
        self.urn_points = {}
        river = {k: min(v, key=lambda p: abs(p[1]))[0] for k, v in self.lane_paths.items() if v}
        for lane, rx in river.items():
            if lane == "Broadway":
                continue
            pts = [(u["x"], u["y"]) for u in gd.get("urn_spawns") or [] if (u["x"] < 0) == (rx < 0)]
            if pts:
                self.urn_points[lane] = pts
        self.items = {}
        for it in gd.get("items") or []:
            self.items[str(it.get("name", "")).lower()] = it
            self.items[str(it.get("id"))] = it
        bf_items = ((gd.get("build_facts") or {}).get("items")) or {}
        self.components = {}
        for it in bf_items.values():
            comps = [bf_items.get(str(c), {}).get("name") for c in it.get("components") or []]
            self.components[str(it.get("name", "")).lower()] = {c.lower() for c in comps if c}

    def walk_s(self, a, b):
        g = self.pol["geometry"]
        return math.hypot(a[0] - b[0], a[1] - b[1]) * g["walk_detour"] / g["speed_ups"]

    def item(self, ref):
        return self.items.get(str(ref).strip().lower())

    def invested(self, items):
        """-> ({cat: souls}, unknown names). Sum of held item costs per category (exact game data)."""
        inv = {"weapon": 0, "vitality": 0, "spirit": 0}
        unknown = []
        for n in items:
            it = self.item(n)
            if it is None or it.get("slot") not in inv:
                unknown.append(str(n))
                continue
            inv[it["slot"]] += int(it.get("cost") or 0)
        return inv, unknown

    def lane_state(self, pos, lane, team):
        """'lane' | 'away' | 'base' | None (unknown). Corridor around your assigned lane path."""
        if pos is None:
            return None
        g = self.pol["geometry"]
        if team in (0, 1) and depth(pos[1], team) > g["own_half_max_depth"]:
            return "base"
        path = self.lane_paths.get(lane)
        if path is None:
            return None
        if dist_to_path(pos, path) > g["corridor_w"]:
            return "away"
        if team in (0, 1) and depth(pos[1], team) < g["own_half_min_depth"]:
            return "away"
        return "lane"

    def camp_value(self, rule_id, minute):
        v = self.pol["value"]
        unit = v["neutral_unit_souls"].get(UNIT_KEY.get(rule_id, ""), 0)
        n = 1 if rule_id == "sinner" else v["camp_units"]
        return unit * n * (1 + v["neutral_growth_per_min"] * max(0.0, minute))

    def camp_respawn(self, rule_id):
        t = self.timers.get(CAMP_KIND.get(rule_id, ""), {})
        return t.get("respawn")
