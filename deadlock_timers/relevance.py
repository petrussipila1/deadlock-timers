"""Relevance model: ONE rule for whether a timer earns a sound, a card row, or a minimap dial right now.

player feedback 2026-11-29: "later in the game there are so many objectives the pings should not go for everything",
"tier 1s dont need to show in the top left in far mid game anymore cus they hold no significant value at
that point" and, about per-case cutoffs: "this is not a one-off. Think about it properly."

So no rule gets a hard-coded minute. Every timer instance is priced the same way:

    value_s   = reward_souls(rule, t) / income_rate(t)      "worth N seconds of your farming"
    trip      = walk there (live minimap position -> site, nav-grid) + clear + walk back
    cost_s    = laning: the trooper waves you lose while away (waves.safe_window: souls at risk / income)
                + a little of the trip time (the boxes you'd farm instead); after laning: half the walk + clear
    relevance = value_s - cost_s                            net seconds of farming gained by acting

and each channel has an attention price (a relevance bar): sound > card row > minimap dial. Rewards that
scale slower than income (Small / Medium Haunts) fall below the bars as the match goes on; rewards that
stay big (Large Haunts, Sinner's, Mid Boss, Urn) keep them. Laning cues fall out of the same numbers:
at 2:00 a Small Haunts clear is ~18 s of a laner's income, at 20:00 it is ~7 s.

Team objectives (Mid Boss, Soul Urn, Unstable Rift) are priced at TEAM level (macro): the reward to all six
players times the share you expect to win (contest), against YOUR income rate - one teamfight win moves
the game more than your own farm. Things the game announces itself never sound (attention rule), and
things you cannot act on (buff books) are worth 0.

New rule = one REWARDS entry (+ a SITES entry if it has a place on the map). Thresholds, budgets and every
estimate live in RELEVANCE_POLICY (versioned, with sources). Decisions are data: Decision.as_row() is what
the control center's "Why this is shown" table lists.
"""
import math
from dataclasses import dataclass, field

UNITS_PER_M = 39.37

RELEVANCE_POLICY = {
    "version": "rel-3 (2026-11-29)",
    # ---- income: average net worth by minute (research/builds.md 2.7, API, ~3.3M samples since 11-26; all
    # ranks). Rate = slope between points, interpolated between segment midpoints (smooth, no steps).
    "nw_curve": ((0, 600), (3, 1800), (6, 3600), (9, 6100), (12, 8900), (20, 17700), (30, 31000), (40, 45500)),
    "live_rate_window_s": 180,       # your own soul income over the last 3 min (souls OCR, positive steps) ...
    "live_rate_min_cover_s": 90,     # ... used once it has seen this much of the window
    "live_rate_clamp": (0.5, 2.0),   # x the average curve: one OCR misread must not silence a whole match
    "live_step_max": 3000,           # a single rise bigger than this is not income (misread / refund)
    # ---- rewards (souls). Estimates are labelled in REWARD_SOURCES.
    "bounty_growth_per_min": 0.0108,  # npc-units gold_reward_bonus_percent_per_minute = 1.08 (game data)
    "haunt_unit_souls": {"small": 43, "medium": 71, "large": 189},   # npc-units gold_reward, build 6882
    "haunt_units": 3,                 # creatures per camp: not in the data (strategy values.camp_units)
    "sinner_souls": 460,              # midpoint of detect camp_gain_range vault (120-800) at minute 0, scaled
                                      # like bounties - estimate until camp_episode rows measure it
    "urn_player_souls": 350,          # per player of the delivering team (strategy.md: income-table inference)
    "mid_player_souls": {0: 600, 1800: 900},   # strategy values.mid_boss mid / late (rank heuristic)
    "rift_player_souls": 300,         # strategy values.rift (heuristic; reward not in research)
    "bridge_souls": 300,              # at 5:00: +12% fire rate / +35% ammo (or +15 spirit, or +200 HP) for
                                      # 160 s ~ a 500-soul item's stats for two waves (est.; strategy ranks 250) ...
    "bridge_scale_to_40": 2.0,        # ... buff stats scale from minute 5 to 40 (game files): x2 by 40:00 (est.)
    "box_cycle_trips": 2,             # Breakables: the best 2 planned trips = what one respawn cycle yields
    "team_players": 6,
    "contest_p": 0.5,                 # share of a team objective you expect to win
    # ---- cost
    "speed_mps": 7.0,                 # median hero walk speed (routes.py)
    "walk_detour": 1.3,               # straight line -> walk, when no nav grid
    "clear_s": {"small": 5, "medium": 8, "large": 14, "sinner": 10, "mid": 30, "urn": 20, "rift": 30,
                "powerup": 2},        # estimates; Breakables use the planned trip ETA
    "time_weight": 0.5,               # AFTER laning (no wave to race): share of the one-way walk + clear that is
                                      # lost farming - between waves about half your
                                      # time earns nothing anyway (waves every 30 s, a wave takes ~15 s)
    "lane_time_weight": 0.1,          # laning: the between-wave time you'd otherwise spend on boxes - boxes are
                                      # ~55 souls/min vs ~650-950 total at 3-9 min (income table): ~8 %, rounded
    "lane_players": 2,
    "can_wait_s": {"small": 30, "medium": 30, "large": 30, "sinner": 30, "boxes": 30, "powerup": 30,
                   "urn": 0, "mid": 0, "rift": 0},   # how long after its spawn it still waits for you: one wave
                                      # cycle for farm (you go after shoving); contested team objectives: at spawn
    "leave_step_s": 2,                # wave souls are shared by the two laners (waves.py: 54 % each)
    "default_travel_s": 20,           # site unknown (no position, no lane): a typical rotation
    # ---- channel bars (relevance, net seconds of farming). The attention PRICE of each channel.
    # rel-2: the player after rel-1 ("i think you erased some useful pings", "early game tier 1s are REALLY
    # important", "its towards the mid game when the bigger camps start spawning the pings start actually
    # being too often, not in the earlygames"). rel-1 priced a cue against a FIXED bar (11.5 s): at his
    # income (~1.5x average) every T1 respawn from ~3:30 fell under it and the 20 s heads-up vanished.
    # A cue's attention price is not fixed - it is what it CROWDS OUT. Alone (early game) any timer worth
    # acting on sounds; when several spawn together (mid game: Medium + Large + Sinner's + bridge + Urn)
    # only the most relevant few do. So: sound = card-worthy (net gain >= card bar) AND among the top
    # crowd_max sound-worthy timers spawning within +-crowd_window_s (decided once per timer, at its first cue).
    # ---- presence (rel-3). player feedback: "in a point of the game where i leave my lane for a flank or something
    # the pings from that lane start to feel less important". The laning price (waves lost + 10 % of the
    # trip: between waves you'd idle anyway) only holds while you ARE in your lane. Off it (flank, rotation,
    # gank) you are already paying for being away and every walk is real time: the after-laning price and
    # sound bar apply, so far-away farm goes quiet on its own and the objective next to you still sounds.
    "in_lane_r": 3500.0,              # farther than this from your lane's path (beyond its outermost camps)
    "other_lane_r": 2000.0,           # ... or nearer another lane's path than yours and > this from yours
    "away_hold_s": 5.0,               # must hold this long either way (no flicker at the boundary)
    # ---- near objectives (rel-3). player feedback: "sinners should get pre-pinged when they are close enough to me
    # at all times"; bridge buffs "are pretty significant". A pinned objective within a short walk is the
    # most actionable thing on the map: it always sounds (no bar, crowd or late budget can drop it).
    "near_always": ("sinner", "powerup"),
    "near_walk_s": 15.0,              # walk time from you (nav grid): ~100 m at 7 m/s
    "crowd_window_s": 60,             # timers this close in spawn time compete for your ears
    "crowd_max": {"laning": 3, "late": 1},   # how many of them may sound (the rest: card row / dial only)
    "bars": {"sound": 3.0,            # laning floor: only what is worth acting on (= the card bar); the crowd
                                      # rule above does the rationing
             "sound_late": 11.5,      # after laning (rel-1, unchanged): only what beats ~12 s of farming -
                                      # late Small / Medium respawns stay visual (player feedback: fewer late pings)
             "card": 3.0,             # a card row: worth at least a few seconds. Small Haunts drop off around
                                      # 12-14 min (value ~8 s vs ~10 s spent), Medium stay (value ~13 s)
             "map": 0.0},             # minimap dial (ambient, quiet): anything not a net loss. Below the card
                                      # bar it is drawn QUIET (no amber glow, no green flash)
    "never_sound": ("rift", "buff2", "buff3"),   # the game announces these itself (attention budget rule)
    # ---- channel budgets
    "cue_min_gap_s": {"laning": 0, "late": 12},  # after laning at most one cue per 12 s: the most relevant
                                      # wins, the rest stay visual-only (their card row / dial, no pop-up)
    "cues_per_instance": {"laning": 2, "late": 1},   # laning: "in 20" + "spawned" (player praised them);
                                      # later one heads-up per timer - the row / dial carries the rest
    "card_max_rows": 6,               # timer rows on the card; ties by time-to-spawn, then relevance
    "why_keep": 24,                   # recent sound verdicts kept for the control center
}

REWARD_SOURCES = {
    "small": "game data bounty x 3 creatures (est.)", "medium": "game data bounty x 3 creatures (est.)",
    "large": "game data bounty x 3 creatures (est.)", "sinner": "camp_gain_range midpoint (est.)",
    "urn": "income-table inference, team", "mid": "strategy heuristic, team", "rift": "strategy heuristic, team",
    "powerup": "strategy heuristic, scaled (est.)", "boxes": "planned box trips (data)", "buff2": "nothing to do",
    "buff3": "nothing to do",
}


def nw_rate(t_s, pol=RELEVANCE_POLICY):
    """Average soul income (souls/s) at match time t_s from the net-worth curve."""
    pts = pol["nw_curve"]
    segs = [((a[0] + b[0]) / 2.0, (b[1] - a[1]) / (b[0] - a[0])) for a, b in zip(pts, pts[1:])]
    m = max(0.0, t_s / 60.0)
    if m <= segs[0][0]:
        r = segs[0][1]
    elif m >= segs[-1][0]:
        r = segs[-1][1]
    else:
        for (m0, r0), (m1, r1) in zip(segs, segs[1:]):
            if m0 <= m <= m1:
                r = r0 + (r1 - r0) * (m - m0) / (m1 - m0)
                break
    return r / 60.0


class IncomeMeter:
    """Your own soul income from the souls readout: positive steps summed over a window (spending is ignored)."""

    def __init__(self, pol=RELEVANCE_POLICY):
        self.pol, self.steps, self.last, self.first_t = pol, [], None, None

    def feed(self, t, souls):
        if souls is None or t is None:
            return
        if self.first_t is None or t < (self.steps[-1][0] if self.steps else t) - 5:
            self.steps, self.first_t = [], t                    # new match / clock jump back
        # a reading counts once the NEXT reading doesn't fall back below it: a one-frame OCR misread
        # (1234 -> 1284 -> 1234) was a +50 "income" step every flicker, inflating the rate (up to the 2x
        # clamp) and silencing real cues. (A spend right after a gain loses that gain: rare, small.)
        pend, self._pend = getattr(self, "_pend", None), (t, souls)
        if pend is None:
            return
        pt, ps = pend
        if souls < ps and self.last is not None and ps > self.last:
            return                                          # went up then straight back: a misread
        if self.last is not None and 0 < ps - self.last <= self.pol["live_step_max"]:
            self.steps.append((pt, ps - self.last))
        self.last = ps
        w = self.pol["live_rate_window_s"]
        self.steps = [s for s in self.steps if s[0] > t - w]
        self._t = t

    def rate(self, t):
        if self.first_t is None or t - self.first_t < self.pol["live_rate_min_cover_s"]:
            return None
        span = min(self.pol["live_rate_window_s"], t - self.first_t)
        return sum(g for ts, g in self.steps if ts > t - span) / span


def income_rate(t, live=None, pol=RELEVANCE_POLICY):
    base = nw_rate(t, pol)
    if live is None:
        return base, "avg curve"
    lo, hi = pol["live_rate_clamp"]
    return min(max(live, lo * base), hi * base), "your income"


# ---------------------------------------------------------------- rewards registry: rule -> souls at t
def _grow(t, pol):
    return 1 + pol["bounty_growth_per_min"] * t / 60.0


def _haunt(rid):
    return lambda t, ctx, pol: pol["haunt_unit_souls"][rid] * pol["haunt_units"] * _grow(t, pol)


def _team(per_player):
    return lambda t, ctx, pol: per_player(t, pol) * pol["team_players"] * pol["contest_p"]


def _mid_player(t, pol):
    tab = pol["mid_player_souls"]
    return tab[max(k for k in tab if k <= t)]


def _boxes(t, ctx, pol):
    trips = ctx.box_trips or []
    return sum(v for v, _eta in trips[:pol["box_cycle_trips"]]) if trips else 50.0


REWARDS = {
    "small": _haunt("small"), "medium": _haunt("medium"), "large": _haunt("large"),
    "sinner": lambda t, ctx, pol: pol["sinner_souls"] * _grow(t, pol),
    "urn": _team(lambda t, pol: pol["urn_player_souls"] * _grow(t, pol)),
    "mid": _team(_mid_player),
    "rift": _team(lambda t, pol: pol["rift_player_souls"]),
    "powerup": lambda t, ctx, pol: pol["bridge_souls"] * (
        1 + (pol["bridge_scale_to_40"] - 1) * min(1.0, max(0.0, (t / 60.0 - 5) / 35.0))),
    "boxes": _boxes,
    "buff2": lambda t, ctx, pol: 0.0, "buff3": lambda t, ctx, pol: 0.0,
}


# ---------------------------------------------------------------- sites registry: rule -> candidate positions
def _camp_sites(ctx, rid, raw):
    if raw and raw in ctx.camps_by_name:
        c = ctx.camps_by_name[raw]
        return [(c["x"], c["y"])]
    return [(c["x"], c["y"]) for c in (ctx.my_camps or {}).get(rid, [])[:1]]


def _urn_sites(ctx, label):
    pts = [(p["x"], p["y"]) for p in ctx.gd.get("urn_spawns", [])]
    if "York" in (label or ""):
        pts = [p for p in pts if p[0] < 0] or pts           # York side is the -x half (lane anchors)
    elif "Greenwich" in (label or ""):
        pts = [p for p in pts if p[0] > 0] or pts
    return pts


SITES = {
    "small": lambda ctx, u: _camp_sites(ctx, "small", u.get("raw")),
    "medium": lambda ctx, u: _camp_sites(ctx, "medium", u.get("raw")),
    "large": lambda ctx, u: _camp_sites(ctx, "large", u.get("raw")),
    "sinner": lambda ctx, u: _camp_sites(ctx, "sinner", u.get("raw")),
    "mid": lambda ctx, u: [(0.0, 0.0)],                     # Mid Boss pit: map centre
    "urn": lambda ctx, u: _urn_sites(ctx, u.get("label")),
    "powerup": lambda ctx, u: [(p["x"], p["y"]) for p in ctx.gd.get("powerups", [])],
    "rift": lambda ctx, u: [(p["x"], p["y"]) for p in ctx.gd.get("rifts", [])],
}


@dataclass
class Ctx:
    """What the model knows this tick. pos: live minimap position (world), else the lane anchor."""
    gd: dict
    now: float
    pos: tuple = None
    pos_src: str = "unknown"
    live_rate: float = None
    my_camps: dict = None
    box_trips: list = None           # [(souls, eta_s)] best first
    grid: object = None
    camps_by_name: dict = field(default_factory=dict)
    lane: str = None                 # your lane + team while laning: leaving it is priced by waves.py
    team: int = None
    laning: bool = False


@dataclass
class Decision:
    rule: str
    label: str
    remaining: float
    value_souls: float
    value_s: float
    cost_s: float
    relevance: float
    sound: bool
    card: bool
    map: bool
    quiet: bool                      # on the map but below the card bar: no glow / flash
    reason: str
    near: bool = False               # a near_always objective within near_walk_s of you: always sounds
    walk_s: float = None

    def channels(self):
        return [c for c in ("sound", "card", "map") if getattr(self, c)]

    def as_row(self):
        return {"rule": self.rule, "label": self.label, "in_s": round(self.remaining),
                "value_souls": round(self.value_souls), "value_s": round(self.value_s, 1),
                "cost_s": round(self.cost_s, 1),
                "relevance": round(self.relevance, 1) if math.isfinite(self.relevance) else None,   # JSON-safe
                "channels": self.channels(), "reason": self.reason}


_FIELDS = {}        # (id(grid), site) -> {cell: walk units}; sites never move, grids live all session


class Model:
    def __init__(self, pol=RELEVANCE_POLICY, background=True):
        import threading
        self.pol, self.background = pol, background
        self._fields, self._queued, self._q = _FIELDS, set(), []
        self._lock, self._worker = threading.Lock(), None
        self._waves = {}

    @staticmethod
    def prewarm(grid, gd):
        """Every site's distance field now, synchronously (tests / tools: deterministic walks)."""
        for site in Model._all_sites(gd):
            if (id(grid), site) not in _FIELDS:
                _FIELDS[(id(grid), site)] = grid.field(site)

    @staticmethod
    def _all_sites(gd):
        pts = [(c["x"], c["y"]) for c in gd.get("camps", [])]
        for k in ("powerups", "rifts", "urn_spawns"):
            pts += [(p["x"], p["y"]) for p in gd.get(k, [])]
        return pts + [(0.0, 0.0)]

    def _field(self, grid, site):
        """Distance field from one objective site (sites never move: computed once per session). The first
        request queues it on a daemon thread; until it lands the walk is the straight line x1.3."""
        key = (id(grid), site)
        f = self._fields.get(key)
        if f is not None or not self.background:
            if f is None and grid is not None:
                f = self._fields[key] = grid.field(site)
            return f
        with self._lock:
            if key not in self._queued:
                self._queued.add(key)
                self._q.append((grid, site))
                if self._worker is None or not self._worker.is_alive():
                    import threading
                    self._worker = threading.Thread(target=self._work, daemon=True, name="relevance-fields")
                    self._worker.start()
        return None

    def _work(self):
        while True:
            with self._lock:
                if not self._q:
                    self._worker = None
                    return
                grid, site = self._q.pop(0)
            try:
                self._fields[(id(grid), site)] = grid.field(site)
            except Exception:
                self._fields[(id(grid), site)] = {}

    def _lane_cost(self, ctx, t_leave, trip_s):
        """waves.safe_window for leaving lane at t_leave for trip_s (cached per second); None if unknown."""
        key = (ctx.lane, ctx.team, round(t_leave), round(trip_s))
        hit = self._waves.get(key)
        if hit is None and key not in self._waves:
            try:
                from . import waves
                hit = waves.safe_window(ctx.lane, ctx.team, t_leave, trip_s, players=self.pol["lane_players"],
                                        gd=ctx.gd)
            except Exception:
                hit = None
            if len(self._waves) > 5000:
                self._waves.clear()
            self._waves[key] = hit
        return hit

    def travel_s(self, ctx, sites):
        """Walk time to the nearest site: nav-grid distance from the site's field at your cell."""
        pol = self.pol
        if not sites:
            return pol["default_travel_s"], "site unknown"
        if ctx.pos is None:
            return pol["default_travel_s"], "position unknown"
        best, how = math.inf, "walk"
        cell = None
        for x, y in sites:
            d = math.inf
            if ctx.grid is not None:
                f = self._field(ctx.grid, (x, y))
                if f:
                    if cell is None:
                        cell = ctx.grid.snap(ctx.grid.to_cell(*ctx.pos[:2]))
                    d = f.get(cell, math.inf)
            h = "walk"
            if not math.isfinite(d):
                d, h = math.hypot(x - ctx.pos[0], y - ctx.pos[1]) * pol["walk_detour"], "line x1.3"
            if d < best:
                best, how = d, h
        return best / (pol["speed_mps"] * UNITS_PER_M), how

    def decide(self, ctx, u):
        """u: {'rule', 'label', 'remaining', 'raw'?} -> Decision."""
        pol, rid = self.pol, u["rule"]
        t = ctx.now + max(0.0, u.get("remaining") or 0.0)     # priced at the moment it spawns
        fn = REWARDS.get(rid)
        souls = fn(t, ctx, pol) if fn else 0.0
        rate, rate_src = income_rate(t, ctx.live_rate, pol)
        value_s = souls / rate if rate > 0 else 0.0
        if rid == "boxes":
            trips = (ctx.box_trips or [])[:pol["box_cycle_trips"]]
            trip = sum(e for _v, e in trips) if trips else pol["default_travel_s"]   # lane -> boxes -> lane
            tr, how = 0.0, "planned trips"
        else:
            tr, how = self.travel_s(ctx, SITES[rid](ctx, u)) if rid in SITES else (0.0, "no travel")
            trip = 2 * tr + pol["clear_s"].get(rid, 0)                            # there, clear, back
        wave_txt = ""
        sw = None
        if ctx.lane and ctx.laning:
            # you pick WHEN to go: arrive at the spawn, or up to can_wait_s later (after shoving the wave) -
            # the cheapest leave time in that window is the price
            t0 = max(ctx.now, t - tr)
            wait = pol["can_wait_s"].get(rid, 0)
            for k in range(int(wait // pol["leave_step_s"]) + 1):
                w = self._lane_cost(ctx, t0 + k * pol["leave_step_s"], trip)
                if w is not None and (sw is None or w.souls_at_risk < sw[1].souls_at_risk):
                    sw = (t0 + k * pol["leave_step_s"], w)
                if sw is not None and sw[1].souls_at_risk <= 0:
                    break
        if sw is not None:
            leave, sw = sw
            # laning: what leaving costs is the trooper waves that die without you while you are away
            # (waves.safe_window, deterministic per lane) + the between-wave farming you give up (boxes)
            cost = sw.souls_at_risk / rate + pol["lane_time_weight"] * trip
            wave_txt = (f"; leave {_clock(leave)}, back by {_clock(sw.latest_return)}: no wave lost"
                        if sw.souls_at_risk <= 0 else
                        f"; best leave {_clock(leave)} still loses {sw.waves_lost:.1f} wave "
                        f"(~{sw.souls_at_risk:.0f} souls; {sw.waves_missed} whole)")
        else:
            cost = pol["time_weight"] * (trip if rid == "boxes" else tr + pol["clear_s"].get(rid, 0))
        rel = value_s - cost if souls > 0 else -math.inf
        bars = pol["bars"]
        bar = bars["sound"] if ctx.laning else bars.get("sound_late", bars["sound"])
        near = (rid in pol.get("near_always", ()) and souls > 0 and ctx.pos is not None
                and rid in SITES and tr <= pol.get("near_walk_s", 0))
        sound = (rel >= bar or near) and rid not in pol["never_sound"]
        card = rel >= bars["card"]
        mp = rel >= bars["map"]
        if souls <= 0:
            reason = REWARD_SOURCES.get(rid, "no reward model")
        else:
            reason = (f"~{souls:.0f} souls = {value_s:.0f} s of {rate_src} ({rate * 60:.0f}/min); "
                      f"{trip:.0f} s trip ({how}, from {ctx.pos_src}){wave_txt}")
            if rid in pol["never_sound"] and rel >= bar:
                reason += "; the game announces it"
            if near:
                reason += f"; {tr:.0f} s from you: always called out"
        card, mp = card or near, mp or near
        return Decision(rid, u.get("label", rid), float(u.get("remaining") or 0.0), souls, value_s, cost, rel,
                        sound, card, mp, mp and not card, reason, near, tr)


def _clock(t):
    t = max(0, int(round(t)))
    return f"{t // 60}:{t % 60:02d}"


class CueBudget:
    """At most one cue per min gap (phase-dependent); the most relevant of a tick wins."""

    def __init__(self, pol=RELEVANCE_POLICY):
        self.pol, self.last_t = pol, None

    def reset(self):
        self.last_t = None

    def take(self, now, cands, laning):
        """cands: [(alert, Decision)] already past the sound bar -> (kept alerts, [(alert, why)] dropped)."""
        gap = self.pol["cue_min_gap_s"]["laning" if laning else "late"]
        if not cands:
            return [], []
        if self.last_t is not None and now < self.last_t:
            self.last_t = None                                  # clock jumped back
        if gap <= 0:
            self.last_t = now
            return [a for a, _ in cands], []
        if self.last_t is not None and now - self.last_t < gap:
            return [], [(a, f"budget: a cue played {now - self.last_t:.0f} s ago (min {gap} s)") for a, _ in cands]
        # one cue: the most relevant; ties -> the sooner event (threshold), then value
        ranked = sorted(cands, key=lambda ad: (-ad[1].relevance, ad[0].threshold, -ad[1].value_s))
        self.last_t = now
        win = ranked[0][1].rule
        return [ranked[0][0]], [(a, f"budget: {win} won this moment") for a, _ in ranked[1:]]


def crowd_ok(decisions, inst, now, laning, pol=RELEVANCE_POLICY, sounded=None):
    """Crowding rule (rel-2): does timer `inst` ((rule, label, spawn_at) key of `decisions`) rank among the
    crowd_max most relevant sound-worthy timers spawning within crowd_window_s of it? `sounded`: {key:
    Decision} of timers that already sounded (spawned ones leave `decisions` but still used your ears).
    -> (ok, why)"""
    me = decisions.get(inst)
    if me is None:
        return True, ""
    w, k = pol["crowd_window_s"], pol["crowd_max"]["laning" if laning else "late"]
    pool = dict(sounded or {})
    pool.update(decisions)
    rivals = [(key, d) for key, d in pool.items()
              if key != inst and d.sound and abs(key[2] - inst[2]) <= w]
    better = [key for key, d in rivals
              if (d.relevance, -key[2]) > (me.relevance, -inst[2])]   # ties: the sooner spawn wins
    if len(better) < k:
        return True, f"crowd: #{len(better) + 1} of {len(rivals) + 1} within {w} s"
    names = ", ".join(sorted({pool[b].label for b in better}))[:80]
    return False, f"crowded out by {names} (#{len(better) + 1}, {k} may sound within {w} s)"


def in_lane_area(gd, lane, pos, pol=RELEVANCE_POLICY):
    """Are you in your lane's area (its path + its camps), from your minimap position? None = unknown."""
    if pos is None or not lane:
        return None
    from .routes import dist_to_path
    paths = gd.get("lane_paths") or {}
    if lane not in paths:
        return None
    mine = dist_to_path(pos[:2], paths[lane])
    if mine > pol["in_lane_r"]:
        return False
    other = min((dist_to_path(pos[:2], p) for n, p in paths.items() if n != lane), default=math.inf)
    return not (other < mine and mine > pol["other_lane_r"])


class Presence:
    """in_lane_area with a hold: the verdict flips only after away_hold_s of the new answer."""

    def __init__(self, pol=RELEVANCE_POLICY):
        self.pol, self.state, self._cand = pol, True, None

    def reset(self):
        self.state, self._cand = True, None

    def update(self, now, here):
        if here is None or here == self.state:          # unknown keeps the last verdict
            self._cand = None
            return self.state
        if self._cand is None or self._cand[0] != here or now < self._cand[1]:
            self._cand = (here, now)
        elif now - self._cand[1] >= self.pol["away_hold_s"]:
            self.state, self._cand = here, None
        return self.state
