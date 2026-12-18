"""Persistent submission history stored in a local SQLite database."""

from __future__ import annotations

import json
import logging
import math
import sqlite3
import threading
from contextlib import closing
from pathlib import Path
from typing import Any


SCHEMA_VERSION = 1


def _finite_float(value: Any) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _int_or_none(value: Any) -> int | None:
    try:
        number = int(value)
    except (TypeError, ValueError):
        return None
    return number


class HistoryStore:
    """Store completed submissions without keeping compiled artifacts around."""

    def __init__(self, path: Path, logger: logging.Logger | None = None):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.logger = logger or logging.getLogger(__name__)
        self._lock = threading.RLock()
        self._initialize()

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(str(self.path), timeout=30)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA busy_timeout = 30000")
        return connection

    def _initialize(self) -> None:
        with self._lock, closing(self._connect()) as connection:
            connection.execute("PRAGMA journal_mode = WAL")
            connection.execute("PRAGMA synchronous = NORMAL")
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS history (
                    id TEXT PRIMARY KEY,
                    challenge_id INTEGER NOT NULL,
                    challenge_name TEXT NOT NULL,
                    language TEXT NOT NULL,
                    mode TEXT NOT NULL,
                    status TEXT NOT NULL,
                    verdict TEXT,
                    created_at REAL,
                    started_at REAL,
                    finished_at REAL,
                    elapsed_ms REAL,
                    error TEXT,
                    code TEXT NOT NULL,
                    result_json TEXT NOT NULL,
                    tests_passed INTEGER,
                    tests_total INTEGER,
                    median_ms REAL,
                    compile_ok INTEGER,
                    compile_ms REAL,
                    code_bytes INTEGER
                )
                """
            )
            connection.execute(
                "CREATE INDEX IF NOT EXISTS idx_history_challenge_time "
                "ON history(challenge_id, created_at DESC)"
            )
            connection.execute(
                "CREATE INDEX IF NOT EXISTS idx_history_challenge_mode "
                "ON history(challenge_id, mode, created_at DESC)"
            )
            connection.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
            connection.commit()

    @staticmethod
    def _row_to_summary(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "id": row["id"],
            "challenge_id": row["challenge_id"],
            "challenge_name": row["challenge_name"],
            "language": row["language"],
            "mode": row["mode"],
            "status": row["status"],
            "verdict": row["verdict"],
            "created_at": row["created_at"],
            "finished_at": row["finished_at"],
            "elapsed_ms": row["elapsed_ms"],
            "tests_passed": row["tests_passed"],
            "tests_total": row["tests_total"],
            "median_ms": row["median_ms"],
            "compile_ok": None if row["compile_ok"] is None else bool(row["compile_ok"]),
            "compile_ms": row["compile_ms"],
            "code_bytes": row["code_bytes"],
        }

    def record_job(self, job: dict[str, Any], code: str) -> None:
        """Insert or replace a completed job snapshot."""
        functional = job.get("functional") if isinstance(job.get("functional"), dict) else {}
        performance = (
            job.get("performance") if isinstance(job.get("performance"), dict) else {}
        )
        compile_result = job.get("compile") if isinstance(job.get("compile"), dict) else {}
        compile_ok = compile_result.get("ok")
        code_text = code if isinstance(code, str) else ""

        result_payload = {
            "compile": job.get("compile"),
            "functional": job.get("functional"),
            "performance": job.get("performance"),
            "logs": job.get("logs") or "",
            "error": job.get("error"),
            "limits": job.get("limits"),
        }

        values = (
            job["id"],
            int(job["challenge_id"]),
            str(job.get("challenge_name") or ""),
            str(job.get("language") or ""),
            str(job.get("mode") or "submit"),
            str(job.get("status") or "completed"),
            job.get("verdict"),
            _finite_float(job.get("created_at")),
            _finite_float(job.get("started_at")),
            _finite_float(job.get("finished_at")),
            _finite_float(job.get("elapsed_ms")),
            job.get("error"),
            code_text,
            json.dumps(result_payload, ensure_ascii=False),
            _int_or_none(functional.get("passed")),
            _int_or_none(functional.get("total")),
            _finite_float(performance.get("median_ms")),
            None if compile_ok is None else int(bool(compile_ok)),
            _finite_float(compile_result.get("duration_ms")),
            len(code_text.encode("utf-8")),
        )

        with self._lock, closing(self._connect()) as connection:
            connection.execute(
                """
                INSERT INTO history (
                    id, challenge_id, challenge_name, language, mode, status, verdict,
                    created_at, started_at, finished_at, elapsed_ms, error, code,
                    result_json, tests_passed, tests_total, median_ms, compile_ok,
                    compile_ms, code_bytes
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    challenge_id = excluded.challenge_id,
                    challenge_name = excluded.challenge_name,
                    language = excluded.language,
                    mode = excluded.mode,
                    status = excluded.status,
                    verdict = excluded.verdict,
                    created_at = excluded.created_at,
                    started_at = excluded.started_at,
                    finished_at = excluded.finished_at,
                    elapsed_ms = excluded.elapsed_ms,
                    error = excluded.error,
                    code = excluded.code,
                    result_json = excluded.result_json,
                    tests_passed = excluded.tests_passed,
                    tests_total = excluded.tests_total,
                    median_ms = excluded.median_ms,
                    compile_ok = excluded.compile_ok,
                    compile_ms = excluded.compile_ms,
                    code_bytes = excluded.code_bytes
                """,
                values,
            )
            connection.commit()

    def list_jobs(
        self,
        *,
        challenge_id: int | None = None,
        mode: str | None = None,
        language: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[list[dict[str, Any]], int]:
        clauses: list[str] = []
        params: list[Any] = []
        if challenge_id is not None:
            clauses.append("challenge_id = ?")
            params.append(int(challenge_id))
        if mode:
            clauses.append("mode = ?")
            params.append(mode)
        if language:
            clauses.append("language = ?")
            params.append(language)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        safe_limit = max(1, min(int(limit), 200))
        safe_offset = max(0, int(offset))

        with self._lock, closing(self._connect()) as connection:
            total = connection.execute(
                f"SELECT COUNT(*) AS count FROM history {where}", params
            ).fetchone()["count"]
            rows = connection.execute(
                f"""
                SELECT id, challenge_id, challenge_name, language, mode, status, verdict,
                       created_at, finished_at, elapsed_ms, tests_passed, tests_total,
                       median_ms, compile_ok, compile_ms, code_bytes
                FROM history
                {where}
                ORDER BY created_at DESC, id DESC
                LIMIT ? OFFSET ?
                """,
                [*params, safe_limit, safe_offset],
            ).fetchall()
        return [self._row_to_summary(row) for row in rows], int(total)

    def get_job(self, job_id: str) -> dict[str, Any] | None:
        with self._lock, closing(self._connect()) as connection:
            row = connection.execute(
                "SELECT * FROM history WHERE id = ?", (job_id,)
            ).fetchone()
        if row is None:
            return None

        detail = self._row_to_summary(row)
        detail["started_at"] = row["started_at"]
        detail["code"] = row["code"]
        try:
            payload = json.loads(row["result_json"])
        except (TypeError, json.JSONDecodeError):
            payload = {}
        if not isinstance(payload, dict):
            payload = {}
        for key in ("compile", "functional", "performance", "logs", "error", "limits"):
            detail[key] = payload.get(key)
        detail["error"] = detail.get("error") if detail.get("error") is not None else row["error"]
        return detail
