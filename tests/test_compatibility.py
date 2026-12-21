import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path

from conformance import run_conformance
from shipyard.broker import commission_ship, compile_ship_to_pack
from shipyard.cli import main as sy_main
from shipyard.compatibility import PROVIDERS, RUNTIMES, check_compatibility, derive_tags, load_ship_tags, validate_tags

ROOT = Path(__file__).resolve().parents[1]

SAMPLE_SHIP_YAML = """schema: https://futr.work/shipbroker/spec/schemas/ship.v1.schema.json
hull:
  id: compat-demo
  version: 0.1.0
  node_kind: ship
  vessel_class: tugboat
  containment: standard
  limits:
    max_run_seconds: 60
    max_tokens_per_run: 5000
bridge:
  triggers:
    - type: on_demand
  approval_gates: []
engine_room:
  roles:
    - name: worker
      tier: fast
rudder:
  allow_paths: ["src/**"]
  deny_paths: []
rigging:
  secret_slots: []
cargo:
  inputs: []
  outputs: []
logbook:
  scope: compat-demo
  seed_charts: []
sea_trials:
  commands:
    - ["python3", "-c", "print('ok')"]
"""


class CompatibilityTests(unittest.TestCase):
    def test_validate_tags_rejects_malformed_duplicates_and_multiple_per_category(self):
        self.assertEqual(validate_tags([]), [])
        self.assertEqual(
            validate_tags(["runtime:container", "provider:hetzner"]),
            ["provider:hetzner", "runtime:container"],
        )
        for bad in (
            "provider:aws",
            [123],
            ["provider:nope"],
            ["provider:aws", "provider:aws"],
            ["provider:aws", "provider:gcp"],
            ["runtime:container", "runtime:vm"],
            ["provider:aws", "runtime:workers"],
            ["provider:cloudflare", "runtime:lambda"],
            ["provider:hetzner", "runtime:cloud-run"],
        ):
            with self.assertRaises(ValueError):
                validate_tags(bad)

    def test_derive_tags_cloudflare_container_and_ambiguous_nonfatal(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "wrangler.toml").write_text("name = 'worker'\n", encoding="utf-8")
            self.assertEqual(derive_tags({}, root), ["provider:cloudflare", "runtime:workers"])
            # Confirming an inferred tag preserves the companion tag
            self.assertEqual(
                derive_tags({}, root, explicit_tags=["provider:cloudflare"]),
                ["provider:cloudflare", "runtime:workers"],
            )
            # Overriding with a conflicting provider drops the incompatible inferred runtime
            self.assertEqual(derive_tags({}, root, explicit_tags=["provider:aws"]), ["provider:aws"])
            # Portable runtime override merges cleanly
            self.assertEqual(
                derive_tags({}, root, explicit_tags=["runtime:container"]),
                ["provider:cloudflare", "runtime:container"],
            )

            # Both markers present -> non-fatal [] unless disambiguated via explicit_tags
            (root / "Dockerfile").write_text("FROM python:3.12\n", encoding="utf-8")
            self.assertEqual(derive_tags({}, root), [])
            self.assertEqual(
                derive_tags({}, root, explicit_tags=["provider:hetzner", "runtime:container"]),
                ["provider:hetzner", "runtime:container"],
            )

            # Empty explicit_tags explicitly suppresses inference
            (root / "wrangler.toml").unlink()
            self.assertEqual(derive_tags({}, root), ["runtime:container"])
            self.assertEqual(derive_tags({}, root, explicit_tags=[]), [])
            self.assertEqual(
                derive_tags({}, root, explicit_tags=["provider:hetzner"]),
                ["provider:hetzner", "runtime:container"],
            )

            # Directories named Dockerfile are ignored (regular files only)
            (root / "Dockerfile").unlink()
            (root / "Dockerfile").mkdir()
            self.assertEqual(derive_tags({}, root), [])

            file_path = root / "not_a_dir.txt"
            file_path.write_text("hi", encoding="utf-8")
            with self.assertRaises(ValueError):
                derive_tags({}, file_path)

    def test_berth_descriptor_rejects_mixed_forms(self):
        with self.assertRaises(ValueError):
            check_compatibility(
                ["provider:aws", "runtime:lambda"],
                {"tags": ["provider:aws", "runtime:lambda"], "provider": "hetzner"},
            )
        with self.assertRaises(ValueError):
            check_compatibility(
                ["provider:aws", "runtime:lambda"],
                {"tags": ["provider:aws"], "compatibility_tags": ["runtime:lambda"]},
            )
        with self.assertRaises(ValueError):
            check_compatibility(
                ["provider:hetzner", "runtime:container"],
                {"provder": "hetzner", "runtime": "container"},
            )
        with self.assertRaises(ValueError):
            check_compatibility(
                ["provider:cloudflare", "runtime:workers"],
                {"provider": "aws", "runtime": "workers"},
            )
        # Null tags treated as absent
        self.assertEqual(
            check_compatibility(
                ["provider:hetzner", "runtime:container"],
                {"tags": None, "provider": "hetzner", "runtime": "container"},
            )["status"],
            "compatible",
        )

    def test_commission_and_compatibility_tag_flag_merge_consistently(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            pkg = root / "pkg"
            pkg.mkdir()
            (pkg / "ship.yaml").write_text(SAMPLE_SHIP_YAML, encoding="utf-8")
            (pkg / "Dockerfile").write_text("FROM python:3.12\n", encoding="utf-8")

            harbor = root / "harbor"
            res = commission_ship(pkg, dest=harbor, tags=["provider:hetzner"])
            self.assertEqual(res["compatibility_tags"], ["provider:hetzner", "runtime:container"])
            self.assertEqual(load_ship_tags(pkg, explicit_tags=["provider:hetzner"]), res["compatibility_tags"])
            self.assertEqual(load_ship_tags(harbor), res["compatibility_tags"])
            # Harbor and source package produce identical tags when overriding provider with --tag
            self.assertEqual(
                load_ship_tags(harbor, explicit_tags=["provider:aws"]),
                ["provider:aws", "runtime:container"],
            )
            self.assertEqual(
                load_ship_tags(pkg, explicit_tags=["provider:aws"]),
                ["provider:aws", "runtime:container"],
            )

    def test_vocabulary_matches_schemas_and_examples(self):
        data = json.loads((ROOT / "examples" / "compatibility-tags.json").read_text(encoding="utf-8"))
        self.assertEqual(data["vocabulary"]["providers"], [f"provider:{p}" for p in PROVIDERS])
        self.assertEqual(data["vocabulary"]["runtimes"], [f"runtime:{r}" for r in RUNTIMES])
        expected_pattern = f"^(provider:({'|'.join(PROVIDERS)})|runtime:({'|'.join(RUNTIMES)}))$"
        for name in ("formula.v1.schema.json", "pack.v1.schema.json"):
            schema = json.loads((ROOT / "spec" / "schemas" / name).read_text(encoding="utf-8"))
            self.assertEqual(schema["properties"]["compatibility_tags"]["items"]["pattern"], expected_pattern)

    def test_null_compatibility_tags_treated_as_absent_in_compile(self):
        ship = {
            "schema": "https://futr.work/shipbroker/spec/schemas/ship.v1.schema.json",
            "hull": {
                "id": "null-tag-ship",
                "version": "1.0.0",
                "node_kind": "ship",
                "vessel_class": "tugboat",
                "containment": "standard",
                "limits": {"max_run_seconds": 60, "max_tokens_per_run": 1000},
            },
            "bridge": {},
            "engine_room": {},
            "rudder": {},
            "rigging": {"secret_slots": []},
            "cargo": {},
            "logbook": {},
            "sea_trials": {},
            "compatibility_tags": None,
        }
        pack = compile_ship_to_pack(ship)
        self.assertNotIn("compatibility_tags", pack)
        self.assertEqual(run_conformance.validate_document("pack", pack), [])

    def test_symmetric_four_state_truth_table(self):
        # Full match -> compatible
        res = check_compatibility(["provider:hetzner", "runtime:container"], {"provider": "hetzner", "runtime": "container"})
        self.assertEqual(res["status"], "compatible")
        self.assertIsNone(res["connector"])

        # Runtime match + provider mismatch (portable runtime) -> needs-connector
        res = check_compatibility(["provider:hetzner", "runtime:container"], {"provider": "aws", "runtime": "container"})
        self.assertEqual(res["status"], "needs-connector")
        self.assertEqual(res["connector"], "universal:provider:hetzner<->provider:aws")

        # Runtime mismatch -> incompatible (same or different provider)
        self.assertEqual(
            check_compatibility(["provider:aws", "runtime:container"], {"provider": "aws", "runtime": "vm"})["status"],
            "incompatible",
        )
        self.assertEqual(
            check_compatibility(["provider:cloudflare", "runtime:workers"], {"provider": "hetzner", "runtime": "container"})["status"],
            "incompatible",
        )

        # Partial / missing data -> unknown (symmetric; never false-negative incompatible)
        partial_cases = [
            (["runtime:container"], {"runtime": "container"}),
            (["provider:hetzner"], {"provider": "hetzner", "runtime": "container"}),
            (["provider:hetzner", "runtime:container"], {"provider": "hetzner"}),
            ([], {"provider": "hetzner", "runtime": "container"}),
            (["provider:hetzner"], {"provider": "aws", "runtime": "container"}),
            (["provider:hetzner", "runtime:container"], {"provider": "aws"}),
            (["runtime:container"], {"provider": "hetzner", "runtime": "container"}),
        ]
        for ship_tags, berth in partial_cases:
            out = check_compatibility(ship_tags, berth)
            self.assertEqual(out["status"], "unknown", msg=f"failed for ship={ship_tags}, berth={berth}")
            self.assertIsNone(out["connector"])

        # Berth tags-array form
        out = check_compatibility(
            ["provider:aws", "runtime:lambda"],
            {"tags": ["provider:aws", "runtime:lambda"]},
        )
        self.assertEqual(out["status"], "compatible")

    def test_examples_file_covers_all_providers(self):
        data = json.loads((ROOT / "examples" / "compatibility-tags.json").read_text(encoding="utf-8"))
        seen_providers = {item["provider"] for item in data["provider_examples"]}
        self.assertEqual(
            seen_providers,
            {"cloudflare", "hetzner", "aws", "gcp", "azure", "fly", "vercel", "local", "byob"},
        )
        for item in data["provider_examples"]:
            report = check_compatibility(item["compatibility_tags"], item["berth"])
            self.assertEqual(report["status"], item["expected_status"])

    def test_cli_compatibility_inline_file_and_commissioned_harbor(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            pkg = root / "pkg"
            pkg.mkdir()
            (pkg / "ship.yaml").write_text(SAMPLE_SHIP_YAML, encoding="utf-8")
            (pkg / "wrangler.toml").write_text("name = 'demo'\n", encoding="utf-8")

            harbor = root / "harbor"
            commission_ship(pkg, dest=harbor)

            # Mutate the commissioned Harbor directory by adding a Dockerfile AFTER commissioning:
            # load_ship_tags MUST read pack.v1.json, not re-derive from directory files.
            (harbor / "Dockerfile").write_text("FROM alpine\n", encoding="utf-8")
            self.assertEqual(load_ship_tags(harbor), ["provider:cloudflare", "runtime:workers"])

            # CLI with --berth-json against commissioned Harbor (portable container runtime)
            pkg2 = root / "pkg2"
            pkg2.mkdir()
            (pkg2 / "ship.yaml").write_text(SAMPLE_SHIP_YAML, encoding="utf-8")
            (pkg2 / "Dockerfile").write_text("FROM python:3.12\n", encoding="utf-8")
            harbor2 = root / "harbor2"
            commission_ship(pkg2, dest=harbor2, tags=["provider:hetzner"])

            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = sy_main([
                    "compatibility",
                    str(harbor2),
                    "--berth-json",
                    json.dumps({"provider": "aws", "runtime": "container"}),
                    "--json",
                ])
            self.assertEqual(rc, 0)
            payload = json.loads(buf.getvalue())
            self.assertEqual(payload["status"], "needs-connector")
            self.assertEqual(payload["connector"], "universal:provider:hetzner<->provider:aws")

            # CLI with --berth-file against source package
            berth_file = root / "berth.json"
            berth_file.write_text(json.dumps({"provider": "cloudflare", "runtime": "workers"}), encoding="utf-8")
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = sy_main(["compatibility", str(pkg), "--berth-file", str(berth_file), "--json"])
            self.assertEqual(rc, 0)
            self.assertEqual(json.loads(buf.getvalue())["status"], "compatible")

            # CLI rejects malformed JSON cleanly
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = sy_main(["compatibility", str(pkg), "--berth-json", "{bad", "--json"])
            self.assertEqual(rc, 1)
            self.assertFalse(json.loads(buf.getvalue())["ok"])


if __name__ == "__main__":
    unittest.main()
