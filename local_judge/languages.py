"""Language metadata shared by the registry, runner, and API."""

from __future__ import annotations

from typing import Any


LANGUAGES: list[dict[str, Any]] = [
    {
        "id": "cuda",
        "label": "CUDA",
        "extension": "cu",
        "starter": "starter.cu",
        "editor_mode": "text/x-c++src",
        "local_supported": True,
    },
    {
        "id": "pytorch",
        "label": "PyTorch",
        "extension": "py",
        "starter": "starter.pytorch.py",
        "editor_mode": "python",
        "local_supported": True,
    },
    {
        "id": "triton",
        "label": "Triton",
        "extension": "py",
        "starter": "starter.triton.py",
        "editor_mode": "python",
        "local_supported": True,
    },
    {
        "id": "jax",
        "label": "JAX",
        "extension": "py",
        "starter": "starter.jax.py",
        "editor_mode": "python",
        "local_supported": False,
    },
    {
        "id": "cute",
        "label": "CuTe",
        "extension": "py",
        "starter": "starter.cute.py",
        "editor_mode": "python",
        "local_supported": False,
    },
    {
        "id": "mojo",
        "label": "Mojo",
        "extension": "mojo",
        "starter": "starter.mojo",
        "editor_mode": "text/x-python",
        "local_supported": False,
    },
]

LANGUAGE_BY_ID: dict[str, dict[str, Any]] = {language["id"]: language for language in LANGUAGES}
LOCAL_SUPPORTED_LANGUAGE_IDS = {
    language["id"] for language in LANGUAGES if language["local_supported"]
}
