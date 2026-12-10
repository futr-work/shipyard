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
