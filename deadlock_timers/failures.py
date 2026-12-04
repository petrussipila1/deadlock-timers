"""Failure-as-data: every component records problems as queryable rows."""
import json
import os
import sqlite3
import threading
import time
from pathlib import Path

# SQLite can't lock across the WSL<->Windows (\\wsl.localhost) share, so on
# Windows keep the DB on a local NTFS path.
_base = Path(os.environ["LOCALAPPDATA"]) / "deadlock-timers" if os.name == "nt" \
    else Path(__file__).resolve().parent.parent
_base.mkdir(parents=True, exist_ok=True)
DB_PATH = _base / "failures.sqlite"


class FailureLog:
    def __init__(self, path=DB_PATH):
        self.db = sqlite3.connect(str(path), check_same_thread=False)
        self._lock = threading.Lock()     # written from Tk, OCR, intel and hotkey threads
        self.db.execute(
            "CREATE TABLE IF NOT EXISTS failures ("
            "ts REAL, component TEXT, kind TEXT, detail TEXT)"
        )

    def record(self, component, kind, /, **detail):
        # positional-only: a detail field named 'kind' / 'component' (camp kind, request kind, rule kind)
        # must land in detail, not raise TypeError inside the caller's error path
        try:
            with self._lock:
                self.db.execute(
                    "INSERT INTO failures VALUES (?,?,?,?)",
                    (time.time(), component, kind, json.dumps(detail, default=str)),
                )
                self.db.commit()
        except sqlite3.Error:
            pass   # logging must never take the overlay down

    def recent(self, n=50):
        with self._lock:
            return self.db.execute(
                "SELECT ts, component, kind, detail FROM failures ORDER BY ts DESC LIMIT ?", (n,)
            ).fetchall()


class NullLog:
    def record(self, *a, **k):
        pass
