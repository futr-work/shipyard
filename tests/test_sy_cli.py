"""Integration coverage for the stdlib-only Shipyard Formula CLI."""

from __future__ import annotations

import json
import contextlib
import os
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from conformance import run_conformance


class SyCliTests(unittest.TestCase):
    def setUp(self) -> None:
        self.folder = tempfile.TemporaryDirectory()
        self.root = Path(self.folder.name)
        self.env = os.environ.copy()
        self.env["PYTHONPATH"] = str(ROOT)
        subprocess.run(
            ["git", "init", "-b", "main"],
            cwd=self.root,
            check=True,
            capture_output=True,
        )
        (self.root / "README.md").write_text("base\n", encoding="utf-8")
        subprocess.run(["git", "add", "README.md"], cwd=self.root, check=True)
        self.git("-c", "user.name=Test", "-c", "user.email=test@example.invalid", "commit", "-m", "base")

    def tearDown(self) -> None:
        self.folder.cleanup()

    def git(self, *args: str) -> str:
        result = subprocess.run(
            ["git", *args], cwd=self.root, check=True, capture_output=True, text=True
        )
        return result.stdout.strip()

    def run_sy(self, *args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, "-m", "shipyard.cli", *args],
            cwd=self.root,
            env=self.env,
            text=True,
            capture_output=True,
        )

    def write_config(
        self,
        builder: Path,
        verifier: Path,
        max_wip: int = 2,
        max_revise: int = 2,
        builder_family: str = "builder",
        verifier_family: str = "verifier",
    ) -> None:
        builder_command = json.dumps([sys.executable, str(builder)])
        verifier_command = json.dumps([sys.executable, str(verifier)])
        (self.root / "shipyard.toml").write_text(
            f"""[yard]
name = "test"
base_branch = "main"
[gates]
max_wip = {max_wip}
max_revise = {max_revise}
wip_check_command = []
enforce_zone_scope = false
zone_paths = []
[adapters.builder]
command = {builder_command}
family = "{builder_family}"
[adapters.verifier]
command = {verifier_command}
family = "{verifier_family}"
[dock]
pr_command = []
merge_command = []
""",
            encoding="utf-8",
        )

    def packet(
        self,
        branch: str = "task/sample",
        objective: str = "Make a small deterministic test change.",
        targets: list[str] | None = None,
        outfit: list[str] | None = None,
    ) -> Path:
        path = self.root / "packet.toml"
        target_text = json.dumps(targets if targets is not None else ["README.md"])
        outfit_text = json.dumps(outfit if outfit is not None else ["true"])
        path.write_text(
            f"""packet_id = "pkt_test"
task_id = "tsk_test1234"
objective = {json.dumps(objective)}
branch = {json.dumps(branch)}
base_branch = "main"
target_files = {target_text}
pre_outfit = {outfit_text}
""",
            encoding="utf-8",
        )
        return path

    def adapters(
        self,
        verdict_mode: str = "revision",
        drift: bool = False,
        stale: bool = False,
    ) -> tuple[Path, Path]:
        builder = self.root / "builder.py"
        drift_line = (
            "packet = Path(os.environ['SY_WORKTREE']).parents[2] / 'packet.toml'\n"
            "packet.write_text(packet.read_text() + '\\n# drift\\n')\n"
            if drift
            else ""
        )
        builder.write_text(
            """import os
import subprocess
from pathlib import Path

"""
            + drift_line
            + """round_number = os.environ.get('SY_ROUND', '0')
Path('README.md').write_text('fixed\\n' if round_number != '0' else 'built\\n')
subprocess.run(['git', 'add', 'README.md'], check=True)
subprocess.run(['git', '-c', 'user.name=Builder', '-c',
                'user.email=builder@example.invalid', 'commit', '-m',
                'build-' + round_number], check=True, stdout=subprocess.DEVNULL)
print('BUILDER_COMMIT: ' + subprocess.check_output(
    ['git', 'rev-parse', 'HEAD'], text=True).strip())
""",
            encoding="utf-8",
        )
        verifier = self.root / "verifier.py"
        if stale:
            reviewed = "0" * 40
        else:
            reviewed = "subprocess.check_output(['git', 'rev-parse', 'HEAD'], text=True).strip()"
        if verdict_mode == "revise_forever":
            verdict_line = "verdict = 'REVISE'"
        elif verdict_mode == "accept":
            verdict_line = "verdict = 'ACCEPT'"
        else:
            verdict_line = "verdict = 'REVISE' if os.environ.get('SY_ROUND') == '0' else 'ACCEPT'"
        reviewed_line = f"reviewed = '{reviewed}'" if stale else f"reviewed = {reviewed}"
        verifier.write_text(
            """import os
import subprocess

"""
            + reviewed_line
            + "\n"
            + verdict_line
            + "\nprint('OPERATOR_VERDICT: ' + verdict)\n"
            + "print('REVIEWED_COMMIT: ' + reviewed)\n"
            + "print('PAID_COST_USD: 0.25')\n",
            encoding="utf-8",
        )
        return builder, verifier

    def test_init_creates_store_and_refuses_overwrite(self) -> None:
        result = self.run_sy("init")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue((self.root / "shipyard.toml").exists())
        self.assertTrue((self.root / ".shipyard/logbook.db").exists())
        self.assertNotEqual(self.run_sy("init").returncode, 0)

    def test_direct_bin_execution_without_pythonpath(self) -> None:
        env = os.environ.copy()
        env.pop("PYTHONPATH", None)
        result = subprocess.run(
            [str(ROOT / "bin/sy"), "init"], cwd=self.root, env=env,
            text=True, capture_output=True,
        )
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_marker_parsing_fails_closed_and_cost_is_optional(self) -> None:
        from shipyard.gates import parse_operator_verdict, parse_paid_cost

        self.assertIsNone(parse_operator_verdict("OPERATOR_VERDICT: ACCEPT\nOPERATOR_VERDICT: REVISE\n"))
        self.assertEqual(parse_paid_cost("REVIEWED_COMMIT: " + "a" * 40), 0.0)
        self.assertIsNone(parse_paid_cost("PAID_COST_USD:\n"))
        self.assertIsNone(parse_paid_cost("PAID_COST_USD: NaN\n"))

    def test_literal_command_formatting_and_deleted_zone_path(self) -> None:
        from shipyard.adapters import format_command
        from shipyard.gates import zone_scope_ok

        self.assertEqual(format_command(["{title}", "{title.__class__}", "{{literal}}"], {"title": "x"}), ["x", "{title.__class__}", "{{literal}}"])
        self.assertFalse(zone_scope_ok(["deleted.txt"], ["README.md"], False))

    def test_material_readiness_rejections(self) -> None:
        cases = [
            {"objective": ""},
            {"targets": []},
            {"targets": ["../README.md"]},
            {"targets": ["/tmp/file" ]},
            {"branch": "bad branch"},
            {"outfit": []},
        ]
        expected = ["objective", "target_files", "target_files", "target_files", "branch", "pre_outfit"]
        for index, (changes, expected_error) in enumerate(zip(cases, expected)):
            values = {
                "objective": changes.get("objective", "Make a valid objective.") ,
                "targets": changes.get("targets", ["README.md"]),
                "branch": changes.get("branch", f"task/case-{index}"),
                "outfit": changes.get("outfit", ["true"]),
            }
            result = self.run_sy("check", "--packet", str(self.packet(**values)), "--json")
            self.assertNotEqual(result.returncode, 0)
            self.assertIn(expected_error, result.stdout)

    def test_cross_family_blocks_force(self) -> None:
        builder, verifier = self.adapters()
        self.write_config(builder, verifier, builder_family="Builder", verifier_family="builder")
        result = self.run_sy(
            "sling", "--packet", str(self.packet()), "--dock", "local",
            "--force", "--force-reason", "approved",
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("cross_family", result.stderr)

    def test_wip_cap_force_is_explicitly_recorded(self) -> None:
        from shipyard.logbook import Logbook

        self.run_sy("init")
        book = Logbook(self.root / ".shipyard")
        book.create_run("existing", "tsk_existing1", "packet.toml", "task/existing")
        book.close()
        builder, verifier = self.adapters(verdict_mode="accept")
        self.write_config(builder, verifier, max_wip=1)
        self.packet()
        blocked = self.run_sy("sling", "--packet", "packet.toml", "--dock", "local")
        self.assertNotEqual(blocked.returncode, 0)
        self.assertIn("wip_cap", blocked.stderr)
        forced = self.run_sy(
            "sling", "--packet", "packet.toml", "--dock", "local",
            "--force", "--force-reason", "incident approval", "--json",
        )
        self.assertEqual(forced.returncode, 0, forced.stderr)
        self.assertEqual(json.loads(forced.stdout)["forced_overrides"][0]["reason"], "incident approval")

    def test_spec_digest_drift_fails_closed_and_prunes(self) -> None:
        builder, verifier = self.adapters(drift=True)
        self.write_config(builder, verifier)
        result = self.run_sy("sling", "--packet", str(self.packet()), "--dock", "local")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("spec_drift", result.stderr)
        self.assertFalse(any((self.root / ".shipyard/worktrees").iterdir()))

    def test_pre_outfit_failure_is_builder_feedback(self) -> None:
        builder, verifier = self.adapters(verdict_mode="accept")
        self.write_config(builder, verifier)
        result = self.run_sy(
            "sling", "--packet", str(self.packet(outfit=["grep -q fixed README.md"])),
            "--dock", "local", "--json",
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)["status"], "accepted")

    def test_failed_run_with_no_commits_does_not_block_retry(self) -> None:
        builder = self.root / "bad_builder.py"
        builder.write_text("import sys\nsys.exit(1)\n", encoding="utf-8")
        _, verifier = self.adapters(verdict_mode="accept")
        self.write_config(builder, verifier)
        packet = str(self.packet())
        first = self.run_sy("sling", "--packet", packet, "--dock", "local")
        second = self.run_sy("sling", "--packet", packet, "--dock", "local")
        self.assertNotEqual(first.returncode, 0)
        self.assertNotIn("branch already exists", second.stderr)
        self.assertEqual(self.git("branch", "--list", "task/sample"), "")

    def test_failed_run_with_commits_keeps_branch_with_actionable_error(self) -> None:
        builder, verifier = self.adapters(verdict_mode="accept")
        verifier.write_text("print('OPERATOR_VERDICT: ACCEPT')\nprint('REVIEWED_COMMIT: ' + '0' * 40)\n", encoding="utf-8")
        self.write_config(builder, verifier)
        packet = str(self.packet())
        self.run_sy("sling", "--packet", packet, "--dock", "local")
        self.assertIn("task/sample", self.git("branch", "--list", "task/sample"))
        second = self.run_sy("sling", "--packet", packet, "--dock", "local")
        self.assertIn("git branch -D task/sample", second.stderr)

    def test_stale_reviewed_commit_fails_closed(self) -> None:
        builder, verifier = self.adapters(verdict_mode="accept", stale=True)
        self.write_config(builder, verifier)
        result = self.run_sy("sling", "--packet", str(self.packet()), "--dock", "local")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("reviewed_commit", result.stderr)

    def test_scrap_cap_prunes_and_writes_lesson(self) -> None:
        builder, verifier = self.adapters(verdict_mode="revise_forever")
        self.write_config(builder, verifier, max_revise=1)
        result = self.run_sy("sling", "--packet", str(self.packet()), "--dock", "local", "--json")
        self.assertEqual(result.returncode, 0, result.stderr)
        receipt = json.loads(result.stdout)
        self.assertEqual(receipt["status"], "scrapped")
        self.assertFalse(any((self.root / ".shipyard/worktrees").iterdir()))
        with contextlib.closing(sqlite3.connect(self.root / ".shipyard/logbook.db")) as connection:
            rows = connection.execute(
                "SELECT kind, content FROM memory_records WHERE kind = 'lesson'"
            ).fetchall()
        self.assertEqual(len(rows), 1)
        self.assertIn("bounded revision", rows[0][1].lower())

    def test_local_e2e_contracts_status_and_logbook(self) -> None:
        builder, verifier = self.adapters()
        self.write_config(builder, verifier)
        result = self.run_sy("sling", "--packet", str(self.packet()), "--dock", "local", "--json")
        self.assertEqual(result.returncode, 0, result.stderr)
        receipt = json.loads(result.stdout)
        self.assertEqual(receipt["status"], "accepted")
        self.assertGreater(receipt["formula"]["run_telemetry"]["work_duration_s"], 0)
        self.assertTrue(self.git("show-ref", "--verify", "refs/heads/task/sample"))
        self.assertFalse(any((self.root / ".shipyard/worktrees").iterdir()))
        receipt_path = self.root / ".shipyard/runs" / receipt["run_id"] / "receipt.json"
        for kind in ("formula", "gates"):
            self.assertEqual(run_conformance.validate_document(kind, receipt[kind]), [])
        self.assertEqual(run_conformance.validate_document("memory", receipt["memory_record"]), [])
        projection = json.loads((self.root / ".shipyard/projections/latest.json").read_text())
        self.assertEqual(run_conformance.validate_document("projection", projection), [])
        self.assertEqual(json.loads(receipt_path.read_text())["status"], "accepted")
        self.assertEqual(self.run_sy("status", "--json").returncode, 0)
        self.assertEqual(self.run_sy("logbook", "list", "--json").returncode, 0)
        self.assertEqual(self.run_sy("logbook", "search", "accepted", "--json").returncode, 0)
        self.assertEqual(self.run_sy("logbook", "stats", "--json").returncode, 0)
        committed = self.run_sy(
            "logbook", "commit", "--scope", "test", "--kind", "fact",
            "--idempotency-key", "same", "--content", "useful fact", "--json",
        )
        self.assertEqual(committed.returncode, 0)
        duplicate = self.run_sy(
            "logbook", "commit", "--scope", "test", "--kind", "fact",
            "--idempotency-key", "same", "--content", "changed", "--json",
        )
        self.assertEqual(json.loads(duplicate.stdout)["content"], "useful fact")
        rejected = self.run_sy(
            "logbook", "commit", "--scope", "test", "--kind", "fact",
            "--idempotency-key", "short", "--content", "", "--json",
        )
        self.assertEqual(json.loads(rejected.stdout)["admission_control"]["admitted"], False)


if __name__ == "__main__":
    unittest.main()
