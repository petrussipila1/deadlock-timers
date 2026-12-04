"""Platform-free controller: actions in, view model out.

The Tk overlay (overlay.py) only renders `App.view()` and forwards hotkey
actions to `App.handle()`. Everything here is testable under plain python and
is driven by full simulated matches in tests/test_app.py.
"""
import json
import math
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

from . import attention, relevance
from .engine import Engine
from .failures import NullLog
from .routes import NAMES, UNITS_PER_M, HealTracker, RouteTracker, plan_route, stop_meta

APP_POLICY = {
    "version": "2026-11-28b",
    "max_rows": 9,
    "show_once_within_s": 90,        # one-shot milestones appear this long before
    "toast_s": 4.0,                  # how long an alert / action message stays
    "max_toasts": 3,
    "confirm_s": 2.0,                # quit / mid-match clock reset need a 2nd press within this
    "my_camps_radius": 4200.0,       # camps this close to your lane anchor count as "yours"
    "route_next_n": 3,
    "route_collapse_after_s": 840,   # after 14:00 the route shrinks to one line
    "new_match_drop_s": 120,         # clock jumped back by more than this to < 120 s => new match
    "session_max_age_s": 75 * 60,
    "session_drift_s": 90,           # restored session must agree with the clock within this
    "session_save_every_s": 30,
    "silence_lost_after_s": 30,      # HUD clock lost this long (menus/queue): no alerts
    # ---- auto-marks from the detector (player feedback: the overlay keeps up by itself; hotkeys = override).
    # Confidence floors per event source (detect/income.py + detect/objectives.py set the values):
    "auto_camp_conf": 0.38,          # camp_cleared (your position + soul income): fit 0.5-1, x0.8 next to a
                                     # lane path -> 0.38 keeps in-range clears beside a lane (the first small
                                     # camps all are), drops only edge-of-range fits there
    "auto_icon_conf": 0.5,           # camp_icon_cleared (minimap icon vanished, anyone's clear): capped at 0.5
    "auto_box_conf": 0.1,            # crate/tough-crate events (soul gain next to a box that is UP per its
                                     # spawn group; 0.12-1 by distance). Was 0.3: real breaks beside the lane
                                     # score 0.12-0.2 and were dropped -> "route doesn't update after
                                     # collecting". A wrong take only hides a stop; Undo restores it.
    "auto_box_position_only": "trip",  # buff-box events are position-only (no souls): they count only for a
                                     # stop of the CURRENT trip (walking past other statues takes nothing)
    "auto_mid_conf": 0.6,            # Mid Boss cooldown icon appeared: 0.9 with a known kill time
    "auto_rift_conf": 0.4,           # Rift marker change (experimental detector, reports 0.4)
    "auto_same_s": 30,               # manual + auto of the same camp/objective this close = ONE mark (replace)
    "auto_mid_same_s": 20,           # Mid Boss: auto vs an existing mark this close = the same kill
    "auto_box_radius": 150.0,        # box event (the breakable's own position) -> the stop that owns a box
                                     # within this (world units)
    "auto_future_s": 5,              # events stamped later than now + this are ignored (clock mismatch)
    "spawn_flash_s": 2.0,            # minimap camp marker: green flash this long after it respawns
}

KIND_OF_RULE = {"small": "weak", "medium": "medium", "large": "strong", "sinner": "vault"}
RULE_OF_KIND = {v: k for k, v in KIND_OF_RULE.items()}


def fmt(s):
    """Countdowns: round UP, so 0:00 only shows once the event has happened."""
    s = max(0, int(math.ceil(s - 1e-6)))
    return f"{s // 60}:{s % 60:02d}"


def fmt_clock(s):
    """Match clock / absolute times: floor, exactly like the HUD shows it."""
    s = max(0, int(math.floor(s)))
    return f"{s // 60}:{s % 60:02d}"


def pretty(name, keep_digits=False):
    for junk in ("_camp", "_neutrals", "_vault"):
        name = name.replace(junk, "")
    if not keep_digits:
        name = name.rstrip("0123456789_")
        for junk in ("_01", "_02", "_03", "_1", "_2", "_3"):
            name = name.replace(junk, "")
    name = name.replace("_0", " ").replace("_", " ")
    return " ".join(name.split())


def display_names(camps):
    """Unique short names: 'plaza rink 1' / 'plaza rink 3' only where needed."""
    short = [pretty(c["name"]) for c in camps]
    return {c["name"]: (pretty(c["name"], keep_digits=True) if short.count(s) > 1 else s)
            for c, s in zip(camps, short)}


@dataclass
class Setup:
    hero: str = ""
    team: int = 0
    lane: str = "Broadway"
    enemies: list = field(default_factory=list)


@dataclass
class View:
    header: str
    health: list
    toast: list         # texts (newest last)
    rows: list          # (text, level) level in {"normal","warn","soon","dim"}
    route: list
    intel: list
    map: dict
    hidden: bool
    alerts: list        # new Alert objects this tick (overlay speaks them)
    clicks: int = 0     # successful marks this tick (overlay plays a confirmation tick)
    items: list = field(default_factory=list)   # structured rows: dict(label, unverified, time, level)
    clock: str = ""     # "23:34" ("" when unknown)
    source: str = ""    # clock state: locked / searching / lost / paused / manual
    toast_kinds: list = field(default_factory=list)   # parallel to toast: "alert" | "info"
    intel_obj: object = None   # structured intel.Intel (renderers that draw chips use this)
    build: list = field(default_factory=list)   # compact build lines for the card
    move: str = ""             # the strategist's one "next move" line (often empty)
    camp_map: dict = field(default_factory=dict)   # {"team", "camps": [...]} camps on a respawn timer (minimap)
    # ---- card attention (attention.card_view fills these on View.card; the full view leaves them empty)
    card: object = None        # the filtered View the in-game card renders (None = render this one)
    accent: tuple = None       # the ONE element allowed amber/green: ('toast', i) | ('row', i) | ('move',) ...
    compact: bool = False      # nothing actionable: the card is just a small clock line
    shop_open: bool = False    # the in-game shop is open (build section + rings)
    nudge: str = ""            # "Can afford X - shop" (<= 20 s, once per change)
    next_item: str = ""        # "Next: X · 680 to go" (one dim line outside the shop)
    card_lines: int = 0        # text lines on the card (attention metric)
    shop: dict = field(default_factory=dict)       # {"open", "tab", "picks": [...], "rings": [...]} for the ring layer
    shop_list: list = field(default_factory=list)  # card only: shop_list.build rows while the shop is open


class App:
    def __init__(self, clock, policy, gamedata, grid=None, intel=None, log=None, pol=APP_POLICY,
                 wall=time.monotonic, mute=(), session_path=None, epoch=time.time):
        self.clock, self.policy, self.gd, self.grid = clock, policy, gamedata, grid
        self.wall, self.epoch = wall, epoch
        self.intel_svc, self.log, self.pol = intel, log or NullLog(), pol
        self.mute = set(mute)
        self._apply_mute()
        self.engine = Engine(policy, log=self.log)
        self.setup = None
        self.tracker = None
        self.intel = None
        self.my_camps = {}           # rule id -> [camp dicts] nearest first
        self.camp_names = {}         # raw camp name -> display name
        self.undo_stack = []
        self.hidden = False
        self.show_map = True
        self.box_view = "chain"      # config box_view: chain (default) | route | nearby | off (BOX_VIEWS)
        self.health = {}             # key -> message (persistent warnings)
        self.toasts = []             # [expires_wall, text]
        self._confirm = {}           # action -> wall time of first press
        self.quit_requested = False
        self.setup_requested = False
        self._lock = threading.Lock()
        self._intel_gen = 0
        self._last_now = None
        self._clicks = 0
        self.session_path = Path(session_path) if session_path else None
        self._restored = None
        self._pending_session_check = None
        self._last_save = -1e9
        self.auto_detect = True        # apply MatchDetector results (control center can turn off)
        self.detector_active = False   # set by the overlay once a MatchDetector is running
        self._manual_lock = False      # user set the match by hand: detection stops overriding it
        self._det_seq = None
        self.enemy_team = []           # all detected enemy heroes (for team-wide intel)
        self.team_svc = None           # teamintel.TeamIntelService (set by the overlay)
        self.team_intel = None
        self.build_plan = None
        self._team_key = None
        self._team_gen = 0
        self._plan_key = None
        self._det = {}                 # last detector state
        self.strategist = None         # strategy.Strategist (set by the overlay)
        self.build_finder = None       # buildfinder.BuildFinder (set by the overlay)
        self.best_builds = None
        self._finder_key = None
        self.min_badge = None
        self.briefing = None           # strategy.Briefing for the control center
        self.lane_curves = None
        self._brief_key = None
        self._brief_at = -1e9
        self._curves_key = None
        self._auto_seen = set()        # detector events already applied (type, camp/x, at)
        self._auto = set()             # (rule, mark tuple) placed by the detector
        self._guessed = set()          # (rule, mark tuple) manual marks whose camp is _pick_camp's guess
        self._quiet = set()            # (rule, spawn_at rounded) - others' clears: row only, never audio
        # ---- relevance model (relevance.py): one price for sound / card row / minimap dial per timer
        self.rel_pol = relevance.RELEVANCE_POLICY
        self.rel = relevance.Model(self.rel_pol)
        self.cue_budget = relevance.CueBudget(self.rel_pol)
        self.income = relevance.IncomeMeter(self.rel_pol)
        self._dec = {}                 # (rule, label, spawn_at rounded) -> Decision, this tick
        self._cued = {}                # instance -> cues played (late game: one per instance)
        self.why_sound = []            # recent sound verdicts (control center "Why this is shown")
        self._camps_by_name = {c["name"]: c for c in gamedata.get("camps", [])}
        self._all_names = None
        self.coach = None              # CoachSession (set by the overlay when coach mode is on)
        self.last_move = ""
        self.last_move_kind = ""
        # ---- card attention (attention.py) + shop view
        self.attn_pol = attention.ATTENTION_POLICY
        self.attn_mem = attention.new_memory()
        self.key_attempt_wall = None   # numpad key pressed while NumLock was off (overlay polls key state)
        self.advisor = None            # situational.SituationalAdvisor (optional; set by the overlay)
        self.ability_advisor = None    # abilities.AbilityAdvisor (optional; set by the overlay)
        self.ability_rec = None        # latest recommend() result for this hero + lane opponents
        self._ability_key = None
        self._picks_key, self._picks = None, []
        self._plan_cands = None        # ranked candidates of build_plan (the shop buy order re-plans with them)

    def _apply_mute(self):
        for rid, r in self.policy["rules"].items():
            if "_silent_default" not in r:
                r["_silent_default"] = bool(r.get("silent", False))
            r["silent"] = True if rid in self.mute else r["_silent_default"]

    def set_mute(self, rule_ids):
        """Live change of muted callouts (control center)."""
        self.mute = {r for r in rule_ids if r in self.policy["rules"]}
        self._apply_mute()

    # ---------------------------------------------------------------- setup
    def apply_setup(self, setup, async_intel=True):
        """Plan route + camps for lane/side; fetch intel (background). Re-applying with
        the same lane and team (e.g. to add an enemy) keeps route progress."""
        same_route = (self.setup is not None and self.tracker is not None
                      and (setup.lane, setup.team) == (self.setup.lane, self.setup.team)
                      and self.tracker.plan.scope == self._box_scope())
        self.setup = setup
        self.health.pop("setup", None)
        if not same_route:
            try:
                plan = plan_route(self.gd, setup.lane, setup.team, grid=self.grid, scope=self._box_scope())
                self.tracker = RouteTracker(plan)
                self._compute_my_camps(plan.anchor, setup.team)
                self.health.pop("route", None)
            except Exception as e:   # bad lane / data -> overlay keeps working without routes
                self.tracker = None
                self.health["route"] = "ROUTE FAILED (logged)"
                self.log.record("app", "route_failed", error=repr(e)[:300])
            self.undo_stack = [u for u in self.undo_stack if u[0] != "box"]
            self._restore_route_state()
        self._start_intel(setup, async_intel)
        self._update_team_intel()
        self._update_best_builds()

    def _start_intel(self, setup, async_intel):
        self.health.pop("intel", None)
        self._intel_gen += 1
        gen = self._intel_gen
        with self._lock:
            self.intel = None
        if not (self.intel_svc and setup.hero):
            return
        hid = self.intel_svc.hero_id(setup.hero)
        if hasattr(self.intel_svc, "resolve"):
            eids, unknown = self.intel_svc.resolve([e for e in setup.enemies if e])
        else:
            pairs = [(e, self.intel_svc.hero_id(e)) for e in setup.enemies if e]
            eids, unknown = [i for _, i in pairs if i], [e for e, i in pairs if not i]
        bad = ([f"hero '{setup.hero}'"] if hid is None else []) + [f"enemy '{u}'" for u in unknown]
        if bad:
            self.health["intel"] = "UNKNOWN " + ", ".join(bad)
        if hid is None:
            return
        cb = lambda r, g=gen: self._set_intel(r, g)  # noqa: E731
        if async_intel:
            self.intel_svc.analyze_async(hid, eids, cb)
        else:
            cb(self.intel_svc.analyze(hid, eids))

    def _set_intel(self, result, gen=None):
        with self._lock:
            if gen is None or gen == self._intel_gen:      # drop results of superseded setups
                self.intel = result

    def _compute_my_camps(self, anchor, team):
        self.my_camps, self.camp_names = {}, {}
        for rid, kind in KIND_OF_RULE.items():
            cs = [c for c in self.gd.get("camps", []) if c["kind"] == kind
                  and (c.get("side") in (str(team), "contested"))
                  and math.hypot(c["x"] - anchor[0], c["y"] - anchor[1]) <= self.pol["my_camps_radius"]]
            cs.sort(key=lambda c: math.hypot(c["x"] - anchor[0], c["y"] - anchor[1]))
            self.my_camps[rid] = cs
        all_mine = [c for cs in self.my_camps.values() for c in cs]
        self.camp_names = display_names(all_mine)

    def swap_data(self, gamedata, policy, intel=None):
        """Hot-swap game data after a patch (call on the UI thread). Marks survive."""
        self.gd = gamedata
        self.policy.clear()
        self.policy.update(policy)
        self._apply_mute()
        if intel is not None:
            self.intel_svc = intel
        if self.setup:
            old_tracker, old, self.setup = self.tracker, self.setup, None
            self._restored = None
            self.apply_setup(old)
            if old_tracker is not None and self.tracker is not None:   # keep live box progress
                self._carry_route_state(old_tracker, self.tracker)
        self._toast(f"Game data updated to v{gamedata.get('client_version')}")

    def _box_scope(self):
        """Which boxes the tracker knows: the planned-trip view keeps your lane corridor; the views that
        follow you (chain / nearby) know every box on the map, so any box you break opens them and is logged."""
        return "lane" if self.box_view == "route" else "map"

    def set_box_view(self, view):
        """Switch the box view; re-plan (keeping claimed boxes) when it needs another box scope."""
        old_scope, self.box_view = (self.tracker.plan.scope if self.tracker else None), view
        if self.tracker is None or self.setup is None or old_scope == self._box_scope():
            return
        try:
            new = RouteTracker(plan_route(self.gd, self.setup.lane, self.setup.team, grid=self.grid,
                                          scope=self._box_scope()))
        except Exception as e:             # keep the old tracker: a view switch must not lose boxes
            self.log.record("app", "route_failed", error=repr(e)[:300], scope=self._box_scope())
            return
        self._carry_route_state(self.tracker, new)
        self.tracker = new

    @staticmethod
    def _carry_route_state(old, new, tol=60.0):
        """Map taken/skipped stops onto the new plan by position (ids may change)."""
        def match(s):
            best = min(new.plan.stops, key=lambda n: math.hypot(n.x - s.x, n.y - s.y), default=None)
            return best if best and math.hypot(best.x - s.x, best.y - s.y) <= tol else None
        by_id = {s.id: s for s in old.plan.stops}
        claims = [(by_id[sid].x, by_id[sid].y, t) for sid, t in old.taken_at.items() if sid in by_id]
        claims += getattr(old, "orphan_taken", [])        # claims the previous plan had no stop for
        new.orphan_taken = []
        for x, y, t in claims:
            m = match(type("P", (), {"x": x, "y": y})())
            if m:
                new.taken_at[m.id] = max(t, new.taken_at.get(m.id, t))
            else:                                       # e.g. map -> lane scope: kept for the way back
                new.orphan_taken.append((x, y, t))
        new.queue = [s for s in new.queue if s.id not in new.taken_at]

    # ------------------------------------------------------------ match life
    def apply_detection(self, st):
        """Fold a MatchDetector.state() into the match setup (UI thread). Manual setups win
        until the next match; a detected lane swap re-plans the route and refreshes intel."""
        if not st or not self.auto_detect:
            return
        self._det = st
        self._update_build()
        self._auto_track(st)
        if st.get("seq") == self._det_seq:
            return
        self._det_seq = st.get("seq")
        self.enemy_team = list(st.get("enemies") or self.enemy_team)
        if self._manual_lock:
            self._update_team_intel()
            return
        cur = self.setup or Setup()
        hero = st.get("my_hero") or cur.hero
        team = st.get("team") if st.get("team") in (0, 1) else cur.team
        lane = st.get("lane") or cur.lane
        enemies = list(st.get("enemy_laners") or cur.enemies)
        new = Setup(hero, team, lane, enemies)
        if (new.hero, new.team, new.lane, list(new.enemies)) == (cur.hero, cur.team, cur.lane, list(cur.enemies)):
            self._update_team_intel()          # enemy team may have grown even if the setup didn't change
            return
        lane_swap = self.setup is not None and cur.lane and lane != cur.lane and cur.hero == hero
        self.apply_setup(new)
        team_name = ("Hidden King", "Archmother")[team]
        self._toast(f"Lane swap detected: now {lane}" if lane_swap else
                    f"Detected: {hero or '?'} \u00b7 {team_name}" + (f" \u00b7 {lane}" if lane else ""))
        self.log.record("app", "detection_applied", hero=hero, team=team, lane=lane, enemies=enemies,
                        lane_swap=bool(lane_swap))

    # ------------------------------------------------------------ build brain
    def _hid(self, name):
        for h in self.gd.get("heroes", []):
            if name and h["name"].lower() == str(name).lower():
                return h["id"]
        return None

    def _update_best_builds(self):
        """Highest-WR builds for your hero (statistically gated; cached, background)."""
        if self.build_finder is None or not self.setup or not self.setup.hero:
            return
        hid = self._hid(self.setup.hero)
        key = (hid, self.min_badge)
        if hid is None or key == self._finder_key:
            return
        self._finder_key = key
        with self._lock:
            self.best_builds = None

        def done(res, k=key):
            with self._lock:
                if k == self._finder_key:
                    self.best_builds = res
        self.build_finder.find_async(hid, done, min_badge=self.min_badge)

    def _update_abilities(self):
        """Ability order for this hero vs its lane opponents (cached on disk; async, never the UI thread)."""
        if self.ability_advisor is None or not self.setup or not self.setup.hero:
            return
        key = (self.setup.hero, tuple(sorted(e for e in self.setup.enemies if e)),
               tuple(sorted(self.enemy_team)), self.min_badge)
        if key == self._ability_key:
            return
        self._ability_key = key
        with self._lock:
            self.ability_rec = None              # never show the previous hero's / laner's order

        def done(rec, k=key):
            with self._lock:
                if k == self._ability_key:
                    self.ability_rec = rec
        try:
            self.ability_advisor.recommend_async(self.setup.hero, list(key[1]), list(key[2]), self.min_badge, done)
        except Exception as e:
            self.log.record("app", "abilities_failed", error=repr(e)[:300])

    def _ability_line(self):
        try:
            from .abilities import card_line
            with self._lock:
                rec = self.ability_rec
            return card_line(rec)
        except Exception:
            return ""

    def _forget_match_intel(self):
        """Drop team intel + build plan (and their cache keys): they were computed for another hero /
        enemy team. Shown nothing (next item, rings) beats shown the previous match's item."""
        with self._lock:
            self.team_intel = None
            self.build_plan = None
        self._team_key = None
        self._team_gen += 1                    # a late answer for the old key is dropped
        self._plan_key = None
        self._picks_key, self._picks = None, []
        self._plan_cands = None

    def _update_team_intel(self):
        """Team-wide intel whenever hero / enemy team / laners change (cached; async)."""
        self._update_abilities()
        if self.team_svc is None or not self.setup or not self.setup.hero:
            return
        hid = self._hid(self.setup.hero)
        if self._team_key is not None and self._team_key[0] != hid:
            self._forget_match_intel()         # hero changed: the old hero's intel would rank this one's items
        enemies = [i for i in (self._hid(e) for e in self.enemy_team) if i]
        laners = [i for i in (self._hid(e) for e in self.setup.enemies) if i]
        key = (hid, tuple(sorted(enemies)), tuple(sorted(laners)))
        if hid is None or not enemies or key == self._team_key:
            return
        self._team_key = key
        self._team_gen += 1
        gen = self._team_gen
        enemy_items = {self._hid(k): v for k, v in (self._det.get("enemy_items") or {}).items() if self._hid(k)}

        def done(res, g=gen):
            with self._lock:
                if g == self._team_gen:
                    self.team_intel = res
                    self._plan_key = None                 # re-plan with the new ranking
        self.team_svc.analyze_async(hid, enemies, done, laner_ids=laners, enemy_items=enemy_items or None,
                                    match_time_s=self.clock.read())

    def _update_build(self):
        """Exact spike plan from detected souls + items (cheap; only when inputs change)."""
        with self._lock:
            ti = self.team_intel
        if ti is None or not self.setup or not self.setup.hero:
            return
        det = self._det
        souls, items = det.get("my_souls"), det.get("my_items")
        now = self.clock.read()
        key = (souls, tuple(items or ()), id(ti), self.setup.hero)
        if key == self._plan_key:
            return
        self._plan_key = key
        try:
            from . import buildplan as bp
            t = now or 0.0
            cands = bp.rank_candidates(self.gd, team=ti)
            self.build_plan = bp.plan(self.setup.hero, bp.Obs(list(items), t) if items is not None else None,
                                      bp.Obs(int(souls), t) if souls is not None else None, self.gd,
                                      cands, match_time_s=now)
            self._plan_cands = cands
        except Exception as e:
            self.log.record("app", "build_plan_failed", error=repr(e)[:300])

    # ------------------------------------------------------------- strategy
    def _update_briefing(self, force=False):
        """Pre-match/early briefing (local; lane curves arrive in the background)."""
        st = self.strategist
        if st is None or not self.setup or not self.setup.hero:
            return
        with self._lock:
            ti, curves = self.team_intel, self.lane_curves
        key = (self.setup.hero, self.setup.team, self.setup.lane, tuple(self.setup.enemies),
               tuple(self.enemy_team), id(ti), id(curves))
        w = self.wall()
        if not force and (key == self._brief_key or w - self._brief_at < 5):
            return
        self._brief_key, self._brief_at = key, w
        self._fetch_curves()
        try:
            from . import strategy
            ctx = strategy.MatchContext(self.setup.hero, self.setup.team, self.setup.lane,
                                        (self._det or {}).get("ally_laner"), list(self.setup.enemies),
                                        list(self.enemy_team), ti, self._intel_snapshot(), self.build_plan, curves)
            self.briefing = st.briefing(ctx)
        except Exception as e:
            self.log.record("app", "briefing_failed", error=repr(e)[:300])

    def _fetch_curves(self):
        hid = self._hid(self.setup.hero)
        eids = [i for i in (self._hid(e) for e in self.setup.enemies) if i]
        key = (hid, tuple(eids))
        api = getattr(self.intel_svc, "api", None)
        if hid is None or not eids or api is None or key == self._curves_key:
            return
        self._curves_key = key

        def run():
            try:
                from . import strategy
                names = {h["id"]: h["name"] for h in self.gd.get("heroes", [])}
                curves = strategy.fetch_lane_curves(api, hid, eids, names=names)
                with self._lock:
                    self.lane_curves = curves
            except Exception as e:
                self.log.record("app", "lane_curves_failed", error=repr(e)[:200])
        threading.Thread(target=run, daemon=True, name="lane-curves").start()

    def _next_move(self, now):
        st = self.strategist
        if st is None or now is None or not self.setup:
            return None
        det = self._det or {}
        try:
            from . import strategy
            trip = self._shown_trip(now)
            box = ({"value": sum(x.value for x in trip), "eta_s": self.tracker.plan.eta_s(trip), "stops": len(trip)}
                   if trip else None)
            m = st.next_move(strategy.LiveState(
                match_time=now, souls=det.get("my_souls"), souls_at=det.get("my_souls_at", now),
                owned=det.get("my_items"), plan=self.build_plan, upcoming=self._card_worthy(now),
                lane=self.setup.lane, team=self.setup.team, hero=self.setup.hero, box_trip=box))
            self.last_move_kind = getattr(m, "kind", "") if m is not None else ""
            return m.text if m is not None else None
        except Exception as e:
            self.log.record("app", "next_move_failed", error=repr(e)[:200])
            return None

    def _build_card_lines(self):
        """At most two compact lines for the in-game card (no alerts: attention budget)."""
        p = self.build_plan
        out = []
        if p is None or not getattr(p, "ok", False):
            p = None
        if p is not None and p.target:
            tg = p.target
            buy = ", ".join(getattr(s, "name", str(s)) for s in (p.buy_now or [])[:2])
            out.append(f"{tg['cat'].title()} {tg['threshold'] / 1000:g}k spike \u00b7 "
                       + (f"buy {buy}" if buy else f"{p.eta_souls:,} souls to go"))
            if buy and p.eta_souls:
                out.append(f"{p.eta_souls:,} more souls after that")
        elif p is not None and getattr(p, "next_buys", None):
            out.append("Next: " + ", ".join(getattr(s, "name", str(s)) for s in p.next_buys[:2]))
        with self._lock:
            ti, bb = self.team_intel, self.best_builds
        if ti is not None and getattr(ti, "team_counters", None):
            names = [getattr(c, "name", str(c)) for c in ti.team_counters[:3]]
            out.append("Counters: " + ", ".join(names))
        out = out[:3]
        from .buildfinder import card_line
        line = card_line(bb)
        if line:
            out.append(line)
        return out

    def manual_setup(self, setup):
        """Setup entered by the user: wins over detection until the next match."""
        self._manual_lock = True
        self.apply_setup(setup)

    def new_match(self, reason):
        """Reset per-match state. Returns a snapshot that `undo` can restore."""
        snap = {"engine": self.engine, "tracker": self.tracker, "undo": self.undo_stack,
                "last_now": self._last_now,
                "auto": (self._auto, self._guessed, self._quiet),   # mark provenance: undo must bring it back
                "intel": (self.team_intel, self.build_plan, self._team_key, list(self.enemy_team))}
        self.engine = Engine(self.policy, log=self.log)
        self.undo_stack = []
        if self.tracker is not None:
            self.tracker = RouteTracker(self.tracker.plan)
        self._restored = None
        self._last_now = None
        self._manual_lock = False
        self._det_seq = None
        self.enemy_team = []
        self._auto_seen = self._event_keys(self._det)   # old-match events must not mark the new match
        self._auto, self._guessed, self._quiet = set(), set(), set()
        self.cue_budget.reset()
        self.income = relevance.IncomeMeter(self.rel_pol)
        self._dec, self._cued, self.why_sound = {}, {}, []
        self._crowd, self._sounded = {}, {}         # crowding verdicts + what already sounded (rel-2)
        self._presence = None                       # rel-3: in your lane until the minimap says otherwise
        if self.coach is not None:
            self.coach.match_ended(reason)
        if self.strategist is not None:
            self.strategist.reset()
        self.briefing, self._brief_key = None, None
        self._forget_match_intel()             # last match's enemies / plan must not drive this match's picks
        self.attn_mem = attention.new_memory()
        if self.setup is not None and not (self.auto_detect and self.detector_active):
            self.health["setup"] = "SETUP IS FROM LAST MATCH - Ctrl+Alt+O"
        self.log.record("app", "new_match", reason=reason)
        self._toast("New match - timers reset")
        self.save_session()
        return snap

    # -------------------------------------------------------------- actions
    def handle(self, action):
        now = self.clock.read()
        name, _, arg = action.partition(":")
        if name == "kill":
            self._kill(arg, now)
        elif name == "box":
            self._box(arg, now)
        elif name == "undo":
            self._undo(now)
        elif name == "clock":
            self._clock(arg, now)
        elif name == "setup":
            self.setup_requested = True
        elif name == "hide":
            self.hidden = not self.hidden
        elif name == "map":
            self.show_map = not self.show_map
        elif name == "quit":
            if self._confirmed("quit"):
                self.quit_requested = True
            else:
                self._toast("Press quit again to exit")
        else:
            self.log.record("app", "unknown_action", action=action)

    def _confirmed(self, key):
        t = self.wall()
        if t - self._confirm.get(key, -1e9) <= self.pol["confirm_s"]:
            self._confirm.pop(key, None)
            return True
        self._confirm[key] = t
        return False

    def _clock(self, arg, now):
        if arg == "start":
            if now is not None and now > 60 and not self._confirmed("clock:start"):
                self._toast(f"Clock is {fmt_clock(now)} - press again to reset to 0:00 (new match)")
                return
            prev_wall = self.wall()
            self.clock.start()
            snap = self.new_match("clock:start")
            self.undo_stack.append(("reset", now, prev_wall, snap))   # one undo restores everything
            self._toast("Clock set to 0:00")
            return
        ds = float(arg)
        if now is None:                       # nudging an unset clock starts it at that time
            self.clock.start()
            self.clock.nudge(max(0.0, ds))
            self._toast(f"Clock started at {fmt_clock(max(0.0, ds))}")
        else:
            self.clock.nudge(ds)
            self._toast(f"Clock {ds:+.0f}s -> {fmt_clock(self.clock.read())}")
        self.undo_stack.append(("clock", now, self.wall()))

    def _kill(self, rid, now):
        if now is None:
            self._toast("Set the clock first (Ctrl+Alt+Home at 0:00)")
            self.log.record("app", "mark_without_clock", rule=rid)
            return
        if rid not in self.policy["rules"]:
            self._toast(f"Unknown timer '{rid}' (check hotkey config)")
            self.log.record("engine", "unknown_rule", rule_id=rid)
            return
        label = self.policy["rules"][rid]["label"]
        verb = "announced" if self.policy["rules"][rid]["kind"] == "window" else "marked"
        old = self._recent_auto(rid, now)
        if old is not None:            # the detector already marked this clear: the key press replaces it
            self._remove_mark(rid, old)
            new = self._add_mark(rid, now, old[1], old[2])
            self.undo_stack.append(("replace", rid, new, old))
            self._clicks += 1
            self._toast(f"{label}{' ' + old[1] if old[1] else ''} {verb} @ {fmt_clock(now)} (replaced auto)")
            self.save_session()
            return
        camp = self._pick_camp(rid, now)
        raw = camp["name"] if camp else None
        name = self.camp_names.get(raw) if raw else None
        tup = self._add_mark(rid, now, name, raw)
        if raw:
            self._guessed.add((rid, tup))
        self.undo_stack.append(("mark", rid, tup))
        self._clicks += 1
        self._toast(f"{label}{' ' + name if name else ''} {verb} @ {fmt_clock(now)}")
        self.save_session()

    # ------------------------------------------------------------ auto marks
    def _add_mark(self, rid, t, name=None, raw=None):
        """Engine mark kept in time order (Mid Boss escalation counts kills in order). -> mark tuple."""
        self.engine.mark(rid, t, name=name, raw=raw)
        ms = self.engine.marks[rid]
        tup = ms[-1]
        ms.sort(key=lambda m: m[0])
        return tup

    def _remove_mark(self, rid, tup):
        ms = self.engine.marks.get(rid, [])
        if tup in ms:
            ms.remove(tup)
        self._auto.discard((rid, tup))
        self._guessed.discard((rid, tup))
        return tup

    def _respawn(self, rid, i=0):
        r = self.policy["rules"].get(rid, {}).get("respawn", 0)
        return r[min(i, len(r) - 1)] if isinstance(r, (list, tuple)) else r

    def _same_s(self, rid):
        return self.pol["auto_mid_same_s"] if rid == "mid" else self.pol["auto_same_s"]

    def _recent_auto(self, rid, now):
        """Latest detector mark of this rule within auto_same_s before now (a key press for the same
        clear replaces it instead of double-marking)."""
        best = None
        for m in self.engine.marks.get(rid, []):
            if (rid, m) in self._auto and -self.pol["auto_future_s"] <= now - m[0] <= self._same_s(rid):
                if best is None or m[0] > best[0]:
                    best = m
        return best

    def camp_display(self, raw):
        if raw in self.camp_names:
            return self.camp_names[raw]
        if self._all_names is None or self._all_names[0] is not self.gd:
            self._all_names = (self.gd, display_names(self.gd.get("camps", [])))
        return self._all_names[1].get(raw) or pretty(str(raw))

    @staticmethod
    def _event_keys(st):
        st = st or {}
        keys = {(e.get("type"), e.get("camp"), e.get("at")) for e in st.get("camp_events") or []}
        keys |= {("box", e.get("x"), e.get("y"), e.get("at")) for e in st.get("box_events") or []}
        keys.add(("mid", None, st.get("midboss_killed_at")))
        keys.add(("rift", None, st.get("rift_announced_at")))
        return keys

    def _auto_track(self, st):
        """Fold NEW detector events into marks / box progress (each event once, by (type, camp, at))."""
        now = self.clock.read()
        if now is None:
            return
        try:
            for e in st.get("camp_events") or []:
                key = (e.get("type"), e.get("camp"), e.get("at"))
                if key not in self._auto_seen:
                    self._auto_seen.add(key)
                    if self._valid_at(e.get("at"), now, e):
                        self._auto_camp(e, now)
            for e in st.get("box_events") or []:
                key = ("box", e.get("x"), e.get("y"), e.get("at"))
                if key not in self._auto_seen:
                    self._auto_seen.add(key)
                    if self._valid_at(e.get("at"), now, e):
                        self._auto_box(e, now)
            self._auto_arrive(st, now)
            for rid, at_key, conf_key in (("mid", "midboss_killed_at", "midboss_conf"),
                                          ("rift", "rift_announced_at", "rift_conf")):
                at = st.get(at_key)
                key = (rid, None, at)
                if at is None or key in self._auto_seen:
                    continue
                self._auto_seen.add(key)
                if (st.get(conf_key) or 0) >= self.pol[f"auto_{rid}_conf"] and self._valid_at(at, now, {"type": rid}):
                    self._auto_objective(rid, float(at), now)
        except Exception as ex:          # detection is a bonus: never cost a tick
            self.log.record("app", "auto_track_failed", error=repr(ex)[:300])

    def _valid_at(self, at, now, e):
        if not isinstance(at, (int, float)) or at < 0 or at > now + self.pol["auto_future_s"]:
            self.log.record("app", "auto_event_bad_time", type=e.get("type"), at=at, now=now)
            return False
        return True

    def _auto_camp(self, e, now):
        rid = RULE_OF_KIND.get(e.get("kind"))
        raw = e.get("camp")
        if rid not in self.policy["rules"] or not raw:
            return
        icon = e.get("type") == "camp_icon_cleared"
        if (e.get("confidence") or 0) < self.pol["auto_icon_conf" if icon else "auto_camp_conf"]:
            self.log.record("app", "auto_camp_low_conf", camp=raw, type=e.get("type"), conf=e.get("confidence"))
            return
        at = float(e["at"])
        ms = self.engine.marks.get(rid, [])
        if any(m[2] == raw and m[0] > at - self._respawn(rid) for m in ms):
            return                         # already on a timer (or marked by hand): nothing to add
        label = self.policy["rules"][rid]["label"]
        name = self.camp_display(raw)
        mine = {c["name"] for c in self.my_camps.get(rid) or []}
        guess = next((m for m in sorted(ms, key=lambda m: -m[0]) if (rid, m) in self._guessed
                      and abs(m[0] - at) <= self.pol["auto_same_s"] and (not icon or raw in mine)), None)
        if guess is not None:              # your key press, but the camp was a guess: the detector knows which
            self._remove_mark(rid, guess)
            new = self._add_mark(rid, guess[0], name, raw)
            self.undo_stack = [("mark", rid, new) if (u[0] == "mark" and len(u) > 2 and u[2] == guess) else u
                               for u in self.undo_stack]
            self._toast(f"Auto: your {label} mark is {name}")
            self.log.record("app", "auto_camp_relabel", rule=rid, camp=raw, at=at, mark_at=guess[0])
            self.save_session()
            return
        tup = self._add_mark(rid, at, name, raw)
        self._auto.add((rid, tup))
        if icon:                           # someone else's clear: a quiet row, never a callout
            self._quiet.add((rid, round(at + self._respawn(rid), 1)))
        self.undo_stack.append(("mark", rid, tup))
        self._toast(f"Auto: {label} {name} {'seen cleared' if icon else 'cleared'} — Undo (Num0)")
        self.log.record("app", "auto_mark", rule=rid, camp=raw, at=at, type=e.get("type"), conf=e.get("confidence"))
        self.save_session()

    def _auto_objective(self, rid, at, now):
        if rid not in self.policy["rules"]:
            return
        if any(abs(m[0] - at) <= self._same_s(rid) for m in self.engine.marks.get(rid, [])):
            return                         # you already marked it (or the detector did)
        tup = self._add_mark(rid, at)
        self._auto.add((rid, tup))
        self.undo_stack.append(("mark", rid, tup))
        verb = "announced" if self.policy["rules"][rid]["kind"] == "window" else "killed"
        self._toast(f"Auto: {self.policy['rules'][rid]['label']} {verb} @ {fmt_clock(at)} — Undo (Num0)")
        self.log.record("app", "auto_mark", rule=rid, at=at)
        self.save_session()

    def _auto_box(self, e, now):
        if self.tracker is None or (e.get("confidence") or 0) < self.pol["auto_box_conf"]:
            return
        try:
            x, y = float(e["x"]), float(e["y"])
        except (KeyError, TypeError, ValueError):
            return
        position_only = e.get("kind") == "statue" or not e.get("gain")
        within = self._box_candidates(now) if position_only else None
        s = self.tracker.took_at(x, y, float(e["at"]), now, self.pol["auto_box_radius"], within=within)
        if s is None:   # failure-as-data: a break we could not pin on a box (no stop near / already down)
            self.log.record("app", "auto_box_unmatched", x=x, y=y, at=e["at"], kind=e.get("kind"),
                            scope=self.tracker.plan.scope, candidates=None if within is None else len(within))
            return
        self._box_taken(s, "auto_box", at=e["at"], conf=e.get("confidence"), kind=e.get("kind"))

    def _box_taken(self, s, how, **detail):
        self.undo_stack.append(("box", "auto"))
        # no pop-up: while chaining boxes the line itself updating is the feedback (a toast per box was
        # noise competing with real callouts). Num0 still undoes; the Health log keeps the row.
        self.log.record("app", how, stop=s.id, **detail)
        self.save_session()

    def _auto_arrive(self, st, now):
        """You stood at a stop of the current trip: it is visited, the route moves on (routes.arrive)."""
        if self.tracker is None:
            return
        mk = (st.get("marker") or {}).get("world")
        among = None if self.box_view == "route" else (self._shown_trip(now) if self.tracker.active(now) else [])
        s = self.tracker.arrive(tuple(mk[:2]) if mk else None, now, among)
        if s is not None:
            self._box_taken(s, "auto_box_arrived", at=round(now, 1))

    def _pick_camp(self, rid, now):
        """Nearest own camp of that kind that isn't already on a respawn timer
        (busy-ness tracked by unique raw camp id, not by display name)."""
        rule = self.policy["rules"].get(rid, {})
        resp = rule.get("respawn", 0)
        resp = resp[0] if isinstance(resp, (list, tuple)) else resp
        busy = {raw for t, _n, raw in self.engine.marks.get(rid, []) if raw and t + resp > now}
        for c in self.my_camps.get(rid) or []:
            if c["name"] not in busy:
                return c
        return None

    def _box(self, arg, now):
        if self.tracker is None:
            self._toast("No route - open setup (Ctrl+Alt+O)")
            return
        if now is None:
            self._toast("Set the clock first")
            return
        if arg not in ("took", "skip"):
            self._toast(f"Unknown box action '{arg}'")
            return
        s = self.tracker.took(now) if arg == "took" else self.tracker.skip(now)
        if s is None:
            first = min((st.first_s for st in self.tracker.plan.stops), default=180)
            self._toast("No boxes up yet" if now < first else "Route empty - waiting for respawns")
            return
        self.undo_stack.append(("box", arg))
        self._clicks += 1
        self._toast(f"{'Took' if arg == 'took' else 'Skipped'}: {s.label()}")
        self.save_session()

    def _undo(self, now):
        if not self.undo_stack:
            self._toast("Nothing to undo")
            return
        entry = self.undo_stack.pop()
        kind = entry[0]
        if kind == "mark":
            if len(entry) > 2:
                self._remove_mark(entry[1], entry[2])
            else:
                self.engine.undo(entry[1])
            self._toast(f"Undid {self.policy['rules'][entry[1]]['label']} mark")
        elif kind == "replace":         # key press that replaced a detector mark: back to the detector's
            rid, new, old = entry[1], entry[2], entry[3]
            self._remove_mark(rid, new)
            tup = self._add_mark(rid, old[0], old[1], old[2])
            self._auto.add((rid, tup))
            self._toast(f"Undid {self.policy['rules'][rid]['label']} mark (auto mark kept)")
        elif kind == "box":
            s = self.tracker.undo() if self.tracker else None
            self._toast(f"Undid box: {s.label() if s else '?'}")
        elif kind == "reset":
            prev, at, snap = entry[1], entry[2], entry[3]
            self.engine, self.tracker = snap["engine"], snap["tracker"]
            self.undo_stack = snap["undo"]
            if "auto" in snap:         # detector marks stay replaceable by a key press; others' clears stay quiet
                self._auto, self._guessed, self._quiet = snap["auto"]
            if "intel" in snap:        # an accidental reset must not cost the match's intel + plan
                with self._lock:
                    self.team_intel, self.build_plan = snap["intel"][0], snap["intel"][1]
                self._team_key, self.enemy_team = snap["intel"][2], snap["intel"][3]
                self._plan_key = self._picks_key = None
            self.health.pop("setup", None)
            if prev is not None:
                self.clock.set(prev + (self.wall() - at))
            self._last_now = self.clock.read()
            self._toast(f"Reset undone - clock {fmt_clock(self._last_now or 0)}")
        elif kind == "clock":
            prev, at = entry[1], entry[2]
            if prev is None:
                self._toast("Undo clock: clock unset is not possible - set it again")
            else:
                self.clock.set(prev + (self.wall() - at))
                self._toast(f"Clock restored to {fmt_clock(self.clock.read())}")
        self.save_session()

    def _toast(self, text, kind="info"):
        """kind 'alert' = budgeted callout (amber); 'info' = confirmation/status (muted)."""
        self.toasts.append([self.wall() + self.pol["toast_s"], text, kind])

    # --------------------------------------------------------------- session
    def save_session(self):
        """Persist marks + box progress so an overlay restart mid-match loses nothing."""
        if not self.session_path:
            return
        try:
            data = {"epoch": self.epoch(), "last_now": self.clock.read(),
                    "marks": {k: [list(m) for m in v] for k, v in self.engine.marks.items()},
                    "taken": self.tracker.taken_at if self.tracker else {},
                    # by position too: stop ids depend on the box scope (lane / map) and the data version
                    "taken_xy": ([[round(self.tracker._by_id[i].x, 1), round(self.tracker._by_id[i].y, 1), t]
                                  for i, t in self.tracker.taken_at.items() if i in self.tracker._by_id]
                                 if self.tracker else []),
                    "route": [self.setup.lane, self.setup.team] if self.setup else None}
            tmp = self.session_path.with_suffix(".tmp")
            tmp.write_text(json.dumps(data))
            tmp.replace(self.session_path)
        except Exception as e:
            self.log.record("app", "session_save_failed", error=repr(e)[:200])

    def load_session(self):
        """Restore a recent session; new-match detection clears it if the clock says otherwise."""
        if not self.session_path or not self.session_path.exists():
            return False
        try:
            data = json.loads(self.session_path.read_text())
            if self.epoch() - data["epoch"] > self.pol["session_max_age_s"]:
                return False
            for rid, ms in data["marks"].items():
                if rid in self.policy["rules"]:
                    self.engine.marks[rid] = [tuple(m) for m in ms]
            self._restored = data
            self._pending_session_check = data          # validated against the clock at first read
            self._last_now = data.get("last_now")
            self._restore_route_state()
            self._toast("Restored marks from the last session")
            return True
        except Exception as e:
            self.log.record("app", "session_load_failed", error=repr(e)[:200])
            return False

    def _check_session(self, now):
        """A restored session must belong to THIS match: the clock must have advanced
        by about the wall time since it was saved. Otherwise it's another match."""
        d = self._pending_session_check
        if d is None:
            return
        self._pending_session_check = None
        expected = (d.get("last_now") or 0) + (self.epoch() - d["epoch"])
        if d.get("last_now") is None or abs(now - expected) > self.pol["session_drift_s"]:
            self.engine = Engine(self.policy, log=self.log)
            if self.tracker is not None:
                self.tracker = RouteTracker(self.tracker.plan)
            self._restored = None
            self._last_now = None
            self.log.record("app", "session_discarded", now=now, expected=expected)
            self._toast("Saved marks were from another match - discarded")
            return
        for rid, ms in list(self.engine.marks.items()):            # nothing from the future
            self.engine.marks[rid] = [m for m in ms if m[0] <= now + 5]

    def _restore_route_state(self):
        d = self._restored
        if d and self.tracker and self.setup and d.get("route") == [self.setup.lane, self.setup.team]:
            if d.get("taken_xy") is not None:      # by position: survives a scope / data change
                for x, y, t in d["taken_xy"]:
                    best = min(self.tracker.plan.stops, key=lambda n: math.hypot(n.x - x, n.y - y), default=None)
                    if best is not None and math.hypot(best.x - x, best.y - y) <= 60.0:
                        self.tracker.taken_at[best.id] = t
            else:                                   # older session files: ids only
                ids = {s.id for s in self.tracker.plan.stops}
                for sid, t in d.get("taken", {}).items():
                    if int(sid) in ids:
                        self.tracker.taken_at[int(sid)] = t
            self.tracker.queue = [s for s in self.tracker.queue if s.id not in self.tracker.taken_at]

    # ----------------------------------------------------------------- view
    def view(self):
        now = self.clock.read()
        st = self.clock.status() if hasattr(self.clock, "status") else {"state": "manual"}
        health = list(self.health.values())
        state = st.get("state", "manual")
        # clock state lives in the header (status dot), not in the red "fix this" lines
        w = self.wall()
        clicks, self._clicks = self._clicks, 0
        if now is None:
            if self.coach is not None:
                self.coach.tick(self, None, state)
            self.toasts = [t for t in self.toasts if t[0] > w][-self.pol["max_toasts"]:]
            msg = {"searching": "Waiting for a match",          # plain words: the manual-clock key is
                   "lost": "Waiting for a match",               # in the control center, not on the card
                   "unsupported": "Street Brawl - timers off"}.get(state, "Waiting for a match")
            v = View(msg, health, [t[1] for t in self.toasts], [], [], self._intel_lines(), {},
                     self.hidden, [], clicks, [], "", state, [t[2] for t in self.toasts], self._intel_snapshot())
            v.card = self._card(v, None, w)
            return v
        self._check_session(now)
        last = self._last_now
        if last is not None and last > 300 and now < 120 and now < last - self.pol["new_match_drop_s"]:
            self.new_match(f"clock dropped {fmt_clock(last)} -> {fmt_clock(now)}")
        self._last_now = now
        if self.coach is not None:                  # silent: records only (never toasts / alerts)
            self.coach.tick(self, now, state)
        silent = state == "lost" and st.get("last_fix_age_s", 0) > self.pol["silence_lost_after_s"]
        self._roam(now)
        self._decide_all(now)
        alerts = [] if silent else self._spend_sound(now, [a for a in self.engine.tick(now) if self._audible(a)])
        self._update_briefing()
        if w - self._last_save >= self.pol["session_save_every_s"]:
            self._last_save = w
            self.save_session()
        if alerts:   # one merged line per tick so nothing simultaneous gets cut off
            self._toast(" | ".join(a.text() for a in alerts), "alert")
        self.toasts = [t for t in self.toasts if t[0] > w][-self.pol["max_toasts"]:]
        header = f"{fmt_clock(now)}  [{state}]"
        full = self._items(now, cap=False)
        items = self._cap_rows(full)
        rows = [(f"{(i['label'] + ('?' if i['unverified'] else ''))[:22]:<22} {i['time']:>11}", i["level"])
                for i in items]
        self.last_move = self._next_move(now) or ""
        v = View(header, health, [t[1] for t in self.toasts], rows, self._route_lines(now),
                 self._intel_lines(), self._map(now), self.hidden, alerts, clicks, items,
                 fmt_clock(now), state, [t[2] for t in self.toasts], self._intel_snapshot(),
                 self._build_card_lines(), self.last_move, self._camp_map(now))
        v.shop = self._shop_view(now)
        v.card = self._card(v, now, w, items=full)
        return v

    # ------------------------------------------------------- card attention
    def note_key_attempt(self):
        """A numpad key was pressed while NumLock was off (the press did nothing): show the warning."""
        self.key_attempt_wall = self.wall()

    def _card(self, v, now, w, items=None):
        """The View the in-game card renders (attention.card_view). Never raises: a policy bug must not
        cost the card - it falls back to the full view (logged). items: the UNCAPPED rows - the card
        filters to what is due, so the full view's max_rows cap must not hide a due row (+ its alert)."""
        try:
            if items is not None:
                from dataclasses import replace
                v = replace(v, items=items)
            shop = v.shop or {}
            trip = self._shown_trip(now)
            f = attention.Facts(
                now=now, wall=w, laning_until_s=self.pol["route_collapse_after_s"],
                trip_up=bool(trip), trip_len=len(trip),
                shop_open=bool(shop.get("open")), shop_tab=shop.get("tab"), move_kind=self.last_move_kind,
                afford=self._affordable_spike(), health_keys=tuple(self.health.keys()),
                numlock_off="numlock" in self.health, key_attempt_wall=self.key_attempt_wall,
                mid_respawned_at=self._mid_respawned_at(now), intel_sig=attention.intel_signature(self._intel_snapshot()),
                shop_lines=self._shop_lines(shop) + ([self._ability_line()] if shop.get("open") and self._ability_line()
                                                      else []),
                shop_list=self._shop_list(shop), next_item=self._next_item())
            return attention.card_view(v, f, self.attn_mem, self.attn_pol)
        except Exception as e:
            self.log.record("app", "card_view_failed", error=repr(e)[:300])
            return None

    def _next_item(self):
        """(name, price, unspent souls) of the top shop pick, or None. Never raises."""
        try:
            picks = self._shop_picks()
            if not picks:
                return None
            pk = picks[0]
            return (pk["name"], pk.get("price"), (self._det or {}).get("my_souls"))
        except Exception as e:
            self.log.record("app", "next_item_failed", error=repr(e)[:200])
            return None

    def _mid_respawned_at(self, now):
        ms = sorted(self.engine.marks.get("mid", []), key=lambda m: m[0])
        if not ms or now is None:
            return None
        t = ms[-1][0] + self._respawn("mid", len(ms) - 1)
        return t if t <= now else None

    def _affordable_spike(self):
        """(key, item) when the whole spike path is affordable now (rush mode, 0 souls to go), else None."""
        p = self.build_plan
        if p is None or not getattr(p, "ok", False) or not p.target or p.eta_souls or not p.buy_now:
            return None
        steps = getattr(p, "steps", None) or []
        item = steps[-1].item if steps else p.buy_now[-1]
        return ((p.target.get("cat"), p.target.get("threshold"), tuple(p.buy_now)), item)

    # ------------------------------------------------------------- shop view
    def _item_meta(self, name):
        for it in self.gd.get("items", []):
            if it["name"].lower() == str(name).lower():
                return it
        return None

    def _shop_picks(self):
        """The shop visit's buy order: [{n, name, slot, tier, price, why, source, affordable, souls_after}].
        Situational picks with a WIN edge first, then the build plan re-planned after every simulated
        purchase (buildplan.buy_sequence), so it runs on past the spike until the souls are spent, then one
        unaffordable "next" target. Held items and components of held upgrades never appear. The first
        RING_POLICY["max_rings"] affordable ones are ringed in the shop (see _ring_picks)."""
        det = self._det or {}
        with self._lock:
            ti = self.team_intel               # the advisor reads team intel: a new answer re-ranks
        owned = list(det.get("my_items") or [])
        key = (det.get("my_souls"), tuple(owned), id(self.build_plan), id(self.advisor), id(self._plan_cands),
               tuple(self.enemy_team), self.setup.hero if self.setup else None, id(ti))
        if key == self._picks_key:
            return self._picks
        self._picks_key = key
        prefer = []
        adv = self.advisor
        if adv is not None and self.setup and self.setup.hero:
            try:
                advice = adv.rank(self.setup.hero, {
                    "match_time": self.clock.read(), "souls": det.get("my_souls"),
                    "owned_items": owned, "enemy_heroes": list(self.enemy_team),
                    "enemy_items": det.get("enemy_items") or None, "team_intel": ti,
                    "lane_opponents": list(self.setup.enemies)})
                prefer = [(a.item, a.why, "situational") for a in advice
                          if getattr(a, "recommended", False) and getattr(a, "basis", "") == "win"]
            except Exception as e:
                self.log.record("app", "advisor_failed", error=repr(e)[:300])
        rows = None
        p = self.build_plan
        if self._plan_cands is not None and self.setup and self.setup.hero and p is not None \
                and getattr(p, "ok", False):
            try:
                from . import buildplan as bp
                souls = det.get("my_souls")
                seq = bp.buy_sequence(self.setup.hero, owned, int(souls or 0), self.gd, self._plan_cands,
                                      prefer=prefer, match_time_s=self.clock.read())
                rows = [(b.item, b.price, b.why, b.source, b.affordable, b.souls_after) for b in seq]
            except Exception as e:
                self.log.record("app", "buy_sequence_failed", error=repr(e)[:300])
        if rows is None:                       # no sequence (plan injected / failed): the plan's own order
            rows = [(n, None, w, s, None, None) for n, w, s in prefer]
            if p is not None and getattr(p, "ok", False):
                rows += [(s.item, s.price, "spike path", "buildplan", None, None)
                         for s in getattr(p, "steps", None) or [] if s.now]
                rows += [(n, price, "best value", "buildplan", None, None)
                         for n, price, _v in getattr(p, "next_buys", None) or []]
        blocked = self._held_and_components(owned)
        out, seen = [], set()
        for n, price, why, src, aff, after in rows:
            meta = self._item_meta(n)
            if meta is None or n in seen or n.lower() in blocked:
                continue
            seen.add(n)
            out.append({"n": len(out) + 1, "name": n, "slot": meta.get("slot"), "tier": meta.get("tier"),
                        "price": price if price is not None else meta.get("cost"), "why": why, "source": src,
                        "affordable": aff, "souls_after": after})
        self._picks = out
        return out

    def _held_and_components(self, owned):
        """Lower-case names of held items + every component (any depth) of them: never recommended."""
        try:
            from . import buildplan as bp
            facts = self._facts if getattr(self, "_facts", None) is not None else bp.load_facts(self.gd)
            self._facts = facts
            ids, _ = bp._resolve_owned(owned, facts)
            return {facts["items"][str(i)]["name"].lower() for i in set(ids) | bp.components_below(ids, facts)}
        except Exception as e:
            self.log.record("app", "owned_filter_failed", error=repr(e)[:200])
            return {str(o).lower() for o in owned}

    @staticmethod
    def _ring_picks(picks, n=3):
        """The picks ringed in the shop (numbered 1..n): affordable ones in buy order; when nothing is
        affordable, the next target alone (what you are saving for)."""
        aff = [pk for pk in picks if pk.get("affordable") is not False]
        return (aff or picks[:1])[:n]

    def _shop_view(self, now):
        sh = (self._det or {}).get("shop") or {}
        if not sh.get("open"):
            return {"open": False}
        seq = self._shop_picks()
        from .shop_layer import RING_POLICY
        picks = self._ring_picks(seq, RING_POLICY["max_rings"])
        return {"open": True, "tab": sh.get("tab"), "picks": picks, "sequence": seq, "tabs": sh.get("tabs") or {},
                "found": sh.get("found") or {}, "verified": bool(sh.get("verified")), "rect": sh.get("rect")}

    def _enemy_reactions(self, ti):
        """teamintel.item_reactions over the enemy items seen on Tab, recomputed live (team intel is keyed on
        the enemy heroes only, so its own reactions go stale as enemies buy). None when no item is known."""
        det = self._det or {}
        raw = det.get("enemy_items") or {}
        if not raw:
            return None
        key = (repr(sorted((str(k), tuple(v or ())) for k, v in raw.items())), id(ti))
        if key == getattr(self, "_rx_key", None):
            return self._rx
        self._rx_key, self._rx = key, None
        try:
            from . import buildplan as bp
            from .teamintel import item_reactions
            facts = self._facts if getattr(self, "_facts", None) is not None else bp.load_facts(self.gd)
            self._facts = facts
            seen_at = det.get("enemy_items_seen_at") or {}
            ei = {}
            for k, v in raw.items():
                hid = self._hid(k)
                if hid:
                    ei[hid] = bp.Obs(list(v or ()), seen_at[k]) if seen_at.get(k) is not None else list(v or ())
            rows = getattr(ti, "hero_item_rows", None) or []
            n = getattr(ti, "hero_matches", 0) or 0
            pick = {r["item_id"]: r.get("matches", 0) / n for r in rows if n and "item_id" in r}
            names = {h["id"]: h["name"] for h in self.gd.get("heroes", [])}
            self._rx = item_reactions(ei, facts, pick, names)
        except Exception as e:
            self.log.record("app", "enemy_reactions_failed", error=repr(e)[:200])
        return self._rx

    def _laning(self):
        t = self.clock.read()
        return t is not None and t < self.pol["route_collapse_after_s"]

    def _shop_list(self, shop):
        """The card's SHOP list (shop_list.build): vs their heroes, vs their builds, your next buys, skill line.
        [] when the shop is closed. Never raises (a failure row; the card falls back to the legend lines)."""
        if not shop.get("open"):
            return []
        try:
            from . import shop_list
            with self._lock:
                ti = self.team_intel
            owned = list((self._det or {}).get("my_items") or [])
            rx = self._enemy_reactions(ti)

            def price_of(name):
                meta = self._item_meta(name)
                return meta.get("cost") if meta else None
            return shop_list.build(ti, shop.get("sequence") or shop.get("picks") or [],
                                   self._held_and_components(owned) if owned else set(), price_of,
                                   rx if rx is not None else (getattr(ti, "item_reactions", None) or []),
                                   self._ability_line(), laning=self._laning())
        except Exception as e:
            self.log.record("app", "shop_list_failed", error=repr(e)[:300])
            return []

    @staticmethod
    def _shop_lines(shop):
        """Card legend while the shop is open: the ringed picks numbered like the rings, the rest of the
        affordable buy order on one line, then what to save for."""
        if not shop.get("open"):
            return []
        tabs = {"weapon": "Weapon", "spirit": "Spirit", "vitality": "Vitality"}
        picks = shop.get("picks") or []
        seq = shop.get("sequence") or picks
        out, ringed = [], {pk["name"] for pk in picks}
        for i, pk in enumerate(picks, 1):
            where = tabs.get(pk.get("slot"), "") if pk.get("slot") != shop.get("tab") else ""
            to_go = f" \u00b7 {-pk['souls_after']:,} to go" if pk.get("affordable") is False and \
                pk.get("souls_after") is not None else ""
            out.append(f"{i} \u00b7 {pk['name']} {pk['price']:,}" + (f" \u00b7 {where} tab" if where else "") + to_go)
        more = [pk for pk in seq if pk["name"] not in ringed and pk.get("affordable") is not False]
        if more:
            out.append("then " + " \u00b7 ".join(f"{pk['name']} {pk['price']:,}" for pk in more))
        nxt = next((pk for pk in seq if pk.get("affordable") is False and pk["name"] not in ringed), None)
        if nxt is not None:
            out.append(f"next {nxt['name']} {nxt['price']:,}" + (f" \u00b7 {-nxt['souls_after']:,} to go"
                                                                 if nxt.get("souls_after") is not None else ""))
        return out

    def _camp_map(self, now):
        """Every camp / Sinner's on a respawn timer (marks with a raw camp id), for the minimap layer.
        Visible all match; an entry stays spawn_flash_s past its respawn for the green flash."""
        pos = {c["name"]: c for c in self.gd.get("camps", [])}
        warn_default = max(self.policy.get("warn_at") or [20])
        out = {}
        for rid in KIND_OF_RULE:
            rule = self.policy["rules"].get(rid)
            if not rule:
                continue
            warn = max(rule.get("warn_at") or [warn_default])
            for i, (k, name, raw) in enumerate(self.engine.marks.get(rid, [])):
                c = pos.get(raw)
                if c is None:
                    continue
                rem = k + self._respawn(rid, i) - now
                if rem < -self.pol["spawn_flash_s"] or (raw in out and out[raw]["remaining"] > rem):
                    continue
                quiet = False
                ctx = getattr(self, "_ctx", None)
                if ctx is not None:               # relevance model: a dial only if not a net loss; QUIET
                    try:                          # (no glow / flash) when it does not earn a card row
                        d = self.rel.decide(ctx, {"rule": rid, "label": rid, "remaining": rem, "raw": raw})
                        if not d.map:
                            continue
                        quiet = d.quiet
                    except Exception:
                        pass
                out[raw] = {"rule": rid, "raw": raw, "name": name or self.camp_display(raw), "x": c["x"],
                            "y": c["y"], "remaining": round(rem, 2), "warn": warn, "quiet": quiet,
                            "period": self._respawn(rid, i)}       # full respawn: the minimap dial's wipe
        if not out:
            return {}
        return {"team": self.setup.team if self.setup else ((self._det or {}).get("team") or 0),
                "camps": sorted(out.values(), key=lambda c: c["raw"])}

    def cue_groups(self, alerts):
        """Alerts of one tick -> sound groups, each its own cue (played back to back).
        Objectives (pinned rules: Sinner's, bridge buffs, Urn...) never share a cue with camps/boxes:
        they coincide often (4:40 bridge + medium camp, 8:00 Sinner's + large camp) and a merged cue
        made the objective inaudible (first-match feedback 2026-11-28)."""
        rules = self.policy["rules"]
        obj = [a for a in alerts if rules.get(a.rule_id, {}).get("pinned")]
        rest = [a for a in alerts if a not in obj]
        return [g for g in (rest, obj) if g]

    # ------------------------------------------------------------- relevance (relevance.py)
    def _rel_ctx(self, now):
        pos, src = self._player(), "you"
        if pos is None and self.tracker is not None:
            pos, src = tuple(self.tracker.plan.anchor[:2]), "your lane"
        det = self._det or {}
        self.income.feed(now, det.get("my_souls"))
        trips = []
        if self.tracker is not None:
            p = self.tracker.plan
            trips = sorted(((sum(s.value for s in t), p.eta_s(t)) for t in p.trips), reverse=True)
        su = self.setup
        lane_known = bool(su and su.lane and su.team in (0, 1))
        return relevance.Ctx(self.gd, now, pos, src if pos is not None else "unknown", self.income.rate(now),
                             getattr(self, "my_camps", None) or {}, trips, self.grid, self._camps_by_name,
                             su.lane if lane_known else None, su.team if lane_known else None,
                             now < self.pol["route_collapse_after_s"] and self._in_lane(now, pos, src, su))

    def _in_lane(self, now, pos, src, su):
        """rel-3 presence: off your lane (flank / rotation) the laning price no longer applies."""
        pres = self.__dict__.get("_presence")
        if pres is None:
            pres = self._presence = relevance.Presence(self.rel_pol)
        here = relevance.in_lane_area(self.gd, su.lane, pos, self.rel_pol) if su and src == "you" else None
        was = pres.state
        now_in = pres.update(now, here)
        if now_in != was:
            self.log.record("app", "lane_presence", at=round(now, 1), in_lane=now_in,
                            pos=[round(pos[0]), round(pos[1])] if pos else None)
        return now_in

    def _roam(self, now):
        """Box views open the moment you leave your lane (routes.RouteTracker.roam), while laning.
        Also: healing orbs you walk through count as taken (routes.HealTracker)."""
        if now is not None:
            try:
                heals = self.__dict__.get("heals")
                if heals is None or heals.src is not self.gd:
                    heals = self.heals = HealTracker(self.gd)
                    heals.src = self.gd
                for i in heals.arrive(now, self._player()):
                    self.log.record("app", "heal_taken", orb=i, at=round(now, 1))
            except Exception as e:
                self.log.record("app", "heal_failed", error=repr(e)[:200])
        if self.tracker is None or self.setup is None or now is None or now >= self.pol["route_collapse_after_s"]:
            return
        path = (self.gd.get("lane_paths") or {}).get(self.setup.lane)
        try:
            self.tracker.roam(now, self._player(), path)
        except Exception as e:                # never cost the overlay
            self.log.record("app", "roam_failed", error=repr(e)[:200])

    def _decide_all(self, now):
        """Price every upcoming timer once per tick (sound / card / map verdicts + the reason)."""
        try:
            ctx = self._rel_ctx(now)
            self._ctx = ctx
            dec = {}
            for u in self.engine.upcoming(now):
                if u.until is not None and u.remaining > 0:
                    continue                  # projected windows: rows of their own (attention policy)
                dec[(u.rule_id, u.label, round(u.spawn_at, 1))] = self.rel.decide(
                    ctx, {"rule": u.rule_id, "label": u.label, "remaining": u.remaining, "raw": u.raw})
            self._dec = dec
        except Exception as e:                # the model must never cost the overlay: old behaviour
            self._dec, self._ctx = {}, None
            self.log.record("app", "relevance_failed", error=repr(e)[:200])

    def _spend_sound(self, now, alerts):
        """Alerts past the rule's audio_at -> the ones that actually sound: the relevance bar, then the
        channel budget (one cue per instance and one per cue_min_gap_s after laning). Every verdict is kept."""
        if not alerts:
            return alerts
        laning = now < self.pol["route_collapse_after_s"]
        per = self.rel_pol.get("cues_per_instance", {}).get("laning" if laning else "late", 99)
        cands, out = [], []
        for a in alerts:
            inst = (a.rule_id, a.label, round(a.spawn_at, 1))
            d = self._dec.get(inst)
            if d is None:                     # no verdict (model off / unknown rule): old behaviour
                out.append(a)
                continue
            if not d.sound:
                self._why(now, a, d, "silent: " + ("the game announces it" if a.rule_id in self.rel_pol["never_sound"]
                                                   else f"relevance {d.relevance:.0f} < sound bar "
                                                        f"{self.rel_pol['bars']['sound' if laning else 'sound_late']:g}"))
            elif d.near:                       # near objective: always (rel-3), past every budget
                out.append(a)
                self._cued[inst] = self._cued.get(inst, 0) + 1
                self.__dict__.setdefault("_sounded", {})[inst] = d
                self._why(now, a, d, f"SOUND (near: {d.walk_s:.0f} s from you)")
            elif not self._crowd_verdict(now, inst, laning)[0]:
                self._why(now, a, d, "silent: " + self._crowd_verdict(now, inst, laning)[1])
            elif self._cued.get(inst, 0) >= per:
                self._why(now, a, d, "silent: already called out once (late game: one cue per timer)")
            else:
                cands.append((a, d))
        kept, dropped = self.cue_budget.take(now, cands, laning)
        for a, why in dropped:
            self._why(now, a, self._dec.get((a.rule_id, a.label, round(a.spawn_at, 1))), "silent: " + why)
        for a in kept:
            inst = (a.rule_id, a.label, round(a.spawn_at, 1))
            self._cued[inst] = self._cued.get(inst, 0) + 1
            self.__dict__.setdefault("_sounded", {})[inst] = self._dec[inst]
            self._why(now, a, self._dec[inst], "SOUND")
        return out + kept

    def _crowd_verdict(self, now, inst, laning):
        """relevance.crowd_ok, decided at a timer's first cue and kept: its "in 20" and "spawned" cues
        agree, even when rivals have spawned and left the list in between."""
        memo = self.__dict__.setdefault("_crowd", {})
        if inst not in memo:
            if len(memo) > 500:
                memo.clear()
            sounded = self.__dict__.setdefault("_sounded", {})
            for k in [k for k in sounded if k[2] < now - 300]:
                del sounded[k]
            memo[inst] = relevance.crowd_ok(self._dec, inst, now, laning, self.rel_pol, sounded)
        return memo[inst]

    def _card_worthy(self, now):
        """Upcoming timers the relevance model lets onto the card - the "next move" line obeys the same
        verdict (no "Clear Small Haunts between waves" once they are worth less than the walk)."""
        out = []
        for u in self.engine.upcoming(now):
            d = self._dec.get((u.rule_id, u.label, round(u.spawn_at, 1)))
            if d is None or d.card:
                out.append(u)
        return out

    def _why(self, now, a, d, verdict):
        row = {"at": fmt_clock(now), "cue": a.speech(), "verdict": verdict}
        if d is not None:
            row.update(relevance=round(d.relevance, 1) if math.isfinite(d.relevance) else None, value_s=round(d.value_s, 1), cost_s=round(d.cost_s, 1),
                       reason=d.reason)
        self.why_sound = (self.why_sound + [row])[-self.rel_pol["why_keep"]:]

    def why(self):
        """Control center: every live timer's verdict + recent sound verdicts (explainable decisions)."""
        rows = sorted((d.as_row() for d in self._dec.values()), key=lambda r: r["in_s"])
        return {"policy": self.rel_pol["version"], "bars": dict(self.rel_pol["bars"]), "timers": rows,
                "sounds": list(reversed(self.why_sound))}

    def _audible(self, a):
        """Attention budget: only thresholds listed in the rule's audio_at chime/speak/toast.
        Rules without audio_at (e.g. tests, fallback policy) keep the old behaviour."""
        r = self.policy["rules"].get(a.rule_id, {})
        if r.get("silent"):
            return False
        if a.marked and (a.rule_id, round(a.spawn_at, 1)) in self._quiet and not r.get("pinned"):
            return False       # a camp someone else cleared (minimap icon): row only, no callout
            #                    (objectives - Sinner's - always call out, whoever cleared them)
        aud = r.get("audio_at")
        return True if aud is None else a.threshold in aud

    def _rows(self, now):   # text form (kept for tests / logs)
        return [(f"{(i['label'] + ('?' if i['unverified'] else ''))[:22]:<22} {i['time']:>11}", i["level"])
                for i in self._items(now)]

    def _items(self, now, cap=True):
        ups = [u for u in self.engine.upcoming(now) if u.remaining > -1 or u.until is not None]
        rules = self.policy["rules"]
        pinned, others, seen, seen_keys = [], [], set(), set()
        for u in ups:
            if u.pinned:
                # one row per objective - except marked after_kill instances: each is its own site
                # (two Sinner's cleared = two timers; folding them hid the 2nd one's row, not its alert)
                k = u.key if (u.marked and rules[u.rule_id]["kind"] == "after_kill") else u.rule_id
                if k not in seen_keys:
                    seen_keys.add(k)
                    seen.add(u.rule_id)
                    pinned.append(u)
            elif not (rules[u.rule_id]["kind"] == "once" and u.remaining > self.pol["show_once_within_s"]):
                others.append(u)
        rows = [self._row(u) for u in pinned]
        if "mid" in rules and "mid" not in seen:
            rows.insert(0, {"label": "Mid Boss", "unverified": False, "time": "UP", "level": "now", "pinned": True,
                            "rule": "mid"})
        rows += [self._row(u) for u in others]
        return self._cap_rows(rows) if cap else rows

    def _cap_rows(self, rows):
        cap = self.pol["max_rows"]
        if len(rows) > cap:
            hidden = len(rows) - (cap - 1)
            rows = rows[: cap - 1] + [{"label": f"+{hidden} more timers", "unverified": False, "time": "",
                                       "level": "dim"}]
        return rows

    def _row(self, u):
        t = u.text_time(fmt, fmt_clock)
        warn_s = max(u.warn_at) if u.warn_at else max(self.policy["warn_at"])
        rule = self.policy["rules"].get(u.rule_id, {})
        if u.until is not None:
            level = "now" if u.remaining <= 0 else "dim"
        elif rule.get("kind") == "after_kill" and not u.marked:
            level = "dim"          # a camp's first spawn you didn't clear: info, not a call to act
        else:
            level = "warn" if u.remaining <= warn_s else "normal"
        row = {"label": u.label, "unverified": not u.verified, "time": t, "level": level, "pinned": u.pinned,
               "rule": u.rule_id, "until": u.until is not None, "remaining": round(u.remaining, 1)}
        d = self._dec.get((u.rule_id, u.label, round(u.spawn_at, 1)))
        if d is not None:                     # relevance model: does this timer earn a card row now?
            row["card"], row["relevance"] = d.card, (round(d.relevance, 1) if math.isfinite(d.relevance) else None)
        return row

    def _route_lines(self, now):
        if self.tracker is None:
            return []
        nxt = self.tracker.next(now, self.pol["route_next_n"])
        collapsed = now >= self.pol["route_collapse_after_s"]
        if not nxt:
            first = min((s.first_s for s in self.tracker.plan.stops), default=180)
            if now < first:
                return [f"Boxes spawn at {fmt_clock(first)}"]
            back = self.tracker.respawns(now)
            return [f"Boxes: all taken, next back in {fmt(back[0][1] - now)}" if back else "No boxes on route"]
        if collapsed:
            return [f"Box: {nxt[0].label()}"]
        if self.box_view != "route":                 # chain / nearby: one line, only while boxing
            return self._box_line(now)
        lines = []
        trip = self._shown_trip(now)
        if trip:
            lines.append(f"Boxes \u00b7 {self.tracker.plan.eta_s(trip):.0f} s trip, after your wave")
        lines += [f"{i}. {s.label()}" for i, s in enumerate(nxt, 1)]
        back = self.tracker.respawns(now)
        if back:
            lines.append(f"{len(back)} taken, next back {fmt(back[0][1] - now)}")
        return lines

    def _intel_snapshot(self):
        with self._lock:
            return self.intel

    def _intel_lines(self):
        with self._lock:
            it = self.intel
        if it is None:
            if self.setup and self.setup.hero and "intel" not in self.health:
                return ["Intel: loading..."]
            return []
        ab = self._ability_line()                # rides with the matchup: shown at lane start + on change
        return it.lines() + ([ab] if ab else [])

    def _player(self):
        mk = (getattr(self, "_det", None) or {}).get("marker") or {}
        return tuple(mk["world"][:2]) if mk.get("world") else None

    def _box_candidates(self, now):
        """Stops a position-only box event (buff box) may take: the shown line / trip; in chain / nearby
        mode before boxing started, the boxes around you (the event's own position decides which)."""
        if self.box_view == "route":
            return self.tracker.current_trip(now)
        if self.tracker.active(now):
            return self._shown_trip(now)
        return [s for s, _ in self.tracker.nearby(now, self._player())]

    def _box_line(self, now):
        """Card BOXES line in chain / nearby mode."""
        trip = self._shown_trip(now)
        if not trip:
            return []
        pl = self._player()
        lead = self.tracker._walk_from(pl, trip)[trip[0].id] if pl is not None else None
        nxt = f"{round(lead / UNITS_PER_M)} m" if lead is not None else trip[0].label()
        if self.box_view == "nearby":
            kinds = ", ".join(f"{n} {NAMES[k][n > 1]}" for k, n in trip[0].kinds.items())
            return [f"Boxes nearby: {len(trip)} \u00b7 nearest {nxt} ({kinds})"]
        return [f"Boxes: next {nxt} \u00b7 chain {len(trip)} (\u2248{self.tracker.chain_eta_s(trip, pl):.0f} s)"]

    def _shown_trip(self, now):
        """The boxes the views show. chain (default): the chained line, only while boxing (a break within
        box_active_s). nearby: every box up around you, also only while boxing. route: the planned trip
        (RouteTracker.shown: closes once walked or walked away from, holds, reopens on a genuinely new
        trip; walking away skips the rest: one Num0 brings it back). off: nothing."""
        if self.tracker is None or now is None or self.box_view == "off":
            return []
        player = self._player()
        if self.box_view == "chain":
            return self.tracker.chain(now, player)
        if self.box_view == "nearby":
            return [s for s, _ in self.tracker.nearby(now, player)] if self.tracker.active(now) else []
        trip, ev = self.tracker.shown(now, player)
        if ev == "abandon":
            self.undo_stack.append(("box", "abandon"))
            self._toast("Box trip closed: you walked away — Undo (Num0)")
            self.save_session()
        if ev in ("done", "abandon", "new", "again"):
            self.log.record("app", "box_trip_" + ev, at=round(now, 1), stops=len(trip))
        return trip

    def _map(self, now):
        # the map serves box routes, i.e. the laning phase; afterwards it gives its space back
        if not self.show_map or self.tracker is None or now >= self.pol["route_collapse_after_s"]:
            return {}
        player = self._player()
        mode = self.box_view
        if player is not None and mode == "route":   # route starts where you are: re-order the trip from there
            self.tracker.reorder_from(player, now)
        trip = self._shown_trip(now)
        if mode == "route":
            taken = [s.p for s, _ in self.tracker.respawns(now)]
            eta = round(self.tracker.plan.eta_s(trip)) if trip else None
        else:   # chain / nearby: claimed boxes (still down) show greyed while the box map is up
            taken = [s.p for s, _ in self.tracker.respawns(now)] if trip else []
            eta = round(self.tracker.chain_eta_s(trip, player)) if trip and mode == "chain" else None
        heals = self.__dict__.get("heals")
        return {"anchor": self.tracker.plan.anchor, "trip": [s.p for s in trip], "mode": mode,
                "next": trip[0].p if trip else None, "taken": taken, "team": self.setup.team,
                "stops": [stop_meta(s) for s in trip], "player": player, "eta_s": eta,
                # healing orbs around you, up or when back (drawn with the game's health cross)
                "heals": heals.near(now, player) if (heals is not None and trip) else []}
