#!/usr/bin/env bash
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(dirname "$HERE")"
PYTHON="${JUDGE_PYTHON:-/root/.venvs/leetgpu/bin/python}"

if [[ ! -x "$PYTHON" ]]; then
  echo "Local judge Python environment not found: $PYTHON" >&2
  echo "Create it with: $ROOT/local_judge/setup.sh" >&2
  exit 1
fi

cd "$ROOT"
export PYTHONUNBUFFERED=1
exec "$PYTHON" -m uvicorn local_judge.server:app \
  --host "${JUDGE_HOST:-0.0.0.0}" \
  --port "${JUDGE_PORT:-8000}"
