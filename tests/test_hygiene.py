import tempfile
import unittest
from pathlib import Path

from conformance.check_hygiene import SECRET_PATTERNS, check_file

TOKEN_PREFIX_PATTERN = SECRET_PATTERNS[2].pattern


class HygieneBoundaryTests(unittest.TestCase):
    def _check_text(self, content: str, suffix: str = ".css") -> list[str]:
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / f"sample{suffix}"
            p.write_text(content, encoding="utf-8")
            return check_file(p)

    def test_ignores_mid_word_css_and_identifier_substrings(self):
        disk_hash = "disk-" + ("a1b2c3d4" * 8)
        css = (
            ".glass, .task-admin-dashboard-header, .kiosk-admin-settings-panel-view {\n"
            "  -webkit-mask-composite: xor;\n"
            "  mask-composite: exclude;\n"
            f"  /* task-description-long ask-for-confirmation-dialog-wrapper {disk_hash} */\n"
            "}\n"
        )
        self.assertEqual(self._check_text(css, ".css"), [])

    def test_css_files_are_still_scanned_for_delimited_sk_tokens(self):
        css = f"/* {'sk'}-{'abcd1234efgh'} */\n"
        self.assertIn(TOKEN_PREFIX_PATTERN, self._check_text(css, ".css"))

    def test_still_rejects_prefixed_tokens_after_delimiters_and_escapes(self):
        # Construct test strings dynamically so this test file itself stays hygiene-clean.
        samples = [
            f"Authorization: Bearer {'sk'}-{'abcd1234efgh'}\n",
            f"const k = \"{'sk_live'}_{'abcd1234efgh'}\";\n",
            f"GH={'ghp'}_{'abcd1234efgh'}\n",
            f"{'github_pat'}_{'abcd1234efgh'}\n",
            f"({'AIza'}{'SyD123456789'})\n",
            f"SLACK={'xoxb'}-{'1234567890ab'}\n",
            f"\"\\n{'ghp'}_{'abcd1234efgh'}\"\n",
            f"?q=x%3D{'AIza'}{'SyD123456789'}\n",
            f"TOKEN_{'xoxb'}-{'1234567890ab'}\n",
            f"\\u0022{'sk_live'}_{'abcd1234efgh'}\n",
            f"\\n{'sk'}-{'proj'}-{'a1b2c3d4e5f6g7h8i9j0'}\n",
            f"%3D{'sk'}-{'ant'}-{'api03-a1b2c3d4e5f6g7h8'}\n",
            f"\\u0022{'sk'}-{'A1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6'}\n",
            f"\\x22{'sk'}-{'svcacct'}-{'a1b2c3d4e5f6g7h8'}\n",
            f"TOKEN_{'sk'}-{'or-v1'}-{'0123456789abcdef0123456789abcdef'}\n",
        ]
        for idx, sample in enumerate(samples):
            with self.subTest(case=idx):
                hits = self._check_text(sample, ".txt")
                self.assertIn(TOKEN_PREFIX_PATTERN, hits)


if __name__ == "__main__":
    unittest.main()
