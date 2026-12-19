"""Provider/runtime compatibility tags shared by Shipyard and Shipbroker."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

PROVIDERS = ("cloudflare", "hetzner", "aws", "gcp", "azure", "fly", "vercel", "local", "byob")
RUNTIMES = ("workers", "container", "vm", "lambda", "cloud-run", "node", "python")
TAG_RE = re.compile(r"^(provider|runtime):([a-z0-9]+(?:-[a-z0-9]+)*)$")
VALID_TAGS = frozenset({f"provider:{value}" for value in PROVIDERS} | {f"runtime:{value}" for value in RUNTIMES})


def validate_tags(tags: Any) -> list[str]:
    """Return normalized compatibility tags, rejecting malformed input."""
    if not isinstance(tags, list) or any(not isinstance(tag, str) for tag in tags):
        raise ValueError("tags must be a list of strings")
    if len(set(tags)) != len(tags):
        raise ValueError("tags must not contain duplicates")
    if any(tag not in VALID_TAGS or not TAG_RE.fullmatch(tag) for tag in tags):
        raise ValueError("tags must use the provider:<name> or runtime:<name> vocabulary")
    categories = [tag.split(":", 1)[0] for tag in tags]
    if categories.count("provider") > 1 or categories.count("runtime") > 1:
        raise ValueError("tags may contain at most one provider and one runtime tag")
    return sorted(tags)


def _declared_tags(ship: dict[str, Any]) -> list[str] | None:
    raw = ship.get("tags")
    if raw is None and isinstance(ship.get("compatibility"), dict):
        raw = ship["compatibility"].get("tags")
    if raw is None and "compatibility_tags" in ship:
        raw = ship["compatibility_tags"]
    return None if raw is None else validate_tags(raw)


def derive_tags(ship: dict[str, Any], package_dir: str | Path | None = None) -> list[str]:
    """Infer tags from common build markers; declared category tags override inference."""
    if not isinstance(ship, dict):
        raise ValueError("ship must be an object")
    declared = _declared_tags(ship)
    inferred: dict[str, str] = {}
    files = {p.name.lower() for p in Path(package_dir).iterdir()} if package_dir is not None else set()
    if {"wrangler.toml", "wrangler.json", "wrangler.jsonc"} & files:
        inferred.update({"provider": "provider:cloudflare", "runtime": "runtime:workers"})
    if {"dockerfile", "containerfile"} & files:
        inferred["runtime"] = "runtime:container"
    for section_name in ("hull", "bridge", "runtime", "berth", "deployment"):
        section = ship.get(section_name)
        if isinstance(section, dict):
            provider = section.get("provider") or section.get("berth_provider")
            runtime = section.get("runtime") or section.get("berth_runtime")
            if isinstance(provider, str) and f"provider:{provider.strip().lower()}" in VALID_TAGS:
                inferred["provider"] = f"provider:{provider.strip().lower()}"
            if isinstance(runtime, str) and f"runtime:{runtime.strip().lower()}" in VALID_TAGS:
                inferred["runtime"] = f"runtime:{runtime.strip().lower()}"
    if declared is not None:
        categories = {tag.split(":", 1)[0] for tag in declared}
        inferred = {category: tag for category, tag in inferred.items() if category not in categories}
        inferred.update({tag.split(":", 1)[0]: tag for tag in declared})
    return sorted(inferred.values())


def _descriptor_tags(descriptor: dict[str, Any]) -> tuple[str | None, str | None]:
    if not isinstance(descriptor, dict):
        raise ValueError("berth descriptor must be an object")
    tags = descriptor.get("tags")
    if tags is not None:
        validate_tags(tags)
        values = {tag.split(":", 1)[0]: tag.split(":", 1)[1] for tag in tags}
    else:
        values = {"provider": descriptor.get("provider"), "runtime": descriptor.get("runtime")}
    for category in ("provider", "runtime"):
        value = values.get(category)
        if value is not None and (not isinstance(value, str) or f"{category}:{value.strip().lower()}" not in VALID_TAGS):
            raise ValueError(f"berth {category} is not in the compatibility vocabulary")
        values[category] = value.strip().lower() if isinstance(value, str) else None
    return values["provider"], values["runtime"]


def check_compatibility(ship_tags: Any, berth: dict[str, Any]) -> dict[str, Any]:
    """Compare a Ship's tags with a berth and name the connector when needed."""
    tags = validate_tags(ship_tags)
    ship_values = {tag.split(":", 1)[0]: tag.split(":", 1)[1] for tag in tags}
    ship_provider, ship_runtime = ship_values.get("provider"), ship_values.get("runtime")
    berth_provider, berth_runtime = _descriptor_tags(berth)
    result: dict[str, Any] = {
        "provider": {"ship": ship_provider, "berth": berth_provider},
        "runtime": {"ship": ship_runtime, "berth": berth_runtime},
        "connector": None,
    }
    if ship_provider == berth_provider and ship_runtime == berth_runtime and ship_provider is not None and ship_runtime is not None:
        result["status"] = "compatible"
    elif ship_runtime is not None and berth_runtime is not None and ship_runtime != berth_runtime:
        result["status"] = "incompatible"
    elif ship_provider is not None and berth_provider is not None and ship_provider != berth_provider:
        result["status"] = "needs-connector"
        result["connector"] = f"universal:provider:{ship_provider}<->provider:{berth_provider}"
    else:
        result["status"] = "incompatible"
    return result
