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
        name="read_authed",
        description="Read with sealed credential",
        parameters={"type": "object", "properties": {}, "additionalProperties": False},
        handler=lambda args, creds: {"ok": True},
        mutating=False,
        allowed_credentials=("berth_cred",),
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
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/list",
                "params": {"_meta": {"io.modelcontextprotocol/protocolVersion": "2024-01-01"}},
            },
            registry=reg,
            gate_policy=gates,
        )
        self.assertIn("error", bad_ver)

    def test_server_context_approval_and_daily_spend_ledger(self) -> None:
        reg = _build_registry()
        gates = _sample_gates(max_daily_cost_usd=10.0)
        vault = {"berth_cred": "opaque-sealed-value-98765", "berth": "opaque"}
        ledger = InMemorySpendLedger()

        # Default untrusted context cannot use sealed credentials even on non-mutating tools
        untrusted_cred = handle_mcp_request(
            {
                "jsonrpc": "2.0",
                "id": 2,
                "method": "tools/call",
                "params": {
                    "name": "execute",
                    "arguments": {"calls": [{"tool": "read_authed", "args": {}, "credential_refs": ["berth_cred"]}]},
                },
            },
            registry=reg,
            gate_policy=gates,
            credential_vault=vault,
        )
        self.assertTrue(untrusted_cred["result"]["isError"])
        self.assertIn("batch_digest=", untrusted_cred["result"]["structuredContent"]["error"])

        trusted_day1 = ExecutionContext(
            untrusted_input=False,
            approval_verifier=lambda req: (
                isinstance(req, ApprovalRequest)
                and req.gate == "deploy"
                and req.args.get("target") == "berth-a"
                and req.call_index == 0
            ),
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

        # Unsupported JSON Schema keywords rejected at registration
        with self.assertRaises(CodeModeInputError):
            reg.register(ToolSpec("bad_kw", "bad", {"type": "object", "properties": {"s": {"type": "string", "maxLength": 10}}}, lambda a, c: None))
        with self.assertRaises(CodeModeInputError):
            reg.register(ToolSpec("paid", "paid", {}, lambda a, c: None, default_cost_usd=5.0))
        with self.assertRaises(CodeModeInputError):
            reg.register(ToolSpec("spend0", "spend0", {}, lambda a, c: None, mutating=True, gate="spend", default_cost_usd=0.0))

        # Handler exception reports executed="unknown"
        exc_res = handle_mcp_request(
            {
                "jsonrpc": "2.0",
                "id": 5,
                "method": "tools/call",
                "params": {"name": "execute", "arguments": {"calls": [{"tool": "leaky_tool", "args": {}, "credential_refs": ["berth_cred"]}]}},
            },
            registry=reg,
            gate_policy=_sample_gates(),
            credential_vault=vault,
            context=trusted,
        )
        self.assertTrue(exc_res["result"]["isError"])
        rec = exc_res["result"]["structuredContent"]["results"][0]
        self.assertEqual(rec["executed"], "unknown")
        self.assertIn("<SEALED>", rec["error"])
        self.assertNotIn("opaque-sealed-value-98765", rec["error"])

        # NaN output reports executed=True, ok=False
        nan_res = handle_mcp_request(
            {
                "jsonrpc": "2.0",
                "id": 6,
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

        # null id rejected
        null_id = handle_mcp_request(
            {"jsonrpc": "2.0", "id": None, "method": "tools/list"},
            registry=reg,
            gate_policy=_sample_gates(),
        )
        self.assertIn("error", null_id)


if __name__ == "__main__":
    unittest.main()
