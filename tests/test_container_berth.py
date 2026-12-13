"""End-to-end ContainerBerth coverage using a fake container runtime (no daemon needed)."""
import copy
import json
import os
import stat
import sys
import unittest
from pathlib import Path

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
open("__LOG__", "a").write(json.dumps({"flags": args[:i], "env": sorted(k for k in os.environ if k in ("GITHUB_TOKEN", "SY_RUN_ID", "DOCKER_HOST", "SY_CUSTOM_FLAG"))}) + "\\n")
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
            '[adapters.builder]\nenv_allow = ["SY_CUSTOM_FLAG"]\n',
            1,
        )
        (self.root / "shipyard.toml").write_text(
            cfg + f'\n[lanes]\nbackend = "container"\n[lanes.container]\nruntime = "{self.fake}"\nimage = "test-image"\n'
        )
        result = self.run_sy("sling", "--packet", str(self.packet()), "--dock", "local", "--json")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(json.loads(result.stdout)["status"], "accepted")
        calls = [json.loads(line) for line in self.log.read_text().splitlines()]
        self.assertGreaterEqual(len(calls), 2)  # builder + verifier
        flags = calls[0]["flags"]
        self.assertEqual(flags[flags.index("--network") + 1], "none")
        self.assertIn("--cap-drop", flags)
        self.assertEqual(calls[0]["env"], ["DOCKER_HOST", "SY_CUSTOM_FLAG", "SY_RUN_ID"])  # token scrubbed; runtime conn settings reach the CLI
        forwarded = [flags[i + 1] for i, f in enumerate(flags) if f == "-e"]
        self.assertNotIn("DOCKER_HOST", forwarded)
        self.assertIn("HOME=/tmp", forwarded)
        self.assertIn("SY_CUSTOM_FLAG", forwarded)
        for host_var in HOST_ONLY_ENV:
            self.assertNotIn(host_var, forwarded)
        verifier_forwarded = [calls[1]["flags"][i + 1] for i, f in enumerate(calls[1]["flags"]) if f == "-e"]
        self.assertNotIn("SY_CUSTOM_FLAG", verifier_forwarded)
        self.assertIn("task/sample", self.git("branch", "--list", "task/sample"))  # commits fetched back
        self.assertFalse(any((self.root / ".shipyard/worktrees").iterdir()))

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
            {"image": 123},
            {"image": "x", "pids": 0},
            {"image": "x", "pids": -1},
            {"image": "x", "network": "-v"},
            {"image": "x", "cpus": ""},
        ):
            cfg["lanes"]["container"] = bad
            with self.assertRaises(ValueError, msg=f"expected failure for {bad}"):
                validate_config(cfg)


_own = {"test_sling_in_container_lane", "test_requires_image_and_config_validation"}
for _name in dir(base.SyCliTests):
    if _name.startswith("test_") and _name not in _own:
        setattr(ContainerBerthE2E, _name, None)
