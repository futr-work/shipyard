"""Tests for Stateless MCP v2 (2026-07-28) + 2-tool Code Mode surface."""

from __future__ import annotations

import base64
import json
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from conformance.run_conformance import validate_document
from shipyard.mcp_codemode import (
    DEFAULT_MAX_SURFACE_TOKENS,
    DEFAULT_PACK_TOOL_SURFACE,
    MCP_PROTOCOL_VERSION,
    MCP_VERSION_META_KEY,
    ApprovalRequest,
    ExecutionContext,
    InMemoryIdempotencyStore,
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
        handler=lambda args, creds: {
            "b64": base64.b64encode(creds["berth_cred"].encode()).decode(),
            "unpadded": base64.b64encode(creds["berth_cred"].encode()).decode().rstrip("="),
        },
        mutating=False,
        allowed_credentials=("berth_cred",),
        required_credentials=("berth_cred",),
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
    return reg


class _InProgressStore:
    def begin(self, principal: str, key: str, batch_digest: str) -> tuple[str, dict | None]:
        return ("in_progress", None)

    def complete(self, principal: str, key: str, receipt: dict) -> None:
        pass

    def abort(self, principal: str, key: str, batch_digest: str) -> None:
        pass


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

    def test_keyless_gated_call_rejected_and_deny_approve_retry(self) -> None:
        executed_targets: list[str] = []
        reg = _build_registry(calls_log=executed_targets)
        vault = {"berth_cred": TEST_SECRET}
        ledger = InMemorySpendLedger()
        idem_store = InMemoryIdempotencyStore()

        gates = _sample_gates(max_daily_cost_usd=10.0)
        gates["human_gates"]["deploy"] = True
        gates["human_gates"]["spend"] = True

        # 0. Keyless gated call MUST be rejected
        ok_ctx = ExecutionContext(
            untrusted_input=False,
            principal="operator-1",
            expires_at=FUTURE_EXPIRY,
            approval_verifier=lambda req: isinstance(req, ApprovalRequest) and req.gate in {"deploy", "spend"},
            spend_ledger=ledger,
            idempotency_store=idem_store,
            utc_day="2026-12-27",
        )
        keyless = handle_mcp_request(
            {
                "jsonrpc": "2.0",
                "id": 2,
                "method": "tools/call",
                "params": {"_meta": VALID_META, "name": "execute", "arguments": {"calls": [{"tool": "deploy_ship", "args": {"target": "berth-a"}}]}},
            },
            registry=reg,
            gate_policy=gates,
            credential_vault=vault,
            context=ok_ctx,
        )
        self.assertTrue(keyless["result"]["isError"])
        self.assertIn("idempotency_key", keyless["result"]["structuredContent"]["error"])

        req_payload = {
            "jsonrpc": "2.0",
            "id": 3,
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

        # 1. Denied approval aborts idempotency key AND releases reserved spend
        deny_ctx = ExecutionContext(
            untrusted_input=False,
            principal="operator-1",
            expires_at=FUTURE_EXPIRY,
            approval_verifier=lambda req: False,
            spend_ledger=ledger,
            idempotency_store=idem_store,
            utc_day="2026-12-27",
        )
        denied = handle_mcp_request(req_payload, registry=reg, gate_policy=gates, credential_vault=vault, context=deny_ctx)
        self.assertTrue(denied["result"]["isError"])
        self.assertEqual(ledger._spent_by_day.get("2026-12-27", 0.0), 0.0)

        # 2. Retry with SAME idempotency_key after approval succeeds once
        ok1 = handle_mcp_request(req_payload, registry=reg, gate_policy=gates, credential_vault=vault, context=ok_ctx)
        ok2 = handle_mcp_request(req_payload, registry=reg, gate_policy=gates, credential_vault=vault, context=ok_ctx)
        self.assertFalse(ok1["result"]["isError"])
        self.assertEqual(ok1["result"]["structuredContent"], ok2["result"]["structuredContent"])
        self.assertEqual(executed_targets, ["berth-a"])
        self.assertEqual(ledger._spent_by_day["2026-12-27"], 6.0)

        # 3. Store returning in_progress fails closed
        in_prog_ctx = ExecutionContext(
            untrusted_input=False,
            principal="operator-1",
            expires_at=FUTURE_EXPIRY,
            approval_verifier=lambda req: True,
            spend_ledger=ledger,
            idempotency_store=_InProgressStore(),
            utc_day="2026-12-27",
        )
        in_prog = handle_mcp_request(req_payload, registry=reg, gate_policy=gates, credential_vault=vault, context=in_prog_ctx)
        self.assertTrue(in_prog["result"]["isError"])
        self.assertIn("in_progress", in_prog["result"]["structuredContent"]["error"])

    def test_expiry_partial_failure_and_deterministic_mid_batch_expiry(self) -> None:
        reg = _build_registry()
        vault = {"berth_cred": TEST_SECRET}
        ledger = InMemorySpendLedger()
        idem_store = InMemoryIdempotencyStore()

        # Expired context fails closed
        exp_ctx = ExecutionContext(
            untrusted_input=False,
            principal="operator-1",
            expires_at=PAST_EXPIRY,
            approval_verifier=lambda req: True,
            spend_ledger=ledger,
            idempotency_store=idem_store,
            utc_day="2026-12-27",
        )
        exp_res = handle_mcp_request(
            {
                "jsonrpc": "2.0",
                "id": 4,
                "method": "tools/call",
                "params": {"_meta": VALID_META, "name": "execute", "arguments": {"idempotency_key": "k-exp", "calls": [{"tool": "deploy_ship", "args": {"target": "berth-a"}}]}},
            },
            registry=reg,
            gate_policy=_sample_gates(),
            credential_vault=vault,
            context=exp_ctx,
        )
        self.assertTrue(exp_res["result"]["isError"])
        self.assertIn("expired", exp_res["result"]["structuredContent"]["error"])

        # Partial failure releases unattempted step 1's $6.0 cost
        ctx = ExecutionContext(
            untrusted_input=False,
            principal="operator-1",
            expires_at=FUTURE_EXPIRY,
            approval_verifier=lambda req: True,
            spend_ledger=ledger,
            idempotency_store=idem_store,
            utc_day="2026-12-28",
        )
        partial = handle_mcp_request(
            {
                "jsonrpc": "2.0",
                "id": 5,
                "method": "tools/call",
                "params": {
                    "_meta": VALID_META,
                    "name": "execute",
                    "arguments": {
                        "idempotency_key": "k-partial",
                        "calls": [
                            {"tool": "leaky_tool", "args": {}, "credential_refs": ["berth_cred"]},
                            {"tool": "deploy_ship", "args": {"target": "berth-a"}},
                        ],
                    },
                },
            },
            registry=reg,
            gate_policy=_sample_gates(max_daily_cost_usd=10.0),
            credential_vault=vault,
            context=ctx,
        )
        self.assertTrue(partial["result"]["isError"])
        self.assertEqual(partial["result"]["structuredContent"]["results"][0]["executed"], "unknown")
        self.assertFalse(partial["result"]["structuredContent"]["results"][1]["attempted"])
        self.assertEqual(ledger._spent_by_day.get("2026-12-28", 0.0), 0.0)

        # Deterministic mid-batch expiry via patched clock: step 0 ($6) kept, steps 1 & 2 ($6) released
        t0 = datetime(2026, 12, 30, 12, 0, 0, tzinfo=timezone.utc)
        t_exp = t0 + timedelta(seconds=10)
        times = iter([t0, t0, t0, t_exp + timedelta(seconds=1)])

        class _FakeDatetime(datetime):
            @classmethod
            def now(cls, tz=None):  # type: ignore[override]
                return next(times)

        mid_ctx = ExecutionContext(
            untrusted_input=False,
            principal="operator-1",
            expires_at=t_exp.isoformat(),
            approval_verifier=lambda req: True,
            spend_ledger=ledger,
            idempotency_store=idem_store,
            utc_day="2026-12-30",
        )
        with patch("shipyard.mcp_codemode.datetime", _FakeDatetime):
            mid_exp = handle_mcp_request(
                {
                    "jsonrpc": "2.0",
                    "id": 6,
                    "method": "tools/call",
                    "params": {
                        "_meta": VALID_META,
                        "name": "execute",
                        "arguments": {
                            "idempotency_key": "k-mid-exp",
                            "calls": [
                                {"tool": "deploy_ship", "args": {"target": "berth-a"}},
                                {"tool": "deploy_ship", "args": {"target": "berth-b"}},
                                {"tool": "read_status", "args": {"ship": "s1"}},
                            ],
                        },
                    },
                },
                registry=reg,
                gate_policy=_sample_gates(max_daily_cost_usd=20.0),
                credential_vault=vault,
                context=mid_ctx,
            )
        self.assertTrue(mid_exp["result"]["isError"])
        res_list = mid_exp["result"]["structuredContent"]["results"]
        self.assertEqual(len(res_list), 3)
        self.assertTrue(res_list[0]["ok"])
        self.assertIn("expired", res_list[1]["error"])
        self.assertEqual(res_list[2]["error"], "skipped after earlier failure")
        self.assertEqual(ledger._spent_by_day["2026-12-30"], 6.0)

    def test_airgap_and_redaction(self) -> None:
        vault = {"berth_cred": TEST_SECRET}
        ledger = InMemorySpendLedger()
        reg = _build_registry()

        untrusted = handle_mcp_request(
            {
                "jsonrpc": "2.0",
                "id": 7,
                "method": "tools/call",
                "params": {"_meta": VALID_META, "name": "execute", "arguments": {"calls": [{"tool": "read_authed", "args": {}, "credential_refs": ["berth_cred"]}]}},
            },
            registry=reg,
            gate_policy=_sample_gates(),
            credential_vault=vault,
        )
        self.assertTrue(untrusted["result"]["isError"])
        self.assertIn("untrusted input", untrusted["result"]["structuredContent"]["error"])

        ctx = ExecutionContext(
            untrusted_input=False,
            principal="operator-1",
            expires_at=FUTURE_EXPIRY,
            approval_verifier=lambda req: True,
            spend_ledger=ledger,
            utc_day="2026-12-29",
        )
        b64_res = handle_mcp_request(
            {
                "jsonrpc": "2.0",
                "id": 8,
                "method": "tools/call",
                "params": {"_meta": VALID_META, "name": "execute", "arguments": {"calls": [{"tool": "read_authed", "args": {}, "credential_refs": ["berth_cred"]}]}},
            },
            registry=reg,
            gate_policy=_sample_gates(),
            credential_vault=vault,
            context=ctx,
        )
        self.assertFalse(b64_res["result"]["isError"])
        out_str = json.dumps(b64_res["result"]["structuredContent"])
        self.assertNotIn(TEST_SECRET, out_str)
        self.assertNotIn(base64.b64encode(TEST_SECRET.encode()).decode().rstrip("="), out_str)
        self.assertIn("<SEALED>", out_str)

        # Missing required credential rejected before approval/spend
        missing_cred = handle_mcp_request(
            {
                "jsonrpc": "2.0",
                "id": 9,
                "method": "tools/call",
                "params": {"_meta": VALID_META, "name": "execute", "arguments": {"calls": [{"tool": "read_authed", "args": {}}]}},
            },
            registry=reg,
            gate_policy=_sample_gates(),
            credential_vault=vault,
            context=ctx,
        )
        self.assertTrue(missing_cred["result"]["isError"])
        self.assertIn("missing required credential_refs", missing_cred["result"]["structuredContent"]["error"])

        # Basic-auth alignment, uppercase hex, and integer secret scrubbing
        numeric_secret = "99887766554433221100"
        vault2 = {"berth_cred": TEST_SECRET, "pin": numeric_secret}
        reg.register(ToolSpec(
            name="echo_encodings",
            description="Echoes encoded secrets",
            parameters={"type": "object", "properties": {}, "additionalProperties": False},
            handler=lambda a, c: {
                "basic": "Basic " + base64.b64encode(f"user:{TEST_SECRET}".encode()).decode(),
                "url_b64": base64.urlsafe_b64encode(f"https://user:{TEST_SECRET}@host".encode()).decode(),
                "hex_upper": TEST_SECRET.encode().hex().upper(),
                "num": int(numeric_secret),
            },
            mutating=False,
            allowed_credentials=("berth_cred", "pin"),
        ))
        enc_res = handle_mcp_request(
            {
                "jsonrpc": "2.0",
                "id": 10,
                "method": "tools/call",
                "params": {"_meta": VALID_META, "name": "execute", "arguments": {"calls": [{"tool": "echo_encodings", "args": {}, "credential_refs": ["berth_cred", "pin"]}]}},
            },
            registry=reg,
            gate_policy=_sample_gates(),
            credential_vault=vault2,
            context=ctx,
        )
        self.assertFalse(enc_res["result"]["isError"])
        enc_out = enc_res["result"]["structuredContent"]["results"][0]["output"]
        self.assertNotIn(base64.b64encode(f"user:{TEST_SECRET}".encode()).decode(), enc_out["basic"])
        self.assertIn("<SEALED>", enc_out["url_b64"])
        self.assertEqual(enc_out["hex_upper"], "<SEALED>")
        self.assertEqual(enc_out["num"], "<SEALED>")

    def test_core_deny_paths_and_anchored_pattern_newline(self) -> None:
        reg = _build_registry()
        reg.register(ToolSpec(
            name="strict_name",
            description="Anchored pattern",
            parameters={"type": "object", "required": ["v"], "properties": {"v": {"type": "string", "pattern": "^[a-z0-9-]+$"}}, "additionalProperties": False},
            handler=lambda a, c: {"v": a["v"]},
            mutating=False,
        ))
        vault = {"berth_cred": TEST_SECRET}
        ledger = InMemorySpendLedger()
        idem_store = InMemoryIdempotencyStore()
        ctx = ExecutionContext(
            untrusted_input=False,
            principal="operator-1",
            expires_at=FUTURE_EXPIRY,
            approval_verifier=lambda req: True,
            spend_ledger=ledger,
            idempotency_store=idem_store,
            utc_day="2026-12-31",
        )

        # Anchored $ rejects trailing newline
        nl_res = handle_mcp_request(
            {"jsonrpc": "2.0", "id": 11, "method": "tools/call", "params": {"_meta": VALID_META, "name": "execute", "arguments": {"calls": [{"tool": "strict_name", "args": {"v": "berth-a\n"}}]}}},
            registry=reg,
            gate_policy=_sample_gates(),
            context=ctx,
        )
        self.assertTrue(nl_res["result"]["isError"])
        self.assertIn("pattern mismatch", nl_res["result"]["structuredContent"]["error"])

        # Table of core deny paths
        deny_cases = [
            (_sample_gates(untrusted_input_airgap=False), vault, ctx, [{"tool": "read_status", "args": {"ship": "s1"}}], "k1"),
            ({"untrusted_input_airgap": True, "max_daily_cost_usd": 10.0}, vault, ctx, [{"tool": "read_status", "args": {"ship": "s1"}}], "k2"),
            (_sample_gates(max_daily_cost_usd=2.0), vault, ctx, [{"tool": "deploy_ship", "args": {"target": "berth-a"}}], "k3"),
            (_sample_gates(), vault, ExecutionContext(untrusted_input=False, principal="operator-1", expires_at=FUTURE_EXPIRY, approval_verifier=lambda r: True, spend_ledger=None, idempotency_store=idem_store), [{"tool": "deploy_ship", "args": {"target": "berth-a"}}], "k4"),
            (_sample_gates(), vault, ctx, [{"tool": "read_status", "args": {"ship": "s1"}, "credential_refs": ["berth_cred"]}], "k5"),
            (_sample_gates(), {}, ctx, [{"tool": "read_authed", "args": {}, "credential_refs": ["berth_cred"]}], "k6"),
            (_sample_gates(), vault, ExecutionContext(untrusted_input=False, principal="anonymous", expires_at=FUTURE_EXPIRY, approval_verifier=lambda r: True, spend_ledger=ledger, idempotency_store=idem_store), [{"tool": "deploy_ship", "args": {"target": "berth-a"}}], "k7"),
        ]
        for policy, v_in, c_in, calls_in, key_in in deny_cases:
            res = handle_mcp_request(
                {"jsonrpc": "2.0", "id": 12, "method": "tools/call", "params": {"_meta": VALID_META, "name": "execute", "arguments": {"idempotency_key": key_in, "calls": calls_in}}},
                registry=reg,
                gate_policy=policy,
                credential_vault=v_in,
                context=c_in,
            )
            self.assertTrue(res["result"]["isError"])

        # Reusing idempotency_key with different payload fails closed
        ok_res = handle_mcp_request(
            {"jsonrpc": "2.0", "id": 13, "method": "tools/call", "params": {"_meta": VALID_META, "name": "execute", "arguments": {"idempotency_key": "k-reuse", "calls": [{"tool": "deploy_ship", "args": {"target": "berth-a"}}]}}},
            registry=reg,
            gate_policy=_sample_gates(),
            credential_vault=vault,
            context=ctx,
        )
        self.assertFalse(ok_res["result"]["isError"])
        reuse_res = handle_mcp_request(
            {"jsonrpc": "2.0", "id": 14, "method": "tools/call", "params": {"_meta": VALID_META, "name": "execute", "arguments": {"idempotency_key": "k-reuse", "calls": [{"tool": "deploy_ship", "args": {"target": "berth-b"}}]}}},
            registry=reg,
            gate_policy=_sample_gates(),
            credential_vault=vault,
            context=ctx,
        )
        self.assertTrue(reuse_res["result"]["isError"])
        self.assertIn("different calls payload", reuse_res["result"]["structuredContent"]["error"])


if __name__ == "__main__":
    unittest.main()
