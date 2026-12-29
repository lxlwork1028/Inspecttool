"""Atomic JSON storage for customers, device lists, and app settings."""

from __future__ import annotations

import json
import os
import shutil
import threading
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any

from app.config import (
    CUSTOMERS_FILE,
    DATA_DIR,
    LOG_DIR,
    SETTINGS_FILE,
    customer_device_file,
    customer_dir,
    customer_log_dir,
    customer_report_dir,
    ensure_base_dirs,
    sanitize_segment,
)
from app.models import AppSettings, default_protocols_for_type

_LOCK = threading.RLock()


def now_iso() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def read_json(path: Path, default: Any = None) -> Any:
    if not path.exists():
        return default
    with path.open("r", encoding="utf-8") as fh:
        return json.load(fh)


def write_json_atomic(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_suffix(path.suffix + f".{uuid.uuid4().hex[:8]}.tmp")
    with tmp_path.open("w", encoding="utf-8") as fh:
        json.dump(data, fh, ensure_ascii=False, indent=2)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp_path, path)


# ---------- Settings ----------

def load_settings() -> AppSettings:
    ensure_base_dirs()
    with _LOCK:
        raw = read_json(SETTINGS_FILE, None)
        if not raw:
            settings = AppSettings()
            write_json_atomic(SETTINGS_FILE, settings.model_dump())
            return settings
        return AppSettings.model_validate(raw)


def save_settings(settings: AppSettings) -> AppSettings:
    ensure_base_dirs()
    with _LOCK:
        write_json_atomic(SETTINGS_FILE, settings.model_dump())
    return settings


def mask_secret(value: str) -> str:
    if not value:
        return ""
    if len(value) <= 6:
        return "*" * len(value)
    return f"{value[:3]}{'*' * min(8, len(value) - 6)}{value[-3:]}"


# ---------- Customers ----------

def _load_customers_raw() -> list[dict[str, Any]]:
    ensure_base_dirs()
    items = read_json(CUSTOMERS_FILE, [])
    if not isinstance(items, list):
        items = []
    # Also auto-discover any manually dropped customer directory with device_list.json
    known = {c["name"] for c in items if isinstance(c, dict) and "name" in c}
    changed = False
    for child in sorted(DATA_DIR.iterdir()):
        if not child.is_dir():
            continue
        if child.name.startswith("_") or child.name.lower() == "inspect":
            continue
        if child.name not in known and (child / "device_list.json").exists():
            items.append({
                "name": child.name,
                "description": "自动识别的数据目录",
                "contact": "",
                "location": "",
                "created_at": now_iso(),
                "updated_at": now_iso(),
            })
            known.add(child.name)
            changed = True
    if changed:
        write_json_atomic(CUSTOMERS_FILE, items)
    return items


def list_customers() -> list[dict[str, Any]]:
    with _LOCK:
        items = _load_customers_raw()
        result: list[dict[str, Any]] = []
        for item in items:
            name = item["name"]
            devices = load_devices_unsafe(name)
            type_counts: dict[str, int] = {"server": 0, "storage": 0, "switch": 0, "virtualization": 0, "other": 0}
            for d in devices:
                t = d.get("device_type", "other")
                type_counts[t] = type_counts.get(t, 0) + 1
            rep_dir = customer_report_dir(name)
            report_count = len(list(rep_dir.rglob("*.docx"))) if rep_dir.exists() else 0
            log_base = customer_log_dir(name)
            run_count = 0
            if log_base.exists():
                for day_dir in log_base.iterdir():
                    if day_dir.is_dir():
                        run_count += sum(1 for t_dir in day_dir.iterdir() if t_dir.is_dir())
            result.append({
                **item,
                "device_count": len(devices),
                "type_counts": type_counts,
                "report_count": report_count,
                "inspection_run_count": run_count,
                "device_list_path": f"data/{name}/device_list.json",
                "report_dir_path": f"data/{name}/report/",
                "log_dir_path": f"log/{name}/",
            })
        return result


def get_customer(name: str) -> dict[str, Any] | None:
    safe_name = sanitize_segment(name, "客户名称")
    for item in list_customers():
        if item["name"] == safe_name:
            return item
    return None


def create_customer(name: str, description: str = "", contact: str = "", location: str = "") -> dict[str, Any]:
    safe_name = sanitize_segment(name, "客户名称")
    if safe_name.lower() == "inspect":
        raise ValueError("客户名称不能为保留名 inspect")
    with _LOCK:
        items = _load_customers_raw()
        if any(c["name"] == safe_name for c in items):
            raise ValueError(f"客户「{safe_name}」已存在")
        now = now_iso()
        record = {
            "name": safe_name,
            "description": description.strip(),
            "contact": contact.strip(),
            "location": location.strip(),
            "created_at": now,
            "updated_at": now,
        }
        items.append(record)
        write_json_atomic(CUSTOMERS_FILE, items)
        c_dir = customer_dir(safe_name)
        c_dir.mkdir(parents=True, exist_ok=True)
        (c_dir / "report").mkdir(parents=True, exist_ok=True)
        customer_log_dir(safe_name).mkdir(parents=True, exist_ok=True)
        dev_file = customer_device_file(safe_name)
        if not dev_file.exists():
            save_devices_unsafe(safe_name, [])
        return get_customer(safe_name) or record


def update_customer(
    name: str,
    new_name: str | None = None,
    description: str | None = None,
    contact: str | None = None,
    location: str | None = None,
) -> dict[str, Any]:
    old_name = sanitize_segment(name, "客户名称")
    with _LOCK:
        items = _load_customers_raw()
        idx = next((i for i, c in enumerate(items) if c["name"] == old_name), None)
        if idx is None:
            raise FileNotFoundError(f"客户「{old_name}」不存在")
        target_name = old_name
        if new_name is not None and new_name.strip() and new_name.strip() != old_name:
            target_name = sanitize_segment(new_name, "新客户名称")
            if target_name.lower() == "inspect":
                raise ValueError("客户名称不能为保留名 inspect")
            if any(c["name"] == target_name for c in items):
                raise ValueError(f"客户「{target_name}」已存在")
            old_dir = customer_dir(old_name)
            new_dir = customer_dir(target_name)
            if old_dir.exists():
                old_dir.rename(new_dir)
            old_log = customer_log_dir(old_name)
            new_log = customer_log_dir(target_name)
            if old_log.exists():
                old_log.rename(new_log)
            items[idx]["name"] = target_name
        if description is not None:
            items[idx]["description"] = description.strip()
        if contact is not None:
            items[idx]["contact"] = contact.strip()
        if location is not None:
            items[idx]["location"] = location.strip()
        items[idx]["updated_at"] = now_iso()
        write_json_atomic(CUSTOMERS_FILE, items)
        return get_customer(target_name) or items[idx]


def delete_customer(name: str, delete_logs: bool = False) -> None:
    safe_name = sanitize_segment(name, "客户名称")
    with _LOCK:
        items = _load_customers_raw()
        new_items = [c for c in items if c["name"] != safe_name]
        if len(new_items) == len(items):
            raise FileNotFoundError(f"客户「{safe_name}」不存在")
        write_json_atomic(CUSTOMERS_FILE, new_items)
        c_dir = customer_dir(safe_name)
        if c_dir.exists():
            shutil.rmtree(c_dir)
        if delete_logs:
            l_dir = customer_log_dir(safe_name)
            if l_dir.exists():
                shutil.rmtree(l_dir)


# ---------- Devices ----------

def _device_primary_addr(dev: dict[str, Any]) -> str:
    return str(dev.get("bmc_ip") or dev.get("ip") or "").strip()


def _normalize_device_record(customer_name: str, dev: dict[str, Any]) -> dict[str, Any]:
    now = now_iso()
    record = dict(dev)
    if not record.get("id"):
        record["id"] = uuid.uuid4().hex[:12]
    record["customer_name"] = customer_name
    record["ip"] = str(record.get("ip", "") or "").strip()
    record["bmc_ip"] = str(record.get("bmc_ip", "") or "").strip()
    if not record.get("name"):
        record["name"] = record["bmc_ip"] or record["ip"] or "未命名设备"
    record.setdefault("device_type", "server")
    record.setdefault("vendor", "通用")
    record.setdefault("model", "")
    record.setdefault("serial_number", "")
    record.setdefault("role", "")
    record.setdefault("location", "")
    if not record.get("preferred_protocols"):
        record["preferred_protocols"] = default_protocols_for_type(str(record.get("device_type") or "server"))
    record.setdefault("bmc_ip", "")
    record.setdefault("redfish_port", 443)
    record.setdefault("redfish_user", "")
    record.setdefault("redfish_password", "")
    record.setdefault("ipmi_port", 623)
    record.setdefault("ipmi_user", "")
    record.setdefault("ipmi_password", "")
    record.setdefault("ssh_port", 22)
    record.setdefault("ssh_user", "")
    record.setdefault("ssh_password", "")
    record.setdefault("ssh_enable_password", "")
    record.setdefault("verify_ssl", False)
    record.setdefault("default_tool_id", "")
    record.setdefault("tags", [])
    record.setdefault("notes", "")
    record.setdefault("enabled", True)
    record.setdefault("asset_info", {})
    record.setdefault("last_inspection_at", "")
    record.setdefault("last_health_status", "unknown")
    record.setdefault("created_at", now)
    record["updated_at"] = record.get("updated_at") or now
    return record


def load_devices_unsafe(customer_name: str) -> list[dict[str, Any]]:
    dev_file = customer_device_file(customer_name)
    raw = read_json(dev_file, None)
    if raw is None:
        return []
    # Support both {"customer": ..., "devices": [...]} and bare [...] for manual JSON drops
    if isinstance(raw, dict):
        devices = raw.get("devices", [])
    elif isinstance(raw, list):
        devices = raw
    else:
        devices = []
    return [
        _normalize_device_record(customer_name, d)
        for d in devices
        if isinstance(d, dict) and (d.get("ip") or d.get("bmc_ip") or d.get("name") or d.get("model") or d.get("serial_number"))
    ]


def save_devices_unsafe(customer_name: str, devices: list[dict[str, Any]]) -> list[dict[str, Any]]:
    normalized = [_normalize_device_record(customer_name, d) for d in devices]
    payload = {
        "schema_version": "1.0",
        "customer_name": customer_name,
        "updated_at": now_iso(),
        "device_count": len(normalized),
        "devices": normalized,
    }
    write_json_atomic(customer_device_file(customer_name), payload)
    return normalized


def ensure_customer_exists(customer_name: str) -> str:
    safe_name = sanitize_segment(customer_name, "客户名称")
    items = _load_customers_raw()
    if not any(c["name"] == safe_name for c in items):
        raise FileNotFoundError(f"客户「{safe_name}」不存在")
    return safe_name


def list_devices(customer_name: str) -> list[dict[str, Any]]:
    with _LOCK:
        safe_name = ensure_customer_exists(customer_name)
        return load_devices_unsafe(safe_name)


def add_device(customer_name: str, payload: dict[str, Any]) -> dict[str, Any]:
    with _LOCK:
        safe_name = ensure_customer_exists(customer_name)
        devices = load_devices_unsafe(safe_name)
        dtype = payload.get("device_type", "server")
        addr = _device_primary_addr(payload)
        name = str(payload.get("name") or "").strip()
        if addr:
            if any(_device_primary_addr(d) == addr and d.get("device_type") == dtype for d in devices):
                raise ValueError(f"同类型下已存在地址为 {addr} 的设备")
        elif not name:
            raise ValueError("设备名称和 BMC/带外IP 至少填写一项")
        elif any(str(d.get("name") or "").strip().lower() == name.lower() and d.get("device_type") == dtype for d in devices):
            raise ValueError(f"同类型下已存在名为「{name}」的设备")
        now = now_iso()
        new_dev = _normalize_device_record(safe_name, {**payload, "id": uuid.uuid4().hex[:12], "created_at": now, "updated_at": now})
        devices.append(new_dev)
        save_devices_unsafe(safe_name, devices)
        return new_dev


def batch_add_or_upsert_devices(customer_name: str, payloads: list[dict[str, Any]], update_existing: bool = True) -> dict[str, Any]:
    with _LOCK:
        safe_name = ensure_customer_exists(customer_name)
        devices = load_devices_unsafe(safe_name)
        by_addr: dict[str, int] = {}
        by_name: dict[tuple[str, str], int] = {}
        for i, d in enumerate(devices):
            a = _device_primary_addr(d)
            if a:
                by_addr[a] = i
            nm = str(d.get("name") or "").strip().lower()
            if nm:
                by_name[(nm, str(d.get("device_type") or "server"))] = i
        added = 0
        updated = 0
        skipped = 0
        now = now_iso()
        for item in payloads:
            addr = _device_primary_addr(item)
            name = str(item.get("name") or "").strip()
            dtype = str(item.get("device_type") or "server")
            if not addr and not name:
                skipped += 1
                continue
            name_key = (name.lower(), dtype)
            idx: int | None = None
            if addr and addr in by_addr:
                idx = by_addr[addr]
            elif name and name_key in by_name:
                # Match existing record by (name, device_type) when either side lacks an IP
                cand_idx = by_name[name_key]
                if not addr or not _device_primary_addr(devices[cand_idx]):
                    idx = cand_idx
            if idx is not None:
                if update_existing:
                    existing = devices[idx]
                    old_addr = _device_primary_addr(existing)
                    for k, v in item.items():
                        if k in {"id", "created_at", "asset_info", "last_inspection_at", "last_health_status"}:
                            continue
                        # Do not wipe existing password if import leaves it empty
                        if k.endswith("password") and (v is None or v == ""):
                            continue
                        # Do not wipe an already-filled IP if the new import row is blank
                        if k in {"ip", "bmc_ip"} and (v is None or str(v).strip() == ""):
                            continue
                        if v is not None:
                            existing[k] = v
                    existing["updated_at"] = now
                    new_addr = _device_primary_addr(existing)
                    if new_addr and new_addr != old_addr:
                        by_addr[new_addr] = idx
                    updated += 1
                else:
                    skipped += 1
            else:
                new_dev = _normalize_device_record(safe_name, {**item, "id": uuid.uuid4().hex[:12], "created_at": now, "updated_at": now})
                devices.append(new_dev)
                new_idx = len(devices) - 1
                if addr:
                    by_addr[addr] = new_idx
                if name:
                    by_name[name_key] = new_idx
                added += 1
        save_devices_unsafe(safe_name, devices)
        return {"added": added, "updated": updated, "skipped": skipped, "total": len(devices)}


def update_device(customer_name: str, device_id: str, updates: dict[str, Any]) -> dict[str, Any]:
    with _LOCK:
        safe_name = ensure_customer_exists(customer_name)
        devices = load_devices_unsafe(safe_name)
        target = next((d for d in devices if d["id"] == device_id), None)
        if not target:
            raise FileNotFoundError("设备不存在")
        for k, v in updates.items():
            if v is not None:
                target[k] = v
        target["updated_at"] = now_iso()
        save_devices_unsafe(safe_name, devices)
        return target


def delete_devices(customer_name: str, device_ids: list[str]) -> int:
    with _LOCK:
        safe_name = ensure_customer_exists(customer_name)
        devices = load_devices_unsafe(safe_name)
        id_set = set(device_ids)
        remaining = [d for d in devices if d["id"] not in id_set]
        removed = len(devices) - len(remaining)
        save_devices_unsafe(safe_name, remaining)
        return removed


def merge_device_asset(customer_name: str, device_id: str, asset_info: dict[str, Any]) -> dict[str, Any]:
    with _LOCK:
        safe_name = ensure_customer_exists(customer_name)
        devices = load_devices_unsafe(safe_name)
        target = next((d for d in devices if d["id"] == device_id), None)
        if not target:
            raise FileNotFoundError("设备不存在")
        target["asset_info"] = asset_info
        if asset_info.get("serial_number"):
            target["serial_number"] = asset_info["serial_number"]
        if asset_info.get("model"):
            target["model"] = asset_info["model"]
        if asset_info.get("vendor") and (not target.get("vendor") or target["vendor"] == "通用"):
            target["vendor"] = asset_info["vendor"]
        if asset_info.get("health_status"):
            target["last_health_status"] = _normalize_health(asset_info["health_status"])
        target["updated_at"] = now_iso()
        save_devices_unsafe(safe_name, devices)
        return target


def update_device_inspection_state(customer_name: str, device_id: str, inspected_at: str, health_status: str) -> None:
    with _LOCK:
        try:
            safe_name = ensure_customer_exists(customer_name)
        except FileNotFoundError:
            return
        devices = load_devices_unsafe(safe_name)
        target = next((d for d in devices if d["id"] == device_id), None)
        if not target:
            return
        target["last_inspection_at"] = inspected_at
        if health_status:
            target["last_health_status"] = _normalize_health(health_status)
        target["updated_at"] = now_iso()
        save_devices_unsafe(safe_name, devices)


def _normalize_health(val: str) -> str:
    low = str(val or "").strip().lower()
    if low in {"healthy", "ok", "normal", "正常", "good", "pass"}:
        return "healthy"
    if low in {"warning", "warn", "degraded", "警告", "告警", "注意"}:
        return "warning"
    if low in {"critical", "error", "fatal", "severe", "failed", "严重", "故障", "异常"}:
        return "critical"
    return "unknown"
