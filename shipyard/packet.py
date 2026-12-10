"""Work packet loading and material readiness validation."""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import stat
import tomllib
from pathlib import Path
from typing import Any

TASK_ID = re.compile(r"^tsk_[a-z0-9]{8,64}$")
SAFE_REF = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]*[A-Za-z0-9_]$|^[A-Za-z0-9]$")


def _read(path: Path) -> bytes:
    fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise ValueError("packet is not a regular file")
        with os.fdopen(fd, "rb") as handle:
            fd = -1
            data = handle.read(2 * 1024 * 1024 + 1)
    finally:
        if fd >= 0:
            os.close(fd)
    if len(data) > 2 * 1024 * 1024:
        raise ValueError("packet exceeds size limit")
    return data


def load_packet(path: str | Path) -> tuple[dict[str, Any], str]:
    """Load a TOML or JSON packet and return its data plus source digest."""
    target = Path(path)
    raw = _read(target)
    try:
        if target.suffix.lower() == ".json":
            data = json.loads(raw.decode("utf-8"), parse_constant=lambda value: (_ for _ in ()).throw(ValueError(value)))
        elif target.suffix.lower() == ".toml":
            data = tomllib.loads(raw.decode("utf-8"))
        else:
            raise ValueError("packet must use .toml or .json")
    except (UnicodeDecodeError, json.JSONDecodeError, tomllib.TOMLDecodeError) as exc:
        raise ValueError(f"invalid packet: {exc}") from exc
    if not isinstance(data, dict):
        raise ValueError("packet must be an object")
    return data, hashlib.sha256(raw).hexdigest()


def normalize_task_id(data: dict[str, Any]) -> str:
    """Normalize a supplied task ID or derive one from packet identity."""
    candidate = data.get("task_id") or data.get("packet_id")
    if isinstance(candidate, str):
        candidate = candidate.strip().lower()
    if isinstance(candidate, str) and TASK_ID.fullmatch(candidate):
        data["task_id"] = candidate
        return candidate
    digest = hashlib.sha256(json.dumps(data, sort_keys=True, default=str).encode()).hexdigest()[:16]
    task_id = "tsk_" + digest
    data["task_id"] = task_id
    return task_id


def validate_material_readiness(data: dict[str, Any]) -> list[str]:
    """Return all material-readiness errors without accepting ambiguous input."""
    errors: list[str] = []
    if "max_daily_cost_usd" in data and (
        not isinstance(data["max_daily_cost_usd"], (int, float))
        or isinstance(data["max_daily_cost_usd"], bool)
        or not math.isfinite(data["max_daily_cost_usd"])
        or data["max_daily_cost_usd"] < 0
    ):
        errors.append("max_daily_cost_usd must be finite and non-negative")
    for field in ("packet_id", "objective"):
        if not isinstance(data.get(field), str) or not data[field].strip():
            errors.append(f"{field} must be non-empty")
    if isinstance(data.get("objective"), str) and len(data["objective"].strip()) < 10:
        errors.append("objective must be at least 10 characters")
    for field in ("branch", "base_branch"):
        value = data.get(field)
        safe = (
            isinstance(value, str)
            and bool(value.strip())
            and bool(SAFE_REF.fullmatch(value))
            and ".." not in value
            and "@{" not in value
            and not value.startswith(("/", ".", "-"))
            and not value.endswith(("/", "."))
            and "//" not in value
        )
        if not safe:
            errors.append(f"{field} is not a safe ref")
    targets = data.get("target_files")
    if not isinstance(targets, list) or not targets or any(
        not isinstance(item, str)
        or not item.strip()
        or item.startswith("/")
        or ".." in Path(item).parts
        for item in targets
    ):
        errors.append("target_files must contain safe relative paths")
    outfit = data.get("pre_outfit")
    if not isinstance(outfit, list) or not outfit or any(
        (
            isinstance(item, str)
            and not item.strip()
        )
        or (
            isinstance(item, list)
            and (not item or any(not isinstance(arg, str) or not arg for arg in item))
        )
        or not isinstance(item, (str, list))
        for item in outfit
    ):
        errors.append("pre_outfit must contain non-empty commands")
    return errors
