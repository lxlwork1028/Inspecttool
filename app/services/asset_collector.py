"""Batch hardware asset collector across Redfish, REST API, IPMI, and SSH with pause/resume/stop."""

from __future__ import annotations

import copy
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Any

from app.logging_setup import get_logger
from app.models import default_protocols_for_type
from app.services.protocols.base import redact_secrets
from app.services.protocols.ipmi_client import open_ipmi
from app.services.protocols.redfish_client import RedfishCancelled, open_redfish
from app.services.protocols.ssh_client import open_ssh
from app.services.protocols.storage_api_client import open_storage_api
from app.services.storage import (
    list_devices,
    load_settings,
    merge_device_asset,
    now_iso,
)

_LOG = get_logger("asset_collector")
_JOBS_LOCK = threading.RLock()
_ASSET_JOBS: dict[str, dict[str, Any]] = {}
_JOB_CONTROLS: dict[str, dict[str, threading.Event]] = {}
_MAX_JOBS = 100
_ACTIVE_STATUSES = {"running", "paused", "stopping"}


class AssetCollectCancelled(RuntimeError):
    """Raised when the user stops an asset collection job."""


def _prune_jobs_unsafe() -> None:
    if len(_ASSET_JOBS) <= _MAX_JOBS:
        return
    finished = sorted(
        ((k, v) for k, v in _ASSET_JOBS.items() if v.get("status") not in _ACTIVE_STATUSES),
        key=lambda kv: kv[1].get("finished_at") or kv[1].get("started_at") or "",
    )
    for k, _ in finished[: len(_ASSET_JOBS) - _MAX_JOBS]:
        _ASSET_JOBS.pop(k, None)
        _JOB_CONTROLS.pop(k, None)


def _device_secrets(device: dict[str, Any]) -> list[str]:
    return [
        str(device.get("api_password") or ""),
        str(device.get("redfish_password") or ""),
        str(device.get("ipmi_password") or ""),
        str(device.get("ssh_password") or ""),
        str(device.get("ssh_enable_password") or ""),
    ]


def _wait_if_paused(pause_flag: threading.Event | None, cancel_flag: threading.Event | None) -> bool:
    """Block while paused; return True if cancelled while waiting or before starting."""
    if cancel_flag is not None and cancel_flag.is_set():
        return True
    while pause_flag is not None and pause_flag.is_set():
        if cancel_flag is not None and cancel_flag.is_set():
            return True
        time.sleep(0.15)
    return bool(cancel_flag is not None and cancel_flag.is_set())


def collect_device_asset(
    device: dict[str, Any],
    protocols: list[str] | None = None,
    timeout: int = 15,
    *,
    cancel_event: threading.Event | None = None,
) -> dict[str, Any]:
    """Try configured protocols in order until hardware asset & component PN/SN info is collected."""
    if cancel_event is not None and cancel_event.is_set():
        raise AssetCollectCancelled("任务已停止")
    if not (str(device.get("bmc_ip") or "").strip() or str(device.get("ip") or "").strip()):
        raise RuntimeError("尚未填写 BMC/带外IP，请在「设备与资产」界面补填后再采集")

    settings = load_settings()
    dev_order = list(device.get("preferred_protocols") or default_protocols_for_type(str(device.get("device_type") or "")))
    if protocols:
        allowed = set(protocols)
        order = [p for p in dev_order if p in allowed] + [p for p in protocols if p not in dev_order]
    else:
        order = dev_order

    errors: list[str] = []
    merged: dict[str, Any] = {}
    used_protocols: list[str] = []
    secrets = _device_secrets(device)
    # Per-device total deadline so slow Redfish fanout never hangs indefinitely
    deadline = time.monotonic() + max(30, min(timeout * 8, 180))

    for proto in order:
        if cancel_event is not None and cancel_event.is_set():
            raise AssetCollectCancelled("任务已停止")
        try:
            if proto == "api":
                if not (device.get("api_user") or device.get("redfish_user") or device.get("ssh_user")):
                    errors.append("api: 未配置用户名")
                    continue
                with open_storage_api(device, timeout=timeout) as sapi:
                    info = sapi.collect_asset()
            elif proto == "redfish":
                if not (device.get("redfish_user") or device.get("bmc_ip") or device.get("ip")):
                    continue
                if not device.get("redfish_user"):
                    errors.append("redfish: 未配置用户名")
                    continue
                with open_redfish(device, timeout=timeout, deadline=deadline, cancel_event=cancel_event) as rf:
                    info = rf.collect_asset()
            elif proto == "ipmi":
                if not device.get("ipmi_user"):
                    errors.append("ipmi: 未配置用户名")
                    continue
                with open_ipmi(device, timeout=timeout, ipmitool_path=settings.ipmitool_path) as ipmi:
                    info = ipmi.collect_asset()
            elif proto == "ssh":
                if not device.get("ssh_user"):
                    errors.append("ssh: 未配置用户名")
                    continue
                with open_ssh(device, timeout=timeout, interactive=(device.get("device_type") in {"switch", "storage"})) as ssh:
                    info = ssh.collect_asset()
            else:
                continue

            used_protocols.append(info.get("source_protocol") or proto)
            for k, v in info.items():
                if k == "raw_fields":
                    merged.setdefault("raw_fields", {}).update(v or {})
                elif k == "components":
                    if isinstance(v, list) and v and not merged.get("components"):
                        merged["components"] = v
                    elif isinstance(v, list) and len(v) > len(merged.get("components") or []):
                        merged["components"] = v
                elif (v not in ("", None)) and merged.get(k) in ("", None):
                    merged[k] = v

            # Stop early when we got core identity + detailed components from Redfish / Storage API
            if proto in {"redfish", "api"} and merged.get("serial_number") and merged.get("model"):
                break
        except (RedfishCancelled, AssetCollectCancelled):
            raise AssetCollectCancelled("任务已停止")
        except Exception as exc:
            errors.append(f"{proto}: {redact_secrets(str(exc), secrets)}")

    if not used_protocols:
        raise RuntimeError("；".join(errors) or "没有可用协议或凭据")

    merged["collected_at"] = now_iso()
    merged["source_protocol"] = ", ".join(used_protocols)
    merged["asset_source"] = "online"
    merged.setdefault("components", [])
    if errors:
        merged["raw_fields"] = {**merged.get("raw_fields", {}), "fallback_errors": errors}
    return merged


def start_asset_collect_job(
    customer_name: str,
    device_ids: list[str] | None = None,
    protocols: list[str] | None = None,
    timeout: int = 15,
    concurrency: int = 5,
) -> dict[str, Any]:
    devices = list_devices(customer_name)
    missing_device_ids: list[str] = []
    if device_ids:
        id_set = set(device_ids)
        found_ids = {d["id"] for d in devices}
        missing_device_ids = [did for did in device_ids if did not in found_ids]
        targets = [d for d in devices if d["id"] in id_set]
    else:
        targets = [d for d in devices if d.get("enabled", True)]

    if not targets:
        raise ValueError("没有可采集资产信息的设备")

    job_id = uuid.uuid4().hex[:12]
    pause_flag = threading.Event()
    cancel_flag = threading.Event()
    job = {
        "job_id": job_id,
        "type": "asset_collect",
        "customer_name": customer_name,
        "status": "running",
        "paused": False,
        "total": len(targets),
        "completed": 0,
        "succeeded": 0,
        "failed": 0,
        "skipped": 0,
        "missing_device_ids": missing_device_ids,
        "current_devices": [],
        "started_at": now_iso(),
        "finished_at": "",
        "results": [],
        "error": "",
    }
    with _JOBS_LOCK:
        _prune_jobs_unsafe()
        _ASSET_JOBS[job_id] = job
        _JOB_CONTROLS[job_id] = {"pause": pause_flag, "cancel": cancel_flag}

    def _run_one(dev: dict[str, Any]) -> tuple[dict[str, Any], str]:
        did = dev["id"]
        if _wait_if_paused(pause_flag, cancel_flag):
            return {
                "device_id": did,
                "name": dev["name"],
                "ip": dev.get("bmc_ip") or dev.get("ip", ""),
                "ok": False,
                "skipped": True,
                "serial_number": "",
                "model": "",
                "component_count": 0,
                "source_protocol": "",
                "error": "任务已停止，未执行",
            }, "skipped"

        with _JOBS_LOCK:
            if did not in job["current_devices"]:
                job["current_devices"].append(dev["name"])
        try:
            info = collect_device_asset(dev, protocols, timeout, cancel_event=cancel_flag)
            merge_device_asset(customer_name, did, info)
            return {
                "device_id": did,
                "name": dev["name"],
                "ip": dev.get("bmc_ip") or dev.get("ip", ""),
                "ok": True,
                "skipped": False,
                "serial_number": info.get("serial_number", ""),
                "model": info.get("model", ""),
                "component_count": len(info.get("components") or []),
                "source_protocol": info.get("source_protocol", ""),
                "error": "",
            }, "succeeded"
        except AssetCollectCancelled:
            return {
                "device_id": did,
                "name": dev["name"],
                "ip": dev.get("bmc_ip") or dev.get("ip", ""),
                "ok": False,
                "skipped": True,
                "serial_number": "",
                "model": "",
                "component_count": 0,
                "source_protocol": "",
                "error": "任务已停止",
            }, "skipped"
        except Exception as exc:
            _LOG.warning("Asset collect failed for %s: %s", did, exc)
            return {
                "device_id": did,
                "name": dev["name"],
                "ip": dev.get("bmc_ip") or dev.get("ip", ""),
                "ok": False,
                "skipped": False,
                "serial_number": "",
                "model": "",
                "component_count": 0,
                "source_protocol": "",
                "error": str(exc),
            }, "failed"
        finally:
            with _JOBS_LOCK:
                if dev["name"] in job["current_devices"]:
                    job["current_devices"].remove(dev["name"])

    def _run() -> None:
        try:
            workers = max(1, min(concurrency, len(targets), 20))
            with ThreadPoolExecutor(max_workers=workers) as pool:
                futs = [pool.submit(_run_one, dev) for dev in targets]
                for fut in as_completed(futs):
                    entry, outcome = fut.result()
                    with _JOBS_LOCK:
                        job[outcome] = int(job.get(outcome, 0)) + 1
                        job["results"].append(entry)
                        job["completed"] += 1
            with _JOBS_LOCK:
                if cancel_flag.is_set():
                    job["status"] = "cancelled"
                    job["paused"] = False
                else:
                    job["status"] = "completed"
                    job["paused"] = False
        except Exception as exc:
            _LOG.exception("Asset collect job %s crashed", job_id)
            with _JOBS_LOCK:
                job["status"] = "failed"
                job["paused"] = False
                job["error"] = f"资产采集任务异常终止：{exc}"
        finally:
            with _JOBS_LOCK:
                if job.get("status") in _ACTIVE_STATUSES:
                    job["status"] = "cancelled" if cancel_flag.is_set() else "failed"
                job["paused"] = False
                job["current_devices"] = []
                job["finished_at"] = now_iso()
                _JOB_CONTROLS.pop(job_id, None)

    threading.Thread(target=_run, daemon=True).start()
    return copy.deepcopy(job)


def get_asset_collect_job(job_id: str) -> dict[str, Any] | None:
    with _JOBS_LOCK:
        job = _ASSET_JOBS.get(job_id)
        return copy.deepcopy(job) if job else None


def pause_asset_collect_job(job_id: str) -> dict[str, Any]:
    with _JOBS_LOCK:
        job = _ASSET_JOBS.get(job_id)
        ctrl = _JOB_CONTROLS.get(job_id)
        if not job:
            raise FileNotFoundError("采集任务不存在")
        if job["status"] not in {"running", "paused"} or not ctrl:
            raise ValueError(f"当前状态（{job['status']}）不支持暂停")
        ctrl["pause"].set()
        job["paused"] = True
        job["status"] = "paused"
        return copy.deepcopy(job)


def resume_asset_collect_job(job_id: str) -> dict[str, Any]:
    with _JOBS_LOCK:
        job = _ASSET_JOBS.get(job_id)
        ctrl = _JOB_CONTROLS.get(job_id)
        if not job:
            raise FileNotFoundError("采集任务不存在")
        if job["status"] != "paused" or not ctrl:
            raise ValueError(f"当前状态（{job['status']}）无需继续")
        ctrl["pause"].clear()
        job["paused"] = False
        job["status"] = "running"
        return copy.deepcopy(job)


def stop_asset_collect_job(job_id: str) -> dict[str, Any]:
    with _JOBS_LOCK:
        job = _ASSET_JOBS.get(job_id)
        ctrl = _JOB_CONTROLS.get(job_id)
        if not job:
            raise FileNotFoundError("采集任务不存在")
        if job["status"] not in _ACTIVE_STATUSES or not ctrl:
            return copy.deepcopy(job)
        ctrl["cancel"].set()
        ctrl["pause"].clear()  # wake paused workers so they exit immediately
        job["paused"] = False
        job["status"] = "stopping"
        return copy.deepcopy(job)
