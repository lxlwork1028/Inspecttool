#!/usr/bin/env bash
set -euo pipefail

DIR="$(cd "$(dirname "$0")" && pwd)"
PID_FILE="$DIR/.inspecttool.pid"

if [ ! -f "$PID_FILE" ]; then
  echo "未找到 PID 文件 ($PID_FILE)，尝试按进程名查找..."
  pkill -f "launcher.py.*InspectTool|launcher.py" 2>/dev/null && echo "已发送停止信号。" || echo "InspectTool 未在运行。"
  exit 0
fi

PID="$(cat "$PID_FILE" 2>/dev/null || true)"
if [ -n "$PID" ] && kill -0 "$PID" 2>/dev/null; then
  kill "$PID"
  for _ in $(seq 1 10); do
    kill -0 "$PID" 2>/dev/null || break
    sleep 0.5
  done
  if kill -0 "$PID" 2>/dev/null; then
    kill -9 "$PID" 2>/dev/null || true
  fi
  echo "InspectTool 已停止 (PID: $PID)"
else
  echo "进程 $PID 已不存在。"
fi
rm -f "$PID_FILE"
