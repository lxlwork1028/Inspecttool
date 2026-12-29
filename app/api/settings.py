"""Application settings, AI connection test, and runtime diagnostics API."""

from __future__ import annotations

from fastapi import APIRouter, HTTPException

from app import __version__
from app.models import AppSettings, VENDOR_OPTIONS
from app.services import analyzer, storage
from app.services.protocols.ipmi_client import ipmi_backend_status

router = APIRouter(prefix="/api/settings", tags=["settings"])


@router.get("")
def get_settings():
    cfg = storage.load_settings()
    data = cfg.model_dump()
    raw_key = data["ai"].get("api_key", "")
    data["ai"]["has_api_key"] = bool(raw_key)
    data["ai"]["api_key_masked"] = storage.mask_secret(raw_key)
    data["ai"]["api_key"] = ""
    return {
        "version": __version__,
        "settings": data,
        "ipmi_status": ipmi_backend_status(cfg.ipmitool_path),
        "vendors": VENDOR_OPTIONS,
    }


@router.put("")
def update_settings(payload: AppSettings):
    existing = storage.load_settings()
    # Keep saved API key if frontend left field empty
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
def test_ai():
    try:
        res = analyzer.test_ai_connectivity()
        return res
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"连接测试失败：{exc}")


@router.get("/health")
def health():
    return {"status": "ok", "version": __version__}
