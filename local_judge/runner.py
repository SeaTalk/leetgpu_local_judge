#!/usr/bin/env python3
"""Execute one submission against a challenge's reference tests.

The process is spawned by jobs.py. It writes human-readable logs to stdout/stderr,
small progress events to the events file, and the authoritative result to the
result file. Keeping the result out of stdout means user print() calls are safe.
"""

from __future__ import annotations

import argparse
import copy
import ctypes
import importlib.util
import json
import math
import os
import random
import statistics
import sys
import time
import traceback
from pathlib import Path
from typing import Any, Callable

import torch

ROOT = Path(__file__).resolve().parent.parent
CHALLENGES_DIR = ROOT / "challenges"
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if str(CHALLENGES_DIR) not in sys.path:
    sys.path.insert(0, str(CHALLENGES_DIR))

from core.challenge_base import (  # noqa: E402
    FullTensor,
    OutTensor,
    RandIntTensor,
    RandTensor,
    RandnTensor,
)


class EventWriter:
    def __init__(self, path: str | None):
        self.path = Path(path) if path else None
        self.handle = None
        if self.path is not None:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.handle = self.path.open("a", encoding="utf-8")

    def emit(self, event: str, **fields: Any) -> None:
        if self.handle is None:
            return
        payload = {"event": event, **fields}
        self.handle.write(json.dumps(payload, ensure_ascii=False, separators=(",", ":")) + "\n")
        self.handle.flush()

    def close(self) -> None:
        if self.handle is not None:
            self.handle.close()
            self.handle = None


def _short_exception(exc: BaseException, limit: int = 1000) -> str:
    text = f"{type(exc).__name__}: {exc}"
    if len(text) > limit:
        text = text[: limit - 3] + "..."
    return text


def _is_oom(exc: BaseException) -> bool:
    oom_type = getattr(torch.cuda, "OutOfMemoryError", None)
    if oom_type is not None and isinstance(exc, oom_type):
        return True
    text = str(exc).lower()
    return "out of memory" in text or "cuda error: memory" in text


def _format_number(value: Any) -> str:
    if isinstance(value, bool):
        return str(value)
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        if math.isnan(value):
            return "nan"
        if math.isinf(value):
            return "inf" if value > 0 else "-inf"
        return f"{value:.4g}"
    return str(value)


def _resolve_torch_dtype(dtype: Any) -> torch.dtype:
    if isinstance(dtype, torch.dtype):
        return dtype
    if isinstance(dtype, str):
        resolved = getattr(torch, dtype, None)
        if isinstance(resolved, torch.dtype):
            return resolved
        raise ValueError(f"unsupported torch dtype string: {dtype!r}")
    raise TypeError(f"unsupported dtype specification: {dtype!r}")


def _materialize_value(value: Any, device: str = "cuda") -> Any:
    """Turn declarative challenge inputs (RandTensor, OutTensor, ...) into tensors."""
    if isinstance(value, RandTensor):
        dtype = _resolve_torch_dtype(value.dtype)
        if not (dtype.is_floating_point or dtype.is_complex):
            raise TypeError(f"RandTensor requires a float or complex dtype, got {dtype}")
        tensor = torch.empty(tuple(value.shape), device=device, dtype=dtype)
        return tensor.uniform_(float(value.low), float(value.high))
    if isinstance(value, RandnTensor):
        dtype = _resolve_torch_dtype(value.dtype)
        if not (dtype.is_floating_point or dtype.is_complex):
            raise TypeError(f"RandnTensor requires a float or complex dtype, got {dtype}")
        tensor = torch.empty(tuple(value.shape), device=device, dtype=dtype)
        return tensor.normal_(float(value.mean), float(value.std))
    if isinstance(value, RandIntTensor):
        dtype = _resolve_torch_dtype(value.dtype)
        return torch.randint(
            int(value.low),
            int(value.high),
            tuple(value.shape),
            device=device,
            dtype=dtype,
        )
    if isinstance(value, FullTensor):
        return torch.full(
            tuple(value.shape),
            value.value,
            device=device,
            dtype=_resolve_torch_dtype(value.dtype),
        )
    if isinstance(value, OutTensor):
        return torch.empty(
            tuple(value.shape),
            device=device,
            dtype=_resolve_torch_dtype(value.dtype),
        )
    if isinstance(value, list):
        return [_materialize_value(item, device) for item in value]
    if isinstance(value, tuple):
        return tuple(_materialize_value(item, device) for item in value)
    if isinstance(value, dict):
        return {key: _materialize_value(item, device) for key, item in value.items()}
    return value


def _materialize_case(case: dict[str, Any], device: str = "cuda") -> dict[str, Any]:
    if not isinstance(case, dict):
        raise TypeError("challenge test case is not a dict")
    return {key: _materialize_value(value, device) for key, value in case.items()}


def _clone_value(value: Any, *, contiguous: bool = False) -> Any:
    if torch.is_tensor(value):
        cloned = value.clone()
        if contiguous and not cloned.is_contiguous():
            cloned = cloned.contiguous()
        return cloned
    if isinstance(value, torch.nn.Module):
        return copy.deepcopy(value)
    if isinstance(value, dict):
        return {key: _clone_value(item, contiguous=contiguous) for key, item in value.items()}
    if isinstance(value, list):
        return [_clone_value(item, contiguous=contiguous) for item in value]
    if isinstance(value, tuple):
        return tuple(_clone_value(item, contiguous=contiguous) for item in value)
    return value


def _make_args(case: dict[str, Any], signature: dict[str, tuple], *, contiguous: bool) -> list[Any]:
    args: list[Any] = []
    for name in signature:
        if name not in case:
            raise KeyError(f"test case is missing required parameter {name!r}")
        args.append(_clone_value(case[name], contiguous=contiguous))
    return args


def _describe_case(case: dict[str, Any], signature: dict[str, tuple]) -> str:
    scalars: list[str] = []
    shapes: list[str] = []
    for name in signature:
        value = case.get(name)
        if torch.is_tensor(value):
            shape = "x".join(str(dim) for dim in value.shape) or "scalar"
            shapes.append(f"{name}[{shape}]")
        elif isinstance(value, torch.nn.Module):
            shapes.append(name)
        else:
            scalars.append(f"{name}={_format_number(value)}")
    text = ", ".join(scalars) if scalars else ", ".join(shapes[:4])
    if len(text) > 160:
        text = text[:157] + "..."
    return text


def _load_challenge(challenge_dir: Path):
    module_path = challenge_dir / "challenge.py"
    spec = importlib.util.spec_from_file_location("judge_challenge_module", module_path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"cannot load challenge module from {module_path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    challenge_class = getattr(module, "Challenge", None)
    if challenge_class is None:
        raise RuntimeError("challenge.py does not define class Challenge")
    return challenge_class(device="cuda")


def _load_python_solution(solution_path: Path) -> Callable[..., Any]:
    solution_dir = str(solution_path.parent)
    if solution_dir not in sys.path:
        sys.path.insert(0, solution_dir)
    spec = importlib.util.spec_from_file_location("judge_user_solution", solution_path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"cannot load solution module from {solution_path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    solve = getattr(module, "solve", None)
    if not callable(solve):
        raise AttributeError("solution must define a callable solve function")
    return solve


def _prepare_cuda_solution(
    library_path: Path, signature: dict[str, tuple]
) -> Callable[[list[Any]], None]:
    if not library_path.is_file():
        raise FileNotFoundError(f"compiled CUDA library was not found: {library_path}")
    library = ctypes.CDLL(str(library_path))
    solve = getattr(library, "solve", None)
    if solve is None:
        raise AttributeError("compiled library does not export a solve symbol")

    argtypes: list[Any] = []
    for name, (ctype, _direction) in signature.items():
        if not isinstance(ctype, type):
            raise TypeError(
                f"CUDA signature parameter {name!r} does not use a ctypes type ({ctype!r})"
            )
        if ctype not in (ctypes.c_void_p,) and not (
            issubclass(ctype, ctypes._SimpleCData)  # type: ignore[attr-defined]
            or hasattr(ctype, "_type_")
        ):
            raise TypeError(f"CUDA signature parameter {name!r} is not supported: {ctype!r}")
        argtypes.append(ctype)
    solve.argtypes = argtypes
    solve.restype = None

    def call(args: list[Any]) -> None:
        c_args: list[Any] = []
        for ctype, value in zip(argtypes, args):
            if torch.is_tensor(value):
                if not value.is_contiguous():
                    raise ValueError("CUDA tensors must be contiguous")
                pointer = ctypes.c_void_p(value.data_ptr())
                c_args.append(ctypes.cast(pointer, ctype))
            else:
                c_args.append(ctype(value))
        solve(*c_args)
        torch.cuda.synchronize()

    return call


def _make_python_caller(solution: Callable[..., Any]) -> Callable[[list[Any]], None]:
    def call(args: list[Any]) -> None:
        with torch.no_grad():
            solution(*args)
        torch.cuda.synchronize()

    return call


def _compare_outputs(
    signature: dict[str, tuple],
    expected_args: list[Any],
    actual_args: list[Any],
    atol: float,
    rtol: float,
) -> tuple[list[str], float | None, float | None]:
    failures: list[str] = []
    overall_max_abs: float | None = None
    overall_max_rel: float | None = None
    for (name, (_ctype, direction)), expected, actual in zip(
        signature.items(), expected_args, actual_args
    ):
        if direction not in {"out", "inout"}:
            continue
        if not torch.is_tensor(expected) or not torch.is_tensor(actual):
            if expected != actual:
                failures.append(f'Output "{name}" does not match the reference result')
            continue
        if expected.shape != actual.shape:
            failures.append(
                f'Output "{name}" has shape {tuple(actual.shape)}, expected {tuple(expected.shape)}'
            )
            continue
        if expected.dtype != actual.dtype:
            failures.append(
                f'Output "{name}" has dtype {actual.dtype}, expected {expected.dtype}'
            )
            continue
        if expected.device != actual.device:
            failures.append(
                f'Output "{name}" is on {actual.device}, expected {expected.device}'
            )
            continue

        if expected.is_floating_point() or expected.is_complex():
            try:
                ok = bool(
                    torch.allclose(actual, expected, rtol=rtol, atol=atol, equal_nan=True)
                )
            except Exception as exc:
                failures.append(f'Could not compare output "{name}": {_short_exception(exc)}')
                continue
            try:
                if expected.is_complex():
                    work_expected = expected.detach().to(torch.complex128)
                    work_actual = actual.detach().to(torch.complex128)
                else:
                    work_expected = expected.detach().to(torch.float64)
                    work_actual = actual.detach().to(torch.float64)
                difference = (work_actual - work_expected).abs()
                finite = torch.isfinite(difference)
                max_abs = float(difference[finite].max().item()) if bool(finite.any()) else None
                denominator = work_expected.abs().clamp_min(1e-30)
                relative = difference / denominator
                relative_finite = torch.isfinite(relative)
                max_rel = (
                    float(relative[relative_finite].max().item())
                    if bool(relative_finite.any())
                    else None
                )
            except Exception:
                max_abs = None
                max_rel = None
            if max_abs is not None:
                overall_max_abs = (
                    max_abs if overall_max_abs is None else max(overall_max_abs, max_abs)
                )
            if max_rel is not None:
                overall_max_rel = (
                    max_rel if overall_max_rel is None else max(overall_max_rel, max_rel)
                )
            if not ok:
                if max_abs is not None:
                    failures.append(
                        f'Output "{name}" mismatch (max abs error {max_abs:.6g}, '
                        f"atol={atol:g}, rtol={rtol:g})"
                    )
                else:
                    failures.append(
                        f'Output "{name}" mismatch (non-finite values differ)'
                    )
        else:
            try:
                ok = bool(torch.equal(actual, expected))
                difference = (
                    actual.detach().to(torch.float64) - expected.detach().to(torch.float64)
                ).abs()
                max_abs = float(difference.max().item()) if difference.numel() else 0.0
            except Exception as exc:
                failures.append(f'Could not compare output "{name}": {_short_exception(exc)}')
                continue
            if max_abs is not None:
                overall_max_abs = (
                    max_abs if overall_max_abs is None else max(overall_max_abs, max_abs)
                )
            if not ok:
                failures.append(f'Output "{name}" does not match the reference result')
    return failures, overall_max_abs, overall_max_rel


def _skipped_entry(index: int, label: str, details: str, reason: str) -> dict[str, Any]:
    return {
        "index": index,
        "label": label,
        "details": details,
        "passed": False,
        "skipped": True,
        "error": reason,
        "duration_ms": None,
        "max_abs_error": None,
        "max_rel_error": None,
        "runtime_error": False,
    }


def run_correctness(
    challenge: Any,
    signature: dict[str, tuple],
    caller: Callable[[list[Any]], None],
    atol: float,
    rtol: float,
    events: EventWriter,
    *,
    contiguous_inputs: bool = False,
) -> tuple[str, dict[str, Any], str | None]:
    try:
        test_cases: list[tuple[str, dict[str, Any]]] = [
            ("example", _materialize_case(challenge.generate_example_test()))
        ]
        for case in challenge.generate_functional_test():
            test_cases.append(("functional", _materialize_case(case)))
        for _kind, case in test_cases:
            if not isinstance(case, dict):
                raise TypeError("challenge test case is not a dict")
            missing = [name for name in signature if name not in case]
            if missing:
                raise KeyError(f"test case is missing parameters: {', '.join(missing)}")
    except BaseException as exc:
        traceback.print_exc()
        return (
            "internal_error",
            {"passed": 0, "total": 0, "tests": []},
            f"Could not generate tests: {_short_exception(exc)}",
        )

    total = len(test_cases)
    events.emit("tests", total=total)
    entries: list[dict[str, Any]] = []
    passed_count = 0
    fatal = False
    user_error: str | None = None
    internal_error: str | None = None
    encountered_oom = False

    for position, (kind, case) in enumerate(test_cases):
        label = "Example" if position == 0 else f"Test {position}"
        details = _describe_case(case, signature)
        events.emit("test_start", index=position, label=label, details=details)
        if fatal:
            entry = _skipped_entry(
                position, label, details, "Skipped because an earlier test failed"
            )
            entries.append(entry)
            events.emit("test_end", index=position, entry=entry)
            continue

        started = time.perf_counter()
        try:
            expected_args = _make_args(case, signature, contiguous=False)
            actual_args = _make_args(case, signature, contiguous=contiguous_inputs)
            with torch.no_grad():
                challenge.reference_impl(*expected_args)
            torch.cuda.synchronize()
        except BaseException as exc:
            traceback.print_exc()
            internal_error = f"Reference implementation failed: {_short_exception(exc)}"
            entry = {
                "index": position,
                "label": label,
                "details": details,
                "passed": False,
                "skipped": False,
                "error": internal_error,
                "duration_ms": round((time.perf_counter() - started) * 1000, 3),
                "max_abs_error": None,
                "max_rel_error": None,
                "runtime_error": False,
            }
            entries.append(entry)
            events.emit("test_end", index=position, entry=entry)
            fatal = True
            continue

        user_runtime_error: str | None = None
        try:
            caller(actual_args)
        except BaseException as exc:
            traceback.print_exc()
            user_runtime_error = _short_exception(exc)
            user_error = user_runtime_error
            encountered_oom = encountered_oom or _is_oom(exc)
            entry = {
                "index": position,
                "label": label,
                "details": details,
                "passed": False,
                "skipped": False,
                "error": user_runtime_error,
                "duration_ms": round((time.perf_counter() - started) * 1000, 3),
                "max_abs_error": None,
                "max_rel_error": None,
                "runtime_error": True,
            }
            entries.append(entry)
            events.emit("test_end", index=position, entry=entry)
            fatal = True
            continue

        failures, max_abs, max_rel = _compare_outputs(
            signature, expected_args, actual_args, atol, rtol
        )
        passed = not failures
        if passed:
            passed_count += 1
        entry = {
            "index": position,
            "label": label,
            "details": details,
            "passed": passed,
            "skipped": False,
            "error": failures[0] if failures else None,
            "duration_ms": round((time.perf_counter() - started) * 1000, 3),
            "max_abs_error": max_abs,
            "max_rel_error": max_rel,
            "runtime_error": False,
        }
        entries.append(entry)
        events.emit("test_end", index=position, entry=entry)

    remaining = total - len(entries)
    for position in range(len(entries), total):
        kind, case = test_cases[position]
        label = "Example" if position == 0 else f"Test {position}"
        details = _describe_case(case, signature)
        entry = _skipped_entry(
            position, label, details, "Skipped because an earlier test failed"
        )
        entries.append(entry)
        events.emit("test_end", index=position, entry=entry)

    functional = {"passed": passed_count, "total": total, "tests": entries}
    if internal_error is not None:
        verdict = "internal_error"
        error = internal_error
    elif user_error is not None:
        verdict = "out_of_memory" if encountered_oom else "runtime_error"
        error = user_error
    elif passed_count != total:
        verdict = "wrong_answer"
        error = next((entry["error"] for entry in entries if entry.get("error")), None)
    else:
        verdict = "accepted"
        error = None
    return verdict, functional, error


def run_performance(
    challenge: Any,
    signature: dict[str, tuple],
    caller: Callable[[list[Any]], None],
    language: str,
    events: EventWriter,
    warmups: int,
    runs: int,
    l2_flush_mb: int,
) -> tuple[str, dict[str, Any] | None, str | None]:
    events.emit("stage", stage="performance", message="Generating performance test")
    try:
        performance_case = challenge.generate_performance_test()
        if isinstance(performance_case, list):
            if len(performance_case) != 1:
                raise ValueError("performance test generator returned multiple cases")
            performance_case = performance_case[0]
        if not isinstance(performance_case, dict):
            raise TypeError("performance test case is not a dict")
        performance_case = _materialize_case(performance_case)
        args = _make_args(performance_case, signature, contiguous=(language == "cuda"))
        del performance_case
    except BaseException as exc:
        traceback.print_exc()
        return "internal_error", None, f"Could not generate performance test: {_short_exception(exc)}"

    snapshots: dict[int, Any] = {}
    for index, (name, (_ctype, direction)) in enumerate(signature.items()):
        if direction in {"out", "inout"} and torch.is_tensor(args[index]):
            snapshots[index] = args[index].detach().clone()

    def restore_outputs() -> None:
        for index, snapshot in snapshots.items():
            args[index].copy_(snapshot)

    l2_buffer = None
    if l2_flush_mb > 0:
        try:
            l2_buffer = torch.empty(
                l2_flush_mb * 1024 * 1024, dtype=torch.uint8, device="cuda"
            )
        except BaseException as exc:
            print(
                f"Warning: could not allocate L2 flush buffer ({_short_exception(exc)}); "
                "timing will be reported without L2 flushing.",
                file=sys.stderr,
            )
            l2_buffer = None

    timings_ms: list[float] = []
    events.emit("benchmark", completed=0, total=runs, phase="warmup")
    try:
        torch.cuda.synchronize()
        for _ in range(warmups):
            restore_outputs()
            caller(args)
        events.emit("benchmark", completed=0, total=runs, phase="timed")
        for run_index in range(runs):
            restore_outputs()
            if l2_buffer is not None:
                l2_buffer.zero_()
            torch.cuda.synchronize()
            started = time.perf_counter()
            caller(args)
            elapsed_ms = (time.perf_counter() - started) * 1000.0
            timings_ms.append(elapsed_ms)
            events.emit("benchmark", completed=run_index + 1, total=runs, phase="timed")
    except BaseException as exc:
        traceback.print_exc()
        verdict = "out_of_memory" if _is_oom(exc) else "runtime_error"
        return verdict, None, f"Performance test failed: {_short_exception(exc)}"

    if not timings_ms:
        return "internal_error", None, "No performance timing samples were collected"
    performance = {
        "warmups": warmups,
        "runs": runs,
        "median_ms": round(statistics.median(timings_ms), 6),
        "mean_ms": round(statistics.fmean(timings_ms), 6),
        "min_ms": round(min(timings_ms), 6),
        "max_ms": round(max(timings_ms), 6),
        "timings_ms": [round(value, 6) for value in timings_ms],
        "l2_flush_mb": l2_flush_mb if l2_buffer is not None else 0,
    }
    return "accepted", performance, None


def _write_result(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )


def _env_int(name: str, default: int, minimum: int = 0) -> int:
    raw = os.environ.get(name)
    if raw is None:
        return default
    try:
        value = int(raw)
    except ValueError:
        return default
    return max(minimum, value)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--challenge", required=True)
    parser.add_argument("--language", required=True, choices=["cuda", "pytorch", "triton"])
    parser.add_argument("--solution", required=True)
    parser.add_argument("--mode", required=True, choices=["run", "submit"])
    parser.add_argument("--library")
    parser.add_argument("--result", required=True)
    parser.add_argument("--events")
    args = parser.parse_args()

    result_path = Path(args.result)
    event_writer = EventWriter(args.events)
    total_started = time.perf_counter()
    result: dict[str, Any] = {
        "verdict": "internal_error",
        "error": None,
        "mode": args.mode,
        "language": args.language,
        "functional": {"passed": 0, "total": 0, "tests": []},
        "performance": None,
        "total_ms": 0.0,
    }

    try:
        if not torch.cuda.is_available():
            result["error"] = "torch.cuda.is_available() is False"
            return 0

        random.seed(0)
        torch.manual_seed(0)
        torch.cuda.manual_seed_all(0)
        event_writer.emit("stage", stage="loading", message="Loading challenge")

        challenge = _load_challenge(Path(args.challenge))
        signature = challenge.get_solve_signature()
        if not isinstance(signature, dict) or not signature:
            raise RuntimeError("challenge get_solve_signature() did not return a non-empty dict")
        atol = float(getattr(challenge, "atol", 0.0))
        rtol = float(getattr(challenge, "rtol", 0.0))

        event_writer.emit("stage", stage="loading", message="Loading solution")
        caller: Callable[[list[Any]], None] | None = None
        try:
            if args.language == "cuda":
                if not args.library:
                    raise RuntimeError("--library is required for CUDA submissions")
                caller = _prepare_cuda_solution(Path(args.library), signature)
            else:
                solution = _load_python_solution(Path(args.solution))
                caller = _make_python_caller(solution)
        except BaseException as exc:
            traceback.print_exc()
            result["verdict"] = "runtime_error"
            result["error"] = f"Failed to load solution: {_short_exception(exc)}"

        if caller is not None:
            event_writer.emit("stage", stage="functional", message="Running correctness tests")
            verdict, functional, error = run_correctness(
                challenge,
                signature,
                caller,
                atol,
                rtol,
                event_writer,
                contiguous_inputs=(args.language == "cuda"),
            )
            result["functional"] = functional
            result["verdict"] = verdict
            result["error"] = error

            if verdict == "accepted" and args.mode == "submit":
                torch.cuda.empty_cache()
                performance_verdict, performance, performance_error = run_performance(
                    challenge,
                    signature,
                    caller,
                    args.language,
                    event_writer,
                    warmups=_env_int("JUDGE_BENCH_WARMUPS", 2, minimum=0),
                    runs=_env_int("JUDGE_BENCH_RUNS", 15, minimum=1),
                    l2_flush_mb=_env_int("JUDGE_L2_FLUSH_MB", 128, minimum=0),
                )
                result["performance"] = performance
                if performance_verdict != "accepted":
                    result["verdict"] = performance_verdict
                    result["error"] = performance_error
    except BaseException as exc:
        traceback.print_exc()
        result["verdict"] = "internal_error"
        result["error"] = _short_exception(exc)
    finally:
        result["total_ms"] = round((time.perf_counter() - total_started) * 1000, 3)
        try:
            _write_result(result_path, result)
        finally:
            event_writer.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
