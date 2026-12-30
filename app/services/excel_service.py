"""Excel template generation, device batch import, and device/asset export."""

from __future__ import annotations

import io
import ipaddress
import re
from pathlib import Path
from typing import Any

from openpyxl import Workbook, load_workbook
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


def export_assets_excel_bytes(customer_name: str, devices: list[dict[str, Any]]) -> bytes:
    wb = Workbook()
    ws = wb.active
    ws.title = "资产台账"
    _style_header(ws, ASSET_COLUMNS)
    for r_idx, dev in enumerate(devices, start=2):
        asset = dev.get("asset_info") if isinstance(dev.get("asset_info"), dict) else {}
        ws.row_dimensions[r_idx].height = 22
        row_data = {
            "name": dev.get("name", ""),
            "ip": dev.get("ip") or dev.get("bmc_ip", ""),
            "bmc_ip": dev.get("bmc_ip", ""),
            "device_type": DEVICE_TYPE_LABELS.get(str(dev.get("device_type", "")), str(dev.get("device_type", ""))),
            "vendor": asset.get("vendor") or dev.get("vendor", ""),
            "model": asset.get("model") or dev.get("model", ""),
            "serial_number": asset.get("serial_number") or dev.get("serial_number", ""),
            "hostname": asset.get("hostname", ""),
            "bios_version": asset.get("bios_version", ""),
            "bmc_version": asset.get("bmc_version", ""),
            "os_or_firmware": asset.get("os_or_firmware", ""),
            "cpu_summary": asset.get("cpu_summary", ""),
            "memory_summary": asset.get("memory_summary", ""),
            "disk_summary": asset.get("disk_summary", ""),
            "nic_summary": asset.get("nic_summary", ""),
            "power_state": asset.get("power_state", ""),
            "health_status": HEALTH_LABELS.get(str(dev.get("last_health_status", "")), str(asset.get("health_status", ""))),
            "location": dev.get("location", ""),
            "role": dev.get("role", ""),
            "source_protocol": asset.get("source_protocol", ""),
            "collected_at": asset.get("collected_at", ""),
        }
        for c_idx, (key, _, _) in enumerate(ASSET_COLUMNS, start=1):
            cell = ws.cell(row=r_idx, column=c_idx, value=row_data.get(key, ""))
            cell.font = _CELL_FONT
            cell.border = _BORDER
            cell.alignment = Alignment(vertical="center")

    # Summary sheet
    summary = wb.create_sheet("客户汇总")
    summary.column_dimensions["A"].width = 24
    summary.column_dimensions["B"].width = 36
    type_counts: dict[str, int] = {}
    collected_cnt = 0
    for d in devices:
        t = DEVICE_TYPE_LABELS.get(str(d.get("device_type", "other")), "其他设备")
        type_counts[t] = type_counts.get(t, 0) + 1
        if (d.get("asset_info") or {}).get("collected_at"):
            collected_cnt += 1
    rows = [
        ("客户名称", customer_name),
        ("资产总数", len(devices)),
        ("已自动采集资产数", collected_cnt),
        *[(f"类型 - {k}", v) for k, v in type_counts.items()],
    ]
    for r_idx, (k, v) in enumerate(rows, start=1):
        c1 = summary.cell(row=r_idx, column=1, value=k)
        c2 = summary.cell(row=r_idx, column=2, value=v)
        c1.font = Font(name="Microsoft YaHei", size=10, bold=True)
        c2.font = _CELL_FONT
        c1.border = _BORDER
        c2.border = _BORDER

    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()
