"""Windows overlay: click-through, always-on-top panel that renders App.view().

Run with WINDOWS python (the game is on Windows), e.g. from WSL:
    py.exe -m deadlock_timers.overlay
Deadlock must be Borderless Windowed (exclusive fullscreen hides overlays).

Win32 rules learned the hard way (see PLAN.md research log):
* DPI awareness must be set before ANY window exists (else Tk and screen
  capture disagree on coordinates at >100% scaling).
* Styles go on the real top-level HWND (wm_frame), not winfo_id().
* Tk grabs foreground when first shown -> hand it back to the game.
* Never deiconify/focus on hotkeys (would steal the game's focus): hide = alpha.
* Topmost is re-asserted by a SetWindowPos(NOACTIVATE) watchdog.
"""
import ctypes
import queue
import sys
import time


def _set_dpi_awareness():
    try:
        return bool(ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4)))  # PMv2
    except Exception:
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(2)
            return True
        except Exception:
            return False


if sys.platform == "win32":
    _DPI_OK = _set_dpi_awareness()      # FIRST, before tkinter creates anything
else:
    _DPI_OK = None

import argparse  # noqa: E402
import tkinter as tk  # noqa: E402
from tkinter import ttk  # noqa: E402
from pathlib import Path  # noqa: E402

from .app import App, Setup  # noqa: E402
from .clock import CLOCK_SOURCES, ManualClock  # noqa: E402
from .config import (Config, app_dir, game_install_problem, hud_inset_21x9, installed_client_version,  # noqa: E402
                     set_game_dir, video_mode)
from .failures import FailureLog  # noqa: E402
from .abilities import public as _abilities_public  # noqa: E402
from .hotkeys import Hotkeys, bindings, numlock_on  # noqa: E402
from .intel import IntelService  # noqa: E402
from .navgrid import load_grid  # noqa: E402
from .notify import Notifier  # noqa: E402
from .routes import load_gamedata  # noqa: E402
from . import rules  # noqa: E402
from .hud import HUD_TOKENS, Hud  # noqa: E402

# auto-update: found releases install themselves between matches (never mid-match)
AUTO_UPDATE = {"version": "au-1 (2026-12-04)", "enabled": True,
               "check_s": 300,      # look for a release every 5 min (GitHub polls stay <= 1 / 10 min: launcher)
               "idle_s": 30}        # no match clock this long = between matches: safe to swap

UI = {"tick_ms": 200, "topmost_every_s": 1.5, "alpha": 0.92,
      "layout_every_s": 2.0,     # re-find the game window (moved, resized, other monitor)
      "env_every_s": 5.0,        # re-read video mode / install / HUD inset (live first-run checks)
      "inset_every_s": 30.0}     # visual tokens: hud.HUD_TOKENS / DESIGN.md

GWL_EXSTYLE = -20
WS_EX = {"LAYERED": 0x80000, "TRANSPARENT": 0x20, "TOOLWINDOW": 0x80, "TOPMOST": 0x8, "NOACTIVATE": 0x08000000}
SWP = 0x0001 | 0x0002 | 0x0010   # NOSIZE | NOMOVE | NOACTIVATE
HWND_TOPMOST = ctypes.c_void_p(-1)


def _user32():
    u = ctypes.windll.user32
    u.GetWindowLongPtrW.restype = ctypes.c_ssize_t
    u.GetWindowLongPtrW.argtypes = [ctypes.c_void_p, ctypes.c_int]
    u.SetWindowLongPtrW.restype = ctypes.c_ssize_t
    u.SetWindowLongPtrW.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_ssize_t]
    u.SetWindowPos.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_int, ctypes.c_int,
                               ctypes.c_int, ctypes.c_int, ctypes.c_uint]
    u.GetForegroundWindow.restype = ctypes.c_void_p
    u.SetForegroundWindow.argtypes = [ctypes.c_void_p]
    return u


class Overlay:
    def __init__(self, app, cfg, log, notifier, hotkeys_failed=(), actions=None, hk=None, control=None):
        self.app, self.cfg, self.log, self.notifier, self.hk = app, cfg, log, notifier, hk
        self.control = control
        self.update = {"available": False}
        self._last_snapshot = 0.0
        self._start_update_watch()
        self._control_proc = None
        self.actions = actions or queue.Queue()
        self.u32 = _user32()
        prev_fg = self.u32.GetForegroundWindow()

        r = self.root = tk.Tk()
        r.withdraw()
        r.overrideredirect(True)
        r.configure(bg=HUD_TOKENS["panel"])
        r.attributes("-topmost", True)
        # Placement is relative to the GAME WINDOW (any monitor, windowed or borderless,
        # any resolution); the primary screen is only the fallback before the game runs.
        self.layout, self._game_rect, self._layout_at = None, None, -1e18
        self._inset, self._inset_at, self._env, self._env_at = True, -1e18, {}, -1e18
        self._card_sig = None
        self._relayout(force=True)
        r.geometry(f"1x1+{self.pos[0]}+{self.pos[1]}")
        # Card mode: Pillow-rendered card pushed through UpdateLayeredWindow (rounded, shadowed,
        # truly translucent). Fallback: the Tk canvas HUD. Never mix with Tk's -alpha (it calls
        # SetLayeredWindowAttributes, after which UpdateLayeredWindow silently fails).
        self.card = None
        self._card_sig = None
        if cfg.get("card_ui", True):
            try:
                from . import hud_render, layered
                self._hud_render, self._layered = hud_render, layered
                self.card = True
            except Exception as e:
                log.record("overlay", "card_ui_unavailable", error=repr(e)[:200])
        if not self.card:
            r.attributes("-alpha", UI["alpha"])
            self.hud = Hud(r, cfg, log)
        r.update_idletasks()
        self.hwnd = int(r.wm_frame(), 16)
        self._click_through()
        if self.card:
            self.surface = self._layered.LayeredSurface(self.hwnd)
            self._card_sig = None
            from . import game_icons
            game_icons.start(log)                         # the game's own icons (card rows + minimap)
            self.mm = None
            if cfg.get("route_on_minimap", True):         # route drawn on the game's own minimap
                try:
                    from .minimap_layer import MinimapLayer
                    self.mm = MinimapLayer(r, log, self._layered.LayeredSurface)
                except Exception as e:
                    log.record("overlay", "minimap_layer_unavailable", error=repr(e)[:200])
            self.zoom = None
            if True:            # zoomed real-minimap route view (route_view.py); cfg route_view gates it live
                try:
                    from .route_view import ZoomLayer
                    self.zoom = ZoomLayer(r, log, self._layered.LayeredSurface, grid=getattr(app, "grid", None))
                except Exception as e:
                    log.record("overlay", "zoom_layer_unavailable", error=repr(e)[:200])
            self.shop_layer = None
            # rings over the real shop (click-through, never input): OFF by default since the player found them
            # useless ("what i mean is showing the items in shop") - the card's SHOP list replaced them.
            # Settings switch 'shop_rings' brings them back; no ring window exists while it is off.
            if cfg.get("shop_rings", False):
                self._ensure_shop_layer()
        r.deiconify()
        r.update()
        self._capture_policy()
        if prev_fg:                                    # give focus back (research: Tk steals it)
            self.u32.SetForegroundWindow(prev_fg)
        self._last_topmost = 0.0
        self._setup_win = None
        self._hidden = None
        for combo in hotkeys_failed:
            app.health[f"hk:{combo}"] = f"HOTKEY {combo.upper()} TAKEN"
        r.after(UI["tick_ms"], self.tick)

    def _ensure_shop_layer(self):
        """Create the shop ring window (once, on demand). Never raises (failure row)."""
        if getattr(self, "shop_layer", None) is not None:
            return self.shop_layer
        try:
            from .shop_layer import ShopLayer
            self.shop_layer = ShopLayer(self.root, self.log, self._layered.LayeredSurface)
        except Exception as e:
            self.shop_layer = None
            self.log.record("overlay", "shop_layer_unavailable", error=repr(e)[:200])
        return self.shop_layer

    def _capture_policy(self):
        """hide_overlay_from_recordings (default on): every overlay window asks Windows to be left
        out of screen capture (clean OBS montages, and never read back by our own grabs). Off: they
        record; the zoom view then stays clean by geometry alone (never over its capture area) and
        the minimap layer drops camp glyphs inside the area the zoom is reading."""
        on = bool(self.cfg.get("hide_overlay_from_recordings", True))
        try:
            from .route_view import exclude_from_capture
        except Exception as e:
            self.log.record("overlay", "capture_policy_failed", error=repr(e)[:200])
            return
        wins = [("card", getattr(self, "hwnd", None))] + [
            (n, getattr(getattr(self, n, None), "hwnd", None)) for n in ("mm", "zoom", "shop_layer")]
        res = {n: exclude_from_capture(h, self.log, n, on) for n, h in wins if h}
        self._capture_excluded = on and bool(res) and all(res.values())
        z = getattr(self, "zoom", None)
        if z is not None:
            z.excluded = on and res.get("zoom", False)

    def _click_through(self):
        ex = self.u32.GetWindowLongPtrW(self.hwnd, GWL_EXSTYLE)
        if self.card:     # reset the layered bit so UpdateLayeredWindow owns the surface
            self.u32.SetWindowLongPtrW(self.hwnd, GWL_EXSTYLE, ex & ~WS_EX["LAYERED"])
        ex |= WS_EX["LAYERED"] | WS_EX["TRANSPARENT"] | WS_EX["TOOLWINDOW"] | WS_EX["TOPMOST"] | WS_EX["NOACTIVATE"]
        self.u32.SetWindowLongPtrW(self.hwnd, GWL_EXSTYLE, ex)
        self.u32.SetWindowPos(self.hwnd, HWND_TOPMOST, 0, 0, 0, 0, SWP | 0x0020)  # | FRAMECHANGED

    # ------------------------------------------------------------------ tick
    def tick(self):
        try:
            if self._tick():
                return                                    # quitting
        except Exception as e:      # a render bug must never kill the overlay mid-match
            try:
                self.log.record("overlay", "tick_crashed", error=repr(e)[:400])
                self.app.health["tick"] = "OVERLAY ERROR (logged)"
            except Exception:
                pass
        finally:
            if not self.app.quit_requested:
                self.root.after(UI["tick_ms"], self.tick)   # always re-arm

    def _tick(self):
        """One frame. Returns True when the overlay is shutting down."""
        try:
            if self._auto_update(self.app.clock.read()):
                return True
        except Exception as e:                       # updating must never cost the overlay
            self.log.record("overlay", "auto_update_failed", error=repr(e)[:200])
        if True:   # (kept flat for diff readability)
            while not self.actions.empty():
                act = self.actions.get_nowait()
                if isinstance(act, tuple) and act[0] == "data_swap":     # from the refresh thread
                    self.app.swap_data(*act[1:])
                elif isinstance(act, tuple) and act[0] == "control":     # from the control center
                    self._control_request(act[1], act[2])
                else:
                    self.app.handle(act)
            if self.app.quit_requested:
                if self.app.coach is not None:              # save this match's review (background, non-daemon)
                    try:                                    # a coach bug must never block quitting
                        self.app.coach.stop(finish=True, reason="quit")
                    except Exception as e:
                        self.log.record("coach", "stop_failed", error=repr(e)[:300])
                getattr(self.app.clock, "stop", lambda: None)()
                getattr(getattr(self, "detector", None), "stop", lambda: None)()
                if self.control is not None:
                    self.control.close()
                if self.hk is not None:
                    self.hk.stop()
                self.root.destroy()
                return True
            if self.app.setup_requested:
                self.app.setup_requested = False
                self.open_control() if self.control is not None else self.open_setup()
            self._health_extras()
            self._relayout()
            self._env_check()
            det = getattr(self, "detector", None)
            if det is not None:
                now_s = self.app.clock.read()
                if now_s is not None and hasattr(det, "set_match_time"):
                    det.set_match_time(now_s)
                self.app.apply_detection(det.state())
            v = self.app.view()
            if det is not None and hasattr(det, "set_shop_targets"):    # the 1-3 items to find + ring
                rings_on = bool(self.cfg.get("shop_rings", False))     # rings off: no card search at all
                det.set_shop_targets((v.shop or {}).get("picks") if rings_on and (v.shop or {}).get("open") else [])
            self._poll_numpad()
            self._render(v)
            if self.control is not None and time.monotonic() - self._last_snapshot >= 1.0:
                self._last_snapshot = time.monotonic()
                self.control.publish(self.snapshot(v))
            if v.alerts:
                for i, grp in enumerate(self.app.cue_groups(v.alerts)):   # objectives get their own cue
                    kind = "now" if any(a.threshold == 0 for a in grp) else "soon"
                    self.notifier.say([a.speech() for a in grp], kind)
                    if i == 0:
                        self._pulse(grp)                   # visual effect synced with the sound
                    else:                                   # 2nd cue plays after the 1st (~1.4 s)
                        self.root.after(UI.get("second_cue_ms", 1400), lambda g=grp: self._pulse(g))
            for _ in range(v.clicks):
                self.notifier.click()
            now = time.monotonic()
            if now - self._last_topmost > UI["topmost_every_s"]:
                self._last_topmost = now
                self.u32.SetWindowPos(self.hwnd, HWND_TOPMOST, 0, 0, 0, 0, SWP)
                if getattr(self, "mm", None) is not None:
                    self.mm.lift()
                if getattr(self, "zoom", None) is not None:
                    self.zoom.lift()
                if getattr(self, "shop_layer", None) is not None:
                    self.shop_layer.lift()
                if self.u32.GetForegroundWindow() == self.hwnd:      # should never happen (NOACTIVATE)
                    self.log.record("overlay", "had_foreground")
                if numlock_on():
                    self.app.health.pop("numlock", None)
                else:
                    self.app.health["numlock"] = "NUMLOCK OFF - numpad keys inactive"
        return False

    # ------------------------------------------------------------ placement
    def hud_inset(self):
        """The game's 'Inset HUD for 21x9' (config override or the game's own convar;
        unknown = on). Cached; the detector shares it."""
        now = time.monotonic()
        if now - self._inset_at >= UI["inset_every_s"]:
            self._inset_at = now
            try:
                v = hud_inset_21x9(self.cfg.get("hud_inset_21x9", "auto"))
                self._inset = True if v is None else v
            except Exception as e:
                self.log.record("overlay", "hud_inset_failed", error=repr(e)[:200])
        return self._inset

    def _relayout(self, force=False):
        """Re-anchor the card to the game window. True when the placement changed."""
        now = time.monotonic()
        if not force and now - self._layout_at < UI["layout_every_s"]:
            return False
        self._layout_at = now
        from .gamewin import game_rect
        from .placement import card_layout
        r = game_rect()
        if r:
            self._game_rect = r
        rect = self._game_rect or (0, 0, self.root.winfo_screenwidth(), self.root.winfo_screenheight())
        lay = card_layout(rect, self.cfg.get("ui_x", 6), self.cfg.get("ui_y", 24), self.hud_inset())
        lay["rect"], lay["game_found"] = tuple(rect), bool(r)
        if lay == self.layout:
            return False
        if self.layout is not None and lay["rect"] != self.layout.get("rect"):
            self.log.record("overlay", "layout", rect=list(rect), mode=lay["mode"], s=round(lay["s"], 3),
                            x=lay["x"], y=lay["y"], game=bool(r))
        self.layout = lay
        self.scale, self.pos = lay["s"], (lay["x"], lay["y"])
        self._card_sig = None                       # re-render + re-place now
        if not getattr(self, "card", None) and hasattr(self, "hud"):
            try:
                self.root.geometry(f"+{self.pos[0]}+{self.pos[1]}")
            except Exception:
                pass
        return True

    def _env_check(self, force=False):
        """Live environment facts for the health list + first-run walkthrough."""
        now = time.monotonic()
        if not force and now - self._env_at < UI["env_every_s"]:
            return
        self._env_at = now
        h = self.app.health
        try:
            vm = video_mode()
        except Exception:
            vm = None
        if vm == "fullscreen":                       # exclusive fullscreen hides every overlay
            h["video"] = "GAME IS FULLSCREEN - set Borderless Windowed (Settings > Video)"
        else:
            h.pop("video", None)
        try:
            inst = game_install_problem()
        except Exception:
            inst = None
        if inst:
            h["install"] = inst
        else:
            h.pop("install", None)
        lay = self.layout or {}
        rect = lay.get("rect") or (0, 0, 0, 0)
        from .placement import aspect_name
        from .detect.geometry import is_wide
        self._env = {"video_mode": vm, "install_found": inst is None, "game_found": bool(lay.get("game_found")),
                     "res": [rect[2], rect[3]], "aspect": aspect_name(rect[2], rect[3]),
                     "wide": is_wide(rect[2], rect[3]), "hud_inset": self.hud_inset(),
                     "hud_inset_setting": self.cfg.get("hud_inset_21x9", "auto"),
                     "card_mode": lay.get("mode"), "dpi_aware": _DPI_OK, "dpi_scale": self._dpi_scale()}

    def _dpi_scale(self):
        """Windows display scaling of the monitor the overlay is on (1.0 = 100%)."""
        try:
            return round(ctypes.windll.user32.GetDpiForWindow(ctypes.c_void_p(self.hwnd)) / 96.0, 2)
        except Exception:
            return None

    def _health_extras(self):
        """Recomputed every tick, so each warning disappears as soon as it's fixed."""
        h = self.app.health
        for k in [k for k in h if k.startswith("hk")]:
            del h[k]
        hk = self.hk
        if hk is not None:
            if hk.failed:
                h["hk_taken"] = "TAKEN by another app: " + ", ".join(c.upper() for c in hk.failed)
            if hk.invalid:
                h["hk_invalid"] = "  ".join(hk.invalid)
            dead = set(getattr(hk, "failed", [])) | set(getattr(hk, "skipped_altgr", []))
            orphans = sorted({a for c, a in hk.binds.items()} -
                             {a for c, a in hk.binds.items() if c not in dead})
            if orphans:     # an action with NO working key is a real problem
                h["hk_orphan"] = "NO KEY for: " + ", ".join(orphans) + " (see config hotkeys)"
        if getattr(self.cfg, "problems", None):
            h["config"] = "CONFIG: " + "; ".join(self.cfg.problems)[:120]
        else:
            h.pop("config", None)
        ve = getattr(self.notifier, "voice_error", None)
        if ve:
            h["voice"] = f"VOICE OFF ({ve[:40]})"
        else:
            h.pop("voice", None)

    NUMPAD_NAV_VKS = (0x0C, 0x21, 0x22, 0x23, 0x24, 0x25, 0x26, 0x27, 0x28, 0x2D, 0x2E)   # numpad with NumLock off

    def _poll_numpad(self):
        """NumLock off + a numpad key pressed (it arrives as Clear/End/Down/...): tell the app, so the
        NumLock warning shows right when it matters. Reads key STATE only (GetAsyncKeyState: no hook,
        no input), and only while Deadlock has focus and NumLock is off."""
        try:
            if "numlock" not in self.app.health or not getattr(self.hk, "game_focused", False):
                return
            gks = self.u32.GetAsyncKeyState
            if any(gks(vk) & 0x8000 for vk in self.NUMPAD_NAV_VKS):
                self.app.note_key_attempt()
        except Exception:
            pass

    def _render(self, v):
        if self.card:
            card = getattr(v, "card", None)
            self._render_card(card if card is not None else v)
            return
        if v.hidden != self._hidden:                   # alpha only - never deiconify (focus theft)
            self._hidden = v.hidden
            self.root.attributes("-alpha", 0.0 if v.hidden else UI["alpha"])
        if not v.hidden:
            self.hud.render(v, self.app)

    PULSE = {"duration_ms": 900, "frame_ms": 45, "rise": 0.13}    # attack ~120 ms, then eased decay

    def _pulse(self, alerts):
        """Glow the alert banner + the exact rows the sound refers to, in sync with the cue.
        Never raises (a cosmetic effect must not cost a tick)."""
        try:
            last = getattr(self, "_last_card", None)
            if not self.card or last is None:
                return
            v, ctx, base, s = last
            if v.hidden:
                return
            rules = {a.rule_id for a in alerts if a.rule_id} | {a.label for a in alerts}
            lit = self._hud_render.render(v, ctx, s=s, flash=rules)
            if lit.size != base.size:
                return
            self._anim = (base, lit, time.monotonic(), s)
            self._anim_step()
        except Exception as e:
            self._anim = None
            self.log.record("overlay", "pulse_failed", error=repr(e)[:200])

    def _anim_step(self):
        anim = getattr(self, "_anim", None)
        if not anim:
            return
        try:
            base, lit, t0, s = anim
            P = self.PULSE
            u = (time.monotonic() - t0) * 1000 / P["duration_ms"]
            if u >= 1:
                self._anim = None
                self._card_sig = None                   # next tick re-renders normally
                return
            k = u / P["rise"] if u < P["rise"] else (1 - (u - P["rise"]) / (1 - P["rise"])) ** 2
            from PIL import Image
            frame = Image.blend(base, lit, max(0.0, min(1.0, k)))
            sh = round(self._hud_render.CARD["shadow"] * s)
            op = max(30, min(100, int(self.cfg.get("card_opacity", 80) or 80))) * 255 // 100
            self.surface.show(frame, self.pos[0] - sh, self.pos[1] - sh, op)
            self.root.after(P["frame_ms"], self._anim_step)
        except Exception as e:
            self._anim = None
            self.log.record("overlay", "pulse_failed", error=repr(e)[:200])

    def _render_card(self, v):
        app = self.app
        mm = getattr(self, "mm", None)
        lay = self.layout
        rv = self.cfg.get("route_view", "zoom")
        mmap = {k: x for k, x in (v.map or {}).items() if k != "player"}   # player moves: not a re-render
        zl = getattr(self, "zoom", None)
        if zl is not None:          # zoomed real minimap: only while the card shows a trip (route_view.visible)
            # same opacity as the card (player feedback: "make its opacity match the top left"; live with the setting)
            op = max(30, min(100, int(self.cfg.get("card_opacity", 80) or 80))) * 255 // 100
            zl.update(v, lay["frame"], app.gd.get("map_radius", 10752), rv, opacity=op)
        if mm is not None:          # route + camp timers live on the in-game minimap (own re-render gate)
            fl, ft, fw, fh = lay["frame"]
            cm = getattr(v, "camp_map", None) or {}
            team = (v.map or {}).get("team", cm.get("team", 0))
            avoid = None
            if zl is not None and not getattr(self, "_capture_excluded", False):
                avoid = zl.capture_rect()          # our glyphs would land in the zoom's capture
            mm.update(None if v.hidden or rv != "minimap" else mmap, team, app.gd.get("map_radius", 10752), (fw, fh), lay["hud_s"],
                      origin=(fl, ft), camps=None if v.hidden or not self.cfg.get("camps_on_minimap", True)
                      else cm.get("camps"), avoid=avoid)
        sl = getattr(self, "shop_layer", None)
        if sl is not None:          # rings over the real shop, only while it is open (and the setting is on)
            from .shop_layer import shop_rings
            sh = getattr(v, "shop", None) or {}
            rect = sh.get("rect") or (lay or {}).get("rect")
            on = bool(self.cfg.get("shop_rings", False)) and not v.hidden
            sl.update(shop_rings(sh, sh.get("picks")) if on else [], rect, lay["hud_s"] if lay else 1.0)
        it = getattr(v, "intel_obj", None)
        sig = (v.hidden, v.clock, v.source, v.header, tuple(v.health), tuple(v.toast), tuple(v.toast_kinds),
               tuple(tuple(sorted((k, repr(x)) for k, x in i.items() if k != "remaining")) for i in v.items),
               tuple(v.route), tuple(v.intel), id(it), repr(mmap), tuple(getattr(v, "build", []) or []),
               getattr(v, "move", ""), getattr(v, "nudge", ""), getattr(v, "next_item", ""), getattr(v, "accent", None),
               getattr(v, "compact", False), getattr(v, "shop_open", False), _icons_gen(),
               tuple(r.get("text", "") + ("*" if r.get("top") else "") for r in getattr(v, "shop_list", None) or []))
        if sig == self._card_sig:
            return                                    # nothing visible changed: no re-render
        self._card_sig = sig
        ctx = {"gd": app.gd, "lane": app.setup.lane if app.setup else "",
               "camps": [c for cs in app.my_camps.values() for c in cs],
               "map_rotate": self.cfg.get("map_rotate_team1", True)}
        if mm is not None and not self.cfg.get("card_map", False):
            v.map = {}
        s = self.scale
        img = self._hud_render.render(v, ctx, s=s)
        from .placement import fit_scale
        fs = fit_scale(lay, img.height - 2 * round(self._hud_render.CARD["shadow"] * s))
        if fs is not None:                         # too tall: shrink a little so it clears the lower-left HUD
            s = fs
            img = self._hud_render.render(v, ctx, s=s)
        self._last_card = (v, ctx, img, s)
        if getattr(self, "_anim", None) and not v.hidden:   # a pulse is playing: it owns the surface
            return
        sh = round(self._hud_render.CARD["shadow"] * s)
        op = max(30, min(100, int(self.cfg.get("card_opacity", 80) or 80))) * 255 // 100
        ok = self.surface.show(img, self.pos[0] - sh, self.pos[1] - sh, 0 if v.hidden else op)
        det = getattr(self, "detector", None)
        if det is not None and hasattr(det, "set_exclusions"):      # don't let detection read our own card
            x0, y0 = self.pos[0] - sh, self.pos[1] - sh
            det.set_exclusions([] if v.hidden else [(x0, y0, x0 + img.width, y0 + img.height)])
        if not ok and not getattr(self, "_ulw_logged", False):
            self._ulw_logged = True
            self.log.record("overlay", "update_layered_failed", err=ctypes.GetLastError())

    # ------------------------------------------------------------- updates
    def _start_update_watch(self, every_s=None):
        """Installed copies: check the update source every AUTO_UPDATE['check_s'] in the background.
        The result is shown ONLY in the control center (never on the in-game card)."""
        import threading
        from pathlib import Path
        root = Path(__file__).resolve().parent.parent
        if not (root / "install.json").exists() or not (root / "launch.py").exists():
            return                                   # running from the dev tree

        def loop():
            from . import launcher
            while True:
                try:
                    v, _ = launcher.check(root)
                    self.update = {"available": bool(v), "version": (v or "")[:8]}
                except Exception as e:
                    self.update = {"available": False, "error": repr(e)[:120]}
                time.sleep(every_s or AUTO_UPDATE["check_s"])
        threading.Thread(target=loop, daemon=True, name="update-watch").start()

    def restart_to_update(self, open_control=True):
        """Hand over to the launcher (it waits for us to exit, updates, relaunches)."""
        import os
        import subprocess
        from pathlib import Path
        root = Path(__file__).resolve().parent.parent
        from .launcher import pythonw
        args = [pythonw(), str(root / "launch.py")] + (["--open"] if open_control else []) + \
            ["--after-pid", str(os.getpid())]
        subprocess.Popen(args, cwd=root, creationflags=getattr(subprocess, "DETACHED_PROCESS", 0))
        self.app.quit_requested = True

    def _auto_update(self, now):
        """Auto-update (2026-12-04, player: "make the app update automatically when we release"): a found
        update installs ITSELF - but only between matches (no match clock for AUTO_UPDATE['idle_s']),
        never mid-match. The overlay comes back on its own a few seconds later; no prompt, no pop-up."""
        import time as _t
        if not (self.update or {}).get("available") or not AUTO_UPDATE["enabled"]:
            self._idle_since = None
            return False
        if now is not None:                          # in a match (or its clock is live): wait
            self._idle_since = None
            return False
        w = _t.monotonic()
        if getattr(self, "_idle_since", None) is None:
            self._idle_since = w
            return False
        if w - self._idle_since < AUTO_UPDATE["idle_s"]:
            return False
        self.log.record("overlay", "auto_update", version=self.update.get("version"))
        self.restart_to_update(open_control=False)
        return True

    # --------------------------------------------------------- control center
    def open_control(self):
        p = self._control_proc
        if p is not None and p.poll() is None:
            return                                     # already open
        from .control import open_window
        self._control_proc = open_window(self.control.url, self.log)

    def _why_safe(self):
        try:
            return self.app.why()
        except Exception:
            return None

    def snapshot(self, v):
        """Everything the control center shows; built on the UI thread."""
        app, cfg = self.app, self.cfg
        it = getattr(v, "intel_obj", None)
        hk = self.hk
        dead = set(getattr(hk, "failed", [])) | set(getattr(hk, "skipped_altgr", [])) if hk else set()
        keys = []
        if hk is not None:
            for combo, action in sorted(hk.binds.items(), key=lambda kv: kv[1]):
                status = ("taken" if combo in getattr(hk, "failed", []) else
                          "skipped" if combo in getattr(hk, "skipped_altgr", []) else "ok")
                keys.append({"combo": combo, "action": action, "status": status})
        try:
            fails = [{"ts": r[0], "component": r[1], "kind": r[2], "detail": r[3]} for r in self.log.recent(40)]
        except Exception:
            fails = []
        rules_ = [{"id": rid, "label": r.get("label", rid), "audio": bool(r.get("audio_at")),
                   "muted": rid in app.mute} for rid, r in app.policy["rules"].items()]
        return {
            "ready": True, "clock": v.clock, "source": v.source, "header": v.header, "health": v.health,
            "toasts": v.toast, "items": v.items, "route": v.route,
            "intel": None if it is None else {
                "matchups": [{"enemy": m.enemy, "wr": m.lane_wr, "n": m.n} for m in it.matchups],
                "buy": [{"name": p.name, "lift": p.lift, "n": p.n} for p in it.buy],
                "avoid": [{"name": p.name, "lift": p.lift, "n": p.n} for p in it.avoid],
                "spikes": [{"enemy": sp.enemy, "item": sp.item, "at": sp.at_s} for sp in it.spikes],
                "note": it.note, "scored": getattr(it, "scored", False)},
            "intel_loading": it is None and bool(app.setup and app.setup.hero),
            "setup": None if not app.setup else {"hero": app.setup.hero, "team": app.setup.team,
                                                 "lane": app.setup.lane, "enemies": app.setup.enemies},
            "heroes": [h["name"] for h in app.gd.get("heroes", [])],
            "lanes": [l["name"] for l in app.gd.get("lanes", [])],
            "config": {k: cfg.get(k) for k in ("voice", "mute", "intel_min_badge", "show_map", "map_rotate_team1", "card_opacity", "cue_volume",
                                               "card_ui", "route_collapse_after_s", "onboarded", "hud_inset_21x9",
                                               "coach", "use_match_record", "camps_on_minimap", "route_view", "box_view",
                                               "hide_overlay_from_recordings", "shop_rings")},
            "coach": self._coach_public(),
            "env": dict(self._env, numlock=_numlock_safe()),
            "why": self._why_safe(),
            "rules": rules_, "hotkeys": keys, "orphans": sorted({a for c, a in (hk.binds.items() if hk else [])}
                                                                 - {a for c, a in (hk.binds.items() if hk else [])
                                                                    if c not in dead}),
            "game_focused": bool(getattr(hk, "game_focused", False)),
            "data": {"client_version": app.gd.get("client_version"), "note": getattr(app, "data_note", "")},
            "build_lines": app.build_plan.lines() if app.build_plan is not None else [],
            "best_builds": None if app.best_builds is None else {
                "lines": app.best_builds.lines(), "ok": app.best_builds.ok,
                "builds": [{"name": b.name, "wr": b.shrunk, "lb": b.lb, "matches": b.matches, "players": b.players,
                            "clear": b.clear, "phases": b.phases} for b in app.best_builds.best],
                "avg": app.best_builds.hero_avg, "window": app.best_builds.window},
            "briefing": app.briefing.to_dict() if app.briefing is not None else None,
            "abilities": _abilities_public(getattr(app, "ability_rec", None)),
            "move": v.move,
            "team_lines": app.team_intel.lines() if app.team_intel is not None else [],
            "detected": {k: (app._det or {}).get(k) for k in ("my_hero", "team_name", "lane", "ally_laner",
                                                              "enemy_laners", "enemies", "my_souls", "my_items")},
            "update": self.update,
            "failures": fails,
        }

    # ------------------------------------------------------------- coach mode
    def set_coach(self, on):
        """Coach mode on/off (Settings). Off discards the match being recorded; reviews stay saved."""
        app = self.app
        if on and app.coach is None:
            try:
                from .coach_live import CoachSession, windows_match_id_reader
                read, close = windows_match_id_reader(self.log)
                app.coach = CoachSession(app.gd, log=self.log, api=getattr(app.intel_svc, "api", None),
                                         use_match_record=self.cfg.get("use_match_record", True),
                                         read_match_id=read, close_reader=close)
            except Exception as e:
                self.log.record("coach", "start_failed", error=repr(e)[:300])
        elif not on and app.coach is not None:
            app.coach.stop(finish=False)
            app.coach = None
        self._coach_hist_at = -1e18

    def _coach_public(self):
        """Review page data: the live session's, or (coach off) the saved history only."""
        try:
            from .coach import COACH_POLICY
            disclosure = COACH_POLICY["use_match_record_disclosure"]
            if self.app.coach is not None:
                d = self.app.coach.public()
            else:
                now = time.monotonic()
                if now - getattr(self, "_coach_hist_at", -1e18) >= 30:
                    from .coach import History
                    from .coach_live import history_public
                    self._coach_hist_at, self._coach_hist = now, history_public(History())
                h = getattr(self, "_coach_hist", None) or {}
                d = {"enabled": False, "recording": False, "samples": 0, "finishing": False,
                     "latest": h.get("latest"), "past": h.get("past", []), "trends": h.get("trends", [])}
            d["disclosure"] = disclosure
            return d
        except Exception as e:
            self.log.record("coach", "public_failed", error=repr(e)[:200])
            return {"enabled": bool(self.app.coach), "error": "unavailable"}

    def _control_request(self, kind, body):
        app, cfg = self.app, self.cfg
        try:
            if kind == "action":
                act = str(body.get("action", ""))
                if act == "app:restart_update":
                    self.restart_to_update()
                elif act == "match:new":
                    app.handle("clock:start")
                    app.handle("clock:start")              # explicit button = already confirmed
                else:
                    app.handle(act)
            elif kind == "quit":
                app.quit_requested = True
            elif kind == "setup":
                names = {h["name"].lower(): h["name"] for h in app.gd.get("heroes", [])}
                hero = names.get(str(body.get("hero", "")).strip().lower(), "")
                enemies = [names[e.strip().lower()] for e in body.get("enemies", [])
                           if isinstance(e, str) and e.strip().lower() in names]
                team = 1 if body.get("team") in (1, "1") else 0
                lane = body.get("lane") if body.get("lane") in [l["name"] for l in app.gd.get("lanes", [])] \
                    else cfg["lane"]
                mt = str(body.get("match_time") or "").strip()
                if mt:
                    m_, _, s_ = mt.partition(":")
                    app.undo_stack.append(("clock", app.clock.read(), app.wall()))
                    app.clock.set(int(m_) * 60 + int(s_ or 0))
                cfg.update(hero=hero, team=team, lane=lane, enemies=enemies)
                app.manual_setup(Setup(hero, team, lane, enemies))
                cfg.save()
                app._toast("Match setup updated")
            elif kind == "settings":
                if "voice" in body:
                    cfg["voice"] = bool(body["voice"])
                    self.notifier.voice_enabled = cfg["voice"]
                if "mute" in body and isinstance(body["mute"], list):
                    cfg["mute"] = [m for m in body["mute"] if isinstance(m, str)]
                    app.set_mute(cfg["mute"])
                if "show_map" in body:
                    cfg["show_map"] = app.show_map = bool(body["show_map"])
                if "cue_volume" in body:
                    cfg["cue_volume"] = max(0, min(100, int(body["cue_volume"] or 0)))
                    self.notifier.volume = cfg["cue_volume"]
                    if body.get("preview"):
                        self.notifier.say(["preview"], "now")
                if "card_opacity" in body:
                    cfg["card_opacity"] = max(30, min(100, int(body["card_opacity"] or 80)))
                    self._card_sig = None                     # re-push with the new opacity now
                if "map_rotate_team1" in body:
                    cfg["map_rotate_team1"] = bool(body["map_rotate_team1"])
                if "camps_on_minimap" in body:
                    cfg["camps_on_minimap"] = bool(body["camps_on_minimap"])
                if body.get("route_view") in ("zoom", "minimap", "off"):
                    cfg["route_view"] = body["route_view"]
                if body.get("box_view") in ("chain", "nearby", "route", "off"):
                    cfg["box_view"] = body["box_view"]
                    app.set_box_view(body["box_view"])
                if "hide_overlay_from_recordings" in body:
                    cfg["hide_overlay_from_recordings"] = bool(body["hide_overlay_from_recordings"])
                    self._capture_policy()
                if "shop_rings" in body:
                    cfg["shop_rings"] = bool(body["shop_rings"])
                    if cfg["shop_rings"] and self._ensure_shop_layer() is not None:
                        self._capture_policy()             # the new window is left out of recordings too
                if "use_match_record" in body:
                    cfg["use_match_record"] = bool(body["use_match_record"])
                    if app.coach is not None:
                        app.coach.set_use_match_record(cfg["use_match_record"])
                if "coach" in body:
                    cfg["coach"] = bool(body["coach"])
                    self.set_coach(cfg["coach"])
                if "onboarded" in body:                       # first-run walkthrough dismissed / reopened
                    cfg["onboarded"] = bool(body["onboarded"])
                if body.get("hud_inset_21x9") in ("auto", "on", "off"):
                    cfg["hud_inset_21x9"] = body["hud_inset_21x9"]
                    self._inset_at = -1e18                    # re-resolve now; placement follows
                    if getattr(self, "detector", None) is not None:
                        self.detector._inset_at = -1e18
                    self._relayout(force=True)
                    self._env_check(force=True)
                if "intel_min_badge" in body:
                    b = int(body["intel_min_badge"] or 0)
                    cfg["intel_min_badge"] = b if b == 0 or 10 <= b <= 116 else 0
                    if app.intel_svc is not None and hasattr(app.intel_svc, "pol"):
                        app.intel_svc.pol = dict(app.intel_svc.pol, min_average_badge=cfg["intel_min_badge"] or None)
                    app.min_badge = cfg["intel_min_badge"] or None
                    app._finder_key = None                    # re-rank builds for the new rank band
                    if app.setup:
                        app.apply_setup(app.setup)            # same lane/team: refreshes intel only
                cfg.save()
                self._card_sig = None
        except Exception as e:
            self.log.record("control", "request_failed", kind=kind, error=repr(e)[:300])
            app._toast("That change couldn't be applied (logged)")

    # ----------------------------------------------------------------- setup
    def open_setup(self):
        """Interactive (focusable) window - only ever opened on request."""
        if self._setup_win is not None and self._setup_win.winfo_exists():
            return
        w = self._setup_win = tk.Toplevel(self.root)
        w.title("Deadlock timers - match setup")
        w.attributes("-topmost", True)
        heroes = [h["name"] for h in self.app.gd["heroes"]]
        lanes = [l["name"] for l in self.app.gd["lanes"]]
        cfg = self.cfg
        vals = {"hero": tk.StringVar(value=cfg["hero"]), "team": tk.IntVar(value=cfg["team"]),
                "lane": tk.StringVar(value=cfg["lane"]), "voice": tk.BooleanVar(value=cfg["voice"])}
        enemies = [tk.StringVar(value=(list(cfg["enemies"]) + ["", "", ""])[i]) for i in range(3)]
        grid = ttk.Frame(w, padding=12)
        grid.pack()
        row = 0

        def add(label, widget):
            nonlocal row
            ttk.Label(grid, text=label).grid(row=row, column=0, sticky="w", pady=3)
            widget.grid(row=row, column=1, sticky="we", pady=3)
            row += 1
        add("Your hero", ttk.Combobox(grid, values=heroes, textvariable=vals["hero"], width=22))
        tf = ttk.Frame(grid)
        for i, name in enumerate(("Hidden King (amber)", "Archmother (sapphire)")):
            ttk.Radiobutton(tf, text=name, value=i, variable=vals["team"]).pack(anchor="w")
        add("Your team", tf)
        add("Your lane", ttk.Combobox(grid, values=lanes, textvariable=vals["lane"], state="readonly", width=22))
        for i in range(3):
            add(f"Enemy laner {i + 1}", ttk.Combobox(grid, values=[""] + heroes, textvariable=enemies[i], width=22))
        add("Voice callouts", ttk.Checkbutton(grid, variable=vals["voice"]))
        clock_now = self.app.clock.read()
        at = tk.StringVar(value="")
        cur = "unset" if clock_now is None else f"{int(clock_now) // 60}:{int(clock_now) % 60:02d}"
        add(f"Match time now (now {cur})", ttk.Entry(grid, textvariable=at, width=10))
        err = ttk.Label(grid, text="", foreground="#c33")
        err.grid(row=row + 1, column=0, columnspan=2)

        def ok():
            names = {h.lower(): h for h in heroes}
            hero = vals["hero"].get().strip()
            ens = [e.get().strip() for e in enemies if e.get().strip()]
            bad = [n for n in [hero] + ens if n and n.lower() not in names]
            if bad:
                err.config(text="Unknown hero: " + ", ".join(bad))
                return
            if at.get().strip():
                try:
                    m_, _, s_ = at.get().strip().partition(":")
                    secs = int(m_) * 60 + int(s_ or 0)
                except ValueError:
                    err.config(text="Match time must look like 7:32")
                    return
                self.app.undo_stack.append(("clock", self.app.clock.read(), self.app.wall()))
                self.app.clock.set(secs)
            cfg.update(hero=names.get(hero.lower(), ""), team=int(vals["team"].get()), lane=vals["lane"].get(),
                       enemies=[names[e.lower()] for e in ens], voice=bool(vals["voice"].get()))
            self.notifier.voice_enabled = cfg["voice"]
            self.app.apply_setup(Setup(cfg["hero"], cfg["team"], cfg["lane"], cfg["enemies"]))
            if cfg.save() is False:
                self.app._toast("Config not saved (logged)")
            w.destroy()
        ttk.Button(grid, text="Start / Update", command=ok).grid(row=row, column=0, columnspan=2, pady=(10, 0))
        w.bind("<Return>", lambda e: ok())
        w.bind("<Escape>", lambda e: w.destroy())


# ---------------------------------------------------------------------- main
def _numlock_safe():
    try:
        return numlock_on()
    except Exception:
        return None


def make_clock(kind, log):
    """-> (clock, problem or None). OCR unavailable -> manual clock, shown as a problem."""
    try:
        return CLOCK_SOURCES[kind](log=log), None
    except Exception as e:
        log.record("overlay", "clock_unavailable", kind=kind, error=repr(e)[:300])
        return ManualClock(), f"HUD CLOCK OFF ({type(e).__name__}) - manual: Ctrl+Alt+Home at 0:00"


def refresh_if_stale(app, cfg, log, actions):
    """Self-healing data: if the installed game is newer than our data, try to
    rebuild gamedata in the background and hot-swap the rules."""
    import threading
    game_v = installed_client_version()
    data_v = app.gd.get("client_version")
    missing = data_v is None                      # fallback data: refreshing is the fix
    if not missing and (game_v is None or game_v <= data_v):
        return
    game_v = game_v or 0
    if not missing:
        app.data_note = f"Game updated to build {game_v} - fetching matching data..."
    if not cfg.get("auto_refresh_data"):
        return

    def run():
        try:
            from .datarefresh import refresh
            gd = refresh()          # all-or-nothing: raises without touching files on any failure
            newer = data_v is None or gd["client_version"] > data_v
            if newer:                              # better than what we run, even if the API lags
                actions.put(("data_swap", gd, rules.build_policy(gd), IntelService(gd, log=log)))
            if gd["client_version"] >= game_v:
                app.health.pop("data", None)
                if gd.get("timer_changes"):
                    log.record("data", "timer_changes", changes=gd["timer_changes"])
                    app.health["data_changes"] = "PATCH CHANGED TIMERS: " + "; ".join(gd["timer_changes"])[:150]
            else:
                app.health.pop("data", None)          # not fixable by the player: no red line on the card
                app.data_note = (f"Game updated to build {game_v}; stats service still on {gd['client_version']}. "
                                 f"Using that data until it catches up (checked again next start).")
        except BaseException as e:   # incl. schema errors: never die silently
            log.record("data", "auto_refresh_failed", error=repr(e)[:300])
            app.health["data"] = ("GAME DATA MISSING - refresh failed (offline?)" if missing else
                                  f"DATA v{data_v} < GAME v{game_v} - refresh failed (logged)")
    threading.Thread(target=run, daemon=True).start()


def main(argv=None):
    ap = argparse.ArgumentParser(description="Deadlock timers overlay")
    ap.add_argument("--clock", choices=sorted(CLOCK_SOURCES), help="override config clock source")
    ap.add_argument("--at", help="current match time m:ss (manual clock)")
    ap.add_argument("--setup", action="store_true", help="open the match setup window on start")
    ap.add_argument("--open", action="store_true", help="open the control center on start")
    a = ap.parse_args(argv)
    from .control import running_instance, open_window
    inst = running_instance()
    if inst is not None:              # single instance: just bring up the control center
        open_window(f"http://127.0.0.1:{inst[0]}/#t={inst[1]}")
        return
    log = FailureLog()
    log.record("overlay", "start", dpi_aware=_DPI_OK)
    cfg = Config(log=log)
    set_game_dir(cfg.get("game_dir"))
    clock, clock_problem = make_clock(a.clock or cfg["clock"], log)
    if a.at:
        m, _, s = a.at.partition(":")
        clock.set(int(m) * 60 + int(s or 0))
    try:
        gd = load_gamedata()
        policy = rules.build_policy(gd)
        data_problem = None
    except Exception as e:      # missing/corrupt data must not stop the timers
        log.record("overlay", "gamedata_failed", error=repr(e)[:300])
        gd = {"heroes": [], "lanes": [], "camps": [], "lane_paths": {}, "breakables": [], "items": [],
              "map_radius": 10752, "client_version": None}
        policy = rules._safe_policy()
        data_problem = "GAME DATA MISSING - fallback timers, no routes/intel"
    from .app import APP_POLICY
    pol = dict(APP_POLICY, route_collapse_after_s=cfg.get("route_collapse_after_s", 840))
    from .intel import INTEL_POLICY
    ipol = dict(INTEL_POLICY, min_average_badge=cfg.get("intel_min_badge") or None)
    app = App(clock, policy, gd, grid=load_grid(), intel=IntelService(gd, log=log, pol=ipol), log=log, pol=pol,
              mute=cfg.get("mute", []), session_path=app_dir() / "session.json")
    app.show_map = bool(cfg.get("show_map", True))
    app.box_view = cfg.get("box_view", "chain")
    if data_problem:
        app.health["data"] = data_problem
    if clock_problem:
        app.health["clock"] = clock_problem
    if cfg["hero"]:
        app.apply_setup(Setup(cfg["hero"], cfg["team"], cfg["lane"], cfg["enemies"]))
    app.load_session()
    notifier = Notifier(voice=cfg["voice"], beep=cfg["beep"], log=log)
    notifier.volume = cfg.get("cue_volume", 35)
    actions = queue.Queue()                      # exists before hotkeys can fire
    hk = Hotkeys(actions.put, bindings(cfg.get("hotkeys")), log)
    control = None
    try:
        from .control import ControlServer
        control = ControlServer(actions, log)
    except Exception as e:
        log.record("overlay", "control_server_failed", error=repr(e)[:300])
    ov = Overlay(app, cfg, log, notifier, hk.failed, actions, hk=hk, control=control)
    try:                                           # team-wide intel + build planner
        from .teamintel import TeamIntelService
        app.team_svc = TeamIntelService(gd, log=log, installed_build=installed_client_version())
    except Exception as e:
        log.record("overlay", "team_intel_unavailable", error=repr(e)[:300])
    try:                                           # highest-WR builds (statistically gated)
        from .buildfinder import BuildFinder
        from .buildplan import load_facts as _lf
        from .teamintel import patch_min_unix
        app.build_finder = BuildFinder(gd, app.intel_svc.api, log=log, patch_min_unix=patch_min_unix(_lf(gd)))
        app.min_badge = cfg.get("intel_min_badge") or None
    except Exception as e:
        log.record("overlay", "build_finder_unavailable", error=repr(e)[:300])
    try:                                           # ability order vs lane opponents (data-gated, cached)
        from .abilities import AbilityAdvisor
        from .buildplan import load_facts as _lf2
        from .teamintel import patch_min_unix as _pmu
        app.ability_advisor = AbilityAdvisor(gd, api=app.intel_svc.api, log=log, patch_min_unix=_pmu(_lf2(gd)))
    except Exception as e:
        log.record("overlay", "abilities_unavailable", error=repr(e)[:300])
    try:                                           # situational picks for the shop rings (optional public API)
        from .situational import SituationalAdvisor
        app.advisor = SituationalAdvisor(gd, log=log)
    except Exception as e:
        log.record("overlay", "advisor_unavailable", error=repr(e)[:300])
    try:                                           # Fable-designed strategy engine (local, deterministic)
        from .strategy import Strategist
        from .buildplan import load_facts
        app.strategist = Strategist(gd, facts=load_facts(gd), log=log)
    except Exception as e:
        log.record("overlay", "strategist_unavailable", error=repr(e)[:300])
    try:                                           # automatic hero/team/lane detection (screen read)
        from .detect import MatchDetector
        ov.detector = MatchDetector(log=log, gamedata=gd, hud_inset=ov.hud_inset)
        ov.detector.start()
        app.detector_active = True
    except Exception as e:
        log.record("overlay", "detector_unavailable", error=repr(e)[:300])
    if cfg.get("coach"):                           # coach mode (opt-in): silent recorder -> post-match review
        ov.set_coach(True)
    ov._env_check(force=True)
    refresh_if_stale(app, cfg, log, actions)
    if a.setup or not cfg["hero"] or a.open:
        ov.root.after(400, ov.open_control if control is not None else ov.open_setup)
    ov.root.mainloop()


def _icons_gen():
    """Game icon set version: the card re-renders once the install's art has loaded."""
    from . import game_icons
    return game_icons.generation()


if __name__ == "__main__":
    main()
