"""Device management, connectivity check, subnet scanning, Excel/JSON import-export, and asset API."""

from __future__ import annotations

import json
from urllib.parse import quote

from fastapi import APIRouter, File, Form, HTTPException, Query, Request, Response, UploadFile
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, Field

from app.logging_setup import safe_error_detail
from app.models import (
    AssetCollectRequest,
    DeviceBatchAdd,
    DeviceBatchDelete,
    DeviceCheckBatchRequest,
    DeviceCheckOneRequest,
    DeviceCreate,
    DeviceUpdate,
    ScanRequest,
)
from app.services import asset_collector, auth, connectivity, excel_service, offline_asset_importer, scanner, storage


class OfflineAssetLocalRequest(BaseModel):
    paths: list[str] = Field(..., min_length=1, max_length=200)
    create_missing: bool = True

router = APIRouter(tags=["devices"])


def _public_device(dev: dict) -> dict:
    copy = dict(dev)
    for field in ("api_password", "redfish_password", "ipmi_password", "ssh_password", "ssh_enable_password"):
        copy[f"has_{field}"] = bool(copy.get(field))
        copy[field] = ""
    return copy


def _content_disposition(filename: str) -> dict[str, str]:
    encoded = quote(filename)
    return {"Content-Disposition": f"attachment; filename*=UTF-8''{encoded}"}


@router.post("/api/scan")
def scan_subnet(payload: ScanRequest, request: Request):
    auth.require_perm(request, "can_manage_devices")
    try:
        return scanner.scan_network(
            target=payload.target,
            tcp_ports=payload.tcp_ports,
            probe_ipmi=payload.probe_ipmi,
            probe_redfish=payload.probe_redfish,
            probe_ssh_banner=payload.probe_ssh_banner,
            timeout=payload.timeout,
            concurrency=payload.concurrency,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=500, detail=safe_error_detail("网段扫描失败", exc))


@router.get("/api/customers/{customer_name}/devices")
def get_devices(customer_name: str, request: Request):
    auth.require_customer_access(request, customer_name)
    try:
        devices = storage.list_devices(customer_name)
        return {
            "customer_name": customer_name,
            "file_path": f"data/{customer_name}/device_list.json",
            "devices": [_public_device(d) for d in devices],
        }
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.post("/api/customers/{customer_name}/devices")
def add_device(customer_name: str, payload: DeviceCreate, request: Request):
    auth.require_customer_access(request, customer_name)
    auth.require_perm(request, "can_manage_devices")
    try:
        dev = storage.add_device(customer_name, payload.model_dump())
        return {"device": _public_device(dev)}
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.post("/api/customers/{customer_name}/devices/batch")
def batch_add_devices(customer_name: str, payload: DeviceBatchAdd, request: Request, update_existing: bool = Query(True)):
    auth.require_customer_access(request, customer_name)
    auth.require_perm(request, "can_manage_devices")
    try:
        return storage.batch_add_or_upsert_devices(
            customer_name,
            [d.model_dump() for d in payload.devices],
            update_existing=update_existing,
        )
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.put("/api/customers/{customer_name}/devices/{device_id}")
def update_device(customer_name: str, device_id: str, payload: DeviceUpdate, request: Request):
    auth.require_customer_access(request, customer_name)
    auth.require_perm(request, "can_manage_devices")
    try:
        updates = payload.model_dump(exclude_unset=True)
        for field in ("api_password", "redfish_password", "ipmi_password", "ssh_password", "ssh_enable_password"):
            if field in updates and (updates[field] is None or updates[field] == ""):
                updates.pop(field, None)
        dev = storage.update_device(customer_name, device_id, updates)
        return {"device": _public_device(dev)}
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.post("/api/customers/{customer_name}/devices/batch-delete")
def batch_delete_devices(customer_name: str, payload: DeviceBatchDelete, request: Request):
    auth.require_customer_access(request, customer_name)
    auth.require_perm(request, "can_delete")
    try:
        removed = storage.delete_devices(customer_name, payload.device_ids)
        return {"removed": removed}
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.delete("/api/customers/{customer_name}/devices/{device_id}")
def delete_device(customer_name: str, device_id: str, request: Request):
    auth.require_customer_access(request, customer_name)
    auth.require_perm(request, "can_delete")
    try:
        removed = storage.delete_devices(customer_name, [device_id])
        if removed == 0:
            raise HTTPException(status_code=404, detail="设备不存在")
        return {"ok": True}
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc))


@router.post("/api/customers/{customer_name}/devices/check-one")
def check_one_device(customer_name: str, payload: DeviceCheckOneRequest, request: Request):
    user = auth.require_customer_access(request, customer_name)
    if user.get("role") != "admin" and not (user.get("can_manage_devices") or user.get("can_inspect")):
        raise HTTPException(status_code=403, detail="当前账号无权执行通讯验证")
    try:
        dev = payload.model_dump()
        existing_id = dev.pop("device_id", None)
        timeout = int(dev.pop("timeout", 12))
        if existing_id:
            all_devs = storage.list_devices(customer_name)
            orig = next((d for d in all_devs if d["id"] == existing_id), None)
            if orig:
                dev["id"] = existing_id
                # Preserve existing passwords if frontend left masked field blank
                for field in ("api_password", "redfish_password", "ipmi_password", "ssh_password", "ssh_enable_password"):
                    if not dev.get(field) and orig.get(field):
                        dev[field] = orig[field]
        res = connectivity.check_device_connectivity(dev, timeout=timeout)
        if existing_id:
            updated = storage.update_device_check_state(customer_name, existing_id, res)
            return {"result": res, "device": _public_device(updated) if updated else None}
        return {"result": res}
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=500, detail=safe_error_detail("验证通讯失败", exc))


@router.post("/api/customers/{customer_name}/devices/check")
def check_devices_batch(customer_name: str, payload: DeviceCheckBatchRequest, request: Request):
    user = auth.require_customer_access(request, customer_name)
    if user.get("role") != "admin" and not (user.get("can_manage_devices") or user.get("can_inspect")):
        raise HTTPException(status_code=403, detail="当前账号无权执行批量通讯验证")
    try:
        job = connectivity.start_check_job(
            customer_name=customer_name,
            device_ids=payload.device_ids,
            timeout=payload.timeout,
            concurrency=payload.concurrency,
        )
        return {"job": job}
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.get("/api/devices/check-jobs/{job_id}")
def get_check_job(job_id: str, request: Request):
    user = auth.require_user(request)
    job = connectivity.get_check_job(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="通讯验证任务不存在")
    if not auth.can_access_customer(user, job.get("customer_name", "")):
        raise HTTPException(status_code=403, detail="无权查看该客户任务")
    return {"job": job}


@router.post("/api/customers/{customer_name}/devices/import-excel")
async def import_devices_excel(
    customer_name: str,
    request: Request,
    file: UploadFile = File(...),
    update_existing: bool = Query(True),
):
    auth.require_customer_access(request, customer_name)
    auth.require_perm(request, "can_manage_devices")
    if not (file.filename or "").lower().endswith(".xlsx"):
        raise HTTPException(status_code=400, detail="请上传 .xlsx 格式的 Excel 文件")
    try:
        content = await file.read(excel_service.MAX_EXCEL_BYTES + 1)
        if len(content) > excel_service.MAX_EXCEL_BYTES:
            raise HTTPException(status_code=413, detail="Excel 文件超过 15 MB 大小上限")
        # Run CPU/IO heavy Excel parsing off the event loop (L4)
        parsed, warnings = await run_in_threadpool(excel_service.parse_devices_excel_with_report, content)
        if not parsed:
            detail = "Excel 中没有可导入的设备（每行至少需要填写「设备名称*」或「BMC/带外IP」）"
            if warnings:
                detail += "：" + "；".join(warnings)
            raise ValueError(detail)
        res = await run_in_threadpool(storage.batch_add_or_upsert_devices, customer_name, parsed, update_existing)
        return {"parsed_count": len(parsed), "warnings": warnings, **res}
    except HTTPException:
        raise
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=500, detail=safe_error_detail("导入 Excel 解析失败", exc))


@router.get("/api/customers/{customer_name}/devices/export")
def export_devices(
    customer_name: str,
    request: Request,
    fmt: str = Query("excel", pattern="^(excel|json)$"),
    include_passwords: bool = Query(False),
):
    user = auth.require_customer_access(request, customer_name)
    if include_passwords and user.get("role") != "admin" and not user.get("can_manage_devices"):
        raise HTTPException(status_code=403, detail="仅设备管理员或系统管理员可导出明文密码")
    try:
        devices = storage.list_devices(customer_name)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    if fmt == "json":
        export_list = devices if include_passwords else [_public_device(d) for d in devices]
        body = json.dumps(
            {
                "schema_version": "1.0",
                "customer_name": customer_name,
                "exported_at": storage.now_iso(),
                "device_count": len(export_list),
                "devices": export_list,
            },
            ensure_ascii=False,
            indent=2,
        ).encode("utf-8")
        return Response(
            content=body,
            media_type="application/json; charset=utf-8",
            headers=_content_disposition(f"{customer_name}_device_list.json"),
        )

    xlsx_bytes = excel_service.export_devices_excel_bytes(devices, include_passwords=include_passwords)
    return Response(
        content=xlsx_bytes,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers=_content_disposition(f"{customer_name}_设备清单.xlsx"),
    )


@router.post("/api/customers/{customer_name}/assets/collect")
def start_asset_collect(customer_name: str, payload: AssetCollectRequest, request: Request):
    auth.require_customer_access(request, customer_name)
    auth.require_perm(request, "can_inspect")
    try:
        job = asset_collector.start_asset_collect_job(
            customer_name=customer_name,
            device_ids=payload.device_ids,
            protocols=payload.protocols,
            timeout=payload.timeout,
            concurrency=payload.concurrency,
        )
        return {"job": job}
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.get("/api/assets/jobs/{job_id}")
def get_asset_job(job_id: str, request: Request):
    user = auth.require_user(request)
    job = asset_collector.get_asset_collect_job(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="采集任务不存在")
    if not auth.can_access_customer(user, job.get("customer_name", "")):
        raise HTTPException(status_code=403, detail="无权查看该客户任务")
    return {"job": job}


@router.post("/api/assets/jobs/{job_id}/pause")
def pause_asset_job(job_id: str, request: Request):
    user = auth.require_user(request)
    job = asset_collector.get_asset_collect_job(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="采集任务不存在")
    if not auth.can_access_customer(user, job.get("customer_name", "")):
        raise HTTPException(status_code=403, detail="无权操作该客户任务")
    auth.require_perm(request, "can_inspect")
    try:
        return {"job": asset_collector.pause_asset_collect_job(job_id)}
    except (FileNotFoundError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.post("/api/assets/jobs/{job_id}/resume")
def resume_asset_job(job_id: str, request: Request):
    user = auth.require_user(request)
    job = asset_collector.get_asset_collect_job(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="采集任务不存在")
    if not auth.can_access_customer(user, job.get("customer_name", "")):
        raise HTTPException(status_code=403, detail="无权操作该客户任务")
    auth.require_perm(request, "can_inspect")
    try:
        return {"job": asset_collector.resume_asset_collect_job(job_id)}
    except (FileNotFoundError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.post("/api/assets/jobs/{job_id}/stop")
def stop_asset_job(job_id: str, request: Request):
    user = auth.require_user(request)
    job = asset_collector.get_asset_collect_job(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="采集任务不存在")
    if not auth.can_access_customer(user, job.get("customer_name", "")):
        raise HTTPException(status_code=403, detail="无权操作该客户任务")
    auth.require_perm(request, "can_inspect")
    try:
        return {"job": asset_collector.stop_asset_collect_job(job_id)}
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc))


@router.post("/api/customers/{customer_name}/assets/import-offline")
async def import_offline_assets_upload(
    customer_name: str,
    request: Request,
    files: list[UploadFile] = File(...),
    create_missing: bool = Form(True),
):
    auth.require_customer_access(request, customer_name)
    auth.require_perm(request, "can_manage_devices")
    file_tuples: list[tuple[str, bytes]] = []
    total = 0
    for f in files[:50]:
        content = await f.read()
        total += len(content)
        if total > 250 * 1024 * 1024:
            raise HTTPException(status_code=413, detail="上传文件总大小超过 250 MB 上限")
        file_tuples.append((f.filename or "offline_asset", content))
    try:
        return await run_in_threadpool(
            offline_asset_importer.import_offline_assets_files,
            customer_name,
            file_tuples,
            create_missing=create_missing,
        )
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=500, detail=safe_error_detail("导入离线资产信息失败", exc))


@router.post("/api/customers/{customer_name}/assets/import-offline-local")
async def import_offline_assets_local(
    customer_name: str,
    payload: OfflineAssetLocalRequest,
    request: Request,
):
    auth.require_customer_access(request, customer_name)
    auth.require_perm(request, "can_manage_devices")
    try:
        return await run_in_threadpool(
            offline_asset_importer.import_offline_assets_local_paths,
            customer_name,
            payload.paths,
            create_missing=payload.create_missing,
        )
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=500, detail=safe_error_detail("本地导入离线资产信息失败", exc))


@router.get("/api/customers/{customer_name}/assets/export")
def export_assets(
    customer_name: str,
    request: Request,
    fmt: str = Query("excel", pattern="^(excel|json)$"),
):
    auth.require_customer_access(request, customer_name)
    try:
        devices = storage.list_devices(customer_name)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    if fmt == "json":
        rows = []
        for d in devices:
            asset = d.get("asset_info") if isinstance(d.get("asset_info"), dict) else {}
            rows.append({
                "name": d.get("name", ""),
                "ip": d.get("ip", ""),
                "bmc_ip": d.get("bmc_ip", ""),
                "device_type": d.get("device_type", ""),
                "vendor": asset.get("vendor") or d.get("vendor", ""),
                "model": asset.get("model") or d.get("model", ""),
                "serial_number": asset.get("serial_number") or d.get("serial_number", ""),
                "location": d.get("location", ""),
                "role": d.get("role", ""),
                "asset_info": asset,
            })
        body = json.dumps(
            {
                "customer_name": customer_name,
                "exported_at": storage.now_iso(),
                "asset_count": len(rows),
                "assets": rows,
            },
            ensure_ascii=False,
            indent=2,
        ).encode("utf-8")
        return Response(
            content=body,
            media_type="application/json; charset=utf-8",
            headers=_content_disposition(f"{customer_name}_资产清单.json"),
        )

    xlsx_bytes = excel_service.export_assets_excel_bytes(customer_name, devices)
    return Response(
        content=xlsx_bytes,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers=_content_disposition(f"{customer_name}_资产清单.xlsx"),
    )
