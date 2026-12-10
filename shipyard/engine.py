"""Bounded builder, outfit, verifier, and dock execution."""

from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import uuid
from pathlib import Path
from typing import Any

from .adapters import run_adapter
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
from .logbook import Logbook
from .packet import load_packet, normalize_task_id, validate_material_readiness
from .projection import write_projection


class RunError(Exception):
    """Expected fail-closed Formula error."""


def git(
    root: Path, *args: str, check: bool = True
) -> subprocess.CompletedProcess[str]:
    """Run git without a shell in the selected checkout."""
    return subprocess.run(
        ["git", *args],
        cwd=root,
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
            "version": "0.2.0",
            "steps": [
                {
                    "id": "build",
                    "role": "builder",
                    "depends_on": [],
                    "requires_different_family_from": verifier_family,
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
                "work_duration_s": 0.0,
                "paid_cost_usd": cost,
                "notes_count": 0,
            },
        },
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


def _run_pre_outfit(
    packet: dict[str, Any], worktree: Path, round_number: int
) -> str:
    environment = os.environ.copy()
    environment["SY_ROUND"] = str(round_number)
    for command in packet["pre_outfit"]:
        argv = ["/bin/sh", "-c", command] if isinstance(command, str) else command
        result = subprocess.run(
            argv,
            cwd=worktree,
            env=environment,
            shell=False,
            capture_output=True,
            text=True,
            timeout=300,
        )
        if result.returncode:
            return result.stdout + result.stderr
    return ""


def _run_dock(command: list[str], worktree: Path, label: str) -> str:
    if not command:
        raise RunError(f"dock {label} command is not configured")
    result = subprocess.run(
        command,
        cwd=worktree,
        shell=False,
        capture_output=True,
        text=True,
        timeout=300,
    )
    if result.returncode:
        raise RunError(f"dock {label} failed: {result.stderr.strip()}")
    return result.stdout.strip().splitlines()[-1] if result.stdout.strip() else ""


def run_formula(
    packet_path: str | Path,
    config_path: str | Path = "shipyard.toml",
    dock: str = "pr",
    dry_run: bool = False,
    force: bool = False,
    force_reason: str = "",
    keep_worktree: bool = False,
) -> dict[str, Any]:
    """Execute a bounded builder/verifier voyage and optional dock."""
    if dock not in {"local", "pr", "merge"}:
        raise RunError("dock must be local, pr, or merge")
    root = Path.cwd()
    packet_file = Path(packet_path)
    config = load_config(config_path)
    packet, digest = load_packet(packet_file)
    normalize_task_id(packet)
    packet.setdefault("base_branch", config["yard"]["base_branch"])
    errors = validate_material_readiness(packet)
    if errors:
        raise RunError("material_readiness: " + "; ".join(errors))

    builder = config["adapters"]["builder"]
    verifier = config["adapters"]["verifier"]
    producer_family = builder["family"].strip()
    verifier_family = verifier["family"].strip()
    if producer_family.lower() == verifier_family.lower():
        raise RunError("cross_family: builder and verifier families must differ")

    logbook = Logbook(root / ".shipyard")
    run_id = "run_" + uuid.uuid4().hex[:16]
    run_dir = root / ".shipyard" / "runs" / run_id
    worktree = root / ".shipyard" / "worktrees" / run_id
    forced = False
    try:
        wip = logbook.active_count() + run_wip_check(
            config["gates"]["wip_check_command"]
        )
        if wip >= config["gates"]["max_wip"]:
            if not (force and force_reason.strip()):
                raise RunError("wip_cap: active work exceeds configured maximum")
            forced = True

        logbook.create_run(run_id, packet["task_id"], str(packet_file), packet["branch"])
        if forced:
            logbook.add_forced_override(run_id, force_reason.strip(), wip)
        write_projection(root / ".shipyard", run_id, "running")
        if dry_run:
            logbook.update_run(run_id, "dry_run")
            return {
                "run_id": run_id,
                "status": "dry_run",
                "wip_count": wip,
                "forced": forced,
            }

        run_dir.mkdir(parents=True, exist_ok=True)
        worktree.parent.mkdir(parents=True, exist_ok=True)
        if git(
            root,
            "show-ref",
            "--verify",
            "--quiet",
            f"refs/heads/{packet['branch']}",
            check=False,
        ).returncode == 0:
            raise RunError("branch already exists")
        git(root, "worktree", "add", "-b", packet["branch"], str(worktree), packet["base_branch"])
        base_sha = git(worktree, "rev-parse", "HEAD").stdout.strip()
        feedback = ""
        final_receipt: dict[str, Any] | None = None

        for round_number in range(config["gates"]["max_revise"] + 1):
            _check_digest(packet_file, digest)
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
            )
            if built.returncode:
                raise RunError(
                    "builder_failed: "
                    + (built.stderr.strip() or "adapter returned non-zero")
                )
            _check_digest(packet_file, digest)
            if git(worktree, "status", "--porcelain").stdout.strip():
                raise RunError("unclean_worktree: builder left uncommitted changes")
            head = git(worktree, "rev-parse", "HEAD").stdout.strip()
            if head == base_sha:
                raise RunError("builder did not advance HEAD")
            builder_output = built.stdout + "\n" + built.stderr
            marker = parse_builder_commit(builder_output)
            if has_marker(builder_output, "BUILDER_COMMIT") and (
                not exact_commit(marker) or marker != head
            ):
                raise RunError("builder_commit mismatch")

            outfit_failure = _run_pre_outfit(packet, worktree, round_number)
            if outfit_failure:
                feedback = "PRE_OUTFIT FAILED:\n" + outfit_failure
                if round_number < config["gates"]["max_revise"]:
                    continue
                break

            diff = git(worktree, "diff", f"{base_sha}..{head}").stdout
            diff_file = run_dir / f"diff-{round_number}.patch"
            diff_file.write_text(diff, encoding="utf-8")
            if config["gates"]["enforce_zone_scope"] and not zone_scope_ok(
                diff, config["gates"]["zone_paths"]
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
                continue
            if verdict != "ACCEPT":
                raise RunError("operator_verdict missing or invalid")
            if not has_paid_cost_marker(verifier_output):
                raise RunError("paid_cost_usd missing or invalid")
            cost = parse_paid_cost(verifier_output)
            if cost is None:
                raise RunError("paid_cost_usd missing or invalid")
            _check_digest(packet_file, digest)
            final_receipt = _receipt(
                run_id,
                packet,
                "accepted",
                head,
                base_sha,
                cost,
                producer_family,
                verifier_family,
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
                0.0,
                producer_family,
                verifier_family,
                "scrap_and_rebrief",
            )
            logbook.commit_memory(
                packet["packet_id"],
                "lesson",
                f"lesson-{run_id}",
                "Bounded revision rounds were exhausted; rebrief the order.",
            )

        if forced:
            final_receipt["forced_overrides"] = [
                {"reason": force_reason.strip(), "wip_count": wip}
            ]

        if final_receipt["status"] == "accepted" and dock in {"pr", "merge"}:
            _check_digest(packet_file, digest)
            current_head = git(worktree, "rev-parse", "HEAD").stdout.strip()
            if current_head != final_receipt["head_sha"]:
                raise RunError("reviewed_commit mismatch before dock")
            if dock == "merge":
                pr_url = _run_dock(config["dock"]["pr_command"], worktree, "pr")
                final_receipt["pr_url"] = pr_url
                _check_digest(packet_file, digest)
                merged_head = git(worktree, "rev-parse", "HEAD").stdout.strip()
                if merged_head != final_receipt["head_sha"]:
                    raise RunError("reviewed_commit mismatch before merge")
                _run_dock(config["dock"]["merge_command"], worktree, "merge")
            else:
                final_receipt["pr_url"] = _run_dock(
                    config["dock"]["pr_command"], worktree, "pr"
                )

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
        write_projection(root / ".shipyard", run_id, final_receipt["status"])
        return final_receipt
    except Exception as exc:
        if logbook.db:
            try:
                run_dir.mkdir(parents=True, exist_ok=True)
                failure = {
                    "run_id": run_id,
                    "status": "failed",
                    "reason": str(exc),
                    "task_id": packet.get("task_id", ""),
                }
                (run_dir / "receipt.json").write_text(
                    json.dumps(failure, indent=2) + "\n", encoding="utf-8"
                )
                logbook.update_run(run_id, "failed", failure)
                write_projection(root / ".shipyard", run_id, "failed", "partial")
            except sqlite3.Error:
                pass
        raise
    finally:
        if worktree.exists() and not keep_worktree:
            subprocess.run(
                ["git", "worktree", "remove", "--force", str(worktree)],
                cwd=root,
                check=False,
                capture_output=True,
                text=True,
            )
        logbook.close()
