"""Self-updating launcher: version detection, validated swap, rollback, budget."""
import json
import tempfile
import threading
import time
import unittest
from pathlib import Path

from deadlock_timers import launcher as L


def make_repo(d, sha="a" * 40, packed=False):
    g = Path(d) / ".git"
    (g / "refs" / "heads").mkdir(parents=True)
    (g / "HEAD").write_text("ref: refs/heads/master\n")
    if packed:
        (g / "packed-refs").write_text(f"# pack-refs\n{sha} refs/heads/master\n")
    else:
        (g / "refs" / "heads" / "master").write_text(sha + "\n")
    pkg = Path(d) / L.PKG
    pkg.mkdir()
    (pkg / "__init__.py").write_text("")
    (pkg / "launcher.py").write_text("# new launcher\n")
    return pkg


class LauncherTests(unittest.TestCase):
    def setUp(self):
        self.t = tempfile.TemporaryDirectory()
        self.repo, self.root = Path(self.t.name) / "repo", Path(self.t.name) / "app"
        self.repo.mkdir()
        self.root.mkdir()
        (self.root / L.PKG).mkdir()
        (self.root / L.PKG / "old.txt").write_text("old")
        L.write_install(self.root, {"source": {"kind": "local_git", "path": str(self.repo)}, "version": "b" * 40})
        L.data_dir = lambda: Path(self.t.name)          # keep update.log in the temp dir

    def tearDown(self):
        self.t.cleanup()

    def test_git_head_loose_and_packed(self):
        make_repo(self.repo, "c" * 40)
        self.assertEqual(L.git_head(self.repo), "c" * 40)
        r2 = Path(self.t.name) / "r2"
        r2.mkdir()
        make_repo(r2, "d" * 40, packed=True)
        self.assertEqual(L.git_head(r2), "d" * 40)

    def test_newer_version_is_validated_then_swapped(self):
        make_repo(self.repo, "c" * 40)
        v, src = L.check(self.root)
        self.assertEqual(v, "c" * 40)
        r = L.apply_update(self.root, src, v, "python", validator=lambda stage, py: (True, ""))
        self.assertEqual(r, "updated")
        self.assertFalse((self.root / L.PKG / "old.txt").exists())
        self.assertTrue((self.root / L.PKG / "__init__.py").exists())
        self.assertEqual(L.read_install(self.root)["version"], "c" * 40)
        self.assertEqual((self.root / "launch.py").read_text(), "# new launcher\n")   # self-refresh
        self.assertEqual(L.check(self.root), (None, None))                            # now current

    def test_interrupted_swap_is_healed_not_deleted(self):
        live, old = self.root / L.PKG, self.root / (L.PKG + ".old")
        live.rename(old)                                 # killed between live -> .old and staging -> live
        make_repo(self.repo, "c" * 40)
        v, src = L.check(self.root)
        r = L.apply_update(self.root, src, v, "python", validator=lambda stage, py: (False, "SyntaxError"))
        self.assertEqual(r, "invalid")
        self.assertTrue((live / "old.txt").exists())     # the only good copy survived a rejected update
        self.assertFalse(old.exists())
        self.assertFalse(L.heal(self.root))               # nothing to do on a healthy install

    def test_broken_update_is_rejected_and_current_kept(self):
        make_repo(self.repo, "c" * 40)
        v, src = L.check(self.root)
        r = L.apply_update(self.root, src, v, "python", validator=lambda stage, py: (False, "SyntaxError"))
        self.assertEqual(r, "invalid")
        self.assertTrue((self.root / L.PKG / "old.txt").exists())
        self.assertEqual(L.read_install(self.root)["version"], "b" * 40)
        self.assertIn("REJECTED", (Path(self.t.name) / "update.log").read_text())

    def test_slow_source_times_out_and_never_swaps_late(self):
        def slow(spec):
            time.sleep(1.0)
            return "e" * 40, make_repo(self.repo, "e" * 40)
        L.SOURCES["slow"] = slow
        L.write_install(self.root, {"source": {"kind": "slow"}, "version": "b" * 40})
        try:
            self.assertEqual(L.update_with_budget(self.root, "python", budget_s=0.2), "timeout")
            time.sleep(1.5)
            self.assertTrue((self.root / L.PKG / "old.txt").exists())   # late result was aborted
        finally:
            del L.SOURCES["slow"]

    def test_no_source_means_nothing_to_do(self):
        L.write_install(self.root, {"version": "b" * 40})
        self.assertEqual(L.check(self.root), (None, None))


if __name__ == "__main__":
    unittest.main()
