"""Cross-platform launcher for InspectTool (opens browser automatically on desktop hosts)."""

from __future__ import annotations

import argparse
import ctypes
import os
import sys
import threading
import time
import urllib.error
import urllib.request
import webbrowser

DEFAULT_HOST = os.environ.get("INSPECTTOOL_HOST", "127.0.0.1")
DEFAULT_PORT = int(os.environ.get("INSPECTTOOL_PORT", "8080"))


def _set_console_title(title: str) -> None:
    if sys.platform == "win32":
        try:
            ctypes.windll.kernel32.SetConsoleTitleW(title)
        except Exception:
            pass


def _is_healthy(health_url: str, timeout: float = 1.0) -> bool:
    try:
        with urllib.request.urlopen(health_url, timeout=timeout) as resp:
            return resp.status == 200
    except (urllib.error.URLError, TimeoutError, OSError):
        return False


def _open_browser_when_ready(url: str, health_url: str) -> None:
    deadline = time.monotonic() + 30.0
    while time.monotonic() < deadline:
        if _is_healthy(health_url, timeout=1.0):
            webbrowser.open(url)
            return
        time.sleep(0.3)


def main() -> int:
    parser = argparse.ArgumentParser(description="InspectTool server launcher")
    parser.add_argument("--host", default=DEFAULT_HOST, help="Bind address (default 127.0.0.1; use 0.0.0.0 on Linux servers)")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT, help="Listen port (default 8080)")
    parser.add_argument(
        "--no-browser",
        action="store_true",
        default=os.environ.get("INSPECTTOOL_NO_BROWSER", "").lower() in {"1", "true", "yes"},
        help="Do not auto-open browser",
    )
    args = parser.parse_args()

    probe_host = "127.0.0.1" if args.host in {"0.0.0.0", "::"} else args.host
    url = f"http://{probe_host}:{args.port}"
    health_url = f"{url}/api/settings/health"

    _set_console_title("机房设备巡检工具 (InspectTool)")
    print("=" * 50)
    print("  机房设备巡检工具 (InspectTool)")
    print(f"  监听地址: {args.host}:{args.port}")
    print(f"  访问地址: http://<服务器IP>:{args.port}" if args.host in {"0.0.0.0", "::"} else f"  访问地址: {url}")
    print("  关闭此窗口或按 Ctrl+C 停止服务")
    print("=" * 50)

    if _is_healthy(health_url, timeout=1.0):
        print("\n[提示] 检测到服务已在运行。")
        if not args.no_browser:
            webbrowser.open(url)
        return 0

    if not args.no_browser:
        print("\n正在启动本地服务，就绪后将自动打开浏览器...\n")
        threading.Thread(target=_open_browser_when_ready, args=(url, health_url), daemon=True).start()
    else:
        print("\n正在启动服务...\n")

    try:
        import uvicorn
        uvicorn.run("app.main:app", host=args.host, port=args.port)
        return 0
    except KeyboardInterrupt:
        print("\n服务已停止。")
        return 0
    except Exception as exc:
        print(f"\n[错误] 启动失败: {exc}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
