#!/usr/bin/env bash
set -euo pipefail

DIR="$(cd "$(dirname "$0")" && pwd)"
if [ -f "$DIR/launcher.py" ]; then
  APP_DIR="$DIR"
else
  APP_DIR="$(cd "$DIR/.." && pwd)"
fi
cd "$APP_DIR"

HOST="${INSPECTTOOL_HOST:-0.0.0.0}"
PORT="${INSPECTTOOL_PORT:-8999}"
BG=0
PID_FILE="$APP_DIR/.inspecttool.pid"
LOG_FILE="$APP_DIR/server.log"

while [ $# -gt 0 ]; do
  case "$1" in
    --bg|-d) BG=1 ;;
    --host) shift; HOST="${1:-0.0.0.0}" ;;
    --port) shift; PORT="${1:-8999}" ;;
    -h|--help)
      echo "用法: bash start.sh [--bg] [--host 0.0.0.0] [--port 8999]"
      exit 0
      ;;
  esac
  shift
done

# Priority: green portable runtime -> local .venv
if [ -x "$APP_DIR/runtime/python/bin/python3" ]; then
  PY="$APP_DIR/runtime/python/bin/python3"
elif [ -x "$APP_DIR/.venv/bin/python" ]; then
  PY="$APP_DIR/.venv/bin/python"
else
  echo "[错误] 未找到可用的 Python 运行环境。"
  echo "  - 如使用绿色便携包，请确认已完整解压且 runtime/python/bin/python3 存在。"
  echo "  - 如使用源码或离线 wheel 包，请先执行: bash install.sh"
  exit 1
fi

if [ -f "$PID_FILE" ]; then
  OLD_PID="$(cat "$PID_FILE" 2>/dev/null || true)"
  if [ -n "$OLD_PID" ] && kill -0 "$OLD_PID" 2>/dev/null; then
    echo "[提示] InspectTool 已在运行中 (PID: $OLD_PID)"
    exit 0
  fi
fi

if [ "$BG" = "1" ]; then
  nohup "$PY" "$APP_DIR/launcher.py" --host "$HOST" --port "$PORT" --no-browser >>"$LOG_FILE" 2>&1 &
  NEW_PID=$!
  echo "$NEW_PID" > "$PID_FILE"
  sleep 2
  if kill -0 "$NEW_PID" 2>/dev/null; then
    SERVER_IP="$(hostname -I 2>/dev/null | awk '{print $1}')"
    echo "InspectTool 已在后台启动 (PID: $NEW_PID)"
    echo "访问地址: http://${SERVER_IP:-<服务器IP>}:${PORT}"
    echo "查看日志: tail -f $LOG_FILE"
  else
    echo "[错误] 启动失败，请查看日志: $LOG_FILE"
    tail -n 30 "$LOG_FILE" 2>/dev/null || true
    exit 1
  fi
else
  exec "$PY" "$APP_DIR/launcher.py" --host "$HOST" --port "$PORT" --no-browser
fi
