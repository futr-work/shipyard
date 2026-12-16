import json
import tempfile
import unittest
from pathlib import Path

from shipyard.cli import main as sy_main


SAMPLE_SHIP_YAML = """schema: "https://futr.work/shipbroker/spec/schemas/ship.v1.schema.json"
hull:
  id: "sample-tugboat"
  version: "0.1.0"
  node_kind: "ship"
  vessel_class: "tugboat"
  containment: "standard"
  limits:
    max_run_seconds: 60
    max_tokens_per_run: 20000
bridge:
  triggers:
    - type: "on_demand"
  approval_gates:
    - action: "pr.merge"
      mode: "human_required"
engine_room:
  roles:
    builder: { tier: "builder", untrusted_input: false }
rudder:
  money_airgap: true
  max_context_tokens: 150000
  idle_handoff_minutes: 30
  deny_paths: [".env"]
rigging:
  skills: ["tdd"]
  mcp_servers: ["git-worktree"]
  secret_slots:
    - name: "REPO_TOKEN"
      scope: "contents:write"
      required: true
cargo:
  inputs: [{ name: "packet", format: "json" }]
  outputs: [{ name: "receipt", format: "json" }]
logbook:
  profile: "lite"
  scope: "shipyard"
  kinds: ["receipt", "lesson"]
  privacy_fence: "tenant_only"
  ttl_seconds: 86400
  surface:
    protocol: "cli"
    operations: ["commit", "search"]
  admission_control:
    quarantine_untrusted: true
  sync:
    topology: "local_only"
    mode: "append_only_log"
    transport: "none"
    replicate_kinds: ["receipt"]
    conflict_resolution: "append_only"
    offline_queue: true
    cross_tenant_allowed: false
  seed_charts: ["charts/sop.md"]
sea_trials:
  commands:
    - ["python3", "-c", "print('trial ok')"]
  require_zero_secrets_in_output: true
"""


class ShipbrokerBridgeTests(unittest.TestCase):
    def test_sy_commission_and_launch(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            pkg = Path(tmp) / "pkg"
            (pkg / "charts").mkdir(parents=True)
            (pkg / "charts" / "sop.md").write_text("# SOP\n", encoding="utf-8")
            (pkg / "ship.yaml").write_text(SAMPLE_SHIP_YAML, encoding="utf-8")

            harbor = Path(tmp) / "harbor"
            rc = sy_main(["commission", str(pkg), "--dest", str(harbor), "--json"])
            self.assertEqual(rc, 0)
            self.assertTrue((harbor / "pack.v1.json").is_file())
            self.assertTrue((harbor / "shipyard.toml").is_file())
            self.assertTrue((harbor / ".shipyard" / "logbook.db").is_file())

            pack = json.loads((harbor / "pack.v1.json").read_text(encoding="utf-8"))
            self.assertEqual(pack["id"], "sample-tugboat")
            self.assertEqual(pack["node_kind"], "ship")
            self.assertEqual(pack["runtime_profile"]["vessel_class"], "tugboat")

            rc_launch = sy_main(["launch", str(harbor), "--dry-run", "--json"])
            self.assertEqual(rc_launch, 0)


class OfflineWorkloadTests(unittest.TestCase):
    def test_bind_offline_workload(self):
        from shipyard.broker import compile_ship_to_pack, load_ship_manifest
        from shipyard.berth_join import _offline_spec

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with self.assertRaises(ValueError):
                _offline_spec(root, {}, {"requires_local_package": True}, "container")
            (root / "ship.yaml").write_text(SAMPLE_SHIP_YAML)
            manifest, _ = load_ship_manifest(root)
            local = {"image": "sha256:" + "a" * 64, "command": ["run"], "network": "none"}
            manifest["offline_workload"] = local
            manifest["rigging"]["secret_slots"] = []
            pack = compile_ship_to_pack(manifest)
            self.assertEqual(pack["runtime_profile"]["offline_workload"], local)
            (root / "pack.v1.json").write_text(json.dumps(pack))
            (root / "ship.yaml").unlink()
            (root / "ship.json").write_text(json.dumps(manifest))
            ship = {"package_id": "@example/sample-tugboat"}
            with self.assertRaisesRegex(ValueError, "valid listing.json"):
                _offline_spec(root, ship, local, "container")
            (root / "listing.json").write_text("{")
            with self.assertRaisesRegex(ValueError, "valid listing.json"):
                _offline_spec(root, ship, local, "container")
            (root / "listing.json").write_text(json.dumps(ship))
            manifest["rigging"]["secret_slots"] = [{"name": "LOCAL"}]
            (root / "ship.json").write_text(json.dumps(manifest))
            with self.assertRaisesRegex(ValueError, "empty local secret slots"):
                _offline_spec(root, ship, local, "container")
            manifest["rigging"]["secret_slots"] = []
            (root / "ship.json").write_text(json.dumps(manifest))
            self.assertEqual(_offline_spec(root, ship, local, "container"), local)
            for spec in [dict(local, image="latest"), dict(local, network="bridge"),
                         dict(local, command=["different"]), dict(local, sea_trials=[["other"]])]:
                with self.assertRaises(ValueError):
                    _offline_spec(root, ship, spec, "container")
            with self.assertRaises(ValueError):
                _offline_spec(root, ship, local, "worktree")
            with self.assertRaises(ValueError):
                _offline_spec(root, {"package_id": "@other/sample-tugboat"}, local, "container")
            manifest["offline_workload"] = dict(local, command=[])
            with self.assertRaises(ValueError):
                compile_ship_to_pack(manifest)
            (root / "ship.json").write_text(json.dumps(manifest))
            with self.assertRaises(ValueError):
                _offline_spec(root, ship, local, "container")


if __name__ == "__main__":
    unittest.main()
