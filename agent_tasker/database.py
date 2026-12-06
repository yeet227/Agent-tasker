"""Shared SQLite state store for Agent-Tasker orchestration, vector KG, playbooks, watchers, and restore points."""

from __future__ import annotations

import json
import sqlite3
import threading
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

from agent_tasker.schemas import utc_now_iso


def _safe_json_loads(raw: Any, default: Any) -> Any:
    """Safely deserialize JSON columns without raising on malformed or legacy data."""
    if raw is None or raw == "":
        return default.copy() if isinstance(default, (dict, list)) else default
    if isinstance(raw, (dict, list)):
        return raw
    try:
        parsed = json.loads(raw)
        if isinstance(default, dict) and not isinstance(parsed, dict):
            return default.copy()
        if isinstance(default, list) and not isinstance(parsed, list):
            return default.copy()
        return parsed
    except (TypeError, ValueError):
        return default.copy() if isinstance(default, (dict, list)) else default


def _json_dumps(value: Any) -> str:
    return json.dumps(value, default=str)


def _clamp_limit(limit: int, *, minimum: int = 1, maximum: int = 1000) -> int:
    return max(minimum, min(int(limit), maximum))


class SQLiteStateStore:
    """Thread-safe SQLite persistence layer for tasks, subtasks, logs, graphs, HITL, KG, playbooks, and watchers."""

    def __init__(self, db_path: str | Path = "./data/agent_tasker.db") -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._init_schema()

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(str(self.db_path), timeout=30.0, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        try:
            conn.execute("PRAGMA foreign_keys=ON;")
            conn.execute("PRAGMA busy_timeout=30000;")
            with conn:
                yield conn
        finally:
            conn.close()

    def _init_schema(self) -> None:
        with self._lock, self._connect() as conn:
            conn.execute("PRAGMA journal_mode=WAL;")
            conn.execute("PRAGMA synchronous=NORMAL;")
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
                    sha256_checksum TEXT,
                    publisher_signature TEXT,
                    signature_verified INTEGER NOT NULL DEFAULT 0,
                    restore_point_id TEXT,
                    rollback_command TEXT,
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

                CREATE TABLE IF NOT EXISTS kg_documents (
                    id TEXT PRIMARY KEY,
                    task_id TEXT,
                    source_url TEXT NOT NULL,
                    title TEXT NOT NULL,
                    content TEXT NOT NULL,
                    doc_type TEXT NOT NULL,
                    strategy TEXT NOT NULL DEFAULT 'general',
                    embedding_json TEXT NOT NULL,
                    metadata_json TEXT NOT NULL DEFAULT '{}',
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS kg_relationships (
                    id TEXT PRIMARY KEY,
                    source_entity TEXT NOT NULL,
                    relation_type TEXT NOT NULL,
                    target_entity TEXT NOT NULL,
                    weight REAL NOT NULL DEFAULT 1.0,
                    task_id TEXT,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS playbooks (
                    id TEXT PRIMARY KEY,
                    slug TEXT UNIQUE NOT NULL,
                    title TEXT NOT NULL,
                    trigger_pattern TEXT NOT NULL,
                    obstacle_type TEXT NOT NULL,
                    workaround_steps_json TEXT NOT NULL DEFAULT '[]',
                    success_count INTEGER NOT NULL DEFAULT 1,
                    markdown_path TEXT NOT NULL,
                    json_path TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS restore_points (
                    id TEXT PRIMARY KEY,
                    approval_id TEXT NOT NULL,
                    task_id TEXT NOT NULL,
                    description TEXT NOT NULL,
                    os_profile TEXT NOT NULL,
                    snapshot_command TEXT NOT NULL,
                    rollback_command TEXT NOT NULL,
                    backup_payload_json TEXT NOT NULL DEFAULT '{}',
                    status TEXT NOT NULL DEFAULT 'CREATED',
                    created_at TEXT NOT NULL,
                    rolled_back_at TEXT,
                    rollback_output TEXT
                );

                CREATE TABLE IF NOT EXISTS scheduled_jobs (
                    id TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    cron_description TEXT NOT NULL,
                    interval_seconds INTEGER NOT NULL DEFAULT 86400,
                    goal TEXT NOT NULL,
                    enabled INTEGER NOT NULL DEFAULT 1,
                    last_run_at TEXT,
                    next_run_at TEXT,
                    run_count INTEGER NOT NULL DEFAULT 0,
                    last_task_id TEXT
                );

                CREATE TABLE IF NOT EXISTS inbox_items (
                    id TEXT PRIMARY KEY,
                    original_filename TEXT NOT NULL,
                    organized_path TEXT NOT NULL,
                    summary_markdown_path TEXT NOT NULL,
                    category TEXT NOT NULL,
                    sha256 TEXT NOT NULL,
                    summary_excerpt TEXT NOT NULL,
                    processed_at TEXT NOT NULL
                );

                CREATE INDEX IF NOT EXISTS idx_subtasks_task_id ON subtasks(task_id);
                CREATE INDEX IF NOT EXISTS idx_logs_task_id ON logs(task_id);
                CREATE INDEX IF NOT EXISTS idx_logs_event_type ON logs(event_type);
                CREATE INDEX IF NOT EXISTS idx_hitl_task_status ON hitl_approvals(task_id, status);
                CREATE INDEX IF NOT EXISTS idx_kg_docs_source ON kg_documents(source_url);
                CREATE INDEX IF NOT EXISTS idx_kg_rels_triple ON kg_relationships(source_entity, relation_type, target_entity);
                CREATE INDEX IF NOT EXISTS idx_inbox_sha256 ON inbox_items(sha256);
                """
            )
            # Backwards-compatible column migration for existing Pass 1 hitl_approvals tables
            existing_cols = {
                row["name"]
                for row in conn.execute("PRAGMA table_info(hitl_approvals)").fetchall()
            }
            migrations = {
                "sha256_checksum": "TEXT",
                "publisher_signature": "TEXT",
                "signature_verified": "INTEGER NOT NULL DEFAULT 0",
                "restore_point_id": "TEXT",
                "rollback_command": "TEXT",
            }
            for col, col_type in migrations.items():
                if col not in existing_cols:
                    conn.execute(f"ALTER TABLE hitl_approvals ADD COLUMN {col} {col_type}")

    @staticmethod
    def _decode_subtask_row(row: sqlite3.Row) -> dict[str, Any]:
        item = dict(row)
        item["input"] = _safe_json_loads(item.pop("input_json", "{}"), {})
        item["result"] = _safe_json_loads(item.pop("result_json", "{}"), {})
        return item

    @staticmethod
    def _decode_hitl_row(row: sqlite3.Row) -> dict[str, Any]:
        item = dict(row)
        item["arguments"] = _safe_json_loads(item.pop("arguments_json", "{}"), {})
        item["signature_verified"] = bool(item.get("signature_verified"))
        return item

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
                    (status, _json_dumps(summary), now, task_id),
                )
            elif status is not None:
                conn.execute(
                    "UPDATE tasks SET status = ?, updated_at = ? WHERE id = ?",
                    (status, now, task_id),
                )
            elif summary is not None:
                conn.execute(
                    "UPDATE tasks SET summary_json = ?, updated_at = ? WHERE id = ?",
                    (_json_dumps(summary), now, task_id),
                )

    def get_task(self, task_id: str) -> dict[str, Any] | None:
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT * FROM tasks WHERE id = ?", (task_id,)).fetchone()
            if not row:
                return None
            item = dict(row)
            item["summary"] = _safe_json_loads(item.pop("summary_json", "{}"), {})
            sub_rows = conn.execute(
                "SELECT * FROM subtasks WHERE task_id = ? ORDER BY created_at ASC", (task_id,)
            ).fetchall()
            item["subtasks"] = [self._decode_subtask_row(r) for r in sub_rows]
            return item

    def list_tasks(self, limit: int = 50) -> list[dict[str, Any]]:
        capped = _clamp_limit(limit)
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM tasks ORDER BY created_at DESC LIMIT ?", (capped,)
            ).fetchall()
            if not rows:
                return []
            task_ids = [str(r["id"]) for r in rows]
            placeholders = ",".join("?" for _ in task_ids)
            sub_rows = conn.execute(
                f"SELECT * FROM subtasks WHERE task_id IN ({placeholders}) ORDER BY created_at ASC",
                task_ids,
            ).fetchall()
            grouped: dict[str, list[dict[str, Any]]] = {tid: [] for tid in task_ids}
            for sr in sub_rows:
                decoded = self._decode_subtask_row(sr)
                grouped.setdefault(decoded["task_id"], []).append(decoded)

            results = []
            for row in rows:
                item = dict(row)
                item["summary"] = _safe_json_loads(item.pop("summary_json", "{}"), {})
                item["subtasks"] = grouped.get(item["id"], [])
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
                    _json_dumps(arguments),
                    "{}",
                    now,
                ),
            )

    def get_subtask(self, subtask_id: str) -> dict[str, Any] | None:
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT * FROM subtasks WHERE id = ?", (subtask_id,)).fetchone()
            if not row:
                return None
            return self._decode_subtask_row(row)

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
                params.append(_json_dumps(result))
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
        capped = _clamp_limit(limit)
        with self._lock, self._connect() as conn:
            if task_id:
                rows = conn.execute(
                    "SELECT * FROM subtasks WHERE task_id = ? ORDER BY created_at ASC", (task_id,)
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM subtasks ORDER BY created_at DESC LIMIT ?", (capped,)
                ).fetchall()
            return [self._decode_subtask_row(row) for row in rows]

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
                    _json_dumps(metadata or {}),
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
        capped = _clamp_limit(limit)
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
        params.append(capped)
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                f"SELECT * FROM logs {where} ORDER BY id DESC LIMIT ?", params
            ).fetchall()
            out = []
            for row in rows:
                item = dict(row)
                item["metadata"] = _safe_json_loads(item.pop("metadata_json", "{}"), {})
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
        sha256_checksum: str | None = None,
        publisher_signature: str | None = None,
        signature_verified: bool = False,
    ) -> dict[str, Any]:
        now = utc_now_iso()
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT INTO hitl_approvals (
                    id, task_id, subtask_id, worker_id, tool_name, action_category,
                    exact_command, risk_level, risk_summary, arguments_json, status,
                    sha256_checksum, publisher_signature, signature_verified, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'PENDING_APPROVAL', ?, ?, ?, ?)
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
                    _json_dumps(arguments),
                    sha256_checksum,
                    publisher_signature,
                    1 if signature_verified else 0,
                    now,
                ),
            )
            row = conn.execute(
                "SELECT * FROM hitl_approvals WHERE id = ?", (approval_id,)
            ).fetchone()
            return self._decode_hitl_row(row)  # type: ignore[arg-type]

    def claim_hitl_request(
        self,
        approval_id: str,
        *,
        expected_status: str = "PENDING_APPROVAL",
        new_status: str = "EXECUTING",
    ) -> dict[str, Any] | None:
        with self._lock, self._connect() as conn:
            cursor = conn.execute(
                "UPDATE hitl_approvals SET status = ? WHERE id = ? AND status = ?",
                (new_status, approval_id, expected_status),
            )
            if cursor.rowcount != 1:
                return None
            row = conn.execute(
                "SELECT * FROM hitl_approvals WHERE id = ?", (approval_id,)
            ).fetchone()
            return self._decode_hitl_row(row) if row else None

    def reset_hitl_request_status(self, approval_id: str, status: str) -> None:
        with self._lock, self._connect() as conn:
            conn.execute(
                "UPDATE hitl_approvals SET status = ? WHERE id = ?",
                (status, approval_id),
            )

    def resolve_hitl_request(
        self,
        approval_id: str,
        status: str,
        execution_output: str,
        restore_point_id: str | None = None,
        rollback_command: str | None = None,
    ) -> dict[str, Any] | None:
        now = utc_now_iso()
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                UPDATE hitl_approvals
                SET status = ?, resolved_at = ?, execution_output = ?,
                    restore_point_id = COALESCE(?, restore_point_id),
                    rollback_command = COALESCE(?, rollback_command)
                WHERE id = ?
                """,
                (status, now, execution_output, restore_point_id, rollback_command, approval_id),
            )
            row = conn.execute(
                "SELECT * FROM hitl_approvals WHERE id = ?", (approval_id,)
            ).fetchone()
            return self._decode_hitl_row(row) if row else None

    def get_hitl_request(self, approval_id: str) -> dict[str, Any] | None:
        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM hitl_approvals WHERE id = ?", (approval_id,)
            ).fetchone()
            return self._decode_hitl_row(row) if row else None

    def list_hitl_requests_for_task(self, task_id: str) -> list[dict[str, Any]]:
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM hitl_approvals WHERE task_id = ? ORDER BY created_at ASC",
                (task_id,),
            ).fetchall()
            return [self._decode_hitl_row(r) for r in rows]

    def list_hitl_requests(self, status: str | None = None, limit: int = 100) -> list[dict[str, Any]]:
        capped = _clamp_limit(limit)
        with self._lock, self._connect() as conn:
            if status:
                rows = conn.execute(
                    "SELECT * FROM hitl_approvals WHERE status = ? ORDER BY created_at DESC LIMIT ?",
                    (status, capped),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM hitl_approvals ORDER BY created_at DESC LIMIT ?", (capped,)
                ).fetchall()
            return [self._decode_hitl_row(row) for row in rows]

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
                    _json_dumps(nodes),
                    _json_dumps(edges),
                    _json_dumps(metrics),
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
        capped = _clamp_limit(limit)
        with self._lock, self._connect() as conn:
            if task_id:
                rows = conn.execute(
                    "SELECT * FROM link_graphs WHERE task_id = ? ORDER BY created_at DESC LIMIT ?",
                    (task_id, capped),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM link_graphs ORDER BY created_at DESC LIMIT ?", (capped,)
                ).fetchall()
            out = []
            for row in rows:
                item = dict(row)
                item["nodes"] = _safe_json_loads(item.pop("nodes_json", "[]"), [])
                item["edges"] = _safe_json_loads(item.pop("edges_json", "[]"), [])
                item["metrics"] = _safe_json_loads(item.pop("metrics_json", "{}"), {})
                out.append(item)
            return out

    # ---- Persistent Vector Knowledge Graph (Pass 2) ----

    def add_kg_document(
        self,
        *,
        doc_id: str,
        task_id: str | None,
        source_url: str,
        title: str,
        content: str,
        doc_type: str,
        strategy: str,
        embedding: list[float],
        metadata: dict[str, Any] | None = None,
    ) -> str:
        now = utc_now_iso()
        with self._lock, self._connect() as conn:
            existing = conn.execute(
                "SELECT id FROM kg_documents WHERE source_url = ? AND content = ? LIMIT 1",
                (source_url, content),
            ).fetchone()
            if existing:
                canonical_id = str(existing["id"])
                conn.execute(
                    """
                    UPDATE kg_documents
                    SET task_id = COALESCE(?, task_id), title = ?, doc_type = ?, strategy = ?,
                        embedding_json = ?, metadata_json = ?, created_at = ?
                    WHERE id = ?
                    """,
                    (
                        task_id,
                        title,
                        doc_type,
                        strategy,
                        _json_dumps(embedding),
                        _json_dumps(metadata or {}),
                        now,
                        canonical_id,
                    ),
                )
                return canonical_id

            conn.execute(
                """
                INSERT INTO kg_documents (
                    id, task_id, source_url, title, content, doc_type, strategy,
                    embedding_json, metadata_json, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    doc_id,
                    task_id,
                    source_url,
                    title,
                    content,
                    doc_type,
                    strategy,
                    _json_dumps(embedding),
                    _json_dumps(metadata or {}),
                    now,
                ),
            )
            return doc_id

    def count_kg_documents(self) -> int:
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT COUNT(*) AS cnt FROM kg_documents").fetchone()
            return int(row["cnt"]) if row else 0

    def list_kg_documents(self, limit: int = 500) -> list[dict[str, Any]]:
        capped = _clamp_limit(limit, maximum=2000)
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM kg_documents ORDER BY created_at DESC LIMIT ?", (capped,)
            ).fetchall()
            out = []
            for row in rows:
                item = dict(row)
                item["embedding"] = _safe_json_loads(item.pop("embedding_json", "[]"), [])
                item["metadata"] = _safe_json_loads(item.pop("metadata_json", "{}"), {})
                out.append(item)
            return out

    def add_kg_relationship(
        self,
        *,
        rel_id: str,
        source_entity: str,
        relation_type: str,
        target_entity: str,
        weight: float = 1.0,
        task_id: str | None = None,
    ) -> str:
        now = utc_now_iso()
        with self._lock, self._connect() as conn:
            existing = conn.execute(
                """
                SELECT id FROM kg_relationships
                WHERE source_entity = ? AND relation_type = ? AND target_entity = ?
                LIMIT 1
                """,
                (source_entity, relation_type, target_entity),
            ).fetchone()
            if existing:
                canonical_id = str(existing["id"])
                conn.execute(
                    """
                    UPDATE kg_relationships
                    SET weight = weight + ?, task_id = COALESCE(?, task_id), created_at = ?
                    WHERE id = ?
                    """,
                    (weight, task_id, now, canonical_id),
                )
                return canonical_id

            conn.execute(
                """
                INSERT INTO kg_relationships (
                    id, source_entity, relation_type, target_entity, weight, task_id, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (rel_id, source_entity, relation_type, target_entity, weight, task_id, now),
            )
            return rel_id

    def count_kg_relationships(self) -> int:
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT COUNT(*) AS cnt FROM kg_relationships").fetchone()
            return int(row["cnt"]) if row else 0

    def list_kg_relationships(self, limit: int = 200) -> list[dict[str, Any]]:
        capped = _clamp_limit(limit, maximum=2000)
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM kg_relationships ORDER BY created_at DESC LIMIT ?", (capped,)
            ).fetchall()
            return [dict(r) for r in rows]

    # ---- Episodic Playbooks (Pass 2) ----

    def upsert_playbook(
        self,
        *,
        playbook_id: str,
        slug: str,
        title: str,
        trigger_pattern: str,
        obstacle_type: str,
        workaround_steps: list[str],
        markdown_path: str,
        json_path: str,
    ) -> dict[str, Any]:
        now = utc_now_iso()
        with self._lock, self._connect() as conn:
            existing = conn.execute("SELECT * FROM playbooks WHERE slug = ?", (slug,)).fetchone()
            if existing:
                conn.execute(
                    """
                    UPDATE playbooks
                    SET title = ?, trigger_pattern = ?, obstacle_type = ?,
                        workaround_steps_json = ?, success_count = success_count + 1,
                        markdown_path = ?, json_path = ?, updated_at = ?
                    WHERE slug = ?
                    """,
                    (
                        title,
                        trigger_pattern,
                        obstacle_type,
                        _json_dumps(workaround_steps),
                        markdown_path,
                        json_path,
                        now,
                        slug,
                    ),
                )
            else:
                conn.execute(
                    """
                    INSERT INTO playbooks (
                        id, slug, title, trigger_pattern, obstacle_type,
                        workaround_steps_json, success_count, markdown_path, json_path,
                        created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, 1, ?, ?, ?, ?)
                    """,
                    (
                        playbook_id,
                        slug,
                        title,
                        trigger_pattern,
                        obstacle_type,
                        _json_dumps(workaround_steps),
                        markdown_path,
                        json_path,
                        now,
                        now,
                    ),
                )
            row = conn.execute("SELECT * FROM playbooks WHERE slug = ?", (slug,)).fetchone()
            item = dict(row)  # type: ignore[arg-type]
            item["workaround_steps"] = _safe_json_loads(
                item.pop("workaround_steps_json", "[]"), []
            )
            return item

    def list_playbooks(self, limit: int = 100) -> list[dict[str, Any]]:
        capped = _clamp_limit(limit)
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM playbooks ORDER BY updated_at DESC LIMIT ?", (capped,)
            ).fetchall()
            out = []
            for row in rows:
                item = dict(row)
                item["workaround_steps"] = _safe_json_loads(
                    item.pop("workaround_steps_json", "[]"), []
                )
                out.append(item)
            return out

    # ---- Pre-Flight Restore Points (Pass 2) ----

    def create_restore_point(
        self,
        *,
        restore_id: str,
        approval_id: str,
        task_id: str,
        description: str,
        os_profile: str,
        snapshot_command: str,
        rollback_command: str,
        backup_payload: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        now = utc_now_iso()
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT INTO restore_points (
                    id, approval_id, task_id, description, os_profile,
                    snapshot_command, rollback_command, backup_payload_json, status, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'CREATED', ?)
                """,
                (
                    restore_id,
                    approval_id,
                    task_id,
                    description,
                    os_profile,
                    snapshot_command,
                    rollback_command,
                    _json_dumps(backup_payload or {}),
                    now,
                ),
            )
            row = conn.execute("SELECT * FROM restore_points WHERE id = ?", (restore_id,)).fetchone()
            item = dict(row)  # type: ignore[arg-type]
            item["backup_payload"] = _safe_json_loads(item.pop("backup_payload_json", "{}"), {})
            return item

    def get_restore_point(self, restore_id: str) -> dict[str, Any] | None:
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT * FROM restore_points WHERE id = ?", (restore_id,)).fetchone()
            if not row:
                return None
            item = dict(row)
            item["backup_payload"] = _safe_json_loads(item.pop("backup_payload_json", "{}"), {})
            return item

    def claim_restore_point(
        self,
        restore_id: str,
        *,
        expected_status: str = "CREATED",
        new_status: str = "ROLLING_BACK",
    ) -> dict[str, Any] | None:
        with self._lock, self._connect() as conn:
            cursor = conn.execute(
                "UPDATE restore_points SET status = ? WHERE id = ? AND status = ?",
                (new_status, restore_id, expected_status),
            )
            if cursor.rowcount != 1:
                return None
            row = conn.execute("SELECT * FROM restore_points WHERE id = ?", (restore_id,)).fetchone()
            if not row:
                return None
            item = dict(row)
            item["backup_payload"] = _safe_json_loads(item.pop("backup_payload_json", "{}"), {})
            return item

    def mark_restore_point_rolled_back(
        self, restore_id: str, rollback_output: str
    ) -> dict[str, Any] | None:
        now = utc_now_iso()
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                UPDATE restore_points
                SET status = 'ROLLED_BACK', rolled_back_at = ?, rollback_output = ?
                WHERE id = ?
                """,
                (now, rollback_output, restore_id),
            )
            row = conn.execute("SELECT * FROM restore_points WHERE id = ?", (restore_id,)).fetchone()
            if not row:
                return None
            item = dict(row)
            item["backup_payload"] = _safe_json_loads(item.pop("backup_payload_json", "{}"), {})
            return item

    def mark_restore_point_failed(
        self, restore_id: str, error_output: str
    ) -> dict[str, Any] | None:
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                UPDATE restore_points
                SET status = 'FAILED', rollback_output = ?
                WHERE id = ?
                """,
                (error_output, restore_id),
            )
            row = conn.execute("SELECT * FROM restore_points WHERE id = ?", (restore_id,)).fetchone()
            if not row:
                return None
            item = dict(row)
            item["backup_payload"] = _safe_json_loads(item.pop("backup_payload_json", "{}"), {})
            return item

    def list_restore_points(self, limit: int = 100) -> list[dict[str, Any]]:
        capped = _clamp_limit(limit)
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM restore_points ORDER BY created_at DESC LIMIT ?", (capped,)
            ).fetchall()
            out = []
            for row in rows:
                item = dict(row)
                item["backup_payload"] = _safe_json_loads(item.pop("backup_payload_json", "{}"), {})
                out.append(item)
            return out

    # ---- Scheduled Jobs & Inbox Items (Pass 2) ----

    def upsert_scheduled_job(
        self,
        *,
        job_id: str,
        name: str,
        cron_description: str,
        interval_seconds: int,
        goal: str,
        enabled: bool = True,
        next_run_at: str | None = None,
        update_if_exists: bool = False,
    ) -> dict[str, Any]:
        with self._lock, self._connect() as conn:
            existing = conn.execute("SELECT * FROM scheduled_jobs WHERE id = ?", (job_id,)).fetchone()
            if not existing:
                conn.execute(
                    """
                    INSERT INTO scheduled_jobs (
                        id, name, cron_description, interval_seconds, goal, enabled, next_run_at, run_count
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, 0)
                    """,
                    (
                        job_id,
                        name,
                        cron_description,
                        interval_seconds,
                        goal,
                        1 if enabled else 0,
                        next_run_at or utc_now_iso(),
                    ),
                )
            elif update_if_exists:
                conn.execute(
                    """
                    UPDATE scheduled_jobs
                    SET name = ?, cron_description = ?, interval_seconds = ?, goal = ?,
                        enabled = ?, next_run_at = COALESCE(?, next_run_at)
                    WHERE id = ?
                    """,
                    (
                        name,
                        cron_description,
                        interval_seconds,
                        goal,
                        1 if enabled else 0,
                        next_run_at,
                        job_id,
                    ),
                )
            row = conn.execute("SELECT * FROM scheduled_jobs WHERE id = ?", (job_id,)).fetchone()
            item = dict(row)  # type: ignore[arg-type]
            item["enabled"] = bool(item["enabled"])
            return item

    def update_scheduled_job_run(
        self, job_id: str, last_task_id: str, next_run_at: str
    ) -> dict[str, Any] | None:
        now = utc_now_iso()
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                UPDATE scheduled_jobs
                SET last_run_at = ?, next_run_at = ?, run_count = run_count + 1, last_task_id = ?
                WHERE id = ?
                """,
                (now, next_run_at, last_task_id, job_id),
            )
            row = conn.execute("SELECT * FROM scheduled_jobs WHERE id = ?", (job_id,)).fetchone()
            if not row:
                return None
            item = dict(row)
            item["enabled"] = bool(item["enabled"])
            return item

    def toggle_scheduled_job(self, job_id: str, enabled: bool) -> dict[str, Any] | None:
        with self._lock, self._connect() as conn:
            conn.execute(
                "UPDATE scheduled_jobs SET enabled = ? WHERE id = ?",
                (1 if enabled else 0, job_id),
            )
            row = conn.execute("SELECT * FROM scheduled_jobs WHERE id = ?", (job_id,)).fetchone()
            if not row:
                return None
            item = dict(row)
            item["enabled"] = bool(item["enabled"])
            return item

    def list_scheduled_jobs(self) -> list[dict[str, Any]]:
        with self._lock, self._connect() as conn:
            rows = conn.execute("SELECT * FROM scheduled_jobs ORDER BY name ASC").fetchall()
            out = []
            for row in rows:
                item = dict(row)
                item["enabled"] = bool(item["enabled"])
                out.append(item)
            return out

    def add_inbox_item(
        self,
        *,
        item_id: str,
        original_filename: str,
        organized_path: str,
        summary_markdown_path: str,
        category: str,
        sha256: str,
        summary_excerpt: str,
    ) -> dict[str, Any]:
        now = utc_now_iso()
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT INTO inbox_items (
                    id, original_filename, organized_path, summary_markdown_path,
                    category, sha256, summary_excerpt, processed_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    item_id,
                    original_filename,
                    organized_path,
                    summary_markdown_path,
                    category,
                    sha256,
                    summary_excerpt,
                    now,
                ),
            )
        return {
            "id": item_id,
            "original_filename": original_filename,
            "organized_path": organized_path,
            "summary_markdown_path": summary_markdown_path,
            "category": category,
            "sha256": sha256,
            "summary_excerpt": summary_excerpt,
            "processed_at": now,
        }

    def get_inbox_item_by_sha256(self, sha256: str) -> dict[str, Any] | None:
        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM inbox_items WHERE sha256 = ? ORDER BY processed_at DESC LIMIT 1",
                (sha256,),
            ).fetchone()
            return dict(row) if row else None

    def list_inbox_items(self, limit: int = 100) -> list[dict[str, Any]]:
        capped = _clamp_limit(limit)
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM inbox_items ORDER BY processed_at DESC LIMIT ?", (capped,)
            ).fetchall()
            return [dict(r) for r in rows]
