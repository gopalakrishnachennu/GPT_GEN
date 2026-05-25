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
    status: str = "pending"
    output_text: str | None = None
    error_message: str | None = None
    chat_url: str | None = None
    chat_title: str | None = None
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
                    created_at TEXT NOT NULL,
                    run_date TEXT NOT NULL,
                    started_at TEXT,
                    completed_at TEXT,
                    duration_seconds REAL,
                    project_url TEXT NOT NULL,
                    project_name TEXT,
                    jd_text TEXT NOT NULL,
                    base_resume_text TEXT NOT NULL,
                    output_format_text TEXT NOT NULL,
                    prompt_text TEXT NOT NULL,
                    output_text TEXT,
                    status TEXT NOT NULL,
                    error_message TEXT,
                    chat_url TEXT,
                    chat_title TEXT,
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
                    created_at, run_date, started_at, completed_at, duration_seconds,
                    project_url, project_name, jd_text, base_resume_text,
                    output_format_text, prompt_text, output_text, status,
                    error_message, chat_url, chat_title,
                    jd_word_count, resume_word_count, output_word_count,
                    jd_char_count, resume_char_count, output_char_count,
                    metrics_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    created_at,
                    run_date,
                    record.started_at,
                    record.completed_at,
                    record.duration_seconds,
                    record.project_url,
                    record.project_name,
                    record.jd_text,
                    record.base_resume_text,
                    record.output_format_text,
                    record.prompt_text,
                    record.output_text,
                    record.status,
                    record.error_message,
                    record.chat_url,
                    record.chat_title,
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

    def list_runs(self, limit: int = 20) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT id, created_at, run_date, status, chat_title, duration_seconds, output_word_count FROM runs ORDER BY id DESC LIMIT ?",
                (limit,),
            ).fetchall()
            return [dict(row) for row in rows]
