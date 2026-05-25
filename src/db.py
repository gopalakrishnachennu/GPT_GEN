"""SQLite storage for ChatGPT automation runs."""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from src.logging_setup import get_logger, log_debug_step, log_step

logger = get_logger("db")


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def utc_now_iso() -> str:
    return utc_now().isoformat()


@dataclass
class RunRecord:
    project_url: str
    project_name: str
    jd_text: str
    base_resume_text: str
    output_format_text: str
    prompt_text: str
    run_uid: str | None = None
    consultant_id: str | None = None
    consultant_name: str | None = None
    market_role: str | None = None
    job_id: str | None = None
    job_title: str | None = None
    job_company: str | None = None
    job_location: str | None = None
    project_id: str | None = None
    prompt_version: str | None = None
    output_format_profile: str | None = None
    project_type: str | None = None
    project_config_snapshot_json: str | None = None
    duplicate_key: str | None = None
    status: str = "pending"
    failure_type: str | None = None
    output_text: str | None = None
    error_message: str | None = None
    chat_url: str | None = None
    chat_title: str | None = None
    base_resume_hash: str | None = None
    jd_hash: str | None = None
    output_format_hash: str | None = None
    prompt_hash: str | None = None
    output_hash: str | None = None
    resume_version: int = 1
    is_latest: bool = True
    previous_run_uid: str | None = None
    generation_reason: str = "new"
    started_at: str | None = None
    completed_at: str | None = None
    duration_seconds: float | None = None
    metrics: dict[str, Any] = field(default_factory=dict)
    id: int | None = None
    created_at: str | None = None


class RunStore:
    def __init__(self, db_path: str | Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_db()
        log_step(logger, "DB", "Database ready", path=str(self.db_path))

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_db(self) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS runs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    run_uid TEXT,
                    created_at TEXT NOT NULL,
                    run_date TEXT NOT NULL,
                    started_at TEXT,
                    completed_at TEXT,
                    duration_seconds REAL,
                    consultant_id TEXT,
                    consultant_name TEXT,
                    market_role TEXT,
                    job_id TEXT,
                    job_title TEXT,
                    job_company TEXT,
                    job_location TEXT,
                    project_id TEXT,
                    prompt_version TEXT,
                    project_url TEXT NOT NULL,
                    project_name TEXT,
                    output_format_profile TEXT,
                    project_type TEXT,
                    project_config_snapshot_json TEXT,
                    duplicate_key TEXT,
                    jd_text TEXT NOT NULL,
                    base_resume_text TEXT NOT NULL,
                    output_format_text TEXT NOT NULL,
                    prompt_text TEXT NOT NULL,
                    output_text TEXT,
                    status TEXT NOT NULL,
                    failure_type TEXT,
                    error_message TEXT,
                    chat_url TEXT,
                    chat_title TEXT,
                    base_resume_hash TEXT,
                    jd_hash TEXT,
                    output_format_hash TEXT,
                    prompt_hash TEXT,
                    output_hash TEXT,
                    resume_version INTEGER DEFAULT 1,
                    is_latest INTEGER DEFAULT 1,
                    previous_run_uid TEXT,
                    generation_reason TEXT DEFAULT 'new',
                    jd_word_count INTEGER,
                    resume_word_count INTEGER,
                    output_word_count INTEGER,
                    jd_char_count INTEGER,
                    resume_char_count INTEGER,
                    output_char_count INTEGER,
                    metrics_json TEXT
                )
                """
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_runs_created_at ON runs(created_at)"
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_runs_status ON runs(status)"
            )
            self._ensure_run_columns(conn)
            conn.execute(
                "CREATE UNIQUE INDEX IF NOT EXISTS idx_runs_run_uid ON runs(run_uid)"
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS run_artifacts (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    run_uid TEXT NOT NULL,
                    artifact_type TEXT NOT NULL,
                    file_path TEXT NOT NULL,
                    created_at TEXT NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS validation_results (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    run_uid TEXT NOT NULL,
                    validator_name TEXT NOT NULL,
                    passed INTEGER NOT NULL,
                    severity TEXT,
                    message TEXT,
                    details_json TEXT,
                    created_at TEXT NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS queue (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    run_uid TEXT NOT NULL,
                    input_json_path TEXT NOT NULL,
                    status TEXT NOT NULL,
                    priority INTEGER NOT NULL DEFAULT 100,
                    attempts INTEGER NOT NULL DEFAULT 0,
                    max_attempts INTEGER NOT NULL DEFAULT 1,
                    created_at TEXT NOT NULL,
                    started_at TEXT,
                    completed_at TEXT,
                    error_message TEXT
                )
                """
            )
            self._ensure_queue_columns(conn)
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_queue_status_priority ON queue(status, priority, created_at)"
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS callback_deliveries (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    run_uid TEXT NOT NULL,
                    callback_url TEXT NOT NULL,
                    result_json_path TEXT,
                    payload_json TEXT NOT NULL,
                    status TEXT NOT NULL,
                    attempts INTEGER NOT NULL DEFAULT 0,
                    max_attempts INTEGER NOT NULL DEFAULT 5,
                    next_attempt_at TEXT,
                    last_status_code INTEGER,
                    last_error TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT,
                    delivered_at TEXT
                )
                """
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_callbacks_status_due ON callback_deliveries(status, next_attempt_at)"
            )

    def _ensure_run_columns(self, conn: sqlite3.Connection) -> None:
        existing = {
            row["name"]
            for row in conn.execute("PRAGMA table_info(runs)").fetchall()
        }
        additions = {
            "run_uid": "TEXT",
            "consultant_id": "TEXT",
            "consultant_name": "TEXT",
            "market_role": "TEXT",
            "job_id": "TEXT",
            "job_title": "TEXT",
            "job_company": "TEXT",
            "job_location": "TEXT",
            "project_id": "TEXT",
            "prompt_version": "TEXT",
            "output_format_profile": "TEXT",
            "project_type": "TEXT",
            "project_config_snapshot_json": "TEXT",
            "duplicate_key": "TEXT",
            "failure_type": "TEXT",
            "base_resume_hash": "TEXT",
            "jd_hash": "TEXT",
            "output_format_hash": "TEXT",
            "prompt_hash": "TEXT",
            "output_hash": "TEXT",
            "resume_version": "INTEGER DEFAULT 1",
            "is_latest": "INTEGER DEFAULT 1",
            "previous_run_uid": "TEXT",
            "generation_reason": "TEXT DEFAULT 'new'",
        }
        for column, column_type in additions.items():
            if column not in existing:
                conn.execute(f"ALTER TABLE runs ADD COLUMN {column} {column_type}")

    def _ensure_queue_columns(self, conn: sqlite3.Connection) -> None:
        existing = {
            row["name"]
            for row in conn.execute("PRAGMA table_info(queue)").fetchall()
        }
        additions = {
            "attempts": "INTEGER NOT NULL DEFAULT 0",
            "max_attempts": "INTEGER NOT NULL DEFAULT 1",
        }
        for column, column_type in additions.items():
            if column not in existing:
                conn.execute(f"ALTER TABLE queue ADD COLUMN {column} {column_type}")

    @staticmethod
    def _word_count(text: str) -> int:
        return len(text.split())

    @staticmethod
    def _char_count(text: str) -> int:
        return len(text)

    def create_run(self, record: RunRecord) -> int:
        created_at = utc_now_iso()
        run_date = utc_now().date().isoformat()
        metrics_json = json.dumps(record.metrics or {}, ensure_ascii=False)

        with self._connect() as conn:
            cursor = conn.execute(
                """
                INSERT INTO runs (
                    run_uid, created_at, run_date, started_at, completed_at, duration_seconds,
                    consultant_id, consultant_name, market_role, job_id,
                    job_title, job_company, job_location, project_id, prompt_version,
                    project_url, project_name, output_format_profile, project_type,
                    project_config_snapshot_json, duplicate_key, jd_text, base_resume_text,
                    output_format_text, prompt_text, output_text, status,
                    failure_type, error_message, chat_url, chat_title,
                    base_resume_hash, jd_hash, output_format_hash, prompt_hash, output_hash,
                    resume_version, is_latest, previous_run_uid, generation_reason,
                    jd_word_count, resume_word_count, output_word_count,
                    jd_char_count, resume_char_count, output_char_count,
                    metrics_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    record.run_uid,
                    created_at,
                    run_date,
                    record.started_at,
                    record.completed_at,
                    record.duration_seconds,
                    record.consultant_id,
                    record.consultant_name,
                    record.market_role,
                    record.job_id,
                    record.job_title,
                    record.job_company,
                    record.job_location,
                    record.project_id,
                    record.prompt_version,
                    record.project_url,
                    record.project_name,
                    record.output_format_profile,
                    record.project_type,
                    record.project_config_snapshot_json,
                    record.duplicate_key,
                    record.jd_text,
                    record.base_resume_text,
                    record.output_format_text,
                    record.prompt_text,
                    record.output_text,
                    record.status,
                    record.failure_type,
                    record.error_message,
                    record.chat_url,
                    record.chat_title,
                    record.base_resume_hash,
                    record.jd_hash,
                    record.output_format_hash,
                    record.prompt_hash,
                    record.output_hash,
                    record.resume_version,
                    1 if record.is_latest else 0,
                    record.previous_run_uid,
                    record.generation_reason,
                    self._word_count(record.jd_text),
                    self._word_count(record.base_resume_text),
                    self._word_count(record.output_text or ""),
                    self._char_count(record.jd_text),
                    self._char_count(record.base_resume_text),
                    self._char_count(record.output_text or ""),
                    metrics_json,
                ),
            )
            run_id = int(cursor.lastrowid)
            log_step(
                logger,
                "DB",
                "Run record created",
                run_id=run_id,
                status=record.status,
                jd_chars=self._char_count(record.jd_text),
                resume_chars=self._char_count(record.base_resume_text),
            )
            return run_id

    def update_run(self, run_id: int, **fields: Any) -> None:
        if not fields:
            return

        if "metrics" in fields:
            fields["metrics_json"] = json.dumps(fields.pop("metrics"), ensure_ascii=False)

        columns = ", ".join(f"{key} = ?" for key in fields)
        values = list(fields.values()) + [run_id]

        with self._connect() as conn:
            conn.execute(f"UPDATE runs SET {columns} WHERE id = ?", values)

        log_debug_step(logger, "DB", "Run record updated", run_id=run_id, fields=list(fields.keys()))

    def get_run(self, run_id: int) -> dict[str, Any] | None:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM runs WHERE id = ?", (run_id,)).fetchone()
            if row is None:
                return None
            return dict(row)

    def get_run_by_uid(self, run_uid: str) -> dict[str, Any] | None:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM runs WHERE run_uid = ?", (run_uid,)).fetchone()
            if row is None:
                return None
            return dict(row)

    def list_runs(self, limit: int = 20) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT id, run_uid, created_at, run_date, status, failure_type,
                       consultant_id, job_id, resume_version, is_latest,
                       generation_reason, project_id, project_name, output_format_profile,
                       project_type, chat_title, duration_seconds,
                       output_word_count
                FROM runs
                ORDER BY id DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
            return [dict(row) for row in rows]

    def find_duplicate_success(
        self,
        *,
        consultant_id: str,
        job_id: str,
        base_resume_hash: str,
        jd_hash: str,
        output_format_hash: str,
        prompt_version: str,
        project_id: str | None = None,
        project_url: str | None = None,
        output_format_profile: str | None = None,
        duplicate_key: str | None = None,
    ) -> dict[str, Any] | None:
        if duplicate_key:
            with self._connect() as conn:
                row = conn.execute(
                    """
                    SELECT *
                    FROM runs
                    WHERE duplicate_key = ?
                      AND status IN ('VALIDATION_PASSED', 'NEEDS_REVIEW')
                      AND is_latest = 1
                    ORDER BY id DESC
                    LIMIT 1
                    """,
                    (duplicate_key,),
                ).fetchone()
                return dict(row) if row else None

        project_filter = ""
        params: list[Any] = [
            consultant_id,
            job_id,
            base_resume_hash,
            jd_hash,
            output_format_hash,
            prompt_version,
        ]
        if project_id:
            project_filter = "AND (COALESCE(project_id, '') = ? OR (project_id IS NULL AND project_url = ?))"
            params.append(project_id)
            params.append(project_url or "")
        elif project_url:
            project_filter = "AND project_url = ?"
            params.append(project_url)
        profile_filter = ""
        if output_format_profile:
            profile_filter = "AND COALESCE(output_format_profile, '') = ?"
            params.append(output_format_profile)
        with self._connect() as conn:
            row = conn.execute(
                f"""
                SELECT *
                FROM runs
                WHERE consultant_id = ?
                  AND job_id = ?
                  AND base_resume_hash = ?
                  AND jd_hash = ?
                  AND output_format_hash = ?
                  AND prompt_version = ?
                  {project_filter}
                  {profile_filter}
                  AND status IN ('VALIDATION_PASSED', 'NEEDS_REVIEW')
                  AND is_latest = 1
                ORDER BY id DESC
                LIMIT 1
                """,
                params,
            ).fetchone()
            return dict(row) if row else None

    def next_resume_version(self, consultant_id: str, job_id: str, project_id: str | None = None) -> int:
        project_filter = ""
        params: list[Any] = [consultant_id, job_id]
        if project_id:
            project_filter = "AND COALESCE(project_id, '') = ?"
            params.append(project_id)
        with self._connect() as conn:
            row = conn.execute(
                f"""
                SELECT MAX(resume_version) AS max_version
                FROM runs
                WHERE consultant_id = ? AND job_id = ?
                  {project_filter}
                """,
                params,
            ).fetchone()
            return int(row["max_version"] or 0) + 1

    def mark_previous_not_latest(
        self,
        consultant_id: str,
        job_id: str,
        current_run_uid: str,
        project_id: str | None = None,
    ) -> None:
        project_filter = ""
        params: list[Any] = [consultant_id, job_id, current_run_uid]
        if project_id:
            project_filter = "AND COALESCE(project_id, '') = ?"
            params.append(project_id)
        with self._connect() as conn:
            conn.execute(
                f"""
                UPDATE runs
                SET is_latest = 0
                WHERE consultant_id = ?
                  AND job_id = ?
                  AND run_uid != ?
                  {project_filter}
                """,
                params,
            )

    def add_artifact(self, run_uid: str, artifact_type: str, file_path: str) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO run_artifacts (run_uid, artifact_type, file_path, created_at)
                VALUES (?, ?, ?, ?)
                """,
                (run_uid, artifact_type, file_path, utc_now_iso()),
            )

    def add_validation_result(
        self,
        *,
        run_uid: str,
        validator_name: str,
        passed: bool,
        severity: str,
        message: str,
        details: dict[str, Any] | None = None,
    ) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO validation_results (
                    run_uid, validator_name, passed, severity, message, details_json, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    run_uid,
                    validator_name,
                    1 if passed else 0,
                    severity,
                    message,
                    json.dumps(details or {}, ensure_ascii=False),
                    utc_now_iso(),
                ),
            )

    def enqueue_run(
        self,
        *,
        run_uid: str,
        input_json_path: str,
        priority: int = 100,
        max_attempts: int = 1,
    ) -> int:
        with self._connect() as conn:
            cursor = conn.execute(
                """
                INSERT INTO queue (run_uid, input_json_path, status, priority, max_attempts, created_at)
                VALUES (?, ?, 'QUEUED', ?, ?, ?)
                """,
                (run_uid, input_json_path, priority, max_attempts, utc_now_iso()),
            )
            return int(cursor.lastrowid)

    def list_queue(self, limit: int = 20) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT id, run_uid, input_json_path, status, priority, attempts, max_attempts,
                       created_at, started_at, completed_at, error_message
                FROM queue
                ORDER BY
                  CASE status
                    WHEN 'RUNNING' THEN 0
                    WHEN 'QUEUED' THEN 1
                    WHEN 'FAILED' THEN 2
                    ELSE 3
                  END,
                  priority ASC,
                  created_at ASC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
            return [dict(row) for row in rows]

    def get_next_queued(self) -> dict[str, Any] | None:
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT *
                FROM queue
                WHERE status = 'QUEUED'
                ORDER BY priority ASC, created_at ASC
                LIMIT 1
                """
            ).fetchone()
            return dict(row) if row else None

    def update_queue_status(
        self,
        queue_id: int,
        *,
        status: str,
        error_message: str | None = None,
    ) -> None:
        fields: dict[str, Any] = {"status": status, "error_message": error_message}
        increment_attempts = False
        if status == "RUNNING":
            fields["started_at"] = utc_now_iso()
            increment_attempts = True
        if status in {"DONE", "FAILED", "DEAD"}:
            fields["completed_at"] = utc_now_iso()
        attempts_expr = ""
        if increment_attempts:
            attempts_expr = ", attempts = attempts + 1"
        columns = ", ".join(f"{key} = ?" for key in fields)
        values = list(fields.values()) + [queue_id]
        with self._connect() as conn:
            conn.execute(f"UPDATE queue SET {columns}{attempts_expr} WHERE id = ?", values)

    def requeue_retryable_failed(self) -> int:
        now = utc_now_iso()
        with self._connect() as conn:
            cursor = conn.execute(
                """
                UPDATE queue
                SET status = 'QUEUED',
                    error_message = NULL,
                    completed_at = NULL
                WHERE status = 'FAILED'
                  AND attempts < max_attempts
                """
            )
            conn.execute(
                """
                UPDATE queue
                SET status = 'DEAD'
                WHERE status = 'FAILED'
                  AND attempts >= max_attempts
                """
            )
            changed = int(cursor.rowcount)
        if changed:
            log_step(logger, "DB", "Retryable queue items requeued", count=changed, at=now)
        return changed

    def enqueue_callback(
        self,
        *,
        run_uid: str,
        callback_url: str,
        payload_json: str,
        result_json_path: str | None = None,
        max_attempts: int = 5,
        error_message: str | None = None,
    ) -> int:
        now = utc_now_iso()
        with self._connect() as conn:
            cursor = conn.execute(
                """
                INSERT INTO callback_deliveries (
                    run_uid, callback_url, result_json_path, payload_json, status,
                    max_attempts, next_attempt_at, last_error, created_at, updated_at
                ) VALUES (?, ?, ?, ?, 'PENDING', ?, ?, ?, ?, ?)
                """,
                (run_uid, callback_url, result_json_path, payload_json, max_attempts, now, error_message, now, now),
            )
            return int(cursor.lastrowid)

    def get_next_callback_due(self) -> dict[str, Any] | None:
        now = utc_now_iso()
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT *
                FROM callback_deliveries
                WHERE status IN ('PENDING', 'RETRYING')
                  AND attempts < max_attempts
                  AND (next_attempt_at IS NULL OR next_attempt_at <= ?)
                ORDER BY next_attempt_at ASC, created_at ASC
                LIMIT 1
                """,
                (now,),
            ).fetchone()
            return dict(row) if row else None

    def update_callback_delivery(
        self,
        delivery_id: int,
        *,
        delivered: bool,
        status_code: int | None = None,
        error_message: str | None = None,
        retry_delay_seconds: int = 60,
    ) -> None:
        now = utc_now()
        now_iso = now.isoformat()
        with self._connect() as conn:
            row = conn.execute(
                "SELECT attempts, max_attempts FROM callback_deliveries WHERE id = ?",
                (delivery_id,),
            ).fetchone()
            if row is None:
                return
            attempts = int(row["attempts"]) + 1
            max_attempts = int(row["max_attempts"])
            if delivered:
                status = "DELIVERED"
                delivered_at = now_iso
                next_attempt_at = None
            elif attempts >= max_attempts:
                status = "DEAD"
                delivered_at = None
                next_attempt_at = None
            else:
                status = "RETRYING"
                delivered_at = None
                next_attempt_at = datetime.fromtimestamp(
                    now.timestamp() + retry_delay_seconds,
                    tz=timezone.utc,
                ).isoformat()

            conn.execute(
                """
                UPDATE callback_deliveries
                SET status = ?,
                    attempts = ?,
                    next_attempt_at = ?,
                    last_status_code = ?,
                    last_error = ?,
                    updated_at = ?,
                    delivered_at = ?
                WHERE id = ?
                """,
                (
                    status,
                    attempts,
                    next_attempt_at,
                    status_code,
                    error_message,
                    now_iso,
                    delivered_at,
                    delivery_id,
                ),
            )

    def list_callbacks(self, limit: int = 20) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT id, run_uid, callback_url, status, attempts, max_attempts,
                       next_attempt_at, last_status_code, last_error, created_at,
                       updated_at, delivered_at
                FROM callback_deliveries
                ORDER BY id DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
            return [dict(row) for row in rows]
