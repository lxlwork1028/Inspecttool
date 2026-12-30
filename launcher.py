"""Cross-platform launcher for InspectTool (opens browser automatically on desktop hosts)."""

from __future__ import annotations

import argparse
import ctypes
import json
import os
import socket
import sys
import threading
import time
import urllib.error
import urllib.request
import webbrowser
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
SETTINGS_FILE = BASE_DIR / "data" / "_system" / "settings.json"
LOCK_FILE = BASE_DIR / "data" / "_system" / ".instance.lock"

FALLBACK_HOST = "127.0.0.1"
FALLBACK_PORT = 8999


def _load_configured_listen() -> tuple[str, int]:
    host = FALLBACK_HOST
    port = FALLBACK_PORT
    if SETTINGS_FILE.exists():
        try:
            raw = json.loads(SETTINGS_FILE.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                cfg_host = str(raw.get("listen_host") or "").strip()
                cfg_port = raw.get("listen_port")
                if cfg_host:
                    host = cfg_host
                if isinstance(cfg_port, int) and 1 <= cfg_port <= 65535:
                    port = cfg_port
        except (OSError, ValueError, TypeError):
            pass
    host = os.environ.get("INSPECTTOOL_HOST", host).strip() or host
    env_port = os.environ.get("INSPECTTOOL_PORT", "").strip()
    if env_port.isdigit() and 1 <= int(env_port) <= 65535:
        port = int(env_port)
    return host, port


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


def _port_available(host: str, port: int) -> bool:
    bind_host = "0.0.0.0" if host in {"0.0.0.0", ""} else host
    family = socket.AF_INET6 if ":" in bind_host else socket.AF_INET
    with socket.socket(family, socket.SOCK_STREAM) as sock:
        try:
            sock.bind((bind_host, port))
            return True
        except OSError:
            return False


def _pick_listen_port(host: str, preferred: int, allow_fallback: bool) -> int:
    if _port_available(host, preferred):
        return preferred
    if not allow_fallback:
        raise RuntimeError(f"端口 {preferred} 已被占用，请在系统设置或 --port 参数中更换端口")
    for candidate in range(preferred + 1, min(preferred + 21, 65535)):
        if _port_available(host, candidate):
            print(f"[提示] 端口 {preferred} 已被占用，自动顺延至 {candidate}")
            return candidate
    raise RuntimeError(f"端口 {preferred}..{min(preferred + 20, 65535)} 均被占用")


def _acquire_single_instance_lock():
    """Best-effort single-instance lock so two processes don't clobber the same data dir (L17)."""
    LOCK_FILE.parent.mkdir(parents=True, exist_ok=True)
    fh = LOCK_FILE.open("a+b")
    try:
        if sys.platform == "win32":
            import msvcrt
            fh.seek(0)
            msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        fh.seek(0)
        fh.truncate()
        fh.write(f"{os.getpid()}\n".encode("ascii"))
        fh.flush()
        return fh
    except OSError:
        fh.close()
        return None


def _open_browser_when_ready(url: str, health_url: str) -> None:
    deadline = time.monotonic() + 30.0
    while time.monotonic() < deadline:
        if _is_healthy(health_url, timeout=1.0):
            webbrowser.open(url)
            return
        time.sleep(0.3)


def main() -> int:
    cfg_host, cfg_port = _load_configured_listen()
    parser = argparse.ArgumentParser(description="InspectTool server launcher")
    parser.add_argument("--host", default=cfg_host, help="Bind address (default from settings.json or 127.0.0.1)")
    parser.add_argument("--port", type=int, default=None, help=f"Listen port (default from settings.json or {cfg_port})")
    parser.add_argument(
        "--no-browser",
        action="store_true",
        default=os.environ.get("INSPECTTOOL_NO_BROWSER", "").lower() in {"1", "true", "yes"},
        help="Do not auto-open browser",
    )
    args = parser.parse_args()

    explicit_port = args.port is not None
    req_port = args.port if explicit_port else cfg_port
    probe_host = "127.0.0.1" if args.host in {"0.0.0.0", "::"} else args.host

    _set_console_title("机房设备巡检工具 (InspectTool)")

    # If the configured port is already running InspectTool, just open browser
    check_url = f"http://{probe_host}:{req_port}"
    if _is_healthy(f"{check_url}/api/settings/health", timeout=1.0):
        print(f"\n[提示] 检测到 InspectTool 服务已在 {check_url} 运行。")
        if not args.no_browser:
            webbrowser.open(check_url)
        return 0

    try:
        port = _pick_listen_port(args.host, req_port, allow_fallback=not explicit_port)
    except RuntimeError as exc:
        print(f"\n[错误] {exc}")
        return 1

    lock_fh = _acquire_single_instance_lock()
    if lock_fh is None:
        print("\n[警告] 检测到另一个 InspectTool 实例正在使用同一 data 目录，建议仅运行单实例避免数据覆盖。")

    url = f"http://{probe_host}:{port}"
    health_url = f"{url}/api/settings/health"

    print("=" * 52)
    print("  机房设备巡检工具 (InspectTool)")
    print(f"  监听地址: {args.host}:{port}")
    print(f"  访问地址: http://<服务器IP>:{port}" if args.host in {"0.0.0.0", "::"} else f"  访问地址: {url}")
    print("  作者: lxlwork1028  |  关闭此窗口或按 Ctrl+C 停止")
    print("=" * 52)

    if not args.no_browser:
        print("\n正在启动本地服务，就绪后将自动打开浏览器...\n")
        threading.Thread(target=_open_browser_when_ready, args=(url, health_url), daemon=True).start()
    else:
        print("\n正在启动服务...\n")

    try:
        import uvicorn
        uvicorn.run("app.main:app", host=args.host, port=port)
        return 0
    except KeyboardInterrupt:
        print("\n服务已停止。")
        return 0
    except Exception as exc:
        print(f"\n[错误] 启动失败: {exc}")
        return 1
    finally:
        if lock_fh is not None:
            try:
                lock_fh.close()
            except OSError:
                pass


if __name__ == "__main__":
    raise SystemExit(main())
