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
    ApprovalRequest,
    CodeModeInputError,
    ExecutionContext,
    InMemorySpendLedger,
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
        parameters={"type": "object", "properties": {"ship": {"type": "string", "minLength": 1}}, "additionalProperties": False},
        handler=lambda args, creds: {"ship": args.get("ship", "unknown"), "status": "docked"},
        mutating=False,
    ))
    reg.register(ToolSpec(
        name="deploy_ship",
        description="Deploy a ship to a berth",
        parameters={
            "type": "object",
            "required": ["target"],
            "properties": {"target": {"type": "string", "enum": ["berth-a", "berth-b"]}},
            "additionalProperties": False,
        },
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

    def test_stateless_discover_and_compact_tools_list(self) -> None:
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

        bad_ver = handle_mcp_request(
            {"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {"_meta": {"protocolVersion": "2024-01-01"}}},
            registry=reg,
            gate_policy=gates,
        )
        self.assertIn("error", bad_ver)

    def test_server_context_approval_and_daily_spend_ledger(self) -> None:
        reg = _build_registry()
        gates = _sample_gates(max_daily_cost_usd=10.0)
        vault = {"berth_cred": "opaque-sealed-value-98765", "berth": "opaque"}
        ledger = InMemorySpendLedger()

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

        # Approval verifier checks call_index == 0 to prevent replay across batch items
        trusted_day1 = ExecutionContext(
            untrusted_input=False,
            approval_verifier=lambda req: isinstance(req, ApprovalRequest) and req.gate == "deploy" and req.call_index == 0,
            spend_ledger=ledger,
            utc_day="2026-12-27",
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
            context=trusted_day1,
        )
        self.assertFalse(ok_res["result"]["isError"])
        self.assertEqual(ok_res["result"]["structuredContent"]["results"][0]["output"]["used_credential"], "<SEALED>")

        # Second call same day pushes cumulative spend to 12.0 > 10.0 -> denied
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
            context=trusted_day1,
        )
        self.assertTrue(cap_res["result"]["isError"])

        # Next UTC day resets budget
        trusted_day2 = ExecutionContext(
            untrusted_input=False,
            approval_verifier=lambda req: req.gate == "deploy",
            spend_ledger=ledger,
            utc_day="2026-12-28",
        )
        day2_res = handle_mcp_request(
            {
                "jsonrpc": "2.0",
                "id": 5,
                "method": "tools/call",
                "params": {
                    "name": "execute",
                    "arguments": {"calls": [{"tool": "deploy_ship", "args": {"target": "berth-b"}}]},
                },
            },
            registry=reg,
            gate_policy=gates,
            credential_vault=vault,
            context=trusted_day2,
        )
        self.assertFalse(day2_res["result"]["isError"])

    def test_negative_cases_edge_inputs_and_registration_guards(self) -> None:
        reg = _build_registry()
        vault = {"berth_cred": "opaque-sealed-value-98765"}
        ledger = InMemorySpendLedger()
        trusted = ExecutionContext(
            untrusted_input=False,
            approval_verifier=lambda req: True,
            spend_ledger=ledger,
            utc_day="2026-12-27",
        )

        # Ungated paid tool & zero-cost spend tool rejected at registration
        with self.assertRaises(CodeModeInputError):
            reg.register(ToolSpec("paid", "paid", {}, lambda a, c: None, default_cost_usd=5.0))
        with self.assertRaises(CodeModeInputError):
            reg.register(ToolSpec("spend0", "spend0", {}, lambda a, c: None, mutating=True, gate="spend", default_cost_usd=0.0))

        # Enum validation on deploy_ship.target
        bad_enum = handle_mcp_request(
            {
                "jsonrpc": "2.0",
                "id": 6,
                "method": "tools/call",
                "params": {"name": "execute", "arguments": {"calls": [{"tool": "deploy_ship", "args": {"target": "berth-z"}}]}},
            },
            registry=reg,
            gate_policy=_sample_gates(),
            credential_vault=vault,
            context=trusted,
        )
        self.assertTrue(bad_enum["result"]["isError"])
        self.assertIn("enum", bad_enum["result"]["structuredContent"]["error"])

        # NaN output from handler reports executed=True, ok=False
        nan_res = handle_mcp_request(
            {
                "jsonrpc": "2.0",
                "id": 7,
                "method": "tools/call",
                "params": {"name": "execute", "arguments": {"calls": [{"tool": "nan_tool", "args": {}}]}},
            },
            registry=reg,
            gate_policy=_sample_gates(),
            credential_vault=vault,
            context=trusted,
        )
        self.assertTrue(nan_res["result"]["isError"])
        self.assertTrue(nan_res["result"]["structuredContent"]["results"][0]["executed"])

        # Invalid vault fails closed cleanly
        bad_vault = handle_mcp_request(
            {"jsonrpc": "2.0", "id": 8, "method": "tools/list"},
            registry=reg,
            gate_policy=_sample_gates(),
            credential_vault={"k": ""},  # type: ignore[dict-item]
        )
        self.assertIn("error", bad_vault)

        # Deep nesting fails closed without RecursionError
        deep: dict = {}
        cur = deep
        for _ in range(80):
            cur["a"] = {}
            cur = cur["a"]
        deep_res = handle_mcp_request(
            {"jsonrpc": "2.0", "id": 9, "method": "tools/call", "params": {"name": "execute", "arguments": {"calls": [{"tool": "read_status", "args": deep}]}}},
            registry=reg,
            gate_policy=_sample_gates(),
        )
        self.assertIn("error", deep_res)

        # 400-digit integer does not crash math.isfinite
        huge_int = handle_mcp_request(
            {"jsonrpc": "2.0", "id": 10, "method": "tools/call", "params": {"name": "execute", "arguments": {"calls": [{"tool": "read_status", "args": {"ship": 10**400}}]}}},
            registry=reg,
            gate_policy=_sample_gates(),
        )
        self.assertTrue(huge_int["result"]["isError"])

        # Secret in handler exception is scrubbed
        exc_res = handle_mcp_request(
            {
                "jsonrpc": "2.0",
                "id": 11,
                "method": "tools/call",
                "params": {"name": "execute", "arguments": {"calls": [{"tool": "leaky_tool", "args": {}, "credential_refs": ["berth_cred"]}]}},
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


if __name__ == "__main__":
    unittest.main()
