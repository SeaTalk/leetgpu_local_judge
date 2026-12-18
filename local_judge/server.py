"""FastAPI server for the local LeetGPU-style judge."""

from __future__ import annotations

import json
import logging
import os
import subprocess
import sys
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Literal

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import __version__
from .jobs import JobManager
from .languages import LANGUAGES, LOCAL_SUPPORTED_LANGUAGE_IDS
from .registry import ChallengeRegistry

ROOT = Path(__file__).resolve().parent.parent
STATIC_DIR = Path(__file__).resolve().parent / "static"
RUNTIME_DIR = Path(__file__).resolve().parent / ".runtime"
MAX_CODE_BYTES = 512 * 1024

logging.basicConfig(
    level=os.environ.get("JUDGE_LOG_LEVEL", "INFO"),
    format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
)
logger = logging.getLogger("local_judge")


def _fallback_environment(reason: str) -> dict[str, Any]:
    return {
        "probe_ok": False,
        "probe_error": reason,
        "python": sys.version.split()[0],
        "python_executable": sys.executable,
        "gpu": {},
        "torch": None,
        "torch_cuda": None,
        "triton": None,
        "nvcc": None,
        "cuda_toolkit": None,
        "languages": {
            language_id: {"available": False, "reason": reason}
            for language_id in ("cuda", "pytorch", "triton")
        },
    }


def probe_environment() -> dict[str, Any]:
    probe_path = Path(__file__).with_name("probe_env.py")
    try:
        completed = subprocess.run(
            [sys.executable, str(probe_path)],
            capture_output=True,
            text=True,
            timeout=120,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return _fallback_environment(f"Could not run environment probe: {exc}")
    if completed.returncode != 0:
        return _fallback_environment(
            f"Environment probe exited with code {completed.returncode}: "
            f"{(completed.stderr or completed.stdout).strip()[-1000:]}"
        )
    output = (completed.stdout or "").strip()
    data = None
    try:
        data = json.loads(output)
    except json.JSONDecodeError:
        for line in reversed(output.splitlines()):
            line = line.strip()
            if line.startswith("{"):
                try:
                    data = json.loads(line)
                except json.JSONDecodeError:
                    continue
                break
    if not isinstance(data, dict):
        return _fallback_environment("Environment probe did not emit JSON")
    data["probe_ok"] = True
    data.setdefault("gpu", {})
    data.setdefault("languages", {})
    return data


environment = probe_environment()
registry = ChallengeRegistry(ROOT, environment)
job_manager = JobManager(ROOT, RUNTIME_DIR, environment, logger=logger)


def _language_catalog() -> list[dict[str, Any]]:
    catalog = []
    for language in LANGUAGES:
        runtime = environment.get("languages", {}).get(language["id"], {})
        if language["local_supported"]:
            available = bool(runtime.get("available"))
            reason = None if available else (
                runtime.get("reason") or f"{language['label']} runtime is unavailable"
            )
        else:
            available = False
            reason = f"The local judge does not support {language['label']} yet"
        catalog.append(
            {
                "id": language["id"],
                "label": language["label"],
                "extension": language["extension"],
                "editor_mode": language["editor_mode"],
                "local_supported": language["local_supported"],
                "available": available,
                "reason": reason,
            }
        )
    return catalog


def _env_int(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, default))
    except (TypeError, ValueError):
        return default


@asynccontextmanager
async def lifespan(_app: FastAPI):
    logger.info(
        "Local judge ready: %s challenge(s), GPU=%s, CUDA toolkit=%s, torch=%s",
        len(registry.list_challenges()),
        environment.get("gpu", {}).get("name"),
        environment.get("cuda_toolkit"),
        environment.get("torch"),
    )
    yield


app = FastAPI(
    title="LeetGPU Local",
    version=__version__,
    description="A local LeetGPU-style judge for the leetgpu-challenges problem set.",
    lifespan=lifespan,
)


@app.middleware("http")
async def _local_headers(request, call_next):
    response = await call_next(request)
    path = request.url.path
    if path == "/" or path.startswith("/api/") or path.startswith("/static/"):
        response.headers["Cache-Control"] = "no-store"
    response.headers["X-Content-Type-Options"] = "nosniff"
    return response


class SubmissionPayload(BaseModel):
    challenge_id: int = Field(ge=1)
    language: str
    code: str = Field(min_length=1)
    mode: Literal["run", "submit"] = "submit"


@app.get("/api/health")
def health() -> dict[str, Any]:
    return {
        "status": "ok",
        "time": time.time(),
        "probe_ok": environment.get("probe_ok", False),
    }


@app.get("/api/meta")
def meta() -> dict[str, Any]:
    gpu = environment.get("gpu", {})
    display_environment = {
        "python": environment.get("python"),
        "torch": environment.get("torch"),
        "torch_cuda": environment.get("torch_cuda"),
        "triton": environment.get("triton"),
        "cuda_toolkit": environment.get("cuda_toolkit"),
        "nvcc": environment.get("nvcc"),
        "gpu": gpu,
        "probe_ok": environment.get("probe_ok", False),
        "probe_error": environment.get("probe_error"),
    }
    challenges = registry.list_challenges()
    counts = {"all": len(challenges)}
    for difficulty in ("easy", "medium", "hard"):
        counts[difficulty] = sum(
            1 for challenge in challenges if challenge["difficulty"] == difficulty
        )
    return {
        "app": {"name": "LeetGPU Local", "version": __version__},
        "environment": display_environment,
        "languages": _language_catalog(),
        "challenges": {"count": len(challenges), "counts": counts},
        "limits": {
            "compile_timeout_seconds": job_manager.compile_timeout,
            "run_timeout_seconds": job_manager.run_timeout,
            "benchmark_runs": _env_int("JUDGE_BENCH_RUNS", 15),
            "benchmark_warmups": _env_int("JUDGE_BENCH_WARMUPS", 2),
            "l2_flush_mb": _env_int("JUDGE_L2_FLUSH_MB", 128),
            "max_code_bytes": MAX_CODE_BYTES,
        },
    }


@app.get("/api/challenges")
def list_challenges() -> dict[str, Any]:
    challenges = registry.list_challenges()
    counts = {"all": len(challenges)}
    for difficulty in ("easy", "medium", "hard"):
        counts[difficulty] = sum(
            1 for challenge in challenges if challenge["difficulty"] == difficulty
        )
    return {"challenges": challenges, "counts": counts}


@app.get("/api/challenges/{challenge_id}")
def get_challenge(challenge_id: int) -> dict[str, Any]:
    challenge = registry.get_challenge(challenge_id)
    if challenge is None:
        raise HTTPException(status_code=404, detail="Challenge not found")
    return challenge


@app.post("/api/submissions", status_code=202)
def create_submission(payload: SubmissionPayload):
    if len(payload.code.encode("utf-8")) > MAX_CODE_BYTES:
        raise HTTPException(
            status_code=413,
            detail=f"Source code is larger than the {MAX_CODE_BYTES // 1024} KB limit",
        )
    if not payload.code.strip():
        raise HTTPException(status_code=400, detail="Source code cannot be empty")
    challenge = registry.get_challenge(payload.challenge_id)
    if challenge is None:
        raise HTTPException(status_code=404, detail="Challenge not found")
    language = next(
        (item for item in challenge["languages"] if item["id"] == payload.language), None
    )
    if language is None:
        raise HTTPException(status_code=400, detail="Unknown language")
    if not language["available"]:
        raise HTTPException(
            status_code=400,
            detail=language.get("reason") or "Language is not available",
        )
    if payload.language not in LOCAL_SUPPORTED_LANGUAGE_IDS:
        raise HTTPException(status_code=400, detail="Language is not supported locally")
    challenge_dir = ROOT / "challenges" / challenge["path"]
    if not (challenge_dir / "challenge.py").is_file():
        raise HTTPException(status_code=500, detail="Challenge files are missing")
    try:
        job = job_manager.submit(
            challenge_id=challenge["id"],
            challenge_name=challenge["name"],
            challenge_path=challenge["path"],
            challenge_dir=challenge_dir,
            language=payload.language,
            code=payload.code,
            mode=payload.mode,
        )
    except OSError as exc:
        raise HTTPException(status_code=500, detail=f"Could not save submission: {exc}") from exc
    return JSONResponse(status_code=202, content=job)


@app.get("/api/submissions")
def list_submissions() -> dict[str, Any]:
    return {"submissions": job_manager.list_jobs(limit=20)}


@app.get("/api/submissions/{job_id}")
def get_submission(job_id: str) -> dict[str, Any]:
    job = job_manager.get(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="Submission not found")
    return job


@app.get("/api/history")
def list_history(
    challenge_id: int | None = Query(default=None, ge=1),
    mode: Literal["run", "submit"] | None = Query(default=None),
    language: str | None = Query(default=None, max_length=32),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
) -> dict[str, Any]:
    items, total = job_manager.history_store.list_jobs(
        challenge_id=challenge_id,
        mode=mode,
        language=language,
        limit=limit,
        offset=offset,
    )
    return {"items": items, "total": total, "limit": limit, "offset": offset}


@app.get("/api/history/{job_id}")
def get_history(job_id: str) -> dict[str, Any]:
    entry = job_manager.history_store.get_job(job_id)
    if entry is None:
        raise HTTPException(status_code=404, detail="History entry not found")
    return entry


app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


@app.get("/")
def index() -> FileResponse:
    return FileResponse(STATIC_DIR / "index.html")
