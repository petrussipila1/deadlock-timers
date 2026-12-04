"""Find Deadlock's own window (ctypes only; importable everywhere, no-ops off Windows).

The game window - never the primary screen - is the reference for every screen
read and every overlay placement: windowed / borderless on a second monitor, any
resolution. Several top-level windows can be titled "Deadlock" (an Explorer folder,
a browser tab, Discord); only one belonging to the game's exe counts.
"""
import ctypes
import os

GAME_WIN_POLICY = {
    "version": "gamewin-1",
    "title": "Deadlock",
    "exes": ("deadlock.exe", "project8.exe"),
    "min_client_px": 100,
}


def _u32():
    u = ctypes.windll.user32
    vp = ctypes.c_void_p
    u.FindWindowExW.argtypes = [vp, vp, ctypes.c_wchar_p, ctypes.c_wchar_p]
    u.FindWindowExW.restype = vp
    u.GetForegroundWindow.restype = vp
    u.IsIconic.argtypes = [vp]
    u.IsWindowVisible.argtypes = [vp]
    u.GetClientRect.argtypes = [vp, ctypes.c_void_p]
    u.ClientToScreen.argtypes = [vp, ctypes.c_void_p]
    u.GetWindowThreadProcessId.argtypes = [vp, ctypes.c_void_p]
    return u


def process_exe(hwnd):
    """Full image path of the process owning hwnd, or '' if it can't be read."""
    try:
        u, k = _u32(), ctypes.windll.kernel32
        pid = ctypes.c_ulong()
        u.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        k.OpenProcess.restype = ctypes.c_void_p
        h = k.OpenProcess(0x1000, False, pid.value)        # PROCESS_QUERY_LIMITED_INFORMATION
        if not h:
            return ""
        try:
            buf, n = ctypes.create_unicode_buffer(1024), ctypes.c_ulong(1024)
            if not k.QueryFullProcessImageNameW(ctypes.c_void_p(h), 0, buf, ctypes.byref(n)):
                return ""
            return buf.value
        finally:
            k.CloseHandle(ctypes.c_void_p(h))
    except Exception:
        return ""


def is_game_exe(path, policy=GAME_WIN_POLICY):
    """'' (unreadable, e.g. elevated game) is trusted: the title already matched."""
    return not path or os.path.basename(path.replace("\\", "/")).lower() in policy["exes"]


def game_hwnd(policy=GAME_WIN_POLICY):
    """HWND of the visible, non-minimised game window, or None (never raises)."""
    if os.name != "nt":
        return None
    try:
        u = _u32()
        hwnd = None
        for _ in range(64):                               # every top-level window with that title
            hwnd = u.FindWindowExW(None, hwnd, None, policy["title"])
            if not hwnd:
                return None
            if u.IsWindowVisible(hwnd) and not u.IsIconic(hwnd) and is_game_exe(process_exe(hwnd), policy):
                return hwnd
    except Exception:
        return None
    return None


def client_rect(hwnd, policy=GAME_WIN_POLICY):
    """(l, t, w, h) of hwnd's client area in physical screen px (caller is DPI aware), or None."""
    try:
        u = _u32()
        r = (ctypes.c_long * 4)()
        if not u.GetClientRect(hwnd, r):
            return None
        pt = (ctypes.c_long * 2)(0, 0)
        u.ClientToScreen(hwnd, pt)
        w, h = r[2] - r[0], r[3] - r[1]
        m = policy["min_client_px"]
        return (pt[0], pt[1], w, h) if w > m and h > m else None
    except Exception:
        return None


def game_rect(policy=GAME_WIN_POLICY):
    hwnd = game_hwnd(policy)
    return client_rect(hwnd, policy) if hwnd else None


def game_is_foreground(policy=GAME_WIN_POLICY):
    if os.name != "nt":
        return False
    try:
        fg = _u32().GetForegroundWindow()
        if not fg:
            return False
        u = _u32()
        n = u.GetWindowTextLengthW(ctypes.c_void_p(fg))
        buf = ctypes.create_unicode_buffer(n + 1)
        u.GetWindowTextW(ctypes.c_void_p(fg), buf, n + 1)
        return buf.value == policy["title"] and is_game_exe(process_exe(fg), policy)
    except Exception:
        return False


def running_game_dir(policy=GAME_WIN_POLICY):
    """game/citadel of the RUNNING game (from its exe path: game/bin/win64/x.exe), or None.
    Finds installs that Steam's registry/library list doesn't."""
    hwnd = game_hwnd(policy)
    exe = process_exe(hwnd) if hwnd else ""
    if not exe:
        return None
    from pathlib import Path
    p = Path(exe).parent
    for _ in range(4):
        cand = p / "citadel"
        if (cand / "steam.inf").exists() or (cand / "pak01_dir.vpk").exists():
            return cand
        p = p.parent
    return None
