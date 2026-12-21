import json, math, sys, tempfile, unittest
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
        memory = self.example("memory"); memory["admission_control"]["admitted"] = "yes"; self.assertTrue(rc.validate_document("memory", memory))
        memory = self.example("memory"); memory["admission_control"]["score"] = True; self.assertTrue(rc.validate_document("memory", memory))
        memory = self.example("memory"); memory["admission_control"]["score"] = 1.1; self.assertTrue(rc.validate_document("memory", memory))
        memory = self.example("memory"); memory["admission_control"]["score"] = math.nan; self.assertTrue(rc.validate_document("memory", memory))
        memory = self.example("memory"); memory["surface"]["operations"] = ["forget"]; self.assertTrue(rc.validate_document("memory", memory))
        for value in ("NaN", "Infinity", "-Infinity"):
            with self.assertRaises(ValueError): json.loads(value, parse_constant=rc._reject_constant)

    def test_malformed_semantic_shapes_never_raise(self):
        cases = {
            "task-packet": {"classification": None},
            "formula": {"steps": {"bad": "shape"}},
            "memory": {"profile": []},
            "radar": {"score": None},
            "projection": {"schema_version": []},
            "gates": {"max_daily_cost_usd": True},
        }
        for kind, changes in cases.items():
            document = self.example(kind); document.update(changes)
            with self.subTest(kind=kind): self.assertTrue(rc.validate_document(kind, document))
        formula = self.example("formula")
        formula["steps"][0]["id"] = []
        self.assertTrue(rc.validate_document("formula", formula))
        formula = self.example("formula")
        formula["steps"][0]["depends_on"] = [{}]
        self.assertTrue(rc.validate_document("formula", formula))

    def test_gate_and_schema_boolean_boundaries(self):
        gates = self.example("gates"); gates["require_cross_family_verification"] = False; gates["producer_family"] = None; gates["verifier_family"] = None
        self.assertEqual(rc.validate_document("gates", gates), [])
        gates = self.example("gates"); gates["untrusted_input_airgap"] = False
        self.assertTrue(rc.validate_document("gates", gates))
        gates = self.example("gates"); gates["require_cross_family_verification"] = True; gates["producer_family"] = None
        self.assertTrue(rc.validate_document("gates", gates))
        gates = self.example("gates"); gates["require_cross_family_verification"] = True; gates["producer_family"] = " "; gates["verifier_family"] = "family"
        self.assertTrue(rc.validate_document("gates", gates))
        self.assertTrue(rc._schema_errors(True, {"const": 1}))
        self.assertTrue(rc._schema_errors(1, {"const": True}))
        self.assertTrue(rc.validate_document("unknown", {}))

    def test_strict_schema_and_toml_checks(self):
        self.assertEqual(rc.main(["--strict"]), 0)
        self.assertTrue(rc._validate_formula_toml(ROOT / "examples" / "formulas" / "feature-pr.toml") == [])

    def test_compatibility_tags_schema_conformance(self):
        for kind in ("formula", "pack"):
            doc = self.example(kind)
            doc["compatibility_tags"] = ["provider:hetzner", "runtime:container"]
            self.assertEqual(rc.validate_document(kind, doc), [])
            doc["compatibility_tags"] = []
            self.assertEqual(rc.validate_document(kind, doc), [])
            doc["compatibility_tags"] = ["provider:not-a-provider"]
            self.assertTrue(rc.validate_document(kind, doc))
            doc["compatibility_tags"] = ["provider:aws", "provider:gcp"]
            self.assertTrue(rc.validate_document(kind, doc))
            doc["compatibility_tags"] = ["runtime:container", "runtime:vm"]
            self.assertTrue(rc.validate_document(kind, doc))
            doc["compatibility_tags"] = ["provider:aws", "provider:aws"]
            self.assertTrue(rc.validate_document(kind, doc))
            # Provider-bound runtime constraints enforced by schema
            for valid_pair in (
                ["provider:cloudflare", "runtime:workers"],
                ["provider:aws", "runtime:lambda"],
                ["provider:gcp", "runtime:cloud-run"],
                ["runtime:workers"],
            ):
                doc["compatibility_tags"] = valid_pair
                self.assertEqual(rc.validate_document(kind, doc), [], msg=f"{kind} rejected valid {valid_pair}")
            for invalid_pair in (
                ["provider:aws", "runtime:workers"],
                ["provider:cloudflare", "runtime:lambda"],
                ["provider:hetzner", "runtime:cloud-run"],
            ):
                doc["compatibility_tags"] = invalid_pair
                self.assertTrue(rc.validate_document(kind, doc), msg=f"{kind} accepted invalid {invalid_pair}")
        # JSON Schema uniqueItems numeric equality: 1 == 1.0, True != 1
        self.assertTrue(rc._schema_errors([1, 1.0], {"type": "array", "uniqueItems": True}))
        self.assertEqual(rc._schema_errors([True, 1], {"type": "array", "uniqueItems": True}), [])
        # Direct unit tests for contains (empty array), if/then/else, not, and allOf
        self.assertTrue(rc._schema_errors([], {"type": "array", "contains": {"const": "a"}}))
        self.assertEqual(rc._schema_errors([], {"type": "array", "contains": {"const": "a"}, "minContains": 0}), [])
        self.assertEqual(rc._schema_errors("x", {"if": {"const": "x"}}), [])
        self.assertTrue(rc._schema_errors("y", {"if": {"const": "x"}, "else": {"const": "z"}}))
        self.assertEqual(rc._schema_errors("z", {"if": {"const": "x"}, "else": {"const": "z"}}), [])
        self.assertTrue(rc._schema_errors("a", {"not": {"const": "a"}}))
        self.assertEqual(rc._schema_errors("b", {"not": {"const": "a"}}), [])

    def test_hygiene_fail_closed_and_extra_literals(self):
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder)
            extra = base / "extra.txt"; extra.write_text("synthetic-ban\n# ignored\n")
            target = base / "target.txt"; target.write_text("SYNTHETIC-BAN")
            self.assertTrue(hygiene.check_file(target, hygiene._load_extra(extra)))
            missing = base / "missing.txt"
            with self.assertRaises(OSError): hygiene._load_extra(missing)
            link = base / "link.txt"
            try: link.symlink_to(target)
            except (OSError, NotImplementedError): link = None
            if link: self.assertTrue(hygiene.check_file(link))

    def test_safe_reader_rejects_symlink_and_oversize(self):
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder); regular = base / "regular.json"; regular.write_text("{}")
            link = base / "link.json"
            try: link.symlink_to(regular)
            except (OSError, NotImplementedError): link = None
            if link: 
                with self.assertRaises(OSError): rc.read_json(link)
            nonfinite = base / "nonfinite.json"; nonfinite.write_text('{"value": NaN}')
            with self.assertRaises(ValueError): rc.read_json(nonfinite)
            infinity = base / "infinity.json"; infinity.write_text('{"value": Infinity}')
            with self.assertRaises(ValueError): rc.read_json(infinity)
            huge = base / "huge.json"; huge.write_bytes(b"{" + b" " * (rc.MAX_BYTES + 1))
            with self.assertRaises(ValueError): rc.read_json(huge)

            toml = base / "formula.toml"; toml.write_text('formula_id = "test"\nversion = "1"\n\n[[steps]]\nid = "capture"\nrole = "sense"\ndepends_on = []\ngate = "receipt"\n')
            toml_link = base / "formula-link.toml"
            try: toml_link.symlink_to(toml)
            except (OSError, NotImplementedError): toml_link = None
            if toml_link:
                self.assertEqual(rc._validate_formula_toml(toml), [])
                with self.assertRaises(OSError): rc._read_bytes(toml_link)
                self.assertTrue(any("formula TOML unreadable" in error for error in rc._validate_formula_toml(toml_link)))

    def test_hygiene_dynamic_fixtures(self):
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder); bad = base / "bad.txt"
            path_word = "/" + "home" + "/" + "synthetic-user" + "/data"
            secret_word = "api" + "_" + "key"
            bad.write_text(secret_word + "=" + "X" * 20 + "\n" + path_word)
            self.assertTrue(hygiene.check_file(bad))
            quoted = base / "quoted.json"
            quoted.write_text('{' + '"' + secret_word + '"' + ': ' + '"' + "V" * 20 + '"}')
            self.assertTrue(hygiene.check_file(quoted))

    def test_hygiene_skips_python_cache(self):
        self.assertFalse(any("__pycache__" in path.relative_to(hygiene.ROOT).parts for path in hygiene._repo_files()))

    def test_numeric_maximum_and_boolean_boundary(self):
        self.assertEqual(rc._schema_errors(1, {"maximum": 1}), [])
        self.assertEqual(rc._schema_errors(1.0, {"maximum": 1}), [])
        self.assertEqual(rc._schema_errors(2, {"maximum": 1}), ["document: above maximum"])
        self.assertEqual(rc._schema_errors(True, {"maximum": 1}), [])

    def test_hygiene_skips_virtualenv_and_pytest_cache(self):
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder)
            (base / ".venv").mkdir()
            (base / ".venv" / "secret.txt").write_text("api_key=" + "X" * 20)
            (base / ".pytest_cache").mkdir()
            (base / ".pytest_cache" / "secret.txt").write_text("api_key=" + "X" * 20)
            original_root = hygiene.ROOT
            hygiene.ROOT = base
            try:
                files = list(hygiene._repo_files())
            finally:
                hygiene.ROOT = original_root
            self.assertEqual(files, [])

    def test_dual_coordinate_datum_validation(self) -> None:
        node = self.example("node")
        self.assertEqual(rc.validate_document("node", node), [])
        bad_lat = self.example("node")
        bad_lat["datum"]["geo"]["lat"] = 91.0
        self.assertTrue(rc.validate_document("node", bad_lat))
        bad_lon = self.example("node")
        bad_lon["datum"]["geo"]["lon"] = -181.0
        self.assertTrue(rc.validate_document("node", bad_lon))
        bad_heading = self.example("node")
        bad_heading["datum"]["chart"]["heading"] = 361.0
        self.assertTrue(rc.validate_document("node", bad_heading))
        bad_ring = self.example("node")
        bad_ring["datum"]["chart"]["containment_ring"] = "open"
        self.assertTrue(rc.validate_document("node", bad_ring))

        proj = self.example("projection")
        self.assertEqual(rc.validate_document("projection", proj), [])
        bad_proj = self.example("projection")
        bad_proj["entities"][0]["datum"]["geo"]["region"] = ""
        self.assertTrue(rc.validate_document("projection", bad_proj))

    def test_comms_v1_validation_fail_closed(self) -> None:
        comms = self.example("comms")
        self.assertEqual(rc.validate_document("comms", comms), [])
        bad_channel = self.example("comms")
        bad_channel["channels"] = ["private-room"]
        self.assertTrue(rc.validate_document("comms", bad_channel))
        bad_event = self.example("comms")
        bad_event["events"][0]["event_type"] = "deploy_now"
        self.assertTrue(rc.validate_document("comms", bad_event))
        bad_gate = self.example("comms")
        bad_gate["events"][3]["decision"] = "maybe"
        self.assertTrue(rc.validate_document("comms", bad_gate))
        missing_gate_id = self.example("comms")
        missing_gate_id["events"][3]["gate_id"] = ""
        self.assertTrue(rc.validate_document("comms", missing_gate_id))

if __name__ == "__main__": unittest.main()
