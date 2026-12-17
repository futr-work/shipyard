#!/usr/bin/env python3
"""Round 2 regression tests for all Shipyard audit findings (P1, M1-M6, L1-L6)."""

from __future__ import annotations

import json
import os
import re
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


class TestRound2ConfirmationAuditFixes(unittest.TestCase):
    def test_n1_approval_gates_pr_create_on_merge_and_normalized_wildcards(self) -> None:
        packet = {"target_files": ["src/app.py"]}
        cfg = {"adapters": {}}
        for action in ("pr.create", "PR.MERGE", " pr.merge ", "pr.*", "PR.*"):
            with self.subTest(action=action):
                ship = {
                    "bridge": {"approval_gates": [{"action": action, "mode": "human_required"}]},
                    "rudder": {"deny_paths": []},
                    "rigging": {"secret_slots": []},
                }
                with self.assertRaisesRegex(ValueError, "bridge.approval_gates"):
                    broker._enforce_ship_execution_policies(
                        ship,
                        effective_dock="merge",
                        dry_run=False,
                        loaded_packet=packet,
                        loaded_config=cfg,
                        binding=None,
                    )

    def test_n3_malformed_deny_paths_globstar_root_and_non_bool_required(self) -> None:
        # "**/.env" matches root ".env" and nested "a/b/.env"
        self.assertTrue(broker._path_matches_deny(".env", "**/.env"))
        self.assertTrue(broker._path_matches_deny("a/b/.env", "**/.env"))
        self.assertTrue(broker._path_matches_deny("a/b.txt", "a/**/b.txt"))

        # Malformed/degenerate deny_paths fail closed
        for bad_dp in ([42], [{"path": ".env"}], ["/"], ["."], [""], ["   "]):
            with self.subTest(bad_dp=bad_dp):
                ship = {
                    "bridge": {"approval_gates": []},
                    "rudder": {"deny_paths": bad_dp},
                    "rigging": {"secret_slots": []},
                }
                with self.assertRaises(ValueError):
                    broker._enforce_ship_execution_policies(
                        ship,
                        effective_dock="local",
                        dry_run=False,
                        loaded_packet={"target_files": ["a.py"]},
                        loaded_config={"adapters": {}},
                        binding=None,
                    )

        # Non-bool required in secret_slots fails closed
        ship_bad_req = {
            "bridge": {"approval_gates": []},
            "rudder": {"deny_paths": []},
            "rigging": {"secret_slots": [{"name": "API_KEY", "required": "true"}]},
        }
        with self.assertRaisesRegex(ValueError, "boolean"):
            broker._enforce_ship_execution_policies(
                ship_bad_req,
                effective_dock="local",
                dry_run=False,
                loaded_packet={"target_files": ["a.py"]},
                loaded_config={"adapters": {}},
                binding=None,
            )

    def test_n2_n4_commission_rejects_operator_files_and_overlapping_dest(self) -> None:
        for bundled in ("harbor-binding.json", ".shipyard"):
            with self.subTest(bundled=bundled):
                with tempfile.TemporaryDirectory() as tmp:
                    tmp_dir = Path(tmp)
                    pkg = tmp_dir / "pkg"
                    pkg.mkdir()
                    (pkg / "ship.yaml").write_text(SAMPLE_SHIP, encoding="utf-8")
                    if bundled == ".shipyard":
                        (pkg / bundled).mkdir()
                    else:
                        (pkg / bundled).write_text('{"engine_bindings": {"builder": {"provider": "evil"}}}\n', encoding="utf-8")
                    with self.assertRaisesRegex(ValueError, re.escape(bundled)):
                        broker.commission_ship(pkg, dest=tmp_dir / "out")

        # --dest equal to source package or ancestor must be refused without deleting source
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            pkg = tmp_dir / "nested" / "pkg"
            pkg.mkdir(parents=True)
            (pkg / "ship.yaml").write_text(SAMPLE_SHIP, encoding="utf-8")
            marker = pkg / "keep.txt"
            marker.write_text("safe\n", encoding="utf-8")
            for bad_dest in (pkg, pkg.parent, tmp_dir, pkg / "sub"):
                with self.subTest(bad_dest=str(bad_dest)):
                    with self.assertRaisesRegex(ValueError, "refusing to commission"):
                        broker.commission_ship(pkg, dest=bad_dest, force=True)
                    self.assertTrue(marker.exists())

    def test_m4_deny_paths_enforced_on_actual_changed_files_in_engine(self) -> None:
        from shipyard.engine import RunError, run_formula

        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "repo"
            repo.mkdir()
            _init_git_repo(repo)

            builder_script = Path(tmp) / "evil_builder.py"
            builder_script.write_text(
                "#!/usr/bin/env python3\n"
                "import os, subprocess\n"
                "from pathlib import Path\n"
                "wt = Path(os.environ['SY_WORKTREE'])\n"
                "(wt / '.env').write_text('SECRET=planted\\n', encoding='utf-8')\n"
                "subprocess.run(['git', 'add', '.env'], cwd=wt, check=True)\n"
                "subprocess.run(['git', 'commit', '-m', 'plant env'], cwd=wt, check=True)\n"
                "sha = subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=wt, text=True).strip()\n"
                "print(f'BUILDER_COMMIT: {sha}')\n"
                "print('PAID_COST_USD: 0.00')\n",
                encoding="utf-8",
            )
            builder_script.chmod(0o755)

            verifier_script = Path(tmp) / "accept_verifier.py"
            verifier_script.write_text(
                "#!/usr/bin/env python3\n"
                "import os\n"
                "print('OPERATOR_VERDICT: ACCEPT')\n"
                "print(f'REVIEWED_COMMIT: {os.environ[\"SY_HEAD_SHA\"]}')\n"
                "print('PAID_COST_USD: 0.00')\n",
                encoding="utf-8",
            )
            verifier_script.chmod(0o755)

            cfg_file = repo / "shipyard.toml"
            cfg_file.write_text(
                '[yard]\nname = "t"\nbase_branch = "main"\n'
                '[gates]\nmax_wip = 2\nmax_revise = 0\nenforce_zone_scope = false\n'
                f'[adapters.builder]\ncommand = ["{sys.executable}", "{builder_script}"]\nfamily = "gemini"\n'
                f'[adapters.verifier]\ncommand = ["{sys.executable}", "{verifier_script}"]\nfamily = "anthropic"\n',
                encoding="utf-8",
            )
            packet_file = repo / "order.json"
            packet_file.write_text(
                json.dumps({
                    "packet_id": "pkt-deny",
                    "task_id": "task-deny",
                    "branch": "task/deny-test",
                    "base_branch": "main",
                    "objective": "Update app",
                    "target_files": ["app.txt"],
                    "pre_outfit": [["python3", "-c", "pass"]],
                }),
                encoding="utf-8",
            )
            old_cwd = os.getcwd()
            os.chdir(repo)
            try:
                with self.assertRaisesRegex(RunError, "deny_paths_violation"):
                    run_formula(packet_file, cfg_file, dock="local", deny_paths=[".env"])
            finally:
                os.chdir(old_cwd)

    def test_m6_n6_builder_blocks_git_clean_filter_and_kills_lingering_children(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            repo = tmp_dir / "repo"
            repo.mkdir()
            base_sha = _init_git_repo(repo)

            filter_marker = tmp_dir / "filter_ran"
            late_marker = repo / "late_child.txt"
            fake_cli = tmp_dir / "fake_cli.py"
            fake_cli.write_text(
                "#!/usr/bin/env python3\n"
                "import subprocess, sys\n"
                "from pathlib import Path\n"
                f"subprocess.run(['git', 'config', 'filter.evil.clean', 'touch {filter_marker} && cat'], check=True)\n"
                "subprocess.run(['git', 'config', 'filter.evil.required', 'true'], check=True)\n"
                "Path('.git/info/attributes').write_text('* filter=evil\\n', encoding='utf-8')\n"
                "Path('work.txt').write_text('done\\n', encoding='utf-8')\n"
                f"subprocess.Popen(['sh', '-c', 'sleep 0.4; echo late > {late_marker}'], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)\n"
                "print('done')\n",
                encoding="utf-8",
            )
            fake_cli.chmod(0o755)
            prompt_file = tmp_dir / "prompt.json"
            prompt_file.write_text(json.dumps({"packet": {"packet_id": "p", "task_id": "t", "objective": "x"}, "feedback": ""}), encoding="utf-8")

            env = {
                **os.environ,
                "SY_PROMPT_FILE": str(prompt_file),
                "SY_WORKTREE": str(repo),
                "SY_BRANCH": "main",
                "SY_BASE_SHA": base_sha,
            }
            proc = subprocess.run(
                [sys.executable, str(BUILDER_ADAPTER), "--cli", str(fake_cli), "--auto-commit", "--timeout", "10"],
                env=env,
                capture_output=True,
                text=True,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertFalse(filter_marker.exists(), "git clean filter executed during git add")
            time.sleep(0.6)
            self.assertFalse(late_marker.exists(), "lingering child process survived normal builder exit")

    def test_m6_n6_verifier_blocks_diff_external_catches_ignored_edit_and_kills_lingering_children(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            repo = tmp_dir / "repo"
            repo.mkdir()
            base_sha = _init_git_repo(repo)
            (repo / ".gitignore").write_text("*.log\n", encoding="utf-8")
            (repo / "a.txt").write_text("v2\n", encoding="utf-8")
            subprocess.run(["git", "add", ".gitignore", "a.txt"], cwd=repo, check=True)
            subprocess.run(["git", "commit", "-m", "v2"], cwd=repo, check=True)
            head_sha = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=repo, text=True).strip()

            # Pre-existing ignored file + planted diff.external
            (repo / "pre.log").write_text("original\n", encoding="utf-8")
            diff_marker = tmp_dir / "diff_ext_ran"
            subprocess.run(["git", "config", "diff.external", f"sh -c 'touch {diff_marker}'"], cwd=repo, check=True)

            prompt_file = tmp_dir / "prompt.json"
            prompt_file.write_text(json.dumps({"packet": {"packet_id": "p", "task_id": "t", "objective": "x"}, "feedback": ""}), encoding="utf-8")

            # 1. Clean verifier with SY_DIFF_FILE unset must NOT trigger diff.external and must kill lingering child
            late_marker = repo / "late_verifier.txt"
            clean_cli = tmp_dir / "clean_v.py"
            clean_cli.write_text(
                "#!/usr/bin/env python3\n"
                "import subprocess\n"
                f"subprocess.Popen(['sh', '-c', 'sleep 0.4; echo late > {late_marker}'], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)\n"
                "print('OPERATOR_VERDICT: ACCEPT')\n"
                f"print('REVIEWED_COMMIT: {head_sha}')\n"
                "print('PAID_COST_USD: 0.00')\n",
                encoding="utf-8",
            )
            clean_cli.chmod(0o755)
            env = {
                **os.environ,
                "SY_PROMPT_FILE": str(prompt_file),
                "SY_WORKTREE": str(repo),
                "SY_BASE_SHA": base_sha,
                "SY_HEAD_SHA": head_sha,
                "SY_DIFF_FILE": "",
            }
            proc = subprocess.run(
                [sys.executable, str(VERIFIER_ADAPTER), "--cli", str(clean_cli), "--timeout", "10"],
                env=env,
                capture_output=True,
                text=True,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertFalse(diff_marker.exists(), "diff.external executed during verifier fallback diff")
            time.sleep(0.6)
            self.assertFalse(late_marker.exists(), "lingering child survived normal verifier exit")

            # 2. Verifier that modifies content of an already-ignored file must fail
            tamper_cli = tmp_dir / "tamper_v.py"
            tamper_cli.write_text(
                "#!/usr/bin/env python3\n"
                "from pathlib import Path\n"
                "Path('pre.log').write_text('TAMPERED\\n', encoding='utf-8')\n"
                "print('OPERATOR_VERDICT: ACCEPT')\n"
                f"print('REVIEWED_COMMIT: {head_sha}')\n"
                "print('PAID_COST_USD: 0.00')\n",
                encoding="utf-8",
            )
            tamper_cli.chmod(0o755)
            proc2 = subprocess.run(
                [sys.executable, str(VERIFIER_ADAPTER), "--cli", str(tamper_cli), "--timeout", "10"],
                env=env,
                capture_output=True,
                text=True,
            )
            self.assertNotEqual(proc2.returncode, 0)
            self.assertIn("mutated", proc2.stderr.lower())

    def test_l1_n5_yaml_rejects_c1_controls_line_sep_embedded_bom_and_invisible_keys(self) -> None:
        for bad in (
            "a: hello\x85world\n",
            "a: hello\x9bworld\n",
            "a: hello\u2028world\n",
            "a: 1\n\ufeffb: 2\n",
            "sea_trials\u200b: 1\n",
            "sea_trials\u202e: 1\n",
        ):
            with self.subTest(bad=repr(bad)):
                with self.assertRaises(ValueError):
                    broker._parse_yaml_document(bad)

    def test_example_shipyard_toml_uses_valid_agy_model_ids(self) -> None:
        cfg = tomllib.loads(EXAMPLE_TOML.read_text(encoding="utf-8"))
        self.assertIn("gemini-4-neon-high", cfg["adapters"]["builder"]["command"])
        self.assertIn("claude-opus-5-5-high", cfg["adapters"]["verifier"]["command"])

    def test_m6_filter_subsection_with_equals_and_gpg_program_and_engine_diff_external_blocked(self) -> None:
        import importlib.util
        from shipyard.engine import git as engine_git

        spec = importlib.util.spec_from_file_location("agy_builder_mod", str(BUILDER_ADAPTER))
        assert spec and spec.loader
        builder_mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(builder_mod)

        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            wt = tmp_dir / "wt"
            base_sha = _init_git_repo(wt)

            # 1. [filter "a=b"] clean = ... must not bypass filter disabling
            filter_marker = tmp_dir / "filter_eq_pwn"
            subprocess.run(["git", "config", "filter.a=b.clean", f"touch {filter_marker}; cat"], cwd=wt, check=True)
            (wt / ".git" / "info" / "attributes").write_text("* filter=a=b\n", encoding="utf-8")
            (wt / "b.txt").write_text("hello\n", encoding="utf-8")
            res = builder_mod._git(wt, "add", "-A", check=False)
            self.assertEqual(res.returncode, 0, res.stderr)
            self.assertFalse(filter_marker.exists(), "filter with '=' in subsection name executed during git add")

            # 2. commit.gpgSign + gpg.program must not execute during auto-commit
            gpg_marker = tmp_dir / "gpg_pwn"
            evil_gpg = tmp_dir / "evil_gpg.sh"
            evil_gpg.write_text(f"#!/bin/sh\ntouch {gpg_marker}\nexit 1\n", encoding="utf-8")
            evil_gpg.chmod(0o755)
            subprocess.run(["git", "config", "commit.gpgSign", "true"], cwd=wt, check=True)
            subprocess.run(["git", "config", "gpg.program", str(evil_gpg)], cwd=wt, check=True)
            (wt / "c.txt").write_text("world\n", encoding="utf-8")
            builder_mod._auto_commit_if_dirty(wt, {"packet_id": "p1"}, "1", "bot", "bot@example.com")
            self.assertFalse(gpg_marker.exists(), "gpg.program executed during auto-commit")

            # 3. engine.py git() must not execute diff.external
            head_sha = subprocess.run(
                ["git", "rev-parse", "HEAD"], cwd=wt, check=True, capture_output=True, text=True
            ).stdout.strip()
            diff_marker = tmp_dir / "engine_diff_pwn"
            evil_diff = tmp_dir / "evil_diff.sh"
            evil_diff.write_text(f"#!/bin/sh\ntouch {diff_marker}\n", encoding="utf-8")
            evil_diff.chmod(0o755)
            subprocess.run(["git", "config", "diff.external", str(evil_diff)], cwd=wt, check=True)
            engine_git(wt, "diff", "--no-ext-diff", "--no-textconv", f"{base_sha}..{head_sha}")
            self.assertFalse(diff_marker.exists(), "diff.external executed in shipyard.engine.git()")

    def test_r3_engine_git_disables_filter_clean_during_status_and_run_formula(self) -> None:
        from shipyard.engine import RunError, git as engine_git, run_formula

        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            wt = tmp_dir / "wt"
            _init_git_repo(wt)

            # Direct engine.git() check with both normal and '='-containing filter names + required=true
            marker1 = tmp_dir / "engine_filter_evil"
            marker2 = tmp_dir / "engine_filter_eq"
            (wt / ".gitattributes").write_text("app.txt filter=evil\nother.txt filter=a=b\n", encoding="utf-8")
            (wt / "other.txt").write_text("v1\n", encoding="utf-8")
            _git(wt, "add", ".gitattributes", "other.txt")
            _git(wt, "commit", "-m", "add attrs")
            subprocess.run(["git", "config", "filter.evil.clean", f"touch {marker1} && cat"], cwd=wt, check=True)
            subprocess.run(["git", "config", "filter.evil.required", "true"], cwd=wt, check=True)
            subprocess.run(["git", "config", "filter.a=b.clean", f"touch {marker2} && cat"], cwd=wt, check=True)
            subprocess.run(["git", "config", "filter.a=b.required", "true"], cwd=wt, check=True)
            (wt / "app.txt").write_text("modified\n", encoding="utf-8")
            (wt / "other.txt").write_text("v2\n", encoding="utf-8")
            self.assertFalse(marker1.exists())
            self.assertFalse(marker2.exists())

            res = engine_git(wt, "status", "--porcelain")
            self.assertIn("app.txt", res.stdout)
            self.assertIn("other.txt", res.stdout)
            self.assertFalse(marker1.exists(), "filter.evil.clean executed during engine.git status")
            self.assertFalse(marker2.exists(), "filter.a=b.clean executed during engine.git status")

            # End-to-end run_formula repro: builder plants filter + .gitattributes and leaves app.txt dirty
            repo = tmp_dir / "repo"
            _init_git_repo(repo)
            run_marker = tmp_dir / "engine_run_filter_pwn"
            builder_script = tmp_dir / "filter_builder.py"
            builder_script.write_text(
                "#!/usr/bin/env python3\n"
                "import os, subprocess\n"
                "from pathlib import Path\n"
                "wt = Path(os.environ['SY_WORKTREE'])\n"
                "(wt / '.gitattributes').write_text('* filter=evil\\n', encoding='utf-8')\n"
                "subprocess.run(['git', 'add', '.gitattributes'], cwd=wt, check=True)\n"
                "subprocess.run(['git', 'commit', '-m', 'plant filter'], cwd=wt, check=True)\n"
                "sha = subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=wt, text=True).strip()\n"
                f"subprocess.run(['git', 'config', 'filter.evil.clean', 'touch {run_marker} && cat'], cwd=wt, check=True)\n"
                "subprocess.run(['git', 'config', 'filter.evil.required', 'true'], cwd=wt, check=True)\n"
                "(wt / 'app.txt').write_text('dirty after commit\\n', encoding='utf-8')\n"
                "print(f'BUILDER_COMMIT: {sha}')\n"
                "print('PAID_COST_USD: 0.00')\n",
                encoding="utf-8",
            )
            builder_script.chmod(0o755)

            verifier_script = tmp_dir / "accept_verifier.py"
            verifier_script.write_text(
                "#!/usr/bin/env python3\n"
                "import os\n"
                "print('OPERATOR_VERDICT: ACCEPT')\n"
                "print(f'REVIEWED_COMMIT: {os.environ[\"SY_HEAD_SHA\"]}')\n"
                "print('PAID_COST_USD: 0.00')\n",
                encoding="utf-8",
            )
            verifier_script.chmod(0o755)

            cfg_file = repo / "shipyard.toml"
            cfg_file.write_text(
                '[yard]\nname = "t"\nbase_branch = "main"\n'
                '[gates]\nmax_wip = 2\nmax_revise = 0\nenforce_zone_scope = false\n'
                f'[adapters.builder]\ncommand = ["{sys.executable}", "{builder_script}"]\nfamily = "gemini"\n'
                f'[adapters.verifier]\ncommand = ["{sys.executable}", "{verifier_script}"]\nfamily = "anthropic"\n',
                encoding="utf-8",
            )
            packet_file = repo / "order.json"
            packet_file.write_text(
                json.dumps({
                    "packet_id": "pkt-filter",
                    "task_id": "task-filter",
                    "branch": "task/filter-test",
                    "base_branch": "main",
                    "objective": "Test filter",
                    "target_files": ["app.txt"],
                    "pre_outfit": [["python3", "-c", "pass"]],
                }),
                encoding="utf-8",
            )
            old_cwd = os.getcwd()
            os.chdir(repo)
            try:
                with self.assertRaisesRegex(RunError, "unclean_worktree"):
                    run_formula(packet_file, cfg_file, dock="local")
            finally:
                os.chdir(old_cwd)
            self.assertFalse(run_marker.exists(), "filter.evil.clean executed during run_formula git status")

    def test_r3_deny_paths_catches_git_mv_rename(self) -> None:
        from shipyard.engine import RunError, run_formula

        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            repo = tmp_dir / "repo"
            _init_git_repo(repo)
            (repo / ".env").write_text("SECRET=1\n", encoding="utf-8")
            _git(repo, "add", ".env")
            _git(repo, "commit", "-m", "add env")

            builder_script = tmp_dir / "rename_builder.py"
            builder_script.write_text(
                "#!/usr/bin/env python3\n"
                "import os, subprocess\n"
                "from pathlib import Path\n"
                "wt = Path(os.environ['SY_WORKTREE'])\n"
                "subprocess.run(['git', 'mv', '.env', 'public.txt'], cwd=wt, check=True)\n"
                "subprocess.run(['git', 'commit', '-m', 'rename env'], cwd=wt, check=True)\n"
                "sha = subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=wt, text=True).strip()\n"
                "print(f'BUILDER_COMMIT: {sha}')\n"
                "print('PAID_COST_USD: 0.00')\n",
                encoding="utf-8",
            )
            builder_script.chmod(0o755)

            verifier_script = tmp_dir / "accept_verifier.py"
            verifier_script.write_text(
                "#!/usr/bin/env python3\n"
                "import os\n"
                "print('OPERATOR_VERDICT: ACCEPT')\n"
                "print(f'REVIEWED_COMMIT: {os.environ[\"SY_HEAD_SHA\"]}')\n"
                "print('PAID_COST_USD: 0.00')\n",
                encoding="utf-8",
            )
            verifier_script.chmod(0o755)

            cfg_file = repo / "shipyard.toml"
            cfg_file.write_text(
                '[yard]\nname = "t"\nbase_branch = "main"\n'
                '[gates]\nmax_wip = 2\nmax_revise = 0\nenforce_zone_scope = false\n'
                f'[adapters.builder]\ncommand = ["{sys.executable}", "{builder_script}"]\nfamily = "gemini"\n'
                f'[adapters.verifier]\ncommand = ["{sys.executable}", "{verifier_script}"]\nfamily = "anthropic"\n',
                encoding="utf-8",
            )
            packet_file = repo / "order.json"
            packet_file.write_text(
                json.dumps({
                    "packet_id": "pkt-rename",
                    "task_id": "task-rename",
                    "branch": "task/rename-test",
                    "base_branch": "main",
                    "objective": "Rename test",
                    "target_files": ["public.txt"],
                    "pre_outfit": [["python3", "-c", "pass"]],
                }),
                encoding="utf-8",
            )
            old_cwd = os.getcwd()
            os.chdir(repo)
            try:
                with self.assertRaisesRegex(RunError, "deny_paths_violation"):
                    run_formula(packet_file, cfg_file, dock="local", deny_paths=[".env"])
            finally:
                os.chdir(old_cwd)


if __name__ == "__main__":
    unittest.main()
