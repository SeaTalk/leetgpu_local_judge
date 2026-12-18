#!/usr/bin/env bash
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PID_FILE="$HERE/.runtime/server.pid"

if [[ ! -f "$PID_FILE" ]]; then
  echo "No local judge PID file found."
  exit 0
fi
pid="$(cat "$PID_FILE" 2>/dev/null || true)"
if [[ -z "$pid" || ! -d "/proc/$pid" ]]; then
  echo "Local judge is not running; removing stale PID file."
  rm -f "$PID_FILE"
  exit 0
fi
if ! tr '\0' ' ' < "/proc/$pid/cmdline" | grep -q 'local_judge.server'; then
  echo "PID $pid does not look like the local judge; refusing to stop it." >&2
  exit 1
fi

kill "$pid"
for _ in {1..30}; do
  if ! kill -0 "$pid" 2>/dev/null; then
    rm -f "$PID_FILE"
    echo "LeetGPU Local stopped."
    exit 0
  fi
  sleep 0.2
done
rm -f "$PID_FILE"
echo "Stop signal sent to pid $pid, but it did not exit within 6 seconds." >&2
exit 1
