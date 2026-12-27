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
        parameters={"type": "object", "properties": {"ship": {"type": "string"}}},
        handler=lambda args, creds: {"ship": args.get("ship", "unknown"), "status": "docked"},
        mutating=False,
    ))
    reg.register(ToolSpec(
        name="deploy_ship",
        description="Deploy a ship to a berth",
        parameters={"type": "object", "properties": {"target": {"type": "string"}}},
        handler=lambda args, creds: {
            "deployed": args.get("target"),
            "used_credential": creds.get("berth_cred", ""),
        },
        mutating=True,
        gate="deploy",
        default_cost_usd=1.5,
    ))
    return reg


class TestMcpCodeMode(unittest.TestCase):
    def test_pack_tool_surface_conformance(self) -> None:
        self.assertEqual(validate_document("pack", _sample_pack_with_surface()), [])
        self.assertTrue(validate_document("pack", _sample_pack_with_surface(tools=["search"])))
        self.assertTrue(validate_document("pack", _sample_pack_with_surface(sealed_credentials=False)))
        self.assertTrue(validate_document("pack", _sample_pack_with_surface(gates_enforced=False)))

    def test_stateless_initialize_and_compact_tools_list(self) -> None:
        reg = _build_registry()
        gates = _sample_gates()
        init_res = handle_mcp_request(
            {"jsonrpc": "2.0", "id": 1, "method": "initialize"},
            registry=reg,
            gate_policy=gates,
        )
        self.assertEqual(init_res["result"]["protocolVersion"], MCP_PROTOCOL_VERSION)
        self.assertTrue(init_res["result"]["stateless"])

        list_res = handle_mcp_request(
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
            registry=reg,
            gate_policy=gates,
        )
        tools = list_res["result"]["tools"]
        self.assertEqual([t["name"] for t in tools], ["search", "execute"])
        approx_tokens = len(json.dumps(tools)) // 4
        self.assertLessEqual(approx_tokens, DEFAULT_MAX_SURFACE_TOKENS)

    def test_search_and_execute_with_sealed_credentials_and_gates(self) -> None:
        reg = _build_registry()
        gates = _sample_gates()
        vault = {"berth_cred": "opaque-sealed-value-98765"}

        search_res = handle_mcp_request(
            {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "search", "arguments": {"query": "status"}}},
            registry=reg,
            gate_policy=gates,
            credential_vault=vault,
        )
        self.assertFalse(search_res["result"]["isError"])
        self.assertEqual([t["name"] for t in search_res["result"]["content"]], ["read_status"])

        blocked_res = handle_mcp_request(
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
        )
        self.assertTrue(blocked_res["result"]["isError"])
        self.assertIn("deploy", blocked_res["result"]["content"]["error"])

        airgap_res = handle_mcp_request(
            {
                "jsonrpc": "2.0",
                "id": 5,
                "method": "tools/call",
                "params": {
                    "name": "execute",
                    "arguments": {
                        "calls": [{"tool": "deploy_ship", "args": {"target": "berth-a"}, "credential_refs": ["berth_cred"]}],
                        "approval_tokens": {"deploy": "approved-by-captain"},
                        "untrusted_input": True,
                    },
                },
            },
            registry=reg,
            gate_policy=gates,
            credential_vault=vault,
        )
        self.assertTrue(airgap_res["result"]["isError"])
        self.assertIn("untrusted input", airgap_res["result"]["content"]["error"])

        ok_res = handle_mcp_request(
            {
                "jsonrpc": "2.0",
                "id": 6,
                "method": "tools/call",
                "params": {
                    "name": "execute",
                    "arguments": {
                        "calls": [{"tool": "deploy_ship", "args": {"target": "berth-a"}, "credential_refs": ["berth_cred"]}],
                        "approval_tokens": {"deploy": "approved-by-captain"},
                    },
                },
            },
            registry=reg,
            gate_policy=gates,
            credential_vault=vault,
        )
        self.assertFalse(ok_res["result"]["isError"])
        output = ok_res["result"]["content"]["results"][0]["output"]
        self.assertEqual(output["deployed"], "berth-a")
        self.assertEqual(output["used_credential"], "<SEALED>")

    def test_fail_closed_on_non_finite_json(self) -> None:
        reg = _build_registry()
        gates = _sample_gates()
        res = handle_mcp_request(
            '{"jsonrpc":"2.0","id":7,"method":"tools/call","params":{"name":"execute","arguments":{"calls":[{"tool":"read_status","args":{"x":NaN}}]}}}',
            registry=reg,
            gate_policy=gates,
        )
        self.assertIn("error", res)


if __name__ == "__main__":
    unittest.main()
