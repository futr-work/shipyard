"""Safe subprocess adapter execution."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path
from typing import Any


PLACEHOLDERS = (
    "prompt_file", "worktree", "run_id", "packet_id", "branch", "base_branch",
    "base_sha", "head_sha", "diff_file", "round", "title", "body_file", "pr_url",
)


def format_command(command: list[str], values: dict[str, Any]) -> list[str]:
    """Substitute literal known placeholders without interpreting format syntax."""
    formatted = []
    for item in command:
        value = item
        for key in PLACEHOLDERS:
            if key in values:
                value = value.replace(f"{{{key}}}", str(values[key]))
        formatted.append(value)
    return formatted


def run_adapter(command: list[str], *, prompt_file: Path, worktree: Path, run_id: str, packet: dict[str, Any], round_number: int, values: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    """Run an adapter without invoking a shell."""
    env = os.environ.copy()
    all_values = {"prompt_file": prompt_file, "worktree": worktree, "run_id": run_id,
                  "packet_id": packet.get("packet_id", ""), "branch": packet.get("branch", ""),
                  "base_branch": packet.get("base_branch", "main"), "round": round_number,
                  **(values or {})}
    env.update({"SY_PROMPT_FILE": str(all_values["prompt_file"]), "SY_WORKTREE": str(all_values["worktree"]),
                "SY_RUN_ID": str(all_values["run_id"]), "SY_PACKET_ID": str(all_values["packet_id"]),
                "SY_BRANCH": str(all_values["branch"]), "SY_BASE_BRANCH": str(all_values["base_branch"]),
                "SY_BASE_SHA": str(all_values.get("base_sha", "")), "SY_HEAD_SHA": str(all_values.get("head_sha", "")),
                "SY_DIFF_FILE": str(all_values.get("diff_file", "")), "SY_ROUND": str(round_number),
                "SY_TITLE": str(all_values.get("title", "")), "SY_BODY_FILE": str(all_values.get("body_file", "")),
                "SY_PR_URL": str(all_values.get("pr_url", ""))})
    return subprocess.run(format_command(command, all_values), cwd=worktree, env=env, shell=False, capture_output=True, text=True, timeout=300)
