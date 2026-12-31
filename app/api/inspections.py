"""Inspection execution, raw log browsing, and batch ZIP export API with RBAC."""

from __future__ import annotations

from urllib.parse import quote

from fastapi import APIRouter, HTTPException, Query, Request, Response

from app.models import InspectionStartRequest, LogDeleteRequest, LogZipRequest
from app.services import auth, inspector

router = APIRouter(tags=["inspections"])


@router.post("/api/inspections/start")
def start_inspection(payload: InspectionStartRequest, request: Request):
    auth.require_customer_access(request, payload.customer_name)
    auth.require_perm(request, "can_inspect")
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
def get_job(job_id: str, request: Request):
    user = auth.require_user(request)
    job = inspector.get_inspection_job(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="巡检任务不存在")
    if not auth.can_access_customer(user, job.get("customer_name", "")):
        raise HTTPException(status_code=403, detail="无权查看该客户任务")
    return {"job": job}


@router.get("/api/customers/{customer_name}/logs")
def list_logs(customer_name: str, request: Request, include_archived: bool = Query(False)):
    auth.require_customer_access(request, customer_name)
    try:
        runs = inspector.list_inspection_runs(customer_name, include_archived=include_archived)
        return {"customer_name": customer_name, "log_root": f"log/{customer_name}/", "runs": runs}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.get("/api/customers/{customer_name}/logs/content")
def read_log_content(customer_name: str, request: Request, path: str = Query(...)):
    auth.require_customer_access(request, customer_name)
    try:
        text = inspector.read_log_file_text(customer_name, path)
        return {"path": path, "content": text}
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.post("/api/logs/export-zip")
def export_logs_zip(payload: LogZipRequest, request: Request):
    auth.require_customer_access(request, payload.customer_name)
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
def delete_logs(payload: LogDeleteRequest, request: Request):
    auth.require_customer_access(request, payload.customer_name)
    auth.require_perm(request, "can_delete")
    try:
        return inspector.delete_log_entries(customer_name=payload.customer_name, entries=payload.entries)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
