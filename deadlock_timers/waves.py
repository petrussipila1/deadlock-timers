"""Per-lane trooper WAVE TIMING model (pure; no I/O beyond reading the packaged gamedata once).

What other features ask it:

    wave_spawn_times(t0, t1)                      -> [(wave index, spawn clock s)]
    arrival_time(lane, team, k, dist=|point=)     -> Arrival (when wave k of `team` is at that spot)
    meeting(lane, k)                              -> Meet    (where/when the two k-waves meet, unpushed)
    next_wave_in_lane(lane, t)                    -> Meet    (the next meet at or after t)
    next_wave_at_tower(lane, team, t)             -> TowerHit (earliest the next ENEMY wave can
                                                     reach `team`'s Guardian if nothing stops it)
    safe_window(lane, team, t, trip_s)            -> SafeWindow (waves a trip costs, latest return)
    wave_value(t), composition(t), interval_at(t), lane_summary(lane, team), validate(gd)

Conventions
    t      game clock in seconds (what the HUD clock shows).
    team   0 = Hidden King (amber, base at world y < 0), 1 = Archmother (sapphire, y > 0).
    lane   "York" | "Broadway" | "Greenwich" (gamedata['lane_paths'] keys, case-insensitive).
    dist   distance ALONG THE LANE'S ZIPLINE from `team`'s own base end, world units
           (3D cable length; 1 m = 39.37 units).
    k      wave index, 0 = the first wave of the match.

What is deterministic and what is not (research/waves.md has the evidence):
    * spawn times, zipline ride, the drop point and the unpushed meeting point are fixed by
      the game files -> `deterministic=True` results (about +-2 s, see WAVE_POLICY['error_s']).
    * anything past the meeting point depends on who wins the fight (push) -> results are
      marked `deterministic=False` and are the EARLIEST possible time ("if nothing stops it").
    * zipline capture after a Guardian/Walker dies moves the drop point; that part is
      inferred from the map's zipline-node tags (`dead=` argument), not measured in play.
"""
import bisect
import json
import math
from collections import namedtuple
from pathlib import Path

DATA = Path(__file__).resolve().parent / "data" / "gamedata.json"

# Every number carries where it came from. "bin" = default of the convar in
# game/citadel/bin/win64/server.dll (build 6883; read from the registration code),
# "vdata" = pak01 scripts/*.vdata_c, "map" = maps/dl_midtown.vpk default_ents,
# "wiki" = deadlock.wiki/Trooper (2026-11), "shots" = the player's calibration screenshots
# (minimap trooper dots vs HUD clock), "heur" = our assumption (tunable).
WAVE_POLICY = {
    "version": "2026-11-29a",
    "game_build": 6883,
    "units_per_m": 39.37,
    # ---- spawn schedule ------------------------------------------------------------
    "first_spawn_s": 16.0,            # bin citadel_trooper_spawn_initial; shots: spawns at :16/:46
    # (from clock s, seconds between waves). bin citadel_trooper_spawn_interval_early=30,
    # _late_time=20 (min) -> _late=25, _very_late_time=35 (min) -> _very_late=20; wiki agrees.
    "intervals": ((0.0, 30.0), (20 * 60.0, 25.0), (35 * 60.0, 20.0)),
    # how the switch happens is not in the data: we assume the gap AFTER a spawn uses the
    # interval in force at that spawn (heur). Pass anchor= to re-phase on an observed spawn.
    "wave_spread_s": 0.4,             # bin citadel_trooper_spawn_wave_spread (between troopers)
    "troopers_per_wave": 4,           # map: 4 info_trooper_spawn per lane per team; wiki
    # (from clock s, composition). wiki: melee troopers only after 5 minutes.
    "composition": ((0.0, {"ranged": 3, "medic": 1, "melee": 0}),
                    (300.0, {"ranged": 2, "medic": 1, "melee": 1})),
    # ---- zipline ride --------------------------------------------------------------
    # vdata citadel_ability_trooper_zip_line ZipSpeedInner=700 / ZipSpeedOuter=830;
    # inner = Broadway, outer = York/Greenwich (shots: ~830 on the outer lanes, ~700 on
    # Broadway outside the base).
    "zip_speed": {"Broadway": 700.0, "York": 830.0, "Greenwich": 830.0},
    # map: zipline nodes' speed_multiplier_from_base_bonus (only Broadway has any). Keyed by
    # the gamedata lane_paths node index where the boosted segment STARTS when leaving that
    # team's base; speed = base * (1 + bonus). shots: Broadway wave is ~1400 units ahead of
    # the outer lanes 6 s after spawn, as this predicts.
    "from_base_bonus": {"Broadway": {0: {2: 1.5, 3: 1.0, 4: 1.5, 5: 0.5},
                                     1: {33: 1.5, 32: 1.0, 31: 1.5, 30: 0.5}}},
    "first_wave_zip_bonus": 1.0 / 3,  # vdata modifier_zipline_speed_trooper_first_wave 33.33 %
    "zip_latency_s": 0.5,             # shots: waves run ~0.5 s behind the pure speed model (mounting)
    # bin trooper_zipline_distance_to_drop_from_enemy: troopers leave the zipline this far
    # before the first ENEMY-held zipline node.
    "drop_before_enemy_zip": 2000.0,
    # map: citadel_zipline_path_node teamnumber + guard_boss_name. Index (in gamedata
    # lane_paths order) of the first enemy-held node a team's wave meets, per state:
    #   base     = nothing dead (the enemy Guardian's node)
    #   enemy_t1 = enemy Guardian dead, enemy_t2 = enemy Walker dead (wave rides further)
    #   own_t1   = own Guardian dead,   own_t2   = own Walker dead   (wave drops earlier)
    # 'base' is game data + measured; the other four are INFERRED from the tags.
    "enemy_zip_from": {
        "Broadway": {0: {"base": 22, "enemy_t1": 23, "enemy_t2": 26, "own_t1": 14, "own_t2": 11},
                     1: {"base": 14, "enemy_t1": 13, "enemy_t2": 10, "own_t1": 22, "own_t2": 25}},
        "Greenwich": {0: {"base": 24, "enemy_t1": 25, "enemy_t2": 33, "own_t1": 18, "own_t2": 12},
                      1: {"base": 18, "enemy_t1": 17, "enemy_t2": 11, "own_t1": 24, "own_t2": 32}},
        "York": {0: {"base": 19, "enemy_t1": 18, "enemy_t2": 12, "own_t1": 25, "own_t2": 33},
                 1: {"base": 25, "enemy_t1": 26, "enemy_t2": 34, "own_t1": 19, "own_t2": 13}},
    },
    "path_nodes": {"Broadway": 37, "Greenwich": 46, "York": 46},   # the indices above assume these
    "fallback_drop_before_center": 300.0,    # used when the lane path no longer matches
    # ---- on the ground -------------------------------------------------------------
    "walk_speed": 248.0,              # vdata trooper_normal/medic m_flWalkSpeed (6.3 m/s; melee 320)
    "engage_range": 700.0,            # vdata m_VSTrooper.m_flMaxRange
    "guardian_range": 472.441,        # vdata m_VSGuardian.m_flMaxRange
    "walker_range": 700.0,            # vdata m_VSWalker.m_flMaxRange
    # map: info_super_trooper_spawn BossName (Guardians) and npc_boss_tier2 (Walkers), world xy
    "towers": {
        "York": {0: {1: (-8192.0, -1856.0), 2: (-6272.0, -4736.0)},
                 1: {1: (-7040.0, 1984.0), 2: (-5416.0, 5024.0)}},
        "Broadway": {0: {1: (0.0, -1792.0), 2: (-1288.0, -3472.0)},
                     1: {1: (0.0, 1792.0), 2: (1288.0, 3472.0)}},
        "Greenwich": {0: {1: (7040.0, -1984.0), 2: (5628.0, -5060.0)},
                      1: {1: (8128.0, 1856.0), 2: (6443.9, 4776.4)}},
    },
    # ---- souls ---------------------------------------------------------------------
    "trooper_bounty": (100.0, 2.0),   # bin citadel_trooper_gold_reward(+_bonus_per_minute); wiki
    "share_frac": (1.0, 0.54, 0.36, 0.25, 0.2, 0.16),   # vdata m_flTrooperKillGoldShareFrac
    "orb_range": 42 * 39.37,          # wiki 2026-11-26: no orbs if no enemy hero within 42 m
    # ---- leaving lane (heur; the only soft numbers in this module) -------------------
    "grace_s": 5.0,                   # after two waves meet, before the first trooper dies
    "fight_s": 25.0,                  # an unattended even fight is over (all souls gone) by then
    "shove_s": 10.0,                  # a laner kills a landed wave in about this long
    # ---- late game -----------------------------------------------------------------
    "super_trooper": {"health": 1.4, "damage": 1.6, "bounty": 0.85},   # vdata shrine_down_buff; bin gold_mult
    "late_health_mult": (35 * 60.0, 1.5),     # bin citadel_trooper_health_mult(_gametime)
    "error_s": 2.0,                   # shots: model vs measured wave position, worst case
    "sources": {
        "bin": "game/citadel/bin/win64/server.dll convar defaults, build 6883 (2026-11-28)",
        "vdata": "pak01 scripts/npc_units, abilities, modifiers, generic_data .vdata_c, build 6883",
        "map": "maps/dl_midtown.vpk entities/default_ents.vents_c, build 6883",
        "wiki": "https://deadlock.wiki/Trooper (read 2026-11-29)",
        "shots": "%LOCALAPPDATA%/deadlock-timers/calib/*.png, 10 normal-mode screenshots 2026-11-28",
    },
}

STATES = ("enemy_t1", "enemy_t2", "own_t1", "own_t2")

Arrival = namedtuple("Arrival", "t wave mode deterministic dist")
Meet = namedtuple("Meet", "t wave dist0 point offset deterministic")
TowerHit = namedtuple("TowerHit", "t wave tier deterministic")
SafeWindow = namedtuple("SafeWindow", "waves_missed waves_lost latest_return max_trip_s next_meet "
                                      "hard_return tower_hit souls_at_risk")


# ---------- schedule ---------------------------------------------------------------
def interval_at(t, pol=WAVE_POLICY):
    """Seconds between waves in force at clock t."""
    out = pol["intervals"][0][1]
    for start, iv in pol["intervals"]:
        if t >= start:
            out = iv
    return out


_SCHED = {}


def _schedule(pol, horizon=3 * 3600.0):
    key = (pol["first_spawn_s"], pol["intervals"], horizon)
    if key not in _SCHED:
        ts, t = [], pol["first_spawn_s"]
        while t <= horizon:
            ts.append(t)
            t += interval_at(t, pol)
        _SCHED[key] = ts
    return _SCHED[key]


def _shift(anchor, pol):
    """Phase correction from one observed spawn time (None = the game-file schedule)."""
    if anchor is None:
        return 0.0
    ts = _schedule(pol)
    i = min(bisect.bisect_left(ts, anchor), len(ts) - 1)
    near = min((ts[j] for j in (i - 1, i) if j >= 0), key=lambda x: abs(x - anchor))
    return anchor - near


def spawn_time(k, pol=WAVE_POLICY, anchor=None):
    """Clock second wave k (0 = first) leaves the base."""
    ts = _schedule(pol)
    if not 0 <= k < len(ts):
        raise ValueError(f"wave index {k} outside 0..{len(ts) - 1}")
    return ts[k] + _shift(anchor, pol)


def wave_spawn_times(t0, t1, pol=WAVE_POLICY, anchor=None):
    """[(k, spawn clock s)] for every wave that spawns in [t0, t1]."""
    sh = _shift(anchor, pol)
    ts = _schedule(pol)
    i = bisect.bisect_left(ts, t0 - sh)
    out = []
    while i < len(ts) and ts[i] + sh <= t1:
        out.append((i, ts[i] + sh))
        i += 1
    return out


def wave_index_at(t, pol=WAVE_POLICY, anchor=None):
    """Index of the last wave spawned at or before t (-1 before the first)."""
    return bisect.bisect_right(_schedule(pol), t - _shift(anchor, pol)) - 1


def composition(t, pol=WAVE_POLICY):
    """Troopers in a wave spawning at clock t: {'ranged', 'medic', 'melee'}."""
    out = pol["composition"][0][1]
    for start, comp in pol["composition"]:
        if t >= start:
            out = comp
    return dict(out)


def wave_value(t, players=2, pol=WAVE_POLICY):
    """Souls ONE of `players` laners gets from a whole wave spawning at t (all orbs secured)."""
    base, per_min = pol["trooper_bounty"]
    n = max(1, min(int(players), len(pol["share_frac"])))
    return pol["troopers_per_wave"] * (base + per_min * (t / 60.0)) * pol["share_frac"][n - 1]


# ---------- geometry ---------------------------------------------------------------
_GD = {}


def _gamedata(gd=None):
    if gd is not None:
        return gd
    if "gd" not in _GD:
        _GD["gd"] = json.loads(DATA.read_text(encoding="utf-8"))
    return _GD["gd"]


def _team(team):
    t = int(team)
    if t not in (0, 1):
        raise ValueError(f"team must be 0 or 1, got {team!r}")
    return t


def _lane(lane, gd):
    for name in gd["lane_paths"]:
        if name.lower() == str(lane).lower():
            return name
    raise ValueError(f"unknown lane {lane!r} (have {sorted(gd['lane_paths'])})")


class LaneGeom:
    """One lane's zipline, measured from team 0's base (dist0). team 1's dist = length - dist0."""

    def __init__(self, name, path, pol):
        self.name = name
        self.flip = path[0][1] > 0             # gamedata York runs from the Archmother base
        self.raw_n = len(path)
        self.pts = [tuple(p) for p in (reversed(path) if self.flip else path)]
        self.cum = [0.0]
        for a, b in zip(self.pts, self.pts[1:]):
            self.cum.append(self.cum[-1] + math.dist(a, b))
        self.length = self.cum[-1]
        self.ok = self.raw_n == pol["path_nodes"].get(name)
        self.center = self.length / 2
        for i, (a, b) in enumerate(zip(self.pts, self.pts[1:])):   # where the cable crosses y = 0
            if a[1] <= 0 <= b[1] and a[1] != b[1]:
                self.center = self.cum[i] + (0 - a[1]) / (b[1] - a[1]) * (self.cum[i + 1] - self.cum[i])
                break

    def node_dist0(self, raw_index):
        """dist0 of a node given its index in the gamedata (un-flipped) path."""
        return self.cum[self.raw_n - 1 - raw_index if self.flip else raw_index]

    def at(self, dist0):
        d = max(0.0, min(self.length, dist0))
        i = max(0, min(len(self.pts) - 2, bisect.bisect_right(self.cum, d) - 1))
        seg = self.cum[i + 1] - self.cum[i]
        f = (d - self.cum[i]) / seg if seg else 0.0
        a, b = self.pts[i], self.pts[i + 1]
        return tuple(a[j] + f * (b[j] - a[j]) for j in range(3))

    def project(self, p):
        """dist0 of the point on the cable nearest to world (x, y) (plan view)."""
        best = (math.inf, 0.0)
        for i, (a, b) in enumerate(zip(self.pts, self.pts[1:])):
            dx, dy = b[0] - a[0], b[1] - a[1]
            l2 = dx * dx + dy * dy
            f = 0.0 if l2 == 0 else max(0.0, min(1.0, ((p[0] - a[0]) * dx + (p[1] - a[1]) * dy) / l2))
            d = math.hypot(p[0] - a[0] - f * dx, p[1] - a[1] - f * dy)
            if d < best[0]:
                best = (d, self.cum[i] + f * (self.cum[i + 1] - self.cum[i]))
        return best[1]


_GEOM = {}


def lane_geom(lane, gd=None, pol=WAVE_POLICY):
    gd = _gamedata(gd)
    name = _lane(lane, gd)
    key = (id(gd), name, pol["version"])
    if key not in _GEOM:
        _GEOM[key] = LaneGeom(name, gd["lane_paths"][name], pol)
    return _GEOM[key]


def _own(g, team, dist0):
    return dist0 if team == 0 else g.length - dist0


def lane_length(lane, gd=None, pol=WAVE_POLICY):
    return lane_geom(lane, gd, pol).length


def center_dist(lane, team, gd=None, pol=WAVE_POLICY):
    """Distance from `team`'s base to the lane's midpoint (world y = 0)."""
    g = lane_geom(lane, gd, pol)
    return _own(g, _team(team), g.center)


def tower_dist(lane, team, tier=1, gd=None, pol=WAVE_POLICY):
    """Distance from `team`'s base to its own Guardian (tier 1) or Walker (tier 2)."""
    g = lane_geom(lane, gd, pol)
    team = _team(team)
    return _own(g, team, g.project(pol["towers"][g.name][team][tier]))


def _states(dead):
    dead = set(dead or ())
    bad = dead - set(STATES)
    if bad:
        raise ValueError(f"unknown lane state {sorted(bad)} (use {STATES})")
    return dead


def drop_dist(lane, team, dead=(), gd=None, pol=WAVE_POLICY):
    """Where `team`'s wave leaves the zipline (distance from its base). dead: which of
    STATES hold in this lane, from `team`'s point of view ('enemy_t1' = their Guardian fell)."""
    g = lane_geom(lane, gd, pol)
    team, dead = _team(team), _states(dead)
    if not g.ok:                               # map changed under us: stay near the middle
        return max(0.0, _own(g, team, g.center) - pol["fallback_drop_before_center"])
    table = pol["enemy_zip_from"][g.name][team]
    key = "base"
    for state in ("enemy_t1", "enemy_t2"):      # furthest push wins
        if state in dead:
            key = state
    for state in ("own_t1", "own_t2"):          # ... unless the enemy took our side
        if state in dead:
            key = state
    return max(0.0, _own(g, team, g.node_dist0(table[key])) - pol["drop_before_enemy_zip"])


def zip_time(lane, team, dist, first_wave=False, gd=None, pol=WAVE_POLICY):
    """Seconds from the wave's spawn until its lead trooper has ridden `dist` units of zipline."""
    g = lane_geom(lane, gd, pol)
    team = _team(team)
    base = pol["zip_speed"][g.name] * (1 + (pol["first_wave_zip_bonus"] if first_wave else 0.0))
    bonus = pol["from_base_bonus"].get(g.name, {}).get(team, {}) if g.ok else {}
    segs = []                                   # (own-dist start, own-dist end, bonus)
    for raw, b in bonus.items():
        nxt = raw + (1 if team == 0 else -1) * (-1 if g.flip else 1)
        a, c = _own(g, team, g.node_dist0(raw)), _own(g, team, g.node_dist0(nxt))
        segs.append((min(a, c), max(a, c), b))
    dist = max(0.0, min(g.length, dist))
    cuts = sorted({0.0, dist} | {x for s in segs for x in s[:2] if 0 < x < dist})
    t = pol["zip_latency_s"] if dist > 0 else 0.0
    for a, c in zip(cuts, cuts[1:]):
        mid = (a + c) / 2
        b = next((s[2] for s in segs if s[0] <= mid < s[1]), 0.0)
        t += (c - a) / (base * (1 + b))
    return t


# ---------- arrivals ---------------------------------------------------------------
def _dist_arg(g, team, dist, point):
    if (dist is None) == (point is None):
        raise ValueError("give exactly one of dist= or point=")
    return float(dist) if dist is not None else _own(g, team, g.project(point))


def land_time(lane, team, k, dead=(), gd=None, pol=WAVE_POLICY, anchor=None):
    """Clock second wave k of `team` is on the ground at its drop point."""
    return spawn_time(k, pol, anchor) + zip_time(lane, team, drop_dist(lane, team, dead, gd, pol),
                                                 first_wave=(k == 0), gd=gd, pol=pol)


def _meet(lane, k, dead, gd, pol, anchor):
    g = lane_geom(lane, gd, pol)
    d0 = drop_dist(lane, 0, dead, gd, pol)
    mirror = {"enemy_t1": "own_t1", "enemy_t2": "own_t2", "own_t1": "enemy_t1", "own_t2": "enemy_t2"}
    d1 = g.length - drop_dist(lane, 1, {mirror[s] for s in _states(dead)}, gd, pol)   # as dist0
    t0 = land_time(lane, 0, k, dead, gd, pol, anchor)
    t1 = land_time(lane, 1, k, {mirror[s] for s in _states(dead)}, gd, pol, anchor)
    v, rng = pol["walk_speed"], pol["engage_range"]
    first, wait = (0, t1 - t0) if t0 <= t1 else (1, t0 - t1)
    p0, p1 = d0, d1
    gap = p1 - p0
    if gap > rng:                               # the earlier wave walks while the other still rides
        step = min(gap - rng, v * wait)
        p0, p1 = (p0 + step, p1) if first == 0 else (p0, p1 - step)
        gap = p1 - p0
    t = max(t0, t1)
    if gap > rng:                               # both down, still out of range: close at 2v
        t += (gap - rng) / (2 * v)
        p0, p1 = p0 + (gap - rng) / 2, p1 - (gap - rng) / 2
    return t, (p0 + p1) / 2


def meeting(lane, k, dead=(), gd=None, pol=WAVE_POLICY, anchor=None):
    """Where and when the two teams' waves k start fighting if NEITHER side is pushed in
    (no troopers left over from earlier waves). dist0 = distance from team 0's base;
    offset = dist0 - lane centre (negative = on the Hidden King side). dead is given from
    team 0's point of view."""
    g = lane_geom(lane, gd, pol)
    t, d = _meet(lane, k, dead, gd, pol, anchor)
    return Meet(t, k, d, g.at(d), d - g.center, True)


def meeting_point(lane, dead=(), gd=None, pol=WAVE_POLICY):
    """World (x, y, z-of-the-cable) of the unpushed meeting point (a normal, non-first wave)."""
    return meeting(lane, 1, dead, gd, pol).point


def arrival_time(lane, team, k, dist=None, point=None, dead=(), gd=None, pol=WAVE_POLICY, anchor=None):
    """When wave k of `team` is at a spot in its lane (dist from its base, or a world point).

    mode 'zip'  = it passes overhead on the zipline (before its drop point) - exact;
    mode 'walk' = it has landed and walked there - exact up to the unpushed meeting point,
                  beyond it `deterministic=False`: the EARLIEST time, if nothing stops the wave."""
    g = lane_geom(lane, gd, pol)
    team = _team(team)
    d = _dist_arg(g, team, dist, point)
    drop = drop_dist(lane, team, dead, gd, pol)
    t_spawn = spawn_time(k, pol, anchor)
    if d <= drop:
        return Arrival(t_spawn + zip_time(lane, team, d, k == 0, gd, pol), k, "zip", True, d)
    t = t_spawn + zip_time(lane, team, drop, k == 0, gd, pol) + (d - drop) / pol["walk_speed"]
    dead0 = dead if team == 0 else {{"enemy_t1": "own_t1", "enemy_t2": "own_t2", "own_t1": "enemy_t1",
                                    "own_t2": "enemy_t2"}[s] for s in _states(dead)}
    meet0 = _meet(lane, k, dead0, gd, pol, anchor)[1]
    return Arrival(t, k, "walk", d <= _own(g, team, meet0) + 1e-6, d)


def _first_wave_at_or_after(t, time_of, pol, anchor):
    k = max(0, wave_index_at(t, pol, anchor) - 3)        # a wave is in flight < 3 intervals
    last = len(_schedule(pol)) - 1
    while k < last and time_of(k) < t:
        k += 1
    return k


def next_wave_in_lane(lane, t, dead=(), gd=None, pol=WAVE_POLICY, anchor=None):
    """The next unpushed meet at or after clock t (Meet)."""
    k = _first_wave_at_or_after(t, lambda i: _meet(lane, i, dead, gd, pol, anchor)[0], pol, anchor)
    return meeting(lane, k, dead, gd, pol, anchor)


def next_wave_at_tower(lane, team, t, tier=1, dead=(), gd=None, pol=WAVE_POLICY, anchor=None):
    """Earliest clock time >= t that an ENEMY wave is in attack range of `team`'s Guardian
    (tier 1) or Walker (tier 2) - if nothing stops it on the way (no friendly wave, no hero).
    It is the lower bound for 'the wave hits your tower'; with your own wave in lane the real
    time is later. dead is given from `team`'s point of view."""
    g = lane_geom(lane, gd, pol)
    team = _team(team)
    enemy = 1 - team
    rng = pol["guardian_range"] if tier == 1 else pol["walker_range"]
    target = max(0.0, g.length - tower_dist(lane, team, tier, gd, pol) - rng)     # enemy's distance
    mirror = {"enemy_t1": "own_t1", "enemy_t2": "own_t2", "own_t1": "enemy_t1", "own_t2": "enemy_t2"}
    edead = {mirror[s] for s in _states(dead)}

    def at(i):
        return arrival_time(lane, enemy, i, dist=target, dead=edead, gd=gd, pol=pol, anchor=anchor).t
    k = _first_wave_at_or_after(t, at, pol, anchor)
    return TowerHit(at(k), k, tier, False)


def safe_window(lane, team, t, trip_s, players=2, wave_cleared=True, dead=(), gd=None,
                pol=WAVE_POLICY, anchor=None):
    """Cost of leaving lane at clock t for trip_s seconds (back in lane at t + trip_s).

    A wave's souls are lost while its troopers die without you: from grace_s to fight_s after
    the waves meet. The trip costs each wave the share of that window you are away for.

    waves_missed   whole waves gone (their window closed before you are back)
    waves_lost     the same as a fraction, partial waves included (0.4 = 40 % of one wave)
    latest_return  be back by this clock time and the trip costs nothing
    max_trip_s     latest_return - t (<= 0: a wave is already dying, leaving now costs souls)
    next_meet      when the next waves meet (the wave you are racing)
    hard_return    after this the next wave is entirely gone
    tower_hit      earliest the next enemy wave can reach your Guardian (TowerHit; lower bound)
    souls_at_risk  waves_lost * what one of `players` laners gets per wave

    wave_cleared=True (default) assumes the wave already in lane at t is dead/shoved - you
    leave 'after this wave'; False also charges what is left of it. dead: lane state from
    `team`'s point of view."""
    team = _team(team)
    mirror = {"enemy_t1": "own_t1", "enemy_t2": "own_t2", "own_t1": "enemy_t1", "own_t2": "enemy_t2"}
    dead0 = set(_states(dead)) if team == 0 else {mirror[s] for s in _states(dead)}
    grace, fight = pol["grace_s"], pol["fight_s"]
    back = t + max(0.0, float(trip_s))

    def meet_t(i):
        return _meet(lane, i, dead0, gd, pol, anchor)[0]
    last = len(_schedule(pol)) - 1
    k = _first_wave_at_or_after(t - fight, meet_t, pol, anchor)
    lost, missed, souls, nxt = 0.0, 0, 0.0, None
    while k <= last:
        m = meet_t(k)
        if m + grace >= back and m >= t:
            nxt = nxt if nxt is not None else (k, m)
            break
        if m < t and wave_cleared:              # already handled before leaving
            k += 1
            continue
        if m >= t and nxt is None:
            nxt = (k, m)
        a, b = max(t, m + grace), min(back, m + fight)
        frac = max(0.0, b - a) / (fight - grace)
        lost += frac
        missed += 1 if m + fight <= back and m + grace >= t else 0
        souls += frac * wave_value(spawn_time(k, pol, anchor), players, pol)
        k += 1
    if nxt is None:                             # ran off the schedule (never in a real match)
        nxt = (last, meet_t(last))
    return SafeWindow(missed, round(lost, 3), nxt[1] + grace, nxt[1] + grace - t, nxt[1],
                      nxt[1] + fight, next_wave_at_tower(lane, team, t, 1, dead, gd, pol, anchor),
                      round(souls, 1))


# ---------- summaries / health ------------------------------------------------------
def lane_summary(lane, team, gd=None, pol=WAVE_POLICY):
    """The per-lane constants for a normal (non-first) wave, seconds after its spawn."""
    g = lane_geom(lane, gd, pol)
    team = _team(team)
    s1 = spawn_time(1, pol)
    m = meeting(lane, 1, gd=gd, pol=pol)
    return {
        "lane": g.name, "team": team, "geometry_ok": g.ok,
        "length": round(g.length), "center_dist": round(_own(g, team, g.center)),
        "drop_dist": round(drop_dist(lane, team, gd=gd, pol=pol)),
        "tower_dist": {tier: round(tower_dist(lane, team, tier, gd, pol)) for tier in (1, 2)},
        "zip_s": round(land_time(lane, team, 1, gd=gd, pol=pol) - s1, 1),
        "zip_first_wave_s": round(land_time(lane, team, 0, gd=gd, pol=pol) - spawn_time(0, pol), 1),
        "meet_after_spawn_s": round(m.t - s1, 1),
        "meet_offset_from_center": round(m.offset if team == 0 else -m.offset),
        "enemy_at_guardian_after_spawn_s": round(
            next_wave_at_tower(lane, team, s1, 1, gd=gd, pol=pol).t - s1, 1),
    }


def validate(gd=None, pol=WAVE_POLICY):
    """Problems that make the model unreliable for this gamedata ([] = fine). For
    tools/pipeline.py-style checks: failure as data, never a crash."""
    problems = []
    try:
        gd = _gamedata(gd)
    except (OSError, ValueError) as e:
        return [f"gamedata unreadable: {e}"]
    for name, n in pol["path_nodes"].items():
        path = gd.get("lane_paths", {}).get(name)
        if not path:
            problems.append(f"{name}: no lane path in gamedata")
            continue
        if len(path) != n:
            problems.append(f"{name}: lane path has {len(path)} nodes, policy {pol['version']} was "
                            f"built for {n} (drop points fall back to the lane centre)")
            continue
        g = LaneGeom(name, path, pol)
        for team in (0, 1):
            off = abs(drop_dist(name, team, gd=gd, pol=pol) - _own(g, team, g.center))
            if off > 1000:
                problems.append(f"{name}/team {team}: drop point {off:.0f} units from the centre")
    # the build is NOT a problem here (correctness = geometry above): a newer game build only means the
    # facts are unverified for it - tools/pipeline.py 'wave_facts' re-derives them from the install and
    # stamps data/verified_builds.json (stale_build() is its reason line)
    return problems


VERIFIED = Path(__file__).resolve().parent / "data" / "verified_builds.json"


def verified_build(pol=WAVE_POLICY, path=None):
    """Newest game build these wave facts were checked against: the policy's own build, or a later one
    tools/pipeline.py stamped after tools/wave_facts.py found no drift for this policy version."""
    b = pol["game_build"]
    try:
        st = json.loads((path or VERIFIED).read_text()).get("waves") or {}
        if st.get("policy") == pol["version"]:
            b = max(b, int(st.get("build") or 0))
    except (OSError, ValueError):
        pass
    return b


def stale_build(gd=None, pol=WAVE_POLICY):
    """[] or one reason: gamedata is a newer build than the wave facts were verified on."""
    build = _gamedata(gd).get("client_version")
    vb = verified_build(pol)
    return [f"gamedata build {build} > wave facts verified on {vb}: run tools/wave_facts.py "
            "(needs the game install; pipeline 'wave_facts' stamps it when there is no drift)"] \
        if build and int(build) > vb else []
