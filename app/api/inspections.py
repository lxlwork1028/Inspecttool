"""Inspection execution, raw log browsing, and batch ZIP export API."""

from __future__ import annotations

from urllib.parse import quote

from fastapi import APIRouter, HTTPException, Query, Response

from app.models import InspectionStartRequest, LogDeleteRequest, LogZipRequest
from app.services import inspector

router = APIRouter(tags=["inspections"])


@router.post("/api/inspections/start")
def start_inspection(payload: InspectionStartRequest):
    try:
        job = inspector.start_inspection_job(
            customer_name=payload.customer_name,
            device_ids=payload.device_ids,
            protocols=payload.protocols,
            tool_overrides=payload.tool_overrides,
            timeout=payload.timeout,
            concurrency=payload.concurrency,
            auto_analyze=payload.auto_analyze,
        )
        return {"job": job}
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.get("/api/inspections/jobs/{job_id}")
def get_job(job_id: str):
    job = inspector.get_inspection_job(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="巡检任务不存在")
    return {"job": job}


@router.get("/api/customers/{customer_name}/logs")
def list_logs(customer_name: str):
    try:
        runs = inspector.list_inspection_runs(customer_name)
        return {"customer_name": customer_name, "log_root": f"log/{customer_name}/", "runs": runs}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.get("/api/customers/{customer_name}/logs/content")
def read_log_content(customer_name: str, path: str = Query(...)):
    try:
        text = inspector.read_log_file_text(customer_name, path)
        return {"path": path, "content": text}
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.post("/api/logs/export-zip")
def export_logs_zip(payload: LogZipRequest):
    try:
        fname, data = inspector.build_logs_zip(
            customer_name=payload.customer_name,
            entries=payload.entries,
            archive_name=payload.archive_name,
        )
        return Response(
            content=data,
            media_type="application/zip",
            headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(fname)}"},
        )
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.post("/api/logs/delete")
def delete_logs(payload: LogDeleteRequest):
    try:
        return inspector.delete_log_entries(customer_name=payload.customer_name, entries=payload.entries)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
