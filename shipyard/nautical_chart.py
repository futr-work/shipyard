"""Read-only Nautical Chart ('Open Ocean') GeoJSON renderer over Bridge snapshots."""

from __future__ import annotations

import math
from datetime import datetime, timezone
from typing import Any

from .projection import validate_projection, validate_radar

CHART_SCHEMA_VERSION = "nautical-chart.v1"
CHART_LAYERS = ("harbor", "wake", "course", "hazard", "brain_lens")
MAX_LAYER_ITEMS = 25
SEVERITY_RANK = {"critical": 4, "warning": 3, "notice": 2, "info": 1}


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
    """Transform a read-only Bridge snapshot into a bounded GeoJSON FeatureCollection."""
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
    seen_ids: set[str] = set()
    dropped_signals = 0
    truncated: dict[str, int] = {}

    def _unique_id(base: str) -> str:
        if base not in seen_ids:
            seen_ids.add(base)
            return base
        n = 2
        while f"{base}#{n}" in seen_ids:
            n += 1
        uid = f"{base}#{n}"
        seen_ids.add(uid)
        return uid

    # 1. Harbor & Drydock anchor nodes
    wip_active = snapshot.get("wip_active", 0)
    max_wip = snapshot.get("max_wip", 4)
    spaces = sorted(projection.get("spaces", []), key=lambda s: str(s.get("id", "")))
    if len(spaces) > MAX_LAYER_ITEMS:
        truncated["harbor"] = len(spaces) - MAX_LAYER_ITEMS
    for idx, space in enumerate(spaces[:MAX_LAYER_ITEMS]):
        sid = str(space.get("id", f"space-{idx}"))
        features.append(_feature(
            _unique_id(f"harbor:{sid}"),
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
    wake_all = [r for r in (wake_course.get("wake", []) if isinstance(wake_course, dict) else []) if isinstance(r, dict)]
    if len(wake_all) > MAX_LAYER_ITEMS:
        truncated["wake"] = len(wake_all) - MAX_LAYER_ITEMS
    wake_coords: list[list[float]] = []
    for idx, row in enumerate(wake_all[:MAX_LAYER_ITEMS]):
        pt = _finite_coord(-2.0 * (idx + 1), -1.0 - 0.5 * idx)
        wake_coords.append(pt)
        features.append(_feature(
            _unique_id(f"wake:{row.get('run_id', idx)}"),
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
            _unique_id("wake:trail"),
            "wake",
            "LineString",
            wake_coords,
            {"line_style": "solid", "count": len(wake_coords)},
        ))

    # 3. Course & Waypoints (dashed bearing ahead: in-flight voyages)
    course_all = [r for r in (wake_course.get("course", []) if isinstance(wake_course, dict) else []) if isinstance(r, dict)]
    if len(course_all) > MAX_LAYER_ITEMS:
        truncated["course"] = len(course_all) - MAX_LAYER_ITEMS
    course_pts: list[list[float]] = []
    for idx, row in enumerate(course_all[:MAX_LAYER_ITEMS]):
        pt = _finite_coord(2.0 * (idx + 1), 1.0 + 0.5 * idx)
        course_pts.append(pt)
        features.append(_feature(
            _unique_id(f"course:{row.get('run_id', idx)}"),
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
    if course_pts:
        features.append(_feature(
            _unique_id("course:bearing"),
            "course",
            "LineString",
            [[0.0, 0.0]] + course_pts,
            {"line_style": "dashed", "count": len(course_pts)},
        ))

    # 4. Currents & Hazards (radar.v1 untrusted signals — skip malformed/non-finite rows individually)
    radar_rows = snapshot.get("radar", [])
    valid_hazards: list[tuple[dict[str, Any], float]] = []
    if isinstance(radar_rows, list):
        for sig in radar_rows:
            if not isinstance(sig, dict) or validate_radar(sig):
                dropped_signals += 1
                continue
            try:
                score = float(sig["score"])
            except (TypeError, ValueError, OverflowError):
                dropped_signals += 1
                continue
            if not math.isfinite(score):
                dropped_signals += 1
                continue
            valid_hazards.append((sig, score))

    valid_hazards.sort(key=lambda item: (-SEVERITY_RANK.get(item[0]["severity"], 0), -item[1], str(item[0]["signal_id"])))
    if len(valid_hazards) > MAX_LAYER_ITEMS:
        truncated["hazard"] = len(valid_hazards) - MAX_LAYER_ITEMS
    for idx, (sig, score) in enumerate(valid_hazards[:MAX_LAYER_ITEMS]):
        pt = _finite_coord(1.5 + idx * 1.25, -2.5 - 0.4 * idx)
        features.append(_feature(
            _unique_id(f"hazard:{sig['signal_id']}"),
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
            _unique_id("brain_lens:logbook"),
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
        "dropped_signals": dropped_signals,
        "truncated": truncated,
        "features": features,
    }


def _valid_coord_pair(coord: Any) -> bool:
    if not isinstance(coord, list) or len(coord) != 2:
        return False
    for v in coord:
        if isinstance(v, bool):
            return False
        if isinstance(v, int):
            continue
        if not isinstance(v, float) or not math.isfinite(v):
            return False
    return True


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
    seen_ids: set[str] = set()
    for idx, feat in enumerate(features):
        if not isinstance(feat, dict) or feat.get("type") != "Feature":
            errors.append(f"features[{idx}] must be a GeoJSON Feature")
            continue
        fid = feat.get("id")
        if not isinstance(fid, str) or not fid:
            errors.append(f"features[{idx}].id must be a non-empty string")
        elif fid in seen_ids:
            errors.append(f"features[{idx}].id duplicate: {fid}")
        else:
            seen_ids.add(fid)
        props = feat.get("properties")
        if not isinstance(props, dict) or props.get("layer") not in CHART_LAYERS:
            errors.append(f"features[{idx}].properties.layer invalid")
        geom = feat.get("geometry")
        if not isinstance(geom, dict):
            errors.append(f"features[{idx}].geometry must be an object")
            continue
        gtype, coords = geom.get("type"), geom.get("coordinates")
        if gtype == "Point":
            if not _valid_coord_pair(coords):
                errors.append(f"features[{idx}].geometry.coordinates invalid Point")
        elif gtype == "LineString":
            if not isinstance(coords, list) or len(coords) < 2 or not all(_valid_coord_pair(c) for c in coords):
                errors.append(f"features[{idx}].geometry.coordinates invalid LineString")
        else:
            errors.append(f"features[{idx}].geometry.type unsupported")
    return errors
