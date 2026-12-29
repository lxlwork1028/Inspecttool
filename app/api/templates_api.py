"""Template download & upload API for Excel import and Word inspection reports."""

from __future__ import annotations

from urllib.parse import quote

from fastapi import APIRouter, File, HTTPException, Response, UploadFile

from app.config import EXCEL_TEMPLATE_FILE, WORD_TEMPLATE_FILE
from app.services import excel_service, report_generator

router = APIRouter(prefix="/api/templates", tags=["templates"])


def _cd(filename: str) -> dict[str, str]:
    return {"Content-Disposition": f"attachment; filename*=UTF-8''{quote(filename)}"}


@router.get("/info")
def templates_info():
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
def download_device_excel_template():
    if not EXCEL_TEMPLATE_FILE.exists():
        excel_service.generate_device_template(EXCEL_TEMPLATE_FILE)
    data = EXCEL_TEMPLATE_FILE.read_bytes()
    return Response(
        content=data,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers=_cd("设备批量导入模版.xlsx"),
    )


@router.get("/report-word")
def download_report_word_template():
    if not WORD_TEMPLATE_FILE.exists():
        report_generator.generate_word_template(WORD_TEMPLATE_FILE)
    data = WORD_TEMPLATE_FILE.read_bytes()
    return Response(
        content=data,
        media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        headers=_cd("机房设备巡检报告模版.docx"),
    )


@router.post("/report-word")
async def upload_report_word_template(file: UploadFile = File(...)):
    if not (file.filename or "").lower().endswith(".docx"):
        raise HTTPException(status_code=400, detail="请上传 .docx 格式的 Word 模版")
    content = await file.read()
    if len(content) < 100:
        raise HTTPException(status_code=400, detail="上传文件无效")
    WORD_TEMPLATE_FILE.parent.mkdir(parents=True, exist_ok=True)
    WORD_TEMPLATE_FILE.write_bytes(content)
    return {"ok": True, "size": len(content), "path": "templates/inspection_report_template.docx"}


@router.post("/report-word/reset")
def reset_report_word_template():
    report_generator.generate_word_template(WORD_TEMPLATE_FILE)
    return {"ok": True, "path": "templates/inspection_report_template.docx"}
