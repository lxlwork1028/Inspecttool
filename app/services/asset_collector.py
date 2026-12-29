"""Batch hardware asset collector across Redfish, IPMI, and SSH."""

from __future__ import annotations

import threading
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Any

from app.models import default_protocols_for_type
from app.services.protocols.base import redact_secrets
from app.services.protocols.ipmi_client import open_ipmi
from app.services.protocols.redfish_client import open_redfish
from app.services.protocols.ssh_client import open_ssh
from app.services.storage import (
    list_devices,
    load_settings,
    merge_device_asset,
    now_iso,
)

_JOBS_LOCK = threading.RLock()
_ASSET_JOBS: dict[str, dict[str, Any]] = {}


def _device_secrets(device: dict[str, Any]) -> list[str]:
    return [
        str(device.get("redfish_password") or ""),
        str(device.get("ipmi_password") or ""),
        str(device.get("ssh_password") or ""),
        str(device.get("ssh_enable_password") or ""),
    ]


def collect_device_asset(
    device: dict[str, Any],
    protocols: list[str] | None = None,
    timeout: int = 15,
) -> dict[str, Any]:
    """Try configured protocols in order until hardware asset info is collected."""
    if not (str(device.get("bmc_ip") or "").strip() or str(device.get("ip") or "").strip()):
        raise RuntimeError("尚未填写 BMC/带外IP，请在「设备与资产」界面补填后再采集")
    settings = load_settings()
    dev_order = list(device.get("preferred_protocols") or default_protocols_for_type(str(device.get("device_type") or "")))
    if protocols:
        allowed = set(protocols)
        # Keep the device's own preferred protocol priority first, then any extra allowed fallback
        order = [p for p in dev_order if p in allowed] + [p for p in protocols if p not in dev_order]
    else:
        order = dev_order
    errors: list[str] = []
    merged: dict[str, Any] = {}
    used_protocols: list[str] = []
    secrets = _device_secrets(device)

    for proto in order:
        try:
            if proto == "redfish":
                if not (device.get("redfish_user") or device.get("bmc_ip") or device.get("ip")):
                    continue
                if not device.get("redfish_user"):
                    errors.append("redfish: 未配置用户名")
                    continue
                with open_redfish(device, timeout=timeout) as rf:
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
                elif (v not in ("", None)) and merged.get(k) in ("", None):
                    merged[k] = v
            # Stop early if we got core fields (SN + model + CPU/RAM) from Redfish
            if proto == "redfish" and merged.get("serial_number") and merged.get("model"):
                break
        except Exception as exc:
            errors.append(f"{proto}: {redact_secrets(str(exc), secrets)}")

    if not used_protocols:
        raise RuntimeError("；".join(errors) or "没有可用协议或凭据")

    merged["collected_at"] = now_iso()
    merged["source_protocol"] = ", ".join(used_protocols)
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
    if device_ids:
        id_set = set(device_ids)
        targets = [d for d in devices if d["id"] in id_set]
    else:
        targets = [d for d in devices if d.get("enabled", True)]

    if not targets:
        raise ValueError("没有可采集资产信息的设备")

    job_id = uuid.uuid4().hex[:12]
    job = {
        "job_id": job_id,
        "type": "asset_collect",
        "customer_name": customer_name,
        "status": "running",
        "total": len(targets),
        "completed": 0,
        "succeeded": 0,
        "failed": 0,
        "started_at": now_iso(),
        "finished_at": "",
        "results": [],
    }
    with _JOBS_LOCK:
        _ASSET_JOBS[job_id] = job

    def _run() -> None:
        workers = max(1, min(concurrency, len(targets), 20))
        with ThreadPoolExecutor(max_workers=workers) as pool:
            futs = {
                pool.submit(collect_device_asset, dev, protocols, timeout): dev
                for dev in targets
            }
            for fut in as_completed(futs):
                dev = futs[fut]
                try:
                    info = fut.result()
                    merge_device_asset(customer_name, dev["id"], info)
                    entry = {
                        "device_id": dev["id"],
                        "name": dev["name"],
                        "ip": dev["ip"],
                        "ok": True,
                        "serial_number": info.get("serial_number", ""),
                        "model": info.get("model", ""),
                        "source_protocol": info.get("source_protocol", ""),
                        "error": "",
                    }
                    with _JOBS_LOCK:
                        job["succeeded"] += 1
                except Exception as exc:
                    entry = {
                        "device_id": dev["id"],
                        "name": dev["name"],
                        "ip": dev["ip"],
                        "ok": False,
                        "serial_number": "",
                        "model": "",
                        "source_protocol": "",
                        "error": str(exc),
                    }
                    with _JOBS_LOCK:
                        job["failed"] += 1
                with _JOBS_LOCK:
                    job["results"].append(entry)
                    job["completed"] += 1
        with _JOBS_LOCK:
            job["status"] = "completed"
            job["finished_at"] = now_iso()

    threading.Thread(target=_run, daemon=True).start()
    return dict(job)


def get_asset_collect_job(job_id: str) -> dict[str, Any] | None:
    with _JOBS_LOCK:
        job = _ASSET_JOBS.get(job_id)
        return dict(job) if job else None
