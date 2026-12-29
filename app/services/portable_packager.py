"""Build self-contained Linux/Windows portable inspection kits for a single customer."""

from __future__ import annotations

import io
import json
import tarfile
import zipfile
from datetime import datetime
from pathlib import Path
from typing import Any

from app.config import BASE_DIR, TOOLS_DIR
from app.models import default_protocols_for_type
from app.services import excel_service, shell_script_gen, storage, tool_registry

PORTABLE_SCRIPT_PATH = BASE_DIR / "portable" / "portable_inspector.py"
RUNTIME_DIR = BASE_DIR / "portable" / "runtime"

_RUNTIME_FILES_BY_PLATFORM: dict[str, list[tuple[str, str]]] = {
    "windows": [
        ("python-3.12.10-amd64.exe", "Windows 64位 Python 3.12 离线安装包"),
        ("pylibs_win.zip", "Windows x64 离线 IPMI(pyghmi) & SSH(paramiko) 组件"),
    ],
    "linux": [
        ("python3-linux-x86_64.tar.gz", "Linux x86_64 免安装独立运行包 (Python 3.12)"),
        ("pylibs_linux.tar.gz", "Linux x86_64 离线 IPMI(pyghmi) & SSH(paramiko) 组件"),
    ],
}

_RUNTIME_FILES: list[tuple[str, str]] = [
    *_RUNTIME_FILES_BY_PLATFORM["windows"],
    *_RUNTIME_FILES_BY_PLATFORM["linux"],
]

_IPMITOOL_DIR = RUNTIME_DIR / "ipmitool"

_RUN_LINUX_SH = (
    "#!/usr/bin/env sh\n"
    "set -e\n"
    "DIR=\"$(cd \"$(dirname \"$0\")\" && pwd)\"\n"
    "cd \"$DIR\"\n"
    "\n"
    "check_py() {\n"
    "    \"$1\" -c \"import sys; raise SystemExit(0 if sys.version_info >= (3, 8) else 1)\" >/dev/null 2>&1\n"
    "}\n"
    "\n"
    "check_py312() {\n"
    "    \"$1\" -c \"import sys; raise SystemExit(0 if sys.version_info[:2] == (3, 12) else 1)\" >/dev/null 2>&1\n"
    "}\n"
    "\n"
    "PY=\"\"\n"
    "ARCH=\"$(uname -m 2>/dev/null || echo unknown)\"\n"
    "# Prefer bundled Python 3.12 on x86_64 when bundled pylibs match ABI\n"
    "if [ -f \"$DIR/runtime/python3-linux-x86_64.tar.gz\" ] && [ -f \"$DIR/runtime/pylibs_linux.tar.gz\" ] && { [ \"$ARCH\" = \"x86_64\" ] || [ \"$ARCH\" = \"amd64\" ]; }; then\n"
    "    if command -v python3 >/dev/null 2>&1 && check_py312 python3; then\n"
    "        PY=python3\n"
    "    else\n"
    "        if [ ! -x \"$DIR/.runtime_linux/python/bin/python3\" ]; then\n"
    "            echo \"[INFO] Extracting bundled Python 3.12 (matches offline IPMI/SSH libs)...\"\n"
    "            mkdir -p \"$DIR/.runtime_linux\"\n"
    "            tar -xzf \"$DIR/runtime/python3-linux-x86_64.tar.gz\" -C \"$DIR/.runtime_linux\"\n"
    "        fi\n"
    "        if [ -x \"$DIR/.runtime_linux/python/bin/python3\" ]; then\n"
    "            PY=\"$DIR/.runtime_linux/python/bin/python3\"\n"
    "        fi\n"
    "    fi\n"
    "fi\n"
    "\n"
    "if [ -z \"$PY\" ] && command -v python3 >/dev/null 2>&1 && check_py python3; then\n"
    "    PY=python3\n"
    "elif [ -z \"$PY\" ] && command -v python >/dev/null 2>&1 && check_py python; then\n"
    "    PY=python\n"
    "fi\n"
    "\n"
    "# Fallback to bundled standalone x86_64 Python 3.12 (no root, no gcc required)\n"
    "if [ -z \"$PY\" ] && [ -f \"$DIR/runtime/python3-linux-x86_64.tar.gz\" ]; then\n"
    "    if [ \"$ARCH\" = \"x86_64\" ] || [ \"$ARCH\" = \"amd64\" ]; then\n"
    "        if [ ! -x \"$DIR/.runtime_linux/python/bin/python3\" ]; then\n"
    "            echo \"[INFO] System Python 3.8+ not found; extracting bundled Python 3.12...\"\n"
    "            mkdir -p \"$DIR/.runtime_linux\"\n"
    "            tar -xzf \"$DIR/runtime/python3-linux-x86_64.tar.gz\" -C \"$DIR/.runtime_linux\"\n"
    "        fi\n"
    "        if [ -x \"$DIR/.runtime_linux/python/bin/python3\" ]; then\n"
    "            PY=\"$DIR/.runtime_linux/python/bin/python3\"\n"
    "        fi\n"
    "    fi\n"
    "fi\n"
    "\n"
    "if [ -z \"$PY\" ]; then\n"
    "    echo \"[ERROR] Python 3.8+ not found.\"\n"
    "    if [ -f \"$DIR/runtime/Python-3.12.10.tgz\" ]; then\n"
    "        echo \"[INFO] Offline source archive available: runtime/Python-3.12.10.tgz\"\n"
    "    fi\n"
    "    exit 1\n"
    "fi\n"
    "\n"
    "chmod +x \"$DIR/portable_inspector.py\" 2>/dev/null || true\n"
    "exec \"$PY\" \"$DIR/portable_inspector.py\" \"$@\"\n"
)

# Pure ASCII + CRLF for Windows cmd.exe safety across all codepages
_RUN_WINDOWS_BAT = (
    "@echo off\r\n"
    "title InspectTool Portable Inspector\r\n"
    "cd /d \"%~dp0\"\r\n"
    "\r\n"
    "set \"PY_CMD=\"\r\n"
    "where py >nul 2>nul\r\n"
    "if not errorlevel 1 (\r\n"
    "    py -3 -c \"import sys; raise SystemExit(0 if sys.version_info >= (3, 8) else 1)\" >nul 2>nul\r\n"
    "    if not errorlevel 1 set \"PY_CMD=py -3\"\r\n"
    ")\r\n"
    "if not defined PY_CMD (\r\n"
    "    where python >nul 2>nul\r\n"
    "    if not errorlevel 1 (\r\n"
    "        python -c \"import sys; raise SystemExit(0 if sys.version_info >= (3, 8) else 1)\" >nul 2>nul\r\n"
    "        if not errorlevel 1 set \"PY_CMD=python\"\r\n"
    "    )\r\n"
    ")\r\n"
    "if defined PY_CMD (\r\n"
    "    %PY_CMD% portable_inspector.py %*\r\n"
    "    goto :done\r\n"
    ")\r\n"
    "echo [ERROR] Python 3.8+ not found on this Windows host.\r\n"
    "if exist \"runtime\\python-3.12.10-amd64.exe\" (\r\n"
    "    echo [INFO] Offline installer included: runtime\\python-3.12.10-amd64.exe\r\n"
    "    echo        Run it and check \"Add python.exe to PATH\", then run this script again.\r\n"
    ")\r\n"
    "\r\n"
    ":done\r\n"
    "echo.\r\n"
    "pause\r\n"
)


def _safe_name(name: str) -> str:
    cleaned = "".join(ch if ch not in '<>:"/\\|?*\x00-\x1f' else "_" for ch in (name or "customer").strip())
    return (cleaned[:50].strip(". ") or "customer")


def get_runtime_status() -> dict[str, Any]:
    files = []
    total_bytes = 0
    for fname, desc in _RUNTIME_FILES:
        p = RUNTIME_DIR / fname
        if p.exists() and p.is_file():
            sz = p.stat().st_size
            total_bytes += sz
            files.append({"name": fname, "description": desc, "size_bytes": sz, "size_mb": round(sz / 1024 / 1024, 1)})
    if _IPMITOOL_DIR.is_dir():
        for p in sorted(_IPMITOOL_DIR.iterdir()):
            if p.is_file():
                sz = p.stat().st_size
                total_bytes += sz
                files.append({
                    "name": f"ipmitool/{p.name}",
                    "description": "离线 ipmitool 原生安装包/可执行文件",
                    "size_bytes": sz,
                    "size_mb": round(sz / 1024 / 1024, 2),
                })
    return {
        "available": len(files) > 0,
        "files": files,
        "total_mb": round(total_bytes / 1024 / 1024, 1),
    }


def _build_slim_devices_payload(
    customer_name: str,
    devices: list[dict[str, Any]],
    *,
    platform: str,
    protocols: list[str] | None,
    tool_overrides: dict[str, list[str]] | None,
    include_passwords: bool,
) -> tuple[dict[str, Any], dict[str, dict[str, Any]]]:
    """Build lean JSON payload containing only IP, protocols, credentials, and matched tool_ids."""
    all_tools = tool_registry.list_tools()
    by_id = {t["id"]: t for t in all_tools}
    used_tools: dict[str, dict[str, Any]] = {}
    slim_list: list[dict[str, Any]] = []
    overrides = tool_overrides or {}

    for dev in devices:
        dev_id = str(dev.get("id") or "")
        ovr_ids = overrides.get(dev_id) or []
        if ovr_ids:
            matched = [by_id[tid] for tid in ovr_ids if tid in by_id]
        else:
            matched = tool_registry.match_tools_for_device(dev, allowed_protocols=protocols)

        for t in matched:
            used_tools[t["id"]] = t

        bmc = str(dev.get("bmc_ip") or "").strip()
        mgmt = str(dev.get("ip") or "").strip()
        primary_ip = bmc or mgmt

        dev_protos = list(dev.get("preferred_protocols") or default_protocols_for_type(str(dev.get("device_type") or "")))
        if protocols:
            allowed_set = set(protocols)
            dev_protos = [p for p in dev_protos if p in allowed_set]
        if matched:
            m_protos = [str(t.get("protocol") or "") for t in matched]
            ordered = list(dict.fromkeys([*m_protos, *dev_protos]))
        else:
            ordered = dev_protos

        entry: dict[str, Any] = {
            "id": dev_id,
            "name": str(dev.get("name") or primary_ip or "未命名设备"),
            "ip": primary_ip,
            "device_type": str(dev.get("device_type") or "server"),
            "vendor": str(dev.get("vendor") or "通用"),
            "protocols": ordered,
            "tool_ids": [t["id"] for t in matched],
        }
        if mgmt and bmc and mgmt != bmc:
            entry["ssh_ip"] = mgmt

        for proto, def_port in (("redfish", 443), ("ipmi", 623), ("ssh", 22)):
            user = str(dev.get(f"{proto}_user") or "").strip()
            pwd = str(dev.get(f"{proto}_password") or "") if include_passwords else ""
            if user or (proto in ordered):
                blk: dict[str, Any] = {
                    "port": int(dev.get(f"{proto}_port") or def_port),
                    "user": user,
                    "password": pwd,
                }
                if proto == "ssh" and dev.get("ssh_enable_password"):
                    blk["enable_password"] = str(dev.get("ssh_enable_password") or "") if include_passwords else ""
                entry[proto] = blk
        slim_list.append(entry)

    payload: dict[str, Any] = {
        "schema_version": "2.0",
        "customer_name": customer_name,
        "platform": platform,
        "generated_at": storage.now_iso(),
        "device_count": len(slim_list),
        "devices": slim_list,
    }
    return payload, used_tools


def _build_readme(
    customer_name: str,
    include_passwords: bool,
    include_runtime: bool,
    device_count: int,
    platform: str = "both",
    slim_mode: bool = False,
) -> str:
    src_file = "devices.json（仅含 IP、协议与账号凭据）" if slim_mode else "device_list.xlsx / devices.json"
    pwd_note = (
        "本包已包含所选设备的明文用户名与密码（位于 devices.json 及纯脚本文件中），请妥善保管并在巡检完成后及时清理。"
        if include_passwords
        else "本包默认未包含密码，请先补齐设备 IP 及账号密码后再执行。"
    )
    rt_note = (
        "\n离线运行环境与协议组件（runtime/ 目录已内嵌）：\n"
        + ("  - Linux x86_64：run_linux.sh 自动解压 runtime/python3-linux-x86_64.tar.gz 并加载 pyghmi/paramiko；runtime/ipmitool/ 含离线 RPM。\n" if platform in {"linux", "both"} else "")
        + ("  - Windows x64：双击 runtime/python-3.12.10-amd64.exe 安装（勾选 Add to PATH），run_windows.bat 自动加载 pyghmi/paramiko。\n" if platform in {"windows", "both"} else "")
        if include_runtime
        else "\n提示：当前为轻量脚本包（未内嵌 Python 运行包）。若客户跳板机无 Python 环境，请直接执行下方的纯 curl/Shell/PowerShell 脚本！\n"
    )
    linux_sec = (
        "\n一、在客户 Linux 服务器运行：\n"
        "  方式 A（纯 Shell + curl，无需 Python / jq，推荐无环境跳板机）：\n"
        "    sh inspect_curl.sh\n"
        "    （Redfish 直接用 curl 采集；若已装 ipmitool / sshpass 也会自动执行 IPMI / SSH。）\n"
        "  方式 B（Python 执行器，支持完整交互式 SSH 与内置 pyghmi IPMI）：\n"
        "    ./run_linux.sh\n"
        "    （可选参数：./run_linux.sh --check | --dry-run | --concurrency 5 --timeout 30）\n"
        if platform in {"linux", "both"}
        else ""
    )
    win_sec = (
        "\n二、在客户 Windows 跳板机运行：\n"
        "  方式 A（纯 PowerShell + curl.exe，无需 Python / 无需安装任何软件）：\n"
        "    双击 inspect_curl.bat，或在 PowerShell 中运行：\n"
        "    powershell -NoProfile -ExecutionPolicy Bypass -File .\\inspect_curl.ps1\n"
        "  方式 B（Python 执行器，支持完整交互式 SSH 与内置 pyghmi IPMI）：\n"
        "    双击 run_windows.bat\n"
        if platform in {"windows", "both"}
        else ""
    )
    return (
        f"InspectTool 离线巡检包 — {customer_name}\n"
        "============================================================\n"
        f"目标平台：{platform} | 包含设备：{device_count} 台（{src_file}）\n"
        f"安全说明：{pwd_note}\n"
        f"{rt_note}"
        f"{linux_sec}"
        f"{win_sec}"
        "\n三、回传生成 Word 巡检报告：\n"
        "  巡检结束后会在 output/ 目录生成脱敏日志包（不含 devices.json 及密码）：\n"
        f"    {customer_name}_巡检日志_<时间戳>.tar.gz (Linux) 或 .zip (Windows)\n"
        "  拷回本机后打开 InspectTool →「诊断日志与导入」→「离线诊断包导入分析」，即可一键生成 Word 报告。\n"
    )


def build_portable_kit(
    customer_name: str,
    *,
    device_ids: list[str] | None = None,
    protocols: list[str] | None = None,
    tool_overrides: dict[str, list[str]] | None = None,
    platform: str = "both",
    include_passwords: bool = False,
    include_python_runtime: bool = False,
    archive_format: str = "tar.gz",
    excel_override_bytes: bytes | None = None,
    concurrency: int = 5,
    timeout: int = 25,
) -> tuple[str, bytes, str]:
    """Return (filename, bytes, media_type) for a portable Linux/Windows inspection kit."""
    safe_customer = storage.ensure_customer_exists(customer_name)
    all_devices = storage.list_devices(safe_customer)
    slim_mode = device_ids is not None
    if device_ids is not None:
        id_set = set(device_ids)
        devices = [d for d in all_devices if d.get("id") in id_set]
        if not devices:
            raise ValueError("未找到所选设备，请重新勾选后再导出")
    else:
        devices = all_devices

    plat = platform.lower().strip()
    if plat not in {"linux", "windows", "both"}:
        plat = "both"

    tool_registry.ensure_default_presets(overwrite=False)
    if not PORTABLE_SCRIPT_PATH.exists():
        raise FileNotFoundError("未找到 portable/portable_inspector.py")

    slim_payload, used_tools = _build_slim_devices_payload(
        safe_customer,
        devices,
        platform=plat,
        protocols=protocols,
        tool_overrides=tool_overrides,
        include_passwords=include_passwords,
    )
    slim_devices = slim_payload["devices"]

    # When exporting full customer kit from Diag tab, include all tools; when exporting selected devices, include matched tools
    if slim_mode and used_tools:
        tool_map_for_bundle = used_tools
    else:
        tool_map_for_bundle = {t["id"]: t for t in tool_registry.list_tools()}

    settings = storage.load_settings()
    eff_conc = concurrency or settings.default_concurrency
    eff_timeout = timeout or settings.default_timeout
    config_payload: dict[str, Any] = {
        "schema_version": "2.0",
        "customer_name": safe_customer,
        "platform": plat,
        "concurrency": eff_conc,
        "timeout": eff_timeout,
        "redact_secrets": bool(settings.redact_secrets_in_logs),
        "generated_at": storage.now_iso(),
    }

    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    plat_tag = {"linux": "Linux", "windows": "Win", "both": "离线"}.get(plat, "离线")
    folder = f"{_safe_name(safe_customer)}_{plat_tag}巡检包"
    fmt = archive_format.lower().strip().lstrip(".")
    if fmt not in {"tar.gz", "tgz", "zip"}:
        fmt = "zip" if plat == "windows" else "tar.gz"

    has_rt = False
    runtime_entries: list[tuple[str, Path, int]] = []
    if include_python_runtime:
        rt_list = _RUNTIME_FILES if plat == "both" else _RUNTIME_FILES_BY_PLATFORM.get(plat, _RUNTIME_FILES)
        for fname, _ in rt_list:
            p = RUNTIME_DIR / fname
            if p.exists() and p.is_file():
                runtime_entries.append((f"runtime/{fname}", p, 0o644))
        if _IPMITOOL_DIR.is_dir():
            for p in sorted(_IPMITOOL_DIR.iterdir()):
                if not p.is_file():
                    continue
                is_win_bin = p.name.lower().endswith(".exe")
                is_linux_bin = p.name.lower().endswith((".rpm", ".deb", ".apk")) or p.name == "ipmitool"
                if plat == "linux" and is_win_bin:
                    continue
                if plat == "windows" and is_linux_bin:
                    continue
                mode = 0o755 if p.name == "ipmitool" else 0o644
                runtime_entries.append((f"runtime/ipmitool/{p.name}", p, mode))
        has_rt = bool(runtime_entries)

    entries: list[tuple[str, bytes, int]] = [
        ("portable_inspector.py", PORTABLE_SCRIPT_PATH.read_bytes().replace(b"\r\n", b"\n"), 0o755),
        ("devices.json", json.dumps(slim_payload, ensure_ascii=False, indent=2).encode("utf-8"), 0o644),
        ("README_使用说明.txt", _build_readme(safe_customer, include_passwords, has_rt, len(devices), platform=plat, slim_mode=slim_mode).encode("utf-8"), 0o644),
        ("config.json", json.dumps(config_payload, ensure_ascii=False, indent=2).encode("utf-8"), 0o644),
    ]
    if plat in {"linux", "both"}:
        entries.append(("run_linux.sh", _RUN_LINUX_SH.encode("utf-8"), 0o755))
        entries.append(("inspect_curl.sh", shell_script_gen.generate_linux_curl_sh(safe_customer, slim_devices, tool_map_for_bundle, timeout=eff_timeout), 0o755))
    if plat in {"windows", "both"}:
        entries.append(("run_windows.bat", _RUN_WINDOWS_BAT.encode("ascii"), 0o644))
        entries.append(("inspect_curl.bat", shell_script_gen.generate_windows_curl_bat(), 0o644))
        entries.append(("inspect_curl.ps1", shell_script_gen.generate_windows_curl_ps1(safe_customer, slim_devices, tool_map_for_bundle, timeout=eff_timeout), 0o644))

    # Keep device_list.xlsx for full-customer Diag exports (and backward compatibility)
    if not slim_mode:
        if excel_override_bytes:
            excel_bytes = excel_override_bytes
        else:
            excel_bytes = excel_service.export_devices_excel_bytes(devices, include_passwords=include_passwords)
        entries.append(("device_list.xlsx", excel_bytes, 0o644))

    for tid, tdata in sorted(tool_map_for_bundle.items()):
        clean_tool = dict(tdata)
        clean_tool.pop("file_path", None)
        entries.append((f"tools/{tid}.json", json.dumps(clean_tool, ensure_ascii=False, indent=2).encode("utf-8"), 0o644))

    buf = io.BytesIO()
    if fmt == "zip":
        fname = f"{folder}_{ts}.zip"
        with zipfile.ZipFile(buf, mode="w", compression=zipfile.ZIP_DEFLATED) as zf:
            for rel, data, mode in entries:
                zi = zipfile.ZipInfo(f"{folder}/{rel}")
                zi.compress_type = zipfile.ZIP_DEFLATED
                zi.external_attr = (mode & 0xFFFF) << 16
                zf.writestr(zi, data)
            for rel, fpath, mode in runtime_entries:
                zf.write(fpath, arcname=f"{folder}/{rel}", compress_type=zipfile.ZIP_STORED)
        return fname, buf.getvalue(), "application/zip"

    ext = "tgz" if fmt == "tgz" else "tar.gz"
    fname = f"{folder}_{ts}.{ext}"
    clevel = 1 if runtime_entries else 6
    with tarfile.open(fileobj=buf, mode="w:gz", compresslevel=clevel) as tf:
        for rel, data, mode in entries:
            ti = tarfile.TarInfo(name=f"{folder}/{rel}")
            ti.size = len(data)
            ti.mode = mode
            ti.mtime = int(datetime.now().timestamp())
            tf.addfile(ti, io.BytesIO(data))
        for rel, fpath, mode in runtime_entries:
            ti = tarfile.TarInfo(name=f"{folder}/{rel}")
            ti.size = fpath.stat().st_size
            ti.mode = mode
            ti.mtime = int(fpath.stat().st_mtime)
            with fpath.open("rb") as fh:
                tf.addfile(ti, fh)
    return fname, buf.getvalue(), "application/gzip"
