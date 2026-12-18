"""Print a JSON description of the local GPU/Python runtime.

This runs in a short-lived subprocess at server startup so the web process never
has to import torch just to list challenges.
"""

from __future__ import annotations

import glob
import importlib.metadata
import json
import platform
import re
import shutil
import subprocess
import sys
import sysconfig
from pathlib import Path
from typing import Any


def _run(command: list[str], timeout: int = 20) -> str:
    try:
        completed = subprocess.run(
            command,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
        return (completed.stdout or "") + (completed.stderr or "")
    except (OSError, subprocess.SubprocessError):
        return ""


def _find_nvcc() -> str | None:
    found = shutil.which("nvcc")
    if found:
        return found
    candidates = sorted(glob.glob("/usr/local/cuda-*/bin/nvcc"))
    for candidate in reversed(candidates):
        if Path(candidate).is_file():
            return candidate
    default = Path("/usr/local/cuda/bin/nvcc")
    return str(default) if default.is_file() else None


def _nvidia_smi() -> dict[str, Any]:
    info: dict[str, Any] = {}
    text = _run(
        [
            "nvidia-smi",
            "--query-gpu=name,driver_version,memory.total,compute_cap",
            "--format=csv,noheader",
        ]
    )
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    if lines:
        fields = [part.strip() for part in lines[0].split(",")]
        if len(fields) >= 4:
            info["name"] = fields[0]
            info["driver_version"] = fields[1]
            info["memory"] = fields[2]
            info["compute_capability"] = fields[3]
    version_text = _run(["nvidia-smi"])
    match = re.search(r"CUDA Version:\s*([0-9.]+)", version_text)
    if match:
        info["driver_cuda_version"] = match.group(1)
    return info


def _nvcc_version(nvcc: str | None) -> str | None:
    if not nvcc:
        return None
    text = _run([nvcc, "--version"])
    match = re.search(r"release\s+([0-9]+\.[0-9]+)", text)
    return match.group(1) if match else None


def _package_version(name: str) -> str | None:
    try:
        return importlib.metadata.version(name)
    except importlib.metadata.PackageNotFoundError:
        return None


def main() -> int:
    result: dict[str, Any] = {
        "python": platform.python_version(),
        "python_executable": sys.executable,
        "gpu": {},
        "torch": None,
        "torch_cuda": None,
        "triton": None,
        "nvcc": None,
        "cuda_toolkit": None,
        "languages": {},
    }

    gpu = _nvidia_smi()
    torch_module = None
    torch_error: str | None = None
    try:
        import torch  # type: ignore

        torch_module = torch
        result["torch"] = torch.__version__
        result["torch_cuda"] = torch.version.cuda
    except Exception as exc:  # pragma: no cover - depends on host environment
        torch_error = f"{type(exc).__name__}: {exc}"

    if torch_module is not None:
        try:
            cuda_available = bool(torch_module.cuda.is_available())
            gpu["cuda_available"] = cuda_available
            if cuda_available:
                properties = torch_module.cuda.get_device_properties(0)
                gpu["name"] = properties.name
                gpu["memory"] = f"{properties.total_memory / (1024**3):.1f} GiB"
                gpu["compute_capability"] = f"{properties.major}.{properties.minor}"
                gpu["multi_processor_count"] = properties.multi_processor_count
        except Exception as exc:  # pragma: no cover - depends on host environment
            gpu["cuda_error"] = f"{type(exc).__name__}: {exc}"
    result["gpu"] = gpu

    triton_available = False
    triton_error: str | None = None
    try:
        import triton  # type: ignore

        triton_available = True
        result["triton"] = getattr(triton, "__version__", None) or _package_version("triton")
    except Exception as exc:  # pragma: no cover - depends on host environment
        triton_error = f"{type(exc).__name__}: {exc}"
        result["triton"] = None
    if triton_available:
        include_dir = Path(sysconfig.get_paths().get("include", ""))
        if not (include_dir / "Python.h").is_file():
            triton_available = False
            triton_error = (
                "Python development headers are missing; install python3-dev "
                f"(looked in {include_dir})"
            )

    nvcc = _find_nvcc()
    result["nvcc"] = nvcc
    result["cuda_toolkit"] = _nvcc_version(nvcc)

    cuda_available = bool(gpu.get("cuda_available"))
    languages: dict[str, dict[str, Any]] = {
        "cuda": {
            "available": bool(nvcc and cuda_available),
            "reason": None
            if (nvcc and cuda_available)
            else ("nvcc is not installed" if not nvcc else "CUDA GPU is not available"),
        },
        "pytorch": {
            "available": bool(torch_module is not None and cuda_available),
            "reason": None
            if (torch_module is not None and cuda_available)
            else (torch_error or "PyTorch cannot access the CUDA GPU"),
        },
        "triton": {
            "available": bool(torch_module is not None and cuda_available and triton_available),
            "reason": None
            if (torch_module is not None and cuda_available and triton_available)
            else (triton_error or torch_error or "Triton is unavailable"),
        },
    }
    result["languages"] = languages
    print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
