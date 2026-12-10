"""Fail-closed Formula gates and receipt parsers."""

from __future__ import annotations

import math
import re
import subprocess
from typing import Any

COMMIT = re.compile(r"^[0-9a-f]{40}$")


def finite_non_negative(value: Any) -> bool:
    """Return true only for finite, non-negative non-boolean numbers."""
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) and value >= 0


def parse_marker(text: str, marker: str) -> str | None:
    """Extract a single-line marker value."""
    match = re.search(r"(?m)^\s*" + re.escape(marker) + r"\s*:\s*(\S+)\s*$", text)
    return match.group(1) if match else None


def has_marker(text: str, marker: str) -> bool:
    """Return whether output contains a marker, including malformed values."""
    return re.search(r"(?m)^\s*" + re.escape(marker) + r"\s*:", text) is not None


def parse_builder_commit(text: str) -> str | None:
    return parse_marker(text, "BUILDER_COMMIT")


def parse_operator_verdict(text: str) -> str | None:
    value = parse_marker(text, "OPERATOR_VERDICT")
    return value if value in {"ACCEPT", "REVISE"} else None


def parse_reviewed_commit(text: str) -> str | None:
    return parse_marker(text, "REVIEWED_COMMIT")


def parse_paid_cost(text: str) -> float | None:
    value = parse_marker(text, "PAID_COST_USD")
    if value is None:
        return None
    try:
        number = float(value)
    except ValueError:
        return None
    return number if finite_non_negative(number) else None


def has_paid_cost_marker(text: str) -> bool:
    """Return whether verifier output supplied a paid-cost marker."""
    return parse_marker(text, "PAID_COST_USD") is not None


def exact_commit(value: str | None) -> bool:
    return isinstance(value, str) and bool(COMMIT.fullmatch(value))


def run_wip_check(command: list[str]) -> int:
    """Run an optional WIP command and require a plain integer result."""
    if not command:
        return 0
    try:
        result = subprocess.run(command, shell=False, check=True, capture_output=True, text=True, timeout=30)
        value = int(result.stdout.strip())
        if value < 0:
            raise ValueError("wip_check_command returned a negative count")
        return value
    except (OSError, ValueError, subprocess.SubprocessError):
        raise ValueError("wip_check_command failed or returned a non-integer") from None


def zone_scope_ok(diff_text: str, allowed: list[str]) -> bool:
    """Check that changed paths are inside configured zone prefixes."""
    if not allowed:
        return False
    paths = []
    for line in diff_text.splitlines():
        if line.startswith("+++ b/"):
            paths.append(line[6:])
    return bool(paths) and all(any(path == zone or path.startswith(zone.rstrip("/") + "/") for zone in allowed) for path in paths)
