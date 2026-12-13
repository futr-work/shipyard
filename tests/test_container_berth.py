"""End-to-end ContainerBerth coverage using a fake container runtime (no daemon needed)."""
import copy
import json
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
            {"image": "x", "network": "-v"},
            {"image": "x", "network": "host bridge"},
        ):
            cfg["lanes"]["container"] = bad
            with self.assertRaises(ValueError, msg=f"expected failure for {bad}"):
                validate_config(cfg)
        cfg["lanes"]["container"] = {"image": "alpine:3.20", "cpus": "1.5", "memory": "512m", "pids": 256, "network": "none"}
        validate_config(cfg)


_own = {
    "test_sling_in_container_lane",
    "test_teardown_fails_closed_and_keeps_lane_on_fetch_error",
    "test_provision_cleans_up_partial_lane_on_failure",
    "test_requires_image_and_config_validation",
}
for _name in dir(base.SyCliTests):
    if _name.startswith("test_") and _name not in _own:
        setattr(ContainerBerthE2E, _name, None)
