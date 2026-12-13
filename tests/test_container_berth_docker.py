"""Real Docker daemon integration tests for ContainerBerth (RFC #9).

Opt-in via ``SY_TEST_REAL_DOCKER=1`` so offline unit runs remain fast and deterministic;
CI enables ``SY_TEST_REAL_DOCKER=1`` on a host with a live Docker daemon and fails closed
if the daemon is unavailable.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

DOCKERFILE = """FROM alpine:3.20
RUN apk add --no-cache git python3
"""

BUILDER_SCRIPT = """import json, os, socket, subprocess, sys
from pathlib import Path

# 1. Verify non-root UID, dropped capabilities, and no-new-privileges.
assert os.getuid() == int(os.environ["SY_TEST_HOST_UID"]), f"uid mismatch: {os.getuid()}"
status_text = Path("/proc/self/status").read_text(encoding="utf-8")
assert "NoNewPrivs:\\t1" in status_text, "NoNewPrivs not set"
assert "CapEff:\\t0000000000000000" in status_text, "CapEff not zeroed"

# 2. Verify network isolation (--network none -> loopback only).
ifaces = sorted(os.listdir("/sys/class/net"))
assert ifaces == ["lo"], f"unexpected net interfaces: {ifaces}"
try:
    socket.create_connection(("1.1.1.1", 53), timeout=1)
    raise AssertionError("network unexpectedly reachable")
except OSError:
    pass

# 3. Verify env scrubbing and container-safe host-path isolation.
assert "GITHUB_TOKEN" not in os.environ, "ambient token leaked"
assert "DOCKER_HOST" not in os.environ, "runtime env leaked"
assert "TMPDIR" not in os.environ, "host TMPDIR leaked"
assert "PYTHONPATH" not in os.environ, "host PYTHONPATH leaked"
assert os.environ.get("HOME") == "/tmp", f"unexpected HOME: {os.environ.get('HOME')}"
assert os.environ.get("SY_TEST_ALLOWED") == "pass", "env_allow not forwarded"

# 4. Verify run_dir is mounted read-only.
prompt_file = Path(os.environ["SY_PROMPT_FILE"])
prompt_data = json.loads(prompt_file.read_text(encoding="utf-8"))
try:
    (prompt_file.parent / "escape.txt").write_text("nope", encoding="utf-8")
    raise AssertionError("run_dir unexpectedly writable")
except OSError:
    pass

if os.environ.get("SY_TEST_FAIL_BUILDER") == "1":
    print("intentional builder failure", file=sys.stderr)
    sys.exit(1)

# 5. Make a real git commit inside the mounted lane checkout.
round_num = os.environ["SY_ROUND"]
extra = "advisor-seen\\n" if "ADVISOR GUIDANCE:" in prompt_data.get("feedback", "") else ""
readme = Path("README.md")
readme.write_text(readme.read_text(encoding="utf-8") + f"round-{round_num}\\n" + extra, encoding="utf-8")
subprocess.run(["git", "add", "README.md"], check=True)
subprocess.run(
    ["git", "-c", "user.name=ContainerBuilder", "-c", "user.email=builder@example.invalid",
     "commit", "-m", f"container round {round_num}"],
    check=True,
)
head = subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip()
print(f"BUILDER_COMMIT: {head}")
"""

PRE_OUTFIT_SCRIPT = """import os
from pathlib import Path

assert sorted(os.listdir("/sys/class/net")) == ["lo"], "pre_outfit not network-isolated"
assert "GITHUB_TOKEN" not in os.environ, "ambient token leaked to pre_outfit"
assert "DOCKER_HOST" not in os.environ, "runtime env leaked to pre_outfit"
assert os.environ.get("HOME") == "/tmp", f"unexpected pre_outfit HOME: {os.environ.get('HOME')}"
assert Path("README.md").exists(), "lane checkout missing in pre_outfit"
"""

VERIFIER_SCRIPT = """import os, sys
from pathlib import Path

assert "GITHUB_TOKEN" not in os.environ, "ambient token leaked to verifier"
assert "DOCKER_HOST" not in os.environ, "runtime env leaked to verifier"
assert "SY_TEST_ALLOWED" not in os.environ, "builder env_allow leaked to verifier"
diff_text = Path(os.environ["SY_DIFF_FILE"]).read_text(encoding="utf-8")
assert "round-" in diff_text, f"expected diff content, got: {diff_text!r}"
head = os.environ["SY_HEAD_SHA"]
round_num = int(os.environ["SY_ROUND"])
revise_first = os.environ.get("SY_TEST_REVISE_FIRST") == "1"
if revise_first and round_num == 0:
    print("OPERATOR_VERDICT: REVISE")
    print(f"REVIEWED_COMMIT: {head}")
    print("PAID_COST_USD: 0.00")
    print("Please add round 1 change.")
    sys.exit(0)
print("OPERATOR_VERDICT: ACCEPT")
print(f"REVIEWED_COMMIT: {head}")
print("PAID_COST_USD: 0.00")
"""


class ContainerBerthRealDockerTests(unittest.TestCase):
    image: str = ""

    @classmethod
    def setUpClass(cls) -> None:
        if os.environ.get("SY_TEST_REAL_DOCKER") != "1":
            raise unittest.SkipTest("set SY_TEST_REAL_DOCKER=1 to run real Docker daemon tests")
        if shutil.which("docker") is None:
            raise AssertionError("SY_TEST_REAL_DOCKER=1 set, but docker CLI not found on PATH")
        info = subprocess.run(["docker", "info"], capture_output=True, text=True)
        if info.returncode != 0:
            raise AssertionError(f"SY_TEST_REAL_DOCKER=1 set, but docker daemon unreachable: {info.stderr}")
        cls.image = f"shipyard-berth-test:{os.getpid()}"
        built = subprocess.run(
            ["docker", "build", "-q", "-t", cls.image, "-"],
            input=DOCKERFILE,
            text=True,
            capture_output=True,
        )
        if built.returncode != 0:
            raise AssertionError(f"failed to build test image: {built.stderr}")

    @classmethod
    def tearDownClass(cls) -> None:
        if cls.image:
            subprocess.run(["docker", "rmi", "-f", cls.image], capture_output=True, check=False)

    def setUp(self) -> None:
        self.folder = tempfile.TemporaryDirectory()
        self.root = Path(self.folder.name)
        self.host_tmp = self.root / ".host-tmp"
        self.host_tmp.mkdir()
        self.env = os.environ.copy()
        self.env["PYTHONPATH"] = str(ROOT)
        self.env["TMPDIR"] = str(self.host_tmp)
        self.env["GITHUB_TOKEN"] = "leak"
        self.env["SY_TEST_ALLOWED"] = "pass"
        self.env["SY_TEST_HOST_UID"] = str(os.getuid())
        self.git("init", "-b", "main")
        (self.root / "README.md").write_text("base\n", encoding="utf-8")
        adapters = self.root / "adapters"
        adapters.mkdir()
        (adapters / "builder.py").write_text(BUILDER_SCRIPT, encoding="utf-8")
        (adapters / "pre_outfit.py").write_text(PRE_OUTFIT_SCRIPT, encoding="utf-8")
        (adapters / "verifier.py").write_text(VERIFIER_SCRIPT, encoding="utf-8")
        self.git("add", "README.md", "adapters/builder.py", "adapters/pre_outfit.py", "adapters/verifier.py")
        self.git("-c", "user.name=Test", "-c", "user.email=test@example.invalid", "commit", "-m", "base")

    def tearDown(self) -> None:
        self.folder.cleanup()

    def git(self, *args: str) -> str:
        return subprocess.run(
            ["git", *args], cwd=self.root, check=True, capture_output=True, text=True
        ).stdout.strip()

    def write_config(self, builder_allow: list[str], verifier_allow: list[str] | None = None) -> None:
        v_allow = verifier_allow or []
        (self.root / "shipyard.toml").write_text(
            f"""[yard]
name = "docker-test"
base_branch = "main"
[gates]
max_wip = 2
max_revise = 2
wip_check_command = []
enforce_zone_scope = false
zone_paths = []
[adapters.builder]
command = ["python3", "adapters/builder.py"]
family = "builder-container"
env_allow = {json.dumps(builder_allow)}
[adapters.verifier]
command = ["python3", "adapters/verifier.py"]
family = "verifier-container"
env_allow = {json.dumps(v_allow)}
[lanes]
backend = "container"
[lanes.container]
runtime = "docker"
image = {json.dumps(self.image)}
cpus = "1"
memory = "512m"
pids = 256
network = "none"
[dock]
pr_command = []
merge_command = []
""",
            encoding="utf-8",
        )

    def write_packet(self, branch: str) -> Path:
        path = self.root / "packet.toml"
        path.write_text(
            f"""packet_id = "pkt_docker"
task_id = "tsk_docker01"
objective = "Verify ContainerBerth against a live Docker daemon."
branch = {json.dumps(branch)}
base_branch = "main"
target_files = ["README.md"]
pre_outfit = ["python3 adapters/pre_outfit.py"]
""",
            encoding="utf-8",
        )
        return path

    def run_sy(self, *args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, "-m", "shipyard.cli", *args],
            cwd=self.root,
            env=self.env,
            text=True,
            capture_output=True,
        )

    def test_real_docker_sling_accept_and_isolation(self) -> None:
        self.write_config(["SY_TEST_ALLOWED", "SY_TEST_HOST_UID", "DOCKER_HOST"])
        result = self.run_sy("sling", "--packet", str(self.write_packet("task/docker-accept")), "--dock", "local", "--json")
        self.assertEqual(result.returncode, 0, f"stdout={result.stdout}\nstderr={result.stderr}")
        payload = json.loads(result.stdout)
        self.assertEqual(payload["status"], "accepted")
        self.assertIn("task/docker-accept", self.git("branch", "--list", "task/docker-accept"))
        readme = self.git("show", "task/docker-accept:README.md")
        self.assertIn("round-0", readme)
        self.assertFalse(any((self.root / ".shipyard" / "worktrees").iterdir()))

    def test_real_docker_revise_then_accept_and_failed_cleanup(self) -> None:
        self.env["SY_TEST_REVISE_FIRST"] = "1"
        self.write_config(["SY_TEST_ALLOWED", "SY_TEST_HOST_UID"], ["SY_TEST_REVISE_FIRST"])
        result = self.run_sy("sling", "--packet", str(self.write_packet("task/docker-revise")), "--dock", "local", "--json")
        self.assertEqual(result.returncode, 0, f"stdout={result.stdout}\nstderr={result.stderr}")
        self.assertEqual(json.loads(result.stdout)["status"], "accepted")
        readme = self.git("show", "task/docker-revise:README.md")
        self.assertIn("round-0", readme)
        self.assertIn("round-1", readme)
        self.assertFalse(any((self.root / ".shipyard" / "worktrees").iterdir()))

        # Failed run with zero commits leaves no blocking branch and cleans up lane directory.
        self.env["SY_TEST_FAIL_BUILDER"] = "1"
        self.write_config(["SY_TEST_ALLOWED", "SY_TEST_HOST_UID", "SY_TEST_FAIL_BUILDER"])
        failed = self.run_sy("sling", "--packet", str(self.write_packet("task/docker-fail")), "--dock", "local", "--json")
        self.assertNotEqual(failed.returncode, 0)
        self.assertEqual(self.git("branch", "--list", "task/docker-fail"), "")
        self.assertFalse(any((self.root / ".shipyard" / "worktrees").iterdir()))


    def test_real_docker_advisor_and_dock_pr(self) -> None:
        bare = self.root.parent / (self.root.name + "-origin.git")
        self.git("init", "--bare", "-q", str(bare))
        self.git("remote", "add", "origin", str(bare))
        self.git("push", "-q", "origin", "main")
        advisor = self.root.parent / (self.root.name + "-advisor.py")
        advisor.write_text(
            "import os\n"
            'assert "GITHUB_TOKEN" not in os.environ\n'
            'print("Add round 1 revision per verifier feedback.")\n'
            'print("PAID_COST_USD: 0.00")\n',
            encoding="utf-8",
        )
        dock_pr = self.root.parent / (self.root.name + "-dock-pr.py")
        dock_pr.write_text(
            "import os, subprocess\n"
            'subprocess.run(["git", "push", "-q", "origin", os.environ["SY_BRANCH"]], check=True)\n'
            'print("PR_URL: https://example.invalid/pr/docker-1")\n',
            encoding="utf-8",
        )
        try:
            self.env["SY_TEST_REVISE_FIRST"] = "1"
            self.write_config(["SY_TEST_ALLOWED", "SY_TEST_HOST_UID"], ["SY_TEST_REVISE_FIRST"])
            cfg = (self.root / "shipyard.toml").read_text(encoding="utf-8")
            cfg = cfg.replace(
                "pr_command = []",
                f"pr_command = {json.dumps([sys.executable, str(dock_pr)])}",
                1,
            )
            cfg += (
                "\n[adapters.advisor]\n"
                'name = "host-advisor"\n'
                'family = "advisor-host"\n'
                f"command = {json.dumps([sys.executable, str(advisor)])}\n"
                "timeout_s = 60\n"
            )
            (self.root / "shipyard.toml").write_text(cfg, encoding="utf-8")
            result = self.run_sy("sling", "--packet", str(self.write_packet("task/docker-pr")), "--dock", "pr", "--json")
            self.assertEqual(result.returncode, 0, f"stdout={result.stdout}\nstderr={result.stderr}")
            payload = json.loads(result.stdout)
            self.assertEqual(payload["status"], "accepted")
            self.assertEqual(payload["advisor_calls"], 1)
            self.assertEqual(payload["pr_url"], "https://example.invalid/pr/docker-1")
            remote_readme = self.git("--git-dir", str(bare), "show", "refs/heads/task/docker-pr:README.md")
            self.assertIn("round-1", remote_readme)
            self.assertIn("advisor-seen", remote_readme)
            self.assertEqual(self.git("rev-parse", "task/docker-pr"), payload["head_sha"])
            self.assertFalse(any((self.root / ".shipyard" / "worktrees").iterdir()))
        finally:
            advisor.unlink(missing_ok=True)
            dock_pr.unlink(missing_ok=True)
            shutil.rmtree(bare, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
