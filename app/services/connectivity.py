"""Device connectivity verification modeled after srv_inspect_tool (Redfish/IPMI/SSH)."""

from __future__ import annotations

import copy
import socket
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Any

import paramiko

from app.logging_setup import get_logger
from app.models import default_protocols_for_type
from app.services.protocols.base import redact_secrets, target_mgmt_ip
from app.services.protocols.ipmi_client import open_ipmi
from app.services.protocols.redfish_client import RedfishAuthError, open_redfish
from app.services.protocols.ssh_client import open_ssh
from app.services.protocols.storage_api_client import StorageAPIAuthError, open_storage_api
from app.services.storage import (
    ensure_customer_exists,
    list_devices,
    load_settings,
    now_iso,
    update_device_check_state,
)

_LOG = get_logger("connectivity")
_LOCK = threading.RLock()
_CHECK_JOBS: dict[str, dict[str, Any]] = {}
_MAX_JOBS = 100


def _prune_jobs_unsafe() -> None:
    if len(_CHECK_JOBS) <= _MAX_JOBS:
        return
    finished = sorted(
        ((k, v) for k, v in _CHECK_JOBS.items() if v.get("status") != "running"),
        key=lambda kv: kv[1].get("finished_at") or kv[1].get("started_at") or "",
    )
    overflow = len(_CHECK_JOBS) - _MAX_JOBS
    for k, _ in finished[:overflow]:
        _CHECK_JOBS.pop(k, None)


def _tcp_probe(host: str, port: int, timeout: float = 5.0) -> bool:
    family = socket.AF_INET6 if ":" in host else socket.AF_INET
    with socket.socket(family, socket.SOCK_STREAM) as sock:
        sock.settimeout(timeout)
        try:
            return sock.connect_ex((host, port)) == 0
        except OSError:
            return False


def _detect_vendor(mfr: str, model: str) -> str:
    txt = f"{mfr} {model}".lower()
    if any(k in txt for k in ("dell", "poweredge", "idrac", "emc")):
        return "Dell"
    if any(k in txt for k in ("hpe", "hewlett", "proliant", "ilo")):
        return "HPE"
    if any(k in txt for k in ("huawei", "xfusion", "fusionserver", "ibmc", "oceanstor")):
        return "华为/超聚变"
    if any(k in txt for k in ("inspur", "ieit", "nf5", "nf8", "as5")):
        return "浪潮"
    if any(k in txt for k in ("h3c", "uniserver", "hdm", "comware")):
        return "H3C"
    if any(k in txt for k in ("lenovo", "thinksystem", "xclarity")):
        return "联想"
    if any(k in txt for k in ("cisco", "catalyst", "nexus")):
        return "Cisco"
    if any(k in txt for k in ("ruijie", "rgos")):
        return "锐捷"
    if any(k in txt for k in ("brocade", "connectrix")):
        return "Brocade"
    return ""


def _check_storage_api(device: dict[str, Any], timeout: int) -> dict[str, Any]:
    host = target_mgmt_ip(device, "redfish")
    port = int(device.get("api_port") or device.get("redfish_port") or 443)
    if not _tcp_probe(host, port, timeout=min(5.0, float(timeout))):
        return {"ok": False, "status": "unreachable", "error": f"存储 API 端口 {port} 不通"}
    user = str(device.get("api_user") or device.get("redfish_user") or device.get("ssh_user") or "").strip()
    if not user:
        return {"ok": False, "status": "skipped", "error": "端口可达，未配置存储 REST API 用户名"}
    try:
        with open_storage_api(device, timeout=timeout) as client:
            snap = client.collect_snapshot()
            hw = snap.get("hardware") or {}
            return {
                "ok": True,
                "status": "online",
                "protocol": f"api({snap.get('family', client.detected_family)})",
                "vendor": str(hw.get("vendor") or ""),
                "model": str(hw.get("model") or ""),
                "serial_number": str(hw.get("serial_number") or ""),
                "bmc_version": str(hw.get("bmc_version") or ""),
                "error": "",
            }
    except StorageAPIAuthError as exc:
        return {"ok": False, "status": "auth_failed", "error": str(exc)}
    except Exception as exc:
        return {"ok": False, "status": "unreachable", "error": str(exc)}


def _check_redfish(device: dict[str, Any], timeout: int) -> dict[str, Any]:
    host = target_mgmt_ip(device, "redfish")
    port = int(device.get("redfish_port") or 443)
    if not _tcp_probe(host, port, timeout=min(5.0, float(timeout))):
        return {"ok": False, "status": "unreachable", "error": f"端口 {port} 不通"}
    if not str(device.get("redfish_user") or "").strip():
        return {"ok": False, "status": "skipped", "error": "端口可达，未配置 Redfish 用户名"}
    deadline = time.monotonic() + max(timeout * 2, 20)
    try:
        with open_redfish(device, timeout=timeout, deadline=deadline) as rf:
            sys_uri = f"/redfish/v1/Systems/{rf._ids.get('system_id', '1')}"
            sys_obj = rf.get_json(sys_uri)
            mfr = str(sys_obj.get("Manufacturer") or "").strip()
            model = str(sys_obj.get("Model") or "").strip()
            vendor = _detect_vendor(mfr, model) or mfr
            if "dell" in vendor.lower():
                sn = str(sys_obj.get("SKU") or sys_obj.get("SerialNumber") or "").strip()
            else:
                sn = str(sys_obj.get("SerialNumber") or sys_obj.get("SKU") or "").strip()
            bmc_ver = ""
            try:
                mgr = rf.get_json(f"/redfish/v1/Managers/{rf._ids.get('manager_id', '1')}")
                bmc_ver = str(mgr.get("FirmwareVersion") or "").strip()
            except Exception:
                pass
            return {
                "ok": True,
                "status": "online",
                "protocol": "redfish",
                "vendor": vendor,
                "model": model,
                "serial_number": sn,
                "bmc_version": bmc_ver,
                "error": "",
            }
    except RedfishAuthError as exc:
        return {"ok": False, "status": "auth_failed", "error": str(exc)}
    except Exception as exc:
        return {"ok": False, "status": "unreachable", "error": str(exc)}


def _check_ipmi(device: dict[str, Any], timeout: int, ipmitool_path: str) -> dict[str, Any]:
    if not str(device.get("ipmi_user") or "").strip():
        return {"ok": False, "status": "skipped", "error": "未配置 IPMI 用户名"}
    try:
        with open_ipmi(device, timeout=timeout, ipmitool_path=ipmitool_path) as ipmi:
            info = ipmi.collect_asset()
            mfr = str(info.get("vendor") or "").strip()
            model = str(info.get("model") or "").strip()
            return {
                "ok": True,
                "status": "online",
                "protocol": f"ipmi({ipmi.backend})",
                "vendor": _detect_vendor(mfr, model) or mfr,
                "model": model,
                "serial_number": str(info.get("serial_number") or "").strip(),
                "bmc_version": str(info.get("bmc_version") or "").strip(),
                "error": "",
            }
    except Exception as exc:
        msg = str(exc)
        low = msg.lower()
        status = "auth_failed" if any(k in low for k in ("invalid user", "wrong password", "authentication", "unauthorized", "rakp")) else "unreachable"
        return {"ok": False, "status": status, "error": msg}


def _check_ssh(device: dict[str, Any], timeout: int) -> dict[str, Any]:
    host = target_mgmt_ip(device, "ssh")
    port = int(device.get("ssh_port") or 22)
    if not _tcp_probe(host, port, timeout=min(5.0, float(timeout))):
        return {"ok": False, "status": "unreachable", "error": f"SSH 端口 {port} 不通"}
    if not str(device.get("ssh_user") or "").strip():
        return {"ok": False, "status": "skipped", "error": "SSH 端口可达，未配置用户名"}
    try:
        with open_ssh(device, timeout=timeout, interactive=False) as ssh:
            vendor = ""
            model = ""
            sn = ""
            if device.get("device_type") in {"server", "virtualization"}:
                try:
                    info = ssh.collect_asset()
                    vendor = _detect_vendor(info.get("vendor", ""), info.get("model", "")) or info.get("vendor", "")
                    model = info.get("model", "")
                    sn = info.get("serial_number", "")
                except Exception:
                    pass
            return {
                "ok": True,
                "status": "online",
                "protocol": "ssh",
                "vendor": vendor,
                "model": model,
                "serial_number": sn,
                "bmc_version": "",
                "error": "",
            }
    except paramiko.AuthenticationException as exc:
        return {"ok": False, "status": "auth_failed", "error": f"SSH 认证失败：{exc}"}
    except Exception as exc:
        return {"ok": False, "status": "unreachable", "error": str(exc)}


def check_device_connectivity(device: dict[str, Any], timeout: int = 12) -> dict[str, Any]:
    """Verify device reachability/auth across configured protocols and return metadata."""
    t0 = time.monotonic()
    addr = str(device.get("bmc_ip") or device.get("ip") or "").strip()
    base = {
        "device_id": device.get("id", ""),
        "name": device.get("name", ""),
        "ip": addr,
        "status": "unreachable",
        "protocol": "",
        "vendor": "",
        "model": "",
        "serial_number": "",
        "bmc_version": "",
        "error": "",
        "elapsed_ms": 0,
    }
    if not addr:
        base["status"] = "skipped"
        base["error"] = "尚未填写 BMC/带外IP"
        base["elapsed_ms"] = int((time.monotonic() - t0) * 1000)
        return base

    secrets = [
        str(device.get("api_password") or ""),
        str(device.get("redfish_password") or ""),
        str(device.get("ipmi_password") or ""),
        str(device.get("ssh_password") or ""),
        str(device.get("ssh_enable_password") or ""),
    ]
    settings = load_settings()
    order = list(device.get("preferred_protocols") or default_protocols_for_type(str(device.get("device_type") or "server")))
    errors: list[str] = []
    worst_status = "unreachable"
    has_any_auth_fail = False

    for proto in order:
        if proto == "api":
            res = _check_storage_api(device, timeout)
        elif proto == "redfish":
            res = _check_redfish(device, timeout)
        elif proto == "ipmi":
            res = _check_ipmi(device, timeout, settings.ipmitool_path)
        elif proto == "ssh":
            res = _check_ssh(device, timeout)
        else:
            continue
        if res.get("ok"):
            base.update({
                "status": "online",
                "protocol": res.get("protocol", proto),
                "vendor": res.get("vendor", ""),
                "model": res.get("model", ""),
                "serial_number": res.get("serial_number", ""),
                "bmc_version": res.get("bmc_version", ""),
                "error": "",
            })
            base["elapsed_ms"] = int((time.monotonic() - t0) * 1000)
            return base
        st = str(res.get("status") or "unreachable")
        err_msg = redact_secrets(str(res.get("error") or ""), secrets)
        if err_msg:
            errors.append(f"{proto}: {err_msg}")
        if st == "auth_failed":
            has_any_auth_fail = True
        elif st == "skipped" and worst_status == "unreachable" and not errors[:-1]:
            worst_status = "skipped"

    base["status"] = "auth_failed" if has_any_auth_fail else worst_status
    base["error"] = "；".join(errors) or "未配置可用协议或凭据"
    base["elapsed_ms"] = int((time.monotonic() - t0) * 1000)
    return base


def start_check_job(
    customer_name: str,
    device_ids: list[str] | None = None,
    timeout: int = 12,
    concurrency: int = 10,
) -> dict[str, Any]:
    safe_customer = ensure_customer_exists(customer_name)
    all_devices = list_devices(safe_customer)
    missing_ids: list[str] = []
    if device_ids:
        id_set = set(device_ids)
        found_ids = {d["id"] for d in all_devices}
        missing_ids = [did for did in device_ids if did not in found_ids]
        targets = [d for d in all_devices if d["id"] in id_set]
    else:
        targets = [d for d in all_devices if d.get("enabled", True)]

    if not targets:
        raise ValueError("没有可验证通讯的设备")

    job_id = f"chk_{uuid.uuid4().hex[:10]}"
    job: dict[str, Any] = {
        "job_id": job_id,
        "type": "connectivity_check",
        "customer_name": safe_customer,
        "status": "running",
        "total": len(targets),
        "completed": 0,
        "online": 0,
        "auth_failed": 0,
        "unreachable": 0,
        "skipped": 0,
        "missing_device_ids": missing_ids,
        "started_at": now_iso(),
        "finished_at": "",
        "results": [],
        "error": "",
    }
    with _LOCK:
        _prune_jobs_unsafe()
        _CHECK_JOBS[job_id] = job

    def _run() -> None:
        try:
            workers = max(1, min(concurrency, len(targets), 30))
            with ThreadPoolExecutor(max_workers=workers) as pool:
                futs = {pool.submit(check_device_connectivity, dev, timeout): dev for dev in targets}
                for fut in as_completed(futs):
                    dev = futs[fut]
                    try:
                        res = fut.result()
                    except Exception as exc:
                        res = {
                            "device_id": dev["id"],
                            "name": dev.get("name", ""),
                            "ip": dev.get("bmc_ip") or dev.get("ip", ""),
                            "status": "unreachable",
                            "protocol": "",
                            "error": str(exc),
                            "elapsed_ms": 0,
                        }
                    update_device_check_state(safe_customer, dev["id"], res)
                    st = res.get("status", "unreachable")
                    with _LOCK:
                        job["results"].append(res)
                        job["completed"] += 1
                        if st == "online":
                            job["online"] += 1
                        elif st == "auth_failed":
                            job["auth_failed"] += 1
                        elif st == "skipped":
                            job["skipped"] += 1
                        else:
                            job["unreachable"] += 1
            with _LOCK:
                job["status"] = "completed"
        except Exception as exc:
            _LOG.exception("Connectivity check job %s failed", job_id)
            with _LOCK:
                job["status"] = "failed"
                job["error"] = str(exc)
        finally:
            with _LOCK:
                job["finished_at"] = now_iso()

    threading.Thread(target=_run, daemon=True).start()
    return copy.deepcopy(job)


def get_check_job(job_id: str) -> dict[str, Any] | None:
    with _LOCK:
        job = _CHECK_JOBS.get(job_id)
        return copy.deepcopy(job) if job else None
