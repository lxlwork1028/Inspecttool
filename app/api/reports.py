"""Inspection report generation (15-day merge limit), modular MD layout presets, ignore rules, and Word output API."""

from __future__ import annotations

from urllib.parse import quote

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import FileResponse

from app.logging_setup import safe_error_detail
from app.models import (
    IgnoreRuleCreate,
    ManualHealthyReportRequest,
    ReportAnalyzeRequest,
    ReportDeleteRequest,
    ReportLayoutSaveRequest,
    ReportPolishRequest,
    ReportPresetCreate,
)
from app.services import analyzer, auth, report_layout

router = APIRouter(tags=["reports"])


@router.get("/api/reports/presets")
def get_report_presets(request: Request):
    auth.require_user(request)
    return {
        "presets": report_layout.list_report_presets(),
        "modules": report_layout.DEFAULT_MODULE_SPECS,
    }


@router.post("/api/reports/presets")
def save_report_preset(payload: ReportPresetCreate, request: Request):
    auth.require_perm(request, "can_manage_reports")
    try:
        saved = report_layout.save_custom_preset(
            name=payload.name,
            description=payload.description,
            layout=payload.layout,
            preset_id=payload.id,
        )
        return {"preset": saved, "presets": report_layout.list_report_presets()}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.delete("/api/reports/presets/{preset_id}")
def delete_report_preset(preset_id: str, request: Request):
    auth.require_perm(request, "can_manage_reports")
    try:
        report_layout.delete_custom_preset(preset_id)
        return {"ok": True, "presets": report_layout.list_report_presets()}
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.post("/api/reports/analyze")
def run_analysis(payload: ReportAnalyzeRequest, request: Request):
    auth.require_customer_access(request, payload.customer_name)
    auth.require_perm(request, "can_manage_reports")
    try:
        batches = [(b.date_str, b.time_str) for b in payload.batches] if payload.batches else None
        result = analyzer.analyze_and_generate_report(
            customer_name=payload.customer_name,
            date_str=payload.date_str,
            time_str=payload.time_str,
            use_ai=payload.use_ai,
            inspector_name=payload.inspector_name,
            custom_prompt=payload.custom_prompt,
            report_title=payload.report_title,
            batches=batches,
            generate_docx=payload.generate_docx,
        )
        return {"report": result}
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=500, detail=safe_error_detail("生成报告失败", exc))


@router.get("/api/customers/{customer_name}/reports")
def list_customer_reports(customer_name: str, request: Request, include_archived: bool = Query(False)):
    auth.require_customer_access(request, customer_name)
    try:
        return {
            "customer_name": customer_name,
            "report_root": f"data/{customer_name}/report/",
            "reports": analyzer.list_reports(customer_name, include_archived=include_archived),
        }
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.get("/api/customers/{customer_name}/reports/detail")
def get_report_detail(customer_name: str, request: Request, path: str = Query(...)):
    auth.require_customer_access(request, customer_name)
    try:
        return analyzer.get_report_detail(customer_name, path)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.post("/api/reports/save-layout")
def save_report_layout(payload: ReportLayoutSaveRequest, request: Request):
    user = auth.require_customer_access(request, payload.customer_name)
    auth.require_perm(request, "can_manage_reports")
    try:
        res = analyzer.save_report_layout_and_content(
            customer_name=payload.customer_name,
            rel_path=payload.path,
            title=payload.title,
            inspector_name=payload.inspector_name,
            reviewer_name=payload.reviewer_name,
            org_name=payload.org_name,
            executive_summary=payload.executive_summary,
            overview_paragraphs=payload.overview_paragraphs,
            layout=payload.layout,
            anomalies_updates=payload.anomalies_updates,
            recommendation_items=payload.recommendation_items,
            actor=str(user.get("username") or "admin"),
            generate_docx=payload.generate_docx,
        )
        return res
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=500, detail=safe_error_detail("保存报告排版失败", exc))


@router.get("/api/customers/{customer_name}/reports/content")
def read_report_md_content(customer_name: str, request: Request, path: str = Query(...)):
    auth.require_customer_access(request, customer_name)
    try:
        md = analyzer.read_report_markdown(customer_name, path)
        return {"path": path, "content": md}
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.get("/api/customers/{customer_name}/reports/download")
def download_report(customer_name: str, request: Request, path: str = Query(...)):
    auth.require_customer_access(request, customer_name)
    try:
        if path.lower().endswith(".docx"):
            target = analyzer.ensure_report_docx(customer_name, path)
        else:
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


@router.post("/api/reports/polish")
def polish_customer_report(payload: ReportPolishRequest, request: Request):
    auth.require_customer_access(request, payload.customer_name)
    auth.require_perm(request, "can_manage_reports")
    try:
        res = analyzer.polish_existing_report(
            customer_name=payload.customer_name,
            rel_path=payload.path,
            custom_prompt=payload.custom_prompt,
        )
        return {"report": res}
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except RuntimeError as exc:
        raise HTTPException(status_code=502, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=500, detail=safe_error_detail("AI 润色报告失败", exc))


@router.post("/api/reports/delete")
def delete_customer_report(payload: ReportDeleteRequest, request: Request):
    auth.require_customer_access(request, payload.customer_name)
    auth.require_perm(request, "can_delete")
    try:
        return analyzer.delete_report(payload.customer_name, payload.path)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.post("/api/customers/{customer_name}/reports/manual-template")
def create_manual_healthy_md_report(
    customer_name: str,
    request: Request,
    payload: ManualHealthyReportRequest | None = None,
):
    """Create an all-healthy persisted MD/JSON/DOCX report and return metadata to open Layout Studio."""
    auth.require_customer_access(request, customer_name)
    auth.require_perm(request, "can_manage_reports")
    try:
        req = payload or ManualHealthyReportRequest()
        report = analyzer.create_manual_healthy_report(
            customer_name=customer_name,
            inspector_name=req.inspector_name,
            report_title=req.report_title,
            inspection_date=req.inspection_date,
        )
        return {"report": report}
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=500, detail=safe_error_detail("生成健康巡检 MD 模版失败", exc))


# ---------- Customer Ignore / False-Positive Rules ----------

@router.get("/api/customers/{customer_name}/ignore-rules")
def list_ignore_rules(customer_name: str, request: Request):
    auth.require_customer_access(request, customer_name)
    try:
        return {"rules": report_layout.load_ignore_rules(customer_name)}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.post("/api/customers/{customer_name}/ignore-rules")
def create_ignore_rule(customer_name: str, payload: IgnoreRuleCreate, request: Request):
    user = auth.require_customer_access(request, customer_name)
    auth.require_perm(request, "can_manage_reports")
    try:
        rule = report_layout.add_ignore_rule(customer_name, payload.model_dump(), actor=str(user.get("username") or "admin"))
        return {"rule": rule, "rules": report_layout.load_ignore_rules(customer_name)}
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.delete("/api/customers/{customer_name}/ignore-rules/{rule_id}")
def remove_ignore_rule(customer_name: str, rule_id: str, request: Request):
    auth.require_customer_access(request, customer_name)
    auth.require_perm(request, "can_manage_reports")
    try:
        report_layout.delete_ignore_rule(customer_name, rule_id)
        return {"ok": True, "rules": report_layout.load_ignore_rules(customer_name)}
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
