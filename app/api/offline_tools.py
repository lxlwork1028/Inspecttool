"""Offline single-file Go inspection tool catalog, native devices.json export, and result ZIP import API."""

from __future__ import annotations

from urllib.parse import quote

from fastapi import APIRouter, File, Form, HTTPException, Query, Request, Response, UploadFile
from fastapi.concurrency import run_in_threadpool

from app.logging_setup import safe_error_detail
from app.models import OfflineToolsUpdateRequest
from app.services import auth, offline_tools

router = APIRouter(tags=["offline_tools"])


@router.get("/api/offline-tools")
def get_offline_tools(request: Request):
    auth.require_user(request)
    return {
        "tools": offline_tools.list_offline_tools(),
        "manifest_url": offline_tools.DEFAULT_MANIFEST_URL,
        "release_repo": offline_tools.PUBLIC_RELEASE_REPO,
    }


@router.get("/api/offline-tools/latest")
def get_offline_tools_latest(request: Request):
    """Fetch latest binary-only release manifest (no GitHub token required; offline-safe)."""
    auth.require_user(request)
    return offline_tools.fetch_latest_manifest()


@router.put("/api/offline-tools")
def update_offline_tools(payload: OfflineToolsUpdateRequest, request: Request):
    auth.require_perm(request, "can_manage_settings")
    try:
        saved = offline_tools.save_offline_tools([t.model_dump() for t in payload.tools])
        return {"ok": True, "tools": saved}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.get("/api/customers/{customer_name}/offline-tools/{tool_id}/export-devices")
def export_offline_tool_devices(
    customer_name: str,
    tool_id: str,
    request: Request,
    include_passwords: bool = Query(False),
):
    user = auth.require_customer_access(request, customer_name)
    if include_passwords and user.get("role") != "admin" and not user.get("can_manage_devices"):
        raise HTTPException(status_code=403, detail="仅设备管理员或系统管理员可导出明文密码")
    try:
        fname, data = offline_tools.export_tool_devices_json(
            customer_name,
            tool_id,
            include_passwords=include_passwords,
        )
        return Response(
            content=data,
            media_type="application/json; charset=utf-8",
            headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(fname)}"},
        )
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.post("/api/customers/{customer_name}/offline-tools/import-result-zip")
async def import_go_result_zip(
    customer_name: str,
    request: Request,
    file: UploadFile = File(...),
    auto_report: bool = Form(True),
    inspector_name: str = Form(""),
    report_title: str = Form(""),
):
    auth.require_customer_access(request, customer_name)
    auth.require_perm(request, "can_inspect")
    fname = file.filename or "results.zip"
    if not (fname.lower().endswith(".zip") or fname.lower().endswith(".json")):
        raise HTTPException(status_code=400, detail="请上传单文件巡检工具导出的 .zip 压缩包或 .json 结果文件")
    try:
        content = await file.read(offline_tools._MAX_RESULT_ZIP_BYTES + 1)
        if len(content) > offline_tools._MAX_RESULT_ZIP_BYTES:
            raise HTTPException(status_code=413, detail="上传文件超过 250 MB 上限")
        res = await run_in_threadpool(
            offline_tools.import_go_tool_result_zip,
            customer_name,
            content,
            fname,
            auto_report=auto_report,
            inspector_name=inspector_name,
            report_title=report_title,
        )
        return res
    except HTTPException:
        raise
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=500, detail=safe_error_detail("导入巡检结果包失败", exc))
