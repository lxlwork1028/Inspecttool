"""Atomic JSON storage with corruption recovery, .bak backups, and encrypted secret persistence."""

from __future__ import annotations

import io
import json
import os
import shutil
import threading
import uuid
import zipfile
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from app.config import (
    CUSTOMERS_FILE,
    DATA_DIR,
    LOG_DIR,
    SETTINGS_FILE,
    customer_device_file,
    customer_dir,
    customer_log_archive_dir,
    customer_log_dir,
    customer_report_archive_dir,
    customer_report_dir,
    ensure_base_dirs,
    sanitize_segment,
)
from app.logging_setup import get_logger
from app.models import AppSettings, default_protocols_for_type
from app.services import security

_LOG = get_logger("storage")
_LOCK = threading.RLock()

_SECRET_DEVICE_FIELDS = ("api_password", "redfish_password", "ipmi_password", "ssh_password", "ssh_enable_password")
_EDITABLE_DEVICE_FIELDS = {
    "name", "ip", "bmc_ip", "device_type", "vendor", "model", "serial_number",
    "role", "location", "preferred_protocols", "storage_family",
    "api_port", "api_user", "api_password",
    "redfish_port", "redfish_user", "redfish_password",
    "ipmi_port", "ipmi_user", "ipmi_password",
    "ssh_port", "ssh_user", "ssh_password", "ssh_enable_password",
    "verify_ssl", "default_tool_id", "tags", "notes", "enabled",
}


def now_iso() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def read_json(path: Path, default: Any = None) -> Any:
    """Read JSON safely; quarantine corrupted files and fall back to .bak or default (L3)."""
    if not path.exists():
        bak_path = path.with_suffix(path.suffix + ".bak")
        if bak_path.exists():
            try:
                with bak_path.open("r", encoding="utf-8") as fh:
                    data = json.load(fh)
                _LOG.warning("Recovered missing %s from backup %s", path, bak_path)
                return data
            except (json.JSONDecodeError, UnicodeDecodeError, OSError) as exc:
                _LOG.error("Backup file %s also unreadable: %s", bak_path, exc)
        return default

    try:
        with path.open("r", encoding="utf-8") as fh:
            return json.load(fh)
    except (json.JSONDecodeError, UnicodeDecodeError, OSError) as exc:
        ts = datetime.now().strftime("%Y%m%d_%H%M%S")
        quarantine = path.with_suffix(path.suffix + f".corrupt.{ts}.bak")
        _LOG.error("JSON corrupted at %s (%s); quarantining to %s", path, exc, quarantine)
        try:
            shutil.copy2(path, quarantine)
        except OSError:
            pass
        bak_path = path.with_suffix(path.suffix + ".bak")
        if bak_path.exists():
            try:
                with bak_path.open("r", encoding="utf-8") as fh:
                    data = json.load(fh)
                _LOG.warning("Recovered %s from backup %s after corruption", path, bak_path)
                return data
            except (json.JSONDecodeError, UnicodeDecodeError, OSError) as b_exc:
                _LOG.error("Backup %s unreadable as well: %s", bak_path, b_exc)
        return default


def write_json_atomic(path: Path, data: Any, backup: bool = False) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if backup and path.exists():
        bak_path = path.with_suffix(path.suffix + ".bak")
        try:
            shutil.copy2(path, bak_path)
        except OSError as exc:
            _LOG.warning("Failed to update backup %s: %s", bak_path, exc)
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
        if not raw or not isinstance(raw, dict):
            settings = AppSettings()
            save_settings(settings)
            return settings
        try:
            settings = AppSettings.model_validate(raw)
        except Exception as exc:
            _LOG.error("Invalid settings schema in %s (%s); using defaults", SETTINGS_FILE, exc)
            settings = AppSettings()
            return settings
        if settings.ai.api_key:
            raw_key = settings.ai.api_key
            settings.ai.api_key = security.decrypt_secret(raw_key)
            # Transparently migrate legacy plaintext API key to encrypted form on disk
            if settings.ai.api_key and not security.is_encrypted(raw_key):
                _save_settings_unsafe(settings)
        return settings


def _save_settings_unsafe(settings: AppSettings) -> None:
    payload = settings.model_dump()
    if payload.get("ai", {}).get("api_key"):
        payload["ai"]["api_key"] = security.encrypt_secret(payload["ai"]["api_key"])
    write_json_atomic(SETTINGS_FILE, payload, backup=True)


def save_settings(settings: AppSettings) -> AppSettings:
    ensure_base_dirs()
    with _LOCK:
        _save_settings_unsafe(settings)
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
        if child.name.startswith("_") or child.name.startswith(".") or child.name.lower() == "inspect":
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
        write_json_atomic(CUSTOMERS_FILE, items, backup=True)
    return items


def _calc_maintenance_meta(start: str, end: str) -> tuple[int | None, str]:
    s_end = (end or "").strip()[:10]
    if not s_end:
        return None, ""
    try:
        end_dt = datetime.strptime(s_end, "%Y-%m-%d").date()
        days_left = (end_dt - datetime.now().date()).days
    except ValueError:
        return None, ""
    if days_left < 0:
        return days_left, "expired"
    if days_left <= 30:
        return days_left, "expiring"
    return days_left, "active"


def _count_customer_runs(log_base: Path) -> int:
    count = 0
    if not log_base.exists():
        return 0
    for day_dir in log_base.iterdir():
        if day_dir.is_dir() and day_dir.name != "_archive":
            count += sum(1 for t_dir in day_dir.iterdir() if t_dir.is_dir())
    return count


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
            rep_arch = customer_report_archive_dir(name)
            report_count = sum(1 for p in rep_dir.rglob("*.json") if "archive" not in p.relative_to(rep_dir).parts) if rep_dir.exists() else 0
            arch_report_count = len(list(rep_arch.rglob("*.json"))) if rep_arch.exists() else 0
            run_count = _count_customer_runs(customer_log_dir(name))
            arch_run_count = _count_customer_runs(customer_log_archive_dir(name))
            m_start = str(item.get("maintenance_start") or "")
            m_end = str(item.get("maintenance_end") or "")
            days_left, m_status = _calc_maintenance_meta(m_start, m_end)
            result.append({
                **item,
                "maintenance_start": m_start,
                "maintenance_end": m_end,
                "maintenance_days_left": days_left,
                "maintenance_status": m_status,
                "device_count": len(devices),
                "type_counts": type_counts,
                "report_count": report_count,
                "archived_report_count": arch_report_count,
                "inspection_run_count": run_count,
                "archived_run_count": arch_run_count,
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


def _norm_date_str(val: str) -> str:
    s = (val or "").strip()
    if not s:
        return ""
    try:
        return datetime.strptime(s[:10], "%Y-%m-%d").strftime("%Y-%m-%d")
    except ValueError as exc:
        raise ValueError(f"日期格式应为 YYYY-MM-DD：{s}") from exc


def create_customer(
    name: str,
    description: str = "",
    contact: str = "",
    location: str = "",
    maintenance_start: str = "",
    maintenance_end: str = "",
) -> dict[str, Any]:
    safe_name = sanitize_segment(name, "客户名称")
    if safe_name.lower() == "inspect":
        raise ValueError("客户名称不能为保留名 inspect")
    m_start = _norm_date_str(maintenance_start)
    m_end = _norm_date_str(maintenance_end)
    if m_start and m_end and m_end < m_start:
        raise ValueError("维保结束日期不能早于维保开始日期")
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
            "maintenance_start": m_start,
            "maintenance_end": m_end,
            "created_at": now,
            "updated_at": now,
        }
        c_dir = customer_dir(safe_name)
        c_dir.mkdir(parents=True, exist_ok=True)
        (c_dir / "report").mkdir(parents=True, exist_ok=True)
        customer_log_dir(safe_name).mkdir(parents=True, exist_ok=True)
        dev_file = customer_device_file(safe_name)
        if not dev_file.exists():
            save_devices_unsafe(safe_name, [])
        items.append(record)
        write_json_atomic(CUSTOMERS_FILE, items, backup=True)
        return get_customer(safe_name) or record


def update_customer(
    name: str,
    new_name: str | None = None,
    description: str | None = None,
    contact: str | None = None,
    location: str | None = None,
    maintenance_start: str | None = None,
    maintenance_end: str | None = None,
) -> dict[str, Any]:
    old_name = sanitize_segment(name, "客户名称")
    with _LOCK:
        items = _load_customers_raw()
        idx = next((i for i, c in enumerate(items) if c["name"] == old_name), None)
        if idx is None:
            raise FileNotFoundError(f"客户「{old_name}」不存在")
        target_name = old_name
        renamed_data = False
        renamed_log = False
        old_dir = customer_dir(old_name)
        new_dir = old_dir
        old_log = customer_log_dir(old_name)
        new_log = old_log
        if new_name is not None and new_name.strip() and new_name.strip() != old_name:
            target_name = sanitize_segment(new_name, "新客户名称")
            if target_name.lower() == "inspect":
                raise ValueError("客户名称不能为保留名 inspect")
            if any(c["name"] == target_name for c in items):
                raise ValueError(f"客户「{target_name}」已存在")
            new_dir = customer_dir(target_name)
            new_log = customer_log_dir(target_name)
            if new_dir.exists():
                raise ValueError(f"目标目录已存在：{target_name}")
            if old_log.exists() and new_log.exists():
                raise ValueError(f"目标日志目录已存在：{target_name}")
            try:
                if old_dir.exists():
                    old_dir.rename(new_dir)
                    renamed_data = True
                if old_log.exists():
                    old_log.rename(new_log)
                    renamed_log = True
            except OSError as exc:
                if renamed_data and new_dir.exists():
                    try:
                        new_dir.rename(old_dir)
                    except OSError:
                        pass
                raise RuntimeError(f"重命名客户目录失败：{exc}") from exc
            items[idx]["name"] = target_name
        if description is not None:
            items[idx]["description"] = description.strip()
        if contact is not None:
            items[idx]["contact"] = contact.strip()
        if location is not None:
            items[idx]["location"] = location.strip()
        new_start = _norm_date_str(maintenance_start) if maintenance_start is not None else str(items[idx].get("maintenance_start") or "")
        new_end = _norm_date_str(maintenance_end) if maintenance_end is not None else str(items[idx].get("maintenance_end") or "")
        if new_start and new_end and new_end < new_start:
            raise ValueError("维保结束日期不能早于维保开始日期")
        items[idx]["maintenance_start"] = new_start
        items[idx]["maintenance_end"] = new_end
        items[idx]["updated_at"] = now_iso()
        try:
            write_json_atomic(CUSTOMERS_FILE, items, backup=True)
        except Exception:
            # Roll back directory renames so index and filesystem stay consistent (L7)
            if renamed_log and new_log.exists():
                try:
                    new_log.rename(old_log)
                except OSError:
                    pass
            if renamed_data and new_dir.exists():
                try:
                    new_dir.rename(old_dir)
                except OSError:
                    pass
            raise
        return get_customer(target_name) or items[idx]


def export_customer_archive_zip(customer_name: str) -> tuple[str, bytes]:
    """Export all customer files (metadata, devices, ignore rules, active+archived reports & logs) as ZIP."""
    safe_name = ensure_customer_exists(customer_name)
    cust_info = get_customer(safe_name) or {"name": safe_name}
    c_dir = customer_dir(safe_name)
    l_dir = customer_log_dir(safe_name)

    buf = io.BytesIO()
    file_count = 0
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        zf.writestr("customer_info.json", json.dumps(cust_info, ensure_ascii=False, indent=2))
        readme = (
            f"客户「{safe_name}」全量数据备份\n"
            f"导出时间：{now_iso()}\n"
            "目录说明：\n"
            f"- customer_info.json：客户基础信息与维保起止日期\n"
            f"- data/{safe_name}/：设备清单（密码保留加密密文）、忽略规则及全部巡检报告（含 archive 归档）\n"
            f"- log/{safe_name}/：全部巡检原始日志（含 _archive 归档）\n"
        )
        zf.writestr("README.txt", readme)
        if c_dir.exists():
            for item in sorted(c_dir.rglob("*")):
                if item.is_file():
                    arc = f"data/{safe_name}/{item.relative_to(c_dir).as_posix()}"
                    zf.write(item, arcname=arc)
                    file_count += 1
        if l_dir.exists():
            for item in sorted(l_dir.rglob("*")):
                if item.is_file():
                    arc = f"log/{safe_name}/{item.relative_to(l_dir).as_posix()}"
                    zf.write(item, arcname=arc)
                    file_count += 1
    _LOG.info("Exported full backup for customer %s (%d files)", safe_name, file_count)
    fname = f"{safe_name}_全量数据备份_{datetime.now().strftime('%Y%m%d_%H%M%S')}.zip"
    return fname, buf.getvalue()


def _parse_folder_date(name: str) -> datetime | None:
    try:
        return datetime.strptime(name[:10], "%Y-%m-%d")
    except ValueError:
        return None


def archive_customer_data(customer_name: str, days: int = 30) -> dict[str, Any]:
    """Move log batches and reports older than `days` into _archive/ and archive/ directories."""
    safe_name = ensure_customer_exists(customer_name)
    cutoff = (datetime.now() - timedelta(days=days)).date()
    moved_logs = 0
    moved_reports = 0

    with _LOCK:
        # 1. Archive logs: log/<customer>/<YYYY-MM-DD>/* -> log/<customer>/_archive/<YYYY-MM-DD>/*
        l_base = customer_log_dir(safe_name)
        l_arch = customer_log_archive_dir(safe_name)
        if l_base.exists():
            for day_dir in list(l_base.iterdir()):
                if not day_dir.is_dir() or day_dir.name == "_archive":
                    continue
                dt = _parse_folder_date(day_dir.name)
                if not dt or dt.date() >= cutoff:
                    continue
                dest_day = l_arch / day_dir.name
                dest_day.mkdir(parents=True, exist_ok=True)
                for time_dir in list(day_dir.iterdir()):
                    if not time_dir.is_dir():
                        continue
                    dest = dest_day / time_dir.name
                    if dest.exists():
                        dest = dest_day / f"{time_dir.name}_{uuid.uuid4().hex[:4]}"
                    shutil.move(str(time_dir), str(dest))
                    moved_logs += 1
                try:
                    if not any(day_dir.iterdir()):
                        day_dir.rmdir()
                except OSError:
                    pass

        # 2. Archive reports: data/<customer>/report/<YYYY-MM-DD>/* -> data/<customer>/report/archive/<YYYY-MM-DD>/*
        r_base = customer_report_dir(safe_name)
        r_arch = customer_report_archive_dir(safe_name)
        if r_base.exists():
            for day_dir in list(r_base.iterdir()):
                if not day_dir.is_dir() or day_dir.name == "archive":
                    continue
                dt = _parse_folder_date(day_dir.name)
                if not dt or dt.date() >= cutoff:
                    continue
                dest_day = r_arch / day_dir.name
                dest_day.mkdir(parents=True, exist_ok=True)
                for f in list(day_dir.iterdir()):
                    dest = dest_day / f.name
                    if dest.exists():
                        dest = dest_day / f"{f.stem}_{uuid.uuid4().hex[:4]}{f.suffix}"
                    shutil.move(str(f), str(dest))
                    if f.suffix.lower() == ".json":
                        moved_reports += 1
                try:
                    if not any(day_dir.iterdir()):
                        day_dir.rmdir()
                except OSError:
                    pass

    return {
        "customer_name": safe_name,
        "days": days,
        "cutoff_date": cutoff.strftime("%Y-%m-%d"),
        "archived_runs": moved_logs,
        "archived_reports": moved_reports,
    }


def auto_archive_all_customers(days: int = 30) -> dict[str, int]:
    total_runs = 0
    total_reps = 0
    for c in _load_customers_raw():
        try:
            res = archive_customer_data(c["name"], days=days)
            total_runs += res["archived_runs"]
            total_reps += res["archived_reports"]
        except Exception as exc:
            _LOG.warning("Auto-archive failed for %s: %s", c.get("name"), exc)
    if total_runs or total_reps:
        _LOG.info("Auto-archived >%dd data: %d log runs, %d reports", days, total_runs, total_reps)
    return {"archived_runs": total_runs, "archived_reports": total_reps}


def delete_customer(name: str, delete_logs: bool = False) -> None:
    """Safely delete customer directory before removing index entry to prevent resurrection (L7)."""
    safe_name = sanitize_segment(name, "客户名称")
    with _LOCK:
        items = _load_customers_raw()
        new_items = [c for c in items if c["name"] != safe_name]
        if len(new_items) == len(items):
            raise FileNotFoundError(f"客户「{safe_name}」不存在")

        c_dir = customer_dir(safe_name)
        l_dir = customer_log_dir(safe_name)
        trash_dir = DATA_DIR / f"_trash_{uuid.uuid4().hex[:8]}"
        moved_data = False
        if c_dir.exists():
            # Stage directory move first; if locked by another process, fail cleanly without touching index
            c_dir.rename(trash_dir)
            moved_data = True
        try:
            write_json_atomic(CUSTOMERS_FILE, new_items, backup=True)
        except Exception:
            if moved_data and trash_dir.exists():
                try:
                    trash_dir.rename(c_dir)
                except OSError:
                    pass
            raise
        if moved_data and trash_dir.exists():
            try:
                shutil.rmtree(trash_dir)
            except OSError as exc:
                _LOG.warning("Failed to remove staged trash dir %s: %s", trash_dir, exc)
        if delete_logs and l_dir.exists():
            try:
                shutil.rmtree(l_dir)
            except OSError as exc:
                _LOG.warning("Failed to remove log dir %s: %s", l_dir, exc)


# ---------- Devices ----------

def _device_primary_addr(dev: dict[str, Any]) -> str:
    return str(dev.get("bmc_ip") or dev.get("ip") or "").strip()


def _decrypt_device_secrets(dev: dict[str, Any]) -> dict[str, Any]:
    out = dict(dev)
    for field in _SECRET_DEVICE_FIELDS:
        if out.get(field):
            out[field] = security.decrypt_secret(str(out[field]))
    return out


def _encrypt_device_secrets(dev: dict[str, Any]) -> dict[str, Any]:
    out = dict(dev)
    for field in _SECRET_DEVICE_FIELDS:
        if out.get(field):
            out[field] = security.encrypt_secret(str(out[field]))
    return out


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
    record.setdefault("storage_family", "auto")
    record.setdefault("api_port", 443)
    record.setdefault("api_user", "")
    record.setdefault("api_password", "")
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
    record.setdefault("last_check_status", "unknown")
    record.setdefault("last_check_protocol", "")
    record.setdefault("last_check_error", "")
    record.setdefault("last_check_at", "")
    record.setdefault("last_check_ms", None)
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
    out: list[dict[str, Any]] = []
    for d in devices:
        if isinstance(d, dict) and (d.get("ip") or d.get("bmc_ip") or d.get("name") or d.get("model") or d.get("serial_number")):
            rec = _normalize_device_record(customer_name, d)
            out.append(_decrypt_device_secrets(rec))
    return out


def save_devices_unsafe(customer_name: str, devices: list[dict[str, Any]]) -> list[dict[str, Any]]:
    normalized = [_normalize_device_record(customer_name, d) for d in devices]
    disk_devices = [_encrypt_device_secrets(d) for d in normalized]
    payload = {
        "schema_version": "1.0",
        "customer_name": customer_name,
        "updated_at": now_iso(),
        "device_count": len(disk_devices),
        "devices": disk_devices,
    }
    write_json_atomic(customer_device_file(customer_name), payload, backup=True)
    return [_decrypt_device_secrets(d) for d in normalized]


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
        filtered = {k: v for k, v in payload.items() if k in _EDITABLE_DEVICE_FIELDS}
        new_dev = _normalize_device_record(safe_name, {**filtered, "id": uuid.uuid4().hex[:12], "created_at": now, "updated_at": now})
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
                cand_idx = by_name[name_key]
                if not addr or not _device_primary_addr(devices[cand_idx]):
                    idx = cand_idx
            if idx is not None:
                if update_existing:
                    existing = devices[idx]
                    old_addr = _device_primary_addr(existing)
                    for k, v in item.items():
                        if k not in _EDITABLE_DEVICE_FIELDS:
                            continue
                        if k.endswith("password") and (v is None or v == ""):
                            continue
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
                filtered = {k: v for k, v in item.items() if k in _EDITABLE_DEVICE_FIELDS}
                new_dev = _normalize_device_record(safe_name, {**filtered, "id": uuid.uuid4().hex[:12], "created_at": now, "updated_at": now})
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
        # Only allow whitelisted editable fields so id/customer_name/created_at cannot be overwritten (L18)
        for k, v in updates.items():
            if k in _EDITABLE_DEVICE_FIELDS and v is not None:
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


def update_device_check_state(customer_name: str, device_id: str, result: dict[str, Any]) -> dict[str, Any] | None:
    """Persist connectivity check status and backfill detected hardware identity fields."""
    with _LOCK:
        try:
            safe_name = ensure_customer_exists(customer_name)
        except FileNotFoundError:
            return None
        devices = load_devices_unsafe(safe_name)
        target = next((d for d in devices if d["id"] == device_id), None)
        if not target:
            return None
        target["last_check_status"] = str(result.get("status") or "unknown")
        target["last_check_protocol"] = str(result.get("protocol") or "")
        target["last_check_error"] = str(result.get("error") or "")
        target["last_check_at"] = now_iso()
        target["last_check_ms"] = result.get("elapsed_ms")
        if result.get("status") == "online":
            if result.get("model") and not target.get("model"):
                target["model"] = str(result["model"]).strip()
            if result.get("serial_number") and not target.get("serial_number"):
                target["serial_number"] = str(result["serial_number"]).strip()
            if result.get("vendor") and (not target.get("vendor") or target["vendor"] == "通用"):
                target["vendor"] = str(result["vendor"]).strip()
            if result.get("bmc_version"):
                asset = target.get("asset_info") if isinstance(target.get("asset_info"), dict) else {}
                asset["bmc_version"] = str(result["bmc_version"]).strip()
                target["asset_info"] = asset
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
