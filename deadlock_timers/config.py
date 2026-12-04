"""User config (persisted) + installed-game detection.

Failure-as-data: every key is validated against the type of its DEFAULTS value; a bad
key falls back to its default and is listed in `.problems` (+ a failure row). A corrupt
file is moved aside to config.corrupt-YYYYmmdd-HHMMSS.json. save() never raises.
"""
import json
import os
import re
import time
from pathlib import Path

DEFAULTS = {
    "hero": "", "team": 0, "lane": "Broadway", "enemies": ["", ""],
    "voice": False, "beep": True,   # narrator off by default: polished SFX cues + synced visual pulse
    "show_map": True, "map_px": 180,
    "map_rotate_team1": True,    # rotate the route map 180 deg for Archmother (like the minimap)
    "ui_x": 6, "ui_y": 24, "ui_layout": 2,   # 1080p: clear of the top hero bar and the bottom-left HUD
    "clock": "ocr",              # "ocr" (falls back to manual) or "manual"
    "hotkeys": {},               # overrides, e.g. {"ctrl+alt+n": "box:took"}
    "auto_refresh_data": True,
    "mute": [],                  # rule ids whose alerts are silent
    "card_opacity": 80,          # overlay card opacity in % (30-100)
    "cue_volume": 35,            # sound-effect volume in % (0-100); quiet by default
    "route_view": "zoom",        # box route: "zoom" (zoomed real minimap above the map) | "minimap" (drawn on
                                 # Deadlock's own minimap) | "off"
    "box_view": "chain",         # what the box view shows: "chain" (the boxes chained like the pros walk them,
                                 # only while you are breaking boxes) | "nearby" (every box up around you, also
                                 # only while boxing) | "route" (planned short trips after your wave) | "off"
    "hide_overlay_from_recordings": True,   # our windows are left out of OBS / screen shares / screenshots
                                 # (and out of our own screen reads); off = they show up in recordings
    "route_on_minimap": True,    # the minimap layer window (camp timers; the route there when route_view=minimap)
    "card_map": False,           # also show the small route map inside the card
    "camps_on_minimap": True,    # camps / Sinner's on a respawn timer drawn on Deadlock's minimap (all match)
    "shop_rings": False,         # numbered rings over the real shop (off: the card's SHOP list does the job;
                                 # the player 2026-11-28 "the 'point out items' is just useless")
    "coach": False,              # coach mode: silently record the match, review it afterwards (opt-in)
    "use_match_record": True,    # coach: read the public match record by match id (exact soul breakdown)
    "card_ui": True,             # Pillow card overlay (False = plain Tk canvas fallback)
    "intel_min_badge": 0,        # 0 = all ranks; e.g. 70 = only matches averaging Phantom+
    "route_collapse_after_s": 840,
    "onboarded": False,          # first-run walkthrough in the control center dismissed
    "hud_inset_21x9": "auto",    # ultrawide HUD layout: "auto" (read the game's setting) | "on" | "off"
    "game_dir": "",              # Deadlock's game\citadel folder, only if it isn't found automatically
}

# Extra value constraints beyond "same type as the default".
CONFIG_POLICY = {
    "team": lambda v: v in (0, 1),
    "map_px": lambda v: 120 <= v <= 400,
    "clock": lambda v: v in ("ocr", "manual"),
    "route_collapse_after_s": lambda v: v >= 0,
    # containers are checked element by element (a bad element must not crash startup)
    "enemies": lambda v: all(isinstance(x, str) for x in v),
    "mute": lambda v: all(isinstance(x, str) for x in v),
    "hotkeys": lambda v: all(isinstance(k, str) and isinstance(x, str) for k, x in v.items()),
    "intel_min_badge": lambda v: v == 0 or 10 <= v <= 116,
    "card_opacity": lambda v: 30 <= v <= 100,
    "cue_volume": lambda v: 0 <= v <= 100,
    "hud_inset_21x9": lambda v: v in ("auto", "on", "off"),
    "route_view": lambda v: v in ("zoom", "minimap", "off"),
    "box_view": lambda v: v in ("chain", "nearby", "route", "off"),
}
RENAMED = {"map_flip_team1": ("map_rotate_team1", lambda old: not bool(old))}  # old True = don't rotate


def _type_ok(default, v):
    if isinstance(default, bool):
        return isinstance(v, bool)
    if isinstance(default, int):
        return isinstance(v, int) and not isinstance(v, bool)
    return isinstance(v, type(default))


def app_dir():
    base = Path(os.environ["LOCALAPPDATA"]) if os.name == "nt" else Path.home() / ".local" / "share"
    d = base / "deadlock-timers"
    d.mkdir(parents=True, exist_ok=True)
    return d


class Config(dict):
    def __init__(self, path=None, log=None):
        super().__init__(json.loads(json.dumps(DEFAULTS)))   # deep copy: no shared lists
        self.path = Path(path) if path else app_dir() / "config.json"
        self.log = log
        self.problems = []
        if self.path.exists():
            self._load()

    def _problem(self, kind, msg, **detail):
        self.problems.append(msg)
        if self.log:
            self.log.record("config", kind, msg=msg, **detail)

    def _load(self):
        try:
            data = json.loads(self.path.read_text(encoding="utf-8-sig"))
            if not isinstance(data, dict):
                raise TypeError(f"top level is {type(data).__name__}, expected an object")
        except Exception as e:    # corrupt config -> defaults, keep a copy for debugging
            where = f" at line {e.lineno} col {e.colno}" if isinstance(e, json.JSONDecodeError) else ""
            backup = self.path.with_name(f"config.corrupt-{time.strftime('%Y%m%d-%H%M%S')}.json")
            try:
                self.path.replace(backup)
                kept = f"; moved to {backup.name}"
            except OSError:
                kept = ""
            self._problem("corrupt", f"CONFIG UNREADABLE{where} ({type(e).__name__}){kept} - using defaults",
                          error=str(e)[:300])
            return
        for old, (new, conv) in RENAMED.items():
            if old in data:
                val = data.pop(old)
                if new not in data:
                    data[new] = conv(val)
        if data.get("ui_layout", 1) < 2:        # v2 card is narrower: move saved v1 positions to the new default
            if (data.get("ui_x"), data.get("ui_y")) in ((16, 24), (16, 150), (20, 260)):
                data["ui_x"], data["ui_y"] = DEFAULTS["ui_x"], DEFAULTS["ui_y"]
            data["ui_layout"] = 2
        for k, v in data.items():
            if k not in DEFAULTS:
                self[k] = v                 # unknown keys are kept (forward compat)
                continue
            default = DEFAULTS[k]
            check = CONFIG_POLICY.get(k)
            if not _type_ok(default, v) or (check and not check(v)):
                self._problem("bad_value", f"CONFIG {k}={json.dumps(v)[:40]} INVALID - using {json.dumps(default)}",
                              key=k)
                continue
            self[k] = v

    def save(self):
        try:
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(dict(self), indent=1), encoding="utf-8")
            tmp.replace(self.path)
            return True
        except Exception as e:
            if self.log:
                self.log.record("config", "save_failed", error=repr(e)[:300])
            return False


# ---------- installed game ----------------------------------------------------
# Found at runtime, in order: config "game_dir" -> Steam (registry SteamPath + every
# library in libraryfolders.vdf + default folders) -> the running game's exe path.
# Nothing found = degraded (Bahnschrift font, no video-mode check), never a crash.
_STEAM_DEFAULT = [r"C:\Program Files (x86)\Steam", r"C:\Program Files\Steam"]
APP_ID = "1422450"
_GAME_DIR_OVERRIDE = None


def set_game_dir(path):
    """Config override for the install folder (game\\citadel, or the Deadlock folder)."""
    global _GAME_DIR_OVERRIDE
    _GAME_DIR_OVERRIDE = str(path or "").strip() or None


def _steam_installs():
    roots = []
    if os.name == "nt":
        try:
            import winreg
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Valve\Steam") as k:
                roots.append(winreg.QueryValueEx(k, "SteamPath")[0])
        except OSError:
            pass
        for hive, key in ((winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Valve\Steam"),
                          (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Valve\Steam")):
            try:
                with winreg.OpenKey(hive, key) as k:
                    roots.append(winreg.QueryValueEx(k, "InstallPath")[0])
            except OSError:
                pass
    else:  # WSL dev
        roots += ["/mnt/c/Program Files (x86)/Steam"]
    roots += _STEAM_DEFAULT
    out, seen = [], set()
    for r in roots:
        key = str(r).replace("/", "\\").rstrip("\\").lower()
        if key not in seen:
            seen.add(key)
            out.append(Path(r))
    return out


def _steam_roots():
    libs = []
    for r in _steam_installs():
        libs.append(r)
        vdf = r / "steamapps" / "libraryfolders.vdf"
        try:
            if vdf.exists():
                libs += [Path(p.replace("\\\\", "\\")) for p in
                         re.findall(r'"path"\s+"([^"]+)"', vdf.read_text(errors="ignore"))]
        except OSError:
            continue
    return libs


def _citadel(p):
    """Accept the citadel folder itself, the game folder or the Deadlock folder."""
    p = Path(p)
    for c in (p, p / "citadel", p / "game" / "citadel"):
        if (c / "steam.inf").exists() or (c / "pak01_dir.vpk").exists():
            return c
    return None


def _deadlock_dir():
    if _GAME_DIR_OVERRIDE:
        d = _citadel(_GAME_DIR_OVERRIDE)
        if d:
            return d
    for lib in _steam_roots():
        d = lib / "steamapps" / "common" / "Deadlock" / "game" / "citadel"
        try:
            if d.exists():
                return d
        except OSError:
            continue
    try:
        from .gamewin import running_game_dir
        return running_game_dir()
    except Exception:
        return None


def game_install_problem():
    """None when the install is found, else a short fixable message."""
    if _deadlock_dir() is not None:
        return None
    return ('DEADLOCK INSTALL NOT FOUND - start the game once, or set "game_dir" in config.json '
            "(fonts + patch checks need it)")


def video_mode():
    """'borderless' | 'fullscreen' | 'windowed' | None (unknown) from video.txt."""
    d = _deadlock_dir()
    if d is None:
        return None
    try:
        txt = (d / "cfg" / "video.txt").read_text(errors="ignore")
    except OSError:
        return None
    val = lambda k: (re.search(rf'"setting\.{k}"\s+"(\d+)"', txt) or [None, None])[1]  # noqa: E731
    if val("fullscreen") == "1":
        return "fullscreen"
    return "borderless" if val("nowindowborder") == "1" else "windowed"


def _convar_files():
    """Deadlock's per-account convar files (newest first)."""
    files = []
    for r in _steam_installs():
        ud = r / "userdata"
        try:
            if not ud.is_dir():
                continue
            files += list(ud.glob(f"*/{APP_ID}/local/cfg/user_convars*.vcfg"))
            files += list(ud.glob(f"*/{APP_ID}/remote/user_convars.vcfg"))
        except OSError:
            continue
    out = []
    for f in files:
        try:
            out.append((f.stat().st_mtime, f))
        except OSError:
            continue
    return [f for _, f in sorted(out, key=lambda t: -t[0])]


def game_convar(name):
    """Value (str) of an archived Deadlock convar from the most recently written
    user_convars file (the account that played last), or None."""
    pat = re.compile(rf'"{re.escape(name)}"\s+"([^"]*)"')
    for f in _convar_files():
        try:
            m = pat.search(f.read_text(errors="ignore"))
        except OSError:
            continue
        if m:
            return m.group(1)
    return None


def hud_inset_21x9(setting="auto"):
    """Is the game's 'Inset HUD for 21x9' on? "on"/"off" override; "auto" reads the
    convar citadel_21x9_clamp_hud; None when unknown (callers assume on, the value
    seen on real installs)."""
    if setting == "on":
        return True
    if setting == "off":
        return False
    v = game_convar("citadel_21x9_clamp_hud")
    if v is None:
        return None
    return v.strip().lower() in ("1", "true")


def installed_client_version():
    """ClientVersion from Deadlock's steam.inf, or None if not found."""
    d = _deadlock_dir()
    cands = ([d] if d else []) + [lib / "steamapps" / "common" / "Deadlock" / "game" / "citadel"
                                  for lib in _steam_roots()]
    for c in cands:
        try:
            m = re.search(r"ClientVersion=(\d+)", (c / "steam.inf").read_text())
            if m:
                return int(m.group(1))
        except OSError:
            continue
    return None
