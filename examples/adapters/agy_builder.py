#!/usr/bin/env python3
"""Zero-dependency reference Builder adapter for Shipyard (`sy sling`).

Wraps `agy` (or any compatible non-interactive CLI agent via `--cli` /
`SY_ADAPTER_CLI`) inside a Shipyard Berth worktree, verifies clean git state
and commit advancement, and emits canonical `BUILDER_COMMIT` and
`PAID_COST_USD` markers.

Standalone: Python 3.12+ standard library only.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import re
import signal
import stat
import subprocess
import sys
from pathlib import Path
from typing import Any

MAX_FILE_BYTES = 2 * 1024 * 1024
MAX_ARG_PROMPT_BYTES = 120 * 1024
COMMIT_RE = re.compile(r"^[0-9a-f]{40}$")
RESERVED_MARKER_RE = re.compile(
    r"^\s*(BUILDER_COMMIT|OPERATOR_VERDICT|REVIEWED_COMMIT|PAID_COST_USD|PR_URL)\s*:"
)


class AdapterError(Exception):
    """Fail-closed adapter validation or execution error."""


def _reject_json_constant(value: str) -> Any:
    raise ValueError(f"non-finite JSON constant: {value}")


def _read_regular_text(path: Path, limit: int = MAX_FILE_BYTES) -> str:
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    fd = -1
    try:
        fd = os.open(path, flags)
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            raise AdapterError(f"not a regular file: {path}")
        if info.st_size > limit:
            raise AdapterError(f"file exceeds size limit: {path}")
        with os.fdopen(fd, "rb") as handle:
            fd = -1
            raw = handle.read(limit + 1)
    except OSError as exc:
        raise AdapterError(f"unable to read {path}: {exc}") from exc
    finally:
        if fd >= 0:
            try:
                os.close(fd)
            except OSError:
                pass
    if len(raw) > limit:
        raise AdapterError(f"file exceeds size limit: {path}")
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise AdapterError(f"file is not valid UTF-8 ({path}): {exc}") from exc


def _load_prompt_payload(prompt_file: str) -> tuple[dict[str, Any], str]:
    if not prompt_file.strip():
        raise AdapterError("SY_PROMPT_FILE is not set")
    raw = _read_regular_text(Path(prompt_file))
    try:
        data = json.loads(raw, parse_constant=_reject_json_constant)
    except (json.JSONDecodeError, ValueError) as exc:
        raise AdapterError(f"invalid prompt JSON: {exc}") from exc
    if not isinstance(data, dict) or not isinstance(data.get("packet"), dict):
        raise AdapterError("prompt JSON must contain a 'packet' object")
    feedback = data.get("feedback", "")
    if not isinstance(feedback, str):
        raise AdapterError("prompt JSON 'feedback' must be a string")
    return data["packet"], feedback


def _apply_git_filter_disable_env(worktree: Path, env: dict[str, str]) -> None:
    cfg_res = subprocess.run(
        [
            "git",
            "-c",
            "core.fsmonitor=false",
            "-c",
            "core.hooksPath=/dev/null",
            "config",
            "--name-only",
            "--get-regexp",
            r"^filter\.",
        ],
        cwd=worktree,
        env=env,
        shell=False,
        check=False,
        capture_output=True,
        text=True,
    )
    keys = sorted({line.strip() for line in cfg_res.stdout.splitlines() if line.strip()})
    if not keys:
        return
    # Use GIT_CONFIG_COUNT/KEY/VALUE so subsection names containing '=' cannot bypass '-c key=val'.
    env["GIT_CONFIG_COUNT"] = str(len(keys))
    for idx, key in enumerate(keys):
        env[f"GIT_CONFIG_KEY_{idx}"] = key
        env[f"GIT_CONFIG_VALUE_{idx}"] = "false" if key.endswith(".required") else ""


def _git(worktree: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    env = os.environ.copy()
    env["GIT_CONFIG_NOSYSTEM"] = "1"
    env["GIT_CONFIG_GLOBAL"] = "/dev/null"
    env.pop("GIT_CONFIG_COUNT", None)
    if not args or args[0] != "config":
        _apply_git_filter_disable_env(worktree, env)
    try:
        return subprocess.run(
            [
                "git",
                "-c",
                "core.fsmonitor=false",
                "-c",
                "core.hooksPath=/dev/null",
                "-c",
                "diff.external=",
                "-c",
                "core.attributesfile=/dev/null",
                "-c",
                "core.pager=cat",
                "-c",
                "commit.gpgSign=false",
                "-c",
                "gpg.program=/bin/false",
                *args,
            ],
            cwd=worktree,
            env=env,
            shell=False,
            check=check,
            capture_output=True,
            text=True,
        )
    except (OSError, subprocess.CalledProcessError) as exc:
        detail = getattr(exc, "stderr", "") or str(exc)
        raise AdapterError(f"git command failed: {detail.strip()}") from exc


def _exact_commit(value: str | None) -> bool:
    return isinstance(value, str) and bool(COMMIT_RE.fullmatch(value))


def _finite_non_negative(value: Any) -> bool:
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(value)
        and value >= 0
    )


def _marker_values(text: str, marker: str) -> list[str]:
    return [
        match.group(1).strip()
        for match in re.finditer(
            r"(?m)^\s*" + re.escape(marker) + r"\s*:\s*(.*?)\s*$", text
        )
    ]


def _has_marker(text: str, marker: str) -> bool:
    return bool(re.search(r"(?m)^\s*" + re.escape(marker) + r"\s*:", text))


def _parse_marker(text: str, marker: str) -> str | None:
    values = _marker_values(text, marker)
    if not values or any(not value for value in values) or len(set(values)) != 1:
        return None
    return values[0]


def _parse_cost_number(value: Any, label: str) -> float:
    if isinstance(value, bool):
        raise AdapterError(f"{label} must not be boolean")
    if isinstance(value, (int, float)):
        num = float(value)
    elif isinstance(value, str):
        stripped = value.strip()
        if not stripped:
            raise AdapterError(f"{label} is empty")
        try:
            num = float(stripped)
        except ValueError as exc:
            raise AdapterError(f"{label} is not a valid number: {stripped}") from exc
    else:
        raise AdapterError(f"{label} must be numeric")
    if not _finite_non_negative(num):
        raise AdapterError(f"{label} must be finite and non-negative")
    return num


def _parse_cli_output(
    stdout: str, stderr: str, *, strict_json: bool = False
) -> tuple[str, str | None, float]:
    """Extract summary text, optional BUILDER_COMMIT, and optional PAID_COST_USD."""
    summary_text = stdout.strip()
    marker_source = summary_text
    json_cost: float | None = None
    json_commit: str | None = None

    if strict_json or summary_text.startswith("{"):
        try:
            parsed = json.loads(summary_text, parse_constant=_reject_json_constant)
        except ValueError as exc:
            if strict_json or "non-finite JSON constant" in str(exc):
                raise AdapterError(f"invalid CLI JSON output: {exc}") from exc
            parsed = None
        if strict_json and not isinstance(parsed, dict):
            raise AdapterError("CLI JSON output must be a JSON object")
        if isinstance(parsed, dict):
            text_parts = [
                parsed[key].strip()
                for key in ("result", "response", "output", "text", "message", "summary")
                if isinstance(parsed.get(key), str) and parsed[key].strip()
            ]
            if text_parts:
                summary_text = text_parts[0]
                marker_source = "\n".join(text_parts)

            commit_candidates: list[str] = []
            for key in ("builder_commit", "commit_sha"):
                if key in parsed and parsed[key] is not None:
                    raw_commit = parsed[key]
                    if not isinstance(raw_commit, str) or not _exact_commit(raw_commit.strip()):
                        raise AdapterError(f"CLI JSON {key} is malformed")
                    commit_candidates.append(raw_commit.strip())
            if commit_candidates:
                if len(set(commit_candidates)) != 1:
                    raise AdapterError("conflicting commit fields in CLI JSON output")
                json_commit = commit_candidates[0]

            cost_candidates: list[float] = []
            for key in ("paid_cost_usd", "total_cost_usd", "cost_usd"):
                if key in parsed and parsed[key] is not None:
                    cost_candidates.append(_parse_cost_number(parsed[key], f"JSON {key}"))
            usage = parsed.get("usage")
            if isinstance(usage, dict):
                for key in ("paid_cost_usd", "total_cost_usd", "cost_usd"):
                    if key in usage and usage[key] is not None:
                        cost_candidates.append(
                            _parse_cost_number(usage[key], f"JSON usage.{key}")
                        )
            if cost_candidates:
                if len(set(cost_candidates)) != 1:
                    raise AdapterError("conflicting cost fields in CLI JSON output")
                json_cost = cost_candidates[0]

    # L4: Parse markers strictly from stdout/structured output, never from stderr.
    marker_commit: str | None = None
    if _has_marker(marker_source, "BUILDER_COMMIT"):
        marker_commit = _parse_marker(marker_source, "BUILDER_COMMIT")
        if not _exact_commit(marker_commit):
            raise AdapterError("CLI emitted malformed or conflicting BUILDER_COMMIT")

    if json_commit is not None and marker_commit is not None and json_commit != marker_commit:
        raise AdapterError("CLI JSON builder_commit conflicts with BUILDER_COMMIT marker")
    reported_commit = json_commit or marker_commit

    marker_cost: float | None = None
    if _has_marker(marker_source, "PAID_COST_USD"):
        raw_marker_cost = _parse_marker(marker_source, "PAID_COST_USD")
        if raw_marker_cost is None:
            raise AdapterError("CLI emitted malformed or conflicting PAID_COST_USD")
        marker_cost = _parse_cost_number(raw_marker_cost, "PAID_COST_USD")

    if json_cost is not None and marker_cost is not None and json_cost != marker_cost:
        raise AdapterError("CLI JSON cost conflicts with PAID_COST_USD marker")
    cost = json_cost if json_cost is not None else (marker_cost if marker_cost is not None else 0.0)

    return summary_text, reported_commit, cost


def _sanitize_summary(text: str, max_lines: int = 20) -> str:
    """Keep diagnostic output concise and prevent reserved marker collisions."""
    if not text.strip():
        return ""
    safe_lines: list[str] = []
    for line in text.splitlines():
        if RESERVED_MARKER_RE.match(line):
            safe_lines.append("| " + line.lstrip())
        else:
            safe_lines.append(line)
        if len(safe_lines) >= max_lines:
            break
    return "\n".join(safe_lines).strip()


def _format_cost(cost: float) -> str:
    if cost == 0.0:
        return "0.00"
    rendered = f"{cost:.6f}".rstrip("0").rstrip(".")
    return rendered if "." in rendered else f"{rendered}.00"


def _build_prompt(
    packet: dict[str, Any],
    feedback: str,
    *,
    branch: str,
    base_branch: str,
    round_number: str,
    auto_commit: bool,
) -> str:
    target_files = packet.get("target_files") or []
    pre_outfit = packet.get("pre_outfit") or []
    lines = [
        "You are the Builder agent executing a bounded Shipyard Order inside an isolated git worktree.",
        "",
        "## Order Details",
        f"- Packet ID: {packet.get('packet_id', '')}",
        f"- Task ID: {packet.get('task_id', '')}",
        f"- Branch: {branch}",
        f"- Base Branch: {base_branch}",
        f"- Round: {round_number}",
        f"- Objective: {packet.get('objective', '')}",
        f"- Allowed Target Files: {json.dumps(target_files)}",
        f"- Pre-Outfit Checks: {json.dumps(pre_outfit)}",
        "",
        "## Requirements",
        "1. Implement the objective strictly within the allowed target files.",
        "2. Do not modify the Order packet file or switch git branches.",
        "3. Run and satisfy the pre-outfit checks.",
    ]
    if auto_commit:
        lines.append(
            "4. Leave your changes ready on the current branch (the adapter may commit clean changes)."
        )
    else:
        lines.append(
            "4. Create a clean git commit on the current branch advancing HEAD and leave `git status` clean."
        )
    if feedback.strip():
        lines.extend(
            [
                "",
                "## Prior Round Feedback (Address All Issues)",
                feedback.strip(),
            ]
        )
    return "\n".join(lines) + "\n"


def _build_cli_argv(args: argparse.Namespace, prompt_text: str) -> tuple[list[str], str | None]:
    argv = [args.cli]
    stdin_text: str | None = None

    if args.prompt_flag:
        argv.append(args.prompt_flag)
    if args.prompt_delivery == "arg":
        argv.append(prompt_text)
    else:
        stdin_text = prompt_text

    if args.model:
        argv.extend(["--model", args.model])
    if args.mode:
        argv.extend(["--mode", args.mode])
    if args.effort:
        argv.extend(["--effort", args.effort])
    if args.output_format:
        argv.extend(["--output-format", args.output_format])
    if args.disable_slash_commands:
        argv.append("--disable-slash-commands")
    argv.extend(args.extra_arg)
    return argv, stdin_text


def _auto_commit_if_dirty(
    worktree: Path,
    packet: dict[str, Any],
    round_number: str,
    git_name: str,
    git_email: str,
) -> None:
    if not _git(worktree, "status", "--porcelain").stdout.strip():
        return
    add_proc = _git(worktree, "add", "-A", check=False)
    if add_proc.returncode != 0:
        raise AdapterError(f"git add failed: {add_proc.stderr.strip()}")
    if not _git(worktree, "diff", "--no-ext-diff", "--no-textconv", "--cached", "--name-only").stdout.strip():
        return
    packet_id = str(packet.get("packet_id") or packet.get("task_id") or "order").strip()
    message = f"shipyard: {packet_id} (round {round_number})"
    commit_args: list[str] = []
    if not _git(worktree, "config", "user.name", check=False).stdout.strip():
        commit_args.extend(["-c", f"user.name={git_name}"])
    if not _git(worktree, "config", "user.email", check=False).stdout.strip():
        commit_args.extend(["-c", f"user.email={git_email}"])
    commit_args.extend(["commit", "--no-verify", "-m", message])
    commit_proc = _git(worktree, *commit_args, check=False)
    if commit_proc.returncode != 0:
        raise AdapterError(f"auto-commit failed: {commit_proc.stderr.strip()}")


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Shipyard Builder adapter wrapping `agy` or any compatible CLI agent."
    )
    parser.add_argument(
        "--cli",
        default=os.environ.get("SY_ADAPTER_CLI") or "agy",
        help="Agent CLI executable (default: SY_ADAPTER_CLI or 'agy').",
    )
    parser.add_argument(
        "--model",
        default=os.environ.get("SY_ADAPTER_MODEL") or "",
        help="Optional model selector passed via --model.",
    )
    parser.add_argument(
        "--mode",
        default="accept-edits",
        help="Execution mode passed via --mode (default: 'accept-edits'; set '' to omit).",
    )
    parser.add_argument(
        "--effort",
        default=os.environ.get("SY_ADAPTER_EFFORT") or "",
        help="Optional reasoning effort passed via --effort.",
    )
    parser.add_argument(
        "--output-format",
        default="text",
        choices=("", "text", "json"),
        help="Output format passed via --output-format (set '' to omit).",
    )
    parser.add_argument(
        "--prompt-flag",
        default="--print",
        help="Non-interactive prompt flag (default: '--print'; set '' to omit).",
    )
    parser.add_argument(
        "--prompt-delivery",
        default="arg",
        choices=("arg", "stdin"),
        help="Deliver prompt as an argv item or via stdin (default: arg).",
    )
    parser.add_argument(
        "--no-disable-slash-commands",
        dest="disable_slash_commands",
        action="store_false",
        default=True,
        help="Do not pass --disable-slash-commands to the agent CLI.",
    )
    parser.add_argument(
        "--auto-commit",
        action="store_true",
        help="Stage and commit uncommitted worktree changes after the CLI exits.",
    )
    parser.add_argument(
        "--git-name",
        default="Shipyard Builder",
        help="Fallback git user.name when --auto-commit runs without local git config.",
    )
    parser.add_argument(
        "--git-email",
        default="builder@example.invalid",
        help="Fallback git user.email when --auto-commit runs without local git config.",
    )
    parser.add_argument(
        "--timeout",
        type=int,
        default=270,
        help="CLI subprocess timeout in seconds (default: 270).",
    )
    parser.add_argument(
        "--extra-arg",
        action="append",
        default=[],
        help="Additional literal argument forwarded to the CLI (repeatable).",
    )
    args = parser.parse_args(argv)
    if not str(args.cli).strip():
        raise AdapterError("--cli must be non-empty")
    if args.timeout <= 0:
        raise AdapterError("--timeout must be a positive integer")
    return args


def run_builder(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    prompt_file = os.environ.get("SY_PROMPT_FILE", "")
    packet, feedback = _load_prompt_payload(prompt_file)

    worktree = Path(os.environ.get("SY_WORKTREE") or os.getcwd()).resolve()
    if not worktree.is_dir():
        raise AdapterError(f"worktree does not exist: {worktree}")

    expected_branch = os.environ.get("SY_BRANCH", "").strip()
    base_branch = os.environ.get("SY_BASE_BRANCH", "").strip() or str(
        packet.get("base_branch", "main")
    )
    base_sha = os.environ.get("SY_BASE_SHA", "").strip()
    round_number = os.environ.get("SY_ROUND", "0").strip() or "0"

    if base_sha and not _exact_commit(base_sha):
        raise AdapterError("SY_BASE_SHA must be a 40-character lowercase hex commit SHA")

    before_head_proc = _git(worktree, "rev-parse", "HEAD", check=False)
    before_head = before_head_proc.stdout.strip()
    if before_head_proc.returncode != 0 or not _exact_commit(before_head):
        raise AdapterError("worktree HEAD is not a valid git commit")

    before_ref = _git(worktree, "symbolic-ref", "-q", "HEAD", check=False).stdout.strip()
    if expected_branch and before_ref != f"refs/heads/{expected_branch}":
        raise AdapterError(
            f"branch mismatch before build: expected refs/heads/{expected_branch}, got {before_ref or 'detached HEAD'}"
        )

    prompt_text = _build_prompt(
        packet,
        feedback,
        branch=expected_branch or before_ref.removeprefix("refs/heads/"),
        base_branch=base_branch,
        round_number=round_number,
        auto_commit=args.auto_commit,
    )
    if args.prompt_delivery == "arg" and len(prompt_text.encode("utf-8")) > MAX_ARG_PROMPT_BYTES:
        raise AdapterError(
            "prompt exceeds argv byte limit; use --prompt-delivery stdin"
        )
    cli_argv, stdin_text = _build_cli_argv(args, prompt_text)

    try:
        proc = subprocess.Popen(
            cli_argv,
            cwd=worktree,
            shell=False,
            stdin=subprocess.PIPE if stdin_text is not None else subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            start_new_session=True,
        )
    except FileNotFoundError as exc:
        raise AdapterError(f"agent CLI not found: {args.cli}") from exc
    except OSError as exc:
        raise AdapterError(f"failed to execute agent CLI {args.cli}: {exc}") from exc

    try:
        stdout_text, stderr_text = proc.communicate(input=stdin_text, timeout=args.timeout)
    except subprocess.TimeoutExpired as exc:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except OSError:
            proc.kill()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            pass
        raise AdapterError(f"agent CLI timed out after {args.timeout}s") from exc
    except BaseException:
        if proc.poll() is None:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except OSError:
                proc.kill()
            proc.wait()
        raise
    finally:
        # Ensure no lingering background child processes in the CLI's process group survive normal exit.
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except OSError:
            pass

    if proc.returncode != 0:
        detail = _sanitize_summary((stderr_text or stdout_text).strip(), max_lines=10)
        raise AdapterError(
            f"agent CLI exited with status {proc.returncode}"
            + (f": {detail[:400]}" if detail else "")
        )

    summary_text, reported_commit, cost = _parse_cli_output(
        stdout_text, stderr_text, strict_json=(args.output_format == "json")
    )

    if args.auto_commit:
        _auto_commit_if_dirty(
            worktree, packet, round_number, args.git_name, args.git_email
        )

    dirty = _git(worktree, "status", "--porcelain").stdout.strip()
    if dirty:
        raise AdapterError("unclean worktree: builder left uncommitted changes")

    after_ref = _git(worktree, "symbolic-ref", "-q", "HEAD", check=False).stdout.strip()
    if expected_branch and after_ref != f"refs/heads/{expected_branch}":
        raise AdapterError(
            f"branch mismatch after build: expected refs/heads/{expected_branch}, got {after_ref or 'detached HEAD'}"
        )
    if not after_ref:
        raise AdapterError("builder left checkout in detached HEAD state")

    after_head_proc = _git(worktree, "rev-parse", "HEAD", check=False)
    after_head = after_head_proc.stdout.strip()
    if after_head_proc.returncode != 0 or not _exact_commit(after_head):
        raise AdapterError("worktree HEAD after build is not a valid commit")

    if after_head == before_head:
        raise AdapterError("builder did not advance HEAD")
    if base_sha:
        if after_head == base_sha:
            raise AdapterError("builder HEAD did not advance beyond SY_BASE_SHA")
        ancestor = _git(
            worktree, "merge-base", "--is-ancestor", base_sha, after_head, check=False
        )
        if ancestor.returncode != 0:
            raise AdapterError("builder HEAD is not descended from SY_BASE_SHA")

    if reported_commit is not None and reported_commit != after_head:
        raise AdapterError(
            f"CLI reported BUILDER_COMMIT {reported_commit} does not match HEAD {after_head}"
        )

    safe_summary = _sanitize_summary(summary_text)
    if safe_summary:
        print(safe_summary)
    print(f"BUILDER_COMMIT: {after_head}")
    print(f"PAID_COST_USD: {_format_cost(cost)}")
    return 0


def main(argv: list[str] | None = None) -> int:
    try:
        return run_builder(argv)
    except AdapterError as exc:
        print(f"agy_builder: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
