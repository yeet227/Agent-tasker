"""Shared SQLite state store for Agent-Tasker orchestration, logs, graphs, and HITL."""

from __future__ import annotations

import json
import sqlite3
import threading
from pathlib import Path
from typing import Any

from agent_tasker.schemas import utc_now_iso


class SQLiteStateStore:
    """Thread-safe SQLite persistence layer for tasks, subtasks, logs, graphs, and HITL."""

    def __init__(self, db_path: str | Path = "./data/agent_tasker.db") -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA foreign_keys=ON;")
        return conn

    def _init_schema(self) -> None:
        with self._lock, self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS tasks (
                    id TEXT PRIMARY KEY,
                    goal TEXT NOT NULL,
                    status TEXT NOT NULL,
                    max_concurrency INTEGER NOT NULL DEFAULT 4,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    summary_json TEXT NOT NULL DEFAULT '{}'
                );

                CREATE TABLE IF NOT EXISTS subtasks (
                    id TEXT PRIMARY KEY,
                    task_id TEXT NOT NULL,
                    worker_type TEXT NOT NULL,
                    title TEXT NOT NULL,
                    tool_name TEXT NOT NULL,
                    status TEXT NOT NULL,
                    assigned_worker_id TEXT,
                    input_json TEXT NOT NULL DEFAULT '{}',
                    result_json TEXT NOT NULL DEFAULT '{}',
                    fallback_attempts INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL,
                    completed_at TEXT,
                    FOREIGN KEY (task_id) REFERENCES tasks(id) ON DELETE CASCADE
                );

                CREATE TABLE IF NOT EXISTS logs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    task_id TEXT,
                    subtask_id TEXT,
                    worker_id TEXT,
                    level TEXT NOT NULL,
                    event_type TEXT NOT NULL,
                    message TEXT NOT NULL,
                    metadata_json TEXT NOT NULL DEFAULT '{}',
                    timestamp TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS hitl_approvals (
                    id TEXT PRIMARY KEY,
                    task_id TEXT NOT NULL,
                    subtask_id TEXT,
                    worker_id TEXT NOT NULL,
                    tool_name TEXT NOT NULL,
                    action_category TEXT NOT NULL,
                    exact_command TEXT NOT NULL,
                    risk_level TEXT NOT NULL,
                    risk_summary TEXT NOT NULL,
                    arguments_json TEXT NOT NULL DEFAULT '{}',
                    status TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    resolved_at TEXT,
                    execution_output TEXT
                );

                CREATE TABLE IF NOT EXISTS link_graphs (
                    id TEXT PRIMARY KEY,
                    task_id TEXT,
                    root_url TEXT NOT NULL,
                    nodes_json TEXT NOT NULL DEFAULT '[]',
                    edges_json TEXT NOT NULL DEFAULT '[]',
                    metrics_json TEXT NOT NULL DEFAULT '{}',
                    created_at TEXT NOT NULL
                );
                """
            )

    # ---- Tasks ----

    def create_task(
        self, task_id: str, goal: str, status: str = "PENDING", max_concurrency: int = 4
    ) -> None:
        now = utc_now_iso()
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT INTO tasks (id, goal, status, max_concurrency, created_at, updated_at, summary_json)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (task_id, goal, status, max_concurrency, now, now, "{}"),
            )

    def update_task(
        self, task_id: str, status: str | None = None, summary: dict[str, Any] | None = None
    ) -> None:
        now = utc_now_iso()
        with self._lock, self._connect() as conn:
            if status is not None and summary is not None:
                conn.execute(
                    "UPDATE tasks SET status = ?, summary_json = ?, updated_at = ? WHERE id = ?",
                    (status, json.dumps(summary), now, task_id),
                )
            elif status is not None:
                conn.execute(
                    "UPDATE tasks SET status = ?, updated_at = ? WHERE id = ?",
                    (status, now, task_id),
                )
            elif summary is not None:
                conn.execute(
                    "UPDATE tasks SET summary_json = ?, updated_at = ? WHERE id = ?",
                    (json.dumps(summary), now, task_id),
                )

    def get_task(self, task_id: str) -> dict[str, Any] | None:
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT * FROM tasks WHERE id = ?", (task_id,)).fetchone()
            if not row:
                return None
            item = dict(row)
            item["summary"] = json.loads(item.pop("summary_json") or "{}")
            item["subtasks"] = self.list_subtasks(task_id)
            return item

    def list_tasks(self, limit: int = 50) -> list[dict[str, Any]]:
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM tasks ORDER BY created_at DESC LIMIT ?", (limit,)
            ).fetchall()
            results = []
            for row in rows:
                item = dict(row)
                item["summary"] = json.loads(item.pop("summary_json") or "{}")
                item["subtasks"] = self.list_subtasks(item["id"])
                results.append(item)
            return results

    # ---- Subtasks & Workers ----

    def create_subtask(
        self,
        subtask_id: str,
        task_id: str,
        worker_type: str,
        title: str,
        tool_name: str,
        arguments: dict[str, Any],
        assigned_worker_id: str,
        status: str = "PENDING",
    ) -> None:
        now = utc_now_iso()
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT INTO subtasks (
                    id, task_id, worker_type, title, tool_name, status,
                    assigned_worker_id, input_json, result_json, fallback_attempts, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?)
                """,
                (
                    subtask_id,
                    task_id,
                    worker_type,
                    title,
                    tool_name,
                    status,
                    assigned_worker_id,
                    json.dumps(arguments),
                    "{}",
                    now,
                ),
            )

    def update_subtask(
        self,
        subtask_id: str,
        status: str | None = None,
        result: dict[str, Any] | None = None,
        fallback_attempts: int | None = None,
        completed: bool = False,
    ) -> None:
        with self._lock, self._connect() as conn:
            fields: list[str] = []
            params: list[Any] = []
            if status is not None:
                fields.append("status = ?")
                params.append(status)
            if result is not None:
                fields.append("result_json = ?")
                params.append(json.dumps(result))
            if fallback_attempts is not None:
                fields.append("fallback_attempts = ?")
                params.append(fallback_attempts)
            if completed:
                fields.append("completed_at = ?")
                params.append(utc_now_iso())
            if not fields:
                return
            params.append(subtask_id)
            conn.execute(f"UPDATE subtasks SET {', '.join(fields)} WHERE id = ?", params)

    def list_subtasks(self, task_id: str | None = None, limit: int = 100) -> list[dict[str, Any]]:
        with self._lock, self._connect() as conn:
            if task_id:
                rows = conn.execute(
                    "SELECT * FROM subtasks WHERE task_id = ? ORDER BY created_at ASC", (task_id,)
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM subtasks ORDER BY created_at DESC LIMIT ?", (limit,)
                ).fetchall()
            results = []
            for row in rows:
                item = dict(row)
                item["input"] = json.loads(item.pop("input_json") or "{}")
                item["result"] = json.loads(item.pop("result_json") or "{}")
                results.append(item)
            return results

    # ---- Telemetry & Guardrail Logs ----

    def add_log(
        self,
        level: str,
        event_type: str,
        message: str,
        task_id: str | None = None,
        subtask_id: str | None = None,
        worker_id: str | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> int:
        now = utc_now_iso()
        with self._lock, self._connect() as conn:
            cursor = conn.execute(
                """
                INSERT INTO logs (task_id, subtask_id, worker_id, level, event_type, message, metadata_json, timestamp)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    task_id,
                    subtask_id,
                    worker_id,
                    level.upper(),
                    event_type,
                    message,
                    json.dumps(metadata or {}),
                    now,
                ),
            )
            return int(cursor.lastrowid or 0)

    def list_logs(
        self,
        task_id: str | None = None,
        level: str | None = None,
        event_type: str | None = None,
        limit: int = 200,
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if task_id:
            clauses.append("task_id = ?")
            params.append(task_id)
        if level:
            clauses.append("level = ?")
            params.append(level.upper())
        if event_type:
            clauses.append("event_type = ?")
            params.append(event_type)

        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        params.append(limit)
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                f"SELECT * FROM logs {where} ORDER BY id DESC LIMIT ?", params
            ).fetchall()
            out = []
            for row in rows:
                item = dict(row)
                item["metadata"] = json.loads(item.pop("metadata_json") or "{}")
                out.append(item)
            return out

    # ---- HITL Approval Queue ----

    def create_hitl_request(
        self,
        approval_id: str,
        task_id: str,
        subtask_id: str | None,
        worker_id: str,
        tool_name: str,
        action_category: str,
        exact_command: str,
        risk_level: str,
        risk_summary: str,
        arguments: dict[str, Any],
    ) -> dict[str, Any]:
        now = utc_now_iso()
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT INTO hitl_approvals (
                    id, task_id, subtask_id, worker_id, tool_name, action_category,
                    exact_command, risk_level, risk_summary, arguments_json, status, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'PENDING_APPROVAL', ?)
                """,
                (
                    approval_id,
                    task_id,
                    subtask_id,
                    worker_id,
                    tool_name,
                    action_category,
                    exact_command,
                    risk_level,
                    risk_summary,
                    json.dumps(arguments),
                    now,
                ),
            )
        return self.get_hitl_request(approval_id)  # type: ignore[return-value]

    def resolve_hitl_request(
        self, approval_id: str, status: str, execution_output: str
    ) -> dict[str, Any] | None:
        now = utc_now_iso()
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                UPDATE hitl_approvals
                SET status = ?, resolved_at = ?, execution_output = ?
                WHERE id = ?
                """,
                (status, now, execution_output, approval_id),
            )
        return self.get_hitl_request(approval_id)

    def get_hitl_request(self, approval_id: str) -> dict[str, Any] | None:
        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM hitl_approvals WHERE id = ?", (approval_id,)
            ).fetchone()
            if not row:
                return None
            item = dict(row)
            item["arguments"] = json.loads(item.pop("arguments_json") or "{}")
            return item

    def list_hitl_requests(self, status: str | None = None, limit: int = 100) -> list[dict[str, Any]]:
        with self._lock, self._connect() as conn:
            if status:
                rows = conn.execute(
                    "SELECT * FROM hitl_approvals WHERE status = ? ORDER BY created_at DESC LIMIT ?",
                    (status, limit),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM hitl_approvals ORDER BY created_at DESC LIMIT ?", (limit,)
                ).fetchall()
            out = []
            for row in rows:
                item = dict(row)
                item["arguments"] = json.loads(item.pop("arguments_json") or "{}")
                out.append(item)
            return out

    # ---- Link Graphs ----

    def save_link_graph(
        self,
        graph_id: str,
        root_url: str,
        nodes: list[dict[str, Any]],
        edges: list[dict[str, Any]],
        metrics: dict[str, Any],
        task_id: str | None = None,
    ) -> dict[str, Any]:
        now = utc_now_iso()
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT INTO link_graphs (id, task_id, root_url, nodes_json, edges_json, metrics_json, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    graph_id,
                    task_id,
                    root_url,
                    json.dumps(nodes),
                    json.dumps(edges),
                    json.dumps(metrics),
                    now,
                ),
            )
        return {
            "id": graph_id,
            "task_id": task_id,
            "root_url": root_url,
            "nodes": nodes,
            "edges": edges,
            "metrics": metrics,
            "created_at": now,
        }

    def list_link_graphs(self, task_id: str | None = None, limit: int = 25) -> list[dict[str, Any]]:
        with self._lock, self._connect() as conn:
            if task_id:
                rows = conn.execute(
                    "SELECT * FROM link_graphs WHERE task_id = ? ORDER BY created_at DESC LIMIT ?",
                    (task_id, limit),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM link_graphs ORDER BY created_at DESC LIMIT ?", (limit,)
                ).fetchall()
            out = []
            for row in rows:
                item = dict(row)
                item["nodes"] = json.loads(item.pop("nodes_json") or "[]")
                item["edges"] = json.loads(item.pop("edges_json") or "[]")
                item["metrics"] = json.loads(item.pop("metrics_json") or "{}")
                out.append(item)
            return out
