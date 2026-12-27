"""Tests for Stateless MCP v2 (2026-07-28) + 2-tool Code Mode surface."""

from __future__ import annotations

import json
import unittest
from pathlib import Path

from conformance.run_conformance import validate_document
from shipyard.mcp_codemode import (
    DEFAULT_MAX_SURFACE_TOKENS,
    DEFAULT_PACK_TOOL_SURFACE,
    MCP_PROTOCOL_VERSION,
    CodeModeInputError,
    ExecutionContext,
    SpendLedger,
    ToolRegistry,
    ToolSpec,
    handle_mcp_request,
)

ROOT = Path(__file__).resolve().parents[1]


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


def _build_registry() -> ToolRegistry:
    reg = ToolRegistry()
    reg.register(ToolSpec(
        name="read_status",
        description="Read current ship status",
        parameters={"type": "object", "properties": {"ship": {"type": "string"}}, "additionalProperties": False},
        handler=lambda args, creds: {"ship": args.get("ship", "unknown"), "status": "docked"},
        mutating=False,
    ))
    reg.register(ToolSpec(
        name="deploy_ship",
        description="Deploy a ship to a berth",
        parameters={"type": "object", "required": ["target"], "properties": {"target": {"type": "string"}}, "additionalProperties": False},
        handler=lambda args, creds: {
            "deployed": args["target"],
            "used_credential": creds.get("berth_cred", ""),
        },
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
    return reg


class TestMcpCodeMode(unittest.TestCase):
    def test_pack_tool_surface_conformance(self) -> None:
        self.assertEqual(validate_document("pack", _sample_pack_with_surface()), [])
        self.assertTrue(validate_document("pack", _sample_pack_with_surface(tools=["search"])))
        self.assertTrue(validate_document("pack", _sample_pack_with_surface(sealed_credentials=False)))
        self.assertTrue(validate_document("pack", _sample_pack_with_surface(gates_enforced=False)))
        self.assertTrue(validate_document("pack", _sample_pack_with_surface(protocol_version="2025-01-01")))

    def test_stateless_discover_and_compact_tools_list(self) -> None:
        reg = _build_registry()
        gates = _sample_gates()
        disc = handle_mcp_request(
            {"jsonrpc": "2.0", "id": 1, "method": "server/discover"},
            registry=reg,
            gate_policy=gates,
        )
        self.assertEqual(disc["result"]["protocolVersion"], MCP_PROTOCOL_VERSION)
        tools = disc["result"]["tools"]
        self.assertEqual([t["name"] for t in tools], ["search", "execute"])
        self.assertLessEqual(len(json.dumps(tools)) // 4, DEFAULT_MAX_SURFACE_TOKENS)

    def test_server_context_approval_and_spend_ledger_enforcement(self) -> None:
        reg = _build_registry()
        gates = _sample_gates(max_daily_cost_usd=10.0)
        vault = {"berth_cred": "opaque-sealed-value-98765", "berth": "opaque"}
        ledger = SpendLedger()

        # Default context fails closed (untrusted_input=True, no approval_verifier)
        blocked = handle_mcp_request(
            {
                "jsonrpc": "2.0",
                "id": 2,
                "method": "tools/call",
                "params": {
                    "name": "execute",
                    "arguments": {"calls": [{"tool": "deploy_ship", "args": {"target": "berth-a"}, "credential_refs": ["berth_cred"]}]},
                },
            },
            registry=reg,
            gate_policy=gates,
            credential_vault=vault,
        )
        self.assertTrue(blocked["result"]["isError"])
        self.assertIsInstance(blocked["result"]["content"], list)
        self.assertEqual(blocked["result"]["content"][0]["type"], "text")

        # Trusted context with server-side approval verifier & ledger succeeds once (6.0 <= 10.0)
        trusted = ExecutionContext(
            untrusted_input=False,
            approval_verifier=lambda gate, spec, args: gate == "deploy" and args.get("target") == "berth-a",
            spend_ledger=ledger,
        )
        ok_res = handle_mcp_request(
            {
                "jsonrpc": "2.0",
                "id": 3,
                "method": "tools/call",
                "params": {
                    "name": "execute",
                    "arguments": {"calls": [{"tool": "deploy_ship", "args": {"target": "berth-a"}, "credential_refs": ["berth_cred"]}]},
                },
            },
            registry=reg,
            gate_policy=gates,
            credential_vault=vault,
            context=trusted,
        )
        self.assertFalse(ok_res["result"]["isError"])
        output = ok_res["result"]["structuredContent"]["results"][0]["output"]
        self.assertEqual(output["used_credential"], "<SEALED>")

        # Second call pushes cumulative spend to 12.0 > 10.0 -> denied
        cap_res = handle_mcp_request(
            {
                "jsonrpc": "2.0",
                "id": 4,
                "method": "tools/call",
                "params": {
                    "name": "execute",
                    "arguments": {"calls": [{"tool": "deploy_ship", "args": {"target": "berth-a"}, "credential_refs": ["berth_cred"]}]},
                },
            },
            registry=reg,
            gate_policy=gates,
            credential_vault=vault,
            context=trusted,
        )
        self.assertTrue(cap_res["result"]["isError"])
        self.assertIn("max_daily_cost_usd", cap_res["result"]["structuredContent"]["error"])

    def test_negative_cases_cross_tool_cred_non_bool_gate_and_secret_in_exception(self) -> None:
        reg = _build_registry()
        vault = {"berth_cred": "opaque-sealed-value-98765"}
        ledger = SpendLedger()
        trusted = ExecutionContext(
            untrusted_input=False,
            approval_verifier=lambda gate, spec, args: True,
            spend_ledger=ledger,
        )

        # Cross-tool credential access denied
        cross_cred = handle_mcp_request(
            {
                "jsonrpc": "2.0",
                "id": 5,
                "method": "tools/call",
                "params": {
                    "name": "execute",
                    "arguments": {"calls": [{"tool": "read_status", "args": {"ship": "s1"}, "credential_refs": ["berth_cred"]}]},
                },
            },
            registry=reg,
            gate_policy=_sample_gates(),
            credential_vault=vault,
            context=trusted,
        )
        self.assertTrue(cross_cred["result"]["isError"])
        self.assertIn("not permitted", cross_cred["result"]["structuredContent"]["error"])

        # Non-boolean human gate fails closed
        bad_gates = _sample_gates()
        bad_gates["human_gates"]["deploy"] = "false"
        non_bool = handle_mcp_request(
            {
                "jsonrpc": "2.0",
                "id": 6,
                "method": "tools/call",
                "params": {
                    "name": "execute",
                    "arguments": {"calls": [{"tool": "deploy_ship", "args": {"target": "berth-a"}}]},
                },
            },
            registry=reg,
            gate_policy=bad_gates,
            credential_vault=vault,
            context=trusted,
        )
        self.assertTrue(non_bool["result"]["isError"])
        self.assertIn("must be boolean", non_bool["result"]["structuredContent"]["error"])

        # Secret in handler exception is scrubbed in partial receipt
        exc_res = handle_mcp_request(
            {
                "jsonrpc": "2.0",
                "id": 7,
                "method": "tools/call",
                "params": {
                    "name": "execute",
                    "arguments": {"calls": [{"tool": "leaky_tool", "args": {}, "credential_refs": ["berth_cred"]}]},
                },
            },
            registry=reg,
            gate_policy=_sample_gates(),
            credential_vault=vault,
            context=trusted,
        )
        self.assertTrue(exc_res["result"]["isError"])
        err_text = exc_res["result"]["structuredContent"]["results"][0]["error"]
        self.assertNotIn("opaque-sealed-value-98765", err_text)
        self.assertIn("<SEALED>", err_text)

    def test_fail_closed_on_malformed_and_non_finite_json_and_mutating_without_gate(self) -> None:
        reg = _build_registry()
        gates = _sample_gates()

        with self.assertRaises(CodeModeInputError):
            reg.register(ToolSpec("bad", "bad", {}, lambda a, c: None, mutating=True, gate=None))

        for raw in ("[]", "1", "null", '{"jsonrpc":"2.0","id":8,"method":"tools/call","params":{"name":"execute","arguments":{"calls":[{"tool":"read_status","args":{"x":1e999}}]}}}'):
            res = handle_mcp_request(raw, registry=reg, gate_policy=gates)
            self.assertIn("error", res)


if __name__ == "__main__":
    unittest.main()
