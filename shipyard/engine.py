"""Bounded builder, outfit, verifier, and dock execution."""

from __future__ import annotations

import json
import os
import shlex
import sqlite3
import subprocess
import time
import uuid
from pathlib import Path
from typing import Any

from .adapters import RUNTIME_ENV_ALLOW, run_adapter, scrubbed_env
from .berth import BerthError, get_berth
from .config import load_config
from .gates import (
    exact_commit,
    has_marker,
    has_paid_cost_marker,
    parse_builder_commit,
    parse_operator_verdict,
    parse_paid_cost,
    parse_reviewed_commit,
    run_wip_check,
    zone_scope_ok,
)
from .adapters import format_command
from .logbook import Logbook
from .packet import load_packet, normalize_task_id, validate_material_readiness
from .projection import write_projection


class RunError(Exception):
    """Expected fail-closed Formula error."""


def _apply_git_filter_disable_env(root: Path, env: dict[str, str]) -> None:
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
        cwd=root,
        env=env,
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


def git(
    root: Path, *args: str, check: bool = True
) -> subprocess.CompletedProcess[str]:
    """Run git without a shell in the selected checkout, hardened against repo-config command execution."""
    env = os.environ.copy()
    env["GIT_CONFIG_NOSYSTEM"] = "1"
    env["GIT_CONFIG_GLOBAL"] = "/dev/null"
    env.pop("GIT_CONFIG_COUNT", None)
    if not args or args[0] != "config":
        _apply_git_filter_disable_env(root, env)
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
        cwd=root,
        env=env,
        check=check,
        capture_output=True,
        text=True,
    )


def _prompt(path: Path, packet: dict[str, Any], feedback: str = "") -> None:
    path.write_text(
        json.dumps({"packet": packet, "feedback": feedback}, indent=2) + "\n",
        encoding="utf-8",
    )


def _check_digest(packet_path: Path, expected: str) -> None:
    """Require the original packet bytes at every trust boundary."""
    _, digest = load_packet(packet_path)
    if digest != expected:
        raise RunError("spec_drift: packet digest changed")


def _receipt(
    run_id: str,
    packet: dict[str, Any],
    status: str,
    head: str,
    base: str,
    cost: float,
    producer_family: str,
    verifier_family: str,
    reason: str = "",
    duration: float = 0.0,
    forced_overrides: list[dict[str, Any]] | None = None,
    advisor_calls: int = 0,
) -> dict[str, Any]:
    """Build the three schema-shaped documents carried by every receipt."""
    return {
        "run_id": run_id,
        "status": status,
        "task_id": packet["task_id"],
        "packet_id": packet["packet_id"],
        "branch": packet["branch"],
        "head_sha": head,
        "base_sha": base,
        "reason": reason,
        "formula": {
            "formula_id": "formula-sling",
            "version": "0.3.0",
            "steps": [
                {
                    "id": "build",
                    "role": "builder",
                    "depends_on": [],
                    "requires_different_family_from": None,
                    "gate": "material",
                },
                {
                    "id": "verify",
                    "role": "verifier",
                    "depends_on": ["build"],
                    "requires_different_family_from": producer_family,
                    "gate": "operator",
                },
            ],
            "run_telemetry": {
                "run_id": run_id,
                "task_id": packet["task_id"],
                "recipe_tags": ["cli"],
                "steps_completed": 2 if status == "accepted" else 0,
                "steps_total": 2,
                "step_states": {
                    "build": "done" if head != base else "pending",
                    "verify": "done" if status == "accepted" else "pending",
                },
                "handoff_target": "dock",
                "work_duration_s": duration,
                "paid_cost_usd": cost,
                "notes_count": advisor_calls,
            },
        },
        **({"forced_overrides": forced_overrides} if forced_overrides else {}),
        "advisor_calls": advisor_calls,
        "gates": {
            "untrusted_input_airgap": True,
            "require_cross_family_verification": True,
            "producer_family": producer_family,
            "verifier_family": verifier_family,
            "reviewed_commit_sha": head,
            "human_gates": {
                "spend": True,
                "deploy": True,
                "external_send": True,
            },
            "max_daily_cost_usd": packet.get("max_daily_cost_usd", 0.0),
            "drydock": {
                "canary_passed": status == "accepted",
                "atomic_cutover": False,
                "rollback_ready": True,
            },
        },
    }


def _wrap(berth: Any, handle: Any, run_dir: Path, env_allow: Any = ()) -> Any:
    maker = getattr(berth, "wrapper", None)
    return maker(handle, run_dir, env_allow) if maker else None


def _run_advisor(
    advisor: dict[str, Any], run_dir: Path, worktree: Path, run_id: str,
    packet: dict[str, Any], round_number: int, feedback: str,
    diff_file: Path | None, base_sha: str,
) -> tuple[str, float]:
    """Ask an optional advisor while proving it did not alter the checkout."""
    prompt_path = run_dir / f"advisor-prompt-{round_number}.json"
    prompt_path.write_text(json.dumps({
        "packet": packet, "feedback": feedback, "round": round_number,
        "diff_file": str(diff_file) if diff_file else None,
    }, indent=2) + "\n", encoding="utf-8")
    before_status = git(worktree, "status", "--porcelain").stdout
    before_head = git(worktree, "rev-parse", "HEAD").stdout.strip()
    values = {"base_sha": base_sha, "head_sha": before_head, "branch": packet.get("branch", ""), "base_branch": packet.get("base_branch", "main"), "diff_file": str(diff_file or ""), "round": round_number, "run_id": run_id, "packet_id": packet.get("packet_id", "")}
    environment = scrubbed_env(allow=advisor.get("env_allow", []))
    environment.update({
        "SY_PROMPT_FILE": str(prompt_path), "SY_WORKTREE": str(worktree),
        "SY_RUN_ID": run_id, "SY_PACKET_ID": str(packet.get("packet_id", "")),
        "SY_ROUND": str(round_number), "SY_DIFF_FILE": str(diff_file or ""),
        "SY_BASE_SHA": base_sha, "SY_HEAD_SHA": before_head,
        "SY_BRANCH": str(packet.get("branch", "")),
        "SY_BASE_BRANCH": str(packet.get("base_branch", "main")),
    })
    try:
        result = subprocess.run(
            format_command(advisor["command"], {"prompt_file": prompt_path, "worktree": worktree, **values}),
            cwd=run_dir, env=environment, shell=False, capture_output=True,
            text=True, timeout=advisor["timeout_s"],
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise RunError(f"advisor_failed: {exc}") from exc
    after_status = git(worktree, "status", "--porcelain").stdout
    after_head = git(worktree, "rev-parse", "HEAD").stdout.strip()
    if before_status != after_status or after_status.strip() or before_head != after_head:
        raise RunError("advisor_mutated_worktree")
    if result.returncode:
        raise RunError("advisor_failed: " + (result.stderr.strip() or "adapter returned non-zero"))
    output = result.stdout + "\n" + result.stderr
    cost = parse_paid_cost(output)
    if cost is None:
        raise RunError("advisor paid_cost_usd is invalid")
    guidance = "\n".join(line for line in result.stdout.splitlines() if not line.lstrip().startswith("PAID_COST_USD:"))
    return guidance.strip(), cost


def _run_pre_outfit(
    packet: dict[str, Any], worktree: Path, round_number: int, wrap: Any = None
) -> str:
    environment = scrubbed_env()
    environment["SY_ROUND"] = str(round_number)
    proc_env = environment
    if wrap is not None:
        proc_env = {**environment, **{k: v for k, v in os.environ.items() if k in RUNTIME_ENV_ALLOW}}
    for command in packet["pre_outfit"]:
        argv = shlex.split(command) if isinstance(command, str) else command
        if not argv:
            raise RunError("pre_outfit command must not be empty")
        run_argv = wrap(argv, environment) if wrap is not None else argv
        result = subprocess.run(
            run_argv,
            cwd=worktree,
            env=proc_env,
            shell=False,
            capture_output=True,
            text=True,
            timeout=300,
        )
        if result.returncode:
            return result.stdout + result.stderr
    return ""


def _run_dock(command: list[str], worktree: Path, label: str, values: dict[str, Any]) -> str:
    if not command:
        raise RunError(f"dock {label} command is not configured")
    environment = os.environ.copy()
    for key, value in values.items():
        environment[f"SY_{key.upper()}"] = str(value)
    result = subprocess.run(
        format_command(command, values),
        cwd=worktree,
        env=environment,
        shell=False,
        capture_output=True,
        text=True,
        timeout=300,
    )
    if result.returncode:
        raise RunError(f"dock {label} failed: {result.stderr.strip()}")
    for line in result.stdout.splitlines():
        if line.startswith("PR_URL:"):
            return line.split(":", 1)[1].strip()
    return result.stdout.strip().splitlines()[-1] if result.stdout.strip() else ""


def run_formula(
    packet_path: str | Path,
    config_path: str | Path = "shipyard.toml",
    dock: str = "pr",
    dry_run: bool = False,
    force: bool = False,
    force_reason: str = "",
    keep_worktree: bool = False,
    config_allow_default: bool = True,
    deny_paths: list[str] | None = None,
) -> dict[str, Any]:
    """Execute a bounded builder/verifier voyage and optional dock."""
    if dock not in {"local", "pr", "merge"}:
        raise RunError("dock must be local, pr, or merge")
    root = Path.cwd()
    packet_file = Path(packet_path)
    started = time.monotonic()
    config = load_config(config_path, allow_default=config_allow_default)
    packet, digest = load_packet(packet_file)
    normalize_task_id(packet)
    packet.setdefault("base_branch", config["yard"]["base_branch"])
    errors = validate_material_readiness(packet)
    if errors:
        raise RunError("material_readiness: " + "; ".join(errors))

    builder = config["adapters"]["builder"]
    verifier = config["adapters"]["verifier"]
    if not builder["command"]:
        raise RunError("adapters.builder.command is empty")
    if not verifier["command"]:
        raise RunError("adapters.verifier.command is empty")
    producer_family = builder["family"].strip()
    verifier_family = verifier["family"].strip()
    if producer_family.lower() == verifier_family.lower():
        raise RunError("cross_family: builder and verifier families must differ")
    if dock in {"pr", "merge"} and not config["dock"]["pr_command"]:
        raise RunError("dock pr command is not configured")
    if dock == "merge" and not config["dock"]["merge_command"]:
        raise RunError("dock merge command is not configured")

    logbook = Logbook(root / ".shipyard")
    run_id = "run_" + uuid.uuid4().hex[:16]
    run_dir = root / ".shipyard" / "runs" / run_id
    try:
        berth = get_berth(config["lanes"]["backend"], root, config["lanes"].get("container"))
    except BerthError as exc:
        raise RunError(str(exc)) from exc
    worktree = root / ".shipyard" / "worktrees" / run_id
    forced = False
    forced_overrides: list[dict[str, Any]] = []
    reserved = False
    run_failed = False
    handle = None
    advisor_calls = 0
    total_cost = 0.0
    try:
        external_wip = run_wip_check(config["gates"]["wip_check_command"])
        try:
            wip = logbook.reserve_run(
                run_id, packet["task_id"], str(packet_file), packet["branch"],
                external_wip, config["gates"]["max_wip"], force and bool(force_reason.strip()),
            )
        except ValueError as exc:
            raise RunError(str(exc)) from exc
        reserved = True
        forced = wip >= config["gates"]["max_wip"]
        if forced:
            forced_overrides = [{"reason": force_reason.strip(), "wip_count": wip}]
        if forced:
            logbook.add_forced_override(run_id, force_reason.strip(), wip)
        write_projection(root / ".shipyard", run_id, "running")
        if dry_run:
            receipt = _receipt(run_id, packet, "dry_run", "0" * 40, "0" * 40, 0.0,
                               producer_family, verifier_family,
                               duration=round(max(0.0, time.monotonic() - started), 3),
                               forced_overrides=forced_overrides)
            logbook.update_run(run_id, "dry_run", receipt)
            return {
                "run_id": run_id,
                "status": "dry_run",
                "wip_count": wip,
                "forced": forced,
                "forced_overrides": forced_overrides,
                "formula": receipt["formula"],
            }

        run_dir.mkdir(parents=True, exist_ok=True)
        try:
            handle = berth.provision(run_id, packet["base_branch"], packet["branch"])
        except BerthError as exc:
            raise RunError(str(exc)) from exc
        base_sha = handle.base_sha
        feedback = ""
        advisor_pending = False
        previous_head: str | None = None
        final_receipt: dict[str, Any] | None = None

        for round_number in range(config["gates"]["max_revise"] + 1):
            _check_digest(packet_file, digest)
            if round_number > 0 and advisor_pending and config["adapters"]["advisor"]["command"]:
                diff_path = run_dir / f"diff-{round_number - 1}.patch"
                guidance, advisor_cost = _run_advisor(
                    config["adapters"]["advisor"], run_dir, worktree, run_id,
                    packet, round_number, feedback,
                    diff_path if diff_path.exists() else None, base_sha,
                )
                advisor_calls += 1
                total_cost += advisor_cost
                feedback = ("ADVISOR GUIDANCE:\n" + guidance + "\n\n" + feedback).strip()
                advisor_pending = False
            prompt = run_dir / f"builder-{round_number}.json"
            _prompt(prompt, packet, feedback)
            built = run_adapter(
                builder["command"],
                prompt_file=prompt,
                worktree=worktree,
                run_id=run_id,
                packet=packet,
                round_number=round_number,
                values={"base_sha": base_sha},
                env_allow=builder.get("env_allow", []),
                wrap=_wrap(berth, handle, run_dir, builder.get("env_allow", [])),
            )
            if built.returncode:
                raise RunError(
                    "builder_failed: "
                    + (built.stderr.strip() or "adapter returned non-zero")
                )
            _check_digest(packet_file, digest)
            if git(worktree, "status", "--porcelain").stdout.strip():
                raise RunError(
                    "unclean_worktree: builder left uncommitted changes; builder adapters must commit "
                    "their own changes on the task branch before exiting (see examples/adapters/README.md)"
                )
            current_ref = git(worktree, "symbolic-ref", "-q", "HEAD", check=False).stdout.strip()
            if current_ref != f"refs/heads/{packet['branch']}":
                raise RunError(
                    f"branch_mismatch: builder left checkout on {current_ref or 'detached HEAD'} instead of refs/heads/{packet['branch']}"
                )
            head = git(worktree, "rev-parse", "HEAD").stdout.strip()
            if head == base_sha:
                raise RunError("builder did not advance HEAD")
            if git(worktree, "merge-base", "--is-ancestor", base_sha, head, check=False).returncode != 0:
                raise RunError("head is not descended from base")
            if round_number > 0 and head == previous_head:
                raise RunError("builder did not advance HEAD on revision")
            previous_head = head
            builder_output = built.stdout + "\n" + built.stderr
            marker = parse_builder_commit(builder_output)
            if has_marker(builder_output, "BUILDER_COMMIT") and (
                not exact_commit(marker) or marker != head
            ):
                raise RunError("builder_commit mismatch")

            diff_path = run_dir / f"diff-{round_number}.patch"
            diff_path.write_text(
                git(worktree, "diff", "--no-ext-diff", "--no-textconv", f"{base_sha}..{head}").stdout,
                encoding="utf-8",
            )
            outfit_failure = _run_pre_outfit(packet, worktree, round_number, wrap=_wrap(berth, handle, run_dir))
            if outfit_failure:
                feedback = "PRE_OUTFIT FAILED:\n" + outfit_failure
                advisor_pending = True
                if round_number < config["gates"]["max_revise"]:
                    continue
                break

            changed = git(
                worktree,
                "-c",
                "core.quotepath=false",
                "diff",
                "--no-ext-diff",
                "--no-textconv",
                "--no-renames",
                "--name-only",
                f"{base_sha}..{head}",
            ).stdout.splitlines()
            if deny_paths:
                from .broker import _path_matches_deny

                for changed_file in changed:
                    for dp in deny_paths:
                        if _path_matches_deny(changed_file, dp):
                            raise RunError(
                                f"deny_paths_violation: changed file {changed_file!r} matches rudder.deny_paths ({dp!r})"
                            )
            diff_file = diff_path
            if config["gates"]["enforce_zone_scope"] and not zone_scope_ok(
                changed, packet["target_files"], False
            ):
                feedback = "ZONE SCOPE FAILED"
                continue

            _check_digest(packet_file, digest)
            logbook.update_run(run_id, "verifying")
            verified = run_adapter(
                verifier["command"],
                prompt_file=prompt,
                worktree=worktree,
                run_id=run_id,
                packet=packet,
                round_number=round_number,
                values={
                    "base_sha": base_sha,
                    "head_sha": head,
                    "diff_file": str(diff_file),
                },
                env_allow=verifier.get("env_allow", []),
                wrap=_wrap(berth, handle, run_dir, verifier.get("env_allow", [])),
            )
            verifier_output = verified.stdout + "\n" + verified.stderr
            if verified.returncode:
                feedback = "VERIFIER FAILED:\n" + verifier_output
                if round_number >= config["gates"]["max_revise"]:
                    break
                continue
            verdict = parse_operator_verdict(verifier_output)
            reviewed = parse_reviewed_commit(verifier_output)
            if not exact_commit(reviewed) or reviewed != head:
                raise RunError("reviewed_commit mismatch")
            if verdict == "REVISE":
                feedback = "VERIFIER REVISE:\n" + verifier_output
                advisor_pending = True
                continue
            if verdict != "ACCEPT":
                raise RunError("operator_verdict missing or invalid")
            cost = parse_paid_cost(verifier_output)
            if cost is None:
                raise RunError("paid_cost_usd missing or invalid")
            _check_digest(packet_file, digest)
            total_cost += cost
            final_receipt = _receipt(
                run_id,
                packet,
                "accepted",
                head,
                base_sha,
                total_cost,
                producer_family,
                verifier_family,
                duration=round(max(0.0, time.monotonic() - started), 3),
                forced_overrides=forced_overrides,
                advisor_calls=advisor_calls,
            )
            break

        if final_receipt is None:
            head = git(worktree, "rev-parse", "HEAD").stdout.strip()
            final_receipt = _receipt(
                run_id,
                packet,
                "scrapped",
                head,
                base_sha,
                total_cost,
                producer_family,
                verifier_family,
                "scrap_and_rebrief",
                duration=round(max(0.0, time.monotonic() - started), 3),
                forced_overrides=forced_overrides,
                advisor_calls=advisor_calls,
            )
            logbook.commit_memory(
                packet["packet_id"],
                "lesson",
                f"lesson-{run_id}",
                "Bounded revision rounds were exhausted; rebrief the order.",
            )

        if final_receipt["status"] == "accepted" and dock in {"pr", "merge"}:
            _check_digest(packet_file, digest)
            if git(worktree, "status", "--porcelain").stdout.strip():
                raise RunError("unclean_worktree: before dock")
            current_head = git(worktree, "rev-parse", "HEAD").stdout.strip()
            if current_head != final_receipt["head_sha"]:
                raise RunError("reviewed_commit mismatch before dock")
            if dock == "merge":
                dock_values = {"branch": packet["branch"], "base_branch": packet["base_branch"], "base_sha": final_receipt["base_sha"], "head_sha": final_receipt["head_sha"], "title": packet.get("title", packet["objective"]), "body_file": str(run_dir / "body.md"), "pr_url": "", "run_id": run_id, "packet_id": packet["packet_id"]}
                (run_dir / "body.md").write_text(packet["objective"] + "\n", encoding="utf-8")
                pr_url = _run_dock(config["dock"]["pr_command"], worktree, "pr", dock_values)
                final_receipt["pr_url"] = pr_url
                _check_digest(packet_file, digest)
                if git(worktree, "status", "--porcelain").stdout.strip():
                    raise RunError("unclean_worktree: before merge dock")
                merged_head = git(worktree, "rev-parse", "HEAD").stdout.strip()
                if merged_head != final_receipt["head_sha"]:
                    raise RunError("reviewed_commit mismatch before merge")
                dock_values["pr_url"] = pr_url
                _run_dock(config["dock"]["merge_command"], worktree, "merge", dock_values)
            else:
                (run_dir / "body.md").write_text(packet["objective"] + "\n", encoding="utf-8")
                final_receipt["pr_url"] = _run_dock(
                    config["dock"]["pr_command"], worktree, "pr", {"branch": packet["branch"], "base_branch": packet["base_branch"], "base_sha": final_receipt["base_sha"], "head_sha": final_receipt["head_sha"], "title": packet.get("title", packet["objective"]), "body_file": str(run_dir / "body.md"), "pr_url": "", "run_id": run_id, "packet_id": packet["packet_id"]}
                )

        if handle is not None:
            active_handle = handle
            handle = None
            try:
                berth.teardown(active_handle, keep=keep_worktree, failed=False)
            except BerthError as exc:
                raise RunError(str(exc)) from exc

        final_receipt["memory_record"] = logbook.commit_memory(
            packet["packet_id"],
            "receipt",
            f"receipt-{run_id}",
            final_receipt,
        )
        run_dir.mkdir(parents=True, exist_ok=True)
        (run_dir / "receipt.json").write_text(
            json.dumps(final_receipt, indent=2) + "\n", encoding="utf-8"
        )
        logbook.update_run(run_id, final_receipt["status"], final_receipt)
        write_projection(root / ".shipyard", run_id, final_receipt["status"], "complete", 0 if final_receipt["status"] == "accepted" else 1)
        return final_receipt
    except Exception as exc:
        run_failed = True
        failure_head = (
            git(worktree, "rev-parse", "HEAD", check=False).stdout.strip() or "0" * 40
            if worktree.exists()
            else "0" * 40
        )
        failure_reason = str(exc)
        raise_exc: Exception = exc
        if handle is not None:
            active_handle = handle
            handle = None
            try:
                berth.teardown(active_handle, keep=keep_worktree, failed=True)
            except BerthError as td_exc:
                failure_reason = f"{exc}; {td_exc}"
                raise_exc = RunError(failure_reason)
        if reserved and logbook.db:
            try:
                run_dir.mkdir(parents=True, exist_ok=True)
                failure = _receipt(
                    run_id, packet, "failed",
                    failure_head,
                    locals().get("base_sha", "0" * 40), total_cost,
                    producer_family, verifier_family, failure_reason,
                    round(max(0.0, time.monotonic() - started), 3), forced_overrides,
                    advisor_calls,
                )
                failure["reason"] = failure_reason
                (run_dir / "receipt.json").write_text(
                    json.dumps(failure, indent=2) + "\n", encoding="utf-8"
                )
                logbook.update_run(run_id, "failed", failure)
                write_projection(root / ".shipyard", run_id, "failed", "partial", 1)
            except sqlite3.Error:
                pass
        if raise_exc is exc:
            raise
        raise raise_exc from exc
    finally:
        try:
            if handle is not None:
                berth.teardown(handle, keep=keep_worktree, failed=run_failed)
        finally:
            logbook.close()
