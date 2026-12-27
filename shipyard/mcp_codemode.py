"""Stateless MCP v2 (2026-07-28) + 2-tool Code Mode surface over gates.v1."""

from __future__ import annotations

import copy
import hashlib
import inspect
import json
import math
import re
import threading
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Callable, Protocol

from .gates import finite_non_negative

MCP_PROTOCOL_VERSION = "2026-07-28"
MCP_VERSION_META_KEY = "io.modelcontextprotocol/protocolVersion"
DEFAULT_MAX_SURFACE_TOKENS = 1000
MAX_JSON_DEPTH = 64
MIN_SECRET_LENGTH = 16
VALID_HUMAN_GATES = ("spend", "deploy", "external_send")
SUPPORTED_SCHEMA_KEYWORDS = frozenset({
    "type",
    "description",
    "const",
    "enum",
    "minLength",
    "maxLength",
    "pattern",
    "minimum",
    "maximum",
    "minItems",
    "maxItems",
    "items",
    "required",
    "properties",
    "additionalProperties",
})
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


class SpendLedgerProtocol(Protocol):
    """Interface for durable atomic daily spend reservation."""

    def reserve(self, day: str, amount_usd: float, *, max_daily_cost_usd: float) -> float: ...


@dataclass(frozen=True)
class ApprovalRequest:
    """Immutable approval request bound to request_id, batch_digest, call_index, principal, and args."""

    request_id: str
    principal: str
    expires_at: str | None
    gate: str
    tool_name: str
    args: dict[str, Any]
    args_sha256: str
    call_index: int
    batch_digest: str
    cost_usd: float
    credential_refs: tuple[str, ...]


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
class InMemorySpendLedger:
    """Test/local in-memory daily spend ledger keyed by UTC YYYY-MM-DD (not for multi-worker prod)."""

    _spent_by_day: dict[str, float] = field(default_factory=dict)
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    def reserve(self, day: str, amount_usd: float, *, max_daily_cost_usd: float) -> float:
        if not finite_non_negative(amount_usd) or not finite_non_negative(max_daily_cost_usd):
            raise GateDeniedError("gates.v1: spend amounts must be finite and non-negative")
        with self._lock:
            current = self._spent_by_day.get(day, 0.0)
            projected = current + amount_usd
            if projected > max_daily_cost_usd:
                raise GateDeniedError(
                    f"gates.v1: projected daily spend {projected} exceeds max_daily_cost_usd {max_daily_cost_usd}"
                )
            self._spent_by_day[day] = projected
            return projected


@dataclass(frozen=True)
class ExecutionContext:
    """Trusted server-side execution context (never supplied by the MCP client)."""

    untrusted_input: bool = True
    principal: str = "anonymous"
    expires_at: str | None = None
    approval_verifier: Callable[[ApprovalRequest], bool] | None = None
    spend_ledger: SpendLedgerProtocol | None = None
    utc_day: str | None = None


def _validate_supported_schema(schema: Any, where: str = "parameters", depth: int = 0) -> None:
    if depth > MAX_JSON_DEPTH:
        raise CodeModeInputError(f"{where}: schema nesting depth exceeds maximum")
    if not isinstance(schema, dict):
        raise CodeModeInputError(f"{where}: schema must be an object")
    unsupported = [k for k in schema if k not in SUPPORTED_SCHEMA_KEYWORDS]
    if unsupported:
        raise CodeModeInputError(f"{where}: unsupported schema keywords: {', '.join(sorted(unsupported))}")
    if "additionalProperties" in schema and not isinstance(schema["additionalProperties"], bool):
        raise CodeModeInputError(f"{where}: schema-valued additionalProperties is not supported")
    for int_kw in ("minLength", "maxLength", "minItems", "maxItems"):
        if int_kw in schema and (isinstance(schema[int_kw], bool) or not isinstance(schema[int_kw], int) or schema[int_kw] < 0):
            raise CodeModeInputError(f"{where}: {int_kw} must be a non-negative integer")
    for num_kw in ("minimum", "maximum"):
        if num_kw in schema and not _is_finite_number(schema[num_kw]):
            raise CodeModeInputError(f"{where}: {num_kw} must be a finite number")
    if "pattern" in schema:
        if not isinstance(schema["pattern"], str):
            raise CodeModeInputError(f"{where}: pattern must be a string")
        try:
            re.compile(schema["pattern"])
        except re.error as exc:
            raise CodeModeInputError(f"{where}: invalid regex pattern: {exc}") from exc
    if "items" in schema:
        _validate_supported_schema(schema["items"], f"{where}.items", depth + 1)
    if "properties" in schema:
        props = schema["properties"]
        if not isinstance(props, dict):
            raise CodeModeInputError(f"{where}.properties must be an object")
        for key, child in props.items():
            _validate_supported_schema(child, f"{where}.properties.{key}", depth + 1)


@dataclass
class ToolRegistry:
    """In-memory catalog of tools discoverable via search() and runnable via execute()."""

    _tools: dict[str, ToolSpec] = field(default_factory=dict)

    def register(self, spec: ToolSpec) -> None:
        if not spec.name or not spec.name.strip():
            raise CodeModeInputError("tool name must be non-empty")
        if spec.name in self._tools:
            raise CodeModeInputError(f"duplicate tool registration: {spec.name}")
        if inspect.iscoroutinefunction(spec.handler) or inspect.isgeneratorfunction(spec.handler):
            raise CodeModeInputError(f"async/generator handler is not supported for tool '{spec.name}'")
        if not isinstance(spec.allowed_credentials, tuple) or any(
            not isinstance(c, str) or not c.strip() for c in spec.allowed_credentials
        ):
            raise CodeModeInputError(f"allowed_credentials for '{spec.name}' must be a tuple of non-empty strings")
        _validate_supported_schema(spec.parameters, f"{spec.name}.parameters")
        if spec.gate is not None and spec.gate not in VALID_HUMAN_GATES:
            raise CodeModeInputError(f"unknown gate category: {spec.gate}")
        if spec.mutating and spec.gate is None:
            raise CodeModeInputError(f"mutating tool '{spec.name}' must declare a gate")
        if not finite_non_negative(spec.default_cost_usd):
            raise CodeModeInputError("default_cost_usd must be finite and non-negative")
        if spec.default_cost_usd > 0 and spec.gate is None:
            raise CodeModeInputError(f"costed tool '{spec.name}' must declare a gate")
        if spec.gate == "spend" and spec.default_cost_usd <= 0:
            raise CodeModeInputError(f"spend-gated tool '{spec.name}' must declare positive default_cost_usd")
        stored = ToolSpec(
            name=spec.name,
            description=spec.description,
            parameters=copy.deepcopy(spec.parameters),
            handler=spec.handler,
            mutating=spec.mutating,
            gate=spec.gate,
            default_cost_usd=spec.default_cost_usd,
            allowed_credentials=spec.allowed_credentials,
        )
        self._tools[spec.name] = stored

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
                    "parameters": copy.deepcopy(spec.parameters),
                    "mutating": spec.mutating,
                    "gate": spec.gate,
                })
            if len(matches) >= limit:
                break
        return matches


def _has_non_finite(value: Any, depth: int = 0) -> bool:
    if depth > MAX_JSON_DEPTH:
        raise CodeModeInputError("JSON nesting depth exceeds maximum")
    if isinstance(value, float):
        return not math.isfinite(value)
    if isinstance(value, list):
        return any(_has_non_finite(item, depth + 1) for item in value)
    if isinstance(value, dict):
        return any(_has_non_finite(v, depth + 1) for v in value.values())
    return False


def _validate_vault(vault: dict[str, str] | None) -> dict[str, str]:
    if vault is None:
        return {}
    if not isinstance(vault, dict):
        raise GateDeniedError("sealed credential vault must be an object")
    clean: dict[str, str] = {}
    for k, v in vault.items():
        if not isinstance(k, str) or not k or not isinstance(v, str) or len(v) < MIN_SECRET_LENGTH:
            raise GateDeniedError(
                f"sealed credential vault entries must be non-empty keys with >={MIN_SECRET_LENGTH} char secrets"
            )
        clean[k] = v
    return clean


def _scrub_secrets(value: Any, vault: dict[str, str], depth: int = 0) -> Any:
    if depth > MAX_JSON_DEPTH:
        raise CodeModeInputError("output nesting depth exceeds maximum")
    if inspect.isawaitable(value) or inspect.isgenerator(value):
        raise CodeModeInputError("awaitable/generator output is not supported")
    secrets = sorted(vault.values(), key=len, reverse=True)
    if isinstance(value, str):
        redacted = value
        for secret in secrets:
            if secret in redacted:
                redacted = redacted.replace(secret, "<SEALED>")
        return redacted
    if isinstance(value, list):
        return [_scrub_secrets(item, vault, depth + 1) for item in value]
    if isinstance(value, dict):
        out: dict[str, Any] = {}
        for k, v in value.items():
            if not isinstance(k, str):
                raise CodeModeInputError("dict keys in output must be strings")
            out[_scrub_secrets(k, vault, depth + 1)] = _scrub_secrets(v, vault, depth + 1)
        return out
    if isinstance(value, float):
        if not math.isfinite(value):
            raise CodeModeInputError("non-finite float in output")
        return value
    if isinstance(value, (int, bool)) or value is None:
        return value
    raise CodeModeInputError(f"non-JSON output type: {type(value).__name__}")


def _is_finite_number(val: Any) -> bool:
    if isinstance(val, bool):
        return False
    if isinstance(val, int):
        return True
    return isinstance(val, float) and math.isfinite(val)


def _validate_against_schema(value: Any, schema: dict[str, Any], where: str = "args", depth: int = 0) -> None:
    if depth > MAX_JSON_DEPTH:
        raise CodeModeInputError(f"{where}: nesting depth exceeds maximum")
    if not isinstance(schema, dict):
        raise CodeModeInputError(f"{where}: schema must be an object")

    expected = schema.get("type")
    if expected is not None:
        types = expected if isinstance(expected, list) else [expected]
        matched = False
        for kind in types:
            if kind == "object" and isinstance(value, dict):
                matched = True
            elif kind == "array" and isinstance(value, list):
                matched = True
            elif kind == "string" and isinstance(value, str):
                matched = True
            elif kind == "boolean" and isinstance(value, bool):
                matched = True
            elif kind == "integer" and isinstance(value, int) and not isinstance(value, bool):
                matched = True
            elif kind == "number" and _is_finite_number(value):
                matched = True
            elif kind == "null" and value is None:
                matched = True
        if not matched:
            raise CodeModeInputError(f"{where}: wrong type")

    if "const" in schema:
        target = schema["const"]
        if not ((type(value) is bool) == (type(target) is bool) and value == target):
            raise CodeModeInputError(f"{where}: constant mismatch")
    if "enum" in schema:
        if not any((type(value) is bool) == (type(target) is bool) and value == target for target in schema["enum"]):
            raise CodeModeInputError(f"{where}: value not in enum")

    if isinstance(value, str):
        if len(value) < schema.get("minLength", 0):
            raise CodeModeInputError(f"{where}: string too short")
        if "maxLength" in schema and len(value) > schema["maxLength"]:
            raise CodeModeInputError(f"{where}: string too long")
        if "pattern" in schema and not re.search(schema["pattern"], value):
            raise CodeModeInputError(f"{where}: pattern mismatch")

    if _is_finite_number(value):
        if "minimum" in schema and value < schema["minimum"]:
            raise CodeModeInputError(f"{where}: below minimum")
        if "maximum" in schema and value > schema["maximum"]:
            raise CodeModeInputError(f"{where}: above maximum")

    if isinstance(value, list):
        if len(value) < schema.get("minItems", 0):
            raise CodeModeInputError(f"{where}: too few items")
        if "maxItems" in schema and len(value) > schema["maxItems"]:
            raise CodeModeInputError(f"{where}: too many items")
        if "items" in schema and isinstance(schema["items"], dict):
            for idx, item in enumerate(value):
                _validate_against_schema(item, schema["items"], f"{where}[{idx}]", depth + 1)

    if isinstance(value, dict):
        for req in schema.get("required", []):
            if req not in value:
                raise CodeModeInputError(f"{where}: missing required field '{req}'")
        props = schema.get("properties", {})
        if schema.get("additionalProperties") is False:
            unknown = [k for k in value if k not in props]
            if unknown:
                raise CodeModeInputError(f"{where}: unknown fields")
        for key, child_schema in props.items():
            if key in value and isinstance(child_schema, dict):
                _validate_against_schema(value[key], child_schema, f"{where}.{key}", depth + 1)


def _required_gates(spec: ToolSpec) -> list[str]:
    gates: list[str] = []
    if spec.gate is not None:
        gates.append(spec.gate)
    if spec.default_cost_usd > 0 and "spend" not in gates:
        gates.append("spend")
    return gates


def check_gates(
    spec: ToolSpec,
    args: dict[str, Any],
    *,
    request_id: str,
    args_sha256: str,
    call_index: int,
    batch_digest: str,
    credential_refs: tuple[str, ...],
    gate_policy: dict[str, Any],
    context: ExecutionContext,
) -> list[str]:
    """Enforce gates.v1 as a non-bypassable fail-closed mutation boundary."""
    if not isinstance(gate_policy, dict) or gate_policy.get("untrusted_input_airgap") is not True:
        raise GateDeniedError("gates.v1: untrusted_input_airgap must be true")
    if context.untrusted_input is not False and (
        spec.mutating or spec.gate is not None or spec.default_cost_usd > 0 or bool(credential_refs)
    ):
        raise GateDeniedError(
            f"gates.v1: untrusted input cannot trigger mutating/gated/credentialed call (batch_digest={batch_digest})"
        )

    human_gates = gate_policy.get("human_gates")
    if not isinstance(human_gates, dict):
        raise GateDeniedError("gates.v1: human_gates missing")

    req_gates = _required_gates(spec)
    for gate_name in req_gates:
        if gate_name not in human_gates:
            raise GateDeniedError(f"gates.v1: missing human_gates.{gate_name}")
        gate_flag = human_gates[gate_name]
        if not isinstance(gate_flag, bool):
            raise GateDeniedError(f"gates.v1: human_gates.{gate_name} must be boolean")
        if gate_flag is True:
            approval_req = ApprovalRequest(
                request_id=request_id,
                principal=context.principal,
                expires_at=context.expires_at,
                gate=gate_name,
                tool_name=spec.name,
                args=copy.deepcopy(args),
                args_sha256=args_sha256,
                call_index=call_index,
                batch_digest=batch_digest,
                cost_usd=spec.default_cost_usd,
                credential_refs=credential_refs,
            )
            if context.approval_verifier is None or context.approval_verifier(approval_req) is not True:
                raise GateDeniedError(
                    f"gates.v1: human gate '{gate_name}' requires server-verified approval (batch_digest={batch_digest})"
                )
    return req_gates


def execute_codemode(
    calls: list[dict[str, Any]],
    *,
    registry: ToolRegistry,
    gate_policy: dict[str, Any],
    credential_vault: dict[str, str] | None = None,
    context: ExecutionContext | None = None,
) -> dict[str, Any]:
    """Two-pass Code Mode execution: authorize entire batch first, then execute."""
    if not isinstance(calls, list) or not calls or len(calls) > 20:
        raise CodeModeInputError("calls must be a non-empty list of at most 20 steps")
    if _has_non_finite(calls):
        raise CodeModeInputError("calls contain non-finite numeric values")

    calls_copy = copy.deepcopy(calls)
    batch_digest = hashlib.sha256(
        json.dumps(calls_copy, sort_keys=True, allow_nan=False).encode("utf-8")
    ).hexdigest()
    request_id = uuid.uuid4().hex
    ctx = context if context is not None else ExecutionContext(untrusted_input=True)
    vault = _validate_vault(credential_vault)
    day = ctx.utc_day or datetime.now(timezone.utc).date().isoformat()

    # Pass 1: validate, authorize gates, check credential allowlists, and reserve batch spend atomically.
    prepared: list[tuple[ToolSpec, dict[str, Any], dict[str, str]]] = []
    gates_checked: list[str] = []
    total_batch_cost = 0.0
    call_item_schema = codemode_tool_definitions()[1]["inputSchema"]["properties"]["calls"]["items"]

    for index, call in enumerate(calls_copy):
        if not isinstance(call, dict):
            raise CodeModeInputError(f"calls[{index}] must be an object")
        _validate_against_schema(call, call_item_schema, f"calls[{index}]")
        tool_name = call["tool"]
        args = call.get("args", {})

        spec = registry.get(tool_name)
        if spec is None:
            raise CodeModeInputError(f"unknown tool at calls[{index}]")
        _validate_against_schema(args, spec.parameters, f"calls[{index}].args")

        cred_refs = call.get("credential_refs", [])
        sealed_slice: dict[str, str] = {}
        for ref in cred_refs:
            if ref not in spec.allowed_credentials:
                raise GateDeniedError(f"calls[{index}]: tool is not permitted to access credential '{ref}'")
            if ref not in vault:
                raise GateDeniedError(f"calls[{index}]: sealed credential '{ref}' not available")
            sealed_slice[ref] = vault[ref]

        args_digest = hashlib.sha256(json.dumps(args, sort_keys=True, allow_nan=False).encode("utf-8")).hexdigest()
        checked = check_gates(
            spec,
            args,
            request_id=request_id,
            args_sha256=args_digest,
            call_index=index,
            batch_digest=batch_digest,
            credential_refs=tuple(cred_refs),
            gate_policy=gate_policy,
            context=ctx,
        )
        gates_checked.extend(checked)
        total_batch_cost += spec.default_cost_usd
        prepared.append((spec, args, sealed_slice))

    max_daily = gate_policy.get("max_daily_cost_usd") if isinstance(gate_policy, dict) else None
    if not finite_non_negative(max_daily):
        raise GateDeniedError("gates.v1: max_daily_cost_usd must be finite and non-negative")
    if total_batch_cost > 0:
        if ctx.spend_ledger is None:
            raise GateDeniedError("gates.v1: spend_ledger required for non-zero cost batch")
        reserved = ctx.spend_ledger.reserve(day, total_batch_cost, max_daily_cost_usd=max_daily)
        if inspect.isawaitable(reserved):
            if hasattr(reserved, "close"):
                reserved.close()
            raise GateDeniedError("gates.v1: async spend_ledger is not supported")
        if not finite_non_negative(reserved) or reserved < total_batch_cost or reserved > max_daily:
            raise GateDeniedError("gates.v1: spend_ledger reservation failed or out of bounds")

    # Pass 2: execute authorized calls; isolate handler execution from output serialization.
    results: list[dict[str, Any]] = []
    for idx, (spec, args, sealed_slice) in enumerate(prepared):
        try:
            raw_result = spec.handler(args, sealed_slice)
        except Exception as exc:
            try:
                err_msg = _scrub_secrets(str(exc), sealed_slice)
            except Exception:
                err_msg = "handler failed"
            results.append({
                "tool": spec.name,
                "attempted": True,
                "executed": "unknown",
                "completed": False,
                "ok": False,
                "error": err_msg,
            })
            for rem_spec, _, _ in prepared[idx + 1:]:
                results.append({
                    "tool": rem_spec.name,
                    "attempted": False,
                    "executed": False,
                    "completed": False,
                    "ok": False,
                    "error": "skipped after earlier failure",
                })
            return {
                "ok": False,
                "request_id": request_id,
                "batch_digest": batch_digest,
                "sealed_credentials": True,
                "gates_checked": gates_checked,
                "results": results,
            }
        if inspect.isawaitable(raw_result) or inspect.isgenerator(raw_result):
            if hasattr(raw_result, "close"):
                raw_result.close()
            results.append({
                "tool": spec.name,
                "attempted": True,
                "executed": "unknown",
                "completed": False,
                "ok": False,
                "error": "async/generator handler output is not supported",
            })
            for rem_spec, _, _ in prepared[idx + 1:]:
                results.append({
                    "tool": rem_spec.name,
                    "attempted": False,
                    "executed": False,
                    "completed": False,
                    "ok": False,
                    "error": "skipped after earlier failure",
                })
            return {
                "ok": False,
                "request_id": request_id,
                "batch_digest": batch_digest,
                "sealed_credentials": True,
                "gates_checked": gates_checked,
                "results": results,
            }
        try:
            scrubbed = _scrub_secrets(raw_result, sealed_slice)
            json.dumps(scrubbed, allow_nan=False)
        except Exception:
            results.append({
                "tool": spec.name,
                "attempted": True,
                "executed": True,
                "completed": True,
                "ok": False,
                "error": "executed, output unavailable or non-JSON",
            })
            for rem_spec, _, _ in prepared[idx + 1:]:
                results.append({
                    "tool": rem_spec.name,
                    "attempted": False,
                    "executed": False,
                    "completed": False,
                    "ok": False,
                    "error": "skipped after earlier failure",
                })
            return {
                "ok": False,
                "request_id": request_id,
                "batch_digest": batch_digest,
                "sealed_credentials": True,
                "gates_checked": gates_checked,
                "results": results,
            }
        results.append({
            "tool": spec.name,
            "attempted": True,
            "executed": True,
            "completed": True,
            "ok": True,
            "output": scrubbed,
        })

    return {
        "ok": True,
        "request_id": request_id,
        "batch_digest": batch_digest,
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
                                "tool": {"type": "string", "minLength": 1},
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


def _jsonrpc_error(req_id: Any, code: int, message: str, *, data: Any = None) -> dict[str, Any]:
    err: dict[str, Any] = {"code": code, "message": message}
    if data is not None:
        err["data"] = data
    return {"jsonrpc": "2.0", "id": req_id, "error": err}


def _tool_result(payload: Any, *, is_error: bool) -> dict[str, Any]:
    return {
        "content": [{"type": "text", "text": json.dumps(payload, sort_keys=True, allow_nan=False)}],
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
    """In-process Stateless HTTP MCP (2026-07-28) JSON-RPC 2.0 handler.

    HTTP transport adapters must enforce request body size limits, authentication,
    and MCP-Protocol-Version header consistency before forwarding to this handler.
    """
    req_id: Any = None
    try:
        validated_vault = _validate_vault(credential_vault)
    except GateDeniedError:
        return _jsonrpc_error(None, -32603, "Internal server configuration error")

    try:
        if isinstance(payload, (str, bytes)):
            try:
                text = payload.decode("utf-8") if isinstance(payload, bytes) else payload
                data = json.loads(
                    text,
                    parse_constant=lambda c: (_ for _ in ()).throw(CodeModeInputError(f"non-finite JSON: {c}")),
                )
            except Exception:
                return _jsonrpc_error(None, -32700, "Parse error")
        elif isinstance(payload, dict):
            data = payload
        else:
            return _jsonrpc_error(None, -32600, "Invalid Request")

        if not isinstance(data, dict) or _has_non_finite(data):
            return _jsonrpc_error(None, -32600, "Invalid Request")

        has_id = "id" in data
        req_id = data.get("id")
        if has_id and (isinstance(req_id, bool) or not isinstance(req_id, (str, int))):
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
                    "supportedVersions": [MCP_PROTOCOL_VERSION],
                    "protocolVersion": MCP_PROTOCOL_VERSION,
                    "capabilities": {"tools": {"listChanged": False}},
                    "serverInfo": {"name": "shipyard-codemode", "version": "0.6.0"},
                    "tools": codemode_tool_definitions(),
                },
            }

        meta = params.get("_meta")
        if not isinstance(meta, dict) or meta.get(MCP_VERSION_META_KEY) != MCP_PROTOCOL_VERSION:
            return _jsonrpc_error(
                req_id,
                -32602,
                f"Missing or unsupported {MCP_VERSION_META_KEY}",
                data={"supportedVersions": [MCP_PROTOCOL_VERSION]},
            )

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
            tool_defs = {t["name"]: t["inputSchema"] for t in codemode_tool_definitions()}
            if name not in tool_defs:
                return _jsonrpc_error(req_id, -32602, f"Unknown tool: {name}")
            try:
                _validate_against_schema(arguments, tool_defs[name], f"{name}.arguments")
                if name == "search":
                    items = registry.search(
                        arguments.get("query", ""),
                        limit=arguments.get("limit", 10),
                    )
                    return {"jsonrpc": "2.0", "id": req_id, "result": _tool_result({"tools": items}, is_error=False)}
                receipt = execute_codemode(
                    arguments["calls"],
                    registry=registry,
                    gate_policy=gate_policy,
                    credential_vault=validated_vault,
                    context=context,
                )
                return {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": _tool_result(receipt, is_error=not receipt["ok"]),
                }
            except (CodeModeInputError, GateDeniedError) as exc:
                return {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": _tool_result({"error": str(exc)}, is_error=True),
                }

        return _jsonrpc_error(req_id, -32601, f"Method not found: {method}")
    except CodeModeInputError:
        return _jsonrpc_error(req_id, -32600, "Invalid Request")
    except Exception:
        return _jsonrpc_error(req_id, -32603, "Internal error")
