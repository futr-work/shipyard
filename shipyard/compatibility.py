"""Provider and runtime compatibility tags for Shipyard packs, formulas, and berths."""

from __future__ import annotations

import json
import math
import os
import re
import stat
from pathlib import Path
from typing import Any

PROVIDERS = ("cloudflare", "hetzner", "aws", "gcp", "azure", "fly", "vercel", "local", "byob")
RUNTIMES = ("workers", "container", "vm", "lambda", "cloud-run", "node", "python")
RUNTIME_PROVIDERS: dict[str, frozenset[str]] = {
    "workers": frozenset({"cloudflare"}),
    "lambda": frozenset({"aws"}),
    "cloud-run": frozenset({"gcp"}),
}
_BERTH_KEYS = frozenset({"provider", "runtime", "tags", "compatibility_tags"})
TAG_RE = re.compile(r"^(provider|runtime):([a-z0-9]+(?:-[a-z0-9]+)*)$")
VALID_TAGS = frozenset({f"provider:{value}" for value in PROVIDERS} | {f"runtime:{value}" for value in RUNTIMES})


def _check_provider_runtime_pair(provider: str | None, runtime: str | None) -> None:
    if provider is not None and runtime is not None and runtime in RUNTIME_PROVIDERS:
        allowed = RUNTIME_PROVIDERS[runtime]
        if provider not in allowed:
            raise ValueError(
                f"incompatible provider/runtime combination: runtime:{runtime} requires provider in {sorted(allowed)}, got provider:{provider}"
            )

_WRANGLER_FILES = frozenset({"wrangler.toml", "wrangler.json", "wrangler.jsonc"})
_CONTAINER_FILES = frozenset({"dockerfile", "containerfile"})
_SHIP_MANIFEST_FILES = ("ship.yaml", "ship.yml", "ship.json")
SIDECAR_TAGS_FILE = ".shipyard-tags.json"
MAX_JSON_BYTES = 1024 * 1024


def _reject_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    obj: dict[str, Any] = {}
    for key, val in pairs:
        if key in obj:
            raise ValueError(f"duplicate JSON key: {key!r}")
        obj[key] = val
    return obj


def _reject_nonfinite(constant: str) -> Any:
    raise ValueError(f"non-finite JSON constant not allowed: {constant}")


def _parse_finite_float(raw: str) -> float:
    val = float(raw)
    if not math.isfinite(val):
        raise ValueError(f"non-finite JSON number not allowed: {raw}")
    return val


def read_bounded_regular_file(path: Path, label: str, max_bytes: int = MAX_JSON_BYTES) -> str:
    """Read a regular non-symlink file with a hard byte bound (non-blocking against FIFOs)."""
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        fd = os.open(str(path), flags)
    except OSError as exc:
        raise ValueError(f"unable to open {label} {path}: {exc}") from exc
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise ValueError(f"{label} must be a regular file: {path}")
        with os.fdopen(fd, "rb") as handle:
            fd = -1
            data = handle.read(max_bytes + 1)
    finally:
        if fd >= 0:
            os.close(fd)
    if len(data) > max_bytes:
        raise ValueError(f"{label} exceeds maximum size ({max_bytes} bytes): {path}")
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ValueError(f"{label} is not valid UTF-8: {exc}") from exc


def strict_json_loads(raw: str, label: str = "JSON") -> Any:
    """Parse JSON strictly, rejecting duplicate object keys, non-finite numbers, and excessive nesting."""
    try:
        return json.loads(
            raw,
            object_pairs_hook=_reject_duplicate_keys,
            parse_constant=_reject_nonfinite,
            parse_float=_parse_finite_float,
        )
    except (json.JSONDecodeError, ValueError, RecursionError) as exc:
        raise ValueError(f"invalid {label}: {exc}") from exc


def _is_coupled_pair(tags: list[str]) -> bool:
    by_cat = {tag.split(":", 1)[0]: tag.split(":", 1)[1] for tag in tags}
    return "provider" in by_cat and by_cat.get("runtime") in RUNTIME_PROVIDERS


def _load_sidecar_tags(root: Path) -> list[str] | None:
    sidecar = root / SIDECAR_TAGS_FILE
    if sidecar.is_symlink():
        raise ValueError(f"refusing symlinked {SIDECAR_TAGS_FILE} in {root}")
    if not sidecar.exists():
        return None
    text = read_bounded_regular_file(sidecar, f"{SIDECAR_TAGS_FILE} in {root}")
    raw = strict_json_loads(text, f"{SIDECAR_TAGS_FILE} in {root}")
    if isinstance(raw, dict):
        if set(raw) != {"compatibility_tags"}:
            raise ValueError(f"{SIDECAR_TAGS_FILE} object must contain only 'compatibility_tags'")
        raw = raw["compatibility_tags"]
    return validate_tags(raw)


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
    by_cat = {tag.split(":", 1)[0]: tag.split(":", 1)[1] for tag in tags}
    _check_provider_runtime_pair(by_cat.get("provider"), by_cat.get("runtime"))
    return sorted(tags)


def _merge_tags_with_metadata(
    base_tags: list[str],
    declared: list[str] | None,
    *,
    base_source: str = "inferred",
    coupled_bundle: bool = False,
) -> tuple[list[str], dict[str, str], list[str]]:
    base_map = {tag.split(":", 1)[0]: tag for tag in validate_tags(base_tags)}
    if declared is None:
        sources = {cat: base_source for cat in sorted(base_map)}
        return sorted(base_map.values()), sources, []

    declared_map = {tag.split(":", 1)[0]: tag for tag in validate_tags(declared)}
    warnings: list[str] = []

    if coupled_bundle and base_map:
        # Inferred bundle (e.g. wrangler.* -> provider:cloudflare + runtime:workers):
        # keep companion inferred tags ONLY when explicit tags confirm the bundle without
        # changing any inferred category; overriding any category drops the whole bundle.
        overrides_bundle = any(
            cat in base_map and declared_map[cat] != base_map[cat] for cat in declared_map
        )
        if overrides_bundle:
            warnings.append(
                f"explicit tags {sorted(declared_map.values())} overrode inferred bundle "
                f"{sorted(base_map.values())}; dropped inferred bundle tags"
            )
            sources = {cat: "explicit" for cat in sorted(declared_map)}
            return sorted(declared_map.values()), sources, warnings

    merged = {**base_map, **declared_map}
    provider_val = merged["provider"].split(":", 1)[1] if "provider" in merged else None
    runtime_val = merged["runtime"].split(":", 1)[1] if "runtime" in merged else None
    try:
        _check_provider_runtime_pair(provider_val, runtime_val)
    except ValueError:
        warnings.append(
            f"explicit tags {sorted(declared_map.values())} conflicted with {base_source} tags "
            f"{sorted(base_map.values())}; dropped {base_source} tags"
        )
        merged = dict(declared_map)
        sources = {cat: "explicit" for cat in sorted(merged)}
        return sorted(merged.values()), sources, warnings

    sources = {
        cat: ("explicit" if cat in declared_map else base_source)
        for cat in sorted(merged)
    }
    return validate_tags(sorted(merged.values())), sources, warnings


def derive_tags_with_metadata(
    ship: dict[str, Any],
    package_dir: str | Path | None = None,
    explicit_tags: list[str] | None = None,
) -> tuple[list[str], dict[str, str], list[str]]:
    """Derive compatibility tags along with per-category provenance and non-fatal warnings.

    Precedence:
      1. `explicit_tags=[]` explicitly suppresses sidecar and marker inference.
      2. Optional Shipyard-owned `.shipyard-tags.json` sidecar (outside `ship.v1`).
      3. Top-level regular non-symlink build markers (`wrangler.*` or `Dockerfile`/`Containerfile`).
      4. Non-empty `explicit_tags` merged over sidecar/inferred base (dropping coupled inferred
         bundles when any inferred category is overridden).
    """
    if not isinstance(ship, dict):
        raise ValueError("ship must be an object")
    if explicit_tags is not None:
        declared = validate_tags(explicit_tags)
        if not declared:
            return [], {}, []
    else:
        declared = None

    base_tags: list[str] = []
    base_source = "inferred"
    coupled_bundle = False
    warnings: list[str] = []

    if package_dir is not None:
        root = Path(package_dir)
        if not root.exists() or not root.is_dir():
            raise ValueError(f"package_dir must be an existing directory: {root}")
        sidecar_tags = _load_sidecar_tags(root)
        if sidecar_tags is not None:
            base_tags = sidecar_tags
            base_source = "sidecar"
            coupled_bundle = _is_coupled_pair(sidecar_tags)
        else:
            files = {p.name.lower() for p in root.iterdir() if p.is_file() and not p.is_symlink()}
            has_wrangler = bool(_WRANGLER_FILES & files)
            has_container = bool(_CONTAINER_FILES & files)
            if has_wrangler and not has_container:
                base_tags = ["provider:cloudflare", "runtime:workers"]
                coupled_bundle = True
            elif has_container and not has_wrangler:
                base_tags = ["runtime:container"]
            elif has_wrangler and has_container and declared is None:
                warnings.append(
                    "ambiguous build markers (wrangler.* and Dockerfile/Containerfile both present); "
                    "emitting no inferred tags until disambiguated via --tag or .shipyard-tags.json"
                )

    tags, sources, merge_warnings = _merge_tags_with_metadata(
        base_tags, declared, base_source=base_source, coupled_bundle=coupled_bundle
    )
    return tags, sources, warnings + merge_warnings


def derive_tags(
    ship: dict[str, Any],
    package_dir: str | Path | None = None,
    explicit_tags: list[str] | None = None,
) -> list[str]:
    """Infer compatibility tags from sidecar/build markers; explicit tags override inference.

    Note: `ship.v1` is owned by `futr-work/shipbroker` (currently `additionalProperties: false`),
    so `derive_tags` never reads undeclared `ship.v1` fields. Passing `explicit_tags=[]`
    explicitly suppresses sidecar and marker inference.
    """
    tags, _, _ = derive_tags_with_metadata(ship, package_dir, explicit_tags=explicit_tags)
    return tags


def load_ship_tags(target_dir: str | Path, explicit_tags: list[str] | None = None) -> list[str]:
    """Resolve compatibility tags from a commissioned Harbor directory (`pack.v1.json`) or Ship package.

    When `explicit_tags` is provided, non-empty tags merge per category over the base pack/derived
    tags (matching `sy commission --tag`); `explicit_tags=[]` clears tags explicitly.
    """
    root = Path(target_dir).resolve()
    if not root.exists() or not root.is_dir():
        raise ValueError(f"target path must be an existing directory: {root}")

    if explicit_tags is not None:
        declared = validate_tags(explicit_tags)
    else:
        declared = None

    pack_path = root / "pack.v1.json"
    if pack_path.is_symlink():
        raise ValueError(f"refusing symlinked pack.v1.json in {root}")
    has_ship_manifest = any((root / name).exists() for name in _SHIP_MANIFEST_FILES)
    shipyard_toml = root / "shipyard.toml"
    shipyard_dir = root / ".shipyard"
    has_harbor_marker = (
        (shipyard_toml.is_file() and not shipyard_toml.is_symlink())
        or (shipyard_dir.is_dir() and not shipyard_dir.is_symlink())
    )
    if has_harbor_marker and not pack_path.is_file():
        raise ValueError(
            f"commissioned harbor directory {root} is missing a regular pack.v1.json"
        )
    if pack_path.is_file():
        if has_ship_manifest and not has_harbor_marker:
            raise ValueError(
                f"ambiguous target directory {root}: contains both a ship manifest and stray pack.v1.json without shipyard.toml"
            )
        if declared is not None and not declared:
            return []
        text = read_bounded_regular_file(pack_path, f"pack.v1.json in {root}")
        pack = strict_json_loads(text, f"pack.v1.json in {root}")
        if not isinstance(pack, dict):
            raise ValueError(f"pack.v1.json must be an object: {pack_path}")
        raw = pack.get("compatibility_tags")
        base_tags = [] if raw is None else validate_tags(raw)
        tags, _, _ = _merge_tags_with_metadata(
            base_tags,
            declared,
            base_source="pack",
            coupled_bundle=_is_coupled_pair(base_tags),
        )
        return tags

    from .broker import load_ship_manifest

    ship, _ = load_ship_manifest(root)
    if declared is not None and not declared:
        return []
    return derive_tags(ship, root, explicit_tags=declared)


def _descriptor_tags(descriptor: dict[str, Any]) -> tuple[str | None, str | None]:
    if not isinstance(descriptor, dict):
        raise ValueError("berth descriptor must be an object")
    unknown_keys = sorted(set(descriptor) - _BERTH_KEYS)
    if unknown_keys:
        raise ValueError(f"berth descriptor contains unknown keys: {', '.join(unknown_keys)}")
    if descriptor.get("tags") is not None and descriptor.get("compatibility_tags") is not None:
        raise ValueError("berth descriptor must not specify both 'tags' and 'compatibility_tags'")
    has_tag_list = descriptor.get("tags") is not None or descriptor.get("compatibility_tags") is not None
    has_fields = descriptor.get("provider") is not None or descriptor.get("runtime") is not None
    if has_tag_list and has_fields:
        raise ValueError("berth descriptor must not mix 'tags'/'compatibility_tags' with 'provider'/'runtime'")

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
            if f"{category}:{value}" not in VALID_TAGS:
                raise ValueError(f"berth {category} is not in the compatibility vocabulary: {value!r}")
            values[category] = value
    _check_provider_runtime_pair(values["provider"], values["runtime"])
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
