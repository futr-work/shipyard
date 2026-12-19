"""Voyage execution: the ship's real job step on a berth, with a model gateway.

A ship may declare `voyage.entrypoint` in its local ship.yaml. After sea trials
pass, the berth runs that argv in the lane with `{run_id, inputs}` JSON on stdin
and reads `{"outputs": {...}}` JSON from stdout.

The voyage never receives provider keys. It reaches models only through a
per-run loopback gateway (`SY_MODEL_GATEWAY_URL` + `SY_MODEL_GATEWAY_TOKEN`):

    POST /v1/complete  {"role", "system", "prompt", "max_tokens"}
    -> 200 {"text", "usage": {"input_tokens", "output_tokens"}}

The gateway maps the engine_room role to the commissioned engine binding,
resolves the provider key from berth-local secrets/env only, enforces the
hull token budget, offers text completion only (no tools, no billing surface),
and records every call so receipts report only models actually used.

If the ship declares `voyage.fetch`, the same gateway also serves read-only,
allowlisted web fetches (see shipyard.fetch):

    POST /v1/fetch  {"url", "focus"?}   (focus steers passage selection on long pages)
    -> 200 {"status", "final_url", "content_type", "title", "text", "bytes", "truncated", "fetched_at"}

Without `voyage.fetch` the route is refused (default deny). A hull that declares
`containment: airgapped` may not declare fetch.
"""

from __future__ import annotations

import ipaddress
import json
import re
import secrets
import threading
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Mapping

from .fetch import MAX_FOCUS_CHARS, Fetcher, validate_fetch

ANTHROPIC_VERSION = "2023-06-01"
MAX_CALL_TOKENS = 8192
MAX_REQUEST_BYTES = 256 * 1024
PROVIDER_TIMEOUT = 120.0
DEFAULT_BASE_URLS = {
    "anthropic": "https://api.anthropic.com",
    "gemini": "https://generativelanguage.googleapis.com/v1beta/openai",
    "openai": "https://api.openai.com/v1",
    "openrouter": "https://openrouter.ai/api/v1",
}
_ARG_RE = re.compile(r"[ -~]{1,256}")
_OUTPUT_NAME_RE = re.compile(r"[a-z][a-z0-9_]{0,63}")


class VoyageError(RuntimeError):
    """Raised when a voyage is malformed, refused, or fails."""


def validate_voyage(value: Any, manifest: Mapping[str, Any]) -> dict[str, Any]:
    """Validate a local `voyage` block (mirror of shipbroker conformance)."""
    if not isinstance(value, dict) or "entrypoint" not in value or not set(value) <= {"entrypoint", "timeout_seconds", "fetch"}:
        raise VoyageError("voyage allows only entrypoint, timeout_seconds and fetch")
    argv = value["entrypoint"]
    if not isinstance(argv, list) or not 1 <= len(argv) <= 32 or any(
        not isinstance(a, str) or not _ARG_RE.fullmatch(a) for a in argv
    ):
        raise VoyageError("voyage.entrypoint must be a bounded printable argv")
    if any(a.startswith("/") or ".." in a.split("/") for a in argv[1:]):
        raise VoyageError("voyage.entrypoint arguments must stay inside the package")
    if "offline_workload" in manifest:
        raise VoyageError("voyage and offline_workload are mutually exclusive")
    hull = manifest.get("hull") if isinstance(manifest.get("hull"), dict) else {}
    fetch = None
    if "fetch" in value:
        try:
            fetch = validate_fetch(value["fetch"])
        except ValueError as exc:
            raise VoyageError(str(exc)) from exc
        if hull.get("containment") == "airgapped":
            raise VoyageError("voyage.fetch is egress: an airgapped hull cannot declare it")
        rudder = manifest.get("rudder") if isinstance(manifest.get("rudder"), dict) else {}
        if rudder.get("money_airgap") is not True:
            raise VoyageError("voyage.fetch ingests untrusted web content: rudder.money_airgap must be true")
    limits = hull.get("limits") if isinstance(hull.get("limits"), dict) else {}
    max_run = limits.get("max_run_seconds")
    max_run = max_run if isinstance(max_run, int) and not isinstance(max_run, bool) and max_run > 0 else 300
    timeout = value.get("timeout_seconds", max_run)
    if isinstance(timeout, bool) or not isinstance(timeout, int) or not 1 <= timeout <= max_run:
        raise VoyageError("voyage.timeout_seconds must be an integer between 1 and hull.limits.max_run_seconds")
    budget = limits.get("max_tokens_per_run")
    budget = budget if isinstance(budget, int) and not isinstance(budget, bool) and budget > 0 else 100_000
    cargo = manifest.get("cargo") if isinstance(manifest.get("cargo"), dict) else {}
    outputs = [str(o.get("name")) for o in cargo.get("outputs", []) if isinstance(o, dict) and o.get("name")]
    if not outputs:
        raise VoyageError("voyage requires cargo.outputs")
    roles = manifest.get("engine_room", {}).get("roles") if isinstance(manifest.get("engine_room"), dict) else None
    if not isinstance(roles, dict) or not roles:
        raise VoyageError("voyage requires engine_room.roles")
    return {
        "entrypoint": list(argv),
        "timeout_seconds": timeout,
        "token_budget": budget,
        "outputs": outputs,
        "roles": sorted(roles),
        "fetch": fetch,
    }


def parse_voyage_outputs(stdout: str, declared: list[str]) -> dict[str, str]:
    """Parse `{"outputs": {...}}`; every declared cargo output must be a non-empty string, nothing else."""
    try:
        data = json.loads(stdout)
    except ValueError as exc:
        raise VoyageError("voyage stdout is not JSON") from exc
    outputs = data.get("outputs") if isinstance(data, dict) else None
    if not isinstance(outputs, dict):
        raise VoyageError("voyage stdout must be {\"outputs\": {...}}")
    unknown = sorted(set(outputs) - set(declared))
    if unknown:
        raise VoyageError(f"voyage produced undeclared outputs: {', '.join(unknown)}")
    result: dict[str, str] = {}
    for name in declared:
        value = outputs.get(name)
        if not isinstance(value, str) or not value.strip() or not _OUTPUT_NAME_RE.fullmatch(name):
            raise VoyageError(f"voyage did not produce cargo output: {name}")
        result[name] = value
    return result


def _env_prefix(provider: str) -> str:
    return re.sub(r"[^A-Za-z0-9]", "_", provider).upper()


def _is_loopback(host: str) -> bool:
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


@dataclass
class ProviderRoute:
    provider: str
    kind: str  # "anthropic" | "openai_compatible"
    base_url: str
    api_key: str
    model: str


def resolve_route(binding: Mapping[str, Any], local: Mapping[str, str]) -> ProviderRoute:
    """Resolve a commissioned binding to an endpoint + key from berth-local values only."""
    provider = str(binding.get("provider", "")).strip().lower()
    model = str(binding.get("model", "")).strip()
    if not provider or not model:
        raise VoyageError("engine binding needs provider and model")
    prefix = _env_prefix(provider)
    api_key = local.get(f"{prefix}_API_KEY", "")
    if not api_key:
        raise VoyageError(f"missing berth-local {prefix}_API_KEY for provider {provider}")
    base_url = (local.get(f"{prefix}_BASE_URL") or DEFAULT_BASE_URLS.get(provider, "")).rstrip("/")
    if not base_url:
        raise VoyageError(f"missing berth-local {prefix}_BASE_URL for provider {provider}")
    parsed = urllib.parse.urlparse(base_url)
    if parsed.scheme != "https" and not (parsed.scheme == "http" and _is_loopback(parsed.hostname or "")):
        raise VoyageError(f"{prefix}_BASE_URL must be https (plain http only to loopback)")
    kind = "anthropic" if provider == "anthropic" else "openai_compatible"
    return ProviderRoute(provider=provider, kind=kind, base_url=base_url, api_key=api_key, model=model)


def _post_json(url: str, body: dict[str, Any], headers: dict[str, str]) -> dict[str, Any]:
    req = urllib.request.Request(
        url,
        data=json.dumps(body).encode("utf-8"),
        method="POST",
        headers={"Content-Type": "application/json", "User-Agent": "Shipyard-Berth/0.5", **headers},
    )
    try:
        with urllib.request.urlopen(req, timeout=PROVIDER_TIMEOUT) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")[:300]
        exc.close()
        raise VoyageError(f"provider HTTP {exc.code}: {detail}") from exc
    except (urllib.error.URLError, OSError, ValueError) as exc:
        raise VoyageError(f"provider unreachable: {exc}") from exc
    if not isinstance(data, dict):
        raise VoyageError("provider returned a non-object response")
    return data


def _anthropic_headers(key: str) -> dict[str, str]:
    return {"x-api-key": key, "anthropic-version": ANTHROPIC_VERSION}


def _new_gateway_token() -> str:
    return secrets.token_urlsafe(32)


def _count(value: Any) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else 0


def call_provider(route: ProviderRoute, system: str, prompt: str, max_tokens: int) -> tuple[str, int, int]:
    """One text completion. Returns (text, input_tokens, output_tokens)."""
    if route.kind == "anthropic":
        data = _post_json(
            f"{route.base_url}/v1/messages",
            {
                "model": route.model,
                "max_tokens": max_tokens,
                "system": system,
                "messages": [{"role": "user", "content": prompt}],
            },
            _anthropic_headers(route.api_key),
        )
        blocks = data.get("content") if isinstance(data.get("content"), list) else []
        text = "".join(b.get("text", "") for b in blocks if isinstance(b, dict) and b.get("type") == "text")
        usage = data.get("usage") if isinstance(data.get("usage"), dict) else {}
        return text, _count(usage.get("input_tokens")), _count(usage.get("output_tokens"))
    limit_key = "max_completion_tokens" if route.provider == "openai" else "max_tokens"
    data = _post_json(
        f"{route.base_url}/chat/completions",
        {
            "model": route.model,
            limit_key: max_tokens,
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": prompt}],
        },
        {"Authorization": f"Bearer {route.api_key}"},
    )
    choices = data.get("choices") if isinstance(data.get("choices"), list) else []
    message = choices[0].get("message") if choices and isinstance(choices[0], dict) else None
    text = message.get("content") if isinstance(message, dict) else None
    usage = data.get("usage") if isinstance(data.get("usage"), dict) else {}
    return (
        text if isinstance(text, str) else "",
        _count(usage.get("prompt_tokens")),
        _count(usage.get("completion_tokens")),
    )


@dataclass
class ModelGateway:
    """Per-run loopback gateway: role -> commissioned binding -> provider, with a token budget."""

    roles: list[str]
    bindings: Mapping[str, Any]
    local_values: Mapping[str, str]
    token_budget: int
    fetch_policy: Mapping[str, Any] | None = None
    usage: dict[str, dict[str, int]] = field(default_factory=dict)
    errors: list[str] = field(default_factory=list)

    def __post_init__(self) -> None:
        self.token: str = _new_gateway_token()
        # Frozen at construction from the local commissioned manifest; voyage requests cannot change it.
        self.fetcher: Fetcher | None = Fetcher(dict(self.fetch_policy)) if self.fetch_policy else None
        self._lock = threading.Lock()
        self._spent = 0
        self._server: ThreadingHTTPServer | None = None

    @property
    def url(self) -> str:
        assert self._server is not None
        return f"http://127.0.0.1:{self._server.server_port}"

    def secret_values(self) -> list[str]:
        """Provider keys this gateway may hold, for output redaction."""
        return [v for k, v in self.local_values.items() if k.endswith("_API_KEY") and v] + [self.token]

    def complete(self, request: Any) -> tuple[int, dict[str, Any]]:
        if not isinstance(request, dict):
            return 400, {"error": "request must be an object"}
        role, system, prompt = request.get("role"), request.get("system", ""), request.get("prompt")
        if role not in self.roles:
            return 403, {"error": f"unknown engine_room role: {role!r}"}
        if not isinstance(system, str) or not isinstance(prompt, str) or not prompt:
            return 400, {"error": "system and prompt must be strings"}
        binding = self.bindings.get(role)
        if not isinstance(binding, dict):
            return 403, {"error": f"role {role} has no commissioned engine binding"}
        requested = request.get("max_tokens", 1024)
        if isinstance(requested, bool) or not isinstance(requested, int) or requested < 1:
            return 400, {"error": "max_tokens must be a positive integer"}
        with self._lock:
            remaining = self.token_budget - self._spent
            if remaining <= 0:
                return 429, {"error": "hull.limits.max_tokens_per_run exhausted"}
            max_tokens = min(requested, MAX_CALL_TOKENS, remaining)
        try:
            route = resolve_route(binding, self.local_values)
            text, tokens_in, tokens_out = call_provider(route, system, prompt, max_tokens)
        except VoyageError as exc:
            message = str(exc)
            with self._lock:
                self.errors.append(f"{role}: {message}")
            return 502, {"error": message}
        with self._lock:
            self._spent += tokens_in + tokens_out
            entry = self.usage.setdefault(role, {"calls": 0, "input_tokens": 0, "output_tokens": 0})
            entry["calls"] += 1
            entry["input_tokens"] += tokens_in
            entry["output_tokens"] += tokens_out
        if not text.strip():
            return 502, {"error": f"{role} model returned no text"}
        return 200, {"text": text, "usage": {"input_tokens": tokens_in, "output_tokens": tokens_out}}

    def fetch(self, request: Any) -> tuple[int, dict[str, Any]]:
        if self.fetcher is None:
            return 403, {"error": "this ship declares no voyage.fetch; egress is denied"}
        if not isinstance(request, dict) or "url" not in request or not set(request) <= {"url", "focus"}:
            return 400, {"error": "fetch request must be {\"url\"} with an optional \"focus\""}
        focus = request.get("focus", "")
        if not isinstance(focus, str) or len(focus) > MAX_FOCUS_CHARS:
            return 400, {"error": f"focus must be a string of at most {MAX_FOCUS_CHARS} chars"}
        return self.fetcher.fetch(request["url"], focus)

    def fetches(self) -> list[dict[str, Any]]:
        """Every fetch attempt (url, status, bytes, error), for the receipt."""
        return [dict(r) for r in self.fetcher.records] if self.fetcher is not None else []

    def models_used(self) -> dict[str, dict[str, Any]]:
        """Only roles that actually reached a model, with honest token counts."""
        used: dict[str, dict[str, Any]] = {}
        for role, counts in sorted(self.usage.items()):
            binding = self.bindings.get(role) if isinstance(self.bindings.get(role), dict) else {}
            used[role] = {
                **{k: str(binding[k]) for k in ("tier", "provider", "model", "family") if k in binding},
                **counts,
            }
        return used

    def __enter__(self) -> "ModelGateway":
        gateway = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: Any) -> None:
                return

            def do_POST(self) -> None:  # noqa: N802
                code, payload = 404, {"error": "not found"}
                length = int(self.headers.get("Content-Length") or 0)
                if self.headers.get("Authorization") != f"Bearer {gateway.token}":
                    code, payload = 401, {"error": "invalid gateway token"}
                elif self.path not in ("/v1/complete", "/v1/fetch"):
                    pass
                elif not 0 < length <= MAX_REQUEST_BYTES:
                    code, payload = 413, {"error": "request too large"}
                else:
                    try:
                        body = json.loads(self.rfile.read(length).decode("utf-8"))
                    except ValueError:
                        body = None
                    handler = gateway.complete if self.path == "/v1/complete" else gateway.fetch
                    code, payload = handler(body)
                raw = json.dumps(payload).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self._server.serve_forever, daemon=True).start()
        return self

    def __exit__(self, *exc: Any) -> None:
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()
