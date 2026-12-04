"""Control-center backend: token auth, queued (never direct) mutations, snapshot reads."""
import json
import os
import queue
import tempfile
import unittest
import urllib.error
import urllib.request
from unittest import mock


class ControlServerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.env = mock.patch.dict(os.environ, {"LOCALAPPDATA": self.tmp.name, "HOME": self.tmp.name})
        self.env.start()
        from deadlock_timers import control, config
        self.p = mock.patch.object(control, "app_dir", lambda: config.Path(self.tmp.name))
        self.p.start()
        self.q = queue.Queue()

        class L:
            def record(self, *a, **k):
                pass
        self.srv = control.ControlServer(self.q, L())

    def tearDown(self):
        self.srv.close()
        self.p.stop()
        self.env.stop()
        self.tmp.cleanup()

    def req(self, path, body=None, token=True):
        h = {"Content-Type": "application/json"}
        if token:
            h["X-Token"] = self.srv.token
        r = urllib.request.Request(f"http://127.0.0.1:{self.srv.port}{path}", headers=h,
                                   data=None if body is None else json.dumps(body).encode(),
                                   method="GET" if body is None else "POST")
        with urllib.request.urlopen(r, timeout=3) as resp:
            return resp.status, json.loads(resp.read() or b"{}")

    def test_api_requires_token(self):
        with self.assertRaises(urllib.error.HTTPError) as e:
            self.req("/api/state", token=False)
        self.assertEqual(e.exception.code, 403)
        with self.assertRaises(urllib.error.HTTPError):
            self.req("/api/action", {"action": "undo"}, token=False)
        self.assertTrue(self.q.empty())

    def test_posts_are_queued_not_applied(self):
        code, _ = self.req("/api/action", {"action": "undo"})
        self.assertEqual(code, 202)
        self.assertEqual(self.q.get_nowait(), ("control", "action", {"action": "undo"}))

    def test_snapshot_roundtrip_and_instance_file(self):
        self.srv.publish({"ready": True, "clock": "9:30"})
        self.assertEqual(self.req("/api/state")[1]["clock"], "9:30")
        inst = json.loads((self.srv_dir() / "instance.json").read_text())
        self.assertEqual(inst["port"], self.srv.port)

    def test_ui_served_and_unknown_paths_404(self):
        with urllib.request.urlopen(f"http://127.0.0.1:{self.srv.port}/", timeout=3) as r:
            self.assertIn(b"Deadlock Timers", r.read())
        with self.assertRaises(urllib.error.HTTPError) as e:
            self.req("/api/evil", {"x": 1})
        self.assertEqual(e.exception.code, 404)

    def srv_dir(self):
        from deadlock_timers import config
        return config.Path(self.tmp.name)


if __name__ == "__main__":
    unittest.main()
