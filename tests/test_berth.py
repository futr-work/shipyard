import copy
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from shipyard.berth import BerthError, WorktreeBerth, get_berth
from shipyard.config import DEFAULT_CONFIG, validate_config


def git(root, *a):
    return subprocess.run(["git", "-c", "user.name=T", "-c", "user.email=t@e.i", *a], cwd=root, check=True, capture_output=True, text=True).stdout.strip()


class BerthTests(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.TemporaryDirectory()
        self.root = Path(self.d.name)
        git(self.root, "init", "-q", "-b", "main")
        (self.root / "a").write_text("x")
        git(self.root, "add", "a")
        git(self.root, "commit", "-qm", "base")

    def tearDown(self):
        self.d.cleanup()

    def test_provision_and_teardown_removes_empty_branch_on_failure(self):
        b = WorktreeBerth(self.root)
        h = b.provision("run_1", "main", "task/x")
        self.assertTrue(h.path.exists())
        self.assertEqual(h.base_sha, git(self.root, "rev-parse", "main"))
        with self.assertRaises(BerthError):
            b.provision("run_2", "main", "task/x")
        b.teardown(h, failed=True)
        self.assertFalse(h.path.exists())
        self.assertEqual(git(self.root, "branch", "--list", "task/x"), "")

    def test_keep_and_commits_preserved(self):
        b = WorktreeBerth(self.root)
        h = b.provision("run_1", "main", "task/y")
        (h.path / "b").write_text("y")
        git(h.path, "add", "b")
        git(h.path, "commit", "-qm", "work")
        b.teardown(h, failed=True)
        self.assertIn("task/y", git(self.root, "branch", "--list", "task/y"))
        h2 = b.provision("run_3", "main", "task/z")
        b.teardown(h2, keep=True, failed=True)
        self.assertTrue(h2.path.exists())

    def test_backend_selection(self):
        self.assertIsInstance(get_berth("worktree", self.root), WorktreeBerth)
        for bad in ("container", "k8s-job"):
            with self.assertRaises(BerthError):
                get_berth(bad, self.root)
        cfg = copy.deepcopy(DEFAULT_CONFIG)
        self.assertEqual(validate_config(cfg)["lanes"]["backend"], "worktree")
        cfg["lanes"]["backend"] = "k8s-job"
        with self.assertRaises(ValueError):
            validate_config(cfg)


if __name__ == "__main__":
    unittest.main()
