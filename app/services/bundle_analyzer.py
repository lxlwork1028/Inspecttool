"""Offline diagnostic bundle importer & structured parsers.

Supported real-world formats:
- H3C UniServer HDM `.sds` (plain TAR archive; tried before zipfile!)
- H3C CF22000 / Primera / 3PAR `3par_collect_*.zip` and `*_CF22000_*.xml`
- Dell PowerStore `*_service-data.tgz` (streaming targeted reads; never extracts full archive)
- H3C CAS v7.0 `ini_alarm_*.json` / `asset_*.json` (standalone or combined, auto-paired)
- Generic archives/text: switch diag/tech-support, VMware ESXi/vSAN/VxRail bundles, OceanStor logs
"""

from __future__ import annotations

import csv
import io
import json
import re
import shutil
import tarfile
import uuid
import xml.etree.ElementTree as ET
import zipfile
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from app.config import customer_log_dir, sanitize_segment
from app.services.storage import ensure_customer_exists, list_devices, now_iso, write_json_atomic

ALLOWED_EXTENSIONS = {
    ".sds", ".zip", ".tgz", ".gz", ".tar", ".json", ".xml", ".txt", ".log", ".csv", ".diag", ".dl",
}

_MAX_MEMBER_BYTES = 16 * 1024 * 1024  # 16 MiB per single member read
_MAX_UPLOAD_BYTES = 250 * 1024 * 1024  # 250 MiB upload guard
_MAX_GENERIC_FILES = 30
_H3C_SN_RE = re.compile(r"HDM([A-Z0-9]{10,28})_", re.I)
_CF_IP_RE = re.compile(r"(\d{1,3}(?:\.\d{1,3}){3})_CF22000_", re.I)
_CAS_TS_RE = re.compile(r"(?:ini_alarm|asset)_(\d{12,16})\.json$", re.I)
_KV_RE = re.compile(r"^\s*([^:=\r\n]{2,50}?)\s*[:=]\s*(.*?)\s*$")
_PERCENT_RE = re.compile(r"(\d+(?:\.\d+)?)\s*%")
_CAP_NUM_RE = re.compile(r"([\d.eE+-]+)\s*(TB|GB|MB|KB|TiB|GiB|MiB|KiB)?", re.I)


def _decode_bytes(data: bytes) -> str:
    if not data:
        return ""
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        try:
            return data.decode("gb18030")
        except Exception:
            return data.decode("utf-8", errors="replace")


def _safe_filename(name: str) -> str:
    cleaned = "".join(ch if ch not in '<>:"/\\|?*\x00-\x1f' else "_" for ch in (name or "item").strip())
    return (cleaned[:60].strip(". ") or "item")


def _norm_member_name(name: str) -> str:
    s = name.replace("\\", "/")
    while s.startswith("./"):
        s = s[2:]
    return s.lstrip("/")


def _is_safe_rel_path(name: str) -> bool:
    norm = name.replace("\\", "/")
    if norm.startswith("/") or re.match(r"^[A-Za-z]:", norm):
        return False
    parts = [p for p in norm.split("/") if p]
    return ".." not in parts


def _read_tar_member(tf: tarfile.TarFile, member: tarfile.TarInfo, limit: int = _MAX_MEMBER_BYTES) -> bytes:
    if not member.isfile() or member.size > limit:
        return b""
    fh = tf.extractfile(member)
    if fh is None:
        return b""
    with fh:
        return fh.read(limit)


def _parse_kv_lines(text: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for line in text.splitlines():
        if line.strip().startswith("[") and line.strip().endswith("]"):
            continue
        m = _KV_RE.match(line)
        if m:
            k = m.group(1).strip()
            v = m.group(2).strip()
            if k and k not in out:
                out[k] = v
    return out


def _parse_mb(val: Any) -> float:
    if val is None:
        return 0.0
    m = _CAP_NUM_RE.search(str(val).strip())
    if not m:
        return 0.0
    try:
        num = float(m.group(1))
    except ValueError:
        return 0.0
    unit = (m.group(2) or "MB").upper()
    if unit in {"TB", "TIB"}:
        return num * 1024 * 1024
    if unit in {"GB", "GIB"}:
        return num * 1024
    if unit in {"KB", "KIB"}:
        return num / 1024
    return num


def _parse_pct(val: Any) -> float | None:
    if val is None:
        return None
    m = _PERCENT_RE.search(str(val))
    if not m:
        return None
    try:
        return float(m.group(1))
    except ValueError:
        return None


def _make_record(
    *,
    device_name: str,
    ip: str,
    device_type: str,
    vendor: str,
    model: str,
    serial_number: str,
    source_format: str,
    source_path: str,
    findings: list[dict[str, str]],
    metrics: dict[str, Any],
    sections: list[dict[str, str]],
    status: str = "success",
    error: str = "",
    bmc_ip: str = "",
    location: str = "",
    role: str = "",
    asset_info: dict[str, Any] | None = None,
) -> dict[str, Any]:
    cmd_entries = []
    for idx, sec in enumerate(sections, start=1):
        cmd_entries.append({
            "command_id": f"diag_{idx}",
            "name": sec["name"],
            "category": sec.get("category", "general"),
            "command": sec.get("source", source_format),
            "protocol": "diag_bundle",
            "ok": True,
            "output": sec.get("content", ""),
            "error": "",
            "duration_ms": 0,
            "structured": None,
        })
    return {
        "device_id": f"diag_{uuid.uuid4().hex[:10]}",
        "device_name": device_name or ip or source_format,
        "ip": ip or "-",
        "bmc_ip": bmc_ip,
        "device_type": device_type,
        "vendor": vendor,
        "model": model,
        "serial_number": serial_number,
        "location": location,
        "role": role,
        "inspected_at": now_iso(),
        "status": status,
        "error": error,
        "source_format": source_format,
        "source_file": source_path,
        "commands_ok": len(cmd_entries) if status == "success" else 0,
        "commands_failed": 0,
        "connection_errors": 0,
        "parsed_findings": findings,
        "parsed_metrics": metrics,
        "asset_info": asset_info or {},
        "tool_runs": [
            {
                "tool_id": f"diag_{source_format}",
                "tool_name": f"离线诊断包解析 ({source_format})",
                "protocol": "diag_bundle",
                "connection_error": error if status == "failed" else "",
                "commands": cmd_entries,
                "ok_count": len(cmd_entries),
                "fail_count": 0,
            }
        ],
    }


def _dedup_findings(findings: list[dict[str, str]], limit: int = 60) -> list[dict[str, str]]:
    out: list[dict[str, str]] = []
    seen: set[tuple[str, str, str]] = set()
    for f in findings:
        key = (f.get("severity", "warning"), f.get("item", ""), f.get("detail", ""))
        if key not in seen:
            seen.add(key)
            out.append({
                "severity": key[0],
                "category": f.get("category", "general"),
                "item": key[1],
                "detail": key[2][:220],
            })
    out.sort(key=lambda x: 0 if x["severity"] == "critical" else (1 if x["severity"] == "warning" else 2))
    return out[:limit]


# ---------------------------------------------------------------------------
# 1. H3C HDM .sds Parser (Plain TAR — ALWAYS try tarfile before zipfile!)
# ---------------------------------------------------------------------------

def _parse_h3c_ini_fru(text: str) -> dict[str, str]:
    info: dict[str, str] = {}
    cur_sec = ""
    for raw in text.splitlines():
        line = raw.strip()
        if line.startswith("[") and line.endswith("]"):
            cur_sec = line[1:-1].strip().lower()
            continue
        if "=" not in line:
            continue
        k, v = line.split("=", 1)
        k, v = k.strip(), v.strip()
        if not v:
            continue
        if cur_sec in {"system", "chassis", "mainboard", "baseboard", "product", "fru0", "sys"}:
            if k == "Product Serial Number" and not info.get("sn"):
                info["sn"] = v
            elif k == "Board Serial Number" and not info.get("board_sn"):
                info["board_sn"] = v
            elif k == "Product Product Name" and not info.get("product"):
                info["product"] = v
            elif k == "Board Manufacturer" and not info.get("vendor"):
                info["vendor"] = v
    return info


def parse_h3c_sds(path: Path) -> dict[str, Any]:
    findings: list[dict[str, str]] = []
    metrics: dict[str, Any] = {}
    sections: list[dict[str, str]] = []

    model = ""
    vendor = "H3C"
    sn = ""
    bios_ver = ""
    hdm_ver = ""
    psu_lines: list[str] = []
    raid_summaries: list[str] = []
    smart_checked = 0

    m_fn = _H3C_SN_RE.search(path.name)
    if m_fn:
        sn = m_fn.group(1)

    with tarfile.open(path, "r:") as tf:
        members_by_norm: dict[str, tarfile.TarInfo] = {}
        smart_members: list[tarfile.TarInfo] = []
        raid_members: list[tarfile.TarInfo] = []
        for m in tf.getmembers():
            if not m.isfile():
                continue
            norm = _norm_member_name(m.name)
            if not _is_safe_rel_path(norm) or norm.startswith("dump/") and norm.endswith(".dup"):
                continue
            members_by_norm[norm] = m
            low = norm.lower()
            if low.startswith("static/smartdata/") and "analysis_slot" in low and low.endswith(".txt"):
                smart_members.append(m)
            elif low.startswith("static/") and "raid" in low and low.endswith(".txt"):
                raid_members.append(m)

        # Board / Model
        if "static/board_cfg.ini" in members_by_norm:
            txt = _decode_bytes(_read_tar_member(tf, members_by_norm["static/board_cfg.ini"]))
            kv = _parse_kv_lines(txt)
            model = kv.get("Board Type", "") or model
            sections.append({"name": "主板型号配置", "category": "system", "source": "static/board_cfg.ini", "content": txt.strip()[:2000]})

        # Firmware
        if "static/firmware_version.ini" in members_by_norm:
            txt = _decode_bytes(_read_tar_member(tf, members_by_norm["static/firmware_version.ini"]))
            kv = _parse_kv_lines(txt)
            bios_ver = kv.get("BIOS Version", "")
            hdm_ver = kv.get("HDM Version", "")
            sections.append({"name": "固件版本信息", "category": "system", "source": "static/firmware_version.ini", "content": txt.strip()[:3000]})

        # FRU
        if "static/FruInfo.ini" in members_by_norm:
            txt = _decode_bytes(_read_tar_member(tf, members_by_norm["static/FruInfo.ini"]))
            fru = _parse_h3c_ini_fru(txt)
            if not sn:
                sn = fru.get("sn") or fru.get("board_sn") or ""
            if fru.get("product") and not model:
                model = fru["product"]

        # Hardware info summary (CPUs)
        cpu_models: list[str] = []
        if "static/hardware_info.ini" in members_by_norm:
            txt = _decode_bytes(_read_tar_member(tf, members_by_norm["static/hardware_info.ini"]))
            in_cpu = False
            for line in txt.splitlines():
                ls = line.strip()
                if ls.startswith("["):
                    in_cpu = "processor" in ls.lower()
                elif in_cpu and ls.lower().startswith("model"):
                    m_val = _KV_RE.match(ls)
                    if m_val and m_val.group(2):
                        cpu_models.append(m_val.group(2))
            sections.append({"name": "硬件配置摘要", "category": "hardware", "source": "static/hardware_info.ini", "content": txt.strip()[:3000]})

        # PSU config
        if "static/psu_cfg.ini" in members_by_norm:
            txt = _decode_bytes(_read_tar_member(tf, members_by_norm["static/psu_cfg.ini"]))
            cur_id = ""
            psu_states: list[tuple[str, str]] = []
            for line in txt.splitlines():
                m_kv = _KV_RE.match(line)
                if not m_kv:
                    continue
                k, v = m_kv.group(1).strip(), m_kv.group(2).strip()
                if k == "Current total power(W)":
                    try:
                        metrics["power_watts"] = float(v)
                    except ValueError:
                        pass
                elif k == "Power ID":
                    cur_id = v
                elif k == "Present Status" and cur_id:
                    psu_states.append((cur_id, v))
                    psu_lines.append(f"PSU{cur_id}: {v}")
                    if v.lower() not in {"present", "ok", "normal"}:
                        findings.append({
                            "severity": "critical",
                            "category": "power",
                            "item": f"电源模块 PSU{cur_id}",
                            "detail": f"电源在位/运行状态异常：{v}",
                        })
            sections.append({"name": "电源状态与功耗", "category": "power", "source": "static/psu_cfg.ini", "content": txt.strip()[:2500]})

        # Sensor info (pipe-separated)
        if "static/sensor_info.ini" in members_by_norm:
            txt = _decode_bytes(_read_tar_member(tf, members_by_norm["static/sensor_info.ini"]))
            abnormal_sensors: list[str] = []
            sensor_total = 0
            for raw in txt.splitlines():
                if "|" not in raw:
                    continue
                cols = [c.strip() for c in raw.split("|")]
                if len(cols) < 4 or cols[0].lower().startswith("sensor name"):
                    continue
                sname, reading, unit, st = cols[0], cols[1], cols[2], cols[3]
                sensor_total += 1
                st_low = st.lower()
                is_discrete_hex = unit.lower() == "discrete" and st_low.startswith("0x")
                if not is_discrete_hex and st_low not in {"ok", "na", "ns", "nr", ""}:
                    abnormal_sensors.append(f"{sname}: {reading} {unit} ({st})")
                    sev = "critical" if any(w in st_low for w in ("cr", "crit", "nr", "fail", "fault")) else "warning"
                    findings.append({
                        "severity": sev,
                        "category": "thermal" if "temp" in sname.lower() or "fan" in sname.lower() else "sensor",
                        "item": f"传感器 {sname}",
                        "detail": f"读数 {reading} {unit}，状态 {st}",
                    })
                if "degrees c" in unit.lower() and "dts" not in sname.lower():
                    try:
                        val = float(reading)
                    except ValueError:
                        val = -1
                    if 5 <= val <= 130:
                        prev = metrics.get("max_temp_c")
                        if prev is None or val > prev:
                            metrics["max_temp_c"] = round(val, 1)
                            metrics["max_temp_name"] = sname
            metrics["sensor_count"] = sensor_total
            metrics["sensor_abnormal"] = len(abnormal_sensors)
            sections.append({"name": "传感器读数检查", "category": "sensor", "source": "static/sensor_info.ini", "content": txt.strip()[:4000]})

        # RAID controllers (PMC / LSI)
        for rm in raid_members[:4]:
            txt = _decode_bytes(_read_tar_member(tf, rm))
            raid_summaries.append(Path(rm.name).name)
            cur_ld = ""
            for raw in txt.splitlines():
                m_kv = _KV_RE.match(raw)
                if not m_kv:
                    continue
                k, v = m_kv.group(1).strip(), m_kv.group(2).strip()
                kl = k.lower()
                if kl == "logical device number":
                    cur_ld = v
                elif kl in {"logical device status", "virtual drive status", "state"} and v:
                    if any(bad in v.lower() for bad in ("degrad", "fail", "offline", "critical", "fault")):
                        findings.append({
                            "severity": "critical",
                            "category": "storage",
                            "item": f"RAID 逻辑盘 {cur_ld or Path(rm.name).stem}",
                            "detail": f"状态异常：{v}",
                        })
                elif kl in {"flash card", "controller supercap status", "bbu status", "cachevault status"} and v:
                    if any(bad in v.lower() for bad in ("fail", "fault", "absent", "degrad", "low")):
                        findings.append({
                            "severity": "warning",
                            "category": "storage",
                            "item": f"RAID 缓存电池/保护模块 ({k})",
                            "detail": f"状态：{v}",
                        })
                elif kl == "temperature" and v:
                    m_t = re.search(r"(\d+(?:\.\d+)?)", v)
                    if m_t:
                        tval = float(m_t.group(1))
                        if tval >= 85:
                            findings.append({"severity": "critical", "category": "storage", "item": f"RAID 控制器温度 ({Path(rm.name).name})", "detail": f"当前 {tval}°C，温度过高"})
                        elif tval >= 72:
                            findings.append({"severity": "warning", "category": "storage", "item": f"RAID 控制器温度 ({Path(rm.name).name})", "detail": f"当前 {tval}°C，温度偏高"})
            sections.append({"name": f"RAID 控制器 ({Path(rm.name).name})", "category": "storage", "source": rm.name, "content": txt.strip()[:3500]})

        # SMART disk diagnostics
        smart_issues = 0
        for sm in smart_members[:48]:
            txt = _decode_bytes(_read_tar_member(tf, sm, limit=256 * 1024))
            smart_checked += 1
            m_temp = re.search(r"Current Drive Temperature:\s*(\d+)", txt, re.I)
            m_trip = re.search(r"Drive Trip Temperature:\s*(\d+)", txt, re.I)
            m_def = re.search(r"Elements in grown defect list:\s*(\d+)", txt, re.I)
            m_dsn = re.search(r"Serial Number:\s*(\S+)", txt, re.I)
            disk_id = m_dsn.group(1) if m_dsn else Path(sm.name).stem
            if m_temp and m_trip:
                cur_t, trip_t = int(m_temp.group(1)), int(m_trip.group(1))
                if cur_t >= trip_t:
                    smart_issues += 1
                    findings.append({"severity": "critical", "category": "storage", "item": f"硬盘 {disk_id} 温度", "detail": f"当前 {cur_t}°C，达到阈值 {trip_t}°C"})
                elif cur_t >= trip_t - 5:
                    smart_issues += 1
                    findings.append({"severity": "warning", "category": "storage", "item": f"硬盘 {disk_id} 温度", "detail": f"当前 {cur_t}°C，接近阈值 {trip_t}°C"})
            if m_def:
                defects = int(m_def.group(1))
                if defects >= 50:
                    smart_issues += 1
                    findings.append({"severity": "critical", "category": "storage", "item": f"硬盘 {disk_id} 坏块", "detail": f"增长缺陷列表 (Grown Defect List) 达 {defects}"})
                elif defects > 0:
                    smart_issues += 1
                    findings.append({"severity": "warning", "category": "storage", "item": f"硬盘 {disk_id} 坏块", "detail": f"增长缺陷列表 (Grown Defect List) 为 {defects}"})
        if smart_checked:
            metrics["smart_drives_checked"] = smart_checked
            metrics["smart_issues"] = smart_issues

        # SEL CSV (user/test.csv)
        if "user/test.csv" in members_by_norm:
            txt = _decode_bytes(_read_tar_member(tf, members_by_norm["user/test.csv"]))
            reader = csv.DictReader(io.StringIO(txt))
            grouped: dict[tuple[str, str, str], dict[str, Any]] = {}
            cutoff = datetime.now() - timedelta(days=90)
            sel_crit_raw = 0
            sel_warn_raw = 0
            for row in reader:
                sev_raw = str(row.get("Severity Level") or "").strip()
                sev_low = sev_raw.lower()
                if sev_low in {"", "info", "informational", "ok", "normal"}:
                    continue
                is_crit = any(w in sev_low for w in ("crit", "fatal", "non-rec", "emergency", "serious"))
                if is_crit:
                    sel_crit_raw += 1
                else:
                    sel_warn_raw += 1
                sname = str(row.get("SensorName") or row.get("SensorTypeStr") or "SEL").strip()
                desc = str(row.get("DescInfo") or "").strip()
                ts_str = str(row.get("Record Time Stamp") or row.get("Event Occurred Time") or "").strip()
                if not desc:
                    continue
                key = ("critical" if is_crit else "warning", sname, desc[:120])
                ent = grouped.get(key)
                if not ent:
                    grouped[key] = {"count": 1, "latest": ts_str, "suggestion": str(row.get("Suggestion") or "").strip()}
                else:
                    ent["count"] += 1
                    if ts_str > ent["latest"]:
                        ent["latest"] = ts_str
            # Convert grouped events to findings (downgrade >90d historical criticals to warning with date)
            for (base_sev, sname, desc), info in sorted(grouped.items(), key=lambda x: x[1]["latest"], reverse=True)[:25]:
                eff_sev = base_sev
                age_note = ""
                latest_ts = info["latest"]
                try:
                    dt = datetime.strptime(latest_ts[:19], "%Y-%m-%d %H:%M:%S")
                    if dt < cutoff and eff_sev == "critical":
                        eff_sev = "warning"
                        age_note = "（历史记录）"
                except Exception:
                    pass
                detail = f"{desc}（共 {info['count']} 次，最近：{latest_ts or '未知'}）{age_note}"
                findings.append({"severity": eff_sev, "category": "logs", "item": f"SEL {sname}", "detail": detail})
            metrics["sel_critical_events"] = sel_crit_raw
            metrics["sel_warning_events"] = sel_warn_raw
            sections.append({
                "name": "SEL 事件日志统计",
                "category": "logs",
                "source": "user/test.csv",
                "content": f"累计严重事件 {sel_crit_raw} 条，告警事件 {sel_warn_raw} 条（已按事件去重汇总）。",
            })

    dev_name = f"{model or 'H3C-Server'}-{sn[-6:] if sn else path.stem}"
    summary_parts = [f"H3C HDM 诊断包：{model or '未知型号'}"]
    if hdm_ver:
        summary_parts.append(f"HDM {hdm_ver.split()[0]}")
    if bios_ver:
        summary_parts.append(f"BIOS {bios_ver.split()[0]}")
    if psu_lines:
        summary_parts.append(" / ".join(psu_lines[:4]))
    if raid_summaries:
        summary_parts.append(f"RAID 配置 {len(raid_summaries)} 份")
    if smart_checked:
        summary_parts.append(f"硬盘 SMART {smart_checked} 块")
    sections.insert(0, {"name": "诊断包摘要", "category": "system", "source": path.name, "content": "；".join(summary_parts)})

    return _make_record(
        device_name=dev_name,
        ip="-",
        device_type="server",
        vendor=vendor,
        model=model or "H3C UniServer",
        serial_number=sn,
        source_format="h3c_sds",
        source_path=str(path),
        findings=_dedup_findings(findings),
        metrics=metrics,
        sections=sections,
        asset_info={
            "vendor": vendor,
            "model": model,
            "serial_number": sn,
            "bios_version": bios_ver,
            "bmc_version": hdm_ver,
            "cpu_summary": f"{len(cpu_models)}x {cpu_models[0]}" if cpu_models else "",
            "source_protocol": "h3c_sds",
            "collected_at": now_iso(),
        },
    )


# ---------------------------------------------------------------------------
# 2. H3C CF22000 (Primera / 3PAR OEM) ZIP / XML Parser
# ---------------------------------------------------------------------------

def _parse_cf22000_xml_bytes(raw_bytes: bytes, source_label: str, path_str: str) -> dict[str, Any]:
    text = _decode_bytes(raw_bytes)
    root = ET.fromstring(text)
    findings: list[dict[str, str]] = []
    metrics: dict[str, Any] = {}
    sections: list[dict[str, str]] = []

    ip_match = _CF_IP_RE.search(source_label)
    ip = ip_match.group(1) if ip_match else "-"
    sys_name = ""
    model = "H3C CF22000"
    sn = ""
    sw_ver = ""
    checkhealth_ok = 0
    checkhealth_warn = 0

    for res in root.findall(".//result"):
        cmd = (res.findtext("command") or "").strip()
        echo = (res.findtext("echo") or "").strip()
        if not cmd:
            continue
        low_cmd = cmd.lower()

        if low_cmd == "showsys" or low_cmd.startswith("showsys "):
            sections.append({"name": "系统概要与容量 (showsys)", "category": "system", "source": cmd, "content": echo[:2500]})
            for line in echo.splitlines():
                ls = line.strip()
                if ls.startswith("0x"):
                    # Typical row: 0x29B7D Primera22030 HPE_3PAR A630 CNX24301ZQ 2 0 Green 102502400 63642624 38859776 0
                    m_sys = re.match(r"0x[0-9A-Fa-f]+\s+(\S+)\s+(.+?)\s+([A-Z0-9]{8,16})\s+(\d+)\s+(\d+)\s+(\S+)\s+(\d+)\s+(\d+)\s+(\d+)\s+(\d+)", ls)
                    if m_sys:
                        sys_name = m_sys.group(1)
                        model = m_sys.group(2).strip()
                        sn = m_sys.group(3)
                        led = m_sys.group(6)
                        total_mib, alloc_mib, free_mib, fail_mib = int(m_sys.group(7)), int(m_sys.group(8)), int(m_sys.group(9)), int(m_sys.group(10))
                        metrics["total_tb"] = round(total_mib / (1024 * 1024), 2)
                        metrics["free_tb"] = round(free_mib / (1024 * 1024), 2)
                        if total_mib > 0:
                            used_pct = round(alloc_mib / total_mib * 100, 1)
                            metrics["max_disk_pct"] = used_pct
                            if used_pct >= 92:
                                findings.append({"severity": "critical", "category": "storage", "item": "存储池容量", "detail": f"总容量已分配 {used_pct}%（剩余 {metrics['free_tb']} TiB）"})
                            elif used_pct >= 82:
                                findings.append({"severity": "warning", "category": "storage", "item": "存储池容量", "detail": f"总容量已分配 {used_pct}%（剩余 {metrics['free_tb']} TiB）"})
                        if fail_mib > 0:
                            findings.append({"severity": "critical", "category": "storage", "item": "存储故障容量", "detail": f"FailedCap = {fail_mib} MiB"})
                        if led.lower() not in {"green", "blue", "ok", "normal"}:
                            findings.append({"severity": "warning", "category": "hardware", "item": "集群指示灯状态", "detail": f"ClusterLED = {led}"})

        elif low_cmd.startswith("showversion"):
            m_ver = re.search(r"Release version\s+([\d.]+)", echo, re.I)
            if m_ver:
                sw_ver = m_ver.group(1)
            sections.append({"name": "软件版本 (showversion)", "category": "system", "source": cmd, "content": echo[:1500]})

        elif low_cmd == "showalert" or low_cmd.startswith("showalert "):
            sections.append({"name": "活动告警 (showalert)", "category": "logs", "source": cmd, "content": echo[:2500]})
            cleaned = re.sub(r"^\s*showalert\s*", "", echo, flags=re.I)
            cleaned = re.sub(r"\S+\s+cli%\s*$", "", cleaned, flags=re.I).strip()
            if cleaned and "no alerts" not in cleaned.lower():
                findings.append({"severity": "critical", "category": "logs", "item": "存储活动告警 (showalert)", "detail": cleaned[:200]})

        elif low_cmd.startswith("checkhealth"):
            echo_low = echo.lower()
            if "components are healthy" in echo_low or "system is healthy" in echo_low:
                checkhealth_ok += 1
            elif "component" in echo_low and "qty" in echo_low:
                checkhealth_warn += 1
                # Extract summary lines between "Component" and "----"
                summary_lines = []
                in_tbl = False
                for line in echo.splitlines():
                    ls = line.strip()
                    if ls.startswith("Component") and "Qty" in ls:
                        in_tbl = True
                        continue
                    if in_tbl:
                        if ls.startswith("---"):
                            break
                        if ls:
                            summary_lines.append(ls)
                detail = "；".join(summary_lines[:4]) if summary_lines else echo[:180]
                is_crit = any(w in detail.lower() for w in ("fail", "fault", "offline", "degrad", "missing", "down", "power", "battery", "node"))
                findings.append({
                    "severity": "critical" if is_crit else "warning",
                    "category": "storage",
                    "item": f"健康检查异常 ({cmd})",
                    "detail": detail[:220],
                })
                sections.append({"name": f"健康检查异常：{cmd}", "category": "storage", "source": cmd, "content": echo[:3000]})

        elif low_cmd == "showpd -c":
            sections.append({"name": "物理硬盘状态 (showpd -c)", "category": "storage", "source": cmd, "content": echo[:3500]})
            pd_total = 0
            pd_abnormal = 0
            for line in echo.splitlines():
                ls = line.strip()
                m_pd = re.match(r"^(\d+)\s+(\d+:\d+:\d+)\s+(SSD|FC|NL|SAS)\s+(\S+)", ls)
                if m_pd:
                    pd_total += 1
                    st = m_pd.group(4)
                    if st.lower() != "normal":
                        pd_abnormal += 1
                        findings.append({
                            "severity": "critical",
                            "category": "storage",
                            "item": f"物理硬盘 {m_pd.group(2)} (ID {m_pd.group(1)})",
                            "detail": f"类型 {m_pd.group(3)}，状态 {st}",
                        })
            metrics["pd_total"] = pd_total
            metrics["pd_abnormal"] = pd_abnormal

        elif low_cmd.startswith("showcage -power"):
            sections.append({"name": f"硬盘框电源 ({cmd})", "category": "power", "source": cmd, "content": echo[:2500]})
            for line in echo.splitlines():
                ls = line.strip()
                m_ps = re.match(r"^(\d+)\s+(\d+)\s+\S+\s+\S+\s+(\S+)\s+(\S+)\s+(\S+)\s+(\S+)\s*$", ls)
                if m_ps:
                    cage, ps, fail_ind, in_fail, out_fail, state = m_ps.groups()
                    if state.lower() not in {"ok", "normal"} or fail_ind.lower() not in {"off", "no"} or in_fail.lower() not in {"no", "ok"} or out_fail.lower() not in {"no", "ok"}:
                        findings.append({"severity": "critical", "category": "power", "item": f"硬盘框 {cage} 电源 PS{ps}", "detail": f"FailInd={fail_ind}, InputFail={in_fail}, OutputFail={out_fail}, State={state}"})

        elif low_cmd.startswith("shownodeenv"):
            sections.append({"name": f"节点环境 ({cmd})", "category": "thermal", "source": cmd, "content": echo[:2500]})
            for line in echo.splitlines():
                ls = line.strip()
                if not ls or ls.startswith(("-", "Node ", "--", "shownodeenv", "Primera")):
                    continue
                if "within tolerance" in ls.lower() or re.search(r"\b(ok|normal|green)\s*$", ls, re.I):
                    continue
                if re.search(r"(out of tolerance|exceed|critical|warning|failed|fault|degraded)", ls, re.I):
                    findings.append({"severity": "warning", "category": "thermal", "item": f"环境异常 ({cmd})", "detail": ls[:180]})

    metrics["checkhealth_ok"] = checkhealth_ok
    metrics["checkhealth_warn"] = checkhealth_warn
    return _make_record(
        device_name=sys_name or f"CF22000-{sn or ip}",
        ip=ip,
        device_type="storage",
        vendor="H3C",
        model=model,
        serial_number=sn,
        source_format="h3c_cf22000",
        source_path=path_str,
        findings=_dedup_findings(findings),
        metrics=metrics,
        sections=sections,
        asset_info={
            "vendor": "H3C",
            "model": model,
            "serial_number": sn,
            "os_or_firmware": sw_ver,
            "disk_count": metrics.get("pd_total"),
            "source_protocol": "cf22000_bundle",
            "collected_at": now_iso(),
        },
    )


def parse_cf22000_zip(path: Path) -> dict[str, Any]:
    if path.suffix.lower() == ".xml":
        return _parse_cf22000_xml_bytes(path.read_bytes(), path.name, str(path))
    with zipfile.ZipFile(path, "r") as zf:
        xml_candidates = [
            n for n in zf.namelist()
            if _is_safe_rel_path(n) and n.lower().endswith(".xml") and "cmdsresult/storage/" in n.replace("\\", "/").lower()
        ]
        if not xml_candidates:
            xml_candidates = [n for n in zf.namelist() if _is_safe_rel_path(n) and "cf22000" in n.lower() and n.lower().endswith(".xml")]
        if not xml_candidates:
            raise ValueError("压缩包内未找到 CF22000/3PAR 命令输出 XML 文件")
        chosen = xml_candidates[0]
        raw = zf.read(chosen)
        return _parse_cf22000_xml_bytes(raw, Path(chosen).name, str(path))


# ---------------------------------------------------------------------------
# 3. Dell PowerStore service-data.tgz Parser (Streaming targeted reads)
# ---------------------------------------------------------------------------

def parse_powerstore_tgz(path: Path) -> dict[str, Any]:
    wanted_suffixes = {
        "command_output/svc_diag_list_--info.txt",
        "command_output/svc_diag_list_--basic.txt",
        "command_output/svc_diag_list_--show_drives.txt",
        "command_output/svc_diag_list_--battery.txt",
        "command_output/svc_coredump_check.json",
        "command_output/cyc_get_free_space.sh.txt",
        "command_output/cyc_ipmitool_sensor_list.txt",
        "config_capture_management_data/alert.json",
        "config_capture_management_data/alert_health_view.json",
        "config_capture_management_data/hardware.json",
        "config_capture_management_data/system_health_check_table.json",
    }
    captured: dict[str, bytes] = {}
    with tarfile.open(path, "r:gz") as tf:
        for m in tf:
            if not m.isfile() or m.size > _MAX_MEMBER_BYTES:
                continue
            parts = _norm_member_name(m.name).split("/", 1)
            if len(parts) < 2:
                continue
            rel = parts[1]  # e.g., node_a/command_output/...
            node_parts = rel.split("/", 1)
            if len(node_parts) == 2 and node_parts[0] in {"node_a", "node_b"} and node_parts[1] in wanted_suffixes:
                # Prefer node_a when present; store both for per-node checks
                key = f"{node_parts[0]}/{node_parts[1]}"
                if key not in captured:
                    data = _read_tar_member(tf, m)
                    if data:
                        captured[key] = data

    def _pick(suffix: str) -> tuple[str, str]:
        for node in ("node_a", "node_b"):
            k = f"{node}/{suffix}"
            if k in captured:
                return node, _decode_bytes(captured[k])
        return "", ""

    findings: list[dict[str, str]] = []
    metrics: dict[str, Any] = {}
    sections: list[dict[str, str]] = []

    name = ""
    model = "PowerStore"
    sn = ""
    sw_ver = ""
    mgmt_ip = "-"

    _, info_txt = _pick("command_output/svc_diag_list_--info.txt")
    if info_txt:
        kv = _parse_kv_lines(info_txt)
        name = kv.get("Appliance Friendly Name", "") or name
        sn = kv.get("Service Tag", "") or sn
        model = kv.get("Model Number", "") or model
        sw_ver = kv.get("Software Revision", "") or sw_ver
        mgmt_ip = kv.get("Management IP Address", "") or mgmt_ip
        sections.append({"name": "设备基本信息 (svc_diag --info)", "category": "system", "source": "svc_diag_list_--info.txt", "content": info_txt[:2500]})

    _, basic_txt = _pick("command_output/svc_diag_list_--basic.txt")
    if basic_txt:
        sections.append({"name": "集群拓扑信息 (svc_diag --basic)", "category": "system", "source": "svc_diag_list_--basic.txt", "content": basic_txt[:2500]})
        if not name:
            m_cn = re.search(r"^name:\s*(\S+)", basic_txt, re.M)
            if m_cn:
                name = m_cn.group(1)

    _, drives_txt = _pick("command_output/svc_diag_list_--show_drives.txt")
    if drives_txt:
        sections.append({"name": "物理硬盘状态 (--show_drives)", "category": "storage", "source": "svc_diag_list_--show_drives.txt", "content": drives_txt[:3000]})

    _, bat_txt = _pick("command_output/svc_diag_list_--battery.txt")
    if bat_txt:
        sections.append({"name": "电池模块状态 (--battery)", "category": "power", "source": "svc_diag_list_--battery.txt", "content": bat_txt[:2000]})
        cur_node = "Node"
        for line in bat_txt.splitlines():
            ls = line.strip()
            m_hdr = re.match(r"^(Node\s+[A-Z])\s+BATTERY\s+SUMMARY", ls, re.I)
            if m_hdr:
                cur_node = m_hdr.group(1)
                continue
            m_kv = _KV_RE.match(ls)
            if m_kv:
                k, v = m_kv.group(1).strip().upper(), m_kv.group(2).strip().lower()
                if any(w in k for w in ("FAULT", "EXCEEDED", "END OF CELL LIFE")) and v in {"true", "yes", "1"}:
                    findings.append({"severity": "critical", "category": "power", "item": f"{cur_node} BBU/电池告警", "detail": f"{m_kv.group(1).strip()} = {m_kv.group(2).strip()}"})

    _, core_txt = _pick("command_output/svc_coredump_check.json")
    if core_txt:
        try:
            core_obj = json.loads(core_txt)
            cores = core_obj.get("cores", {})
            total_cores = 0
            for node_k, node_v in cores.items():
                if isinstance(node_v, dict):
                    for bucket, arr in node_v.items():
                        if isinstance(arr, list) and arr:
                            total_cores += len(arr)
                            findings.append({"severity": "warning", "category": "logs", "item": f"节点 {node_k} CoreDump ({bucket})", "detail": f"检测到 {len(arr)} 个核心转储文件"})
            metrics["coredump_count"] = total_cores
        except ValueError:
            pass

    _, alert_txt = _pick("config_capture_management_data/alert.json")
    if alert_txt:
        try:
            arr = (json.loads(alert_txt) or {}).get("data") or []
            active_cnt = 0
            cleared_cnt = 0
            for a in arr:
                if not isinstance(a, dict):
                    continue
                cleared = a.get("cleared_timestamp")
                st = str(a.get("state") or "").upper()
                if cleared or st == "CLEARED":
                    cleared_cnt += 1
                    continue
                active_cnt += 1
                sev_raw = str(a.get("severity") or "").upper()
                sev = "critical" if sev_raw in {"CRITICAL", "HIGH"} else "warning"
                code = str(a.get("event_code") or a.get("name") or "")
                desc = str(a.get("description_l10n") or a.get("name") or "").strip()
                ts = str(a.get("generated_timestamp") or "")[:19]
                findings.append({"severity": sev, "category": "logs", "item": f"活动告警 {code}", "detail": f"{desc}（{ts}）"})
            metrics["active_alerts"] = active_cnt
            metrics["cleared_alerts"] = cleared_cnt
            sections.append({"name": "管理告警统计 (alert.json)", "category": "logs", "source": "alert.json", "content": f"活动告警 {active_cnt} 条，已清除历史告警 {cleared_cnt} 条。"})
        except ValueError:
            pass

    _, hw_txt = _pick("config_capture_management_data/hardware.json")
    if hw_txt:
        try:
            arr = (json.loads(hw_txt) or {}).get("data") or []
            unhealthy_hw = 0
            for h in arr:
                if not isinstance(h, dict):
                    continue
                life = str(h.get("lifecycle_state") or "").strip()
                stale = str(h.get("stale_state") or "").strip()
                hname = str(h.get("name") or h.get("id") or "硬件部件")
                if life and life.lower() not in {"healthy", "empty", "unknown"}:
                    unhealthy_hw += 1
                    sev = "critical" if any(x in life.lower() for x in ("fail", "fault", "offline", "degrad", "error")) else "warning"
                    findings.append({"severity": sev, "category": "hardware", "item": f"硬件部件 {hname}", "detail": f"状态 {life}（PN: {h.get('part_number') or '-'}，SN: {h.get('serial_number') or '-'}）"})
                elif stale and stale.lower() not in {"not_stale", "unknown"}:
                    unhealthy_hw += 1
                    findings.append({"severity": "warning", "category": "hardware", "item": f"硬件部件 {hname}", "detail": f"数据状态 {stale}"})
            metrics["hw_total"] = len(arr)
            metrics["hw_unhealthy"] = unhealthy_hw
            sections.append({"name": "硬件清单健康检查 (hardware.json)", "category": "hardware", "source": "hardware.json", "content": f"共检查硬件组件 {len(arr)} 项，异常 {unhealthy_hw} 项。"})
        except ValueError:
            pass

    _, hc_txt = _pick("config_capture_management_data/system_health_check_table.json")
    if hc_txt:
        try:
            arr = (json.loads(hc_txt) or {}).get("data") or []
            hc_fail = 0
            for item in arr:
                if not isinstance(item, dict):
                    continue
                fail_desc = str(item.get("failure_description") or "").strip()
                if fail_desc and fail_desc.lower() != "none":
                    hc_fail += 1
                    impact = str(item.get("system_impact") or "").strip()
                    repair = str(item.get("repair_details") or "").strip()
                    detail = fail_desc
                    if impact and impact.lower() != "none":
                        detail += f"；影响：{impact}"
                    if repair and repair.lower() != "none":
                        detail += f"；建议：{repair}"
                    findings.append({"severity": "warning", "category": "storage", "item": f"健康检查 {item.get('name', '')}", "detail": detail[:220]})
            metrics["health_check_total"] = len(arr)
            metrics["health_check_failed"] = hc_fail
            sections.append({"name": "系统健康检查表", "category": "storage", "source": "system_health_check_table.json", "content": f"共 {len(arr)} 项检查，未通过 {hc_fail} 项。"})
        except ValueError:
            pass

    for node in ("node_a", "node_b"):
        k_fs = f"{node}/command_output/cyc_get_free_space.sh.txt"
        if k_fs in captured:
            fs_txt = _decode_bytes(captured[k_fs])
            for m in re.finditer(r"\s(\d{1,3})%\s+(/\S*)", fs_txt):
                pct = int(m.group(1))
                mnt = m.group(2)
                if pct >= 95:
                    findings.append({"severity": "critical", "category": "storage", "item": f"{node} 分区 {mnt}", "detail": f"使用率 {pct}%"})
                elif pct >= 85:
                    findings.append({"severity": "warning", "category": "storage", "item": f"{node} 分区 {mnt}", "detail": f"使用率 {pct}%"})

    if not sections:
        raise ValueError("压缩包中未检测到 Dell PowerStore service-data 关键文件")

    return _make_record(
        device_name=name or f"PowerStore-{sn or path.stem}",
        ip=mgmt_ip,
        device_type="storage",
        vendor="Dell",
        model=model,
        serial_number=sn,
        source_format="dell_powerstore",
        source_path=str(path),
        findings=_dedup_findings(findings),
        metrics=metrics,
        sections=sections,
        asset_info={
            "vendor": "Dell",
            "model": model,
            "serial_number": sn,
            "os_or_firmware": sw_ver,
            "source_protocol": "powerstore_bundle",
            "collected_at": now_iso(),
        },
    )


# ---------------------------------------------------------------------------
# 4. H3C CAS v7.0 JSON Parser (supports ini_alarm + asset paired or single)
# ---------------------------------------------------------------------------

def is_h3c_cas_json_obj(obj: Any) -> bool:
    if not isinstance(obj, dict):
        return False
    cas_keys = {"alarmList", "hostResource", "storageResource", "resourceInfo", "vmList", "serverHardwareInfo"}
    return bool(cas_keys.intersection(obj.keys()))


def parse_h3c_cas_objects(objs: list[dict[str, Any]], source_paths: list[str]) -> dict[str, Any]:
    merged: dict[str, Any] = {}
    for o in objs:
        for k in ("alarmList", "hostResource", "storageResource", "resourceInfo", "vmList", "serverHardwareInfo"):
            if k in o and o[k]:
                merged[k] = o[k]

    findings: list[dict[str, str]] = []
    metrics: dict[str, Any] = {}
    sections: list[dict[str, str]] = []

    res_info = (merged.get("resourceInfo") or [{}])[0] if isinstance(merged.get("resourceInfo"), list) and merged.get("resourceInfo") else {}
    ip = str(res_info.get("managerAddress") or "-")
    product = str(res_info.get("product") or "H3C CAS")
    version = str(res_info.get("version") or "")
    sn = str(res_info.get("resourceSN") or "")
    host_cnt = len(merged.get("hostResource") or [])
    vm_cnt = len(merged.get("vmList") or [])
    if res_info:
        patches = ", ".join(res_info.get("patchVersion") or [])
        sections.append({
            "name": "CAS 平台概要",
            "category": "system",
            "source": "resourceInfo",
            "content": (
                f"产品：{product} {version}" + (f"（补丁：{patches}）" if patches else "") + "\n"
                f"管理地址：{ip}  |  资源 SN：{sn or '-'}\n"
                f"授权：{res_info.get('licenseValidityPeriod', '-')}\n"
                f"物理 CPU / 内存：{res_info.get('hostCPUs', '-')} 核 / {res_info.get('hostMems', '-')}\n"
                f"虚拟 CPU / 内存：{res_info.get('vmCPUs', '-')} 核 / {res_info.get('vmMems', '-')}\n"
                f"存储总量 / 可用：{res_info.get('storageCapacityTotal', '-')} / {res_info.get('storageCapacityAvailable', '-')}"
            ),
        })
        metrics["host_count"] = host_cnt
        metrics["vm_count"] = vm_cnt

    # Alarm list (pass == "0" -> failed)
    alarm_list = merged.get("alarmList") or []
    alarm_fail = 0
    for a in alarm_list:
        if not isinstance(a, dict):
            continue
        passed = str(a.get("pass") or "").strip()
        if passed == "1":
            continue
        alarm_fail += 1
        lvl_str = str(a.get("level") if a.get("level") is not None else "3").strip()
        sev = "critical" if lvl_str == "1" else "warning"
        item_name = str(a.get("itemName") or a.get("itemCode") or "检查项")
        cat = str(a.get("itemCategory") or "virtualization")
        content = " ".join(str(a.get("alarmContent") or "").splitlines()).strip()
        detail = content or str(a.get("description") or "未通过")
        findings.append({
            "severity": sev,
            "category": "memory" if "mem" in str(a.get("itemCode", "")).lower() else ("storage" if "存储" in cat else "virtualization"),
            "item": f"CAS 检查未通过：{item_name}",
            "detail": detail[:220],
        })
    if alarm_list:
        metrics["cas_checks_total"] = len(alarm_list)
        metrics["cas_checks_failed"] = alarm_fail
        sections.append({
            "name": "CAS 健康巡检项统计",
            "category": "virtualization",
            "source": "alarmList",
            "content": f"共检查 {len(alarm_list)} 项，通过 {len(alarm_list) - alarm_fail} 项，未通过 {alarm_fail} 项。",
        })

    # Host resource checks
    hosts = merged.get("hostResource") or []
    host_lines: list[str] = []
    for h in hosts:
        if not isinstance(h, dict):
            continue
        hname = str(h.get("hostName") or "CVK")
        hstat = str(h.get("hostStat") or "")
        cpu_p = _parse_pct(h.get("cpuUsage"))
        mem_p = _parse_pct(h.get("memoryUsage"))
        host_lines.append(f"{hname} | 状态: {hstat} | CPU: {h.get('cpuUsage', '-')} | 内存: {h.get('memoryUsage', '-')}")
        if hstat and hstat != "正常":
            findings.append({"severity": "critical", "category": "virtualization", "item": f"主机 {hname}", "detail": f"状态异常：{hstat}"})
        if mem_p is not None:
            if mem_p >= 95:
                findings.append({"severity": "critical", "category": "memory", "item": f"主机 {hname} 内存", "detail": f"内存使用率达 {mem_p:.2f}%"})
            elif mem_p >= 85:
                findings.append({"severity": "warning", "category": "memory", "item": f"主机 {hname} 内存", "detail": f"内存使用率偏高：{mem_p:.2f}%"})
        if cpu_p is not None:
            if cpu_p >= 95:
                findings.append({"severity": "critical", "category": "cpu", "item": f"主机 {hname} CPU", "detail": f"CPU 使用率达 {cpu_p:.2f}%"})
            elif cpu_p >= 85:
                findings.append({"severity": "warning", "category": "cpu", "item": f"主机 {hname} CPU", "detail": f"CPU 使用率偏高：{cpu_p:.2f}%"})
    if host_lines:
        sections.append({"name": f"CVK 主机状态 ({len(host_lines)} 台)", "category": "virtualization", "source": "hostResource", "content": "\n".join(host_lines[:40])})

    # Storage pools (deduplicate shared pools by name+type; skip raw iSCSI/FC LUNs where available==0 & allocated==total)
    seen_pools: set[tuple[str, str]] = set()
    pool_lines: list[str] = []
    for sp in merged.get("storageResource") or []:
        if not isinstance(sp, dict):
            continue
        sp_name = str(sp.get("storageName") or "")
        sp_type = str(sp.get("storageType") or "")
        sp_stat = str(sp.get("storageStat") or "")
        if sp_stat and sp_stat not in {"活动", "正常", "active", "normal"}:
            findings.append({"severity": "critical", "category": "storage", "item": f"存储池 {sp_name} ({sp.get('hostName', '')})", "detail": f"状态异常：{sp_stat}"})
        if "共享" in sp_type or "分布式" in sp_type:
            pkey = (sp_name, sp_type)
            if pkey in seen_pools:
                continue
            seen_pools.add(pkey)
        total_mb = _parse_mb(sp.get("storageCapacityTotal"))
        avail_mb = _parse_mb(sp.get("storageCapacityAvailable"))
        alloc_mb = _parse_mb(sp.get("storageCapacityAllocated"))
        # Raw iSCSI/FC block pools report available=0 and allocated==total; skip capacity % alarm for those
        is_raw_block = ("iscsi" in sp_type.lower() or "fc" in sp_type.lower()) and avail_mb == 0 and abs(alloc_mb - total_mb) < 10
        if not is_raw_block and total_mb > 0:
            used_pct = round((total_mb - avail_mb) / total_mb * 100, 1)
            pool_lines.append(f"{sp_name} ({sp_type}) | 状态: {sp_stat} | 已用 {used_pct}%")
            if used_pct >= 95:
                findings.append({"severity": "critical", "category": "storage", "item": f"存储池 {sp_name}", "detail": f"实际使用率 {used_pct}%"})
            elif used_pct >= 85:
                findings.append({"severity": "warning", "category": "storage", "item": f"存储池 {sp_name}", "detail": f"实际使用率偏高：{used_pct}%"})
    if pool_lines:
        sections.append({"name": "存储池容量摘要", "category": "storage", "source": "storageResource", "content": "\n".join(pool_lines[:40])})

    # VM summary (explicitly drop giant netRwTrend / iopsTrend arrays!)
    vms = merged.get("vmList") or []
    if vms:
        running = sum(1 for v in vms if isinstance(v, dict) and str(v.get("vmStat")) == "运行")
        stopped = len(vms) - running
        bad_tools = [
            str(v.get("vmName") or "") for v in vms
            if isinstance(v, dict) and str(v.get("vmStat")) == "运行" and str(v.get("CASToolStat") or "") not in {"运行", ""}
        ]
        hi_mem_vms = []
        for v in vms:
            if not isinstance(v, dict):
                continue
            mp = _parse_pct(v.get("memoryUsage"))
            if mp is not None and mp >= 95:
                hi_mem_vms.append(f"{v.get('vmName')} ({mp:.1f}%)")
        vm_summary = f"虚拟机总数 {len(vms)}（运行 {running} / 其他 {stopped}）"
        if bad_tools:
            vm_summary += f"；CASTools 异常/未运行 {len(bad_tools)} 台"
        if hi_mem_vms:
            vm_summary += f"；高内存占用(>=95%)虚拟机：{'、'.join(hi_mem_vms[:6])}"
        sections.append({"name": "虚拟机运行摘要", "category": "virtualization", "source": "vmList", "content": vm_summary})

    # Hardware summary from serverHardwareInfo
    hw = merged.get("serverHardwareInfo") if isinstance(merged.get("serverHardwareInfo"), dict) else {}
    basic_list = hw.get("basicInfo") or []
    nic_list = hw.get("networkCardInfo") or []
    if basic_list:
        hw_lines = [
            f"{b.get('hostName')} | {b.get('productName')} | SN: {b.get('serialNumber')} | BIOS: {b.get('biosVersion')}"
            for b in basic_list if isinstance(b, dict)
        ]
        sections.append({"name": f"节点硬件明细 ({len(hw_lines)} 台)", "category": "hardware", "source": "serverHardwareInfo.basicInfo", "content": "\n".join(hw_lines[:40])})
    if nic_list:
        inactive = sum(1 for n in nic_list if isinstance(n, dict) and str(n.get("stat") or "").lower() != "active")
        metrics["nic_total"] = len(nic_list)
        metrics["nic_inactive"] = inactive

    return _make_record(
        device_name=f"{product}-{ip}" if ip != "-" else f"H3C-CAS-{Path(source_paths[0]).stem}",
        ip=ip,
        device_type="virtualization",
        vendor="H3C",
        model=f"{product} {version}".strip(),
        serial_number=sn,
        source_format="h3c_cas",
        source_path=" ; ".join(source_paths),
        findings=_dedup_findings(findings),
        metrics=metrics,
        sections=sections,
        asset_info={
            "vendor": "H3C",
            "model": f"{product} {version}".strip(),
            "serial_number": sn,
            "os_or_firmware": version,
            "cpu_summary": f"{res_info.get('hostCPUs', '')} 核" if res_info.get("hostCPUs") else "",
            "memory_summary": str(res_info.get("hostMems") or ""),
            "disk_summary": str(res_info.get("storageCapacityTotal") or ""),
            "source_protocol": "h3c_cas_json",
            "collected_at": now_iso(),
        },
    )


# ---------------------------------------------------------------------------
# 5. Generic / Switch / VMware / VxRail / OceanStor / Binary Fallback
# ---------------------------------------------------------------------------

def _is_mostly_text(data: bytes) -> bool:
    if not data:
        return True
    sample = data[:4096]
    if b"\x00" in sample:
        return False
    return True


def _detect_vendor_type_from_text(name: str, text: str) -> tuple[str, str]:
    comb = (name + "\n" + text[:4000]).lower()
    if "vsan" in comb or "vxrail" in comb:
        return "virtualization", "VxRail"
    if "esxi" in comb or "vm-support" in comb or "vmware" in comb or "vcenter" in comb:
        return "virtualization", "VMware"
    if "comware" in comb or "display diagnostic-information" in comb or "irf" in comb:
        return "switch", "H3C"
    if "vrp" in comb or "cloudengine" in comb:
        return "switch", "华为/超聚变"
    if "oceanstor" in comb or "dorado" in comb:
        return "storage", "华为/超聚变"
    if "cisco" in comb or "ios-xe" in comb or "nx-os" in comb:
        return "switch", "Cisco"
    if "rgos" in comb or "ruijie" in comb:
        return "switch", "锐捷"
    if "cas" in comb and "cvk" in comb:
        return "virtualization", "H3C"
    return "other", "通用"


def parse_generic_archive_or_text(path: Path) -> dict[str, Any]:
    suffix = path.suffix.lower()
    sections: list[dict[str, str]] = []
    combined_sample = ""

    # Try TAR (plain or gzip)
    if suffix in {".tgz", ".gz", ".tar"} or path.name.lower().endswith(".tar.gz"):
        mode = "r:*"
        try:
            with tarfile.open(path, mode) as tf:
                cnt = 0
                for m in tf:
                    if not m.isfile() or m.size > 4 * 1024 * 1024 or not _is_safe_rel_path(m.name):
                        continue
                    ext = Path(m.name).suffix.lower()
                    if ext in {".txt", ".log", ".cfg", ".conf", ".json", ".xml", ".csv", ".diag"}:
                        data = _read_tar_member(tf, m, limit=512 * 1024)
                        if data and _is_mostly_text(data):
                            txt = _decode_bytes(data)
                            sections.append({"name": Path(m.name).name, "category": "logs", "source": m.name, "content": txt[:8000]})
                            combined_sample += txt[:2000] + "\n"
                            cnt += 1
                            if cnt >= _MAX_GENERIC_FILES:
                                break
        except tarfile.TarError:
            pass

    # Try ZIP
    if not sections and suffix in {".zip", ".diag"}:
        try:
            if zipfile.is_zipfile(path):
                with zipfile.ZipFile(path, "r") as zf:
                    cnt = 0
                    for n in zf.namelist():
                        if not _is_safe_rel_path(n) or n.endswith("/"):
                            continue
                        ext = Path(n).suffix.lower()
                        if ext in {".txt", ".log", ".cfg", ".conf", ".json", ".xml", ".csv", ".diag"}:
                            info = zf.getinfo(n)
                            if info.file_size > 4 * 1024 * 1024:
                                continue
                            data = zf.read(n)[:512 * 1024]
                            if data and _is_mostly_text(data):
                                txt = _decode_bytes(data)
                                sections.append({"name": Path(n).name, "category": "logs", "source": n, "content": txt[:8000]})
                                combined_sample += txt[:2000] + "\n"
                                cnt += 1
                                if cnt >= _MAX_GENERIC_FILES:
                                    break
        except zipfile.BadZipFile:
            pass

    # Plaintext file
    if not sections:
        data = path.read_bytes()[:2 * 1024 * 1024]
        if _is_mostly_text(data):
            txt = _decode_bytes(data)
            sections.append({"name": path.name, "category": "logs", "source": path.name, "content": txt[:20000]})
            combined_sample = txt[:4000]
        else:
            return _make_record(
                device_name=path.stem,
                ip="-",
                device_type="other",
                vendor="通用",
                model="",
                serial_number="",
                source_format="encrypted_or_binary",
                source_path=str(path),
                findings=[{"severity": "warning", "category": "logs", "item": "日志格式提示", "detail": "检测到加密或私有二进制格式，已归档原文件，未执行内容解析。"}],
                metrics={},
                sections=[],
                status="skipped",
                error="检测到加密或私有二进制格式，已归档原文件",
            )

    dtype, vendor = _detect_vendor_type_from_text(path.name, combined_sample)
    # Leave parsed_findings as None-equivalent (empty key omitted) so analyzer runs regex scan on generic logs!
    rec = _make_record(
        device_name=path.stem[:48],
        ip="-",
        device_type=dtype,
        vendor=vendor,
        model="",
        serial_number="",
        source_format="generic_log",
        source_path=str(path),
        findings=[],
        metrics={},
        sections=sections,
    )
    rec.pop("parsed_findings", None)  # Let analyzer.py run regex inspection rules on raw sections
    return rec


# ---------------------------------------------------------------------------
# Public auto-detector & batch import entrypoint
# ---------------------------------------------------------------------------

def _is_powerstore_tgz(path: Path) -> bool:
    name_low = path.name.lower()
    if "powerstore" in name_low and "service-data" in name_low:
        return True
    if name_low.endswith((".tgz", ".tar.gz")):
        try:
            with tarfile.open(path, "r:gz") as tf:
                checked = 0
                for m in tf:
                    checked += 1
                    if "svc_diag_list_--info.txt" in m.name or "config_capture_management_data/" in m.name:
                        return True
                    if checked > 200:
                        break
        except Exception:
            return False
    return False


def _is_cf22000_bundle(path: Path) -> bool:
    low = path.name.lower()
    if "3par_collect" in low or "cf22000" in low:
        return True
    if path.suffix.lower() == ".zip":
        try:
            with zipfile.ZipFile(path, "r") as zf:
                return any("cf22000" in n.lower() and n.lower().endswith(".xml") for n in zf.namelist())
        except Exception:
            return False
    return False


def _is_tar_archive(path: Path) -> bool:
    try:
        with tarfile.open(path, "r:"):
            return True
    except Exception:
        return False


def _is_portable_result_archive(path: Path) -> bool:
    low = path.name.lower()
    if low.endswith((".tar.gz", ".tgz", ".tar")):
        try:
            with tarfile.open(path, "r:*") as tf:
                for m in tf.getmembers():
                    if not m.isfile() or not _is_safe_rel_path(m.name):
                        continue
                    if Path(m.name).name == "manifest.json" and m.size <= 4 * 1024 * 1024:
                        data = json.loads(_decode_bytes(_read_tar_member(tf, m)))
                        if isinstance(data, dict) and (data.get("source") in {"portable_inspector", "portable_shell"} or data.get("portable_bundle") is True):
                            return True
        except Exception:
            return False
    elif low.endswith(".zip"):
        try:
            with zipfile.ZipFile(path, "r") as zf:
                for n in zf.namelist():
                    if not _is_safe_rel_path(n) or n.endswith("/"):
                        continue
                    if Path(n).name == "manifest.json":
                        data = json.loads(_decode_bytes(zf.read(n)[:4 * 1024 * 1024]))
                        if isinstance(data, dict) and (data.get("source") in {"portable_inspector", "portable_shell"} or data.get("portable_bundle") is True):
                            return True
        except Exception:
            return False
    return False


def _reconstruct_shell_records(
    raw_by_rel: dict[str, bytes],
    raw_files: dict[str, bytes],
    path: Path,
    by_ip: dict[str, str],
    by_sn: dict[str, str],
    run_dir: Path,
    start_idx: int,
) -> list[dict[str, Any]]:
    """Reassemble structured tool_runs records from pure-Shell inspect_curl.sh archives."""
    slugs: dict[str, dict[str, bytes]] = {}
    for rel, data in raw_by_rel.items():
        norm = rel.replace("\\", "/")
        if "/raw/" not in norm and not norm.startswith("raw/"):
            continue
        after = norm.split("raw/", 1)[1]
        parts = after.split("/", 1)
        if len(parts) == 2:
            slugs.setdefault(parts[0], {})[parts[1]] = data

    records: list[dict[str, Any]] = []
    idx = start_idx
    for slug, files in sorted(slugs.items()):
        meta_bytes = files.get("meta.json")
        if not meta_bytes:
            continue
        try:
            meta = json.loads(_decode_bytes(meta_bytes))
        except Exception:
            continue
        tsv_text = _decode_bytes(files.get("results.tsv", b""))
        runs_by_tool: dict[str, dict[str, Any]] = {}
        tot_ok = 0
        tot_err = 0
        tot_na = 0
        for line in tsv_text.splitlines():
            cols = line.split("\t")
            if len(cols) < 9:
                continue
            tid, proto, cid, st, cat, cname, raw_cmd, ms_str, info = cols[:9]
            run_entry = runs_by_tool.setdefault(tid, {
                "tool_id": tid,
                "tool_name": tid,
                "protocol": proto,
                "connection_error": "",
                "commands": [],
                "ok_count": 0,
                "fail_count": 0,
                "unsupported_count": 0,
            })
            if cid == "conn_err":
                run_entry["connection_error"] = info
                continue
            ms_val = int(ms_str) if ms_str.isdigit() else 0
            if st == "ok":
                structured: Any = None
                out_text = ""
                if info and info in files:
                    out_text = _decode_bytes(files[info])
                    if info.endswith(".json"):
                        try:
                            structured = json.loads(out_text)
                        except Exception:
                            structured = None
                else:
                    # Wildcard or expanded sub-files: cmd_id__1.json, cmd_id__2.json ...
                    subs = sorted(k for k in files if k.startswith(f"{cid}__") and k.endswith(".json"))
                    if subs:
                        exp_items = []
                        for sf in subs:
                            try:
                                exp_items.append(json.loads(_decode_bytes(files[sf])))
                            except Exception:
                                continue
                        if exp_items:
                            structured = {"MembersCount": len(exp_items), "ExpandedMembers": exp_items}
                            out_text = json.dumps(structured, ensure_ascii=False, indent=2)
                run_entry["commands"].append({
                    "command_id": cid, "name": cname, "category": cat, "command": raw_cmd,
                    "protocol": proto, "ok": True, "output": out_text, "error": "",
                    "duration_ms": ms_val, "structured": structured, "unsupported": False,
                })
                run_entry["ok_count"] += 1
                tot_ok += 1
            elif st == "unsupported":
                run_entry["commands"].append({
                    "command_id": cid, "name": cname, "category": cat, "command": raw_cmd,
                    "protocol": proto, "ok": False, "output": "", "error": info,
                    "duration_ms": ms_val, "structured": None, "unsupported": True,
                })
                run_entry["unsupported_count"] += 1
                tot_na += 1
            else:
                run_entry["commands"].append({
                    "command_id": cid, "name": cname, "category": cat, "command": raw_cmd,
                    "protocol": proto, "ok": False, "output": "", "error": info,
                    "duration_ms": ms_val, "structured": None, "unsupported": False,
                })
                run_entry["fail_count"] += 1
                tot_err += 1

        rec_ip = str(meta.get("bmc_ip") or meta.get("ip") or "").strip()
        dev_id = by_ip.get(rec_ip) or str(meta.get("device_id") or f"sh_{idx}")
        model_found = ""
        sn_found = ""
        for run in runs_by_tool.values():
            for cmd in run["commands"]:
                s = cmd.get("structured")
                if isinstance(s, dict):
                    if not model_found and s.get("Model"):
                        model_found = str(s["Model"]).strip()
                    if not sn_found and s.get("SerialNumber"):
                        sn_found = str(s["SerialNumber"]).strip()
        status = "success" if tot_ok > 0 else ("skipped" if not runs_by_tool else "failed")
        rec: dict[str, Any] = {
            "device_id": dev_id,
            "device_name": str(meta.get("device_name") or rec_ip or slug),
            "ip": str(meta.get("ip") or rec_ip),
            "bmc_ip": str(meta.get("bmc_ip") or rec_ip),
            "device_type": str(meta.get("device_type") or "server"),
            "vendor": str(meta.get("vendor") or "通用"),
            "model": model_found,
            "serial_number": sn_found,
            "inspected_at": now_iso(),
            "status": status,
            "commands_ok": tot_ok,
            "commands_failed": tot_err,
            "commands_unsupported": tot_na,
            "tool_runs": list(runs_by_tool.values()),
            "source_format": "portable_result",
            "source_file": str(path),
        }
        stem = f"{idx:02d}_{_safe_filename(rec['device_name'])}"
        idx += 1
        out_json = run_dir / f"{stem}.json"
        out_txt = run_dir / f"{stem}.txt"
        rec["raw_json_file"] = out_json.name
        rec["raw_txt_file"] = out_txt.name
        write_json_atomic(out_json, rec)
        orig_txt = f"{slug}.txt"
        if orig_txt in raw_files:
            out_txt.write_bytes(raw_files[orig_txt])
        else:
            out_txt.write_text(f"设备：{rec['device_name']} ({rec_ip})\n来源：{path.name}\n", encoding="utf-8")
        records.append(rec)
    return records


def _extract_portable_result_records(path: Path, customer_name: str, run_dir: Path, start_idx: int) -> list[dict[str, Any]]:
    """Restore raw inspection records from a portable_inspector or portable_shell .tar.gz/.zip into run_dir."""
    existing_devs = list_devices(customer_name)
    by_ip: dict[str, str] = {}
    for d in existing_devs:
        if d.get("ip"):
            by_ip[str(d["ip"]).strip()] = d["id"]
        if d.get("bmc_ip"):
            by_ip[str(d["bmc_ip"]).strip()] = d["id"]
    by_sn = {str(d.get("serial_number") or "").strip().lower(): d["id"] for d in existing_devs if d.get("serial_number")}

    raw_files: dict[str, bytes] = {}
    raw_by_rel: dict[str, bytes] = {}
    if path.name.lower().endswith((".tar.gz", ".tgz", ".tar")):
        with tarfile.open(path, "r:*") as tf:
            for m in tf.getmembers():
                if not m.isfile() or not _is_safe_rel_path(m.name) or m.size > _MAX_MEMBER_BYTES:
                    continue
                fname = Path(m.name).name
                if fname.endswith((".json", ".txt", ".tsv")) and fname not in {"device_list.json", "devices.json"}:
                    data = _read_tar_member(tf, m)
                    if data:
                        raw_by_rel[m.name] = data
                        if "/raw/" not in m.name.replace("\\", "/") and not m.name.startswith("raw/"):
                            raw_files[fname] = data
    else:
        with zipfile.ZipFile(path, "r") as zf:
            for n in zf.namelist():
                if not _is_safe_rel_path(n) or n.endswith("/"):
                    continue
                fname = Path(n).name
                if fname.endswith((".json", ".txt", ".tsv")) and fname not in {"device_list.json", "devices.json"}:
                    info = zf.getinfo(n)
                    if info.file_size <= _MAX_MEMBER_BYTES:
                        data = zf.read(n)
                        raw_by_rel[n] = data
                        if "/raw/" not in n.replace("\\", "/") and not n.startswith("raw/"):
                            raw_files[fname] = data

    records: list[dict[str, Any]] = []
    idx = start_idx
    for fname, data in sorted(raw_files.items()):
        if not fname.endswith(".json") or fname == "manifest.json":
            continue
        try:
            rec = json.loads(_decode_bytes(data))
        except Exception:
            continue
        if not isinstance(rec, dict) or not rec.get("device_id") or "tool_runs" not in rec:
            continue

        # Relink to customer's existing device_id if IP, BMC IP, or SN matches
        rec_sn = str(rec.get("serial_number") or "").strip().lower()
        rec_ip = str(rec.get("ip") or "").strip()
        rec_bmc = str(rec.get("bmc_ip") or "").strip()
        if rec_sn and rec_sn in by_sn:
            rec["device_id"] = by_sn[rec_sn]
        elif rec_bmc and rec_bmc in by_ip:
            rec["device_id"] = by_ip[rec_bmc]
        elif rec_ip and rec_ip in by_ip:
            rec["device_id"] = by_ip[rec_ip]

        rec["source_format"] = "portable_result"
        rec["source_file"] = str(path)
        stem = f"{idx:02d}_{_safe_filename(rec.get('device_name', 'dev'))}"
        idx += 1
        out_json = run_dir / f"{stem}.json"
        out_txt = run_dir / f"{stem}.txt"
        orig_txt = str(rec.get("raw_txt_file") or "")
        rec["raw_json_file"] = out_json.name
        rec["raw_txt_file"] = out_txt.name
        write_json_atomic(out_json, rec)
        if orig_txt and orig_txt in raw_files:
            out_txt.write_bytes(raw_files[orig_txt])
        else:
            out_txt.write_text(f"设备：{rec.get('device_name', '')} ({rec.get('ip') or rec.get('bmc_ip', '')})\n来源：{path.name}\n", encoding="utf-8")
        records.append(rec)

    if not records:
        records = _reconstruct_shell_records(raw_by_rel, raw_files, path, by_ip, by_sn, run_dir, idx)
    return records


def parse_single_bundle(path: Path) -> dict[str, Any]:
    if not path.exists() or not path.is_file():
        raise FileNotFoundError(f"文件不存在：{path}")
    low_name = path.name.lower()
    suffix = path.suffix.lower()

    # 1. H3C HDM .sds — MUST try plain TAR before zipfile (SDS #2 fools zipfile.is_zipfile!)
    if suffix == ".sds":
        if _is_tar_archive(path):
            return parse_h3c_sds(path)
        return parse_generic_archive_or_text(path)

    # 2. Dell PowerStore service-data.tgz
    if _is_powerstore_tgz(path):
        return parse_powerstore_tgz(path)

    # 3. H3C CF22000 / 3PAR zip or XML
    if _is_cf22000_bundle(path):
        return parse_cf22000_zip(path)

    # 4. H3C CAS JSON (single file)
    if suffix == ".json":
        try:
            obj = json.loads(_decode_bytes(path.read_bytes()))
            if is_h3c_cas_json_obj(obj):
                return parse_h3c_cas_objects([obj], [str(path)])
        except ValueError:
            pass

    # 5. Registration .dl metadata (plain JSON)
    if suffix == ".dl":
        try:
            obj = json.loads(_decode_bytes(path.read_bytes()))
            if isinstance(obj, dict):
                return _make_record(
                    device_name=path.stem,
                    ip=str(obj.get("ip") or "-"),
                    device_type="storage",
                    vendor="Dell",
                    model=str(obj.get("model") or "Registration Info"),
                    serial_number=str(obj.get("serialNumber") or obj.get("serviceTag") or ""),
                    source_format="registration_dl",
                    source_path=str(path),
                    findings=[],
                    metrics={},
                    sections=[{"name": "设备注册元数据", "category": "asset", "source": path.name, "content": json.dumps(obj, ensure_ascii=False, indent=2)[:4000]}],
                )
        except ValueError:
            pass

    # 6. Generic fallback (switch diag, VMware/VxRail, OceanStor, plain logs)
    return parse_generic_archive_or_text(path)


def _expand_input_paths(raw_paths: list[str]) -> list[Path]:
    files: list[Path] = []
    for rp in raw_paths:
        p = Path(str(rp).strip().strip('"'))
        if not p.exists():
            raise FileNotFoundError(f"路径不存在：{p}")
        if p.is_file():
            files.append(p)
        elif p.is_dir():
            for child in sorted(p.iterdir()):
                if child.is_file() and (child.suffix.lower() in ALLOWED_EXTENSIONS or child.name.lower().endswith(".tar.gz")):
                    files.append(child)
    if not files:
        raise ValueError("未在指定路径中找到可识别的日志或诊断包文件")
    return files


def import_bundles_to_run(
    customer_name: str,
    file_paths: list[Path],
    *,
    auto_analyze: bool = True,
    use_ai: bool = False,
    inspector_name: str = "运维工程师",
    copy_small_files: bool = False,
) -> dict[str, Any]:
    """Parse one or more diagnostic bundles into log/<customer>/<date>/<time>/ and optionally generate Word report."""
    safe_customer = ensure_customer_exists(customer_name)
    now = datetime.now()
    date_str = now.strftime("%Y-%m-%d")
    time_str = now.strftime("%H-%M-%S")
    run_dir = customer_log_dir(safe_customer, date_str, time_str)
    if run_dir.exists() and any(run_dir.iterdir()):
        time_str = now.strftime("%H-%M-%S-%f")[:12]
        run_dir = customer_log_dir(safe_customer, date_str, time_str)
    run_dir.mkdir(parents=True, exist_ok=True)
    dumps_dir = run_dir / "dumps"

    # Auto-pair H3C CAS ini_alarm_<TS>.json + asset_<TS>.json in the same batch!
    cas_groups: dict[str, list[tuple[Path, dict[str, Any]]]] = {}
    unpaired_alarm_only: list[tuple[Path, dict[str, Any]]] = []
    unpaired_asset_only: list[tuple[Path, dict[str, Any]]] = []
    remaining_paths: list[Path] = []
    for p in file_paths:
        if p.suffix.lower() == ".json":
            try:
                obj = json.loads(_decode_bytes(p.read_bytes()))
                if is_h3c_cas_json_obj(obj):
                    m_ts = _CAS_TS_RE.search(p.name)
                    if m_ts:
                        cas_groups.setdefault(m_ts.group(1), []).append((p, obj))
                    else:
                        has_alarm = "alarmList" in obj
                        has_asset = any(k in obj for k in ("resourceInfo", "hostResource", "storageResource", "vmList", "serverHardwareInfo"))
                        if has_alarm and not has_asset:
                            unpaired_alarm_only.append((p, obj))
                        elif has_asset and not has_alarm:
                            unpaired_asset_only.append((p, obj))
                        else:
                            cas_groups.setdefault(f"file_{p.name}", []).append((p, obj))
                    continue
            except Exception:
                pass
        remaining_paths.append(p)
    # If filenames were renamed (e.g. uploaded tmp names) and there's exactly 1 alarm-only + 1 asset-only, pair them
    if len(unpaired_alarm_only) == 1 and len(unpaired_asset_only) == 1:
        cas_groups["__cas_paired__"] = [unpaired_alarm_only[0], unpaired_asset_only[0]]
    else:
        for p, obj in unpaired_alarm_only + unpaired_asset_only:
            cas_groups.setdefault(f"file_{p.name}", []).append((p, obj))

    records: list[dict[str, Any]] = []
    pre_written_records: list[dict[str, Any]] = []
    errors: list[dict[str, str]] = []

    for gkey, items in cas_groups.items():
        try:
            paths_list = [str(it[0]) for it in items]
            objs_list = [it[1] for it in items]
            rec = parse_h3c_cas_objects(objs_list, paths_list)
            records.append(rec)
        except Exception as exc:
            errors.append({"file": ", ".join(it[0].name for it in items), "error": str(exc)})

    for p in remaining_paths:
        try:
            if _is_portable_result_archive(p):
                restored = _extract_portable_result_records(p, safe_customer, run_dir, len(pre_written_records) + 1)
                if not restored:
                    raise ValueError("离线回传巡检包中未找到有效的设备巡检结果 JSON")
                pre_written_records.extend(restored)
                continue
            if copy_small_files and p.stat().st_size <= _MAX_UPLOAD_BYTES:
                dumps_dir.mkdir(parents=True, exist_ok=True)
                dest = dumps_dir / _safe_filename(p.stem)
                dest = dest.with_suffix(p.suffix)
                if dest.resolve() != p.resolve():
                    shutil.copy2(p, dest)
            rec = parse_single_bundle(p)
            records.append(rec)
        except Exception as exc:
            errors.append({"file": p.name, "error": str(exc)})

    if not records and not pre_written_records:
        detail = "；".join(f"{e['file']}: {e['error']}" for e in errors[:3]) or "无有效记录"
        raise ValueError(f"未能成功解析任何诊断文件（{detail}）")

    # Persist per-device JSON + TXT + manifest
    manifest_devices: list[dict[str, Any]] = []
    for rec in pre_written_records:
        manifest_devices.append({
            "device_id": rec["device_id"],
            "device_name": rec["device_name"],
            "ip": rec["ip"],
            "device_type": rec.get("device_type", ""),
            "vendor": rec.get("vendor", ""),
            "model": rec.get("model", ""),
            "serial_number": rec.get("serial_number", ""),
            "source_format": rec.get("source_format", "portable_result"),
            "status": rec.get("status", "success"),
            "commands_ok": rec.get("commands_ok", 0),
            "commands_failed": rec.get("commands_failed", 0),
            "raw_txt_file": rec.get("raw_txt_file", ""),
            "raw_json_file": rec.get("raw_json_file", ""),
            "error": rec.get("error", ""),
        })
    for idx, rec in enumerate(records, start=len(pre_written_records) + 1):
        stem = f"{idx:02d}_{_safe_filename(rec['device_name'])}"
        json_path = run_dir / f"{stem}.json"
        txt_path = run_dir / f"{stem}.txt"
        rec["raw_json_file"] = json_path.name
        rec["raw_txt_file"] = txt_path.name
        write_json_atomic(json_path, rec)

        txt_lines = [
            "=" * 78,
            f"设备名称   : {rec.get('device_name', '')}",
            f"管理 IP    : {rec.get('ip', '')}",
            f"设备类型   : {rec.get('device_type', '')}",
            f"厂家 / 型号: {rec.get('vendor', '')} / {rec.get('model', '')}",
            f"序列号(SN) : {rec.get('serial_number', '')}",
            f"格式标识   : {rec.get('source_format', '')}",
            f"导入文件   : {rec.get('source_file', '')}",
            f"解析时间   : {rec.get('inspected_at', '')}",
            "=" * 78,
            "",
        ]
        for tr in rec.get("tool_runs") or []:
            for cmd in tr.get("commands") or []:
                txt_lines.append(f"--- {cmd['name']} ({cmd['command']}) ---")
                txt_lines.append(str(cmd.get("output") or ""))
                txt_lines.append("")
        pf = rec.get("parsed_findings") or []
        if pf:
            txt_lines.append("--- 解析识别的问题与告警 ---")
            for f in pf:
                txt_lines.append(f"[{f['severity']}] {f['item']}: {f['detail']}")
        txt_path.write_text("\n".join(txt_lines).rstrip() + "\n", encoding="utf-8")

        manifest_devices.append({
            "device_id": rec["device_id"],
            "device_name": rec["device_name"],
            "ip": rec["ip"],
            "device_type": rec["device_type"],
            "vendor": rec["vendor"],
            "model": rec["model"],
            "serial_number": rec["serial_number"],
            "source_format": rec["source_format"],
            "status": rec["status"],
            "commands_ok": rec["commands_ok"],
            "commands_failed": 0,
            "raw_txt_file": txt_path.name,
            "raw_json_file": json_path.name,
            "error": rec.get("error", ""),
        })

    succeeded = sum(1 for d in manifest_devices if d["status"] == "success")
    skipped = sum(1 for d in manifest_devices if d["status"] == "skipped")
    failed = sum(1 for d in manifest_devices if d["status"] == "failed")
    manifest = {
        "job_id": f"import_{uuid.uuid4().hex[:10]}",
        "customer_name": safe_customer,
        "date_str": date_str,
        "time_str": time_str,
        "source": "offline_diag_import",
        "started_at": now_iso(),
        "finished_at": now_iso(),
        "protocols": ["diag_bundle"],
        "total": len(manifest_devices),
        "succeeded": succeeded,
        "partial": 0,
        "failed": failed,
        "skipped": skipped,
        "devices": manifest_devices,
        "import_errors": errors,
    }
    write_json_atomic(run_dir / "manifest.json", manifest)

    report_res = None
    if auto_analyze:
        from app.services.analyzer import analyze_and_generate_report
        report_res = analyze_and_generate_report(
            customer_name=safe_customer,
            date_str=date_str,
            time_str=time_str,
            use_ai=use_ai,
            inspector_name=inspector_name,
            generate_docx=False,
        )

    return {
        "customer_name": safe_customer,
        "date_str": date_str,
        "time_str": time_str,
        "log_dir": f"log/{safe_customer}/{date_str}/{time_str}",
        "parsed_count": len(records) + len(pre_written_records),
        "error_count": len(errors),
        "errors": errors,
        "devices": manifest_devices,
        "report": report_res,
    }


def import_local_paths(
    customer_name: str,
    raw_paths: list[str],
    *,
    auto_analyze: bool = True,
    use_ai: bool = False,
    inspector_name: str = "运维工程师",
) -> dict[str, Any]:
    files = _expand_input_paths(raw_paths)
    # Local path mode does NOT duplicate giant tarballs into log/dumps/
    return import_bundles_to_run(
        customer_name,
        files,
        auto_analyze=auto_analyze,
        use_ai=use_ai,
        inspector_name=inspector_name,
        copy_small_files=False,
    )
