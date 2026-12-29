"""AI / rule analysis and Word report API."""

from __future__ import annotations

from datetime import datetime
from urllib.parse import quote

from fastapi import APIRouter, HTTPException, Query, Response
from fastapi.responses import FileResponse

from app.models import ReportAnalyzeRequest, ReportDeleteRequest
from app.services import analyzer, report_generator, storage

router = APIRouter(tags=["reports"])


@router.post("/api/reports/analyze")
def run_analysis(payload: ReportAnalyzeRequest):
    try:
        result = analyzer.analyze_and_generate_report(
            customer_name=payload.customer_name,
            date_str=payload.date_str,
            time_str=payload.time_str,
            use_ai=payload.use_ai,
            inspector_name=payload.inspector_name,
            custom_prompt=payload.custom_prompt,
            report_title=payload.report_title,
        )
        return {"report": result}
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"生成报告失败：{exc}")


@router.get("/api/customers/{customer_name}/reports")
def list_customer_reports(customer_name: str):
    try:
        return {
            "customer_name": customer_name,
            "report_root": f"data/{customer_name}/report/",
            "reports": analyzer.list_reports(customer_name),
        }
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.get("/api/customers/{customer_name}/reports/download")
def download_report(customer_name: str, path: str = Query(...)):
    try:
        target = analyzer.resolve_report_file(customer_name, path)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    ext = target.suffix.lower()
    if ext == ".docx":
        media = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
    elif ext == ".md":
        media = "text/markdown; charset=utf-8"
    else:
        media = "application/json; charset=utf-8"

    return FileResponse(
        path=str(target),
        media_type=media,
        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(target.name)}"},
    )


@router.post("/api/reports/delete")
def delete_customer_report(payload: ReportDeleteRequest):
    try:
        return analyzer.delete_report(payload.customer_name, payload.path)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.post("/api/customers/{customer_name}/reports/manual-template")
def export_manual_template_report(customer_name: str):
    try:
        safe_customer = storage.ensure_customer_exists(customer_name)
        devices = storage.list_devices(safe_customer)
        settings = storage.load_settings()
        docx_bytes = report_generator.generate_manual_template_report(
            customer_name=safe_customer,
            devices=devices,
            org_name=settings.org_name or "IT 基础设施运维中心",
            inspector_name=settings.default_inspector_name or "运维工程师",
        )
        fname = f"{safe_customer}_巡检报告手工模版_{datetime.now().strftime('%Y-%m-%d')}.docx"
        return Response(
            content=docx_bytes,
            media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(fname)}"},
        )
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"生成手工模版失败：{exc}")
