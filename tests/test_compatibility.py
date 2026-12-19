import json
import tempfile
import unittest
from pathlib import Path

from shipyard.broker import compile_ship_to_pack
from shipyard.compatibility import check_compatibility, derive_tags


class CompatibilityTests(unittest.TestCase):
    def test_derives_cloudflare_container_and_hetzner(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "wrangler.toml").write_text("name = 'worker'\n")
            (root / "Dockerfile").write_text("FROM python:3\n")
            self.assertEqual(derive_tags({}, root), ["provider:cloudflare", "runtime:container"])
            self.assertEqual(derive_tags({"hull": {"provider": "hetzner"}}, root), ["provider:hetzner", "runtime:container"])

    def test_explicit_category_overrides_inference(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "wrangler.toml").write_text("name = 'worker'\n")
            self.assertEqual(derive_tags({"tags": ["provider:aws", "runtime:container"]}, root), ["provider:aws", "runtime:container"])

    def test_compatibility_statuses_and_connector(self):
        self.assertEqual(check_compatibility(["provider:aws", "runtime:container"], {"provider": "aws", "runtime": "container"})["status"], "compatible")
        connector = check_compatibility(["provider:cloudflare", "runtime:workers"], {"provider": "aws", "runtime": "workers"})
        self.assertEqual(connector["status"], "needs-connector")
        self.assertEqual(connector["connector"], "universal:provider:cloudflare<->provider:aws")
        self.assertEqual(check_compatibility(["provider:aws", "runtime:container"], {"provider": "aws", "runtime": "vm"})["status"], "incompatible")

    def test_pack_contains_tags_and_rejects_unknown_tags(self):
        ship = {"schema": "https://futr.work/shipbroker/spec/schemas/ship.v1.schema.json", "hull": {"id": "x", "version": "1", "node_kind": "ship", "vessel_class": "tugboat", "containment": "standard", "limits": {}}, "bridge": {}, "engine_room": {}, "rudder": {}, "rigging": {"secret_slots": []}, "cargo": {}, "logbook": {}, "sea_trials": {}, "tags": ["provider:aws", "runtime:container"]}
        self.assertEqual(compile_ship_to_pack(ship)["runtime_profile"]["tags"], ["provider:aws", "runtime:container"])
        ship["tags"] = ["provider:nope"]
        with self.assertRaises(ValueError):
            compile_ship_to_pack(ship)


if __name__ == "__main__":
    unittest.main()
