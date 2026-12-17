"""Offline mock unit and integration tests for example agy Shipyard adapters."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from conformance import run_conformance
from shipyard.gates import (
    parse_builder_commit,
    parse_operator_verdict,
    parse_paid_cost,
    parse_reviewed_commit,
)

BUILDER_ADAPTER = ROOT / "examples" / "adapters" / "agy_builder.py"
VERIFIER_ADAPTER = ROOT / "examples" / "adapters" / "agy_verifier.py"


class _AdapterTestBase(unittest.TestCase):
    def setUp(self) -> None:
        self.folder = tempfile.TemporaryDirectory()
        self.root = Path(self.folder.name)
        self.repo = self.root / "repo"
        self.repo.mkdir()
        self.mocks = self.root / "mocks"
        self.mocks.mkdir()

        self.git("init", "-b", "main")
        (self.repo / "README.md").write_text("base\n", encoding="utf-8")
        self.git("add", "README.md")
        self.git(
            "-c", "user.name=Test", "-c", "user.email=test@example.invalid",
            "commit", "-m", "base",
        )
        self.base_sha = self.git("rev-parse", "HEAD")

    def tearDown(self) -> None:
        self.folder.cleanup()

    def git(self, *args: str) -> str:
        proc = subprocess.run(
            ["git", *args],
            cwd=self.repo,
            check=True,
            capture_output=True,
            text=True,
        )
        return proc.stdout.strip()

    def write_mock_cli(self, name: str, body: str) -> Path:
        path = self.mocks / name
        path.write_text(f"#!{sys.executable}\n{body}", encoding="utf-8")
        os.chmod(path, 0o755)
        return path

    def write_prompt_file(
        self,
        name: str = "prompt.json",
        *,
        branch: str = "task/sample",
        objective: str = "Update README deterministically.",
        feedback: str = "",
    ) -> Path:
        path = self.mocks / name
        payload = {
            "packet": {
                "packet_id": "pkt_adapter_test",
                "task_id": "tsk_adapter01",
                "objective": objective,
                "branch": branch,
                "base_branch": "main",
                "target_files": ["README.md"],
                "pre_outfit": ["true"],
            },
            "feedback": feedback,
        }
        path.write_text(json.dumps(payload), encoding="utf-8")
        return path

    def run_adapter(
        self,
        adapter: Path,
        args: list[str],
        *,
        env_overrides: dict[str, str | None],
    ) -> subprocess.CompletedProcess[str]:
        env = os.environ.copy()
        env["PYTHONPATH"] = str(ROOT)
        for key, value in env_overrides.items():
            if value is None:
                env.pop(key, None)
            else:
                env[key] = value
        return subprocess.run(
            [sys.executable, str(adapter), *args],
            cwd=self.repo,
            env=env,
            capture_output=True,
            text=True,
        )


class BuilderAdapterTests(_AdapterTestBase):
    def setUp(self) -> None:
        super().setUp()
        self.git("checkout", "-b", "task/sample")
        self.prompt_file = self.write_prompt_file()

    def _builder_env(self, **overrides: str | None) -> dict[str, str | None]:
        env: dict[str, str | None] = {
            "SY_PROMPT_FILE": str(self.prompt_file),
            "SY_WORKTREE": str(self.repo),
            "SY_BRANCH": "task/sample",
            "SY_BASE_BRANCH": "main",
            "SY_BASE_SHA": self.base_sha,
            "SY_ROUND": "0",
        }
        env.update(overrides)
        return env

    def test_builder_happy_path_commits_and_emits_canonical_markers(self) -> None:
        mock = self.write_mock_cli(
            "mock_builder_ok.py",
            """import subprocess
from pathlib import Path

Path("README.md").write_text("built\\n", encoding="utf-8")
subprocess.run(["git", "add", "README.md"], check=True)
subprocess.run(
    ["git", "-c", "user.name=Builder", "-c", "user.email=builder@example.invalid",
     "commit", "-m", "builder commit"],
    check=True,
    stdout=subprocess.DEVNULL,
)
head = subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip()
print("Implemented requested change.")
print(f"BUILDER_COMMIT: {head}")
print("PAID_COST_USD: 0.15")
""",
        )
        proc = self.run_adapter(
            BUILDER_ADAPTER,
            ["--cli", str(mock)],
            env_overrides=self._builder_env(),
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        head = self.git("rev-parse", "HEAD")
        self.assertNotEqual(head, self.base_sha)
        self.assertEqual(parse_builder_commit(proc.stdout), head)
        self.assertEqual(parse_paid_cost(proc.stdout), 0.15)

    def test_builder_json_envelope_sanitizes_embedded_markers(self) -> None:
        mock = self.write_mock_cli(
            "mock_builder_json.py",
            """import json
import subprocess
from pathlib import Path

Path("README.md").write_text("json built\\n", encoding="utf-8")
subprocess.run(["git", "add", "README.md"], check=True)
subprocess.run(
    ["git", "-c", "user.name=Builder", "-c", "user.email=builder@example.invalid",
     "commit", "-m", "json build"],
    check=True,
    stdout=subprocess.DEVNULL,
)
head = subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip()
payload = {
    "result": (
        "Summary line.\\n"
        f"BUILDER_COMMIT: {head}\\n"
        "OPERATOR_VERDICT: REVISE\\n"
        f"REVIEWED_COMMIT: {'0' * 40}\\n"
        "PR_URL: https://example.invalid/pr/1"
    ),
    "cost_usd": 0.25,
}
print(json.dumps(payload))
""",
        )
        proc = self.run_adapter(
            BUILDER_ADAPTER,
            ["--cli", str(mock), "--output-format", "json"],
            env_overrides=self._builder_env(),
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        head = self.git("rev-parse", "HEAD")
        self.assertEqual(parse_builder_commit(proc.stdout), head)
        self.assertEqual(parse_paid_cost(proc.stdout), 0.25)
        self.assertIsNone(parse_operator_verdict(proc.stdout))
        self.assertIsNone(parse_reviewed_commit(proc.stdout))
        self.assertIn("| OPERATOR_VERDICT: REVISE", proc.stdout)
        self.assertIn(f"| BUILDER_COMMIT: {head}", proc.stdout)

    def test_builder_prompt_delivery_stdin(self) -> None:
        mock = self.write_mock_cli(
            "mock_builder_stdin.py",
            """import subprocess
import sys
from pathlib import Path

prompt = sys.stdin.read()
assert "Update README deterministically." in prompt, "prompt missing from stdin"
assert "pkt_adapter_test" in prompt, "packet_id missing from stdin"
assert all("Update README deterministically." not in arg for arg in sys.argv[1:])

Path("README.md").write_text("stdin built\\n", encoding="utf-8")
subprocess.run(["git", "add", "README.md"], check=True)
subprocess.run(
    ["git", "-c", "user.name=Builder", "-c", "user.email=builder@example.invalid",
     "commit", "-m", "stdin build"],
    check=True,
    stdout=subprocess.DEVNULL,
)
print("PAID_COST_USD: 0.05")
""",
        )
        proc = self.run_adapter(
            BUILDER_ADAPTER,
            ["--cli", str(mock), "--prompt-delivery", "stdin"],
            env_overrides=self._builder_env(),
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        head = self.git("rev-parse", "HEAD")
        self.assertNotEqual(head, self.base_sha)
        self.assertEqual(parse_builder_commit(proc.stdout), head)
        self.assertEqual(parse_paid_cost(proc.stdout), 0.05)

    def test_builder_auto_commit_mode_vs_unclean_worktree(self) -> None:
        mock = self.write_mock_cli(
            "mock_builder_dirty.py",
            """from pathlib import Path

Path("README.md").write_text("dirty change\\n", encoding="utf-8")
print("Edited without committing.")
""",
        )
        failed = self.run_adapter(
            BUILDER_ADAPTER,
            ["--cli", str(mock)],
            env_overrides=self._builder_env(),
        )
        self.assertNotEqual(failed.returncode, 0)
        self.assertIn("unclean worktree", failed.stderr)
        self.assertEqual(self.git("rev-parse", "HEAD"), self.base_sha)

        succeeded = self.run_adapter(
            BUILDER_ADAPTER,
            ["--cli", str(mock), "--auto-commit"],
            env_overrides=self._builder_env(),
        )
        self.assertEqual(succeeded.returncode, 0, succeeded.stderr)
        head = self.git("rev-parse", "HEAD")
        self.assertNotEqual(head, self.base_sha)
        self.assertEqual(self.git("status", "--porcelain"), "")
        self.assertEqual(parse_builder_commit(succeeded.stdout), head)

    def test_builder_fail_closed_when_head_does_not_advance(self) -> None:
        mock = self.write_mock_cli(
            "mock_builder_noop.py",
            """print("No changes made.")
""",
        )
        proc = self.run_adapter(
            BUILDER_ADAPTER,
            ["--cli", str(mock)],
            env_overrides=self._builder_env(),
        )
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("did not advance HEAD", proc.stderr)

    def test_builder_fail_closed_on_wrong_or_conflicting_commit(self) -> None:
        wrong_mock = self.write_mock_cli(
            "mock_builder_wrong_sha.py",
            """import subprocess
from pathlib import Path

Path("README.md").write_text("wrong sha\\n", encoding="utf-8")
subprocess.run(["git", "add", "README.md"], check=True)
subprocess.run(
    ["git", "-c", "user.name=Builder", "-c", "user.email=builder@example.invalid",
     "commit", "-m", "wrong sha"],
    check=True,
    stdout=subprocess.DEVNULL,
)
print("BUILDER_COMMIT: " + "0" * 40)
""",
        )
        wrong_proc = self.run_adapter(
            BUILDER_ADAPTER,
            ["--cli", str(wrong_mock)],
            env_overrides=self._builder_env(),
        )
        self.assertNotEqual(wrong_proc.returncode, 0)
        self.assertIn("does not match HEAD", wrong_proc.stderr)

        conflict_mock = self.write_mock_cli(
            "mock_builder_conflict_sha.py",
            """import subprocess
from pathlib import Path

Path("README.md").write_text("conflict sha\\n", encoding="utf-8")
subprocess.run(["git", "add", "README.md"], check=True)
subprocess.run(
    ["git", "-c", "user.name=Builder", "-c", "user.email=builder@example.invalid",
     "commit", "-m", "conflict sha"],
    check=True,
    stdout=subprocess.DEVNULL,
)
head = subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip()
print(f"BUILDER_COMMIT: {head}")
print("BUILDER_COMMIT: " + "a" * 40)
""",
        )
        conflict_proc = self.run_adapter(
            BUILDER_ADAPTER,
            ["--cli", str(conflict_mock)],
            env_overrides=self._builder_env(),
        )
        self.assertNotEqual(conflict_proc.returncode, 0)
        self.assertIn("BUILDER_COMMIT", conflict_proc.stderr)

    def test_builder_fail_closed_on_invalid_paid_cost(self) -> None:
        for idx, cost_line in enumerate(
            ("PAID_COST_USD: -0.50", "PAID_COST_USD: NaN", "PAID_COST_USD: invalid")
        ):
            mock = self.write_mock_cli(
                f"mock_builder_bad_cost_{idx}.py",
                f"""import subprocess
from pathlib import Path

Path("README.md").write_text("cost {idx}\\n", encoding="utf-8")
subprocess.run(["git", "add", "README.md"], check=True)
subprocess.run(
    ["git", "-c", "user.name=Builder", "-c", "user.email=builder@example.invalid",
     "commit", "-m", "cost {idx}"],
    check=True,
    stdout=subprocess.DEVNULL,
)
print({cost_line!r})
""",
            )
            proc = self.run_adapter(
                BUILDER_ADAPTER,
                ["--cli", str(mock)],
                env_overrides=self._builder_env(),
            )
            self.assertNotEqual(proc.returncode, 0, f"expected failure for {cost_line}")

        nan_json_mock = self.write_mock_cli(
            "mock_builder_nan_json.py",
            """import subprocess
from pathlib import Path

Path("README.md").write_text("nan json\\n", encoding="utf-8")
subprocess.run(["git", "add", "README.md"], check=True)
subprocess.run(
    ["git", "-c", "user.name=Builder", "-c", "user.email=builder@example.invalid",
     "commit", "-m", "nan json"],
    check=True,
    stdout=subprocess.DEVNULL,
)
print('{"result": "ok", "cost_usd": NaN}')
""",
        )
        nan_json_proc = self.run_adapter(
            BUILDER_ADAPTER,
            ["--cli", str(nan_json_mock), "--output-format", "json"],
            env_overrides=self._builder_env(),
        )
        self.assertNotEqual(nan_json_proc.returncode, 0)
        self.assertIn("non-finite JSON constant", nan_json_proc.stderr)

    def test_builder_fail_closed_on_missing_or_malformed_prompt_file(self) -> None:
        mock = self.write_mock_cli("mock_builder_unused.py", "print('ok')\n")
        bad_json = self.mocks / "malformed.json"
        bad_json.write_text("{not valid json", encoding="utf-8")
        no_packet = self.mocks / "no_packet.json"
        no_packet.write_text("{}", encoding="utf-8")

        cases = [
            {"SY_PROMPT_FILE": None},
            {"SY_PROMPT_FILE": str(self.mocks / "does_not_exist.json")},
            {"SY_PROMPT_FILE": str(bad_json)},
            {"SY_PROMPT_FILE": str(no_packet)},
        ]
        for override in cases:
            proc = self.run_adapter(
                BUILDER_ADAPTER,
                ["--cli", str(mock)],
                env_overrides=self._builder_env(**override),
            )
            self.assertNotEqual(proc.returncode, 0, f"expected failure for {override}")

    def test_builder_fail_closed_on_missing_cli_executable(self) -> None:
        proc = self.run_adapter(
            BUILDER_ADAPTER,
            ["--cli", str(self.mocks / "nonexistent_cli")],
            env_overrides=self._builder_env(),
        )
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("not found", proc.stderr)

    def test_builder_json_commit_empty_boolean_and_conflict_fail_closed(self) -> None:
        cases = (
            ("empty_commit", '{"builder_commit": "", "commit_sha": head}'),
            ("bool_commit", '{"builder_commit": False}'),
            ("conflicting_commits", '{"builder_commit": head, "commit_sha": "0" * 40}'),
        )
        for idx, (label, expr) in enumerate(cases):
            with self.subTest(case=label):
                mock = self.write_mock_cli(
                    f"mock_builder_json_commit_{label}.py",
                    f"""import json
import subprocess
from pathlib import Path

Path("README.md").write_text("case-{idx}\\n", encoding="utf-8")
subprocess.run(["git", "add", "README.md"], check=True)
subprocess.run(
    ["git", "-c", "user.name=Builder", "-c", "user.email=builder@example.invalid",
     "commit", "-m", "case {idx}"],
    check=True,
    stdout=subprocess.DEVNULL,
)
head = subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip()
print(json.dumps({expr}))
""",
                )
                proc = self.run_adapter(
                    BUILDER_ADAPTER,
                    ["--cli", str(mock), "--output-format", "json"],
                    env_overrides=self._builder_env(),
                )
                self.assertNotEqual(proc.returncode, 0, f"expected failure for {label}")

    def test_builder_arg_prompt_byte_limit_fails_closed(self) -> None:
        huge_prompt = self.write_prompt_file(
            "huge_prompt.json",
            feedback="F" * (125 * 1024),
        )
        mock = self.write_mock_cli(
            "mock_builder_huge.py",
            """import subprocess
import sys
from pathlib import Path

prompt = sys.stdin.read()
assert len(prompt) > 120 * 1024
Path("README.md").write_text("huge stdin\\n", encoding="utf-8")
subprocess.run(["git", "add", "README.md"], check=True)
subprocess.run(
    ["git", "-c", "user.name=Builder", "-c", "user.email=builder@example.invalid",
     "commit", "-m", "huge stdin"],
    check=True,
    stdout=subprocess.DEVNULL,
)
print("PAID_COST_USD: 0.00")
""",
        )
        blocked = self.run_adapter(
            BUILDER_ADAPTER,
            ["--cli", str(mock)],
            env_overrides=self._builder_env(SY_PROMPT_FILE=str(huge_prompt)),
        )
        self.assertNotEqual(blocked.returncode, 0)
        self.assertIn("argv byte limit", blocked.stderr)

        ok = self.run_adapter(
            BUILDER_ADAPTER,
            ["--cli", str(mock), "--prompt-delivery", "stdin"],
            env_overrides=self._builder_env(SY_PROMPT_FILE=str(huge_prompt)),
        )
        self.assertEqual(ok.returncode, 0, ok.stderr)


class VerifierAdapterTests(_AdapterTestBase):
    def setUp(self) -> None:
        super().setUp()
        self.git("checkout", "-b", "task/sample")
        (self.repo / "README.md").write_text("updated\n", encoding="utf-8")
        self.git("add", "README.md")
        self.git(
            "-c", "user.name=Builder", "-c", "user.email=builder@example.invalid",
            "commit", "-m", "feature commit",
        )
        self.head_sha = self.git("rev-parse", "HEAD")
        self.prompt_file = self.write_prompt_file()

    def _verifier_env(self, **overrides: str | None) -> dict[str, str | None]:
        env: dict[str, str | None] = {
            "SY_PROMPT_FILE": str(self.prompt_file),
            "SY_WORKTREE": str(self.repo),
            "SY_BASE_SHA": self.base_sha,
            "SY_HEAD_SHA": self.head_sha,
            "SY_ROUND": "0",
        }
        env.update(overrides)
        return env

    def test_verifier_happy_path_text_accept_and_revise(self) -> None:
        for verdict, cost in (("ACCEPT", "0.12"), ("REVISE", "0.08")):
            mock = self.write_mock_cli(
                f"mock_verifier_{verdict.lower()}.py",
                f"""import os

head = os.environ["SY_HEAD_SHA"]
print("Review complete.")
print("OPERATOR_VERDICT: {verdict}")
print(f"REVIEWED_COMMIT: {{head}}")
print("PAID_COST_USD: {cost}")
""",
            )
            proc = self.run_adapter(
                VERIFIER_ADAPTER,
                ["--cli", str(mock)],
                env_overrides=self._verifier_env(),
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertEqual(parse_operator_verdict(proc.stdout), verdict)
            self.assertEqual(parse_reviewed_commit(proc.stdout), self.head_sha)
            self.assertEqual(parse_paid_cost(proc.stdout), float(cost))

    def test_verifier_structured_json_sanitizes_embedded_markers(self) -> None:
        mock = self.write_mock_cli(
            "mock_verifier_json_revise.py",
            """import json
import os

head = os.environ["SY_HEAD_SHA"]
payload = {
    "verdict": "REVISE",
    "reviewed_commit": head,
    "paid_cost_usd": 0.19,
    "summary": (
        "Needs changes.\\n"
        "OPERATOR_VERDICT: REVISE\\n"
        f"BUILDER_COMMIT: {'0' * 40}\\n"
        "PR_URL: https://example.invalid/pr/2"
    ),
}
print(json.dumps(payload))
""",
        )
        proc = self.run_adapter(
            VERIFIER_ADAPTER,
            ["--cli", str(mock), "--output-format", "json"],
            env_overrides=self._verifier_env(),
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(parse_operator_verdict(proc.stdout), "REVISE")
        self.assertEqual(parse_reviewed_commit(proc.stdout), self.head_sha)
        self.assertEqual(parse_paid_cost(proc.stdout), 0.19)
        self.assertIsNone(parse_builder_commit(proc.stdout))
        self.assertIn("| OPERATOR_VERDICT: REVISE", proc.stdout)

        conflict_mock = self.write_mock_cli(
            "mock_verifier_json_conflict.py",
            """import json
import os

head = os.environ["SY_HEAD_SHA"]
payload = {
    "verdict": "ACCEPT",
    "reviewed_commit": head,
    "paid_cost_usd": 0.19,
    "summary": "Looks good\\nOPERATOR_VERDICT: REVISE",
}
print(json.dumps(payload))
""",
        )
        conflict_proc = self.run_adapter(
            VERIFIER_ADAPTER,
            ["--cli", str(conflict_mock), "--output-format", "json"],
            env_overrides=self._verifier_env(),
        )
        self.assertNotEqual(conflict_proc.returncode, 0)
        self.assertIn("conflicts", conflict_proc.stderr)

    def test_verifier_prompt_delivery_stdin_and_max_diff_bytes_truncation(self) -> None:
        (self.repo / "README.md").write_text("x" * 400 + "\n", encoding="utf-8")
        self.git("add", "README.md")
        self.git(
            "-c", "user.name=Builder", "-c", "user.email=builder@example.invalid",
            "commit", "-m", "large diff",
        )
        head_sha = self.git("rev-parse", "HEAD")

        mock = self.write_mock_cli(
            "mock_verifier_stdin.py",
            """import os
import sys

prompt = sys.stdin.read()
assert "[diff truncated to 100 bytes]" in prompt, "expected truncated diff marker"
assert all("[diff truncated to 100 bytes]" not in arg for arg in sys.argv[1:])

head = os.environ["SY_HEAD_SHA"]
print("OPERATOR_VERDICT: ACCEPT")
print(f"REVIEWED_COMMIT: {head}")
print("PAID_COST_USD: 0.05")
""",
        )
        proc = self.run_adapter(
            VERIFIER_ADAPTER,
            ["--cli", str(mock), "--prompt-delivery", "stdin", "--max-diff-bytes", "100"],
            env_overrides=self._verifier_env(SY_HEAD_SHA=head_sha),
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(parse_operator_verdict(proc.stdout), "ACCEPT")
        self.assertEqual(parse_reviewed_commit(proc.stdout), head_sha)
        self.assertEqual(parse_paid_cost(proc.stdout), 0.05)

    def test_verifier_fail_closed_on_worktree_mutation(self) -> None:
        tracked_mutator = self.write_mock_cli(
            "mock_verifier_mutate_tracked.py",
            """import os
from pathlib import Path

Path("README.md").write_text("tampered\\n", encoding="utf-8")
head = os.environ["SY_HEAD_SHA"]
print("OPERATOR_VERDICT: ACCEPT")
print(f"REVIEWED_COMMIT: {head}")
print("PAID_COST_USD: 0.00")
""",
        )
        tracked_proc = self.run_adapter(
            VERIFIER_ADAPTER,
            ["--cli", str(tracked_mutator)],
            env_overrides=self._verifier_env(),
        )
        self.assertNotEqual(tracked_proc.returncode, 0)
        self.assertIn("verifier mutated worktree", tracked_proc.stderr)
        self.git("checkout", "--", "README.md")

        untracked_mutator = self.write_mock_cli(
            "mock_verifier_create_untracked.py",
            """import os
from pathlib import Path

Path("sneaky.txt").write_text("untracked\\n", encoding="utf-8")
head = os.environ["SY_HEAD_SHA"]
print("OPERATOR_VERDICT: ACCEPT")
print(f"REVIEWED_COMMIT: {head}")
print("PAID_COST_USD: 0.00")
""",
        )
        untracked_proc = self.run_adapter(
            VERIFIER_ADAPTER,
            ["--cli", str(untracked_mutator)],
            env_overrides=self._verifier_env(),
        )
        self.assertNotEqual(untracked_proc.returncode, 0)
        self.assertIn("verifier mutated worktree", untracked_proc.stderr)

    def test_verifier_fail_closed_on_invalid_or_missing_verdict(self) -> None:
        cases = [
            (
                "missing_verdict",
                'print(f"REVIEWED_COMMIT: {head}")\nprint("PAID_COST_USD: 0.00")\n',
            ),
            (
                "invalid_verdict",
                'print("OPERATOR_VERDICT: APPROVE")\nprint(f"REVIEWED_COMMIT: {head}")\n',
            ),
            (
                "conflicting_verdict",
                'print("OPERATOR_VERDICT: ACCEPT")\nprint("OPERATOR_VERDICT: REVISE")\nprint(f"REVIEWED_COMMIT: {head}")\n',
            ),
        ]
        for label, extra in cases:
            mock = self.write_mock_cli(
                f"mock_verifier_{label}.py",
                f"import os\nhead = os.environ['SY_HEAD_SHA']\n{extra}",
            )
            proc = self.run_adapter(
                VERIFIER_ADAPTER,
                ["--cli", str(mock)],
                env_overrides=self._verifier_env(),
            )
            self.assertNotEqual(proc.returncode, 0, f"expected failure for {label}")

    def test_verifier_fail_closed_on_invalid_or_stale_reviewed_commit(self) -> None:
        cases = [
            ("missing_commit", 'print("OPERATOR_VERDICT: ACCEPT")\n'),
            (
                "short_commit",
                'print("OPERATOR_VERDICT: ACCEPT")\nprint(f"REVIEWED_COMMIT: {head[:12]}")\n',
            ),
            (
                "stale_commit",
                f'print("OPERATOR_VERDICT: ACCEPT")\nprint("REVIEWED_COMMIT: {self.base_sha}")\n',
            ),
        ]
        for label, extra in cases:
            mock = self.write_mock_cli(
                f"mock_verifier_{label}.py",
                f"import os\nhead = os.environ['SY_HEAD_SHA']\n{extra}",
            )
            proc = self.run_adapter(
                VERIFIER_ADAPTER,
                ["--cli", str(mock)],
                env_overrides=self._verifier_env(),
            )
            self.assertNotEqual(proc.returncode, 0, f"expected failure for {label}")

    def test_verifier_fail_closed_on_invalid_paid_cost(self) -> None:
        text_cases = ("-0.01", "NaN")
        for idx, value in enumerate(text_cases):
            mock = self.write_mock_cli(
                f"mock_verifier_bad_cost_{idx}.py",
                f"""import os

head = os.environ["SY_HEAD_SHA"]
print("OPERATOR_VERDICT: ACCEPT")
print(f"REVIEWED_COMMIT: {{head}}")
print("PAID_COST_USD: {value}")
""",
            )
            proc = self.run_adapter(
                VERIFIER_ADAPTER,
                ["--cli", str(mock)],
                env_overrides=self._verifier_env(),
            )
            self.assertNotEqual(proc.returncode, 0, f"expected failure for {value}")

        bool_mock = self.write_mock_cli(
            "mock_verifier_bool_cost.py",
            """import json
import os

head = os.environ["SY_HEAD_SHA"]
print(json.dumps({
    "verdict": "ACCEPT",
    "reviewed_commit": head,
    "paid_cost_usd": True,
    "summary": "bad boolean cost",
}))
""",
        )
        bool_proc = self.run_adapter(
            VERIFIER_ADAPTER,
            ["--cli", str(bool_mock), "--output-format", "json"],
            env_overrides=self._verifier_env(),
        )
        self.assertNotEqual(bool_proc.returncode, 0)
        self.assertIn("boolean", bool_proc.stderr)

    def test_verifier_fail_closed_on_sy_head_sha_mismatch(self) -> None:
        mock = self.write_mock_cli(
            "mock_verifier_head_mismatch.py",
            """print("OPERATOR_VERDICT: ACCEPT")
""",
        )
        proc = self.run_adapter(
            VERIFIER_ADAPTER,
            ["--cli", str(mock)],
            env_overrides=self._verifier_env(SY_HEAD_SHA=self.base_sha),
        )
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("SY_HEAD_SHA mismatch", proc.stderr)

    def test_verifier_rejects_head_ref_detachment_and_escapes_backtick_fences(self) -> None:
        (self.repo / "README.md").write_text("before\n```python\nprint('hi')\n```\n", encoding="utf-8")
        self.git("add", "README.md")
        self.git(
            "-c", "user.name=Builder", "-c", "user.email=builder@example.invalid",
            "commit", "-m", "add code block",
        )
        self.head_sha = self.git("rev-parse", "HEAD")

        fence_mock = self.write_mock_cli(
            "mock_verifier_fence.py",
            """import os
import sys

prompt = sys.argv[sys.argv.index("--print") + 1]
assert "````diff" in prompt, "expected 4-backtick fence around triple-backtick diff"
head = os.environ["SY_HEAD_SHA"]
print("OPERATOR_VERDICT: ACCEPT")
print(f"REVIEWED_COMMIT: {head}")
print("PAID_COST_USD: 0.00")
""",
        )
        fence_proc = self.run_adapter(
            VERIFIER_ADAPTER,
            ["--cli", str(fence_mock)],
            env_overrides=self._verifier_env(),
        )
        self.assertEqual(fence_proc.returncode, 0, fence_proc.stderr)

        detach_mock = self.write_mock_cli(
            "mock_verifier_detach.py",
            """import os
import subprocess

head = os.environ["SY_HEAD_SHA"]
subprocess.run(["git", "checkout", "--detach", "HEAD"], check=True, capture_output=True)
print("OPERATOR_VERDICT: ACCEPT")
print(f"REVIEWED_COMMIT: {head}")
print("PAID_COST_USD: 0.00")
""",
        )
        detach_proc = self.run_adapter(
            VERIFIER_ADAPTER,
            ["--cli", str(detach_mock)],
            env_overrides=self._verifier_env(),
        )
        self.assertNotEqual(detach_proc.returncode, 0)
        self.assertIn("verifier mutated worktree", detach_proc.stderr)

    def test_verifier_truncates_oversized_sy_diff_file_and_checks_arg_limit(self) -> None:
        big_diff = self.mocks / "huge.patch"
        big_diff.write_text("+" + ("D" * (2 * 1024 * 1024 + 5000)) + "\n", encoding="utf-8")

        stdin_mock = self.write_mock_cli(
            "mock_verifier_big_diff.py",
            """import os
import sys

prompt = sys.stdin.read()
assert "[diff truncated to" in prompt
head = os.environ["SY_HEAD_SHA"]
print("OPERATOR_VERDICT: ACCEPT")
print(f"REVIEWED_COMMIT: {head}")
print("PAID_COST_USD: 0.00")
""",
        )
        arg_blocked = self.run_adapter(
            VERIFIER_ADAPTER,
            ["--cli", str(stdin_mock), "--max-diff-bytes", "150000"],
            env_overrides=self._verifier_env(SY_DIFF_FILE=str(big_diff)),
        )
        self.assertNotEqual(arg_blocked.returncode, 0)
        self.assertIn("argv byte limit", arg_blocked.stderr)

        stdin_ok = self.run_adapter(
            VERIFIER_ADAPTER,
            ["--cli", str(stdin_mock), "--prompt-delivery", "stdin", "--max-diff-bytes", "150000"],
            env_overrides=self._verifier_env(SY_DIFF_FILE=str(big_diff)),
        )
        self.assertEqual(stdin_ok.returncode, 0, stdin_ok.stderr)

        arg_default_ok = self.write_mock_cli(
            "mock_verifier_default_arg.py",
            """import os
import sys

prompt = sys.argv[sys.argv.index("--print") + 1]
assert "[diff truncated to 98304 bytes]" in prompt
head = os.environ["SY_HEAD_SHA"]
print("OPERATOR_VERDICT: ACCEPT")
print(f"REVIEWED_COMMIT: {head}")
print("PAID_COST_USD: 0.00")
""",
        )
        default_proc = self.run_adapter(
            VERIFIER_ADAPTER,
            ["--cli", str(arg_default_ok)],
            env_overrides=self._verifier_env(SY_DIFF_FILE=str(big_diff)),
        )
        self.assertEqual(default_proc.returncode, 0, default_proc.stderr)


class ExampleAdapterSlingE2ETests(_AdapterTestBase):
    def test_sy_sling_e2e_revise_then_accept_with_example_adapters(self) -> None:
        mock_builder = self.write_mock_cli(
            "e2e_builder_cli.py",
            """import os
import subprocess
from pathlib import Path

round_number = os.environ.get("SY_ROUND", "0")
Path("README.md").write_text(f"round-{round_number}\\n", encoding="utf-8")
subprocess.run(["git", "add", "README.md"], check=True)
subprocess.run(
    ["git", "-c", "user.name=Builder", "-c", "user.email=builder@example.invalid",
     "commit", "-m", f"build round {round_number}"],
    check=True,
    stdout=subprocess.DEVNULL,
)
print("PAID_COST_USD: 0.00")
""",
        )
        mock_verifier = self.write_mock_cli(
            "e2e_verifier_cli.py",
            """import os

round_number = os.environ.get("SY_ROUND", "0")
head = os.environ["SY_HEAD_SHA"]
if round_number == "0":
    print("Round 0 requires revision.")
    print("OPERATOR_VERDICT: REVISE")
    print(f"REVIEWED_COMMIT: {head}")
    print("PAID_COST_USD: 0.00")
else:
    print("Round 1 looks good.")
    print("OPERATOR_VERDICT: ACCEPT")
    print(f"REVIEWED_COMMIT: {head}")
    print("PAID_COST_USD: 0.42")
""",
        )

        builder_cmd = json.dumps(
            [sys.executable, str(BUILDER_ADAPTER), "--cli", str(mock_builder)]
        )
        verifier_cmd = json.dumps(
            [sys.executable, str(VERIFIER_ADAPTER), "--cli", str(mock_verifier)]
        )
        (self.repo / "shipyard.toml").write_text(
            f"""[yard]
name = "adapter-e2e"
base_branch = "main"
[gates]
max_wip = 2
max_revise = 2
wip_check_command = []
enforce_zone_scope = false
zone_paths = []
[adapters.builder]
command = {builder_cmd}
family = "family-a"
[adapters.verifier]
command = {verifier_cmd}
family = "family-b"
[dock]
pr_command = []
merge_command = []
""",
            encoding="utf-8",
        )
        packet_path = self.repo / "packet.toml"
        packet_path.write_text(
            """packet_id = "pkt_example_e2e"
task_id = "tsk_example01"
objective = "Verify example agy adapters end-to-end through sy sling."
branch = "task/example-e2e"
base_branch = "main"
target_files = ["README.md"]
pre_outfit = ["true"]
""",
            encoding="utf-8",
        )

        env = os.environ.copy()
        env["PYTHONPATH"] = str(ROOT)
        result = subprocess.run(
            [
                sys.executable,
                "-m",
                "shipyard.cli",
                "sling",
                "--packet",
                str(packet_path),
                "--dock",
                "local",
                "--json",
            ],
            cwd=self.repo,
            env=env,
            capture_output=True,
            text=True,
        )
        self.assertEqual(result.returncode, 0, result.stderr)

        receipt = json.loads(result.stdout)
        self.assertEqual(receipt["status"], "accepted")
        self.assertEqual(receipt["gates"]["producer_family"], "family-a")
        self.assertEqual(receipt["gates"]["verifier_family"], "family-b")
        self.assertEqual(receipt["formula"]["run_telemetry"]["paid_cost_usd"], 0.42)

        for kind in ("formula", "gates"):
            self.assertEqual(run_conformance.validate_document(kind, receipt[kind]), [])
        self.assertEqual(
            run_conformance.validate_document("memory", receipt["memory_record"]), []
        )
        projection = json.loads(
            (self.repo / ".shipyard/projections/latest.json").read_text(encoding="utf-8")
        )
        self.assertEqual(run_conformance.validate_document("projection", projection), [])
        self.assertEqual(self.git("show", "task/example-e2e:README.md"), "round-1")


if __name__ == "__main__":
    unittest.main()
