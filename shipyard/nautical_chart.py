"""Read-only Nautical Chart ('Open Ocean') GeoJSON renderer over projection.v1."""

from __future__ import annotations

import math
from datetime import datetime, timezone
from typing import Any

from .projection import validate_projection, validate_radar

CHART_SCHEMA_VERSION = "nautical-chart.v1"
CHART_LAYERS = ("harbor", "wake", "course", "hazard", "brain_lens")


def _finite_coord(lon: float, lat: float) -> list[float]:
    if not (math.isfinite(lon) and math.isfinite(lat)):
        raise ValueError("chart coordinates must be finite")
    return [round(lon, 6), round(lat, 6)]


def _feature(
    fid: str,
    layer: str,
    geom_type: str,
    coordinates: Any,
    properties: dict[str, Any],
) -> dict[str, Any]:
    props = dict(properties)
    props["layer"] = layer
    return {
        "type": "Feature",
        "id": fid,
        "geometry": {"type": geom_type, "coordinates": coordinates},
        "properties": props,
    }


def build_nautical_chart(
    snapshot: dict[str, Any],
    *,
    observed_at: str | None = None,
) -> dict[str, Any]:
    """Transform a read-only Bridge snapshot into a deterministic GeoJSON FeatureCollection."""
    if not isinstance(snapshot, dict):
        raise ValueError("snapshot must be an object")
    projection = snapshot.get("projection")
    if not isinstance(projection, dict):
        raise ValueError("snapshot.projection must be an object")
    proj_errors = validate_projection(projection)
    if proj_errors:
        raise ValueError("invalid projection.v1: " + "; ".join(proj_errors))

    observed = observed_at or projection.get("observed_at") or datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
    features: list[dict[str, Any]] = []

    # 1. Harbor & Drydock anchor nodes
    wip_active = snapshot.get("wip_active", 0)
    max_wip = snapshot.get("max_wip", 4)
    spaces = sorted(projection.get("spaces", []), key=lambda s: str(s.get("id", "")))
    for idx, space in enumerate(spaces):
        sid = str(space.get("id", f"space-{idx}"))
        features.append(_feature(
            f"harbor:{sid}",
            "harbor",
            "Point",
            _finite_coord(0.0 + idx * 2.0, 0.0),
            {
                "kind": space.get("kind", "yard"),
                "label": sid,
                "wip_active": wip_active,
                "max_wip": max_wip,
                "s52_symbol": "HRBARE",
            },
        ))

    # 2. Wake (solid trail behind: finished voyages)
    wake_course = snapshot.get("wake_course", {})
    wake_rows = wake_course.get("wake", []) if isinstance(wake_course, dict) else []
    wake_coords: list[list[float]] = []
    for idx, row in enumerate(wake_rows):
        if not isinstance(row, dict):
            continue
        pt = _finite_coord(-2.0 * (idx + 1), -1.0 - 0.5 * idx)
        wake_coords.append(pt)
        features.append(_feature(
            f"wake:{row.get('run_id', idx)}",
            "wake",
            "Point",
            pt,
            {
                "run_id": row.get("run_id", ""),
                "task_id": row.get("task_id", ""),
                "branch": row.get("branch", ""),
                "status": row.get("status", ""),
                "updated_at": row.get("updated_at", ""),
                "s52_symbol": "WAKMRK",
            },
        ))
    if len(wake_coords) >= 2:
        features.append(_feature(
            "wake:trail",
            "wake",
            "LineString",
            wake_coords,
            {"line_style": "solid", "count": len(wake_coords)},
        ))

    # 3. Course & Waypoints (dashed bearing ahead: in-flight voyages)
    course_rows = wake_course.get("course", []) if isinstance(wake_course, dict) else []
    course_coords: list[list[float]] = [[0.0, 0.0]] if course_rows else []
    for idx, row in enumerate(course_rows):
        if not isinstance(row, dict):
            continue
        pt = _finite_coord(2.0 * (idx + 1), 1.0 + 0.5 * idx)
        course_coords.append(pt)
        features.append(_feature(
            f"course:{row.get('run_id', idx)}",
            "course",
            "Point",
            pt,
            {
                "run_id": row.get("run_id", ""),
                "task_id": row.get("task_id", ""),
                "branch": row.get("branch", ""),
                "status": row.get("status", ""),
                "updated_at": row.get("updated_at", ""),
                "s52_symbol": "WAYPNT",
            },
        ))
    if len(course_coords) >= 2:
        features.append(_feature(
            "course:bearing",
            "course",
            "LineString",
            course_coords,
            {"line_style": "dashed", "count": len(course_rows)},
        ))

    # 4. Currents & Hazards (radar.v1 untrusted signals)
    radar_rows = snapshot.get("radar", [])
    if isinstance(radar_rows, list):
        for idx, sig in enumerate(radar_rows):
            if not isinstance(sig, dict) or validate_radar(sig):
                continue
            score = float(sig["score"])
            if not math.isfinite(score):
                raise ValueError("radar signal score must be finite")
            pt = _finite_coord(1.5 + idx * 1.25, -2.5 - 0.4 * idx)
            features.append(_feature(
                f"hazard:{sig['signal_id']}",
                "hazard",
                "Point",
                pt,
                {
                    "signal_id": sig["signal_id"],
                    "severity": sig["severity"],
                    "score": score,
                    "summary": sig["summary"],
                    "target_node_id": sig["target_node_id"],
                    "untrusted_data": True,
                    "s52_symbol": "OBSTRN",
                },
            ))

    # 5. Compact 2-Layer Brain Lens (Memory / Logbook harbor sector)
    stats = snapshot.get("stats", {})
    if isinstance(stats, dict):
        features.append(_feature(
            "brain_lens:logbook",
            "brain_lens",
            "Point",
            _finite_coord(-1.5, 2.0),
            {
                "label": "Memory / Logbook",
                "stats": stats,
                "s52_symbol": "BRAIN",
            },
        ))

    return {
        "type": "FeatureCollection",
        "schema_version": CHART_SCHEMA_VERSION,
        "projection_schema": projection["schema_version"],
        "authority": "read_only",
        "observed_at": observed,
        "layers": list(CHART_LAYERS),
        "features": features,
    }


def validate_nautical_chart(doc: dict[str, Any]) -> list[str]:
    """Return nautical-chart.v1 GeoJSON shape errors (empty when valid)."""
    errors: list[str] = []
    if not isinstance(doc, dict):
        return ["chart must be an object"]
    if doc.get("type") != "FeatureCollection":
        errors.append("type must be FeatureCollection")
    if doc.get("schema_version") != CHART_SCHEMA_VERSION:
        errors.append(f"schema_version must be {CHART_SCHEMA_VERSION}")
    if doc.get("authority") != "read_only":
        errors.append("authority must be read_only")
    features = doc.get("features")
    if not isinstance(features, list):
        errors.append("features must be a list")
        return errors
    for idx, feat in enumerate(features):
        if not isinstance(feat, dict) or feat.get("type") != "Feature":
            errors.append(f"features[{idx}] must be a GeoJSON Feature")
            continue
        props = feat.get("properties")
        if not isinstance(props, dict) or props.get("layer") not in CHART_LAYERS:
            errors.append(f"features[{idx}].properties.layer invalid")
    return errors
