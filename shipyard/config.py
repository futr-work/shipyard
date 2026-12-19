"""Configuration loading and validation for the Shipyard CLI."""

from __future__ import annotations

import copy
import math
import re
import os
import stat
import tomllib
from pathlib import Path
from typing import Any

DEFAULT_CONFIG: dict[str, Any] = {
    "yard": {"name": "shipyard", "base_branch": "main"},
    "gates": {
        "max_wip": 2,
        "max_revise": 2,
        "wip_check_command": [],
        "enforce_zone_scope": False,
        "zone_paths": [],
    },
    "adapters": {
        "builder": {"command": [], "family": "builder"},
        "verifier": {"command": [], "family": "verifier"},
        "advisor": {"command": [], "family": "advisor", "name": "", "timeout_s": 300},
    },
    "lanes": {"backend": "worktree", "container": {}},
    "dock": {
        "pr_command": [],
        "merge_command": [],
    },
}


def _read_regular(path: Path) -> bytes:
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(path, flags)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            raise ValueError("configuration is not a regular file")
        if info.st_size > 2 * 1024 * 1024:
            raise ValueError("configuration exceeds size limit")
        with os.fdopen(fd, "rb") as handle:
            fd = -1
            return handle.read(2 * 1024 * 1024 + 1)
    finally:
        if fd >= 0:
            os.close(fd)


def _merge(base: dict[str, Any], update: dict[str, Any]) -> dict[str, Any]:
    result = copy.deepcopy(base)
    for key, value in update.items():
        if isinstance(value, dict) and isinstance(result.get(key), dict):
            result[key] = _merge(result[key], value)
        else:
            result[key] = value
    return result


def _command(value: Any, name: str, allow_empty: bool = True) -> list[str]:
    if not isinstance(value, list) or any(not isinstance(item, str) or not item for item in value):
        raise ValueError(f"{name} must be an argv list")
    if not allow_empty and not value:
        raise ValueError(f"{name} must not be empty")
    return value


def _env_allow(section: dict[str, Any], name: str) -> None:
    names = section.setdefault("env_allow", [])
    if not isinstance(names, list) or any(not isinstance(n, str) or not n or "=" in n for n in names):
        raise ValueError(f"{name}.env_allow must be a list of environment variable names")


def validate_config(config: dict[str, Any]) -> dict[str, Any]:
    """Validate and return a normalized configuration."""
    if not isinstance(config, dict):
        raise ValueError("configuration must be a table")
    for section in ("yard", "gates", "adapters", "dock"):
        if not isinstance(config.get(section), dict):
            raise ValueError(f"[{section}] must be a table")
    yard = config["yard"]
    if not isinstance(yard.get("name"), str) or not yard["name"].strip():
        raise ValueError("yard.name must be non-empty")
    if not isinstance(yard.get("base_branch"), str) or not yard["base_branch"].strip():
        raise ValueError("yard.base_branch must be non-empty")
    gates = config["gates"]
    for key in ("max_wip", "max_revise"):
        if not isinstance(gates.get(key), int) or isinstance(gates[key], bool) or gates[key] < 0:
            raise ValueError(f"gates.{key} must be a non-negative integer")
    _command(gates.get("wip_check_command"), "gates.wip_check_command")
    if not isinstance(gates.get("enforce_zone_scope"), bool):
        raise ValueError("gates.enforce_zone_scope must be boolean")
    if not isinstance(gates.get("zone_paths"), list) or any(not isinstance(item, str) for item in gates["zone_paths"]):
        raise ValueError("gates.zone_paths must be a list of strings")
    adapters = config["adapters"]
    adapters.setdefault("advisor", {"name": "advisor", "family": "", "command": [], "timeout_s": 300})
    for role in ("builder", "verifier"):
        if not isinstance(adapters.get(role), dict):
            raise ValueError(f"adapters.{role} must be a table")
        section = adapters[role]
        _command(section.get("command"), f"adapters.{role}.command")
        if not isinstance(section.get("family"), str) or not section["family"].strip():
            raise ValueError(f"adapters.{role}.family must be non-empty")
        _env_allow(section, f"adapters.{role}")
    advisor = adapters.get("advisor")
    if not isinstance(advisor, dict):
        raise ValueError("adapters.advisor must be a table")
    _command(advisor.get("command"), "adapters.advisor.command")
    _env_allow(advisor, "adapters.advisor")
    for key in ("name", "family"):
        if not isinstance(advisor.get(key), str):
            raise ValueError(f"adapters.advisor.{key} must be a string")
    if not isinstance(advisor.get("timeout_s"), int) or isinstance(advisor["timeout_s"], bool) or advisor["timeout_s"] <= 0:
        raise ValueError("adapters.advisor.timeout_s must be a positive integer")
    lanes = config.setdefault("lanes", {"backend": "worktree"})
    if not isinstance(lanes, dict) or lanes.get("backend") not in ("worktree", "container"):
        raise ValueError("lanes.backend must be \"worktree\" or \"container\"")
    container = lanes.setdefault("container", {})
    if not isinstance(container, dict) or set(container) - {"runtime", "image", "cpus", "memory", "pids", "network"}:
        raise ValueError("lanes.container must be a table with runtime, image, cpus, memory, pids, network")
    for k, v in container.items():
        if isinstance(v, bool):
            raise ValueError(f"lanes.container.{k} must not be a boolean")
        if k == "pids":
            if not isinstance(v, int) or v <= 0:
                raise ValueError("lanes.container.pids must be a positive integer")
        elif k == "cpus":
            if isinstance(v, (int, float)):
                cpu_val = float(v)
            elif isinstance(v, str) and re.fullmatch(r"(?:[0-9]+(?:\.[0-9]+)?|\.[0-9]+)", v):
                cpu_val = float(v)
            else:
                raise ValueError("lanes.container.cpus must be a positive finite number")
            if not math.isfinite(cpu_val) or cpu_val <= 0:
                raise ValueError("lanes.container.cpus must be a positive finite number")
        elif k == "memory":
            if not isinstance(v, str) or not re.fullmatch(r"[1-9][0-9]*[bBkKmMgG]?", v):
                raise ValueError("lanes.container.memory must match '<positive-int>[b|k|m|g]'")
        elif k in {"runtime", "image", "network"}:
            if not isinstance(v, str) or not v.strip() or v != v.strip() or v.startswith("-"):
                raise ValueError(f"lanes.container.{k} must be a non-empty string without surrounding whitespace or leading '-'")
            if k in {"image", "network"} and any(ch.isspace() for ch in v):
                raise ValueError(f"lanes.container.{k} must not contain whitespace")
    if lanes["backend"] == "container" and not container.get("image"):
        raise ValueError("lanes.container.image is required when lanes.backend = \"container\"")
    dock = config["dock"]
    _command(dock.get("pr_command"), "dock.pr_command")
    _command(dock.get("merge_command"), "dock.merge_command")
    return config


def load_config(path: str | Path = "shipyard.toml", *, allow_default: bool = True) -> dict[str, Any]:
    """Load a TOML configuration using a no-follow, regular-file reader."""
    target = Path(path)
    try:
        raw = _read_regular(target)
    except FileNotFoundError:
        if not allow_default or target.is_symlink():
            raise ValueError(f"configuration not found: {target}") from None
        return validate_config(copy.deepcopy(DEFAULT_CONFIG))
    except OSError as exc:
        raise ValueError(f"unable to read configuration: {exc}") from exc
    if len(raw) > 2 * 1024 * 1024:
        raise ValueError("configuration exceeds size limit")
    try:
        parsed = tomllib.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, tomllib.TOMLDecodeError) as exc:
        raise ValueError(f"invalid TOML configuration: {exc}") from exc
    return validate_config(_merge(DEFAULT_CONFIG, parsed))


DEMO_ADAPTERS = """[adapters.builder]
# Deterministic demo adapters (no model calls) so the quickstart runs end to end.
# The demo Builder appends one line to the first target file and commits it; the demo
# Verifier re-checks the exact commit. Replace both with real adapters from different
# model families before doing real work (see examples/adapters/README.md).
command = ["python3", "-m", "shipyard.demo_adapter", "builder"]
family = "demo-builder"

[adapters.verifier]
command = ["python3", "-m", "shipyard.demo_adapter", "verifier"]
family = "demo-verifier"
"""

EMPTY_ADAPTERS = """[adapters.builder]
# Builders run in an isolated worktree and MUST commit their own changes;
# uncommitted changes fail the run with unclean_worktree.
command = []
family = "builder"

[adapters.verifier]
command = []
family = "verifier"
"""


def render_default_config(demo: bool = False) -> str:
    """Return a documented starter configuration, optionally wired to the demo adapters."""
    adapters = DEMO_ADAPTERS if demo else EMPTY_ADAPTERS
    return """[yard]
name = "shipyard"
base_branch = "main"

[gates]
max_wip = 2
max_revise = 2
wip_check_command = []
enforce_zone_scope = false
zone_paths = []

""" + adapters + """
[adapters.advisor]
# Optional revision strategist; an empty command keeps this disabled.
name = ""
family = "advisor"
command = []
timeout_s = 300

[dock]
pr_command = []
merge_command = []
"""
