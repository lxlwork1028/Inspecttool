#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
InspectTool 离线单客户巡检与日志收集器 (Linux / Windows 通用)

特点：
- 核心零第三方依赖（仅用 Python 3 标准库即可运行）
- 可直接读取 Excel (.xlsx)、JSON (.json) 或 CSV (.csv) 设备清单
- 默认协议优先级：服务器优先 redfish；存储与光/网络交换机优先 ssh
- 巡检结果自动脱敏密码，完成后打包为 .tar.gz 以便带回 InspectTool 生成 Word 报告

常用命令：
  python3 portable_inspector.py                     # 自动读取同目录 device_list.xlsx 并巡检打包
  python3 portable_inspector.py --check             # 仅检测当前环境支持的协议后端
  python3 portable_inspector.py --dry-run           # 仅解析设备清单与指令集匹配，不实际连接
  python3 portable_inspector.py --excel my.xlsx     # 指定其他设备清单文件
  python3 portable_inspector.py --only-type server  # 仅巡检指定类型 (server/storage/switch/virtualization)
"""

from __future__ import annotations

import argparse
import base64
import csv
import datetime
import io
import json
import os
import posixpath
import re
import shutil
import ssl
import subprocess
import sys
import tarfile
import threading
import time
import urllib.error
import urllib.request
import uuid
import xml.etree.ElementTree as ET
import zipfile
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any

BASE_DIR = Path(__file__).resolve().parent


def _bootstrap_bundled_pylibs() -> None:
    """Unpack bundled runtime/pylibs_*.{zip,tar.gz} once into .pylibs and prepend to sys.path."""
    rt_dir = BASE_DIR / "runtime"
    if sys.platform == "win32":
        archive = rt_dir / "pylibs_win.zip"
        kind = "zip"
    elif sys.platform.startswith("linux"):
        archive = rt_dir / "pylibs_linux.tar.gz"
        kind = "targz"
    else:
        return
    if not archive.is_file():
        return
    target = BASE_DIR / ".pylibs"
    stamp = target / ".stamp"
    sig = f"{archive.name}:{archive.stat().st_size}:{sys.version_info[0]}.{sys.version_info[1]}"
    try:
        if not (stamp.is_file() and stamp.read_text(encoding="utf-8").strip() == sig):
            if target.exists():
                shutil.rmtree(target, ignore_errors=True)
            target.mkdir(parents=True, exist_ok=True)
            if kind == "zip":
                with zipfile.ZipFile(archive, "r") as zf:
                    zf.extractall(target)
            else:
                with tarfile.open(archive, "r:gz") as tf:
                    tf.extractall(target)
            stamp.write_text(sig, encoding="utf-8")
        if str(target) not in sys.path:
            sys.path.insert(0, str(target))
    except Exception:
        pass


_bootstrap_bundled_pylibs()

# Optional third-party backends (bundled in runtime/pylibs_* or pre-installed)
try:
    import paramiko  # type: ignore
except Exception:
    paramiko = None

try:
    from pyghmi.ipmi.command import Command as _PyghmiCommand  # type: ignore
except Exception:
    _PyghmiCommand = None

try:
    import pty  # type: ignore
    import select  # type: ignore
    import termios  # type: ignore
    import fcntl  # type: ignore
    import struct  # type: ignore
    _HAS_PTY = True
except Exception:
    pty = None
    select = None
    _HAS_PTY = False

ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")
PROMPT_RE = re.compile(r"(<[^>]{1,64}>|\[[^\]]{1,64}\]|[A-Za-z0-9_.@-]+[>#$])\s*$")
COL_REF_RE = re.compile(r"^([A-Z]+)")
_IPV4_RE = re.compile(r"\b(\d{1,3}(?:\.\d{1,3}){3})\b")

DEFAULT_PROTOCOL_PRIORITY: dict[str, list[str]] = {
    "server": ["redfish", "ipmi", "ssh"],
    "storage": ["ssh", "redfish", "ipmi"],
    "switch": ["ssh"],
    "virtualization": ["ssh", "redfish"],
    "other": ["ssh", "redfish", "ipmi"],
}

TYPE_FROM_CN = {
    "服务器": "server",
    "server": "server",
    "存储": "storage",
    "存储设备": "storage",
    "storage": "storage",
    "交换机": "switch",
    "光交换机": "switch",
    "网络交换机": "switch",
    "switch": "switch",
    "虚拟化": "virtualization",
    "超融合": "virtualization",
    "虚拟化/超融合": "virtualization",
    "virtualization": "virtualization",
    "其他": "other",
    "其他设备": "other",
    "other": "other",
}

HEADER_KEY_MAP = {
    "设备名称": "name",
    "name": "name",
    "业务/管理IP": "ip",
    "管理IP": "ip",
    "IP": "ip",
    "ip": "ip",
    "设备类型": "device_type",
    "device_type": "device_type",
    "厂家": "vendor",
    "厂商": "vendor",
    "vendor": "vendor",
    "型号": "model",
    "model": "model",
    "序列号(SN)": "serial_number",
    "序列号": "serial_number",
    "serial_number": "serial_number",
    "业务角色": "role",
    "role": "role",
    "机房/机柜位置": "location",
    "位置": "location",
    "location": "location",
    "首选协议(逗号分隔)": "preferred_protocols",
    "首选协议": "preferred_protocols",
    "preferred_protocols": "preferred_protocols",
    "BMC/带外IP": "bmc_ip",
    "管理/带外IP": "bmc_ip",
    "带外IP": "bmc_ip",
    "BMC IP": "bmc_ip",
    "bmc_ip": "bmc_ip",
    "Redfish端口": "redfish_port",
    "redfish_port": "redfish_port",
    "Redfish用户名": "redfish_user",
    "redfish_user": "redfish_user",
    "Redfish密码": "redfish_password",
    "redfish_password": "redfish_password",
    "IPMI端口": "ipmi_port",
    "ipmi_port": "ipmi_port",
    "IPMI用户名": "ipmi_user",
    "ipmi_user": "ipmi_user",
    "IPMI密码": "ipmi_password",
    "ipmi_password": "ipmi_password",
    "SSH端口": "ssh_port",
    "ssh_port": "ssh_port",
    "SSH用户名": "ssh_user",
    "ssh_user": "ssh_user",
    "SSH密码": "ssh_password",
    "ssh_password": "ssh_password",
    "Enable密码": "ssh_enable_password",
    "ssh_enable_password": "ssh_enable_password",
    "指定巡检指令集ID": "default_tool_id",
    "default_tool_id": "default_tool_id",
    "标签(逗号分隔)": "tags",
    "tags": "tags",
    "备注": "notes",
    "notes": "notes",
}

_PRINT_LOCK = threading.Lock()


def now_iso() -> str:
    return datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def safe_print(msg: str) -> None:
    with _PRINT_LOCK:
        print(msg, flush=True)


def safe_filename(name: str) -> str:
    cleaned = "".join(ch if ch not in '<>:"/\\|?*\x00-\x1f' else "_" for ch in (name or "device").strip())
    return (cleaned[:60].strip(". ") or "device")


def redact_secrets(text: str, secrets: list[str]) -> str:
    if not text:
        return ""
    out = text
    for sec in secrets:
        s = str(sec or "")
        if len(s) >= 2:
            out = out.replace(s, "******")
    return out


def default_protocols_for_type(device_type: str) -> list[str]:
    return list(DEFAULT_PROTOCOL_PRIORITY.get(str(device_type or "other"), ["ssh", "redfish", "ipmi"]))


def target_mgmt_ip(device: dict[str, Any], proto: str) -> str:
    ip = str(device.get("ip") or "").strip()
    bmc = str(device.get("bmc_ip") or "").strip()
    if proto in {"redfish", "ipmi"}:
        return bmc or ip
    return ip or bmc


# ---------------------------------------------------------------------------
# Pure-stdlib XLSX Reader (ZERO external deps!)
# ---------------------------------------------------------------------------

def _col_letters_to_idx(letters: str) -> int:
    idx = 0
    for ch in letters.upper():
        if "A" <= ch <= "Z":
            idx = idx * 26 + (ord(ch) - ord("A") + 1)
    return idx - 1


def _strip_ns(tag: str) -> str:
    return tag.split("}", 1)[-1] if "}" in tag else tag


def read_xlsx_rows_stdlib(path: Path, preferred_sheet: str = "设备清单") -> list[list[str]]:
    with zipfile.ZipFile(path, "r") as zf:
        names = set(zf.namelist())

        # Shared strings table
        shared_strings: list[str] = []
        if "xl/sharedStrings.xml" in names:
            ss_root = ET.fromstring(zf.read("xl/sharedStrings.xml"))
            for si in ss_root:
                if _strip_ns(si.tag) != "si":
                    continue
                parts: list[str] = []
                for node in si.iter():
                    if _strip_ns(node.tag) == "t" and node.text:
                        parts.append(node.text)
                shared_strings.append("".join(parts))

        # Resolve target worksheet path from workbook.xml + rels
        sheet_xml_path = "xl/worksheets/sheet1.xml"
        if "xl/workbook.xml" in names and "xl/_rels/workbook.xml.rels" in names:
            wb_root = ET.fromstring(zf.read("xl/workbook.xml"))
            rels_root = ET.fromstring(zf.read("xl/_rels/workbook.xml.rels"))
            rid_to_target: dict[str, str] = {}
            for rel in rels_root:
                rid = rel.attrib.get("Id", "")
                tgt = rel.attrib.get("Target", "")
                if rid and tgt:
                    norm = tgt.lstrip("/")
                    if not norm.startswith("xl/"):
                        norm = posixpath.normpath(posixpath.join("xl", norm))
                    rid_to_target[rid] = norm

            candidates: list[tuple[str, str]] = []
            for el in wb_root.iter():
                if _strip_ns(el.tag) == "sheet":
                    sname = el.attrib.get("name", "")
                    rid = ""
                    for k, v in el.attrib.items():
                        if _strip_ns(k) == "id":
                            rid = v
                            break
                    if rid in rid_to_target:
                        candidates.append((sname, rid_to_target[rid]))
            if candidates:
                chosen = next((t for n, t in candidates if n == preferred_sheet), candidates[0][1])
                if chosen in names:
                    sheet_xml_path = chosen

        if sheet_xml_path not in names:
            sheets = sorted(n for n in names if n.startswith("xl/worksheets/sheet") and n.endswith(".xml"))
            if not sheets:
                raise ValueError("Excel 文件中未找到工作表")
            sheet_xml_path = sheets[0]

        ws_root = ET.fromstring(zf.read(sheet_xml_path))
        rows: list[list[str]] = []
        for row_el in ws_root.iter():
            if _strip_ns(row_el.tag) != "row":
                continue
            row_cells: dict[int, str] = {}
            max_col = -1
            for c_el in row_el:
                if _strip_ns(c_el.tag) != "c":
                    continue
                ref = c_el.attrib.get("r", "")
                m_col = COL_REF_RE.match(ref)
                c_idx = _col_letters_to_idx(m_col.group(1)) if m_col else (max_col + 1)
                max_col = max(max_col, c_idx)
                ctype = c_el.attrib.get("t", "")
                val = ""
                if ctype == "inlineStr":
                    parts = [n.text for n in c_el.iter() if _strip_ns(n.tag) == "t" and n.text]
                    val = "".join(parts)
                else:
                    v_el = next((ch for ch in c_el if _strip_ns(ch.tag) == "v"), None)
                    if v_el is not None and v_el.text is not None:
                        raw_v = v_el.text
                        if ctype == "s":
                            try:
                                val = shared_strings[int(raw_v)]
                            except (ValueError, IndexError):
                                val = raw_v
                        elif ctype == "b":
                            val = "TRUE" if raw_v == "1" else "FALSE"
                        else:
                            val = raw_v
                row_cells[c_idx] = val
            if max_col >= 0:
                rows.append([row_cells.get(i, "") for i in range(max_col + 1)])
        return rows


def _clean_ip_field(raw: str) -> tuple[str, str]:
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


def _normalize_row_dicts(header_row: list[str], data_rows: list[list[str]]) -> list[dict[str, Any]]:
    col_map: dict[int, str] = {}
    for idx, raw_h in enumerate(header_row):
        clean_h = str(raw_h or "").replace("*", "").strip()
        if clean_h in HEADER_KEY_MAP:
            col_map[idx] = HEADER_KEY_MAP[clean_h]
        elif ("BMC" in clean_h.upper() or "带外" in clean_h) and "bmc_ip" not in col_map.values():
            col_map[idx] = "bmc_ip"
        elif "IP" in clean_h.upper() and "ip" not in col_map.values():
            col_map[idx] = "ip"
    if not ({"name", "ip", "bmc_ip"} & set(col_map.values())):
        raise ValueError("未在表头中找到「设备名称*」或「BMC/带外IP」列，请使用系统导出的新版 Excel 模版")

    devices: list[dict[str, Any]] = []
    no_ip_cnt = 0
    copied_cred_cnt = 0
    telnet_names: list[str] = []
    for row in data_rows:
        if not row or all(str(x or "").strip() == "" for x in row):
            continue
        item: dict[str, Any] = {
            "redfish_port": 443,
            "ipmi_port": 623,
            "ssh_port": 22,
            "device_type": "server",
            "vendor": "通用",
            "enabled": True,
        }
        for idx, key in col_map.items():
            if idx >= len(row):
                continue
            text = str(row[idx] or "").strip()
            if not text:
                continue
            if key == "device_type":
                item[key] = TYPE_FROM_CN.get(text, TYPE_FROM_CN.get(text.lower(), "server"))
            elif key in {"redfish_port", "ipmi_port", "ssh_port"}:
                try:
                    item[key] = int(float(text))
                except ValueError:
                    pass
            elif key == "preferred_protocols":
                protos = [
                    p.strip().lower()
                    for p in text.replace("，", ",").split(",")
                    if p.strip().lower() in {"redfish", "ipmi", "ssh"}
                ]
                if protos:
                    item[key] = protos
            elif key == "tags":
                item[key] = [t.strip() for t in text.replace("，", ",").split(",") if t.strip()]
            else:
                item[key] = text

        dtype = str(item.get("device_type") or "server")
        notes_extra: list[str] = []
        ip_val, ip_left = _clean_ip_field(item.get("ip", ""))
        bmc_val, bmc_left = _clean_ip_field(item.get("bmc_ip", ""))
        for left in (ip_left, bmc_left):
            if left:
                notes_extra.append(f"地址备注: {left}")
                if "telnet" in left.lower():
                    telnet_names.append(str(item.get("name") or bmc_val or ip_val))

        if ip_val and not bmc_val:
            bmc_val = ip_val
        if not item.get("name") and not ip_val and not bmc_val:
            continue
        if not ip_val and not bmc_val:
            no_ip_cnt += 1

        item["ip"] = ip_val
        item["bmc_ip"] = bmc_val
        if not item.get("name"):
            item["name"] = bmc_val or ip_val or "未命名设备"

        if dtype in {"switch", "storage", "virtualization"} and not str(item.get("ssh_user") or "").strip():
            src_user = str(item.get("redfish_user") or item.get("ipmi_user") or "").strip()
            src_pwd = str(item.get("redfish_password") or item.get("ipmi_password") or "")
            if src_user:
                item["ssh_user"] = src_user
                if src_pwd and not item.get("ssh_password"):
                    item["ssh_password"] = src_pwd
                copied_cred_cnt += 1

        if notes_extra:
            item["notes"] = (str(item.get("notes") or "") + " | " + "；".join(notes_extra)).strip(" |")
        if not item.get("preferred_protocols"):
            item["preferred_protocols"] = default_protocols_for_type(dtype)
        if not item.get("id"):
            item["id"] = f"off_{uuid.uuid4().hex[:10]}"
        devices.append(item)

    if copied_cred_cnt:
        safe_print(f"[提示] {copied_cred_cnt} 台交换机/存储仅填写了 Redfish/IPMI 账号，已自动复制为 SSH 账号密码。")
    if telnet_names:
        safe_print(f"[提示] 检测到标注 telnet 的设备（暂仅支持 SSH）：{', '.join(telnet_names[:8])}")
    if no_ip_cnt:
        safe_print(f"[提示] {no_ip_cnt} 台设备暂未填写 BMC/带外IP，执行巡检时会自动跳过。")
    return devices


def load_devices_file(path: Path) -> list[dict[str, Any]]:
    ext = path.suffix.lower()
    if ext == ".xlsx":
        rows = read_xlsx_rows_stdlib(path)
        if not rows:
            raise ValueError("Excel 文件为空")
        return _normalize_row_dicts(rows[0], rows[1:])
    if ext == ".json":
        obj = json.loads(path.read_text(encoding="utf-8-sig"))
        raw_list = obj.get("devices", []) if isinstance(obj, dict) else (obj if isinstance(obj, list) else [])
        devices = []
        for d in raw_list:
            if not isinstance(d, dict):
                continue
            rec = dict(d)
            # Support slim v2 schema: {"protocols": [...], "redfish": {"port","user","password"}, ...}
            if isinstance(rec.get("protocols"), list) and not rec.get("preferred_protocols"):
                rec["preferred_protocols"] = [str(p).strip().lower() for p in rec["protocols"] if p]
            for proto, def_port in (("redfish", 443), ("ipmi", 623), ("ssh", 22)):
                blk = rec.get(proto)
                if isinstance(blk, dict):
                    rec.setdefault(f"{proto}_port", int(blk.get("port") or def_port))
                    rec.setdefault(f"{proto}_user", str(blk.get("user") or ""))
                    rec.setdefault(f"{proto}_password", str(blk.get("password") or ""))
                    if proto == "ssh" and blk.get("enable_password"):
                        rec.setdefault("ssh_enable_password", str(blk.get("enable_password") or ""))
            if isinstance(rec.get("tool_ids"), list) and rec["tool_ids"] and not rec.get("default_tool_id"):
                # Keep full list for multi-protocol override inside match_tools
                rec["_tool_ids"] = [str(x) for x in rec["tool_ids"] if x]
            if rec.get("ssh_ip") and not rec.get("bmc_ip"):
                rec["bmc_ip"] = rec.get("ip", "")
                rec["ip"] = rec["ssh_ip"]
            if not (rec.get("ip") or rec.get("bmc_ip") or rec.get("name") or rec.get("model") or rec.get("serial_number")):
                continue
            if not rec.get("preferred_protocols"):
                rec["preferred_protocols"] = default_protocols_for_type(str(rec.get("device_type") or "server"))
            if not rec.get("id"):
                rec["id"] = f"off_{uuid.uuid4().hex[:10]}"
            devices.append(rec)
        return devices
    if ext == ".csv":
        raw = path.read_bytes()
        try:
            text = raw.decode("utf-8-sig")
        except UnicodeDecodeError:
            text = raw.decode("gb18030", errors="replace")
        rows = list(csv.reader(io.StringIO(text)))
        if not rows:
            raise ValueError("CSV 文件为空")
        return _normalize_row_dicts(rows[0], rows[1:])
    raise ValueError(f"不支持的设备清单格式：{ext}（支持 .xlsx / .json / .csv）")


# ---------------------------------------------------------------------------
# Tool Preset Loader & Protocol-Priority Matcher
# ---------------------------------------------------------------------------

def load_tools(tools_dir: Path) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    if not tools_dir.exists():
        return items
    for p in sorted(tools_dir.glob("*.json")):
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
            if isinstance(data, dict) and data.get("id"):
                items.append(data)
        except Exception:
            continue
    return items


def match_tools(device: dict[str, Any], all_tools: list[dict[str, Any]], allowed_protocols: list[str] | None = None) -> list[dict[str, Any]]:
    by_id = {t["id"]: t for t in all_tools}
    dev_order = list(device.get("preferred_protocols") or default_protocols_for_type(str(device.get("device_type") or "")))
    if allowed_protocols:
        allowed = set(allowed_protocols)
        protocols = [p for p in dev_order if p in allowed]
    else:
        protocols = dev_order

    selected: list[dict[str, Any]] = []
    override_ids = device.get("_tool_ids")
    if isinstance(override_ids, list) and override_ids:
        for tid in override_ids:
            if tid in by_id and (not allowed_protocols or by_id[tid].get("protocol") in allowed_protocols):
                selected.append(by_id[tid])
        if selected:
            order_idx = {p: i for i, p in enumerate(protocols)}
            selected.sort(key=lambda t: order_idx.get(str(t.get("protocol") or ""), 99))
            return selected

    explicit_id = str(device.get("default_tool_id") or "").strip()
    if explicit_id and explicit_id in by_id:
        t = by_id[explicit_id]
        if t.get("protocol") in protocols:
            selected.append(t)

    dtype = str(device.get("device_type") or "server")
    vendor = str(device.get("vendor") or "通用").strip()

    for proto in protocols:
        if any(s.get("protocol") == proto for s in selected):
            continue
        if not str(device.get(f"{proto}_user") or "").strip():
            continue
        exact = [t for t in all_tools if t.get("device_type") == dtype and t.get("vendor") == vendor and t.get("protocol") == proto]
        if exact:
            exact.sort(key=lambda x: (1 if x.get("is_preset") else 0, x.get("name", "")))
            selected.append(exact[0])
            continue
        generic = [t for t in all_tools if t.get("device_type") == dtype and t.get("vendor") == "通用" and t.get("protocol") == proto]
        if generic:
            selected.append(generic[0])
            continue
        fb = [t for t in all_tools if t.get("vendor") == "通用" and t.get("protocol") == proto]
        if fb:
            selected.append(fb[0])

    order_idx = {p: i for i, p in enumerate(protocols)}
    selected.sort(key=lambda t: order_idx.get(str(t.get("protocol") or ""), 99))
    return selected


# ---------------------------------------------------------------------------
# Protocol Runners (stdlib-first!)
# ---------------------------------------------------------------------------

_MAX_WILDCARD_FANOUT = 24


class RedfishNotFound(RuntimeError):
    """Resource is not implemented by this BMC/firmware (HTTP 404/405/501)."""


def _find_link(obj: dict[str, Any], segment: str) -> str:
    if not isinstance(obj, dict):
        return ""
    seg = segment.lower()
    variants = {seg, seg + "s", seg.rstrip("s"), seg + "es"}
    for key, val in obj.items():
        if key.lower() in variants and isinstance(val, dict) and val.get("@odata.id"):
            return str(val["@odata.id"])
    links = obj.get("Links") if isinstance(obj.get("Links"), dict) else {}
    for key, val in links.items():
        if key.lower() in variants and isinstance(val, dict) and val.get("@odata.id"):
            return str(val["@odata.id"])
    return ""


class StdlibRedfishClient:
    def __init__(self, device: dict[str, Any], timeout: int = 20) -> None:
        self.host = target_mgmt_ip(device, "redfish")
        self.port = int(device.get("redfish_port") or 443)
        self.username = str(device.get("redfish_user") or "")
        self.password = str(device.get("redfish_password") or "")
        self.verify_ssl = bool(device.get("verify_ssl", False))
        self.timeout = timeout
        self.base_url = f"https://{self.host}:{self.port}"
        self._ctx = ssl.create_default_context() if self.verify_ssl else ssl._create_unverified_context()
        self._headers: dict[str, str] = {"Accept": "application/json"}
        self._session_uri = ""
        self._ids: dict[str, str] = {}

    def __enter__(self) -> "StdlibRedfishClient":
        self.connect()
        return self

    def __exit__(self, *_: Any) -> None:
        self.close()

    def _request(self, method: str, path: str, body: dict[str, Any] | None = None, headers: dict[str, str] | None = None) -> tuple[int, dict[str, str], bytes]:
        url = path if path.startswith("http") else (self.base_url + (path if path.startswith("/") else "/" + path))
        hdrs = dict(self._headers)
        if headers:
            hdrs.update(headers)
        data = None
        if body is not None:
            data = json.dumps(body).encode("utf-8")
            hdrs["Content-Type"] = "application/json"
        req = urllib.request.Request(url, data=data, headers=hdrs, method=method)
        try:
            with urllib.request.urlopen(req, context=self._ctx, timeout=self.timeout) as resp:
                return resp.status, {k.lower(): v for k, v in resp.headers.items()}, resp.read()
        except urllib.error.HTTPError as exc:
            return exc.code, {k.lower(): v for k, v in (exc.headers.items() if exc.headers else [])}, exc.read() if exc.fp else b""

    def connect(self) -> None:
        basic_hdr: dict[str, str] = {}
        if self.username:
            token = base64.b64encode(f"{self.username}:{self.password}".encode("utf-8")).decode("ascii")
            basic_hdr["Authorization"] = f"Basic {token}"
        status, _, _ = self._request("GET", "/redfish/v1/Systems", headers=basic_hdr)
        if status == 401 and self.username:
            s_code, s_hdrs, _ = self._request("POST", "/redfish/v1/SessionService/Sessions", body={"UserName": self.username, "Password": self.password})
            if s_code in (200, 201):
                x_token = s_hdrs.get("x-auth-token", "")
                if not x_token:
                    raise RuntimeError("Redfish 会话认证成功但未返回 X-Auth-Token")
                self._headers["X-Auth-Token"] = x_token
                self._session_uri = s_hdrs.get("location", "")
            else:
                raise RuntimeError(f"Redfish 认证失败 (HTTP {s_code})")
        elif status >= 400 and status != 404:
            raise RuntimeError(f"Redfish 连接失败 (HTTP {status})")
        else:
            if basic_hdr:
                self._headers.update(basic_hdr)
        self._discover_ids()

    def close(self) -> None:
        if self._session_uri and "X-Auth-Token" in self._headers:
            try:
                self._request("DELETE", self._session_uri)
            except Exception:
                pass

    def get_json(self, path: str) -> dict[str, Any]:
        code, _, body = self._request("GET", path)
        if code in (404, 405, 501):
            raise RedfishNotFound(f"GET {path} 返回 HTTP {code}")
        if code >= 400:
            raise RuntimeError(f"GET {path} 返回 HTTP {code}")
        data = json.loads(body.decode("utf-8", errors="replace"))
        return data if isinstance(data, dict) else {"value": data}

    def _smart_get(self, uri: str, depth: int = 0) -> tuple[dict[str, Any], str]:
        try:
            return self.get_json(uri), uri
        except RedfishNotFound:
            if "/LogServices/" in uri and uri.rstrip("/").lower().endswith("/entries") and "*" not in uri:
                base = uri.split("/LogServices/", 1)[0] + "/LogServices/*/Entries"
                return self._wildcard_get(base), base
            if depth >= 2 or uri.rstrip("/").count("/") <= 3:
                raise
            parent, seg = uri.rstrip("/").rsplit("/", 1)
            parent_obj, _ = self._smart_get(parent, depth + 1)
            link = _find_link(parent_obj, seg)
            if link and link.rstrip("/") != uri.rstrip("/"):
                return self.get_json(link), link
            raise

    def _wildcard_get(self, uri: str) -> dict[str, Any]:
        prefix, rest = uri.split("*", 1)
        col, _ = self._smart_get(prefix.rstrip("/"))
        results: list[Any] = []
        for m in (col.get("Members") or [])[:_MAX_WILDCARD_FANOUT]:
            oid = str(m.get("@odata.id") or "") if isinstance(m, dict) else ""
            if not oid:
                continue
            sub = oid.rstrip("/") + rest
            try:
                if "*" in rest:
                    results.append({"@odata.id": sub, "Result": self._wildcard_get(sub)})
                else:
                    data, real = self._smart_get(sub)
                    if isinstance(data, dict) and isinstance(data.get("Members"), list) and len(data["Members"]) > 200:
                        data = {**data, "Members": data["Members"][:200], "Members@InspectTool.Trimmed": len(data["Members"])}
                    results.append({"@odata.id": real, **data} if isinstance(data, dict) else {"@odata.id": real, "value": data})
            except RedfishNotFound:
                continue
            except Exception as exc:
                results.append({"@odata.id": sub, "_error": str(exc)})
        if not results:
            raise RedfishNotFound(f"GET {uri} 未匹配到任何资源")
        return {"@odata.id": uri, "MembersCount": len(results), "ExpandedMembers": results}

    def _discover_ids(self) -> None:
        for key, ep in (("system_id", "/redfish/v1/Systems"), ("chassis_id", "/redfish/v1/Chassis"), ("manager_id", "/redfish/v1/Managers")):
            try:
                col = self.get_json(ep)
                members = col.get("Members") or []
                if members and isinstance(members[0], dict):
                    oid = str(members[0].get("@odata.id") or "")
                    if oid:
                        self._ids[key] = oid.rstrip("/").split("/")[-1]
            except Exception:
                continue
        self._ids.setdefault("system_id", "1")
        self._ids.setdefault("chassis_id", "1")
        self._ids.setdefault("manager_id", "1")

    def resolve_path(self, template: str) -> str:
        clean = template.strip()
        if clean.upper().startswith("GET "):
            clean = clean[4:].strip()
        for k, v in self._ids.items():
            clean = clean.replace("{" + k + "}", v)
        return clean

    def run_command(self, cmd: dict[str, Any], secrets: list[str]) -> dict[str, Any]:
        t0 = time.monotonic()
        raw_cmd = str(cmd.get("command") or "")
        try:
            uri = self.resolve_path(raw_cmd)
            if "*" in uri:
                data = self._wildcard_get(uri)
            else:
                data, uri = self._smart_get(uri)
            max_m = int(cmd.get("max_members", 32))
            if bool(cmd.get("expand_members", False)) and isinstance(data.get("Members"), list) and data["Members"]:
                items = []
                for m in data["Members"][:max_m]:
                    oid = m.get("@odata.id") if isinstance(m, dict) else None
                    if oid:
                        try:
                            items.append(self.get_json(oid))
                        except Exception as exc:
                            items.append({"@odata.id": oid, "_error": str(exc)})
                data = {"@odata.id": uri, "MembersCount": len(data["Members"]), "ExpandedMembers": items}
            elif isinstance(data.get("Members"), list) and len(data["Members"]) > max(max_m, 200):
                total = len(data["Members"])
                data = {**data, "Members": data["Members"][: max(max_m, 200)], "Members@InspectTool.Trimmed": total}
            text = redact_secrets(json.dumps(data, ensure_ascii=False, indent=2), secrets)
            return {
                "command_id": str(cmd.get("id", raw_cmd)),
                "name": str(cmd.get("name", raw_cmd)),
                "category": str(cmd.get("category", "general")),
                "command": raw_cmd,
                "protocol": "redfish",
                "ok": True,
                "output": text,
                "error": "",
                "duration_ms": int((time.monotonic() - t0) * 1000),
                "structured": data,
                "unsupported": False,
            }
        except Exception as exc:
            not_found = isinstance(exc, RedfishNotFound)
            prefix = "该设备/固件未提供此 Redfish 资源（已尝试自动发现）：" if not_found else ""
            return {
                "command_id": str(cmd.get("id", raw_cmd)),
                "name": str(cmd.get("name", raw_cmd)),
                "category": str(cmd.get("category", "general")),
                "command": raw_cmd,
                "protocol": "redfish",
                "ok": False,
                "output": "",
                "error": prefix + redact_secrets(str(exc), secrets),
                "duration_ms": int((time.monotonic() - t0) * 1000),
                "structured": None,
                "unsupported": not_found,
            }


def _clean_ansi(text: str) -> str:
    return ANSI_RE.sub("", text).replace("\r\n", "\n").replace("\r", "\n")


class _PtySSHRunner:
    """Zero-dependency interactive SSH runner on Linux using stdlib pty + OpenSSH."""

    def __init__(self, device: dict[str, Any], timeout: int = 25, init_commands: list[str] | None = None) -> None:
        self.host = target_mgmt_ip(device, "ssh")
        self.port = int(device.get("ssh_port") or 22)
        self.user = str(device.get("ssh_user") or "")
        self.password = str(device.get("ssh_password") or "")
        self.enable_password = str(device.get("ssh_enable_password") or "")
        self.timeout = timeout
        self.init_commands = init_commands or []
        self._pid: int | None = None
        self._fd: int | None = None

    def __enter__(self) -> "_PtySSHRunner":
        self.connect()
        return self

    def __exit__(self, *_: Any) -> None:
        self.close()

    def _read_until(self, wait_max: float, idle_sec: float = 0.8, auth_mode: bool = False) -> str:
        assert self._fd is not None
        deadline = time.monotonic() + wait_max
        last_data = time.monotonic()
        buf = bytearray()
        sent_pw = False
        while time.monotonic() < deadline:
            r, _, _ = select.select([self._fd], [], [], 0.2)
            if r:
                try:
                    chunk = os.read(self._fd, 65535)
                except OSError:
                    break
                if not chunk:
                    break
                buf.extend(chunk)
                last_data = time.monotonic()
                tail = buf[-300:].decode("utf-8", errors="replace").lower()
                if auth_mode:
                    if "are you sure you want to continue connecting" in tail:
                        os.write(self._fd, b"yes\n")
                        continue
                    if not sent_pw and ("password:" in tail or "password :" in tail):
                        os.write(self._fd, (self.password + "\n").encode("utf-8"))
                        sent_pw = True
                        continue
                    if PROMPT_RE.search(_clean_ansi(tail).rstrip()):
                        break
                    if sent_pw and ("permission denied" in tail or "authentication failed" in tail):
                        raise RuntimeError("SSH 认证失败（用户名或密码错误）")
                else:
                    if "--more--" in tail or "---- more ----" in tail or "<more>" in tail:
                        os.write(self._fd, b" ")
                        continue
            else:
                if buf and (time.monotonic() - last_data) >= idle_sec:
                    cleaned = _clean_ansi(buf.decode("utf-8", errors="replace"))
                    last_line = cleaned.rstrip().splitlines()[-1] if cleaned.strip() else ""
                    if PROMPT_RE.search(last_line) or (not auth_mode and (time.monotonic() - last_data) >= idle_sec * 2.2):
                        break
        return _clean_ansi(buf.decode("utf-8", errors="replace"))

    def connect(self) -> None:
        if not (_HAS_PTY and shutil.which("ssh")):
            raise RuntimeError("当前环境不支持 pty/OpenSSH")
        pid, fd = pty.fork()
        if pid == 0:
            args = [
                "ssh",
                "-tt",
                "-p", str(self.port),
                "-o", "StrictHostKeyChecking=no",
                "-o", "UserKnownHostsFile=/dev/null",
                "-o", f"ConnectTimeout={min(self.timeout, 15)}",
                "-o", "NumberOfPasswordPrompts=1",
                f"{self.user}@{self.host}",
            ]
            os.execvp("ssh", args)
        self._pid = pid
        self._fd = fd
        try:
            fcntl.ioctl(fd, termios.TIOCSWINSZ, struct.pack("HHHH", 60, 220, 0, 0))
        except Exception:
            pass
        banner = self._read_until(wait_max=min(self.timeout, 20), idle_sec=0.8, auth_mode=True)
        if not PROMPT_RE.search(banner.rstrip().splitlines()[-1] if banner.strip() else ""):
            low = banner.lower()
            if "refused" in low or "timed out" in low or "no route" in low or "no matching" in low:
                raise RuntimeError(banner.strip()[-200:])
        if self.enable_password:
            out = self.exec_raw("enable", timeout=6)
            if "password" in out.lower():
                self.exec_raw(self.enable_password, timeout=6)
        for ic in self.init_commands:
            if ic.strip():
                self.exec_raw(ic.strip(), timeout=6)

    def exec_raw(self, command: str, timeout: int = 25) -> str:
        assert self._fd is not None
        # Drain stale buffer
        while True:
            r, _, _ = select.select([self._fd], [], [], 0.05)
            if not r:
                break
            try:
                if not os.read(self._fd, 65535):
                    break
            except OSError:
                break
        os.write(self._fd, (command + "\n").encode("utf-8"))
        raw = self._read_until(wait_max=float(timeout), idle_sec=0.9, auth_mode=False)
        lines = raw.splitlines()
        if lines and command.strip() in lines[0]:
            lines = lines[1:]
        if lines and PROMPT_RE.search(lines[-1].strip()):
            lines = lines[:-1]
        return "\n".join(lines).strip()

    def run_command(self, cmd: dict[str, Any], secrets: list[str]) -> dict[str, Any]:
        t0 = time.monotonic()
        raw_cmd = str(cmd.get("command") or "")
        to = int(cmd.get("timeout", self.timeout))
        try:
            out = self.exec_raw(raw_cmd, timeout=to)
            return {
                "command_id": str(cmd.get("id", raw_cmd)),
                "name": str(cmd.get("name", raw_cmd)),
                "category": str(cmd.get("category", "general")),
                "command": raw_cmd,
                "protocol": "ssh",
                "ok": True,
                "output": redact_secrets(out, secrets),
                "error": "",
                "duration_ms": int((time.monotonic() - t0) * 1000),
                "structured": None,
            }
        except Exception as exc:
            return {
                "command_id": str(cmd.get("id", raw_cmd)),
                "name": str(cmd.get("name", raw_cmd)),
                "category": str(cmd.get("category", "general")),
                "command": raw_cmd,
                "protocol": "ssh",
                "ok": False,
                "output": "",
                "error": redact_secrets(str(exc), secrets),
                "duration_ms": int((time.monotonic() - t0) * 1000),
                "structured": None,
            }

    def close(self) -> None:
        if self._fd is not None:
            try:
                os.write(self._fd, b"quit\nexit\n")
            except Exception:
                pass
            try:
                os.close(self._fd)
            except Exception:
                pass
            self._fd = None
        if self._pid is not None:
            try:
                os.kill(self._pid, 15)
                os.waitpid(self._pid, 0)
            except Exception:
                pass
            self._pid = None


class _ParamikoSSHRunner:
    def __init__(self, device: dict[str, Any], timeout: int = 25, interactive: bool = False, init_commands: list[str] | None = None) -> None:
        self.device = device
        self.timeout = timeout
        self.interactive = interactive
        self.init_commands = init_commands or []
        self._client = None
        self._shell = None

    def __enter__(self) -> "_ParamikoSSHRunner":
        c = paramiko.SSHClient()
        c.set_missing_host_key_policy(paramiko.AutoAddPolicy())
        c.connect(
            hostname=target_mgmt_ip(self.device, "ssh"),
            port=int(self.device.get("ssh_port") or 22),
            username=str(self.device.get("ssh_user") or ""),
            password=str(self.device.get("ssh_password") or ""),
            timeout=self.timeout,
            banner_timeout=self.timeout,
            auth_timeout=self.timeout,
            allow_agent=False,
            look_for_keys=False,
        )
        self._client = c
        if self.interactive:
            self._shell = c.invoke_shell(term="vt100", width=220, height=60)
            self._shell.settimeout(1.0)
            self._read_idle(3.0, 0.5)
            en_pw = str(self.device.get("ssh_enable_password") or "")
            if en_pw:
                out = self._shell_exec("enable", 5)
                if "password" in out.lower():
                    self._shell_exec(en_pw, 5)
            for ic in self.init_commands:
                if ic.strip():
                    self._shell_exec(ic.strip(), 6)
        return self

    def __exit__(self, *_: Any) -> None:
        if self._shell:
            try:
                self._shell.close()
            except Exception:
                pass
        if self._client:
            try:
                self._client.close()
            except Exception:
                pass

    def _read_idle(self, wait_max: float, idle_sec: float = 0.8) -> str:
        deadline = time.monotonic() + wait_max
        last_at = time.monotonic()
        chunks: list[str] = []
        while time.monotonic() < deadline:
            if self._shell.recv_ready():
                data = self._shell.recv(65535).decode("utf-8", errors="replace")
                if data:
                    chunks.append(data)
                    last_at = time.monotonic()
                    tail = data[-80:].lower()
                    if "--more--" in tail or "---- more ----" in tail or "<more>" in tail:
                        self._shell.send(" ")
                    continue
            else:
                if chunks and (time.monotonic() - last_at) >= idle_sec:
                    cleaned = _clean_ansi("".join(chunks))
                    last_line = cleaned.rstrip().splitlines()[-1] if cleaned.strip() else ""
                    if PROMPT_RE.search(last_line) or (time.monotonic() - last_at) >= idle_sec * 2:
                        break
                time.sleep(0.1)
        return _clean_ansi("".join(chunks))

    def _shell_exec(self, command: str, timeout: int) -> str:
        while self._shell.recv_ready():
            self._shell.recv(65535)
        self._shell.send(command + "\n")
        raw = self._read_idle(float(timeout), 0.8)
        lines = raw.splitlines()
        if lines and command.strip() in lines[0]:
            lines = lines[1:]
        if lines and PROMPT_RE.search(lines[-1].strip()):
            lines = lines[:-1]
        return "\n".join(lines).strip()

    def run_command(self, cmd: dict[str, Any], secrets: list[str]) -> dict[str, Any]:
        t0 = time.monotonic()
        raw_cmd = str(cmd.get("command") or "")
        to = int(cmd.get("timeout", self.timeout))
        try:
            if self.interactive and self._shell is not None:
                out = self._shell_exec(raw_cmd, to)
                err = ""
                ok = True
            else:
                _, stdout, stderr = self._client.exec_command(raw_cmd, timeout=to)
                out = stdout.read().decode("utf-8", errors="replace").strip()
                err = stderr.read().decode("utf-8", errors="replace").strip()
                rc = stdout.channel.recv_exit_status()
                ok = rc == 0 or (bool(out) and not err)
                if not ok and not err:
                    err = f"SSH 命令退出码 {rc}"
            return {
                "command_id": str(cmd.get("id", raw_cmd)),
                "name": str(cmd.get("name", raw_cmd)),
                "category": str(cmd.get("category", "general")),
                "command": raw_cmd,
                "protocol": "ssh",
                "ok": ok,
                "output": redact_secrets(out, secrets),
                "error": redact_secrets(err, secrets),
                "duration_ms": int((time.monotonic() - t0) * 1000),
                "structured": None,
            }
        except Exception as exc:
            return {
                "command_id": str(cmd.get("id", raw_cmd)),
                "name": str(cmd.get("name", raw_cmd)),
                "category": str(cmd.get("category", "general")),
                "command": raw_cmd,
                "protocol": "ssh",
                "ok": False,
                "output": "",
                "error": redact_secrets(str(exc), secrets),
                "duration_ms": int((time.monotonic() - t0) * 1000),
                "structured": None,
            }


def open_ssh_runner(device: dict[str, Any], timeout: int, init_commands: list[str]):
    if paramiko is not None:
        interactive = bool(init_commands) or device.get("device_type") in {"switch", "storage"}
        return _ParamikoSSHRunner(device, timeout=timeout, interactive=interactive, init_commands=init_commands)
    if _HAS_PTY and shutil.which("ssh"):
        return _PtySSHRunner(device, timeout=timeout, init_commands=init_commands)
    raise RuntimeError("当前环境未检测到 paramiko 或 Linux OpenSSH+pty；建议在 Linux 跳板机运行或安装 paramiko")


def _detect_ipmitool() -> str | None:
    bundled_name = "ipmitool.exe" if sys.platform == "win32" else "ipmitool"
    bundled = BASE_DIR / "runtime" / "ipmitool" / bundled_name
    if bundled.is_file():
        return str(bundled)
    found = shutil.which("ipmitool")
    if found:
        return found
    return None


def _exec_pyghmi_cmd(ipmi_cmd: Any, command_str: str) -> tuple[bool, str, str]:
    norm = " ".join(command_str.lower().split())
    try:
        if norm.startswith("power status") or norm == "chassis power status":
            res = ipmi_cmd.get_power()
            return True, f"Chassis Power is {res.get('powerstate', 'unknown')}", ""
        if norm.startswith("mc info"):
            info = ipmi_cmd.get_bmc_version()
            if isinstance(info, dict):
                return True, "\n".join(f"{k}: {v}" for k, v in info.items()), ""
            return True, f"BMC Version: {info}", ""
        if norm.startswith("fru"):
            lines: list[str] = []
            for name, data in ipmi_cmd.get_inventory():
                lines.append(f"FRU Device Description : {name}")
                if isinstance(data, dict):
                    for k, v in data.items():
                        lines.append(f"  {k:22s}: {v}")
                lines.append("")
            return True, "\n".join(lines).strip() or "无 FRU 数据", ""
        if norm.startswith(("sdr", "sensor")):
            lines = []
            for reading in ipmi_cmd.get_sensor_data():
                name = getattr(reading, "name", "")
                value = getattr(reading, "value", "")
                units = getattr(reading, "units", "")
                states = getattr(reading, "states", [])
                health = getattr(reading, "health", 0)
                state_str = ",".join(states) if states else ("ok" if health == 0 else f"health={health}")
                val_str = f"{value} {units}".strip() if value is not None else "na"
                lines.append(f"{name:28s} | {val_str:16s} | {state_str}")
            return True, "\n".join(lines) or "无传感器数据", ""
        if norm.startswith("sel"):
            events = ipmi_cmd.get_event_log()
            lines = []
            for ev in events:
                if isinstance(ev, dict):
                    lines.append(f"{ev.get('timestamp', '')} | {ev.get('severity', '')} | {ev.get('component', '')} | {ev.get('event', '')}")
                else:
                    lines.append(str(ev))
            return True, "\n".join(lines) or "SEL 日志为空", ""
        if norm.startswith("chassis status"):
            pw = ipmi_cmd.get_power()
            hl = ipmi_cmd.get_health()
            lines = [f"System Power : {pw.get('powerstate', 'unknown')}"]
            if isinstance(hl, dict):
                lines.append(f"Health Code  : {hl.get('health', 'unknown')}")
                for b in hl.get("badreadings", []):
                    lines.append(f"Bad Reading  : {b}")
            return True, "\n".join(lines), ""
        if norm.startswith("lan print"):
            cfg = ipmi_cmd.get_net_configuration()
            lines = [f"{k}: {v}" for k, v in (cfg.items() if isinstance(cfg, dict) else [])]
            return True, "\n".join(lines) or str(cfg), ""
        return False, "", f"内置 pyghmi 暂不支持指令「{command_str}」，请安装外部 ipmitool 或改用 Redfish"
    except Exception as exc:
        return False, "", str(exc)


class _IpmiRunner:
    def __init__(self, device: dict[str, Any], timeout: int = 20) -> None:
        self.host = target_mgmt_ip(device, "ipmi")
        self.port = int(device.get("ipmi_port") or 623)
        self.user = str(device.get("ipmi_user") or "")
        self.pwd = str(device.get("ipmi_password") or "")
        self.timeout = timeout
        self.binary = _detect_ipmitool()
        self.backend = "ipmitool" if self.binary else ("pyghmi" if _PyghmiCommand is not None else "none")
        self._pyghmi_cmd: Any = None

    def __enter__(self) -> "_IpmiRunner":
        if self.backend == "none":
            raise RuntimeError("当前环境未检测到 ipmitool 或内置 pyghmi IPMI 组件")
        if self.backend == "pyghmi":
            self._pyghmi_cmd = _PyghmiCommand(bmc=self.host, userid=self.user, password=self.pwd, port=self.port, keepalive=False)
        return self

    def __exit__(self, *_: Any) -> None:
        if self._pyghmi_cmd is not None:
            try:
                self._pyghmi_cmd.ipmi_session.logout()
            except Exception:
                pass
            self._pyghmi_cmd = None

    def run_command(self, cmd: dict[str, Any], secrets: list[str]) -> dict[str, Any]:
        t0 = time.monotonic()
        raw_cmd = str(cmd.get("command") or "")
        if self.binary:
            env = dict(os.environ)
            env["IPMI_PASSWORD"] = self.pwd
            args = [self.binary, "-I", "lanplus", "-H", self.host, "-p", str(self.port), "-U", self.user, "-E", *raw_cmd.split()]
            try:
                proc = subprocess.run(args, env=env, capture_output=True, text=True, timeout=int(cmd.get("timeout", self.timeout)), encoding="utf-8", errors="replace")
                ok = proc.returncode == 0
                out, err = proc.stdout.strip(), (proc.stderr.strip() if not ok else "")
            except Exception as exc:
                ok, out, err = False, "", str(exc)
        else:
            ok, out, err = _exec_pyghmi_cmd(self._pyghmi_cmd, raw_cmd)
        return {
            "command_id": str(cmd.get("id", raw_cmd)),
            "name": str(cmd.get("name", raw_cmd)),
            "category": str(cmd.get("category", "general")),
            "command": raw_cmd,
            "protocol": f"ipmi({self.backend})",
            "ok": ok,
            "output": redact_secrets(out, secrets),
            "error": redact_secrets(err, secrets),
            "duration_ms": int((time.monotonic() - t0) * 1000),
            "structured": None,
            "unsupported": False,
        }


# ---------------------------------------------------------------------------
# Device Inspection Runner & Tarball Packager
# ---------------------------------------------------------------------------

def render_raw_text(device: dict[str, Any], tool_runs: list[dict[str, Any]], started_at: str) -> str:
    lines = [
        "=" * 78,
        f"设备名称   : {device.get('name', '')}",
        f"管理 IP    : {device.get('ip', '')}",
        f"BMC IP     : {device.get('bmc_ip', '') or '-'}",
        f"设备类型   : {device.get('device_type', '')}",
        f"厂家 / 型号: {device.get('vendor', '')} / {device.get('model', '')}",
        f"序列号(SN) : {device.get('serial_number', '')}",
        f"巡检时间   : {started_at}",
        "=" * 78,
        "",
    ]
    for run in tool_runs:
        lines.append(f"### 指令集: {run['tool_name']} ({run['tool_id']}) | 协议: {run['protocol']}")
        if run.get("connection_error"):
            lines.append(f"[连接失败] {run['connection_error']}")
            lines.append("")
            continue
        for c in run.get("commands") or []:
            st = "OK" if c.get("ok") else ("N/A" if c.get("unsupported") else "ERROR")
            lines.append(f"--- [{st}] {c['name']} | {c['command']} ({c['duration_ms']}ms) ---")
            if c.get("output"):
                lines.append(c["output"])
            if c.get("error"):
                lines.append(f"[STDERR/ERR] {c['error']}")
            lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def inspect_device(
    device: dict[str, Any],
    all_tools: list[dict[str, Any]],
    allowed_protocols: list[str] | None,
    timeout: int,
    redact: bool,
    run_dir: Path,
) -> dict[str, Any]:
    started_at = now_iso()
    secrets = [
        str(device.get("redfish_password") or ""),
        str(device.get("ipmi_password") or ""),
        str(device.get("ssh_password") or ""),
        str(device.get("ssh_enable_password") or ""),
    ] if redact else []

    tools = match_tools(device, all_tools, allowed_protocols)
    display_addr = str(device.get("bmc_ip") or device.get("ip") or "").strip()
    safe_dev = f"{safe_filename(device.get('name', 'dev'))}_{safe_filename(display_addr or device['id'])}"
    json_path = run_dir / f"{safe_dev}.json"
    txt_path = run_dir / f"{safe_dev}.txt"

    if not display_addr:
        rec = {
            "device_id": device["id"],
            "device_name": device.get("name", ""),
            "ip": "",
            "bmc_ip": "",
            "device_type": device.get("device_type", "server"),
            "vendor": device.get("vendor", "通用"),
            "model": device.get("model", ""),
            "serial_number": device.get("serial_number", ""),
            "location": device.get("location", ""),
            "role": device.get("role", ""),
            "inspected_at": started_at,
            "status": "skipped",
            "error": "尚未填写 BMC/带外IP，请补填后再巡检",
            "commands_ok": 0,
            "commands_failed": 0,
            "commands_unsupported": 0,
            "connection_errors": 0,
            "tool_runs": [],
            "raw_txt_file": txt_path.name,
            "raw_json_file": json_path.name,
        }
        json_path.write_text(json.dumps(rec, ensure_ascii=False, indent=2), encoding="utf-8")
        txt_path.write_text(render_raw_text(device, [], started_at) + f"\n[跳过] {rec['error']}\n", encoding="utf-8")
        return rec

    if not tools:
        rec = {
            "device_id": device["id"],
            "device_name": device.get("name", ""),
            "ip": device.get("ip", ""),
            "bmc_ip": device.get("bmc_ip", ""),
            "device_type": device.get("device_type", "server"),
            "vendor": device.get("vendor", "通用"),
            "model": device.get("model", ""),
            "serial_number": device.get("serial_number", ""),
            "location": device.get("location", ""),
            "role": device.get("role", ""),
            "inspected_at": started_at,
            "status": "skipped",
            "error": "未匹配到可用的巡检指令集或未填写对应协议用户名",
            "commands_ok": 0,
            "commands_failed": 0,
            "connection_errors": 0,
            "tool_runs": [],
            "raw_txt_file": txt_path.name,
            "raw_json_file": json_path.name,
        }
        json_path.write_text(json.dumps(rec, ensure_ascii=False, indent=2), encoding="utf-8")
        txt_path.write_text(render_raw_text(device, [], started_at) + f"\n[跳过] {rec['error']}\n", encoding="utf-8")
        return rec

    tool_runs: list[dict[str, Any]] = []
    total_ok = 0
    total_fail = 0
    total_unsupported = 0
    conn_errors = 0

    for tool in tools:
        # Stop fallback chain once a higher-priority protocol has already collected data
        if total_ok > 0:
            break
        proto = str(tool.get("protocol") or "ssh")
        enabled_cmds = [c for c in (tool.get("commands") or []) if c.get("enabled", True)]
        run_entry: dict[str, Any] = {
            "tool_id": tool["id"],
            "tool_name": tool.get("name", tool["id"]),
            "protocol": proto,
            "connection_error": "",
            "commands": [],
            "ok_count": 0,
            "fail_count": 0,
            "unsupported_count": 0,
        }
        if enabled_cmds:
            try:
                if proto == "redfish":
                    with StdlibRedfishClient(device, timeout=timeout) as rf:
                        for c in enabled_cmds:
                            run_entry["commands"].append(rf.run_command(c, secrets))
                elif proto == "ssh":
                    init_cmds = list(tool.get("ssh_init_commands") or [])
                    with open_ssh_runner(device, timeout=timeout, init_commands=init_cmds) as ssh:
                        for c in enabled_cmds:
                            run_entry["commands"].append(ssh.run_command(c, secrets))
                elif proto == "ipmi":
                    with _IpmiRunner(device, timeout=timeout) as ipmi:
                        for c in enabled_cmds:
                            run_entry["commands"].append(ipmi.run_command(c, secrets))
                else:
                    run_entry["connection_error"] = f"不支持的协议：{proto}"
            except Exception as exc:
                run_entry["connection_error"] = redact_secrets(str(exc), secrets)

        run_entry["ok_count"] = sum(1 for c in run_entry["commands"] if c.get("ok"))
        run_entry["unsupported_count"] = sum(1 for c in run_entry["commands"] if (not c.get("ok")) and c.get("unsupported"))
        run_entry["fail_count"] = sum(1 for c in run_entry["commands"] if (not c.get("ok")) and not c.get("unsupported"))
        total_ok += run_entry["ok_count"]
        total_fail += run_entry["fail_count"]
        total_unsupported += run_entry["unsupported_count"]
        if run_entry["connection_error"]:
            conn_errors += 1
        tool_runs.append(run_entry)

    # Simplified execution semantics: any collected data => inspection succeeded (alarms are analyzed in report stage)
    status = "success" if total_ok > 0 else "failed"

    rec = {
        "device_id": device["id"],
        "device_name": device.get("name", ""),
        "ip": device.get("ip") or device.get("bmc_ip", ""),
        "bmc_ip": device.get("bmc_ip", ""),
        "device_type": device.get("device_type", "server"),
        "vendor": device.get("vendor", "通用"),
        "model": device.get("model", ""),
        "serial_number": device.get("serial_number", ""),
        "location": device.get("location", ""),
        "role": device.get("role", ""),
        "inspected_at": started_at,
        "status": status,
        "commands_ok": total_ok,
        "commands_failed": total_fail,
        "commands_unsupported": total_unsupported,
        "connection_errors": conn_errors,
        "tool_runs": tool_runs,
        "raw_txt_file": txt_path.name,
        "raw_json_file": json_path.name,
    }
    json_path.write_text(json.dumps(rec, ensure_ascii=False, indent=2), encoding="utf-8")
    txt_path.write_text(render_raw_text(device, tool_runs, started_at), encoding="utf-8")
    return rec


def print_env_check() -> None:
    safe_print("=== 运行环境检测 ===")
    safe_print(f"Python 版本   : {sys.version.split()[0]} ({sys.platform})")
    safe_print("Excel 读取    : 内置纯标准库 XLSX 解析器（可用，无需 openpyxl）")
    safe_print("Redfish 协议  : 内置 urllib HTTPS（可用，无需 httpx）")
    if paramiko is not None:
        safe_print(f"SSH 协议      : paramiko {getattr(paramiko, '__version__', '')}（已就绪，支持 Linux/Windows）")
    elif _HAS_PTY and shutil.which("ssh"):
        safe_print("SSH 协议      : Linux OpenSSH + 内置 pty（可用，无需 paramiko）")
    else:
        safe_print("SSH 协议      : [不可用] 未检测到 paramiko 或 Linux OpenSSH+pty")
    ipmitool = _detect_ipmitool()
    if ipmitool:
        safe_print(f"IPMI 协议     : ipmitool ({ipmitool})")
    elif _PyghmiCommand is not None:
        safe_print("IPMI 协议     : 内置纯 Python pyghmi（已就绪，免安装 ipmitool）")
    else:
        rpm = BASE_DIR / "runtime" / "ipmitool" / "ipmitool-1.8.18-19.el8.x86_64.rpm"
        hint = f"（runtime/ipmitool/ 已附离线 RPM：{rpm.name}）" if rpm.is_file() else "（可选）"
        safe_print(f"IPMI 协议     : 未检测到 ipmitool 或 pyghmi {hint}")


def main() -> int:
    parser = argparse.ArgumentParser(description="InspectTool 离线单客户巡检与日志打包工具")
    parser.add_argument("--excel", default="", help="设备清单路径（默认自动寻找 device_list.xlsx / device_list.json）")
    parser.add_argument("--tools-dir", default="", help="指令集目录（默认 ./tools）")
    parser.add_argument("--output-dir", default="", help="日志与 tar.gz 输出目录（默认 ./output）")
    parser.add_argument("--customer", default="", help="客户名称（默认读取 config.json）")
    parser.add_argument("--protocols", default="", help="限定协议列表，逗号分隔，如 ssh,redfish")
    parser.add_argument("--only-type", default="", help="仅巡检指定类型，逗号分隔，如 server,storage,switch")
    parser.add_argument("--concurrency", type=int, default=0, help="并发线程数")
    parser.add_argument("--timeout", type=int, default=0, help="单指令/连接超时秒数")
    parser.add_argument("--no-redact", action="store_true", help="不在日志中隐藏密码（默认隐藏）")
    parser.add_argument("--check", action="store_true", help="仅检测环境能力")
    parser.add_argument("--dry-run", action="store_true", help="仅校验设备清单与指令匹配，不实际连接设备")
    args = parser.parse_args()

    if args.check:
        print_env_check()
        return 0

    cfg: dict[str, Any] = {}
    cfg_path = BASE_DIR / "config.json"
    if cfg_path.exists():
        try:
            cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
        except Exception:
            cfg = {}

    customer_name = args.customer.strip() or str(cfg.get("customer_name") or "客户现场").strip()
    timeout = args.timeout if args.timeout > 0 else int(cfg.get("timeout") or 25)
    concurrency = args.concurrency if args.concurrency > 0 else int(cfg.get("concurrency") or 5)
    redact = (not args.no_redact) and bool(cfg.get("redact_secrets", True))
    allowed_protos = [p.strip().lower() for p in args.protocols.split(",") if p.strip()] or None
    only_types = {t.strip().lower() for t in args.only_type.split(",") if t.strip()}

    # Locate device list (prefer device_list.xlsx!)
    dev_path: Path | None = Path(args.excel) if args.excel else None
    if dev_path is None:
        for cand in ("device_list.xlsx", "devices.json", "device_list.json", "device_list.csv"):
            p = BASE_DIR / cand
            if p.exists():
                dev_path = p
                break
    if dev_path is None or not dev_path.exists():
        safe_print("[错误] 未找到设备清单文件（device_list.xlsx / device_list.json / device_list.csv）。")
        return 1

    tools_dir = Path(args.tools_dir) if args.tools_dir else (BASE_DIR / "tools")
    out_root = Path(args.output_dir) if args.output_dir else (BASE_DIR / "output")

    safe_print("=" * 64)
    safe_print(f"  InspectTool 离线巡检收集器 | 客户：{customer_name}")
    safe_print(f"  设备清单：{dev_path.name}")
    safe_print("=" * 64)
    print_env_check()

    try:
        devices = load_devices_file(dev_path)
    except Exception as exc:
        safe_print(f"\n[错误] 读取设备清单失败：{exc}")
        return 1

    if only_types:
        devices = [d for d in devices if str(d.get("device_type") or "").lower() in only_types]

    tools = load_tools(tools_dir)
    safe_print(f"\n已加载有效设备：{len(devices)} 台 | 巡检指令集：{len(tools)} 套")
    if not devices:
        safe_print("[提示] 没有可执行的设备（请确认 Excel 中「业务/管理IP*」已填写）。")
        return 1

    if args.dry_run:
        safe_print("\n--- Dry Run 匹配预览 ---")
        for d in devices:
            matched = match_tools(d, tools, allowed_protos)
            m_desc = ", ".join(f"{t['id']}({t['protocol']})" for t in matched) or "未匹配(检查协议账号)"
            safe_print(f"  - {d['name']} ({d['ip']}) [{d['device_type']}/{d['vendor']}] 首选:{','.join(d['preferred_protocols'])} => {m_desc}")
        return 0

    now = datetime.datetime.now()
    date_str = now.strftime("%Y-%m-%d")
    time_str = now.strftime("%H-%M-%S")
    ts_tag = now.strftime("%Y%m%d_%H%M%S")
    run_dir = out_root / date_str / time_str
    run_dir.mkdir(parents=True, exist_ok=True)

    started_at = now_iso()
    workers = max(1, min(concurrency, len(devices), 20))
    safe_print(f"\n开始执行巡检（并发 {workers}，超时 {timeout}s）...\n")

    results: list[dict[str, Any]] = []
    manifest_devices: list[dict[str, Any]] = []
    counts = {"success": 0, "failed": 0, "skipped": 0}
    done = 0

    with ThreadPoolExecutor(max_workers=workers) as pool:
        futs = {pool.submit(inspect_device, d, tools, allowed_protos, timeout, redact, run_dir): d for d in devices}
        for fut in as_completed(futs):
            d = futs[fut]
            done += 1
            try:
                rec = fut.result()
            except Exception as exc:
                rec = {
                    "device_id": d["id"],
                    "device_name": d.get("name", ""),
                    "ip": d.get("ip", ""),
                    "device_type": d.get("device_type", ""),
                    "vendor": d.get("vendor", ""),
                    "status": "failed",
                    "error": str(exc),
                    "commands_ok": 0,
                    "commands_failed": 0,
                    "raw_txt_file": "",
                    "raw_json_file": "",
                }
            st = str(rec.get("status") or "failed")
            counts[st] = counts.get(st, 0) + 1
            results.append(rec)
            manifest_devices.append({
                "device_id": rec.get("device_id", ""),
                "device_name": rec.get("device_name", ""),
                "ip": rec.get("ip", ""),
                "device_type": rec.get("device_type", ""),
                "vendor": rec.get("vendor", ""),
                "model": rec.get("model", ""),
                "serial_number": rec.get("serial_number", ""),
                "status": st,
                "commands_ok": rec.get("commands_ok", 0),
                "commands_failed": rec.get("commands_failed", 0),
                "commands_unsupported": rec.get("commands_unsupported", 0),
                "raw_txt_file": rec.get("raw_txt_file", ""),
                "raw_json_file": rec.get("raw_json_file", ""),
                "error": rec.get("error", ""),
            })
            st_cn = {"success": "成功", "failed": "失败", "skipped": "跳过"}.get(st, st.upper())
            safe_print(f"  [{done}/{len(devices)}] {rec.get('device_name')} ({rec.get('ip')}) -> {st_cn} (采集 {rec.get('commands_ok', 0)} 项)")

    manifest = {
        "job_id": f"portable_{uuid.uuid4().hex[:10]}",
        "source": "portable_inspector",
        "portable_bundle": True,
        "customer_name": customer_name,
        "date_str": date_str,
        "time_str": time_str,
        "started_at": started_at,
        "finished_at": now_iso(),
        "total": len(devices),
        "succeeded": counts["success"],
        "partial": 0,
        "failed": counts["failed"],
        "skipped": counts["skipped"],
        "devices": manifest_devices,
    }
    (run_dir / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")

    # Summary text
    sum_lines = [
        f"客户名称: {customer_name}",
        f"巡检时间: {started_at} ~ {manifest['finished_at']}",
        f"统计结果: 共 {len(devices)} 台 | 成功 {counts['success']} | 失败 {counts['failed']} | 跳过 {counts['skipped']}",
        "",
        "设备明细:",
    ]
    for m in manifest_devices:
        sum_lines.append(f"  - [{m['status']}] {m['device_name']} ({m['ip']}) {m['device_type']}/{m['vendor']} OK={m['commands_ok']} ERR={m['commands_failed']} {m.get('error', '')}")
    (run_dir / "summary.txt").write_text("\n".join(sum_lines) + "\n", encoding="utf-8")

    # Pack into .tar.gz (explicitly EXCLUDES device_list.xlsx / passwords!)
    archive_name = f"{safe_filename(customer_name)}_巡检日志_{ts_tag}.tar.gz"
    archive_path = out_root / archive_name
    arc_prefix = f"{date_str}/{time_str}"
    with tarfile.open(archive_path, "w:gz") as tf:
        for f in sorted(run_dir.iterdir()):
            if f.is_file():
                tf.add(f, arcname=f"{arc_prefix}/{f.name}")

    safe_print("\n" + "=" * 64)
    safe_print(f"巡检完成：成功 {counts['success']} | 失败 {counts['failed']} | 跳过 {counts['skipped']}")
    safe_print(f"打包完成：{archive_path}")
    safe_print("请将该 .tar.gz 文件带回并导入 InspectTool →「诊断日志与导入」生成 Word 报告。")
    safe_print("=" * 64)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
