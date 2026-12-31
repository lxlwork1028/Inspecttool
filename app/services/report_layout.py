"""Modular Markdown report layout engine, presets, ignore/false-positive rules, and recalculation."""

from __future__ import annotations

import copy
import hashlib
import re
import uuid
from typing import Any

from app import config
from app.models import HEALTH_LABELS
from app.services import storage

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

DEFAULT_MODULE_SPECS: list[dict[str, Any]] = [
    {
        "id": "cover",
        "label": "首页（封面）",
        "enabled": True,
        "options": {"show_logo": True, "page_break_after": True},
    },
    {
        "id": "toc",
        "label": "目录",
        "enabled": True,
        "options": {"page_break_after": True},
    },
    {
        "id": "overview",
        "label": "巡检概览",
        "enabled": True,
        "options": {"show_kpi_table": True},
    },
    {
        "id": "charts",
        "label": "统计图表",
        "enabled": True,
        "options": {"show_status_chart": True, "show_category_chart": True},
    },
    {
        "id": "device_list",
        "label": "设备列表",
        "enabled": True,
        "options": {
            "scope": "all",  # all | anomalies_only
            "show_location": False,
            "show_model": True,
            "show_serial": True,
            "show_status": True,
        },
    },
    {
        "id": "anomalies",
        "label": "告警列表",
        "enabled": True,
        "options": {
            "show_category_stats": True,
            "show_info_findings": True,
            "show_ignored": "appendix",  # appendix | hidden
        },
    },
    {
        "id": "recommendations",
        "label": "处理意见",
        "enabled": True,
        "options": {},
    },
    {
        "id": "device_details",
        "label": "设备详细信息",
        "enabled": True,
        "options": {
            "scope": "all",  # all | anomalies_only
            "show_hw_table": True,
            "show_pools": True,
            "show_drives": True,
            "show_check_items": True,
            "show_matrix": True,
            "show_failed": True,
            "page_break_per_device": False,
        },
    },
]

_DEFAULT_MODULE_MAP = {m["id"]: m for m in DEFAULT_MODULE_SPECS}


def _make_preset_layout(preset_id: str, overrides: dict[str, dict[str, Any]]) -> dict[str, Any]:
    modules: list[dict[str, Any]] = []
    for base in DEFAULT_MODULE_SPECS:
        mid = base["id"]
        ov = overrides.get(mid, {})
        opts = copy.deepcopy(base["options"])
        if isinstance(ov.get("options"), dict):
            opts.update(ov["options"])
        modules.append({
            "id": mid,
            "label": base["label"],
            "enabled": bool(ov.get("enabled", base["enabled"])),
            "options": opts,
        })
    return {"preset_id": preset_id, "modules": modules}


BUILTIN_REPORT_PRESETS: list[dict[str, Any]] = [
    {
        "id": "standard",
        "name": "标准交付版",
        "description": "包含封面、目录、概览、双统计图表、全量设备列表、告警列表（含忽略留痕）、处理意见与设备明细。",
        "builtin": True,
        "layout": _make_preset_layout("standard", {}),
    },
    {
        "id": "compact",
        "name": "简洁汇报版",
        "description": "适合管理层快速阅览：封面 + 概览 + 告警列表 + 处理意见（隐去目录、单台明细与矩阵）。",
        "builtin": True,
        "layout": _make_preset_layout("compact", {
            "toc": {"enabled": False},
            "charts": {"enabled": False},
            "device_list": {"enabled": False},
            "anomalies": {"enabled": True, "options": {"show_category_stats": False, "show_info_findings": False, "show_ignored": "appendix"}},
            "device_details": {"enabled": False},
        }),
    },
    {
        "id": "detailed",
        "name": "详细归档版",
        "description": "深度运维留档：全部模块开启、单台设备独立分页、完整展示存储池/硬盘/状态矩阵与已忽略备查表。",
        "builtin": True,
        "layout": _make_preset_layout("detailed", {
            "device_list": {"enabled": True, "options": {"show_location": True}},
            "anomalies": {"enabled": True, "options": {"show_category_stats": True, "show_info_findings": True, "show_ignored": "appendix"}},
            "device_details": {"enabled": True, "options": {"page_break_per_device": True, "show_matrix": True, "show_failed": True}},
        }),
    },
    {
        "id": "charts",
        "name": "图表总结版",
        "description": "适合季度/年度总结汇报：封面 + 概览 + 双图表 + 问题分类与状态矩阵 + 核心处理意见。",
        "builtin": True,
        "layout": _make_preset_layout("charts", {
            "toc": {"enabled": False},
            "device_list": {"enabled": False},
            "anomalies": {"enabled": True, "options": {"show_category_stats": True, "show_info_findings": False, "show_ignored": "hidden"}},
            "device_details": {
                "enabled": True,
                "options": {
                    "scope": "anomalies_only",
                    "show_hw_table": False,
                    "show_pools": False,
                    "show_drives": False,
                    "show_check_items": False,
                    "show_matrix": True,
                    "show_failed": True,
                },
            },
        }),
    },
]


def default_layout() -> dict[str, Any]:
    return copy.deepcopy(BUILTIN_REPORT_PRESETS[0]["layout"])


def normalize_layout(raw: dict[str, Any] | None) -> dict[str, Any]:
    if not isinstance(raw, dict):
        return default_layout()
    raw_mods = raw.get("modules")
    if not isinstance(raw_mods, list):
        return default_layout()

    seen: set[str] = set()
    normalized: list[dict[str, Any]] = []
    for item in raw_mods:
        if not isinstance(item, dict):
            continue
        mid = str(item.get("id") or "").strip()
        if mid not in _DEFAULT_MODULE_MAP or mid in seen:
            continue
        seen.add(mid)
        base = _DEFAULT_MODULE_MAP[mid]
        opts = copy.deepcopy(base["options"])
        if isinstance(item.get("options"), dict):
            for k, v in item["options"].items():
                if k in opts:
                    opts[k] = v
        normalized.append({
            "id": mid,
            "label": base["label"],
            "enabled": bool(item.get("enabled", base["enabled"])),
            "options": opts,
        })

    # Ensure every known module appears so users can always re-enable it later
    for base in DEFAULT_MODULE_SPECS:
        if base["id"] not in seen:
            normalized.append({
                "id": base["id"],
                "label": base["label"],
                "enabled": False,
                "options": copy.deepcopy(base["options"]),
            })

    return {
        "preset_id": str(raw.get("preset_id") or "custom"),
        "modules": normalized,
    }


def list_report_presets() -> list[dict[str, Any]]:
    custom = storage.read_json(config.REPORT_PRESETS_FILE, [])
    custom_list: list[dict[str, Any]] = []
    if isinstance(custom, list):
        for p in custom:
            if isinstance(p, dict) and p.get("id") and p.get("name"):
                custom_list.append({
                    "id": str(p["id"]),
                    "name": str(p["name"]),
                    "description": str(p.get("description") or ""),
                    "builtin": False,
                    "layout": normalize_layout(p.get("layout")),
                })
    return [copy.deepcopy(p) for p in BUILTIN_REPORT_PRESETS] + custom_list


def save_custom_preset(name: str, description: str, layout: dict[str, Any], preset_id: str = "") -> dict[str, Any]:
    config.ensure_base_dirs()
    clean_name = name.strip()
    if not clean_name:
        raise ValueError("模版名称不能为空")
    builtin_ids = {p["id"] for p in BUILTIN_REPORT_PRESETS}
    pid = re.sub(r"[^a-zA-Z0-9_-]", "", (preset_id or "").strip()) or f"custom_{uuid.uuid4().hex[:8]}"
    if pid in builtin_ids:
        pid = f"custom_{uuid.uuid4().hex[:8]}"

    custom = storage.read_json(config.REPORT_PRESETS_FILE, [])
    if not isinstance(custom, list):
        custom = []
    record = {
        "id": pid,
        "name": clean_name,
        "description": description.strip(),
        "builtin": False,
        "layout": normalize_layout(layout),
    }
    replaced = False
    for idx, item in enumerate(custom):
        if isinstance(item, dict) and item.get("id") == pid:
            custom[idx] = record
            replaced = True
            break
    if not replaced:
        custom.append(record)
    storage.write_json_atomic(config.REPORT_PRESETS_FILE, custom, backup=True)
    return record


def delete_custom_preset(preset_id: str) -> None:
    builtin_ids = {p["id"] for p in BUILTIN_REPORT_PRESETS}
    if preset_id in builtin_ids:
        raise ValueError("内置排版模版不可删除")
    custom = storage.read_json(config.REPORT_PRESETS_FILE, [])
    if not isinstance(custom, list):
        custom = []
    remaining = [p for p in custom if isinstance(p, dict) and p.get("id") != preset_id]
    if len(remaining) == len(custom):
        raise FileNotFoundError("自定义排版模版不存在")
    storage.write_json_atomic(config.REPORT_PRESETS_FILE, remaining, backup=True)


# ---------- Customer Persistent Ignore Rules ----------

def load_ignore_rules(customer_name: str) -> list[dict[str, Any]]:
    path = config.customer_ignore_rules_file(customer_name)
    raw = storage.read_json(path, [])
    if not isinstance(raw, list):
        return []
    return [r for r in raw if isinstance(r, dict) and r.get("id") and r.get("keyword")]


def add_ignore_rule(customer_name: str, payload: dict[str, Any], actor: str = "admin") -> dict[str, Any]:
    storage.ensure_customer_exists(customer_name)
    keyword = str(payload.get("keyword") or "").strip()
    if not keyword:
        raise ValueError("匹配关键字不能为空")
    scope = str(payload.get("scope") or "device")
    if scope not in {"device", "customer"}:
        scope = "device"
    ignore_type = str(payload.get("ignore_type") or "ignored")
    if ignore_type not in {"false_positive", "ignored"}:
        ignore_type = "ignored"
    rule = {
        "id": f"ig_{uuid.uuid4().hex[:8]}",
        "scope": scope,
        "device_id": str(payload.get("device_id") or "").strip(),
        "device_name": str(payload.get("device_name") or "").strip(),
        "ip": str(payload.get("ip") or "").strip(),
        "category": str(payload.get("category") or "").strip(),
        "keyword": keyword,
        "ignore_type": ignore_type,
        "reason": str(payload.get("reason") or "").strip(),
        "created_by": actor,
        "created_at": storage.now_iso(),
    }
    rules = load_ignore_rules(customer_name)
    rules.append(rule)
    storage.write_json_atomic(config.customer_ignore_rules_file(customer_name), rules, backup=True)
    return rule


def delete_ignore_rule(customer_name: str, rule_id: str) -> None:
    storage.ensure_customer_exists(customer_name)
    rules = load_ignore_rules(customer_name)
    remaining = [r for r in rules if r.get("id") != rule_id]
    if len(remaining) == len(rules):
        raise FileNotFoundError("忽略规则不存在")
    storage.write_json_atomic(config.customer_ignore_rules_file(customer_name), remaining, backup=True)


def _rule_matches_anomaly(rule: dict[str, Any], anom: dict[str, Any]) -> bool:
    kw = str(rule.get("keyword") or "").strip().lower()
    if not kw:
        return False
    cat = str(rule.get("category") or "").strip().lower()
    if cat and cat != str(anom.get("category") or "").strip().lower():
        return False
    if rule.get("scope") == "device":
        r_ip = str(rule.get("ip") or "").strip()
        r_id = str(rule.get("device_id") or "").strip()
        r_name = str(rule.get("device_name") or "").strip()
        matched_dev = False
        if r_id and r_id == str(anom.get("device_id") or "").strip():
            matched_dev = True
        elif r_ip and r_ip == str(anom.get("ip") or "").strip():
            matched_dev = True
        elif r_name and r_name == str(anom.get("device_name") or "").strip():
            matched_dev = True
        if not matched_dev:
            return False
    hay = f"{anom.get('item', '')} {anom.get('component', '')} {anom.get('detail', '')}".lower()
    return kw in hay


def apply_ignore_rules_to_report(customer_name: str, data: dict[str, Any]) -> int:
    rules = load_ignore_rules(customer_name)
    if not rules:
        return 0
    matched = 0
    for anom in data.get("anomalies") or []:
        if anom.get("ignored"):
            continue
        for r in rules:
            if _rule_matches_anomaly(r, anom):
                anom["ignored"] = True
                anom["ignore_type"] = r.get("ignore_type") or "ignored"
                anom["ignore_reason"] = r.get("reason") or "匹配客户长期忽略规则"
                anom["ignored_by"] = r.get("created_by") or "规则"
                anom["ignored_at"] = storage.now_iso()
                anom["rule_id"] = r["id"]
                matched += 1
                break
    return matched


# ---------- ID Backfill & Dynamic Recalculation ----------

def _stable_anomaly_id(anom: dict[str, Any], idx: int) -> str:
    raw = f"{anom.get('device_id','')}|{anom.get('ip','')}|{anom.get('category','')}|{anom.get('item','')}|{anom.get('component','')}|{anom.get('detail','')}|{idx}"
    return "a_" + hashlib.sha1(raw.encode("utf-8", errors="ignore")).hexdigest()[:10]


def ensure_report_ids_and_recompute(data: dict[str, Any]) -> dict[str, Any]:
    """Normalize layout, stable IDs, recommendation items, and recompute device/global stats."""
    data["layout"] = normalize_layout(data.get("layout"))
    devices = data.get("devices") if isinstance(data.get("devices"), list) else []
    anomalies = data.get("anomalies") if isinstance(data.get("anomalies"), list) else []

    # Build device lookup by id / ip / name
    dev_by_id: dict[str, dict[str, Any]] = {}
    dev_by_ip: dict[str, dict[str, Any]] = {}
    dev_by_name: dict[str, dict[str, Any]] = {}
    for d in devices:
        if "orig_health_status" not in d:
            d["orig_health_status"] = d.get("health_status") or "unknown"
        if d.get("device_id"):
            dev_by_id[str(d["device_id"])] = d
        ip_key = str(d.get("ip") or d.get("bmc_ip") or "").strip()
        if ip_key and ip_key not in dev_by_ip:
            dev_by_ip[ip_key] = d
        nm = str(d.get("device_name") or "").strip()
        if nm and nm not in dev_by_name:
            dev_by_name[nm] = d

    seen_aids: set[str] = set()
    active_anomalies: list[dict[str, Any]] = []
    ignored_anomalies: list[dict[str, Any]] = []
    dev_active_sevs: dict[str, list[str]] = {}
    dev_had_any_anom: set[str] = set()

    for idx, a in enumerate(anomalies):
        if not a.get("id") or a["id"] in seen_aids:
            a["id"] = _stable_anomaly_id(a, idx)
        seen_aids.add(a["id"])
        if "orig_severity" not in a:
            a["orig_severity"] = a.get("severity") or "warning"
        a["ignored"] = bool(a.get("ignored", False))
        a["ignore_type"] = str(a.get("ignore_type") or "") if a["ignored"] else ""
        a["ignore_reason"] = str(a.get("ignore_reason") or "") if a["ignored"] else ""
        a["ignored_by"] = str(a.get("ignored_by") or "") if a["ignored"] else ""
        a["ignored_at"] = str(a.get("ignored_at") or "") if a["ignored"] else ""
        a["rule_id"] = str(a.get("rule_id") or "") if a["ignored"] else ""

        # Link anomaly to owning device
        owner = dev_by_id.get(str(a.get("device_id") or "")) or dev_by_ip.get(str(a.get("ip") or "").strip()) or dev_by_name.get(str(a.get("device_name") or "").strip())
        if owner:
            did = str(owner.get("device_id") or owner.get("ip") or owner.get("device_name"))
            if not a.get("device_id"):
                a["device_id"] = owner.get("device_id", "")
            dev_had_any_anom.add(did)
            if not a["ignored"]:
                dev_active_sevs.setdefault(did, []).append(str(a.get("severity") or "warning"))

        if a["ignored"]:
            ignored_anomalies.append(a)
        else:
            active_anomalies.append(a)

    # Recompute device health from active anomalies (fully reversible when restored!)
    for d in devices:
        did = str(d.get("device_id") or d.get("ip") or d.get("device_name"))
        if did in dev_had_any_anom:
            sevs = dev_active_sevs.get(did) or []
            if "critical" in sevs:
                new_h = "critical"
            elif "warning" in sevs:
                new_h = "warning"
            elif d.get("run_status") in {"failed", "skipped"}:
                new_h = "unknown"
            else:
                new_h = "healthy"
            d["health_status"] = new_h
            d["health_label"] = HEALTH_LABELS.get(new_h, "未知")
            d["list_status"] = "正常" if new_h == "healthy" else "异常"

    # Recompute category stats strictly from ACTIVE anomalies
    counts: dict[str, dict[str, int]] = {}
    for a in active_anomalies:
        cat = str(a.get("category") or "general")
        if cat not in _CATEGORY_TITLES:
            cat = "general"
        b = counts.setdefault(cat, {"critical": 0, "warning": 0})
        if a.get("severity") == "critical":
            b["critical"] += 1
        elif a.get("severity") == "warning":
            b["warning"] += 1
    cat_stats = [
        {
            "key": cat,
            "title": _CATEGORY_TITLES[cat],
            "critical": counts[cat]["critical"],
            "warning": counts[cat]["warning"],
            "total": counts[cat]["critical"] + counts[cat]["warning"],
        }
        for cat in _CATEGORY_ORDER
        if cat in counts
    ]
    data["category_stats"] = cat_stats

    stats = {
        "total": len(devices),
        "healthy": sum(1 for d in devices if d.get("health_status") == "healthy"),
        "warning": sum(1 for d in devices if d.get("health_status") == "warning"),
        "critical": sum(1 for d in devices if d.get("health_status") == "critical"),
        "unknown": sum(1 for d in devices if d.get("health_status") == "unknown"),
        "critical_issues": sum(1 for a in active_anomalies if a.get("severity") == "critical"),
        "warning_issues": sum(1 for a in active_anomalies if a.get("severity") == "warning"),
        "ignored_issues": len(ignored_anomalies),
        "false_positive_issues": sum(1 for a in ignored_anomalies if a.get("ignore_type") == "false_positive"),
    }
    data["stats"] = stats

    if stats["critical"] > 0:
        data["overall_status"] = "存在严重故障（需优先处理）"
    elif stats["warning"] > 0:
        data["overall_status"] = "存在告警项（需关注跟进）"
    elif stats["unknown"] > 0 and stats["healthy"] == 0:
        data["overall_status"] = "部分设备未能完成检查"
    else:
        data["overall_status"] = "整体运行正常"

    # Normalize recommendation items (sync with overall_recommendations)
    rec_items = data.get("recommendation_items")
    if not isinstance(rec_items, list) or (not rec_items and data.get("overall_recommendations")):
        rec_items = [
            {"id": f"r_{i+1}", "text": str(txt).strip(), "ignored": False}
            for i, txt in enumerate(data.get("overall_recommendations") or [])
            if str(txt).strip()
        ]
    norm_recs: list[dict[str, Any]] = []
    for i, item in enumerate(rec_items or []):
        if isinstance(item, str):
            t = item.strip()
            if t:
                norm_recs.append({"id": f"r_{i+1}", "text": t, "ignored": False})
        elif isinstance(item, dict):
            t = str(item.get("text") or "").strip()
            if t:
                norm_recs.append({
                    "id": str(item.get("id") or f"r_{i+1}"),
                    "text": t,
                    "ignored": bool(item.get("ignored", False)),
                })
    data["recommendation_items"] = norm_recs
    data["overall_recommendations"] = [r["text"] for r in norm_recs if not r["ignored"]]
    return data


def _esc_md(val: Any) -> str:
    return str(val if val is not None else "-").replace("|", "\\|").replace("\r", "").replace("\n", " ").strip() or "-"


def _esc_md_cell(val: Any) -> str:
    return str(val if val is not None else "-").replace("|", "\\|").replace("\r", "").replace("\n", "<br>").strip() or "-"


def render_markdown_with_layout(data: dict[str, Any], layout: dict[str, Any] | None = None) -> str:
    """Render modular Markdown report strictly driven by layout modules and ignore states."""
    lay = normalize_layout(layout or data.get("layout"))
    modules = [m for m in lay["modules"] if m.get("enabled")]
    stats = data.get("stats") or {}
    merged = data.get("merged_batches") or []
    devices = data.get("devices") or []
    all_anomalies = data.get("anomalies") or []
    active_anomalies = [a for a in all_anomalies if not a.get("ignored")]
    ignored_anomalies = [a for a in all_anomalies if a.get("ignored")]
    info_items = data.get("info_findings") or []
    cat_stats = data.get("category_stats") or []
    rec_items = [r for r in (data.get("recommendation_items") or []) if not r.get("ignored")]
    matrix_cats = data.get("matrix_categories") or []

    # Pre-number body modules (excluding cover & toc)
    body_titles: list[tuple[int, str, str]] = []
    chapter_no = 0
    for m in modules:
        mid = m["id"]
        if mid in {"cover", "toc"}:
            continue
        chapter_no += 1
        body_titles.append((chapter_no, mid, m["label"]))
    num_by_id = {mid: num for num, mid, _ in body_titles}

    lines: list[str] = []
    for m in modules:
        mid = m["id"]
        opts = m.get("options") or {}

        if mid == "cover":
            lines.extend([
                f"# {data.get('title') or '机房设备巡检报告'}",
                "",
                "| 项目 | 内容 |",
                "| --- | --- |",
                f"| 客户名称 | {_esc_md(data.get('customer_name'))} |",
            ])
            if data.get("org_name"):
                lines.append(f"| 出具单位 | {_esc_md(data.get('org_name'))} |")
            if len(merged) > 1:
                lines.append(f"| 报告类型 | 多批次合并（共 {len(merged)} 批，重复设备以最新结果为准） |")
                lines.append(f"| 合并批次 | {'、'.join(merged)} |")
            elif data.get("time_folder"):
                lines.append(f"| 批次编号 | `{data.get('inspection_date', '')}/{data.get('time_folder', '')}` |")
            lines.extend([
                f"| 巡检日期 | {data.get('inspection_date_display', data.get('inspection_date', ''))} |",
                f"| 巡检人员 | {_esc_md(data.get('inspector_name', ''))} |",
            ])
            if data.get("reviewer_name"):
                lines.append(f"| 复核人员 | {_esc_md(data.get('reviewer_name'))} |")
            lines.extend([
                f"| 总体结论 | {_esc_md(data.get('overall_status', ''))} |",
                "",
            ])

        elif mid == "toc":
            if body_titles:
                lines.extend(["## 目录", ""])
                for num, _id, lbl in body_titles:
                    lines.append(f"- {num}. {lbl}")
                lines.append("")

        elif mid == "overview":
            lines.extend([f"## {num_by_id[mid]}. 巡检概览", ""])
            paras = data.get("overview_paragraphs") or ([data["executive_summary"]] if data.get("executive_summary") else [])
            for para in paras:
                if str(para).strip():
                    lines.extend([str(para).strip(), ""])
            if opts.get("show_kpi_table", True):
                lines.extend([
                    "| 设备总数 | 正常 | 告警 | 严重 | 采集失败 | 严重问题数 | 告警问题数 | 已忽略/误报 |",
                    "| --- | --- | --- | --- | --- | --- | --- | --- |",
                    f"| {stats.get('total', 0)} | {stats.get('healthy', 0)} | {stats.get('warning', 0)} | {stats.get('critical', 0)} | "
                    f"{stats.get('unknown', 0)} | {stats.get('critical_issues', 0)} | {stats.get('warning_issues', 0)} | {stats.get('ignored_issues', 0)} |",
                    "",
                ])

        elif mid == "charts":
            lines.extend([f"## {num_by_id[mid]}. 统计图表", ""])
            if opts.get("show_status_chart", True):
                lines.extend([
                    f"- **图 1 设备健康状态分布**：正常 {stats.get('healthy', 0)} 台 / 告警 {stats.get('warning', 0)} 台 / 严重 {stats.get('critical', 0)} 台 / 采集失败 {stats.get('unknown', 0)} 台。",
                ])
            if opts.get("show_category_chart", True):
                if cat_stats:
                    seg = "、".join(f"{c['title']} {c['total']} 项（严重 {c['critical']} / 告警 {c['warning']}）" for c in cat_stats)
                    lines.append(f"- **图 2 问题分类统计**：{seg}。")
                else:
                    lines.append("- **图 2 问题分类统计**：无严重或告警问题。")
            lines.extend(["", "> *注：Word (.docx) 导出时将在此章节自动渲染高清低饱和柱状图。*", ""])

        elif mid == "device_list":
            lines.extend([f"## {num_by_id[mid]}. 设备列表", ""])
            scope = opts.get("scope", "all")
            target_devs = [d for d in devices if d.get("health_status") != "healthy"] if scope == "anomalies_only" else devices
            if not target_devs:
                lines.extend(["无符合条件的设备。", ""])
            else:
                cols = [("序号", lambda i, d: str(i)), ("设备名称", lambda i, d: _esc_md(d.get("device_name"))), ("管理 IP", lambda i, d: _esc_md(d.get("ip") or d.get("bmc_ip"))), ("类型", lambda i, d: _esc_md(d.get("device_type_label")))]
                if opts.get("show_location"):
                    cols.append(("位置/分组", lambda i, d: _esc_md(d.get("location"))))
                if opts.get("show_model", True):
                    cols.append(("型号", lambda i, d: _esc_md(d.get("model"))))
                if opts.get("show_serial", True):
                    cols.append(("序列号", lambda i, d: _esc_md(d.get("serial_number"))))
                if opts.get("show_status", True):
                    cols.append(("状态", lambda i, d: "正常" if d.get("health_status") == "healthy" else "异常"))
                lines.append("| " + " | ".join(c[0] for c in cols) + " |")
                lines.append("| " + " | ".join("---" for _ in cols) + " |")
                for idx, d in enumerate(target_devs, start=1):
                    lines.append("| " + " | ".join(fn(idx, d) for _, fn in cols) + " |")
                lines.append("")

        elif mid == "anomalies":
            lines.extend([f"## {num_by_id[mid]}. 告警列表", ""])
            if not active_anomalies:
                lines.extend(["本次巡检未发现活跃的严重或告警级别问题。", ""])
            else:
                lines.extend([
                    "| 序号 | 级别 | 设备 / IP | 巡检项 | 部件 | 问题描述 | 处理建议 |",
                    "| --- | --- | --- | --- | --- | --- | --- |",
                ])
                for idx, a in enumerate(active_anomalies[:120], start=1):
                    lines.append(
                        f"| {idx} | {_esc_md(a.get('severity_label', '告警'))} | {_esc_md(a.get('device_name'))}<br>{_esc_md(a.get('ip'))} | "
                        f"{_esc_md(a.get('category_title', a.get('item')))} | {_esc_md(a.get('component', '-'))} | "
                        f"{_esc_md_cell(a.get('detail'))} | {_esc_md_cell(a.get('suggestion', '-'))} |"
                    )
                lines.append("")

            if opts.get("show_category_stats", True) and cat_stats:
                lines.extend([
                    "**问题分类统计**",
                    "",
                    "| 巡检项 | 严重 | 告警 | 合计 |",
                    "| --- | --- | --- | --- |",
                ])
                for c in cat_stats:
                    lines.append(f"| {c['title']} | {c['critical']} | {c['warning']} | {c['total']} |")
                lines.append("")

            if opts.get("show_info_findings", True) and info_items:
                lines.extend([
                    "**需关注的历史日志 / 提示项（当前整机健康 OK，不计入异常统计）**",
                    "",
                    "| 序号 | 级别 | 设备 / IP | 巡检项 | 部件 | 事件说明 | 建议 |",
                    "| --- | --- | --- | --- | --- | --- | --- |",
                ])
                for idx, f in enumerate(info_items[:60], start=1):
                    lines.append(
                        f"| {idx} | 关注 | {_esc_md(f.get('device_name'))}<br>{_esc_md(f.get('ip'))} | "
                        f"{_esc_md(f.get('category_title', '-'))} | {_esc_md(f.get('component', '-'))} | "
                        f"{_esc_md_cell(f.get('detail'))} | {_esc_md_cell(f.get('suggestion', '-'))} |"
                    )
                lines.append("")

            if opts.get("show_ignored", "appendix") == "appendix" and ignored_anomalies:
                lines.extend([
                    "**已确认忽略 / 误报项说明（不计入异常统计）**",
                    "",
                    "| 序号 | 标记类型 | 原级别 | 设备 / IP | 告警内容 | 忽略原因说明 |",
                    "| --- | --- | --- | --- | --- | --- |",
                ])
                for idx, a in enumerate(ignored_anomalies, start=1):
                    t_lbl = "误报" if a.get("ignore_type") == "false_positive" else "已忽略"
                    lines.append(
                        f"| {idx} | {t_lbl} | {_esc_md(a.get('severity_label', '告警'))} | "
                        f"{_esc_md(a.get('device_name'))}<br>{_esc_md(a.get('ip'))} | "
                        f"{_esc_md_cell(a.get('detail'))} | {_esc_md_cell(a.get('ignore_reason') or '人工确认豁免')} |"
                    )
                lines.append("")

        elif mid == "recommendations":
            lines.extend([f"## {num_by_id[mid]}. 处理意见", ""])
            if not rec_items:
                lines.extend(["各设备运行状态平稳，建议保持常规巡检周期并持续跟踪硬件健康与固件版本。", ""])
            else:
                for idx, r in enumerate(rec_items, start=1):
                    lines.append(f"{idx}. {r['text']}")
                lines.append("")

        elif mid == "device_details":
            lines.extend([f"## {num_by_id[mid]}. 设备详细信息", ""])
            scope = opts.get("scope", "all")
            target_devs = [d for d in devices if d.get("health_status") != "healthy"] if scope == "anomalies_only" else devices
            any_dev_table = any(opts.get(k, True) for k in ("show_hw_table", "show_pools", "show_drives", "show_check_items"))
            if any_dev_table:
                if not target_devs:
                    lines.extend(["当前筛选条件下无设备明细。", ""])
                for idx, d in enumerate(target_devs, start=1):
                    hw = d.get("hardware_info") or {}
                    list_st = "正常" if d.get("health_status") == "healthy" else "异常"
                    vendor_model = f"{d.get('vendor', '')} {d.get('model', '')}".strip()
                    lines.extend([f"### {num_by_id[mid]}.{idx} {_esc_md(d.get('device_name'))}（{_esc_md(d.get('ip') or d.get('bmc_ip'))}）— {list_st}", ""])
                    if opts.get("show_hw_table", True):
                        lines.extend([
                            "**基本与硬件配置**",
                            "",
                            "| 配置项 | 内容 | 配置项 | 内容 |",
                            "| --- | --- | --- | --- |",
                            f"| 设备名称 | {_esc_md(d.get('device_name'))} | 管理 IP | {_esc_md(d.get('ip') or d.get('bmc_ip'))} |",
                            f"| 设备类型 | {_esc_md(d.get('device_type_label'))} | 总体结论 | {_esc_md(d.get('health_label'))} |",
                            f"| 厂商 / 型号 | {_esc_md(vendor_model)} | 序列号 / 服务编号 | {_esc_md(d.get('serial_number'))} |",
                            f"| 机房位置 | {_esc_md(d.get('location'))} | 主机名 | {_esc_md(hw.get('hostname'))} |",
                            f"| BIOS 版本 | {_esc_md(hw.get('bios_version'))} | BMC 固件 | {_esc_md(hw.get('bmc_version'))} |",
                            f"| 电源状态 | {_esc_md(hw.get('power_state'))} | 功耗 | {_esc_md(hw.get('power_watts'))} |",
                            f"| CPU 配置 | {_esc_md(hw.get('cpu_summary'))} | 内存容量 | {_esc_md(hw.get('memory_summary'))} |",
                            f"| RAID 卡型号 | {_esc_md(hw.get('raid_summary'))} | 磁盘汇总 | {_esc_md(hw.get('disk_summary'))} |",
                            "",
                        ])
                    if opts.get("show_pools", True) and d.get("pools"):
                        lines.extend([
                            "**存储池 / RAID 组明细**",
                            "",
                            "| 池 / RAID 组名称 | 类型 / RAID | 总容量 | 已用 | 剩余 | 使用率 | 订阅/缩减比 | 状态 |",
                            "| --- | --- | --- | --- | --- | --- | --- | --- |",
                        ])
                        for pl in d["pools"]:
                            lines.append(
                                f"| {_esc_md(pl.get('name'))} | {_esc_md(pl.get('raid'))} | {_esc_md(pl.get('total'))} | "
                                f"{_esc_md(pl.get('used'))} | {_esc_md(pl.get('free'))} | {_esc_md(pl.get('used_pct'))} | "
                                f"{_esc_md(pl.get('sub_or_drr'))} | {_esc_md(pl.get('status'))} |"
                            )
                        lines.append("")
                    if opts.get("show_drives", True) and d.get("drives"):
                        lines.extend([
                            "**硬盘列表**",
                            "",
                            "| 槽位 / 名称 | 类型 | 容量 | 型号 / 序列号 | 状态 | 预故障 | SSD 健康度 |",
                            "| --- | --- | --- | --- | --- | --- | --- |",
                        ])
                        for dr in d["drives"]:
                            lines.append(
                                f"| {_esc_md(dr.get('name'))} | {_esc_md(dr.get('media_proto'))} | {_esc_md(dr.get('capacity'))} | "
                                f"{_esc_md(dr.get('model_sn'))} | {_esc_md(dr.get('status'))} | {_esc_md(dr.get('predicted'))} | {_esc_md(dr.get('ssd_health'))} |"
                            )
                        lines.append("")
                    if opts.get("show_check_items", True) and d.get("check_items"):
                        lines.extend([
                            "**巡检内容与结果**",
                            "",
                            "| 巡检项 | 巡检内容 | 结果 | 异常说明与处理建议 |",
                            "| --- | --- | --- | --- |",
                        ])
                        for ci in d["check_items"]:
                            detail = _esc_md_cell(ci.get("issue_text"))
                            if ci.get("suggest_text") and ci["suggest_text"] != "-":
                                detail = f"{detail}<br>处理建议：{_esc_md_cell(ci['suggest_text'])}"
                            lines.append(f"| {_esc_md(ci.get('title'))} | {_esc_md(ci.get('content'))} | {_esc_md(ci.get('status_label'))} | {detail} |")
                        lines.append("")

            if opts.get("show_matrix", True) and matrix_cats and devices:
                lines.extend(["**巡检项状态矩阵**", ""])
                lines.append("| 管理 IP | " + " | ".join(c["title"] for c in matrix_cats) + " |")
                lines.append("| --- | " + " | ".join("---" for _ in matrix_cats) + " |")
                for d in devices:
                    st_map = {ci["key"]: ci["status_label"] for ci in (d.get("check_items") or [])}
                    lines.append("| " + _esc_md(d.get("ip") or d.get("bmc_ip")) + " | " + " | ".join(st_map.get(c["key"], "-") for c in matrix_cats) + " |")
                lines.extend(["", "> 说明：通过=正常，关注=历史已恢复/提示项，告警=存在告警，严重=存在严重问题，失败=采集失败，-=不支持或跳过。", ""])

            failed_devs = [d for d in devices if d.get("run_status") in {"failed", "skipped"}]
            if opts.get("show_failed", True) and failed_devs:
                lines.extend([
                    "**采集失败明细**",
                    "",
                    "| 设备 | 失败原因 |",
                    "| --- | --- |",
                ])
                for d in failed_devs:
                    reason = d.get("run_error") or d.get("summary") or "未完成数据采集"
                    lines.append(f"| {_esc_md(d.get('device_name'))} ({_esc_md(d.get('ip') or d.get('bmc_ip'))}) | {_esc_md_cell(reason)} |")
                lines.append("")

    lines.extend([
        "---",
        "",
        f"巡检人：{_esc_md(data.get('inspector_name') or '________________')}　复核人：{_esc_md(data.get('reviewer_name') or '________________')}　日期：{data.get('inspection_date', '')}",
        "",
    ])
    if len(merged) > 1:
        lines.append(f"*注：本报告由批次 {'、'.join(merged)} 合并生成，重复设备以最新巡检结果为准。*")
    elif data.get("log_dir"):
        lines.append(f"*注：单台原始数据归档于 `{data.get('log_dir', '')}/` 目录下。*")
    return "\n".join(lines) + "\n"
