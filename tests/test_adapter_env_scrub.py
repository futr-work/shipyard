import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from shipyard.adapters import run_adapter, scrubbed_env


class EnvScrubTests(unittest.TestCase):
    def test_tokens_dropped_and_allowlist_honored(self):
        src = {"PATH": "/bin", "GITHUB_TOKEN": "x", "AWS_SECRET_ACCESS_KEY": "y", "VAULT_TOKEN": "z", "MY_OK": "1"}
        self.assertEqual(scrubbed_env(src), {"PATH": "/bin"})
        self.assertEqual(scrubbed_env(src, allow=["MY_OK"]), {"PATH": "/bin", "MY_OK": "1"})

    def test_run_adapter_hides_ambient_token_but_sets_sy_vars(self):
        os.environ["GITHUB_TOKEN"] = "leak"
        try:
            with tempfile.TemporaryDirectory() as d:
                d = Path(d)
                (d / "p.txt").write_text("x")
                code = "import os;print(os.environ.get('GITHUB_TOKEN','none'), os.environ['SY_RUN_ID'])"
                r = run_adapter([sys.executable, "-c", code], prompt_file=d / "p.txt", worktree=d, run_id="r1", packet={}, round_number=0)
                self.assertEqual(r.stdout.split(), ["none", "r1"])
        finally:
            del os.environ["GITHUB_TOKEN"]


if __name__ == "__main__":
    unittest.main()
