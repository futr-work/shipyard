"""Atomic projection.v1 snapshots."""

from __future__ import annotations

import json
import os
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


def write_projection(root: str | Path, run_id: str, status: str, coverage_status: str = "complete", error_count: int = 0) -> dict[str, Any]:
    """Write a schema-shaped read-only projection atomically."""
    target_dir = Path(root) / "projections"
    target_dir.mkdir(parents=True, exist_ok=True)
    projection = {"schema_version": "projection.v1", "observed_at": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"), "spaces": [{"id": "yard", "kind": "yard"}], "entities": [{"id": run_id, "kind": "voyage", "status": status}], "conduits": [{"from": "builder", "to": "verifier", "kind": "review"}], "pulses": [{"run_id": run_id, "status": status}], "coverage": {"status": coverage_status, "record_count": 1, "error_count": max(0, error_count), "gaps": []}}
    temp = target_dir / f".latest.{os.getpid()}.{uuid.uuid4().hex}.tmp"
    temp.write_text(json.dumps(projection, indent=2) + "\n", encoding="utf-8")
    os.replace(temp, target_dir / "latest.json")
    return projection


REQUIRED = ("schema_version", "observed_at", "spaces", "entities", "conduits", "pulses", "coverage")
COVERAGE_KEYS = {"status", "record_count", "error_count", "gaps"}
FAILED = {"failed", "rejected", "error", "aborted"}


def validate_projection(doc: dict[str, Any]) -> list[str]:
    """Return projection.v1 shape errors (empty when valid)."""
    errors = [f"missing {key}" for key in REQUIRED if key not in doc]
    if errors:
        return errors
    if doc["schema_version"] != "projection.v1":
        errors.append("schema_version must be projection.v1")
    for key in ("spaces", "entities", "conduits", "pulses"):
        if not isinstance(doc[key], list) or not all(isinstance(i, dict) for i in doc[key]):
            errors.append(f"{key} must be an array of objects")
    cov = doc["coverage"]
    if not isinstance(cov, dict) or set(cov) != COVERAGE_KEYS:
        errors.append("coverage must have exactly status, record_count, error_count, gaps")
    elif cov["status"] not in ("complete", "partial", "unavailable") or not all(isinstance(cov[k], int) and cov[k] >= 0 for k in ("record_count", "error_count")) or not isinstance(cov["gaps"], list):
        errors.append("coverage values invalid")
    extra = set(doc) - set(REQUIRED)
    if extra:
        errors.append(f"unexpected keys: {sorted(extra)}")
    return errors


def build_projection(runs: list[dict[str, Any]], observed_at: str | None = None) -> dict[str, Any]:
    """Build a deterministic projection.v1 document from logbook run rows (newest first)."""
    observed = observed_at or datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
    ordered = sorted(runs, key=lambda r: (r["created_at"], r["run_id"]))
    entities = [{"id": r["run_id"], "kind": "voyage", "status": r["status"], "task_id": r["task_id"], "branch": r["branch"]} for r in ordered]
    pulses = [{"run_id": r["run_id"], "status": r["status"], "at": r["updated_at"]} for r in ordered]
    errors = sum(1 for r in ordered if r["status"] in FAILED)
    doc = {"schema_version": "projection.v1", "observed_at": observed, "spaces": [{"id": "yard", "kind": "yard"}], "entities": entities,
           "conduits": [{"from": "builder", "to": "verifier", "kind": "review"}], "pulses": pulses,
           "coverage": {"status": "complete" if ordered else "partial", "record_count": len(entities), "error_count": errors, "gaps": [] if ordered else ["no runs recorded"]}}
    problems = validate_projection(doc)
    if problems:
        raise ValueError("invalid projection: " + "; ".join(problems))
    return doc


def export_projection(runs: list[dict[str, Any]], out: str | Path | None = None, observed_at: str | None = None) -> dict[str, Any]:
    doc = build_projection(runs, observed_at)
    if out is not None:
        target = Path(out)
        target.parent.mkdir(parents=True, exist_ok=True)
        temp = target.with_name(f".{target.name}.{os.getpid()}.{uuid.uuid4().hex}.tmp")
        temp.write_text(json.dumps(doc, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        os.replace(temp, target)
    return doc


RADAR_KEYS = ("signal_id", "source_kind", "observed_at", "score", "multiplier", "severity", "summary", "target_node_id", "suggested_formula", "untrusted_data")
SEVERITIES = {"info", "notice", "warning", "critical"}
TERMINAL = {"accepted", "failed", "rejected", "error", "aborted", "dry_run"}


def validate_radar(record: dict[str, Any]) -> list[str]:
    """Return radar.v1 shape errors for one record."""
    errors = [f"missing {k}" for k in RADAR_KEYS if k not in record]
    if errors:
        return errors
    if set(record) - set(RADAR_KEYS):
        errors.append("unexpected keys")
    for k in ("signal_id", "source_kind", "summary", "target_node_id", "suggested_formula", "observed_at"):
        if not isinstance(record[k], str) or not record[k]:
            errors.append(f"{k} must be a non-empty string")
    for k in ("score", "multiplier"):
        if isinstance(record[k], bool) or not isinstance(record[k], (int, float)):
            errors.append(f"{k} must be a number")
    if record["severity"] not in SEVERITIES:
        errors.append("severity invalid")
    if record["untrusted_data"] is not True:
        errors.append("untrusted_data must be true")
    return errors


def radar_records(memory: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Extract valid radar.v1 records from logbook memory rows; invalid ones are skipped."""
    out = [m["content"] for m in memory if str(m.get("scope", "")).startswith("radar:") and isinstance(m.get("content"), dict) and not validate_radar(m["content"])]
    return sorted(out, key=lambda r: (r["observed_at"], r["signal_id"], r["target_node_id"]))


def wake_course(runs: list[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    """Wake = finished voyages (where we've been); course = in-flight voyages (where we're going)."""
    ordered = sorted(runs, key=lambda r: (r["created_at"], r["run_id"]))
    def view(r): return {"run_id": r["run_id"], "task_id": r["task_id"], "branch": r["branch"], "status": r["status"], "updated_at": r["updated_at"]}
    return {"wake": [view(r) for r in ordered if r["status"] in TERMINAL], "course": [view(r) for r in ordered if r["status"] not in TERMINAL]}


def wake_course_document(kind: str, runs: list[dict[str, Any]], observed_at: str | None = None) -> dict[str, Any]:
    """Versioned wake.v1 / course.v1 envelope around wake_course() views."""
    observed = observed_at or datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
    return {"schema_version": f"{kind}.v1", "observed_at": observed, "voyages": wake_course(runs)[kind]}
