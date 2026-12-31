"""Application settings, branding (logo & title), AI connection test, and metadata API."""

from __future__ import annotations

from fastapi import APIRouter, File, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse

from app import __version__, config
from app.models import AppSettings, VENDOR_OPTIONS
from app.services import analyzer, auth, offline_tools, runtime_control, security, storage
from app.services.protocols.ipmi_client import ipmi_backend_status

router = APIRouter(tags=["settings"])

_LOGO_MEDIA = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
}


@router.get("/api/brand")
def get_brand_public():
    """Public endpoint so login/setup overlay can render custom tool name and logo."""
    return {
        **offline_tools.brand_info(),
        "version": __version__,
        "author": config.APP_AUTHOR,
        "copyright": config.APP_COPYRIGHT,
    }


@router.get("/api/brand/logo")
def get_brand_logo():
    logo_path = config.get_brand_logo_path()
    if not logo_path or not logo_path.is_file():
        raise HTTPException(status_code=404, detail="未设置自定义 LOGO")
    media = _LOGO_MEDIA.get(logo_path.suffix.lower(), "application/octet-stream")
    return FileResponse(
        path=str(logo_path),
        media_type=media,
        headers={"Cache-Control": "no-store, max-age=0"},
    )


@router.get("/api/settings")
def get_settings(request: Request):
    auth.require_user(request)
    cfg = storage.load_settings()
    data = cfg.model_dump()
    raw_key = data["ai"].get("api_key", "")
    data["ai"]["has_api_key"] = bool(raw_key)
    data["ai"]["api_key_masked"] = storage.mask_secret(raw_key)
    data["ai"]["api_key"] = ""
    return {
        "version": __version__,
        "author": config.APP_AUTHOR,
        "copyright": config.APP_COPYRIGHT,
        "brand": offline_tools.brand_info(),
        "key_source": security.key_source_info(),
        "settings": data,
        "ipmi_status": ipmi_backend_status(cfg.ipmitool_path),
        "vendors": VENDOR_OPTIONS,
    }


@router.put("/api/settings")
def update_settings(payload: AppSettings, request: Request):
    auth.require_perm(request, "can_manage_settings")
    existing = storage.load_settings()
    if not payload.ai.api_key and existing.ai.api_key:
        payload.ai.api_key = existing.ai.api_key
    saved = storage.save_settings(payload)
    data = saved.model_dump()
    raw_key = data["ai"].get("api_key", "")
    data["ai"]["has_api_key"] = bool(raw_key)
    data["ai"]["api_key_masked"] = storage.mask_secret(raw_key)
    data["ai"]["api_key"] = ""
    return {
        "ok": True,
        "brand": offline_tools.brand_info(),
        "settings": data,
        "ipmi_status": ipmi_backend_status(saved.ipmitool_path),
    }


@router.post("/api/settings/logo")
async def upload_brand_logo(request: Request, file: UploadFile = File(...)):
    auth.require_perm(request, "can_manage_settings")
    content = await file.read(2 * 1024 * 1024 + 1)
    try:
        res = offline_tools.save_brand_logo(content)
        return {**res, "brand": offline_tools.brand_info()}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.delete("/api/settings/logo")
def reset_brand_logo(request: Request):
    auth.require_perm(request, "can_manage_settings")
    config.remove_brand_logo()
    return {"ok": True, "brand": offline_tools.brand_info()}


@router.post("/api/settings/ai/test")
def test_ai(request: Request):
    auth.require_perm(request, "can_manage_settings")
    try:
        return analyzer.test_ai_connectivity()
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"连接测试失败：{exc}")


@router.post("/api/settings/shutdown")
def shutdown_service(request: Request):
    """Gracefully stop the running InspectTool server (admin/settings permission required)."""
    auth.require_perm(request, "can_manage_settings")
    managed = runtime_control.trigger_shutdown(delay_sec=0.35)
    return {
        "ok": True,
        "managed": managed,
        "message": "服务正在停止，稍后可关闭此页面。" if managed else "当前运行模式未挂载启动器退出回调，请关闭窗口或使用系统信号停止服务。",
    }


@router.get("/api/settings/health")
def health():
    return {
        "status": "ok",
        "version": __version__,
        "author": config.APP_AUTHOR,
    }
