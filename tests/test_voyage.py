"""Voyage execution on a BYOB berth: sea trials gate, model gateway, honest receipts.

Everything runs offline: a stub Harbor (from test_berth_join) and a fake model
provider that speaks the Anthropic Messages and OpenAI-compatible chat shapes.
"""

from __future__ import annotations

import json
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from shipyard.cli import main as sy_main
from shipyard.voyage import ModelGateway, VoyageError, parse_voyage_outputs, resolve_route, validate_voyage
from test_berth_join import _HarborStubState, _make_handler, _make_job

FAKE_ANTHROPIC_KEY = "fixture-" + "anthropic-" + "key-0001"
FAKE_OPENAI_KEY = "fixture-" + "openai-" + "key-0002"

BINDINGS = {
    "scout": {"tier": "fast", "provider": "openai", "model": "fast-model-1", "family": "openai"},
    "synthesizer": {"tier": "reasoning", "provider": "anthropic", "model": "reason-model-2", "family": "anthropic"},
}

# The voyage under test: stdlib only, talks to the berth gateway, never sees provider keys.
VOYAGE_SCRIPT = r'''
import json, os, sys, urllib.request
payload = json.loads(sys.stdin.read())
assert not [k for k in os.environ if k.endswith("_API_KEY")], "provider key leaked into voyage env"
assert not os.path.exists(".env"), "deny_paths file visible to voyage"
q = payload["inputs"]["research_question"]
def call(role, prompt):
    req = urllib.request.Request(os.environ["SY_MODEL_GATEWAY_URL"] + "/v1/complete",
        data=json.dumps({"role": role, "system": "sys", "prompt": prompt, "max_tokens": 500}).encode(),
        headers={"Authorization": "Bearer " + os.environ["SY_MODEL_GATEWAY_TOKEN"], "Content-Type": "application/json"})
    return json.loads(urllib.request.urlopen(req).read())["text"]
notes = call("scout", q)
brief = call("synthesizer", notes)
print(json.dumps({"outputs": {"cited_brief": brief}}))
'''


class FakeProvider:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []
        provider = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args: Any) -> None:
                return

            def do_POST(self) -> None:  # noqa: N802
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                headers = {k.lower(): v for k, v in self.headers.items()}
                provider.calls.append({"path": self.path, "headers": headers, "body": body})
                if self.path == "/v1/messages" and headers.get("x-api-key") == FAKE_ANTHROPIC_KEY:
                    out = {
                        "content": [{"type": "text", "text": "## Sources\n[1] Spec - https://example.org/spec"}],
                        "usage": {"input_tokens": 120, "output_tokens": 80},
                    }
                elif self.path == "/chat/completions" and headers.get("authorization") == f"Bearer {FAKE_OPENAI_KEY}":
                    out = {
                        "choices": [{"message": {"content": "[1] Spec | https://example.org/spec | fact"}}],
                        "usage": {"prompt_tokens": 40, "completion_tokens": 20},
                    }
                else:
                    self.send_response(401)
                    self.end_headers()
                    return
                raw = json.dumps(out).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_port}"

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()


def _manifest(**overrides: Any) -> dict[str, Any]:
    manifest = {
        "hull": {"id": "research-ship-brief", "limits": {"max_run_seconds": 60, "max_tokens_per_run": 5000}},
        "engine_room": {"roles": {"scout": {"tier": "fast"}, "synthesizer": {"tier": "reasoning"}}},
        "rudder": {"money_airgap": True, "deny_paths": [".env", "secrets/"]},
        "cargo": {
            "inputs": [{"name": "research_question", "format": "markdown"}],
            "outputs": [{"name": "cited_brief", "format": "markdown"}],
        },
        "sea_trials": {"commands": [["python3", "-c", "print('trial ok')"]], "require_zero_secrets_in_output": True},
        "voyage": {"entrypoint": ["python3", "voyage.py"], "timeout_seconds": 30},
    }
    manifest.update(overrides)
    return manifest


class VoyageContractTests(unittest.TestCase):
    def test_validate_voyage(self) -> None:
        plan = validate_voyage(_manifest()["voyage"], _manifest())
        self.assertEqual(plan["outputs"], ["cited_brief"])
        self.assertEqual(plan["roles"], ["scout", "synthesizer"])
        self.assertEqual(plan["token_budget"], 5000)
        for bad in (
            {"entrypoint": "python3 voyage.py"},
            {"entrypoint": ["python3", "../x.py"]},
            {"entrypoint": ["python3", "voyage.py"], "timeout_seconds": 61},
            {"entrypoint": ["python3", "voyage.py"], "model": "x"},
        ):
            with self.subTest(bad=bad), self.assertRaises(VoyageError):
                validate_voyage(bad, _manifest())

    def test_parse_outputs_requires_exactly_declared_cargo(self) -> None:
        self.assertEqual(parse_voyage_outputs('{"outputs": {"cited_brief": "x"}}', ["cited_brief"]), {"cited_brief": "x"})
        for bad in ("not json", "{}", '{"outputs": {}}', '{"outputs": {"cited_brief": "x", "extra": "y"}}'):
            with self.subTest(bad=bad), self.assertRaises(VoyageError):
                parse_voyage_outputs(bad, ["cited_brief"])

    def test_routes_use_local_keys_and_refuse_plain_http(self) -> None:
        route = resolve_route(BINDINGS["synthesizer"], {"ANTHROPIC_API_KEY": "k"})
        self.assertEqual((route.kind, route.base_url), ("anthropic", "https://api.anthropic.com"))
        route = resolve_route({"provider": "together", "model": "m"}, {"TOGETHER_API_KEY": "k", "TOGETHER_BASE_URL": "https://api.example.org/v1"})
        self.assertEqual(route.kind, "openai_compatible")
        with self.assertRaisesRegex(VoyageError, "OPENAI_API_KEY"):
            resolve_route(BINDINGS["scout"], {})
        with self.assertRaisesRegex(VoyageError, "https"):
            resolve_route(BINDINGS["scout"], {"OPENAI_API_KEY": "k", "OPENAI_BASE_URL": "http://api.example.org"})
        with self.assertRaisesRegex(VoyageError, "BASE_URL"):
            resolve_route({"provider": "unknown-co", "model": "m"}, {"UNKNOWN_CO_API_KEY": "k"})

    def test_known_providers_default_base_urls_and_env_override(self) -> None:
        # shipyard#53: a berth with only GEMINI_API_KEY must not need GEMINI_BASE_URL.
        expected = {
            "gemini": ("openai_compatible", "https://generativelanguage.googleapis.com/v1beta/openai"),
            "openai": ("openai_compatible", "https://api.openai.com/v1"),
            "anthropic": ("anthropic", "https://api.anthropic.com"),
            "openrouter": ("openai_compatible", "https://openrouter.ai/api/v1"),
        }
        for provider, (kind, base) in expected.items():
            prefix = provider.upper()
            with self.subTest(provider=provider):
                route = resolve_route({"provider": provider, "model": "m"}, {f"{prefix}_API_KEY": "k"})
                self.assertEqual((route.kind, route.base_url), (kind, base))
                override = resolve_route(
                    {"provider": provider, "model": "m"},
                    {f"{prefix}_API_KEY": "k", f"{prefix}_BASE_URL": "https://proxy.example.org/v1/"},
                )
                self.assertEqual(override.base_url, "https://proxy.example.org/v1")
        route = resolve_route({"provider": "Gemini", "model": "m"}, {"GEMINI_API_KEY": "k"})
        self.assertEqual(route.base_url, expected["gemini"][1])


class GatewayTests(unittest.TestCase):
    def setUp(self) -> None:
        self.provider = FakeProvider()
        self.local = {
            "ANTHROPIC_API_KEY": FAKE_ANTHROPIC_KEY,
            "ANTHROPIC_BASE_URL": self.provider.url,
            "OPENAI_API_KEY": FAKE_OPENAI_KEY,
            "OPENAI_BASE_URL": self.provider.url,
        }

    def tearDown(self) -> None:
        self.provider.close()

    def _post(self, gw: ModelGateway, body: Any, token: str | None = None) -> tuple[int, dict[str, Any]]:
        req = urllib.request.Request(
            gw.url + "/v1/complete", data=json.dumps(body).encode(), method="POST",
            headers={"Authorization": f"Bearer {token or gw.token}", "Content-Type": "application/json"},
        )
        try:
            with urllib.request.urlopen(req) as resp:
                return resp.status, json.loads(resp.read())
        except urllib.error.HTTPError as exc:
            with exc:
                return exc.code, json.loads(exc.read() or b"{}")

    def test_routes_roles_counts_tokens_and_enforces_budget(self) -> None:
        with ModelGateway(["scout", "synthesizer"], BINDINGS, self.local, token_budget=400) as gw:
            self.assertEqual(self._post(gw, {"role": "scout", "prompt": "q"}, token="wrong")[0], 401)
            self.assertEqual(self._post(gw, {"role": "auditor", "prompt": "q"})[0], 403)
            code, body = self._post(gw, {"role": "scout", "system": "s", "prompt": "q", "max_tokens": 9999})
            self.assertEqual(code, 200)
            self.assertEqual(body["usage"], {"input_tokens": 40, "output_tokens": 20})
            code, _ = self._post(gw, {"role": "synthesizer", "system": "s", "prompt": "n"})
            self.assertEqual(code, 200)
            self._post(gw, {"role": "synthesizer", "system": "s", "prompt": "n"})
            code, body = self._post(gw, {"role": "scout", "system": "s", "prompt": "q"})
            self.assertEqual(code, 429)
        chat = self.provider.calls[0]
        self.assertEqual(chat["path"], "/chat/completions")
        self.assertEqual(chat["body"]["model"], "fast-model-1")
        self.assertLessEqual(chat["body"]["max_completion_tokens"], 400)
        self.assertNotIn("tools", chat["body"])
        self.assertEqual(self.provider.calls[1]["headers"]["anthropic-version"], "2023-06-01")
        used = gw.models_used()
        self.assertEqual(used["scout"], {**BINDINGS["scout"], "calls": 1, "input_tokens": 40, "output_tokens": 20})
        self.assertEqual(used["synthesizer"]["calls"], 2)
        self.assertEqual(used["synthesizer"]["input_tokens"], 240)


class BerthVoyageTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.state = _HarborStubState()
        self.harbor = ThreadingHTTPServer(("127.0.0.1", 0), _make_handler(self.state))
        threading.Thread(target=self.harbor.serve_forever, daemon=True).start()
        self.provider = FakeProvider()
        self.ship_dir = self.root / "ship"
        self.ship_dir.mkdir()
        (self.ship_dir / "voyage.py").write_text(VOYAGE_SCRIPT, encoding="utf-8")
        (self.ship_dir / ".env").write_text("SHOULD_NOT_BE_READ=1\n", encoding="utf-8")
        self.secrets = self.root / "berth.env"
        self.secrets.write_text(
            f"ANTHROPIC_API_KEY={FAKE_ANTHROPIC_KEY}\nANTHROPIC_BASE_URL={self.provider.url}\n"
            f"OPENAI_API_KEY={FAKE_OPENAI_KEY}\nOPENAI_BASE_URL={self.provider.url}\n",
            encoding="utf-8",
        )

    def tearDown(self) -> None:
        self.harbor.shutdown()
        self.harbor.server_close()
        self.provider.close()
        self.tmp.cleanup()

    def _queue(self, manifest: dict[str, Any], *, trial: list[str] | None = None, inputs: dict[str, str] | None = None) -> None:
        (self.ship_dir / "ship.json").write_text(json.dumps(manifest), encoding="utf-8")
        job = _make_job(run_id="run_v1", ship_id="shp_v", slug="research-ship-brief",
                        command=trial or ["python3", "-c", "print('trial ok')"])
        job["ship"]["engine_bindings"] = BINDINGS
        job["run"]["inputs"] = {"research_question": "How are widgets encoded?"} if inputs is None else inputs
        self.state.jobs.append(job)

    def _join(self, backend: str = "worktree") -> dict[str, Any]:
        rc = sy_main([
            "berth", "join", "--harbor-url", f"http://127.0.0.1:{self.harbor.server_port}",
            "--berth-name", "voyage-box", "--token", self.state.issued_berth_token, "--berth-id", "brt_1",
            "--ship-dir", str(self.ship_dir), "--secrets-file", str(self.secrets),
            "--state-dir", str(self.root / "state"), "--backend", backend, "--once", "--json",
        ])
        self.assertEqual(rc, 0)
        self.assertEqual(len(self.state.receipts), 1)
        return self.state.receipts[0]

    def test_voyage_runs_after_trials_and_returns_cited_brief(self) -> None:
        self._queue(_manifest())
        receipt = self._join()
        self.assertEqual(receipt["status"], "accepted", receipt["output_summary"])
        self.assertIn("https://example.org/spec", receipt["outputs"]["cited_brief"])
        self.assertTrue(receipt["gate_summary"]["sea_trials_ok"])
        self.assertEqual(sorted(receipt["model_bindings_used"]), ["scout", "synthesizer"])
        self.assertEqual(receipt["model_bindings_used"]["scout"]["input_tokens"], 40)
        self.assertEqual(receipt["model_bindings_used"]["synthesizer"]["output_tokens"], 80)
        self.assertIn("voyage ok", receipt["output_summary"])
        self.assertTrue((self.ship_dir / ".env").exists(), "deny_paths scrub must only touch the lane")
        self.assertEqual([c["path"] for c in self.provider.calls], ["/chat/completions", "/v1/messages"])
        wire = json.dumps(self.state.requests)
        for secret in (FAKE_ANTHROPIC_KEY, FAKE_OPENAI_KEY):
            self.assertNotIn(secret, wire)

    def test_failed_sea_trial_blocks_voyage_and_reports_no_models(self) -> None:
        self._queue(_manifest(sea_trials={"commands": [["python3", "-c", "raise SystemExit(3)"]]}),
                    trial=["python3", "-c", "raise SystemExit(3)"])
        receipt = self._join()
        self.assertEqual(receipt["status"], "failed")
        self.assertFalse(receipt["gate_summary"]["sea_trials_ok"])
        self.assertEqual(receipt["model_bindings_used"], {})
        self.assertNotIn("outputs", receipt)
        self.assertEqual(self.provider.calls, [])

    def test_missing_input_fails_without_outputs(self) -> None:
        self._queue(_manifest(), inputs={})
        receipt = self._join()
        self.assertEqual(receipt["status"], "failed")
        self.assertTrue(receipt["gate_summary"]["sea_trials_ok"])
        self.assertNotIn("outputs", receipt)
        self.assertEqual(self.provider.calls, [])

    def test_container_backend_refuses_voyage(self) -> None:
        self._queue(_manifest())
        receipt = self._join(backend="container")
        self.assertEqual(receipt["status"], "failed")
        self.assertIn("worktree", receipt["output_summary"])
        self.assertEqual(self.provider.calls, [])

    def test_ship_without_voyage_reports_no_models(self) -> None:
        manifest = _manifest()
        del manifest["voyage"]
        self._queue(manifest)
        receipt = self._join()
        self.assertEqual(receipt["status"], "accepted")
        self.assertEqual(receipt["model_bindings_used"], {})
        self.assertNotIn("outputs", receipt)


if __name__ == "__main__":
    unittest.main()
