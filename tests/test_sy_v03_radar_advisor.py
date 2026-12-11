"""v0.3 Radar, safety, and small integration regressions."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import tomllib
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from conformance import run_conformance
from shipyard.adapters import format_command
from shipyard.radar import load_feed, load_inventory, scan
from shipyard.packet import validate_material_readiness


class _FeedHandler(BaseHTTPRequestHandler):
    payload = b'{"items":[{"id":"http-signal","packages":["sample-runtime"]}]}'
    redirect = False

    def do_GET(self) -> None:  # noqa: N802 - standard library handler API
        if self.redirect:
            self.send_response(302)
            self.send_header("Location", "/feed")
            self.end_headers()
            return
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(self.payload)))
        self.end_headers()
        self.wfile.write(self.payload)

    def log_message(self, fmt: str, *args: object) -> None:
        return


class RadarV03Tests(unittest.TestCase):
    @staticmethod
    def _git(root: Path, *args: str) -> str:
        return subprocess.check_output(["git", *args], cwd=root, text=True).strip()

    def _voyage(self, root: Path, *, verifier_mode: str = "ACCEPT", advisor: Path | None = None,
                wip: list[str] | None = None, max_wip: int = 2, dock: str = "local",
                remote: Path | None = None) -> Path:
        subprocess.run(["git", "init", "-b", "main"], cwd=root, check=True, capture_output=True)
        (root / "README.md").write_text("base\n", encoding="utf-8")
        builder = root / "builder.py"
        builder.write_text("""import os, subprocess
from pathlib import Path
Path('README.md').write_text('round-' + os.environ['SY_ROUND'] + '\\n')
subprocess.run(['git', 'add', 'README.md'], check=True)
subprocess.run(['git', '-c', 'user.name=Builder', '-c', 'user.email=builder@example.invalid', 'commit', '-m', 'build'], check=True, capture_output=True)
print('BUILDER_COMMIT: ' + subprocess.check_output(['git', 'rev-parse', 'HEAD'], text=True).strip())
""", encoding="utf-8")
        verifier = root / "verifier.py"
        verdict_line = "print('OPERATOR_VERDICT: ' + ('REVISE' if os.environ['SY_ROUND'] == '0' else 'ACCEPT'))" if verifier_mode == "REVISE" else "print('OPERATOR_VERDICT: ACCEPT')"
        verifier.write_text(f"""import subprocess, os
head = subprocess.check_output(['git', 'rev-parse', 'HEAD'], text=True).strip()
{verdict_line}
print('REVIEWED_COMMIT: ' + head)
print('PAID_COST_USD: 0.25')
""", encoding="utf-8")
        files = [builder, verifier]
        advisor_command = []
        if advisor:
            files.append(advisor)
            advisor_command = [sys.executable, str(advisor)]
        subprocess.run(["git", "add", *[str(path) for path in files], "README.md"], cwd=root, check=True)
        subprocess.run(["git", "-c", "user.name=Test", "-c", "user.email=test@example.invalid", "commit", "-m", "base"], cwd=root, check=True, capture_output=True)
        command = lambda path: json.dumps([sys.executable, str(path)])
        remote_line = f"remote = {json.dumps(str(remote))}" if remote else ""
        (root / "shipyard.toml").write_text(f'''[yard]
name = "test"
base_branch = "main"
[gates]
max_wip = {max_wip}
max_revise = 1
wip_check_command = {json.dumps(wip or [])}
enforce_zone_scope = false
zone_paths = []
[adapters.builder]
command = {command(builder)}
family = "builder"
[adapters.verifier]
command = {command(verifier)}
family = "verifier"
[adapters.advisor]
name = "revision"
family = "advisor"
command = {json.dumps(advisor_command)}
timeout_s = 30
[dock]
pr_command = []
merge_command = []
{remote_line}
''', encoding="utf-8")
        packet = root / "packet.toml"
        packet.write_text('''packet_id = "pkt_test"
task_id = "tsk_test1234"
objective = "Make the requested deterministic change."
branch = "task/test"
base_branch = "main"
target_files = ["README.md"]
pre_outfit = ["true"]
''', encoding="utf-8")
        return packet

    def _run_sling(self, root: Path, packet: Path, dock: str = "local", *extra: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run([sys.executable, "-m", "shipyard.cli", "sling", "--packet", str(packet), "--dock", dock, "--json", *extra], cwd=root, env={**os.environ, "PYTHONPATH": str(ROOT)}, capture_output=True, text=True)

    def test_local_scan_matches_components_and_contracts(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            feed = root / "feed.json"
            feed.write_text(json.dumps({"advisories": [
                {"signal_id": "one", "affected_components": ["Runtime"], "severity": "warning", "summary": "Review runtime"},
                {"signal_id": "two", "packages": ["absent"], "severity": "critical", "summary": "No match"},
            ]}), encoding="utf-8")
            inventory = root / "inventory.json"
            inventory.write_text(json.dumps({"nodes": [{"node_id": "app", "tier": 2, "packages": [{"name": "runtime", "version": "1"}]}]}), encoding="utf-8")
            records = scan(feed, inventory, orders_dir=root / "orders", shipyard_root=root / ".shipyard")
            self.assertEqual(len(records), 1)
            self.assertEqual(run_conformance.validate_document("radar", records[0]), [])
            memory = next(iter(__import__("shipyard.logbook", fromlist=["Logbook"]).Logbook(root / ".shipyard").list_memory()))
            self.assertEqual(run_conformance.validate_document("memory", memory), [])
            projection = json.loads((root / ".shipyard/projections/latest.json").read_text())
            self.assertEqual(run_conformance.validate_document("projection", projection), [])
            self.assertEqual(len(list((root / "orders").glob("*.toml"))), 1)
            scan(feed, inventory, shipyard_root=root / ".shipyard")
            book_path = root / ".shipyard/logbook.db"
            import sqlite3
            with sqlite3.connect(book_path) as db:
                self.assertEqual(db.execute("SELECT COUNT(*) FROM memory_records").fetchone()[0], 1)

    def test_tier_three_is_brief_only(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "feed.json").write_text(json.dumps([{"id": "host", "products": ["os"], "summary": "Host review"}]))
            (root / "inventory.json").write_text(json.dumps({"nodes": [{"node_id": "host-a", "tier": 3, "components": [{"name": "OS", "version": "1"}]}]}))
            scan(root / "feed.json", root / "inventory.json", orders_dir=root / "orders", shipyard_root=root / ".shipyard")
            self.assertEqual(list((root / "orders").glob("*.toml")), [])
            self.assertEqual(len(list((root / "orders").glob("*.drydock-brief.json"))), 1)

    def test_remote_and_symlink_boundaries(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            feed = root / "feed.json"
            feed.write_text("[]")
            link = root / "link.json"
            link.symlink_to(feed)
            with self.assertRaises(OSError):
                load_feed(link)
            with self.assertRaises(ValueError):
                load_feed("file://" + str(feed))
            try:
                server = ThreadingHTTPServer(("127.0.0.1", 0), _FeedHandler)
            except PermissionError:
                self.skipTest("network sockets are unavailable in this test environment")
            thread = __import__("threading").Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                url = f"http://127.0.0.1:{server.server_port}/feed"
                self.assertEqual(len(load_feed(url)), 1)
                _FeedHandler.redirect = True
                with self.assertRaises(ValueError):
                    load_feed(url)
            finally:
                _FeedHandler.redirect = False
                server.shutdown()

    def test_hostile_signal_is_contained_and_toml_safe(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "feed.json").write_text(json.dumps({"items": [{"signal_id": '../../bad\"\\nbranch = \"evil', "packages": ["x"], "summary": 'quote " and slash \\'}]}))
            (root / "inventory.json").write_text(json.dumps({"nodes": [{"node_id": "/tmp/pwn", "tier": 2, "packages": [{"name": "x", "version": "1"}]}]}))
            emit = root / "emit"
            scan(root / "feed.json", root / "inventory.json", orders_dir=emit, shipyard_root=root / ".shipyard")
            files = list(emit.iterdir())
            self.assertEqual(len(files), 1)
            self.assertTrue(files[0].resolve().is_relative_to(emit.resolve()))
            parsed = tomllib.loads(files[0].read_text())
            self.assertEqual(validate_material_readiness(parsed), [])
            self.assertNotIn("evil", parsed["packet_id"])

    def test_inventory_strict_types_and_rss_description(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            bad = root / "bad.json"
            bad.write_text(json.dumps({"nodes": [{"node_id": "n", "tier": True, "packages": []}]}))
            with self.assertRaises(ValueError):
                load_inventory(bad)
            bad.write_text(json.dumps({"nodes": [{"node_id": " ", "tier": 1, "packages": [], "pre_outfit": "echo"}]}))
            with self.assertRaises(ValueError):
                load_inventory(bad)
            feed = root / "feed.xml"
            feed.write_text('<rss><channel><item><id>r</id><description>retained</description><package>x</package></item></channel></rss>')
            self.assertEqual(load_feed(feed)[0]["summary"], "retained")

    def test_radar_scan_config_empty_and_projection_rebuild(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "feed.json").write_text(json.dumps([{"id": "x", "packages": ["p"]}]))
            (root / "inventory.json").write_text(json.dumps({"nodes": [{"node_id": "n", "tier": 1, "packages": [{"name": "p", "version": "1"}]}]}))
            projection = root / ".shipyard/projections/latest.json"
            projection.parent.mkdir(parents=True)
            projection.write_text(json.dumps({"entities": "bad", "pulses": [], "coverage": []}))
            scan(root / "feed.json", root / "inventory.json", shipyard_root=root / ".shipyard")
            rebuilt = json.loads(projection.read_text())
            self.assertIsInstance(rebuilt["entities"], list)
            result = subprocess.run([sys.executable, "-m", "shipyard.cli", "radar", "scan", "--feed", str(root / "feed.json"), "--inventory", str(root / "inventory.json"), "--config="], cwd=ROOT, capture_output=True, text=True, env={**os.environ, "PYTHONPATH": str(ROOT)})
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("config path must not be empty", result.stderr)

    def test_inventory_symlink_and_single_pass_formatting(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            inventory = root / "inventory.json"
            inventory.write_text('{"nodes": []}')
            link = root / "inventory-link.json"
            link.symlink_to(inventory)
            with self.assertRaises(OSError):
                load_inventory(link)
        self.assertEqual(format_command(["{title}", "{pr_url}"], {"title": "{pr_url}", "pr_url": "URL"}), ["{pr_url}", "URL"])

    def test_config_equals_form_fails_closed(self) -> None:
        result = subprocess.run([sys.executable, "-m", "shipyard.cli", "status", "--config=/nonexistent.toml"], cwd=ROOT, capture_output=True, text=True, env={**os.environ, "PYTHONPATH": str(ROOT)})
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("configuration not found", result.stderr)

    def test_advisor_wakes_only_for_revision_and_is_telemetried(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            subprocess.run(["git", "init", "-b", "main"], cwd=root, check=True, capture_output=True)
            (root / "README.md").write_text("base\n")
            subprocess.run(["git", "add", "README.md"], cwd=root, check=True)
            subprocess.run(["git", "-c", "user.name=Test", "-c", "user.email=test@example.invalid", "commit", "-m", "base"], cwd=root, check=True, capture_output=True)
            builder = root / "builder.py"
            builder.write_text("""import os
import subprocess
from pathlib import Path
if os.environ['SY_ROUND'] == '1':
    assert 'ADVISOR GUIDANCE:' in Path(os.environ['SY_PROMPT_FILE']).read_text()
Path('README.md').write_text('fixed\\n' if os.environ['SY_ROUND'] != '0' else 'first\\n')
subprocess.run(['git', 'add', 'README.md'], check=True)
subprocess.run(['git', '-c', 'user.name=Builder', '-c', 'user.email=builder@example.invalid', 'commit', '-m', 'build'], check=True, capture_output=True)
print('BUILDER_COMMIT: ' + subprocess.check_output(['git', 'rev-parse', 'HEAD'], text=True).strip())
""", encoding="utf-8")
            verifier = root / "verifier.py"
            verifier.write_text("""import os
import subprocess
head = subprocess.check_output(['git', 'rev-parse', 'HEAD'], text=True).strip()
print('OPERATOR_VERDICT: ' + ('REVISE' if os.environ['SY_ROUND'] == '0' else 'ACCEPT'))
print('REVIEWED_COMMIT: ' + head)
print('PAID_COST_USD: 0.25')
""", encoding="utf-8")
            advisor = root / "advisor.py"
            advisor.write_text("""from pathlib import Path
import os
prompt = Path(os.environ['SY_PROMPT_FILE']).read_text()
assert 'feedback' in prompt
assert Path(os.environ['SY_DIFF_FILE']).exists()
assert os.environ['SY_BASE_SHA']
assert Path.cwd() == Path(os.environ['SY_PROMPT_FILE']).parent
print('Use the revision guidance.')
print('PAID_COST_USD: 0.50')
""", encoding="utf-8")
            outfit = root / "outfit.py"
            outfit.write_text("""import os, sys
sys.exit(1 if os.environ['SY_ROUND'] == '0' else 0)
""", encoding="utf-8")
            packet = root / "packet.toml"
            packet.write_text(f'''packet_id = "pkt_advisor"
task_id = "tsk_advisor1234"
objective = "Make the requested deterministic change."
branch = "task/advisor"
base_branch = "main"
target_files = ["README.md"]
pre_outfit = [{json.dumps(f"{sys.executable} {outfit}")}]
''', encoding="utf-8")
            command = lambda path: json.dumps([sys.executable, str(path)])
            (root / "shipyard.toml").write_text(f'''[yard]
name = "test"
base_branch = "main"
[gates]
max_wip = 2
max_revise = 1
wip_check_command = []
enforce_zone_scope = false
zone_paths = []
[adapters.builder]
command = {command(builder)}
family = "builder"
[adapters.verifier]
command = {command(verifier)}
family = "verifier"
[adapters.advisor]
name = "revision"
family = "builder"
command = {command(advisor)}
timeout_s = 30
[dock]
pr_command = []
merge_command = []
''', encoding="utf-8")
            result = subprocess.run([sys.executable, "-m", "shipyard.cli", "sling", "--packet", str(packet), "--dock", "local", "--json"], cwd=root, env={**os.environ, "PYTHONPATH": str(ROOT)}, capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
            receipt = json.loads(result.stdout)
            self.assertEqual(receipt["advisor_calls"], 1)
            self.assertEqual(receipt["formula"]["run_telemetry"]["notes_count"], 1)
            self.assertEqual(receipt["formula"]["run_telemetry"]["paid_cost_usd"], 0.75)

    def test_advisor_silent_on_round0_accept(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            marker = root / "advisor-called"
            advisor = root / "advisor.py"
            advisor.write_text(f"from pathlib import Path\nPath({str(marker)!r}).write_text('called')\nprint('PAID_COST_USD: 0.1')\n", encoding="utf-8")
            packet = self._voyage(root, advisor=advisor)
            result = self._run_sling(root, packet)
            self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
            receipt = json.loads(result.stdout)
            self.assertFalse(marker.exists())
            self.assertEqual(receipt["advisor_calls"], 0)
            self.assertEqual(receipt["formula"]["run_telemetry"]["notes_count"], 0)

    def test_advisor_after_verifier_revise_and_mutated_worktree_and_bad_cost(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            advisor = root / "advisor.py"
            advisor.write_text("""from pathlib import Path
import os
assert 'VERIFIER REVISE' in Path(os.environ['SY_PROMPT_FILE']).read_text()
print('ADVISOR GUIDANCE: fix it')
print('PAID_COST_USD: 0.5')
""", encoding="utf-8")
            packet = self._voyage(root, verifier_mode="REVISE", advisor=advisor)
            result = self._run_sling(root, packet)
            self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
            receipt = json.loads(result.stdout)
            self.assertEqual(receipt["advisor_calls"], 1)
            self.assertEqual(receipt["formula"]["run_telemetry"]["notes_count"], 1)

        for advisor_body, expected in (
            ("from pathlib import Path\nimport os\nPath(os.environ['SY_WORKTREE'], 'README.md').write_text('tampered')\nprint('PAID_COST_USD: 0')\n", "advisor_mutated_worktree"),
            ("print('PAID_COST_USD: NaN')\n", "advisor paid_cost_usd is invalid"),
            ("print('PAID_COST_USD: -1')\n", "advisor paid_cost_usd is invalid"),
        ):
            with tempfile.TemporaryDirectory() as folder:
                root = Path(folder)
                advisor = root / "advisor.py"
                advisor.write_text(advisor_body, encoding="utf-8")
                packet = self._voyage(root, verifier_mode="REVISE", advisor=advisor)
                result = self._run_sling(root, packet)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(expected, result.stderr + result.stdout)

    def test_dock_pr_and_dock_merge_and_wip_check_command_and_projection_preservation(self) -> None:
        for dock in ("pr", "merge"):
            with tempfile.TemporaryDirectory() as folder:
                root = Path(folder)
                remote = root / "remote.git"
                subprocess.run(["git", "init", "--bare", str(remote)], check=True, capture_output=True)
                packet = self._voyage(root, remote=remote)
                pr = root / "pr.py"
                pr.write_text(f"""import os, subprocess
assert subprocess.run(['git', 'push', {str(remote)!r}, os.environ['SY_BRANCH']], check=True).returncode == 0
assert subprocess.check_output(['git', '--git-dir', {str(remote)!r}, 'show-ref'], text=True)
print('PR_URL: https://example.invalid/pr/1')
""", encoding="utf-8")
                merge = root / "merge.py"
                merge.write_text("""import os
assert os.environ['SY_PR_URL'] == 'https://example.invalid/pr/1'
assert len(os.environ['SY_HEAD_SHA']) == 40
assert os.environ['SY_BRANCH'] == 'task/test'
print('merged')
""", encoding="utf-8")
                (root / "shipyard.toml").write_text((root / "shipyard.toml").read_text().replace('pr_command = []', f'pr_command = [{json.dumps(sys.executable)}, {json.dumps(str(pr))}]').replace('merge_command = []', f'merge_command = [{json.dumps(sys.executable)}, {json.dumps(str(merge))}]'), encoding="utf-8")
                result = self._run_sling(root, packet, dock)
                self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
                receipt = json.loads(result.stdout)
                self.assertEqual(receipt["pr_url"], "https://example.invalid/pr/1")
                self.assertIn("refs/heads/task/test", self._git(root, "--git-dir", str(remote), "show-ref"))

        for command, expected in (([sys.executable, "-c", "import sys; sys.exit(1)"], "wip_check_command failed"), ([sys.executable, "-c", "print('not-an-int')"], "wip_check_command failed")):
            with tempfile.TemporaryDirectory() as folder:
                root = Path(folder)
                packet = self._voyage(root, wip=command)
                result = self._run_sling(root, packet)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(expected, result.stderr + result.stdout)

        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            packet = self._voyage(root, wip=[sys.executable, "-c", "print(2)"], max_wip=2)
            projection = root / ".shipyard/projections/latest.json"
            projection.parent.mkdir(parents=True)
            sentinel = '{"schema_version":"projection.v1","marker":"keep-me"}\n'
            projection.write_text(sentinel, encoding="utf-8")
            result = self._run_sling(root, packet)
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual(projection.read_text(encoding="utf-8"), sentinel)

    def test_radar_remote_block_mitigated_tier3_hostile_force_reason_and_pack_schema(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            with self.assertRaises(ValueError):
                load_feed("http://example.com/feed.json")
            feed = root / "feed.json"
            feed.write_text(json.dumps({"items": [{"signal_id": "edge", "packages": ["x"], "tags": ["fixed"], "mitigated_at_edge": True}]}), encoding="utf-8")
            inventory = root / "inventory.json"
            inventory.write_text(json.dumps({"nodes": [{"node_id": "n", "tier": 2, "packages": [{"name": "x", "version": "1"}], "edge_mitigated_tags": ["fixed"]}]}), encoding="utf-8")
            self.assertEqual(scan(feed, inventory, orders_dir=root / "emit", shipyard_root=root / ".shipyard"), [])
            feed.write_text(json.dumps({"items": [{"signal_id": "../../escape-tier3", "packages": ["x"]}, {"signal_id": "/tmp/pwn-tier3", "packages": ["x"]}]}), encoding="utf-8")
            inventory.write_text(json.dumps({"nodes": [{"node_id": "n", "tier": 3, "packages": [{"name": "x", "version": "1"}]}]}), encoding="utf-8")
            emit = root / "emit"
            scan(feed, inventory, orders_dir=emit, shipyard_root=root / ".shipyard")
            self.assertEqual(list(emit.glob("*.order.toml")), [])
            self.assertEqual(len(list(emit.glob("*.drydock-brief.json"))), 2)
            self.assertTrue(all(path.resolve().is_relative_to(emit.resolve()) for path in emit.iterdir()))
            self.assertEqual(run_conformance.validate_document("pack", json.loads((ROOT / "examples/packs/security-radar.json").read_text())), [])

        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            packet = self._voyage(root, max_wip=0)
            result = self._run_sling(root, packet, "local", "--force", "--force-reason=--config=foo")
            self.assertEqual(result.returncode, 0, result.stderr + result.stdout)


if __name__ == "__main__":
    unittest.main()
