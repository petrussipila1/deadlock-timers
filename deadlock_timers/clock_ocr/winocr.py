"""Python side of the persistent Windows.Media.Ocr PowerShell worker.

One powershell.exe process for the whole session (startup ~1-2 s, then a few
ms per image). Images are written to %TEMP% (local NTFS, not the WSL share).
Dies/hangs -> killed, logged, restarted on the next call with backoff.
"""
import collections
import json
import os
import queue
import shutil
import subprocess
import tempfile
import threading
import time
from pathlib import Path

WINOCR_POLICY = {
    "version": "winocr-2",
    "ready_timeout_s": 20.0,
    "reply_timeout_s": 2.0,
    "restart_backoff_s": (1, 2, 5, 15, 30, 60),
    "max_starts_per_min": 4,
}

_HERE = Path(__file__).resolve().parent
CREATE_NO_WINDOW = 0x08000000


class OcrUnavailable(RuntimeError):
    pass


class WinOcr:
    def __init__(self, log=None, policy=WINOCR_POLICY):
        self.p, self.log = policy, log
        self.proc, self.lines, self.lang = None, None, None
        self.lock = threading.Lock()
        self.tmpdir = Path(tempfile.gettempdir()) / "deadlock-timers-ocr"
        self.tmpdir.mkdir(parents=True, exist_ok=True)
        self.img_path = self.tmpdir / f"clock_{os.getpid()}_{id(self):x}.bmp"
        self.starts, self._fails_in_row, self._next_try = 0, 0, 0.0
        self._start_times = collections.deque(maxlen=32)
        self.calls, self.total_ms = 0, 0.0

    def _rec(self, kind, **kw):
        if self.log is not None:
            try:
                self.log.record("winocr", kind, **kw)
            except Exception:
                pass

    def _script(self):
        # run a local copy: scripts on the \\wsl.localhost share can hit zone policy
        src = _HERE / "worker.ps1"
        base = Path(os.environ.get("LOCALAPPDATA", tempfile.gettempdir())) / "deadlock-timers"
        base.mkdir(parents=True, exist_ok=True)
        dst = base / "ocr_worker.ps1"
        if not dst.exists() or dst.read_bytes() != src.read_bytes():
            shutil.copyfile(src, dst)
        return dst

    def _start(self):
        cmd = ["powershell.exe", "-NoLogo", "-NoProfile", "-NonInteractive",
               "-ExecutionPolicy", "Bypass", "-File", str(self._script())]
        self.proc = subprocess.Popen(
            cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            encoding="utf-8", bufsize=1, creationflags=CREATE_NO_WINDOW if os.name == "nt" else 0)
        self.lines = q = queue.Queue()
        out = self.proc.stdout

        def pump():
            for line in out:
                q.put(line)
            q.put(None)
        threading.Thread(target=pump, daemon=True, name="winocr-pump").start()
        hello = self._reply(self.p["ready_timeout_s"])
        if not hello or not hello.get("ready"):
            err = (hello or {}).get("err", "no ready line")
            self._kill()
            raise OcrUnavailable(f"OCR worker failed to start: {err}")
        self.lang = hello.get("lang")
        self._rec("worker_started", lang=self.lang, starts=self.starts)

    def _reply(self, timeout):
        try:
            line = self.lines.get(timeout=timeout)
        except queue.Empty:
            return None
        if line is None:
            return None
        try:
            return json.loads(line)
        except ValueError:
            return {"ok": False, "err": f"bad json: {line[:200]!r}"}

    def _kill(self):
        p, self.proc = self.proc, None
        if p is not None:
            try:
                p.kill()
            except Exception:
                pass

    def _fail(self, kind, **kw):
        """Any worker failure (start, send, timeout, death): kill it and back off
        exponentially; logged ONCE per backoff, never once per call."""
        self._kill()
        now = time.monotonic()
        b = self.p["restart_backoff_s"]
        wait = b[min(self._fails_in_row, len(b) - 1)]
        self._fails_in_row += 1
        recent = [t for t in self._start_times if now - t < 60]
        if len(recent) >= self.p["max_starts_per_min"]:
            wait = max(wait, 60.0)
            kw["restart_cap"] = len(recent)
        self._next_try = now + wait
        self._rec(kind, backoff_s=wait, fails_in_row=self._fails_in_row, **kw)

    def _ensure(self):
        if self.proc is not None and self.proc.poll() is None:
            return
        if self.proc is not None:
            self._fail("worker_died", code=self.proc.poll())
        if time.monotonic() < self._next_try:
            raise OcrUnavailable("OCR worker in restart backoff")
        self.starts += 1
        self._start_times.append(time.monotonic())
        try:
            self._start()
        except Exception as e:
            self._fail("worker_start_failed", err=str(e)[:300])
            raise

    def recognize(self, img):
        """PIL image -> {'text','words','ms'} or None on failure (logged)."""
        with self.lock:
            try:
                self._ensure()
            except Exception:
                return None
            try:
                tmp = self.img_path.with_suffix(".tmp.bmp")
                img.save(tmp)
                os.replace(tmp, self.img_path)
                self.proc.stdin.write(str(self.img_path) + "\n")
                self.proc.stdin.flush()
            except Exception as e:
                self._fail("send_failed", err=str(e)[:300])
                return None
            r = self._reply(self.p["reply_timeout_s"])
            if r is None:
                self._fail("reply_timeout", timeout_s=self.p["reply_timeout_s"])
                return None
            self._fails_in_row = 0
            if not r.get("ok"):
                self._rec("ocr_error", err=str(r.get("err"))[:300])
                return None
            self.calls += 1
            self.total_ms += float(r.get("ms", 0))
            return r

    def close(self):
        with self.lock:
            if self.proc is not None:
                try:
                    self.proc.stdin.write("QUIT\n")
                    self.proc.stdin.flush()
                    self.proc.wait(2)
                except Exception:
                    pass
                self._kill()
