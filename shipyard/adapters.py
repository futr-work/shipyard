"""Safe subprocess adapter execution."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path
from typing import Any


def format_command(command: list[str], values: dict[str, str]) -> list[str]:
    """Format only known placeholders in an argv command."""
    return [item.format(**{key: value for key, value in values.items() if isinstance(value, str)}) for item in command]


def run_adapter(command: list[str], *, prompt_file: Path, worktree: Path, run_id: str, packet: dict[str, Any], round_number: int, values: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    """Run an adapter without invoking a shell."""
    env = os.environ.copy()
    env.update({"SY_PROMPT_FILE": str(prompt_file), "SY_WORKTREE": str(worktree), "SY_RUN_ID": run_id, "SY_PACKET_ID": str(packet.get("packet_id", "")), "SY_BRANCH": str(packet.get("branch", "")), "SY_BASE_BRANCH": str(packet.get("base_branch", "main")), "SY_BASE_SHA": str((values or {}).get("base_sha", "")), "SY_HEAD_SHA": str((values or {}).get("head_sha", "")), "SY_DIFF_FILE": str((values or {}).get("diff_file", "")), "SY_ROUND": str(round_number)})
    return subprocess.run(format_command(command, values or {}), cwd=worktree, env=env, shell=False, capture_output=True, text=True, timeout=300)
