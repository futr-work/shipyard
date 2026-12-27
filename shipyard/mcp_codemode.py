"""Stateless MCP v2 (2026-07-28) + 2-tool Code Mode surface over gates.v1."""

from __future__ import annotations

import json
import math
import threading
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
    allowed_credentials: tuple[str, ...] = ()


@dataclass
class SpendLedger:
    """Thread-safe server-side daily spend ledger for atomic batch reservation."""

    spent_usd: float = 0.0
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    def reserve(self, amount_usd: float, *, max_daily_cost_usd: float) -> float:
        if not finite_non_negative(amount_usd) or not finite_non_negative(max_daily_cost_usd):
            raise GateDeniedError("gates.v1: spend amounts must be finite and non-negative")
        with self._lock:
            projected = self.spent_usd + amount_usd
            if projected > max_daily_cost_usd:
                raise GateDeniedError(
                    f"gates.v1: projected daily spend {projected} exceeds max_daily_cost_usd {max_daily_cost_usd}"
                )
            self.spent_usd = projected
            return self.spent_usd


@dataclass(frozen=True)
class ExecutionContext:
    """Trusted server-side execution context (never supplied by the MCP client)."""

    untrusted_input: bool = True
    approval_verifier: Callable[[str, ToolSpec, dict[str, Any]], bool] | None = None
    spend_ledger: SpendLedger | None = None


@dataclass
class ToolRegistry:
    """In-memory catalog of tools discoverable via search() and runnable via execute()."""

    _tools: dict[str, ToolSpec] = field(default_factory=dict)

    def register(self, spec: ToolSpec) -> None:
        if not spec.name or not spec.name.strip():
            raise CodeModeInputError("tool name must be non-empty")
        if spec.name in self._tools:
            raise CodeModeInputError(f"duplicate tool registration: {spec.name}")
        if spec.gate is not None and spec.gate not in VALID_HUMAN_GATES:
            raise CodeModeInputError(f"unknown gate category: {spec.gate}")
        if spec.mutating and spec.gate is None:
            raise CodeModeInputError(f"mutating tool '{spec.name}' must declare a gate")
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
                    "allowed_credentials": list(spec.allowed_credentials),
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


def _validate_vault(vault: dict[str, str]) -> dict[str, str]:
    clean: dict[str, str] = {}
    for k, v in vault.items():
        if not isinstance(k, str) or not k or not isinstance(v, str) or len(v) < 4:
            raise GateDeniedError("sealed credential vault entries must be non-empty keys with >=4 char secrets")
        clean[k] = v
    return clean


def _scrub_secrets(value: Any, vault: dict[str, str]) -> Any:
    secrets = sorted(vault.values(), key=len, reverse=True)
    if isinstance(value, str):
        redacted = value
        for secret in secrets:
            if secret in redacted:
                redacted = redacted.replace(secret, "<SEALED>")
        return redacted
    if isinstance(value, bytes):
        return _scrub_secrets(value.decode("utf-8", errors="replace"), vault)
    if isinstance(value, (list, tuple, set, frozenset)):
        return [_scrub_secrets(item, vault) for item in value]
    if isinstance(value, dict):
        return {_scrub_secrets(str(k), vault): _scrub_secrets(v, vault) for k, v in value.items()}
    if isinstance(value, (int, float, bool)) or value is None:
        return value
    return _scrub_secrets(str(value), vault)


def _validate_args_against_schema(args: dict[str, Any], schema: dict[str, Any]) -> None:
    if not isinstance(schema, dict):
        return
    for req in schema.get("required", []):
        if req not in args:
            raise CodeModeInputError(f"missing required arg: {req}")
    props = schema.get("properties", {})
    if schema.get("additionalProperties") is False:
        unknown = [k for k in args if k not in props]
        if unknown:
            raise CodeModeInputError(f"unknown args: {', '.join(unknown)}")
    for key, prop in props.items():
        if key not in args or not isinstance(prop, dict):
            continue
        expected = prop.get("type")
        val = args[key]
        if expected == "string" and not isinstance(val, str):
            raise CodeModeInputError(f"arg '{key}' must be a string")
        if expected == "integer" and (isinstance(val, bool) or not isinstance(val, int)):
            raise CodeModeInputError(f"arg '{key}' must be an integer")
        if expected == "boolean" and not isinstance(val, bool):
            raise CodeModeInputError(f"arg '{key}' must be a boolean")
        if expected == "number" and (isinstance(val, bool) or not isinstance(val, (int, float)) or not math.isfinite(val)):
            raise CodeModeInputError(f"arg '{key}' must be a finite number")


def check_gates(
    spec: ToolSpec,
    args: dict[str, Any],
    *,
    gate_policy: dict[str, Any],
    context: ExecutionContext,
) -> None:
    """Enforce gates.v1 as a non-bypassable fail-closed mutation boundary."""
    if not isinstance(gate_policy, dict) or gate_policy.get("untrusted_input_airgap") is not True:
        raise GateDeniedError("gates.v1: untrusted_input_airgap must be true")
    if context.untrusted_input and (spec.mutating or spec.gate is not None):
        raise GateDeniedError(f"gates.v1: untrusted input cannot trigger mutating/gated tool '{spec.name}'")

    human_gates = gate_policy.get("human_gates")
    if not isinstance(human_gates, dict):
        raise GateDeniedError("gates.v1: human_gates missing")
    if spec.gate is not None:
        if spec.gate not in human_gates:
            raise GateDeniedError(f"gates.v1: missing human_gates.{spec.gate}")
        gate_flag = human_gates[spec.gate]
        if not isinstance(gate_flag, bool):
            raise GateDeniedError(f"gates.v1: human_gates.{spec.gate} must be boolean")
        if gate_flag is True:
            if context.approval_verifier is None or context.approval_verifier(spec.gate, spec, args) is not True:
                raise GateDeniedError(f"gates.v1: human gate '{spec.gate}' requires server-verified approval")


def execute_codemode(
    calls: list[dict[str, Any]],
    *,
    registry: ToolRegistry,
    gate_policy: dict[str, Any],
    credential_vault: dict[str, str] | None = None,
    context: ExecutionContext | None = None,
) -> dict[str, Any]:
    """Two-pass sandboxed Code Mode execution: authorize entire batch first, then execute."""
    if not isinstance(calls, list) or not calls or len(calls) > 20:
        raise CodeModeInputError("calls must be a non-empty list of at most 20 steps")
    if _has_non_finite(calls):
        raise CodeModeInputError("calls contain non-finite numeric values")

    ctx = context if context is not None else ExecutionContext(untrusted_input=True)
    vault = _validate_vault(dict(credential_vault or {}))

    # Pass 1: validate, authorize gates, check credential allowlists, and reserve batch spend atomically.
    prepared: list[tuple[ToolSpec, dict[str, Any], dict[str, str]]] = []
    gates_checked: list[str] = []
    total_batch_cost = 0.0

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
        _validate_args_against_schema(args, spec.parameters)

        check_gates(spec, args, gate_policy=gate_policy, context=ctx)
        if spec.gate is not None:
            gates_checked.append(spec.gate)

        cred_refs = call.get("credential_refs", [])
        if not isinstance(cred_refs, list) or any(not isinstance(r, str) for r in cred_refs):
            raise CodeModeInputError(f"calls[{index}].credential_refs must be a list of strings")
        sealed_slice: dict[str, str] = {}
        for ref in cred_refs:
            if ref not in spec.allowed_credentials:
                raise GateDeniedError(f"tool '{spec.name}' is not permitted to access credential '{ref}'")
            if ref not in vault:
                raise GateDeniedError(f"sealed credential '{ref}' not available")
            sealed_slice[ref] = vault[ref]

        total_batch_cost += spec.default_cost_usd
        prepared.append((spec, args, sealed_slice))

    max_daily = gate_policy.get("max_daily_cost_usd") if isinstance(gate_policy, dict) else None
    if not finite_non_negative(max_daily):
        raise GateDeniedError("gates.v1: max_daily_cost_usd must be finite and non-negative")
    if total_batch_cost > 0:
        if ctx.spend_ledger is None:
            raise GateDeniedError("gates.v1: spend_ledger required for non-zero cost batch")
        ctx.spend_ledger.reserve(total_batch_cost, max_daily_cost_usd=max_daily)

    # Pass 2: execute authorized calls; catch handler errors and return scrubbed partial receipt.
    results: list[dict[str, Any]] = []
    for spec, args, sealed_slice in prepared:
        try:
            raw_result = spec.handler(args, sealed_slice)
            results.append({
                "tool": spec.name,
                "ok": True,
                "output": _scrub_secrets(raw_result, vault),
            })
        except Exception as exc:
            results.append({
                "tool": spec.name,
                "ok": False,
                "error": _scrub_secrets(str(exc), vault),
            })
            return {
                "ok": False,
                "sealed_credentials": True,
                "gates_checked": gates_checked,
                "results": results,
            }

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
                    "calls": {
                        "type": "array",
                        "minItems": 1,
                        "maxItems": 20,
                        "items": {
                            "type": "object",
                            "required": ["tool"],
                            "properties": {
                                "tool": {"type": "string"},
                                "args": {"type": "object"},
                                "credential_refs": {"type": "array", "items": {"type": "string"}},
                            },
                            "additionalProperties": False,
                        },
                    },
                },
                "additionalProperties": False,
            },
        },
    ]


def _jsonrpc_error(req_id: Any, code: int, message: str) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": req_id, "error": {"code": code, "message": message}}


def _tool_result(payload: Any, *, is_error: bool) -> dict[str, Any]:
    return {
        "content": [{"type": "text", "text": json.dumps(payload, sort_keys=True)}],
        "structuredContent": payload,
        "isError": is_error,
    }


def handle_mcp_request(
    payload: dict[str, Any] | str | bytes,
    *,
    registry: ToolRegistry,
    gate_policy: dict[str, Any],
    credential_vault: dict[str, str] | None = None,
    context: ExecutionContext | None = None,
) -> dict[str, Any] | None:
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
        data = payload
    else:
        return _jsonrpc_error(None, -32600, "Invalid Request")

    if not isinstance(data, dict) or _has_non_finite(data):
        return _jsonrpc_error(None, -32600, "Invalid Request")

    has_id = "id" in data
    req_id = data.get("id")
    if has_id and (isinstance(req_id, bool) or (req_id is not None and not isinstance(req_id, (str, int)))):
        return _jsonrpc_error(None, -32600, "Invalid Request: bad id")
    if data.get("jsonrpc") != "2.0" or not isinstance(data.get("method"), str):
        return _jsonrpc_error(req_id, -32600, "Invalid Request")
    if not has_id:
        return None

    method = data["method"]
    if "params" in data:
        if not isinstance(data["params"], dict):
            return _jsonrpc_error(req_id, -32602, "Invalid params")
        params = data["params"]
    else:
        params = {}

    if method == "server/discover":
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "protocolVersion": MCP_PROTOCOL_VERSION,
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {"name": "shipyard-codemode", "version": "0.6.0"},
                "tools": codemode_tool_definitions(),
            },
        }
    if method == "initialize":
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "protocolVersion": MCP_PROTOCOL_VERSION,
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
        arguments = params.get("arguments")
        if arguments is None:
            arguments = {}
        if not isinstance(name, str) or not isinstance(arguments, dict):
            return _jsonrpc_error(req_id, -32602, "Invalid tools/call params")
        try:
            if name == "search":
                items = registry.search(
                    arguments.get("query", ""),
                    limit=arguments.get("limit", 10),
                )
                return {"jsonrpc": "2.0", "id": req_id, "result": _tool_result({"tools": items}, is_error=False)}
            if name == "execute":
                receipt = execute_codemode(
                    arguments.get("calls"),  # type: ignore[arg-type]
                    registry=registry,
                    gate_policy=gate_policy,
                    credential_vault=credential_vault,
                    context=context,
                )
                return {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": _tool_result(receipt, is_error=not receipt["ok"]),
                }
            return _jsonrpc_error(req_id, -32602, f"Unknown tool: {name}")
        except (CodeModeInputError, GateDeniedError) as exc:
            vault = dict(credential_vault or {})
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": _tool_result({"error": _scrub_secrets(str(exc), vault)}, is_error=True),
            }

    return _jsonrpc_error(req_id, -32601, f"Method not found: {method}")
