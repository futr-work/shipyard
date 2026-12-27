"""Zero-dependency read-only Shipyard Bridge HTTP server (projection.v1)."""

from __future__ import annotations

import json
import logging
import mimetypes
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from .config import load_config
from .logbook import Logbook
from .nautical_chart import build_nautical_chart, validate_nautical_chart
from .projection import build_projection, radar_records, wake_course

logger = logging.getLogger(__name__)

UI_DIR = Path(__file__).resolve().parent / "bridge_ui"


def collect_bridge_snapshot(
    yard_root: str | Path = ".shipyard",
    config_path: str | Path | None = None,
    limit: int = 50,
) -> dict[str, Any]:
    """Read-only snapshot combining projection.v1, Logbook runs, and Radar signals."""
    root = Path(yard_root).resolve()
    cfg = load_config(config_path or "shipyard.toml", allow_default=True)
    book = Logbook(root)
    try:
        runs = book.list_runs(limit)
        parsed_runs: list[dict[str, Any]] = []
        for r in runs:
            item = dict(r)
            raw_rcpt = item.get("receipt_json")
            if isinstance(raw_rcpt, str) and raw_rcpt.strip():
                try:
                    item["receipt"] = json.loads(raw_rcpt)
                except json.JSONDecodeError:
                    item["receipt"] = None
            else:
                item["receipt"] = None
            parsed_runs.append(item)

        memory_facts = book.list_memory(kind="fact", limit=100)
        signals = radar_records(memory_facts)
        proj = build_projection(runs)
        wc = wake_course(runs)
        wip_active = book.active_count()
        stats = book.stats()
    finally:
        book.close()

    adapters = cfg.get("adapters", {}) if isinstance(cfg, dict) else {}
    builder = adapters.get("builder", {}) if isinstance(adapters, dict) else {}
    verifier = adapters.get("verifier", {}) if isinstance(adapters, dict) else {}
    max_wip = int(cfg.get("gates", {}).get("max_wip", 4)) if isinstance(cfg, dict) else 4

    return {
        "ok": True,
        "yard_root": str(root),
        "wip_active": wip_active,
        "max_wip": max_wip,
        "families": {
            "builder": builder.get("family", "openai-codex"),
            "verifier": verifier.get("family", "anthropic"),
        },
        "projection": proj,
        "wake_course": wc,
        "runs": parsed_runs,
        "radar": signals,
        "stats": stats,
    }


def serve_bridge(
    host: str = "0.0.0.0",
    port: int = 8787,
    yard_root: str | Path = ".shipyard",
    config_path: str | Path | None = None,
) -> None:
    """Serve the optical glass Shipyard Bridge UI + /api/bridge endpoint."""
    resolved_root = Path(yard_root).resolve()

    class BridgeHandler(BaseHTTPRequestHandler):
        def log_message(self, fmt: str, *args: object) -> None:  # pragma: no cover
            pass

        def _send(self, code: int, body: bytes, content_type: str) -> None:
            self.send_response(code)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def do_HEAD(self) -> None:
            path = self.path.split("?", 1)[0]
            if path == "/api/bridge":
                self.send_response(200)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.end_headers()
                return
            if path == "/api/bridge/chart.geojson":
                self.send_response(200)
                self.send_header("Content-Type", "application/geo+json; charset=utf-8")
                self.end_headers()
                return
            rel = "index.html" if path in {"/", ""} else path.lstrip("/")
            target = (UI_DIR / rel).resolve()
            if UI_DIR in target.parents and target.is_file():
                ctype = mimetypes.guess_type(str(target))[0] or "application/octet-stream"
                self.send_response(200)
                self.send_header("Content-Type", ctype)
                self.end_headers()
            else:
                self.send_response(404)
                self.end_headers()

        def do_GET(self) -> None:
            path = self.path.split("?", 1)[0]
            if path == "/api/bridge":
                snap = collect_bridge_snapshot(resolved_root, config_path)
                self._send(200, json.dumps(snap, indent=2).encode("utf-8"), "application/json; charset=utf-8")
                return
            if path == "/api/bridge/chart.geojson":
                try:
                    snap = collect_bridge_snapshot(resolved_root, config_path)
                    chart = build_nautical_chart(snap)
                    if validate_nautical_chart(chart):
                        raise ValueError("invalid chart document")
                    body = json.dumps(chart, indent=2, allow_nan=False).encode("utf-8")
                except Exception as exc:
                    logger.error("bridge chart.geojson failed exc_type=%s", type(exc).__name__)
                    err = json.dumps({"ok": False, "error": "chart unavailable"}).encode("utf-8")
                    self._send(500, err, "application/json; charset=utf-8")
                    return
                self._send(200, body, "application/geo+json; charset=utf-8")
                return
            rel = "index.html" if path in {"/", ""} else path.lstrip("/")
            target = (UI_DIR / rel).resolve()
            if UI_DIR not in target.parents or not target.is_file():
                self._send(404, b"Not Found", "text/plain; charset=utf-8")
                return
            ctype = mimetypes.guess_type(str(target))[0] or "application/octet-stream"
            if target.suffix == ".js":
                ctype = "text/javascript; charset=utf-8"
            elif target.suffix == ".css":
                ctype = "text/css; charset=utf-8"
            elif target.suffix == ".html":
                ctype = "text/html; charset=utf-8"
            self._send(200, target.read_bytes(), ctype)

    server = ThreadingHTTPServer((host, port), BridgeHandler)
    print(f"Shipyard Bridge (projection.v1) listening on http://{host}:{port} (yard={resolved_root})", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
