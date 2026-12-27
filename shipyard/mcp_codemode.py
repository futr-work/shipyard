"""Stateless MCP v2 (2026-07-28) + 2-tool Code Mode surface over gates.v1."""

from __future__ import annotations

import json
import math
from dataclasses import dataclass, field
from typing import Any, Callable

from .gates import finite_non_negative

MCP_PROTOCOL_VERSION = "2026-07-28"
DEFAULT_MAX_SURFACE_TOKENS = 1000
VALID_HUMAN_GATES = ("spend", "deploy", "external_send")
DEFAULT_PACK_TOOL_SURFACE: dict[str, Any] = {
    "protocol": "mcp",
    "protocol_version": MCP_PROTOCOL_VERSION,
    "transport": "stateless_http",
    "mode": "code_mode",
    "tools": ["search", "execute"],
    "sealed_credentials": True,
    "max_surface_tokens": DEFAULT_MAX_SURFACE_TOKENS,
    "gates_enforced": True,
}


class GateDeniedError(PermissionError):
    """Raised when a gates.v1 policy blocks a Code Mode execution."""


class CodeModeInputError(ValueError):
    """Raised when a Stateless MCP v2 or Code Mode payload is malformed."""


@dataclass(frozen=True)
class ToolSpec:
    """Registered capability exposed via Code Mode search() and execute()."""

    name: str
    description: str
    parameters: dict[str, Any]
    handler: Callable[[dict[str, Any], dict[str, str]], Any]
    mutating: bool = False
    gate: str | None = None
    default_cost_usd: float = 0.0


@dataclass
class ToolRegistry:
    """In-memory catalog of tools discoverable via search() and runnable via execute()."""

    _tools: dict[str, ToolSpec] = field(default_factory=dict)

    def register(self, spec: ToolSpec) -> None:
        if not spec.name or not spec.name.strip():
            raise CodeModeInputError("tool name must be non-empty")
        if spec.gate is not None and spec.gate not in VALID_HUMAN_GATES:
            raise CodeModeInputError(f"unknown gate category: {spec.gate}")
        if not finite_non_negative(spec.default_cost_usd):
            raise CodeModeInputError("default_cost_usd must be finite and non-negative")
        self._tools[spec.name] = spec

    def get(self, name: str) -> ToolSpec | None:
        return self._tools.get(name)

    def search(self, query: str = "", *, limit: int = 10) -> list[dict[str, Any]]:
        if not isinstance(query, str):
            raise CodeModeInputError("search query must be a string")
        if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1 or limit > 50:
            raise CodeModeInputError("search limit must be an integer between 1 and 50")
        needle = query.strip().lower()
        matches: list[dict[str, Any]] = []
        for spec in self._tools.values():
            haystack = f"{spec.name} {spec.description}".lower()
            if not needle or needle in haystack:
                matches.append({
                    "name": spec.name,
                    "description": spec.description,
                    "parameters": spec.parameters,
                    "mutating": spec.mutating,
                    "gate": spec.gate,
                })
            if len(matches) >= limit:
                break
        return matches


def _has_non_finite(value: Any) -> bool:
    if isinstance(value, float):
        return not math.isfinite(value)
    if isinstance(value, list):
        return any(_has_non_finite(item) for item in value)
    if isinstance(value, dict):
        return any(_has_non_finite(v) for v in value.values())
    return False


def _scrub_secrets(value: Any, vault: dict[str, str]) -> Any:
    secrets = [v for v in vault.values() if isinstance(v, str) and len(v) >= 4]
    if isinstance(value, str):
        redacted = value
        for secret in secrets:
            if secret in redacted:
                redacted = redacted.replace(secret, "<SEALED>")
        return redacted
    if isinstance(value, list):
        return [_scrub_secrets(item, vault) for item in value]
    if isinstance(value, dict):
        return {k: _scrub_secrets(v, vault) for k, v in value.items()}
    return value


def check_gates(
    spec: ToolSpec,
    *,
    gate_policy: dict[str, Any],
    approval_tokens: dict[str, str] | None = None,
    estimated_cost_usd: float | None = None,
    untrusted_input: bool = False,
) -> None:
    """Enforce gates.v1 as a non-bypassable fail-closed mutation boundary."""
    if not isinstance(gate_policy, dict) or gate_policy.get("untrusted_input_airgap") is not True:
        raise GateDeniedError("gates.v1: untrusted_input_airgap must be true")
    if untrusted_input and (spec.mutating or spec.gate is not None):
        raise GateDeniedError(f"gates.v1: untrusted input cannot trigger mutating/gated tool '{spec.name}'")

    cost = spec.default_cost_usd if estimated_cost_usd is None else estimated_cost_usd
    if not finite_non_negative(cost):
        raise GateDeniedError("gates.v1: estimated_cost_usd must be finite and non-negative")
    max_daily = gate_policy.get("max_daily_cost_usd")
    if not finite_non_negative(max_daily):
        raise GateDeniedError("gates.v1: max_daily_cost_usd must be finite and non-negative")
    if cost > max_daily:
        raise GateDeniedError(f"gates.v1: estimated cost {cost} exceeds max_daily_cost_usd {max_daily}")

    human_gates = gate_policy.get("human_gates")
    if not isinstance(human_gates, dict):
        raise GateDeniedError("gates.v1: human_gates missing")
    if spec.gate is not None:
        if spec.gate not in human_gates:
            raise GateDeniedError(f"gates.v1: missing human_gates.{spec.gate}")
        if human_gates[spec.gate] is True:
            token = (approval_tokens or {}).get(spec.gate)
            if not isinstance(token, str) or not token.strip():
                raise GateDeniedError(f"gates.v1: human gate '{spec.gate}' requires explicit approval")


def execute_codemode(
    calls: list[dict[str, Any]],
    *,
    registry: ToolRegistry,
    gate_policy: dict[str, Any],
    credential_vault: dict[str, str] | None = None,
    approval_tokens: dict[str, str] | None = None,
    untrusted_input: bool = False,
) -> dict[str, Any]:
    """Run a bounded sequence of sandboxed Code Mode tool calls with sealed credentials."""
    if not isinstance(calls, list) or not calls or len(calls) > 20:
        raise CodeModeInputError("calls must be a non-empty list of at most 20 steps")
    if _has_non_finite(calls):
        raise CodeModeInputError("calls contain non-finite numeric values")

    vault = dict(credential_vault or {})
    results: list[dict[str, Any]] = []
    gates_checked: list[str] = []

    for index, call in enumerate(calls):
        if not isinstance(call, dict):
            raise CodeModeInputError(f"calls[{index}] must be an object")
        tool_name = call.get("tool")
        args = call.get("args", {})
        if not isinstance(tool_name, str) or not tool_name.strip():
            raise CodeModeInputError(f"calls[{index}].tool must be a non-empty string")
        if not isinstance(args, dict):
            raise CodeModeInputError(f"calls[{index}].args must be an object")

        spec = registry.get(tool_name)
        if spec is None:
            raise CodeModeInputError(f"unknown tool: {tool_name}")

        est_cost = call.get("estimated_cost_usd")
        check_gates(
            spec,
            gate_policy=gate_policy,
            approval_tokens=approval_tokens,
            estimated_cost_usd=est_cost,
            untrusted_input=untrusted_input,
        )
        if spec.gate is not None:
            gates_checked.append(spec.gate)

        cred_refs = call.get("credential_refs", [])
        if not isinstance(cred_refs, list) or any(not isinstance(r, str) for r in cred_refs):
            raise CodeModeInputError(f"calls[{index}].credential_refs must be a list of strings")
        sealed_slice: dict[str, str] = {}
        for ref in cred_refs:
            if ref not in vault:
                raise GateDeniedError(f"sealed credential '{ref}' not available")
            sealed_slice[ref] = vault[ref]

        raw_result = spec.handler(args, sealed_slice)
        results.append({
            "tool": tool_name,
            "ok": True,
            "output": _scrub_secrets(raw_result, vault),
        })

    return {
        "ok": True,
        "sealed_credentials": True,
        "gates_checked": gates_checked,
        "results": results,
    }


def codemode_tool_definitions() -> list[dict[str, Any]]:
    """Return the compact 2-tool Code Mode MCP surface (~1,000 token budget)."""
    return [
        {
            "name": "search",
            "description": "Search available Pack/Ship capabilities and schemas.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "query": {"type": "string"},
                    "limit": {"type": "integer", "minimum": 1, "maximum": 50},
                },
                "additionalProperties": False,
            },
        },
        {
            "name": "execute",
            "description": "Execute bounded capability calls under sealed credentials and gates.v1.",
            "inputSchema": {
                "type": "object",
                "required": ["calls"],
                "properties": {
                    "calls": {"type": "array", "minItems": 1, "maxItems": 20},
                    "approval_tokens": {"type": "object"},
                    "untrusted_input": {"type": "boolean"},
                },
                "additionalProperties": False,
            },
        },
    ]


def _jsonrpc_error(req_id: Any, code: int, message: str) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": req_id, "error": {"code": code, "message": message}}


def handle_mcp_request(
    payload: dict[str, Any] | str | bytes,
    *,
    registry: ToolRegistry,
    gate_policy: dict[str, Any],
    credential_vault: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Stateless HTTP MCP (2026-07-28) JSON-RPC 2.0 handler with zero session state."""
    if isinstance(payload, (str, bytes)):
        try:
            text = payload.decode("utf-8") if isinstance(payload, bytes) else payload
            data = json.loads(
                text,
                parse_constant=lambda c: (_ for _ in ()).throw(CodeModeInputError(f"non-finite JSON: {c}")),
            )
        except Exception as exc:
            return _jsonrpc_error(None, -32700, f"Parse error: {exc}")
    elif isinstance(payload, dict):
        if _has_non_finite(payload):
            return _jsonrpc_error(None, -32600, "Invalid Request: non-finite number")
        data = payload
    else:
        return _jsonrpc_error(None, -32600, "Invalid Request")

    req_id = data.get("id")
    if isinstance(req_id, bool) or (req_id is not None and not isinstance(req_id, (str, int))):
        return _jsonrpc_error(None, -32600, "Invalid Request: bad id")
    if data.get("jsonrpc") != "2.0" or not isinstance(data.get("method"), str):
        return _jsonrpc_error(req_id, -32600, "Invalid Request")

    method = data["method"]
    params = data.get("params") or {}
    if not isinstance(params, dict):
        return _jsonrpc_error(req_id, -32602, "Invalid params")

    if method == "initialize":
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "protocolVersion": MCP_PROTOCOL_VERSION,
                "stateless": True,
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {"name": "shipyard-codemode", "version": "0.6.0"},
            },
        }
    if method == "tools/list":
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {"tools": codemode_tool_definitions()},
        }
    if method == "tools/call":
        name = params.get("name")
        arguments = params.get("arguments") or {}
        if not isinstance(name, str) or not isinstance(arguments, dict):
            return _jsonrpc_error(req_id, -32602, "Invalid tools/call params")
        try:
            if name == "search":
                items = registry.search(
                    arguments.get("query", ""),
                    limit=arguments.get("limit", 10),
                )
                return {"jsonrpc": "2.0", "id": req_id, "result": {"content": items, "isError": False}}
            if name == "execute":
                receipt = execute_codemode(
                    arguments.get("calls"),  # type: ignore[arg-type]
                    registry=registry,
                    gate_policy=gate_policy,
                    credential_vault=credential_vault,
                    approval_tokens=arguments.get("approval_tokens"),
                    untrusted_input=bool(arguments.get("untrusted_input", False)),
                )
                return {"jsonrpc": "2.0", "id": req_id, "result": {"content": receipt, "isError": False}}
            return _jsonrpc_error(req_id, -32602, f"Unknown tool: {name}")
        except (CodeModeInputError, GateDeniedError) as exc:
            return {"jsonrpc": "2.0", "id": req_id, "result": {"content": {"error": str(exc)}, "isError": True}}

    return _jsonrpc_error(req_id, -32601, f"Method not found: {method}")
