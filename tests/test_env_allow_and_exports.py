import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from shipyard.config import load_config, validate_config, DEFAULT_CONFIG
from shipyard.projection import radar_records, validate_radar, wake_course, wake_course_document
import copy

REC = {"signal_id": "s1", "source_kind": "advisory", "observed_at": "2026-01-02T03:04:05Z", "score": 0.5, "multiplier": 1.0, "severity": "notice", "summary": "x", "target_node_id": "n1", "suggested_formula": "order_pr", "untrusted_data": True}


class EnvAllowConfig(unittest.TestCase):
    def test_default_and_valid(self):
        cfg = validate_config(copy.deepcopy(DEFAULT_CONFIG))
        self.assertEqual(cfg["adapters"]["builder"]["env_allow"], [])
        cfg["adapters"]["builder"]["env_allow"] = ["OPENAI_API_KEY"]
        self.assertEqual(validate_config(cfg)["adapters"]["builder"]["env_allow"], ["OPENAI_API_KEY"])

    def test_rejects_bad(self):
        for bad in ("TOKEN", ["A=b"], [""], [1]):
            cfg = copy.deepcopy(DEFAULT_CONFIG)
            cfg["adapters"]["verifier"]["env_allow"] = bad
            with self.assertRaises(ValueError):
                validate_config(cfg)


class Exports(unittest.TestCase):
    def test_radar(self):
        bad = dict(REC, severity="nope")
        self.assertEqual(validate_radar(REC), [])
        self.assertTrue(validate_radar(bad))
        rows = [{"scope": "radar:n1", "content": REC}, {"scope": "radar:n1", "content": bad}, {"scope": "other", "content": REC}]
        self.assertEqual(radar_records(rows), [REC])

    def test_wake_course(self):
        runs = [{"run_id": "a", "task_id": "t", "branch": "b", "status": "accepted", "created_at": "1", "updated_at": "2"},
                {"run_id": "b", "task_id": "t", "branch": "b", "status": "running", "created_at": "3", "updated_at": "4"}]
        wc = wake_course(runs)
        self.assertEqual([r["run_id"] for r in wc["wake"]], ["a"])
        self.assertEqual([r["run_id"] for r in wc["course"]], ["b"])
        doc = wake_course_document("wake", runs, "2026-01-03T00:00:00Z")
        self.assertEqual((doc["schema_version"], [v["run_id"] for v in doc["voyages"]]), ("wake.v1", ["a"]))
        import conformance.run_conformance as rc
        self.assertEqual(rc.validate_document("wake", doc), [])
        self.assertEqual(rc.validate_document("course", wake_course_document("course", runs, "2026-01-03T00:00:00Z")), [])


if __name__ == "__main__":
    unittest.main()
