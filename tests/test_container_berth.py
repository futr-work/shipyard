"""End-to-end ContainerBerth coverage using a fake container runtime (no daemon needed)."""
import copy
import json
import shutil
import sqlite3
import os
import stat
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
import test_sy_cli as base
from shipyard.berth import BerthError, ContainerBerth, HOST_ONLY_ENV, LaneHandle
from shipyard.config import DEFAULT_CONFIG, validate_config

FAKE = """#!/usr/bin/env python3
import json, os, sys
args = sys.argv[1:]
i = args.index("test-image")
open("__LOG__", "a").write(json.dumps({"flags": args[:i], "cmd": args[i + 1:], "env": sorted(k for k in os.environ if k in ("GITHUB_TOKEN", "SY_RUN_ID", "DOCKER_HOST", "SY_CUSTOM_FLAG"))}) + "\\n")
os.execvp(args[i + 1], args[i + 1:])
"""


class ContainerBerthE2E(base.SyCliTests):
    def setUp(self):
        super().setUp()
        self.fake = self.root.parent / (self.root.name + "-fakedocker")
        self.log = self.root.parent / (self.root.name + "-runtime.log")
        self.fake.write_text(FAKE.replace("__LOG__", str(self.log)))
        self.fake.chmod(self.fake.stat().st_mode | stat.S_IEXEC)
        self.env["DOCKER_HOST"] = "unix:///fake.sock"
        self.env["GITHUB_TOKEN"] = "leak"
        self.env["SY_CUSTOM_FLAG"] = "ok"

    def tearDown(self):
        for p in (self.fake, self.log):
            p.unlink(missing_ok=True)
        super().tearDown()

    def test_local_image_does_not_pull_in_either_lane(self):
        from shipyard.berth_join import _build_container_command

        image = "sha256:" + "a" * 64
        options = {"runtime": str(self.fake), "image": image}
        lane = LaneHandle("sample", self.root, "main", "a" * 40)
        wrap = ContainerBerth(self.root, options).wrapper(lane, self.root)
        argv = ["run", "two words"]
        for cmd in (wrap(argv, {}), _build_container_command(options, self.root, argv, {})):
            self.assertEqual(cmd[-4:], ["--pull=never", image, *argv])
            self.assertEqual(cmd[cmd.index("--network") + 1], "none")

    def test_sling_in_container_lane(self):
        builder, verifier = self.adapters(verdict_mode="accept")
        self.write_config(builder, verifier)
        cfg = (self.root / "shipyard.toml").read_text()
        cfg = cfg.replace(
            "[adapters.builder]\n",
            '[adapters.builder]\nenv_allow = ["SY_CUSTOM_FLAG", "DOCKER_HOST"]\n',
            1,
        )
        (self.root / "shipyard.toml").write_text(
            cfg + f'\n[lanes]\nbackend = "container"\n[lanes.container]\nruntime = "{self.fake}"\nimage = "test-image"\n'
        )
        result = self.run_sy("sling", "--packet", str(self.packet()), "--dock", "local", "--json")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(json.loads(result.stdout)["status"], "accepted")
        calls = [json.loads(line) for line in self.log.read_text().splitlines()]
        # builder + pre_outfit ("true") + verifier all executed inside container wrapper
        self.assertEqual(len(calls), 3)
        self.assertEqual(calls[1]["cmd"], ["true"])
        flags = calls[0]["flags"]
        self.assertEqual(flags[flags.index("--network") + 1], "none")
        self.assertIn("--cap-drop", flags)
        self.assertEqual(calls[0]["env"], ["DOCKER_HOST", "SY_CUSTOM_FLAG", "SY_RUN_ID"])
        forwarded = [flags[i + 1] for i, f in enumerate(flags) if f == "-e"]
        # Even when DOCKER_HOST is in env_allow, runtime-only vars must never be forwarded into the container.
        self.assertNotIn("DOCKER_HOST", forwarded)
        self.assertIn("HOME=/tmp", forwarded)
        self.assertIn("SY_CUSTOM_FLAG", forwarded)
        for host_var in HOST_ONLY_ENV:
            self.assertNotIn(host_var, forwarded)
        verifier_forwarded = [calls[2]["flags"][i + 1] for i, f in enumerate(calls[2]["flags"]) if f == "-e"]
        self.assertNotIn("SY_CUSTOM_FLAG", verifier_forwarded)
        self.assertIn("task/sample", self.git("branch", "--list", "task/sample"))
        self.assertFalse(any((self.root / ".shipyard/worktrees").iterdir()))

    def test_teardown_fails_closed_and_keeps_lane_on_fetch_error(self):
        berth = ContainerBerth(self.root, {"runtime": str(self.fake), "image": "test-image"})
        handle = berth.provision("run_fetch_fail", "main", "task/preserve")
        (handle.path / "README.md").write_text("changed\n", encoding="utf-8")
        self.git("-C", str(handle.path), "add", "README.md")
        self.git("-C", str(handle.path), "-c", "user.name=T", "-c", "user.email=t@e.i", "commit", "-qm", "work")
        # Create a conflicting branch in main repo so non-fast-forward fetch fails.
        self.git("branch", "task/preserve")
        self.git("-c", "user.name=T", "-c", "user.email=t@e.i", "checkout", "-q", "task/preserve")
        (self.root / "other.txt").write_text("diverge\n", encoding="utf-8")
        self.git("add", "other.txt")
        self.git("-c", "user.name=T", "-c", "user.email=t@e.i", "commit", "-qm", "diverge")
        self.git("checkout", "-q", "main")
        with self.assertRaises(BerthError):
            berth.teardown(handle)
        # Lane clone must remain on disk so commits are never silently lost.
        self.assertTrue(handle.path.exists())

    def test_provision_cleans_up_partial_lane_on_failure(self):
        berth = ContainerBerth(self.root, {"runtime": str(self.fake), "image": "test-image"})
        real_git = __import__("shipyard.berth", fromlist=["_git"])._git
        def flaky_git(cwd, *args, check=True):
            if args and args[0] == "checkout":
                raise RuntimeError("boom during checkout")
            return real_git(cwd, *args, check=check)
        with mock.patch("shipyard.berth._git", side_effect=flaky_git):
            with self.assertRaises(RuntimeError):
                berth.provision("run_partial", "main", "task/partial")
        self.assertFalse(berth.path_for("run_partial").exists())

    def test_requires_image_and_config_validation(self):
        with self.assertRaises(BerthError):
            ContainerBerth(self.root, {"runtime": sys.executable})
        cfg = copy.deepcopy(DEFAULT_CONFIG)
        cfg["lanes"]["backend"] = "container"
        with self.assertRaises(ValueError):
            validate_config(cfg)
        for bad in (
            {"image": "x", "bogus": 1},
            {"image": "--privileged"},
            {"image": "bad image"},
            {"image": 123},
            {"image": "x", "pids": 0},
            {"image": "x", "pids": -1},
            {"image": "x", "pids": "0"},
            {"image": "x", "pids": "512"},
            {"image": "x", "pids": True},
            {"image": "x", "cpus": ""},
            {"image": "x", "cpus": "0"},
            {"image": "x", "cpus": "-1"},
            {"image": "x", "cpus": "abc"},
            {"image": "x", "cpus": float("inf")},
            {"image": "x", "memory": "0g"},
            {"image": "x", "memory": "4x"},
            {"image": "x", "memory": 512},
            {"image": "x", "cpus": " 1.5 "},
            {"image": "x", "cpus": "1_0"},
            {"image": "x", "cpus": "+1"},
            {"image": "x", "cpus": "1e2"},
            {"image": "x", "runtime": " -foo"},
            {"image": "x", "runtime": " docker"},
            {"image": "x", "network": "-v"},
            {"image": "x", "network": "host bridge"},
        ):
            cfg["lanes"]["container"] = bad
            with self.assertRaises(ValueError, msg=f"expected failure for {bad}"):
                validate_config(cfg)
        cfg["lanes"]["container"] = {"image": "alpine:3.20", "cpus": "1.5", "memory": "512m", "pids": 256, "network": "none"}
        validate_config(cfg)


    def test_teardown_fetch_failure_fails_closed_in_sling_cli(self):
        conflict_builder = self.root.parent / (self.root.name + "-conflict-builder.py")
        conflict_builder.write_text(
            "import subprocess\n"
            "from pathlib import Path\n"
            "Path(\"README.md\").write_text(\"accepted-work\\n\")\n"
            "subprocess.run([\"git\", \"add\", \"README.md\"], check=True)\n"
            "subprocess.run([\"git\", \"-c\", \"user.name=T\", \"-c\", \"user.email=t@e.i\", \"commit\", \"-qm\", \"work\"], check=True)\n"
            f"root = Path({str(self.root)!r})\n"
            "subprocess.run([\"git\", \"checkout\", \"-q\", \"-b\", \"task/sample\"], cwd=root, check=True)\n"
            "(root / \"conflict.txt\").write_text(\"x\\n\")\n"
            "subprocess.run([\"git\", \"add\", \"conflict.txt\"], cwd=root, check=True)\n"
            "subprocess.run([\"git\", \"-c\", \"user.name=T\", \"-c\", \"user.email=t@e.i\", \"commit\", \"-qm\", \"conflict\"], cwd=root, check=True)\n"
            "subprocess.run([\"git\", \"checkout\", \"-q\", \"main\"], cwd=root, check=True)\n",
            encoding="utf-8",
        )
        try:
            _, verifier = self.adapters(verdict_mode="accept")
            self.write_config(conflict_builder, verifier)
            cfg = (self.root / "shipyard.toml").read_text()
            (self.root / "shipyard.toml").write_text(
                cfg + f"\n[lanes]\nbackend = \"container\"\n[lanes.container]\nruntime = \"{self.fake}\"\nimage = \"test-image\"\n"
            )
            result = self.run_sy("sling", "--packet", str(self.packet()), "--dock", "local", "--json")
            self.assertEqual(result.returncode, 1)
            self.assertEqual(result.stderr, "", f"unexpected traceback on stderr: {result.stderr}")
            payload = json.loads(result.stdout)
            self.assertFalse(payload["ok"])
            self.assertIn("failed to preserve lane branch task/sample", payload["error"])
            self.assertIn("non-fast-forward", payload["error"])
            receipts = list((self.root / ".shipyard" / "runs").glob("*/receipt.json"))
            self.assertEqual(len(receipts), 1)
            self.assertEqual(json.loads(receipts[0].read_text())["status"], "failed")
            proj = json.loads((self.root / ".shipyard" / "projections" / "latest.json").read_text())
            self.assertEqual(proj["entities"][0]["status"], "failed")
            db = sqlite3.connect(self.root / ".shipyard" / "logbook.db")
            try:
                rows = db.execute("SELECT status FROM runs").fetchall()
            finally:
                db.close()
            self.assertEqual(rows, [("failed",)])
            lanes = list((self.root / ".shipyard" / "worktrees").iterdir())
            self.assertEqual(len(lanes), 1)
        finally:
            conflict_builder.unlink(missing_ok=True)

    def test_detached_head_fails_closed_and_preserves_commits(self):
        detach_builder = self.root.parent / (self.root.name + "-detach-builder.py")
        detach_builder.write_text(
            "import subprocess\n"
            "from pathlib import Path\n"
            "subprocess.run([\"git\", \"checkout\", \"-q\", \"--detach\"], check=True)\n"
            "Path(\"README.md\").write_text(\"detached-work\\n\")\n"
            "subprocess.run([\"git\", \"add\", \"README.md\"], check=True)\n"
            "subprocess.run([\"git\", \"-c\", \"user.name=T\", \"-c\", \"user.email=t@e.i\", \"commit\", \"-qm\", \"detached\"], check=True)\n",
            encoding="utf-8",
        )
        try:
            _, verifier = self.adapters(verdict_mode="accept")
            self.write_config(detach_builder, verifier)
            cfg = (self.root / "shipyard.toml").read_text()
            (self.root / "shipyard.toml").write_text(
                cfg + f"\n[lanes]\nbackend = \"container\"\n[lanes.container]\nruntime = \"{self.fake}\"\nimage = \"test-image\"\n"
            )
            result = self.run_sy("sling", "--packet", str(self.packet()), "--dock", "local", "--json")
            self.assertEqual(result.returncode, 1)
            payload = json.loads(result.stdout)
            self.assertFalse(payload["ok"])
            self.assertIn("branch_mismatch", payload["error"])
            self.assertIn("detached-work", self.git("show", "task/sample:README.md"))
        finally:
            detach_builder.unlink(missing_ok=True)

    def test_container_berth_dock_pr_with_relative_origin(self):
        bare = self.root.parent / (self.root.name + "-origin.git")
        self.git("init", "--bare", "-q", str(bare))
        self.git("remote", "add", "origin", "../" + bare.name)
        self.git("push", "-q", "origin", "main")
        dock_pr = self.root.parent / (self.root.name + "-dock-pr.py")
        dock_pr.write_text(
            "import os, subprocess\n"
            "subprocess.run([\"git\", \"push\", \"-q\", \"origin\", os.environ[\"SY_BRANCH\"]], check=True)\n"
            "print(\"PR_URL: https://example.invalid/pr/1\")\n",
            encoding="utf-8",
        )
        try:
            builder, verifier = self.adapters(verdict_mode="accept")
            self.write_config(builder, verifier)
            cfg = (self.root / "shipyard.toml").read_text()
            cfg = cfg.replace(
                "pr_command = []",
                f"pr_command = {json.dumps([sys.executable, str(dock_pr)])}",
                1,
            )
            (self.root / "shipyard.toml").write_text(
                cfg + f"\n[lanes]\nbackend = \"container\"\n[lanes.container]\nruntime = \"{self.fake}\"\nimage = \"test-image\"\n"
            )
            result = self.run_sy("sling", "--packet", str(self.packet()), "--dock", "pr", "--json")
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            payload = json.loads(result.stdout)
            self.assertEqual(payload["status"], "accepted")
            self.assertEqual(payload["pr_url"], "https://example.invalid/pr/1")
            remote_head = self.git("--git-dir", str(bare), "rev-parse", "refs/heads/task/sample")
            self.assertEqual(remote_head, payload["head_sha"])
        finally:
            dock_pr.unlink(missing_ok=True)
            shutil.rmtree(bare, ignore_errors=True)

_own = {
    "test_sling_in_container_lane",
    "test_teardown_fails_closed_and_keeps_lane_on_fetch_error",
    "test_provision_cleans_up_partial_lane_on_failure",
    "test_requires_image_and_config_validation",
    "test_teardown_fetch_failure_fails_closed_in_sling_cli",
    "test_detached_head_fails_closed_and_preserves_commits",
    "test_container_berth_dock_pr_with_relative_origin",
}
for _name in dir(base.SyCliTests):
    if _name.startswith("test_") and _name not in _own:
        setattr(ContainerBerthE2E, _name, None)
