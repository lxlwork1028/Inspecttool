#!/usr/bin/env bash
set -u

DIR="$(cd "$(dirname "$0")" && pwd)"
PID_FILE="$DIR/.inspecttool.pid"
PORT="${INSPECTTOOL_PORT:-8999}"

if [ -f "$PID_FILE" ]; then
  PID="$(cat "$PID_FILE" 2>/dev/null || true)"
  if [ -n "$PID" ] && kill -0 "$PID" 2>/dev/null; then
    echo "状态: 运行中 (PID: $PID)"
  else
    echo "状态: 未运行 (残留 PID: ${PID:-空})"
  fi
else
  echo "状态: 未找到 PID 文件（可能未通过 --bg 启动或使用 systemd 托管）"
fi

if command -v curl >/dev/null 2>&1; then
  RESP="$(curl -sS --max-time 3 "http://127.0.0.1:${PORT}/api/settings/health" 2>&1 || true)"
  echo "健康检查 (http://127.0.0.1:${PORT}/api/settings/health): $RESP"
fi
