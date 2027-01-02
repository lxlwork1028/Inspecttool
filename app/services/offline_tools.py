"""Offline single-file Go inspection tool catalog, native devices.json export, and result JSON ZIP import."""

from __future__ import annotations

import io
import json
import os
import re
import uuid
import zipfile
from datetime import datetime
from pathlib import Path
from typing import Any

import httpx

from app import config
from app.models import DEVICE_TYPE_LABELS, HEALTH_LABELS
from app.services import storage

PUBLIC_RELEASE_REPO = "lxlwork1028/inspect-tools-releases"
DEFAULT_MANIFEST_URL = os.environ.get(
    "INSPECTTOOL_OFFLINE_MANIFEST_URL",
    f"https://raw.githubusercontent.com/{PUBLIC_RELEASE_REPO}/main/latest.json",
).strip()
_RELEASE_BASE = f"https://github.com/{PUBLIC_RELEASE_REPO}/releases"

_MAX_LOGO_BYTES = 2 * 1024 * 1024  # 2 MiB
_MAX_RESULT_ZIP_BYTES = 250 * 1024 * 1024
_MAX_RESULT_MEMBER_BYTES = 16 * 1024 * 1024

DEFAULT_OFFLINE_TOOLS: list[dict[str, Any]] = [
    {
        "id": "srv_inspect_tool",
        "name": "通用服务器巡检工具",
        "device_type": "server",
        "version": "v1.0.0",
        "repo_url": "",
        "release_url": f"{_RELEASE_BASE}/tag/srv_inspect_tool-v1.0.0",
        "win_binary": "srv_inspect_tool.exe",
        "linux_binary": "srv_inspect_tool-linux-amd64",
        "win_url": f"{_RELEASE_BASE}/download/srv_inspect_tool-v1.0.0/srv_inspect_tool.exe",
        "linux_url": f"{_RELEASE_BASE}/download/srv_inspect_tool-v1.0.0/srv_inspect_tool-linux-amd64",
        "summary": "针对无外网机房的跨平台静态单文件服务器巡检工具（Go + 内嵌 Web UI & CLI）。",
        "protocols_desc": "Redfish / IPMI (lanplus/lan) + TSR/.sds/onekeylog 离线包与 SSH 回显解析",
        "usage_commands": [
            "# 方式一：将导出的 *_srv_inspect_tool_devices.json 或 devices.json 放在工具同目录直接双击启动加载，或启动后在 Web 界面导入 Excel/JSON（自动保存至 srv_data\\device）",
            ".\\srv_inspect_tool.exe",
            "# 方式二：命令行导入并立即验证通讯",
            ".\\srv_inspect_tool.exe import -f devices.json",
            "# 执行全量巡检并导出汇总报告",
            ".\\srv_inspect_tool.exe run -p full -out .\\服务器巡检汇总.md",
            "# Linux 无头模式",
            "./srv_inspect_tool-linux-amd64 -listen 0.0.0.0:8080 -no-browser",
        ],
        "notes": "支持 Dell iDRAC / H3C HDM / 华为·超聚变 iBMC / 浪潮 BMC / 联想 XCC 及通用 Redfish/IPMI。",
    },
    {
        "id": "storage_inspect_tool",
        "name": "存储设备离线巡检工具",
        "device_type": "storage",
        "version": "v1.0.0",
        "repo_url": "",
        "release_url": f"{_RELEASE_BASE}/tag/storage_inspect_tool-v1.0.0",
        "win_binary": "storage_inspect_tool.exe",
        "linux_binary": "storage_inspect_tool-linux-amd64",
        "win_url": f"{_RELEASE_BASE}/download/storage_inspect_tool-v1.0.0/storage_inspect_tool.exe",
        "linux_url": f"{_RELEASE_BASE}/download/storage_inspect_tool-v1.0.0/storage_inspect_tool-linux-amd64",
        "summary": "严格只读的存储阵列批量离线单文件巡检工具（内置 Web UI & CLI，默认端口 8088）。",
        "protocols_desc": "REST API (Dell SC / Unity / PowerStore / HDS VSP) / SNMPv2c·v3 / SSH & CLI 离线回显",
        "usage_commands": [
            "# 方式一：将导出的 *_storage_inspect_tool_devices.json 或 devices.json 放在工具同目录直接双击启动加载，或启动后在 Web 界面导入 Excel/JSON（自动保存至 storage_data\\device）",
            ".\\storage_inspect_tool.exe",
            "# 方式二：命令行导入并验证通讯",
            ".\\storage_inspect_tool.exe import -f devices.json -verify",
            "# 执行全量巡检并导出结果 JSON/报告",
            ".\\storage_inspect_tool.exe run -p full -out .\\存储巡检报告.md",
            "# Linux 无头模式",
            "./storage_inspect_tool-linux-amd64 -listen 0.0.0.0:8088 -no-browser",
        ],
        "notes": "覆盖 Dell SC / Unity / PowerStore T / HDS VSP Gxx0 与通用 Swordfish；结束强制注销会话。",
    },
    {
        "id": "sw_inspect_tool",
        "name": "通用交换机离线巡检工具",
        "device_type": "switch",
        "version": "v1.0.0",
        "repo_url": "",
        "release_url": f"{_RELEASE_BASE}/tag/sw_inspect_tool-v1.0.0",
        "win_binary": "sw_inspect_tool.exe",
        "linux_binary": "sw_inspect_tool-linux-amd64",
        "win_url": f"{_RELEASE_BASE}/download/sw_inspect_tool-v1.0.0/sw_inspect_tool.exe",
        "linux_url": f"{_RELEASE_BASE}/download/sw_inspect_tool-v1.0.0/sw_inspect_tool-linux-amd64",
        "summary": "网络与光纤 (FC SAN) 交换机一体化离线单文件巡检工具（默认端口 8087）。",
        "protocols_desc": "纯 Go SSH 交互式 CLI / SNMPv2c·v3 + 离线 SSH 回显解析",
        "usage_commands": [
            "# 方式一：将导出的 *_sw_inspect_tool_devices.json 或 devices.json 放在工具同目录直接双击启动加载，或启动后在 Web 界面导入 Excel/JSON（自动保存至 sw_data\\device）",
            ".\\sw_inspect_tool.exe",
            "# 方式二：命令行导入清单",
            ".\\sw_inspect_tool.exe import -f devices.json",
            "# 执行全量或 FC 光纤专项巡检",
            ".\\sw_inspect_tool.exe run -p full -out .\\交换机巡检报告.md",
            "# Linux 无头模式",
            "./sw_inspect_tool-linux-amd64 -listen 0.0.0.0:8087 -no-browser",
        ],
        "notes": "支持华为 VRP/SNS、H3C Comware/FC、锐捷 RGOS、Cisco IOS/NX-OS/MDS、Brocade FOS；默认只读命令白名单。",
    },
    {
        "id": "vmware_inspect_tool",
        "name": "VMware 虚拟化离线巡检工具",
        "device_type": "virtualization",
        "version": "v1.0.0",
        "repo_url": "",
        "release_url": f"{_RELEASE_BASE}/tag/vmware_inspect_tool-v1.0.0",
        "win_binary": "vmware_inspect_tool.exe",
        "linux_binary": "vmware_inspect_tool-linux-amd64",
        "win_url": f"{_RELEASE_BASE}/download/vmware_inspect_tool-v1.0.0/vmware_inspect_tool.exe",
        "linux_url": f"{_RELEASE_BASE}/download/vmware_inspect_tool-v1.0.0/vmware_inspect_tool-linux-amd64",
        "summary": "覆盖 vCSA / ESXi / vSAN / 插件扩展与 RVTools 离线导入的单文件工具（默认端口 8086）。",
        "protocols_desc": "vSphere 只读 API / Skyline Health + RVTools Excel/ZIP 离线导入",
        "usage_commands": [
            "# 方式一：将导出的 *_vmware_inspect_tool_devices.json 或 devices.json 放在工具同目录直接双击启动加载，或启动后在 Web 界面导入 Excel/JSON（自动保存至 VMware_data\\device）",
            ".\\vmware_inspect_tool.exe",
            "# 方式二：命令行导入并验证通讯",
            ".\\vmware_inspect_tool.exe import -f devices.json -verify",
            "# 执行在线巡检并导出结果 JSON 快照",
            ".\\vmware_inspect_tool.exe run -p full -export-json",
            "# Linux 无头模式",
            "./vmware_inspect_tool-linux-amd64 -listen 0.0.0.0:8086 -no-browser",
        ],
        "notes": "支持在线直连与 RVTools 离线导入；巡检产出的 JSON 集合 ZIP 可直接回传导入本平台排版出报告。",
    },
]

_TOOL_BY_ID = {t["id"]: t for t in DEFAULT_OFFLINE_TOOLS}


def fetch_latest_manifest(timeout: float = 6.0) -> dict[str, Any]:
    """Fetch public binary-only release manifest (latest.json) without any GitHub token.

    Gracefully returns ok=False on offline/air-gapped hosts so the UI never blocks or errors out.
    """
    url = DEFAULT_MANIFEST_URL
    try:
        with httpx.Client(timeout=timeout, follow_redirects=True) as client:
            resp = client.get(url, headers={"Accept": "application/json", "Cache-Control": "no-cache"})
            resp.raise_for_status()
            data = resp.json()
        if not isinstance(data, dict) or not isinstance(data.get("tools"), dict):
            return {"ok": False, "manifest_url": url, "error": "清单格式无效", "tools": {}}
        return {
            "ok": True,
            "manifest_url": url,
            "updated_at": str(data.get("updated_at") or ""),
            "tools": data["tools"],
        }
    except Exception as exc:
        return {
            "ok": False,
            "manifest_url": url,
            "error": str(exc),
            "tools": {},
        }


def list_offline_tools() -> list[dict[str, Any]]:
    config.ensure_base_dirs()
    saved = storage.read_json(config.OFFLINE_TOOLS_FILE, None)
    if isinstance(saved, list) and saved:
        out = [item for item in saved if isinstance(item, dict) and item.get("id")]
        if out:
            return out
    return [dict(t) for t in DEFAULT_OFFLINE_TOOLS]


def save_offline_tools(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    config.ensure_base_dirs()
    cleaned: list[dict[str, Any]] = []
    seen: set[str] = set()
    for item in items:
        tid = re.sub(r"[^a-zA-Z0-9_-]", "", str(item.get("id") or "").strip())
        if not tid or tid in seen:
            continue
        seen.add(tid)
        cleaned.append({
            "id": tid,
            "name": str(item.get("name") or tid).strip(),
            "device_type": str(item.get("device_type") or "server"),
            "version": str(item.get("version") or "v1.0.0").strip(),
            "repo_url": str(item.get("repo_url") or "").strip(),
            "release_url": str(item.get("release_url") or "").strip(),
            "win_binary": str(item.get("win_binary") or "").strip(),
            "linux_binary": str(item.get("linux_binary") or "").strip(),
            "win_url": str(item.get("win_url") or "").strip(),
            "linux_url": str(item.get("linux_url") or "").strip(),
            "summary": str(item.get("summary") or "").strip(),
            "protocols_desc": str(item.get("protocols_desc") or "").strip(),
            "usage_commands": [str(x) for x in (item.get("usage_commands") or []) if str(x).strip()],
            "notes": str(item.get("notes") or "").strip(),
        })
    if not cleaned:
        raise ValueError("离线工具列表不能为空")
    storage.write_json_atomic(config.OFFLINE_TOOLS_FILE, cleaned, backup=True)
    return cleaned


def _map_server_vendor(v: str) -> str:
    low = (v or "").strip().lower()
    if "dell" in low:
        return "dell"
    if "h3c" in low or "新华三" in low:
        return "h3c"
    if "华为" in low or "超聚变" in low or "huawei" in low or "xfusion" in low:
        return "huawei"
    if "浪潮" in low or "inspur" in low:
        return "inspur"
    if "联想" in low or "lenovo" in low:
        return "lenovo"
    return "generic" if low and low != "通用" else "auto"


def _map_switch_vendor(v: str) -> str:
    low = (v or "").strip().lower()
    if "华为" in low or "huawei" in low:
        return "huawei"
    if "h3c" in low or "新华三" in low:
        return "h3c"
    if "锐捷" in low or "ruijie" in low:
        return "ruijie"
    if "cisco" in low or "思科" in low:
        return "cisco"
    if "brocade" in low or "博科" in low:
        return "brocade"
    return "generic" if low and low != "通用" else "auto"


def _detect_switch_type(dev: dict[str, Any]) -> str:
    hay = f"{dev.get('vendor', '')} {dev.get('model', '')} {dev.get('role', '')} {dev.get('name', '')}".lower()
    if any(k in hay for k in ("brocade", "mds", "sns", "san", "fc", "光纤")):
        return "fc"
    return "network"


def map_device_for_tool(dev: dict[str, Any], tool_id: str, customer_name: str, include_passwords: bool) -> dict[str, Any]:
    addr = str(dev.get("bmc_ip") or dev.get("ip") or "").strip()
    mgmt_ip = str(dev.get("ip") or dev.get("bmc_ip") or "").strip()
    group = str(dev.get("location") or customer_name).strip()
    note = str(dev.get("notes") or "").strip()
    if dev.get("role") and dev["role"] not in note:
        note = f"{dev['role']} | {note}" if note else str(dev["role"])

    if tool_id == "srv_inspect_tool":
        protos = dev.get("preferred_protocols") or []
        proto = "ipmi" if ("ipmi" in protos and "redfish" not in protos) else ("redfish" if ("redfish" in protos and "ipmi" not in protos) else "auto")
        user = str(dev.get("redfish_user") or dev.get("ipmi_user") or "").strip()
        pwd = str(dev.get("redfish_password") or dev.get("ipmi_password") or "") if include_passwords else ""
        return {
            "id": addr or str(dev.get("id") or ""),
            "name": str(dev.get("name") or addr),
            "ip": addr,
            "port": int(dev.get("redfish_port") or 443),
            "username": user,
            "password": pwd,
            "vendor": _map_server_vendor(str(dev.get("vendor") or "")),
            "protocol": proto,
            "group": group,
            "remark": note,
        }

    if tool_id == "storage_inspect_tool":
        fam = str(dev.get("storage_family") or "auto")
        if fam not in {"auto", "dell_sc", "dell_unity", "dell_powerstore", "hds_vsp", "generic"}:
            fam = "auto"
        protos = dev.get("preferred_protocols") or []
        pmode = "rest" if ("api" in protos and "ssh" not in protos) else ("ssh" if ("ssh" in protos and "api" not in protos) else "auto")
        user = str(dev.get("api_user") or dev.get("ssh_user") or dev.get("redfish_user") or "").strip()
        pwd = str(dev.get("api_password") or dev.get("ssh_password") or dev.get("redfish_password") or "") if include_passwords else ""
        return {
            "id": str(dev.get("id") or addr),
            "name": str(dev.get("name") or addr),
            "host": addr,
            "port": int(dev.get("api_port") or 443),
            "ssh_port": int(dev.get("ssh_port") or 22),
            "family": fam,
            "protocol_mode": pmode,
            "group": group,
            "username": user,
            "password": pwd,
            "notes": note,
        }

    if tool_id == "sw_inspect_tool":
        user = str(dev.get("ssh_user") or "").strip()
        pwd = str(dev.get("ssh_password") or "") if include_passwords else ""
        enable_pwd = str(dev.get("ssh_enable_password") or "") if include_passwords else ""
        return {
            "id": mgmt_ip or str(dev.get("id") or ""),
            "name": str(dev.get("name") or mgmt_ip),
            "ip": mgmt_ip,
            "ssh_port": int(dev.get("ssh_port") or 22),
            "username": user,
            "password": pwd,
            "enable_pass": enable_pwd,
            "vendor": _map_switch_vendor(str(dev.get("vendor") or "")),
            "switch_type": _detect_switch_type(dev),
            "protocol": "ssh",
            "group": group,
            "remark": note,
        }

    if tool_id == "vmware_inspect_tool":
        role_hint = f"{dev.get('role', '')} {dev.get('model', '')} {dev.get('name', '')}".lower()
        role = "vcenter" if any(k in role_hint for k in ("vcenter", "vcsa", "vc")) else ("esxi" if "esxi" in role_hint else "auto")
        user = str(dev.get("redfish_user") or dev.get("ssh_user") or dev.get("api_user") or "").strip()
        pwd = str(dev.get("redfish_password") or dev.get("ssh_password") or dev.get("api_password") or "") if include_passwords else ""
        return {
            "id": str(dev.get("id") or mgmt_ip),
            "name": str(dev.get("name") or mgmt_ip),
            "ip": mgmt_ip,
            "port": int(dev.get("api_port") or dev.get("redfish_port") or 443),
            "username": user,
            "password": pwd,
            "group": group,
            "role": role,
            "note": note,
        }

    raise ValueError(f"不支持的离线工具 ID：{tool_id}")


def export_tool_devices_json(
    customer_name: str,
    tool_id: str,
    *,
    include_passwords: bool = False,
    device_ids: list[str] | None = None,
) -> tuple[str, bytes]:
    safe_customer = storage.ensure_customer_exists(customer_name)
    tools = {t["id"]: t for t in list_offline_tools()}
    tool = tools.get(tool_id) or _TOOL_BY_ID.get(tool_id)
    if not tool:
        raise ValueError(f"未知的离线巡检工具：{tool_id}")

    target_type = str(tool.get("device_type") or "")
    all_devs = storage.list_devices(safe_customer)
    selected = [d for d in all_devs if d.get("id") in set(device_ids)] if device_ids else [d for d in all_devs if d.get("device_type") == target_type]
    mapped = [map_device_for_tool(d, tool_id, safe_customer, include_passwords) for d in selected]
    body = json.dumps(mapped, ensure_ascii=False, indent=2).encode("utf-8")
    return f"{safe_customer}_{tool_id}_devices.json", body


# ---------- Import Single-File Go Tool Result JSON ZIP ----------

_ITEM_CAT_MAP = {
    "system_info": "system",
    "device_info": "system",
    "health_rollup": "system",
    "firmware": "system",
    "bmc": "system",
    "config_baseline": "system",
    "cpu": "cpu",
    "cpu_mem": "cpu",
    "memory": "memory",
    "storage": "storage",
    "pools": "storage",
    "drives": "storage",
    "disks": "storage",
    "power": "power",
    "thermal": "thermal",
    "fans": "thermal",
    "environment": "thermal",
    "network": "network",
    "ports": "network",
    "optical_dom": "network",
    "l2_proto": "network",
    "fc_san": "network",
    "sel_log": "logs",
    "lc_log": "logs",
    "ntp_syslog": "logs",
    "alerts": "logs",
    "vcsa": "virtualization",
    "esxi": "virtualization",
    "vsan": "virtualization",
    "plugins": "virtualization",
}

_STATUS_TO_HEALTH = {
    "ok": "healthy",
    "healthy": "healthy",
    "pass": "healthy",
    "info": "healthy",
    "warning": "warning",
    "warn": "warning",
    "critical": "critical",
    "error": "unknown",
    "failed": "unknown",
}

_STATUS_LABEL = {
    "ok": "通过",
    "healthy": "通过",
    "info": "关注",
    "warning": "告警",
    "warn": "告警",
    "critical": "严重",
    "error": "失败",
    "failed": "失败",
    "skipped": "-",
}


def _safe_file_stem(val: str) -> str:
    s = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', "_", (val or "item").strip())
    return (s[:64].strip(". ") or "item")


def _infer_go_device_type(dev: dict[str, Any]) -> str:
    if "family" in dev or "host" in dev:
        return "storage"
    if "switch_type" in dev or "wwn" in dev or "base_mac" in dev or "os_version" in dev:
        return "switch"
    role = str(dev.get("role") or "").lower()
    if "instance_uuid" in dev or "vm_count" in dev or "api_type" in dev or role in {"vcenter", "esxi", "rvtools"}:
        return "virtualization"
    return "server"


def _map_go_item_cat(item_name: str, fallback_type: str) -> str:
    low = (item_name or "").strip().lower()
    if low in _ITEM_CAT_MAP:
        return _ITEM_CAT_MAP[low]
    for k, v in _ITEM_CAT_MAP.items():
        if k in low:
            return v
    if fallback_type == "virtualization":
        return "virtualization"
    return "general"


def _convert_go_device_result(raw: dict[str, Any], idx: int) -> tuple[dict[str, Any], str]:
    dev = raw.get("device") if isinstance(raw.get("device"), dict) else {}
    dtype = _infer_go_device_type(dev)
    dtype_lbl = DEVICE_TYPE_LABELS.get(dtype, "其他设备")
    ip = str(dev.get("ip") or dev.get("host") or "").strip()
    name = str(dev.get("name") or ip or f"offline-dev-{idx}").strip()
    vendor = str(dev.get("vendor") or dev.get("manufacturer") or dev.get("family") or "通用").strip()
    model = str(dev.get("model") or dev.get("product_name") or "").strip()
    sn = str(dev.get("serial_number") or dev.get("service_tag") or dev.get("instance_uuid") or "").strip()
    dev_id = str(dev.get("id") or ip or f"go_{uuid.uuid4().hex[:8]}").strip()
    overall = str(raw.get("overall") or "ok").strip().lower()
    health = _STATUS_TO_HEALTH.get(overall, "unknown")
    run_status = "failed" if overall in {"failed", "error"} else "success"

    # Gather findings (top-level + item-level, deduplicated)
    seen_sigs: set[str] = set()
    active_findings: list[dict[str, str]] = []
    info_findings: list[dict[str, str]] = []

    def _ingest_finding(f: dict[str, Any], fallback_item: str = "") -> None:
        if not isinstance(f, dict):
            return
        lvl = str(f.get("level") or "warning").strip().lower()
        msg = str(f.get("message") or f.get("detail") or "").strip()
        if not msg:
            return
        comp = str(f.get("component") or "-").strip()
        it_key = str(f.get("item") or fallback_item or "general").strip()
        sig = f"{lvl}|{it_key}|{comp}|{msg}"
        if sig in seen_sigs:
            return
        seen_sigs.add(sig)
        entry = {
            "severity": "critical" if lvl == "critical" else ("info" if lvl == "info" else "warning"),
            "category": _map_go_item_cat(it_key, dtype),
            "component": comp,
            "item": str(f.get("title") or it_key),
            "detail": msg,
            "suggestion": str(f.get("suggestion") or "-").strip() or "-",
        }
        if lvl == "info":
            info_findings.append(entry)
        else:
            active_findings.append(entry)

    for f in (raw.get("findings") or []):
        _ingest_finding(f)

    check_items: list[dict[str, str]] = []
    for it in (raw.get("items") or []):
        if not isinstance(it, dict):
            continue
        it_name = str(it.get("name") or "item").strip()
        it_title = str(it.get("title") or it_name).strip()
        it_status = str(it.get("status") or "ok").strip().lower()
        it_findings = it.get("findings") or []
        for f in it_findings:
            _ingest_finding(f, it_name)
        issue_texts = [str(f.get("message") or "").strip() for f in it_findings if isinstance(f, dict) and str(f.get("level") or "").lower() != "info" and str(f.get("message") or "").strip()]
        sug_texts = [str(f.get("suggestion") or "").strip() for f in it_findings if isinstance(f, dict) and str(f.get("suggestion") or "").strip()]
        content = str(it.get("summary") or it.get("error") or f"{it_title}检查").strip()
        check_items.append({
            "key": _map_go_item_cat(it_name, dtype),
            "title": it_title,
            "content": content,
            "status": _STATUS_TO_HEALTH.get(it_status, "unknown"),
            "status_label": _STATUS_LABEL.get(it_status, "-"),
            "issue_text": "；".join(issue_texts) if issue_texts else (str(it.get("error") or "-") if it_status in {"error", "failed"} else "-"),
            "suggest_text": "；".join(dict.fromkeys(sug_texts)) if sug_texts else "-",
        })

    if any(f["severity"] == "critical" for f in active_findings):
        health = "critical"
    elif any(f["severity"] == "warning" for f in active_findings) and health == "healthy":
        health = "warning"

    hw = {
        "hostname": str(dev.get("hostname") or "").strip(),
        "bios_version": str(dev.get("bios_version") or "").strip(),
        "bmc_version": str(dev.get("bmc_version") or dev.get("firmware") or dev.get("firmware_version") or dev.get("os_version") or dev.get("version") or "").strip(),
        "power_state": str(dev.get("power_state") or "").strip(),
        "power_watts": "-",
        "cpu_summary": "-",
        "memory_summary": "-",
        "raid_summary": "-",
        "disk_summary": "-",
    }

    pools: list[dict[str, str]] = []
    drives: list[dict[str, str]] = []
    snap = raw.get("snapshot")
    if isinstance(snap, dict):
        if isinstance(snap.get("pools"), list):
            for p in snap["pools"][:60]:
                if not isinstance(p, dict):
                    continue
                total_gb = p.get("total_gb") or p.get("total_capacity_gb") or ""
                used_pct = p.get("used_pct") if p.get("used_pct") is not None else p.get("used_percent")
                pools.append({
                    "name": str(p.get("name") or p.get("id") or "-"),
                    "raid": str(p.get("raid_level") or p.get("raid") or p.get("type") or "-"),
                    "total": f"{total_gb} GB" if isinstance(total_gb, (int, float)) else str(total_gb or "-"),
                    "used": str(p.get("used_gb") or "-"),
                    "free": str(p.get("free_gb") or "-"),
                    "used_pct": f"{used_pct:.1f}%" if isinstance(used_pct, (int, float)) else str(used_pct or "-"),
                    "sub_or_drr": str(p.get("drr") or p.get("subscription_pct") or "-"),
                    "status": str(p.get("status") or p.get("health") or "正常"),
                })
        if isinstance(snap.get("drives"), list):
            for dr in snap["drives"][:80]:
                if not isinstance(dr, dict):
                    continue
                cap = dr.get("capacity_gb") or dr.get("capacity") or "-"
                drives.append({
                    "name": str(dr.get("slot") or dr.get("name") or dr.get("id") or "-"),
                    "media_proto": str(dr.get("type") or dr.get("media_type") or dr.get("protocol") or "-"),
                    "capacity": f"{cap} GB" if isinstance(cap, (int, float)) else str(cap),
                    "model_sn": " / ".join(x for x in (str(dr.get("model") or "").strip(), str(dr.get("serial_number") or "").strip()) if x) or "-",
                    "status": str(dr.get("status") or dr.get("health") or "正常"),
                    "predicted": "是" if dr.get("predicted_fail") else "否",
                    "ssd_health": f"{dr['wear_pct']}%" if isinstance(dr.get("wear_pct"), (int, float)) else (f"{dr['life_left_pct']}%" if isinstance(dr.get("life_left_pct"), (int, float)) else "-"),
                })

    recs = list(dict.fromkeys(f["suggestion"] for f in active_findings if f.get("suggestion") and f["suggestion"] != "-"))
    pre_analysis = {
        "device_id": dev_id,
        "device_name": name,
        "ip": ip,
        "bmc_ip": ip,
        "device_type": dtype,
        "device_type_label": dtype_lbl,
        "vendor": vendor,
        "model": model,
        "serial_number": sn,
        "location": str(dev.get("group") or "").strip(),
        "role": str(dev.get("role") or "").strip(),
        "run_status": run_status,
        "run_error": str(raw.get("error") or ""),
        "health_status": health,
        "orig_health_status": health,
        "health_label": HEALTH_LABELS.get(health, "未知"),
        "list_status": "正常" if health == "healthy" else "异常",
        "summary": f"发现 {len(active_findings)} 项异常。" if active_findings else ("采集失败" if run_status == "failed" else "巡检项均正常。"),
        "metrics": {},
        "hardware_info": hw,
        "pools": pools,
        "drives": drives,
        "check_items": check_items,
        "findings": active_findings,
        "info_findings": info_findings,
        "recommendations": recs,
        "raw_file": "",
        "inspected_at": str(raw.get("finished_at") or (raw.get("meta") or {}).get("finished_at") or storage.now_iso()),
        "ai_enhanced": False,
    }

    safe_stem = f"{_safe_file_stem(name)}_{_safe_file_stem(ip or dev_id)}_{idx:02d}"
    log_record = {
        "device_id": dev_id,
        "device_name": name,
        "ip": ip,
        "bmc_ip": ip,
        "device_type": dtype,
        "vendor": vendor,
        "model": model,
        "serial_number": sn,
        "location": str(dev.get("group") or "").strip(),
        "inspected_at": pre_analysis["inspected_at"],
        "status": run_status,
        "source_format": "go_tool_json",
        "raw_txt_file": f"{safe_stem}.txt",
        "raw_json_file": f"{safe_stem}.json",
        "precomputed_analysis": pre_analysis,
        "go_raw": raw,
    }
    return log_record, safe_stem


def import_go_tool_result_zip(
    customer_name: str,
    raw_bytes: bytes,
    filename: str = "results.zip",
    *,
    auto_report: bool = True,
    inspector_name: str = "运维工程师",
    report_title: str = "",
) -> dict[str, Any]:
    """Import a ZIP archive (or single JSON) of Go single-file tool DeviceResult JSONs as an inspection run."""
    safe_customer = storage.ensure_customer_exists(customer_name)
    if not raw_bytes:
        raise ValueError("上传的文件为空")
    if len(raw_bytes) > _MAX_RESULT_ZIP_BYTES:
        raise ValueError("上传文件超过 250 MB 上限")

    parsed_payloads: list[tuple[str, dict[str, Any]]] = []
    batch_meta: dict[str, Any] = {}
    low_name = (filename or "").lower()

    if low_name.endswith(".json"):
        try:
            obj = json.loads(raw_bytes.decode("utf-8-sig"))
        except Exception as exc:
            raise ValueError(f"JSON 解析失败：{exc}") from exc
        if isinstance(obj, dict) and isinstance(obj.get("device"), dict) and isinstance(obj.get("items"), list):
            parsed_payloads.append((filename, obj))
        elif isinstance(obj, list):
            for i, el in enumerate(obj, 1):
                if isinstance(el, dict) and isinstance(el.get("device"), dict) and isinstance(el.get("items"), list):
                    parsed_payloads.append((f"{filename}#{i}", el))
    else:
        try:
            with zipfile.ZipFile(io.BytesIO(raw_bytes), "r") as zf:
                for info in sorted(zf.infolist(), key=lambda x: x.filename):
                    if info.is_dir():
                        continue
                    norm = info.filename.replace("\\", "/")
                    parts = [p for p in norm.split("/") if p]
                    if not parts or "__MACOSX" in parts or "raw" in parts:
                        continue
                    base = parts[-1]
                    if not base.lower().endswith(".json"):
                        continue
                    if info.file_size > _MAX_RESULT_MEMBER_BYTES:
                        continue
                    data_bytes = zf.read(info)
                    try:
                        obj = json.loads(data_bytes.decode("utf-8-sig"))
                    except Exception:
                        continue
                    if not isinstance(obj, dict):
                        continue
                    if base.lower() == "batch.json":
                        batch_meta = obj
                        continue
                    if isinstance(obj.get("device"), dict) and isinstance(obj.get("items"), list) and "overall" in obj:
                        parsed_payloads.append((base, obj))
        except zipfile.BadZipFile as exc:
            raise ValueError("上传的文件不是有效的 .zip 压缩包") from exc

    if not parsed_payloads:
        raise ValueError("压缩包内未识别到单文件巡检工具产出的设备结果 JSON（需包含 device / items / overall 字段）")

    # Determine batch date/time from batch.json if available, else current time
    now = datetime.now()
    date_str = now.strftime("%Y-%m-%d")
    time_str = now.strftime("%H-%M-%S")
    b_date = str(batch_meta.get("date") or batch_meta.get("started_at") or "").strip()
    m_date = re.match(r"^(\d{4}-\d{2}-\d{2})", b_date)
    if m_date:
        date_str = m_date.group(1)

    run_dir = config.customer_log_dir(safe_customer, date_str, time_str)
    if run_dir.exists() and any(run_dir.iterdir()):
        time_str = f"{time_str}_{uuid.uuid4().hex[:4]}"
        run_dir = config.customer_log_dir(safe_customer, date_str, time_str)
    run_dir.mkdir(parents=True, exist_ok=True)

    manifest_devices: list[dict[str, Any]] = []
    succeeded = failed = 0
    for idx, (src_name, raw_obj) in enumerate(parsed_payloads, 1):
        rec, stem = _convert_go_device_result(raw_obj, idx)
        pre = rec["precomputed_analysis"]
        txt_lines = [
            f"=== {rec['device_name']} ({rec['ip']}) ===",
            f"来源文件: {src_name}",
            f"类型/厂商/型号: {pre['device_type_label']} / {rec['vendor']} / {rec['model']}",
            f"序列号: {rec['serial_number']}",
            f"总体状态: {pre['health_label']} ({rec['status']})",
            "",
        ]
        for ci in pre.get("check_items") or []:
            txt_lines.append(f"[{ci['status_label']}] {ci['title']}: {ci['content']}")
            if ci.get("issue_text") and ci["issue_text"] != "-":
                txt_lines.append(f"  异常: {ci['issue_text']}")
        (run_dir / f"{stem}.txt").write_text("\n".join(txt_lines) + "\n", encoding="utf-8")
        storage.write_json_atomic(run_dir / f"{stem}.json", rec)
        if rec["status"] == "success":
            succeeded += 1
        else:
            failed += 1
        manifest_devices.append({
            "device_id": rec["device_id"],
            "device_name": rec["device_name"],
            "ip": rec["ip"],
            "device_type": rec["device_type"],
            "vendor": rec["vendor"],
            "model": rec["model"],
            "serial_number": rec["serial_number"],
            "source_format": "go_tool_json",
            "status": rec["status"],
            "error": pre.get("run_error", ""),
            "raw_json_file": f"{stem}.json",
            "raw_txt_file": f"{stem}.txt",
        })

    manifest = {
        "job_id": f"goimp_{uuid.uuid4().hex[:8]}",
        "source": "go_tool_import",
        "customer_name": safe_customer,
        "date_str": date_str,
        "time_str": time_str,
        "started_at": storage.now_iso(),
        "finished_at": storage.now_iso(),
        "total": len(manifest_devices),
        "succeeded": succeeded,
        "partial": 0,
        "failed": failed,
        "skipped": 0,
        "source_filename": filename,
        "devices": manifest_devices,
    }
    storage.write_json_atomic(run_dir / "manifest.json", manifest)

    report_res = None
    if auto_report:
        from app.services.analyzer import analyze_and_generate_report
        report_res = analyze_and_generate_report(
            customer_name=safe_customer,
            date_str=date_str,
            time_str=time_str,
            use_ai=False,
            inspector_name=inspector_name or storage.load_settings().default_inspector_name,
            report_title=report_title,
            generate_docx=False,
        )

    return {
        "customer_name": safe_customer,
        "date_str": date_str,
        "time_str": time_str,
        "log_dir": f"log/{safe_customer}/{date_str}/{time_str}",
        "parsed_count": len(manifest_devices),
        "devices": manifest_devices,
        "report": report_res,
    }


# ---------- Brand Logo Validation ----------

def detect_image_ext(content: bytes) -> str | None:
    if len(content) < 12:
        return None
    if content.startswith(b"\x89PNG\r\n\x1a\n"):
        return ".png"
    if content.startswith(b"\xff\xd8\xff"):
        return ".jpg"
    if content[:4] == b"RIFF" and content[8:12] == b"WEBP":
        return ".webp"
    return None


def save_brand_logo(content: bytes) -> dict[str, Any]:
    if not content:
        raise ValueError("上传的 LOGO 文件为空")
    if len(content) > _MAX_LOGO_BYTES:
        raise ValueError("LOGO 图片不能超过 2 MB")
    ext = detect_image_ext(content)
    if not ext:
        raise ValueError("仅支持 PNG、JPG 或 WEBP 位图格式（出于安全考虑不支持 SVG）")
    config.ensure_base_dirs()
    config.remove_brand_logo()
    dest = config.SYSTEM_DATA_DIR / f"brand_logo{ext}"
    dest.write_bytes(content)
    return {"ok": True, "filename": dest.name, "size": len(content), "url": "/api/brand/logo"}


def brand_info() -> dict[str, Any]:
    cfg = storage.load_settings()
    logo_path = config.get_brand_logo_path()
    return {
        "app_title": cfg.app_title or "InspectTool",
        "app_subtitle": cfg.app_subtitle or "机房设备巡检平台",
        "org_name": cfg.org_name or "IT 基础设施运维中心",
        "has_logo": logo_path is not None,
        "logo_url": f"/api/brand/logo?v={int(logo_path.stat().st_mtime)}" if logo_path else "",
    }
