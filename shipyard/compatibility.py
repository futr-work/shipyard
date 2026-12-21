"""Provider and runtime compatibility tags for Shipyard packs, formulas, and berths."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

PROVIDERS = ("cloudflare", "hetzner", "aws", "gcp", "azure", "fly", "vercel", "local", "byob")
RUNTIMES = ("workers", "container", "vm", "lambda", "cloud-run", "node", "python")
TAG_RE = re.compile(r"^(provider|runtime):([a-z0-9]+(?:-[a-z0-9]+)*)$")
VALID_TAGS = frozenset({f"provider:{value}" for value in PROVIDERS} | {f"runtime:{value}" for value in RUNTIMES})

_WRANGLER_FILES = frozenset({"wrangler.toml", "wrangler.json", "wrangler.jsonc"})
_CONTAINER_FILES = frozenset({"dockerfile", "containerfile"})


def validate_tags(tags: Any) -> list[str]:
    """Return normalized compatibility tags, rejecting malformed or duplicate input."""
    if not isinstance(tags, list) or any(not isinstance(tag, str) for tag in tags):
        raise ValueError("compatibility_tags must be a list of strings")
    if len(set(tags)) != len(tags):
        raise ValueError("compatibility_tags must not contain duplicates")
    if any(tag not in VALID_TAGS or not TAG_RE.fullmatch(tag) for tag in tags):
        raise ValueError("compatibility_tags must use the provider:<name> or runtime:<name> vocabulary")
    categories = [tag.split(":", 1)[0] for tag in tags]
    if categories.count("provider") > 1 or categories.count("runtime") > 1:
        raise ValueError("compatibility_tags may contain at most one provider and one runtime tag")
    return sorted(tags)


def _declared_tags(ship: dict[str, Any], explicit_tags: Any = None) -> list[str] | None:
    if explicit_tags is not None:
        return validate_tags(explicit_tags)
    raw = ship.get("compatibility_tags")
    if raw is None:
        return None
    return validate_tags(raw)


def derive_tags(
    ship: dict[str, Any],
    package_dir: str | Path | None = None,
    explicit_tags: list[str] | None = None,
) -> list[str]:
    """Infer compatibility tags from build markers; explicit category tags override inference.

    Note: `ship.v1` is owned by `futr-work/shipbroker` (currently `additionalProperties: false`).
    `derive_tags` never requires undeclared `ship.v1` fields; authors/operators can supply
    `explicit_tags`, and forward-compatible `ship["compatibility_tags"]` is honored only when
    present and non-null.
    """
    if not isinstance(ship, dict):
        raise ValueError("ship must be an object")
    declared = _declared_tags(ship, explicit_tags)
    declared_categories = {tag.split(":", 1)[0] for tag in declared} if declared is not None else set()

    inferred: dict[str, str] = {}
    if package_dir is not None:
        root = Path(package_dir)
        if not root.exists() or not root.is_dir():
            raise ValueError(f"package_dir must be an existing directory: {root}")
        files = {p.name.lower() for p in root.iterdir()}
        has_wrangler = bool(_WRANGLER_FILES & files)
        has_container = bool(_CONTAINER_FILES & files)
        if has_wrangler and has_container:
            if "provider" not in declared_categories or "runtime" not in declared_categories:
                raise ValueError(
                    "ambiguous build markers: both wrangler config and Dockerfile/Containerfile present; "
                    "pass explicit compatibility_tags to disambiguate"
                )
        elif has_wrangler:
            inferred["provider"] = "provider:cloudflare"
            inferred["runtime"] = "runtime:workers"
        elif has_container:
            inferred["runtime"] = "runtime:container"

    if declared is not None:
        for tag in declared:
            category = tag.split(":", 1)[0]
            inferred[category] = tag

    return sorted(inferred.values())


def load_ship_tags(target_dir: str | Path, explicit_tags: list[str] | None = None) -> list[str]:
    """Resolve compatibility tags from a commissioned Harbor directory (`pack.v1.json`) or Ship package."""
    root = Path(target_dir).resolve()
    if not root.exists() or not root.is_dir():
        raise ValueError(f"target path must be an existing directory: {root}")

    if explicit_tags is not None:
        return validate_tags(explicit_tags)

    pack_path = root / "pack.v1.json"
    if pack_path.is_file():
        try:
            pack = json.loads(pack_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise ValueError(f"invalid pack.v1.json in {root}: {exc}") from exc
        if not isinstance(pack, dict):
            raise ValueError(f"pack.v1.json must be an object: {pack_path}")
        raw = pack.get("compatibility_tags")
        return [] if raw is None else validate_tags(raw)

    from .broker import load_ship_manifest

    ship, _ = load_ship_manifest(root)
    return derive_tags(ship, root)


def _descriptor_tags(descriptor: dict[str, Any]) -> tuple[str | None, str | None]:
    if not isinstance(descriptor, dict):
        raise ValueError("berth descriptor must be an object")
    tags = descriptor.get("tags")
    if tags is None:
        tags = descriptor.get("compatibility_tags")
    if tags is not None:
        normalized = validate_tags(tags)
        values: dict[str, str | None] = {"provider": None, "runtime": None}
        for tag in normalized:
            category, value = tag.split(":", 1)
            values[category] = value
        return values["provider"], values["runtime"]

    values = {"provider": descriptor.get("provider"), "runtime": descriptor.get("runtime")}
    for category in ("provider", "runtime"):
        value = values.get(category)
        if value is not None:
            if not isinstance(value, str):
                raise ValueError(f"berth {category} must be a string")
            cleaned = value.strip().lower()
            if f"{category}:{cleaned}" not in VALID_TAGS:
                raise ValueError(f"berth {category} is not in the compatibility vocabulary: {value!r}")
            values[category] = cleaned
    return values["provider"], values["runtime"]


def check_compatibility(ship_tags: Any, berth: dict[str, Any]) -> dict[str, Any]:
    """Compare a Ship's tags with a berth using a symmetric four-state truth table.

    Truth table over (runtime_state, provider_state) where each is match | mismatch | missing:
      1. runtime mismatch -> "incompatible" (regardless of provider)
      2. runtime missing  -> "unknown" (missing data never produces a hard negative)
      3. runtime match + provider match    -> "compatible"
      4. runtime match + provider mismatch -> "needs-connector" (symbolic connector ID)
      5. runtime match + provider missing  -> "unknown"
    """
    tags = validate_tags(ship_tags)
    ship_values = {tag.split(":", 1)[0]: tag.split(":", 1)[1] for tag in tags}
    ship_provider, ship_runtime = ship_values.get("provider"), ship_values.get("runtime")
    berth_provider, berth_runtime = _descriptor_tags(berth)

    result: dict[str, Any] = {
        "provider": {"ship": ship_provider, "berth": berth_provider},
        "runtime": {"ship": ship_runtime, "berth": berth_runtime},
        "connector": None,
        "reason": "",
    }

    if ship_runtime is not None and berth_runtime is not None and ship_runtime != berth_runtime:
        result["status"] = "incompatible"
        result["reason"] = f"runtime mismatch: ship={ship_runtime} != berth={berth_runtime}"
    elif ship_runtime is None or berth_runtime is None:
        missing = [side for side, val in (("ship", ship_runtime), ("berth", berth_runtime)) if val is None]
        result["status"] = "unknown"
        result["reason"] = f"missing runtime tag on {', '.join(missing)}"
    elif ship_provider is None or berth_provider is None:
        missing = [side for side, val in (("ship", ship_provider), ("berth", berth_provider)) if val is None]
        result["status"] = "unknown"
        result["reason"] = f"runtime matches ({ship_runtime}), but missing provider tag on {', '.join(missing)}"
    elif ship_provider == berth_provider:
        result["status"] = "compatible"
        result["reason"] = f"provider ({ship_provider}) and runtime ({ship_runtime}) match"
    else:
        result["status"] = "needs-connector"
        result["connector"] = f"universal:provider:{ship_provider}<->provider:{berth_provider}"
        result["reason"] = f"runtime matches ({ship_runtime}); provider bridge required ({ship_provider} <-> {berth_provider})"
    return result
