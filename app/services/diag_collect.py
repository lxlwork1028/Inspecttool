"""Live diagnostic bundle collection for server OOB (Redfish/OEM) and switch support logs (SSH + SFTP)."""

from __future__ import annotations

import copy
import re
import threading
import time
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any

import paramiko

from app.config import customer_log_dir
from app.logging_setup import get_logger
from app.services.bundle_analyzer import parse_single_bundle
from app.services.protocols.base import redact_secrets, target_mgmt_ip
from app.services.protocols.redfish_client import open_redfish
from app.services.protocols.ssh_client import open_ssh
from app.services.storage import (
    ensure_customer_exists,
    list_devices,
    load_settings,
    now_iso,
    write_json_atomic,
)

_LOG = get_logger("diag_collect")
_LOCK = threading.RLock()
_DIAG_JOBS: dict[str, dict[str, Any]] = {}
_MAX_JOBS = 100


def _prune_jobs_unsafe() -> None:
    if len(_DIAG_JOBS) <= _MAX_JOBS:
        return
    finished = sorted(
        ((k, v) for k, v in _DIAG_JOBS.items() if v.get("status") != "running"),
        key=lambda kv: kv[1].get("finished_at") or kv[1].get("started_at") or "",
    )
    for k, _ in finished[: len(_DIAG_JOBS) - _MAX_JOBS]:
        _DIAG_JOBS.pop(k, None)

_DIAG_FILE_RE = re.compile(r"((?:flash|cfa\d*|disk\d*|hdd\d*):[/\\]?[\w.\-/\\]+\.(?:tar\.gz|tgz|diag|zip|txt|log))", re.I)


def _safe_filename(name: str) -> str:
    cleaned = "".join(ch if ch not in '<>:"/\\|?*\x00-\x1f' else "_" for ch in (name or "dev").strip())
    return (cleaned[:50].strip(". ") or "dev")


def _device_secrets(device: dict[str, Any]) -> list[str]:
    return [
        str(device.get("redfish_password") or ""),
        str(device.get("ipmi_password") or ""),
        str(device.get("ssh_password") or ""),
        str(device.get("ssh_enable_password") or ""),
    ]


def get_diag_job(job_id: str) -> dict[str, Any] | None:
    with _LOCK:
        job = _DIAG_JOBS.get(job_id)
        return copy.deepcopy(job) if job else None


# ---------------------------------------------------------------------------
# 1. Server OOB Diagnostic Bundle Collection (Redfish CollectDiagnosticData / OEM)
# ---------------------------------------------------------------------------

def _discover_oob_action(rf: Any, custom_uri: str = "") -> tuple[str, str]:
    """Return (action_uri, kind) for diagnostic bundle export."""
    if custom_uri.strip():
        return custom_uri.strip(), "custom"

    mgr_id = rf._ids.get("manager_id", "1")
    sys_id = rf._ids.get("system_id", "1")

    # 1) Inspect Manager LogServices Actions (standard Redfish 1.x + H3C / Huawei / Inspur / Lenovo / HPE)
    try:
        ls_col = rf.get_json(f"/redfish/v1/Managers/{mgr_id}/LogServices")
        for m in ls_col.get("Members") or []:
            oid = m.get("@odata.id")
            if not oid:
                continue
            ls = rf.get_json(oid)
            actions = ls.get("Actions") or {}
            std = actions.get("#LogService.CollectDiagnosticData")
            if isinstance(std, dict) and std.get("target"):
                return std["target"], "standard"
            oem = actions.get("Oem") or {}
            for vendor_k, vendor_acts in oem.items():
                if isinstance(vendor_acts, dict):
                    for act_name, act_info in vendor_acts.items():
                        if isinstance(act_info, dict) and act_info.get("target"):
                            if any(w in act_name.lower() for w in ("collect", "dump", "diagnostic", "sds", "log")):
                                return act_info["target"], f"oem:{vendor_k}"
    except Exception:
        pass

    # 2) Check Manager Actions directly (Dell iDRAC TSR / H3C HDM OEM)
    try:
        mgr = rf.get_json(f"/redfish/v1/Managers/{mgr_id}")
        actions = mgr.get("Actions") or {}
        oem = actions.get("Oem") or {}
        for vendor_k, vendor_acts in oem.items():
            if isinstance(vendor_acts, dict):
                for act_name, act_info in vendor_acts.items():
                    if isinstance(act_info, dict) and act_info.get("target"):
                        if any(w in act_name.lower() for w in ("techsupport", "collectlog", "dump", "sds", "diagnostic")):
                            return act_info["target"], f"oem:{vendor_k}"
    except Exception:
        pass

    # 3) Check Systems LogServices
    try:
        ls_col = rf.get_json(f"/redfish/v1/Systems/{sys_id}/LogServices")
        for m in ls_col.get("Members") or []:
            oid = m.get("@odata.id")
            if not oid:
                continue
            ls = rf.get_json(oid)
            actions = ls.get("Actions") or {}
            std = actions.get("#LogService.CollectDiagnosticData")
            if isinstance(std, dict) and std.get("target"):
                return std["target"], "standard"
    except Exception:
        pass

    return "", ""


def _collect_redfish_plaintext_snapshot(rf: Any, device: dict[str, Any], secrets: list[str]) -> list[dict[str, Any]]:
    cmds = [
        {"id": "rf_sys", "name": "系统概要与健康", "category": "system", "command": "GET /redfish/v1/Systems/{system_id}"},
        {"id": "rf_thermal", "name": "温度与风扇传感器", "category": "thermal", "command": "GET /redfish/v1/Chassis/{chassis_id}/Thermal"},
        {"id": "rf_power", "name": "电源与功耗", "category": "power", "command": "GET /redfish/v1/Chassis/{chassis_id}/Power"},
        {"id": "rf_storage", "name": "存储与硬盘", "category": "storage", "command": "GET /redfish/v1/Systems/{system_id}/Storage", "expand_members": True, "max_members": 12},
        {"id": "rf_sel", "name": "事件日志", "category": "logs", "command": "GET /redfish/v1/Managers/{manager_id}/LogServices/Log1/Entries"},
    ]
    results = []
    for c in cmds:
        res = rf.run_command(c, secrets)
        results.append(res.__dict__)
    return results


def _download_stream(client: Any, url_or_uri: str, headers: dict[str, str], dest_path: Path, timeout: int = 120) -> int:
    total = 0
    dest_path.parent.mkdir(parents=True, exist_ok=True)
    with client.stream("GET", url_or_uri, headers=headers, timeout=timeout) as resp:
        if resp.status_code >= 400:
            raise RuntimeError(f"下载诊断包返回 HTTP {resp.status_code}")
        with dest_path.open("wb") as fh:
            for chunk in resp.iter_bytes(chunk_size=131072):
                if chunk:
                    fh.write(chunk)
                    total += len(chunk)
    return total


def _collect_single_oob(
    device: dict[str, Any],
    dumps_dir: Path,
    run_dir: Path,
    custom_action_uri: str,
    custom_body: dict[str, Any] | None,
    timeout: int,
    include_plaintext_fallback: bool,
    redact_logs: bool,
) -> dict[str, Any]:
    secrets = _device_secrets(device) if redact_logs else []
    ip = target_mgmt_ip(device, "redfish")
    safe_dev = f"{_safe_filename(device.get('name', 'srv'))}_{_safe_filename(ip or 'noip')}_{_safe_filename(str(device['id']))}"
    dump_saved: Path | None = None
    note_msgs: list[str] = []
    plaintext_cmds: list[dict[str, Any]] = []

    with open_redfish(device, timeout=min(30, timeout)) as rf:
        action_uri, kind = _discover_oob_action(rf, custom_action_uri)
        if action_uri:
            body = custom_body
            if body is None:
                body = {"DiagnosticDataType": "Manager"} if kind == "standard" else {}
            try:
                resp = rf._client.post(action_uri, headers=rf._auth_header, json=body, timeout=30)
                if resp.status_code in (200, 201, 202):
                    task_loc = resp.headers.get("Location") or ""
                    download_uri = ""
                    if resp.status_code == 202 and task_loc:
                        deadline = time.monotonic() + timeout
                        while time.monotonic() < deadline:
                            tr = rf._client.get(task_loc, headers=rf._auth_header, timeout=20)
                            if tr.status_code == 200:
                                tdata = tr.json() if "json" in tr.headers.get("content-type", "") else {}
                                tstate = str(tdata.get("TaskState") or "").lower()
                                # Check AdditionalDataURI / Messages
                                if tdata.get("AdditionalDataURI"):
                                    download_uri = str(tdata["AdditionalDataURI"])
                                if tstate in {"completed", "exception", "killed", "cancelled"}:
                                    if tstate != "completed":
                                        note_msgs.append(f"诊断任务结束状态：{tstate}")
                                    break
                            elif tr.status_code in (200, 201):
                                break
                            time.sleep(3)
                    else:
                        try:
                            j = resp.json()
                            download_uri = str(j.get("AdditionalDataURI") or j.get("FilePath") or "")
                        except Exception:
                            pass

                    if not download_uri and task_loc:
                        try:
                            tr = rf._client.get(task_loc, headers=rf._auth_header, timeout=20)
                            if tr.status_code == 200:
                                download_uri = str((tr.json() or {}).get("AdditionalDataURI") or "")
                        except Exception:
                            pass

                    if download_uri:
                        ext = Path(download_uri.split("?", 1)[0]).suffix.lower() or ".sds"
                        if ext not in {".sds", ".zip", ".tgz", ".gz", ".tar", ".log"}:
                            ext = ".sds" if "h3c" in str(device.get("vendor", "")).lower() else ".zip"
                        target_file = dumps_dir / f"{safe_dev}_{datetime.now().strftime('%Y%m%d%H%M%S')}{ext}"
                        size = _download_stream(rf._client, download_uri, rf._auth_header, target_file, timeout=timeout)
                        dump_saved = target_file
                        note_msgs.append(f"已抓取诊断包 {target_file.name} ({round(size / 1024 / 1024, 2)} MB)")
                    else:
                        note_msgs.append(f"已触发 {action_uri}，但设备未返回标准下载地址（可核对机型 OEM 参数）")
                else:
                    note_msgs.append(f"触发诊断导出返回 HTTP {resp.status_code}（{action_uri}）")
            except Exception as exc:
                note_msgs.append(f"抓取诊断包失败：{redact_secrets(str(exc), secrets)}")
        else:
            note_msgs.append("未自动发现 Redfish 诊断包导出 Action（可手动指定自定义 OEM Action URI）")

        if include_plaintext_fallback and (dump_saved is None):
            plaintext_cmds = _collect_redfish_plaintext_snapshot(rf, device, secrets)
            if plaintext_cmds:
                note_msgs.append("已同步采集 Redfish 硬件与告警明文快照")

    # Parse downloaded bundle when available!
    if dump_saved is not None:
        try:
            rec = parse_single_bundle(dump_saved)
            rec["device_id"] = device["id"]
            rec["device_name"] = device.get("name") or rec["device_name"]
            rec["ip"] = device.get("ip") or ip
            rec["bmc_ip"] = device.get("bmc_ip") or ip
            if device.get("location"):
                rec["location"] = device["location"]
            rec["collect_note"] = "；".join(note_msgs)
            json_path = run_dir / f"{safe_dev}.json"
            txt_path = run_dir / f"{safe_dev}.txt"
            rec["raw_json_file"] = json_path.name
            rec["raw_txt_file"] = txt_path.name
            write_json_atomic(json_path, rec)
            txt_path.write_text(f"采集说明：{'；'.join(note_msgs)}\n诊断包路径：{dump_saved.name}\n", encoding="utf-8")
            return rec
        except Exception as exc:
            note_msgs.append(f"诊断包解析异常：{exc}")

    # Fallback record using plaintext Redfish snapshot
    status = "success" if any(c.get("ok") for c in plaintext_cmds) else "failed"
    rec = {
        "device_id": device["id"],
        "device_name": device.get("name", ip),
        "ip": device.get("ip", ip),
        "bmc_ip": device.get("bmc_ip", ip),
        "device_type": device.get("device_type", "server"),
        "vendor": device.get("vendor", "通用"),
        "model": device.get("model", ""),
        "serial_number": device.get("serial_number", ""),
        "location": device.get("location", ""),
        "inspected_at": now_iso(),
        "status": status,
        "error": "；".join(note_msgs) if status == "failed" else "",
        "collect_note": "；".join(note_msgs),
        "source_format": "oob_redfish_fallback",
        "commands_ok": sum(1 for c in plaintext_cmds if c.get("ok")),
        "commands_failed": sum(1 for c in plaintext_cmds if not c.get("ok")),
        "connection_errors": 0,
        "tool_runs": [{
            "tool_id": "oob_diag_collect",
            "tool_name": "带外诊断与明文采集",
            "protocol": "redfish",
            "connection_error": "",
            "commands": plaintext_cmds,
            "ok_count": sum(1 for c in plaintext_cmds if c.get("ok")),
            "fail_count": sum(1 for c in plaintext_cmds if not c.get("ok")),
        }],
    }
    json_path = run_dir / f"{safe_dev}.json"
    txt_path = run_dir / f"{safe_dev}.txt"
    rec["raw_json_file"] = json_path.name
    rec["raw_txt_file"] = txt_path.name
    write_json_atomic(json_path, rec)
    txt_path.write_text("\n".join([f"采集说明：{'；'.join(note_msgs)}", *[f"[{c['name']}]\n{c.get('output','')[:2000]}" for c in plaintext_cmds]]), encoding="utf-8")
    return rec


def start_oob_collect_job(
    customer_name: str,
    device_ids: list[str] | None = None,
    custom_action_uri: str = "",
    custom_body: dict[str, Any] | None = None,
    timeout: int = 180,
    include_plaintext_fallback: bool = True,
    auto_analyze: bool = False,
) -> dict[str, Any]:
    safe_customer = ensure_customer_exists(customer_name)
    all_devs = list_devices(safe_customer)
    if device_ids:
        id_set = set(device_ids)
        found_ids = {d["id"] for d in all_devs}
        missing_ids = [did for did in device_ids if did not in found_ids]
        targets = [d for d in all_devs if d["id"] in id_set]
    else:
        missing_ids = []
        targets = [d for d in all_devs if d.get("device_type") == "server" and d.get("redfish_user")]
    if not targets:
        raise ValueError("未找到可执行带外抓取的服务器（请确认已勾选设备并配置 Redfish 账号）")

    now = datetime.now()
    date_str = now.strftime("%Y-%m-%d")
    time_str = now.strftime("%H-%M-%S")
    run_dir = customer_log_dir(safe_customer, date_str, time_str)
    if run_dir.exists() and any(run_dir.iterdir()):
        time_str = now.strftime("%H-%M-%S-%f")[:12]
        run_dir = customer_log_dir(safe_customer, date_str, time_str)
    dumps_dir = run_dir / "dumps"
    dumps_dir.mkdir(parents=True, exist_ok=True)
    settings = load_settings()

    job_id = f"oob_{uuid.uuid4().hex[:10]}"
    job: dict[str, Any] = {
        "job_id": job_id,
        "type": "oob_collect",
        "customer_name": safe_customer,
        "date_str": date_str,
        "time_str": time_str,
        "log_dir": f"log/{safe_customer}/{date_str}/{time_str}",
        "status": "running",
        "total": len(targets),
        "completed": 0,
        "succeeded": 0,
        "failed": 0,
        "started_at": now_iso(),
        "finished_at": "",
        "skipped": 0,
        "missing_device_ids": missing_ids,
        "devices": [],
        "report_result": None,
        "error": "",
    }
    with _LOCK:
        _prune_jobs_unsafe()
        _DIAG_JOBS[job_id] = job

    def _run() -> None:
        try:
            manifest_devices = []
            for dev in targets:
                secrets = _device_secrets(dev) if settings.redact_secrets_in_logs else []
                try:
                    rec = _collect_single_oob(dev, dumps_dir, run_dir, custom_action_uri, custom_body, timeout, include_plaintext_fallback, settings.redact_secrets_in_logs)
                    st = rec.get("status", "failed")
                    summary = {
                        "device_id": dev["id"],
                        "device_name": dev.get("name", ""),
                        "ip": dev.get("ip", ""),
                        "status": st,
                        "note": rec.get("collect_note", rec.get("error", "")),
                        "raw_json_file": rec.get("raw_json_file", ""),
                    }
                except Exception as exc:
                    _LOG.exception("OOB diag collect failed for %s", dev.get("id"))
                    st = "failed"
                    summary = {"device_id": dev["id"], "device_name": dev.get("name", ""), "ip": dev.get("ip", ""), "status": "failed", "note": redact_secrets(str(exc), secrets), "raw_json_file": ""}
                manifest_devices.append(summary)
                with _LOCK:
                    job["devices"].append(summary)
                    job["completed"] += 1
                    if st == "success":
                        job["succeeded"] += 1
                    else:
                        job["failed"] += 1

            write_json_atomic(run_dir / "manifest.json", {
                "job_id": job_id,
                "customer_name": safe_customer,
                "date_str": date_str,
                "time_str": time_str,
                "source": "oob_diag_collect",
                "started_at": job["started_at"],
                "finished_at": now_iso(),
                "total": len(targets),
                "succeeded": job["succeeded"],
                "partial": 0,
                "failed": job["failed"],
                "skipped": 0,
                "devices": manifest_devices,
            })
            rep = None
            if auto_analyze and job["succeeded"] > 0:
                try:
                    from app.services.analyzer import analyze_and_generate_report
                    rep = analyze_and_generate_report(safe_customer, date_str, time_str, use_ai=settings.ai.enabled, inspector_name=settings.default_inspector_name, generate_docx=False)
                except Exception as exc:
                    _LOG.exception("Auto analysis failed for OOB job %s", job_id)
                    with _LOCK:
                        job["error"] = f"诊断抓取完成，但报告生成失败：{exc}"
            with _LOCK:
                job["report_result"] = rep
                job["status"] = "completed"
        except Exception as exc:
            _LOG.exception("OOB diag job %s crashed", job_id)
            with _LOCK:
                job["status"] = "failed"
                job["error"] = f"带外诊断采集异常终止：{exc}"
        finally:
            with _LOCK:
                if job.get("status") == "running":
                    job["status"] = "failed"
                job["finished_at"] = now_iso()

    threading.Thread(target=_run, daemon=True).start()
    return copy.deepcopy(job)


# ---------------------------------------------------------------------------
# 2. Switch Support / Diagnostic Collection (SSH Interactive + Paramiko SFTP)
# ---------------------------------------------------------------------------

def _sftp_pull(ssh_client: paramiko.SSHClient, remote_path: str, local_path: Path) -> int:
    sftp = ssh_client.open_sftp()
    try:
        # Normalize Comware flash:/path -> /path or flash:/path depending on server
        candidates = [remote_path]
        if ":" in remote_path:
            after = remote_path.split(":", 1)[1]
            candidates.append(after.lstrip("/"))
            candidates.append("/" + after.lstrip("/"))
        last_err: Exception | None = None
        for cand in candidates:
            try:
                local_path.parent.mkdir(parents=True, exist_ok=True)
                sftp.get(cand, str(local_path))
                return local_path.stat().st_size
            except Exception as exc:
                last_err = exc
        raise last_err or RuntimeError(f"SFTP 下载失败：{remote_path}")
    finally:
        sftp.close()


def _collect_single_switch(
    device: dict[str, Any],
    dumps_dir: Path,
    run_dir: Path,
    include_logfiles: bool,
    timeout: int,
    redact_logs: bool,
) -> dict[str, Any]:
    secrets = _device_secrets(device) if redact_logs else []
    vendor = str(device.get("vendor") or "H3C")
    ip = target_mgmt_ip(device, "ssh")
    safe_dev = f"{_safe_filename(device.get('name', 'sw'))}_{_safe_filename(ip or 'noip')}_{_safe_filename(str(device['id']))}"
    notes: list[str] = []
    downloaded_file: Path | None = None
    captured_text = ""

    is_h3c = "h3c" in vendor.lower()
    is_hw = "华为" in vendor or "huawei" in vendor.lower()
    init_cmds = ["screen-length disable"] if is_h3c else (["screen-length 0 temporary"] if is_hw else ["terminal length 0"])

    with open_ssh(device, timeout=min(30, timeout), interactive=True, init_commands=init_cmds) as ssh:
        if is_h3c:
            if include_logfiles:
                ssh._shell_exec("logfile save", timeout=15)
                ssh._shell_exec("diagnostic-logfile save", timeout=15)
            # Run display diagnostic-information and confirm Y to save to file
            assert ssh._shell is not None
            ssh._shell.send("display diagnostic-information\n")
            raw_chunks: list[str] = []
            deadline = time.monotonic() + timeout
            answered_y = False
            last_data = time.monotonic()
            while time.monotonic() < deadline:
                if ssh._shell.recv_ready():
                    chunk = ssh._shell.recv(65535).decode("utf-8", errors="replace")
                    if chunk:
                        raw_chunks.append(chunk)
                        last_data = time.monotonic()
                        low_c = chunk.lower()
                        if not answered_y and ("[y/n]" in low_c or "save" in low_c and "?" in low_c):
                            ssh._shell.send("Y\n")
                            answered_y = True
                        elif "press enter" in low_c or "confirm" in low_c:
                            ssh._shell.send("\n")
                else:
                    if raw_chunks and time.monotonic() - last_data >= 3.0:
                        tail = "".join(raw_chunks[-2:])
                        if re.search(r"(<[^>]+>|\[[^\]]+\])\s*$", tail.strip()):
                            break
                    time.sleep(0.25)
            captured_text = redact_secrets("".join(raw_chunks), secrets)
            m_path = _DIAG_FILE_RE.search(captured_text)
            if m_path and ssh._client is not None:
                remote_file = m_path.group(1)
                ext = ".tar.gz" if remote_file.lower().endswith(".tar.gz") else Path(remote_file).suffix or ".diag"
                local_target = dumps_dir / f"{safe_dev}_{datetime.now().strftime('%Y%m%d%H%M%S')}{ext}"
                try:
                    sz = _sftp_pull(ssh._client, remote_file, local_target)
                    downloaded_file = local_target
                    notes.append(f"已通过 SFTP 拉取 {remote_file} ({round(sz / 1024, 1)} KB)")
                except Exception as exc:
                    notes.append(f"已生成 {remote_file}，但 SFTP 拉取失败（{redact_secrets(str(exc), secrets)}），已保存终端输出文本")
            else:
                notes.append("未在输出中检测到生成文件路径，已保存终端诊断输出文本")
        elif is_hw:
            _, captured_text, _ = ssh.exec_command("display diagnostic-information", timeout=timeout)
            captured_text = redact_secrets(captured_text, secrets)
            m_path = _DIAG_FILE_RE.search(captured_text)
            if m_path and ssh._client is not None:
                remote_file = m_path.group(1)
                local_target = dumps_dir / f"{safe_dev}_{datetime.now().strftime('%Y%m%d%H%M%S')}{Path(remote_file).suffix or '.zip'}"
                try:
                    sz = _sftp_pull(ssh._client, remote_file, local_target)
                    downloaded_file = local_target
                    notes.append(f"已通过 SFTP 拉取 {remote_file} ({round(sz / 1024, 1)} KB)")
                except Exception as exc:
                    notes.append(f"SFTP 拉取失败（{redact_secrets(str(exc), secrets)}），已保存终端输出文本")
            else:
                notes.append("已采集华为 VRP 诊断信息文本")
        else:
            _, captured_text, _ = ssh.exec_command("show tech-support", timeout=timeout)
            captured_text = redact_secrets(captured_text, secrets)
            notes.append("已流式捕获 show tech-support 输出")

    if downloaded_file is None:
        local_txt = dumps_dir / f"{safe_dev}_support_{datetime.now().strftime('%Y%m%d%H%M%S')}.txt"
        local_txt.write_text(captured_text or "(无输出)", encoding="utf-8")
        downloaded_file = local_txt

    rec = parse_single_bundle(downloaded_file)
    rec["device_id"] = device["id"]
    rec["device_name"] = device.get("name") or safe_dev
    rec["ip"] = ip
    rec["device_type"] = "switch"
    rec["vendor"] = vendor
    rec["model"] = device.get("model") or rec.get("model", "")
    rec["serial_number"] = device.get("serial_number") or rec.get("serial_number", "")
    rec["collect_note"] = "；".join(notes)
    json_path = run_dir / f"{safe_dev}.json"
    txt_path = run_dir / f"{safe_dev}.txt"
    rec["raw_json_file"] = json_path.name
    rec["raw_txt_file"] = txt_path.name
    write_json_atomic(json_path, rec)
    txt_path.write_text(f"采集说明：{'；'.join(notes)}\n归档文件：{downloaded_file.name}\n\n{captured_text[:20000]}\n", encoding="utf-8")
    return rec


def start_switch_collect_job(
    customer_name: str,
    device_ids: list[str] | None = None,
    include_logfiles: bool = True,
    timeout: int = 180,
    auto_analyze: bool = False,
) -> dict[str, Any]:
    safe_customer = ensure_customer_exists(customer_name)
    all_devs = list_devices(safe_customer)
    if device_ids:
        id_set = set(device_ids)
        targets = [d for d in all_devs if d["id"] in id_set]
    else:
        targets = [d for d in all_devs if d.get("device_type") == "switch" and d.get("ssh_user")]
    if not targets:
        raise ValueError("未找到可执行 Support 日志抓取的交换机（请确认已勾选设备并配置 SSH 账号）")

    now = datetime.now()
    date_str = now.strftime("%Y-%m-%d")
    time_str = now.strftime("%H-%M-%S")
    run_dir = customer_log_dir(safe_customer, date_str, time_str)
    if run_dir.exists() and any(run_dir.iterdir()):
        time_str = now.strftime("%H-%M-%S-%f")[:12]
        run_dir = customer_log_dir(safe_customer, date_str, time_str)
    dumps_dir = run_dir / "dumps"
    dumps_dir.mkdir(parents=True, exist_ok=True)
    settings = load_settings()

    job_id = f"sw_{uuid.uuid4().hex[:10]}"
    job: dict[str, Any] = {
        "job_id": job_id,
        "type": "switch_collect",
        "customer_name": safe_customer,
        "date_str": date_str,
        "time_str": time_str,
        "log_dir": f"log/{safe_customer}/{date_str}/{time_str}",
        "status": "running",
        "total": len(targets),
        "completed": 0,
        "succeeded": 0,
        "failed": 0,
        "started_at": now_iso(),
        "finished_at": "",
        "devices": [],
        "report_result": None,
        "error": "",
    }
    with _LOCK:
        _prune_jobs_unsafe()
        _DIAG_JOBS[job_id] = job

    def _run() -> None:
        try:
            manifest_devices = []
            for dev in targets:
                secrets = _device_secrets(dev) if settings.redact_secrets_in_logs else []
                try:
                    rec = _collect_single_switch(dev, dumps_dir, run_dir, include_logfiles, timeout, settings.redact_secrets_in_logs)
                    st = rec.get("status", "failed")
                    summary = {
                        "device_id": dev["id"],
                        "device_name": dev.get("name", ""),
                        "ip": dev.get("ip", ""),
                        "status": st,
                        "note": rec.get("collect_note", ""),
                        "raw_json_file": rec.get("raw_json_file", ""),
                    }
                except Exception as exc:
                    _LOG.exception("Switch diag collect failed for %s", dev.get("id"))
                    st = "failed"
                    summary = {"device_id": dev["id"], "device_name": dev.get("name", ""), "ip": dev.get("ip", ""), "status": "failed", "note": redact_secrets(str(exc), secrets), "raw_json_file": ""}
                manifest_devices.append(summary)
                with _LOCK:
                    job["devices"].append(summary)
                    job["completed"] += 1
                    if st == "success":
                        job["succeeded"] += 1
                    else:
                        job["failed"] += 1

            write_json_atomic(run_dir / "manifest.json", {
                "job_id": job_id,
                "customer_name": safe_customer,
                "date_str": date_str,
                "time_str": time_str,
                "source": "switch_support_collect",
                "started_at": job["started_at"],
                "finished_at": now_iso(),
                "total": len(targets),
                "succeeded": job["succeeded"],
                "partial": 0,
                "failed": job["failed"],
                "skipped": 0,
                "devices": manifest_devices,
            })
            rep = None
            if auto_analyze and job["succeeded"] > 0:
                try:
                    from app.services.analyzer import analyze_and_generate_report
                    rep = analyze_and_generate_report(safe_customer, date_str, time_str, use_ai=settings.ai.enabled, inspector_name=settings.default_inspector_name, generate_docx=False)
                except Exception as exc:
                    _LOG.exception("Auto analysis failed for switch job %s", job_id)
                    with _LOCK:
                        job["error"] = f"交换机日志抓取完成，但报告生成失败：{exc}"
            with _LOCK:
                job["report_result"] = rep
                job["status"] = "completed"
        except Exception as exc:
            _LOG.exception("Switch diag job %s crashed", job_id)
            with _LOCK:
                job["status"] = "failed"
                job["error"] = f"交换机日志采集异常终止：{exc}"
        finally:
            with _LOCK:
                if job.get("status") == "running":
                    job["status"] = "failed"
                job["finished_at"] = now_iso()

    threading.Thread(target=_run, daemon=True).start()
    return copy.deepcopy(job)
