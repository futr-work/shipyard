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


def _marker_values(text: str, marker: str) -> list[str]:
    return [match.group(1).strip() for match in re.finditer(
        r"(?m)^\s*" + re.escape(marker) + r"\s*:\s*(.*?)\s*$", text
    )]


def parse_marker(text: str, marker: str) -> str | None:
    """Return one unambiguous marker value, failing closed on conflicts."""
    values = _marker_values(text, marker)
    if not values or any(not value for value in values) or len(set(values)) != 1:
        return None
    return values[0]


def has_marker(text: str, marker: str) -> bool:
    """Return whether output contains a marker, including malformed values."""
    return bool(re.search(r"(?m)^\s*" + re.escape(marker) + r"\s*:", text))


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
        return 0.0 if not has_marker(text, "PAID_COST_USD") else None
    try:
        number = float(value)
    except ValueError:
        return None
    return number if finite_non_negative(number) else None


def has_paid_cost_marker(text: str) -> bool:
    """Return whether verifier output supplied a paid-cost marker."""
    return has_marker(text, "PAID_COST_USD")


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


def zone_scope_ok(changed_files: list[str], target_files: list[str], allow_extra_files: bool = False) -> bool:
    """Check git name-status paths against packet targets, including deletions."""
    if not changed_files or not target_files:
        return False
    if allow_extra_files:
        return True
    return all(path in target_files for path in changed_files)
