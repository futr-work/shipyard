import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from shipyard.projection import build_projection, validate_projection

RUNS = [
    {"run_id": "run-b", "task_id": "t2", "packet_path": "p", "branch": "b2", "status": "failed", "created_at": "2026-01-02T00:00:00Z", "updated_at": "2026-01-02T00:05:00Z", "receipt_json": None},
    {"run_id": "run-a", "task_id": "t1", "packet_path": "p", "branch": "b1", "status": "accepted", "created_at": "2026-01-01T00:00:00Z", "updated_at": "2026-01-01T00:05:00Z", "receipt_json": None},
]
NOW = "2026-01-03T00:00:00Z"
GOLDEN = ROOT / "tests" / "golden" / "projection.multi-run.json"


class ProjectionExportTests(unittest.TestCase):
    def test_golden(self):
        doc = build_projection(RUNS, NOW)
        self.assertEqual(json.loads(GOLDEN.read_text()), doc)

    def test_deterministic_and_valid(self):
        self.assertEqual(build_projection(RUNS, NOW), build_projection(list(reversed(RUNS)), NOW))
        self.assertEqual(validate_projection(build_projection([], NOW)), [])
        self.assertEqual(build_projection([], NOW)["coverage"]["status"], "partial")

    def test_validator_rejects(self):
        doc = build_projection(RUNS, NOW)
        doc["coverage"]["extra"] = 1
        self.assertTrue(validate_projection(doc))


if __name__ == "__main__":
    unittest.main()
