"""Queue, compile, execute, and track local judge submissions."""

from __future__ import annotations

import atexit
import codecs
import copy
import json
import logging
import os
import queue
import secrets
import shlex
import shutil
import signal
import subprocess
import sys
import threading
import time
import traceback
from collections import OrderedDict
from pathlib import Path
from typing import Any, Callable

from .history import HistoryStore
from .languages import LANGUAGE_BY_ID

JOB_RETENTION = 100
MAX_LOG_BYTES = 128 * 1024


class EventTail:
    """Incrementally read newline-delimited JSON events from a growing file."""

    def __init__(self, path: Path):
        self.path = path
        self.offset = 0
        self.decoder = codecs.getincrementaldecoder("utf-8")("replace")
        self.buffer = ""

    def _read_available(self) -> None:
        try:
            with self.path.open("rb") as handle:
                handle.seek(self.offset)
                chunk = handle.read()
        except FileNotFoundError:
            return
        except OSError:
            return
        if not chunk:
            return
        self.offset += len(chunk)
        self.buffer += self.decoder.decode(chunk)

    def _flush_lines(self, callback: Callable[[dict[str, Any]], None]) -> None:
        while "\n" in self.buffer:
            line, self.buffer = self.buffer.split("\n", 1)
            line = line.strip()
            if not line:
                continue
            try:
                event = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(event, dict):
                callback(event)

    def poll(self, callback: Callable[[dict[str, Any]], None]) -> None:
        self._read_available()
        self._flush_lines(callback)

    def finish(self, callback: Callable[[dict[str, Any]], None]) -> None:
        self._read_available()
        self.buffer += self.decoder.decode(b"", final=True)
        self._flush_lines(callback)
        if self.buffer.strip():
            try:
                event = json.loads(self.buffer.strip())
            except json.JSONDecodeError:
                event = None
            if isinstance(event, dict):
                callback(event)
        self.buffer = ""


class JobManager:
    def __init__(
        self,
        repo_root: Path,
        runtime_dir: Path,
        environment: dict[str, Any],
        logger: logging.Logger | None = None,
    ):
        self.repo_root = Path(repo_root)
        self.runtime_dir = Path(runtime_dir)
        self.jobs_dir = self.runtime_dir / "jobs"
        self.jobs_dir.mkdir(parents=True, exist_ok=True)
        self.environment = environment
        self.logger = logger or logging.getLogger(__name__)
        self.history_store = HistoryStore(
            self.runtime_dir / "history" / "history.sqlite3", logger=self.logger
        )
        self.runner_path = Path(__file__).with_name("runner.py")
        self.compile_timeout = int(os.environ.get("JUDGE_COMPILE_TIMEOUT", "120"))
        self.run_timeout = int(os.environ.get("JUDGE_RUN_TIMEOUT", "240"))
        self.jobs: OrderedDict[str, dict[str, Any]] = OrderedDict()
        self._paths: dict[str, dict[str, Path]] = {}
        self._lock = threading.RLock()
        self._queue: queue.Queue[str] = queue.Queue()
        self._active_process: subprocess.Popen[bytes] | None = None
        self._cleanup_old_jobs()
        self._worker = threading.Thread(
            target=self._worker_loop, name="local-judge-worker", daemon=True
        )
        self._worker.start()
        atexit.register(self._cleanup_active_process)

    def _cleanup_old_jobs(self) -> None:
        try:
            directories = sorted(
                (path for path in self.jobs_dir.iterdir() if path.is_dir()),
                key=lambda path: path.stat().st_mtime,
                reverse=True,
            )
        except OSError:
            return
        for path in directories[JOB_RETENTION:]:
            try:
                if path.resolve().parent == self.jobs_dir.resolve():
                    shutil.rmtree(path, ignore_errors=True)
            except OSError:
                pass

    def submit(
        self,
        *,
        challenge_id: int,
        challenge_name: str,
        challenge_path: str,
        challenge_dir: Path,
        language: str,
        code: str,
        mode: str,
    ) -> dict[str, Any]:
        language_meta = LANGUAGE_BY_ID[language]
        job_id = secrets.token_hex(8)
        while job_id in self.jobs:
            job_id = secrets.token_hex(8)
        job_dir = self.jobs_dir / job_id
        solution_path = job_dir / f"solution.{language_meta['extension']}"
        library_path = job_dir / "solution.so"
        fake_now = time.time()
        job: dict[str, Any] = {
            "id": job_id,
            "challenge_id": challenge_id,
            "challenge_name": challenge_name,
            "challenge_path": challenge_path,
            "language": language,
            "mode": mode,
            "status": "queued",
            "stage": "queued",
            "verdict": None,
            "compile": None,
            "functional": None,
            "performance": None,
            "error": None,
            "logs": "",
            "progress": {
                "total_tests": None,
                "completed_tests": 0,
                "passed_tests": 0,
                "current_test": None,
                "current_index": None,
                "benchmark": None,
            },
            "created_at": fake_now,
            "started_at": None,
            "finished_at": None,
            "elapsed_ms": 0,
            "limits": {
                "compile_timeout_seconds": self.compile_timeout,
                "run_timeout_seconds": self.run_timeout,
            },
        }
        try:
            job_dir.mkdir(parents=True, exist_ok=False)
            solution_path.write_text(code, encoding="utf-8")
        except OSError:
            shutil.rmtree(job_dir, ignore_errors=True)
            raise
        with self._lock:
            self.jobs[job_id] = job
            self._paths[job_id] = {
                "dir": job_dir,
                "solution": solution_path,
                "library": library_path,
                "challenge_dir": Path(challenge_dir),
                "events": job_dir / "events.jsonl",
                "result": job_dir / "result.json",
                "log": job_dir / "runtime.log",
            }
        self.logger.info(
            "Queued job %s: %s (%s, %s)", job_id, challenge_name, language, mode
        )
        self._queue.put(job_id)
        return copy.deepcopy(job)

    def get(self, job_id: str) -> dict[str, Any] | None:
        with self._lock:
            job = self.jobs.get(job_id)
            return copy.deepcopy(job) if job is not None else None

    def list_jobs(self, limit: int = 20) -> list[dict[str, Any]]:
        with self._lock:
            recent = list(self.jobs.values())[-limit:]
            return [copy.deepcopy(job) for job in reversed(recent)]

    def _update(self, job_id: str, **fields: Any) -> None:
        with self._lock:
            job = self.jobs.get(job_id)
            if job is not None:
                job.update(fields)

    def _worker_loop(self) -> None:
        while True:
            job_id = self._queue.get()
            try:
                self._run_job(job_id)
            except BaseException as exc:  # pragma: no cover - defensive
                self.logger.exception("Unexpected judge failure for job %s", job_id)
                with self._lock:
                    job = self.jobs.get(job_id)
                    if job is not None:
                        job["status"] = "completed"
                        job["stage"] = "done"
                        job["verdict"] = "internal_error"
                        job["error"] = f"Judge failure: {type(exc).__name__}: {exc}"
                        job["finished_at"] = time.time()
                        job["logs"] = (job.get("logs") or "") + "\n" + traceback.format_exc()
            finally:
                self._save_history(job_id)
                self._queue.task_done()

    def _save_history(self, job_id: str) -> None:
        """Persist the final code/result snapshot outside the disposable job dir."""
        with self._lock:
            job = self.jobs.get(job_id)
            paths = self._paths.get(job_id)
            job_snapshot = copy.deepcopy(job) if job is not None else None
        if job_snapshot is None or paths is None:
            return
        if job_snapshot.get("status") != "completed":
            return
        try:
            code = paths["solution"].read_text(encoding="utf-8")
        except (OSError, UnicodeError):
            self.logger.warning(
                "Could not read the source file for job %s while saving history", job_id
            )
            return
        try:
            self.history_store.record_job(job_snapshot, code)
        except Exception:
            self.logger.exception("Could not save history for job %s", job_id)

    def _apply_event(self, job_id: str, event: dict[str, Any]) -> None:
        kind = event.get("event")
        with self._lock:
            job = self.jobs.get(job_id)
            if job is None:
                return
            progress = job["progress"]
            if kind == "stage":
                stage = event.get("stage")
                if stage == "loading":
                    stage = "preparing"
                if stage in {"preparing", "functional", "performance"}:
                    job["stage"] = stage
            elif kind == "tests":
                total = int(event.get("total") or 0)
                progress["total_tests"] = total
                progress["completed_tests"] = 0
                progress["passed_tests"] = 0
                progress["current_test"] = None
                progress["current_index"] = None
                job["functional"] = {
                    "passed": 0,
                    "total": total,
                    "tests": [],
                    "partial": True,
                }
            elif kind == "test_start":
                progress["current_test"] = event.get("label")
                progress["current_index"] = event.get("index")
            elif kind == "test_end":
                entry = event.get("entry")
                if isinstance(entry, dict):
                    functional = job.get("functional")
                    if not isinstance(functional, dict):
                        functional = {"passed": 0, "total": None, "tests": [], "partial": True}
                    tests = functional.get("tests")
                    if not isinstance(tests, list):
                        tests = []
                    tests.append(entry)
                    functional["tests"] = tests
                    functional["passed"] = sum(
                        1 for item in tests if isinstance(item, dict) and item.get("passed")
                    )
                    job["functional"] = functional
                    progress["completed_tests"] = len(tests)
                    progress["passed_tests"] = functional["passed"]
                    progress["current_test"] = None
                    progress["current_index"] = None
            elif kind == "benchmark":
                progress["benchmark"] = {
                    "completed": event.get("completed"),
                    "total": event.get("total"),
                    "phase": event.get("phase"),
                }

    def _run_command(
        self,
        command: list[str],
        *,
        cwd: Path,
        timeout: int,
        env: dict[str, str] | None = None,
    ) -> tuple[int, str, bool]:
        try:
            process = subprocess.Popen(
                command,
                cwd=str(cwd),
                env=env,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                start_new_session=True,
            )
        except OSError as exc:
            return 127, f"{type(exc).__name__}: {exc}", False
        self._set_active_process(process)
        timed_out = False
        try:
            try:
                output, _ = process.communicate(timeout=timeout)
            except subprocess.TimeoutExpired:
                timed_out = True
                self._kill_process_group(process)
                try:
                    output, _ = process.communicate(timeout=5)
                except subprocess.TimeoutExpired:
                    output = b""
            return (
                process.returncode if process.returncode is not None else -1,
                output.decode("utf-8", errors="replace"),
                timed_out,
            )
        finally:
            self._set_active_process(None)

    def _compile(
        self, job: dict[str, Any], paths: dict[str, Path], job_id: str
    ) -> tuple[bool, str]:
        language = job["language"]
        solution_path = paths["solution"]
        started = time.perf_counter()
        if language == "cuda":
            nvcc = self.environment.get("nvcc") or shutil.which("nvcc")
            if not nvcc:
                log = "Could not find nvcc. Install CUDA 13.4 or later in WSL."
                duration_ms = round((time.perf_counter() - started) * 1000, 3)
                with self._lock:
                    current = self.jobs.get(job_id)
                    if current is not None:
                        current["compile"] = {
                            "ok": False,
                            "duration_ms": duration_ms,
                            "log": log,
                        }
                return False, log
            command = [
                nvcc,
                "-O3",
                "-std=c++17",
                "--shared",
                "-Xcompiler",
                "-fPIC",
                "--expt-relaxed-constexpr",
                "--expt-extended-lambda",
            ]
            compute_capability = self.environment.get("gpu", {}).get("compute_capability")
            if compute_capability:
                architecture = "sm_" + str(compute_capability).replace(".", "")
                command.append(f"-arch={architecture}")
            nvcc_path = Path(nvcc).resolve()
            cuda_home = nvcc_path.parent.parent
            lib_candidates = [
                cuda_home / "targets" / "x86_64-linux" / "lib",
                cuda_home / "lib64",
                Path("/usr/local/cuda/lib64"),
            ]
            lib_dir = next(
                (candidate for candidate in lib_candidates if candidate.is_dir()), None
            )
            command += [str(solution_path), "-o", str(paths["library"])]
            if lib_dir is not None:
                command += [
                    "-L",
                    str(lib_dir),
                    "-Xlinker",
                    f"-rpath,{lib_dir}",
                ]
            env = os.environ.copy()
            returncode, output, timed_out = self._run_command(
                command, cwd=paths["dir"], timeout=self.compile_timeout, env=env
            )
            log = f"$ {shlex.join(command)}\n{output}"
            if timed_out:
                log += f"\nCompilation timed out after {self.compile_timeout}s."
            ok = returncode == 0 and paths["library"].is_file() and not timed_out
        else:
            command = [sys.executable, "-m", "py_compile", str(solution_path)]
            env = os.environ.copy()
            env["PYTHONIOENCODING"] = "utf-8"
            returncode, output, timed_out = self._run_command(
                command, cwd=paths["dir"], timeout=self.compile_timeout, env=env
            )
            log = f"$ {shlex.join(command)}\n{output}"
            if timed_out:
                log += f"\nCompilation timed out after {self.compile_timeout}s."
            ok = returncode == 0 and not timed_out

        duration_ms = round((time.perf_counter() - started) * 1000, 3)
        log = log if len(log) <= MAX_LOG_BYTES else log[-MAX_LOG_BYTES:]
        with self._lock:
            job = self.jobs.get(job_id)
            if job is not None:
                job["compile"] = {
                    "ok": ok,
                    "duration_ms": duration_ms,
                    "log": log,
                }
        return ok, log

    def _run_runner(
        self,
        job: dict[str, Any],
        paths: dict[str, Path],
        job_id: str,
        challenge_dir: Path,
    ) -> tuple[bool, dict[str, Any] | None, int]:
        events_path = paths["events"]
        result_path = paths["result"]
        log_path = paths["log"]
        for stale in (events_path, result_path, log_path):
            try:
                stale.unlink()
            except FileNotFoundError:
                pass
        command = [
            sys.executable,
            str(self.runner_path),
            "--challenge",
            str(challenge_dir),
            "--language",
            job["language"],
            "--solution",
            str(paths["solution"]),
            "--mode",
            job["mode"],
            "--result",
            str(result_path),
            "--events",
            str(events_path),
        ]
        if job["language"] == "cuda":
            command += ["--library", str(paths["library"])]
        child_env = os.environ.copy()
        child_env["PYTHONUNBUFFERED"] = "1"
        child_env["PYTHONIOENCODING"] = "utf-8"
        tail = EventTail(events_path)
        timed_out = False
        started = time.monotonic()
        with log_path.open("wb") as log_handle:
            try:
                process = subprocess.Popen(
                    command,
                    cwd=str(paths["dir"]),
                    env=child_env,
                    stdout=log_handle,
                    stderr=subprocess.STDOUT,
                    start_new_session=True,
                )
            except OSError as exc:
                return False, None, 127
            self._set_active_process(process)
            try:
                while True:
                    tail.poll(lambda event: self._apply_event(job_id, event))
                    if process.poll() is not None:
                        break
                    if time.monotonic() - started > self.run_timeout:
                        timed_out = True
                        self._kill_process_group(process)
                        try:
                            process.wait(timeout=5)
                        except subprocess.TimeoutExpired:
                            process.kill()
                        break
                    time.sleep(0.1)
                tail.finish(lambda event: self._apply_event(job_id, event))
                try:
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    pass
            finally:
                self._set_active_process(None)
        return timed_out, self._read_result(result_path), process.returncode or 0

    def _run_job(self, job_id: str) -> None:
        with self._lock:
            job = self.jobs.get(job_id)
            paths = self._paths.get(job_id)
        if job is None or paths is None:
            return
        started_at = time.time()
        self._update(job_id, status="running", started_at=started_at, stage="compiling")
        self.logger.info("Job %s started", job_id)

        compile_ok, compile_log = self._compile(job, paths, job_id)
        if not compile_ok:
            finished_at = time.time()
            with self._lock:
                current = self.jobs.get(job_id)
                if current is not None:
                    current["status"] = "completed"
                    current["stage"] = "done"
                    current["verdict"] = "compile_error"
                    current["error"] = "Compilation failed"
                    current["logs"] = compile_log
                    current["finished_at"] = finished_at
                    current["elapsed_ms"] = round((finished_at - started_at) * 1000, 3)
            self.logger.info("Job %s finished: compile_error", job_id)
            return

        self._update(job_id, stage="preparing")
        timed_out, result, returncode = self._run_runner(
            job, paths, job_id, paths["challenge_dir"]
        )
        finished_at = time.time()
        log_text = self._read_log(paths["log"])
        with self._lock:
            current = self.jobs.get(job_id)
            if current is None:
                return
            current["logs"] = log_text
            current["finished_at"] = finished_at
            current["elapsed_ms"] = round((finished_at - started_at) * 1000, 3)
            current["status"] = "completed"
            current["stage"] = "done"
            if timed_out:
                current["verdict"] = "time_limit_exceeded"
                current["error"] = (
                    f"Execution exceeded the {self.run_timeout}s limit"
                )
                current["performance"] = None
                functional = current.get("functional")
                if not isinstance(functional, dict):
                    functional = {"passed": 0, "total": 0, "tests": []}
                functional["partial"] = True
                current["functional"] = functional
            elif isinstance(result, dict):
                current["verdict"] = result.get("verdict") or "internal_error"
                current["functional"] = result.get("functional")
                current["performance"] = result.get("performance")
                current["error"] = result.get("error")
            else:
                current["verdict"] = "runtime_error"
                current["error"] = (
                    f"Runner exited without writing a result (exit code {returncode})"
                )
                functional = current.get("functional")
                if not isinstance(functional, dict):
                    functional = {"passed": 0, "total": 0, "tests": []}
                functional["partial"] = True
                current["functional"] = functional
        self.logger.info(
            "Job %s finished: %s", job_id, self.jobs[job_id].get("verdict")
        )

    @staticmethod
    def _read_result(path: Path) -> dict[str, Any] | None:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return None
        return data if isinstance(data, dict) else None

    @staticmethod
    def _read_log(path: Path) -> str:
        try:
            data = path.read_bytes()
        except OSError:
            return ""
        if len(data) > MAX_LOG_BYTES:
            return "[earlier output truncated]\n" + data[-MAX_LOG_BYTES:].decode(
                "utf-8", errors="replace"
            )
        return data.decode("utf-8", errors="replace")

    def _set_active_process(self, process: subprocess.Popen[bytes] | None) -> None:
        with self._lock:
            self._active_process = process

    @staticmethod
    def _kill_process_group(process: subprocess.Popen[bytes]) -> None:
        if process.poll() is not None:
            return
        try:
            os.killpg(os.getpgid(process.pid), signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            try:
                process.kill()
            except OSError:
                pass

    def _cleanup_active_process(self) -> None:
        process = self._active_process
        if process is not None and process.poll() is None:
            self._kill_process_group(process)
