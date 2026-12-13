"""Nexus Dashboard: SQLite-backed run history and preview artifact store."""

from __future__ import annotations

import datetime
import json
import sqlite3
import threading
import uuid
from pathlib import Path
from typing import Any


class DashboardRunStore:
    """Thread-safe SQLite persistence for local ``nexus ui`` runs (dream, audit, blast-radius)."""

    def __init__(self, db_path: Path | str | None = None) -> None:
        self._lock = threading.Lock()
        self._uri = ":memory:" if db_path is None else str(Path(db_path).resolve())
        if db_path is not None:
            Path(db_path).resolve().parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(self._uri, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._init_schema()

    def _init_schema(self) -> None:
        with self._lock:
            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS nexus_runs (
                    id TEXT PRIMARY KEY,
                    kind TEXT NOT NULL,
                    title TEXT NOT NULL,
                    provider TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL,
                    cost_usd REAL NOT NULL DEFAULT 0.0,
                    duration_s REAL NOT NULL DEFAULT 0.0,
                    output_path TEXT NOT NULL DEFAULT '',
                    preview_html TEXT NOT NULL DEFAULT '',
                    summary_json TEXT NOT NULL DEFAULT '{}',
                    created_at TEXT NOT NULL
                )
                """
            )
            self._conn.commit()

    def create_run(
        self,
        *,
        kind: str,
        title: str,
        provider: str = "",
        status: str = "running",
        cost_usd: float = 0.0,
        duration_s: float = 0.0,
        output_path: str = "",
        preview_html: str = "",
        summary: dict[str, Any] | None = None,
    ) -> str:
        run_id = uuid.uuid4().hex[:12]
        created_at = datetime.datetime.now(datetime.UTC).isoformat()
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO nexus_runs (
                    id, kind, title, provider, status, cost_usd, duration_s,
                    output_path, preview_html, summary_json, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    run_id,
                    kind,
                    title,
                    provider,
                    status,
                    float(cost_usd),
                    float(duration_s),
                    output_path,
                    preview_html,
                    json.dumps(summary or {}, default=str),
                    created_at,
                ),
            )
            self._conn.commit()
        return run_id

    def update_run(
        self,
        run_id: str,
        *,
        status: str | None = None,
        cost_usd: float | None = None,
        duration_s: float | None = None,
        output_path: str | None = None,
        preview_html: str | None = None,
        summary: dict[str, Any] | None = None,
    ) -> None:
        fields: list[str] = []
        values: list[Any] = []
        if status is not None:
            fields.append("status = ?")
            values.append(status)
        if cost_usd is not None:
            fields.append("cost_usd = ?")
            values.append(float(cost_usd))
        if duration_s is not None:
            fields.append("duration_s = ?")
            values.append(float(duration_s))
        if output_path is not None:
            fields.append("output_path = ?")
            values.append(output_path)
        if preview_html is not None:
            fields.append("preview_html = ?")
            values.append(preview_html)
        if summary is not None:
            fields.append("summary_json = ?")
            values.append(json.dumps(summary, default=str))
        if not fields:
            return
        values.append(run_id)
        with self._lock:
            self._conn.execute(f"UPDATE nexus_runs SET {', '.join(fields)} WHERE id = ?", values)
            self._conn.commit()

    def list_runs(self, limit: int = 50) -> list[dict[str, Any]]:
        clamped = max(1, min(limit, 200))
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT id, kind, title, provider, status, cost_usd, duration_s,
                       output_path, (preview_html != '') AS has_preview, summary_json, created_at
                FROM nexus_runs
                ORDER BY created_at DESC
                LIMIT ?
                """,
                (clamped,),
            ).fetchall()
        out: list[dict[str, Any]] = []
        for row in rows:
            item = dict(row)
            item["has_preview"] = bool(item["has_preview"])
            try:
                item["summary"] = json.loads(item.pop("summary_json"))
            except Exception:
                item["summary"] = {}
            out.append(item)
        return out

    def get_run(self, run_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute(
                """
                SELECT id, kind, title, provider, status, cost_usd, duration_s,
                       output_path, (preview_html != '') AS has_preview, summary_json, created_at
                FROM nexus_runs
                WHERE id = ?
                """,
                (run_id,),
            ).fetchone()
        if row is None:
            return None
        item = dict(row)
        item["has_preview"] = bool(item["has_preview"])
        try:
            item["summary"] = json.loads(item.pop("summary_json"))
        except Exception:
            item["summary"] = {}
        return item

    def get_preview_html(self, run_id: str) -> str | None:
        with self._lock:
            row = self._conn.execute("SELECT preview_html FROM nexus_runs WHERE id = ?", (run_id,)).fetchone()
        if row is None or not row["preview_html"]:
            return None
        return str(row["preview_html"])

    def close(self) -> None:
        with self._lock:
            self._conn.close()
