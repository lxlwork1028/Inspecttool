"""Excel template generation, device batch import, and device/asset export."""

from __future__ import annotations

import io
import ipaddress
import re
from datetime import datetime
from pathlib import Path
from typing import Any

from openpyxl import Workbook, load_workbook
from openpyxl.chart import BarChart, Reference
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.datavalidation import DataValidation

from app.config import EXCEL_TEMPLATE_FILE
from app.models import DEVICE_TYPE_LABELS, HEALTH_LABELS, VENDOR_OPTIONS, default_protocols_for_type

TYPE_FROM_CN = {
    "服务器": "server",
    "server": "server",
    "存储": "storage",
    "存储设备": "storage",
    "storage": "storage",
    "交换机": "switch",
    "switch": "switch",
    "虚拟化": "virtualization",
    "超融合": "virtualization",
    "虚拟化/超融合": "virtualization",
    "virtualization": "virtualization",
    "其他": "other",
    "其他设备": "other",
    "other": "other",
}

DEVICE_COLUMNS: list[tuple[str, str, int]] = [
    ("name", "设备名称*", 22),
    ("bmc_ip", "BMC/带外IP", 18),
    ("device_type", "设备类型*", 14),
    ("vendor", "厂家", 16),
    ("model", "型号", 20),
    ("serial_number", "序列号(SN)", 22),
    ("role", "业务角色", 16),
    ("location", "机房/机柜位置", 18),
    ("preferred_protocols", "首选协议(逗号分隔)", 22),
    ("redfish_port", "Redfish端口", 13),
    ("redfish_user", "Redfish用户名", 16),
    ("redfish_password", "Redfish密码", 16),
    ("ipmi_port", "IPMI端口", 12),
    ("ipmi_user", "IPMI用户名", 15),
    ("ipmi_password", "IPMI密码", 15),
    ("ssh_port", "SSH端口", 11),
    ("ssh_user", "SSH用户名", 14),
    ("ssh_password", "SSH密码", 14),
    ("ssh_enable_password", "Enable密码", 14),
    ("default_tool_id", "指定巡检指令集ID", 24),
    ("tags", "标签(逗号分隔)", 18),
    ("notes", "备注", 24),
]

ASSET_COLUMNS: list[tuple[str, str, int]] = [
    ("name", "设备名称", 22),
    ("ip", "管理IP", 18),
    ("bmc_ip", "BMC/带外IP", 18),
    ("device_type", "设备类型", 12),
    ("vendor", "厂家", 16),
    ("model", "型号", 22),
    ("serial_number", "序列号(SN)", 22),
    ("hostname", "主机名", 20),
    ("bios_version", "BIOS版本", 18),
    ("bmc_version", "BMC/iDRAC/iLO版本", 20),
    ("os_or_firmware", "系统/固件/SKU", 22),
    ("cpu_summary", "CPU配置", 28),
    ("memory_summary", "内存配置", 16),
    ("disk_summary", "硬盘配置", 26),
    ("nic_summary", "网卡信息", 18),
    ("power_state", "电源状态", 12),
    ("health_status", "健康状态", 12),
    ("location", "机房/机柜位置", 20),
    ("role", "业务角色", 16),
    ("source_protocol", "采集协议", 18),
    ("collected_at", "采集时间", 20),
]

_HEADER_FILL = PatternFill("solid", fgColor="1E3A5F")
_HEADER_FONT = Font(name="Microsoft YaHei", size=10, bold=True, color="FFFFFF")
_CELL_FONT = Font(name="Microsoft YaHei", size=10, color="1F2937")
_EXAMPLE_FILL = PatternFill("solid", fgColor="F1F5F9")
_THIN_SIDE = Side(style="thin", color="CBD5E1")
_BORDER = Border(left=_THIN_SIDE, right=_THIN_SIDE, top=_THIN_SIDE, bottom=_THIN_SIDE)


def _style_header(ws: Any, headers: list[tuple[str, str, int]]) -> None:
    ws.row_dimensions[1].height = 28
    for idx, (_, label, width) in enumerate(headers, start=1):
        cell = ws.cell(row=1, column=idx, value=label)
        cell.fill = _HEADER_FILL
        cell.font = _HEADER_FONT
        cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
        cell.border = _BORDER
        ws.column_dimensions[get_column_letter(idx)].width = width
    ws.freeze_panes = "A2"


def generate_device_template(output_path: Path | None = None) -> Path:
    """Create a polished Excel device import template with dropdowns and guide sheet."""
    target = output_path or EXCEL_TEMPLATE_FILE
    target.parent.mkdir(parents=True, exist_ok=True)
    wb = Workbook()
    ws = wb.active
    ws.title = "设备清单"
    _style_header(ws, DEVICE_COLUMNS)

    examples = [
        [
            "SRV-WEB-01", "10.10.100.11", "服务器", "Dell", "PowerEdge R750", "",
            "核心业务", "A机房-R01-U04", "redfish,ipmi",
            443, "root", "", 623, "root", "", 22, "", "", "", "server_dell_idrac", "生产,核心", "示例行，导入前请修改或删除",
        ],
        [
            "STO-OCEAN-01", "10.10.2.10", "存储设备", "华为/超聚变", "OceanStor 5310", "",
            "主存储", "A机房-R03-U10", "ssh,redfish",
            443, "admin", "", 623, "", "", 22, "admin", "", "", "storage_huawei_oceanstor", "生产,存储", "示例行",
        ],
        [
            "SW-CORE-01", "10.10.3.1", "交换机", "H3C", "S7506E-X", "",
            "核心交换", "A机房-N01-U20", "ssh",
            443, "", "", 623, "", "", 22, "admin", "", "", "switch_h3c_comware", "网络,核心", "示例行（带外/管理地址可留空后在界面补填）",
        ],
    ]
    for r_idx, row in enumerate(examples, start=2):
        ws.row_dimensions[r_idx].height = 22
        for c_idx, val in enumerate(row, start=1):
            cell = ws.cell(row=r_idx, column=c_idx, value=val)
            cell.font = _CELL_FONT
            cell.fill = _EXAMPLE_FILL
            cell.border = _BORDER
            cell.alignment = Alignment(vertical="center")

    # Add dropdown validations for device_type and vendor
    dv_type = DataValidation(type="list", formula1='"服务器,存储设备,交换机,虚拟化/超融合,其他设备"', allow_blank=False)
    ws.add_data_validation(dv_type)
    dv_type.add("C2:C500")

    vendor_list = ",".join(VENDOR_OPTIONS)
    dv_vendor = DataValidation(type="list", formula1=f'"{vendor_list}"', allow_blank=True)
    ws.add_data_validation(dv_vendor)
    dv_vendor.add("D2:D500")

    # Instruction sheet
    guide = wb.create_sheet("填写说明")
    guide.column_dimensions["A"].width = 24
    guide.column_dimensions["B"].width = 72
    notes = [
        ("字段说明", "要求与示例"),
        ("设备名称*", "必填，建议包含业务/角色与编号，如 SRV-DB-01。"),
        ("BMC/带外IP", "选填（已取消必填「业务/管理IP*」列）。填写设备带外/管理地址；暂时不知道可留空直接导入，后续在「设备与资产」界面补填即可。"),
        ("设备类型*", "下拉选择：服务器 / 存储设备 / 交换机 / 虚拟化/超融合 / 其他设备。"),
        ("厂家", "下拉选择常见厂家（Dell / HPE / 华为/超聚变 / 浪潮 / H3C / 联想 / Cisco / 锐捷 / Brocade / VMware / VxRail / 通用）。"),
        ("首选协议", "留空按默认策略：服务器优先 redfish,ipmi；存储设备优先 ssh,redfish；光/网络交换机优先 ssh。"),
        ("账号与密码", "交换机/存储仅填写 Redfish 或 IPMI 账号密码时，导入会自动复制为 SSH 凭据。密码留空不会覆盖系统内已有密码。"),
        ("指定巡检指令集ID", "留空时将根据设备类型与厂家自动匹配 /data/inspect/tools/ 下的指令集。"),
        ("旧版模版兼容", "仍支持导入包含「业务/管理IP*」列的旧版 Excel 清单，会自动兼容识别。"),
    ]
    for r_idx, (k, v) in enumerate(notes, start=1):
        c1 = guide.cell(row=r_idx, column=1, value=k)
        c2 = guide.cell(row=r_idx, column=2, value=v)
        c1.font = _HEADER_FONT if r_idx == 1 else Font(name="Microsoft YaHei", size=10, bold=True)
        c2.font = _HEADER_FONT if r_idx == 1 else _CELL_FONT
        if r_idx == 1:
            c1.fill = _HEADER_FILL
            c2.fill = _HEADER_FILL
        c1.border = _BORDER
        c2.border = _BORDER
        guide.row_dimensions[r_idx].height = 24

    wb.save(target)
    return target


_IPV4_RE = re.compile(r"\b(\d{1,3}(?:\.\d{1,3}){3})\b")


def _clean_ip_field(raw: str) -> tuple[str, str]:
    """Extract the first IPv4 from messy cells like '10.0.0.2/3' or '10.0.0.9 telnet'; return (ip, leftover_note)."""
    text = str(raw or "").strip()
    if not text:
        return "", ""
    m = _IPV4_RE.search(text)
    if not m:
        return text, ""
    ip = m.group(1)
    leftover = text.replace(ip, "", 1).strip(" ,;/，；")
    m_alt = re.fullmatch(r"(\d{1,3})", leftover)
    if m_alt:
        leftover = f"备用地址 {ip.rsplit('.', 1)[0]}.{m_alt.group(1)}"
    return ip, leftover


def normalize_imported_devices(items: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], list[str]]:
    """Smart-fix common filling mistakes and return (devices, warnings).

    - 已不再强制要求「业务/管理IP」，BMC/带外IP 也可留空直接导入（后续可在界面补填）。
    - IP 单元格含多余文字（如 "10.0.0.2/3"、"10.0.0.9 telnet"）时提取第一个 IPv4，其余内容写入备注。
    - 交换机/存储/虚拟化只在 Redfish/IPMI 列填写了账号密码而 SSH 账号为空时，自动复制为 SSH 账号密码。
    - 完全空白行跳过；只要填了设备名称/型号/SN 的行全部保留导入。
    """
    devices: list[dict[str, Any]] = []
    warnings: list[str] = []
    no_ip: list[str] = []
    legacy_ip_mapped = 0
    copied_cred: list[str] = []
    telnet_only: list[str] = []
    for item in items:
        dev = dict(item)
        name = str(dev.get("name") or "").strip()
        dtype = str(dev.get("device_type") or "server")
        notes_extra: list[str] = []

        ip, ip_left = _clean_ip_field(dev.get("ip", ""))
        bmc, bmc_left = _clean_ip_field(dev.get("bmc_ip", ""))
        for left in (ip_left, bmc_left):
            if left:
                notes_extra.append(f"地址备注: {left}")
                if "telnet" in left.lower():
                    telnet_only.append(name or bmc or ip)

        # Legacy sheets filled 业务/管理IP only -> preserve as bmc_ip too so unified column has it
        if ip and not bmc:
            bmc = ip
            legacy_ip_mapped += 1
        elif bmc and not ip:
            ip = ""

        if not name and not ip and not bmc and not dev.get("model") and not dev.get("serial_number"):
            continue

        if not ip and not bmc:
            no_ip.append(name or str(dev.get("model") or dev.get("serial_number") or "(未命名)"))

        dev["ip"] = ip
        dev["bmc_ip"] = bmc
        if not dev.get("name"):
            dev["name"] = bmc or ip or str(dev.get("model") or dev.get("serial_number") or "未命名设备")

        if dtype in {"switch", "storage", "virtualization"} and not str(dev.get("ssh_user") or "").strip():
            src_user = str(dev.get("redfish_user") or dev.get("ipmi_user") or "").strip()
            src_pwd = str(dev.get("redfish_password") or dev.get("ipmi_password") or "")
            if src_user:
                dev["ssh_user"] = src_user
                if src_pwd and not dev.get("ssh_password"):
                    dev["ssh_password"] = src_pwd
                copied_cred.append(dev["name"])

        if notes_extra:
            dev["notes"] = (str(dev.get("notes") or "") + " | " + "；".join(notes_extra)).strip(" |")
        if not dev.get("preferred_protocols"):
            dev["preferred_protocols"] = default_protocols_for_type(dtype)
        devices.append(dev)

    if legacy_ip_mapped:
        warnings.append(f"检测到旧版「业务/管理IP」列，已自动归并 {legacy_ip_mapped} 台设备地址至「BMC/带外IP」。")
    if copied_cred:
        warnings.append(f"{len(copied_cred)} 台交换机/存储仅在 Redfish/IPMI 列填写了账号，已自动复制为 SSH 账号密码（这类设备优先走 SSH 巡检）。")
    if telnet_only:
        warnings.append(f"以下设备标注为 telnet 管理，本工具仅支持 SSH，请确认已开启 SSH：{'、'.join(telnet_only)}")
    if no_ip:
        warnings.append(f"{len(no_ip)} 台设备暂未填写 IP，已按空地址导入，可在「设备与资产」界面中随时补填：{'、'.join(no_ip)}")
    return devices, warnings


def parse_devices_excel(content: bytes) -> list[dict[str, Any]]:
    """Parse uploaded Excel file into normalized device dicts."""
    devices, _ = parse_devices_excel_with_report(content)
    return devices


MAX_EXCEL_BYTES = 15 * 1024 * 1024  # 15 MiB (L9)
MAX_EXCEL_ROWS = 5000  # Row guard (L9)


def _is_valid_ip(value: str) -> bool:
    try:
        ipaddress.ip_address(value)
        return True
    except ValueError:
        return False


def parse_devices_excel_with_report(content: bytes) -> tuple[list[dict[str, Any]], list[str]]:
    """Parse uploaded Excel file with size/row caps and per-row validation warnings (L8, L9)."""
    if len(content) > MAX_EXCEL_BYTES:
        raise ValueError("Excel 文件超过 15 MB 大小上限")
    wb = load_workbook(io.BytesIO(content), data_only=True)
    ws = wb["设备清单"] if "设备清单" in wb.sheetnames else wb.active
    rows = list(ws.iter_rows(values_only=True))
    if not rows:
        raise ValueError("Excel 文件为空")
    if len(rows) - 1 > MAX_EXCEL_ROWS:
        raise ValueError(f"Excel 数据行超过上限 {MAX_EXCEL_ROWS} 行，请拆分后分批导入")

    header_row = [str(x or "").strip() for x in rows[0]]
    label_to_key = {label.replace("*", "").strip(): key for key, label, _ in DEVICE_COLUMNS}
    # Legacy aliases and raw field keys
    label_to_key.update({
        "业务/管理IP": "ip",
        "管理IP": "ip",
        "IP": "ip",
        "ip": "ip",
        "BMC IP": "bmc_ip",
        "带外IP": "bmc_ip",
        "管理/带外IP": "bmc_ip",
        "BMC/带外IP": "bmc_ip",
        "bmc_ip": "bmc_ip",
    })
    for key, _, _ in DEVICE_COLUMNS:
        label_to_key[key] = key

    col_map: dict[int, str] = {}
    for idx, h in enumerate(header_row):
        clean_h = h.replace("*", "").strip()
        if clean_h in label_to_key:
            col_map[idx] = label_to_key[clean_h]
        elif ("BMC" in clean_h.upper() or "带外" in clean_h) and "bmc_ip" not in col_map.values():
            col_map[idx] = "bmc_ip"
        elif "IP" in clean_h.upper() and "ip" not in col_map.values():
            col_map[idx] = "ip"

    if not ({"name", "bmc_ip", "ip"} & set(col_map.values())):
        raise ValueError("未在表头中找到「设备名称*」或「BMC/带外IP」列，请使用系统提供的新版 Excel 模版")

    row_warnings: list[str] = []
    raw_items: list[dict[str, Any]] = []
    for row_num, row in enumerate(rows[1:], start=2):
        if not row or all(v is None or str(v).strip() == "" for v in row):
            continue
        item: dict[str, Any] = {}
        for idx, key in col_map.items():
            if idx >= len(row):
                continue
            val = row[idx]
            if val is None:
                continue
            text = str(val).strip()
            if not text:
                continue
            if key == "device_type":
                mapped = TYPE_FROM_CN.get(text, TYPE_FROM_CN.get(text.lower()))
                if mapped is None:
                    row_warnings.append(f"第 {row_num} 行：无法识别设备类型「{text}」，已默认设为服务器")
                    item[key] = "server"
                else:
                    item[key] = mapped
            elif key in {"redfish_port", "ipmi_port", "ssh_port"}:
                try:
                    p = int(float(text))
                    if 1 <= p <= 65535:
                        item[key] = p
                    else:
                        row_warnings.append(f"第 {row_num} 行：{key} 端口 {p} 超出 1-65535 范围，已忽略并使用默认值")
                except ValueError:
                    row_warnings.append(f"第 {row_num} 行：{key} 端口「{text}」格式无效，已忽略并使用默认值")
            elif key == "preferred_protocols":
                protos = [p.strip().lower() for p in text.replace("，", ",").split(",") if p.strip().lower() in {"api", "redfish", "ipmi", "ssh"}]
                if protos:
                    item[key] = protos
            elif key == "tags":
                item[key] = [t.strip() for t in text.replace("，", ",").split(",") if t.strip()]
            else:
                item[key] = text
        if item:
            item.setdefault("device_type", "server")
            # Validate extracted IP addresses (L8)
            for ip_key, ip_lbl in (("ip", "管理IP"), ("bmc_ip", "BMC/带外IP")):
                if item.get(ip_key):
                    cand, _ = _clean_ip_field(str(item[ip_key]))
                    if cand and not _is_valid_ip(cand):
                        row_warnings.append(f"第 {row_num} 行：{ip_lbl}「{cand}」不是合法的 IPv4/IPv6 地址，请核查")
            raw_items.append(item)
    devices, norm_warnings = normalize_imported_devices(raw_items)
    return devices, [*row_warnings[:50], *norm_warnings]


def export_devices_excel_bytes(devices: list[dict[str, Any]], include_passwords: bool = True) -> bytes:
    wb = Workbook()
    ws = wb.active
    ws.title = "设备清单"
    _style_header(ws, DEVICE_COLUMNS)
    for r_idx, dev in enumerate(devices, start=2):
        ws.row_dimensions[r_idx].height = 22
        for c_idx, (key, _, _) in enumerate(DEVICE_COLUMNS, start=1):
            val = dev.get(key, "")
            if key == "bmc_ip" and not val:
                val = dev.get("ip", "")
            elif key == "device_type":
                val = DEVICE_TYPE_LABELS.get(str(val), str(val))
            elif key == "preferred_protocols" and isinstance(val, list):
                val = ",".join(val)
            elif key == "tags" and isinstance(val, list):
                val = ",".join(val)
            elif key.endswith("password") and not include_passwords:
                val = ""
            cell = ws.cell(row=r_idx, column=c_idx, value=val)
            cell.font = _CELL_FONT
            cell.border = _BORDER
            cell.alignment = Alignment(vertical="center")
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


_ASSET_LIST_COLUMNS: list[tuple[str, str, int]] = [
    ("seq", "序号", 7),
    ("name", "设备名称（点击看详情）", 24),
    ("collected_state", "采集状态", 11),
    ("asset_source", "采集来源", 11),
    ("ip", "管理IP", 16),
    ("bmc_ip", "BMC/带外IP", 16),
    ("device_type", "设备类型", 13),
    ("vendor", "厂家", 14),
    ("model", "型号", 20),
    ("serial_number", "整机序列号(SN)", 22),
    ("hostname", "主机名", 18),
    ("bios_version", "BIOS版本", 16),
    ("bmc_version", "BMC/固件版本", 18),
    ("cpu_summary", "CPU配置", 26),
    ("memory_summary", "内存配置", 16),
    ("disk_summary", "硬盘配置", 24),
    ("nic_summary", "网卡信息", 15),
    ("power_state", "电源状态", 10),
    ("health_status", "健康状态", 10),
    ("comp_count", "部件数", 9),
    ("pn_count", "含PN数", 9),
    ("sn_count", "含SN数", 9),
    ("location", "机房/机柜位置", 18),
    ("role", "业务角色", 15),
    ("source_protocol", "采集协议", 18),
    ("collected_at", "采集时间", 20),
]

_COMPONENT_COLUMNS: list[tuple[str, str, int]] = [
    ("seq", "序号", 7),
    ("category", "部件类别", 16),
    ("slot", "槽位/位置", 16),
    ("name", "部件名称", 24),
    ("manufacturer", "厂商", 16),
    ("model", "型号", 22),
    ("part_number", "PN 号 (Part Number)", 22),
    ("serial_number", "SN 号 (Serial Number)", 24),
    ("spec", "规格/容量/速率", 22),
    ("firmware", "固件版本", 16),
    ("status", "状态", 10),
]

_INVALID_SHEET_RE = re.compile(r"[\[\]:*?/\\]+")


def _safe_unique_sheet_name(raw_name: str, used: set[str], fallback: str = "设备") -> str:
    cleaned = _INVALID_SHEET_RE.sub("_", str(raw_name or "").strip()).strip(" '")
    if not cleaned:
        cleaned = fallback
    base = cleaned[:31].rstrip(" '") or fallback
    if base.lower() not in used:
        used.add(base.lower())
        return base
    for n in range(2, 10000):
        suffix = f"_{n}"
        cand = (cleaned[: 31 - len(suffix)].rstrip(" '") or fallback) + suffix
        if cand.lower() not in used:
            used.add(cand.lower())
            return cand
    cand = f"{fallback}_{len(used) + 1}"[:31]
    used.add(cand.lower())
    return cand


def _quote_sheet_ref(name: str) -> str:
    return "'" + name.replace("'", "''") + "'!A1"


def _is_device_collected(dev: dict[str, Any]) -> bool:
    ai = dev.get("asset_info")
    return isinstance(ai, dict) and bool(ai.get("collected_at") or ai.get("components"))


def export_assets_excel_bytes(customer_name: str, devices: list[dict[str, Any]]) -> bytes:
    """Export multi-sheet hardware asset ledger: 总览 + 列表 + one detail sheet per device (PN/SN)."""
    wb = Workbook()
    ws_ov = wb.active
    ws_ov.title = "总览"
    ws_list = wb.create_sheet("列表")

    # Palette
    navy_fill = PatternFill("solid", fgColor="1E3A5F")
    sub_fill = PatternFill("solid", fgColor="EFF6FF")
    zebra_fill = PatternFill("solid", fgColor="F8FAFC")
    ok_fill = PatternFill("solid", fgColor="DCFCE7")
    warn_fill = PatternFill("solid", fgColor="FEF3C7")
    crit_fill = PatternFill("solid", fgColor="FEE2E2")
    muted_fill = PatternFill("solid", fgColor="F1F5F9")
    kv_label_fill = PatternFill("solid", fgColor="E2E8F0")
    link_font = Font(name="Microsoft YaHei", size=10, color="1D4ED8", underline="single")
    section_font = Font(name="Microsoft YaHei", size=11, bold=True, color="1E3A5F")
    kpi_num_font = Font(name="Microsoft YaHei", size=18, bold=True, color="1E3A5F")
    kpi_lbl_font = Font(name="Microsoft YaHei", size=9, color="475569")
    title_font = Font(name="Microsoft YaHei", size=15, bold=True, color="FFFFFF")

    used_names: set[str] = {"总览", "列表"}
    dev_sheet_names: list[str] = []
    type_stats: dict[str, list[int]] = {}
    vendor_stats: dict[str, list[int]] = {}
    source_stats: dict[str, int] = {"在线采集": 0, "离线导入": 0, "未采集": 0}
    comp_stats: dict[str, list[int]] = {}  # cat -> [total, has_pn, has_sn]
    collected_cnt = 0
    total_comps = 0
    total_pn = 0
    total_sn = 0
    abn_cnt = 0

    for idx, dev in enumerate(devices, start=1):
        sname = _safe_unique_sheet_name(str(dev.get("name") or dev.get("bmc_ip") or dev.get("ip") or f"设备{idx}"), used_names, fallback=f"设备{idx}")
        dev_sheet_names.append(sname)

    # ---------- Sheet 2: 列表 ----------
    _style_header(ws_list, _ASSET_LIST_COLUMNS)
    ws_list.freeze_panes = "C2"
    ws_list.auto_filter.ref = f"A1:{get_column_letter(len(_ASSET_LIST_COLUMNS))}{max(2, len(devices) + 1)}"

    for r_idx, (dev, sname) in enumerate(zip(devices, dev_sheet_names), start=2):
        ai = dev.get("asset_info") if isinstance(dev.get("asset_info"), dict) else {}
        comps = [c for c in (ai.get("components") or []) if isinstance(c, dict)]
        is_col = _is_device_collected(dev)
        if is_col:
            collected_cnt += 1
        src_raw = str(ai.get("asset_source") or "")
        if not is_col:
            src_lbl = "未采集"
        elif src_raw == "offline_import" or "offline" in str(ai.get("source_protocol") or "").lower():
            src_lbl = "离线导入"
        else:
            src_lbl = "在线采集"
        source_stats[src_lbl] = source_stats.get(src_lbl, 0) + 1

        dev_pn = sum(1 for c in comps if str(c.get("part_number") or "").strip())
        dev_sn = sum(1 for c in comps if str(c.get("serial_number") or "").strip())
        total_comps += len(comps)
        total_pn += dev_pn
        total_sn += dev_sn
        for c in comps:
            cat = str(c.get("category") or "其他部件").strip() or "其他部件"
            st_c = comp_stats.setdefault(cat, [0, 0, 0])
            st_c[0] += 1
            if str(c.get("part_number") or "").strip():
                st_c[1] += 1
            if str(c.get("serial_number") or "").strip():
                st_c[2] += 1

        t_lbl = DEVICE_TYPE_LABELS.get(str(dev.get("device_type", "")), "其他设备")
        ts = type_stats.setdefault(t_lbl, [0, 0, 0])
        ts[0] += 1
        ts[1 if is_col else 2] += 1

        v_lbl = str(ai.get("vendor") or dev.get("vendor") or "未知").strip() or "未知"
        vs = vendor_stats.setdefault(v_lbl, [0, 0])
        vs[0] += 1
        if is_col:
            vs[1] += 1

        hl_code = str(dev.get("last_health_status") or "").lower()
        hl_txt = HEALTH_LABELS.get(hl_code, str(ai.get("health_status") or ""))
        if hl_code in {"warning", "critical"}:
            abn_cnt += 1

        row_data = {
            "seq": r_idx - 1,
            "name": dev.get("name", ""),
            "collected_state": "已采集" if is_col else "未采集",
            "asset_source": src_lbl,
            "ip": dev.get("ip") or "",
            "bmc_ip": dev.get("bmc_ip") or dev.get("ip", ""),
            "device_type": t_lbl,
            "vendor": v_lbl if v_lbl != "未知" else "",
            "model": ai.get("model") or dev.get("model", ""),
            "serial_number": ai.get("serial_number") or dev.get("serial_number", ""),
            "hostname": ai.get("hostname", ""),
            "bios_version": ai.get("bios_version", ""),
            "bmc_version": ai.get("bmc_version", ""),
            "cpu_summary": ai.get("cpu_summary", ""),
            "memory_summary": ai.get("memory_summary", ""),
            "disk_summary": ai.get("disk_summary", ""),
            "nic_summary": ai.get("nic_summary", ""),
            "power_state": ai.get("power_state", ""),
            "health_status": hl_txt,
            "comp_count": len(comps) if is_col else 0,
            "pn_count": dev_pn if is_col else 0,
            "sn_count": dev_sn if is_col else 0,
            "location": dev.get("location", ""),
            "role": dev.get("role", ""),
            "source_protocol": ai.get("source_protocol", ""),
            "collected_at": ai.get("collected_at", ""),
        }
        ws_list.row_dimensions[r_idx].height = 22
        is_zebra = (r_idx % 2 == 1)
        for c_idx, (key, _, _) in enumerate(_ASSET_LIST_COLUMNS, start=1):
            cell = ws_list.cell(row=r_idx, column=c_idx, value=row_data.get(key, ""))
            cell.font = _CELL_FONT
            cell.border = _BORDER
            cell.alignment = Alignment(
                horizontal="center" if key in {"seq", "collected_state", "asset_source", "power_state", "health_status", "comp_count", "pn_count", "sn_count"} else "left",
                vertical="center",
            )
            if is_zebra:
                cell.fill = zebra_fill
            if key == "name":
                cell.hyperlink = f"#{_quote_sheet_ref(sname)}"
                cell.font = link_font
            elif key == "collected_state":
                cell.fill = ok_fill if is_col else muted_fill
            elif key == "health_status":
                if hl_code == "critical":
                    cell.fill = crit_fill
                elif hl_code == "warning":
                    cell.fill = warn_fill
                elif hl_code == "healthy":
                    cell.fill = ok_fill

    # ---------- Sheet 1: 总览 ----------
    ws_ov.views.sheetView[0].showGridLines = False
    for col, w in zip("ABCDEFGH", (20, 14, 14, 14, 4, 20, 14, 14)):
        ws_ov.column_dimensions[col].width = w

    ws_ov.merge_cells("A1:H1")
    ws_ov["A1"] = f"{customer_name} 硬件资产台账总览"
    ws_ov["A1"].fill = navy_fill
    ws_ov["A1"].font = title_font
    ws_ov["A1"].alignment = Alignment(horizontal="left", vertical="center", indent=1)
    ws_ov.row_dimensions[1].height = 38

    ws_ov.merge_cells("A2:H2")
    export_ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    ws_ov["A2"] = f"导出时间：{export_ts}  |  结构：总览 + 列表 + 每台设备独立详情页签（含所有已采集部件的 PN / SN）"
    ws_ov["A2"].fill = sub_fill
    ws_ov["A2"].font = Font(name="Microsoft YaHei", size=9.5, color="334155")
    ws_ov["A2"].alignment = Alignment(horizontal="left", vertical="center", indent=1)
    ws_ov.row_dimensions[2].height = 22
    ws_ov.row_dimensions[3].height = 10

    total_devs = len(devices)
    uncollected_cnt = total_devs - collected_cnt
    cov_pct = f"{(collected_cnt / total_devs * 100):.1f}%" if total_devs else "0.0%"
    kpis = [
        ("A", "设备总数", total_devs),
        ("B", "已采集设备", collected_cnt),
        ("C", "未采集设备", uncollected_cnt),
        ("D", "采集覆盖率", cov_pct),
        ("F", "部件总数", total_comps),
        ("G", "含 PN 号部件", total_pn),
        ("H", "含 SN 号部件", total_sn),
    ]
    ws_ov.row_dimensions[4].height = 22
    ws_ov.row_dimensions[5].height = 34
    for col, lbl, val in kpis:
        c_lbl = ws_ov[f"{col}4"]
        c_val = ws_ov[f"{col}5"]
        c_lbl.value = lbl
        c_val.value = val
        c_lbl.font = kpi_lbl_font
        c_val.font = kpi_num_font
        c_lbl.fill = zebra_fill
        c_val.fill = PatternFill("solid", fgColor="FFFFFF")
        c_lbl.alignment = Alignment(horizontal="center", vertical="center")
        c_val.alignment = Alignment(horizontal="center", vertical="center")
        c_lbl.border = Border(left=_THIN_SIDE, right=_THIN_SIDE, top=_THIN_SIDE)
        c_val.border = Border(left=_THIN_SIDE, right=_THIN_SIDE, bottom=_THIN_SIDE)

    # Breakdown Table 1: 按设备类型分布 (A7:D...)
    ws_ov.row_dimensions[6].height = 12
    ws_ov.merge_cells("A7:D7")
    ws_ov["A7"] = "一、按设备类型分布"
    ws_ov["A7"].font = section_font
    ws_ov.row_dimensions[7].height = 24
    for c_idx, h in enumerate(("设备类型", "设备数量", "已采集", "未采集"), start=1):
        cell = ws_ov.cell(row=8, column=c_idx, value=h)
        cell.fill = _HEADER_FILL; cell.font = _HEADER_FONT; cell.border = _BORDER
        cell.alignment = Alignment(horizontal="center", vertical="center")
    ws_ov.row_dimensions[8].height = 24
    t_row = 9
    for t_lbl, (cnt, c_ok, c_no) in sorted(type_stats.items(), key=lambda x: -x[1][0]):
        ws_ov.row_dimensions[t_row].height = 22
        for c_idx, v in enumerate((t_lbl, cnt, c_ok, c_no), start=1):
            cell = ws_ov.cell(row=t_row, column=c_idx, value=v)
            cell.font = _CELL_FONT; cell.border = _BORDER
            cell.alignment = Alignment(horizontal="left" if c_idx == 1 else "center", vertical="center")
        t_row += 1
    type_end_row = max(9, t_row - 1)

    # Breakdown Table 2: 按采集来源分布 (F7:H...)
    ws_ov.merge_cells("F7:H7")
    ws_ov["F7"] = "二、按采集来源分布"
    ws_ov["F7"].font = section_font
    for c_idx, h in enumerate(("采集来源", "设备数量", "占比"), start=6):
        cell = ws_ov.cell(row=8, column=c_idx, value=h)
        cell.fill = _HEADER_FILL; cell.font = _HEADER_FONT; cell.border = _BORDER
        cell.alignment = Alignment(horizontal="center", vertical="center")
    s_row = 9
    for s_lbl in ("在线采集", "离线导入", "未采集"):
        cnt = source_stats.get(s_lbl, 0)
        pct = f"{(cnt / total_devs * 100):.1f}%" if total_devs else "0.0%"
        for c_idx, v in enumerate((s_lbl, cnt, pct), start=6):
            cell = ws_ov.cell(row=s_row, column=c_idx, value=v)
            cell.font = _CELL_FONT; cell.border = _BORDER
            cell.alignment = Alignment(horizontal="left" if c_idx == 6 else "center", vertical="center")
        s_row += 1

    # Breakdown Table 3: 按厂商分布
    next_row = max(t_row, s_row) + 2
    ws_ov.merge_cells(f"A{next_row}:D{next_row}")
    ws_ov[f"A{next_row}"] = "三、按厂商分布"
    ws_ov[f"A{next_row}"].font = section_font
    ws_ov.row_dimensions[next_row].height = 24
    for c_idx, h in enumerate(("厂商", "设备数量", "已采集", "异常/告警"), start=1):
        cell = ws_ov.cell(row=next_row + 1, column=c_idx, value=h)
        cell.fill = _HEADER_FILL; cell.font = _HEADER_FONT; cell.border = _BORDER
        cell.alignment = Alignment(horizontal="center", vertical="center")
    ws_ov.row_dimensions[next_row + 1].height = 24
    v_row = next_row + 2
    for v_lbl, (cnt, c_ok) in sorted(vendor_stats.items(), key=lambda x: -x[1][0]):
        v_abn = sum(1 for d in devices if (str((d.get("asset_info") or {}).get("vendor") or d.get("vendor") or "未知").strip() or "未知") == v_lbl and str(d.get("last_health_status") or "").lower() in {"warning", "critical"})
        ws_ov.row_dimensions[v_row].height = 22
        for c_idx, v in enumerate((v_lbl, cnt, c_ok, v_abn), start=1):
            cell = ws_ov.cell(row=v_row, column=c_idx, value=v)
            cell.font = _CELL_FONT; cell.border = _BORDER
            cell.alignment = Alignment(horizontal="left" if c_idx == 1 else "center", vertical="center")
        v_row += 1

    # Breakdown Table 4: 按部件类别统计（PN/SN）
    ws_ov.merge_cells(f"F{next_row}:H{next_row}")
    ws_ov[f"F{next_row}"] = "四、部件 PN / SN 统计"
    ws_ov[f"F{next_row}"].font = section_font
    for c_idx, h in enumerate(("部件类别", "部件总数", "含PN / 含SN"), start=6):
        cell = ws_ov.cell(row=next_row + 1, column=c_idx, value=h)
        cell.fill = _HEADER_FILL; cell.font = _HEADER_FONT; cell.border = _BORDER
        cell.alignment = Alignment(horizontal="center", vertical="center")
    c_row = next_row + 2
    if comp_stats:
        for cat, (tot_c, pn_c, sn_c) in sorted(comp_stats.items(), key=lambda x: -x[1][0]):
            ws_ov.row_dimensions[c_row].height = 22
            for c_idx, v in enumerate((cat, tot_c, f"{pn_c} / {sn_c}"), start=6):
                cell = ws_ov.cell(row=c_row, column=c_idx, value=v)
                cell.font = _CELL_FONT; cell.border = _BORDER
                cell.alignment = Alignment(horizontal="left" if c_idx == 6 else "center", vertical="center")
            c_row += 1
    else:
        ws_ov.merge_cells(f"F{c_row}:H{c_row}")
        empty_c = ws_ov.cell(row=c_row, column=6, value="暂未采集到部件级明细（PN/SN）")
        empty_c.font = Font(name="Microsoft YaHei", size=9.5, color="64748B")
        empty_c.alignment = Alignment(horizontal="center", vertical="center")
        for col_i in (6, 7, 8):
            ws_ov.cell(row=c_row, column=col_i).border = _BORDER
        c_row += 1

    # Native chart if there are device types
    if type_stats:
        chart_row = max(v_row, c_row) + 2
        chart = BarChart()
        chart.type = "col"
        chart.grouping = "clustered"
        chart.title = "设备类型与采集状态分布"
        chart.y_axis.title = "台数"
        data_ref = Reference(ws_ov, min_col=3, max_col=4, min_row=8, max_row=type_end_row)
        cats_ref = Reference(ws_ov, min_col=1, min_row=9, max_row=type_end_row)
        chart.add_data(data_ref, titles_from_data=True)
        chart.set_categories(cats_ref)
        chart.width = 18
        chart.height = 9
        ws_ov.add_chart(chart, f"A{chart_row}")

    # Quick link to list sheet
    ws_ov["A3"] = "→ 前往「列表」页签查看全量资产并跳转设备详情"
    ws_ov["A3"].hyperlink = f"#{_quote_sheet_ref('列表')}"
    ws_ov["A3"].font = link_font
    ws_ov.row_dimensions[3].height = 20

    # ---------- Sheets 3..N: One Sheet Per Device ----------
    for dev, sname in zip(devices, dev_sheet_names):
        ws_d = wb.create_sheet(sname)
        ws_d.views.sheetView[0].showGridLines = True
        for c_idx, (_, _, w) in enumerate(_COMPONENT_COLUMNS, start=1):
            ws_d.column_dimensions[get_column_letter(c_idx)].width = w

        ai = dev.get("asset_info") if isinstance(dev.get("asset_info"), dict) else {}
        comps = [c for c in (ai.get("components") or []) if isinstance(c, dict)]
        is_col = _is_device_collected(dev)
        src_raw = str(ai.get("asset_source") or "")
        src_lbl = "未采集" if not is_col else ("离线导入" if (src_raw == "offline_import" or "offline" in str(ai.get("source_protocol") or "").lower()) else "在线采集")
        t_lbl = DEVICE_TYPE_LABELS.get(str(dev.get("device_type", "")), "其他设备")
        hl_code = str(dev.get("last_health_status") or "").lower()
        hl_txt = HEALTH_LABELS.get(hl_code, str(ai.get("health_status") or ""))

        ws_d.row_dimensions[1].height = 30
        ws_d["A1"] = "← 返回列表"
        ws_d["A1"].hyperlink = f"#{_quote_sheet_ref('列表')}"
        ws_d["A1"].font = link_font
        ws_d["A1"].fill = sub_fill
        ws_d["A1"].alignment = Alignment(horizontal="center", vertical="center")
        ws_d["A1"].border = _BORDER
        ws_d.merge_cells("B1:K1")
        ws_d["B1"] = f"{dev.get('name', sname)} — 硬件资产详细配置"
        ws_d["B1"].fill = navy_fill
        ws_d["B1"].font = Font(name="Microsoft YaHei", size=13, bold=True, color="FFFFFF")
        ws_d["B1"].alignment = Alignment(horizontal="left", vertical="center", indent=1)

        # Section 1: Basic Info KV grid (2 pairs per row across B..K)
        ws_d.row_dimensions[2].height = 8
        ws_d.merge_cells("A3:K3")
        ws_d["A3"] = "一、设备基本信息与采集状态"
        ws_d["A3"].font = section_font
        ws_d["A3"].fill = sub_fill
        ws_d["A3"].alignment = Alignment(horizontal="left", vertical="center", indent=1)
        ws_d.row_dimensions[3].height = 24

        kv_pairs = [
            ("设备名称", dev.get("name", ""), "采集状态", "已采集" if is_col else "未采集"),
            ("设备类型", t_lbl, "采集来源", src_lbl),
            ("厂商", ai.get("vendor") or dev.get("vendor", ""), "型号", ai.get("model") or dev.get("model", "")),
            ("整机序列号 (SN)", ai.get("serial_number") or dev.get("serial_number", ""), "主机名", ai.get("hostname", "")),
            ("BMC / 带外 IP", dev.get("bmc_ip") or dev.get("ip", ""), "管理 IP", dev.get("ip", "")),
            ("BIOS 版本", ai.get("bios_version", ""), "BMC / 固件版本", ai.get("bmc_version", "")),
            ("SKU / 系统固件", ai.get("os_or_firmware", ""), "电源状态", ai.get("power_state", "")),
            ("CPU 配置", ai.get("cpu_summary", ""), "内存配置", ai.get("memory_summary", "")),
            ("硬盘配置", ai.get("disk_summary", ""), "网卡信息", ai.get("nic_summary", "")),
            ("机房 / 机柜位置", dev.get("location", ""), "业务角色", dev.get("role", "")),
            ("健康状态", hl_txt, "采集协议", ai.get("source_protocol", "")),
            ("采集时间", ai.get("collected_at", ""), "标签", ",".join(dev.get("tags") or []) if isinstance(dev.get("tags"), list) else str(dev.get("tags") or "")),
            ("备注", dev.get("notes", ""), "部件总数", len(comps) if is_col else 0),
        ]
        for offset, (k1, v1, k2, v2) in enumerate(kv_pairs):
            rr = 4 + offset
            ws_d.row_dimensions[rr].height = 21
            ws_d.merge_cells(f"A{rr}:B{rr}")
            ws_d.merge_cells(f"C{rr}:F{rr}")
            ws_d.merge_cells(f"G{rr}:H{rr}")
            ws_d.merge_cells(f"I{rr}:K{rr}")
            ck1, cv1, ck2, cv2 = ws_d[f"A{rr}"], ws_d[f"C{rr}"], ws_d[f"G{rr}"], ws_d[f"I{rr}"]
            ck1.value, cv1.value, ck2.value, cv2.value = k1, v1, k2, v2
            for ck in (ck1, ck2):
                ck.fill = kv_label_fill
                ck.font = Font(name="Microsoft YaHei", size=9.5, bold=True, color="1E293B")
                ck.alignment = Alignment(horizontal="right", vertical="center")
            for cv in (cv1, cv2):
                cv.font = _CELL_FONT
                cv.alignment = Alignment(horizontal="left", vertical="center", wrap_text=True)
            if offset == 0:
                cv2.fill = ok_fill if is_col else warn_fill
            for col_i in range(1, 12):
                ws_d.cell(row=rr, column=col_i).border = _BORDER

        # Section 2: Components PN/SN table
        sec2_row = 4 + len(kv_pairs) + 1
        ws_d.row_dimensions[sec2_row - 1].height = 10
        ws_d.merge_cells(f"A{sec2_row}:K{sec2_row}")
        ws_d[f"A{sec2_row}"] = "二、部件明细清单（PN 号 / SN 号）"
        ws_d[f"A{sec2_row}"].font = section_font
        ws_d[f"A{sec2_row}"].fill = sub_fill
        ws_d[f"A{sec2_row}"].alignment = Alignment(horizontal="left", vertical="center", indent=1)
        ws_d.row_dimensions[sec2_row].height = 24

        hdr_row = sec2_row + 1
        if is_col and comps:
            ws_d.row_dimensions[hdr_row].height = 26
            for c_idx, (_, lbl, _) in enumerate(_COMPONENT_COLUMNS, start=1):
                cell = ws_d.cell(row=hdr_row, column=c_idx, value=lbl)
                cell.fill = _HEADER_FILL
                cell.font = _HEADER_FONT
                cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
                cell.border = _BORDER
            for c_offset, comp in enumerate(comps, start=1):
                rr = hdr_row + c_offset
                ws_d.row_dimensions[rr].height = 21
                st_txt = str(comp.get("status") or "-")
                row_vals = [
                    c_offset,
                    comp.get("category", ""),
                    comp.get("slot", ""),
                    comp.get("name", ""),
                    comp.get("manufacturer", ""),
                    comp.get("model", ""),
                    comp.get("part_number", ""),
                    comp.get("serial_number", ""),
                    comp.get("spec", ""),
                    comp.get("firmware", ""),
                    st_txt,
                ]
                for c_idx, val in enumerate(row_vals, start=1):
                    cell = ws_d.cell(row=rr, column=c_idx, value=val)
                    cell.font = _CELL_FONT
                    cell.border = _BORDER
                    cell.alignment = Alignment(horizontal="center" if c_idx in {1, 2, 11} else "left", vertical="center", wrap_text=(c_idx in {4, 9}))
                    if c_offset % 2 == 0:
                        cell.fill = zebra_fill
                    if c_idx == 11:
                        low_st = st_txt.lower()
                        if any(x in low_st for x in ("严重", "critical", "fail", "fault", "error")):
                            cell.fill = crit_fill
                        elif any(x in low_st for x in ("告警", "warn", "degrad")):
                            cell.fill = warn_fill
                        elif any(x in low_st for x in ("正常", "ok", "healthy", "在位")):
                            cell.fill = ok_fill
            ws_d.auto_filter.ref = f"A{hdr_row}:K{hdr_row + len(comps)}"
        else:
            ws_d.merge_cells(f"A{hdr_row}:K{hdr_row}")
            ws_d.row_dimensions[hdr_row].height = 38
            msg = (
                "该设备已采集整机摘要，但暂未提取到部件级 PN / SN 明细；建议通过 Redfish / 存储 REST API 重新在线采集，或导入离线诊断包（.sds / TSR / results.zip）。"
                if is_col
                else "该设备尚未采集详细资产信息，当前仅导出基本信息。请在平台「设备与资产 → 采集资产信息」中选择「在线采集资产信息」或「导入离线采集资产信息」，补全所有部件的 PN 号与 SN 号。"
            )
            mc = ws_d[f"A{hdr_row}"]
            mc.value = msg
            mc.fill = muted_fill if is_col else warn_fill
            mc.font = Font(name="Microsoft YaHei", size=10, color="334155")
            mc.alignment = Alignment(horizontal="left", vertical="center", wrap_text=True, indent=1)
            for col_i in range(1, 12):
                ws_d.cell(row=hdr_row, column=col_i).border = _BORDER

    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()
