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


if __name__ == "__main__":
    unittest.main()
