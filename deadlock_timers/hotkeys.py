"""Global hotkeys via Win32 RegisterHotKey (no keyboard hooks, no input injection).

Bindings are "mods+key" -> "action[:arg]" strings; user overrides come from
config["hotkeys"]. Everything that goes wrong is data:
  .failed        combos another app already owns (GetLastError 1409 = TAKEN)
  .invalid       problem strings for unparseable keys / unknown actions
  .skipped_altgr ctrl+alt combos NOT registered because on an installed keyboard
                 layout they type a character (AltGr = Ctrl+Alt; Finnish AltGr+2 = '@')
  .game_focused  True while the foreground window belongs to deadlock.exe

GAME-ONLY actions (kills, boxes, undo, hide) are registered only while Deadlock has
focus, so typing numbers in Discord/a browser is never swallowed. GLOBAL actions
(setup, quit, map, clock:*) are registered all the time.

Bare numpad bindings are also registered with Ctrl / Alt / Ctrl+Alt / Shift, because
RegisterHotKey needs an exact modifier match and Ctrl = crouch in Deadlock.
Note: with NumLock ON, Windows turns Shift+Numpad<digit> into the navigation key
(End, Down, ...) with Shift virtually released, so Shift+numpad usually arrives as a
plain nav key and does NOT fire; we deliberately don't bind nav keys (they're game keys).
"""
import ctypes
import os
import re
import threading
import time

MODS = {"alt": 0x1, "ctrl": 0x2, "shift": 0x4, "win": 0x8}
MOD_ALT, MOD_CONTROL, MOD_SHIFT, MOD_WIN = 0x1, 0x2, 0x4, 0x8
MOD_NOREPEAT = 0x4000
ERROR_HOTKEY_ALREADY_REGISTERED = 1409
WM_HOTKEY, WM_QUIT = 0x0312, 0x0012

VK = {**{str(d): 0x30 + d for d in range(10)}, **{chr(c): c for c in range(ord("A"), ord("Z") + 1)},
      **{f"F{i}": 0x6F + i for i in range(1, 25)},           # F1-F24 (F13-F24 = 0x7C-0x87)
      **{f"NUM{d}": 0x60 + d for d in range(10)},
      "NUM*": 0x6A, "NUM+": 0x6B, "NUM-": 0x6D, "NUM.": 0x6E, "NUM/": 0x6F,
      "HOME": 0x24, "END": 0x23, "LEFT": 0x25, "UP": 0x26, "RIGHT": 0x27, "DOWN": 0x28,
      "PGUP": 0x21, "PGDN": 0x22, "INSERT": 0x2D, "DELETE": 0x2E,
      "PAUSE": 0x13, "SCROLLLOCK": 0x91}
NUMPAD_VKS = set(range(0x60, 0x70)) - {0x6C}                # digits + operators (0x6C = separator)
NUMPAD_VARIANT_MODS = (MOD_CONTROL, MOD_ALT, MOD_CONTROL | MOD_ALT, MOD_SHIFT)

# In-fight marks live on the NUMPAD: in Deadlock Ctrl = crouch and 1-4 = abilities.
# Ctrl+Alt combos remain as laptop fallbacks and for rare admin actions; any that type a
# character on an installed layout (AltGr) are skipped at startup, see _altgr_char().
# Combos another app already owns are reported per PC (HOTKEY ... TAKEN), never assumed;
# setup sits on Ctrl+Alt+O because M and S are commonly taken (GPU / chat overlays).
DEFAULT_BINDINGS = {
    "num1": "kill:small", "num2": "kill:medium", "num3": "kill:large", "num4": "kill:sinner",
    "num5": "kill:mid", "num6": "kill:rift",
    "num7": "box:took", "num8": "box:skip", "num0": "undo", "num9": "hide",
    "ctrl+alt+1": "kill:small", "ctrl+alt+2": "kill:medium", "ctrl+alt+3": "kill:large",
    "ctrl+alt+4": "kill:sinner", "ctrl+alt+b": "kill:mid", "ctrl+alt+r": "kill:rift",
    "ctrl+alt+n": "box:took", "ctrl+alt+k": "box:skip", "ctrl+alt+z": "undo",
    "ctrl+alt+home": "clock:start", "ctrl+alt+left": "clock:-1", "ctrl+alt+right": "clock:1",
    "ctrl+alt+pgdn": "clock:-10", "ctrl+alt+pgup": "clock:10",
    "ctrl+alt+o": "setup", "ctrl+alt+h": "hide", "ctrl+alt+g": "map", "ctrl+alt+q": "quit",
}

ACTIONS = ({f"kill:{k}" for k in ("small", "medium", "large", "sinner", "mid", "rift")}
           | {"box:took", "box:skip", "undo", "hide", "map", "setup", "quit", "clock:start"})
_CLOCK_STEP = re.compile(r"clock:[+-]?\d+(\.\d+)?$")
GLOBAL_ACTIONS = {"setup", "quit", "map"}                   # + every clock:*

HOTKEY_POLICY = {"focus_poll_ms": 300, "game_exe": "deadlock.exe"}


def valid_action(action):
    return action in ACTIONS or bool(_CLOCK_STEP.match(action or ""))


def is_game_only(action):
    return not (action in GLOBAL_ACTIONS or action.startswith("clock:"))


def parse(combo):
    """'ctrl+alt+num1' -> (mods, vk). Raises KeyError on unknown modifier/key."""
    parts = combo.lower().split("+")
    if parts[-1] == "" and len(parts) >= 2 and parts[-2].endswith("num"):  # 'num+' split
        parts = parts[:-2] + [parts[-2] + "+"]
    mods = 0
    for p in parts[:-1]:
        mods |= MODS[p]
    return mods, VK[parts[-1].upper()]


class Bindings(dict):
    """combo -> action dict that also carries the validation `problems` list."""
    problems = ()


def bindings_report(overrides=None):
    """Defaults + user overrides -> (binds, problems).

    A VALID override for an action replaces ALL default combos of that action; mapping a
    combo to "" unbinds it. Invalid overrides are reported and leave the defaults intact."""
    b = dict(DEFAULT_BINDINGS)
    problems = []
    if overrides is not None and not isinstance(overrides, dict):
        return b, [f"HOTKEY OVERRIDES NOT A DICT ({type(overrides).__name__})"]
    for combo, action in (overrides or {}).items():
        combo = str(combo).strip().lower()
        try:
            parse(combo)
        except KeyError:
            problems.append(f"HOTKEY {combo} INVALID KEY")
            continue
        if not action:
            b.pop(combo, None)
            continue
        action = str(action).strip().lower()
        if not valid_action(action):
            problems.append(f"HOTKEY {combo} -> {action} INVALID ACTION")
            continue
        b = {k: v for k, v in b.items() if v != action}
        b[combo] = action
    return b, problems


def bindings(overrides=None):
    """Back-compat wrapper: dict combo->action with `.problems` attached (Hotkeys copies
    them into `.invalid`)."""
    b, problems = bindings_report(overrides)
    out = Bindings(b)
    out.problems = problems
    return out


def numlock_on():
    return bool(ctypes.windll.user32.GetKeyState(0x90) & 1)


# ---------------------------------------------------------------- Win32 helpers
def _altgr_char(user32, mods, vk):
    """Character this ctrl+alt(+shift) combo types on any installed layout, else None."""
    import ctypes.wintypes as wt
    n = user32.GetKeyboardLayoutList(0, None)
    arr = (wt.HKL * max(n, 1))()
    n = user32.GetKeyboardLayoutList(n, arr)
    layouts = list(arr[:n])
    fg = user32.GetForegroundWindow()
    fg_hkl = user32.GetKeyboardLayout(user32.GetWindowThreadProcessId(fg, None)) if fg else 0
    for hkl in [fg_hkl, user32.GetKeyboardLayout(0)] + layouts:
        if not hkl:
            continue
        state = (ctypes.c_ubyte * 256)()
        state[0x11] = state[0xA2] = 0x80          # VK_CONTROL, VK_LCONTROL
        state[0x12] = state[0xA5] = 0x80          # VK_MENU, VK_RMENU (AltGr)
        if mods & MOD_SHIFT:
            state[0x10] = state[0xA0] = 0x80
        sc = user32.MapVirtualKeyExW(vk, 0, hkl)
        buf = ctypes.create_unicode_buffer(8)
        r = user32.ToUnicodeEx(vk, sc, state, buf, 8, 0x4, hkl)  # 0x4: keep kbd state intact
        if r < 0:                                  # dead key (e.g. AltGr+accent) -> types one
            return "dead"
        chars = buf.value[:r] if r else ""
        if any(ord(c) >= 0x20 for c in chars):
            return chars
    return None


def _foreground_exe(user32, kernel32, cache):
    """(pid, lowercase exe basename) of the foreground window's process."""
    import ctypes.wintypes as wt
    hwnd = user32.GetForegroundWindow()
    if not hwnd:
        return 0, ""
    pid = wt.DWORD()
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    pid = pid.value
    if pid in cache:
        return pid, cache[pid]
    name = ""
    h = kernel32.OpenProcess(0x1000, False, pid)   # PROCESS_QUERY_LIMITED_INFORMATION
    if h:
        try:
            buf = ctypes.create_unicode_buffer(1024)
            size = wt.DWORD(1024)
            if kernel32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)):
                name = os.path.basename(buf.value).lower()
        finally:
            kernel32.CloseHandle(h)
    if len(cache) > 64:
        cache.clear()
    cache[pid] = name
    return pid, name


class Hotkeys:
    def __init__(self, on_action, binds, log):
        self.on_action, self.binds, self.log = on_action, binds, log
        self.failed = []            # combos TAKEN by another app (shown as HOTKEY X TAKEN)
        self.invalid = list(getattr(binds, "problems", ()))   # problem strings
        self.skipped_altgr = []     # ctrl+alt combos that type a character on this layout
        self.game_focused = False
        self._stop = threading.Event()
        self._tid = None
        self._ready = threading.Event()
        self._t = threading.Thread(target=self._run, daemon=True, name="hotkeys")
        self._t.start()
        self._ready.wait(2.0)

    # --------------------------------------------------------------- public
    def stop(self, timeout=2.0):
        """Unregister everything and end the hotkey thread."""
        self._stop.set()
        if self._tid:
            try:
                ctypes.windll.user32.PostThreadMessageW(self._tid, WM_QUIT, 0, 0)
            except Exception:
                pass
        self._t.join(timeout)

    # --------------------------------------------------------------- thread
    def _plan(self, user32):
        """[(id, combo, action, mods, vk, game_only, primary)]"""
        explicit = {}
        for combo, action in self.binds.items():
            try:
                explicit[parse(combo)] = (combo, action)
            except KeyError:
                msg = f"HOTKEY {combo} INVALID KEY"
                if msg not in self.invalid:
                    self.invalid.append(msg)
                self.log.record("hotkeys", "bad_binding", combo=combo)
        entries, seen = [], set()
        for (mods, vk), (combo, action) in explicit.items():
            if mods & (MOD_CONTROL | MOD_ALT) == (MOD_CONTROL | MOD_ALT) and not mods & MOD_WIN:
                try:
                    ch = _altgr_char(user32, mods, vk)
                except Exception as e:
                    ch = None
                    self.log.record("hotkeys", "altgr_check_failed", combo=combo, error=repr(e)[:200])
                if ch:
                    self.skipped_altgr.append(combo)
                    self.log.record("hotkeys", "skipped_altgr", combo=combo, action=action, char=ch)
                    continue
            entries.append((combo, action, mods, vk, True))
            seen.add((mods, vk))
        for (mods, vk), (combo, action) in explicit.items():   # numpad modifier variants
            if mods == 0 and vk in NUMPAD_VKS:
                for m in NUMPAD_VARIANT_MODS:
                    if (m, vk) not in seen and (m, vk) not in explicit:
                        seen.add((m, vk))
                        entries.append((combo, action, m, vk, False))
        return [(i, c, a, m, v, is_game_only(a), p)
                for i, (c, a, m, v, p) in enumerate(entries, start=1)]

    def _register(self, user32, e):
        i, combo, action, mods, vk, _, primary = e
        if user32.RegisterHotKey(None, i, mods | MOD_NOREPEAT, vk):
            if primary and combo in self.failed:
                self.failed.remove(combo)
            return True
        err = ctypes.get_last_error()
        if primary:
            if err == ERROR_HOTKEY_ALREADY_REGISTERED:
                if combo not in self.failed:
                    self.failed.append(combo)
                    self.log.record("hotkeys", "register_failed", combo=combo, action=action, winerr=err)
            else:
                msg = f"HOTKEY {combo} REGISTER ERROR {err}"
                if msg not in self.invalid:
                    self.invalid.append(msg)
                    self.log.record("hotkeys", "register_error", combo=combo, action=action, winerr=err)
        else:
            self.log.record("hotkeys", "variant_failed", combo=combo, mods=mods, winerr=err)
        return False

    def _run(self):
        try:
            self._run_inner()
        except Exception as e:      # never die silently
            self.log.record("hotkeys", "thread_crashed", error=repr(e)[:300])
            self._ready.set()

    def _run_inner(self):
        import ctypes.wintypes as wt
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        user32.GetForegroundWindow.restype = wt.HWND
        user32.GetKeyboardLayout.restype = wt.HKL
        user32.GetKeyboardLayout.argtypes = [wt.DWORD]
        user32.GetWindowThreadProcessId.argtypes = [wt.HWND, ctypes.c_void_p]
        user32.MapVirtualKeyExW.argtypes = [wt.UINT, wt.UINT, wt.HKL]
        user32.ToUnicodeEx.argtypes = [wt.UINT, wt.UINT, ctypes.c_void_p, wt.LPWSTR, ctypes.c_int,
                                       wt.UINT, wt.HKL]
        kernel32.OpenProcess.restype = wt.HANDLE
        self._tid = kernel32.GetCurrentThreadId()
        msg = wt.MSG()
        user32.PeekMessageW(ctypes.byref(msg), None, 0, 0, 0)   # create this thread's queue

        plan = []
        try:
            plan = self._plan(user32)
        except Exception as e:
            self.log.record("hotkeys", "plan_failed", error=repr(e)[:300])
        actions = {e[0]: e[2] for e in plan}
        game_plan = [e for e in plan if e[5]]
        active = set()
        for e in plan:              # startup probe: fills .failed for every combo
            try:
                if self._register(user32, e):
                    active.add(e[0])
            except Exception as ex:
                self.log.record("hotkeys", "register_exception", combo=e[1], error=repr(ex)[:200])
        game_on = True              # probe left game combos registered; first poll fixes it
        self._ready.set()

        cache, me = {}, os.getpid()
        poll = HOTKEY_POLICY["focus_poll_ms"] / 1000
        next_poll = 0.0
        try:
            while not self._stop.is_set():
                now = time.monotonic()
                if now >= next_poll:
                    next_poll = now + poll
                    try:
                        pid, exe = _foreground_exe(user32, kernel32, cache)
                        focused = pid != me and exe == HOTKEY_POLICY["game_exe"]
                        self.game_focused = focused
                        if focused != game_on:
                            game_on = focused
                            for e in game_plan:
                                if focused and e[0] not in active:
                                    if self._register(user32, e):
                                        active.add(e[0])
                                elif not focused and e[0] in active:
                                    user32.UnregisterHotKey(None, e[0])
                                    active.discard(e[0])
                    except Exception as ex:
                        self.log.record("hotkeys", "focus_poll_failed", error=repr(ex)[:200])
                wait_ms = max(1, int((next_poll - time.monotonic()) * 1000))
                user32.MsgWaitForMultipleObjects(0, None, False, wait_ms, 0x04FF)  # QS_ALLINPUT
                while user32.PeekMessageW(ctypes.byref(msg), None, 0, 0, 1):        # PM_REMOVE
                    if msg.message == WM_QUIT:
                        self._stop.set()
                        break
                    if msg.message == WM_HOTKEY and msg.wParam in actions and msg.wParam in active:
                        try:
                            self.on_action(actions[msg.wParam])
                        except Exception as ex:
                            self.log.record("hotkeys", "action_failed", action=actions[msg.wParam],
                                            error=repr(ex)[:200])
        finally:
            for i in active:
                user32.UnregisterHotKey(None, i)
            active.clear()
