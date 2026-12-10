"""SQLite-backed Logbook with schema-shaped memory records."""

from __future__ import annotations

import hashlib
import json
import sqlite3
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


def now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


class Logbook:
    """Persistent run and memory store."""

    def __init__(self, root: str | Path):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self.path = self.root / "logbook.db"
        self.db = sqlite3.connect(self.path)
        self.db.row_factory = sqlite3.Row
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS runs (
                run_id TEXT PRIMARY KEY, task_id TEXT NOT NULL, packet_path TEXT NOT NULL,
                branch TEXT NOT NULL, status TEXT NOT NULL, created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL, receipt_json TEXT
            );
            CREATE TABLE IF NOT EXISTS memory_records (
                record_id TEXT PRIMARY KEY, idempotency_key TEXT UNIQUE NOT NULL,
                profile TEXT NOT NULL, scope TEXT NOT NULL, kind TEXT NOT NULL,
                provenance_sha256 TEXT NOT NULL, created_at TEXT NOT NULL,
                ttl_seconds INTEGER NOT NULL, content TEXT NOT NULL,
                privacy_fence TEXT NOT NULL, surface_json TEXT NOT NULL,
                admission_json TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS runs_status_idx ON runs(status);
        """)
        try:
            self.db.execute("CREATE VIRTUAL TABLE IF NOT EXISTS memory_fts USING fts5(record_id, content)")
        except sqlite3.OperationalError:
            pass
        self.db.commit()

    def close(self) -> None:
        self.db.close()

    def create_run(self, run_id: str, task_id: str, packet_path: str, branch: str) -> None:
        timestamp = now()
        self.db.execute("INSERT INTO runs VALUES (?, ?, ?, ?, ?, ?, ?, ?)", (run_id, task_id, packet_path, branch, "running", timestamp, timestamp, None))
        self.db.commit()

    def reserve_run(
        self, run_id: str, task_id: str, packet_path: str, branch: str,
        external_wip: int, max_wip: int, force: bool,
    ) -> int:
        """Atomically count active runs and reserve a new running row."""
        timestamp = now()
        self.db.execute("BEGIN IMMEDIATE")
        try:
            active = int(self.db.execute(
                "SELECT COUNT(*) FROM runs WHERE status IN ('running', 'verifying', 'awaiting_dock')"
            ).fetchone()[0])
            wip = active + external_wip
            if wip >= max_wip and not force:
                self.db.rollback()
                raise ValueError("wip_cap: active work exceeds configured maximum")
            self.db.execute("INSERT INTO runs VALUES (?, ?, ?, ?, ?, ?, ?, ?)", (run_id, task_id, packet_path, branch, "running", timestamp, timestamp, None))
            self.db.commit()
            return wip
        except Exception:
            if self.db.in_transaction:
                self.db.rollback()
            raise

    def update_run(self, run_id: str, status: str, receipt: dict[str, Any] | None = None) -> None:
        if receipt is None:
            self.db.execute("UPDATE runs SET status=?, updated_at=? WHERE run_id=?", (status, now(), run_id))
        else:
            self.db.execute("UPDATE runs SET status=?, updated_at=?, receipt_json=? WHERE run_id=?", (status, now(), json.dumps(receipt), run_id))
        self.db.commit()

    def add_forced_override(self, run_id: str, reason: str, wip_count: int) -> None:
        """Persist a force decision in the run receipt metadata."""
        row = self.db.execute(
            "SELECT receipt_json FROM runs WHERE run_id = ?", (run_id,)
        ).fetchone()
        receipt = json.loads(row[0]) if row and row[0] else {}
        receipt.setdefault("forced_overrides", []).append(
            {"reason": reason, "wip_count": wip_count}
        )
        self.update_run(run_id, "running", receipt)

    def active_count(self) -> int:
        row = self.db.execute("SELECT COUNT(*) AS count FROM runs WHERE status IN ('running', 'verifying', 'awaiting_dock')").fetchone()
        return int(row["count"])

    def list_runs(self, limit: int = 10) -> list[dict[str, Any]]:
        rows = self.db.execute("SELECT * FROM runs ORDER BY created_at DESC LIMIT ?", (max(0, limit),)).fetchall()
        return [dict(row) for row in rows]

    def commit_memory(self, scope: str, kind: str, key: str, content: Any, provenance: str | None = None) -> dict[str, Any]:
        if kind not in {"fact", "receipt", "lesson", "quarantine"} or not scope.strip() or not key.strip():
            raise ValueError("invalid memory identity")
        existing = self.db.execute("SELECT * FROM memory_records WHERE idempotency_key=?", (key,)).fetchone()
        if existing:
            return self._row(existing)
        content_text = content if isinstance(content, str) else json.dumps(content, sort_keys=True)
        stored_content = content if isinstance(content, str) else json.loads(content_text)
        admitted = bool(content_text.strip()) and len(content_text.strip()) >= 3
        record = {
            "record_id": "mem_" + uuid.uuid4().hex,
            "idempotency_key": key,
            "profile": "lite",
            "scope": scope,
            "kind": kind,
            "provenance_sha256": provenance or hashlib.sha256(content_text.encode()).hexdigest(),
            "created_at": now(),
            "ttl_seconds": 0,
            "content": stored_content,
            "privacy_fence": "tenant_only",
            "surface": {"operations": ["commit", "search", "proactive", "stats"], "protocol": "cli"},
            "admission_control": {"admitted": admitted, "score": 1.0 if admitted else 0.0, "reason": "accepted" if admitted else "content is empty or too short"},
        }
        self.db.execute("INSERT INTO memory_records VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", (record["record_id"], key, "lite", scope, kind, record["provenance_sha256"], record["created_at"], 0, json.dumps(content), "tenant_only", json.dumps(record["surface"]), json.dumps(record["admission_control"])))
        try:
            self.db.execute("INSERT INTO memory_fts VALUES (?, ?)", (record["record_id"], content_text))
        except sqlite3.OperationalError:
            pass
        self.db.commit()
        return record

    def _row(self, row: sqlite3.Row) -> dict[str, Any]:
        result = dict(row)
        result["content"] = json.loads(result.pop("content"))
        result["surface"] = json.loads(result.pop("surface_json"))
        result["admission_control"] = json.loads(result.pop("admission_json"))
        return result

    def list_memory(self, scope: str | None = None, kind: str | None = None, limit: int = 20) -> list[dict[str, Any]]:
        query = "SELECT * FROM memory_records WHERE 1=1"
        params: list[Any] = []
        if scope:
            query += " AND scope=?"
            params.append(scope)
        if kind:
            query += " AND kind=?"
            params.append(kind)
        query += " ORDER BY created_at DESC LIMIT ?"
        params.append(max(0, limit))
        return [self._row(row) for row in self.db.execute(query, params).fetchall()]

    def search(self, query: str, scope: str | None = None, limit: int = 10) -> list[dict[str, Any]]:
        try:
            if scope:
                rows = self.db.execute("SELECT m.* FROM memory_fts f JOIN memory_records m ON m.record_id=f.record_id WHERE memory_fts MATCH ? AND m.scope=? ORDER BY m.created_at DESC LIMIT ?", (query, scope, max(0, limit))).fetchall()
            else:
                rows = self.db.execute("SELECT m.* FROM memory_fts f JOIN memory_records m ON m.record_id=f.record_id WHERE memory_fts MATCH ? ORDER BY m.created_at DESC LIMIT ?", (query, max(0, limit))).fetchall()
        except sqlite3.OperationalError:
            pattern = f"%{query}%"
            if scope:
                rows = self.db.execute("SELECT * FROM memory_records WHERE scope=? AND content LIKE ? ORDER BY created_at DESC LIMIT ?", (scope, pattern, max(0, limit))).fetchall()
            else:
                rows = self.db.execute("SELECT * FROM memory_records WHERE content LIKE ? ORDER BY created_at DESC LIMIT ?", (pattern, max(0, limit))).fetchall()
        return [self._row(row) for row in rows if not scope or row["scope"] == scope]

    def proactive(self, scope: str, limit: int = 10) -> list[dict[str, Any]]:
        return [item for item in self.list_memory(scope=scope, limit=limit) if item["admission_control"]["admitted"]]

    def stats(self) -> dict[str, int]:
        runs = self.db.execute("SELECT COUNT(*) FROM runs").fetchone()[0]
        memories = self.db.execute("SELECT COUNT(*) FROM memory_records").fetchone()[0]
        admitted = self.db.execute("SELECT COUNT(*) FROM memory_records WHERE admission_json LIKE '%\"admitted\": true%'").fetchone()[0]
        return {"runs": runs, "memory_records": memories, "admitted_memory_records": admitted}
