"""Keep the package version, README badge, and CHANGELOG in sync (issue #46)."""

from __future__ import annotations

import re
import sys
import tomllib
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import shipyard


class VersionTests(unittest.TestCase):
    def test_version_is_consistent(self) -> None:
        version = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]["version"]
        self.assertRegex(version, r"^\d+\.\d+\.\d+$")
        self.assertEqual(shipyard.__version__, version)
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        self.assertIn(f"badge/version-v{version}-", readme)
        self.assertIn(f"futr-work/shipyard@v{version}", readme)
        changelog = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
        self.assertRegex(changelog, rf"(?m)^## \[{re.escape(version)}\]")


if __name__ == "__main__":
    unittest.main()
