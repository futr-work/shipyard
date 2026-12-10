import json, os, stat, sys, tempfile, unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "conformance"))
import run_conformance as rc
import check_hygiene as hygiene

KINDS = rc.KINDS

class ConformanceTests(unittest.TestCase):
    def example(self, kind): return rc.read_json(ROOT / "examples" / (kind + ".json"))

    def test_all_examples(self):
        for kind in KINDS:
            with self.subTest(kind=kind): self.assertEqual(rc.validate_document(kind, self.example(kind)), [])

    def test_fail_closed_adversarial_cases(self):
        gates = self.example("gates"); gates["producer_family"] = "same"; gates["verifier_family"] = " SAME "; self.assertTrue(rc.validate_document("gates", gates))
        gates = self.example("gates"); gates["untrusted_input_airgap"] = False; self.assertTrue(rc.validate_document("gates", gates))
        formula = self.example("formula"); formula["steps"][0]["depends_on"] = ["heal"]; self.assertTrue(rc.validate_document("formula", formula))
        formula = self.example("formula"); formula["steps"][0]["depends_on"] = ["missing"]; self.assertTrue(rc.validate_document("formula", formula))
        formula = self.example("formula"); formula["run_telemetry"]["steps_completed"] = 4; self.assertTrue(rc.validate_document("formula", formula))
        formula = self.example("formula"); formula["run_telemetry"]["paid_cost_usd"] = True; self.assertTrue(rc.validate_document("formula", formula))
        radar = self.example("radar"); radar["score"] = True; self.assertTrue(rc.validate_document("radar", radar))
        task = self.example("task-packet"); task["task_id"] = "tsk_BAD"; self.assertTrue(rc.validate_document("task-packet", task))
        task["task_id"] = "tsk_valid123"; task["capture_sha256"] = "bad"; self.assertTrue(rc.validate_document("task-packet", task))
        memory = self.example("memory"); memory["idempotency_key"] = "  "; self.assertTrue(rc.validate_document("memory", memory))
        for value in ("NaN", "Infinity", "-Infinity"):
            with self.assertRaises(ValueError): json.loads(value, parse_constant=rc._reject_constant)

    def test_safe_reader_rejects_symlink_and_oversize(self):
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder); regular = base / "regular.json"; regular.write_text("{}")
            link = base / "link.json"
            try: link.symlink_to(regular)
            except (OSError, NotImplementedError): link = None
            if link: 
                with self.assertRaises(OSError): rc.read_json(link)
            huge = base / "huge.json"; huge.write_bytes(b"{" + b" " * (rc.MAX_BYTES + 1))
            with self.assertRaises(ValueError): rc.read_json(huge)

    def test_hygiene_dynamic_fixtures(self):
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder); bad = base / "bad.txt"
            path_word = "/" + "home" + "/" + "synthetic-user" + "/data"
            secret_word = "api" + "_" + "key"
            bad.write_text(secret_word + "=" + "X" * 20 + "\n" + path_word)
            self.assertTrue(hygiene.check_file(bad))

if __name__ == "__main__": unittest.main()
