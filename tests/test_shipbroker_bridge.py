import contextlib
import json
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from conformance import run_conformance
from shipyard import broker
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
            self.assertNotIn("compatibility_tags", pack)
            self.assertEqual(run_conformance.validate_document("pack", pack), [])

            rc_launch = sy_main(["launch", str(harbor), "--dry-run", "--json"])
            self.assertEqual(rc_launch, 0)

    def test_commission_with_inferred_and_explicit_compatibility_tags(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            pkg = Path(tmp) / "pkg"
            (pkg / "charts").mkdir(parents=True)
            (pkg / "charts" / "sop.md").write_text("# SOP\n", encoding="utf-8")
            (pkg / "ship.yaml").write_text(SAMPLE_SHIP_YAML, encoding="utf-8")
            (pkg / "Dockerfile").write_text("FROM python:3.12\n", encoding="utf-8")

            harbor = Path(tmp) / "harbor"
            res = broker.commission_ship(pkg, dest=harbor, tags=["provider:hetzner"])
            self.assertEqual(res["compatibility_tags"], ["provider:hetzner", "runtime:container"])
            pack = json.loads((harbor / "pack.v1.json").read_text(encoding="utf-8"))
            self.assertEqual(pack["compatibility_tags"], ["provider:hetzner", "runtime:container"])
            self.assertEqual(run_conformance.validate_document("pack", pack), [])
            self.assertEqual(sy_main(["launch", str(harbor), "--dry-run", "--json"]), 0)

            # Regression: package with BOTH wrangler.toml and Dockerfile commissions non-fatally with no --tag
            (pkg / "wrangler.toml").write_text("name = 'dev-worker'\n", encoding="utf-8")
            harbor2 = Path(tmp) / "harbor2"
            res2 = broker.commission_ship(pkg, dest=harbor2)
            self.assertEqual(res2["compatibility_tags"], [])
            pack2 = json.loads((harbor2 / "pack.v1.json").read_text(encoding="utf-8"))
            self.assertNotIn("compatibility_tags", pack2)
            self.assertEqual(run_conformance.validate_document("pack", pack2), [])
            self.assertEqual(sy_main(["launch", str(harbor2), "--dry-run", "--json"]), 0)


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


PYYAML_DUMPED_SHIP_YAML = """---
schema: https://futr.work/shipbroker/spec/schemas/ship.v1.schema.json
hull:
  id: pyyaml-frigate
  version: 0.2.0
  node_kind: ship
  vessel_class: frigate
  containment: standard
  description: A frigate vessel whose summary is intentionally long enough that
    standard PyYAML wraps the plain scalar across multiple indented continuation
    lines at eighty columns.
  limits:
    max_run_seconds: 90
    max_tokens_per_run: 32000
bridge:
  triggers:
  - type: on_demand
  approval_gates:
  - action: pr.merge
    mode: human_required
    notes: Require explicit human review before merging changes that touch
      production workflows.
engine_room:
  roles:
    builder:
      tier: builder
      untrusted_input: false
rudder:
  money_airgap: true
  max_context_tokens: 150000
  idle_handoff_minutes: 30
  deny_paths:
  - .env
  - .secrets
rigging:
  skills:
  - tdd
  - lint
  mcp_servers:
  - git-worktree
  secret_slots:
  - name: REPO_TOKEN
    scope: contents:write
    required: true
cargo:
  inputs:
  - name: packet
    format: json
  outputs:
  - name: receipt
    format: json
logbook:
  profile: lite
  scope: shipyard
  kinds:
  - receipt
  - lesson
  privacy_fence: tenant_only
  ttl_seconds: 86400
  surface:
    protocol: cli
    operations:
    - commit
    - search
  admission_control:
    quarantine_untrusted: true
  sync:
    topology: local_only
    mode: append_only_log
    transport: none
    replicate_kinds:
    - receipt
    conflict_resolution: append_only
    offline_queue: true
    cross_tenant_allowed: false
  seed_charts:
  - charts/sop.md
sea_trials:
  commands:
  - - python3
    - -c
    - print('trial ok from a long command that PyYAML wraps onto a continuation
      line cleanly')
  require_zero_secrets_in_output: true
...
"""


class YamlParserTests(unittest.TestCase):
    def test_pyyaml_dumped_manifest_commissions_and_launches(self) -> None:
        from shipyard.broker import load_ship_manifest

        with tempfile.TemporaryDirectory() as tmp:
            pkg = Path(tmp) / "pkg"
            (pkg / "charts").mkdir(parents=True)
            (pkg / "charts" / "sop.md").write_text("# SOP\n", encoding="utf-8")
            (pkg / "ship.yaml").write_text(PYYAML_DUMPED_SHIP_YAML, encoding="utf-8")

            manifest, _ = load_ship_manifest(pkg)
            self.assertEqual(
                manifest["hull"]["description"],
                "A frigate vessel whose summary is intentionally long enough that "
                "standard PyYAML wraps the plain scalar across multiple indented continuation "
                "lines at eighty columns.",
            )
            self.assertEqual(manifest["bridge"]["triggers"], [{"type": "on_demand"}])
            self.assertEqual(
                manifest["bridge"]["approval_gates"],
                [
                    {
                        "action": "pr.merge",
                        "mode": "human_required",
                        "notes": "Require explicit human review before merging changes that touch production workflows.",
                    }
                ],
            )
            self.assertEqual(manifest["rigging"]["skills"], ["tdd", "lint"])
            self.assertEqual(
                manifest["sea_trials"]["commands"],
                [
                    [
                        "python3",
                        "-c",
                        "print('trial ok from a long command that PyYAML wraps onto a continuation line cleanly')",
                    ]
                ],
            )

            harbor = Path(tmp) / "harbor"
            self.assertEqual(sy_main(["commission", str(pkg), "--dest", str(harbor), "--json"]), 0)
            self.assertEqual(sy_main(["launch", str(harbor), "--dry-run", "--json"]), 0)

    def test_zero_indented_and_nested_sequences(self) -> None:
        from shipyard.broker import _parse_yaml_document

        doc = _parse_yaml_document(
            """
triggers:
- type: on_demand
- type: schedule
  cron: "0 * * * *"
groups:
- tags:
  - alpha
  - beta
  name: first
- name: second
  tags:
  - gamma
matrix:
- - a
  - b
- - c
empties:
-
- item
-
trailing_empty:
"""
        )
        self.assertEqual(
            doc,
            {
                "triggers": [{"type": "on_demand"}, {"type": "schedule", "cron": "0 * * * *"}],
                "groups": [
                    {"tags": ["alpha", "beta"], "name": "first"},
                    {"name": "second", "tags": ["gamma"]},
                ],
                "matrix": [["a", "b"], ["c"]],
                "empties": [None, "item", None],
                "trailing_empty": None,
            },
        )

    def test_wrapped_multiline_scalars_plain_quoted_and_block(self) -> None:
        from shipyard.broker import _parse_yaml_document

        doc = _parse_yaml_document(
            """
plain_same_line: first line
  second line

  second paragraph
plain_next_line:
  starts below
  and continues
double_wrapped: "hello # not comment
  world # also not" # real comment
double_escaped_nl: "foo\\
  bar \\
  baz"
double_blank: "p1

  p2"
double_unicode: "\\uD83D\\uDE00 \\x41"
single_wrapped: 'it''s a wrapped
  single-quoted ''value'''
items:
- desc: first line on dash
    wrapped continuation
  name: item1
- wrapped plain list item
  second line
literal_strip: |-
  line 1
    indented 2
literal_clip: |
  line 1
literal_keep: |+
  line 1

folded_strip: >-
  para 1
  continues

  para 2
    code line
  para 3
explicit_indent: |2
    two extra spaces
"""
        )
        self.assertEqual(doc["plain_same_line"], "first line second line\nsecond paragraph")
        self.assertEqual(doc["plain_next_line"], "starts below and continues")
        self.assertEqual(doc["double_wrapped"], "hello # not comment world # also not")
        self.assertEqual(doc["double_escaped_nl"], "foobar baz")
        self.assertEqual(doc["double_blank"], "p1\np2")
        self.assertEqual(doc["double_unicode"], "\U0001f600 A")
        self.assertEqual(doc["single_wrapped"], "it's a wrapped single-quoted 'value'")
        self.assertEqual(
            doc["items"],
            [
                {"desc": "first line on dash wrapped continuation", "name": "item1"},
                "wrapped plain list item second line",
            ],
        )
        self.assertEqual(doc["literal_strip"], "line 1\n  indented 2")
        self.assertEqual(doc["literal_clip"], "line 1\n")
        self.assertEqual(doc["literal_keep"], "line 1\n\n")
        self.assertEqual(doc["folded_strip"], "para 1 continues\npara 2\n  code line\npara 3")
        self.assertEqual(doc["explicit_indent"], "  two extra spaces\n")
        self.assertEqual(_parse_yaml_document("|2\n  hello\n"), "hello\n")

    def test_urls_colons_tabs_and_flow_collections(self) -> None:
        from shipyard.broker import _parse_yaml_document

        doc = _parse_yaml_document(
            """
url: https://example.com:8443/v1#anchor
urls:
- https://example.com/a:b
- foo#bar # inline comment
flow_multi: [
  "one", # comment
  'two''s',
  don't
] # end comment
flow_map: {"x":1, 'y':2}
tab_after_colon:\tvalue
tab_block:\t|-
  ok
"""
        )
        self.assertEqual(doc["url"], "https://example.com:8443/v1#anchor")
        self.assertEqual(doc["urls"], ["https://example.com/a:b", "foo#bar"])
        self.assertEqual(doc["flow_multi"], ["one", "two's", "don't"])
        self.assertEqual(doc["flow_map"], {"x": 1, "y": 2})
        self.assertEqual(doc["tab_after_colon"], "value")
        self.assertEqual(doc["tab_block"], "ok")

    def test_fail_closed_adversarial_yaml(self) -> None:
        from shipyard.broker import _parse_yaml_document

        bad_cases = [
            "val: .inf\n",
            "val: -.inf\n",
            "val: .nan\n",
            "val: 1.0e500\n",
            "val: [1.0e500]\n",
            'val: {"a": 1e500}\n',
            "val: [NaN]\n",
            "a:\n\tb: 1\n",
            "---\na: 1\n---\nb: 2\n",
            "a: 1\n...\nb: 2\n",
            'a: "unterminated\nb: 1\n',
            "a: 'unterminated\nb: 1\n",
            "a: [1, 2\n",
            "a: [1, {b: 2]]\n",
            "a: [1, , 2]\n",
            "a: [, 1]\n",
            "a: [,]\n",
            'a: ["ok" extra]\n',
            "a: [[1, 2] extra]\n",
            'a: "hello"#bad\n',
            "a: [1, 2]#bad\n",
            "a: |0\n  hi\n",
            "a: |+-\n  hi\n",
            "a: | bad\n  hi\n",
            "a: hello\n  nested: 1\n",
            "a: hello\n  - item\n",
            "a: hello\n  : world\n",
            "a:\n  b: 1\n c: 2\n",
            'a: "\\uD800"\n',
        ]
        for raw in bad_cases:
            with self.subTest(raw=raw):
                with self.assertRaises(ValueError):
                    _parse_yaml_document(raw)


class LaunchExecuteTests(unittest.TestCase):
    def setUp(self) -> None:
        self.folder = tempfile.TemporaryDirectory()
        self.tmp = Path(self.folder.name)
        self.root = self.tmp / "repo"
        self.scripts = self.tmp / "scripts"
        self.root.mkdir()
        self.scripts.mkdir()
        self.bin_sy = str(ROOT / "bin" / "sy")

        subprocess.run(["git", "init", "-b", "main"], cwd=self.root, check=True, capture_output=True)
        (self.root / "README.md").write_text("base\n", encoding="utf-8")
        subprocess.run(["git", "add", "README.md"], cwd=self.root, check=True, capture_output=True)
        self.git("-c", "user.name=Test", "-c", "user.email=test@example.invalid", "commit", "-m", "base")

    def tearDown(self) -> None:
        self.folder.cleanup()

    def git(self, *args: str) -> str:
        proc = subprocess.run(
            ["git", *args],
            cwd=self.root,
            check=True,
            capture_output=True,
            text=True,
        )
        return proc.stdout.strip()

    def run_sy(self, *args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, self.bin_sy, *args],
            cwd=self.root,
            capture_output=True,
            text=True,
        )

    def commission_sample_ship(self, sea_trial_cmd: list[str] | None = None) -> Path:
        pkg = self.tmp / "pkg"
        if pkg.exists():
            import shutil
            shutil.rmtree(pkg)
        (pkg / "charts").mkdir(parents=True)
        (pkg / "charts" / "sop.md").write_text("# SOP\n", encoding="utf-8")
        ship_yaml = SAMPLE_SHIP_YAML
        if sea_trial_cmd is not None:
            ship_yaml = ship_yaml.replace(
                '    - ["python3", "-c", "print(\'trial ok\')"]',
                f"    - {json.dumps(sea_trial_cmd)}",
            )
        (pkg / "ship.yaml").write_text(ship_yaml, encoding="utf-8")

        harbor = self.root / ".harbor" / "sample-tugboat"
        proc = self.run_sy("commission", str(pkg), "--dest", str(harbor), "--force", "--json")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        return harbor

    def write_packet(self, branch: str = "task/launch-exec") -> Path:
        packet = self.scripts / "order.toml"
        packet.write_text(
            f"""packet_id = "pkt_launch_exec"
task_id = "tsk_launch01"
objective = "Execute ship launch order."
branch = {json.dumps(branch)}
base_branch = "main"
target_files = ["README.md"]
pre_outfit = ["true"]
""",
            encoding="utf-8",
        )
        return packet

    def write_adapters(self, sentinel: Path | None = None) -> tuple[Path, Path]:
        sentinel_line = (
            f"Path({json.dumps(str(sentinel))}).write_text('ran\\n', encoding='utf-8')\n"
            if sentinel is not None
            else ""
        )
        builder = self.scripts / "builder.py"
        builder.write_text(
            f"""import subprocess
from pathlib import Path

{sentinel_line}Path("README.md").write_text("built by mock adapter\\n", encoding="utf-8")
subprocess.run(["git", "add", "README.md"], check=True)
subprocess.run(
    ["git", "-c", "user.name=Builder", "-c", "user.email=builder@example.invalid", "commit", "-m", "mock build"],
    check=True,
    stdout=subprocess.DEVNULL,
)
head = subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip()
print(f"BUILDER_COMMIT: {{head}}")
print("PAID_COST_USD: 0.10")
""",
            encoding="utf-8",
        )
        verifier = self.scripts / "verifier.py"
        verifier.write_text(
            f"""import subprocess
from pathlib import Path

{sentinel_line}head = subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip()
print("OPERATOR_VERDICT: ACCEPT")
print(f"REVIEWED_COMMIT: {{head}}")
print("PAID_COST_USD: 0.25")
""",
            encoding="utf-8",
        )
        return builder, verifier

    def write_config(
        self,
        path: Path,
        builder: Path,
        verifier: Path,
        *,
        builder_family: str = "family-alpha",
        verifier_family: str = "family-beta",
        max_wip: int = 2,
        pr_command: list[str] | None = None,
    ) -> Path:
        path.write_text(
            f"""[yard]
name = "test-yard"
base_branch = "main"

[gates]
max_wip = {max_wip}
max_revise = 2
wip_check_command = []
enforce_zone_scope = false
zone_paths = []

[adapters.builder]
command = {json.dumps([sys.executable, str(builder)])}
family = {json.dumps(builder_family)}

[adapters.verifier]
command = {json.dumps([sys.executable, str(verifier)])}
family = {json.dumps(verifier_family)}

[dock]
pr_command = {json.dumps(pr_command or [])}
merge_command = []
""",
            encoding="utf-8",
        )
        return path

    def test_non_execute_backward_compatibility(self) -> None:
        harbor = self.commission_sample_ship()

        ready = self.run_sy("launch", str(harbor), "--json")
        self.assertEqual(ready.returncode, 0, ready.stdout + ready.stderr)
        ready_data = json.loads(ready.stdout)
        self.assertTrue(ready_data["ok"])
        self.assertEqual(ready_data["mode"], "ready")
        self.assertEqual(ready_data["ship_id"], "sample-tugboat")
        self.assertEqual(ready_data["vessel_class"], "tugboat")
        self.assertEqual(ready_data["harbor_dir"], str(harbor.resolve()))
        self.assertEqual(len(ready_data["sea_trials"]), 1)
        self.assertNotIn("sling", ready_data)

        binding_path = harbor / "harbor-binding.json"
        binding_path.write_text(
            json.dumps({"engine_bindings": {"builder": {"provider": "UNBOUND"}}}),
            encoding="utf-8",
        )

        dry = self.run_sy("launch", str(harbor), "--dry-run", "--json")
        self.assertEqual(dry.returncode, 0, dry.stdout + dry.stderr)
        dry_data = json.loads(dry.stdout)
        self.assertTrue(dry_data["ok"])
        self.assertEqual(dry_data["mode"], "dry_run")
        self.assertNotIn("sling", dry_data)

        blocked = self.run_sy("launch", str(harbor), "--json")
        self.assertEqual(blocked.returncode, 1)
        blocked_data = json.loads(blocked.stdout)
        self.assertFalse(blocked_data["ok"])
        self.assertIn("unbound engine_room roles", blocked_data["error"])

        for raw_binding in (
            "[]",
            '{"score": NaN, "engine_bindings": {}}',
            '{"engine_bindings": {"builder": "bad"}}',
        ):
            with self.subTest(raw_binding=raw_binding):
                binding_path.write_text(raw_binding, encoding="utf-8")
                malformed = self.run_sy("launch", str(harbor), "--dry-run", "--json")
                self.assertEqual(malformed.returncode, 1)
                malformed_data = json.loads(malformed.stdout)
                self.assertFalse(malformed_data["ok"])
                self.assertTrue(malformed_data["error"])

    def test_flag_validation_fails_before_sea_trials(self) -> None:
        harbor = self.commission_sample_ship(
            sea_trial_cmd=[
                sys.executable,
                "-c",
                "from pathlib import Path; Path('trial_ran.txt').write_text('ran\\n', encoding='utf-8')",
            ]
        )
        sentinel = harbor / "trial_ran.txt"
        if sentinel.exists():
            sentinel.unlink()
        self.assertFalse(sentinel.exists())

        order = self.write_packet()
        override_cfg = self.scripts / "override.toml"
        override_cfg.write_text("", encoding="utf-8")

        cases = [
            (["launch", str(harbor), "--execute", "--json"], "--execute requires --packet"),
            (["launch", str(harbor), "--packet", str(order), "--json"], "--packet requires --execute"),
            (["launch", str(harbor), "--dock", "local", "--json"], "--dock requires --execute"),
            (["launch", str(harbor), "--config", str(override_cfg), "--json"], "--config requires --execute"),
            (["launch", str(harbor), "--force", "--json"], "--force requires --execute"),
            (["launch", str(harbor), "--keep-worktree", "--json"], "--keep-worktree requires --execute"),
            (
                ["launch", str(harbor), "--execute", "--packet", str(order), "--force", "--json"],
                "--force requires --force-reason",
            ),
        ]
        for args, expected_err in cases:
            with self.subTest(args=args):
                proc = self.run_sy(*args)
                self.assertEqual(proc.returncode, 1)
                data = json.loads(proc.stdout)
                self.assertFalse(data["ok"])
                self.assertIn(expected_err, data["error"])
                self.assertFalse(sentinel.exists())

        ok_proc = self.run_sy("launch", str(harbor), "--dry-run", "--json")
        self.assertEqual(ok_proc.returncode, 0, ok_proc.stdout + ok_proc.stderr)
        self.assertTrue(sentinel.is_file())

    def write_valid_binding(self, harbor: Path) -> Path:
        binding_path = harbor / "harbor-binding.json"
        binding_path.write_text(
            json.dumps({
                "engine_bindings": {"builder": {"provider": "local"}},
                "secret_bindings": {"REPO_TOKEN": {"source": "env"}},
            }),
            encoding="utf-8",
        )
        return binding_path

    def test_execute_binding_and_config_fail_closed(self) -> None:
        harbor = self.commission_sample_ship()
        order = self.write_packet()
        builder, verifier = self.write_adapters()

        missing_binding = self.run_sy("launch", str(harbor), "--execute", "--packet", str(order), "--json")
        self.assertEqual(missing_binding.returncode, 1)
        self.assertIn("harbor-binding.json is required", json.loads(missing_binding.stdout)["error"])

        self.write_valid_binding(harbor)
        empty_cfg = self.run_sy("launch", str(harbor), "--execute", "--packet", str(order), "--json")
        self.assertEqual(empty_cfg.returncode, 1)
        self.assertIn("adapters.builder.command is empty", json.loads(empty_cfg.stdout)["error"])

        self.write_config(harbor / "shipyard.toml", builder, verifier)
        binding_path = harbor / "harbor-binding.json"
        binding_path.write_text(
            json.dumps({"engine_bindings": {"builder": {"provider": "UNBOUND"}}}),
            encoding="utf-8",
        )
        unbound = self.run_sy("launch", str(harbor), "--execute", "--packet", str(order), "--json")
        self.assertEqual(unbound.returncode, 1)
        self.assertIn("unbound engine_room roles", json.loads(unbound.stdout)["error"])
        self.assertFalse((self.root / ".shipyard" / "logbook.db").exists())
        self.write_valid_binding(harbor)

        self.write_config(
            harbor / "shipyard.toml",
            builder,
            verifier,
            builder_family="same-family",
            verifier_family="Same-Family",
        )
        same_fam = self.run_sy("launch", str(harbor), "--execute", "--packet", str(order), "--json")
        self.assertEqual(same_fam.returncode, 1)
        self.assertIn("cross_family", json.loads(same_fam.stdout)["error"])

        self.write_config(harbor / "shipyard.toml", builder, verifier, pr_command=[])
        no_pr = self.run_sy(
            "launch", str(harbor), "--execute", "--packet", str(order), "--dock", "pr", "--json"
        )
        self.assertEqual(no_pr.returncode, 1)
        self.assertIn("dock pr command is not configured", json.loads(no_pr.stdout)["error"])

        (harbor / "shipyard.toml").unlink()
        missing_cfg = self.run_sy("launch", str(harbor), "--execute", "--packet", str(order), "--json")
        self.assertEqual(missing_cfg.returncode, 1)
        self.assertIn("configuration not found", json.loads(missing_cfg.stdout)["error"])

    def test_execute_dry_run_skips_branch_and_adapters(self) -> None:
        harbor = self.commission_sample_ship()
        order = self.write_packet()
        adapter_sentinel = self.scripts / "adapter_ran.txt"
        builder, verifier = self.write_adapters(sentinel=adapter_sentinel)
        self.write_config(harbor / "shipyard.toml", builder, verifier)
        (harbor / "harbor-binding.json").write_text(
            json.dumps({"engine_bindings": {"builder": {"provider": "UNBOUND"}}}),
            encoding="utf-8",
        )

        proc = self.run_sy("launch", str(harbor), "--execute", "--packet", str(order), "--dry-run", "--json")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        data = json.loads(proc.stdout)
        self.assertTrue(data["ok"])
        self.assertEqual(data["mode"], "execute_dry_run")
        self.assertEqual(data["dock"], "local")
        self.assertEqual(data["sling"]["status"], "dry_run")
        self.assertEqual(self.git("branch", "--list", "task/launch-exec"), "")
        self.assertFalse(adapter_sentinel.exists())

    def test_execute_end_to_end_through_sling(self) -> None:
        harbor = self.commission_sample_ship()
        self.write_valid_binding(harbor)
        order = self.write_packet()
        builder, verifier = self.write_adapters()
        self.write_config(harbor / "shipyard.toml", builder, verifier)

        proc = self.run_sy(
            "launch", ".harbor/sample-tugboat", "--execute", "--packet", str(order), "--json"
        )
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        data = json.loads(proc.stdout)
        self.assertTrue(data["ok"])
        self.assertEqual(data["mode"], "executed")
        self.assertEqual(data["dock"], "local")
        self.assertEqual(data["ship_id"], "sample-tugboat")
        self.assertTrue(data["sea_trials"])

        sling = data["sling"]
        self.assertEqual(sling["status"], "accepted")
        self.assertEqual(run_conformance.validate_document("formula", sling["formula"]), [])
        self.assertEqual(run_conformance.validate_document("gates", sling["gates"]), [])
        self.assertEqual(run_conformance.validate_document("memory", sling["memory_record"]), [])

        self.assertEqual(self.git("rev-parse", "task/launch-exec"), sling["head_sha"])
        worktree_dir = self.root / ".shipyard" / "worktrees" / sling["run_id"]
        self.assertFalse(worktree_dir.exists())
        self.assertFalse(any((self.root / ".shipyard" / "worktrees").iterdir()))

        with contextlib.closing(sqlite3.connect(self.root / ".shipyard" / "logbook.db")) as conn:
            row = conn.execute(
                "SELECT status FROM runs WHERE run_id = ?",
                (sling["run_id"],),
            ).fetchone()
        self.assertIsNotNone(row)
        self.assertEqual(row[0], "accepted")

        projection_path = self.root / ".shipyard" / "projections" / "latest.json"
        self.assertTrue(projection_path.is_file())
        projection = json.loads(projection_path.read_text(encoding="utf-8"))
        self.assertEqual(run_conformance.validate_document("projection", projection), [])
        self.assertEqual(projection["entities"][0]["id"], sling["run_id"])
        self.assertEqual(projection["entities"][0]["status"], "accepted")

    def test_execute_config_dock_pr_force_and_keep_worktree_passthrough(self) -> None:
        harbor = self.commission_sample_ship()
        self.write_valid_binding(harbor)
        order = self.write_packet(branch="task/launch-pr")
        builder, verifier = self.write_adapters()

        pr_script = self.scripts / "mock_pr.py"
        pr_script.write_text(
            "import sys\nprint(f'PR_URL: https://example.invalid/pr/{sys.argv[1]}')\n",
            encoding="utf-8",
        )
        override_cfg = self.scripts / "override.toml"
        self.write_config(
            override_cfg,
            builder,
            verifier,
            max_wip=0,
            pr_command=[sys.executable, str(pr_script), "{branch}"],
        )

        blocked = self.run_sy(
            "launch",
            ".harbor/sample-tugboat",
            "--execute",
            "--packet",
            str(order),
            "--config",
            str(override_cfg),
            "--dock",
            "pr",
            "--json",
        )
        self.assertEqual(blocked.returncode, 1)
        self.assertIn("wip_cap", json.loads(blocked.stdout)["error"])

        proc = self.run_sy(
            "launch",
            ".harbor/sample-tugboat",
            "--execute",
            "--packet",
            str(order),
            "--config",
            str(override_cfg),
            "--dock",
            "pr",
            "--force",
            "--force-reason",
            "urgent maintenance",
            "--keep-worktree",
            "--json",
        )
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        data = json.loads(proc.stdout)
        self.assertTrue(data["ok"])
        self.assertEqual(data["mode"], "executed")
        self.assertEqual(data["dock"], "pr")
        self.assertEqual(data["config_file"], str(override_cfg.resolve()))

        sling = data["sling"]
        self.assertEqual(sling["status"], "accepted")
        self.assertEqual(sling["pr_url"], "https://example.invalid/pr/task/launch-pr")
        self.assertEqual(len(sling["forced_overrides"]), 1)
        self.assertEqual(sling["forced_overrides"][0]["reason"], "urgent maintenance")
        self.assertEqual(sling["forced_overrides"][0]["wip_count"], 0)
        self.assertTrue((self.root / ".shipyard" / "worktrees" / sling["run_id"]).is_dir())

    def test_yaml_eof_keep_chomp_adjacent_flow_escaped_newline_and_exp_floats(self) -> None:
        self.assertEqual(broker._parse_yaml_document("a: |+\n  hi\n"), {"a": "hi\n"})
        self.assertEqual(broker._parse_yaml_document("a: >+\n  hi\n"), {"a": "hi\n"})
        self.assertEqual(broker._parse_yaml_document("a: |+\n  hi\n\n"), {"a": "hi\n\n"})
        self.assertEqual(broker._parse_yaml_document("a: |+\n"), {"a": ""})
        self.assertEqual(
            broker._parse_yaml_document('a: [\n  "hello\\\n  world"\n]\n'),
            {"a": ["helloworld"]},
        )
        self.assertEqual(
            broker._parse_yaml_document('a: [\n  "hello\\\n  "\n]\n'),
            {"a": ["hello"]},
        )
        self.assertEqual(broker._parse_yaml_document("a: 1e3\n"), {"a": 1000.0})

        for bad in (
            "a: [[1, 2] [3, 4]]\n",
            "a: [{x: 1} {y: 2}]\n",
            "a: [1, 2}\n",
            "a: 1e500\n",
            "a: [x, 1e500]\n",
        ):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    broker._parse_yaml_document(bad)

    def test_launch_binding_config_and_packet_fail_before_sea_trials(self) -> None:
        harbor = self.commission_sample_ship(
            sea_trial_cmd=[
                sys.executable,
                "-c",
                "from pathlib import Path; Path('trial_ran.txt').write_text('ran\\n', encoding='utf-8')",
            ]
        )
        sentinel = harbor / "trial_ran.txt"
        if sentinel.exists():
            sentinel.unlink()

        binding_path = harbor / "harbor-binding.json"
        binding_path.write_text(
            json.dumps({"engine_bindings": {"builder": {"provider": "UNBOUND"}}}),
            encoding="utf-8",
        )
        unbound = self.run_sy("launch", str(harbor), "--json")
        self.assertEqual(unbound.returncode, 1)
        self.assertIn("unbound engine_room roles", json.loads(unbound.stdout)["error"])
        self.assertFalse(sentinel.exists())
        self.write_valid_binding(harbor)

        missing_pkt = self.run_sy(
            "launch", str(harbor), "--execute", "--packet", str(self.root / "missing.toml"), "--json"
        )
        self.assertEqual(missing_pkt.returncode, 1)
        self.assertFalse(sentinel.exists())

        order = self.write_packet()
        missing_cfg = self.run_sy(
            "launch",
            str(harbor),
            "--execute",
            "--packet",
            str(order),
            "--config",
            str(self.root / "missing.toml"),
            "--json",
        )
        self.assertEqual(missing_cfg.returncode, 1)
        self.assertIn("configuration not found", json.loads(missing_cfg.stdout)["error"])
        self.assertFalse(sentinel.exists())

        empty_dir = self.run_sy("launch", "   ", "--json")
        self.assertEqual(empty_dir.returncode, 1)
        self.assertIn("harbor_dir must not be empty", json.loads(empty_dir.stdout)["error"])

        real_manifest = harbor / "real-ship.yaml"
        (harbor / "ship.yaml").rename(real_manifest)
        (harbor / "ship.yaml").symlink_to(real_manifest)
        symlink_proc = self.run_sy("launch", str(harbor), "--dry-run", "--json")
        self.assertEqual(symlink_proc.returncode, 1)
        self.assertIn("regular file", json.loads(symlink_proc.stdout)["error"])
        self.assertFalse(sentinel.exists())


if __name__ == "__main__":
    unittest.main()
