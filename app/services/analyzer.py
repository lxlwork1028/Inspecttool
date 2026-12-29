"""Dual-engine inspection analyzer: local rule diagnostics + OpenAI-compatible LLM."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import httpx

from app.config import customer_log_dir, customer_report_dir, safe_resolve, sanitize_segment
from app.models import DEVICE_TYPE_LABELS, HEALTH_LABELS
from app.services.storage import (
    load_settings,
    now_iso,
    read_json,
    update_device_inspection_state,
    write_json_atomic,
)

_SEVERITY_RANK = {"unknown": 0, "healthy": 1, "warning": 2, "critical": 3}

# Regex patterns for text-based outputs (IPMI / Linux SSH / Switch / Storage CLI)
_CRITICAL_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("严重/故障告警关键字", re.compile(r"\b(critical|fatal|emerg|unrecoverable|non-recoverable|failed|fault|faulty|offline|degraded|broken|err-disabled)\b", re.I)),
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


def _worst_status(a: str, b: str) -> str:
    return a if _SEVERITY_RANK.get(a, 0) >= _SEVERITY_RANK.get(b, 0) else b


def _is_historical(ts: str, days: int = 90) -> bool:
    """True when a Redfish log timestamp is older than `days` (old events shouldn't count as current faults)."""
    from datetime import datetime, timedelta
    try:
        dt = datetime.strptime(str(ts)[:19], "%Y-%m-%dT%H:%M:%S")
    except ValueError:
        return False
    return dt < datetime.now() - timedelta(days=days)


def _walk_redfish_health(obj: Any, path: str, findings: list[dict[str, str]], metrics: dict[str, Any]) -> None:
    if isinstance(obj, dict):
        name = str(obj.get("Name") or obj.get("MemberId") or obj.get("Id") or path)
        status = obj.get("Status")
        if isinstance(status, dict):
            health = str(status.get("Health") or "")
            rollup = str(status.get("HealthRollup") or "")
            state = str(status.get("State") or "")
            for label, val in (("Health", health), ("HealthRollup", rollup)):
                low = val.lower()
                if low == "critical":
                    findings.append({
                        "severity": "critical",
                        "category": path.split(".")[0] or "hardware",
                        "item": f"{name} 状态",
                        "detail": f"部件健康状态严重异常（运行状态：{state or '未知'}）",
                    })
                elif low == "warning":
                    findings.append({
                        "severity": "warning",
                        "category": path.split(".")[0] or "hardware",
                        "item": f"{name} 状态",
                        "detail": f"部件健康状态存在告警（运行状态：{state or '未知'}）",
                    })
        # Check temperature reading (ignore disabled thresholds <= 0 and "Margin" headroom sensors)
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
                    "item": f"温度传感器 {name}",
                    "detail": f"当前 {reading_c}°C，达到或超过严重阈值 {upper_crit}°C",
                })
            elif upper_nc is not None and reading_c >= upper_nc:
                findings.append({
                    "severity": "warning",
                    "category": "thermal",
                    "item": f"温度传感器 {name}",
                    "detail": f"当前 {reading_c}°C，达到或超过警告阈值 {upper_nc}°C",
                })
            elif reading_c >= 82:
                findings.append({
                    "severity": "warning",
                    "category": "thermal",
                    "item": f"温度传感器 {name}",
                    "detail": f"当前温度偏高：{reading_c}°C",
                })
            prev_max = metrics.get("max_temp_c")
            if prev_max is None or reading_c > prev_max:
                metrics["max_temp_c"] = round(float(reading_c), 1)
                metrics["max_temp_name"] = name
        # Check fan RPM when enabled
        reading_rpm = obj.get("Reading")
        units = str(obj.get("ReadingUnits") or "").upper()
        if isinstance(reading_rpm, (int, float)) and units == "RPM" and reading_rpm == 0:
            if isinstance(status, dict) and str(status.get("State", "")).lower() == "enabled":
                findings.append({
                    "severity": "critical",
                    "category": "thermal",
                    "item": f"风扇 {name}",
                    "detail": "风扇处于 Enabled 状态但转速为 0 RPM",
                })
        # Check SEL/Log entries with Critical/Warning severity
        if "Severity" in obj and "Message" in obj and "Created" in obj:
            sev = str(obj.get("Severity") or "").lower()
            msg = str(obj.get("Message") or "")[:180]
            ts = str(obj.get("Created") or "")
            if sev == "critical" and _is_historical(ts):
                findings.append({
                    "severity": "warning",
                    "category": "logs",
                    "item": f"事件日志 ({ts[:19]})",
                    "detail": f"{msg}（历史记录）",
                })
            elif sev == "critical":
                findings.append({
                    "severity": "critical",
                    "category": "logs",
                    "item": f"事件日志 ({ts})",
                    "detail": msg,
                })
            elif sev == "warning":
                findings.append({
                    "severity": "warning",
                    "category": "logs",
                    "item": f"事件日志 ({ts})",
                    "detail": msg,
                })
        # Capture power watts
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

    # 1. Disk usage percentage from `df`
    if "df " in str(cmd.get("command", "")).lower():
        for m in _DF_PCT_RE.finditer(text):
            pct = int(m.group(1))
            mount = m.group(2)
            prev = metrics.get("max_disk_pct")
            if prev is None or pct > prev:
                metrics["max_disk_pct"] = pct
                metrics["max_disk_mount"] = mount
            if pct >= 95:
                findings.append({"severity": "critical", "category": "storage", "item": f"文件系统 {mount}", "detail": f"使用率高达 {pct}%"})
            elif pct >= 85:
                findings.append({"severity": "warning", "category": "storage", "item": f"文件系统 {mount}", "detail": f"使用率偏高：{pct}%"})

    # 2. Temperature readings from text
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
                findings.append({"severity": "critical", "category": "thermal", "item": f"{cname} 温度", "detail": f"检测到高温 {temp}°C"})
            elif temp >= 75:
                findings.append({"severity": "warning", "category": "thermal", "item": f"{cname} 温度", "detail": f"检测到温度偏高 {temp}°C"})

    # 3. CPU usage percentage from switches/servers
    if cat == "cpu":
        for m in _CPU_PCT_RE.finditer(text):
            val = float(m.group(1))
            if 0 <= val <= 100:
                prev = metrics.get("cpu_usage_pct")
                if prev is None or val > prev:
                    metrics["cpu_usage_pct"] = val
                if val >= 90:
                    findings.append({"severity": "critical", "category": "cpu", "item": "CPU 利用率", "detail": f"当前利用率 {val}%"})
                elif val >= 75:
                    findings.append({"severity": "warning", "category": "cpu", "item": "CPU 利用率", "detail": f"当前利用率偏高：{val}%"})
                break

    # 4. Line-by-line anomaly keyword scan (deduplicated)
    seen_lines: set[str] = set()
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or len(line) < 4:
            continue
        # Skip header-like or benign lines
        if _IGNORE_LINE_PATTERNS.search(line) and not re.search(r"\b(failed|fault|critical|uncorrectable|err-disabled)\b", line, re.I):
            continue
        # Special case: explicit `show alarm current` empty output
        if re.search(r"(no\s+matching|no\s+entries|empty|total\s*[:=]\s*0|active\s+alarms?\s*[:=]\s*0)", line, re.I):
            continue
        # Skip `systemctl` header line when 0 failed
        if "0 loaded units listed" in line.lower():
            continue

        matched_crit = next((label for label, pat in _CRITICAL_PATTERNS if pat.search(line)), None)
        if matched_crit:
            sig = f"c:{line[:80]}"
            if sig not in seen_lines and len(seen_lines) < 20:
                seen_lines.add(sig)
                findings.append({"severity": "critical", "category": cat, "item": f"{cname} · {matched_crit}", "detail": line[:180]})
            continue

        matched_warn = next((label for label, pat in _WARNING_PATTERNS if pat.search(line)), None)
        if matched_warn:
            sig = f"w:{line[:80]}"
            if sig not in seen_lines and len(seen_lines) < 20:
                seen_lines.add(sig)
                findings.append({"severity": "warning", "category": cat, "item": f"{cname} · {matched_warn}", "detail": line[:180]})


def rule_analyze_device(record: dict[str, Any]) -> dict[str, Any]:
    """Run deterministic local health rules over one device's raw inspection record."""
    has_structured_diag = "parsed_findings" in record and isinstance(record.get("parsed_findings"), list)
    findings: list[dict[str, str]] = list(record.get("parsed_findings") or []) if has_structured_diag else []
    metrics: dict[str, Any] = dict(record.get("parsed_metrics") or {}) if isinstance(record.get("parsed_metrics"), dict) else {}
    status = "healthy"
    run_status = str(record.get("status") or "")
    tool_runs = record.get("tool_runs") or []

    if run_status == "skipped":
        status = "unknown"
        if not findings:
            findings.append({"severity": "warning", "category": "connection", "item": "巡检跳过", "detail": str(record.get("error") or "未匹配指令集或缺少凭据")})
    elif run_status == "failed":
        status = "unknown"
        if not findings:
            err_msgs = [tr.get("connection_error") for tr in tool_runs if tr.get("connection_error")]
            findings.append({
                "severity": "critical",
                "category": "connection",
                "item": "设备连接或执行失败",
                "detail": "；".join(e for e in err_msgs if e) or str(record.get("error") or "所有巡检指令均执行失败"),
            })
    elif not has_structured_diag:
        # Execution-level issues (fallback protocol unreachable, unsupported endpoint, missing ipmitool)
        # are NOT device health problems: only judge health from data that was actually collected.
        for tr in tool_runs:
            for cmd in tr.get("commands") or []:
                if not cmd.get("ok"):
                    continue
                if cmd.get("structured") is not None and str(cmd.get("protocol", "")).startswith("redfish"):
                    _walk_redfish_health(cmd["structured"], str(cmd.get("category") or "redfish"), findings, metrics)
                else:
                    _analyze_text_output(cmd, findings, metrics)

    # Deduplicate findings by (severity, item, detail)
    dedup: list[dict[str, str]] = []
    seen: set[tuple[str, str, str]] = set()
    for f in findings:
        key = (f["severity"], f["item"], f["detail"])
        if key not in seen:
            seen.add(key)
            dedup.append(f)

    # Sort critical first, cap at 30 findings per device for clarity
    dedup.sort(key=lambda x: 0 if x["severity"] == "critical" else (1 if x["severity"] == "warning" else 2))
    dedup = dedup[:30]

    # Determine overall device health from findings
    if run_status in {"failed", "skipped"}:
        status = "unknown"
    else:
        has_crit = any(f["severity"] == "critical" for f in dedup)
        has_warn = any(f["severity"] == "warning" for f in dedup)
        if has_crit:
            status = "critical"
        elif has_warn:
            status = "warning"
        else:
            status = "healthy"

    crit_cnt = sum(1 for f in dedup if f["severity"] == "critical")
    warn_cnt = sum(1 for f in dedup if f["severity"] == "warning")
    if status == "healthy":
        summary = "各项硬件指标、传感器及日志检查均正常，未发现告警。"
    elif status == "unknown":
        summary = "未能完成有效数据采集，请核查网络连通性、带外状态及账号权限。"
    else:
        parts = []
        if crit_cnt:
            parts.append(f"{crit_cnt} 项严重异常")
        if warn_cnt:
            parts.append(f"{warn_cnt} 项警告")
        top_items = "、".join(f["item"] for f in dedup[:3])
        summary = f"检测到 {'、'.join(parts)}（主要涉及：{top_items}）。"

    recs: list[str] = []
    cats = {f["category"] for f in dedup}
    if "connection" in cats:
        recs.append("检查管理/BMC IP 网络可达性、端口放通情况及巡检账号权限。")
    if "storage" in cats:
        recs.append("核查告警硬盘/RAID 组状态及文件系统容量，必要时提前备件替换或清理空间。")
    if "power" in cats:
        recs.append("排查冗余电源供电、PDU 接线及 BBU 电池健康状态，确保双路供电冗余。")
    if "thermal" in cats:
        recs.append("检查机房冷通道温度、设备进出风口风道与风扇转速，清理防尘网积灰。")
    if "memory" in cats:
        recs.append("重点关注异常 DIMM 槽位及 ECC 报错计数，规划业务低峰窗口进行替换验证。")
    if "network" in cats:
        recs.append("排查光模块收发光功率、异常 Down/err-disabled 端口与线缆连接。")
    if "virtualization" in cats:
        recs.append("结合虚拟化管理平台复核告警检查项、主机内存水位、时间同步与快照保留策略。")
    if "logs" in cats and not recs:
        recs.append("结合厂家管理界面复核历史告警事件，确认是否已恢复并做好基线清理。")
    if not recs and status == "healthy":
        recs.append("继续保持定期巡检与固件基线管理。")

    return {
        "device_id": record.get("device_id", ""),
        "device_name": record.get("device_name", ""),
        "ip": record.get("ip") or record.get("bmc_ip", ""),
        "bmc_ip": record.get("bmc_ip", ""),
        "device_type": record.get("device_type", "server"),
        "device_type_label": DEVICE_TYPE_LABELS.get(str(record.get("device_type", "")), "其他设备"),
        "vendor": record.get("vendor", "通用"),
        "model": record.get("model", ""),
        "serial_number": record.get("serial_number", ""),
        "location": record.get("location", ""),
        "role": record.get("role", ""),
        "run_status": run_status,
        "health_status": status,
        "health_label": HEALTH_LABELS.get(status, "未知"),
        "summary": summary,
        "metrics": metrics,
        "findings": dedup,
        "recommendations": recs,
        "raw_file": record.get("raw_txt_file", ""),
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
    joined = "\n\n".join(parts)
    return joined[:max_chars]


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
    date_str: str,
    time_str: str,
    custom_prompt: str = "",
) -> tuple[dict[str, Any] | None, str]:
    settings = load_settings()
    ai = settings.ai
    if not ai.enabled:
        return None, "未启用 AI 大模型分析（已使用内置规则引擎完成分析）"
    if not ai.base_url:
        return None, "未配置 AI API Base URL（已回退规则引擎）"

    base_url = ai.base_url.rstrip("/")
    endpoint = f"{base_url}/chat/completions"
    headers = {"Content-Type": "application/json"}
    if ai.api_key:
        headers["Authorization"] = f"Bearer {ai.api_key}"

    payload_devices = []
    raw_by_id = {r.get("device_id"): r for r in raw_records}
    for da in device_analyses[:40]:  # Prevent excessive token blowup on huge batches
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
        f"巡检批次：{date_str} {time_str}\n"
        f"设备数量：{len(device_analyses)}\n"
    )
    if custom_prompt.strip():
        user_prompt += f"补充要求：{custom_prompt.strip()}\n"
    user_prompt += (
        "\n请以经验丰富的驻场运维工程师口吻整理本次巡检结论，行文客观、简洁、像人工编写的正式巡检报告。"
        "不要提及 AI、模型、算法、规则引擎或自动化系统，不要写数据来源小字注释。"
        "\n严格输出一个 JSON 对象，不要附加额外解释。格式如下：\n"
        "{\n"
        '  "executive_summary": "200字以内的中文整体巡检总结，包含健康概况与核心风险",\n'
        '  "overall_recommendations": ["整体整改/运维建议1", "建议2", "建议3"],\n'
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
                return None, f"AI API 返回 HTTP {resp.status_code}：{resp.text[:200]}（已回退规则引擎）"
            data = resp.json()
        content = data["choices"][0]["message"]["content"]
        parsed = _extract_json_block(content)
        if not parsed:
            return None, "AI 返回内容无法解析为 JSON（已回退规则引擎）"
        return parsed, f"AI 模型：{ai.model}（结合本地规则预检）"
    except Exception as exc:
        return None, f"AI 调用失败：{exc}（已回退规则引擎）"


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


def _build_default_executive_summary(customer_name: str, stats: dict[str, int], devices: list[dict[str, Any]]) -> str:
    total = stats["total"]
    healthy = stats["healthy"]
    warning = stats["warning"]
    critical = stats["critical"]
    unknown = stats["unknown"]
    counts = [f"正常 {healthy} 台", f"警告 {warning} 台", f"严重 {critical} 台"]
    if unknown > 0:
        counts.append(f"未完成检查 {unknown} 台")
    parts = [
        f"本次共对「{customer_name}」机房的 {total} 台设备进行了例行巡检，"
        f"其中{'、'.join(counts)}。"
    ]
    if critical > 0:
        names = "、".join(d["device_name"] for d in devices if d["health_status"] == "critical")[:80]
        parts.append(f"需重点关注的异常设备：{names}，建议优先安排现场核查并准备备件。")
    elif warning > 0:
        names = "、".join(d["device_name"] for d in devices if d["health_status"] == "warning")[:80]
        parts.append(f"存在告警提示的设备：{names}，建议结合维护窗口安排复查。")
    elif unknown > 0 and healthy == 0:
        parts.append("本次部分设备未能获取完整巡检信息，请核查网络连通性及登录权限后复检。")
    else:
        parts.append("整体设备运行平稳，未发现硬件故障及重大隐患。")
    return "".join(parts)


def analyze_and_generate_report(
    customer_name: str,
    date_str: str,
    time_str: str,
    use_ai: bool = True,
    inspector_name: str = "运维工程师",
    custom_prompt: str = "",
    report_title: str = "",
) -> dict[str, Any]:
    """Analyze one inspection log batch and write JSON/MD/Word reports to /data/<customer>/report/<date>/."""
    safe_customer = sanitize_segment(customer_name, "客户名称")
    safe_date = sanitize_segment(date_str, "日期")
    safe_time = sanitize_segment(time_str, "时间")

    run_dir = customer_log_dir(safe_customer, safe_date, safe_time)
    if not run_dir.exists():
        raise FileNotFoundError(f"未找到巡检日志目录：log/{safe_customer}/{safe_date}/{safe_time}")

    raw_records: list[dict[str, Any]] = []
    for path in sorted(run_dir.glob("*.json")):
        if path.name == "manifest.json":
            continue
        rec = read_json(path, None)
        if isinstance(rec, dict) and rec.get("device_id"):
            raw_records.append(rec)

    if not raw_records:
        raise ValueError("该巡检批次中没有可供分析的设备原始结果文件（*.json）")

    # 1. Local rule engine analysis
    device_analyses = [rule_analyze_device(rec) for rec in raw_records]

    # 2. Optional AI enhancement
    ai_note = "已整理"
    executive_summary = ""
    overall_recommendations: list[str] = []
    if use_ai:
        ai_res, ai_note = _call_openai_compatible_ai(
            device_analyses, raw_records, safe_customer, safe_date, safe_time, custom_prompt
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
                if new_h in _SEVERITY_RANK:
                    # Guardrail: do not let LLM downgrade a deterministic critical finding to healthy silently
                    if not (da["health_status"] == "critical" and new_h == "healthy"):
                        da["health_status"] = new_h
                        da["health_label"] = HEALTH_LABELS.get(new_h, "未知")
                if patch.get("summary"):
                    da["summary"] = str(patch["summary"]).strip()
                if isinstance(patch.get("recommendations"), list) and patch["recommendations"]:
                    da["recommendations"] = [str(x).strip() for x in patch["recommendations"] if str(x).strip()]
                da["ai_enhanced"] = True

    # Notice: keep a clean line when building fallback note
    if not use_ai:
        ai_note = "规则汇总"
    # Sort devices by severity then name
    order = {"critical": 0, "warning": 1, "unknown": 2, "healthy": 3}
    device_analyses.sort(key=lambda d: (order.get(d["health_status"], 9), d["device_type"], d["device_name"]))

    # Update latest device health state in device_list.json
    for da in device_analyses:
        update_device_inspection_state(safe_customer, da["device_id"], f"{safe_date} {safe_time.replace('-', ':')}", da["health_status"])

    # Aggregate stats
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

    if stats["critical"] > 0:
        overall_status = "存在严重故障（需优先处理）"
    elif stats["warning"] > 0:
        overall_status = "存在告警项（需关注跟进）"
    elif stats["unknown"] > 0 and stats["healthy"] == 0:
        overall_status = "部分设备未能完成检查"
    else:
        overall_status = "整体运行正常"

    if not executive_summary:
        executive_summary = _build_default_executive_summary(safe_customer, stats, device_analyses)

    if not overall_recommendations:
        uniq: list[str] = []
        for da in device_analyses:
            for r in da.get("recommendations") or []:
                if r not in uniq:
                    uniq.append(r)
        overall_recommendations = uniq[:8] or ["保持当前巡检周期并持续跟踪硬件健康与固件版本。"]

    all_anomalies: list[dict[str, str]] = []
    for da in device_analyses:
        for f in da.get("findings") or []:
            all_anomalies.append({
                "device_name": da["device_name"],
                "ip": da["ip"],
                "device_type_label": da["device_type_label"],
                "severity": f["severity"],
                "severity_label": "严重" if f["severity"] == "critical" else ("警告" if f["severity"] == "warning" else "提示"),
                "item": f["item"],
                "detail": f["detail"],
            })
    all_anomalies.sort(key=lambda x: 0 if x["severity"] == "critical" else (1 if x["severity"] == "warning" else 2))

    settings = load_settings()
    generated_at = now_iso()
    title = report_title.strip() or f"{safe_customer} 机房设备巡检报告"

    analysis_payload = {
        "title": title,
        "org_name": settings.org_name,
        "customer_name": safe_customer,
        "inspection_date": safe_date,
        "inspection_time": safe_time.replace("-", ":"),
        "time_folder": safe_time,
        "log_dir": f"log/{safe_customer}/{safe_date}/{safe_time}",
        "inspector_name": inspector_name or settings.default_inspector_name,
        "generated_at": generated_at,
        "ai_model_info": ai_note,
        "overall_status": overall_status,
        "executive_summary": executive_summary,
        "overall_recommendations": overall_recommendations,
        "stats": stats,
        "type_counts": type_counts,
        "anomalies": all_anomalies,
        "devices": device_analyses,
    }

    report_dir = customer_report_dir(safe_customer, safe_date)
    report_dir.mkdir(parents=True, exist_ok=True)
    stem = f"{safe_customer}_巡检报告_{safe_date}_{safe_time}"

    json_path = report_dir / f"{stem}.json"
    md_path = report_dir / f"{stem}.md"
    docx_path = report_dir / f"{stem}.docx"

    write_json_atomic(json_path, analysis_payload)
    md_path.write_text(_render_markdown_summary(analysis_payload), encoding="utf-8")

    from app.services.report_generator import generate_word_report
    generate_word_report(analysis_payload, docx_path)

    return {
        "customer_name": safe_customer,
        "date_str": safe_date,
        "time_folder": safe_time,
        "title": title,
        "overall_status": overall_status,
        "stats": stats,
        "ai_model_info": ai_note,
        "executive_summary": executive_summary,
        "generated_at": generated_at,
        "report_dir": f"data/{safe_customer}/report/{safe_date}",
        "docx_file": f"{safe_date}/{docx_path.name}",
        "md_file": f"{safe_date}/{md_path.name}",
        "json_file": f"{safe_date}/{json_path.name}",
    }


def _render_markdown_summary(data: dict[str, Any]) -> str:
    stats = data["stats"]
    lines = [
        f"# {data['title']}",
        "",
        f"- **客户名称**：{data['customer_name']}",
        f"- **巡检时间**：{data['inspection_date']} {data['inspection_time']}",
        f"- **总体状态**：{data['overall_status']}",
        f"- **巡检人员**：{data['inspector_name']}",
        f"- **数量统计**：共 {stats['total']} 台 | 正常 {stats['healthy']} | 警告 {stats['warning']} | 严重 {stats['critical']}"
        + (f" | 未知 {stats['unknown']}" if stats.get("unknown", 0) > 0 else ""),
        "",
        "## 一、巡检概况与设备列表",
        data["executive_summary"],
        "",
        "| 序号 | 设备名称 | 管理 IP | 类型 | 型号 | 序列号 | 健康状态 |",
        "| --- | --- | --- | --- | --- | --- | --- |",
    ]
    for idx, d in enumerate(data["devices"], start=1):
        lines.append(
            f"| {idx} | {d['device_name']} | {d['ip']} | {d['device_type_label']} | "
            f"{d.get('model') or '-'} | {d.get('serial_number') or '-'} | {d['health_label']} |"
        )
    lines.extend([
        "",
        "## 二、设备检查结论汇总",
        "| 设备名称 | IP | 类型 | 厂家 | 健康状态 | 检查结论 |",
        "| --- | --- | --- | --- | --- | --- |",
    ])
    for d in data["devices"]:
        lines.append(f"| {d['device_name']} | {d['ip']} | {d['device_type_label']} | {d.get('vendor') or '-'} | {d['health_label']} | {d['summary']} |")
    lines.extend(["", "## 三、异常与告警清单"])
    if not data["anomalies"]:
        lines.append("本次巡检未发现异常项。")
    else:
        for a in data["anomalies"][:50]:
            lines.append(f"- **[{a['severity_label']}] {a['device_name']} ({a['ip']})** — {a['item']}：{a['detail']}")
    lines.extend(["", "## 四、维护与处理建议"])
    for idx, r in enumerate(data["overall_recommendations"], start=1):
        lines.append(f"{idx}. {r}")
    return "\n".join(lines) + "\n"


def list_reports(customer_name: str) -> list[dict[str, Any]]:
    safe_customer = sanitize_segment(customer_name, "客户名称")
    base = customer_report_dir(safe_customer)
    if not base.exists():
        return []
    items: list[dict[str, Any]] = []
    for date_dir in sorted(base.iterdir(), reverse=True):
        if not date_dir.is_dir():
            continue
        for jpath in sorted(date_dir.glob("*.json"), reverse=True):
            meta = read_json(jpath, {}) or {}
            stem = jpath.stem
            docx_path = date_dir / f"{stem}.docx"
            md_path = date_dir / f"{stem}.md"
            items.append({
                "customer_name": safe_customer,
                "date_str": date_dir.name,
                "time_folder": meta.get("time_folder", ""),
                "title": meta.get("title", stem),
                "overall_status": meta.get("overall_status", ""),
                "stats": meta.get("stats", {}),
                "ai_model_info": meta.get("ai_model_info", ""),
                "executive_summary": meta.get("executive_summary", ""),
                "generated_at": meta.get("generated_at", ""),
                "report_dir": f"data/{safe_customer}/report/{date_dir.name}",
                "docx_file": f"{date_dir.name}/{docx_path.name}" if docx_path.exists() else "",
                "md_file": f"{date_dir.name}/{md_path.name}" if md_path.exists() else "",
                "json_file": f"{date_dir.name}/{jpath.name}",
            })
    return items


def resolve_report_file(customer_name: str, rel_path: str) -> Path:
    base = customer_report_dir(customer_name)
    parts = [p for p in rel_path.replace("\\", "/").split("/") if p]
    target = safe_resolve(base, *parts)
    if not target.is_file():
        raise FileNotFoundError("报告文件不存在")
    return target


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
