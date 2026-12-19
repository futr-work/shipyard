"""Regression coverage for the README quickstart on a fresh clone (issue #45)."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import tomllib
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class QuickstartTests(unittest.TestCase):
    def setUp(self) -> None:
        self.folder = tempfile.TemporaryDirectory()
        self.root = Path(self.folder.name)
        self.env = os.environ.copy()
        self.env["PYTHONPATH"] = str(ROOT)

    def tearDown(self) -> None:
        self.folder.cleanup()

    def git(self, *args: str) -> str:
        return subprocess.run(
            ["git", "-c", "user.name=Test", "-c", "user.email=test@example.invalid", *args],
            cwd=self.root, check=True, capture_output=True, text=True,
        ).stdout.strip()

    def init_repo(self, branch: str) -> None:
        self.git("init", "-b", branch)
        (self.root / "README.md").write_text("base\n", encoding="utf-8")
        shutil.copytree(ROOT / "examples" / "packets", self.root / "examples" / "packets")
        self.git("add", "-A")
        self.git("commit", "-m", "base")

    def sy(self, *args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, "-m", "shipyard.cli", *args],
            cwd=self.root, env=self.env, text=True, capture_output=True,
        )

    def write_packet(self, base_branch: str = "main") -> Path:
        packet = self.root / "order.toml"
        packet.write_text(
            'packet_id = "pkt_quickstart"\n'
            'objective = "Append a deterministic demo line to README.md."\n'
            'branch = "task/quickstart"\n'
            f'base_branch = "{base_branch}"\n'
            'target_files = ["README.md"]\n'
            'pre_outfit = [["python3", "-c", "pass"]]\n',
            encoding="utf-8",
        )
        return packet

    def test_check_without_config_explains_how_to_fix(self) -> None:
        self.init_repo("main")
        result = self.sy("check", "--packet", "examples/packets/sample-order.toml", "--json")
        self.assertEqual(result.returncode, 1)
        errors = json.loads(result.stdout)["errors"]
        self.assertTrue(any("sy init --demo" in error for error in errors), errors)

    def test_readme_done_check_passes_after_init_demo(self) -> None:
        self.init_repo("main")
        init = self.sy("init", "--demo")
        self.assertEqual(init.returncode, 0, init.stderr)
        result = self.sy("check", "--packet", "examples/packets/sample-order.toml", "--json")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertTrue(json.loads(result.stdout)["ok"])
        dry = self.sy("sling", "--packet", "examples/packets/sample-order.toml", "--dock", "local", "--dry-run", "--json")
        self.assertEqual(dry.returncode, 0, dry.stdout + dry.stderr)

    def test_demo_config_has_no_local_paths_and_distinct_families(self) -> None:
        self.init_repo("main")
        self.assertEqual(self.sy("init", "--demo").returncode, 0)
        text = (self.root / "shipyard.toml").read_text(encoding="utf-8")
        self.assertNotIn(str(Path.home()), text)
        config = tomllib.loads(text)
        self.assertTrue(config["adapters"]["builder"]["command"])
        self.assertTrue(config["adapters"]["verifier"]["command"])
        self.assertNotEqual(config["adapters"]["builder"]["family"], config["adapters"]["verifier"]["family"])

    def test_init_demo_refuses_to_overwrite_without_force(self) -> None:
        self.init_repo("main")
        self.assertEqual(self.sy("init").returncode, 0)
        self.assertEqual(self.sy("init", "--demo").returncode, 1)
        self.assertEqual(self.sy("init", "--demo", "--force").returncode, 0)

    def test_demo_adapters_complete_a_full_local_voyage(self) -> None:
        self.init_repo("main")
        self.assertEqual(self.sy("init", "--demo").returncode, 0)
        packet = self.write_packet()
        result = self.sy("sling", "--packet", str(packet), "--dock", "local", "--json")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        data = json.loads(result.stdout)
        self.assertEqual(data["status"], "accepted", data)
        self.assertIn("shipyard demo", self.git("show", "task/quickstart:README.md"))

    def test_sling_on_master_repo_reports_missing_base_branch(self) -> None:
        self.init_repo("master")
        self.assertEqual(self.sy("init", "--demo").returncode, 0)
        packet = self.write_packet("main")
        result = self.sy("sling", "--packet", str(packet), "--dock", "local")
        self.assertEqual(result.returncode, 1)
        self.assertNotIn("exit status 128", result.stderr)
        self.assertIn("base branch 'main' not found", result.stderr)
        self.assertIn("master", result.stderr)

    def test_check_on_master_repo_reports_missing_base_branch(self) -> None:
        self.init_repo("master")
        self.assertEqual(self.sy("init", "--demo").returncode, 0)
        result = self.sy("check", "--packet", str(self.write_packet("main")), "--json")
        self.assertEqual(result.returncode, 1)
        errors = json.loads(result.stdout)["errors"]
        self.assertTrue(any("base branch 'main' not found" in error for error in errors), errors)

    def test_uncommitted_builder_changes_explain_commit_rule(self) -> None:
        self.init_repo("main")
        builder = self.root / "dirty_builder.py"
        builder.write_text("open('README.md', 'a').write('dirty\\n')\n", encoding="utf-8")
        (self.root / "shipyard.toml").write_text(
            '[adapters.builder]\ncommand = ["python3", "' + builder.as_posix() + '"]\nfamily = "a"\n'
            '[adapters.verifier]\ncommand = ["python3", "-c", "pass"]\nfamily = "b"\n',
            encoding="utf-8",
        )
        result = self.sy("sling", "--packet", str(self.write_packet()), "--dock", "local")
        self.assertEqual(result.returncode, 1)
        self.assertIn("unclean_worktree", result.stderr)
        self.assertIn("must commit", result.stderr)


if __name__ == "__main__":
    unittest.main()
