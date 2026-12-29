"""Device management, subnet scanning, Excel/JSON import-export, and asset collection API."""

from __future__ import annotations

import json
from urllib.parse import quote

from fastapi import APIRouter, File, HTTPException, Query, Response, UploadFile

from app.models import (
    AssetCollectRequest,
    DeviceBatchAdd,
    DeviceBatchDelete,
    DeviceCreate,
    DeviceUpdate,
    ScanRequest,
)
from app.services import asset_collector, excel_service, scanner, storage

router = APIRouter(tags=["devices"])


def _public_device(dev: dict) -> dict:
    copy = dict(dev)
    for field in ("redfish_password", "ipmi_password", "ssh_password", "ssh_enable_password"):
        copy[f"has_{field}"] = bool(copy.get(field))
        copy[field] = ""
    return copy


def _content_disposition(filename: str) -> dict[str, str]:
    encoded = quote(filename)
    return {"Content-Disposition": f"attachment; filename*=UTF-8''{encoded}"}


@router.post("/api/scan")
def scan_subnet(payload: ScanRequest):
    try:
        result = scanner.scan_network(
            target=payload.target,
            tcp_ports=payload.tcp_ports,
            probe_ipmi=payload.probe_ipmi,
            probe_redfish=payload.probe_redfish,
            probe_ssh_banner=payload.probe_ssh_banner,
            timeout=payload.timeout,
            concurrency=payload.concurrency,
        )
        return result
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"扫描失败：{exc}")


@router.get("/api/customers/{customer_name}/devices")
def get_devices(customer_name: str):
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
def add_device(customer_name: str, payload: DeviceCreate):
    try:
        dev = storage.add_device(customer_name, payload.model_dump())
        return {"device": _public_device(dev)}
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.post("/api/customers/{customer_name}/devices/batch")
def batch_add_devices(customer_name: str, payload: DeviceBatchAdd, update_existing: bool = Query(True)):
    try:
        res = storage.batch_add_or_upsert_devices(
            customer_name,
            [d.model_dump() for d in payload.devices],
            update_existing=update_existing,
        )
        return res
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.put("/api/customers/{customer_name}/devices/{device_id}")
def update_device(customer_name: str, device_id: str, payload: DeviceUpdate):
    try:
        updates = payload.model_dump(exclude_unset=True)
        # Preserve existing passwords if frontend left masked field empty
        for field in ("redfish_password", "ipmi_password", "ssh_password", "ssh_enable_password"):
            if field in updates and (updates[field] is None or updates[field] == ""):
                updates.pop(field, None)
        dev = storage.update_device(customer_name, device_id, updates)
        return {"device": _public_device(dev)}
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.post("/api/customers/{customer_name}/devices/batch-delete")
def batch_delete_devices(customer_name: str, payload: DeviceBatchDelete):
    try:
        removed = storage.delete_devices(customer_name, payload.device_ids)
        return {"removed": removed}
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.delete("/api/customers/{customer_name}/devices/{device_id}")
def delete_device(customer_name: str, device_id: str):
    try:
        removed = storage.delete_devices(customer_name, [device_id])
        if removed == 0:
            raise HTTPException(status_code=404, detail="设备不存在")
        return {"ok": True}
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc))


@router.post("/api/customers/{customer_name}/devices/import-excel")
async def import_devices_excel(
    customer_name: str,
    file: UploadFile = File(...),
    update_existing: bool = Query(True),
):
    if not (file.filename or "").lower().endswith(".xlsx"):
        raise HTTPException(status_code=400, detail="请上传 .xlsx 格式的 Excel 文件")
    try:
        content = await file.read()
        parsed, warnings = excel_service.parse_devices_excel_with_report(content)
        if not parsed:
            detail = "Excel 中没有可导入的设备（每行至少需要填写「设备名称*」或「BMC/带外IP」）"
            if warnings:
                detail += "：" + "；".join(warnings)
            raise ValueError(detail)
        res = storage.batch_add_or_upsert_devices(customer_name, parsed, update_existing=update_existing)
        return {"parsed_count": len(parsed), "warnings": warnings, **res}
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"导入解析失败：{exc}")


@router.get("/api/customers/{customer_name}/devices/export")
def export_devices(
    customer_name: str,
    fmt: str = Query("excel", pattern="^(excel|json)$"),
    include_passwords: bool = Query(False),
):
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
def start_asset_collect(customer_name: str, payload: AssetCollectRequest):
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
def get_asset_job(job_id: str):
    job = asset_collector.get_asset_collect_job(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="采集任务不存在")
    return {"job": job}


@router.get("/api/customers/{customer_name}/assets/export")
def export_assets(
    customer_name: str,
    fmt: str = Query("excel", pattern="^(excel|json)$"),
):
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
