"""Application settings, AI connection test, runtime diagnostics, and metadata API."""

from __future__ import annotations

from fastapi import APIRouter, HTTPException, Request

from app import __version__, config
from app.models import AppSettings, VENDOR_OPTIONS
from app.services import analyzer, auth, security, storage
from app.services.protocols.ipmi_client import ipmi_backend_status

router = APIRouter(prefix="/api/settings", tags=["settings"])


@router.get("")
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
        "key_source": security.key_source_info(),
        "settings": data,
        "ipmi_status": ipmi_backend_status(cfg.ipmitool_path),
        "vendors": VENDOR_OPTIONS,
    }


@router.put("")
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
        "settings": data,
        "ipmi_status": ipmi_backend_status(saved.ipmitool_path),
    }


@router.post("/ai/test")
def test_ai(request: Request):
    auth.require_perm(request, "can_manage_settings")
    try:
        return analyzer.test_ai_connectivity()
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"连接测试失败：{exc}")


@router.get("/health")
def health():
    return {
        "status": "ok",
        "version": __version__,
        "author": config.APP_AUTHOR,
    }
