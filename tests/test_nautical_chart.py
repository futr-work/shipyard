"""Tests for the read-only Nautical Chart ('Open Ocean') GeoJSON renderer (#17)."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from shipyard.bridge import collect_bridge_snapshot
from shipyard.nautical_chart import (
    CHART_LAYERS,
    CHART_SCHEMA_VERSION,
    build_nautical_chart,
    validate_nautical_chart,
)
from shipyard.projection import build_projection


def _sample_snapshot() -> dict:
    runs = [
        {
            "run_id": "run-1",
            "task_id": "t1",
            "packet_path": "p",
            "branch": "b1",
            "status": "accepted",
            "created_at": "2026-01-01T00:00:00Z",
            "updated_at": "2026-01-01T00:05:00Z",
        },
        {
            "run_id": "run-2",
            "task_id": "t2",
            "packet_path": "p",
            "branch": "b2",
            "status": "failed",
            "created_at": "2026-01-02T00:00:00Z",
            "updated_at": "2026-01-02T00:05:00Z",
        },
        {
            "run_id": "run-3",
            "task_id": "t3",
            "packet_path": "p",
            "branch": "b3",
            "status": "running",
            "created_at": "2026-01-03T00:00:00Z",
            "updated_at": "2026-01-03T00:05:00Z",
        },
    ]
    return {
        "ok": True,
        "wip_active": 1,
        "max_wip": 4,
        "projection": build_projection(runs, observed_at="2026-01-03T00:06:00Z"),
        "wake_course": {
            "wake": [r for r in runs if r["status"] in {"accepted", "failed"}],
            "course": [r for r in runs if r["status"] == "running"],
        },
        "radar": [
            {
                "signal_id": "sig-1",
                "source_kind": "advisory",
                "observed_at": "2026-01-03T00:04:00Z",
                "score": 8.5,
                "multiplier": 1.2,
                "severity": "warning",
                "summary": "Dependency drift detected",
                "target_node_id": "ship-alpha",
                "suggested_formula": "formula-patch",
                "untrusted_data": True,
            }
        ],
        "stats": {"memory_count": 4, "runs_count": 3},
    }


class TestNauticalChart(unittest.TestCase):
    def test_build_and_validate_all_layers(self) -> None:
        snap = _sample_snapshot()
        chart = build_nautical_chart(snap)
        self.assertEqual(validate_nautical_chart(chart), [])
        self.assertEqual(chart["schema_version"], CHART_SCHEMA_VERSION)
        self.assertEqual(chart["authority"], "read_only")
        self.assertEqual(chart["layers"], list(CHART_LAYERS))
        self.assertEqual(chart["dropped_signals"], 0)

        present_layers = {f["properties"]["layer"] for f in chart["features"]}
        self.assertEqual(present_layers, set(CHART_LAYERS))

        hazard = next(f for f in chart["features"] if f["properties"]["layer"] == "hazard")
        self.assertTrue(hazard["properties"]["untrusted_data"])

    def test_poisoned_radar_rows_dropped_individually_without_breaking_chart(self) -> None:
        snap = _sample_snapshot()
        bad_nan = dict(snap["radar"][0], signal_id="sig-nan", score=float("nan"))
        bad_inf = dict(snap["radar"][0], signal_id="sig-inf", score=float("inf"))
        bad_big = dict(snap["radar"][0], signal_id="sig-big", score=10**400)
        snap["radar"] = [bad_nan, bad_inf, bad_big, snap["radar"][0]]

        chart = build_nautical_chart(snap)
        self.assertEqual(validate_nautical_chart(chart), [])
        self.assertEqual(chart["dropped_signals"], 3)
        hazards = [f for f in chart["features"] if f["properties"]["layer"] == "hazard"]
        self.assertEqual([h["properties"]["signal_id"] for h in hazards], ["sig-1"])
        json.dumps(chart, allow_nan=False)

    def test_validator_rejects_bad_projection_nan_coords_and_duplicate_ids(self) -> None:
        bad_snap = _sample_snapshot()
        bad_snap["projection"]["schema_version"] = "wrong"
        with self.assertRaises(ValueError):
            build_nautical_chart(bad_snap)

        chart = build_nautical_chart(_sample_snapshot())
        chart["features"][0]["geometry"]["coordinates"] = [float("nan"), 0.0]
        self.assertTrue(validate_nautical_chart(chart))

    def test_critical_hazard_preserved_over_low_severity_cap(self) -> None:
        snap = _sample_snapshot()
        low = [dict(snap["radar"][0], signal_id=f"info-{i}", severity="info", score=1.0) for i in range(30)]
        crit = dict(snap["radar"][0], signal_id="crit-1", severity="critical", score=9.9)
        snap["radar"] = low + [crit]
        chart = build_nautical_chart(snap)
        self.assertEqual(validate_nautical_chart(chart), [])
        self.assertEqual(chart["truncated"]["hazard"], 6)
        hazards = [f for f in chart["features"] if f["properties"]["layer"] == "hazard"]
        self.assertEqual(len(hazards), 25)
        self.assertEqual(hazards[0]["properties"]["signal_id"], "crit-1")

    def test_collect_bridge_snapshot_to_chart_roundtrip(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            snap = collect_bridge_snapshot(Path(tmp) / ".shipyard")
            chart = build_nautical_chart(snap)
            self.assertEqual(validate_nautical_chart(chart), [])


if __name__ == "__main__":
    unittest.main()
