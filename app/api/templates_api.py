"""Device import Excel template download API (Word templates removed in v0.4.0)."""

from __future__ import annotations

from urllib.parse import quote

from fastapi import APIRouter, Request, Response

from app.config import EXCEL_TEMPLATE_FILE
from app.services import auth, excel_service

router = APIRouter(prefix="/api/templates", tags=["templates"])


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
