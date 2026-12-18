#!/usr/bin/env bash
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(dirname "$HERE")"
VENV="${JUDGE_VENV:-/root/.venvs/leetgpu}"
PYPI="${JUDGE_PYPI_INDEX:-https://mirrors.aliyun.com/pypi/simple}"
TORCH_INDEX="${JUDGE_TORCH_INDEX:-https://mirrors.aliyun.com/pytorch-wheels/cu134/}"
TORCH_SPEC="${JUDGE_TORCH_SPEC:-torch==2.15.0+cu134}"

python3 -m venv "$VENV"
UV="$VENV/bin/uv"
if [[ ! -x "$UV" ]]; then
  "$VENV/bin/python" -m pip install --upgrade pip --index-url "$PYPI"
  "$VENV/bin/python" -m pip install uv --index-url "$PYPI"
fi

# uv downloads the CUDA wheels in parallel. pip works too, but is much slower
# for the multi-gigabyte CUDA 13 runtime packages on this machine.
"$UV" pip install \
  --python "$VENV/bin/python" \
  -r "$HERE/requirements.txt" \
  --index-url "$PYPI"
"$UV" pip install \
  --python "$VENV/bin/python" \
  "$TORCH_SPEC" \
  --index-url "$PYPI" \
  --find-links "$TORCH_INDEX"
"$UV" pip check --python "$VENV/bin/python" || true

echo "=== environment probe ==="
"$VENV/bin/python" "$HERE/probe_env.py"
echo "Local judge dependencies are ready."
