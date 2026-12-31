#!/usr/bin/env bash
# InspectTool Linux (x86_64) 安装与 systemd 配置脚本
# - 绿色便携包（含 runtime/python/bin/python3）：跳过解压与 pip，直接校验依赖、初始化目录并生成 systemd 服务文件。
# - 离线 wheel 包（含 runtime/python3-linux-x86_64.tar.gz 与 wheels/*.whl）：解压独立 Python 3.12、建 .venv 并离线安装。
set -euo pipefail

DIR="$(cd "$(dirname "$0")" && pwd)"
cd "$DIR"

INSTALL_IPMITOOL=0
PORT="${INSPECTTOOL_PORT:-8999}"
HOST="${INSPECTTOOL_HOST:-0.0.0.0}"

while [ $# -gt 0 ]; do
  case "$1" in
    --install-ipmitool) INSTALL_IPMITOOL=1 ;;
    --port) shift; PORT="${1:-8999}" ;;
    --host) shift; HOST="${1:-0.0.0.0}" ;;
    -h|--help)
      echo "用法: bash install.sh [--host 0.0.0.0] [--port 8999] [--install-ipmitool]"
      exit 0
      ;;
  esac
  shift
done

echo "============================================================"
echo "  InspectTool Linux 部署配置（x86_64）"
echo "  安装目录: $DIR"
echo "============================================================"

ARCH="$(uname -m 2>/dev/null || echo unknown)"
if [ "$ARCH" != "x86_64" ] && [ "$ARCH" != "amd64" ]; then
  echo "[错误] 当前安装包仅包含 x86_64 运行环境，检测到架构: $ARCH"
  exit 1
fi

if [ -x "$DIR/runtime/python/bin/python3" ]; then
  PY="$DIR/runtime/python/bin/python3"
  echo "[1/5] 检测到绿色便携运行环境 runtime/python/（免安装）"
  echo "      Python 版本: $("$PY" --version)"
  echo "[2/5] 跳过虚拟环境创建与依赖安装（已预置）"
else
  if [ ! -f "$DIR/runtime/python3-linux-x86_64.tar.gz" ]; then
    echo "[错误] 未找到 runtime/python/bin/python3 或 runtime/python3-linux-x86_64.tar.gz"
    echo "       推荐直接下载 GitHub Release 中的 Linux 绿色便携包，解压即用。"
    exit 1
  fi
  if [ ! -d "$DIR/wheels" ] || ! ls "$DIR/wheels"/*.whl >/dev/null 2>&1; then
    echo "[错误] 缺少 wheels/*.whl 离线依赖包"
    exit 1
  fi

  echo "[1/5] 解压独立 Python 3.12 运行环境到 .python312/ ..."
  if [ ! -x "$DIR/.python312/python/bin/python3" ]; then
    rm -rf "$DIR/.python312"
    mkdir -p "$DIR/.python312"
    tar -xzf "$DIR/runtime/python3-linux-x86_64.tar.gz" -C "$DIR/.python312"
  fi
  PY_BASE="$DIR/.python312/python/bin/python3"
  echo "      Python 版本: $("$PY_BASE" --version)"

  echo "[2/5] 创建隔离虚拟环境 .venv/ 并离线安装依赖 ..."
  if [ ! -x "$DIR/.venv/bin/python" ]; then
    "$PY_BASE" -m venv "$DIR/.venv"
  fi
  PY="$DIR/.venv/bin/python"
  "$PY" -m pip install --no-index --no-deps --find-links="$DIR/wheels" --disable-pip-version-check --upgrade pip 2>/dev/null || true
  "$PY" -m pip install --no-index --find-links="$DIR/wheels" --disable-pip-version-check -r "$DIR/requirements_linux.txt"
fi

echo "[3/5] 部署离线中文字体与初始化目录 ..."
mkdir -p "$DIR/templates/fonts" "$DIR/data/inspect/tools" "$DIR/log"
if [ -d "$DIR/fonts" ] && ls "$DIR/fonts"/* >/dev/null 2>&1; then
  cp -f "$DIR/fonts"/* "$DIR/templates/fonts/"
  echo "      已部署图表渲染字体到 templates/fonts/"
fi

# Verify core imports & seed presets/templates
"$PY" -c "
import fastapi, uvicorn, pydantic, httpx, paramiko, pyghmi, openpyxl, docx, matplotlib, bcrypt, cryptography
from app.config import ensure_base_dirs
from app.services import tool_registry, excel_service
ensure_base_dirs()
tool_registry.ensure_default_presets(overwrite=False)
if not excel_service.EXCEL_TEMPLATE_FILE.exists():
    excel_service.generate_device_template()
print('      依赖校验通过，预设指令集与设备导入模版已就绪')
"

echo "[4/5] 检查可选原生 ipmitool ..."
if command -v ipmitool >/dev/null 2>&1; then
  echo "      已检测到系统 ipmitool: $(command -v ipmitool)"
elif ls "$DIR/debs"/ipmitool*.deb >/dev/null 2>&1; then
  if [ "$INSTALL_IPMITOOL" = "1" ] && [ "$(id -u)" -eq 0 ]; then
    echo "      正在安装离线 ipmitool .deb ..."
    dpkg -i "$DIR/debs"/ipmitool*.deb || echo "      [提示] dpkg 安装存在缺依赖，不影响内置 pyghmi 正常使用"
  else
    echo "      debs/ 目录已附带 ipmitool 离线 .deb（未自动安装；如需原生 ipmitool 可执行: sudo dpkg -i debs/ipmitool*.deb）"
    echo "      注：不安装也可直接使用内置纯 Python pyghmi 执行 IPMI 巡检。"
  fi
else
  echo "      未检测到系统 ipmitool，将自动使用内置纯 Python pyghmi 执行 IPMI 巡检。"
fi

echo "[5/5] 生成 systemd 服务文件并赋权启停脚本 ..."
chmod +x "$DIR/start.sh" "$DIR/stop.sh" "$DIR/status.sh" "$DIR/install.sh" 2>/dev/null || true
RUN_USER="$(id -un)"
sed -e "s|__INSTALL_DIR__|$DIR|g" \
    -e "s|__PYTHON_BIN__|$PY|g" \
    -e "s|__RUN_USER__|$RUN_USER|g" \
    -e "s|__HOST__|$HOST|g" \
    -e "s|__PORT__|$PORT|g" \
    "$DIR/inspecttool.service.tpl" > "$DIR/inspecttool.service"

SERVER_IP="$(hostname -I 2>/dev/null | awk '{print $1}')"
echo ""
echo "============================================================"
echo "  配置完成！"
echo "  后台启动: bash start.sh --bg"
echo "  前台调试: bash start.sh"
echo "  查看状态: bash status.sh"
echo "  停止服务: bash stop.sh"
echo "  浏览器访问: http://${SERVER_IP:-<服务器IP>}:${PORT}"
echo ""
echo "  如需配置开机自启 (systemd):"
echo "    sudo cp $DIR/inspecttool.service /etc/systemd/system/"
echo "    sudo systemctl daemon-reload"
echo "    sudo systemctl enable --now inspecttool"
echo "  若启用了 ufw 防火墙，请放行端口:"
echo "    sudo ufw allow ${PORT}/tcp"
echo "============================================================"
