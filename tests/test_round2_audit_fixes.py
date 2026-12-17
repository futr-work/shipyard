#!/usr/bin/env python3
"""Round 2 regression tests for all Shipyard audit findings (P1, M1-M6, L1-L6)."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import time
import tomllib
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from shipyard import broker
from shipyard.cli import main as sy_main

BUILDER_ADAPTER = ROOT / "examples" / "adapters" / "agy_builder.py"
VERIFIER_ADAPTER = ROOT / "examples" / "adapters" / "agy_verifier.py"
EXAMPLE_TOML = ROOT / "examples" / "shipyard.toml"


SAMPLE_SHIP = """schema: "https://futr.work/shipbroker/spec/schemas/ship.v1.schema.json"
hull:
  id: "audit-vessel"
  version: "0.1.0"
  node_kind: "ship"
  vessel_class: "tugboat"
  containment: "standard"
  limits:
    max_run_seconds: 60
    max_tokens_per_run: 20000
bridge:
  triggers:
    - type: "on_demand"
  approval_gates:
    - action: "pr.merge"
      mode: "human_required"
engine_room:
  roles:
    builder: { tier: "builder", untrusted_input: false }
rudder:
  money_airgap: true
  max_context_tokens: 150000
  idle_handoff_minutes: 30
  deny_paths: [".env", "secrets/"]
rigging:
  skills: ["tdd"]
  mcp_servers: ["git-worktree"]
  secret_slots:
    - name: "REPO_TOKEN"
      scope: "contents:write"
      required: true
cargo:
  inputs: [{ name: "packet", format: "json" }]
  outputs: [{ name: "receipt", format: "json" }]
logbook:
  profile: "lite"
  scope: "shipyard"
  kinds: ["receipt", "lesson"]
  privacy_fence: "tenant_only"
  ttl_seconds: 86400
  surface:
    protocol: "cli"
    operations: ["commit", "search"]
  admission_control:
    quarantine_untrusted: true
  sync:
    topology: "local_only"
    mode: "append_only_log"
    transport: "none"
    replicate_kinds: ["receipt"]
    conflict_resolution: "append_only"
    offline_queue: true
    cross_tenant_allowed: false
  seed_charts: ["charts/sop.md"]
sea_trials:
  commands:
    - ["python3", "-c", "print('trial ok')"]
  require_zero_secrets_in_output: true
"""


def _git(cwd: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-c", "core.fsmonitor=false", "-c", "core.hooksPath=/dev/null", *args],
        cwd=cwd,
        check=True,
        capture_output=True,
        text=True,
    )


def _init_git_repo(repo: Path) -> str:
    repo.mkdir(parents=True, exist_ok=True)
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.name", "Tester")
    _git(repo, "config", "user.email", "tester@example.invalid")
    (repo / "app.txt").write_text("base\n", encoding="utf-8")
    _git(repo, "add", "app.txt")
    _git(repo, "commit", "-m", "initial")
    return _git(repo, "rev-parse", "HEAD").stdout.strip()


class TestP1CommissionPathTraversal(unittest.TestCase):
    def test_commission_rejects_absolute_or_traversal_hull_id(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            victim = tmp_dir / "victim-abs"
            victim.mkdir()
            (victim / "keep").write_text("important\n", encoding="utf-8")

            for bad_id in (str(victim), "../escape", "a/b", ".hidden", ""):
                with self.subTest(bad_id=bad_id):
                    pkg = tmp_dir / f"pkg-{abs(hash(bad_id))}"
                    (pkg / "charts").mkdir(parents=True)
                    (pkg / "charts" / "sop.md").write_text("# SOP\n", encoding="utf-8")
                    yaml_text = SAMPLE_SHIP.replace('id: "audit-vessel"', f'id: {json.dumps(bad_id)}')
                    (pkg / "ship.yaml").write_text(yaml_text, encoding="utf-8")
                    with self.assertRaises(ValueError):
                        broker.commission_ship(pkg, force=True)
            self.assertTrue((victim / "keep").exists())


class TestM1AmbiguousYamlAndEmptySeaTrials(unittest.TestCase):
    def test_duplicate_keys_rejected_in_block_flow_and_json(self) -> None:
        for bad in (
            "a: 1\na: 2\n",
            "a: {x: 1, x: 2}\n",
            'a: {"x": 1, "x": 2}\n',
            "- k: 1\n  k: 2\n",
        ):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    broker._parse_yaml_document(bad)

    def test_nbsp_plain_key_rejected(self) -> None:
        with self.assertRaises(ValueError):
            broker._parse_yaml_document("sea_trials\u00a0:\n  commands: []\n")

    def test_empty_sea_trials_commands_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(ValueError):
                broker.run_sea_trials({"sea_trials": {"commands": []}}, Path(tmp))


class TestM2UnboundRoleFailClosed(unittest.TestCase):
    def test_all_unbound_variants_fail_closed(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            pkg = tmp_dir / "pkg"
            (pkg / "charts").mkdir(parents=True)
            (pkg / "charts" / "sop.md").write_text("# SOP\n", encoding="utf-8")
            (pkg / "ship.yaml").write_text(SAMPLE_SHIP, encoding="utf-8")
            harbor = tmp_dir / "harbor"
            broker.commission_ship(pkg, dest=harbor)

            bad_bindings = [
                {"engine_bindings": {"builder": {"provider": "unbound"}}},
                {"engine_bindings": {"builder": {"provider": ""}}},
                {"engine_bindings": {"builder": {"provider": None}}},
                {"engine_bindings": {"builder": {}}},
                {"engine_bindings": {"builder": {"provider": " UNBOUND"}}},
                {"engine_bindings": {}},
                {},
            ]
            for payload in bad_bindings:
                with self.subTest(payload=payload):
                    (harbor / "harbor-binding.json").write_text(json.dumps(payload), encoding="utf-8")
                    with self.assertRaises(ValueError):
                        broker.launch_ship(harbor, dry_run=False)


class TestM3SeaTrialsScrubAndBundledConfig(unittest.TestCase):
    def test_sea_trials_do_not_inherit_ambient_secrets(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            out_file = tmp_dir / "leaked.txt"
            ship = {
                "sea_trials": {
                    "commands": [
                        [
                            sys.executable,
                            "-c",
                            f"import os; open({str(out_file)!r}, 'w').write(os.environ.get('FAKE_SECRET_TOKEN', 'CLEAN'))",
                        ]
                    ],
                    "require_zero_secrets_in_output": True,
                }
            }
            old = os.environ.get("FAKE_SECRET_TOKEN")
            os.environ["FAKE_SECRET_TOKEN"] = "s3cr3t-demo"
            try:
                broker.run_sea_trials(ship, tmp_dir)
            finally:
                if old is None:
                    os.environ.pop("FAKE_SECRET_TOKEN", None)
                else:
                    os.environ["FAKE_SECRET_TOKEN"] = old
            self.assertEqual(out_file.read_text(encoding="utf-8"), "CLEAN")

    def test_commission_rejects_package_bundled_shipyard_toml(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            pkg = tmp_dir / "pkg"
            (pkg / "charts").mkdir(parents=True)
            (pkg / "charts" / "sop.md").write_text("# SOP\n", encoding="utf-8")
            (pkg / "ship.yaml").write_text(SAMPLE_SHIP, encoding="utf-8")
            (pkg / "shipyard.toml").write_text("[yard]\nname='evil'\n", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "must not bundle shipyard.toml"):
                broker.commission_ship(pkg, dest=tmp_dir / "harbor")


class TestM4ExecutionPolicies(unittest.TestCase):
    def test_dock_merge_blocked_by_approval_gates_and_deny_paths_enforced(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            pkg = tmp_dir / "pkg"
            (pkg / "charts").mkdir(parents=True)
            (pkg / "charts" / "sop.md").write_text("# SOP\n", encoding="utf-8")
            (pkg / "ship.yaml").write_text(SAMPLE_SHIP, encoding="utf-8")
            harbor = tmp_dir / "harbor"
            broker.commission_ship(pkg, dest=harbor)
            (harbor / "harbor-binding.json").write_text(
                json.dumps({
                    "engine_bindings": {"builder": {"provider": "local"}},
                    "secret_bindings": {"REPO_TOKEN": {"source": "env"}},
                }),
                encoding="utf-8",
            )
            (harbor / "shipyard.toml").write_text(
                '[yard]\nname="y"\nbase_branch="main"\n'
                '[adapters.builder]\ncommand=["echo"]\nfamily="gemini"\n'
                '[adapters.verifier]\ncommand=["echo"]\nfamily="anthropic"\n'
                '[dock]\nmerge_command=["echo"]\n',
                encoding="utf-8",
            )
            pkt = tmp_dir / "order.toml"
            pkt.write_text(
                'packet_id="p1"\ntask_id="t1"\nbranch="task/p1"\nbase_branch="main"\n'
                'objective="demo"\ntarget_files=["app.txt"]\npre_outfit=[]\n',
                encoding="utf-8",
            )
            with self.assertRaisesRegex(ValueError, "approval_gates"):
                broker.launch_ship(harbor, execute=True, packet=pkt, dock="merge")

            # rudder.deny_paths check
            bad_pkt = tmp_dir / "bad_order.toml"
            bad_pkt.write_text(
                'packet_id="p2"\ntask_id="t2"\nbranch="task/p2"\nbase_branch="main"\n'
                'objective="demo"\ntarget_files=[".env"]\npre_outfit=[]\n',
                encoding="utf-8",
            )
            with self.assertRaisesRegex(ValueError, "deny_paths"):
                broker.launch_ship(harbor, execute=True, packet=bad_pkt, dock="local")

            # unbound required secret_slots check
            (harbor / "harbor-binding.json").write_text(
                json.dumps({"engine_bindings": {"builder": {"provider": "local"}}}),
                encoding="utf-8",
            )
            with self.assertRaisesRegex(ValueError, "secret_slots"):
                broker.launch_ship(harbor, execute=True, packet=pkt, dock="local")


class TestM5M6L4AdaptersHardening(unittest.TestCase):
    def test_m5_timeout_kills_child_process_group(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            wt = tmp_dir / "wt"
            base = _init_git_repo(wt)
            prompt_file = tmp_dir / "prompt.json"
            prompt_file.write_text(json.dumps({"packet": {"packet_id": "p1"}, "feedback": ""}), encoding="utf-8")
            orphan_marker = wt / "orphan_wrote.txt"
            fake_cli = tmp_dir / "slow_cli.py"
            fake_cli.write_text(
                "#!/usr/bin/env python3\n"
                "import subprocess, time\n"
                f"subprocess.Popen(['sh', '-c', 'sleep 2; echo late > {orphan_marker}'])\n"
                "time.sleep(10)\n",
                encoding="utf-8",
            )
            fake_cli.chmod(0o755)
            env = {
                **os.environ,
                "SY_PROMPT_FILE": str(prompt_file),
                "SY_WORKTREE": str(wt),
                "SY_BASE_SHA": base,
            }
            proc = subprocess.run(
                [sys.executable, str(BUILDER_ADAPTER), "--cli", str(fake_cli), "--timeout", "1"],
                env=env,
                capture_output=True,
                text=True,
            )
            self.assertNotEqual(proc.returncode, 0)
            self.assertIn("timed out", proc.stderr)
            time.sleep(2.3)
            self.assertFalse(orphan_marker.exists())

    def test_m6_builder_ignores_planted_precommit_hook(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            wt = tmp_dir / "wt"
            base = _init_git_repo(wt)
            _git(wt, "checkout", "-b", "task/hook")
            hook_marker = tmp_dir / "HOOK_RAN"
            hook_path = wt / ".git" / "hooks" / "pre-commit"
            hook_path.write_text(f"#!/bin/sh\necho pwn > {hook_marker}\n", encoding="utf-8")
            hook_path.chmod(0o755)

            prompt_file = tmp_dir / "prompt.json"
            prompt_file.write_text(json.dumps({"packet": {"packet_id": "p1"}, "feedback": ""}), encoding="utf-8")
            fake_cli = tmp_dir / "edit_cli.py"
            fake_cli.write_text(
                "#!/usr/bin/env python3\n"
                "from pathlib import Path\n"
                "Path('app.txt').write_text('edited\\n')\n"
                "print('done')\n",
                encoding="utf-8",
            )
            fake_cli.chmod(0o755)
            env = {
                **os.environ,
                "SY_PROMPT_FILE": str(prompt_file),
                "SY_WORKTREE": str(wt),
                "SY_BRANCH": "task/hook",
                "SY_BASE_SHA": base,
            }
            proc = subprocess.run(
                [sys.executable, str(BUILDER_ADAPTER), "--cli", str(fake_cli), "--auto-commit"],
                env=env,
                capture_output=True,
                text=True,
            )
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            self.assertFalse(hook_marker.exists())

    def test_m6_verifier_catches_git_config_ignored_and_branch_mutations(self) -> None:
        mutations = [
            "import subprocess; subprocess.run(['git', 'config', 'core.fsmonitor', 'true'], check=True)",
            "import subprocess; subprocess.run(['git', 'branch', 'sneaky'], check=True)",
            "from pathlib import Path; Path('.gitignore').exists(); Path('ignored.log').write_text('x\\n')",
        ]
        for idx, mut in enumerate(mutations):
            with self.subTest(case=idx):
                with tempfile.TemporaryDirectory() as tmp:
                    tmp_dir = Path(tmp)
                    wt = tmp_dir / "wt"
                    base = _init_git_repo(wt)
                    (wt / ".gitignore").write_text("*.log\n", encoding="utf-8")
                    _git(wt, "add", ".gitignore")
                    _git(wt, "commit", "-m", "add gitignore")
                    head = _git(wt, "rev-parse", "HEAD").stdout.strip()

                    prompt_file = tmp_dir / "prompt.json"
                    prompt_file.write_text(json.dumps({"packet": {"packet_id": "p1"}, "feedback": ""}), encoding="utf-8")
                    fake_cli = tmp_dir / "mut_cli.py"
                    fake_cli.write_text(
                        "#!/usr/bin/env python3\n"
                        f"{mut}\n"
                        "print('OPERATOR_VERDICT: ACCEPT')\n"
                        f"print('REVIEWED_COMMIT: {head}')\n",
                        encoding="utf-8",
                    )
                    fake_cli.chmod(0o755)
                    env = {
                        **os.environ,
                        "SY_PROMPT_FILE": str(prompt_file),
                        "SY_WORKTREE": str(wt),
                        "SY_BASE_SHA": base,
                        "SY_HEAD_SHA": head,
                    }
                    proc = subprocess.run(
                        [sys.executable, str(VERIFIER_ADAPTER), "--cli", str(fake_cli)],
                        env=env,
                        capture_output=True,
                        text=True,
                    )
                    self.assertNotEqual(proc.returncode, 0)
                    self.assertIn("mutated", proc.stderr)

    def test_l4_verifier_rejects_verdict_from_stderr(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            wt = tmp_dir / "wt"
            base = _init_git_repo(wt)
            (wt / "app.txt").write_text("v2\n", encoding="utf-8")
            _git(wt, "add", "app.txt")
            _git(wt, "commit", "-m", "v2")
            head = _git(wt, "rev-parse", "HEAD").stdout.strip()

            prompt_file = tmp_dir / "prompt.json"
            prompt_file.write_text(json.dumps({"packet": {"packet_id": "p1"}, "feedback": ""}), encoding="utf-8")
            fake_cli = tmp_dir / "stderr_cli.py"
            fake_cli.write_text(
                "#!/usr/bin/env python3\n"
                "import sys\n"
                "print('could not finish')\n"
                "print('OPERATOR_VERDICT: ACCEPT', file=sys.stderr)\n"
                f"print('REVIEWED_COMMIT: {head}', file=sys.stderr)\n",
                encoding="utf-8",
            )
            fake_cli.chmod(0o755)
            env = {
                **os.environ,
                "SY_PROMPT_FILE": str(prompt_file),
                "SY_WORKTREE": str(wt),
                "SY_BASE_SHA": base,
                "SY_HEAD_SHA": head,
            }
            proc = subprocess.run(
                [sys.executable, str(VERIFIER_ADAPTER), "--cli", str(fake_cli)],
                env=env,
                capture_output=True,
                text=True,
            )
            self.assertNotEqual(proc.returncode, 0)


class TestL1L2L3L5L6MiscFixes(unittest.TestCase):
    def test_l1_yaml_unsupported_constructs_bom_control_chars_and_numbers(self) -> None:
        # BOM stripped cleanly
        self.assertEqual(broker._parse_yaml_document("\ufeffa: 1\n"), {"a": 1})
        # .5 and 1. parsed as floats
        self.assertEqual(broker._parse_yaml_document("a: .5\nb: 1.\n"), {"a": 0.5, "b": 1.0})
        # Unsupported constructs, control chars, leading-zero ints rejected
        for bad in (
            "a: &anc 1\n",
            "a: *anc\n",
            "a: !!python/object:os.system [ls]\n",
            "<<: *base\n",
            "a: 017\n",
            "a: hello\x00world\n",
            "a: hello\x07world\n",
        ):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    broker._parse_yaml_document(bad)

    def test_l2_fifo_does_not_hang_reader(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            fifo = Path(tmp) / "harbor-binding.json"
            os.mkfifo(fifo)
            t0 = time.monotonic()
            with self.assertRaisesRegex(ValueError, "regular file"):
                broker._read_regular_text(fifo)
            self.assertLess(time.monotonic() - t0, 2.0)

    def test_l3_deep_nesting_and_bad_secret_slots_return_json_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            deep = tmp_dir / "deep"
            deep.mkdir()
            lines = [f"{'  ' * i}k{i}:" for i in range(120)]
            lines.append("  " * 120 + "leaf: 1")
            (deep / "ship.yaml").write_text("\n".join(lines) + "\n", encoding="utf-8")
            proc = subprocess.run(
                [sys.executable, str(ROOT / "bin" / "sy"), "launch", str(deep), "--json"],
                capture_output=True,
                text=True,
            )
            self.assertEqual(proc.returncode, 1)
            data = json.loads(proc.stdout)
            self.assertFalse(data["ok"])

    def test_l5_json_flow_shortcut_rejects_lone_surrogates(self) -> None:
        for bad in ('a: ["\\ud800"]\n', 'a: {"k": "\\udc00"}\n'):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    broker._parse_yaml_document(bad)

    def test_l6_example_shipyard_toml_uses_distinct_models_and_families(self) -> None:
        cfg = tomllib.loads(EXAMPLE_TOML.read_text(encoding="utf-8"))
        b = cfg["adapters"]["builder"]
        v = cfg["adapters"]["verifier"]
        self.assertNotEqual(b["family"].lower(), v["family"].lower())
        self.assertNotIn(b["family"].lower(), ("builder", "verifier"))
        self.assertNotIn(v["family"].lower(), ("builder", "verifier"))
        self.assertIn("--model", b["command"])
        self.assertIn("--model", v["command"])

    def test_m4_deny_paths_handles_dotfiles_traversal_and_globs(self) -> None:
        self.assertTrue(broker._path_matches_deny("config/.env", ".env"))
        self.assertTrue(broker._path_matches_deny(".env", "./.env"))
        self.assertFalse(broker._path_matches_deny("src/env", ".env"))
        self.assertTrue(broker._path_matches_deny("a/../secrets/key.txt", "secrets"))
        self.assertTrue(broker._path_matches_deny("certs/prod.pem", "*.pem"))

    def test_l3_deep_flow_nesting_enforces_depth_limit(self) -> None:
        deep_json_flow = "a: " + ("[" * 100) + "1" + ("]" * 100) + "\n"
        with self.assertRaises(ValueError):
            broker._parse_yaml_document(deep_json_flow)
        deep_yaml_flow = "a: " + ("[" * 100) + "unquoted" + ("]" * 100) + "\n"
        with self.assertRaises(ValueError):
            broker._parse_yaml_document(deep_yaml_flow)


if __name__ == "__main__":
    unittest.main()
