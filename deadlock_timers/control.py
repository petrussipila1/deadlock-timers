"""Control center backend: a tiny local JSON API + static UI, hosted by the overlay process.

Security: binds 127.0.0.1 only, random port, and every /api call needs the per-run
token (the UI gets it in its URL). Thread-safety: the HTTP thread never touches the
App. Reads come from `snapshot` (built on the Tk thread every tick); writes are
queued onto the same action queue the hotkeys use and applied on the Tk thread.
"""
import json
import os
import secrets
import subprocess
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from .config import app_dir

UI_DIR = Path(__file__).resolve().parent / "ui"
INSTANCE = "instance.json"
EDGE = [r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe"]
CONTROL_POLICY = {"window": (1040, 720), "max_body": 64 * 1024}


GAME_FONTS = {"reaver-semibold.otf", "reaver-bold.otf", "reaver-regular.otf", "radiance-regular.otf",
              "radiance-semibold.otf", "radiance-bold.otf", "valvepulp-bold.ttf"}


def game_font(name):
    """Path of a whitelisted UI font in the user's Deadlock install (served, never copied)."""
    if name not in GAME_FONTS:
        return None
    try:
        from .config import _deadlock_dir
        d = _deadlock_dir()
        f = d / "panorama" / "fonts" / name if d else None
        return f if f and f.exists() else None
    except Exception:
        return None


def game_icon_png(rule, px=""):
    """PNG of the game's own icon for a whitelisted rule id (game_icons registry), or None."""
    from . import game_icons
    if rule not in game_icons.ICON_POLICY["files"]:
        return None
    try:
        n = int(px) if str(px).isdigit() else None
        return game_icons.png_bytes(rule, min(128, max(8, n)) if n else None)
    except Exception:
        return None


class ControlServer:
    def __init__(self, actions, log):
        self.actions, self.log = actions, log
        self.token = secrets.token_urlsafe(16)
        self.snapshot = {"ready": False}
        self._lock = threading.Lock()
        server = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):          # quiet
                pass

            def _send(self, code, body, ctype="application/json"):
                data = body if isinstance(body, bytes) else json.dumps(body).encode()
                self.send_response(code)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(data)))
                self.send_header("Cache-Control", "no-store")
                self.send_header("X-Content-Type-Options", "nosniff")
                self.end_headers()
                self.wfile.write(data)

            def _authed(self):
                return secrets.compare_digest(self.headers.get("X-Token", ""), server.token)

            def do_GET(self):
                path = self.path.split("?")[0]
                if path in ("/", "/index.html"):
                    return self._send(200, (UI_DIR / "index.html").read_bytes(), "text/html; charset=utf-8")
                if path == "/logo.svg":
                    return self._send(200, (UI_DIR / "logo.svg").read_bytes(), "image/svg+xml")
                if path.startswith("/fonts/"):                  # Deadlock's own UI fonts, from the install
                    f = game_font(path[len("/fonts/"):])
                    if f is None:
                        return self._send(404, {"error": "font"})
                    return self._send(200, f.read_bytes(), "font/otf" if f.suffix == ".otf" else "font/ttf")
                if path.startswith("/icons/") and path.endswith(".png"):   # the game's own icons, from the install
                    from urllib.parse import parse_qs, urlsplit
                    q = parse_qs(urlsplit(self.path).query)
                    if not secrets.compare_digest((q.get("t") or [""])[0], server.token):
                        return self._send(403, {"error": "token"})
                    png = game_icon_png(path[len("/icons/"):-len(".png")], (q.get("px") or [""])[0])
                    return self._send(200, png, "image/png") if png else self._send(404, {"error": "icon"})
                if path == "/api/crosshair/presets":            # pure: never touches the App
                    if not self._authed():
                        return self._send(403, {"error": "token"})
                    from . import crosshair
                    return self._send(200, {"presets": crosshair.preset_list(), "params": crosshair.param_info()})
                if path == "/crosshair/bg":                     # token-gated: it is a picture of the user's screen
                    if not self._authed():
                        return self._send(403, {"error": "token"})
                    from . import crosshair
                    png = crosshair.background_png(app_dir() / "calib", server.log)
                    return self._send(200, png, "image/png") if png else self._send(404, {"error": "no screenshot"})
                if path == "/api/state":
                    if not self._authed():
                        return self._send(403, {"error": "token"})
                    with server._lock:
                        return self._send(200, server.snapshot)
                return self._send(404, {"error": "not found"})

            def do_POST(self):
                if not self._authed():
                    return self._send(403, {"error": "token"})
                n = int(self.headers.get("Content-Length") or 0)
                if n > CONTROL_POLICY["max_body"]:
                    return self._send(413, {"error": "too large"})
                try:
                    body = json.loads(self.rfile.read(n) or b"{}")
                except ValueError:
                    return self._send(400, {"error": "bad json"})
                path = self.path.split("?")[0]
                if path in ("/api/crosshair/encode", "/api/crosshair/decode"):   # pure, answered here, nothing queued
                    from . import crosshair
                    try:
                        return self._send(200, crosshair.handle(path.rsplit("/", 1)[1], body))
                    except ValueError as e:
                        return self._send(400, {"error": str(e)[:200]})
                    except Exception as e:                    # malformed settings: a 400, not a dropped request
                        return self._send(400, {"error": f"bad request ({type(e).__name__})"})
                if path in ("/api/setup", "/api/settings", "/api/action", "/api/quit"):
                    server.actions.put(("control", path.rsplit("/", 1)[1], body))
                    return self._send(202, {"queued": True})
                return self._send(404, {"error": "not found"})

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.httpd.server_address[1]
        threading.Thread(target=self.httpd.serve_forever, daemon=True, name="control-http").start()
        self._write_instance()

    @property
    def url(self):
        return f"http://127.0.0.1:{self.port}/#t={self.token}"

    def publish(self, snap):
        with self._lock:
            self.snapshot = snap

    def _write_instance(self):
        try:
            p = app_dir() / INSTANCE
            tmp = p.with_suffix(".tmp")
            tmp.write_text(json.dumps({"pid": os.getpid(), "port": self.port, "token": self.token}))
            tmp.replace(p)
        except Exception as e:
            self.log.record("control", "instance_write_failed", error=repr(e)[:200])

    def close(self):
        try:
            (app_dir() / INSTANCE).unlink(missing_ok=True)
        except Exception:
            pass
        self.httpd.shutdown()


def open_window(url, log=None):
    """Chromeless app window (Edge --app) with its own profile; falls back to the browser."""
    w, h = CONTROL_POLICY["window"]
    profile = app_dir() / "control-profile"
    for exe in EDGE:
        if os.path.exists(exe):
            try:
                return subprocess.Popen([exe, f"--app={url}", f"--window-size={w},{h}", f"--user-data-dir={profile}",
                                         "--no-first-run", "--disable-features=Translate"],
                                        creationflags=getattr(subprocess, "DETACHED_PROCESS", 0))
            except OSError as e:
                if log:
                    log.record("control", "edge_launch_failed", error=repr(e)[:200])
    import webbrowser
    webbrowser.open(url)
    return None


def running_instance():
    """(port, token) of an already-running overlay, or None."""
    try:
        d = json.loads((app_dir() / INSTANCE).read_text())
        import urllib.request
        req = urllib.request.Request(f"http://127.0.0.1:{d['port']}/api/state", headers={"X-Token": d["token"]})
        with urllib.request.urlopen(req, timeout=1.5) as r:
            if r.status == 200:
                return d["port"], d["token"]
    except Exception:
        return None
    return None
