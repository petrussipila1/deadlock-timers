"""github_release update source (mocked HTTP), manifest validation, payload build, multi-source check."""
import hashlib
import importlib.util
import io
import json
import tempfile
import unittest
import zipfile
from pathlib import Path

from deadlock_timers import launcher as L

ROOT = Path(__file__).resolve().parent.parent
REPO = "someone/deadlock-timers"
API = L.GITHUB_POLICY["api"].format(repo=REPO)


def payload_zip(files=None):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for name, text in (files or {"deadlock_timers/__init__.py": "", "deadlock_timers/launcher.py": "# v2\n"}).items():
            z.writestr(name, text)
    return buf.getvalue()


def manifest_for(payload, version="f" * 40, min_launcher=2, sha=None):
    return {"schema": 1, "app": "deadlock-timers", "version": version, "commit": version, "min_launcher": min_launcher,
            "created": "2026-11-28T00:00:00+00:00", "payload": "DeadlockTimers-update.zip",
            "assets": {"DeadlockTimers-update.zip": {"sha256": sha or hashlib.sha256(payload).hexdigest(),
                                                     "size": len(payload)}}}


class FakeGitHub:
    """Serves releases/latest (ETag aware), manifest.json and the payload; records every request."""

    def __init__(self, payload, manifest, tag="b-ffffffffffff"):
        self.payload, self.manifest, self.tag = payload, manifest, tag
        self.calls, self.status = [], None

    def __call__(self, url, headers, timeout):
        self.calls.append((url, dict(headers)))
        if url == API:
            if self.status:
                return self.status
            if headers.get("If-None-Match") == '"e1"':
                return 304, {}, b""
            rel = {"tag_name": self.tag, "published_at": "2026-11-28T00:00:00Z",
                   "assets": [{"name": "manifest.json", "browser_download_url": "https://dl/manifest.json"},
                              {"name": "DeadlockTimers-update.zip", "browser_download_url": "https://dl/payload.zip"}]}
            return 200, {"etag": '"e1"'}, json.dumps(rel).encode()
        if url == "https://dl/manifest.json":
            return 200, {}, json.dumps(self.manifest).encode()
        if url == "https://dl/payload.zip":
            return 200, {}, self.payload
        return 404, {}, b""

    def api_calls(self):
        return [c for c in self.calls if c[0] == API]


class GithubReleaseTests(unittest.TestCase):
    def setUp(self):
        self.t = tempfile.TemporaryDirectory()
        self.dd = Path(self.t.name) / "data"
        self.dd.mkdir()
        self._dd = L.data_dir
        L.data_dir = lambda: self.dd
        self.spec = {"kind": "github_release", "repo": REPO, "installed": "a" * 40}

    def tearDown(self):
        L.data_dir = self._dd
        self.t.cleanup()

    def src(self, http, now, spec=None):
        return L.source_github_release(spec or self.spec, http=http, now=now)

    def test_disabled_without_repo(self):
        keep, L.RELEASE_REPO = L.RELEASE_REPO, None    # the placeholder state before go-live
        try:
            http = FakeGitHub(b"", {})
            self.assertEqual(self.src(http, 1000, {"kind": "github_release", "repo": None}), (None, None))
            self.assertEqual(http.calls, [])
        finally:
            L.RELEASE_REPO = keep

    def test_good_release_is_verified_and_staged(self):
        p = payload_zip()
        http = FakeGitHub(p, manifest_for(p))
        v, pkg = self.src(http, 1000)
        self.assertEqual(v, "f" * 40)
        self.assertTrue((Path(pkg) / "__init__.py").exists())
        self.assertEqual((Path(pkg) / "launcher.py").read_text(), "# v2\n")
        self.assertIn("staged", (self.dd / "update.log").read_text())
        n = len(http.calls)
        self.assertEqual(self.src(http, 1001), (v, pkg))          # cached: no poll, no re-download
        self.assertEqual(len(http.calls), n)

    def test_bad_sha_is_rejected_and_not_retried_soon(self):
        p = payload_zip()
        http = FakeGitHub(p, manifest_for(p, sha="0" * 64))
        self.assertEqual(self.src(http, 1000), (None, None))
        self.assertIn("REJECTED", (self.dd / "update.log").read_text())
        self.assertFalse(any((self.dd / "updates").glob("*/deadlock_timers")) if (self.dd / "updates").exists() else False)
        n = len(http.calls)
        self.assertEqual(self.src(http, 1000 + 3600), (None, None))
        self.assertEqual([c for c in http.calls[n:] if "dl/" in c[0]], [])      # no re-download of a rejected tag

    def test_invalid_manifest_and_newer_launcher_rejected(self):
        p = payload_zip()
        bad = manifest_for(p)
        del bad["payload"]
        self.assertEqual(self.src(FakeGitHub(p, bad), 1000), (None, None))
        st = json.loads((self.dd / "github_release.json").read_text())
        self.assertIn("invalid manifest", st["rejected"]["b-ffffffffffff"]["reason"])
        (self.dd / "github_release.json").unlink()
        self.assertEqual(self.src(FakeGitHub(p, manifest_for(p, min_launcher=99)), 1000), (None, None))
        self.assertIn("Setup.exe", (self.dd / "update.log").read_text())

    def test_zip_slip_payload_rejected(self):
        p = payload_zip({"deadlock_timers/__init__.py": "", "../evil.py": "x"})
        self.assertEqual(self.src(FakeGitHub(p, manifest_for(p)), 1000), (None, None))
        self.assertFalse((self.dd / "evil.py").exists())
        self.assertIn("unexpected payload entry", (self.dd / "update.log").read_text())

    def test_current_version_downloads_nothing(self):
        p = payload_zip()
        http = FakeGitHub(p, manifest_for(p))
        v, pkg = self.src(http, 1000, dict(self.spec, installed="f" * 7))      # bundle VERSION = short sha
        self.assertEqual((v, pkg), ("f" * 40, None))
        self.assertFalse([c for c in http.calls if c[0] == "https://dl/payload.zip"])

    def test_poll_interval_and_etag(self):
        p = payload_zip()
        http = FakeGitHub(p, manifest_for(p))
        self.src(http, 1000)
        self.src(http, 1000 + 60)                                   # within 30 min: no API call
        self.assertEqual(len(http.api_calls()), 1)
        self.src(http, 1000 + L.GITHUB_POLICY["poll_min_s"] + 1)    # due: conditional request -> 304
        calls = http.api_calls()
        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[1][1].get("If-None-Match"), '"e1"')

    def test_rate_limit_backs_off_until_reset(self):
        http = FakeGitHub(b"", {})
        http.status = (403, {"x-ratelimit-remaining": "0", "x-ratelimit-reset": str(1000 + 7200)}, b"{}")
        self.assertEqual(self.src(http, 1000), (None, None))
        self.assertIn("HTTP 403", (self.dd / "update.log").read_text())
        http.status = None
        self.src(http, 1000 + L.GITHUB_POLICY["poll_min_s"] + 1)   # poll interval passed, but reset not yet
        self.assertEqual(len(http.api_calls()), 1)
        self.src(http, 1000 + 7201)
        self.assertEqual(len(http.api_calls()), 2)

    def test_429_without_headers_uses_exponential_backoff(self):
        http = FakeGitHub(b"", {})
        http.status = (429, {}, b"")
        self.src(http, 1000)
        st = json.loads((self.dd / "github_release.json").read_text())
        self.assertEqual(st["backoff_until"], 1000 + L.GITHUB_POLICY["backoff_s"][0])


class ManifestTests(unittest.TestCase):
    def test_valid_and_invalid(self):
        p = payload_zip()
        self.assertEqual(L.validate_manifest(manifest_for(p)), [])
        for mutate in (lambda m: m.update(schema=2), lambda m: m.pop("version"),
                       lambda m: m["assets"]["DeadlockTimers-update.zip"].update(sha256="xyz"),
                       lambda m: m["assets"]["DeadlockTimers-update.zip"].update(size=0),
                       lambda m: m.update(payload="other.zip"), lambda m: m.update(assets={})):
            m = manifest_for(p)
            mutate(m)
            self.assertTrue(L.validate_manifest(m), m)
        self.assertTrue(L.validate_manifest([]))

    def test_build_dist_payload_and_manifest(self):
        spec = importlib.util.spec_from_file_location("build_dist", ROOT / "tools" / "build_dist.py")
        bd = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(bd)
        with tempfile.TemporaryDirectory() as d:
            m = bd.payload_only(d, "c" * 40)
            self.assertEqual(L.validate_manifest(m), [])
            with zipfile.ZipFile(Path(d) / bd.PAYLOAD_NAME) as z:     # closed: Windows can't delete an open zip
                names = z.namelist()
            self.assertIn("deadlock_timers/launcher.py", names)
            self.assertIn("deadlock_timers/data/gamedata.json", names)
            self.assertFalse([n for n in names if "__pycache__" in n or n.endswith(".pyc") or not n.startswith("deadlock_timers/")])
            self.assertEqual(m["assets"][bd.PAYLOAD_NAME]["sha256"],
                             hashlib.sha256((Path(d) / bd.PAYLOAD_NAME).read_bytes()).hexdigest())
            self.assertLessEqual(m["min_launcher"], L.LAUNCHER_API)
            m2 = json.loads((Path(d) / "manifest.json").read_text())
            self.assertEqual(m2, m)


class MultiSourceTests(unittest.TestCase):
    def setUp(self):
        self.t = tempfile.TemporaryDirectory()
        self.root = Path(self.t.name)
        self._dd, self._src = L.data_dir, dict(L.SOURCES)
        L.data_dir = lambda: self.root
        self.pkg = self.root / "pkg"
        self.pkg.mkdir()

    def tearDown(self):
        L.data_dir = self._dd
        L.SOURCES.clear()
        L.SOURCES.update(self._src)
        self.t.cleanup()

    def install(self, *kinds):
        L.write_install(self.root, {"version": "a" * 40, "source": [{"kind": k} for k in kinds]})

    def test_first_answering_source_decides(self):
        L.SOURCES.update(local=lambda s: ("a" * 40, self.pkg), remote=lambda s: ("b" * 40, self.pkg))
        self.install("local", "remote")
        self.assertEqual(L.check(self.root), (None, None))           # local is current: remote never wins
        self.install("remote", "local")
        self.assertEqual(L.check(self.root), ("b" * 40, self.pkg))

    def test_unreachable_or_disabled_falls_through(self):
        def down(s):
            raise OSError("WSL asleep")
        L.SOURCES.update(local=down, off=lambda s: (None, None), remote=lambda s: ("b" * 40, self.pkg))
        self.install("local", "off", "remote")
        self.assertEqual(L.check(self.root), ("b" * 40, self.pkg))
        self.assertIn("WSL asleep", (self.root / "update.log").read_text())

    def test_single_spec_still_works_and_short_sha_is_current(self):
        L.SOURCES.update(remote=lambda s: ("a" * 40, self.pkg))
        L.write_install(self.root, {"version": "a" * 7, "source": {"kind": "remote"}})
        self.assertEqual(L.check(self.root), (None, None))
        self.assertTrue(L.same_version("abcdef1", "abcdef1234"))
        self.assertFalse(L.same_version("abc", "abcdef"))
        self.assertFalse(L.same_version(None, "abcdef1"))


if __name__ == "__main__":
    unittest.main()
