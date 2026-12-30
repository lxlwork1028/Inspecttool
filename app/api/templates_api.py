"""Template download & upload API with RBAC, size limits, and docx validation (L4, L9)."""

from __future__ import annotations

import io
import zipfile
from urllib.parse import quote

from fastapi import APIRouter, File, HTTPException, Request, Response, UploadFile
from fastapi.concurrency import run_in_threadpool

from app.config import EXCEL_TEMPLATE_FILE, WORD_TEMPLATE_FILE
from app.services import auth, excel_service, report_generator

router = APIRouter(prefix="/api/templates", tags=["templates"])

_MAX_DOCX_UPLOAD_BYTES = 20 * 1024 * 1024  # 20 MiB (L9)


def _cd(filename: str) -> dict[str, str]:
    return {"Content-Disposition": f"attachment; filename*=UTF-8''{quote(filename)}"}


@router.get("/info")
def templates_info(request: Request):
    auth.require_user(request)
    return {
        "excel_template": {
            "exists": EXCEL_TEMPLATE_FILE.exists(),
            "path": "templates/device_import_template.xlsx",
            "size": EXCEL_TEMPLATE_FILE.stat().st_size if EXCEL_TEMPLATE_FILE.exists() else 0,
        },
        "word_template": {
            "exists": WORD_TEMPLATE_FILE.exists(),
            "path": "templates/inspection_report_template.docx",
            "size": WORD_TEMPLATE_FILE.stat().st_size if WORD_TEMPLATE_FILE.exists() else 0,
        },
    }


@router.get("/device-excel")
def download_device_excel_template(request: Request):
    auth.require_user(request)
    if not EXCEL_TEMPLATE_FILE.exists():
        excel_service.generate_device_template(EXCEL_TEMPLATE_FILE)
    data = EXCEL_TEMPLATE_FILE.read_bytes()
    return Response(
        content=data,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers=_cd("设备批量导入模版.xlsx"),
    )


@router.get("/report-word")
def download_report_word_template(request: Request):
    auth.require_user(request)
    if not WORD_TEMPLATE_FILE.exists():
        report_generator.generate_word_template(WORD_TEMPLATE_FILE)
    data = WORD_TEMPLATE_FILE.read_bytes()
    return Response(
        content=data,
        media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        headers=_cd("机房设备巡检报告模版.docx"),
    )


def _validate_and_save_docx(content: bytes) -> None:
    if len(content) < 100:
        raise ValueError("上传文件无效")
    if len(content) > _MAX_DOCX_UPLOAD_BYTES:
        raise ValueError("Word 模版超过 20 MB 大小上限")
    try:
        with zipfile.ZipFile(io.BytesIO(content)) as zf:
            if "word/document.xml" not in zf.namelist():
                raise ValueError("上传的文件不是有效的 .docx 文档（缺少 word/document.xml）")
    except zipfile.BadZipFile:
        raise ValueError("上传的文件不是有效的 .docx 文档")
    WORD_TEMPLATE_FILE.parent.mkdir(parents=True, exist_ok=True)
    WORD_TEMPLATE_FILE.write_bytes(content)


@router.post("/report-word")
async def upload_report_word_template(request: Request, file: UploadFile = File(...)):
    auth.require_perm(request, "can_manage_settings")
    if not (file.filename or "").lower().endswith(".docx"):
        raise HTTPException(status_code=400, detail="请上传 .docx 格式的 Word 模版")
    content = await file.read(_MAX_DOCX_UPLOAD_BYTES + 1)
    if len(content) > _MAX_DOCX_UPLOAD_BYTES:
        raise HTTPException(status_code=413, detail="Word 模版超过 20 MB 大小上限")
    try:
        await run_in_threadpool(_validate_and_save_docx, content)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return {"ok": True, "size": len(content), "path": "templates/inspection_report_template.docx"}


@router.post("/report-word/reset")
def reset_report_word_template(request: Request):
    auth.require_perm(request, "can_manage_settings")
    report_generator.generate_word_template(WORD_TEMPLATE_FILE)
    return {"ok": True, "path": "templates/inspection_report_template.docx"}
