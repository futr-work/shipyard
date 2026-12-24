"""Unit and mock-HTTP integration tests for `sy berth join` & multi-port Logbook sync."""

from __future__ import annotations

import json
import os
import socket
import stat
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from shipyard import berth_join
from shipyard.berth import HOST_ONLY_ENV
from shipyard.berth_join import contains_secret_leak, parse_env_file, redact_text
from shipyard.cli import main as sy_main
from shipyard.logbook import Logbook


class _HarborStubState:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.requests: list[dict[str, Any]] = []
        self.jobs: list[dict[str, Any]] = []
        self.receipts: list[dict[str, Any]] = []
        self.logbook_batches: list[dict[str, Any]] = []
        self.synced_keys_seen: set[str] = set()
        self.fail_logbook_sync = False
        self.registered_berths: list[dict[str, Any]] = []
        self.heartbeats: list[dict[str, Any]] = []
        self.next_berth_seq = 1
        self.issued_berth_token = "hbrt_" + "stub_" + "0001"
        self.issued_session_token = "hbsess_" + "stub_" + "0001"


def _make_handler(state: _HarborStubState):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            return

        def _send_json(self, code: int, payload: Any, extra_headers: dict[str, str] | None = None) -> None:
            body = json.dumps(payload).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            if extra_headers:
                for k, v in extra_headers.items():
                    self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)

        def _read_json(self) -> Any:
            length = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(length).decode("utf-8") if length > 0 else ""
            return json.loads(raw) if raw.strip() else {}

        def _record(self, raw_body: Any) -> None:
            with state.lock:
                state.requests.append(
                    {
                        "method": self.command,
                        "path": self.path,
                        "headers": {k.lower(): v for k, v in self.headers.items()},
                        "body": raw_body,
                    }
                )

        def do_POST(self) -> None:
            body = self._read_json()
            self._record(body)

            if self.path == "/api/auth/login":
                org_slug = body.get("org_slug") or "acme-dev"
                self._send_json(
                    200,
                    {
                        "ok": True,
                        "user": {"id": "usr_1", "email": body.get("email"), "org_slug": org_slug},
                        "sessionToken": state.issued_session_token,
                    },
                    extra_headers={"Set-Cookie": f"harbor_session={state.issued_session_token}; HttpOnly; Path=/"},
                )
                return

            if self.path == "/api/berths/register":
                auth = self.headers.get("Authorization", "")
                code = body.get("registration_code")
                if code is not None and code != "hbrc_stub_ok":
                    self._send_json(401, {"error": "invalid_registration_code"})
                    return
                if code is None and state.issued_session_token not in auth and state.issued_session_token not in self.headers.get("Cookie", ""):
                    self._send_json(401, {"error": "unauthorized"})
                    return
                with state.lock:
                    berth_id = f"brt_{state.next_berth_seq}"
                    state.next_berth_seq += 1
                    berth = {
                        "id": berth_id,
                        "org_slug": "acme-dev",
                        "scope": "tenant",
                        "name": body.get("name"),
                        "mode": body.get("mode"),
                        "status": "online",
                        "capabilities": body.get("capabilities", []),
                    }
                    state.registered_berths.append(berth)
                self._send_json(201, {"ok": True, "berth": berth, "berthToken": state.issued_berth_token})
                return

            if self.path.startswith("/api/berths/") and self.path.endswith("/heartbeat"):
                auth = self.headers.get("Authorization", "")
                if auth != f"Bearer {state.issued_berth_token}":
                    self._send_json(401, {"error": "invalid berth token"})
                    return
                berth_id = self.path.split("/")[3]
                with state.lock:
                    state.heartbeats.append({"berth_id": berth_id, "status": body.get("status", "online")})
                self._send_json(200, {"ok": True, "berth": {"id": berth_id, "status": "online"}})
                return

            if self.path.startswith("/api/berths/") and self.path.endswith("/pull"):
                auth = self.headers.get("Authorization", "")
                if auth != f"Bearer {state.issued_berth_token}":
                    self._send_json(401, {"error": "invalid berth token"})
                    return
                with state.lock:
                    job = state.jobs.pop(0) if state.jobs else None
                if job is None:
                    self._send_json(200, {"ok": True, "job": None})
                else:
                    self._send_json(200, job)
                return

            if self.path.startswith("/api/berths/") and self.path.endswith("/receipt"):
                auth = self.headers.get("Authorization", "")
                if auth != f"Bearer {state.issued_berth_token}":
                    self._send_json(401, {"error": "invalid berth token"})
                    return
                with state.lock:
                    state.receipts.append(body)
                self._send_json(200, {"ok": True, "duplicate": False, "receipt": body})
                return

            if self.path == "/api/logbook/sync":
                auth = self.headers.get("Authorization", "")
                if auth != f"Bearer {state.issued_berth_token}":
                    self._send_json(401, {"error": "invalid berth token"})
                    return
                with state.lock:
                    if state.fail_logbook_sync:
                        self._send_json(503, {"error": "temporarily unavailable"})
                        return
                    entries = body.get("entries", [])
                    accepted = 0
                    dedup = 0
                    for e in entries:
                        k = e.get("idempotency_key")
                        if k in state.synced_keys_seen:
                            dedup += 1
                        else:
                            state.synced_keys_seen.add(k)
                            accepted += 1
                    state.logbook_batches.append(body)
                self._send_json(200, {"accepted": accepted, "deduplicated": dedup, "rejected": 0, "errors": []})
                return

            self._send_json(404, {"error": "not found"})

    return Handler


def _make_job(
    *,
    run_id: str,
    ship_id: str,
    slug: str,
    command: list[str],
    secret_slots: list[dict[str, Any]] | None = None,
    topology: str = "hub_and_spoke",
    replicate_kinds: list[str] | None = None,
) -> dict[str, Any]:
    return {
        "run": {
            "id": run_id,
            "org_slug": "acme-dev",
            "ship_id": ship_id,
            "target_berth_mode": "byob",
            "status": "claimed",
        },
        "ship": {
            "id": ship_id,
            "org_slug": "acme-dev",
            "package_id": f"@futr-work/{slug}",
            "slug": slug,
            "title": "Test Ship",
            "berth_mode": "byob",
            "engine_bindings": {
                "builder": {"tier": "builder", "provider": "anthropic", "model": "claude-sonnet", "family": "anthropic"},
                "auditor": {"tier": "auditor", "provider": "openai", "model": "gpt-5", "family": "openai"},
            },
            "rigging": {
                "secret_slots": secret_slots or [],
            },
            "logbook_policy": {
                "profile": "lite",
                "scope": "shipyard",
                "privacy_fence": "tenant_only",
                "sync_topology": topology,
                "cross_tenant_allowed": False,
                "replicate_kinds": replicate_kinds or ["fact", "receipt", "lesson"],
            },
        },
        "execution_spec": {
            "image": "alpine:3.20",
            "command": command,
            "network": "none",
            "cpus": "1",
            "memory": "512m",
            "pids": 256,
            "sea_trials": [command],
        },
    }


def _write_ship(directory: Path) -> None:
    """Put a minimal ship manifest in ``directory`` so the berth will run it."""
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "ship.json").write_text(json.dumps({"hull": {"id": directory.name}}), encoding="utf-8")


class BerthJoinTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.state = _HarborStubState()
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), _make_handler(self.state))
        self.port = self.server.server_port
        self.harbor_url = f"http://127.0.0.1:{self.port}"
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.tmp.cleanup()

    def _run_cli(self, *args: str, env_override: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
        env = os.environ.copy()
        env["PYTHONPATH"] = str(ROOT)
        if env_override:
            env.update(env_override)
        return subprocess.run(
            [sys.executable, "-m", "shipyard.cli", *args],
            cwd=self.root,
            env=env,
            capture_output=True,
            text=True,
        )

    def test_register_persists_0600_and_reuses_state(self) -> None:
        state_dir = self.root / "berth-state"
        pw = "pass" + "-fixture-01"
        res1 = self._run_cli(
            "berth", "join",
            "--harbor-url", self.harbor_url,
            "--berth-name", "mac-mini-1",
            "--login-email", "ops@acme.invalid",
            "--login-password", pw,
            "--org", "acme-dev",
            "--state-dir", str(state_dir),
            "--once",
            "--json",
        )
        self.assertEqual(res1.returncode, 0, res1.stdout + res1.stderr)
        out1 = json.loads(res1.stdout)
        self.assertTrue(out1["ok"])
        self.assertTrue(out1["idle"])
        self.assertEqual(out1["berth_id"], "brt_1")

        state_file = state_dir / "berth-state.json"
        self.assertTrue(state_file.is_file())
        self.assertEqual(stat.S_IMODE(state_file.stat().st_mode), 0o600)
        persisted = json.loads(state_file.read_text(encoding="utf-8"))
        self.assertEqual(persisted["berth_id"], "brt_1")
        self.assertEqual(persisted["berth_name"], "mac-mini-1")
        self.assertEqual(persisted["org_slug"], "acme-dev")
        self.assertEqual(self.state.registered_berths[0]["mode"], "byob")
        self.assertEqual(self.state.registered_berths[0]["capabilities"], ["worktree", "logbook-sync"])

        # Second invocation with same state_dir reuses berth-state.json without login/register.
        req_count_before = len(self.state.requests)
        res2 = self._run_cli(
            "berth", "join",
            "--harbor-url", self.harbor_url,
            "--berth-name", "mac-mini-1",
            "--state-dir", str(state_dir),
            "--once",
            "--json",
        )
        self.assertEqual(res2.returncode, 0, res2.stdout + res2.stderr)
        paths_called = [r["path"] for r in self.state.requests[req_count_before:]]
        self.assertNotIn("/api/auth/login", paths_called)
        self.assertNotIn("/api/berths/register", paths_called)
        self.assertIn("/api/berths/brt_1/heartbeat", paths_called)
        self.assertIn("/api/berths/brt_1/pull", paths_called)

    def test_airgapped_local_secrets_and_redaction(self) -> None:
        state_dir = self.root / "berth-state"
        ship_dir = self.root / "ship-repo"
        _write_ship(ship_dir)
        secrets_file = self.root / "local.env"
        local_secret = "local_" + "slot_" + "secret_xyz987"
        ambient_secret = "ambient_" + "host_" + "leak_999"
        leaked_sk = "sk-" + "ant-" + "fixture12345678"
        secrets_file.write_text(f"# local secrets\nLOCAL_API_KEY=\"{local_secret}\"\n", encoding="utf-8")

        # Job 1: clean output verifies secret is injected locally and never sent over HTTP.
        cmd_clean = [
            sys.executable,
            "-c",
            "import os, json; "
            "assert os.environ.get('LOCAL_API_KEY') != ''; "
            "assert 'AMBIENT_HOST_CRED' not in os.environ; "
            "print(json.dumps({'ok': True, 'len': len(os.environ['LOCAL_API_KEY'])}))",
        ]
        self.state.jobs.append(
            _make_job(
                run_id="run_clean",
                ship_id="shp_1",
                slug="airgap-ship",
                command=cmd_clean,
                secret_slots=[{"name": "LOCAL_API_KEY", "scope": "read", "required": True}],
            )
        )

        # Job 2: noisy output accidentally prints the local secret + an sk- token; must be scrubbed before HTTP.
        cmd_leaky = [
            sys.executable,
            "-c",
            f"import os; print('leaked=' + os.environ['LOCAL_API_KEY'] + ' tok={leaked_sk}')",
        ]
        self.state.jobs.append(
            _make_job(
                run_id="run_leaky",
                ship_id="shp_1",
                slug="airgap-ship",
                command=cmd_leaky,
                secret_slots=[{"name": "LOCAL_API_KEY", "scope": "read", "required": True}],
            )
        )

        pw = "pass" + "-fixture-02"
        rc1 = sy_main(
            [
                "berth", "join",
                "--harbor-url", self.harbor_url,
                "--berth-name", "airgap-box",
                "--login-email", "ops@acme.invalid",
                "--login-password", pw,
                "--ship-dir", str(ship_dir),
                "--secrets-file", str(secrets_file),
                "--state-dir", str(state_dir),
                "--once",
                "--json",
            ]
        )
        self.assertEqual(rc1, 0)

        res2 = self._run_cli(
            "berth", "join",
            "--harbor-url", self.harbor_url,
            "--berth-name", "airgap-box",
            "--ship-dir", str(ship_dir),
            "--secrets-file", str(secrets_file),
            "--state-dir", str(state_dir),
            "--once",
            "--json",
            env_override={"AMBIENT_HOST_CRED": ambient_secret},
        )
        self.assertEqual(res2.returncode, 0, res2.stdout + res2.stderr)

        self.assertEqual(len(self.state.receipts), 2)
        r_clean, r_leaky = self.state.receipts
        self.assertEqual(r_clean["status"], "accepted")
        self.assertTrue(r_clean["gate_summary"]["zero_secrets_in_output"])
        self.assertTrue(r_clean["gate_summary"]["sea_trials_ok"])

        self.assertEqual(r_leaky["status"], "failed")
        self.assertFalse(r_leaky["gate_summary"]["zero_secrets_in_output"])
        self.assertIn("[REDACTED]", r_leaky["output_summary"])

        # Assert NO outbound HTTP request ever contained the local secret, ambient secret, or leaked_sk.
        serialized_reqs = json.dumps(self.state.requests)
        self.assertNotIn(local_secret, serialized_reqs)
        self.assertNotIn(ambient_secret, serialized_reqs)
        self.assertNotIn(leaked_sk, serialized_reqs)

    def test_missing_required_local_secret_fails_closed(self) -> None:
        state_dir = self.root / "berth-state"
        marker = self.root / "should_not_exist.txt"
        self.state.jobs.append(
            _make_job(
                run_id="run_missing_secret",
                ship_id="shp_missing",
                slug="missing-secret-ship",
                command=[sys.executable, "-c", f"open({str(marker)!r}, 'w').write('ran')"],
                secret_slots=[{"name": "REQUIRED_LOCAL_SLOT", "scope": "write", "required": True}],
            )
        )
        pw = "pass" + "-fixture-03"
        rc = sy_main(
            [
                "berth", "join",
                "--harbor-url", self.harbor_url,
                "--berth-name", "fail-closed-box",
                "--login-email", "ops@acme.invalid",
                "--login-password", pw,
                "--state-dir", str(state_dir),
                "--once",
            ]
        )
        self.assertEqual(rc, 0)
        self.assertFalse(marker.exists())
        self.assertEqual(len(self.state.receipts), 1)
        receipt = self.state.receipts[0]
        self.assertEqual(receipt["status"], "failed")
        self.assertEqual(receipt["exit_code"], 1)
        self.assertFalse(receipt["gate_summary"]["sea_trials_ok"])
        self.assertIn("missing local secret slot: REQUIRED_LOCAL_SLOT", receipt["output_summary"])

    def test_missing_ship_files_fail_without_running_the_queued_command(self) -> None:
        marker = self.root / "should_not_exist.txt"
        no_manifest = self.root / "no-manifest"
        no_manifest.mkdir()
        (no_manifest / "README.md").write_text("not a ship\n", encoding="utf-8")
        a_file = self.root / "a-file"
        a_file.write_text("", encoding="utf-8")
        loop = self.root / "loop"
        loop.symlink_to(loop)
        uncommitted = self.root / "uncommitted"
        uncommitted.mkdir()
        subprocess.run(["git", "init", "-q", "-b", "main"], cwd=uncommitted, check=True)
        subprocess.run(
            ["git", "-c", "user.name=T", "-c", "user.email=t@e.i", "commit", "-qm", "init", "--allow-empty"],
            cwd=uncommitted,
            check=True,
        )
        _write_ship(uncommitted)
        fake_runtime = self.root / "fake-runtime"
        fake_runtime.write_text(f"#!/bin/sh\ntouch '{marker}'\n", encoding="utf-8")
        fake_runtime.chmod(0o755)
        empty_state = self.root / "state-empty-folder"
        (empty_state / "ships" / "lost-ship").mkdir(parents=True)
        cases: list[tuple[str, Path, list[str]]] = [
            ("no folder", self.root / "state-none", []),
            ("no folder, container", self.root / "state-ctr", ["--backend", "container", "--container-runtime", str(fake_runtime)]),
            ("empty ships folder", empty_state, []),
            ("ship-dir without manifest", self.root / "state-dir1", ["--ship-dir", str(no_manifest)]),
            ("ship-dir does not exist", self.root / "state-dir2", ["--ship-dir", str(self.root / "gone")]),
            ("ship-dir is a file", self.root / "state-dir3", ["--ship-dir", str(a_file)]),
            ("ship-dir is a symlink loop", self.root / "state-dir4", ["--ship-dir", str(loop)]),
            ("manifest not committed", self.root / "state-dir5", ["--ship-dir", str(uncommitted)]),
        ]
        for i, (label, state_dir, extra) in enumerate(cases):
            with self.subTest(label):
                self.state.jobs.append(
                    _make_job(
                        run_id=f"run_lost_{i}",
                        ship_id="shp_lost",
                        slug="lost-ship",
                        command=[sys.executable, "-c", f"open({str(marker)!r}, 'w').write('ran')"],
                    )
                )
                rc = sy_main(
                    [
                        "berth", "join",
                        "--harbor-url", self.harbor_url,
                        "--berth-name", "lost-box",
                        "--login-email", "ops@acme.invalid",
                        "--login-password", "pass" + "-fixture-08",
                        "--state-dir", str(state_dir),
                        "--once",
                        *extra,
                    ]
                )
                self.assertEqual(rc, 0)
                self.assertFalse(marker.exists())
                self.assertEqual(len(self.state.receipts), i + 1)
                receipt = self.state.receipts[-1]
                self.assertEqual((receipt["status"], receipt["exit_code"]), ("failed", 1))
                self.assertFalse(receipt["gate_summary"]["sea_trials_ok"])
                self.assertRegex(receipt["output_summary"], r"ship files (not found|could not be read)")
                self.assertIn("nothing was run", receipt["output_summary"])
                self.assertNotIn(str(self.root), json.dumps([self.state.receipts, self.state.logbook_batches]))

    def test_queue_slug_cannot_point_outside_the_ships_folder(self) -> None:
        outside = self.root / "outside"
        _write_ship(outside)
        (self.root / "state" / "ships").mkdir(parents=True)
        for slug in ("../../outside", str(outside), "..", ".", ""):
            with self.subTest(slug):
                with self.assertRaises(berth_join.BerthJoinError) as caught:
                    berth_join._resolve_workspace({"slug": slug}, ship_dir=None, state_dir=self.root / "state")
                self.assertIn("ships/<slug>", str(caught.exception))
                self.assertNotIn("outside", str(caught.exception))

    def test_committed_directory_does_not_count_as_a_committed_manifest(self) -> None:
        repo = self.root / "repo"
        (repo / "ship.json").mkdir(parents=True)
        (repo / "ship.json" / "x").write_text("x", encoding="utf-8")
        subprocess.run(["git", "init", "-q", "-b", "main"], cwd=repo, check=True)
        subprocess.run(["git", "add", "."], cwd=repo, check=True)
        subprocess.run(
            ["git", "-c", "user.name=T", "-c", "user.email=t@e.i", "commit", "-qm", "init"], cwd=repo, check=True
        )
        (repo / "ship.json" / "x").unlink()
        (repo / "ship.json").rmdir()
        _write_ship(repo)
        with self.assertRaisesRegex(berth_join.BerthJoinError, "not committed"):
            berth_join._resolve_workspace({"slug": "s"}, ship_dir=repo, state_dir=self.root)

    @unittest.skipIf(os.geteuid() == 0, "root can read every file")
    def test_unreadable_manifest_error_hides_the_local_path(self) -> None:
        ship = self.root / "ships" / "ship"
        _write_ship(ship)
        for target in (ship / "ship.json", ship):
            with self.subTest(target.name):
                mode = stat.S_IMODE(target.stat().st_mode)
                target.chmod(0)
                try:
                    with self.assertRaises(berth_join.BerthJoinError) as caught:
                        berth_join._resolve_workspace({"slug": "ship"}, ship_dir=None, state_dir=self.root)
                finally:
                    target.chmod(mode)
                self.assertIn("could not be read", str(caught.exception))
                self.assertNotIn(str(self.root), str(caught.exception))

    def test_berth_keeps_serving_after_a_run_with_missing_ship_files(self) -> None:
        state_dir = self.root / "berth-state"
        _write_ship(state_dir / "ships" / "found-ship")
        for slug in ("lost-ship", "found-ship"):
            self.state.jobs.append(
                _make_job(run_id=f"run_{slug}", ship_id=slug, slug=slug, command=[sys.executable, "-c", "print('hi')"])
            )
        berth_join.join_berth(
            harbor_url=self.harbor_url,
            berth_name="busy-box",
            login_email="ops@acme.invalid",
            login_password="pass" + "-fixture-10",
            state_dir=state_dir,
            poll_interval=0,
            max_cycles=2,
        )
        self.assertEqual(
            [(r["run_id"], r["status"]) for r in self.state.receipts],
            [("run_lost-ship", "failed"), ("run_found-ship", "accepted")],
        )

    def test_ship_without_a_job_fails_without_running_anything(self) -> None:
        state_dir = self.root / "berth-state"
        marker = self.root / "should_not_exist.txt"
        touch = [sys.executable, "-c", f"open({str(marker)!r}, 'w').write('ran')"]
        ship = state_dir / "ships" / "idle-ship"
        _write_ship(ship)
        (ship / "ship.json").write_text(
            json.dumps({"hull": {"id": "idle-ship"}, "sea_trials": {"commands": [touch]}}), encoding="utf-8"
        )
        specs: list[tuple[str, dict[str, Any], str]] = [
            ("placeholder command", {"command": touch, "placeholder": True}, "failed"),
            ("placeholder with queue sea trials", {"command": touch, "placeholder": True, "sea_trials": [touch]}, "failed"),
            ("no command, only sea trials", {"sea_trials": [touch]}, "failed"),
            ("empty spec", {}, "failed"),
            ("command is a string", {"command": "echo hello", "sea_trials": [touch]}, "failed"),
            ("command is an object", {"command": {"run": "x"}, "sea_trials": [touch]}, "failed"),
            ("real command, no flag", {"command": [sys.executable, "-c", "print('real')"]}, "accepted"),
            ("real command", {"command": [sys.executable, "-c", "print('real')"], "placeholder": False}, "accepted"),
        ]
        for i, (label, spec, expected) in enumerate(specs):
            with self.subTest(label):
                job = _make_job(run_id=f"run_idle_{i}", ship_id="shp_idle", slug="idle-ship", command=touch)
                job["execution_spec"] = spec
                self.state.jobs.append(job)
                rc = sy_main(
                    [
                        "berth", "join",
                        "--harbor-url", self.harbor_url,
                        "--berth-name", "idle-box",
                        "--login-email", "ops@acme.invalid",
                        "--login-password", "pass" + "-fixture-11",
                        "--state-dir", str(state_dir),
                        "--once",
                    ]
                )
                self.assertEqual(rc, 0)
                receipt = self.state.receipts[-1]
                self.assertEqual((len(self.state.receipts), receipt["status"]), (i + 1, expected))
                self.assertFalse(marker.exists())
                if expected == "failed":
                    self.assertIn("no job to run", receipt["output_summary"])
                    self.assertFalse(receipt["gate_summary"]["sea_trials_ok"])

    def test_ship_files_in_state_dir_run_in_an_isolated_copy(self) -> None:
        state_dir = self.root / "berth-state"
        ship = state_dir / "ships" / "found-ship"
        _write_ship(ship)
        self.state.jobs.append(
            _make_job(
                run_id="run_found",
                ship_id="shp_found",
                slug="found-ship",
                command=[sys.executable, "-c", "import os; print(sorted(os.listdir('.'))); open('new.txt', 'w')"],
            )
        )
        rc = sy_main(
            [
                "berth", "join",
                "--harbor-url", self.harbor_url,
                "--berth-name", "found-box",
                "--login-email", "ops@acme.invalid",
                "--login-password", "pass" + "-fixture-09",
                "--state-dir", str(state_dir),
                "--once",
            ]
        )
        self.assertEqual(rc, 0)
        self.assertEqual(self.state.receipts[0]["status"], "accepted")
        self.assertIn("ship.json", self.state.receipts[0]["output_summary"])
        self.assertFalse((ship / "new.txt").exists())

    def test_quarantine_and_local_only_never_leave_machine(self) -> None:
        state_dir = self.root / "berth-state"
        book = Logbook(state_dir / ".shipyard")
        try:
            book.commit_memory("shipyard", "quarantine", "q-1", {"note": "untrusted quarantine payload"})
            book.commit_memory("shipyard", "lesson", "l-1", {"note": "safe lesson"})
        finally:
            book.close()

        _write_ship(state_dir / "ships" / "local-ship")
        _write_ship(state_dir / "ships" / "shared-ship")

        # First run: local_only ship -> must NOT push to /api/logbook/sync at all.
        self.state.jobs.append(
            _make_job(
                run_id="run_local_only",
                ship_id="shp_local",
                slug="local-ship",
                command=[sys.executable, "-c", "print('local ok')"],
                topology="local_only",
            )
        )
        pw = "pass" + "-fixture-04"
        rc1 = sy_main(
            [
                "berth", "join",
                "--harbor-url", self.harbor_url,
                "--berth-name", "fence-box",
                "--login-email", "ops@acme.invalid",
                "--login-password", pw,
                "--state-dir", str(state_dir),
                "--once",
            ]
        )
        self.assertEqual(rc1, 0)
        self.assertEqual(self.state.receipts[0]["status"], "accepted")
        self.assertEqual(len(self.state.logbook_batches), 0)

        # Second run: hub_and_spoke ship -> syncs receipt + lesson, NEVER quarantine or local_only ship's receipt.
        self.state.jobs.append(
            _make_job(
                run_id="run_shared",
                ship_id="shp_shared",
                slug="shared-ship",
                command=[sys.executable, "-c", "print('shared ok')"],
                topology="hub_and_spoke",
                replicate_kinds=["fact", "receipt", "lesson"],
            )
        )
        rc2 = sy_main(
            [
                "berth", "join",
                "--harbor-url", self.harbor_url,
                "--berth-name", "fence-box",
                "--state-dir", str(state_dir),
                "--once",
            ]
        )
        self.assertEqual(rc2, 0)
        self.assertEqual(len(self.state.logbook_batches), 1)
        synced_entries = self.state.logbook_batches[0]["entries"]
        synced_kinds = {e["kind"] for e in synced_entries}
        synced_keys = {e["idempotency_key"] for e in synced_entries}
        self.assertNotIn("quarantine", synced_kinds)
        self.assertNotIn("q-1", synced_keys)
        self.assertNotIn("byob-receipt:shp_local:run_local_only", synced_keys)
        self.assertIn("l-1", synced_keys)
        self.assertIn("byob-receipt:shp_shared:run_shared", synced_keys)

    def test_offline_outbox_buffers_and_replays_idempotently(self) -> None:
        state_dir = self.root / "berth-state"
        self.state.fail_logbook_sync = True
        _write_ship(state_dir / "ships" / "sync-ship")
        self.state.jobs.append(
            _make_job(
                run_id="run_offline_1",
                ship_id="shp_sync",
                slug="sync-ship",
                command=[sys.executable, "-c", "print('offline run')"],
                topology="hub_and_spoke",
            )
        )
        pw = "pass" + "-fixture-05"
        rc1 = sy_main(
            [
                "berth", "join",
                "--harbor-url", self.harbor_url,
                "--berth-name", "outbox-box",
                "--login-email", "ops@acme.invalid",
                "--login-password", pw,
                "--state-dir", str(state_dir),
                "--once",
            ]
        )
        self.assertEqual(rc1, 0)
        self.assertEqual(len(self.state.receipts), 1)
        self.assertEqual(self.state.receipts[0]["status"], "accepted")
        self.assertEqual(len(self.state.logbook_batches), 0)

        sync_state = json.loads((state_dir / "sync-state.json").read_text(encoding="utf-8"))
        self.assertEqual(len(sync_state["outbox"]), 1)
        self.assertEqual(sync_state["synced_keys"], [])

        # Connectivity returns -> subsequent poll replays outbox idempotently.
        self.state.fail_logbook_sync = False
        rc2 = sy_main(
            [
                "berth", "join",
                "--harbor-url", self.harbor_url,
                "--berth-name", "outbox-box",
                "--state-dir", str(state_dir),
                "--once",
            ]
        )
        self.assertEqual(rc2, 0)
        self.assertEqual(len(self.state.logbook_batches), 1)
        sync_state_after = json.loads((state_dir / "sync-state.json").read_text(encoding="utf-8"))
        self.assertEqual(sync_state_after["outbox"], [])
        self.assertIn("byob-receipt:shp_sync:run_offline_1", sync_state_after["synced_keys"])

        # Another idle poll does not re-send already synced entries.
        rc3 = sy_main(
            [
                "berth", "join",
                "--harbor-url", self.harbor_url,
                "--berth-name", "outbox-box",
                "--state-dir", str(state_dir),
                "--once",
            ]
        )
        self.assertEqual(rc3, 0)
        self.assertEqual(len(self.state.logbook_batches), 1)

    def test_container_backend_wraps_via_container_berth_and_protects_secret_argv(self) -> None:
        state_dir = self.root / "berth-state"
        repo_dir = self.root / "git-ship"
        _write_ship(repo_dir)
        subprocess.run(["git", "init", "-q", "-b", "main"], cwd=repo_dir, check=True)
        (repo_dir / "README.md").write_text("ship\n", encoding="utf-8")
        subprocess.run(["git", "add", "README.md", "ship.json"], cwd=repo_dir, check=True)
        subprocess.run(
            ["git", "-c", "user.name=T", "-c", "user.email=t@e.i", "commit", "-qm", "init"],
            cwd=repo_dir,
            check=True,
        )

        runtime_log = self.root / "runtime.jsonl"
        fake_docker = self.root / "fake-docker"
        fake_docker.write_text(
            "#!/usr/bin/env python3\n"
            "import json, os, sys\n"
            "args = sys.argv[1:]\n"
            "idx = args.index('alpine:3.20')\n"
            f"with open({str(runtime_log)!r}, 'a') as fh:\n"
            "    fh.write(json.dumps({'flags': args[:idx], 'cmd': args[idx+1:], 'slot': os.environ.get('BYOB_SLOT')}) + '\\n')\n"
            "os.execvp(args[idx+1], args[idx+1:])\n",
            encoding="utf-8",
        )
        fake_docker.chmod(fake_docker.stat().st_mode | stat.S_IEXEC)

        secrets_file = self.root / "container.env"
        slot_val = "ctr_" + "local_" + "secret_abc"
        secrets_file.write_text(f"BYOB_SLOT={slot_val}\n", encoding="utf-8")

        self.state.jobs.append(
            _make_job(
                run_id="run_ctr_1",
                ship_id="shp_ctr",
                slug="ctr-ship",
                command=[sys.executable, "-c", "import os; print('ctr:' + str(bool(os.environ.get('BYOB_SLOT'))))"],
                secret_slots=[{"name": "BYOB_SLOT", "scope": "run", "required": True}],
            )
        )

        pw = "pass" + "-fixture-06"
        rc = sy_main(
            [
                "berth", "join",
                "--harbor-url", self.harbor_url,
                "--berth-name", "ctr-box",
                "--login-email", "ops@acme.invalid",
                "--login-password", pw,
                "--ship-dir", str(repo_dir),
                "--secrets-file", str(secrets_file),
                "--backend", "container",
                "--container-runtime", str(fake_docker),
                "--state-dir", str(state_dir),
                "--once",
            ]
        )
        self.assertEqual(rc, 0)
        logged = json.loads(runtime_log.read_text(encoding="utf-8").strip())
        flags = logged["flags"]
        self.assertIn("--rm", flags)
        self.assertIn("--cap-drop", flags)
        self.assertEqual(flags[flags.index("--network") + 1], "none")
        self.assertIn("HOME=/tmp", flags)
        forwarded_env_names = {flags[i + 1] for i, f in enumerate(flags) if f == "-e"}
        self.assertIn("BYOB_SLOT", forwarded_env_names)
        for host_var in HOST_ONLY_ENV:
            self.assertNotIn(host_var, forwarded_env_names)
        self.assertNotIn(slot_val, " ".join(flags))
        self.assertEqual(logged["slot"], slot_val)
        self.assertEqual(self.state.receipts[0]["status"], "accepted")
        self.assertIn("ctr:True", self.state.receipts[0]["output_summary"])

    def test_parse_env_file_and_redact_text(self) -> None:
        env_path = self.root / "sample.env"
        v1 = "val_" + "one_" + "1234"
        env_path.write_text(
            f"# comment\nexport FOO='{v1}'\nBAR=\"hello\\nworld\" # inline\nPLAIN=abc123\n",
            encoding="utf-8",
        )
        parsed = parse_env_file(env_path)
        self.assertEqual(parsed, {"FOO": v1, "BAR": "hello\nworld", "PLAIN": "abc123"})
        scrubbed = redact_text(f"leak {v1} and hbrt_abcd1234", [v1])
        self.assertNotIn(v1, scrubbed)
        self.assertNotIn("hbrt_abcd1234", scrubbed)

    def test_multiline_env_and_json_escaped_secret_redaction(self) -> None:
        env_path = self.root / "multiline.env"
        multiline_dq = "line1\nline2 \"quoted\"\nline3"
        multiline_sq = "alpha\nbeta\ngamma"
        env_path.write_text(
            'MULTI_DQ="line1\nline2 \\"quoted\\"\nline3" # trailing comment\n'
            "EMPTY=\n"
            "MULTI_SQ='alpha\nbeta\ngamma'\n"
            "AFTER=ok\n",
            encoding="utf-8",
        )
        parsed = parse_env_file(env_path)
        self.assertEqual(
            parsed,
            {
                "MULTI_DQ": multiline_dq,
                "EMPTY": "",
                "MULTI_SQ": multiline_sq,
                "AFTER": "ok",
            },
        )

        json_logged = json.dumps({"leaked": multiline_dq})
        self.assertTrue(contains_secret_leak(json_logged, [multiline_dq]))
        scrubbed = redact_text(json_logged, [multiline_dq])
        self.assertEqual(json.loads(scrubbed), {"leaked": "[REDACTED]"})

        # End-to-end BYOB run where command logs the multi-line secret via json.dumps().
        state_dir = self.root / "berth-state-ml"
        _write_ship(state_dir / "ships" / "ml-ship")
        self.state.jobs.append(
            _make_job(
                run_id="run_ml_json",
                ship_id="shp_ml",
                slug="ml-ship",
                command=[sys.executable, "-c", "import json, os; print(json.dumps({'val': os.environ['MULTI_DQ']}))"],
                secret_slots=[{"name": "MULTI_DQ", "scope": "sign", "required": True}],
            )
        )
        pw = "pass" + "-fixture-07"
        rc = sy_main(
            [
                "berth", "join",
                "--harbor-url", self.harbor_url,
                "--berth-name", "ml-box",
                "--login-email", "ops@acme.invalid",
                "--login-password", pw,
                "--secrets-file", str(env_path),
                "--state-dir", str(state_dir),
                "--once",
            ]
        )
        self.assertEqual(rc, 0)
        receipt = self.state.receipts[0]
        self.assertEqual(receipt["status"], "failed")
        self.assertFalse(receipt["gate_summary"]["zero_secrets_in_output"])
        self.assertIn("[REDACTED]", receipt["output_summary"])
        serialized_reqs = json.dumps(self.state.requests)
        self.assertNotIn(multiline_dq, serialized_reqs)
        self.assertNotIn(json.dumps(multiline_dq)[1:-1], serialized_reqs)

    def test_geo_metadata_flags_sent_on_register_and_heartbeat(self) -> None:
        state_dir = self.root / "berth-state-geo"
        pw = "pass" + "-fixture-08"
        res = self._run_cli(
            "berth", "join",
            "--harbor-url", self.harbor_url,
            "--berth-name", "eu-hetzner-01",
            "--login-email", "ops@acme.invalid",
            "--login-password", pw,
            "--region", "eu-central",
            "--provider", "hetzner",
            "--jurisdiction", "EU",
            "--state-dir", str(state_dir),
            "--once",
            "--json",
        )
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        reg_reqs = [r for r in self.state.requests if r["path"] == "/api/berths/register"]
        hb_reqs = [r for r in self.state.requests if r["path"].endswith("/heartbeat")]
        self.assertEqual(len(reg_reqs), 1)
        self.assertEqual(reg_reqs[0]["body"]["geo"], {"region": "eu-central", "provider": "hetzner", "jurisdiction": "EU"})
        self.assertEqual(len(hb_reqs), 1)
        self.assertEqual(hb_reqs[0]["body"]["geo"], {"region": "eu-central", "provider": "hetzner", "jurisdiction": "EU"})
        persisted = json.loads((state_dir / "berth-state.json").read_text(encoding="utf-8"))
        self.assertEqual(persisted["geo"], {"region": "eu-central", "provider": "hetzner", "jurisdiction": "EU"})

    def test_join_with_registration_code_needs_no_login(self) -> None:
        state_dir = self.root / "berth-state-code"
        res = self._run_cli(
            "berth", "join",
            "--harbor-url", self.harbor_url,
            "--berth-name", "machine-01",
            "--code", "hbrc_stub_ok",
            "--state-dir", str(state_dir),
            "--once",
            "--json",
        )
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        paths = [r["path"] for r in self.state.requests]
        self.assertNotIn("/api/auth/login", paths)
        reg = [r for r in self.state.requests if r["path"] == "/api/berths/register"]
        self.assertEqual(len(reg), 1)
        self.assertEqual(reg[0]["body"]["registration_code"], "hbrc_stub_ok")
        persisted = json.loads((state_dir / "berth-state.json").read_text(encoding="utf-8"))
        self.assertEqual(persisted["berth_token"], self.state.issued_berth_token)
        # Re-running reuses persisted credentials and does not redeem the code again.
        res2 = self._run_cli(
            "berth", "join", "--harbor-url", self.harbor_url, "--berth-name", "machine-01",
            "--code", "hbrc_stub_ok", "--state-dir", str(state_dir), "--once", "--json",
        )
        self.assertEqual(res2.returncode, 0, res2.stdout + res2.stderr)
        self.assertEqual(len([r for r in self.state.requests if r["path"] == "/api/berths/register"]), 1)

    def test_join_with_bad_code_fails(self) -> None:
        res = self._run_cli(
            "berth", "join", "--harbor-url", self.harbor_url, "--berth-name", "machine-02",
            "--code", "hbrc_wrong", "--state-dir", str(self.root / "berth-state-bad"), "--once", "--json",
        )
        self.assertNotEqual(res.returncode, 0)


if __name__ == "__main__":
    unittest.main()
