"""Provider/runtime compatibility tags for Ships and Berths."""

from __future__ import annotations

from pathlib import Path
from typing import Any

PROVIDERS = ("cloudflare", "hetzner", "aws", "gcp", "azure", "fly", "vercel", "local", "byob")
RUNTIMES = ("workers", "container", "vm", "lambda", "cloud-run", "node", "python")
TAG_PREFIXES = ("provider", "runtime")


def _tag(prefix: str, value: str) -> str:
    value = value.strip().lower()
    allowed = PROVIDERS if prefix == "provider" else RUNTIMES
    if value not in allowed:
        raise ValueError(f"unknown {prefix} compatibility value: {value!r}")
    return f"{prefix}:{value}"


def validate_tags(tags: Any) -> list[str]:
    """Return canonical, unique tags; reject malformed or ambiguous input."""
    if not isinstance(tags, list) or any(not isinstance(item, str) or not item.strip() for item in tags):
        raise ValueError("compatibility tags must be a list of non-empty strings")
    result: list[str] = []
    for raw in tags:
        parts = raw.strip().lower().split(":")
        if len(parts) != 2 or parts[0] not in TAG_PREFIXES:
            raise ValueError(f"invalid compatibility tag: {raw!r}")
        canonical = _tag(parts[0], parts[1])
        if canonical not in result:
            result.append(canonical)
    return result


def _explicit_tags(ship: dict[str, Any]) -> Any:
    if "compatibility_tags" in ship:
        return ship["compatibility_tags"]
    compatibility = ship.get("compatibility")
    if isinstance(compatibility, dict) and "tags" in compatibility:
        return compatibility["tags"]
    return None


def _contains_value(value: Any, wanted: str) -> bool:
    if isinstance(value, dict):
        return any(_contains_value(v, wanted) for v in value.values())
    if isinstance(value, list):
        return any(_contains_value(v, wanted) for v in value)
    return isinstance(value, str) and value.strip().lower() == wanted


def derive_tags(ship: dict[str, Any], package_dir: str | Path | None = None) -> list[str]:
    """Infer tags from a package, unless the author explicitly supplied tags."""
    explicit = _explicit_tags(ship)
    if explicit is not None:
        return validate_tags(explicit)

    root = Path(package_dir) if package_dir is not None else None
    tags: list[str] = []
    if root is not None and (root / "wrangler.toml").is_file():
        tags.extend(("provider:cloudflare", "runtime:workers"))
    if root is not None and (root / "Dockerfile").is_file():
        tags.append("runtime:container")

    # Shipbroker packages may describe a berth target at any nesting level.
    if _contains_value(ship, "hetzner"):
        tags.append("provider:hetzner")
    return validate_tags(tags)


def _dimension(tags: list[str], prefix: str) -> set[str]:
    return {tag.split(":", 1)[1] for tag in tags if tag.startswith(prefix + ":")}


def check_compatibility(tags: Any, berth: Any) -> dict[str, Any]:
    """Compare Ship tags with a berth descriptor and fail closed on ambiguity."""
    ship_tags = validate_tags(tags)
    if not isinstance(berth, dict):
        raise ValueError("berth descriptor must be an object")
    provider = berth.get("provider")
    runtime = berth.get("runtime")
    if not isinstance(provider, str) or not isinstance(runtime, str):
        raise ValueError("berth descriptor requires string provider and runtime")
    provider = provider.strip().lower()
    runtime = runtime.strip().lower()
    berth_tags = [_tag("provider", provider), _tag("runtime", runtime)]
    ship_providers = _dimension(ship_tags, "provider")
    ship_runtimes = _dimension(ship_tags, "runtime")
    if not ship_providers or not ship_runtimes:
        return {"status": "compatible", "connector": None, "ship_tags": ship_tags, "berth_tags": berth_tags}
    if provider in ship_providers and runtime in ship_runtimes:
        status, connector = "compatible", None
    elif provider in ship_providers and runtime not in ship_runtimes:
        status, connector = "incompatible", None
    elif runtime in ship_runtimes and provider not in ship_providers:
        status, connector = "needs-connector", f"universal:provider:{next(iter(ship_providers))}-to-{provider}"
    else:
        status, connector = "incompatible", None
    return {"status": status, "connector": connector, "ship_tags": ship_tags, "berth_tags": berth_tags}
