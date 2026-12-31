"""Cross-platform launcher for InspectTool (Windows system tray / headless Linux / console debug)."""

from __future__ import annotations

import argparse
import ctypes
import json
import os
import sys
import threading
import time
import urllib.error
import urllib.request
import webbrowser
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
DATA_SYS_DIR = BASE_DIR / "data" / "_system"
SETTINGS_FILE = DATA_SYS_DIR / "settings.json"
LOCK_FILE = DATA_SYS_DIR / ".instance.lock"
APP_LOG_DIR = BASE_DIR / "log" / "_app"
SERVER_LOG_FILE = APP_LOG_DIR / "server.log"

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
    if sys.platform == "win32" and sys.stdout is not None:
        try:
            ctypes.windll.kernel32.SetConsoleTitleW(title)
        except Exception:
            pass


def _is_gui_python() -> bool:
    exe_name = Path(sys.executable or "").name.lower()
    return exe_name.startswith("pythonw") or sys.stdout is None or sys.stderr is None


def _ensure_stdio_for_gui() -> None:
    """Redirect None stdout/stderr under pythonw.exe to log/_app/server.log so uvicorn never crashes."""
    if sys.stdout is not None and sys.stderr is not None:
        return
    try:
        APP_LOG_DIR.mkdir(parents=True, exist_ok=True)
        fh = SERVER_LOG_FILE.open("a", encoding="utf-8", buffering=1)
        if sys.stdout is None:
            sys.stdout = fh
        if sys.stderr is None:
            sys.stderr = fh
    except OSError:
        devnull = open(os.devnull, "w", encoding="utf-8")
        if sys.stdout is None:
            sys.stdout = devnull
        if sys.stderr is None:
            sys.stderr = devnull


def _is_healthy(health_url: str, timeout: float = 1.0) -> bool:
    try:
        with urllib.request.urlopen(health_url, timeout=timeout) as resp:
            return resp.status == 200
    except (urllib.error.URLError, TimeoutError, OSError):
        return False


def _port_available(host: str, port: int) -> bool:
    import socket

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


def _notify_win_msg(title: str, text: str) -> None:
    if sys.platform == "win32":
        try:
            ctypes.windll.user32.MessageBoxW(0, text, title, 0x30)
        except Exception:
            pass


def _build_tray_icon_image():
    from PIL import Image, ImageDraw

    for ext in (".png", ".jpg", ".jpeg", ".webp"):
        cand = DATA_SYS_DIR / f"brand_logo{ext}"
        if cand.is_file():
            try:
                img = Image.open(cand).convert("RGBA")
                img.thumbnail((64, 64), Image.LANCZOS)
                canvas = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
                canvas.paste(img, ((64 - img.width) // 2, (64 - img.height) // 2), img)
                return canvas
            except Exception:
                break

    img = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    draw.rounded_rectangle([4, 4, 60, 60], radius=12, fill=(30, 58, 95, 255))
    draw.rounded_rectangle([12, 14, 52, 26], radius=3, outline=(255, 255, 255, 255), width=3)
    draw.rounded_rectangle([12, 31, 52, 43], radius=3, outline=(255, 255, 255, 255), width=3)
    draw.rounded_rectangle([12, 48, 52, 54], radius=2, fill=(148, 163, 184, 160))
    draw.ellipse([18, 18, 24, 24], fill=(52, 211, 153, 255))
    draw.ellipse([18, 35, 24, 41], fill=(96, 165, 250, 255))
    return img


def _open_log_file() -> None:
    for p in (APP_LOG_DIR / "inspecttool.log", SERVER_LOG_FILE):
        if p.is_file():
            try:
                os.startfile(str(p))  # type: ignore[attr-defined]
                return
            except Exception:
                break
    APP_LOG_DIR.mkdir(parents=True, exist_ok=True)
    try:
        os.startfile(str(APP_LOG_DIR))  # type: ignore[attr-defined]
    except Exception:
        pass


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
    parser.add_argument("--tray", action="store_true", help="Run with Windows system tray icon (no console)")
    parser.add_argument("--no-tray", action="store_true", help="Disable system tray icon")
    parser.add_argument("--console", action="store_true", help="Run in foreground console debug mode")
    args = parser.parse_args()

    gui_mode = _is_gui_python()
    if gui_mode:
        _ensure_stdio_for_gui()

    use_tray = (
        sys.platform == "win32"
        and not args.console
        and not args.no_tray
        and not args.no_browser
        and (args.tray or gui_mode)
    )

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
        if gui_mode:
            _notify_win_msg("InspectTool 启动失败", str(exc))
        return 1

    lock_fh = _acquire_single_instance_lock()
    if lock_fh is None:
        msg = "检测到另一个 InspectTool 实例正在使用同一 data 目录，建议仅运行单实例避免数据覆盖。"
        print(f"\n[警告] {msg}")
        if gui_mode:
            _notify_win_msg("InspectTool 提示", msg)

    url = f"http://{probe_host}:{port}"
    health_url = f"{url}/api/settings/health"

    print("=" * 52)
    print("  机房设备巡检工具 (InspectTool)")
    print(f"  监听地址: {args.host}:{port}")
    print(f"  访问地址: http://<服务器IP>:{port}" if args.host in {"0.0.0.0", "::"} else f"  访问地址: {url}")
    print("  作者: lxlwork1028  |  关闭此窗口或托盘/网页退出")
    print("=" * 52)

    if use_tray:
        try:
            import pystray
            import uvicorn
        except Exception as exc:
            print(f"[提示] 系统托盘组件不可用 ({exc})，已回退标准模式。")
            use_tray = False

    if not args.no_browser:
        threading.Thread(target=_open_browser_when_ready, args=(url, health_url), daemon=True).start()

    try:
        import uvicorn
        from app.services import runtime_control

        if use_tray:
            import pystray

            config = uvicorn.Config("app.main:app", host=args.host, port=port, log_config=None)
            server = uvicorn.Server(config)
            server_err: list[BaseException] = []
            icon_holder: dict[str, pystray.Icon] = {}

            def _do_shutdown() -> None:
                server.should_exit = True
                ic = icon_holder.get("icon")
                if ic is not None:
                    try:
                        ic.stop()
                    except Exception:
                        pass

            runtime_control.register_shutdown_callback(_do_shutdown)

            def _run_srv() -> None:
                try:
                    server.run()
                except BaseException as exc:  # pragma: no cover - runtime guard
                    server_err.append(exc)
                    ic = icon_holder.get("icon")
                    if ic is not None:
                        try:
                            ic.stop()
                        except Exception:
                            pass

            srv_thread = threading.Thread(target=_run_srv, name="inspecttool-uvicorn", daemon=True)
            srv_thread.start()

            def _on_open(icon, item):
                webbrowser.open(url)

            def _on_log(icon, item):
                _open_log_file()

            def _on_quit(icon, item):
                _do_shutdown()

            menu = pystray.Menu(
                pystray.MenuItem("打开管理界面", _on_open, default=True),
                pystray.MenuItem("查看运行日志", _on_log),
                pystray.Menu.SEPARATOR,
                pystray.MenuItem("停止并退出", _on_quit),
            )
            icon = pystray.Icon("InspectTool", _build_tray_icon_image(), f"InspectTool ({port})", menu)
            icon_holder["icon"] = icon
            icon.run()
            srv_thread.join(timeout=5.0)
            if server_err:
                print(f"\n[错误] 后台服务异常退出: {server_err[0]}")
                _notify_win_msg("InspectTool 异常退出", f"{server_err[0]}\n详情请查看 log\\_app\\server.log")
                return 1
            return 0

        # Standard console / Linux headless mode (still supports web shutdown button!)
        cfg_kwargs = {"log_config": None} if gui_mode else {}
        config = uvicorn.Config("app.main:app", host=args.host, port=port, **cfg_kwargs)
        server = uvicorn.Server(config)
        runtime_control.register_shutdown_callback(lambda: setattr(server, "should_exit", True))
        server.run()
        return 0
    except KeyboardInterrupt:
        print("\n服务已停止。")
        return 0
    except Exception as exc:
        print(f"\n[错误] 启动失败: {exc}")
        if gui_mode:
            _notify_win_msg("InspectTool 启动失败", str(exc))
        return 1
    finally:
        if lock_fh is not None:
            try:
                lock_fh.close()
            except OSError:
                pass


if __name__ == "__main__":
    raise SystemExit(main())
