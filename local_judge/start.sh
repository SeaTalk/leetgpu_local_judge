#!/usr/bin/env bash
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(dirname "$HERE")"
RUNTIME="$HERE/.runtime"
PID_FILE="$RUNTIME/server.pid"
LOG_FILE="$RUNTIME/server.log"
mkdir -p "$RUNTIME"

if [[ -f "$PID_FILE" ]]; then
  pid="$(cat "$PID_FILE" 2>/dev/null || true)"
  if [[ -n "$pid" && -d "/proc/$pid" ]] && \
    tr '\0' ' ' < "/proc/$pid/cmdline" | grep -q 'local_judge.server'; then
    echo "LeetGPU Local is already running (pid $pid)."
    echo "Open http://localhost:${JUDGE_PORT:-8000}"
    exit 0
  fi
  rm -f "$PID_FILE"
fi

cd "$ROOT"
nohup "$HERE/run.sh" >>"$LOG_FILE" 2>&1 &
pid=$!
echo "$pid" >"$PID_FILE"
sleep 1
if kill -0 "$pid" 2>/dev/null; then
  echo "LeetGPU Local started (pid $pid)."
  echo "Open http://localhost:${JUDGE_PORT:-8000}"
else
  echo "The server exited immediately. Recent log output:" >&2
  tail -n 20 "$LOG_FILE" >&2 || true
  exit 1
fi
