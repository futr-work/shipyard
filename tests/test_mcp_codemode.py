"""Tests for Stateless MCP v2 (2026-07-28) + 2-tool Code Mode surface."""

from __future__ import annotations

import base64
import json
import unittest
from pathlib import Path

from conformance.run_conformance import validate_document
from shipyard.mcp_codemode import (
    DEFAULT_MAX_SURFACE_TOKENS,
    DEFAULT_PACK_TOOL_SURFACE,
    MCP_PROTOCOL_VERSION,
    MCP_VERSION_META_KEY,
    ApprovalRequest,
    CodeModeInputError,
    ExecutionContext,
    InMemorySpendLedger,
    ToolRegistry,
    ToolSpec,
    handle_mcp_request,
)

ROOT = Path(__file__).resolve().parents[1]
VALID_META = {MCP_VERSION_META_KEY: MCP_PROTOCOL_VERSION}
TEST_SECRET = "opaque-sealed-value-98765"
FUTURE_EXPIRY = "2099-01-01T00:00:00Z"
PAST_EXPIRY = "2020-01-01T00:00:00Z"


def _sample_pack_with_surface(**overrides: object) -> dict:
    pack = json.loads((ROOT / "examples" / "pack.json").read_text(encoding="utf-8"))
    surface = dict(DEFAULT_PACK_TOOL_SURFACE)
    surface.update(overrides)
    pack["tool_surface"] = surface
    return pack


def _sample_gates(**overrides: object) -> dict:
    gates = json.loads((ROOT / "examples" / "gates.json").read_text(encoding="utf-8"))
    gates.update(overrides)
    return gates


def _build_registry(calls_log: list[str] | None = None) -> ToolRegistry:
    reg = ToolRegistry()
    reg.register(ToolSpec(
        name="read_status",
        description="Read current ship status",
        parameters={"type": "object", "properties": {"ship": {"type": "string", "minLength": 1, "maxLength": 64}}, "additionalProperties": False},
        handler=lambda args, creds: {"ship": args.get("ship", "unknown"), "status": "docked"},
        mutating=False,
    ))
    reg.register(ToolSpec(
        name="read_authed",
        description="Read with sealed credential",
        parameters={"type": "object", "properties": {}, "additionalProperties": False},
        handler=lambda args, creds: {"b64": base64.b64encode(creds["berth_cred"].encode()).decode()},
        mutating=False,
        allowed_credentials=("berth_cred",),
    ))

    def _deploy(args: dict, creds: dict) -> dict:
        if calls_log is not None:
            calls_log.append(args["target"])
        args["mutated_by_handler"] = True
        return {"deployed": args["target"], "used_credential": creds.get("berth_cred", "")}

    reg.register(ToolSpec(
        name="deploy_ship",
        description="Deploy a ship to a berth",
        parameters={
            "type": "object",
            "required": ["target"],
            "properties": {"target": {"type": "string", "enum": ["berth-a", "berth-b"]}},
            "additionalProperties": False,
        },
        handler=_deploy,
        mutating=True,
        gate="deploy",
        default_cost_usd=6.0,
        allowed_credentials=("berth_cred",),
    ))
    reg.register(ToolSpec(
        name="leaky_tool",
        description="Raises with a secret in the error",
        parameters={"type": "object", "properties": {}, "additionalProperties": False},
        handler=lambda args, creds: (_ for _ in ()).throw(RuntimeError(f"boom {creds.get('berth_cred', '')}")),
        mutating=True,
        gate="deploy",
        default_cost_usd=0.0,
        allowed_credentials=("berth_cred",),
    ))
    reg.register(ToolSpec(
        name="nan_tool",
        description="Returns NaN float",
        parameters={"type": "object", "properties": {}, "additionalProperties": False},
        handler=lambda args, creds: {"val": float("nan")},
        mutating=False,
    ))
    return reg


class TestMcpCodeMode(unittest.TestCase):
    def test_pack_tool_surface_conformance(self) -> None:
        self.assertEqual(validate_document("pack", _sample_pack_with_surface()), [])
        self.assertTrue(validate_document("pack", _sample_pack_with_surface(tools=["search"])))
        self.assertTrue(validate_document("pack", _sample_pack_with_surface(tools=["search", "search"])))
        self.assertTrue(validate_document("pack", _sample_pack_with_surface(sealed_credentials=False)))
        self.assertTrue(validate_document("pack", _sample_pack_with_surface(gates_enforced=False)))
        self.assertTrue(validate_document("pack", _sample_pack_with_surface(protocol_version="2025-01-01")))

    def test_stateless_discover_and_required_version_meta(self) -> None:
        reg = _build_registry()
        gates = _sample_gates()
        disc = handle_mcp_request(
            {"jsonrpc": "2.0", "id": 1, "method": "server/discover"},
            registry=reg,
            gate_policy=gates,
        )
        self.assertEqual(disc["result"]["supportedVersions"], [MCP_PROTOCOL_VERSION])
        tools = disc["result"]["tools"]
        self.assertEqual([t["name"] for t in tools], ["search", "execute"])
        self.assertLessEqual(len(json.dumps(tools)) // 4, DEFAULT_MAX_SURFACE_TOKENS)

        missing_meta = handle_mcp_request(
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
            registry=reg,
            gate_policy=gates,
        )
        self.assertIn("error", missing_meta)
        self.assertEqual(missing_meta["error"]["data"]["supportedVersions"], [MCP_PROTOCOL_VERSION])

    def test_spend_gate_idempotency_and_two_pass_atomicity(self) -> None:
        executed_targets: list[str] = []
        reg = _build_registry(calls_log=executed_targets)
        vault = {"berth_cred": TEST_SECRET}
        ledger = InMemorySpendLedger()
        idem_cache: dict = {}

        gates = _sample_gates(max_daily_cost_usd=10.0)
        gates["human_gates"]["deploy"] = True
        gates["human_gates"]["spend"] = True

        # Default untrusted context denies mutating/costed/credentialed calls even with valid policy
        untrusted_res = handle_mcp_request(
            {
                "jsonrpc": "2.0",
                "id": 3,
                "method": "tools/call",
                "params": {"_meta": VALID_META, "name": "execute", "arguments": {"calls": [{"tool": "deploy_ship", "args": {"target": "berth-a"}}]}},
            },
            registry=reg,
            gate_policy=gates,
            credential_vault=vault,
        )
        self.assertTrue(untrusted_res["result"]["isError"])
        self.assertIn("untrusted input", untrusted_res["result"]["structuredContent"]["error"])

        # Expired context denied
        expired_ctx = ExecutionContext(
            untrusted_input=False,
            principal="operator-1",
            expires_at=PAST_EXPIRY,
            approval_verifier=lambda req: True,
            spend_ledger=ledger,
            utc_day="2026-12-27",
        )
        exp_res = handle_mcp_request(
            {
                "jsonrpc": "2.0",
                "id": 4,
                "method": "tools/call",
                "params": {"_meta": VALID_META, "name": "execute", "arguments": {"calls": [{"tool": "deploy_ship", "args": {"target": "berth-a"}}]}},
            },
            registry=reg,
            gate_policy=gates,
            credential_vault=vault,
            context=expired_ctx,
        )
        self.assertTrue(exp_res["result"]["isError"])
        self.assertIn("expired", exp_res["result"]["structuredContent"]["error"])

        # Idempotency key prevents duplicate execution on retry
        both_ctx = ExecutionContext(
            untrusted_input=False,
            principal="operator-1",
            expires_at=FUTURE_EXPIRY,
            approval_verifier=lambda req: isinstance(req, ApprovalRequest) and req.gate in {"deploy", "spend"},
            spend_ledger=ledger,
            idempotency_cache=idem_cache,
            utc_day="2026-12-27",
        )
        req_payload = {
            "jsonrpc": "2.0",
            "id": 5,
            "method": "tools/call",
            "params": {
                "_meta": VALID_META,
                "name": "execute",
                "arguments": {
                    "idempotency_key": "idem-deploy-1",
                    "calls": [{"tool": "deploy_ship", "args": {"target": "berth-a"}, "credential_refs": ["berth_cred"]}],
                },
            },
        }
        ok1 = handle_mcp_request(req_payload, registry=reg, gate_policy=gates, credential_vault=vault, context=both_ctx)
        ok2 = handle_mcp_request(req_payload, registry=reg, gate_policy=gates, credential_vault=vault, context=both_ctx)
        self.assertFalse(ok1["result"]["isError"])
        self.assertEqual(ok1["result"]["structuredContent"], ok2["result"]["structuredContent"])
        self.assertEqual(executed_targets, ["berth-a"])

    def test_encoded_secret_scrubbing_and_aliased_args_isolation(self) -> None:
        reg = _build_registry()
        vault = {"berth_cred": TEST_SECRET}
        ledger = InMemorySpendLedger()
        ctx = ExecutionContext(
            untrusted_input=False,
            principal="operator-1",
            expires_at=FUTURE_EXPIRY,
            approval_verifier=lambda req: True,
            spend_ledger=ledger,
            utc_day="2026-12-27",
        )

        # Base64-encoded secret is scrubbed
        b64_res = handle_mcp_request(
            {
                "jsonrpc": "2.0",
                "id": 6,
                "method": "tools/call",
                "params": {"_meta": VALID_META, "name": "execute", "arguments": {"calls": [{"tool": "read_authed", "args": {}, "credential_refs": ["berth_cred"]}]}},
            },
            registry=reg,
            gate_policy=_sample_gates(),
            credential_vault=vault,
            context=ctx,
        )
        self.assertFalse(b64_res["result"]["isError"])
        self.assertEqual(b64_res["result"]["structuredContent"]["results"][0]["output"]["b64"], "<SEALED>")

        # Aliased args dict passed in-process cannot be mutated across calls
        shared_args = {"target": "berth-a"}
        alias_res = handle_mcp_request(
            {
                "jsonrpc": "2.0",
                "id": 7,
                "method": "tools/call",
                "params": {
                    "_meta": VALID_META,
                    "name": "execute",
                    "arguments": {
                        "calls": [
                            {"tool": "deploy_ship", "args": shared_args},
                            {"tool": "deploy_ship", "args": shared_args},
                        ]
                    },
                },
            },
            registry=reg,
            gate_policy=_sample_gates(max_daily_cost_usd=20.0),
            credential_vault=vault,
            context=ctx,
        )
        self.assertFalse(alias_res["result"]["isError"])
        self.assertNotIn("mutated_by_handler", shared_args)

        # Handler exception returns generic message with request_id (no raw exception text)
        exc_res = handle_mcp_request(
            {
                "jsonrpc": "2.0",
                "id": 8,
                "method": "tools/call",
                "params": {"_meta": VALID_META, "name": "execute", "arguments": {"calls": [{"tool": "leaky_tool", "args": {}, "credential_refs": ["berth_cred"]}]}},
            },
            registry=reg,
            gate_policy=_sample_gates(),
            credential_vault=vault,
            context=ctx,
        )
        self.assertTrue(exc_res["result"]["isError"])
        rec = exc_res["result"]["structuredContent"]["results"][0]
        self.assertEqual(rec["executed"], "unknown")
        self.assertIn("request_id=", rec["error"])
        self.assertNotIn(TEST_SECRET, rec["error"])


if __name__ == "__main__":
    unittest.main()
