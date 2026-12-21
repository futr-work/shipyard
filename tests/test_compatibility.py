import contextlib
import io
import json
import os
import tempfile
import unittest
from pathlib import Path

from conformance import run_conformance
from shipyard.broker import commission_ship, compile_ship_to_pack
from shipyard.cli import main as sy_main
from shipyard.compatibility import (
    PROVIDERS,
    RUNTIME_PROVIDERS,
    RUNTIMES,
    check_compatibility,
    derive_tags,
    derive_tags_with_metadata,
    load_ship_tags,
    validate_tags,
)
from shipyard.logbook import Logbook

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
            tags, sources, warnings = derive_tags_with_metadata({}, root, explicit_tags=["provider:cloudflare"])
            self.assertEqual(tags, ["provider:cloudflare", "runtime:workers"])
            self.assertEqual(sources, {"provider": "explicit", "runtime": "inferred"})
            self.assertEqual(warnings, [])
            # Overriding with a conflicting provider drops the entire inferred bundle with a warning
            tags, sources, warnings = derive_tags_with_metadata({}, root, explicit_tags=["provider:aws"])
            self.assertEqual(tags, ["provider:aws"])
            self.assertEqual(sources, {"provider": "explicit"})
            self.assertEqual(len(warnings), 1)
            # Overriding the inferred runtime also drops the coupled inferred provider (no orphaned provider:cloudflare)
            tags, sources, warnings = derive_tags_with_metadata({}, root, explicit_tags=["runtime:container"])
            self.assertEqual(tags, ["runtime:container"])
            self.assertEqual(sources, {"runtime": "explicit"})
            self.assertEqual(len(warnings), 1)

            # Both markers present -> non-fatal [] with warning unless disambiguated via explicit_tags
            (root / "Dockerfile").write_text("FROM python:3.12\n", encoding="utf-8")
            tags, sources, warnings = derive_tags_with_metadata({}, root)
            self.assertEqual(tags, [])
            self.assertEqual(sources, {})
            self.assertEqual(len(warnings), 1)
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
            self.assertEqual(
                res["compatibility_tags_source"],
                {"provider": "explicit", "runtime": "inferred"},
            )
            self.assertEqual(res["compatibility_warnings"], [])
            # Logbook receipt records tag provenance durably
            book = Logbook(harbor / ".shipyard")
            try:
                entries = book.list_memory(scope="compat-demo", kind="receipt")
            finally:
                book.close()
            receipt_body = json.loads(entries[0]["content"])
            self.assertEqual(receipt_body["compatibility_tags"], ["provider:hetzner", "runtime:container"])
            self.assertEqual(
                receipt_body["compatibility_tags_source"],
                {"provider": "explicit", "runtime": "inferred"},
            )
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

    def test_sidecar_tags_persist_across_force_recommission_and_reject_symlinks(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            pkg = root / "pkg"
            pkg.mkdir()
            (pkg / "ship.yaml").write_text(SAMPLE_SHIP_YAML, encoding="utf-8")
            (pkg / "Dockerfile").write_text("FROM python:3.12\n", encoding="utf-8")
            (pkg / ".shipyard-tags.json").write_text(
                json.dumps({"compatibility_tags": ["provider:hetzner", "runtime:container"]}),
                encoding="utf-8",
            )
            harbor = root / "harbor"
            res1 = commission_ship(pkg, dest=harbor)
            self.assertEqual(res1["compatibility_tags"], ["provider:hetzner", "runtime:container"])
            self.assertEqual(
                res1["compatibility_tags_source"],
                {"provider": "sidecar", "runtime": "sidecar"},
            )
            # Re-commissioning with --force without --tag preserves sidecar tags deterministically
            res2 = commission_ship(pkg, dest=harbor, force=True)
            self.assertEqual(res2["compatibility_tags"], res1["compatibility_tags"])
            self.assertEqual(res2["compatibility_tags_source"], res1["compatibility_tags_source"])

            # Non-regular FIFO sidecar fails closed without hanging
            if hasattr(os, "mkfifo"):
                fifo_pkg = root / "fifo_pkg"
                fifo_pkg.mkdir()
                (fifo_pkg / "ship.yaml").write_text(SAMPLE_SHIP_YAML, encoding="utf-8")
                os.mkfifo(fifo_pkg / ".shipyard-tags.json")
                with self.assertRaises(ValueError):
                    derive_tags({}, fifo_pkg)

            # Symlinked sidecar is rejected fail-closed
            real_tags = root / "real-tags.json"
            real_tags.write_text('["provider:aws"]', encoding="utf-8")
            (pkg / ".shipyard-tags.json").unlink()
            try:
                (pkg / ".shipyard-tags.json").symlink_to(real_tags)
            except (OSError, NotImplementedError):
                return
            with self.assertRaises(ValueError):
                derive_tags({}, pkg)

    def test_load_ship_tags_rejects_stray_or_symlinked_pack(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            pkg = root / "pkg"
            pkg.mkdir()
            (pkg / "ship.yaml").write_text(SAMPLE_SHIP_YAML, encoding="utf-8")
            (pkg / "pack.v1.json").write_text(
                json.dumps({"compatibility_tags": ["provider:aws", "runtime:lambda"]}),
                encoding="utf-8",
            )
            with self.assertRaises(ValueError):
                load_ship_tags(pkg)

            # Commissioned harbor missing pack.v1.json fails closed (never falls back to ship.yaml)
            broken_harbor = root / "broken_harbor"
            broken_harbor.mkdir()
            (broken_harbor / "shipyard.toml").write_text("", encoding="utf-8")
            (broken_harbor / "ship.yaml").write_text(SAMPLE_SHIP_YAML, encoding="utf-8")
            with self.assertRaises(ValueError):
                load_ship_tags(broken_harbor)
            with self.assertRaises(ValueError):
                load_ship_tags(broken_harbor, explicit_tags=[])

            # Symlinked pack.v1.json is rejected even in a harbor directory
            harbor = root / "harbor"
            harbor.mkdir()
            (harbor / "shipyard.toml").write_text("", encoding="utf-8")
            real_pack = root / "real-pack.json"
            real_pack.write_text(json.dumps({"compatibility_tags": ["provider:hetzner"]}), encoding="utf-8")
            try:
                (harbor / "pack.v1.json").symlink_to(real_pack)
            except (OSError, NotImplementedError):
                return
            with self.assertRaises(ValueError):
                load_ship_tags(harbor)

    def test_vocabulary_matches_schemas_and_examples(self):
        data = json.loads((ROOT / "examples" / "compatibility-tags.json").read_text(encoding="utf-8"))
        self.assertEqual(data["vocabulary"]["providers"], [f"provider:{p}" for p in PROVIDERS])
        self.assertEqual(data["vocabulary"]["runtimes"], [f"runtime:{r}" for r in RUNTIMES])
        expected_pattern = f"^(provider:({'|'.join(PROVIDERS)})|runtime:({'|'.join(RUNTIMES)}))$"
        for name in ("formula.v1.schema.json", "pack.v1.schema.json"):
            schema = json.loads((ROOT / "spec" / "schemas" / name).read_text(encoding="utf-8"))
            compat_spec = schema["properties"]["compatibility_tags"]
            self.assertEqual(compat_spec["items"]["pattern"], expected_pattern)
            # Verify schema if/then provider exclusions stay in exact lockstep with RUNTIME_PROVIDERS
            if_rules = {
                clause["if"]["contains"]["const"]: set(clause["then"]["not"]["contains"]["enum"])
                for clause in compat_spec["allOf"]
                if "if" in clause
            }
            self.assertEqual(set(if_rules), {f"runtime:{rt}" for rt in RUNTIME_PROVIDERS})
            for rt, allowed in RUNTIME_PROVIDERS.items():
                expected_disallowed = {f"provider:{p}" for p in PROVIDERS if p not in allowed}
                self.assertEqual(if_rules[f"runtime:{rt}"], expected_disallowed, msg=f"{name} drift for {rt}")

    def test_absent_tags_omitted_in_compile(self):
        ship = {
            "schema": "https://futr.work/shipbroker/spec/schemas/ship.v1.schema.json",
            "hull": {
                "id": "no-tag-ship",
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
        }
        pack = compile_ship_to_pack(ship, tags=None)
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

            # CLI --no-tags suppresses marker inference on both commission and compatibility
            harbor_cleared = root / "harbor_cleared"
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = sy_main(["commission", str(pkg), "--dest", str(harbor_cleared), "--no-tags", "--json"])
            self.assertEqual(rc, 0)
            cleared_res = json.loads(buf.getvalue())
            self.assertEqual(cleared_res["compatibility_tags"], [])
            self.assertEqual(cleared_res["compatibility_tags_source"], {})

            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = sy_main(["compatibility", str(pkg), "--berth-file", str(berth_file), "--no-tags", "--json"])
            self.assertEqual(rc, 0)
            cleared_compat = json.loads(buf.getvalue())
            self.assertEqual(cleared_compat["ship_tags"], [])
            self.assertEqual(cleared_compat["status"], "unknown")

            # Berth scalar and tags forms both strictly enforce canonical lowercase
            with self.assertRaises(ValueError):
                check_compatibility(["provider:hetzner", "runtime:container"], {"provider": "Hetzner", "runtime": "container"})
            with self.assertRaises(ValueError):
                check_compatibility(["provider:hetzner", "runtime:container"], {"tags": ["provider:Hetzner", "runtime:container"]})

            # CLI rejects malformed JSON, duplicate keys, and overflowing non-finite floats (1e999) cleanly
            for bad_json in ("{bad", '{"provider":"aws","provider":"hetzner"}', '{"provider": 1e999}'):
                buf = io.StringIO()
                with contextlib.redirect_stdout(buf):
                    rc = sy_main(["compatibility", str(pkg), "--berth-json", bad_json, "--json"])
                self.assertEqual(rc, 1)
                self.assertFalse(json.loads(buf.getvalue())["ok"])

            # Wrangler package and its commissioned Harbor agree when overriding with --tag runtime:container
            self.assertEqual(
                load_ship_tags(pkg, explicit_tags=["runtime:container"]),
                ["runtime:container"],
            )
            self.assertEqual(
                load_ship_tags(harbor, explicit_tags=["runtime:container"]),
                ["runtime:container"],
            )

    def test_cli_compatibility_fail_closed_exit_codes(self):
        from unittest import mock

        with tempfile.TemporaryDirectory() as folder:
            pkg = Path(folder) / "pkg"
            pkg.mkdir()
            (pkg / "ship.yaml").write_text(SAMPLE_SHIP_YAML, encoding="utf-8")

            # Incompatible verdict -> exit 1 and ok=False (JSON and human output)
            for extra_args in (["--json"], []):
                buf = io.StringIO()
                with contextlib.redirect_stdout(buf):
                    rc = sy_main([
                        "compatibility",
                        str(pkg),
                        "--tag",
                        "provider:cloudflare",
                        "--tag",
                        "runtime:workers",
                        "--berth-json",
                        json.dumps({"provider": "hetzner", "runtime": "container"}),
                        *extra_args,
                    ])
                self.assertEqual(rc, 1)
                if extra_args:
                    payload = json.loads(buf.getvalue())
                    self.assertFalse(payload["ok"])
                    self.assertEqual(payload["status"], "incompatible")
                else:
                    self.assertIn("incompatible", buf.getvalue())

            # Unexpected or missing status from check_compatibility fails closed (exit 1)
            for bogus in ({"status": "conflict"}, {"status": None}, {}):
                buf = io.StringIO()
                with mock.patch("shipyard.compatibility.check_compatibility", return_value=bogus):
                    with contextlib.redirect_stdout(buf):
                        rc = sy_main([
                            "compatibility",
                            str(pkg),
                            "--tag",
                            "provider:hetzner",
                            "--tag",
                            "runtime:container",
                            "--berth-json",
                            json.dumps({"provider": "hetzner", "runtime": "container"}),
                            "--json",
                        ])
                self.assertEqual(rc, 1)
                self.assertFalse(json.loads(buf.getvalue())["ok"])


if __name__ == "__main__":
    unittest.main()
