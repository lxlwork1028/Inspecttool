"""Dual-engine inspection analyzer, multi-batch merger, and Markdown/Word report orchestrator."""

from __future__ import annotations

import ipaddress
import json
import re
from datetime import datetime
from pathlib import Path
from typing import Any

import httpx

from app.config import (
    customer_log_dir,
    customer_report_archive_dir,
    customer_report_dir,
    safe_resolve,
    sanitize_segment,
)
from app.logging_setup import get_logger
from app.models import DEVICE_TYPE_LABELS, HEALTH_LABELS
from app.services import report_layout
from app.services.storage import (
    list_devices,
    load_settings,
    now_iso,
    read_json,
    update_device_inspection_state,
    write_json_atomic,
)

_LOG = get_logger("analyzer")
_SEVERITY_RANK = {"unknown": 0, "healthy": 1, "info": 1, "warning": 2, "critical": 3}

_CATEGORY_ORDER = ["system", "power", "thermal", "cpu", "memory", "storage", "network", "virtualization", "logs", "connection", "general"]
_CATEGORY_TITLES = {
    "system": "整机与固件",
    "power": "电源与功耗",
    "thermal": "温度与散热",
    "cpu": "处理器",
    "memory": "内存",
    "storage": "存储与硬盘",
    "network": "网络与端口",
    "virtualization": "虚拟化/集群",
    "logs": "事件日志",
    "connection": "采集连通性",
    "general": "综合检查",
}
_CATEGORY_SHORT = {
    "system": "整机",
    "power": "电源",
    "thermal": "散热",
    "cpu": "CPU",
    "memory": "内存",
    "storage": "存储",
    "network": "网络",
    "virtualization": "虚拟化",
    "logs": "日志",
    "connection": "连通",
    "general": "综合",
}

_CRITICAL_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("严重/故障告警关键字", re.compile(r"\b(critical|fatal|emerg|unrecoverable|non-recoverable|failed|fault|faulty|offline|broken|err-disabled)\b", re.I)),
    ("电源/电池故障", re.compile(r"(power\s+supply\s+(fault|fail)|psu\s+(fail|fault|absent)|bbu.*(fault|fail|absent)|redundancy\s+lost)", re.I)),
    ("硬盘/RAID故障", re.compile(r"(drive\s+(fail|fault|predicted\s+fail)|disk\s+(fail|fault|offline)|raid.*(degraded|failed)|smart.*(fail|bad)|predictive\s+failure)", re.I)),
    ("内存/ECC严重错误", re.compile(r"(uncorrectable\s+ecc|memory\s+error|dimm.*fail|machine\s+check\s+exception)", re.I)),
    ("风扇故障", re.compile(r"(fan\s+(fail|fault|stopped|0\s*rpm)|cooling\s+unit.*fail)", re.I)),
    ("中文故障告警", re.compile(r"(严重告警|紧急告警|硬盘故障|电源故障|风扇故障|控制器故障|链路断开|离线)")),
    ("Systemd 服务失败", re.compile(r"\b(\d+)\s+loaded\s+units\s+listed\b.*\bfailed\b", re.I)),
]

_WARNING_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("警告/降级关键字", re.compile(r"\b(warning|major|minor|degraded|asserted|overheat|high\s+temp|abnormal|crc\s+error|alarm)\b", re.I)),
    ("光模块告警", re.compile(r"(rx\s+power\s+(low|high)|tx\s+power\s+(low|high)|transceiver.*alarm)", re.I)),
    ("中文警告关键字", re.compile(r"(警告|告警|异常|降级|温度过高|丢包|误码)")),
    ("磁盘只读或报错", re.compile(r"(read-only\s+file\s+system|i/o\s+error|input/output\s+error)", re.I)),
]

_IGNORE_LINE_PATTERNS = re.compile(
    r"(no\s+alarm|0\s+alarm|no\s+failed|none|ok\b|normal\b|healthy\b|false|deasserted|"
    r"0\s+loaded\s+units|alarm\s+count\s*[:=]\s*0|no\s+error|errors?\s*[:=]\s*0|"
    r"drop(?:ped)?\s*[:=]\s*0|transceiver\s+is\s+normal|absent.*normal|"
    r"state\s*[:=]\s*enabled|health\s*[:=]\s*ok|\"health\"\s*:\s*\"ok\")",
    re.I,
)

_TEMP_RE = re.compile(r"(?:temp(?:erature)?|cpu|inlet|exhaust|ambient)[^\n\r]{0,30}?(\d{2,3}(?:\.\d+)?)\s*(?:degrees\s*c|°c|\bc\b)", re.I)
_DF_PCT_RE = re.compile(r"\s(\d{1,3})%\s+(/\S*)")
_CPU_PCT_RE = re.compile(r"(?:cpu(?:\s+usage|\s+utilization)?|load)[^\n\r]{0,40}?(\d{1,3}(?:\.\d+)?)\s*%", re.I)
_PLACEHOLDER_SNS = {"", "-", "na", "n/a", "none", "null", "unknown", "未知", "待填写", "无", "暂缺", "to be filled by o.e.m.", "default string"}


def _cat_title(cat: str) -> str:
    return _CATEGORY_TITLES.get(cat, _CATEGORY_TITLES["general"])


def _suggestion_for_category(cat: str, severity: str = "warning") -> str:
    mapping = {
        "connection": "检查管理/BMC IP 网络连通性、443/623/22 端口放通及巡检账号权限。",
        "storage": "核查告警硬盘、阵列卡/缓存电池状态与容量水位，必要时提前安排备件替换或扩容。",
        "power": "排查冗余电源输入供电、PDU 接线及 BBU 状态，确认双路冗余正常。",
        "thermal": "检查机房冷通道温度、进出风口风道与风扇转速，清理防尘网积灰。",
        "memory": "关注异常 DIMM 槽位及 ECC 报错计数，规划业务低峰窗口复查或更换。",
        "cpu": "核查 CPU 健康状态与业务负载波动，必要时优化资源分配或跟进厂商排查。",
        "network": "排查光模块收发光功率、异常 Down/err-disabled 端口与线缆接触。",
        "virtualization": "结合虚拟化管理平台复核告警项、主机资源水位、时间同步与快照策略。",
        "logs": "结合带外管理界面核查告警事件详情，确认是否已恢复；请勿随意清除审计日志。",
    }
    if cat in mapping:
        return mapping[cat]
    return "安排现场核查并结合厂商带外界面进一步确认。" if severity == "critical" else "建议在维护窗口内复查确认。"


def _is_historical(ts: str, days: int = 90) -> bool:
    from datetime import datetime, timedelta
    try:
        dt = datetime.strptime(str(ts)[:19], "%Y-%m-%dT%H:%M:%S")
    except ValueError:
        return False
    return dt < datetime.now() - timedelta(days=days)


def _is_ssd_drive(media_type: str, protocol: str, name: str) -> bool:
    """Guard against misreporting HDD PredictedMediaLifeLeftPercent=0 as SSD exhaustion."""
    mt = (media_type or "").upper()
    pr = (protocol or "").upper()
    nm = (name or "").upper()
    if "HDD" in mt:
        return False
    return "SSD" in mt or "SOLID STATE" in mt or "NVME" in pr or "SSD" in nm or "NVME" in nm


def _format_capacity(cap_bytes: Any) -> str:
    if not isinstance(cap_bytes, (int, float)) or cap_bytes <= 0:
        return "-"
    gib = cap_bytes / (1024 ** 3)
    if gib >= 1000:
        return f"{cap_bytes / (1000 ** 4):.2f} TB"
    return f"{gib:.0f} GB"


def _extract_redfish_hw_and_drives(obj: Any, hw: dict[str, Any], drives: list[dict[str, Any]], seen_drives: set[str]) -> None:
    if isinstance(obj, dict):
        # System info
        if obj.get("ProcessorSummary") and isinstance(obj.get("ProcessorSummary"), dict):
            ps = obj["ProcessorSummary"]
            cnt = ps.get("Count")
            mdl = str(ps.get("Model") or "").strip()
            if cnt or mdl:
                hw["cpu_summary"] = f"{cnt}x {mdl}".strip() if (cnt and mdl) else (mdl or f"{cnt} 颗")
        if obj.get("MemorySummary") and isinstance(obj.get("MemorySummary"), dict):
            ms = obj["MemorySummary"]
            mem_gb = ms.get("TotalSystemMemoryGiB")
            if isinstance(mem_gb, (int, float)) and mem_gb > 0:
                hw["memory_summary"] = f"{mem_gb:g} GiB"
        if obj.get("BiosVersion") and not hw.get("bios_version"):
            hw["bios_version"] = str(obj["BiosVersion"]).strip()
        if obj.get("HostName") and not hw.get("hostname"):
            hw["hostname"] = str(obj["HostName"]).strip()
        if obj.get("PowerState") and not hw.get("power_state"):
            hw["power_state"] = str(obj["PowerState"]).strip()
        if obj.get("FirmwareVersion") and "/Managers/" in str(obj.get("@odata.id") or "") and not hw.get("bmc_version"):
            hw["bmc_version"] = str(obj["FirmwareVersion"]).strip()
        if obj.get("Manufacturer") and not hw.get("vendor"):
            hw["vendor"] = str(obj["Manufacturer"]).strip()
        if obj.get("Model") and ("/Systems/" in str(obj.get("@odata.id") or "") or not hw.get("model")):
            if obj.get("@odata.id", "").startswith("/redfish/v1/Systems/"):
                hw["model"] = str(obj["Model"]).strip()
        if obj.get("SKU") and obj.get("@odata.id", "").startswith("/redfish/v1/Systems/") and not hw.get("sku"):
            hw["sku"] = str(obj["SKU"]).strip()
        if obj.get("SerialNumber") and obj.get("@odata.id", "").startswith("/redfish/v1/Systems/") and not hw.get("serial_number"):
            hw["serial_number"] = str(obj["SerialNumber"]).strip()
        watts = obj.get("PowerConsumedWatts")
        if isinstance(watts, (int, float)) and watts > 0:
            hw["power_watts"] = f"{watts:g} W"

        # RAID controllers
        if isinstance(obj.get("StorageControllers"), list):
            for ctrl in obj["StorageControllers"]:
                if isinstance(ctrl, dict) and ctrl.get("Name"):
                    c_name = str(ctrl.get("Model") or ctrl.get("Name")).strip()
                    c_fw = str(ctrl.get("FirmwareVersion") or "").strip()
                    label = f"{c_name} ({c_fw})" if c_fw else c_name
                    if label not in hw.setdefault("_raids", []):
                        hw["_raids"].append(label)

        # Physical drives
        oid = str(obj.get("@odata.id") or "")
        is_drive_obj = (
            ("MediaType" in obj or "CapacityBytes" in obj or "FailurePredicted" in obj)
            and ("/Drives/" in oid or "PredictedMediaLifeLeftPercent" in obj or "Protocol" in obj)
        )
        if is_drive_obj:
            d_key = oid or str(obj.get("SerialNumber") or obj.get("Name") or "")
            if d_key and d_key not in seen_drives:
                seen_drives.add(d_key)
                d_name = str(obj.get("Name") or obj.get("Id") or f"Disk-{len(drives) + 1}").strip()
                media = str(obj.get("MediaType") or "").strip()
                proto = str(obj.get("Protocol") or "").strip()
                model = str(obj.get("Model") or "").strip()
                sn = str(obj.get("SerialNumber") or "").strip()
                st = obj.get("Status") if isinstance(obj.get("Status"), dict) else {}
                health = str(st.get("Health") or st.get("State") or "-").strip()
                if health.lower() == "ok":
                    health_lbl = "正常"
                elif health.lower() == "warning":
                    health_lbl = "告警"
                elif health.lower() == "critical":
                    health_lbl = "严重"
                else:
                    health_lbl = health or "-"
                pred_fail = obj.get("FailurePredicted")
                pred_str = "是" if pred_fail is True else ("否" if pred_fail is False else "-")
                is_ssd = _is_ssd_drive(media, proto, d_name)
                life = obj.get("PredictedMediaLifeLeftPercent")
                if is_ssd and isinstance(life, (int, float)) and 0 <= life <= 100:
                    ssd_health = f"{int(life)}%"
                else:
                    ssd_health = "-"
                drives.append({
                    "name": d_name,
                    "media_proto": "/".join(x for x in (media, proto) if x) or "-",
                    "capacity": _format_capacity(obj.get("CapacityBytes")),
                    "model_sn": " / ".join(x for x in (model, sn) if x) or "-",
                    "status": health_lbl,
                    "predicted": pred_str,
                    "ssd_health": ssd_health,
                    "is_ssd": is_ssd,
                })

        for k, v in obj.items():
            if k in {"Oem", "@odata.context"}:
                continue
            _extract_redfish_hw_and_drives(v, hw, drives, seen_drives)
    elif isinstance(obj, list):
        for item in obj[:128]:
            _extract_redfish_hw_and_drives(item, hw, drives, seen_drives)


def _walk_redfish_health(obj: Any, path: str, findings: list[dict[str, str]], metrics: dict[str, Any]) -> None:
    if isinstance(obj, dict):
        name = str(obj.get("Name") or obj.get("MemberId") or obj.get("Id") or path)
        status = obj.get("Status")
        if isinstance(status, dict):
            health = str(status.get("Health") or "")
            rollup = str(status.get("HealthRollup") or "")
            state = str(status.get("State") or "")
            for val in (health, rollup):
                low = val.lower()
                if low == "critical":
                    findings.append({
                        "severity": "critical",
                        "category": path.split(".")[0] or "system",
                        "component": name,
                        "item": f"{name} 状态",
                        "detail": f"部件健康状态严重异常（运行状态：{state or '未知'}）",
                    })
                elif low == "warning":
                    findings.append({
                        "severity": "warning",
                        "category": path.split(".")[0] or "system",
                        "component": name,
                        "item": f"{name} 状态",
                        "detail": f"部件健康状态存在告警（运行状态：{state or '未知'}）",
                    })
        # Check SSD wear only when drive is truly SSD (never misreport HDD=0%)
        life = obj.get("PredictedMediaLifeLeftPercent")
        if isinstance(life, (int, float)) and _is_ssd_drive(str(obj.get("MediaType") or ""), str(obj.get("Protocol") or ""), name):
            if life <= 5:
                findings.append({
                    "severity": "critical",
                    "category": "storage",
                    "component": name,
                    "item": f"SSD 剩余寿命 {name}",
                    "detail": f"剩余寿命仅 {int(life)}%，建议尽快安排更换",
                })
            elif life <= 15:
                findings.append({
                    "severity": "warning",
                    "category": "storage",
                    "component": name,
                    "item": f"SSD 剩余寿命 {name}",
                    "detail": f"剩余寿命偏低（{int(life)}%），建议关注并预备备件",
                })
        # Temperature reading
        reading_c = obj.get("ReadingCelsius")
        is_margin = "margin" in name.lower()
        if isinstance(reading_c, (int, float)) and not is_margin:
            upper_crit = obj.get("UpperThresholdCritical")
            upper_nc = obj.get("UpperThresholdNonCritical")
            if not (isinstance(upper_crit, (int, float)) and upper_crit > 0):
                upper_crit = None
            if not (isinstance(upper_nc, (int, float)) and upper_nc > 0):
                upper_nc = None
            if upper_crit is not None and reading_c >= upper_crit:
                findings.append({
                    "severity": "critical",
                    "category": "thermal",
                    "component": name,
                    "item": f"温度传感器 {name}",
                    "detail": f"当前 {reading_c}°C，达到或超过严重阈值 {upper_crit}°C",
                })
            elif upper_nc is not None and reading_c >= upper_nc:
                findings.append({
                    "severity": "warning",
                    "category": "thermal",
                    "component": name,
                    "item": f"温度传感器 {name}",
                    "detail": f"当前 {reading_c}°C，达到或超过警告阈值 {upper_nc}°C",
                })
            elif reading_c >= 82:
                findings.append({
                    "severity": "warning",
                    "category": "thermal",
                    "component": name,
                    "item": f"温度传感器 {name}",
                    "detail": f"当前温度偏高：{reading_c}°C",
                })
            prev_max = metrics.get("max_temp_c")
            if prev_max is None or reading_c > prev_max:
                metrics["max_temp_c"] = round(float(reading_c), 1)
                metrics["max_temp_name"] = name
        # Fan RPM check
        reading_rpm = obj.get("Reading")
        units = str(obj.get("ReadingUnits") or "").upper()
        if isinstance(reading_rpm, (int, float)) and units == "RPM" and reading_rpm == 0:
            if isinstance(status, dict) and str(status.get("State", "")).lower() == "enabled":
                findings.append({
                    "severity": "critical",
                    "category": "thermal",
                    "component": name,
                    "item": f"风扇 {name}",
                    "detail": "风扇处于 Enabled 状态但转速为 0 RPM",
                })
        # SEL/Log entries
        if "Severity" in obj and "Message" in obj and "Created" in obj:
            sev = str(obj.get("Severity") or "").lower()
            msg = str(obj.get("Message") or "")[:180]
            ts = str(obj.get("Created") or "")
            if sev == "critical" and _is_historical(ts):
                findings.append({
                    "severity": "warning",
                    "category": "logs",
                    "component": "事件日志",
                    "item": f"事件日志 ({ts[:19]})",
                    "detail": f"{msg}（历史记录）",
                })
            elif sev == "critical":
                findings.append({
                    "severity": "critical",
                    "category": "logs",
                    "component": "事件日志",
                    "item": f"事件日志 ({ts[:19]})",
                    "detail": msg,
                })
            elif sev == "warning":
                findings.append({
                    "severity": "warning",
                    "category": "logs",
                    "component": "事件日志",
                    "item": f"事件日志 ({ts[:19]})",
                    "detail": msg,
                })
        watts = obj.get("PowerConsumedWatts")
        if isinstance(watts, (int, float)) and watts > 0:
            metrics["power_watts"] = round(float(watts), 1)

        for k, v in obj.items():
            if k in {"Oem", "@odata.context"}:
                continue
            _walk_redfish_health(v, f"{path}.{k}" if path else k, findings, metrics)
    elif isinstance(obj, list):
        for idx, item in enumerate(obj[:64]):
            _walk_redfish_health(item, f"{path}[{idx}]", findings, metrics)


def _analyze_text_output(cmd: dict[str, Any], findings: list[dict[str, str]], metrics: dict[str, Any]) -> None:
    text = str(cmd.get("output") or "")
    cat = str(cmd.get("category") or "general")
    cname = str(cmd.get("name") or cmd.get("command") or "")
    if not text.strip():
        return

    if "df " in str(cmd.get("command", "")).lower():
        for m in _DF_PCT_RE.finditer(text):
            pct = int(m.group(1))
            mount = m.group(2)
            prev = metrics.get("max_disk_pct")
            if prev is None or pct > prev:
                metrics["max_disk_pct"] = pct
                metrics["max_disk_mount"] = mount
            if pct >= 95:
                findings.append({"severity": "critical", "category": "storage", "component": mount, "item": f"文件系统 {mount}", "detail": f"使用率高达 {pct}%"})
            elif pct >= 85:
                findings.append({"severity": "warning", "category": "storage", "component": mount, "item": f"文件系统 {mount}", "detail": f"使用率偏高：{pct}%"})

    for m in _TEMP_RE.finditer(text):
        try:
            temp = float(m.group(1))
        except ValueError:
            continue
        if 10 <= temp <= 125:
            prev = metrics.get("max_temp_c")
            if prev is None or temp > prev:
                metrics["max_temp_c"] = temp
                metrics["max_temp_name"] = cname
            if temp >= 85:
                findings.append({"severity": "critical", "category": "thermal", "component": cname, "item": f"{cname} 温度", "detail": f"检测到高温 {temp}°C"})
            elif temp >= 75:
                findings.append({"severity": "warning", "category": "thermal", "component": cname, "item": f"{cname} 温度", "detail": f"检测到温度偏高 {temp}°C"})

    if cat == "cpu":
        for m in _CPU_PCT_RE.finditer(text):
            val = float(m.group(1))
            if 0 <= val <= 100:
                prev = metrics.get("cpu_usage_pct")
                if prev is None or val > prev:
                    metrics["cpu_usage_pct"] = val
                if val >= 90:
                    findings.append({"severity": "critical", "category": "cpu", "component": "CPU", "item": "CPU 利用率", "detail": f"当前利用率 {val}%"})
                elif val >= 75:
                    findings.append({"severity": "warning", "category": "cpu", "component": "CPU", "item": "CPU 利用率", "detail": f"当前利用率偏高：{val}%"})
                break

    seen_lines: set[str] = set()
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or len(line) < 4:
            continue
        if _IGNORE_LINE_PATTERNS.search(line) and not re.search(r"\b(failed|fault|critical|uncorrectable|err-disabled)\b", line, re.I):
            continue
        if re.search(r"(no\s+matching|no\s+entries|empty|total\s*[:=]\s*0|active\s+alarms?\s*[:=]\s*0)", line, re.I):
            continue
        if "0 loaded units listed" in line.lower():
            continue

        matched_crit = next((label for label, pat in _CRITICAL_PATTERNS if pat.search(line)), None)
        if matched_crit:
            sig = f"c:{line[:80]}"
            if sig not in seen_lines and len(seen_lines) < 20:
                seen_lines.add(sig)
                findings.append({"severity": "critical", "category": cat, "component": cname, "item": f"{cname} · {matched_crit}", "detail": line[:180]})
            continue

        matched_warn = next((label for label, pat in _WARNING_PATTERNS if pat.search(line)), None)
        if matched_warn:
            sig = f"w:{line[:80]}"
            if sig not in seen_lines and len(seen_lines) < 20:
                seen_lines.add(sig)
                findings.append({"severity": "warning", "category": cat, "component": cname, "item": f"{cname} · {matched_warn}", "detail": line[:180]})


def _build_check_items(
    run_status: str,
    tool_runs: list[dict[str, Any]],
    findings: list[dict[str, str]],
    info_findings: list[dict[str, str]],
    metrics: dict[str, Any],
    error_text: str,
) -> list[dict[str, str]]:
    """Build per-category check rows for Chapter 5 Table 3 and Chapter 6 status matrix."""
    cats_seen: list[str] = []
    cmd_ok_by_cat: dict[str, int] = {}
    cmd_fail_by_cat: dict[str, int] = {}
    cmd_names_by_cat: dict[str, list[str]] = {}
    for tr in tool_runs:
        for cmd in tr.get("commands") or []:
            cat = str(cmd.get("category") or "general")
            if cat not in _CATEGORY_TITLES:
                cat = "general"
            if cat not in cats_seen:
                cats_seen.append(cat)
            cmd_names_by_cat.setdefault(cat, [])
            cname = str(cmd.get("name") or "")
            if cname and cname not in cmd_names_by_cat[cat]:
                cmd_names_by_cat[cat].append(cname)
            if cmd.get("ok"):
                cmd_ok_by_cat[cat] = cmd_ok_by_cat.get(cat, 0) + 1
            elif not cmd.get("unsupported"):
                cmd_fail_by_cat[cat] = cmd_fail_by_cat.get(cat, 0) + 1

    for f in [*findings, *info_findings]:
        cat = str(f.get("category") or "general")
        if cat not in _CATEGORY_TITLES:
            cat = "general"
        if cat not in cats_seen:
            cats_seen.append(cat)

    cats_sorted = sorted(cats_seen, key=lambda c: _CATEGORY_ORDER.index(c) if c in _CATEGORY_ORDER else 99)
    rows: list[dict[str, str]] = []
    for cat in cats_sorted:
        c_crit = [f for f in findings if (f.get("category") if f.get("category") in _CATEGORY_TITLES else "general") == cat and f["severity"] == "critical"]
        c_warn = [f for f in findings if (f.get("category") if f.get("category") in _CATEGORY_TITLES else "general") == cat and f["severity"] == "warning"]
        c_info = [f for f in info_findings if (f.get("category") if f.get("category") in _CATEGORY_TITLES else "general") == cat]
        if run_status in {"failed", "skipped"} and not c_crit and not c_warn:
            st = "failed"
            lbl = "失败"
            issue = error_text or "采集未成功"
            suggest = _suggestion_for_category("connection", "critical")
        elif c_crit:
            st = "critical"
            lbl = "严重"
            issue = "；".join(f"{x['item']}：{x['detail']}" for x in c_crit[:4])
            suggest = _suggestion_for_category(cat, "critical")
        elif c_warn:
            st = "warning"
            lbl = "告警"
            issue = "；".join(f"{x['item']}：{x['detail']}" for x in c_warn[:4])
            suggest = _suggestion_for_category(cat, "warning")
        elif c_info:
            st = "info"
            lbl = "关注"
            issue = "；".join(f"{x['item']}：{x['detail']}" for x in c_info[:3])
            suggest = "历史或提示项，当前整机健康正常，持续关注即可。"
        elif cmd_ok_by_cat.get(cat, 0) > 0:
            st = "ok"
            lbl = "通过"
            issue = "-"
            suggest = "-"
        else:
            st = "failed" if cmd_fail_by_cat.get(cat, 0) > 0 else "skip"
            lbl = "失败" if st == "failed" else "-"
            issue = "该类别指令未返回有效数据" if st == "failed" else "-"
            suggest = _suggestion_for_category("connection", "warning") if st == "failed" else "-"

        content_parts = cmd_names_by_cat.get(cat, [])[:3]
        if cat == "thermal" and metrics.get("max_temp_c") is not None:
            content_parts.append(f"最高温度 {metrics['max_temp_c']}°C")
        if cat == "power" and metrics.get("power_watts") is not None:
            content_parts.append(f"功耗 {metrics['power_watts']} W")
        if cat == "cpu" and metrics.get("cpu_usage_pct") is not None:
            content_parts.append(f"CPU 利用率 {metrics['cpu_usage_pct']}%")
        if cat == "storage" and metrics.get("max_disk_pct") is not None:
            content_parts.append(f"最大分区使用率 {metrics['max_disk_pct']}%")
        content = "、".join(content_parts) if content_parts else f"{_cat_title(cat)}状态检查"
        rows.append({
            "key": cat,
            "title": _cat_title(cat),
            "short_title": _CATEGORY_SHORT.get(cat, _cat_title(cat)),
            "content": content,
            "status": st,
            "status_label": lbl,
            "issue_text": issue,
            "suggest_text": suggest,
        })
    return rows


def rule_analyze_device(record: dict[str, Any], asset_fallback: dict[str, Any] | None = None) -> dict[str, Any]:
    """Run deterministic local health rules over one device's raw inspection record."""
    if isinstance(record.get("precomputed_analysis"), dict):
        import copy
        pre = copy.deepcopy(record["precomputed_analysis"])
        pre.setdefault("device_id", record.get("device_id", ""))
        pre.setdefault("device_name", record.get("device_name", ""))
        pre.setdefault("ip", record.get("ip") or record.get("bmc_ip", ""))
        pre.setdefault("bmc_ip", record.get("bmc_ip", ""))
        return pre
    has_structured_diag = "parsed_findings" in record and isinstance(record.get("parsed_findings"), list)
    raw_findings: list[dict[str, str]] = list(record.get("parsed_findings") or []) if has_structured_diag else []
    metrics: dict[str, Any] = dict(record.get("parsed_metrics") or {}) if isinstance(record.get("parsed_metrics"), dict) else {}
    run_status = str(record.get("status") or "")
    tool_runs = record.get("tool_runs") or []

    hw: dict[str, Any] = {}
    pools: list[dict[str, Any]] = []
    drives: list[dict[str, Any]] = []
    seen_drives: set[str] = set()

    if asset_fallback:
        for k in ("vendor", "model", "serial_number", "hostname", "bios_version", "bmc_version", "power_state", "cpu_summary", "memory_summary", "disk_summary", "nic_summary"):
            if asset_fallback.get(k):
                hw[k] = asset_fallback[k]

    for tr in tool_runs:
        for cmd in tr.get("commands") or []:
            if not cmd.get("ok") or cmd.get("structured") is None:
                continue
            p_str = str(cmd.get("protocol", ""))
            if p_str.startswith("redfish"):
                _extract_redfish_hw_and_drives(cmd["structured"], hw, drives, seen_drives)
            elif p_str.startswith("api"):
                snap = cmd["structured"]
                if isinstance(snap, dict):
                    for k, v in (snap.get("hardware") or {}).items():
                        if v:
                            hw[k] = v
                    if isinstance(snap.get("pools"), list):
                        pools.extend(snap["pools"])
                    if isinstance(snap.get("drives"), list):
                        drives.extend(snap["drives"])
                    if isinstance(snap.get("findings"), list):
                        raw_findings.extend(snap["findings"])

    if run_status == "skipped":
        if not raw_findings:
            raw_findings.append({
                "severity": "warning",
                "category": "connection",
                "component": "采集",
                "item": "巡检跳过",
                "detail": str(record.get("error") or "未匹配指令集或缺少凭据"),
            })
    elif run_status == "failed":
        if not raw_findings:
            err_msgs = [tr.get("connection_error") for tr in tool_runs if tr.get("connection_error")]
            raw_findings.append({
                "severity": "critical",
                "category": "connection",
                "component": "连接",
                "item": "设备连接或执行失败",
                "detail": "；".join(e for e in err_msgs if e) or str(record.get("error") or "所有巡检指令均执行失败"),
            })
    elif not has_structured_diag:
        for tr in tool_runs:
            for cmd in tr.get("commands") or []:
                if not cmd.get("ok"):
                    continue
                if cmd.get("structured") is not None and str(cmd.get("protocol", "")).startswith("redfish"):
                    _walk_redfish_health(cmd["structured"], str(cmd.get("category") or "system"), raw_findings, metrics)
                elif str(cmd.get("protocol", "")).startswith("api"):
                    # Findings from structured Storage REST API snapshots were already merged above
                    continue
                else:
                    _analyze_text_output(cmd, raw_findings, metrics)

    # Normalize & deduplicate findings; isolate info items from warning/critical counts
    dedup_active: list[dict[str, str]] = []
    dedup_info: list[dict[str, str]] = []
    seen: set[tuple[str, str, str]] = set()
    for f in raw_findings:
        sev = str(f.get("severity") or "warning").lower()
        cat = str(f.get("category") or "general")
        if cat not in _CATEGORY_TITLES:
            cat = "general"
        item = str(f.get("item") or _cat_title(cat))
        detail = str(f.get("detail") or "")
        comp = str(f.get("component") or "-")
        key = (sev, item, detail)
        if key in seen:
            continue
        seen.add(key)
        entry = {
            "severity": sev if sev in {"critical", "warning", "info"} else "warning",
            "category": cat,
            "component": comp,
            "item": item,
            "detail": detail,
            "suggestion": str(f.get("suggestion") or _suggestion_for_category(cat, sev)),
        }
        if entry["severity"] == "info":
            dedup_info.append(entry)
        else:
            dedup_active.append(entry)

    dedup_active.sort(key=lambda x: 0 if x["severity"] == "critical" else 1)
    dedup_active = dedup_active[:30]
    dedup_info = dedup_info[:20]

    if run_status in {"failed", "skipped"}:
        status = "unknown"
    else:
        has_crit = any(f["severity"] == "critical" for f in dedup_active)
        has_warn = any(f["severity"] == "warning" for f in dedup_active)
        status = "critical" if has_crit else ("warning" if has_warn else "healthy")

    crit_cnt = sum(1 for f in dedup_active if f["severity"] == "critical")
    warn_cnt = sum(1 for f in dedup_active if f["severity"] == "warning")
    if status == "healthy":
        summary = "各项硬件指标、传感器及日志检查均正常，未发现告警。"
    elif status == "unknown":
        summary = "未能完成有效数据采集，请核查网络连通性、带外状态及账号权限。"
    else:
        parts = []
        if crit_cnt:
            parts.append(f"{crit_cnt} 项严重问题")
        if warn_cnt:
            parts.append(f"{warn_cnt} 项告警")
        top_items = "、".join(f["item"] for f in dedup_active[:3])
        summary = f"检测到{'、'.join(parts)}（主要涉及：{top_items}）。"

    recs: list[str] = []
    for f in dedup_active:
        sug = f["suggestion"]
        if sug and sug not in recs:
            recs.append(sug)
    if not recs and status == "healthy":
        recs.append("继续保持定期巡检与固件基线管理。")

    # Summarize drives/RAID
    if drives:
        ssd_cnt = sum(1 for d in drives if d["is_ssd"])
        hdd_cnt = len(drives) - ssd_cnt
        hw["disk_summary"] = f"共 {len(drives)} 块（SSD {ssd_cnt}，HDD {hdd_cnt}）"
    if hw.get("_raids"):
        hw["raid_summary"] = "；".join(hw.pop("_raids"))
    else:
        hw.pop("_raids", None)
    if metrics.get("power_watts") and not hw.get("power_watts"):
        hw["power_watts"] = f"{metrics['power_watts']:g} W"

    vendor = str(record.get("vendor") or hw.get("vendor") or "通用")
    model = str(record.get("model") or hw.get("model") or "")
    sn = str(record.get("serial_number") or "")
    if not sn or sn.lower() in _PLACEHOLDER_SNS:
        if "dell" in vendor.lower():
            sn = str(hw.get("sku") or hw.get("serial_number") or "")
        else:
            sn = str(hw.get("serial_number") or hw.get("sku") or "")

    check_items = _build_check_items(run_status, tool_runs, dedup_active, dedup_info, metrics, str(record.get("error") or ""))

    return {
        "device_id": record.get("device_id", ""),
        "device_name": record.get("device_name", ""),
        "ip": record.get("ip") or record.get("bmc_ip", ""),
        "bmc_ip": record.get("bmc_ip", ""),
        "device_type": record.get("device_type", "server"),
        "device_type_label": DEVICE_TYPE_LABELS.get(str(record.get("device_type", "")), "其他设备"),
        "vendor": vendor,
        "model": model,
        "serial_number": sn,
        "location": record.get("location", ""),
        "role": record.get("role", ""),
        "run_status": run_status,
        "run_error": str(record.get("error") or ""),
        "health_status": status,
        "health_label": HEALTH_LABELS.get(status, "未知"),
        "list_status": "正常" if status == "healthy" else "异常",
        "summary": summary,
        "metrics": metrics,
        "hardware_info": hw,
        "pools": pools,
        "drives": drives,
        "check_items": check_items,
        "findings": dedup_active,
        "info_findings": dedup_info,
        "recommendations": recs,
        "raw_file": record.get("raw_txt_file", ""),
        "inspected_at": str(record.get("inspected_at") or ""),
        "ai_enhanced": False,
    }


def _compact_raw_excerpt(record: dict[str, Any], max_chars: int) -> str:
    parts: list[str] = []
    for tr in record.get("tool_runs") or []:
        if tr.get("connection_error"):
            parts.append(f"[{tr['protocol']} 连接错误] {tr['connection_error']}")
        for cmd in tr.get("commands") or []:
            if not cmd.get("ok"):
                parts.append(f"[{cmd['name']} 失败] {cmd.get('error', '')}")
                continue
            out = str(cmd.get("output") or "").strip()
            if not out:
                continue
            snippet = out[:600] + ("..." if len(out) > 600 else "")
            parts.append(f"[{cmd['name']}]\n{snippet}")
    return "\n\n".join(parts)[:max_chars]


def _extract_json_block(text: str) -> dict[str, Any] | None:
    text = (text or "").strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*", "", text)
        text = re.sub(r"\s*```$", "", text)
    try:
        parsed = json.loads(text)
        return parsed if isinstance(parsed, dict) else None
    except ValueError:
        m = re.search(r"\{[\s\S]*\}", text)
        if m:
            try:
                parsed = json.loads(m.group(0))
                return parsed if isinstance(parsed, dict) else None
            except ValueError:
                return None
    return None


def _call_openai_compatible_ai(
    device_analyses: list[dict[str, Any]],
    raw_records: list[dict[str, Any]],
    customer_name: str,
    date_label: str,
    custom_prompt: str = "",
) -> tuple[dict[str, Any] | None, str]:
    settings = load_settings()
    ai = settings.ai
    if not ai.enabled:
        return None, "未启用 AI 大模型分析"
    if not ai.base_url:
        return None, "未配置 AI API Base URL"

    base_url = ai.base_url.rstrip("/")
    endpoint = f"{base_url}/chat/completions"
    headers = {"Content-Type": "application/json"}
    if ai.api_key:
        headers["Authorization"] = f"Bearer {ai.api_key}"

    payload_devices = []
    raw_by_id = {r.get("device_id"): r for r in raw_records}
    for da in device_analyses[:40]:
        raw_rec = raw_by_id.get(da["device_id"], {})
        payload_devices.append({
            "device_id": da["device_id"],
            "name": da["device_name"],
            "ip": da["ip"],
            "type": da["device_type_label"],
            "vendor": da["vendor"],
            "model": da["model"],
            "rule_health": da["health_status"],
            "rule_summary": da["summary"],
            "rule_findings": da["findings"][:10],
            "metrics": da["metrics"],
            "raw_excerpt": _compact_raw_excerpt(raw_rec, min(ai.max_raw_chars_per_device, 4000)),
        })

    user_prompt = (
        f"客户名称：{customer_name}\n"
        f"巡检周期：{date_label}\n"
        f"设备数量：{len(device_analyses)}\n"
    )
    if custom_prompt.strip():
        user_prompt += f"补充要求：{custom_prompt.strip()}\n"
    user_prompt += (
        "\n请以经验丰富的驻场运维工程师口吻整理本次巡检结论，行文客观、简洁、克制。"
        "不要提及 AI、模型、算法、规则引擎或自动化系统，不要使用 Emoji。\n"
        "严格输出一个 JSON 对象，不要附加额外解释。格式如下：\n"
        "{\n"
        '  "executive_summary": "220字以内的中文整体巡检总结，包含健康概况与重点关注设备",\n'
        '  "overall_recommendations": ["整体运维建议1", "建议2", "建议3"],\n'
        '  "devices": [\n'
        "    {\n"
        '      "device_id": "原样返回",\n'
        '      "health_status": "healthy|warning|critical|unknown",\n'
        '      "summary": "该设备一句话精准中文健康结论",\n'
        '      "recommendations": ["针对该设备的具体处置建议"]\n'
        "    }\n"
        "  ]\n"
        "}\n\n"
        "巡检数据：\n"
        + json.dumps(payload_devices, ensure_ascii=False)
    )

    body = {
        "model": ai.model,
        "temperature": ai.temperature,
        "messages": [
            {"role": "system", "content": ai.system_prompt},
            {"role": "user", "content": user_prompt},
        ],
    }

    try:
        with httpx.Client(timeout=ai.timeout) as client:
            resp = client.post(endpoint, headers=headers, json=body)
            if resp.status_code >= 400:
                return None, f"AI API 返回 HTTP {resp.status_code}（已回退本地规则）"
            data = resp.json()
        content = data["choices"][0]["message"]["content"]
        parsed = _extract_json_block(content)
        if not parsed:
            return None, "AI 返回内容无法解析为 JSON（已回退本地规则）"
        return parsed, f"AI 模型：{ai.model}"
    except Exception as exc:
        _LOG.warning("AI analysis call failed: %s", exc)
        return None, f"AI 调用失败：{exc}"


def test_ai_connectivity() -> dict[str, Any]:
    settings = load_settings()
    ai = settings.ai
    if not ai.base_url:
        raise ValueError("请先填写 API Base URL")
    endpoint = f"{ai.base_url.rstrip('/')}/chat/completions"
    headers = {"Content-Type": "application/json"}
    if ai.api_key:
        headers["Authorization"] = f"Bearer {ai.api_key}"
    body = {
        "model": ai.model,
        "temperature": 0,
        "max_tokens": 32,
        "messages": [{"role": "user", "content": "请回复：连接成功"}],
    }
    with httpx.Client(timeout=min(ai.timeout, 30)) as client:
        resp = client.post(endpoint, headers=headers, json=body)
        if resp.status_code >= 400:
            raise RuntimeError(f"HTTP {resp.status_code}: {resp.text[:240]}")
        data = resp.json()
    reply = data["choices"][0]["message"]["content"]
    return {"ok": True, "model": ai.model, "reply": str(reply).strip()[:120]}


def _record_merge_keys(rec: dict[str, Any]) -> list[str]:
    """Deduplication keys for cross-batch merge: valid IP, non-placeholder SN, or device_id."""
    keys: list[str] = []
    addr = str(rec.get("bmc_ip") or rec.get("ip") or "").strip()
    if addr:
        try:
            ipaddress.ip_address(addr)
            keys.append(f"ip:{addr}")
        except ValueError:
            pass
    sn = str(rec.get("serial_number") or "").strip()
    if sn and sn.lower() not in _PLACEHOLDER_SNS and len(sn) >= 4:
        keys.append(f"sn:{sn.upper()}")
    did = str(rec.get("device_id") or "").strip()
    if did:
        keys.append(f"id:{did}")
    return keys


def _merge_batch_records(batch_records: list[tuple[str, list[dict[str, Any]]]]) -> list[dict[str, Any]]:
    """Merge chronological batches; deduplicate only across batches, keeping the latest record."""
    if len(batch_records) == 1:
        return list(batch_records[0][1])
    merged: list[dict[str, Any]] = []
    key_to_idx: dict[str, int] = {}
    for _, records in batch_records:
        # Build keys against previous batches only so distinct records inside one batch never collapse
        batch_updates: list[tuple[int, list[str]]] = []
        for rec in records:
            keys = _record_merge_keys(rec)
            match_idx = next((key_to_idx[k] for k in keys if k in key_to_idx), None)
            if match_idx is not None:
                merged[match_idx] = rec
                batch_updates.append((match_idx, keys))
            else:
                new_idx = len(merged)
                merged.append(rec)
                batch_updates.append((new_idx, keys))
        for idx, keys in batch_updates:
            for k in keys:
                key_to_idx[k] = idx
    return merged


def _build_overview_paragraphs(
    customer_name: str,
    date_display: str,
    stats: dict[str, int],
    type_counts: dict[str, int],
    devices: list[dict[str, Any]],
    merged_count: int,
) -> list[str]:
    type_desc = "、".join(f"{k} {v} 台" for k, v in type_counts.items()) or "机房设备"
    merge_note = f"（由 {merged_count} 个巡检批次合并整理，重复设备取最新结果）" if merged_count > 1 else ""
    p1 = (
        f"本次于 {date_display} 对「{customer_name}」机房的 {stats['total']} 台设备（{type_desc}）"
        f"开展例行健康巡检{merge_note}，重点检查整机健康状态、电源与散热、CPU/内存、存储与硬盘状态及系统事件日志等关键项。"
    )
    parts = [f"正常 {stats['healthy']} 台", f"告警 {stats['warning']} 台", f"严重 {stats['critical']} 台"]
    if stats.get("unknown", 0) > 0:
        parts.append(f"采集失败 {stats['unknown']} 台")
    p2 = f"总体结果：{'，'.join(parts)}。"
    if stats["critical"] > 0:
        names = "、".join(d["device_name"] for d in devices if d["health_status"] == "critical")[:90]
        p2 += f"建议优先跟进严重异常设备：{names}，并提前准备必要备件。"
    elif stats["warning"] > 0:
        names = "、".join(d["device_name"] for d in devices if d["health_status"] == "warning")[:90]
        p2 += f"存在告警提示设备：{names}，建议结合维护窗口安排复查。"
    elif stats.get("unknown", 0) > 0 and stats["healthy"] == 0:
        p2 += "本次设备均未完成有效采集，请核查管理网连通性与账号权限后复检。"
    else:
        p2 += "整体设备运行平稳，未发现硬件故障及重大隐患。"
    return [p1, p2]


def _build_category_stats(devices: list[dict[str, Any]]) -> list[dict[str, Any]]:
    counts: dict[str, dict[str, int]] = {}
    for d in devices:
        for f in d.get("findings") or []:
            cat = str(f.get("category") or "general")
            if cat not in _CATEGORY_TITLES:
                cat = "general"
            bucket = counts.setdefault(cat, {"critical": 0, "warning": 0})
            if f["severity"] == "critical":
                bucket["critical"] += 1
            elif f["severity"] == "warning":
                bucket["warning"] += 1
    out = []
    for cat in _CATEGORY_ORDER:
        if cat in counts:
            c = counts[cat]
            out.append({
                "key": cat,
                "title": _cat_title(cat),
                "critical": c["critical"],
                "warning": c["warning"],
                "total": c["critical"] + c["warning"],
            })
    return out


def analyze_and_generate_report(
    customer_name: str,
    date_str: str = "",
    time_str: str = "",
    use_ai: bool = True,
    inspector_name: str = "运维工程师",
    custom_prompt: str = "",
    report_title: str = "",
    batches: list[tuple[str, str]] | None = None,
    generate_docx: bool = True,
) -> dict[str, Any]:
    """Analyze single or multiple inspection log batches and write JSON/MD (and optional Word) reports."""
    safe_customer = sanitize_segment(customer_name, "客户名称")

    selected_batches: list[tuple[str, str]] = []
    if batches:
        for d, t in batches:
            sd = sanitize_segment(d, "日期")
            st = sanitize_segment(t, "时间")
            if (sd, st) not in selected_batches:
                selected_batches.append((sd, st))
    elif date_str and time_str:
        selected_batches.append((sanitize_segment(date_str, "日期"), sanitize_segment(time_str, "时间")))
    else:
        raise ValueError("请至少选择一个巡检批次")

    # Sort chronologically so latest batch wins during deduplication
    selected_batches.sort(key=lambda x: (x[0], x[1]))

    # Enforce 15-day maximum span when merging multiple batches
    if len(selected_batches) >= 2:
        parsed_dates: list[datetime] = []
        for sd, _st in selected_batches:
            try:
                parsed_dates.append(datetime.strptime(sd[:10], "%Y-%m-%d"))
            except ValueError as exc:
                raise ValueError(f"批次日期格式无效（无法校验 15 天跨度）：{sd}") from exc
        span_days = (max(parsed_dates) - min(parsed_dates)).days
        if span_days > 15:
            raise ValueError(f"多批次合并的巡检日期相差不能超过 15 天（当前相距 {span_days} 天）")

    batch_records: list[tuple[str, list[dict[str, Any]]]] = []
    for sd, st in selected_batches:
        run_dir = customer_log_dir(safe_customer, sd, st)
        if not run_dir.exists():
            raise FileNotFoundError(f"未找到巡检日志目录：log/{safe_customer}/{sd}/{st}")
        recs: list[dict[str, Any]] = []
        for path in sorted(run_dir.glob("*.json")):
            if path.name == "manifest.json":
                continue
            rec = read_json(path, None)
            if isinstance(rec, dict) and (rec.get("device_id") or rec.get("device_name") or rec.get("ip")):
                recs.append(rec)
        if recs:
            batch_records.append((f"{sd}/{st}", recs))

    if not batch_records:
        raise ValueError("所选巡检批次中没有可供分析的设备原始结果文件（*.json）")

    raw_records = _merge_batch_records(batch_records)
    merged_labels = [label for label, _ in batch_records]

    # Map current customer devices for hardware asset fallback
    asset_by_id: dict[str, dict[str, Any]] = {}
    asset_by_addr: dict[str, dict[str, Any]] = {}
    try:
        for dev in list_devices(safe_customer):
            ai_info = dev.get("asset_info") if isinstance(dev.get("asset_info"), dict) else {}
            if dev.get("id"):
                asset_by_id[str(dev["id"])] = ai_info
            addr = str(dev.get("bmc_ip") or dev.get("ip") or "").strip()
            if addr:
                asset_by_addr[addr] = ai_info
    except Exception:
        pass

    device_analyses: list[dict[str, Any]] = []
    for rec in raw_records:
        fb = asset_by_id.get(str(rec.get("device_id") or "")) or asset_by_addr.get(str(rec.get("bmc_ip") or rec.get("ip") or "").strip())
        device_analyses.append(rule_analyze_device(rec, asset_fallback=fb))

    latest_date, latest_time = selected_batches[-1]
    earliest_date = selected_batches[0][0]
    date_display = earliest_date if earliest_date == latest_date else f"{earliest_date} 至 {latest_date}"

    ai_note = "标准汇总"
    executive_summary = ""
    overall_recommendations: list[str] = []
    if use_ai:
        ai_res, ai_note = _call_openai_compatible_ai(
            device_analyses, raw_records, safe_customer, date_display, custom_prompt
        )
        if ai_res:
            executive_summary = str(ai_res.get("executive_summary") or "").strip()
            if isinstance(ai_res.get("overall_recommendations"), list):
                overall_recommendations = [str(x).strip() for x in ai_res["overall_recommendations"] if str(x).strip()]
            ai_dev_map = {
                str(item.get("device_id")): item
                for item in (ai_res.get("devices") or [])
                if isinstance(item, dict) and item.get("device_id")
            }
            for da in device_analyses:
                patch = ai_dev_map.get(da["device_id"])
                if not patch:
                    continue
                new_h = str(patch.get("health_status") or "").lower()
                if new_h in {"healthy", "warning", "critical", "unknown"}:
                    if not (da["health_status"] == "critical" and new_h == "healthy"):
                        da["health_status"] = new_h
                        da["health_label"] = HEALTH_LABELS.get(new_h, "未知")
                        da["list_status"] = "正常" if new_h == "healthy" else "异常"
                if patch.get("summary"):
                    da["summary"] = str(patch["summary"]).strip()
                if isinstance(patch.get("recommendations"), list) and patch["recommendations"]:
                    da["recommendations"] = [str(x).strip() for x in patch["recommendations"] if str(x).strip()]
                da["ai_enhanced"] = True

    order = {"critical": 0, "unknown": 1, "warning": 2, "healthy": 3}
    device_analyses.sort(key=lambda d: (order.get(d["health_status"], 9), d["device_type"], d["device_name"]))

    for da in device_analyses:
        update_device_inspection_state(safe_customer, da["device_id"], f"{latest_date} {latest_time.replace('-', ':')}", da["health_status"])

    stats = {
        "total": len(device_analyses),
        "healthy": sum(1 for d in device_analyses if d["health_status"] == "healthy"),
        "warning": sum(1 for d in device_analyses if d["health_status"] == "warning"),
        "critical": sum(1 for d in device_analyses if d["health_status"] == "critical"),
        "unknown": sum(1 for d in device_analyses if d["health_status"] == "unknown"),
    }
    type_counts: dict[str, int] = {}
    for d in device_analyses:
        lbl = d["device_type_label"]
        type_counts[lbl] = type_counts.get(lbl, 0) + 1

    all_anomalies: list[dict[str, Any]] = []
    all_info_items: list[dict[str, Any]] = []
    for da in device_analyses:
        for f in da.get("findings") or []:
            all_anomalies.append({
                "device_id": da["device_id"],
                "device_name": da["device_name"],
                "ip": da["ip"],
                "device_type_label": da["device_type_label"],
                "severity": f["severity"],
                "orig_severity": f["severity"],
                "severity_label": "严重" if f["severity"] == "critical" else "告警",
                "category": f.get("category", "general"),
                "category_title": _cat_title(f.get("category", "general")),
                "component": f.get("component", "-"),
                "item": f["item"],
                "detail": f["detail"],
                "suggestion": f.get("suggestion", "-"),
                "ignored": False,
                "ignore_type": "",
                "ignore_reason": "",
            })
        for f in da.get("info_findings") or []:
            all_info_items.append({
                "device_id": da["device_id"],
                "device_name": da["device_name"],
                "ip": da["ip"],
                "severity": "info",
                "severity_label": "关注",
                "category_title": _cat_title(f.get("category", "general")),
                "component": f.get("component", "-"),
                "item": f["item"],
                "detail": f["detail"],
                "suggestion": f.get("suggestion", "-"),
            })
    all_anomalies.sort(key=lambda x: 0 if x["severity"] == "critical" else 1)

    stats["critical_issues"] = sum(1 for a in all_anomalies if a["severity"] == "critical")
    stats["warning_issues"] = sum(1 for a in all_anomalies if a["severity"] == "warning")
    cat_stats = _build_category_stats(device_analyses)

    if stats["critical"] > 0:
        overall_status = "存在严重故障（需优先处理）"
    elif stats["warning"] > 0:
        overall_status = "存在告警项（需关注跟进）"
    elif stats["unknown"] > 0 and stats["healthy"] == 0:
        overall_status = "部分设备未能完成检查"
    else:
        overall_status = "整体运行正常"

    overview_paragraphs = _build_overview_paragraphs(safe_customer, date_display, stats, type_counts, device_analyses, len(merged_labels))
    if not executive_summary:
        executive_summary = "".join(overview_paragraphs)
    else:
        overview_paragraphs = [executive_summary]

    if not overall_recommendations:
        uniq: list[str] = []
        for da in device_analyses:
            for r in da.get("recommendations") or []:
                if r not in uniq:
                    uniq.append(r)
        overall_recommendations = uniq[:8] or ["保持常规巡检周期并持续跟踪硬件健康与固件版本。"]

    settings = load_settings()
    generated_at = now_iso()
    title = report_title.strip() or f"{safe_customer} 机房设备巡检报告"

    # Collect matrix categories across devices in standard order
    matrix_cats_set: set[str] = set()
    for da in device_analyses:
        for ci in da.get("check_items") or []:
            matrix_cats_set.add(ci["key"])
    matrix_categories = [
        {"key": k, "title": _CATEGORY_SHORT.get(k, _cat_title(k))}
        for k in _CATEGORY_ORDER
        if k in matrix_cats_set
    ]

    analysis_payload = {
        "title": title,
        "org_name": settings.org_name,
        "customer_name": safe_customer,
        "inspection_date": latest_date,
        "inspection_date_display": date_display,
        "inspection_time": latest_time.replace("-", ":"),
        "time_folder": latest_time,
        "merged_batches": merged_labels,
        "log_dir": f"log/{safe_customer}/{latest_date}/{latest_time}",
        "inspector_name": inspector_name or settings.default_inspector_name,
        "reviewer_name": "",
        "generated_at": generated_at,
        "overall_status": overall_status,
        "executive_summary": executive_summary,
        "overview_paragraphs": overview_paragraphs,
        "overall_recommendations": overall_recommendations,
        "recommendation_items": [{"id": f"r_{i+1}", "text": t, "ignored": False} for i, t in enumerate(overall_recommendations)],
        "stats": stats,
        "type_counts": type_counts,
        "category_stats": cat_stats,
        "matrix_categories": matrix_categories,
        "anomalies": all_anomalies,
        "info_findings": all_info_items,
        "devices": device_analyses,
        "layout": report_layout.default_layout(),
    }

    # Apply customer persistent ignore rules & recompute stats cleanly
    report_layout.apply_ignore_rules_to_report(safe_customer, analysis_payload)
    report_layout.ensure_report_ids_and_recompute(analysis_payload)

    report_dir = customer_report_dir(safe_customer, latest_date)
    report_dir.mkdir(parents=True, exist_ok=True)
    suffix = f"_合并{len(merged_labels)}批" if len(merged_labels) > 1 else ""
    stem = f"{safe_customer}_巡检报告_{latest_date}_{latest_time}{suffix}"

    json_path = report_dir / f"{stem}.json"
    md_path = report_dir / f"{stem}.md"
    docx_path = report_dir / f"{stem}.docx"

    write_json_atomic(json_path, analysis_payload)
    md_path.write_text(report_layout.render_markdown_with_layout(analysis_payload), encoding="utf-8")

    docx_rel = ""
    if generate_docx:
        from app.services.report_generator import generate_word_report
        generate_word_report(analysis_payload, docx_path)
        docx_rel = f"{latest_date}/{docx_path.name}"

    return {
        "customer_name": safe_customer,
        "date_str": latest_date,
        "time_folder": latest_time,
        "merged_batches": merged_labels,
        "title": title,
        "overall_status": analysis_payload["overall_status"],
        "stats": analysis_payload["stats"],
        "executive_summary": analysis_payload["executive_summary"],
        "generated_at": generated_at,
        "archived": False,
        "report_dir": f"data/{safe_customer}/report/{latest_date}",
        "docx_file": docx_rel,
        "md_file": f"{latest_date}/{md_path.name}",
        "json_file": f"{latest_date}/{json_path.name}",
    }


def _esc_md(val: Any) -> str:
    return str(val if val is not None else "-").replace("|", "\\|").replace("\r", "").replace("\n", " ").strip() or "-"


def _esc_md_cell(val: Any) -> str:
    return str(val if val is not None else "-").replace("|", "\\|").replace("\r", "").replace("\n", "<br>").strip() or "-"


def _render_markdown_summary(data: dict[str, Any]) -> str:
    """Render concise Markdown report matching the 7-chapter srv_inspect_tool specification."""
    stats = data["stats"]
    merged = data.get("merged_batches") or []
    lines = [
        f"# {data['title']}",
        "",
        "| 项目 | 内容 |",
        "| --- | --- |",
        f"| 客户名称 | {_esc_md(data['customer_name'])} |",
    ]
    if len(merged) > 1:
        lines.append(f"| 报告类型 | 多批次合并（共 {len(merged)} 批，重复设备以最新结果为准） |")
        lines.append(f"| 合并批次 | {'、'.join(merged)} |")
    else:
        lines.append(f"| 批次编号 | `{data['inspection_date']}/{data.get('time_folder', '')}` |")
    lines.extend([
        f"| 巡检时间 | {data.get('inspection_date_display', data['inspection_date'])} {data.get('inspection_time', '')} |",
        f"| 巡检人员 | {_esc_md(data.get('inspector_name', ''))} |",
        f"| 总体结论 | {_esc_md(data.get('overall_status', ''))} |",
        "",
        "## 1. 巡检概况",
        "",
    ])
    for para in data.get("overview_paragraphs") or [data.get("executive_summary", "")]:
        lines.extend([para, ""])
    lines.extend([
        "| 设备总数 | 正常 | 告警 | 严重 | 采集失败 | 严重问题数 | 告警问题数 |",
        "| --- | --- | --- | --- | --- | --- | --- |",
        f"| {stats['total']} | {stats['healthy']} | {stats['warning']} | {stats['critical']} | "
        f"{stats.get('unknown', 0)} | {stats.get('critical_issues', 0)} | {stats.get('warning_issues', 0)} |",
        "",
        "## 2. 设备清单",
        "",
        "| 序号 | 设备名称 | 管理 IP | 类型 | 型号 | 序列号 | 状态 |",
        "| --- | --- | --- | --- | --- | --- | --- |",
    ])
    for idx, d in enumerate(data["devices"], start=1):
        lines.append(
            f"| {idx} | {_esc_md(d['device_name'])} | {_esc_md(d.get('ip') or d.get('bmc_ip'))} | "
            f"{_esc_md(d['device_type_label'])} | {_esc_md(d.get('model'))} | {_esc_md(d.get('serial_number'))} | "
            f"{'正常' if d['health_status'] == 'healthy' else '异常'} |"
        )

    lines.extend(["", "## 3. 问题汇总与处理建议", ""])
    anomalies = data.get("anomalies") or []
    if not anomalies:
        lines.append("本次巡检未发现严重或告警级别问题。")
    else:
        lines.extend([
            "| 序号 | 级别 | 设备 / IP | 巡检项 | 部件 | 问题描述 | 处理建议 |",
            "| --- | --- | --- | --- | --- | --- | --- |",
        ])
        for idx, a in enumerate(anomalies[:100], start=1):
            lines.append(
                f"| {idx} | {a['severity_label']} | {_esc_md(a['device_name'])}<br>{_esc_md(a['ip'])} | "
                f"{_esc_md(a.get('category_title', a['item']))} | {_esc_md(a.get('component', '-'))} | "
                f"{_esc_md_cell(a['detail'])} | {_esc_md_cell(a.get('suggestion', '-'))} |"
            )

    info_items = data.get("info_findings") or []
    if info_items:
        lines.extend([
            "",
            "**需关注的历史日志 / 提示项（当前整机健康 OK，不计入异常统计）**",
            "",
            "| 序号 | 级别 | 设备 / IP | 巡检项 | 部件 | 事件说明 | 建议 |",
            "| --- | --- | --- | --- | --- | --- | --- |",
        ])
        for idx, f in enumerate(info_items[:60], start=1):
            lines.append(
                f"| {idx} | 关注 | {_esc_md(f['device_name'])}<br>{_esc_md(f['ip'])} | "
                f"{_esc_md(f.get('category_title', '-'))} | {_esc_md(f.get('component', '-'))} | "
                f"{_esc_md_cell(f['detail'])} | {_esc_md_cell(f.get('suggestion', '-'))} |"
            )

    lines.extend(["", "## 4. 问题分类统计", ""])
    cat_stats = data.get("category_stats") or []
    if not cat_stats:
        lines.append("无异常分类统计。")
    else:
        lines.extend([
            "| 巡检项 | 严重 | 告警 | 合计 |",
            "| --- | --- | --- | --- |",
        ])
        for c in cat_stats:
            lines.append(f"| {c['title']} | {c['critical']} | {c['warning']} | {c['total']} |")

    lines.extend(["", "## 5. 设备巡检明细", ""])
    for idx, d in enumerate(data["devices"], start=1):
        hw = d.get("hardware_info") or {}
        list_st = "正常" if d["health_status"] == "healthy" else "异常"
        vendor_model = f"{d.get('vendor', '')} {d.get('model', '')}".strip()
        lines.append(f"### 5.{idx} {_esc_md(d['device_name'])}（{_esc_md(d.get('ip') or d.get('bmc_ip'))}）— {list_st}")
        lines.extend([
            "",
            "**基本与硬件配置**",
            "",
            "| 配置项 | 内容 | 配置项 | 内容 |",
            "| --- | --- | --- | --- |",
            f"| 设备名称 | {_esc_md(d['device_name'])} | 管理 IP | {_esc_md(d.get('ip') or d.get('bmc_ip'))} |",
            f"| 设备类型 | {_esc_md(d['device_type_label'])} | 总体结论 | {_esc_md(d['health_label'])} |",
            f"| 厂商 / 型号 | {_esc_md(vendor_model)} | 序列号 / 服务编号 | {_esc_md(d.get('serial_number'))} |",
            f"| 机房位置 | {_esc_md(d.get('location'))} | 主机名 | {_esc_md(hw.get('hostname'))} |",
            f"| BIOS 版本 | {_esc_md(hw.get('bios_version'))} | BMC 固件 | {_esc_md(hw.get('bmc_version'))} |",
            f"| 电源状态 | {_esc_md(hw.get('power_state'))} | 功耗 | {_esc_md(hw.get('power_watts'))} |",
            f"| CPU 配置 | {_esc_md(hw.get('cpu_summary'))} | 内存容量 | {_esc_md(hw.get('memory_summary'))} |",
            f"| RAID 卡型号 | {_esc_md(hw.get('raid_summary'))} | 磁盘汇总 | {_esc_md(hw.get('disk_summary'))} |",
            "",
        ])
        pools = d.get("pools") or []
        if pools:
            lines.extend([
                "**存储池 / RAID 组明细**",
                "",
                "| 池 / RAID 组名称 | 类型 / RAID 级别 | 物理总容量 | 已用容量 | 剩余容量 | 使用率 | 订阅率 / 缩减比 | 状态 |",
                "| --- | --- | --- | --- | --- | --- | --- | --- |",
            ])
            for pl in pools:
                lines.append(
                    f"| {_esc_md(pl.get('name'))} | {_esc_md(pl.get('raid'))} | {_esc_md(pl.get('total'))} | "
                    f"{_esc_md(pl.get('used'))} | {_esc_md(pl.get('free'))} | {_esc_md(pl.get('used_pct'))} | "
                    f"{_esc_md(pl.get('sub_or_drr'))} | {_esc_md(pl.get('status'))} |"
                )
            lines.append("")

        drives = d.get("drives") or []
        if drives:
            lines.extend([
                "**硬盘列表**",
                "",
                "| 槽位 / 名称 | 类型 | 容量 | 型号 / 序列号 | 状态 | 预故障 | SSD 健康度 |",
                "| --- | --- | --- | --- | --- | --- | --- |",
            ])
            for dr in drives:
                lines.append(
                    f"| {_esc_md(dr['name'])} | {_esc_md(dr['media_proto'])} | {_esc_md(dr['capacity'])} | "
                    f"{_esc_md(dr['model_sn'])} | {dr['status']} | {dr['predicted']} | {dr['ssd_health']} |"
                )
            lines.append("")

        lines.extend([
            "**巡检内容与结果**",
            "",
            "| 巡检项 | 巡检内容 | 结果 | 异常说明与处理建议 |",
            "| --- | --- | --- | --- |",
        ])
        for ci in d.get("check_items") or []:
            detail = _esc_md_cell(ci["issue_text"])
            if ci.get("suggest_text") and ci["suggest_text"] != "-":
                detail = f"{detail}<br>处理建议：{_esc_md_cell(ci['suggest_text'])}"
            lines.append(f"| {ci['title']} | {_esc_md(ci['content'])} | {ci['status_label']} | {detail} |")
        lines.append("")

    matrix_cats = data.get("matrix_categories") or []
    if matrix_cats and data.get("devices"):
        lines.extend(["## 6. 巡检项状态矩阵", ""])
        hdr = "| 管理 IP | " + " | ".join(c["title"] for c in matrix_cats) + " |"
        sep = "| --- | " + " | ".join("---" for _ in matrix_cats) + " |"
        lines.extend([hdr, sep])
        for d in data["devices"]:
            st_map = {ci["key"]: ci["status_label"] for ci in (d.get("check_items") or [])}
            row = "| " + _esc_md(d.get("ip") or d.get("bmc_ip")) + " | " + " | ".join(st_map.get(c["key"], "-") for c in matrix_cats) + " |"
            lines.append(row)
        lines.extend(["", "> 说明：通过=正常，关注=历史已恢复/提示项，告警=存在告警，严重=存在严重问题，失败=采集失败，-=不支持或跳过。", ""])

    failed_devs = [d for d in data["devices"] if d.get("run_status") in {"failed", "skipped"}]
    if failed_devs:
        lines.extend([
            "## 7. 采集失败明细",
            "",
            "| 设备 | 失败原因 |",
            "| --- | --- |",
        ])
        for d in failed_devs:
            reason = d.get("run_error") or d.get("summary") or "未完成数据采集"
            lines.append(f"| {_esc_md(d['device_name'])} ({_esc_md(d.get('ip') or d.get('bmc_ip'))}) | {_esc_md_cell(reason)} |")
        lines.append("")

    lines.extend([
        "---",
        "",
        f"巡检人：________________　复核人：________________　日期：{data['inspection_date']}",
        "",
    ])
    if len(merged) > 1:
        lines.append(f"*注：本报告由批次 {'、'.join(merged)} 合并生成，重复设备以最新巡检结果为准。*")
    else:
        lines.append(f"*注：单台原始数据归档于 `{data.get('log_dir', '')}/` 目录下。*")
    return "\n".join(lines) + "\n"


def _collect_reports_from_root(safe_customer: str, root: Path, prefix: str = "", archived: bool = False) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    if not root.exists():
        return items
    for date_dir in sorted(root.iterdir(), reverse=True):
        if not date_dir.is_dir() or date_dir.name == "archive":
            continue
        for jpath in sorted(date_dir.glob("*.json"), reverse=True):
            meta = read_json(jpath, {}) or {}
            stem = jpath.stem
            rel_dir = f"{prefix}{date_dir.name}"
            docx_path = date_dir / f"{stem}.docx"
            md_path = date_dir / f"{stem}.md"
            items.append({
                "customer_name": safe_customer,
                "date_str": date_dir.name,
                "time_folder": meta.get("time_folder", ""),
                "merged_batches": meta.get("merged_batches", []),
                "source": meta.get("source", ""),
                "title": meta.get("title", stem),
                "overall_status": meta.get("overall_status", ""),
                "stats": meta.get("stats", {}),
                "executive_summary": meta.get("executive_summary", ""),
                "generated_at": meta.get("generated_at", ""),
                "ai_polished": bool(meta.get("ai_polished", False)),
                "ai_model_info": meta.get("ai_model_info", ""),
                "polished_at": meta.get("polished_at", ""),
                "preset_id": (meta.get("layout") or {}).get("preset_id", "standard"),
                "archived": archived,
                "report_dir": f"data/{safe_customer}/report/{rel_dir}",
                "docx_file": f"{rel_dir}/{docx_path.name}",
                "docx_generated": docx_path.exists(),
                "md_file": f"{rel_dir}/{md_path.name}" if md_path.exists() else "",
                "json_file": f"{rel_dir}/{jpath.name}",
            })
    return items


def list_reports(customer_name: str, include_archived: bool = False) -> list[dict[str, Any]]:
    safe_customer = sanitize_segment(customer_name, "客户名称")
    base = customer_report_dir(safe_customer)
    items = _collect_reports_from_root(safe_customer, base, prefix="", archived=False)
    if include_archived:
        items.extend(_collect_reports_from_root(safe_customer, customer_report_archive_dir(safe_customer), prefix="archive/", archived=True))
    return items


def get_report_detail(customer_name: str, rel_path: str) -> dict[str, Any]:
    """Return normalized full report JSON payload + rendered Markdown for Layout Studio."""
    safe_customer = sanitize_segment(customer_name, "客户名称")
    target = resolve_report_file(safe_customer, rel_path)
    json_path = target.parent / f"{target.stem}.json"
    if not json_path.is_file():
        raise FileNotFoundError("未找到对应的报告 JSON 数据文件")
    data = read_json(json_path, None)
    if not isinstance(data, dict):
        raise ValueError("报告数据格式无效")
    report_layout.ensure_report_ids_and_recompute(data)
    md_content = report_layout.render_markdown_with_layout(data)
    rel_dir = target.parent.relative_to(customer_report_dir(safe_customer).resolve()).as_posix()
    docx_path = target.parent / f"{target.stem}.docx"
    md_path = target.parent / f"{target.stem}.md"
    return {
        "customer_name": safe_customer,
        "json_file": f"{rel_dir}/{json_path.name}",
        "md_file": f"{rel_dir}/{md_path.name}" if md_path.exists() else f"{rel_dir}/{target.stem}.md",
        "docx_file": f"{rel_dir}/{docx_path.name}" if docx_path.exists() else f"{rel_dir}/{target.stem}.docx",
        "data": data,
        "markdown": md_content,
    }


def ensure_report_docx(customer_name: str, rel_path: str) -> Path:
    """Render Word (.docx) on demand from report JSON + current MD layout configuration."""
    safe_customer = sanitize_segment(customer_name, "客户名称")
    base = customer_report_dir(safe_customer).resolve()
    parts = [p for p in str(rel_path or "").replace("\\", "/").split("/") if p]
    if not parts:
        raise ValueError("报告路径不能为空")
    target = safe_resolve(base, *parts).resolve()
    json_path = target.parent / f"{target.stem}.json"
    docx_path = target.parent / f"{target.stem}.docx"
    if not json_path.is_file():
        if docx_path.is_file():
            return docx_path
        raise FileNotFoundError("未找到对应的报告 JSON 数据文件")
    data = read_json(json_path, None)
    if not isinstance(data, dict):
        raise ValueError("报告数据格式无效")
    report_layout.ensure_report_ids_and_recompute(data)
    from app.services.report_generator import generate_word_report
    generate_word_report(data, docx_path)
    return docx_path


def save_report_layout_and_content(
    customer_name: str,
    rel_path: str,
    *,
    title: str | None = None,
    inspector_name: str | None = None,
    reviewer_name: str | None = None,
    org_name: str | None = None,
    executive_summary: str | None = None,
    overview_paragraphs: list[str] | None = None,
    layout: dict[str, Any] | None = None,
    anomalies_updates: list[dict[str, Any]] | None = None,
    recommendation_items: list[dict[str, Any]] | None = None,
    actor: str = "admin",
    generate_docx: bool = True,
) -> dict[str, Any]:
    safe_customer = sanitize_segment(customer_name, "客户名称")
    target = resolve_report_file(safe_customer, rel_path)
    parent = target.parent
    stem = target.stem
    json_path = parent / f"{stem}.json"
    if not json_path.is_file():
        raise FileNotFoundError("未找到对应的报告 JSON 数据文件")
    data = read_json(json_path, None)
    if not isinstance(data, dict):
        raise ValueError("报告数据格式无效")

    report_layout.ensure_report_ids_and_recompute(data)

    if title is not None and title.strip():
        data["title"] = title.strip()
    if inspector_name is not None:
        data["inspector_name"] = inspector_name.strip()
    if reviewer_name is not None:
        data["reviewer_name"] = reviewer_name.strip()
    if org_name is not None and org_name.strip():
        data["org_name"] = org_name.strip()
    if overview_paragraphs is not None:
        cleaned_p = [str(p).strip() for p in overview_paragraphs if str(p).strip()]
        if cleaned_p:
            data["overview_paragraphs"] = cleaned_p
            data["executive_summary"] = "".join(cleaned_p)
    elif executive_summary is not None:
        es = executive_summary.strip()
        data["executive_summary"] = es
        data["overview_paragraphs"] = [p.strip() for p in es.splitlines() if p.strip()] or ([es] if es else [])
    if layout is not None:
        data["layout"] = report_layout.normalize_layout(layout)

    if anomalies_updates is not None:
        patch_map = {str(x.get("id")): x for x in anomalies_updates if isinstance(x, dict) and x.get("id")}
        for a in data.get("anomalies") or []:
            patch = patch_map.get(str(a.get("id")))
            if not patch:
                continue
            if "ignored" in patch:
                ig = bool(patch["ignored"])
                a["ignored"] = ig
                if ig:
                    it = str(patch.get("ignore_type") or "ignored")
                    a["ignore_type"] = it if it in {"false_positive", "ignored"} else "ignored"
                    a["ignore_reason"] = str(patch.get("ignore_reason") or "").strip()
                    a["ignored_by"] = actor
                    a["ignored_at"] = now_iso()
                else:
                    a["ignore_type"] = ""
                    a["ignore_reason"] = ""
                    a["ignored_by"] = ""
                    a["ignored_at"] = ""
                    a["rule_id"] = ""

    if recommendation_items is not None:
        data["recommendation_items"] = recommendation_items

    report_layout.ensure_report_ids_and_recompute(data)
    md_text = report_layout.render_markdown_with_layout(data)

    md_path = parent / f"{stem}.md"
    docx_path = parent / f"{stem}.docx"
    write_json_atomic(json_path, data, backup=True)
    md_path.write_text(md_text, encoding="utf-8")

    rel_dir = parent.relative_to(customer_report_dir(safe_customer).resolve()).as_posix()
    docx_rel = ""
    if generate_docx:
        from app.services.report_generator import generate_word_report
        generate_word_report(data, docx_path)
        docx_rel = f"{rel_dir}/{docx_path.name}"
    elif docx_path.exists():
        from app.services.report_generator import generate_word_report
        generate_word_report(data, docx_path)
        docx_rel = f"{rel_dir}/{docx_path.name}"

    return {
        "customer_name": safe_customer,
        "date_str": parent.name,
        "json_file": f"{rel_dir}/{json_path.name}",
        "md_file": f"{rel_dir}/{md_path.name}",
        "docx_file": docx_rel or f"{rel_dir}/{docx_path.name}",
        "data": data,
        "markdown": md_text,
    }


def create_manual_healthy_report(
    customer_name: str,
    *,
    inspector_name: str = "",
    report_title: str = "",
    inspection_date: str = "",
) -> dict[str, Any]:
    """Create an all-healthy persisted report bundle (JSON/MD/DOCX) ready for MD Layout Studio."""
    from app.services.report_generator import _MANUAL_CHECKLIST_BY_TYPE, generate_word_report

    safe_customer = sanitize_segment(customer_name, "客户名称")
    devices = list_devices(safe_customer)
    settings = load_settings()
    now = datetime.now()
    date_str = (inspection_date or "").strip()[:10] or now.strftime("%Y-%m-%d")
    time_folder = now.strftime("%H-%M-%S")
    title = (report_title or "").strip() or f"{safe_customer} 机房设备巡检报告"
    inspector = (inspector_name or "").strip() or settings.default_inspector_name

    type_counts: dict[str, int] = {}
    device_analyses: list[dict[str, Any]] = []
    for idx, d in enumerate(devices, start=1):
        dt = str(d.get("device_type") or "other")
        dt_lbl = DEVICE_TYPE_LABELS.get(dt, "其他设备")
        type_counts[dt_lbl] = type_counts.get(dt_lbl, 0) + 1
        checklist = _MANUAL_CHECKLIST_BY_TYPE.get(dt, _MANUAL_CHECKLIST_BY_TYPE["other"])
        check_items = [
            {
                "key": f"manual_{i}",
                "title": nm,
                "content": desc,
                "status": "healthy",
                "status_label": "通过",
                "issue_text": "-",
                "suggest_text": "-",
            }
            for i, (nm, desc) in enumerate(checklist, start=1)
        ]
        asset = d.get("asset_info") if isinstance(d.get("asset_info"), dict) else {}
        device_analyses.append({
            "device_id": str(d.get("id") or f"m_{idx}"),
            "device_name": str(d.get("name") or f"设备-{idx}"),
            "ip": str(d.get("bmc_ip") or d.get("ip") or ""),
            "bmc_ip": str(d.get("bmc_ip") or ""),
            "device_type": dt,
            "device_type_label": dt_lbl,
            "vendor": str(d.get("vendor") or "通用"),
            "model": str(d.get("model") or asset.get("model") or ""),
            "serial_number": str(d.get("serial_number") or asset.get("serial_number") or ""),
            "location": str(d.get("location") or ""),
            "run_status": "success",
            "run_error": "",
            "health_status": "healthy",
            "orig_health_status": "healthy",
            "health_label": "正常",
            "list_status": "正常",
            "summary": "全部检查项均正常。",
            "hardware_info": {
                "hostname": str(asset.get("hostname") or ""),
                "bios_version": str(asset.get("bios_version") or ""),
                "bmc_version": str(asset.get("bmc_version") or ""),
                "power_state": str(asset.get("power_state") or "On"),
                "power_watts": "-",
                "cpu_summary": str(asset.get("cpu_summary") or "-"),
                "memory_summary": str(asset.get("memory_summary") or "-"),
                "raid_summary": "-",
                "disk_summary": str(asset.get("disk_summary") or "-"),
            },
            "pools": [],
            "drives": [],
            "check_items": check_items,
            "findings": [],
            "info_findings": [],
            "recommendations": [],
        })

    breakdown = "、".join(f"{k} {v} 台" for k, v in type_counts.items())
    total = len(device_analyses)
    summary_text = (
        f"本次于 {date_str} 对「{safe_customer}」机房的 {total} 台设备（{breakdown}）开展了例行健康巡检，全部设备运行状态正常，未发现硬件故障或异常告警。"
        if total
        else f"本次于 {date_str} 对「{safe_customer}」机房设备开展了例行健康巡检，全部设备运行状态正常，未发现硬件故障或异常告警。"
    )
    recs = ["各设备运行状态正常，建议保持常规巡检周期并持续关注硬件健康与固件版本。"]

    payload: dict[str, Any] = {
        "title": title,
        "source": "manual_template",
        "org_name": settings.org_name,
        "customer_name": safe_customer,
        "inspection_date": date_str,
        "inspection_date_display": date_str,
        "inspection_time": time_folder.replace("-", ":"),
        "time_folder": time_folder,
        "merged_batches": [],
        "log_dir": "",
        "inspector_name": inspector,
        "reviewer_name": "",
        "generated_at": now_iso(),
        "overall_status": "整体运行正常",
        "executive_summary": summary_text,
        "overview_paragraphs": [summary_text],
        "overall_recommendations": recs,
        "recommendation_items": [{"id": "r_1", "text": recs[0], "ignored": False}],
        "stats": {},
        "type_counts": type_counts,
        "category_stats": [],
        "matrix_categories": [],
        "anomalies": [],
        "info_findings": [],
        "devices": device_analyses,
        "layout": report_layout.default_layout(),
    }
    report_layout.ensure_report_ids_and_recompute(payload)

    report_dir = customer_report_dir(safe_customer, date_str)
    report_dir.mkdir(parents=True, exist_ok=True)
    stem = f"{safe_customer}_健康巡检模版_{date_str}_{time_folder}"
    json_path = report_dir / f"{stem}.json"
    md_path = report_dir / f"{stem}.md"
    docx_path = report_dir / f"{stem}.docx"

    write_json_atomic(json_path, payload)
    md_text = report_layout.render_markdown_with_layout(payload)
    md_path.write_text(md_text, encoding="utf-8")

    return {
        "customer_name": safe_customer,
        "date_str": date_str,
        "time_folder": time_folder,
        "source": "manual_template",
        "title": title,
        "overall_status": payload["overall_status"],
        "stats": payload["stats"],
        "executive_summary": payload["executive_summary"],
        "generated_at": payload["generated_at"],
        "report_dir": f"data/{safe_customer}/report/{date_str}",
        "docx_file": f"{date_str}/{docx_path.name}",
        "md_file": f"{date_str}/{md_path.name}",
        "json_file": f"{date_str}/{json_path.name}",
    }


def resolve_report_file(customer_name: str, rel_path: str) -> Path:
    base = customer_report_dir(customer_name)
    parts = [p for p in rel_path.replace("\\", "/").split("/") if p]
    target = safe_resolve(base, *parts)
    if not target.is_file():
        raise FileNotFoundError("报告文件不存在")
    return target


def read_report_markdown(customer_name: str, rel_path: str, max_chars: int = 400000) -> str:
    target = resolve_report_file(customer_name, rel_path)
    if target.suffix.lower() != ".md":
        raise ValueError("仅支持预览 .md 格式报告")
    content = target.read_text(encoding="utf-8", errors="replace")
    if len(content) > max_chars:
        return content[:max_chars] + f"\n\n... [内容过长，已截断前 {max_chars} 字符，请导出下载查看完整内容] ..."
    return content


def polish_existing_report(customer_name: str, rel_path: str, custom_prompt: str = "") -> dict[str, Any]:
    """Run AI polishing over an existing report JSON and rewrite .json/.md/.docx atomically."""
    safe_customer = sanitize_segment(customer_name, "客户名称")
    target = resolve_report_file(safe_customer, rel_path)
    parent = target.parent
    stem = target.stem
    json_path = parent / f"{stem}.json"
    if not json_path.is_file():
        raise FileNotFoundError("未找到对应的报告 JSON 数据文件，无法润色")

    settings = load_settings()
    if not settings.ai.enabled:
        raise ValueError("AI 大模型尚未启用，请先在「系统与模版设置」中启用并配置 API Key")
    if not settings.ai.base_url:
        raise ValueError("请先在「系统与模版设置」中填写 AI API Base URL")

    data = read_json(json_path, None)
    if not isinstance(data, dict) or not isinstance(data.get("devices"), list):
        raise ValueError("报告数据格式无效，无法执行 AI 润色")

    device_analyses = data["devices"]
    date_display = str(data.get("inspection_date_display") or data.get("inspection_date") or "")
    ai_res, ai_note = _call_openai_compatible_ai(
        device_analyses,
        [],
        safe_customer,
        date_display,
        custom_prompt or "请在不改变任何客观数据、指标与严重级别的前提下，将总结与建议润色得更加精炼、专业、适合正式交付。",
    )
    if not ai_res:
        raise RuntimeError(ai_note or "AI 润色失败，请检查模型配置与网络连通性")

    if ai_res.get("executive_summary"):
        new_exec = str(ai_res["executive_summary"]).strip()
        if new_exec:
            data["executive_summary"] = new_exec
            data["overview_paragraphs"] = [new_exec]
    if isinstance(ai_res.get("overall_recommendations"), list):
        cleaned_recs = [str(x).strip() for x in ai_res["overall_recommendations"] if str(x).strip()]
        if cleaned_recs:
            data["overall_recommendations"] = cleaned_recs
            data["recommendation_items"] = [{"id": f"r_{i+1}", "text": t, "ignored": False} for i, t in enumerate(cleaned_recs)]

    ai_dev_map = {
        str(item.get("device_id")): item
        for item in (ai_res.get("devices") or [])
        if isinstance(item, dict) and item.get("device_id")
    }
    for da in device_analyses:
        patch = ai_dev_map.get(da.get("device_id", ""))
        if not patch:
            continue
        new_h = str(patch.get("health_status") or "").lower()
        if new_h in {"healthy", "warning", "critical", "unknown"}:
            # Guardrail: never silently downgrade a deterministic critical finding to healthy
            if not (da.get("health_status") == "critical" and new_h == "healthy"):
                da["health_status"] = new_h
                da["health_label"] = HEALTH_LABELS.get(new_h, "未知")
                da["list_status"] = "正常" if new_h == "healthy" else "异常"
        if patch.get("summary"):
            da["summary"] = str(patch["summary"]).strip()
        if isinstance(patch.get("recommendations"), list) and patch["recommendations"]:
            da["recommendations"] = [str(x).strip() for x in patch["recommendations"] if str(x).strip()]
        da["ai_enhanced"] = True

    data["ai_polished"] = True
    data["ai_model_info"] = ai_note
    data["polished_at"] = now_iso()

    report_layout.ensure_report_ids_and_recompute(data)
    md_path = parent / f"{stem}.md"
    docx_path = parent / f"{stem}.docx"
    write_json_atomic(json_path, data, backup=True)
    md_path.write_text(report_layout.render_markdown_with_layout(data), encoding="utf-8")

    if docx_path.exists():
        from app.services.report_generator import generate_word_report
        generate_word_report(data, docx_path)

    rel_dir = parent.relative_to(customer_report_dir(safe_customer).resolve()).as_posix()
    return {
        "customer_name": safe_customer,
        "date_str": parent.name,
        "title": data.get("title", stem),
        "executive_summary": data.get("executive_summary", ""),
        "ai_polished": True,
        "ai_model_info": ai_note,
        "polished_at": data["polished_at"],
        "docx_file": f"{rel_dir}/{docx_path.name}",
        "docx_generated": docx_path.exists(),
        "md_file": f"{rel_dir}/{md_path.name}",
        "json_file": f"{rel_dir}/{json_path.name}",
    }


def delete_report(customer_name: str, rel_path: str) -> dict[str, int]:
    """Delete a report bundle (.json/.md/.docx sharing the same stem) and clean empty date folder."""
    safe_customer = sanitize_segment(customer_name, "客户名称")
    base = customer_report_dir(safe_customer).resolve()
    parts = [p for p in str(rel_path or "").replace("\\", "/").split("/") if p]
    if not parts:
        raise ValueError("报告路径不能为空")
    target = safe_resolve(base, *parts).resolve()
    if target == base:
        raise ValueError("不允许删除报告根目录")
    parent = target.parent
    stem = target.stem
    removed = 0
    for ext in (".docx", ".md", ".json"):
        sib = parent / f"{stem}{ext}"
        if sib.is_file():
            sib.unlink()
            removed += 1
    if removed == 0 and target.is_file():
        target.unlink()
        removed = 1
    if removed == 0:
        raise FileNotFoundError("报告文件不存在")
    if parent != base and parent.exists():
        try:
            if not any(parent.iterdir()):
                parent.rmdir()
        except OSError:
            pass
    return {"deleted_files": removed}
