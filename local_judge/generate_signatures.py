#!/usr/bin/env python3
"""Generate static call signatures for the editor's signature help.

Sources, in order of preference:
  1. inspect.signature() for normal Python callables;
  2. the first docstring line for PyTorch's C builtins such as torch.add;
  3. top-level ``def`` entries in the installed PyTorch ``.pyi`` stubs.

The generated data lives in ``static/signatures.js`` and is consumed by the
frontend only. Re-run this script after upgrading PyTorch or Triton:

    /root/.venvs/leetgpu/bin/python local_judge/generate_signatures.py
"""

from __future__ import annotations

import ast
import inspect
import json
import re
from pathlib import Path
from typing import Any


ROOT = Path(__file__).resolve().parent
STATIC_DIR = ROOT / "static"
AUTOCOMPLETE_JS = STATIC_DIR / "autocomplete.js"
SIGNATURES_JS = STATIC_DIR / "signatures.js"

SIGNATURE_MODULES = {
    "torch": ("torch", "torch"),
    "triton": ("triton", "triton"),
    "tl": ("triton.language", "tl"),
}


def _extract_js_string_array(source: str, key: str) -> list[str]:
    """Read an array of strings from autocomplete.js without a JS runtime."""
    match = re.search(r"\b" + re.escape(key) + r"\s*:\s*\[", source)
    if not match:
        raise ValueError(f"array {key!r} not found in {AUTOCOMPLETE_JS}")
    index = match.end()
    start = index
    depth = 1
    quote: str | None = None
    escaped = False
    while index < len(source):
        character = source[index]
        if quote is not None:
            if escaped:
                escaped = False
            elif character == "\\":
                escaped = True
            elif character == quote:
                quote = None
        else:
            if character in ("'", '"'):
                quote = character
            elif character == "[":
                depth += 1
            elif character == "]":
                depth -= 1
                if depth == 0:
                    break
        index += 1
    content = source[start:index]
    values = ast.literal_eval("[" + content + "]")
    return [str(value) for value in values if isinstance(value, str)]


def _split_top_level(text: str, separator: str = ",") -> list[str]:
    """Split a signature parameter/default expression at bracket depth zero."""
    parts: list[str] = []
    start = 0
    depth = 0
    quote: str | None = None
    escaped = False
    for index, character in enumerate(text):
        if quote is not None:
            if escaped:
                escaped = False
            elif character == "\\":
                escaped = True
            elif character == quote:
                quote = None
            continue
        if character in ("'", '"'):
            quote = character
        elif character in "([{":
            depth += 1
        elif character in ")]}":
            depth = max(0, depth - 1)
        elif character == separator and depth == 0:
            parts.append(text[start:index])
            start = index + 1
    parts.append(text[start:])
    return parts


def _matching_paren(text: str, open_index: int) -> int:
    depth = 0
    quote: str | None = None
    escaped = False
    for index in range(open_index, len(text)):
        character = text[index]
        if quote is not None:
            if escaped:
                escaped = False
            elif character == "\\":
                escaped = True
            elif character == quote:
                quote = None
            continue
        if character in ("'", '"'):
            quote = character
        elif character == "(":
            depth += 1
        elif character == ")":
            depth -= 1
            if depth == 0:
                return index
    return -1


def _find_default_equals(text: str) -> int:
    depth = 0
    quote: str | None = None
    escaped = False
    for index, character in enumerate(text):
        if quote is not None:
            if escaped:
                escaped = False
            elif character == "\\":
                escaped = True
            elif character == quote:
                quote = None
            continue
        if character in ("'", '"'):
            quote = character
        elif character in "([{":
            depth += 1
        elif character in ")]}":
            depth = max(0, depth - 1)
        elif character == "=" and depth == 0:
            previous = text[index - 1] if index else ""
            following = text[index + 1] if index + 1 < len(text) else ""
            if (not previous or previous not in "=!<>:") and following != "=":
                return index
    return -1


def _parse_parameter_text(parameter_text: str) -> list[dict[str, Any]]:
    """Parse a Python-ish parameter list while ignoring type annotations.

    Docstrings from torch often use signatures that are not syntactically valid
    Python (for example ``randint(low=0, high, size, \\*, ...)``), so this is a
    small tolerant parser rather than an exec/compile of the signature.
    """
    params: list[dict[str, Any]] = []
    keyword_only = False

    for raw_segment in _split_top_level(parameter_text):
        segment = raw_segment.strip()
        if not segment:
            continue
        if segment == "*":
            keyword_only = True
            continue
        if segment == "/":
            for param in params:
                if param["kind"] == "positional":
                    param["kind"] = "positional_only"
            continue

        if segment.startswith("**"):
            kind = "varkw"
            rest = segment[2:]
        elif segment.startswith("*"):
            kind = "varargs"
            rest = segment[1:]
        else:
            kind = "keyword_only" if keyword_only else "positional"
            rest = segment

        name_match = re.match(r"\s*([A-Za-z_]\w*)", rest)
        if not name_match:
            continue
        name = name_match.group(1)
        after_name = rest[name_match.end() :]
        default_index = _find_default_equals(after_name)
        default = None
        if default_index >= 0:
            default = after_name[default_index + 1 :].strip()
            if not default:
                default = None
        params.append({"name": name, "kind": kind, "default": default})
        if kind == "varargs":
            keyword_only = True

    return params


def _parse_parameter_list_from_line(line: str) -> tuple[list[dict[str, Any]], str | None] | None:
    open_index = line.find("(")
    if open_index < 0:
        return None
    close_index = _matching_paren(line, open_index)
    if close_index < 0:
        return None
    params = _parse_parameter_text(line[open_index + 1 : close_index])
    tail = line[close_index + 1 :].strip()
    return_type = tail[2:].strip() if tail.startswith("->") else None
    return params, return_type


def _clean_doc_line(line: str) -> str:
    line = re.sub(
        r":(?:attr|class|func|meth|obj|mod|data|code|math|const):`([^`]+)`",
        r"\1",
        line,
    )
    line = line.replace("``", "`")
    line = re.sub(r"\s+", " ", line).strip()
    if len(line) > 240:
        line = line[:237].rstrip() + "..."
    return line


def _doc_summary(obj: Any) -> str | None:
    doc = inspect.getdoc(obj) or ""
    for line in doc.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        if re.match(r"^[A-Za-z_][\w.]*\s*\(", stripped):
            continue
        return _clean_doc_line(stripped)
    return None


def _doc_signature(
    obj: Any, expected_name: str | None = None
) -> tuple[list[dict[str, Any]], str | None, str | None] | None:
    doc = inspect.getdoc(obj) or ""
    for line in doc.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        header = re.match(r"^([A-Za-z_][\w.]*)\s*\(", stripped)
        if not header:
            return None
        if expected_name is not None and header.group(1).split(".")[-1] != expected_name:
            return None
        normalized = re.sub(r"\s+", " ", stripped.replace("\\*", "*")).strip()
        parsed = _parse_parameter_list_from_line(normalized)
        if parsed is None:
            return None
        params, return_type = parsed
        return params, return_type, _doc_summary(obj)
    return None


def _inspect_signature(obj: Any) -> inspect.Signature | None:
    try:
        signature = inspect.signature(obj)
    except (TypeError, ValueError):
        # Triton's ConstexprFunction wrappers do not expose a signature directly,
        # but their underlying Python function does.
        if not hasattr(obj, "fn"):
            return None
        try:
            return inspect.signature(obj.fn)
        except (TypeError, ValueError):
            return None
    # Some Triton objects are ConstexprFunction wrappers around a real Python
    # function. Use the wrapped function when the wrapper only exposes *args/**kwargs.
    if _is_generic_signature(signature) and hasattr(obj, "fn"):
        try:
            wrapped = inspect.signature(obj.fn)
            if not _is_generic_signature(wrapped):
                signature = wrapped
        except (TypeError, ValueError):
            pass
    return signature


def _is_generic_signature(signature: inspect.Signature) -> bool:
    params = list(signature.parameters.values())
    return len(params) == 2 and all(
        param.kind in (inspect.Parameter.VAR_POSITIONAL, inspect.Parameter.VAR_KEYWORD)
        for param in params
    )


def _default_from_inspect(default: Any) -> str | None:
    if default is inspect.Parameter.empty:
        return None
    if isinstance(default, str):
        return repr(default)
    if isinstance(default, type):
        return default.__name__
    text = repr(default)
    if text.startswith("<") and text.endswith(">"):
        return "..."
    return text


def _return_from_inspect(signature: inspect.Signature) -> str | None:
    annotation = signature.return_annotation
    if annotation is inspect.Signature.empty:
        return None
    if isinstance(annotation, type):
        return annotation.__name__
    return str(annotation)


def _params_from_inspect(obj: Any) -> tuple[list[dict[str, Any]], str | None, str | None] | None:
    signature = _inspect_signature(obj)
    if signature is None:
        return None
    params: list[dict[str, Any]] = []
    kind_map = {
        inspect.Parameter.POSITIONAL_ONLY: "positional_only",
        inspect.Parameter.POSITIONAL_OR_KEYWORD: "positional",
        inspect.Parameter.VAR_POSITIONAL: "varargs",
        inspect.Parameter.KEYWORD_ONLY: "keyword_only",
        inspect.Parameter.VAR_KEYWORD: "varkw",
    }
    for parameter in signature.parameters.values():
        params.append(
            {
                "name": parameter.name,
                "kind": kind_map[parameter.kind],
                "default": _default_from_inspect(parameter.default),
            }
        )
    return params, _return_from_inspect(signature), _doc_summary(obj)


def _stub_file_priority(path: Path, torch_root: Path) -> tuple[int, str]:
    relative = path.relative_to(torch_root).as_posix()
    if relative == "_C/_VariableFunctions.pyi":
        rank = 0
    elif relative.startswith("_C/"):
        rank = 1
    elif relative in ("_VF.pyi", "__init__.pyi"):
        rank = 2
    else:
        rank = 3
    return rank, relative


def _params_from_stub_node(node: ast.FunctionDef | ast.AsyncFunctionDef) -> list[dict[str, Any]]:
    args = node.args
    params: list[dict[str, Any]] = []
    positional = [
        (arg, "positional_only") for arg in args.posonlyargs
    ] + [(arg, "positional") for arg in args.args]
    defaults = list(args.defaults)
    default_start = len(positional) - len(defaults)
    for index, (arg, kind) in enumerate(positional):
        default = None
        default_index = index - default_start
        if default_index >= 0:
            default = ast.unparse(defaults[default_index])
        params.append({"name": arg.arg, "kind": kind, "default": default})
    if args.vararg is not None:
        params.append({"name": args.vararg.arg, "kind": "varargs", "default": None})
    for index, arg in enumerate(args.kwonlyargs):
        default_node = args.kw_defaults[index] if index < len(args.kw_defaults) else None
        default = ast.unparse(default_node) if default_node is not None else None
        params.append({"name": arg.arg, "kind": "keyword_only", "default": default})
    if args.kwarg is not None:
        params.append({"name": args.kwarg.arg, "kind": "varkw", "default": None})
    return params


def _load_stub_signatures(torch_root: Path) -> dict[str, list[dict[str, Any]]]:
    found: dict[str, list[dict[str, Any]]] = {}
    paths = sorted(torch_root.rglob("*.pyi"), key=lambda path: _stub_file_priority(path, torch_root))
    for path in paths:
        try:
            tree = ast.parse(path.read_text(encoding="utf-8", errors="replace"), filename=str(path))
        except SyntaxError:
            continue
        for node in tree.body:
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            if node.name.startswith("_"):
                continue
            if node.name in found:
                continue
            return_type = ast.unparse(node.returns) if node.returns is not None else None
            found[node.name] = [
                {
                    "name": node.name,
                    "params": _params_from_stub_node(node),
                    "return": return_type,
                    "doc": None,
                }
            ]
    return found


def _filter_internal_params(params: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Hide implementation-only parameters such as Triton's _semantic."""
    return [param for param in params if not param["name"].startswith("_")]


def _make_entry(
    name: str,
    obj: Any,
    stub_functions: dict[str, list[dict[str, Any]]],
) -> dict[str, Any] | None:
    inspected = _params_from_inspect(obj)
    if inspected is not None:
        params, return_type, doc = inspected
        return {
            "params": _filter_internal_params(params),
            "return": return_type,
            "doc": doc,
        }

    documented = _doc_signature(obj, expected_name=name)
    if documented is not None:
        params, return_type, doc = documented
        return {
            "params": _filter_internal_params(params),
            "return": return_type,
            "doc": doc,
        }

    stubs = stub_functions.get(name)
    if stubs:
        entry = stubs[0]
        return {
            "params": _filter_internal_params(entry["params"]),
            "return": entry["return"],
            "doc": entry["doc"],
        }
    return None


def _load_modules() -> tuple[Any, Any, Any]:
    import torch
    import triton
    import triton.language as tl

    return torch, triton, tl


def main() -> int:
    torch, triton, tl = _load_modules()
    modules = {"torch": torch, "triton": triton, "tl": tl}
    autocomplete_source = AUTOCOMPLETE_JS.read_text(encoding="utf-8")
    torch_root = Path(torch.__file__).resolve().parent
    stub_functions = _load_stub_signatures(torch_root)

    signatures: dict[str, Any] = {}
    stats: dict[str, dict[str, int]] = {}

    for group, (module_path, prefix) in SIGNATURE_MODULES.items():
        module = modules[group]
        member_names = _extract_js_string_array(autocomplete_source, group)
        group_stats = {"total": len(member_names), "callable": 0, "signatures": 0, "missing": 0}
        for member_name in member_names:
            obj = getattr(module, member_name, None)
            if obj is None or not callable(obj):
                continue
            group_stats["callable"] += 1
            canonical_name = f"{prefix}.{member_name}"
            entry = _make_entry(member_name, obj, stub_functions)
            if entry is None:
                group_stats["missing"] += 1
                print(f"  no signature: {canonical_name}")
                continue
            signatures[canonical_name] = entry
            group_stats["signatures"] += 1
        stats[group] = group_stats

    payload = {
        "generatedBy": "local_judge/generate_signatures.py",
        "signatures": signatures,
    }
    js = (
        "/* Generated by local_judge/generate_signatures.py. Do not edit by hand. */\n"
        "(function () {\n"
        "  \"use strict\";\n"
        "  const data = window.LeetGPUCompletions = window.LeetGPUCompletions || {};\n"
        "  data.signatures = "
        + json.dumps(signatures, ensure_ascii=False, indent=2, sort_keys=True)
        + ";\n"
        "  window.LeetGPUSignaturesMeta = "
        + json.dumps(
            {
                "generatedBy": payload["generatedBy"],
                "counts": {key: stats[key]["signatures"] for key in stats},
            },
            ensure_ascii=False,
        )
        + ";\n"
        "})();\n"
    )
    SIGNATURES_JS.write_text(js, encoding="utf-8")
    print(f"Wrote {len(signatures)} signatures to {SIGNATURES_JS}")
    for group in ("torch", "triton", "tl"):
        print(f"  {group}: {stats[group]}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
