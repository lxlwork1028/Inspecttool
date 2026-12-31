"""Inspection runner storing raw device results under /log/<customer>/<date>/<time>/."""

from __future__ import annotations

import copy
import json
import shutil
import threading
import time
import uuid
import zipfile
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import asdict
from datetime import datetime
from pathlib import Path
from typing import Any

from app.config import LOG_DIR, customer_log_dir, safe_resolve, sanitize_segment
from app.logging_setup import get_logger
from app.services.protocols.base import CommandResult, redact_secrets
from app.services.protocols.ipmi_client import open_ipmi
from app.services.protocols.redfish_client import open_redfish
from app.services.protocols.ssh_client import open_ssh
from app.services.protocols.storage_api_client import open_storage_api
from app.services.storage import (
    ensure_customer_exists,
    list_devices,
    load_settings,
    now_iso,
    read_json,
    update_device_inspection_state,
    write_json_atomic,
)
from app.services.tool_registry import get_tool, match_tools_for_device

_LOG = get_logger("inspector")
_LOCK = threading.RLock()
_JOBS: dict[str, dict[str, Any]] = {}
_MAX_JOBS = 100


def _prune_jobs_unsafe() -> None:
    if len(_JOBS) <= _MAX_JOBS:
        return
    finished = sorted(
        ((k, v) for k, v in _JOBS.items() if v.get("status") != "running"),
        key=lambda kv: kv[1].get("finished_at") or kv[1].get("started_at") or "",
    )
    for k, _ in finished[: len(_JOBS) - _MAX_JOBS]:
        _JOBS.pop(k, None)


def _safe_filename(name: str) -> str:
    cleaned = "".join(ch if ch not in '<>:"/\\|?*\x00-\x1f' else "_" for ch in (name or "device").strip())
    return (cleaned[:60].strip(". ") or "device")


def _device_secrets(device: dict[str, Any]) -> list[str]:
    return [
        str(device.get("api_password") or ""),
        str(device.get("redfish_password") or ""),
        str(device.get("ipmi_password") or ""),
        str(device.get("ssh_password") or ""),
        str(device.get("ssh_enable_password") or ""),
    ]


def _render_raw_text(device: dict[str, Any], tool_runs: list[dict[str, Any]], started_at: str) -> str:
    lines: list[str] = [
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
        for cmd in run.get("commands", []):
            status = "OK" if cmd["ok"] else "ERROR"
            lines.append(f"--- [{status}] {cmd['name']} | {cmd['command']} ({cmd['duration_ms']}ms) ---")
            if cmd.get("output"):
                lines.append(cmd["output"])
            if cmd.get("error"):
                lines.append(f"[STDERR/ERR] {cmd['error']}")
            lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def _run_tool_on_device(
    device: dict[str, Any],
    tool: dict[str, Any],
    timeout: int,
    ipmitool_path: str,
    redact_logs: bool,
    device_deadline: float | None = None,
) -> dict[str, Any]:
    proto = str(tool.get("protocol", "ssh"))
    enabled_cmds = [c for c in (tool.get("commands") or []) if c.get("enabled", True)]
    secrets = _device_secrets(device) if redact_logs else []
    run_entry: dict[str, Any] = {
        "tool_id": tool["id"],
        "tool_name": tool.get("name", tool["id"]),
        "protocol": proto,
        "connection_error": "",
        "commands": [],
        "ok_count": 0,
        "fail_count": 0,
    }
    if not enabled_cmds:
        return run_entry

    try:
        if proto == "api":
            with open_storage_api(device, timeout=timeout) as client:
                for cmd in enabled_cmds:
                    if device_deadline is not None and time.monotonic() >= device_deadline:
                        run_entry["connection_error"] = "已超出单设备总超时限制，提前结束剩余指令"
                        break
                    res: CommandResult = client.run_command(cmd, secrets)
                    run_entry["commands"].append(asdict(res))
        elif proto == "redfish":
            with open_redfish(device, timeout=timeout, deadline=device_deadline) as client:
                for cmd in enabled_cmds:
                    if device_deadline is not None and time.monotonic() >= device_deadline:
                        run_entry["connection_error"] = "已超出单设备总超时限制，提前结束剩余指令"
                        break
                    res: CommandResult = client.run_command(cmd, secrets)
                    run_entry["commands"].append(asdict(res))
        elif proto == "ipmi":
            with open_ipmi(device, timeout=timeout, ipmitool_path=ipmitool_path) as client:
                for cmd in enabled_cmds:
                    if device_deadline is not None and time.monotonic() >= device_deadline:
                        run_entry["connection_error"] = "已超出单设备总超时限制，提前结束剩余指令"
                        break
                    res = client.run_command(cmd, secrets)
                    run_entry["commands"].append(asdict(res))
        elif proto == "ssh":
            init_cmds = list(tool.get("ssh_init_commands") or [])
            interactive = bool(init_cmds) or device.get("device_type") in {"switch", "storage"}
            with open_ssh(device, timeout=timeout, interactive=interactive, init_commands=init_cmds) as client:
                for cmd in enabled_cmds:
                    if device_deadline is not None and time.monotonic() >= device_deadline:
                        run_entry["connection_error"] = "已超出单设备总超时限制，提前结束剩余指令"
                        break
                    res = client.run_command(cmd, secrets)
                    run_entry["commands"].append(asdict(res))
        else:
            run_entry["connection_error"] = f"不支持的协议：{proto}"
    except Exception as exc:
        _LOG.warning("Tool %s failed on device %s: %s", tool["id"], device.get("id"), exc)
        run_entry["connection_error"] = redact_secrets(str(exc), secrets)

    run_entry["ok_count"] = sum(1 for c in run_entry["commands"] if c.get("ok"))
    run_entry["unsupported_count"] = sum(1 for c in run_entry["commands"] if not c.get("ok") and c.get("unsupported"))
    run_entry["fail_count"] = sum(1 for c in run_entry["commands"] if not c.get("ok") and not c.get("unsupported"))
    return run_entry


def inspect_single_device(
    device: dict[str, Any],
    protocols: list[str],
    tool_overrides: dict[str, list[str]],
    timeout: int,
    ipmitool_path: str,
    redact_logs: bool,
    run_dir: Path,
) -> dict[str, Any]:
    started_at = now_iso()
    override_ids = tool_overrides.get(device["id"]) or []
    tools: list[dict[str, Any]] = []
    if override_ids:
        for tid in override_ids:
            t = get_tool(tid)
            if t:
                tools.append(t)
    else:
        tools = match_tools_for_device(device, allowed_protocols=protocols)

    display_addr = str(device.get("bmc_ip") or device.get("ip") or "").strip()
    # Include device_id to avoid filename collisions when two devices share name/IP (L6)
    safe_dev = f"{_safe_filename(device.get('name', 'dev'))}_{_safe_filename(display_addr or 'noip')}_{_safe_filename(str(device['id']))}"
    json_path = run_dir / f"{safe_dev}.json"
    txt_path = run_dir / f"{safe_dev}.txt"

    if not display_addr:
        record = {
            "device_id": device["id"],
            "device_name": device.get("name", ""),
            "ip": "",
            "bmc_ip": "",
            "device_type": device.get("device_type", "server"),
            "vendor": device.get("vendor", "通用"),
            "model": device.get("model", ""),
            "serial_number": device.get("serial_number", ""),
            "inspected_at": started_at,
            "status": "skipped",
            "error": "尚未填写 BMC/带外IP，请在「设备与资产」界面补填后巡检",
            "tool_runs": [],
            "raw_txt_file": txt_path.name,
            "raw_json_file": json_path.name,
        }
        write_json_atomic(json_path, record)
        txt_path.write_text(_render_raw_text(device, [], started_at) + f"\n[跳过] {record['error']}\n", encoding="utf-8")
        return record

    if not tools:
        record = {
            "device_id": device["id"],
            "device_name": device.get("name", ""),
            "ip": device.get("ip") or device.get("bmc_ip", ""),
            "bmc_ip": device.get("bmc_ip", ""),
            "device_type": device.get("device_type", "server"),
            "vendor": device.get("vendor", "通用"),
            "model": device.get("model", ""),
            "serial_number": device.get("serial_number", ""),
            "inspected_at": started_at,
            "status": "skipped",
            "error": "未匹配到可用的巡检指令集或未配置对应协议账号",
            "tool_runs": [],
            "raw_txt_file": txt_path.name,
            "raw_json_file": json_path.name,
        }
        write_json_atomic(json_path, record)
        txt_path.write_text(_render_raw_text(device, [], started_at) + f"\n[跳过] {record['error']}\n", encoding="utf-8")
        return record

    tool_runs: list[dict[str, Any]] = []
    total_ok = 0
    total_fail = 0
    total_unsupported = 0
    conn_errors = 0
    # Total per-device deadline so wildcard fanout cannot stall indefinitely (L13)
    device_deadline = time.monotonic() + max(timeout * 6, 120)
    for tool in tools:
        # Protocol priority = fallback chain: once a higher-priority protocol collected data, skip the rest
        if total_ok > 0 and not override_ids:
            continue
        if time.monotonic() >= device_deadline:
            break
        res = _run_tool_on_device(device, tool, timeout, ipmitool_path, redact_logs, device_deadline=device_deadline)
        tool_runs.append(res)
        total_ok += res["ok_count"]
        total_fail += res["fail_count"]
        total_unsupported += res.get("unsupported_count", 0)
        if res["connection_error"]:
            conn_errors += 1

    # Assign partial when some commands succeeded and some failed (L12)
    if total_ok > 0 and total_fail > 0:
        status = "partial"
    elif total_ok > 0:
        status = "success"
    else:
        status = "failed"

    # Strip large redundant structured copies when writing raw JSON only if needed; keep compact for AI/rules
    record = {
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
    write_json_atomic(json_path, record)
    txt_path.write_text(_render_raw_text(device, tool_runs, started_at), encoding="utf-8")
    return record


def start_inspection_job(
    customer_name: str,
    device_ids: list[str] | None = None,
    protocols: list[str] | None = None,
    tool_overrides: dict[str, list[str]] | None = None,
    timeout: int = 25,
    concurrency: int = 5,
    auto_analyze: bool = False,
) -> dict[str, Any]:
    safe_customer = ensure_customer_exists(customer_name)
    all_devices = list_devices(safe_customer)
    missing_device_ids: list[str] = []
    if device_ids:
        id_set = set(device_ids)
        found_ids = {d["id"] for d in all_devices}
        missing_device_ids = [did for did in device_ids if did not in found_ids]
        targets = [d for d in all_devices if d["id"] in id_set]
    else:
        targets = [d for d in all_devices if d.get("enabled", True)]

    if not targets:
        raise ValueError("没有可执行巡检的设备，请先添加或勾选设备")

    now = datetime.now()
    date_str = now.strftime("%Y-%m-%d")
    time_str = now.strftime("%H-%M-%S")
    run_dir = customer_log_dir(safe_customer, date_str, time_str)
    # Handle rare two runs in the same second
    if run_dir.exists() and any(run_dir.iterdir()):
        time_str = now.strftime("%H-%M-%S-%f")[:12]
        run_dir = customer_log_dir(safe_customer, date_str, time_str)
    run_dir.mkdir(parents=True, exist_ok=True)

    settings = load_settings()
    protos = protocols or ["api", "redfish", "ipmi", "ssh"]
    overrides = tool_overrides or {}
    job_id = uuid.uuid4().hex[:12]

    job: dict[str, Any] = {
        "job_id": job_id,
        "type": "inspection",
        "customer_name": safe_customer,
        "date_str": date_str,
        "time_str": time_str,
        "log_dir": f"log/{safe_customer}/{date_str}/{time_str}",
        "status": "running",
        "total": len(targets),
        "completed": 0,
        "succeeded": 0,
        "partial": 0,
        "failed": 0,
        "skipped": 0,
        "missing_device_ids": missing_device_ids,
        "started_at": now_iso(),
        "finished_at": "",
        "devices": [],
        "auto_analyze": auto_analyze,
        "report_result": None,
        "error": "",
    }
    with _LOCK:
        _prune_jobs_unsafe()
        _JOBS[job_id] = job

    def _run() -> None:
        try:
            workers = max(1, min(concurrency, len(targets), 20))
            manifest_devices: list[dict[str, Any]] = []
            with ThreadPoolExecutor(max_workers=workers) as pool:
                futs = {
                    pool.submit(
                        inspect_single_device,
                        dev,
                        protos,
                        overrides,
                        timeout,
                        settings.ipmitool_path,
                        settings.redact_secrets_in_logs,
                        run_dir,
                    ): dev
                    for dev in targets
                }
                for fut in as_completed(futs):
                    dev = futs[fut]
                    try:
                        rec = fut.result()
                    except Exception as exc:
                        _LOG.exception("Inspection failed for device %s", dev.get("id"))
                        rec = {
                            "device_id": dev["id"],
                            "device_name": dev.get("name", ""),
                            "ip": dev.get("ip", ""),
                            "device_type": dev.get("device_type", "server"),
                            "vendor": dev.get("vendor", "通用"),
                            "status": "failed",
                            "error": str(exc),
                            "commands_ok": 0,
                            "commands_failed": 0,
                            "inspected_at": now_iso(),
                        }
                    st = rec.get("status", "failed")
                    summary = {
                        "device_id": rec.get("device_id", ""),
                        "device_name": rec.get("device_name", ""),
                        "ip": rec.get("ip", ""),
                        "device_type": rec.get("device_type", ""),
                        "vendor": rec.get("vendor", ""),
                        "status": st,
                        "commands_ok": rec.get("commands_ok", 0),
                        "commands_failed": rec.get("commands_failed", 0),
                        "raw_txt_file": rec.get("raw_txt_file", ""),
                        "raw_json_file": rec.get("raw_json_file", ""),
                        "error": rec.get("error", ""),
                    }
                    manifest_devices.append(summary)
                    update_device_inspection_state(safe_customer, dev["id"], rec.get("inspected_at", now_iso()), "")
                    with _LOCK:
                        job["devices"].append(summary)
                        job["completed"] += 1
                        if st == "success":
                            job["succeeded"] += 1
                        elif st == "partial":
                            job["partial"] += 1
                        elif st == "skipped":
                            job["skipped"] += 1
                        else:
                            job["failed"] += 1

            manifest = {
                "job_id": job_id,
                "customer_name": safe_customer,
                "date_str": date_str,
                "time_str": time_str,
                "started_at": job["started_at"],
                "finished_at": now_iso(),
                "protocols": protos,
                "total": len(targets),
                "succeeded": job["succeeded"],
                "partial": job["partial"],
                "failed": job["failed"],
                "skipped": job["skipped"],
                "devices": manifest_devices,
            }
            write_json_atomic(run_dir / "manifest.json", manifest)

            report_res = None
            if auto_analyze:
                try:
                    from app.services.analyzer import analyze_and_generate_report
                    report_res = analyze_and_generate_report(
                        customer_name=safe_customer,
                        date_str=date_str,
                        time_str=time_str,
                        use_ai=settings.ai.enabled,
                        inspector_name=settings.default_inspector_name,
                        generate_docx=False,
                    )
                except Exception as exc:
                    _LOG.exception("Auto analysis failed for job %s", job_id)
                    with _LOCK:
                        job["error"] = f"巡检完成，但自动分析报告失败：{exc}"

            with _LOCK:
                job["report_result"] = report_res
                job["status"] = "completed"
        except Exception as exc:
            _LOG.exception("Inspection job %s crashed", job_id)
            with _LOCK:
                job["status"] = "failed"
                job["error"] = f"巡检任务异常终止：{exc}"
        finally:
            with _LOCK:
                if job.get("status") == "running":
                    job["status"] = "failed"
                job["finished_at"] = now_iso()

    threading.Thread(target=_run, daemon=True).start()
    return copy.deepcopy(job)


def get_inspection_job(job_id: str) -> dict[str, Any] | None:
    with _LOCK:
        job = _JOBS.get(job_id)
        return copy.deepcopy(job) if job else None


def _collect_runs_from_root(safe_customer: str, root: Path, prefix: str = "", archived: bool = False) -> list[dict[str, Any]]:
    runs: list[dict[str, Any]] = []
    if not root.exists():
        return runs
    for date_dir in sorted(root.iterdir(), reverse=True):
        if not date_dir.is_dir() or date_dir.name == "_archive":
            continue
        for time_dir in sorted(date_dir.iterdir(), reverse=True):
            if not time_dir.is_dir():
                continue
            manifest = read_json(time_dir / "manifest.json", {}) or {}
            rel_base = f"{prefix}{date_dir.name}/{time_dir.name}"
            files = []
            for f in sorted(time_dir.iterdir()):
                if f.is_file() and f.name != "manifest.json":
                    files.append({
                        "name": f.name,
                        "rel_path": f"{rel_base}/{f.name}",
                        "size": f.stat().st_size,
                        "ext": f.suffix.lower(),
                    })
            runs.append({
                "customer_name": safe_customer,
                "date_str": date_dir.name,
                "time_str": time_dir.name,
                "rel_path": rel_base,
                "log_dir": f"log/{safe_customer}/{rel_base}",
                "archived": archived,
                "source": manifest.get("source", ""),
                "started_at": manifest.get("started_at", ""),
                "finished_at": manifest.get("finished_at", ""),
                "total": manifest.get("total", len([x for x in files if x["ext"] == ".json"])),
                "succeeded": manifest.get("succeeded", 0),
                "partial": manifest.get("partial", 0),
                "failed": manifest.get("failed", 0),
                "skipped": manifest.get("skipped", 0),
                "devices": manifest.get("devices", []),
                "files": files,
            })
    return runs


def list_inspection_runs(customer_name: str, include_archived: bool = False) -> list[dict[str, Any]]:
    safe_customer = sanitize_segment(customer_name, "客户名称")
    base = customer_log_dir(safe_customer)
    runs = _collect_runs_from_root(safe_customer, base, prefix="", archived=False)
    if include_archived:
        runs.extend(_collect_runs_from_root(safe_customer, base / "_archive", prefix="_archive/", archived=True))
    return runs


def read_log_file_text(customer_name: str, rel_path: str, max_chars: int = 200000) -> str:
    base = customer_log_dir(customer_name)
    parts = [p for p in rel_path.replace("\\", "/").split("/") if p]
    target = safe_resolve(base, *parts)
    if not target.is_file():
        raise FileNotFoundError("日志文件不存在")
    content = target.read_text(encoding="utf-8", errors="replace")
    if len(content) > max_chars:
        return content[:max_chars] + f"\n\n... [文件内容过长，已截断显示前 {max_chars} 字符，请下载查看完整文件] ..."
    return content


def build_logs_zip(customer_name: str, entries: list[str], archive_name: str = "") -> tuple[str, bytes]:
    """Bundle selected log directories or files into an in-memory ZIP archive."""
    import io

    safe_customer = sanitize_segment(customer_name, "客户名称")
    base = customer_log_dir(safe_customer)
    if not base.exists():
        raise FileNotFoundError(f"客户「{safe_customer}」暂无巡检日志")

    buf = io.BytesIO()
    added = 0
    with zipfile.ZipFile(buf, mode="w", compression=zipfile.ZIP_DEFLATED) as zf:
        for entry in entries:
            parts = [p for p in entry.replace("\\", "/").split("/") if p]
            if not parts:
                continue
            target = safe_resolve(base, *parts)
            if target.is_file():
                arc = f"{safe_customer}/" + target.relative_to(base).as_posix()
                zf.write(target, arcname=arc)
                added += 1
            elif target.is_dir():
                for child in sorted(target.rglob("*")):
                    if child.is_file():
                        arc = f"{safe_customer}/" + child.relative_to(base).as_posix()
                        zf.write(child, arcname=arc)
                        added += 1

    if added == 0:
        raise ValueError("未找到可导出的日志文件")

    fname = archive_name.strip() if archive_name else f"{safe_customer}_巡检日志_{datetime.now().strftime('%Y%m%d_%H%M%S')}.zip"
    if not fname.lower().endswith(".zip"):
        fname += ".zip"
    fname = _safe_filename(fname[:-4]) + ".zip"
    return fname, buf.getvalue()


def delete_log_entries(customer_name: str, entries: list[str]) -> dict[str, int]:
    """Delete selected log batch directories or individual files strictly inside customer log root."""
    safe_customer = sanitize_segment(customer_name, "客户名称")
    base = customer_log_dir(safe_customer).resolve()
    if not base.exists():
        raise FileNotFoundError(f"客户「{safe_customer}」暂无巡检日志")

    deleted = 0
    candidate_parents: set[Path] = set()
    for entry in entries:
        parts = [p for p in str(entry or "").replace("\\", "/").split("/") if p]
        if not parts:
            continue
        target = safe_resolve(base, *parts).resolve()
        if target == base:
            raise ValueError("不允许删除客户日志根目录")
        if not target.exists():
            continue
        candidate_parents.add(target.parent)
        if target.is_file() or target.is_symlink():
            target.unlink()
            deleted += 1
        elif target.is_dir():
            shutil.rmtree(target)
            deleted += 1

    # Remove empty intermediate date/time folders (never remove customer log root)
    for parent in sorted(candidate_parents, key=lambda p: len(p.parts), reverse=True):
        cur = parent
        while cur != base and cur.exists():
            try:
                if any(cur.iterdir()):
                    break
                cur.rmdir()
            except OSError:
                break
            cur = cur.parent

    if deleted == 0:
        raise FileNotFoundError("未找到可删除的日志文件或批次目录")
    return {"deleted": deleted}
