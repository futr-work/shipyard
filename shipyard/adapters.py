"""Safe subprocess adapter execution."""

from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path
from typing import Any


PLACEHOLDERS = (
    "prompt_file", "worktree", "run_id", "packet_id", "branch", "base_branch",
    "base_sha", "head_sha", "diff_file", "round", "title", "body_file", "pr_url",
)


BASE_ENV_ALLOW = frozenset({"PATH", "HOME", "LANG", "LC_ALL", "LC_CTYPE", "TERM", "TMPDIR", "TZ", "PYTHONPATH", "PYTHONIOENCODING", "VIRTUAL_ENV", "SYSTEMROOT"})


RUNTIME_ENV_ALLOW = frozenset({"DOCKER_HOST", "DOCKER_CONFIG", "DOCKER_CONTEXT", "CONTAINER_HOST", "XDG_RUNTIME_DIR"})


def scrubbed_env(environ: dict[str, str] | None = None, allow: tuple[str, ...] | list[str] = ()) -> dict[str, str]:
    """Return a minimal environment: allowlisted names only, so ambient tokens never reach adapters."""
    source = os.environ if environ is None else environ
    permitted = BASE_ENV_ALLOW | set(allow)
    return {k: v for k, v in source.items() if k in permitted}


def format_command(command: list[str], values: dict[str, Any]) -> list[str]:
    """Substitute literal known placeholders without interpreting format syntax."""
    pattern = re.compile(r"\{(" + "|".join(PLACEHOLDERS) + r")\}")
    return [pattern.sub(lambda match: str(values[match.group(1)]) if match.group(1) in values else match.group(0), item) for item in command]


def run_adapter(command: list[str], *, prompt_file: Path, worktree: Path, run_id: str, packet: dict[str, Any], round_number: int, values: dict[str, str] | None = None, env_allow: tuple[str, ...] | list[str] = (), wrap: Any = None) -> subprocess.CompletedProcess[str]:
    """Run an adapter without invoking a shell."""
    env = scrubbed_env(allow=env_allow)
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
    argv = format_command(command, all_values)
    proc_env = env
    if wrap is not None:
        argv = wrap(argv, env)
        # The container runtime CLI itself needs its connection settings; they are not forwarded into the container.
        proc_env = {**env, **{k: v for k, v in os.environ.items() if k in RUNTIME_ENV_ALLOW}}
    return subprocess.run(argv, cwd=worktree, env=proc_env, shell=False, capture_output=True, text=True, timeout=300)
